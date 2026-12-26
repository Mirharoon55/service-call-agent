"""The desk: every rule about visits, and the database.

The model can only ask. Each function checks everything again and answers with a dict, so a wrong
idea of the model ends as a refused request and never as a wrong visit in the diary.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable

from .business import Business, Service, spoken

TABLES = """
CREATE TABLE IF NOT EXISTS visits(
  code TEXT PRIMARY KEY, service TEXT NOT NULL, tech TEXT NOT NULL, day TEXT NOT NULL,
  start TEXT NOT NULL, end TEXT NOT NULL, name TEXT NOT NULL, phone TEXT NOT NULL,
  street TEXT NOT NULL, zip TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
  call_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'booked', made_at TEXT NOT NULL);
-- One row per technician and window. The primary key is what makes a double booking impossible.
CREATE TABLE IF NOT EXISTS taken(
  tech TEXT NOT NULL, day TEXT NOT NULL, start TEXT NOT NULL,
  code TEXT NOT NULL REFERENCES visits(code), PRIMARY KEY(tech, day, start));
CREATE TABLE IF NOT EXISTS calls(
  id TEXT PRIMARY KEY, caller TEXT NOT NULL, started TEXT NOT NULL, ended TEXT,
  outcome TEXT NOT NULL DEFAULT 'open', route TEXT NOT NULL DEFAULT '', closing TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS lines(
  call_id TEXT NOT NULL, at TEXT NOT NULL, who TEXT NOT NULL, text TEXT NOT NULL, wait_ms INTEGER);
CREATE TABLE IF NOT EXISTS leads(
  id INTEGER PRIMARY KEY, call_id TEXT NOT NULL, at TEXT NOT NULL, name TEXT NOT NULL,
  phone TEXT NOT NULL, what TEXT NOT NULL, why TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS lines_call ON lines(call_id);
"""

NOT_FOUND = "No open visit matches this phone number and ZIP code. Offer to take a message for the office."


@dataclass
class Caller:
    """What the desk knows about one call. The offered times live here, not in the model's memory."""

    call_id: str
    phone: str | None
    offered: set[tuple[str, str]] = field(default_factory=set)  # (service, "2026-12-28 08:00")
    booked: list[str] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)
    looked_up: bool = False
    message_taken: bool = False
    outside_area: str | None = None


def tidy_phone(raw: str | None) -> str | None:
    """US numbers only: +16145550123, (614) 555-0123 and 614 555 0123 all become +16145550123."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits[0] == "1":
        digits = digits[1:]
    return f"+1{digits}" if len(digits) == 10 and digits[0] not in "01" else None


class Desk:
    def __init__(self, business: Business, path: str = ":memory:", now: Callable[[], datetime] | None = None):
        self.b = business
        self.now = now or (lambda: datetime.now(business.zone))
        # Every statement runs on the event loop, one at a time. The loop may live in another thread than
        # the one that opened the file (it does in the tests), so SQLite's own thread check is off.
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(TABLES)

    # ---------- free times ----------

    def _free(self, service: Service, day: date) -> list[tuple[str, str, list[str], list[str]]]:
        """(start, end, all starts the job takes, free technicians) for one day."""
        windows = self.b.windows(day)
        earliest = self.now() + timedelta(hours=self.b.notice_hours)
        taken = {(r["tech"], r["start"]) for r in
                 self.db.execute("SELECT tech, start FROM taken WHERE day = ?", (day.isoformat(),))}
        weekday = f"{day:%a}".lower()
        out = []
        for i in range(len(windows) - service.length + 1):
            start, end = windows[i]
            if datetime.fromisoformat(f"{day} {start}").replace(tzinfo=self.b.zone) < earliest:
                continue
            starts = [w[0] for w in windows[i:i + service.length]]
            techs = [t.name for t in self.b.technicians
                     if service.skill in t.skills and weekday in t.days
                     and not any((t.name, s) in taken for s in starts)]
            if techs:
                out.append((start, end, starts, techs))
        return out

    def _open_days(self, first: date) -> list[date]:
        today = self.now().date()
        first = max(first, today)
        return [today + timedelta(days=n) for n in range(self.b.days_ahead + 1)
                if today + timedelta(days=n) >= first]

    def find_times(self, caller: Caller, service: str, zip: str, day: str | None = None) -> dict:
        s = self.b.services[service]
        zip = zip.strip()
        if not re.fullmatch(r"\d{5}", zip):
            return {"ok": False, "why": "A ZIP code has 5 digits. Ask for it again."}
        if zip not in self.b.areas:
            caller.outside_area = zip
            return {"ok": False, "why": f"We don't drive to {zip}. Say so, and offer to take a message."}
        first = self.now().date()
        if day:
            try:
                first = date.fromisoformat(day)
            except ValueError:
                return {"ok": False, "why": "Write the day as YYYY-MM-DD."}
            if first < self.now().date():
                return {"ok": False, "why": "That day is in the past."}
        times: list[dict] = []
        for d in self._open_days(first):
            # Two times on one day at most, so the caller hears a real choice.
            for start, end, _, _ in self._free(s, d)[:2]:
                times.append({"time": f"{d} {start}", "say": spoken(d, start, end)})
            if len(times) >= 3:
                break
        times = times[:3]
        if not times:
            return {"ok": False, "why": "Nothing is free in the days we can book. Offer to take a message."}
        caller.offered.update((service, t["time"]) for t in times)
        answer = {"ok": True, "times": times, "price": f"${s.price} {s.price_note}"}
        if day and not times[0]["time"].startswith(day):
            answer["note"] = f"Nothing is free on {day}. These are the next times."
        return answer

    # ---------- visits ----------

    def book_visit(self, caller: Caller, service: str, time: str, name: str, street: str, zip: str,
                   phone: str | None = None, note: str | None = None) -> dict:
        s = self.b.services[service]
        name, street, zip = " ".join(name.split()), " ".join(street.split()), zip.strip()
        number = tidy_phone(phone) if phone else tidy_phone(caller.phone)
        if zip not in self.b.areas:
            return {"ok": False, "why": f"We don't drive to {zip}."}
        if len(name) < 2:
            return {"ok": False, "why": "Ask for the name."}
        if not re.search(r"\d", street) or not re.search(r"[A-Za-z]", street):
            return {"ok": False, "why": "Ask for the house number and the street."}
        if not number:
            return {"ok": False, "why": "Ask for a 10-digit phone number."}
        if (service, time) not in caller.offered:
            return {"ok": False, "why": "That time was not offered in this call. Use find_times first."}

        day = date.fromisoformat(time[:10])
        open_visits = self._open_visits(number)
        for v in open_visits:
            if v["service"] == service and v["day"] == day.isoformat() and v["start"] == time[11:]:
                return {"ok": False, "why": f"This visit is already in the diary, code {v['code']}."}
        if len(open_visits) >= self.b.visits_per_phone:
            return {"ok": False, "why": "This number already has the most visits we take by phone. Take a message."}

        slot = next((f for f in self._free(s, day) if f[0] == time[11:]), None)
        for tech in slot[3] if slot else []:
            start, end, starts, _ = slot
            code = self._write(s, tech, day, start, end, starts, name, number, street, zip, note or "", caller)
            if code:
                caller.booked.append(code)
                when = spoken(day, start, end)
                return {"ok": True, "code": code, "when": when, "technician": tech,
                        "say": f"You're booked. {tech} will come on {when}, to {street}. "
                               f"The price is ${s.price} {s.price_note}. Your visit code is {' '.join(code)}."}
        again = self.find_times(caller, service, zip)
        return {"ok": False, "why": "Someone just took that time. Offer another one.", "times": again.get("times", [])}

    def _write(self, s, tech, day, start, end, starts, name, phone, street, zip, note, caller) -> str | None:
        code = "".join(secrets.choice("23456789") for _ in range(6))
        try:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute(
                "INSERT INTO visits(code,service,tech,day,start,end,name,phone,street,zip,note,call_id,made_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (code, s.key, tech, day.isoformat(), start, end, name[:80], phone, street[:120], zip, note[:300],
                 caller.call_id, self.now().isoformat(timespec="seconds")))
            self.db.executemany("INSERT INTO taken(tech,day,start,code) VALUES(?,?,?,?)",
                                [(tech, day.isoformat(), w, code) for w in starts])
            self.db.execute("COMMIT")
            return code
        except sqlite3.IntegrityError:  # another call took the window a moment ago
            self.db.execute("ROLLBACK")
            return None
        except sqlite3.Error:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def _open_visits(self, phone: str) -> list[sqlite3.Row]:
        now = self.now()
        rows = self.db.execute("SELECT * FROM visits WHERE phone = ? AND status = 'booked' AND day >= ?"
                               " ORDER BY day, start", (phone, now.date().isoformat())).fetchall()
        return [r for r in rows if (r["day"], r["end"]) > (now.date().isoformat(), now.strftime("%H:%M"))]

    def my_visits(self, caller: Caller, zip: str) -> dict:
        """The caller's number AND the ZIP code must fit. A phone number alone can be faked."""
        rows = [r for r in self._open_visits(tidy_phone(caller.phone) or "") if r["zip"] == zip.strip()]
        if not rows:
            return {"ok": False, "why": NOT_FOUND}
        caller.looked_up = True
        return {"ok": True, "visits": [
            {"code": r["code"], "service": self.b.services[r["service"]].label, "technician": r["tech"],
             "when": spoken(date.fromisoformat(r["day"]), r["start"], r["end"])} for r in rows]}

    def cancel_visit(self, caller: Caller, code: str, zip: str) -> dict:
        code = re.sub(r"\D", "", code)
        row = next((r for r in self._open_visits(tidy_phone(caller.phone) or "")
                    if r["zip"] == zip.strip() and r["code"] == code), None)
        if not row:
            return {"ok": False, "why": NOT_FOUND}
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("UPDATE visits SET status = 'cancelled' WHERE code = ?", (code,))
        self.db.execute("DELETE FROM taken WHERE code = ?", (code,))
        self.db.execute("COMMIT")
        caller.cancelled.append(code)
        when = spoken(date.fromisoformat(row["day"]), row["start"], row["end"])
        return {"ok": True, "say": f"Your visit on {when} is cancelled."}

    # ---------- messages, leads, calls ----------

    def take_message(self, caller: Caller, name: str, what: str, phone: str | None = None) -> dict:
        number = tidy_phone(phone) if phone else tidy_phone(caller.phone)
        if not number:
            return {"ok": False, "why": "Ask for a 10-digit phone number."}
        why = f"outside our area ({caller.outside_area})" if caller.outside_area else "message"
        self.add_lead(caller.call_id, name, number, what, why)
        caller.message_taken = True
        return {"ok": True, "say": "I've passed your message on. Someone from the office will call you back."}

    def add_lead(self, call_id: str, name: str, phone: str, what: str, why: str) -> None:
        self.db.execute("INSERT INTO leads(call_id,at,name,phone,what,why) VALUES(?,?,?,?,?,?)",
                        (call_id, self._stamp(), name[:80], phone, what[:500], why))

    def _stamp(self) -> str:
        return self.now().isoformat(timespec="seconds")

    def start_call(self, call_id: str, phone: str | None) -> None:
        self.db.execute("INSERT OR IGNORE INTO calls(id,caller,started) VALUES(?,?,?)",
                        (call_id, phone or "hidden", self._stamp()))

    def line(self, call_id: str, who: str, text: str, wait_ms: int | None = None) -> None:
        self.db.execute("INSERT INTO lines VALUES(?,?,?,?,?)", (call_id, self._stamp(), who, text, wait_ms))

    def end_call(self, caller: Caller, reason: str | None, closing: str = "") -> str:
        """Every call ends with a result. One that leads to nothing becomes a lead for the office."""
        outcome = ("gas alarm" if reason == "gas" else "urgent" if reason == "on_call"
                   else "booked" if caller.booked else "cancelled a visit" if caller.cancelled
                   else "message" if caller.message_taken else "passed to the office" if reason == "person"
                   else "call back" if reason == "call_back" else "question" if reason == "done" else "hung up")
        if outcome in ("gas alarm", "urgent", "passed to the office", "call back", "hung up"):
            said = [r["text"] for r in self.db.execute(
                "SELECT text FROM lines WHERE call_id = ? AND who = 'caller' ORDER BY rowid", (caller.call_id,))]
            if said:
                self.add_lead(caller.call_id, "", caller.phone or "hidden", " / ".join(said), outcome)
        self.db.execute("UPDATE calls SET ended = ?, outcome = ?, route = ?, closing = ? WHERE id = ?",
                        (self._stamp(), outcome, reason or "", closing, caller.call_id))
        return outcome

    def forget_old(self) -> int:
        limit = (self.now() - timedelta(days=self.b.keep_days)).isoformat(timespec="seconds")
        self.db.execute("DELETE FROM lines WHERE at < ?", (limit,))
        self.db.execute("DELETE FROM calls WHERE started < ?", (limit,))
        return self.db.execute("DELETE FROM leads WHERE at < ? AND done = 1", (limit,)).rowcount
