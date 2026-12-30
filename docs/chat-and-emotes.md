# Chat recording and emotes

The chat recorder lives in `chatrec/` and runs **in the same process** as
streamerREC (`chatrec.entry` imports streamerREC's `main.app` and mounts the
chat routes onto it).

## How recording works

Every 10 s a watch loop reads streamerREC's channel list. Each **Kick** and
**Twitch** channel gets a chat subscription; removed channels are unsubscribed.
Chat is recorded the whole time a channel is monitored, live or not. No account or
API key is needed. Both connections reconnect by themselves: after 1 s, doubling up
to 60 s while failures repeat, and back to 1 s once a connection has lasted 30 s.
Messages sent while disconnected are lost.

### Kick

1. The channel slug is resolved through `https://kick.com/api/v2/channels/<slug>`
   (via `curl_cffi` browser impersonation — Kick is behind Cloudflare). This
   yields the `chatroom.id` and the streamer's `user_id`.
2. One anonymous WebSocket to Kick's public Pusher endpoint
   (`wss://ws-us2.pusher.com/app/…`) subscribes to
   `chatrooms.<chatroom_id>.v2` for all channels.
3. Each `App\Events\ChatMessageEvent` is appended to the day's log.

### Twitch

1. The user id (for 7TV) and the badge images come from `https://gql.twitch.tv/gql`,
   the API of the Twitch website.
2. One read-only guest connection (`justinfan…`) to `wss://irc-ws.chat.twitch.tv`
   joins all channels. It is only open while a Twitch channel is monitored. Joins
   are spaced out to stay under Twitch's limit of 20 per 10 s.
3. Each chat message, and the text of resubscription and similar notices, is
   appended to the day's log. Deleted messages stay in the log.

## Chat and video in step

The platform hands out the last few seconds of a live stream first, so a recording begins with
pictures from about 5 s before it was started. `chatrec/sync.py` reads the real time of the
pieces from ffmpeg's output while recording and stores it as `sync` in the recording; the
player places chat, categories and peaks with it. This also covers pieces lost on the way and
interruptions, and does not depend on the recorder's clock. Recordings made before
2026-12-30 have no measurement; for them the player assumes 5.5 s, which can be 2 s off.
Viewers see a stream with a delay and need time to type, so reactions still follow the event.

## Chat activity in the player

The graph above the categories shows how many people wrote within 20 s. A moment is marked as
a peak when that is far more than usual (the median of the 10 minutes before and after),
measured by how much this chat goes up and down anyway. One person writing a lot does not
count. The list next to the graph sets how many are marked: *Only the biggest* (the default,
at most one per two hours), *Big*, *More* or *None*; short recordings get up to three. The
choice is saved for all recordings and devices. A click on a peak, or ⏮ ⏭, jumps to 10 s
before it, because the chat reacts late. It is calculated in the browser from the recorded
chat, so it also works for old recordings.

## Log format

`/recordings/chatrec/<channel>/YYYY-MM-DD.jsonl` — one JSON object per line,
days are **UTC**. Twitch channels use the folder `twitch.<channel>`, so a Kick and a
Twitch channel with the same name stay separate:

```json
{"t": "2026-12-21T18:11:05+00:00", "id": "a1b2…", "user": "Diersent",
 "color": "#FF9D00", "badges": [{"name": "subscriber", "image": "https://…"}],
 "content": "to som vedel [emote:1198289:exampleKek] OSS"}
```

Twitch messages can have an extra `"emotes": [["25", 0, 4]]`: the id and the first
and last character position of each Twitch emote in `content`.

The raw message text is stored unchanged; emotes are resolved only when
rendering, so logs stay valid even if emote sets change later.

Download a day's log from the viewer, or via
`GET /chatrec/download/<channel>?date=YYYY-MM-DD`.

## Emote rendering

Viewer (`view.html`) and offline player (`watch.html`) render these
emotes:

| Kind | How it appears in the raw chat | Image source |
|---|---|---|
| Kick channel / global / **collectibles** | `[emote:<numeric id>:<name>]` | `https://files.kick.com/emotes/<id>/fullsize` |
| 7TV emote sent as a token | `[emote:<ULID>:<name>]` | 7TV map lookup by name |
| Twitch emote | the emote name; position in the `emotes` field | `https://static-cdn.jtvnw.net/emoticons/v2/<id>/default/dark/2.0` |
| **7TV emote as plain word** | just the word, e.g. `OSS` | 7TV map lookup by word |

### Why 7TV emotes are plain words

7TV emotes are not part of the Kick or Twitch chat protocol. Viewers with the 7TV
(or similar) browser extension type the emote name, the site sends it as normal
text, and the extension swaps known words for images on each viewer's
screen. Without the extension everyone sees the word.

KickLiveRecorder does the same thing at render time:

- The 7TV set is fetched from `https://7tv.io/v3/users/<kick or twitch>/<user_id>`
  (the **user id**, not the channel id or chatroom id) and merged with the
  7TV global set (channel emotes win). Cached in
  `chatrec/<channel>/emotes.json` for 24 h; global set cached 1 h in memory.
  If 7TV is unreachable, the last known set is used and nothing is cached,
  so the next page load retries.
- **Twitch:** the text is split at spaces, and each word must match an emote name
  exactly, including upper and lower case.
- **Kick:** after token emotes are rendered, the remaining text is split into words
  (`[A-Za-z0-9_]+`). Each word is matched **case-insensitively** against the
  set. `OSS`, `oss!!!`, `(OSS)` render as the emote; `possible` does not
  match `oss` (whole words only).
- Images load from `https://cdn.7tv.app/emote/<id>/2x.webp`.
- If an image fails to load, the emote falls back to `:name:` text.

Emote sets also work for channels that are no longer monitored (replaying
old recordings): `/chatrec/emotes/<channel>` uses the cached user id or
resolves it on demand.

Known limitations:

- Only native and 7TV emotes are shown; BetterTTV and FrankerFaceZ emotes stay text.
- A word that happens to equal an emote name is always rendered as the emote
  (same behaviour as the 7TV extension).
- Emote names containing characters outside `A–Z a–z 0–9 _` (rare) are not
  matched as plain words on Kick.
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

### Messages of one user, search

Clicking a user name replaces the chat with all messages of that user in the recording,
including those later in the video. The magnifier button searches in the whole chat, in
messages and user names; opened from a user name, the field searches only in that user's
messages.

- Upper and lower case and accents do not matter: `prilis` finds `Příliš`. Emotes are
  found by name.
- Times are positions in the video. Clicking a result seeks there and keeps the list open;
  **✕** or Esc returns to the chat.
- Results are shown 500 at a time. The search runs in the browser on the chat that the
  player has already loaded, and covers only the open recording.

The player is opened with the **Play + chat** button in the Recordings tab. The
button is added to upstream's `index.html` at build time by
`patches/01-play-button.py` (upstream HTML is re-downloaded on every
build, so it cannot be edited in this repo).

## Category marks (Kick and Twitch)

While a Kick or Twitch channel is being recorded, `chatrec/categories.py` asks for the
stream's category every 15 s and adds each change to the recording (`categories` in
`/api/recordings`, kept in `state.json`). The player shows them under the video: a bar
with one colored section per category and a button with time and name for each. A click on
the bar, or dragging along it, goes to that very time; a button goes to the category's start.

- Only the current category is asked for, so recordings made before this feature have
  no marks.
- A mark can be up to about 15 s off, and a category set for less than 15 s can be missed.
