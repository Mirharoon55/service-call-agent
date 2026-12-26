import asyncio
import json

import pytest
from fastapi.testclient import TestClient

import agent.chat as chat_module
from agent.app import create_app
from agent.brain import Brain
from agent.chat import Chat, Chats, TooMany
from fake_model import FakeModel
from test_call import run

FIND = ("find_times", {"service": "leak", "zip": "43201"})
BOOK = ("book_visit", {"service": "leak", "time": "2027-01-04 13:00", "name": "Ann Reed",
                       "street": "12 Oak Street", "zip": "43201", "phone": "614 555 0142"})


def brain(desk, *script, **more):
    return Brain(desk.b, desk, client=FakeModel(*script, **more), model="test")


async def say(chat, text):
    chat.say(text)
    return [m async for m in chat.follow(len(chat.lines))]


@pytest.fixture
def web(desk, monkeypatch):
    def start(*script, **settings):
        for k in ("PUBLIC_URL", "TWILIO_AUTH_TOKEN", "OWNER_PASSWORD", "DEMO_PHONE", "GOOGLE_KEY_FILE", "CHAT_SITES"):
            monkeypatch.delenv(k, raising=False)
        for k, v in {"CHAT": "1", **settings}.items():
            monkeypatch.setenv(k, v)
        return TestClient(create_app(desk, brain(desk, *script)))
    return start


def rows(reply):
    return [json.loads(r) for r in reply.text.splitlines()]


def test_a_whole_booking_in_the_chat(web, desk):
    with web([FIND], ["Monday at 1 PM is free."], [BOOK], ["You're booked."], ["Anything else?"],
             OWNER_PASSWORD="pass") as c:
        assert c.get("/chat/lines").json()["lines"][0]["text"] == desk.b.chat_greeting
        first = c.post("/chat/say", data={"text": "my sink leaks, 43201"})
        key = {"X-Chat": first.headers["X-Chat"]}
        assert rows(first)[0]["text"].startswith("Monday") and rows(first)[-1] == {"over": False}
        c.post("/chat/say", data={"text": "1 PM. Ann Reed, 12 Oak Street, 614 555 0142"}, headers=key)
        visit = desk.db.execute("SELECT * FROM visits").fetchone()
        assert (visit["phone"], visit["start"]) == ("+16145550142", "13:00")
        lines = c.get("/chat/lines", headers=key).json()
        assert lines["found"] and [m["who"] for m in lines["lines"]][:3] == ["assistant", "caller", "assistant"]
        assert "Visitor" in c.get("/owner", auth=("x", "pass")).text


def test_looking_costs_nothing_and_leaves_nothing(web, desk):
    with web() as c:
        assert c.get("/chat").status_code == 200 and c.get("/chat.js").status_code == 200
        assert c.get("/chat/lines").json()["found"] is False
    assert desk.db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0


def test_the_limits_of_the_page(web):
    with web(["Hi."], CHATS_PER_HOUR="1") as c:
        assert c.post("/chat/say", data={"text": " "}).status_code == 422
        assert c.post("/chat/say", data={"text": "x" * 1001}).status_code == 422
        assert c.post("/chat/say", data={"text": "hello"}, headers={"X-Chat": "unknown"}).status_code == 404
        assert c.get("/chat/follow", headers={"X-Chat": "unknown"}).status_code == 404
        assert c.post("/chat/say", data={"text": "hello"}).status_code == 200
        assert c.post("/chat/say", data={"text": "hello"}).status_code == 429


def test_only_named_websites_may_show_the_chat(web):
    with web(CHAT_SITES="https://maple.example.com, https://www.maple.example.com") as c:
        rule = c.get("/chat").headers["Content-Security-Policy"]
    assert rule == "frame-ancestors 'self' https://maple.example.com https://www.maple.example.com"


def test_closed_without_the_setting_and_the_sample_site_needs_the_demo(web):
    with web(CHAT="0") as c:
        assert {c.get(p).status_code for p in ("/chat", "/chat.js", "/chat/lines", "/site")} == {404}
    with web() as c:
        assert c.get("/site").status_code == 404
    with web(DEMO_PHONE="1") as c:
        assert "/chat.js" in c.get("/site").text


def test_gas_ends_the_chat_without_the_model(desk):
    async def go():
        chat = Chat(brain(desk))
        got = await say(chat, "I smell gas in the kitchen")
        assert "911" in got[0]["text"] and "(614) 555-0111" in got[0]["text"] and got[-1] == {"over": True}
    run(go())
    assert desk.db.execute("SELECT outcome FROM calls").fetchone()["outcome"] != "open"


def test_a_closed_tab_does_not_stop_a_booking(desk):
    async def go():
        chat = Chat(brain(desk, [FIND], ["Monday at 1 PM is free."], [BOOK], ["You're booked."], delay=0.01))
        await say(chat, "leak, 43201")
        chat.say("1 PM please")  # and nobody reads the answer
        assert chat.busy
        await asyncio.wait_for(chat._task, 5)
    run(go())
    assert desk.db.execute("SELECT COUNT(*) FROM visits").fetchone()[0] == 1


def test_a_second_page_can_follow_the_same_answer(desk):
    async def go():
        chat = Chat(brain(desk, ["One moment please. Which ZIP code is it?"], delay=0.01))
        chat.say("my sink leaks")
        both = await asyncio.gather(*[_all(chat.follow(2)) for _ in range(2)])
        assert both[0] == both[1] and len(both[0]) == 3
    run(go())


async def _all(lines):
    return [m async for m in lines]


def test_model_down_gives_the_office_number(desk):
    import anthropic
    import httpx

    async def go():
        broken = anthropic.APIConnectionError(request=httpx.Request("POST", "http://x"))
        chat = Chat(brain(desk, broken, broken, broken))
        got = await say(chat, "my sink leaks")
        assert "(614) 555-0100" in got[-2]["text"] and got[-1] == {"over": True}
    run(go())


def test_a_chat_is_not_endless(desk, monkeypatch):
    monkeypatch.setattr(chat_module, "MAX_ANSWERS", 1)

    async def go():
        chat = Chat(brain(desk, ["Hi."]))
        assert (await say(chat, "hello"))[-1] == {"over": False}
        assert (await say(chat, "hello"))[-1] == {"over": True}
    run(go())


def test_a_quiet_chat_is_put_away(desk):
    async def go():
        chats = Chats(brain(desk, ["Hi."]))
        key, chat = chats.open("1.2.3.4")
        await say(chat, "call me: 614 555 0142, my sink leaks")
        await chats.tidy()
        assert chats.get(key)
        await chats.tidy(idle_seconds=0)
        assert not chats.get(key)
    run(go())
    assert desk.db.execute("SELECT phone FROM leads").fetchone()["phone"] == "+16145550142"


def test_the_limit_counts_each_address_and_everyone(desk):
    chats = Chats(brain(desk), per_hour=2, per_day=3)
    for who, ok in [("a", True), ("a", True), ("a", False), ("b", True), ("c", False)]:
        if ok:
            chats.open(who)
        else:
            with pytest.raises(TooMany):
                chats.open(who)
