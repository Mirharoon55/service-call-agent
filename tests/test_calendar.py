import asyncio
import json
from datetime import datetime, timedelta

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent.app import create_app
from agent.brain import Brain
from agent.desk import Caller, Desk
from agent.google_calendar import SCOPES, TOKEN_URL, Calendars
from fake_model import FakeModel
from fastapi.testclient import TestClient
from test_call import run

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ID = "dana@group.calendar.google.com"


class Google:
    """Plays the three Google addresses we use."""

    def __init__(self):
        self.events, self.busy, self.asked, self.tokens = {}, [], [], 0
        self.down = self.unshared = False
        self.lose_answer = 0

    async def __call__(self, r: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("no network")
        if str(r.url) == TOKEN_URL:
            note = dict(httpx.QueryParams(r.content.decode()))["assertion"]
            claims = jwt.decode(note, KEY.public_key(), algorithms=["RS256"], audience=TOKEN_URL)
            assert claims["iss"] == "agent@example.iam.gserviceaccount.com" and claims["scope"] == SCOPES
            self.tokens += 1
            return httpx.Response(200, json={"access_token": f"t{self.tokens}", "expires_in": 3600})
        if r.headers["Authorization"] != f"Bearer t{self.tokens}":
            return httpx.Response(401)
        path = r.url.path.removeprefix("/calendar/v3")
        self.asked.append((r.method, path))
        if path == "/freeBusy":
            one = {"errors": [{"reason": "notFound"}], "busy": []} if self.unshared else {"busy": self.busy}
            return httpx.Response(200, json={"calendars": {i["id"]: one for i in json.loads(r.content)["items"]}})
        assert path.startswith(f"/calendars/{ID}/events")
        if r.method == "DELETE":
            return httpx.Response(204 if self.events.pop(path.rsplit("/", 1)[1], None) else 410)
        event = json.loads(r.content)
        if event["id"] in self.events:
            return httpx.Response(409)
        self.events[event["id"]] = event
        if self.lose_answer:
            self.lose_answer -= 1
            raise httpx.ReadTimeout("too slow")
        return httpx.Response(200, json=event)


@pytest.fixture
def key_file(tmp_path):
    pem = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    file = tmp_path / "key.json"
    file.write_text(json.dumps({"client_email": "agent@example.iam.gserviceaccount.com", "private_key": pem}))
    return str(file)


@pytest.fixture
def google():
    return Google()


@pytest.fixture
def desk(business, clock):
    for t in business.technicians:
        object.__setattr__(t, "calendar", ID if t.name == "Dana" else "")
    return Desk(business, now=clock)


@pytest.fixture
def calendars(desk, key_file, google):
    return Calendars(desk, key_file, httpx.AsyncClient(transport=httpx.MockTransport(google)))


def book(desk, caller, start, service="leak", n=0):
    desk.find_times(caller, service, "43201")
    return desk.book_visit(caller, service, f"2027-01-04 {start}", f"Ann Reed{n}", "12 Oak Street", "43201")


def dana(desk, start="13:00"):
    """Books until Dana has the job, because only Dana has a calendar here."""
    for n in range(5):
        got = book(desk, Caller(f"CA{n}", f"+1614555014{n}"), start, n=n)
        assert got["ok"], got
        row = desk.db.execute("SELECT * FROM visits WHERE code = ?", (got["code"],)).fetchone()
        if row["tech"] == "Dana":
            return row, Caller("CB", row["phone"])
    raise AssertionError("Dana got no job")


def jobs(desk):
    return [tuple(r) for r in desk.db.execute("SELECT what, tries FROM calendar_jobs ORDER BY id")]


def test_a_visit_appears_and_goes_away_again(desk, calendars, google):
    visit, caller = dana(desk)
    assert run(calendars.write_jobs()) == 1
    event = next(iter(google.events.values()))
    assert event["start"] == {"dateTime": "2027-01-04T13:00:00", "timeZone": "America/New_York"}
    assert event["end"]["dateTime"] == "2027-01-04T15:00:00"
    assert "12 Oak Street" in event["location"] and visit["code"] in event["description"]
    assert desk.cancel_visit(caller, visit["code"], "43201")["ok"]
    run(calendars.write_jobs())
    assert not google.events and not jobs(desk)


def test_a_long_job_fills_both_windows(desk, calendars, google):
    for n in range(5):
        book(desk, Caller(f"CA{n}", f"+1614555014{n}"), "13:00", "water_heater", n)
    run(calendars.write_jobs())
    assert [e["end"]["dateTime"] for e in google.events.values()] == ["2027-01-04T17:00:00"]


def test_google_down_costs_no_visit_and_no_order(desk, calendars, google, clock):
    visit, caller = dana(desk)
    google.down = True
    run(calendars.write_jobs())
    desk.cancel_visit(caller, visit["code"], "43201")
    assert jobs(desk) == [("add", 1), ("remove", 0)]
    google.down = False
    run(calendars.write_jobs())  # too early for the first, and the second waits for it
    assert jobs(desk) == [("add", 1), ("remove", 0)]
    clock.t += timedelta(seconds=30)
    run(calendars.write_jobs())
    run(calendars.write_jobs())
    assert not google.events and not jobs(desk) and [m for m, _ in google.asked] == ["POST", "DELETE"]


def test_a_lost_answer_makes_no_second_entry(desk, calendars, google, clock):
    dana(desk)
    google.lose_answer = 1
    run(calendars.write_jobs())
    clock.t += timedelta(seconds=30)
    run(calendars.write_jobs())
    assert len(google.events) == 1 and not jobs(desk)


def test_entries_in_the_calendar_block_times(desk, calendars, google, business):
    before = desk.db.execute("SELECT COUNT(*) FROM busy").fetchone()[0]
    google.busy = [{"start": "2027-01-04T19:30:00Z", "end": "2027-01-04T20:00:00Z"}]  # 14:30 to 15:00 in New York
    run(calendars.read_busy())
    names = set()
    while (got := book(desk, Caller(f"CA{len(names)}", f"+1614555014{len(names)}"), "13:00", n=len(names)))["ok"]:
        names.add(desk.db.execute("SELECT tech FROM visits WHERE code = ?", (got["code"],)).fetchone()["tech"])
    plumbers = {t.name for t in business.technicians if "plumbing" in t.skills}
    assert before == 0 and names == plumbers - {"Dana"}


def test_an_unreadable_calendar_keeps_what_we_knew_and_says_so(desk, calendars, google, clock):
    google.busy = [{"start": "2027-01-04T19:30:00Z", "end": "2027-01-04T20:00:00Z"}]
    run(calendars.read_busy())
    google.unshared = True
    run(calendars.read_busy())
    assert desk.db.execute("SELECT COUNT(*) FROM busy").fetchone()[0] == 1 and not calendars.trouble()
    calendars._seen["Dana"] -= 601
    dana(desk, "15:00")
    clock.t += timedelta(minutes=11)
    assert "Dana can't be read" in calendars.trouble() and "1 change is not in Google Calendar" in calendars.trouble()


def test_an_old_pass_is_renewed(desk, calendars, google):
    run(calendars.read_busy())
    google.tokens = 7  # Google no longer knows our pass
    with pytest.raises(httpx.HTTPStatusError):
        run(calendars.read_busy())
    run(calendars.read_busy())
    assert google.tokens == 8


def test_half_a_setup_stops_the_start(business, desk, key_file, clock):
    with pytest.raises(ValueError, match="GOOGLE_KEY_FILE"):
        Calendars(desk, "")
    for t in business.technicians:
        object.__setattr__(t, "calendar", "")
    with pytest.raises(ValueError, match="GOOGLE_KEY_FILE"):
        Calendars(Desk(business, now=clock), key_file)
    assert not Calendars(Desk(business, now=clock)).on


@pytest.mark.parametrize("down", [False, True])
def test_the_server_works_with_and_without_google(desk, key_file, google, monkeypatch, down):
    google.down, google.busy = down, [{"start": "2027-01-04T19:30:00Z", "end": "2027-01-04T20:00:00Z"}]
    monkeypatch.setenv("GOOGLE_KEY_FILE", key_file)
    monkeypatch.setenv("CHAT", "1")
    client = httpx.AsyncClient(transport=httpx.MockTransport(google))
    with TestClient(create_app(desk, Brain(desk.b, desk, client=FakeModel(), model="test"), client)) as c:
        assert c.get("/chat").status_code == 200
        assert desk.db.execute("SELECT COUNT(*) FROM busy").fetchone()[0] == (0 if down else 1)
