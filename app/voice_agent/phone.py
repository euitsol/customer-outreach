"""A phone call as a line for `Conversation`: Twilio Media Streams over a WebSocket.

A phone carries 8 kHz mu-law (G.711). The model accepts 8 kHz sound as it is; its own voice, 24 kHz, is filtered and
reduced to 8 kHz here. No audio library: the standard one lost its G.711 functions in Python 3.13.
"""
import asyncio
import base64
import json
import math
import os
import time
import wave
from array import array
from operator import mul

from starlette.websockets import WebSocketDisconnect

RATE = 8000
FINISH_SECONDS = 20             # longest wait for the last words to be heard
LOUD = 0.02                     # louder than this is somebody speaking (1 = full scale)


def _decode(byte):
    byte = ~byte & 0xFF
    value = (((byte & 0x0F) << 3) + 0x84 << ((byte & 0x70) >> 4)) - 0x84
    return -value if byte & 0x80 else value


def _encode(sample):
    sign, size = (0x80, -sample) if sample < 0 else (0, sample)
    size = min(size, 32635) + 0x84
    exponent = size.bit_length() - 8
    return ~(sign | exponent << 4 | size >> exponent + 3 & 0x0F) & 0xFF


_LINEAR = [_decode(b) for b in range(256)]
_ULAW = bytes(_encode(s if s < 32768 else s - 65536) for s in range(65536))        # by the sample's 16 bits


def from_ulaw(data):
    """Mu-law -> 16-bit samples."""
    return array("h", [_LINEAR[b] for b in data])


def _low_pass(taps=33, cutoff=3500, rate=24000):
    """Windowed sinc: keeps what a phone can carry, so nothing folds back as noise."""
    middle, f = taps // 2, 2 * cutoff / rate
    raw = [(f if i == middle else math.sin(math.pi * f * (i - middle)) / (math.pi * (i - middle)))
           * (0.54 - 0.46 * math.cos(2 * math.pi * i / (taps - 1))) for i in range(taps)]
    return [v / sum(raw) for v in raw]


class ToPhone:
    """The model's 24 kHz speech -> 8 kHz mu-law. Keeps the end of each piece, so pieces join without clicks."""
    TAPS = _low_pass()

    def __init__(self):
        self._rest = array("h", [0] * (len(self.TAPS) - 1))

    def __call__(self, pcm):
        samples, taps, n, out = self._rest + array("h", pcm[:len(pcm) // 2 * 2]), self.TAPS, len(self.TAPS), bytearray()
        i = 0
        while i + n <= len(samples):
            value = int(sum(map(mul, samples[i:i + n], taps)))
            out.append(_ULAW[max(-32768, min(32767, value)) & 0xFFFF])
            i += 3
        self._rest = samples[i:]
        return bytes(out)


class Recorder:
    """Both sides of a phone call, as Twilio plays them: their sound arrives in real time and sets the clock; ours is
    placed where it starts playing, and what an interruption cleared is dropped again."""

    def __init__(self):
        self.them, self.us = array("h"), array("h")

    def heard(self, samples):
        self.them.extend(samples)

    def said(self, ulaw):
        if len(self.us) < len(self.them):
            self.us.extend(array("h", bytes(2 * (len(self.them) - len(self.us)))))
        self.us.extend(from_ulaw(ulaw))

    def clear(self):
        del self.us[len(self.them):]                # Twilio dropped what was not played yet

    def save(self, path):
        """One WAV file (8 kHz, both sides mixed), written whole or not at all. Returns the seconds recorded."""
        them, us = self.them, self.us
        size = max(len(them), len(us))
        mixed = array("h", bytes(2 * size))
        for i in range(size):
            value = (them[i] if i < len(them) else 0) + (us[i] if i < len(us) else 0)
            mixed[i] = 32767 if value > 32767 else -32768 if value < -32768 else value
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with wave.open(path + ".part", "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(RATE)
            out.writeframes(mixed.tobytes())
        os.replace(path + ".part", path)
        return size / RATE


class PhoneLine:
    """The person on the phone, on the other end of Twilio's WebSocket."""
    rate = RATE

    def __init__(self, ws):
        self.ws, self.stream = ws, None
        self._shrink = ToPhone()
        self._opened, self.first_word = time.monotonic(), None        # seconds until the agent was heard
        self._heard_until = 0           # when the speech sent so far has been played
        self._last_loud, self._waiting, self._delays = 0, False, []
        self.overheard = lambda who, sound: None      # who: person (8 kHz) | agent (24 kHz) | clear
        self.recorder = None                            # a Recorder when this call is recorded
        self.spoke_at = None                            # when they first spoke, and last did: the agent waits for hello
        self.last_loud = 0

    async def _next(self):
        """Twilio's next message, or None when the connection is gone."""
        while True:
            got = await self.ws.receive()
            if got["type"] == "websocket.disconnect":
                return None
            try:
                message = json.loads(got.get("text") or "")
            except ValueError:
                continue
            if isinstance(message, dict):
                return message

    async def begin(self):
        """Wait for Twilio's start message: the parameters of our <Stream>, or None."""
        while (message := await self._next()) is not None:
            if message.get("event") == "start":
                start = message.get("start") or {}
                self.stream = start.get("streamSid") or message.get("streamSid")
                return start.get("customParameters") or {}
        return None

    async def receive(self):
        if self._delays:
            return {"type": "delay", "ms": self._delays.pop()}
        while (message := await self._next()) is not None:
            if message.get("event") == "stop":
                return None
            if message.get("event") == "media":
                samples = from_ulaw(base64.b64decode((message.get("media") or {}).get("payload") or ""))
                if samples:
                    self._listen_for_voice(samples)
                    self.overheard("person", samples.tobytes())
                    if self.recorder:
                        self.recorder.heard(samples)
                    return samples.tobytes()
        return None

    def _listen_for_voice(self, samples):
        now = time.monotonic()
        if now > self._heard_until and math.sqrt(sum(map(mul, samples, samples)) / len(samples)) > LOUD * 32768:
            self._last_loud, self._waiting = now, True
            self.spoke_at, self.last_loud = self.spoke_at or now, now

    async def _send(self, **message):
        try:
            await self.ws.send_json({**message, "streamSid": self.stream})
        except (WebSocketDisconnect, RuntimeError):
            pass                                    # they hung up; `receive` reports it

    async def play(self, pcm):
        sound = self._shrink(pcm)
        if not sound:
            return
        now = time.monotonic()
        if self.first_word is None:
            self.first_word = now - self._opened
        elif self._waiting and now - self._last_loud > 0.15:
            self._delays.append(int((now - self._last_loud) * 1000))
        self._waiting = False
        self._heard_until = max(self._heard_until, now) + len(sound) / RATE
        self.overheard("agent", pcm)
        if self.recorder:
            self.recorder.said(sound)
        await self._send(event="media", media={"payload": base64.b64encode(sound).decode()})

    async def clear(self):
        self._heard_until = 0
        self.overheard("clear", b"")
        if self.recorder:
            self.recorder.clear()
        await self._send(event="clear")

    async def show(self, **event):
        """Nobody watches a phone call; the transcript is stored at the end."""

    async def finish(self):
        """Let them hear the last words: Twilio returns our mark once everything before it was played."""
        async def played():
            while (message := await self._next()) is not None:
                if message.get("event") == "stop" or (message.get("mark") or {}).get("name") == "end":
                    return
        await self._send(event="mark", mark={"name": "end"})
        try:
            await asyncio.wait_for(played(), FINISH_SECONDS)
        except TimeoutError:
            pass
