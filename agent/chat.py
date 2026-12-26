"""The website chat. The same brain and the same desk as a phone call, with text in a browser instead of a line.

A chat lives in memory under a secret key that only the visitor's tab holds, so it survives a page change on
the website. An answer runs as its own task: if the visitor closes the tab in the middle, it still finishes,
and a visit that was booked in it is really booked and on record.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import deque
from contextlib import aclosing
from typing import AsyncIterator

from .brain import Brain, Talk
from .desk import Caller

log = logging.getLogger("agent")

MAX_ANSWERS = 40
MAX_TEXT = 1000
IDLE_MINUTES = 30
HOUR, DAY = 3600, 86400


class TooMany(Exception):
    """The limit on new chats was reached. Every chat costs money, and the page is open to the whole world."""


class Limit:
    def __init__(self, most: int, seconds: float):
        self.most, self.seconds = most, seconds
        self._seen: dict[str, deque[float]] = {}

    def full(self, who: str) -> bool:
        now = time.monotonic()
        for key in [k for k, times in self._seen.items() if times[-1] <= now - self.seconds]:
            del self._seen[key]
        times = self._seen.get(who, deque())
        while times and times[0] <= now - self.seconds:
            times.popleft()
        return len(times) >= self.most

    def count(self, who: str) -> None:
        self._seen.setdefault(who, deque()).append(time.monotonic())


class Chat:
    def __init__(self, brain: Brain):
        self.brain, self.desk = brain, brain.desk
        self.talk: Talk = brain.talk(Caller("web-" + secrets.token_hex(6), None, web=True))
        self.lines: list[dict] = [{"who": "assistant", "text": brain.b.chat_greeting}]
        self.over = False
        self.used = time.monotonic()
        self._answers = 0
        self._task: asyncio.Task | None = None
        self._news = asyncio.Event()

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    def say(self, text: str) -> None:
        """Starts the answer. Read it with follow()."""
        call_id = self.talk.caller.call_id
        if not self._answers:
            self.desk.start_call(call_id, None, web=True)
        self._answers += 1
        self.used = time.monotonic()
        self.desk.line(call_id, "caller", text)
        self.lines.append({"who": "caller", "text": text})
        self._task = asyncio.create_task(self._answer(text))
        self._task.add_done_callback(self._ring)

    async def follow(self, at: int) -> AsyncIterator[dict]:
        """Every line from number 'at' on, as it comes, then the state of the chat."""
        while True:
            news = self._news  # taken before we look, so nothing can slip in between
            while at < len(self.lines):
                yield self.lines[at]
                at += 1
            if not self.busy:
                yield {"over": self.over}
                return
            await news.wait()

    def _add(self, text: str) -> None:
        self.lines.append({"who": "assistant", "text": text})
        self._ring()

    def _ring(self, *_) -> None:
        news, self._news = self._news, asyncio.Event()
        news.set()

    async def _answer(self, text: str) -> None:
        began, wait_ms, sent = time.monotonic(), None, []
        try:
            if self._answers > MAX_ANSWERS:
                self.talk.ending = self.talk.to_office("We've been chatting for a while.")
            else:
                async with aclosing(self.talk.answer(text)) as sentences:
                    async for sentence in sentences:
                        wait_ms = wait_ms or round((time.monotonic() - began) * 1000)
                        sent.append(sentence)
                        self._add(sentence)
        except Exception:
            log.exception("the answer failed")
            self.talk.ending = self.talk.to_office("Sorry, I have a technical problem.")
        finally:
            if sent:
                self.desk.line(self.talk.caller.call_id, "assistant", " ".join(sent), wait_ms)
        self.used = time.monotonic()
        if end := self.talk.ending:
            self.desk.line(self.talk.caller.call_id, "assistant", end.closing)
            self.finish(end.reason, end.closing)
            self._add(end.closing)

    def finish(self, reason: str | None = None, closing: str = "") -> None:
        if not self.over:
            self.over = True
            self.desk.end_call(self.talk.caller, reason, closing)

    async def stop(self) -> None:
        if self.busy:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self.finish()


class Chats:
    def __init__(self, brain: Brain, per_hour: int = 6, per_day: int = 200):
        """per_hour: new chats from one address. per_day: new chats from everyone together."""
        self.brain = brain
        self._chats: dict[str, Chat] = {}
        self._hour, self._day = Limit(per_hour, HOUR), Limit(per_day, DAY)

    def open(self, address: str) -> tuple[str, Chat]:
        """Called with the first message, so a visitor who only looks costs nothing."""
        if self._hour.full(address) or self._day.full("all"):
            raise TooMany
        self._hour.count(address)
        self._day.count("all")
        key = secrets.token_urlsafe(24)
        self._chats[key] = chat = Chat(self.brain)
        return key, chat

    def get(self, key: str) -> Chat | None:
        return self._chats.get(key)

    async def tidy(self, idle_seconds: float = IDLE_MINUTES * 60) -> None:
        limit = time.monotonic() - idle_seconds
        for key, chat in list(self._chats.items()):
            if chat.used <= limit and not chat.busy:
                del self._chats[key]
                chat.finish()

    async def tidy_forever(self) -> None:
        while True:
            await asyncio.sleep(60)
            await self.tidy()

    async def close(self) -> None:
        for chat in self._chats.values():
            await chat.stop()
        self._chats.clear()
