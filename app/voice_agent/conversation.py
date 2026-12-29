"""One conversation: sound goes from the line to the model and back until somebody ends it.

A line is the other side of the call. It has `rate` (samples a second of what it hears), `receive()` (PCM bytes, a
dict message, or None when they hung up), `play(pcm)`, `clear()` (drop speech that has not been heard yet),
`show(**event)` and `finish()` (wait until the last words were heard). There are two: the browser test
(`app/caller.py`) and a phone (`phone.py`). A phone line also tells when the person last spoke (`spoke_at`,
`last_loud`): the agent waits for their "hello" there.
"""
import asyncio
import re
import time

from app.crm import call_prompts

GOODBYE_SECONDS = 6          # after end_call: longest silence before the line closes
GOODBYE_LIMIT = 20           # ... and the longest goodbye
GOODBYE_STARTS = 2.5         # a turn can end with end_call and the goodbye still follow: wait this long for it
WRAP_UP_SECONDS = 30         # warning before the time limit
MAX_DELAYS = 500
HELLO_QUIET = 0.6            # phone: they said hello and stopped for this long: greet them
HELLO_SILENT = 2.0           # ... or nobody said anything for this long
HELLO_LONGEST = 8            # ... or they keep talking (a long greeting, an answering machine): greet anyway
MACHINE_WINDOW = 25          # seconds from the start in which a recorded greeting ends the call at once
MACHINE_WORDS = 25           # ... before the agent said this many words (afterwards it is a person talking)
# What answering machines and voicemail services say, and people hardly ever do.
MACHINE = re.compile(r"leave (a|your) (message|name)|after the (tone|beep)|voice ?mail|mailbox|record your (name|message)"
                     r"|please record|(person|number) you (have )?(called|dialled|dialed)"
                     r"|can'?t take your call|cannot take your call|unable to take your call|press (the )?hash", re.I)


class Conversation:
    def __init__(self, line, model, max_seconds, act, prompts=None):
        """`act(name, args)` -> (log entry or None, answer for the model). `prompts`: the script's own texts."""
        self.prompts = prompts
        self.line, self.model, self.max_seconds, self.act = line, model, max_seconds, act
        self.transcript, self.actions, self.delays = [], [], []
        self._turn_open = False
        self._ending_at = self._end_by = None      # after end_call: when the line closes, at the latest
        self._last_words = False
        self._started, self._agent_spoke, self._machine = time.monotonic(), False, False

    async def run(self):
        """Talk until the end. Returns how it stopped: ended | hung_up | time_limit. Raises ModelError."""
        self._started = time.monotonic()
        if not hasattr(self.line, "spoke_at"):
            await self._direct("start_test")
        jobs = [asyncio.create_task(job()) for job in (self._listen, self._speak, self._clock)]
        greet = asyncio.create_task(self._greet()) if hasattr(self.line, "spoke_at") else None
        try:
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if greet:
                jobs.append(greet)
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
        # Somebody hanging up can make the other jobs fail in the same moment: that is not an error.
        results = [job for job in jobs if job in done]
        for job in results:
            if not job.exception():
                return job.result()
        raise results[0].exception()

    async def _direct(self, key):
        """A stage direction from the prompts."""
        await self.model.tell(call_prompts.text(self.prompts, key))

    async def _greet(self):
        """On the phone the agent waits for their "hello", as a person calling would, instead of talking over it."""
        while True:
            await asyncio.sleep(0.1)
            if self._agent_spoke or self._ending_at:
                return                                  # it answered their hello by itself, or the call is ending
            now, spoke = time.monotonic(), self.line.spoke_at
            waited = now - self._started
            if spoke and now - self.line.last_loud >= HELLO_QUIET or not spoke and waited >= HELLO_SILENT \
                    or waited >= HELLO_LONGEST:
                break
        await self._direct("start_hello" if spoke else "start_silent")

    async def _hang_up_on_machine(self, text):
        """A recorded greeting: end at once, saying nothing, as the brief asks. The model is not always quick enough."""
        if self._machine or self._ending_at or time.monotonic() - self._started > MACHINE_WINDOW \
                or sum(len(t["text"].split()) for t in self.transcript if t["who"] == "agent") >= MACHINE_WORDS \
                or not MACHINE.search(text):
            return
        self._machine = True
        entry, _ = self.act("end_call", {"outcome": "voicemail", "summary": "Answering machine: hung up without a message."})
        if entry:
            self.actions.append(entry)
            await self.line.show(type="action", text=entry["text"])
        await self.line.clear()
        self._ending_at = self._end_by = time.monotonic()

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
            if self._machine:
                continue                                # nothing more is said to a machine
            if kind == "audio":
                self._agent_spoke = True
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
        if who == "person":
            await self._hang_up_on_machine(last["text"])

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
                await self._direct("time_up")
