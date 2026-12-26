"""Reads business.toml and answers questions about it. Nothing here depends on the model."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class Service:
    key: str
    label: str
    skill: str
    length: int
    price: int
    price_note: str


@dataclass(frozen=True)
class Technician:
    name: str
    skills: tuple[str, ...]
    days: tuple[str, ...]
    calendar: str = ""  # the id of a Google calendar, if this technician has one


class Business:
    def __init__(self, data: dict):
        self.name: str = data["name"]
        self.zone = ZoneInfo(data["timezone"])
        self.greeting: str = data["greeting"]
        self.chat_greeting: str = data.get("chat_greeting") or (
            f"Hi, this is the automated assistant of {self.name}. This chat is saved so the team can help you. "
            "What's going on?")
        self.office_phone: str = data["office_phone"]
        self.on_call_phone: str = data["on_call_phone"]
        self.office_hours: dict[str, str] = data["office_hours"]
        self.areas = frozenset(data["areas"])
        self.notice_hours: int = data["notice_hours"]
        self.days_ahead: int = data["days_ahead"]
        self.visits_per_phone: int = data["visits_per_phone"]
        self.keep_days: int = data["keep_days"]
        self._windows: dict[str, list[str]] = data["windows"]
        self.services = {k: Service(key=k, **v) for k, v in data["services"].items()}
        self.technicians = [
            Technician(t["name"], tuple(t["skills"]), tuple(t["days"]), t.get("calendar", "")) for t in data["technicians"]
        ]
        self._check()

    @classmethod
    def load(cls, path: str | Path) -> "Business":
        with open(path, "rb") as f:
            return cls(tomllib.load(f))

    def _check(self) -> None:
        """A typing mistake in the file should stop the start, not a caller's booking."""
        skills = {s for t in self.technicians for s in t.skills}
        for s in self.services.values():
            if s.skill not in skills:
                raise ValueError(f"business.toml: no technician has the skill '{s.skill}' ({s.key})")
        used = [*self._windows, *self.office_hours, *(d for t in self.technicians for d in t.days)]
        if wrong := sorted(set(used) - set(DAYS)):
            raise ValueError(f"business.toml: unknown weekday {wrong}")
        for w in [*(w for day in self._windows.values() for w in day), *self.office_hours.values()]:
            if not re.fullmatch(r"\d\d:\d\d-\d\d:\d\d", w):
                raise ValueError(f"business.toml: write a time range as 08:00-10:00, not '{w}'")

    def windows(self, day: date) -> list[tuple[str, str]]:
        return [tuple(w.split("-")) for w in self._windows.get(DAYS[day.weekday()], [])]

    def moment(self, day: date, hhmm: str) -> datetime:
        return datetime.fromisoformat(f"{day} {hhmm}").replace(tzinfo=self.zone)

    def office_open(self, now: datetime) -> bool:
        hours = self.office_hours.get(DAYS[now.weekday()])
        if not hours:
            return False
        start, end = hours.split("-")
        return start <= now.strftime("%H:%M") < end

    @property
    def prices(self) -> frozenset[int]:
        return frozenset(s.price for s in self.services.values())


def clock(hhmm: str) -> str:
    """'13:00' -> '1 PM', '08:30' -> '8:30 AM'"""
    h, m = map(int, hhmm.split(":"))
    minutes = f":{m:02d}" if m else ""
    return f"{h % 12 or 12}{minutes} {'AM' if h < 12 else 'PM'}"


def shown(phone: str) -> str:
    """'+16145550100' -> '(614) 555-0100'"""
    return f"({phone[2:5]}) {phone[5:8]}-{phone[8:]}" if len(phone) == 12 else phone


def spoken(day: date, start: str, end: str) -> str:
    return f"{day:%A}, {day:%B} {day.day}, between {clock(start)} and {clock(end)}"
