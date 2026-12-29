"""The AI calling agent's live process (container `caller`): joins a browser (test) or a phone call to the model.

    python -m app.caller

The panel approves a conversation first and hands the browser a one-time ticket (`call_agent.start_test`); the
ticket is the first message on the WebSocket, so it never appears in a URL or a proxy log. After that, binary
frames are sound (16 kHz up, 24 kHz down) and text frames are JSON.

Phone calls (`agent_phone.start`) arrive on the same address: Twilio opens the WebSocket, says "connected", and its
start message carries the ticket.

A panel can listen to a phone call on this address too (`agent_phone.listen` gives the ticket): it gets a copy of the
sound of both sides, which is not kept anywhere.
"""
import asyncio
import functools
import json
import os
import sys
import time
import traceback

import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from app import config
from app.crm import agent_phone, call_agent, call_email
from app.db import SessionLocal, init_db
from app.voice_agent.conversation import Conversation
from app.voice_agent.gemini import MIC_RATE, GeminiSession, ModelError
from app.voice_agent.phone import PhoneLine, Recorder

PATH = "/agent-audio"
TICKET_SECONDS = 10
MAX_FRAME = 64 * 1024
MAX_LISTENERS = 5               # per call
LISTEN_PIECE = 1600             # bytes: 0.1 s of phone sound at once, instead of 50 messages a second
LISTEN_BEHIND = 300             # pieces a slow browser may be behind before it is dropped
_live = set()                   # agent_calls ids being talked in right now
_listeners = {}                 # agent_calls id of a phone call going on -> queues of the panels listening


class BrowserLine:
    """The person testing, on the other end of a WebSocket."""
    rate = MIC_RATE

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

    async def finish(self):
        """The page plays what it has received before it closes."""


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
        own = dict(call.script.prompts or {}) if call and call.script else {}
        return call and {"id": call.id, "brief": call.brief, "voice": call.voice, "language": call.language,
                         "seconds": call.max_minutes * 60, "record": agent_phone.records(session, call), "prompts": own}
    return _in_session(work)


async def _refuse(ws, text):
    try:
        await ws.send_json({"type": "error", "text": text})
        await ws.close()
    except (RuntimeError, WebSocketDisconnect):
        pass                                        # they left first


async def _publish(talk, call_id):
    """Save the words every second while they are spoken, so the panel can show them live."""
    shown = None
    while True:
        await asyncio.sleep(1)
        said = [dict(t) for t in talk.transcript], list(talk.actions)
        if said != shown:
            try:
                await asyncio.to_thread(_in_session, lambda session: call_agent.progress(session, call_id, *said))
                shown = said
            except Exception as e:  # noqa: BLE001 - the live view must never disturb the call
                print(f"ai agent {call_id}: live view not updated: {e.__class__.__name__}", flush=True)


async def _talk(line, call, store=call_agent.finish):
    """The whole conversation; however it goes, its record is closed (`store`)."""
    talk, stopped, problem, feed = None, None, None, None
    try:
        async with GeminiSession(call["brief"], call_agent.tools(call["prompts"]), call["voice"], call["language"]) as model:
            await line.show(type="ready")
            talk = Conversation(line, model, call["seconds"], functools.partial(call_agent.rehearse_action, own=call["prompts"]),
                                call["prompts"])
            feed = asyncio.create_task(_publish(talk, call["id"]))
            stopped = await talk.run()
            if stopped == "ended":
                await line.finish()
    except ModelError as e:
        problem = str(e)
    except Exception:  # noqa: BLE001
        print("ai agent error:", traceback.format_exc(), flush=True)
        problem = "Something went wrong in the AI agent; the server log has the details."
    finally:
        if feed is not None:
            feed.cancel()
        await asyncio.shield(asyncio.to_thread(_in_session, lambda session: store(
            session, call["id"], transcript=talk.transcript if talk else (), actions=talk.actions if talk else (),
            delays=talk.delays if talk else (), outcome="error" if problem else stopped, error=problem)))
    spoke = getattr(line, "first_word", None)
    print(f"ai agent {'call' if isinstance(line, PhoneLine) else 'test'} {call['id']}: {problem or stopped}"
          + (f" (first word after {spoke:.1f} s)" if spoke else ""), flush=True)
    if problem:
        await line.show(type="error", text=problem)
    else:
        await line.show(type="ended", how=stopped)


