"""Track when each channel is / was last live, for the channel overview.

Adds two fields to streamerREC's channel dicts (served by /api/channels and
persisted in state.json like the rest of the channel):
  last_live   unix time the channel was last seen live (end of its last stream)
  live_since  unix time the current stream started; only present while live

Live state normally comes from streamerREC's own monitor. Kick is also asked for
its past streams, so last_live is known for streams that ran before the channel
was added, and paused channels (which the monitor skips) show their real state.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time

from curl_cffi.requests import AsyncSession

log = logging.getLogger("chatrec")

VIDEOS_API = "https://kick.com/api/v2/channels/{slug}/videos"
TICK = 10            # s between passes over the channel list
POLL_PAUSED = 120    # s between Kick lookups of a channel the monitor skips
POLL_MONITORED = 900 # s, only to catch streams missed while we were not running
POLL_ERROR = 300
SAVE_EVERY = 300     # s between state saves while a channel stays live


def _ts(value) -> float | None:
    """Kick timestamps are UTC, 'YYYY-MM-DD HH:MM:SS'."""
    try:
        return dt.datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.UTC).timestamp()
    except (TypeError, ValueError):
        return None


def parse_videos(videos, now: float) -> tuple[float | None, float | None]:
    """Kick's stream list -> (last_live, live_since); live_since None = offline."""
    last = since = None
    for v in videos if isinstance(videos, list) else []:
        start = _ts(v.get("start_time")) or _ts(v.get("created_at"))
        if start is None:
            continue
        if v.get("is_live"):
            since, end = start, now
        else:
            end = min(start + (v.get("duration") or 0) / 1000, now)  # duration is in ms
        last = max(last or 0, end)
    return last, since


async def fetch_kick(slug: str) -> tuple[float | None, float | None]:
    async with AsyncSession(impersonate="chrome") as s:
        r = await s.get(VIDEOS_API.format(slug=slug), headers={"Accept": "application/json"}, timeout=20)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return parse_videos(r.json(), time.time())


class LiveTracker:
    def __init__(self, main, slug_of, fetch=fetch_kick):
        self.main, self.slug_of, self.fetch = main, slug_of, fetch
        self._next: dict[str, float] = {}   # channel id -> next Kick lookup
        self._was_live: set[str] = set()
        self._saved = 0.0

    async def loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("live tracker: pass failed: %s", exc)
            await asyncio.sleep(TICK)

    def _recording(self, ch: dict) -> dict | None:
        rec = self.main.recordings.get(ch.get("recording_id") or "")
        return rec if rec and rec.get("status") == "recording" and not rec.get("waiting_since") else None

    async def tick(self) -> None:
        main, dirty = self.main, False
        for cid, ch in list(main.channels.items()):
            now = time.time()
            monitored = ch.get("monitoring", True) or main.settings.get("record_on_add", False)
            kick = (ch.get("platform") or "").lower() == "kick" and bool(self.slug_of(ch))
            rec = self._recording(ch)

            if not ch.get("last_live"):
                ends = [r.get("ended_at") or 0 for r in main.recordings.values()
                        if r.get("channel_id") == cid and r.get("status") == "completed"]
                if max(ends, default=0):
                    ch["last_live"], dirty = max(ends), True

            if not monitored and not kick and not rec and ch.get("is_live") \
                    and now - (ch.get("last_checked") or 0) > POLL_PAUSED:
                ch["is_live"] = False  # nobody re-checks it; do not show LIVE forever

            # A stream that just started needs its start time right away.
            started = ch.get("is_live") and cid not in self._was_live
            if kick and (started or now >= self._next.get(cid, 0)):
                try:
                    last, since = await self.fetch(self.slug_of(ch))
                except Exception as exc:
                    log.info("live tracker: %s: %s", self.slug_of(ch), exc)
                    self._next[cid] = now + POLL_ERROR
                else:
                    self._next[cid] = now + (POLL_MONITORED if monitored else POLL_PAUSED)
                    if last and last > (ch.get("last_live") or 0):
                        ch["last_live"], dirty = last, True
                    if not monitored and not rec:
                        ch["is_live"], ch["last_checked"] = since is not None, now
                    elif since and ch.get("last_checked") is None:
                        ch["is_live"] = True  # after a restart, until the monitor's first check
                    if since and (ch.get("is_live") or rec):
                        ch["live_since"] = since

            if ch.get("is_live") or rec:
                self._was_live.add(cid)
                ch["last_live"] = time.time()
                if not ch.get("live_since"):
                    ch["live_since"] = (rec or {}).get("started_at") or now
                dirty = dirty or now - self._saved > SAVE_EVERY
            else:
                if ch.pop("live_since", None):
                    dirty = True
                self._was_live.discard(cid)

        for cid in self._next.keys() - main.channels.keys():
            del self._next[cid]
        self._was_live &= main.channels.keys()
        if dirty:
            self._saved = time.time()
            main._save_state()
