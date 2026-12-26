import asyncio
import json

import anthropic
import httpx
import pytest

import agent.call as call_module
from agent.brain import Brain
from agent.call import CallSession
from fake_model import FakeModel

FIND = ("find_times", {"service": "leak", "zip": "43201"})
BOOK = ("book_visit", {"service": "leak", "time": "2027-01-04 13:00", "name": "Ann Reed",
                       "street": "12 Oak Street", "zip": "43201"})


class Line:
    """Plays Twilio's side of the websocket."""

    def __init__(self, desk, model, phone="+16145550142"):
        self.inbox, self.sent, self.desk = asyncio.Queue(), [], desk
        self.session = CallSession(Brain(desk.b, desk, client=model, model="test"), self._send,
                                   lambda t, c: phone if t == "good" else False)
        self.task = asyncio.create_task(self.session.run(self._messages()))

    async def _send(self, m):
        self.sent.append(m)

    async def _messages(self):
        while (m := await self.inbox.get()) is not None:
            yield m if isinstance(m, str) else json.dumps(m)

    async def setup(self, ticket="good"):
        await self.put({"type": "setup", "callSid": "CA1", "customParameters": {"ticket": ticket}})

    async def put(self, m):
        self.inbox.put_nowait(m)
        await asyncio.sleep(0.01)

    async def say(self, text, wait=True):
        await self.put({"type": "prompt", "voicePrompt": text, "lang": "en-US", "last": True})
        if wait and self.session._task:
            await asyncio.wait([self.session._task], timeout=5)

    async def hang_up(self):
        self.inbox.put_nowait(None)
        await self.task

    @property
    def words(self):
        return "".join(m.get("token", "") for m in self.sent).strip()

    @property
    def end(self):
        return next((json.loads(m["handoffData"]) for m in self.sent if m["type"] == "end"), None)

    def row(self):
        return self.desk.db.execute("SELECT * FROM calls").fetchone()

    def leads(self):
        return self.desk.db.execute("SELECT * FROM leads").fetchall()


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 20))


def test_a_whole_booking(desk):
    async def go():
        model = FakeModel([FIND], ["I have Monday between 1 and 3 PM. Does that work?"],
                          ["One second.", BOOK], ["Anything else?"], [("hang_up", {})])
        line = Line(desk, model)
        await line.setup()
        await line.say("my sink is leaking, 43201")
        await line.say("yes, Ann Reed, 12 Oak Street")
        assert "You're booked. " in line.words and "Your visit code is" in line.words
        assert line.sent[-1] == {"type": "text", "token": "", "last": True}
        await line.say("no thanks")
        assert line.end["reason"] == "done" and line.row()["outcome"] == "booked" and not line.leads()
        await line.hang_up()
        # The history only grows: each request starts with the whole request before it.
        for a, b in zip(model.requests, model.requests[1:]):
            assert b["messages"][:len(a["messages"])] == a["messages"]
        assert model.requests[0]["cache_control"] == {"type": "ephemeral"}
    run(go())


def test_claims_and_prices_the_model_made_up_are_not_spoken(desk):
    async def go():
        line = Line(desk, FakeModel(["That's about $300. You're booked for noon. What is your name?"]))
        await line.setup()
        await line.say("fix my sink")
        assert line.words == ("The technician gives you the exact price before any work starts. "
                              "Nothing is booked yet. What is your name?")
        await line.hang_up()
    run(go())


def test_gas_never_reaches_the_model(desk):
    async def go():
        model = FakeModel()
        line = Line(desk, model)
        await line.setup()
        await line.say("hi, I smell gas in my basement")
        assert line.end["reason"] == "gas" and "911" in line.end["say"] and model.requests == []
        assert line.row()["outcome"] == "gas alarm" and "basement" in line.leads()[0]["what"]
        await line.hang_up()
    run(go())


def test_yes_after_the_gas_question(desk):
    async def go():
        line = Line(desk, FakeModel(["Do you smell gas?"]))
        await line.setup()
        await line.say("my heating is off")
        await line.say("yeah a bit")
        assert line.end["reason"] == "gas"
        await line.hang_up()
    run(go())


def test_interruption_stops_the_model_and_tells_it_what_was_heard(desk):
    async def go():
        model = FakeModel(["Here is a long story. " * 30], ["Sure."], delay=0.004)
        line = Line(desk, model)
        await line.setup()
        await line.say("hello", wait=False)
        await asyncio.sleep(0.15)
        await line.put({"type": "interrupt", "utteranceUntilInterrupt": "Here is a", "durationUntilInterruptMs": 400})
        count = len(line.sent)
        await asyncio.sleep(0.1)
        assert len(line.sent) == count and model.closed == 1
        await line.say("stop, just book it")
        last = model.requests[1]["messages"][-1]["content"]
        assert 'heard only: "Here is a"' in last and last.endswith("stop, just book it")
        await line.hang_up()
    run(go())