def _share(call_id):
    """What the phone line calls with every piece of sound: a copy for whoever listens. Never waits, so it can't
    disturb the call."""
    held = bytearray()

    def overheard(who, sound):
        queues = _listeners.get(call_id)
        if not queues:
            held.clear()
            return
        if who == "person":
            held.extend(sound)
            if len(held) < LISTEN_PIECE:
                return
            piece = b"\x00\x00" + bytes(held)              # two bytes in front keep the samples aligned
            held.clear()
        else:
            piece = b"\x01\x00" + sound if who == "agent" else {"type": "clear"}
        for queue in list(queues):
            if queue.qsize() >= LISTEN_BEHIND:
                queues.discard(queue)
                queue.put_nowait(None)
            else:
                queue.put_nowait(piece)
    return overheard


async def _listen(ws, hello):
    """A panel hears a phone call until it is over or the page is closed. What it sends is ignored."""
    call_id = hello.get("listen")
    if not agent_phone.may_listen(call_id, hello.get("ticket")):
        return await _refuse(ws, "This link to the call has expired. Press Listen again.")
    queues = _listeners.get(call_id)
    if queues is None:
        return await _refuse(ws, "The call is not connected.")
    if len(queues) >= MAX_LISTENERS:
        return await _refuse(ws, "Too many people are listening to this call.")
    queue = asyncio.Queue()
    queues.add(queue)

    async def send():
        await ws.send_json({"type": "listening"})
        while (piece := await queue.get()) is not None:
            await (ws.send_bytes(piece) if isinstance(piece, bytes) else ws.send_json(piece))
        await ws.send_json({"type": "over"})
        await ws.close()

    async def gone():
        while (await ws.receive())["type"] != "websocket.disconnect":
            pass
    jobs = [asyncio.create_task(send()), asyncio.create_task(gone())]
    try:
        await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
    finally:
        queues.discard(queue)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)


def _save_recording(recorder, call_id):
    """Write the recording and delete those older than RECORDING_DAYS. A full disk loses the recording, not the call."""
    try:
        recorder.save(agent_phone.recording_path(call_id))
        too_old = time.time() - config.RECORDING_DAYS * 86400
        for entry in os.scandir(config.RECORDINGS_DIR):
            if entry.name.endswith((".wav", ".part")) and entry.stat().st_mtime < too_old:
                os.remove(entry.path)
    except OSError as e:
        print(f"Recording of AI call {call_id} not saved: {e}", file=sys.stderr, flush=True)


def _finish_test(session, call_id, **result):
    """A browser test is over: store it, with the email as it would be."""
    row = call_agent.finish(session, call_id, **result)
    if row is not None:
        call_email.rehearsed(session, row)


async def _write_email(call_id):
    """After the line is closed: nobody waits for this, and without it the standard text stays."""
    try:
        done = await asyncio.to_thread(call_email.improve, _in_session, call_id)
        if done:
            print(f"ai agent {call_id}: {done}", flush=True)
    except Exception:  # noqa: BLE001
        print("ai agent email error:", traceback.format_exc(), flush=True)


async def agent_audio(ws):
    await ws.accept()
    line = BrowserLine(ws)
    try:
        hello = await asyncio.wait_for(line.receive(), TICKET_SECONDS)
    except TimeoutError:
        return await _refuse(ws, "The browser did not identify itself.")
    if hello is None:
        return
    if isinstance(hello, dict) and "listen" in hello:
        return await _listen(ws, hello)
    store = _finish_test
    if isinstance(hello, dict) and hello.get("event") == "connected":           # Twilio: a phone call
        line, store = PhoneLine(ws), agent_phone.finish
        try:
            hello = await asyncio.wait_for(line.begin(), TICKET_SECONDS)
        except TimeoutError:
            hello = None
        if hello is None:
            return
    if len(_live) >= config.CALL_AGENT_MAX_SESSIONS:
        return await _refuse(ws, "Other people are using the agent right now. Try again in a few minutes.")
    call = await asyncio.to_thread(_join, hello.get("id"), hello.get("ticket")) if isinstance(hello, dict) else None
    if call is None:
        return await _refuse(ws, "This conversation has expired. Press Start again.")
    _live.add(call["id"])
    if isinstance(line, PhoneLine):
        _listeners[call["id"]] = set()
        line.overheard = _share(call["id"])
        if call["record"]:
            line.recorder = Recorder()
    try:
        await _talk(line, call, store)
    finally:
        _live.discard(call["id"])
        for queue in _listeners.pop(call["id"], ()):
            queue.put_nowait(None)
    try:
        await ws.close()
    except (RuntimeError, WebSocketDisconnect):
        pass                                        # already closed from the other side
    if isinstance(line, PhoneLine) and line.recorder:
        await asyncio.to_thread(_save_recording, line.recorder, call["id"])
    await _write_email(call["id"])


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
