# HTTP API

All endpoints are on port 8080. When a streamerREC account exists, `/api/*`
endpoints require the session cookie or `Authorization: Bearer <token>`
(except `/api/health`, `/api/version`, `GET /api/account`, login/logout).
The same applies to `/chatrec/*` data; only the HTML pages (which contain no
data) load without a session.

## Added by this repo (chatrec)

| Method | Path | Description |
|---|---|---|
| GET | `/chatrec` | Chat recorder overview page |
| GET | `/chatrec/status` | `{connected, last_error, chat_dir, channels: {slug: {platform, connected, live, days}}}` |
| GET | `/chatrec/messages/<slug>?date=YYYY-MM-DD&limit=500` | Messages of one UTC day (`limit` ≤ 2000; default today) |
| GET | `/chatrec/replay/<slug>?start=<unix>&end=<unix>` | All messages in a time window, across days, no limit (`end` optional) |
| GET | `/chatrec/emotes/<slug>` | Merged 7TV map `{slug, count, emotes: {name: {id, url, animated}}}` (names are lowercase for Kick, exact for Twitch) |
| GET | `/chatrec/download/<slug>?date=YYYY-MM-DD` | Raw JSONL log file |
| GET | `/chatrec/view/<slug>` | Live chat viewer page |
| GET | `/chatrec/watch` | Redirects to the Recordings tab |
| GET | `/chatrec/watch/<rec-id>` | Offline player for one recording |
| GET | `/api/files/<rec-id>` | Recording file with HTTP Range support (206) for in-browser playback |
| GET | `/api/playable/<rec-id>` | `state`: `ready`, `queued`, `preparing` (with `percent`), `no_space` (with `need`) or `failed` |
| GET/PUT | `/api/notifications` | ntfy settings: `server`, `topic`, `app_url`, `events`; `token` can be written only (`has_token` tells whether one is saved) |
| POST | `/api/notifications/test` | Send a test message with the settings in the body, same fields |
| GET | `/api/thumb/<rec-id>` | Picture from the recording (JPEG, 480 px wide); 404 while there is none |

`<slug>` is the channel name on Kick and `twitch.<name>` on Twitch.

## Upstream streamerREC (most useful)

| Method | Path | Description |
|---|---|---|
| GET | `/api/health` | `{"ok": true, channels, recordings, active, uptime, pi_mode}` |
| GET | `/api/version` | App version |
| GET/POST | `/api/channels` | List / add channels (this repo adds `last_live`, and `live_since` while live; unix time) |
| PATCH/DELETE | `/api/channels/<id>` | Edit / remove channel |
| POST | `/api/channels/<id>/record` · `/stop` | Start / stop a recording |
| GET | `/api/recordings` | All recordings (`id`, `channel_id`, `created_at`, `started_at`, `ended_at`, `bytes`, …; this repo adds `categories`: `[{t, name}]` for Kick and Twitch) |
| DELETE | `/api/recordings/<id>` | Stop (if running) and delete a recording |
| GET | `/api/download/<id>` | Download a recording |
| GET/PATCH | `/api/settings` | Read / change settings |
| GET | `/api/disk` | Disk usage |
| GET | `/api/disk-limit` | Disk limit state: `limit` (setting `max_disk_percent`, 0 = off), `resume_below`, `paused`, `percent`, `used`, `free` |
| GET | `/api/export` · POST `/api/import` | Backup / restore channels + settings |

The full upstream list is in streamerREC's `main.py`.

## Examples

```bash
H=http://localhost:8080
curl -s $H/chatrec/status | jq
curl -s "$H/chatrec/messages/examplechannel?date=2026-12-21&limit=20" | jq '.messages[].content'
curl -s $H/chatrec/emotes/examplechannel | jq '.count, .emotes'
curl -s -o chat.jsonl "$H/chatrec/download/examplechannel?date=2026-12-21"
```
