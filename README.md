# service-call-agent

An assistant for a small service company, on the phone and in a chat on its website. It finds a free time in the technicians' diary, books the visit, puts it into Google Calendar, and writes down everyone who should be called back.

The example company is a made-up plumbing and heating business. Another company needs another [`business.toml`](business.toml), not other code.

![The browser phone: a caller with a leaking water heater, and the messages that travel over the line](docs/phone.png)

## What it does

- Finds out what is wrong, checks the ZIP code, and offers times that are really free.
- Books, moves and cancels visits, and gives the caller a visit code.
- Takes a message, or connects to a person when the caller asks for one.
- On the phone it stops speaking when the caller speaks, and says "One moment." when an answer takes longer than 2.5 seconds.
- In the chat a visitor can go to another page of the website, even in the middle of an answer, and the chat goes on.

The phone and the chat use the same diary, prices and rules. The owner gets one page with the people to call back, the diary, and the text of every call and chat.

![The owner's page: people to call back, the diary and the calls](docs/owner.png)

## What the model is not allowed to decide

A language model chooses the words. These things are plain code, so a clever caller can't talk their way around them:

| Risk | What happens |
|---|---|
| The caller smells gas or has a carbon monoxide alarm | The model isn't asked. The caller is told to leave and call 911, and is connected to the on-call technician. |
| Two callers want the same time | The database allows one job per technician and time, so the second booking fails and other times are offered. |
| The model names a price that isn't in the price list | The sentence is replaced before it is spoken. |
| The model says "you're booked" and nothing was booked | The sentence is replaced before it is spoken. |
| Someone asks for another customer's visit | On the phone, a visit is only found with the caller's number and the ZIP code together. In the chat a number is only typed, so there it takes the visit code and the ZIP code, and wrong codes are counted. |
| The model fails or is too slow | In office hours the caller is connected to the office. At other times the number is kept for a call back. In the chat the visitor sees the office number. |
| Someone opens hundreds of chats | New chats are limited per address and per day. |

## Try it in the browser

You need Python 3.11 or newer.

```
git clone https://github.com/Mirharoon55/service-call-agent
cd service-call-agent
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt     # Linux and Mac: .venv/bin/python
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

Set `DEMO_PHONE=1`, `CHAT=1` and `OWNER_PASSWORD`, then start it:

```
.venv/Scripts/python -m agent
```

- http://127.0.0.1:8080 is the phone. Type, or hold the button and speak (speaking needs Chrome or Edge).
- http://127.0.0.1:8080/site is a small example website with the chat.
- http://127.0.0.1:8080/owner is the owner's page. Any user name works with your password.

The tests need no key and no network: `python -m pytest`.

To put it on a server, see [docs/DEPLOY.md](docs/DEPLOY.md).

## Put the chat on a website

1. Put the server behind an `https` address and set `CHAT=1`.
2. Set `CHAT_SITES` to the address of the website, for example `https://www.example.com`. Other websites can't show the chat.
3. Add one line to the website's pages:

```html
<script src="https://your-server/chat.js" data-label="Chat with us" data-color="#a8480f" defer></script>
```

The chat runs in a frame, so the website's styles and scripts don't change it. `chat_greeting` in `business.toml` is its first line.

## Connect Google Calendar

Each technician can have a calendar. Booked visits appear in it, cancelled visits disappear, and everything else in it blocks the times we offer. It needs no payment and no Google sign-in for the technicians.

1. In the [Google Cloud console](https://console.cloud.google.com), create a project, enable the **Google Calendar API**, and create a service account. It needs no roles.
2. On the **Keys** tab of the service account, choose **Add key**, **Create new key**, **JSON**. Keep the file outside this folder and set `GOOGLE_KEY_FILE` to its path.
3. In Google Calendar, open the settings of the technician's calendar. Under **Shared with**, add the e-mail address of the service account with **Make changes (see private events as free/busy)**.
4. Copy the **Calendar ID** from the same page into `calendar` of that technician in `business.toml`.

What to know about it:

- The calendars are read every 30 seconds. A new entry can be missed for that long.
- An entry only blocks times when it is shown as **Busy**. All-day entries often start as **Free**.
- The time zone of the calendar must be the one of the business. All-day entries follow the calendar's zone.
- The diary decides. When Google can't be reached, the visit is booked and written into the calendar later. After 10 minutes the owner's page shows a warning.
- Deleting a visit in Google Calendar doesn't cancel it. Cancel it through the assistant with the visit code.

## Connect a real phone number

The server speaks the protocol of [Twilio Conversation Relay](https://www.twilio.com/docs/voice/conversationrelay). Twilio turns speech into text and text into speech; this server only sees text.

1. Put the server behind an `https` address.
2. Set `PUBLIC_URL` to that address and `TWILIO_AUTH_TOKEN` to the token of your account.
3. In the settings of your Twilio number, let incoming calls go to `<PUBLIC_URL>/voice/incoming` (POST).

Conversation Relay needs a paid Twilio account. It doesn't work on a trial account.

## Settings

| Variable | Meaning | Default |
|---|---|---|
| `BUSINESS_FILE` | the company: services, prices, areas, technicians, hours | `business.toml` |
| `DATABASE` | the SQLite file | `calls.db` |
| `OWNER_PASSWORD` | without it the owner's page stays closed | |
| `PUBLIC_URL`, `TWILIO_AUTH_TOKEN` | without them real calls are refused | |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `SMS_FROM` | with all three, a text message goes out after a booking or a cancellation made by phone | |
| `CHAT` | `1` opens the website chat | off |
| `CHAT_SITES` | the websites that may show the chat | only this server |
| `CHATS_PER_HOUR`, `CHATS_PER_DAY` | new chats per visitor address in an hour, and for everyone in a day | `6`, `200` |
| `GOOGLE_KEY_FILE` | the key file of the Google service account | |
| `DEMO_PHONE` | `1` opens the browser phone, and with `CHAT` the example website | off |
| `DEMO_CALLS` | how many browser calls are allowed until the next start | `50` |
| `AGENT_MODEL` | the Claude model | `claude-opus-5-6` |
| `HOST`, `PORT` | where the server listens | `127.0.0.1`, `8080` |

## How it fits together

```mermaid
flowchart TB
    caller(["Caller on the phone"]) <--> twilio["Twilio Conversation Relay<br/>speech to text and back"]
    visitor(["Visitor on the website"]) <--> widget["Chat window"]
    twilio <-->|WebSocket| talk
    widget <-->|HTTPS| talk
    subgraph server["One Python server"]
        talk["One conversation<br/>interruptions, time limits, ending"]
        rules["Fixed rules on both sides of the model<br/>emergencies, prices, promises"]
        model["Claude, called over its API<br/>chooses the words"]
        desk["Desk<br/>free times, bookings, messages"]
        talk <--> rules <--> model
        model <-->|tools| desk
        desk <--> db[("SQLite")]
    end
    db <-->|in the background| google["Google Calendar"]
    db -->|in the background| sms["Text message, optional"]
    db --> owner(["Owner's page"])
```

## Code

| File | Job |
|---|---|
| `agent/desk.py` | diary, bookings, messages. The rules of the business live here. |
| `agent/safety.py` | the checks on what the caller says and on every sentence before it is spoken |
| `agent/brain.py`, `agent/tools.py` | the model, its instructions and its tools |
| `agent/call.py` | one phone call: interruptions, time limits, the ending |
| `agent/chat.py` | one website chat, and the limits on new ones |
| `agent/google_calendar.py` | reads busy times from Google and writes the visits |
| `agent/texts.py` | sends the optional text message after a phone booking or cancellation |
| `static/chat.js`, `static/chat.html` | the chat button for a website, and the chat window |
| `agent/app.py` | the web server, the Twilio addresses, the owner's page |

## Good to know

- The Twilio side is tested with signed requests and the real message format, not yet with a call from a real phone.
- The calendar part is tested against the real Google Calendar: booking, busy times, a visit sent twice, and cancelling. The automatic tests use a stand-in.
- A running chat lives in memory. After a restart of the server the visitor keeps the text on the screen and starts a new chat. Visits and messages are in the database.
- Behind a proxy on another machine, set `FORWARDED_ALLOW_IPS` to its address. Otherwise all visitors count as one address for the limit.
- The two pictures show real answers from a free open model (NVIDIA Nemotron), with the clock set to a Monday morning. The code is made for Claude.
- The price check knows the list, not the service: a price that belongs to another service would pass.
- A text message goes out after a booking or a cancellation only when `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` and `SMS_FROM` are set, and only to the number that called; a number the caller only dictates gets none. It has no street address; the customer still gets the visit code in the call or the chat.
- Calls and chats older than `keep_days` are deleted when the server starts, and so are messages marked as done and old text jobs. Visits stay.
- Recording or writing down calls has its own law in many places. The greetings say that the text is kept; check what your place asks for.

## Licence

MIT, see [LICENSE](LICENSE).
