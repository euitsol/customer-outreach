"""One conversation: sound goes from the line to the model and back until somebody ends it.

A line is the other side of the call. It has `rate` (samples a second of what it hears), `receive()` (PCM bytes, a
dict message, or None when they hung up), `play(pcm)`, `clear()` (drop speech that has not been heard yet),
`show(**event)` and `finish()` (wait until the last words were heard). There are two: the browser test
(`app/caller.py`) and a phone (`phone.py`).
"""
import asyncio
import time

GOODBYE_SECONDS = 6          # after end_call: longest silence before the line closes
GOODBYE_LIMIT = 20           # ... and the longest goodbye
GOODBYE_STARTS = 2.5         # a turn can end with end_call and the goodbye still follow: wait this long for it
WRAP_UP_SECONDS = 30         # warning before the time limit
MAX_DELAYS = 500


class Conversation:
    def __init__(self, line, model, max_seconds, act):
        """`act(name, args)` -> (log entry or None, answer for the model)."""
        self.line, self.model, self.max_seconds, self.act = line, model, max_seconds, act
        self.transcript, self.actions, self.delays = [], [], []
        self._turn_open = False
        self._ending_at = self._end_by = None      # after end_call: when the line closes, at the latest
        self._last_words = False

    async def run(self):
        """Talk until the end. Returns how it stopped: ended | hung_up | time_limit. Raises ModelError."""
        await self.model.tell("The call has just been answered. Greet them and begin.")
        jobs = [asyncio.create_task(job()) for job in (self._listen, self._speak, self._clock)]
        try:
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
        # Somebody hanging up can make the other jobs fail in the same moment: that is not an error.
        results = [job for job in jobs if job in done]
        for job in results:
            if not job.exception():
                return job.result()
        raise results[0].exception()

    async def _listen(self):
        while True:
            got = await self.line.receive()
            if got is None or (isinstance(got, dict) and got.get("type") == "hangup"):
                return "hung_up"
            if isinstance(got, bytes):
                await self.model.hear(got, self.line.rate)
            elif got.get("type") == "delay" and isinstance(got.get("ms"), int) and len(self.delays) < MAX_DELAYS:
                self.delays.append(min(max(got["ms"], 0), 60000))

    async def _speak(self):
        async for event in self.model.events():
            kind = event[0]
            if self._ending_at and kind in ("audio", "said"):              # still speaking: don't cut it off
                self._last_words = True
                self._ending_at = min(time.monotonic() + GOODBYE_SECONDS, self._end_by)
            if kind == "audio":
                await self.line.play(event[1])
            elif kind == "interrupted":
                self._turn_open = False
                if not self._ending_at:                                     # their "bye" must not swallow ours
                    await self.line.clear()
            elif kind in ("heard", "said"):
                await self._write("person" if kind == "heard" else "agent", event[1])
            elif kind == "tool":
                await self._use_tool(*event[1:])
            elif kind == "turn_end":
                self._turn_open = False
                if self._last_words:
                    return "ended"
                if self._ending_at:
                    self._ending_at = min(self._ending_at, time.monotonic() + GOODBYE_STARTS)

    async def _write(self, who, text):
        """Transcripts arrive in pieces: join them into one entry per turn."""
        last = self.transcript[-1] if self.transcript else None
        if last and last["who"] == who and self._turn_open:
            last["text"] += text
        else:
            last = {"who": who, "text": text.lstrip()}
            self.transcript.append(last)
            self._turn_open = True
        await self.line.show(type="text", who=who, n=len(self.transcript) - 1, text=last["text"])

    async def _use_tool(self, call_id, name, args):
        entry, answer = self.act(name, args)
        if entry:
            self.actions.append(entry)
            await self.line.show(type="action", text=entry["text"])
            if name == "end_call" and not self._ending_at:
                self._ending_at = time.monotonic() + GOODBYE_SECONDS
                self._end_by = time.monotonic() + GOODBYE_LIMIT
        await self.model.answer_tool(call_id, name, answer)

    async def _clock(self):
        limit = time.monotonic() + self.max_seconds
        warned = False
        while True:
            await asyncio.sleep(0.2)
            now = time.monotonic()
            if self._ending_at and now >= self._ending_at:
                return "ended"
            if now >= limit:
                return "time_limit"
            if not warned and now >= limit - WRAP_UP_SECONDS:
                warned = True
                await self.model.tell("Time is almost up. Finish your point, say goodbye and call end_call.")
