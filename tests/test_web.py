import re

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from agent.app import create_app
from agent.brain import Brain
from fake_model import FakeModel

URL, TOKEN = "https://phone.example.com", "test-token"


@pytest.fixture
def web(desk, monkeypatch):
    for k, v in {"PUBLIC_URL": URL, "TWILIO_AUTH_TOKEN": TOKEN, "OWNER_PASSWORD": "pass", "DEMO_PHONE": "1",
                 "DEMO_CALLS": "2"}.items():
        monkeypatch.setenv(k, v)
    model = FakeModel(["What is your <b>ZIP</b> code?"], ["Hi."])
    with TestClient(create_app(desk, Brain(desk.b, desk, client=model, model="test"))) as c:
        yield c


def twilio(web, path, sign=True, **form):
    form = {"CallSid": "CA1", "From": "+16145550142", **form}
    signature = RequestValidator(TOKEN).compute_signature(URL + path, form) if sign else "wrong"
    return web.post(path, data=form, headers={"X-Twilio-Signature": signature})


def setup(ws, ticket, call_id="CA1"):
    ws.send_json({"type": "setup", "callSid": call_id, "customParameters": {"ticket": ticket}})


def test_a_real_call_from_start_to_end(web):
    xml = twilio(web, "/voice/incoming").text
    assert 'url="wss://phone.example.com/voice/relay"' in xml and 'action="https://phone.example.com/voice/ended"' in xml
    ticket = re.search(r'name="ticket" value="([^"]+)"', xml)[1]
    with web.websocket_connect("/voice/relay") as ws:
        setup(ws, ticket)
        ws.send_json({"type": "prompt", "voicePrompt": "I smell gas", "last": True})
        assert ws.receive_json()["type"] == "end"
    xml = twilio(web, "/voice/ended").text
    assert "call 911" in xml and "+16145550111" in xml
    assert "Stay outside" in twilio(web, "/voice/dialed", DialCallStatus="no-answer").text
    assert "<Say>" not in twilio(web, "/voice/dialed", DialCallStatus="completed").text
    with web.websocket_connect("/voice/relay") as ws:  # a ticket works once
        setup(ws, ticket)
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_wrong_signature_and_foreign_ticket(web):
    assert twilio(web, "/voice/incoming", sign=False).status_code == 403
    ticket = re.search(r'value="([^"]+)"', twilio(web, "/voice/incoming").text)[1]
    with web.websocket_connect("/voice/relay") as ws:
        setup(ws, ticket, "CA2")
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


@pytest.mark.parametrize("hour, word", [(9, "+16145550100"), (22, "call you back")])
def test_broken_connection_still_helps_the_caller(web, clock, hour, word):
    clock.t = clock.t.replace(hour=hour)
    assert word in twilio(web, "/voice/ended").text


def test_owner_page(web, desk):
    assert web.get("/owner").status_code == 401
    assert web.get("/owner", auth=("x", "no")).status_code == 401
    c = web.post("/phone/start", data={"number": "614 555 0142"}).json()
    with web.websocket_connect("/voice/relay") as ws:
        setup(ws, c["ticket"], c["callSid"])
        ws.send_json({"type": "prompt", "voicePrompt": "<script>alert(1)</script> sink", "last": True})
        while not ws.receive_json()["last"]:
            pass
    page = web.get("/owner", auth=("x", "pass")).text
    assert "<script>" not in page and "&lt;script&gt;" in page and "(614) 555-0142" in page
    lead = desk.db.execute("SELECT id FROM leads").fetchone()["id"]
    path = f"/owner/leads/{lead}/done"
    assert web.post(path, auth=("x", "pass"), headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert web.post(path, auth=("x", "pass"), follow_redirects=False).status_code == 303
    assert "Nobody is waiting" in web.get("/owner", auth=("x", "pass")).text


def test_demo_has_a_limit(web):
    assert [web.post("/phone/start").status_code for _ in range(3)] == [200, 200, 429]


def test_without_settings_the_doors_stay_shut(desk, monkeypatch):
    for k in ("PUBLIC_URL", "TWILIO_AUTH_TOKEN", "OWNER_PASSWORD", "DEMO_PHONE"):
        monkeypatch.delenv(k, raising=False)
    with TestClient(create_app(desk, Brain(desk.b, desk, client=FakeModel(), model="test"))) as c:
        assert c.post("/voice/incoming", data={"CallSid": "x"}).status_code == 503
        assert c.get("/owner", auth=("x", "")).status_code == 401
        assert c.post("/phone/start").status_code == 404 and c.get("/").status_code == 404