def test_interrupting_the_confirmation_keeps_the_booking_and_the_history_whole(desk):
    async def go():
        model = FakeModel([FIND], ["Monday at 1?"], [BOOK], ["So, that is done. " * 40], ["Your visit stands."], delay=0.003)
        line = Line(desk, model)
        await line.setup()
        await line.say("leak, 43201")
        await line.say("yes", wait=False)
        await asyncio.sleep(0.12)
        await line.put({"type": "interrupt", "utteranceUntilInterrupt": "You're"})
        await line.say("wait, did that work?")
        history = model.requests[-1]["messages"]
        for i, m in enumerate(history):
            uses = [c.id for c in m["content"] if getattr(c, "type", "") == "tool_use"] if m["role"] == "assistant" else []
            if uses:
                assert [c["tool_use_id"] for c in history[i + 1]["content"]] == uses
        assert desk.db.execute("SELECT COUNT(*) FROM visits").fetchone()[0] == 1
        await line.hang_up()
        assert line.row()["outcome"] == "booked"
    run(go())


def test_two_prompts_in_a_row_get_one_answer(desk):
    async def go():
        model = FakeModel(["Too late. " * 30], ["Got both."], delay=0.01)
        line = Line(desk, model)
        await line.setup()
        await line.say("my sink", wait=False)
        await line.say("is leaking")
        assert line.words.endswith("Got both.")
        assert [m["role"] for m in model.requests[1]["messages"]] == ["user", "user"]
        await line.hang_up()
    run(go())


def test_bad_tool_input_is_refused_not_run(desk):
    async def go():
        model = FakeModel([("book_visit", {"service": "roof"}), ("drop_tables", {}), ("find_times", {"service": "roof", "zip": "43201"})],
                          ["Sorry?"])
        line = Line(desk, model)
        await line.setup()
        await line.say("x")
        why = [json.loads(r["content"])["why"] for r in model.requests[1]["messages"][-1]["content"]]
        assert "Missing" in why[0] and "no such tool" in why[1] and "must be one of" in why[2]
        await line.hang_up()
    run(go())


def test_broken_json_is_asked_again_and_a_refusal_runs_nothing(desk):
    async def go():
        model = FakeModel(ValueError("bad json"), ["Hello."], {"stop": "refusal", "parts": [FIND]}, ["Back again."])
        line = Line(desk, model)
        await line.setup()
        await line.say("hi")
        await line.say("something odd")
        assert "can't help with that" in line.words and len(model.requests) == 3
        await line.say("ok, my sink")
        assert line.words.endswith("Back again.")
        await line.hang_up()
    run(go())


@pytest.mark.parametrize("hour, reason", [(9, "person"), (20, "call_back")])
def test_model_down_never_means_silence(desk, clock, hour, reason):
    async def go():
        clock.t = clock.t.replace(hour=hour)
        error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://example.com"))
        line = Line(desk, FakeModel(error))
        await line.setup()
        await line.say("my sink is leaking")
        assert line.end["reason"] == reason and line.leads()[0]["what"] == "my sink is leaking"
        await line.hang_up()
    run(go())


@pytest.mark.parametrize("urgent, hour, reason", [("yes", 23, "on_call"), ("no", 9, "person"), ("no", 23, None)])
def test_transfer(desk, clock, urgent, hour, reason):
    async def go():
        clock.t = clock.t.replace(hour=hour)
        line = Line(desk, FakeModel([("transfer_to_person", {"urgent": urgent})], ["The office is closed."]))
        await line.setup()
        await line.say("get me someone")
        assert (line.end or {}).get("reason") == reason
        await line.hang_up()
    run(go())


def test_endless_tool_use_stops(desk):
    async def go():
        line = Line(desk, FakeModel(*[[FIND]] * 10))
        await line.setup()
        await line.say("hm")
        assert line.end["reason"] == "person"
        await line.hang_up()
    run(go())


def test_slow_model_says_one_moment(desk, monkeypatch):
    async def go():
        monkeypatch.setattr(call_module, "FILLER_AFTER", 0.03)
        line = Line(desk, FakeModel(["Hello there now."], delay=0.05))
        await line.setup()
        await line.say("hi")
        assert line.words == "One moment. Hello there now."
        await line.hang_up()
    run(go())


def test_hanging_up_leaves_a_lead_but_silence_does_not(desk):
    async def go():
        line = Line(desk, FakeModel(["What is the ZIP code?"]))
        await line.setup()
        await line.say("toilet is blocked")
        await line.hang_up()
        assert line.row()["outcome"] == "hung up" and line.leads()[0]["phone"] == "+16145550142"
    run(go())


def test_bad_ticket_closes_and_noise_is_ignored(desk):
    async def go():
        line = Line(desk, FakeModel())
        await line.setup("stolen")
        await asyncio.wait_for(line.task, 1)
        assert line.sent == [] and line.row() is None
        line = Line(desk, FakeModel(["Hi."]))
        await line.setup()
        for m in ["not json", "[]", {"type": "info"}, {"type": "prompt", "voicePrompt": " "}]:
            await line.put(m)
        await line.say("hello")
        assert line.words == "Hi."
        await line.put({"type": "dtmf", "digit": "0"})
        assert line.end["reason"] == "person"
        await line.hang_up()
    run(go())


def test_call_length_is_limited(desk, monkeypatch):
    async def go():
        monkeypatch.setattr(call_module, "MAX_MINUTES", 0.002)
        line = Line(desk, FakeModel())
        await line.setup()
        await asyncio.wait_for(line.task, 2)
        assert line.end["reason"] == "person"
    run(go())
