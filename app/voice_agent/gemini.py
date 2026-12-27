"""Google Gemini Live over its raw WebSocket: one model that listens and speaks.

Sound in is 16-bit mono PCM (16 kHz from a browser, 8 kHz from a phone), sound out the same at 24 kHz. `events()` turns Google's messages into
small tuples, so the rest of the code does not depend on this provider.
"""
import asyncio
import base64
import json
from urllib.parse import quote

import httpx
import websockets

from app import config

URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
TEXT_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
TEXT_SECONDS = 30
MIC_RATE = 16000
SPEECH_RATE = 24000
CONNECT_SECONDS = 10


class ModelError(Exception):
    """The AI could not be reached or stopped; the text can be shown to the user."""


def setup_message(brief, tools, voice, language):
    """The first message of a session. Thinking is left at its default (minimal): the fastest answers."""
    return {"setup": {
        "model": f"models/{config.GEMINI_LIVE_MODEL}",
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}, "languageCode": language},
        },
        "systemInstruction": {"parts": [{"text": brief}]},
        "tools": [{"functionDeclarations": tools}],
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
    }}


def parse(message):
    """One message from Google -> a list of events:
    ("audio", bytes) ("heard", text) ("said", text) ("interrupted",) ("turn_end",) ("tool", id, name, args)"""
    out = []
    content = message.get("serverContent") or {}
    if content.get("interrupted"):
        out.append(("interrupted",))
    for key, kind in (("inputTranscription", "heard"), ("outputTranscription", "said")):
        text = (content.get(key) or {}).get("text")
        if text:
            out.append((kind, text))
    for part in (content.get("modelTurn") or {}).get("parts") or []:
        data = (part.get("inlineData") or {}).get("data")
        if data:
            out.append(("audio", base64.b64decode(data)))
    for call in (message.get("toolCall") or {}).get("functionCalls") or []:
        out.append(("tool", call.get("id"), call.get("name"), call.get("args") or {}))
    if content.get("turnComplete"):
        out.append(("turn_end",))
    return out


def explain(error):
    """Google's refusal in words the user can act on. Never includes our address: it carries the API key."""
    if isinstance(error, websockets.ConnectionClosed):
        reason = (error.rcvd.reason if error.rcvd else "") or "no reason given"
    elif isinstance(error, websockets.InvalidStatus):
        reason = f"HTTP {error.response.status_code}"
    else:
        return "Could not reach Google's AI service. Check the server's internet connection and try again."
    low = reason.lower()
    if "api key" in low or "http 401" in low or "http 403" in low:
        return f"Google refused the API key (GEMINI_API_KEY): {reason[:200]}"
    if "quota" in low or "exhausted" in low or "http 429" in low:
        return f"The Gemini limit is used up for now (the free tier allows few conversations a day): {reason[:200]}"
    return f"Google's AI service ended the conversation: {reason[:200]}"


def write(instructions, material):
    """A written text, not live: for what has to be worded with care after the call. Raises ModelError."""
    try:
        got = httpx.post(TEXT_URL.format(model=quote(config.GEMINI_TEXT_MODEL)), timeout=TEXT_SECONDS,
                         headers={"x-goog-api-key": config.GEMINI_API_KEY},
                         json={"systemInstruction": {"parts": [{"text": instructions}]},
                               "contents": [{"role": "user", "parts": [{"text": material}]}],
                               "generationConfig": {"responseMimeType": "application/json", "responseSchema": {
                                   "type": "OBJECT", "properties": {"text": {"type": "STRING"}}, "required": ["text"]}}})
        if got.status_code != 200:
            raise ModelError(f"Google's text model {config.GEMINI_TEXT_MODEL} answered HTTP {got.status_code}.")
        parts = got.json()["candidates"][0]["content"]["parts"]
        return str(json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))["text"])
    except httpx.HTTPError as e:
        raise ModelError(f"Google's text model could not be reached ({e.__class__.__name__}).") from None
    except (ValueError, LookupError, TypeError, AttributeError):
        raise ModelError("Google's text model gave an unexpected answer.") from None


class GeminiSession:
    """`async with GeminiSession(...) as model:` is ready to talk once entered."""

    def __init__(self, brief, tools, voice, language):
        self._setup = setup_message(brief, tools, voice, language)
        self._ws = None

    async def __aenter__(self):
        try:
            self._ws = await websockets.connect(f"{URL}?key={quote(config.GEMINI_API_KEY)}",
                                                open_timeout=CONNECT_SECONDS, max_size=16 * 1024 * 1024)
            await self._send(self._setup)
            first = json.loads(await asyncio.wait_for(self._ws.recv(), CONNECT_SECONDS))
        except (websockets.WebSocketException, OSError, ValueError) as e:       # OSError covers a timeout
            await self.__aexit__()
            raise ModelError(explain(e)) from None
        if "setupComplete" not in first:
            await self.__aexit__()
            raise ModelError("Google's AI service gave an unexpected answer. Try again.")
        return self

    async def __aexit__(self, *exc):
        if self._ws is not None:
            await self._ws.close()

    async def _send(self, message):
        await self._ws.send(json.dumps(message))

    async def _send_live(self, message):
        try:
            await self._send(message)
        except websockets.ConnectionClosed as e:
            raise ModelError(explain(e)) from None

    async def hear(self, pcm, rate=MIC_RATE):
        """Sound from the other side of the line, 16-bit mono at `rate` samples a second."""
        await self._send_live({"realtimeInput": {"audio": {
            "data": base64.b64encode(pcm).decode(), "mimeType": f"audio/pcm;rate={rate}"}}})

    async def tell(self, text):
        """A stage direction for the agent; the person on the line does not hear it."""
        await self._send_live({"realtimeInput": {"text": text}})

    async def answer_tool(self, call_id, name, response):
        await self._send_live({"toolResponse": {"functionResponses": [
            {"id": call_id, "name": name, "response": response}]}})

    async def events(self):
        try:
            async for raw in self._ws:
                for event in parse(json.loads(raw)):
                    yield event
        except websockets.ConnectionClosed as e:
            raise ModelError(explain(e)) from None
        raise ModelError("Google's AI service ended the conversation. Try again.")
