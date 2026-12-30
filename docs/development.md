# Development

## Repository layout

```
Dockerfile                image build: upstream streamerREC + patches + chatrec
docker-compose.yml        deploy file (pull-only)
chatrec/                  Kick + Twitch chat recorder, runs inside the streamerREC process
  entry.py                uvicorn entrypoint: streamerREC app + chatrec mounted
  app.py                  routes, watch loop, JSONL store, /api/files range endpoint
  connection.py           shared reconnect logic of the chat clients
  kick.py                 Kick channel resolver + Pusher WebSocket client
  twitch.py               Twitch channel resolver + IRC WebSocket client
  seventv.py              7TV emote set client + cache
  categories.py           notes category changes of Kick and Twitch streams being recorded
  live.py                 last live / live since tracking for the channel overview
  disk.py                 stops all recording while the disk is above the limit
  sync.py                 measures which real time a recorded picture belongs to
  resume.py               keeps a recording open while an interrupted stream may return
  playable.py             converts finished recordings into MP4 that browsers play, joins interrupted ones
  notify.py               ntfy notifications: settings, events, delivery
  ytargs.py               removes dangerous options from the extra yt-dlp arguments
  thumbs.py               makes a picture of every finished recording
  fix_audio.py            CLI: repairs old recordings with audio 1 s late
  pages/                  HTML pages
    index.html            /chatrec overview page
    view.html             live chat viewer
    watch.html            offline player (video + synced chat)
patches/                  build-time changes to upstream, applied in this order
  01-play-button.py       Play + chat button in Recordings
  02-add-channel-form.py  platform + channel name in the Add Channel dialog
  03-channel-links.py     channel avatar + name link to the channel page
  04-live-status.py       live dot + "Last live ... ago" on channel cards
  05-mobile-layout.py     phone layout, touch-sized controls, settings Save button
  06-disk-limit.py        disk limit setting, start check, free-space check
  07-enter-key.py         Enter confirms the login and other dialogs
  08-formats.py           YouTube recording, quality limits on YouTube and Twitch
  09-kick-audio.py        removes upstream's 1 s audio delay for Kick
  10-thumbnails.py        picture from the video on recording cards
  11-remux.py             replaces upstream's conversion, which gave up after 5 minutes
  12-extra-args.py        checks the extra yt-dlp arguments with chatrec/ytargs.py
  13-ntfy.py              ntfy settings in the Notifications pane
  14-no-ts.py             removes the format TS, which yt-dlp does not accept
  15-resume.py            records on into the same recording after an interruption
  16-chat-peaks.py        stores how many chat peaks the player marks
requirements.txt          exact versions of all Python libraries (generated)
scripts/
  build-and-push.sh       build the image and push it to a registry
  smoke-test.py           tests an image against live streams, incl. the web UI
  auto-update.py          finds updates, tests them and releases what works
docs/                     this documentation + README screenshots
```

Upstream streamerREC is **not** vendored: the Dockerfile downloads
`https://github.com/co-te/streamerREC/archive/${STREAMREC_REF}.tar.gz`, where
`STREAMREC_REF` defaults to a tested commit. `scripts/auto-update.py` raises it, see
[Automatic updates](#automatic-updates).

Changes to upstream files are applied at build time by the scripts in `patches/`,
never by editing copies here. To add one, create `patches/NN-name.py`; the
Dockerfile runs every script in the folder in file name order. A patch must exit
with an error when the code it expects is missing, so that a feature cannot
disappear unnoticed after an upstream upgrade.

## Building

```bash
docker login gitea.hrasci.eu
./scripts/build-and-push.sh            # tag :latest
./scripts/build-and-push.sh test       # any other tag, e.g. for testing
```

In a fork, push to your own registry with `REG=registry.example.com/you
./scripts/build-and-push.sh` and change `image:` in `docker-compose.yml`.

Build with a different upstream tag or commit:

```bash
docker build --build-arg STREAMREC_REF=<tag-or-sha> \
  -t gitea.hrasci.eu/zzuppan/kickliverecorder:<tag> .
docker push gitea.hrasci.eu/zzuppan/kickliverecorder:<tag>
# then use that tag in docker-compose.yml
```

All versions are pinned: the base image and streamerREC in the `Dockerfile`, Python
libraries in `requirements.txt`. The in-app "Update yt-dlp" button cannot write to the image —
use `scripts/auto-update.py` instead.

The image must keep `curl_cffi` installed: Kick (video via yt-dlp and the
chat channel resolver) requires TLS impersonation.

## Automatic updates

`scripts/auto-update.py run`, started daily by a scheduler, looks for new versions of
streamerREC, the Python base image, Debian packages (ffmpeg) and all Python libraries.
It builds an image with them, runs the smoke test, and if nothing got worse compared
with the published image, commits the new versions and publishes the image as
`<commit>` and `latest`.

- streamerREC, yt-dlp, curl_cffi and websockets are released at once, the rest at most
  once a week. Libraries must have been public for 3 days, yt-dlp for 1 day
  (`UPDATE_YTDLP_NOW=1` skips that for an urgent fix).
- If all updates together fail, smaller sets are tried, so that yt-dlp stays current.
- A new streamerREC version is only prepared. Read its diff, then release it with
  `scripts/auto-update.py publish COMMIT`, with the commit from the notice.
- When a patch no longer fits: `auto-update.py prepare`, fix `patches/` or `chatrec/`,
  `auto-update.py test`, then the `publish` command it prints.

It resets its working tree, so give it a separate clone. Every release can be undone by
deploying an older image tag.

## Smoke test

```bash
pip install websockets curl_cffi
CHROME=/path/to/chrome ./scripts/smoke-test.py IMAGE --old PREVIOUS_IMAGE
```

Records live Kick, Twitch and YouTube channels for two minutes and checks the files,
chat, emotes, login, kept data and the web UI in a headless browser.

## Local test run

```bash
docker build -t krl-test .
docker volume create krl-test-vol
docker run -d --name krl-test -p 8098:8080 -v krl-test-vol:/recordings krl-test
curl -s localhost:8098/api/health
curl -s localhost:8098/chatrec/emotes/examplechannel | head -c 300
# clean up
docker rm -f krl-test && docker volume rm krl-test-vol && docker rmi krl-test
```

### Testing the player/emotes with fixture data

You don't need a live stream. Copy a short MP4 and a hand-written chat log
into the volume (files must be owned by uid 999):

```
/recordings/<channel>/<channel>__26-12-21_12-00-00.mp4
/recordings/chatrec/<channel>/2026-12-21.jsonl
/recordings/state.json      # recording entry needs "id", "channel", "file",
                            # "started_at" (unix s, UTC) matching the log times
```

```bash
docker cp fixture/. krl-test:/recordings/
docker exec -u 0 krl-test chown -R 999:999 /recordings
docker restart krl-test
```

Encode test MP4s with `-movflags +faststart` so the browser can seek before
the whole file is fetched. Headless browsers often keep `readyState 0` — set
`video.currentTime` and dispatch a `timeupdate` event to drive the chat
replay in automated tests.

Careful with real channel names in fixtures: if the channel is actually live,
streamerREC starts recording it. Stop with `DELETE /api/recordings/<id>`.

## Release workflow

1. Commit and push to `main` on Gitea.
2. `./scripts/build-and-push.sh` — note the printed digest.
3. Smoke-test the pushed image (`/api/health`, `/chatrec/status`).
4. Redeploy: `docker compose pull && docker compose up -d`, or your stack manager.

Docs-only changes don't need an image rebuild.
