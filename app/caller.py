"""The AI calling agent's live process (container `caller`): joins a browser to the model for a test conversation.

    python -m app.caller

The panel approves a conversation first and hands the browser a one-time ticket (`call_agent.start_test`); the
ticket is the first message on the WebSocket, so it never appears in a URL or a proxy log. After that, binary
frames are sound (16 kHz up, 24 kHz down) and text frames are JSON.
"""
import asyncio
import json
import sys
import traceback

import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from app import config
from app.crm import call_agent
from app.db import SessionLocal, init_db
from app.voice_agent.conversation import Conversation
from app.voice_agent.gemini import GeminiSession, ModelError

PATH = "/agent-audio"
TICKET_SECONDS = 10
MAX_FRAME = 64 * 1024
_live = set()                   # agent_calls ids being talked in right now


class BrowserLine:
    """The person testing, on the other end of a WebSocket."""

    def __init__(self, ws):
        self.ws = ws

    async def receive(self):
        """Sound, a JSON message, or None when the browser is gone. Anything else is skipped."""
        while True:
            got = await self.ws.receive()
            if got["type"] == "websocket.disconnect":
                return None
            if got.get("bytes"):
                return got["bytes"][:len(got["bytes"]) // 2 * 2]        # whole 16-bit samples
            try:
                message = json.loads(got.get("text") or "")
            except ValueError:
                continue
            if isinstance(message, dict):
                return message

    async def _send(self, send, value):
        try:
            await send(value)
        except (WebSocketDisconnect, RuntimeError):
            pass                                    # they left; `receive` reports it

    async def play(self, pcm):
        await self._send(self.ws.send_bytes, pcm)

    async def show(self, **event):
        await self._send(self.ws.send_json, event)

    async def clear(self):
        await self.show(type="clear")


def _in_session(work):
    """Run `work(session)` and commit; for use in a thread, the event loop must not wait for the database."""
    session = SessionLocal()
    try:
        result = work(session)
        session.commit()
        return result
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _join(call_id, ticket):
    def work(session):
        call = call_agent.join(session, call_id, ticket)
        return call and {"id": call.id, "brief": call.brief, "voice": call.voice, "language": call.language,
                         "seconds": call.max_minutes * 60}
    return _in_session(work)


async def _refuse(ws, text):
    await ws.send_json({"type": "error", "text": text})
    await ws.close()


async def _talk(line, call):
    """The whole conversation; however it goes, its record is closed."""
    talk, stopped, problem = None, None, None
    try:
        async with GeminiSession(call["brief"], call_agent.TOOLS, call["voice"], call["language"]) as model:
            await line.show(type="ready")
            talk = Conversation(line, model, call["seconds"], call_agent.rehearse_action)
            stopped = await talk.run()
    except ModelError as e:
        problem = str(e)
    except Exception:  # noqa: BLE001
        print("ai agent error:", traceback.format_exc(), flush=True)
        problem = "Something went wrong in the AI agent; the server log has the details."
    finally:
        await asyncio.shield(asyncio.to_thread(_in_session, lambda session: call_agent.finish(
            session, call["id"], transcript=talk.transcript if talk else (), actions=talk.actions if talk else (),
            delays=talk.delays if talk else (), outcome="error" if problem else stopped, error=problem)))
    print(f"ai agent test {call['id']}: {problem or stopped}", flush=True)
    if problem:
        await line.show(type="error", text=problem)
    else:
        await line.show(type="ended", how=stopped)


async def agent_audio(ws):
    await ws.accept()
    line = BrowserLine(ws)
    try:
        hello = await asyncio.wait_for(line.receive(), TICKET_SECONDS)
    except TimeoutError:
        return await _refuse(ws, "The browser did not identify itself.")
    if hello is None:
        return
    if len(_live) >= config.CALL_AGENT_MAX_SESSIONS:
        return await _refuse(ws, "Other people are testing the agent right now. Try again in a few minutes.")
    call = await asyncio.to_thread(_join, hello.get("id"), hello.get("ticket")) if isinstance(hello, dict) else None
    if call is None:
        return await _refuse(ws, "This conversation has expired. Press Start again.")
    _live.add(call["id"])
    try:
        await _talk(line, call)
    finally:
        _live.discard(call["id"])
    try:
        await ws.close()
    except RuntimeError:
        pass                                        # already closed from the other side


async def healthz(request):
    return JSONResponse({"status": "ok", "live": len(_live)})


app = Starlette(routes=[Route("/healthz", healthz), WebSocketRoute(PATH, agent_audio)])


def main():
    init_db()
    print(f"AI calling agent on :{config.CALL_AGENT_PORT}{PATH}; "
          f"{config.GEMINI_LIVE_MODEL if call_agent.configured() else 'off (no GEMINI_API_KEY)'}", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=config.CALL_AGENT_PORT, log_level="warning", ws_max_size=MAX_FRAME)
    return 0


if __name__ == "__main__":
    sys.exit(main())
