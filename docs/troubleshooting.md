# Troubleshooting

Start with the logs:

```bash
docker compose logs -f streamrec          # or: docker logs -f streamrec
curl -s http://<host>:8080/api/health
curl -s http://<host>:8080/chatrec/status
```

| Symptom | Cause / fix |
|---|---|
| Stack manager (e.g. Dockhand) fails with `mkdir /root/.docker: read-only file system` | It tried to **build** the image. Use the repo's compose file (it has `image:` only, no `build:`). |
| `pull access denied` / `unauthorized` on deploy | Registry package is private. Make it public (Gitea → profile → Packages → kickliverecorder → Settings → Visibility) or run `docker login` on the host. |
| Container restarts, `PermissionError` on `/recordings` | Host directory not owned by the container user: `sudo chown -R 999:999 /srv/recordings`. |
| Kick channel never records / `403` / `Cloudflare` in logs | `curl_cffi` missing or outdated. Pull the newest image; for your own build run `scripts/auto-update.py prepare` and rebuild. |
| `/chatrec/status` shows `connected: false` | Outbound WebSocket to `ws-us2.pusher.com:443` blocked (firewall/proxy). The client retries automatically. |
| Chat log empty although the stream recorded | The channel was added to streamerREC **after** the stream started — chat is only captured from subscription onwards. Check `last_error` in `/chatrec/status`. |
| 7TV emotes show as plain words | Hard-refresh the page (old cached JS). Check `/chatrec/emotes/<channel>` — `count` should be > 45 for channels with a 7TV set (45 ≈ global set only, meaning the channel has no 7TV set or 7TV is unreachable). |
| Kick emote shows as `:name:` text | Emote was deleted on Kick (CDN 404) — expected fallback. |
| Offline player: "Preparing this recording for playback" | A finished recording is converted into an MP4 that browsers play. It takes about as long as copying the file and needs that much free space. Long recordings that never played in older versions are converted after the update too. |
| Offline player: "could not be prepared for playback" on some Twitch recordings | Twitch sometimes splices the stream and sends frames with wrong times. Fixed on 2026-12-27; recordings that failed before are converted after the update. |
| Offline player: "can't play" / black video | Recording is still being written, or it is an old `.ts` file: download it and play it in VLC, for example. |
| Audio 1 s behind the video in older Kick recordings | Upstream streamerREC delayed Kick audio; images built since 2026-12-22 don't. Repair old files: `docker exec streamrec python -m chatrec.fix_audio` lists them, add `--apply` to fix them in place (no re-encoding). |
| Offline player: chat out of sync | Chat is anchored to the recording's `started_at`. A stream delay (Kick/OBS) shifts it by a few seconds — this is inherent. |
| "Update yt-dlp" button fails | Expected — the image filesystem is read-only for the app user. Pull the newest image, it is updated automatically. |
| Login lost / forgot password | Stop the container, delete `/recordings/account.json` from the volume → guest mode. |
