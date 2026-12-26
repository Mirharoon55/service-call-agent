"""Each technician can have a Google calendar. Visits go into it, and what is already in it blocks our times.

The diary in the database stays the one place that decides. This file runs beside it:
- Every 30 seconds it asks Google when each technician is busy and keeps the answer in the table 'busy'.
- It works through the table 'calendar_jobs', which is written together with the visit. When Google can't be
  reached, the job waits and is tried again, and the booking stands.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import date, datetime, timedelta
from urllib.parse import quote

import httpx
import jwt

from .business import shown
from .desk import Desk, utc

log = logging.getLogger("agent")

API = "https://www.googleapis.com/calendar/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPES = "https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/calendar.freebusy"
LOOK_EVERY = 30     # seconds
LONGEST_WAIT = 900  # seconds between two tries of the same job
WARN_AFTER = 600    # seconds until the owner's page says that something is wrong


class Calendars:
    def __init__(self, desk: Desk, key_file: str = "", client: httpx.AsyncClient | None = None):
        self.desk = desk
        self.ids = {t.name: t.calendar for t in desk.b.technicians if t.calendar}
        self.on = bool(self.ids)
        if self.on != bool(key_file):  # half a setup would double-book without a word
            raise ValueError("For Google Calendar set both: GOOGLE_KEY_FILE, and 'calendar' for a technician in "
                             "business.toml.")
        if not self.on:
            return
        with open(key_file, encoding="utf-8") as f:
            key = json.load(f)
        self._email, self._secret = key["client_email"], key["private_key"]
        self._http = client or httpx.AsyncClient(timeout=10)
        self._token, self._token_ends = "", 0.0
        self._seen = {tech: time.monotonic() for tech in self.ids}  # the last good answer per technician

    # ---------- the loop ----------

    async def first_look(self) -> None:
        """Before the first caller. If it fails we start anyway, with the busy times of the last run."""
        try:
            await self.read_busy()
        except Exception as e:
            log.error("the calendars did not answer at the start: %s", _short(e))

    async def run(self) -> None:
        next_look = 0.0
        while True:
            try:
                changed = await self.write_jobs()
                if changed or time.monotonic() >= next_look:
                    next_look = time.monotonic() + LOOK_EVERY
                    await self.read_busy()
            except Exception as e:  # the next round tries again
                log.error("the calendars did not answer: %s", _short(e))
            await asyncio.sleep(2)

    async def close(self) -> None:
        if self.on:
            await self._http.aclose()

    def trouble(self) -> str:
        """One sentence for the owner's page, or nothing."""
        if not self.on:
            return ""
        late = utc(self.desk.now() - timedelta(seconds=WARN_AFTER))
        waiting = self.desk.db.execute("SELECT COUNT(*) n FROM calendar_jobs WHERE made_at < ?", (late,)).fetchone()["n"]
        silent = [t for t, at in self._seen.items() if time.monotonic() - at > WARN_AFTER]
        parts = []
        if silent:
            parts.append(f"The Google calendar of {', '.join(silent)} can't be read, so new entries in it don't block "
                         "times. Is it shared with the service account?")
        if waiting:
            parts.append(f"{waiting} change{'s are' if waiting > 1 else ' is'} not in Google Calendar yet. "
                         "The diary below is right.")
        return " ".join(parts)

    # ---------- Google -> us ----------

    async def read_busy(self) -> None:
        now = self.desk.now()
        reply = await self._call("POST", "/freeBusy", json={
            "timeMin": utc(now), "timeMax": utc(now + timedelta(days=self.desk.b.days_ahead + 2)),
            "items": [{"id": c} for c in dict.fromkeys(self.ids.values())]})
        answers = reply.json()["calendars"]
        for tech, calendar in self.ids.items():
            found = answers.get(calendar, {"errors": [{"reason": "missing"}]})
            if found.get("errors"):  # keep what we knew: an empty answer would open every time
                log.error("the calendar of %s can't be read: %s", tech, found["errors"][0].get("reason"))
                continue
            rows = [(tech, utc(datetime.fromisoformat(b["start"])), utc(datetime.fromisoformat(b["end"])))
                    for b in found.get("busy", [])]
            db = self.desk.db
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM busy WHERE tech = ?", (tech,))
            db.executemany("INSERT INTO busy VALUES(?,?,?)", rows)
            db.execute("COMMIT")
            self._seen[tech] = time.monotonic()

    # ---------- us -> Google ----------

    async def write_jobs(self) -> int:
        """Does every job that is due. A visit's jobs keep their order: first 'add', then 'remove'."""
        db, done = self.desk.db, 0
        jobs = db.execute(
            "SELECT v.*, v.made_at AS visit_made, j.id AS job, j.what, j.tries FROM calendar_jobs j JOIN visits v USING(code) WHERE j.next_try <= ?"
            " AND NOT EXISTS(SELECT 1 FROM calendar_jobs e WHERE e.code = j.code AND e.id < j.id)"
            " ORDER BY j.id LIMIT 20", (utc(self.desk.now()),)).fetchall()
        for j in jobs:
            try:
                await self._write(j)
            except Exception as e:
                wait = min(5 * 2 ** min(j["tries"], 10), LONGEST_WAIT)
                db.execute("UPDATE calendar_jobs SET tries = tries + 1, next_try = ?, error = ? WHERE id = ?",
                           (utc(self.desk.now() + timedelta(seconds=wait)), _short(e), j["job"]))
                log.error("visit %s is not in the calendar yet, next try in %d s: %s", j["code"], wait, _short(e))
            else:
                db.execute("DELETE FROM calendar_jobs WHERE id = ?", (j["job"],))
                done += 1
        return done

    async def _write(self, j) -> None:
        calendar = self.ids.get(j["tech"])
        if not calendar:  # the technician's calendar was taken out of business.toml
            return
        events = f"/calendars/{quote(calendar, safe='')}/events"
        # We choose the id ourselves. If an answer gets lost and we send the visit again, Google says 409
        # and no second entry appears.
        event_id = f"visit{j['code']}" + "".join(c for c in j["visit_made"] if c.isdigit())[:14]
        if j["what"] == "remove":
            await self._call("DELETE", f"{events}/{event_id}", fine=(404, 410))
            return
        b, day = self.desk.b, date.fromisoformat(j["day"])
        ends = dict(b.windows(day))
        last = self.desk.db.execute("SELECT MAX(start) s FROM taken WHERE code = ?", (j["code"],)).fetchone()["s"]
        end = ends.get(last, j["end"])  # a long job takes more windows than the one the customer was told
        note = f"\nNote: {j['note']}" if j["note"] else ""
        await self._call("POST", events, fine=(409,), json={
            "id": event_id,
            "summary": f"{b.services[j['service']].label.capitalize()}: {j['name']}" if j["service"] in b.services
                       else j["name"],
            "location": f"{j['street']}, {j['zip']}",
            "description": f"Phone: {shown(j['phone'])}\nVisit code: {j['code']}{note}",
            "start": {"dateTime": f"{day}T{j['start']}:00", "timeZone": b.zone.key},
            "end": {"dateTime": f"{day}T{end}:00", "timeZone": b.zone.key}})

    # ---------- the connection ----------

    async def _call(self, method: str, path: str, fine: tuple[int, ...] = (), **more) -> httpx.Response:
        reply = await self._http.request(method, API + path, headers={"Authorization": f"Bearer {await self._key()}"},
                                         **more)
        if reply.status_code == 401:
            self._token = ""  # get a new one next time
        if reply.status_code not in fine:
            reply.raise_for_status()
        return reply

    async def _key(self) -> str:
        """A service account signs a short note with its private key and gets a pass for one hour."""
        if not self._token or time.time() > self._token_ends:
            now = int(time.time())
            note = jwt.encode({"iss": self._email, "scope": SCOPES, "aud": TOKEN_URL, "iat": now, "exp": now + 3600},
                              self._secret, algorithm="RS256")
            reply = await self._http.post(TOKEN_URL, data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": note})
            reply.raise_for_status()
            answer = reply.json()
            self._token, self._token_ends = answer["access_token"], now + answer["expires_in"] - 120
        return self._token


def _short(e: Exception) -> str:
    """For the log: what went wrong, without the calendar's address, which is often a person's e-mail."""
    return f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) else type(e).__name__
