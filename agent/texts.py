"""Optional text messages after a booking or a cancellation, through the Twilio REST API.

The job is saved in the same database together with the visit, so a booking never waits for Twilio and
never fails because of it. This file works through the table 'text_jobs' in the background:
- A job is deleted after it was sent once.
- No connection, 429 or 5xx: tried again after 30 and 60 seconds. Anything else gives up at once: after a
  timeout Twilio may have the text already, and nobody wants it twice.
- A job older than one hour is not sent any more.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING

import httpx

from .business import spoken

if TYPE_CHECKING:
    from .desk import Desk

log = logging.getLogger("agent")

API = "https://api.twilio.com/2010-04-01/Accounts"
MAX_TRIES = 3
WAIT = timedelta(seconds=30)  # after the first try; twice that after the second
OLD_AFTER = timedelta(hours=1)


def utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def body(business, what: str, service: str, day: str, start: str, end: str, code: str) -> str:
    label = business.services[service].label if service in business.services else service
    when = spoken(date.fromisoformat(day), start, end)
    line = f"{business.name}: {label} on {when}"
    line += " is cancelled." if what == "cancelled" else " is booked."
    return f"{line} Visit code: {code}. Reply STOP to opt out."


class _GiveUp(Exception):
    pass


class _Retry(Exception):
    pass


class Texts:
    def __init__(self, desk: Desk, sid: str | None = None, token: str | None = None,
                 sender: str | None = None, client: httpx.AsyncClient | None = None):
        self.desk = desk
        self.sid = os.getenv("TWILIO_ACCOUNT_SID", "") if sid is None else sid
        self.token = os.getenv("TWILIO_AUTH_TOKEN", "") if token is None else token
        self.sender = os.getenv("SMS_FROM", "") if sender is None else sender
        self.on = bool(self.sid and self.token and self.sender)
        desk.text_jobs_on = self.on
        if not self.on:
            return
        self._http = client or httpx.AsyncClient(timeout=10)

    async def run(self) -> None:
        while True:
            try:
                await self.send_jobs()
            except Exception as e:
                log.error("the text messages did not go out: %s", _short(e))
            await asyncio.sleep(2)

    async def close(self) -> None:
        if self.on:
            await self._http.aclose()

    async def send_jobs(self) -> int:
        if not self.on:
            return 0
        db, now = self.desk.db, self.desk.now()
        old, stamp, done = utc(now - OLD_AFTER), utc(now), 0
        db.execute("DELETE FROM text_jobs WHERE made_at < ?", (old,))
        jobs = db.execute("SELECT * FROM text_jobs WHERE next_try <= ? ORDER BY id LIMIT 20",
                          (stamp,)).fetchall()
        for j in jobs:
            try:
                await self._send(j)
            except (_Retry, httpx.ConnectError, httpx.ConnectTimeout) as e:
                tries = j["tries"] + 1
                if tries >= MAX_TRIES:
                    db.execute("DELETE FROM text_jobs WHERE id = ?", (j["id"],))
                    log.warning("text job %d gave up after %d tries: %s", j["id"], tries, _short(e))
                else:
                    db.execute("UPDATE text_jobs SET tries = ?, next_try = ?, error = ? WHERE id = ?",
                               (tries, utc(self.desk.now() + WAIT * tries), _short(e), j["id"]))
                    log.warning("text job %d failed, will try again: %s", j["id"], _short(e))
            except Exception as e:
                db.execute("DELETE FROM text_jobs WHERE id = ?", (j["id"],))
                log.warning("text job %d gave up: %s", j["id"], _short(e))
            else:
                db.execute("DELETE FROM text_jobs WHERE id = ?", (j["id"],))
                done += 1
        return done

    async def _send(self, j) -> None:
        reply = await self._http.post(
            f"{API}/{self.sid}/Messages.json", auth=(self.sid, self.token),
            data={"To": j["phone"], "From": self.sender, "Body": j["body"]})
        if 200 <= reply.status_code < 300:
            return
        if reply.status_code == 429 or reply.status_code >= 500:
            raise _Retry(f"HTTP {reply.status_code}")
        raise _GiveUp(f"HTTP {reply.status_code}")


def _short(e: Exception) -> str:
    return str(e) if isinstance(e, (_GiveUp, _Retry)) else type(e).__name__
