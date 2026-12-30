# KickLiveRecorder

Self-hosted recorder for **Kick and Twitch live streams and their chat** — one
Docker container, one port. Records the video, records the chat (with native and
**7TV emotes**), and lets you watch any recording **offline with the chat
replayed in sync**, right inside the web app.

Channels can be added from **Kick, Twitch and YouTube**; chat is recorded for Kick
and Twitch.

> [!IMPORTANT]
> **Based on [streamerREC](https://github.com/co-te/streamerREC)** by co-te (MIT),
> which provides the video recorder and the main web UI. This repository adds the
> chat recorder and changes to that UI.
>
> **Made entirely by AI.** All code and documentation added in this repository was
> written by AI and may contain bugs or security flaws. Use it at your own risk: you
> are responsible for your own safety, including reviewing the code, securing your
> server and backing up your data. There is no warranty (see [LICENSE](LICENSE)).

![Channel overview](docs/screenshots/channels.png)

<details>
<summary>More screenshots: player with chat replay, phone layout</summary>

![Recording played back with its chat](docs/screenshots/player.png)

![Phone layout](docs/screenshots/phone.png)

</details>

**Features**

- Records monitored channels automatically when they go live
- Records Kick and Twitch chat with native and 7TV emotes, and replays it in sync
  with the video; no Kick or Twitch account needed
- Shows a picture from the video for every recording
- Shows all messages of a user in a recording and searches in its chat
- Keeps one recording when a Kick or Twitch stream drops and comes back (optional)
- Shows how busy the chat was over time and marks the moments when it suddenly got busier
- Marks every category change of a Kick or Twitch stream in the player, one click to jump there
- Arrow keys ← → move the playback by 10 s
- Shows who is live now and when each channel was last live
- Can stop all recording at a chosen disk usage and resume once space is freed
- Notifies you through [ntfy](https://ntfy.sh) when a recording starts, finishes or fails, and more
- Works on phones as well as on the desktop

| What | Where (default `http://<host>:8080`) |
|---|---|
| Video recorder UI — Channels / Recordings / Settings | `/` |
| Offline player: recorded video + recorded chat side by side | **Play + chat** button in Recordings (`/chatrec/watch/<id>`) |
| Live chat viewer for one channel | `/chatrec/view/<channel>` |
| Chat recorder status / overview | `/chatrec` |
| Health check | `/api/health` |

```
┌─────────────── container "streamrec" (port 8080, uid 999) ───────────────┐
│ uvicorn chatrec.entry:app                                                 │
│  ├─ streamerREC (upstream)  → yt-dlp/ffmpeg → /recordings/Kick/...        │
│  └─ chatrec (this repo)     → Kick + Twitch chat → /recordings/chatrec/...│
│                               7TV API (emote sets, cached 24 h)           │
└──────────────── named volume streamrec_recordings → /recordings ─────────┘
```

---

## Requirements

- A **Linux x86_64** Docker host (Docker Engine 24+ with Compose v2).
- Outbound internet: `kick.com`, `ws-us2.pusher.com`, `files.kick.com`, `7tv.io`,
  `cdn.7tv.app`; for Twitch also `twitch.tv`, `gql.twitch.tv`,
  `irc-ws.chat.twitch.tv`, `static-cdn.jtvnw.net`, `ttvnw.net`; `github.com` (build only).
- Disk space for recordings — a 1080p60 stream is roughly 3–6 GB per hour.

---

## Installation

> [!WARNING]
> **The app starts without a login.** Until you create an account, anyone who can
> reach port 8080 can add channels, change settings and delete recordings. Create
> an account right after the first start (step 1 of
> [First-time setup](#first-time-setup)) and never expose the port directly to the
> internet; use a VPN or a reverse proxy with HTTPS.

The image is prebuilt and public:
`gitea.hrasci.eu/zzuppan/kickliverecorder:latest`. New versions of streamerREC, yt-dlp
and the other libraries are tested and published automatically, see
[Automatic updates](docs/development.md#automatic-updates); each release also has its
commit hash as a tag, which you can use to stay on one version or go back.

### Option A — Docker Compose (recommended)

```bash
git clone https://gitea.hrasci.eu/zZupPan/KickLiveRecorder.git
cd KickLiveRecorder
docker compose up -d
docker compose logs -f streamrec     # wait for "Uvicorn running on http://0.0.0.0:8080"
```

Then open `http://<docker-host>:8080`. To keep recordings in a specific host
directory instead of a Docker volume, see [Storage](#storage).

### Option B — plain `docker run`

```bash
docker run -d --name streamrec --restart unless-stopped \
  -p 8080:8080 \
  -v streamrec_recordings:/recordings \
  gitea.hrasci.eu/zzuppan/kickliverecorder:latest
```

### Option C — a stack manager (Portainer, Dockhand, …)

Create a stack from this Git repository (branch `main`, compose file
`docker-compose.yml`) or paste the compose file. Optionally set the environment
variable `RECORDINGS_PATH`. The compose file only pulls the image; nothing is
built on the host.

### Verify

```bash
curl -s http://<docker-host>:8080/api/health
# {"ok":true,"channels":0,"recordings":0,"active":0,...}
```

---

## First-time setup

1. Open `http://<docker-host>:8080` and create an account. The app offers this on
   the first visit; later use the account button in the top right corner. From then
   on the app requires a login.
2. **Channels** → **Add Channel** → pick the platform and type the channel
   name, e.g. `Kick` + `examplechannel`. For a YouTube
   channel without an `@name`, paste its link.
3. Check **Settings** (quality, file format, auto-record behaviour). MP4 is
   the best choice for playing recordings in the browser. Changes apply after **Save settings**.
4. That's it. When the channel goes live, streamerREC records the video. Chat
   is recorded **continuously, even while the channel is offline**, for every
   monitored **Kick** and **Twitch** channel in the Channels list — no extra configuration.
5. Watch a recording: **Recordings** → **Play + chat**. The video plays from
   the local file, the chat panel reveals messages in sync with the video
   time. Click a chat message to jump the video to that moment.

**Access control:** without an account the app runs in open "guest" mode. Once
one exists, every `/api/*` endpoint (including video files) and all chat data
under `/chatrec/*` require a login. Still expose port 8080 only on a trusted network
(LAN / VPN such as Tailscale/Headscale) or behind a reverse proxy with
authentication. See [docs/configuration.md](docs/configuration.md#security).

---

## Configuration

Deployment options are environment variables in `docker-compose.yml`. Channel and
recording settings are managed in the web UI and stored in `/recordings/state.json`.

| Variable | Default | Meaning |
|---|---|---|
| `RECORDINGS_PATH` | *(unset → named volume `streamrec_recordings`)* | Compose-level: host path to store recordings, e.g. `/srv/recordings` |
| `RECORDINGS_DIR` | `/recordings` | Data directory inside the container |
| `CHATREC_DIR` | `$RECORDINGS_DIR/chatrec` | Chat logs + 7TV emote caches |
| `STATIC_DIR` | `/app` | streamerREC web UI location (don't change) |
| `STREAMREC_PI_MODE` | unset | `1` = low-power mode (Raspberry Pi etc.) |

To change the published port, edit `ports:` in the compose file, e.g.
`"9000:8080"`.

More detail: [docs/configuration.md](docs/configuration.md).

---

## Storage

Everything persistent lives under `/recordings` in the container:

```
/recordings/
├── state.json                         channels + settings (streamerREC)
├── Kick/<channel>/YYYY-MM-DD/<channel>_YYYY-MM-DD_HH-MM-SS.mp4   video recordings
└── chatrec/
    └── <channel>/                     Twitch channels: twitch.<channel>/
        ├── YYYY-MM-DD.jsonl           chat log, one message per line (UTC days)
        └── emotes.json                cached 7TV emote set (24 h)
```

- **Default:** named volume `<stack>_streamrec_recordings` — on the host at
  `/var/lib/docker/volumes/<stack>_streamrec_recordings/_data`
  (`docker volume ls`, `docker volume inspect`).
- **Specific disk:** set `RECORDINGS_PATH=/srv/recordings` (absolute path)
  in a `.env` file next to `docker-compose.yml`. The container runs as uid **999**, so prepare the
  directory first: `sudo mkdir -p /srv/recordings && sudo chown -R 999:999 /srv/recordings`.
- **Backup:**
  ```bash
  docker run --rm -v <stack>_streamrec_recordings:/data -v "$PWD":/backup \
    alpine tar czf /backup/streamrec-backup.tgz -C /data .
  ```

---

## Updating

```bash
docker compose pull && docker compose up -d
```

Recordings, settings and chat logs survive — they are in the volume. Updating
restarts the container, which interrupts recordings in progress.

Building your own image and changing the upstream version:
[docs/development.md](docs/development.md).

---

## Documentation

| Document | Contents |
|---|---|
| [docs/configuration.md](docs/configuration.md) | All options, storage layouts, reverse proxy, security |
| [docs/chat-and-emotes.md](docs/chat-and-emotes.md) | How chat recording works, log format, Kick / Twitch / 7TV emote rendering |
| [docs/api.md](docs/api.md) | HTTP endpoints (recorder + chatrec) |
| [docs/development.md](docs/development.md) | Repo layout, building, local testing, release workflow |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Common problems and fixes |

## Legal

This is a tool for recording streams you are allowed to record. You are
responsible for how you use it: follow the terms of service of Kick and other
platforms, copyright, and the privacy laws that apply to you. Recordings and chat
logs contain other people's content and messages; get permission before you share
or re-upload them.

The project is not affiliated with or endorsed by Kick, Twitch, 7TV or any other platform.

## License

[MIT](LICENSE). The image also bundles
[streamerREC](https://github.com/co-te/streamerREC), which is MIT-licensed
(© 2026 COTE); its license text is in the image at `/app/LICENSE`.
