"""7TV emote sets for Kick and Twitch channels.

Flow (verified 2026-12-21):
  The channel API gives user_id -> GET https://7tv.io/v3/users/<platform>/<user_id>
  -> emote_set.emotes[] with {name, id, data.host.url}.
  Image URL: <host.url>/2x.webp (host.url may be protocol-relative //cdn.7tv.app/...).
  Channel sets already include the global 7TV emotes; the global set is merged
  as a fallback for channels without their own set.
  Keys are lowercase for Kick (matched case-insensitively) and exact for Twitch,
  where emote names are case-sensitive.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from curl_cffi.requests import AsyncSession

log = logging.getLogger("7tv")

API_USER = "https://7tv.io/v3/users/{platform}/{user_id}"
API_GLOBAL = "https://7tv.io/v3/emote-sets/global"
CDN_FALLBACK = "https://cdn.7tv.app/emote/{id}/2x.webp"


def _emote_url(emote: dict) -> str:
    data = emote.get("data") or {}
    host = ((data.get("host") or {}).get("url") or "").strip()
    if host:
        if host.startswith("//"):
            host = "https:" + host
        return host.rstrip("/") + "/2x.webp"
    return CDN_FALLBACK.format(id=emote.get("id", ""))


def _parse(emotes: list, exact: bool = False) -> dict:
    """name (lowercase unless exact) -> {id, url, animated}"""
    out = {}
    for e in emotes or []:
        name = (e.get("name") or "").strip()
        if not name:
            continue
        out[name if exact else name.lower()] = {
            "id": e.get("id", ""),
            "url": _emote_url(e),
            "animated": bool((e.get("data") or {}).get("animation")),
        }
    return out


class SevenTV:
    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir  # <CHATREC_DIR>/<slug>/emotes.json lives here per channel
        self._global: list = []
        self._global_fetched = 0.0

    async def _get_global(self) -> list:
        if self._global and time.time() - self._global_fetched < 3600:
            return self._global
        try:
            async with AsyncSession() as s:
                r = await s.get(API_GLOBAL, timeout=15)
                if r.status_code == 200:
                    self._global = (r.json() or {}).get("emotes") or []
                    self._global_fetched = time.time()
        except Exception as exc:
            log.warning("global emote set fetch failed: %s", exc)
        return self._global

    async def get_emotes(self, user_id: int, slug: str, platform: str = "kick") -> dict:
        """Return name -> {id, url, animated} for a channel, cached on disk."""
        exact = platform == "twitch"
        cache_file = self.cache_dir / slug / "emotes.json"
        stale = {}
        if cache_file.exists():
            try:
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                stale = cached.get("emotes") or {}
                if stale and time.time() - cached.get("fetched_at", 0) < 86400:
                    return stale
            except (ValueError, OSError):
                pass
        emotes = None  # None = fetch failed, {} = channel has no 7TV set
        url = API_USER.format(platform=platform, user_id=user_id)
        try:
            async with AsyncSession() as s:
                r = await s.get(url, timeout=15)
                if r.status_code == 200:
                    emotes = _parse(((r.json() or {}).get("emote_set") or {}).get("emotes") or [], exact)
                else:
                    log.info("7TV set for user %s: HTTP %s", user_id, r.status_code)
                    if r.status_code == 404:  # no 7TV account
                        emotes = {}
        except Exception as exc:
            log.warning("7TV fetch failed for %s: %s", slug, exc)
        global_set = _parse(await self._get_global(), exact)
        if emotes is None or not global_set:
            # Incomplete result: never cache it, or a short 7TV outage would hide
            # emotes for a day. Fill in from the expired cache; next call retries.
            return {**stale, **global_set, **(stale if emotes is None else emotes)}
        # merge: channel set wins over global
        merged = {**global_set, **emotes}
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(
                {"fetched_at": time.time(), "user_id": user_id, "emotes": merged}),
                encoding="utf-8")
        except OSError as exc:
            log.warning("could not cache emotes: %s", exc)
        log.info("7TV: %s -> %d emotes", slug, len(merged))
        return merged