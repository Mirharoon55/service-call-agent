# service-call-agent

A phone agent for a small service company. It answers the call, finds a free time in the technicians' diary, books the visit, and writes down everyone who should be called back.

The example company is a made-up plumbing and heating business. Another company needs another [`business.toml`](business.toml), not other code.

![The browser phone: a caller with a leaking water heater, and the messages that travel over the line](docs/phone.png)

## What it does in a call

- Finds out what is wrong, checks the ZIP code, and offers times that are really free.
- Books, moves and cancels visits, and gives the caller a visit code.
- Takes a message, or connects to a person when the caller asks for one.
- Stops speaking when the caller speaks.
- Says "One moment." when an answer takes longer than 2.5 seconds.

The owner gets one page with the people to call back, the diary, and the text of every call.

![The owner's page: people to call back, the diary and the calls](docs/owner.png)

## What the model is not allowed to decide

A language model chooses the words. These things are plain code, so a clever caller can't talk their way around them:

| Risk | What happens |
|---|---|
| The caller smells gas or has a carbon monoxide alarm | The model isn't asked. The caller is told to leave and call 911, and is connected to the on-call technician. |
| Two callers want the same time | The database allows one job per technician and time, so the second booking fails and other times are offered. |
| The model names a price that isn't in the price list | The sentence is replaced before it is spoken. |
| The model says "you're booked" and nothing was booked | The sentence is replaced before it is spoken. |
| Someone asks for another customer's visit | A visit is only found with its phone number and ZIP code together. |
| The model fails or is too slow | In office hours the caller is connected to the office. At other times the number is kept for a call back. |

## Try it in the browser, without a phone number

You need Python 3.11 or newer.

```
git clone https://github.com/Mirharoon55/service-call-agent
cd service-call-agent
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt     # Linux and Mac: .venv/bin/python
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

Set `DEMO_PHONE=1` and `OWNER_PASSWORD`, then start it:

```
.venv/Scripts/python -m agent
```

- http://127.0.0.1:8080 is the phone. Type, or hold the button and speak (speaking needs Chrome or Edge).
- http://127.0.0.1:8080/owner is the owner's page. Any user name works with your password.

The tests need no key and no network: `python -m pytest`.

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
| `DEMO_PHONE` | `1` opens the browser phone | off |
| `DEMO_CALLS` | how many browser calls are allowed until the next start | `50` |
| `AGENT_MODEL` | the Claude model | `claude-opus-5-6` |
| `HOST`, `PORT` | where the server listens | `127.0.0.1`, `8080` |

## Code

| File | Job |
|---|---|
| `agent/desk.py` | diary, bookings, messages. The rules of the business live here. |
| `agent/safety.py` | the checks on what the caller says and on every sentence before it is spoken |
| `agent/brain.py`, `agent/tools.py` | the model, its instructions and its tools |
| `agent/call.py` | one phone call: interruptions, time limits, the ending |
| `agent/app.py` | the web server, the Twilio addresses, the owner's page |

## Good to know

- The Twilio side is tested with signed requests and the real message format, not yet with a call from a real phone.
- The two pictures show real answers from a free open model (NVIDIA Nemotron), with the clock set to a Monday morning. The code is made for Claude.
- The price check knows the list, not the service: a price that belongs to another service would pass.
- No text message goes out after a booking. The caller hears the visit code.
- Calls older than `keep_days` are deleted when the server starts, and so are messages marked as done. Visits stay.
- Recording or writing down calls has its own law in many places. The greeting says that the call is written down; check what your place asks for.

## Licence

MIT, see [LICENSE](LICENSE).
