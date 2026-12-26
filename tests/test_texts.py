import logging
from datetime import timedelta
from urllib.parse import parse_qs

import httpx

from agent.desk import Caller, Desk
from agent.texts import Texts
from test_call import run

SETTINGS = ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "SMS_FROM")


class Twilio:
    def __init__(self, *statuses):
        self.statuses, self.requests, self.down = list(statuses), [], 0

    async def __call__(self, r: httpx.Request) -> httpx.Response:
        self.requests.append(r)
        if self.down:
            self.down -= 1
            raise httpx.ConnectError("no network")
        code = self.statuses.pop(0) if self.statuses else 201
        return httpx.Response(code, json={"sid": "SM1"})


def sender(desk, tw, sid="AC123", token="token-secret", from_number="+16145550199"):
    client = httpx.AsyncClient(transport=httpx.MockTransport(tw))
    return Texts(desk, sid, token, from_number, client)


def form(r: httpx.Request) -> dict:
    return {k: v[0] for k, v in parse_qs(r.content.decode()).items()}


def book(desk, caller, service="leak", time="2027-01-04 13:00"):
    desk.find_times(caller, service, "43201")
    return desk.book_visit(caller, service, time, "Ann Reed", "12 Oak Street", "43201")


def jobs(desk) -> int:
    return desk.db.execute("SELECT COUNT(*) FROM text_jobs").fetchone()[0]


def test_off_by_default(desk, caller, monkeypatch):
    for k in SETTINGS:
        monkeypatch.delenv(k, raising=False)
    tw = Twilio()
    texts = Texts(desk, client=httpx.AsyncClient(transport=httpx.MockTransport(tw)))
    assert not texts.on
    assert book(desk, caller)["ok"]
    assert jobs(desk) == 0
    run(texts.send_jobs())
    assert tw.requests == []


def test_a_booking_sends_one_text(desk, caller, business):
    tw = Twilio()
    texts = sender(desk, tw)
    got = book(desk, caller)
    assert got["ok"]
    assert run(texts.send_jobs()) == 1
    assert len(tw.requests) == 1 and jobs(desk) == 0
    r = tw.requests[0]
    assert r.method == "POST" and r.url.path == "/2010-04-01/Accounts/AC123/Messages.json"
    assert r.headers["Authorization"].startswith("Basic ")
    data = form(r)
    assert data["To"] == "+16145550142" and data["From"] == "+16145550199"
    text = data["Body"]
    assert business.name in text and "leak or broken pipe" in text
    assert "Monday, January 4, between 1 PM and 3 PM" in text
    assert got["code"] in text and "Reply STOP to opt out." in text
    assert "12 Oak Street" not in text and "Oak" not in text


def test_a_cancellation_sends_one_text(desk, caller):
    tw = Twilio()
    texts = sender(desk, tw)
    code = book(desk, caller)["code"]
    run(texts.send_jobs())
    tw.requests.clear()
    assert desk.cancel_visit(caller, code, "43201")["ok"]
    assert run(texts.send_jobs()) == 1
    assert len(tw.requests) == 1 and jobs(desk) == 0
    text = form(tw.requests[0])["Body"]
    assert "cancelled" in text and "leak or broken pipe" in text
    assert "Monday, January 4, between 1 PM and 3 PM" in text
    assert code in text and "Reply STOP to opt out." in text and "12 Oak Street" not in text


def test_a_chat_booking_sends_no_text(desk):
    tw = Twilio()
    texts = sender(desk, tw)
    visitor = Caller("web-1", None, web=True)
    desk.find_times(visitor, "leak", "43201")
    got = desk.book_visit(visitor, "leak", "2027-01-04 13:00", "Ann Reed", "12 Oak Street",
                          "43201", phone="614 555 0142")
    assert got["ok"] and jobs(desk) == 0
    run(texts.send_jobs())
    assert tw.requests == []
    phone_caller = Caller("CB", "+16145550142")
    assert desk.cancel_visit(phone_caller, got["code"], "43201")["ok"]
    assert jobs(desk) == 0
    run(texts.send_jobs())
    assert tw.requests == []


def test_a_500_is_tried_again(desk, caller, clock):
    tw = Twilio(500, 500, 201)
    texts = sender(desk, tw)
    book(desk, caller)
    assert run(texts.send_jobs()) == 0 and len(tw.requests) == 1 and jobs(desk) == 1
    assert run(texts.send_jobs()) == 0 and len(tw.requests) == 1  # not at once
    clock.t += timedelta(seconds=30)
    assert run(texts.send_jobs()) == 0 and len(tw.requests) == 2 and jobs(desk) == 1
    clock.t += timedelta(seconds=60)
    assert run(texts.send_jobs()) == 1 and len(tw.requests) == 3 and jobs(desk) == 0


