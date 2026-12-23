"""Note the stream's category while a Kick channel is being recorded.

Kick only tells the current category, not when it changed, so it is asked every
POLL seconds and each change is added to the recording:
  rec["categories"] = [{"t": unix time, "name": "Just Chatting"}, ...]
streamerREC keeps the list in state.json and returns it from /api/recordings; the
player turns it into jump marks. A change is noticed up to POLL seconds late.
"""
from __future__ import annotations

import asyncio
import logging
import time

from curl_cffi.requests import AsyncSession

log = logging.getLogger("chatrec")

LIVESTREAM_API = "https://kick.com/api/v2/channels/{slug}/livestream"
POLL = 15          # s between lookups of a channel that is being recorded
POLL_ERROR = 60


async def fetch_kick(slug: str) -> str:
    """Name of the current category, "" when offline or without one."""
    async with AsyncSession(impersonate="chrome") as s:
        r = await s.get(LIVESTREAM_API.format(slug=slug), headers={"Accept": "application/json"}, timeout=15)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return (((r.json() or {}).get("data") or {}).get("category") or {}).get("name") or ""


def note(rec: dict, name: str, now: float) -> bool:
    """Add the category to the recording if it is a new one."""
    marks = rec.setdefault("categories", [])
    if not name or (marks and marks[-1]["name"] == name):
        return False
    start = rec.get("started_at") or now
    # The first answer arrives a moment after the start and holds from the start on.
    marks.append({"t": start if not marks and now - start < 2 * POLL else now, "name": name})
    return True


class CategoryTracker:
    def __init__(self, main, slug_of, fetch=fetch_kick):
        self.main, self.slug_of, self.fetch = main, slug_of, fetch
        self._next: dict[str, float] = {}   # slug -> next lookup
        self._failed: set[str] = set()      # slugs whose last lookup failed

    async def loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("categories: pass failed: %s", exc)
            await asyncio.sleep(3)

    async def tick(self) -> None:
        now = time.time()
        active: dict[str, list[dict]] = {}
        for rec in list(self.main.recordings.values()):
            if rec.get("status") == "recording" and (rec.get("platform") or "").lower() == "kick":
                if slug := self.slug_of(rec):
                    active.setdefault(slug, []).append(rec)
        self._next = {s: t for s, t in self._next.items() if s in active}
        # A recording without a mark has just started and is looked up right away,
        # unless Kick has just refused to answer.
        due = [s for s, recs in active.items() if now >= self._next.get(s, 0)
               or s not in self._failed and any("categories" not in x for x in recs)]
        await asyncio.gather(*(self._look_up(s, active[s]) for s in due))

    async def _look_up(self, slug: str, recs: list[dict]) -> None:
        try:
            name = await self.fetch(slug)
        except Exception as exc:
            log.info("categories: %s: %s", slug, exc)
            self._next[slug] = time.time() + POLL_ERROR
            self._failed.add(slug)
            return
        now = time.time()
        self._failed.discard(slug)
        self._next[slug] = now + POLL
        for rec in recs:
            if rec.get("status") == "recording":
                note(rec, name, now)
