"""One phone call over a Twilio ConversationRelay websocket.

Twilio turns speech into text and text into speech. This class only reads and writes JSON messages, so the
browser phone (static/phone.html) and the tests use exactly the same code as a real call.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import aclosing
from typing import AsyncIterator, Awaitable, Callable

from .brain import Brain, Ending, Talk
from .desk import Caller

log = logging.getLogger("agent")

MAX_MINUTES = 10
MAX_ANSWERS = 40
FILLER_AFTER = 2.5  # seconds of silence before "One moment."


class CallSession:
    def __init__(self, brain: Brain, send: Callable[[dict], Awaitable[None]],
                 claim: Callable[[str, str], str | None | bool]):
        """claim(ticket, call_id) gives the caller's number (None = hidden), or False for a bad ticket."""
        self.brain, self.desk = brain, brain.desk
        self._send, self._claim = send, claim
        self.talk: Talk | None = None
        self._task: asyncio.Task | None = None
        self._sent: list[str] = []
        self._answers = 0
        self._over = False

    async def run(self, messages: AsyncIterator[str]) -> None:
        try:
            async with asyncio.timeout(MAX_MINUTES * 60):
                async for raw in messages:
                    if not await self._handle(raw):
                        break
        except TimeoutError:
            await self._stop_answer()
            if self.talk:
                await self._close(self.talk.to_office("We've been talking for a while."))
        finally:
            await self._stop_answer()
            if self.talk and not self._over:  # the caller put the phone down
                self._over = True
                self.desk.end_call(self.talk.caller, None)

    async def _handle(self, raw: str) -> bool:
        """False = close the connection."""
        try:
            m = json.loads(raw)
            kind = m["type"]
        except (ValueError, KeyError, TypeError):
            log.warning("a message was not readable")
            return self.talk is not None
        if self.talk is None:
            return kind == "setup" and self._setup(m)
        if self._over:
            return True
        if kind == "prompt" and m.get("last", True) and str(m.get("voicePrompt", "")).strip():
            await self._prompt(str(m["voicePrompt"]).strip()[:1000])
        elif kind == "interrupt":
            await self._stop_answer()
            self.talk.cut_off(str(m.get("utteranceUntilInterrupt", ""))[:1000])
        elif kind == "dtmf" and m.get("digit") == "0":
            await self._stop_answer()
            await self._close(self.talk.to_office("Of course."))
        elif kind == "error":
            log.error("the phone service reported: %s", str(m.get("description"))[:200])
        return True

    def _setup(self, m: dict) -> bool:
        call_id = str(m.get("callSid", ""))
        phone = self._claim(str((m.get("customParameters") or {}).get("ticket", "")), call_id)
        if phone is False or not call_id:
            log.warning("a connection without a valid ticket was closed")
            return False
        self.desk.start_call(call_id, phone or None)
        self.talk = self.brain.talk(Caller(call_id, phone or None))
        return True

    async def _prompt(self, said: str) -> None:
        arrived = time.monotonic()
        if self._task and not self._task.done():  # they kept talking before we answered
            sent = " ".join(self._sent)
            await self._stop_answer()
            self.talk.cut_off(sent)
        self.desk.line(self.talk.caller.call_id, "caller", said)
        self._answers += 1
        if self._answers > MAX_ANSWERS:
            await self._close(self.talk.to_office("We've been talking for a while."))
            return
        self._task = asyncio.create_task(self._answer(said, arrived))

    async def _answer(self, said: str, arrived: float) -> None:
        times = {"sound": None, "words": None}
        wait_ms, self._sent = None, []
        filler = asyncio.create_task(self._filler(arrived, times))
        cut = True
        try:
            async with aclosing(self.talk.answer(said)) as sentences:  # closes the model stream at once
                async for sentence in sentences:
                    if wait_ms is None:
                        wait_ms = self._mark(times, arrived, True)
                        filler.cancel()
                    self._sent.append(sentence)
                    await self._send({"type": "text", "token": sentence + " ", "last": False})
            cut = False
            filler.cancel()
            if self.talk.ending:
                self._log(self._sent, wait_ms, False)
                self._sent = []
                if wait_ms is None:
                    wait_ms = self._mark(times, arrived, True)
                await self._close(self.talk.ending)
            else:
                await self._send({"type": "text", "token": "", "last": True})
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("the answer failed")
            if wait_ms is None:
                wait_ms = self._mark(times, arrived, True)
            await self._close(self.talk.to_office("Sorry, I have a technical problem."))
        finally:
            filler.cancel()
            self._log(self._sent, wait_ms, cut)
            if times["sound"] is not None:  # cut off before anything was said: nothing to measure
                self.desk.turn_time(self.talk.caller.call_id, times["sound"], times["words"])

    def _mark(self, times: dict, arrived: float, words: bool = False) -> int:
        ms = round((time.monotonic() - arrived) * 1000)
        if times["sound"] is None:
            times["sound"] = ms
        if words:
            times["words"] = ms
        return ms

    def _log(self, sentences: list[str], wait_ms: int | None, cut: bool) -> None:
        if sentences:
            text = " ".join(sentences) + (" (cut off)" if cut else "")
            self.desk.line(self.talk.caller.call_id, "assistant", text, wait_ms)

    async def _filler(self, arrived: float, times: dict) -> None:
        await asyncio.sleep(FILLER_AFTER)
        self._mark(times, arrived)
        await self._send({"type": "text", "token": "One moment. ", "last": False})

    async def _stop_answer(self) -> None:
        task, self._task = self._task, None
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _close(self, ending: Ending) -> None:
        """The last words travel with the 'end' message and are spoken by the next step of the call.
        Sent as normal text, they could be cut when the connection closes."""
        if self._over:
            return
        self._over = True
        call_id = self.talk.caller.call_id
        self.desk.line(call_id, "assistant", ending.closing)
        self.desk.end_call(self.talk.caller, ending.reason, ending.closing)
        await self._send({"type": "end", "handoffData": json.dumps(
            {"reason": ending.reason, "say": ending.closing})})
