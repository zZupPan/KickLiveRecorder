"""Kick and Twitch chat recorder — integrated into the streamerREC app (same process).

Watches streamerREC's channel list, records livestream chat (JSONL)
with 7TV emote support, and serves the chat UI under /chatrec.

Wire-up (see entry.py):
    import main
    from chatrec.app import mount
    mount(main.app)
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import mimetypes
import os
import re
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles

import main  # streamerREC app module — same process: shares channels + RECORDINGS_DIR

from . import kick, twitch
from .categories import CategoryTracker
from .disk import DiskGuard
from .live import LiveTracker
from .resume import Resumer
from .notify import Notifier
from .playable import Finalizer
from .seventv import SevenTV
from .thumbs import Thumbnails

log = logging.getLogger("chatrec")

# Chat data lives inside the recordings dir by default → same volume/backup
# as the videos, under a `chatrec/` subfolder.
CHATREC_DIR = Path(os.environ.get("CHATREC_DIR") or (main.RECORDINGS_DIR / "chatrec"))


def _cached_user_id(slug: str):
    """user_id stored in the on-disk 7TV cache for this slug, or None."""
    try:
        cached = json.loads((CHATREC_DIR / slug / "emotes.json").read_text(encoding="utf-8"))
        return cached.get("user_id") or None
    except Exception:
        return None

PAGES = Path(__file__).parent / "pages"

router = APIRouter(prefix="/chatrec")

# Data endpoints follow streamerREC's account: open in guest mode, session
# required once an account exists. The HTML pages stay open — they hold no data.
AUTH = [Depends(main.require_auth)]


def _check_slug(slug: str) -> str:
    """Slugs become directory names — never let one escape CHATREC_DIR."""
    if not re.fullmatch(r"(?:twitch\.)?[A-Za-z0-9_-]{1,100}", slug):
        raise HTTPException(400, "invalid channel")
    return slug


_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _check_day(day: str) -> str:
    if not _DAY_RE.fullmatch(day):
        raise HTTPException(400, "invalid date, expected YYYY-MM-DD")
    return day


# ── storage ───────────────────────────────────────────────────────────────────
class Store:
    """Per-channel JSONL chat logs: <base>/<slug>/YYYY-MM-DD.jsonl"""

    def __init__(self, base: Path):
        self.base = base
        self.base.mkdir(parents=True, exist_ok=True)
        self._queues: dict[str, asyncio.Queue] = {}
        self._writers: dict[str, asyncio.Task] = {}
        self._handles: dict[str, tuple[object, str]] = {}  # slug -> (file, day)

    def note_message(self, slug: str, msg: dict) -> None:
        q = self._queues.setdefault(slug, asyncio.Queue(maxsize=5000))
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            log.warning("chatrec: queue full for %s, dropping message", slug)

    def ensure_writer(self, slug: str) -> None:
        if slug not in self._writers or self._writers[slug].done():
            self._writers[slug] = asyncio.create_task(self._writer(slug))

    async def _writer(self, slug: str) -> None:
        q = self._queues.setdefault(slug, asyncio.Queue())
        try:
            while True:
                msg = await q.get()
                day = str(msg.get("t") or "")[:10]
                if not _DAY_RE.fullmatch(day):   # becomes a file name
                    day = dt.datetime.now(dt.UTC).date().isoformat()
                fh, cur_day = self._handles.get(slug, (None, None))
                if fh is None or cur_day != day:
                    if fh is not None:
                        with contextlib.suppress(OSError):
                            fh.close()
                    d = self.base / slug
                    d.mkdir(parents=True, exist_ok=True)
                    fh = open(d / f"{day}.jsonl", "a", encoding="utf-8")
                    self._handles[slug] = (fh, day)
                fh.write(json.dumps(msg, ensure_ascii=False) + "\n")
                fh.flush()
        except asyncio.CancelledError:
            fh, _ = self._handles.pop(slug, (None, None))
            if fh is not None:
                with contextlib.suppress(OSError):
                    fh.close()
            raise

    def log_path(self, slug: str, day: str) -> Path:
        return self.base / slug / f"{day}.jsonl"

    def read_messages(self, slug: str, day: str, limit: int = 500) -> list:
        f = self.log_path(slug, day)
        if not f.exists():
            return []
        with open(f, encoding="utf-8") as fh:
            lines = deque(fh, maxlen=limit)
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
        return out

    def read_range(self, slug: str, start: float, end: float):
        """Yield all messages with start <= time <= end (unix seconds), across days."""
        first, last = (dt.datetime.fromtimestamp(x, dt.UTC).date().isoformat()
                       for x in (start, end))
        for day in reversed(self.days_available(slug)):
            if not first <= day <= last:
                continue
            with open(self.log_path(slug, day), encoding="utf-8") as fh:
                for ln in fh:
                    try:
                        msg = json.loads(ln)
                        ts = dt.datetime.fromisoformat(msg["t"]).timestamp()
                    except (ValueError, KeyError, TypeError):
                        continue
                    if start <= ts <= end:
                        yield msg

    def days_available(self, slug: str) -> list[str]:
        d = self.base / slug
        if not d.exists():
            return []
        return sorted((p.stem for p in d.glob("*.jsonl")), reverse=True)


store = Store(CHATREC_DIR)
seventv = SevenTV(CHATREC_DIR)


async def _handle_kick(ch: kick.KickChannel, msg: dict) -> None:
    sender = msg.get("sender") or {}
    ident = sender.get("identity") or {}
    badges = []
    for b in (ident.get("badges_v2") or ident.get("badges") or []):
        badges.append({"name": b.get("name", ""), "image": b.get("image_url", "")})
    store.note_message(ch.slug, {
        "t": msg.get("created_at"),
        "id": msg.get("id"),
        "user": sender.get("username", ""),
        "color": ident.get("color") or "",
        "badges": badges,
        "content": msg.get("content", ""),
    })
    store.ensure_writer(ch.slug)


async def _handle_twitch(ch: twitch.TwitchChannel, msg: dict) -> None:
    store.note_message(ch.slug, msg)
    store.ensure_writer(ch.slug)


PLATFORMS = {"kick": kick, "twitch": twitch}
managers = {"kick": kick.KickChatManager(_handle_kick),
            "twitch": twitch.TwitchChatManager(_handle_twitch)}
guard = DiskGuard(main)
thumbs = Thumbnails(main)
resumer = Resumer(main, guard.blocked)
finalizer = Finalizer(main, guard, resumer)
notifier = Notifier(main, guard, finalizer, managers)


# ── channel watching (in-process — no state file involved) ───────────────────
def _slug_of(ch: dict) -> str:
    m = re.search(r"kick\.com/([\w.-]+)", ch.get("url") or "")
    if m:
        return m.group(1).strip(".").lower()
    for key in ("username", "display_name"):
        u = (ch.get(key) or "").strip()
        if re.fullmatch(r"[\w.-]{2,}", u):
            return u.lower()
    return ""


def _platform_of(slug: str) -> str:
    return "twitch" if slug.startswith(twitch.PREFIX) else "kick"


def _chat_slug(ch: dict) -> str:
    """Storage key of the channel's chat, or "" when its chat cannot be recorded."""
    platform = (ch.get("platform") or "").lower()
    if platform == "kick":
        return _slug_of(ch)
    login = twitch.login_of(ch.get("url")) if platform == "twitch" else ""
    return twitch.PREFIX + login if login else ""