def test_a_connection_error_is_tried_again(desk, caller, clock):
    tw = Twilio(201)
    tw.down = 1
    texts = sender(desk, tw)
    book(desk, caller)
    assert run(texts.send_jobs()) == 0 and len(tw.requests) == 1 and jobs(desk) == 1
    clock.t += timedelta(seconds=30)
    assert run(texts.send_jobs()) == 1 and len(tw.requests) == 2 and jobs(desk) == 0


def test_it_gives_up_after_three_tries(desk, caller, clock):
    tw = Twilio(500, 500, 500, 201)
    texts = sender(desk, tw)
    book(desk, caller)
    for _ in range(4):
        run(texts.send_jobs())
        clock.t += timedelta(minutes=2)
    assert len(tw.requests) == 3 and jobs(desk) == 0


def test_a_timeout_is_not_sent_again(desk, caller, clock):
    seen = []

    async def slow(r):
        seen.append(r)
        raise httpx.ReadTimeout("no answer")

    texts = sender(desk, slow)
    book(desk, caller)
    run(texts.send_jobs())
    clock.t += timedelta(minutes=2)
    run(texts.send_jobs())
    assert len(seen) == 1 and jobs(desk) == 0


def test_a_dictated_number_gets_no_text(desk, caller):
    sender(desk, Twilio())
    desk.find_times(caller, "leak", "43201")
    assert desk.book_visit(caller, "leak", "2027-01-04 13:00", "Ann Reed", "12 Oak Street", "43201",
                           phone="614 555 0177")["ok"]
    assert jobs(desk) == 0


def test_a_cancellation_replaces_the_waiting_text(desk, caller, clock):
    tw = Twilio(500)
    texts = sender(desk, tw)
    code = book(desk, caller)["code"]
    run(texts.send_jobs())
    assert desk.cancel_visit(caller, code, "43201")["ok"]
    clock.t += timedelta(minutes=2)
    assert run(texts.send_jobs()) == 1 and jobs(desk) == 0
    assert "cancelled" in form(tw.requests[-1])["Body"] and len(tw.requests) == 2


def test_a_400_is_not_tried_again(desk, caller):
    tw = Twilio(400, 201)
    texts = sender(desk, tw)
    book(desk, caller)
    run(texts.send_jobs())
    assert len(tw.requests) == 1 and jobs(desk) == 0
    run(texts.send_jobs())
    assert len(tw.requests) == 1


def test_an_old_job_is_not_sent(desk, caller, clock):
    tw = Twilio()
    texts = sender(desk, tw)
    book(desk, caller)
    clock.t += timedelta(hours=1, seconds=1)
    assert run(texts.send_jobs()) == 0
    assert tw.requests == [] and jobs(desk) == 0


def test_no_second_text_after_a_restart(business, clock, tmp_path):
    path, tw = str(tmp_path / "texts.db"), Twilio()
    first = Desk(business, path, clock)
    texts = sender(first, tw)
    assert book(first, Caller("CA1", "+16145550142"))["ok"]
    assert run(texts.send_jobs()) == 1
    run(texts.close())
    second = Desk(business, path, clock)
    texts = sender(second, tw)
    assert run(texts.send_jobs()) == 0
    assert len(tw.requests) == 1
    run(texts.close())


def test_forget_old_deletes_text_jobs(desk, caller, clock):
    texts = sender(desk, Twilio())
    book(desk, caller)
    assert jobs(desk) == 1 and texts.on
    clock.t += timedelta(days=91)
    desk.forget_old()
    assert jobs(desk) == 0


def test_nothing_private_in_the_log(desk, caller, caplog, clock):
    caplog.set_level(logging.DEBUG, logger="agent")
    tw = Twilio(500, 400)
    texts = sender(desk, tw, token="very-secret-token")
    book(desk, caller)
    text = desk.db.execute("SELECT body FROM text_jobs").fetchone()["body"]
    run(texts.send_jobs())
    clock.t += timedelta(seconds=30)
    run(texts.send_jobs())
    assert len(tw.requests) == 2
    logged = caplog.text
    assert "16145550142" not in logged and "very-secret-token" not in logged
    assert text not in logged and "Reply STOP to opt out." not in logged
    assert "12 Oak Street" not in logged
