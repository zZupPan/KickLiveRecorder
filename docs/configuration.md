# Configuration

## Environment variables

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `RECORDINGS_PATH` | unset | compose file | Host path bound to `/recordings`. Unset = named volume `streamrec_recordings`. |
| `RECORDINGS_DIR` | `/recordings` | streamerREC + chatrec | Data directory inside the container. |
| `CHATREC_DIR` | `$RECORDINGS_DIR/chatrec` | chatrec | Chat logs (`<slug>/YYYY-MM-DD.jsonl`) and 7TV caches (`<slug>/emotes.json`). |
| `STATIC_DIR` | `/app` | streamerREC | Web UI location — leave as is. |
| `STREAMREC_PI_MODE` | unset | streamerREC | `1` reduces CPU/IO load for small devices. |

Everything else (channels, quality, output format, auto-record, notifications,
cookies for age-restricted streams, account) is configured in the web UI and
persisted in `/recordings/state.json` (account: `/recordings/account.json`).

## Ports

The container listens on **8080** only. Change the host side in
`docker-compose.yml`:

```yaml
ports:
  - "9000:8080"     # app reachable on host port 9000
```

## Storage layouts

### Named volume (default)

Nothing to configure. Data lives in `<stack>_streamrec_recordings`
(Compose prefixes the project or stack name). Find it with `docker volume ls`.

### Host directory

```bash
sudo mkdir -p /srv/recordings
sudo chown -R 999:999 /srv/recordings     # container user is uid/gid 999
```

Then set `RECORDINGS_PATH=/srv/recordings` in a `.env` file next to
`docker-compose.yml`, or in the environment of your stack manager. Use an absolute
path.

### Migrating from volume to host directory

```bash
docker compose down
docker run --rm -v <stack>_streamrec_recordings:/from -v /srv/recordings:/to \
  alpine sh -c 'cp -a /from/. /to/ && chown -R 999:999 /to'
# set RECORDINGS_PATH=/srv/recordings, then
docker compose up -d
```

## Interrupted streams

By default a recording ends when the stream drops, and a new one starts at the next check.
**Settings → Recording → Continue After an Interruption** sets how many minutes (up to 60)
to wait for a Kick or Twitch stream to come back; 5 is a good start. While waiting, the
channel is checked every 10 s, and what follows goes into the same recording.

- The video shows a still picture during the interruption, so the chat stays in sync. The
  player marks it and offers to skip it.
- A stream that has really ended looks the same as an interruption: the recording is
  finished, and reported by notifications, only after the wait. **Stop** ends it at once.
- Joining needs free space for one more copy of the recording for a while. The parts are deleted
  only after the result has been checked. If they cannot be joined, for example because the
  resolution has changed, they stay as separate recordings.
- After a restart of the container, the parts are joined and a new recording starts.
- Works for the MP4 format only.

## Security

- **Guest mode** (no account): anyone who can reach port 8080 can control the
  recorder.
- **Account mode:** create an account in the web UI. All `/api/*` endpoints
  then require the session cookie (or `Authorization: Bearer <token>`),
  except `/api/health`, `/api/version` and login/bootstrap endpoints.
  Recorded video (`/api/files/*`, `/api/download/*`) is protected.
  Chat logs, status and emote lists under `/chatrec/*` need the same session;
  only the empty HTML pages load without it.
- **Extra yt-dlp arguments:** options that run commands, load code or choose files
  (`--exec`, `--netrc-cmd`, `--use-postprocessor`, `--output`, …) are ignored and
  mentioned in the log; the recording runs with the others.
- Forgot the password? Stop the container and delete
  `/recordings/account.json` — the app returns to guest mode.

## Reverse proxy (optional)

Plain HTTP proxying works; video seeking needs `Range` requests passed
through (default in nginx/Caddy/Traefik). Example Caddy:

```
rec.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

nginx: disable buffering for large files so playback starts immediately:

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $host;
    proxy_buffering off;
    client_max_body_size 50m;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}
```

Ten wrong passwords a minute from one address block further logins for a while. Behind a
proxy all visitors share the proxy's address, so one of them could lock you out. To count
them separately, name the address the proxy's requests come from in the container's
environment. For a proxy on the Docker host that is the gateway of the container's network
(`docker inspect streamrec -f '{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}'`):

```yaml
environment:
  - FORWARDED_ALLOW_IPS=172.18.0.1
```

Do this only if port 8080 is published on `127.0.0.1`, and never use `*`: others could then
fake their address. If you are locked out, log in directly on port 8080.

## Notifications

*Settings → Notifications → ntfy* sends messages to your phone or desktop through
[ntfy](https://ntfy.sh). Install the ntfy app, subscribe to a topic, enter the same topic
here, press **Send test** and save. You can also paste the whole topic address.

| Send when | Default | Message |
|---|---|---|
| Recording starts | on | Platform, category, quality. Sent once data has arrived |
| Recording finishes | on | Length and file size |
| Something goes wrong | on | Failed recording with the reason, no data for 3 minutes, chat connection lost for 5 minutes, file that cannot be converted for the browser |
| Disk space | on | 5 points below the disk limit (95 % full if none is set), limit reached, recording allowed again |
| Channel goes live | off | Also for paused Kick channels |
| Category changes | off | New category of a stream being recorded |

- On ntfy.sh topics are public: anyone who knows the name can read the messages. Choose a
  name that is hard to guess, or use your own server or a protected topic with an access token.
- *Address of this app* is where your phone reaches the recorder. If set, tapping a
  message opens the recording.
- The same problem of a channel is reported again only after 6 hours or after a recording
  has worked in between.
- If the server cannot be reached, messages wait (until a restart) and are sent later. The reason is shown
  next to **Send test**.
- The settings are in `/recordings/notifications.json`, not in the configuration export,
  because they can contain the access token.

The webhook (Discord or JSON) is separate and keeps its fixed events: stream live and
recording finished.

## Disk limit

*Settings → General → Stop recording when disk is full* (off by default). At the
chosen disk usage all video and chat recording stops, and nothing new starts.
Recording resumes by itself once usage is 2 points below the limit: monitored
channels that are live are picked up on the next check. Recordings started by
hand on a paused channel are not restarted.

- The percentage covers the whole disk that holds `/recordings`, including other
  data on it, and matches `df`.
- Finishing a recording makes a temporary copy, so leave at least as much free
  space as your largest recording. If the copy does not fit, it is skipped and
  the file stays as recorded; it may then not play in a browser.

## Resource notes

- Recording is mostly stream copy (`ffmpeg -c copy`), so CPU usage is low;
  disk throughput and space are what matter.
- The chat recorder uses one WebSocket connection for all channels; memory
  use is negligible.