async def watch_loop() -> None:
    """Record chat for every Kick and Twitch channel streamerREC monitors."""
    missing: dict[str, float] = {}  # channel that does not exist -> time of the next try
    while True:
        try:
            desired: dict[str, str] = {}
            for _cid, ch in list(getattr(main, "channels", {}).items()) if not guard.paused else []:
                slug = _chat_slug(ch) if ch.get("monitoring", True) else ""
                if slug:
                    desired[slug] = _cid
            for slug in desired:
                platform = _platform_of(slug)
                manager = managers[platform]
                if slug not in manager.channels and time.monotonic() >= missing.get(slug, 0):
                    try:
                        ch = await manager.add_channel(slug)
                    except Exception as exc:
                        log.warning("chatrec: cannot watch %s: %s", slug, exc)
                        if isinstance(exc, ValueError):
                            missing[slug] = time.monotonic() + 300
                        continue
                    asyncio.create_task(seventv.get_emotes(ch.user_id, slug, platform))
                    store.ensure_writer(slug)
                    log.info("chatrec: recording chat for %s", slug)
            for manager in managers.values():
                for slug in list(manager.channels):
                    if slug not in desired:
                        await manager.remove_channel(slug)
                        log.info("chatrec: stopped chat for %s (%s)", slug,
                                 "disk limit" if guard.paused else "removed/unmonitored")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("chatrec: watch pass failed: %s", exc)
        await asyncio.sleep(10)


# ── API ──────────────────────────────────────────────────────────────────────
@router.get("/status", dependencies=AUTH)
async def status() -> dict:
    out = {}
    for platform, manager in managers.items():
        for slug in manager.channels:
            out[slug] = {
                "platform": platform,
                "connected": manager.connected,
                "live": any(c.get("is_live") for c in main.channels.values() if _chat_slug(c) == slug),
                "days": store.days_available(slug)[:7],
            }
    active = [m for m in managers.values() if m.channels] or [managers["kick"]]
    return {
        "connected": all(m.connected for m in active),
        "last_error": "; ".join(f"{m.name}: {m.last_error}" for m in active if m.last_error) or None,
        "chat_dir": str(CHATREC_DIR),
        "channels": out,
    }


