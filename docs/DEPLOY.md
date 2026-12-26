# Putting it on a server

The image runs the web server as a normal user and listens on `0.0.0.0` and `PORT` (8080 by default).

## Build and run

```sh
docker build -t service-call-agent .
docker run -d --name service-call-agent -p 8080:8080 \
  -v service-call-agent-data:/data \
  -e OWNER_PASSWORD=choose-a-password \
  -e DEMO_PHONE=1 \
  service-call-agent
```

Open `http://localhost:8080/`. The example business comes from `business.toml`; replace it with your own file in the image, or mount one and set `BUSINESS_FILE`.

For a real phone number and the website chat, use an HTTPS address:

```sh
docker run -d --name service-call-agent -p 8080:8080 \
  -v service-call-agent-data:/data \
  -e OWNER_PASSWORD=choose-a-password \
  -e PUBLIC_URL=https://phone.example.com \
  -e TWILIO_AUTH_TOKEN=your-twilio-token \
  -e CHAT=1 -e CHAT_SITES=https://www.example.com \
  service-call-agent
```

## Settings

The names are the same as in the README table:

- `OWNER_PASSWORD` protects the owner's page. Without it the page stays closed.
- `PUBLIC_URL` and `TWILIO_AUTH_TOKEN` are needed for real calls.
- `CHAT=1` and `CHAT_SITES` turn on the website chat for those addresses.
- `GOOGLE_KEY_FILE` points to the service account key; copy that file into a mounted folder and set the path.
- `DATABASE` is the SQLite file (the image sets it to `/data/calls.db`).
- `PORT` changes the listening port; `HOST` is already `0.0.0.0` in the image.
- `BUSINESS_FILE`, `DEMO_PHONE`, `DEMO_CALLS`, `AGENT_MODEL`, `CHATS_PER_HOUR` and `CHATS_PER_DAY` work as described in the README.

The model needs a key on a server: add `-e ANTHROPIC_API_KEY=your-key`. Without it the page opens, but no call is answered by the model.

## HTTPS and Twilio

Twilio only sends calls to a public `https` address, and the voice connection is `wss`. `PUBLIC_URL` must be that address exactly. HTTPS also keeps call text and the owner's password encrypted on the way.

## The database and a lasting disk

The SQLite file is `/data/calls.db` in the container (override with `DATABASE`). `/data` is where visits, calls, messages and call-back leads are kept. Mount a lasting disk or volume there, as in the `-v` lines above (a Render disk, a Fly volume, or a Docker volume). Without it, every restart or redeploy starts with an empty database.

The Google key file is not in the image. Mount it read-only and point `GOOGLE_KEY_FILE` at it.
