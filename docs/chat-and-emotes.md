# Chat recording and emotes

The chat recorder lives in `chatrec/` and runs **in the same process** as
streamerREC (`chatrec.entry` imports streamerREC's `main.app` and mounts the
chat routes onto it).

## How recording works

1. Every 10 s a watch loop reads streamerREC's channel list. Each **Kick**
   channel gets a chat subscription; removed channels are unsubscribed.
   Chat is recorded the whole time a channel is monitored, live or not.
2. The channel slug is resolved through `https://kick.com/api/v2/channels/<slug>`
   (via `curl_cffi` browser impersonation — Kick is behind Cloudflare). This
   yields the `chatroom.id` and the streamer's `user_id`.
3. One anonymous WebSocket to Kick's public Pusher endpoint
   (`wss://ws-us2.pusher.com/app/…`) subscribes to
   `chatrooms.<chatroom_id>.v2` for all channels. No Kick account or API key
   is needed. The connection auto-reconnects and resubscribes: after 1 s,
   doubling up to 60 s while failures repeat, and back to 1 s once a
   connection has lasted 30 s.
4. Each `App\Events\ChatMessageEvent` is appended to the day's log.

## Log format

`/recordings/chatrec/<channel>/YYYY-MM-DD.jsonl` — one JSON object per line,
days are **UTC**:

```json
{"t": "2026-12-21T18:11:05+00:00", "id": "a1b2…", "user": "Diersent",
 "color": "#FF9D00", "badges": [{"name": "subscriber", "image": "https://…"}],
 "content": "to som vedel [emote:1198289:exampleKek] OSS"}
```

The raw message text is stored unchanged; emotes are resolved only when
rendering, so logs stay valid even if emote sets change later.

Download a day's log from the viewer, or via
`GET /chatrec/download/<channel>?date=YYYY-MM-DD`.

## Emote rendering

Viewer (`view.html`) and offline player (`watch.html`) render three kinds of
emotes:

| Kind | How it appears in the raw chat | Image source |
|---|---|---|
| Kick channel / global / **collectibles** | `[emote:<numeric id>:<name>]` | `https://files.kick.com/emotes/<id>/fullsize` |
| 7TV emote sent as a token | `[emote:<ULID>:<name>]` | 7TV map lookup by name |
| **7TV emote as plain word** | just the word, e.g. `OSS` | 7TV map lookup by word |

### Why 7TV emotes are plain words

On Kick, 7TV emotes are not part of the chat protocol. Viewers with the 7TV
(or similar) browser extension type the emote name, Kick sends it as normal
text, and the extension swaps known words for images on each viewer's
screen. Without the extension everyone sees the word.

KickLiveRecorder does the same thing at render time:

- The 7TV set is fetched from `https://7tv.io/v3/users/kick/<Kick user_id>`
  (the **user id**, not the channel id or chatroom id) and merged with the
  7TV global set (channel emotes win). Cached in
  `chatrec/<channel>/emotes.json` for 24 h; global set cached 1 h in memory.
  If 7TV is unreachable, the last known set is used and nothing is cached,
  so the next page load retries.
- After token emotes are rendered, the remaining text is split into words
  (`[A-Za-z0-9_]+`). Each word is matched **case-insensitively** against the
  set. `OSS`, `oss!!!`, `(OSS)` render as the emote; `possible` does not
  match `oss` (whole words only).
- Images load from `https://cdn.7tv.app/emote/<id>/2x.webp`.
- If an image fails to load, the emote falls back to `:name:` text.

Emote sets also work for channels that are no longer monitored (replaying
old recordings): `/chatrec/emotes/<channel>` uses the cached user id or
resolves it on demand.

Known limitations:

- A word that happens to equal an emote name is always rendered as the emote
  (same behaviour as the 7TV extension).
- Emote names containing characters outside `A–Z a–z 0–9 _` (rare) are not
  matched as plain words.
- The current emote set is used, not the set as it was when the message was
  sent — emotes removed from the channel since then show as text.

## Offline player sync

`/chatrec/watch/<recording-id>` plays the recorded file from
`/api/files/<id>` (HTTP Range, so seeking works). The chat timeline is
anchored at the recording's `started_at`; messages are revealed once
`started_at + video.currentTime` passes their timestamp. The complete
chat of the recording's time span is loaded via `/chatrec/replay/<channel>`,
so long streams and streams crossing midnight UTC work. The page keeps the
newest 2000 revealed messages; seek back to see older ones.
Clicking a message seeks the video to it.

The player is opened with the **Play + chat** button in the Recordings tab. The
button is added to upstream's `index.html` at build time by
`patches/01-play-button.py` (upstream HTML is re-downloaded on every
build, so it cannot be edited in this repo).