@router.get("/messages/{slug}", dependencies=AUTH)
def messages(slug: str,
                   date: str = Query("", description="YYYY-MM-DD, default today"),
                   limit: int = Query(500, ge=1, le=2000)) -> dict:
    _check_slug(slug)
    day = _check_day(date) if date else dt.datetime.now(dt.UTC).date().isoformat()
    msgs = store.read_messages(slug, day, limit=limit)
    return {"slug": slug, "date": day, "count": len(msgs), "messages": msgs}


_MAX_TS = 4102444800  # 2100-01-01, keeps datetime conversion in range


@router.get("/replay/{slug}", dependencies=AUTH)
def replay(slug: str,
           start: float = Query(..., ge=0, le=_MAX_TS, description="unix seconds"),
           end: float = Query(_MAX_TS, ge=0, le=_MAX_TS, description="unix seconds")) -> Response:
    """Complete chat of a time window (no message limit), for the offline player.

    Sent while it is read, so that even a whole chat history needs little memory.
    """
    _check_slug(slug)

    def body():
        count, part = 0, [f'{{"slug": {json.dumps(slug)}, "messages": [']
        for msg in store.read_range(slug, start, end):
            part.append((", " if count else "") + json.dumps(msg))
            count += 1
            if len(part) >= 500:
                yield "".join(part)
                part = []
        yield "".join(part) + f'], "count": {count}}}'

    return StreamingResponse(body(), media_type="application/json")


@router.get("/emotes/{slug}", dependencies=AUTH)
async def channel_emotes(slug: str) -> dict:
    _check_slug(slug)
    platform = _platform_of(slug)
    ch = managers[platform].channels.get(slug)
    if ch is not None:
        user_id = ch.user_id
    else:
        # Channel not currently monitored (e.g. replaying an old recording):
        # reuse the user_id from the on-disk 7TV cache, else resolve on demand
        # (the channel APIs also work for offline channels).
        user_id = _cached_user_id(slug)
        if user_id is None:
            try:
                user_id = (await PLATFORMS[platform].resolve_channel(slug)).user_id
            except Exception:
                raise HTTPException(404, "channel not being recorded")
    emotes = await seventv.get_emotes(user_id, slug, platform)
    return {"slug": slug, "count": len(emotes), "emotes": emotes}


@router.get("/download/{slug}", dependencies=AUTH)
async def download(slug: str, date: str = Query(..., description="YYYY-MM-DD")) -> FileResponse:
    f = store.log_path(_check_slug(slug), _check_day(date))
    if not f.exists():
        raise HTTPException(404, "no log for that date")
    return FileResponse(f, media_type="application/json",
                        filename=f"{slug}-{date}.jsonl")


# ── pages ────────────────────────────────────────────────────────────────────
@router.get("", response_class=HTMLResponse, include_in_schema=False)
async def page_index() -> str:
    return (PAGES / "index.html").read_text(encoding="utf-8")


@router.get("/watch", include_in_schema=False)
async def page_watch_list() -> RedirectResponse:
    """Old recording list; recordings are opened from the main UI now."""
    return RedirectResponse("/#recordings")


@router.get("/watch/{rec_id}", response_class=HTMLResponse, include_in_schema=False)
async def page_watch(rec_id: str) -> str:
    """Player for one recording with synced chat."""
    return (PAGES / "watch.html").read_text(encoding="utf-8")


@router.get("/view/{slug}", response_class=HTMLResponse, include_in_schema=False)
async def page_view(slug: str) -> str:
    return (PAGES / "view.html").read_text(encoding="utf-8")


# ── mount ────────────────────────────────────────────────────────────────────
# ── range-capable recording file serving ──────────────────────────────────────
# Starlette's FileResponse ignores Range headers (only StaticFiles honours them),
# so browser <video> seeking via /api/download is broken. This endpoint streams
# recording files with proper 206/Range support. It lives under /api/ so
# AuthMiddleware protects it like streamrec's own endpoints, and it is inserted
# at the FRONT of the route table in mount() (StaticFiles at "/" would shadow it).

_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
_CHUNK = 1 << 20  # 1 MiB


