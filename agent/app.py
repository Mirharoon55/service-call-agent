"""The web side: Twilio's requests, the websocket, the website chat, the owner's page and the browser phone."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import httpx
from fastapi import Depends, FastAPI, Form, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import Connect, VoiceResponse

from .brain import Brain
from .business import Business
from .call import CallSession
from .chat import MAX_TEXT, Chats, TooMany
from .desk import Desk, tidy_phone
from .google_calendar import Calendars
from .owner import owner_page
from .texts import Texts

ROOT = Path(__file__).resolve().parent.parent
TICKET_SECONDS = 60


class Tickets:
    """A one-time ticket ties the websocket to a call we have already checked.

    Twilio signs its normal requests, and we check that signature. The ticket goes out in our signed-for
    answer and comes back in the first websocket message, so nobody else can open a conversation.
    """

    def __init__(self) -> None:
        self._open: dict[str, tuple[str, str | None, float]] = {}

    def give(self, call_id: str, phone: str | None) -> str:
        now = time.monotonic()
        self._open = {t: v for t, v in self._open.items() if v[2] > now}
        ticket = secrets.token_urlsafe(24)
        self._open[ticket] = (call_id, phone, now + TICKET_SECONDS)
        return ticket

    def claim(self, ticket: str, call_id: str) -> str | None | bool:
        found = self._open.pop(ticket, None)
        if not found or found[0] != call_id or found[2] < time.monotonic():
            return False
        return found[1]


def create_app(desk: Desk | None = None, brain: Brain | None = None,
               google: httpx.AsyncClient | None = None, texts: httpx.AsyncClient | None = None) -> FastAPI:
    business = desk.b if desk else Business.load(os.getenv("BUSINESS_FILE", ROOT / "business.toml"))
    desk = desk or Desk(business, os.getenv("DATABASE", "calls.db"))
    tickets = Tickets()
    public_url = os.getenv("PUBLIC_URL", "").rstrip("/")
    token = os.getenv("TWILIO_AUTH_TOKEN", "")
    owner_password = os.getenv("OWNER_PASSWORD", "")
    demo_phone = os.getenv("DEMO_PHONE") == "1"
    demo_left = {"calls": int(os.getenv("DEMO_CALLS", "50"))}

    chat_on = os.getenv("CHAT") == "1"
    # The websites that may show the chat in a frame, separated by spaces.
    chat_sites = " ".join(["'self'", *os.getenv("CHAT_SITES", "").replace(",", " ").split()])
    calendars = Calendars(desk, os.getenv("GOOGLE_KEY_FILE", ""), google)
    sms = Texts(desk, client=texts)
    chats: Chats | None = None

    @asynccontextmanager
    async def life(_: FastAPI):
        nonlocal brain, chats
        brain = brain or Brain(business, desk)
        chats = Chats(brain, int(os.getenv("CHATS_PER_HOUR", "6")), int(os.getenv("CHATS_PER_DAY", "200")))
        desk.forget_old()
        jobs = [asyncio.create_task(chats.tidy_forever())]
        if calendars.on:
            await calendars.first_look()
            jobs.append(asyncio.create_task(calendars.run()))
        if sms.on:
            jobs.append(asyncio.create_task(sms.run()))
        yield
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await chats.close()
        await calendars.close()
        await sms.close()

    app = FastAPI(title=f"Phone agent of {business.name}", lifespan=life, docs_url=None, redoc_url=None,
                  openapi_url=None)

    # ---------- Twilio ----------

    async def twilio_form(request: Request) -> dict[str, str]:
        if not (token and public_url):
            raise HTTPException(503, "Set PUBLIC_URL and TWILIO_AUTH_TOKEN to take real calls.")
        form = {k: str(v) for k, v in (await request.form()).items()}
        # The signature covers the address Twilio called, which is not the one we see behind a proxy.
        url = public_url + request.url.path
        if not RequestValidator(token).validate(url, form, request.headers.get("X-Twilio-Signature", "")):
            raise HTTPException(403, "The signature is wrong.")
        return form

    def twiml(v: VoiceResponse) -> Response:
        return Response(str(v), media_type="text/xml")

    @app.post("/voice/incoming")
    async def incoming(form: dict = Depends(twilio_form)) -> Response:
        ticket = tickets.give(form["CallSid"], tidy_phone(form.get("From")))
        connect = Connect(action=f"{public_url}/voice/ended")
        relay = connect.conversation_relay(url=public_url.replace("http", "ws", 1) + "/voice/relay",
                                           welcome_greeting=business.greeting, dtmf_detection=True)
        relay.parameter(name="ticket", value=ticket)
        v = VoiceResponse()
        v.append(connect)
        return twiml(v)

    @app.websocket("/voice/relay")
    async def relay(ws: WebSocket) -> None:
        await ws.accept()

        async def messages() -> AsyncIterator[str]:
            try:
                while True:
                    yield await ws.receive_text()
            except (WebSocketDisconnect, RuntimeError, KeyError):
                return

        async def send(message: dict) -> None:
            try:
                await ws.send_json(message)
            except (WebSocketDisconnect, RuntimeError):
                pass  # the caller has just hung up

        await CallSession(brain, send, tickets.claim).run(messages())
        try:
            await ws.close()
        except RuntimeError:
            pass

    @app.post("/voice/ended")
    async def ended(form: dict = Depends(twilio_form)) -> Response:
        """The conversation is over. Say the last words, then connect or hang up."""
        call = desk.db.execute("SELECT route, closing FROM calls WHERE id = ?", (form["CallSid"],)).fetchone()
        route, closing = (call["route"], call["closing"]) if call else ("", "")
        if not route:  # the connection broke while the caller was still there
            if business.office_open(desk.now()):
                route, closing = "person", "Sorry, I have a technical problem. I'm connecting you to the office."
            else:
                closing = "Sorry, I have a technical problem. We have your number and will call you back."
                desk.add_lead(form["CallSid"], "", form.get("From", "hidden"), "The connection broke.", "call back")
        v = VoiceResponse()
        v.say(closing)
        if route in ("gas", "on_call", "person"):
            v.dial(business.office_phone if route == "person" else business.on_call_phone,
                   timeout=25, action=f"{public_url}/voice/dialed")
        else:
            v.hangup()
        return twiml(v)

    @app.post("/voice/dialed")
    async def dialed(form: dict = Depends(twilio_form)) -> Response:
        v = VoiceResponse()
        if form.get("DialCallStatus") != "completed":
            call = desk.db.execute("SELECT route FROM calls WHERE id = ?", (form["CallSid"],)).fetchone()
            if call and call["route"] == "gas":
                v.say("Nobody could pick up. Stay outside and call 911 now. We will call you back as well.")
            else:
                v.say("Nobody could pick up. We have your number and will call you back.")
        v.hangup()
        return twiml(v)

    # ---------- the owner ----------

    async def owner(login: HTTPBasicCredentials = Depends(HTTPBasic())) -> None:
        if not owner_password or not secrets.compare_digest(login.password.encode(), owner_password.encode()):
            raise HTTPException(401, "Wrong password.", {"WWW-Authenticate": "Basic"})

    @app.get("/owner", dependencies=[Depends(owner)])
    async def owner_view() -> HTMLResponse:
        return HTMLResponse(owner_page(desk, calendars.trouble()), headers={"Cache-Control": "no-store"})

    @app.post("/owner/leads/{lead_id}/done", dependencies=[Depends(owner)])
    async def lead_done(lead_id: int, request: Request) -> Response:
        # The browser adds the password by itself, so make sure the click came from our own page.
        if request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            raise HTTPException(403)
        desk.db.execute("UPDATE leads SET done = 1 WHERE id = ?", (lead_id,))
        return RedirectResponse("/owner", 303)

    # ---------- the website chat ----------

    if chat_on:
        @app.get("/chat")
        async def chat_page() -> FileResponse:
            return FileResponse(ROOT / "static" / "chat.html", headers={
                "Content-Security-Policy": f"frame-ancestors {chat_sites}", "Cache-Control": "no-cache"})

        @app.get("/chat.js")
        async def chat_script() -> FileResponse:
            return FileResponse(ROOT / "static" / "chat.js", media_type="text/javascript",
                                headers={"Cache-Control": "max-age=3600"})

        @app.get("/chat/lines")
        async def chat_lines(request: Request) -> dict:
            """What the page shows when it opens: the running chat, or only the greeting."""
            chat = chats.get(request.headers.get("X-Chat", ""))
            hello = {"name": business.name, "phone": business.office_phone}
            if not chat:
                return {**hello, "found": False, "over": False, "busy": False,
                        "lines": [{"who": "assistant", "text": business.chat_greeting}]}
            return {**hello, "found": True, "over": chat.over, "busy": chat.busy, "lines": chat.lines}

        @app.get("/chat/follow")
        async def chat_follow(request: Request, at: int = 0) -> StreamingResponse:
            """The rest of an answer that was still being written when the visitor changed the page."""
            if not (chat := chats.get(request.headers.get("X-Chat", ""))):
                raise HTTPException(404, "This chat has ended.")
            return stream(chat, max(at, 0))

        @app.post("/chat/say")
        async def chat_say(request: Request, text: str = Form(max_length=MAX_TEXT)) -> StreamingResponse:
            key, text = request.headers.get("X-Chat", ""), text.strip()
            if not text:
                raise HTTPException(422, "The message is empty.")
            if not key:
                try:
                    key, chat = chats.open(request.client.host if request.client else "")
                except TooMany:
                    raise HTTPException(429, "Too many chats right now.") from None
            elif not (chat := chats.get(key)) or chat.over:
                raise HTTPException(404, "This chat has ended.")
            elif chat.busy:
                raise HTTPException(409, "The last answer is still being written.")
            at = len(chat.lines) + 1  # the page shows the visitor's own line by itself
            chat.say(text)
            return stream(chat, at, {"X-Chat": key})

        def stream(chat, at: int, headers: dict | None = None) -> StreamingResponse:
            async def rows() -> AsyncIterator[str]:
                async for line in chat.follow(at):
                    yield json.dumps(line) + "\n"
            return StreamingResponse(rows(), media_type="application/x-ndjson", headers={
                **(headers or {}), "Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    if chat_on and demo_phone:
        @app.get("/site")
        async def demo_site() -> FileResponse:
            return FileResponse(ROOT / "static" / "site.html")

    # ---------- the browser phone, for trying it without a phone number ----------

    if demo_phone:
        @app.get("/")
        async def phone() -> FileResponse:
            return FileResponse(ROOT / "static" / "phone.html")

        @app.post("/phone/start")
        async def phone_start(number: str = Form("")) -> dict:
            if demo_left["calls"] <= 0:
                raise HTTPException(429, "The demo has used up its calls.")
            demo_left["calls"] -= 1
            call_id = "demo-" + secrets.token_hex(6)
            return {"callSid": call_id, "ticket": tickets.give(call_id, tidy_phone(number)),
                    "greeting": business.greeting, "name": business.name}

    @app.get("/health")
    async def health() -> dict:
        return {"ok": True}

    return app