async def _rec_file(rec_id: str, request: Request) -> Response:
    rec = getattr(main, "recordings", {}).get(rec_id)
    if not rec:
        raise HTTPException(404, "no such recording")
    root = Path(main.RECORDINGS_DIR).resolve()
    try:
        fp = Path(rec.get("filepath") or "").resolve()
        fp.relative_to(root)  # escape-proof: only files under RECORDINGS_DIR
    except (ValueError, OSError):
        raise HTTPException(404, "file not found")
    if not fp.is_file():
        raise HTTPException(404, "file not found")

    size = fp.stat().st_size
    ctype = mimetypes.guess_type(fp.name)[0] or "video/mp4"
    base = {
        "Accept-Ranges": "bytes",
        "Content-Type": ctype,
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(fp.name)}",   # headers are Latin-1 only
    }

    def stream(start: int, length: int):
        remaining = length
        with open(fp, "rb") as f:
            f.seek(start)
            while remaining > 0:
                chunk = f.read(min(_CHUNK, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    rng = _RANGE_RE.match((request.headers.get("range") or "").strip())
    if rng and (rng.group(1) or rng.group(2)):
        a, b = rng.group(1), rng.group(2)
        if a:
            start = int(a)
            end = int(b) if b else size - 1
        else:  # suffix form: bytes=-N
            end = size - 1
            start = max(0, size - int(b))
        end = min(end, size - 1)
        if start >= size or start > end:
            return Response(status_code=416,
                            headers={**base, "Content-Range": f"bytes */{size}"})
        return StreamingResponse(
            stream(start, end - start + 1), status_code=206,
            headers={**base, "Content-Range": f"bytes {start}-{end}/{size}",
                     "Content-Length": str(end - start + 1)},
        )
    return StreamingResponse(stream(0, size),
                             headers={**base, "Content-Length": str(size)})


async def _thumb(rec_id: str) -> Response:
    p = thumbs.path(rec_id)
    if not p:
        raise HTTPException(404, "no picture")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


async def _playable(rec_id: str) -> dict:
    if rec_id not in main.recordings:
        raise HTTPException(404, "no such recording")
    return finalizer.status(rec_id)


async def _disk_limit() -> dict:
    return guard.status()


class WebRoot(StaticFiles):
    """Only the web page itself. Upstream serves its whole program folder, which is also
    the home of the service user, where yt-dlp may cache logins of other sites."""

    def lookup_path(self, path: str):
        return super().lookup_path(path) if os.path.normpath(path) in (".", "index.html") else ("", None)


def _restrict_static(app) -> None:
    root = next(r for r in app.router.routes if getattr(r, "name", "") == "static")
    if Path(root.app.directory).resolve() == Path(main.__file__).resolve().parent:
        root.app = WebRoot(directory=root.app.directory, html=True)


def mount(app) -> None:
    """Attach the chat recorder to a streamerREC FastAPI app (same process).

    Routes are inserted at the FRONT of the route table: streamerREC mounts
    StaticFiles(html=True) at "/", which would otherwise shadow /chatrec/*.
    The lifespan is wrapped so the watch task starts/stops with the server.
    """
    file_route = APIRoute("/api/files/{rec_id}", _rec_file,
                          methods=["GET"], include_in_schema=False)
    disk_route = APIRoute("/api/disk-limit", _disk_limit, methods=["GET"], include_in_schema=False)
    thumb_route = APIRoute("/api/thumb/{rec_id}", _thumb, methods=["GET"], include_in_schema=False)
    playable_route = APIRoute("/api/playable/{rec_id}", _playable, methods=["GET"], include_in_schema=False)
    notify_routes = [APIRoute("/api/notifications", notifier.get, methods=["GET"], include_in_schema=False),
                     APIRoute("/api/notifications", notifier.save, methods=["PUT"], include_in_schema=False),
                     APIRoute("/api/notifications/test", notifier.test, methods=["POST"], include_in_schema=False)]
    app.router.routes[0:0] = [file_route, disk_route, thumb_route, playable_route, *notify_routes] + list(router.routes)
    _restrict_static(app)
    main._start_blocked = guard.blocked
    main._resumer = resumer
    orig = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app_):
        async with orig(app_):
            await asyncio.to_thread(finalizer.recover)
            if not main.ACCOUNT_FILE.exists():
                log.warning("There is no account yet: anyone who can reach this port controls the recorder. "
                            "Create an account in the web UI.")
            for manager in managers.values():
                manager.start()
            tasks = [asyncio.create_task(guard.loop()),
                     asyncio.create_task(watch_loop()),
                     asyncio.create_task(LiveTracker(main, _slug_of).loop()),
                     asyncio.create_task(CategoryTracker(main, _chat_slug).loop()),
                     asyncio.create_task(thumbs.loop()),
                     asyncio.create_task(finalizer.loop()),
                     asyncio.create_task(notifier.loop())]
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await asyncio.gather(*(m.stop() for m in managers.values()))

    app.router.lifespan_context = lifespan
