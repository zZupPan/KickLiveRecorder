"""Save one picture from every finished recording for the Recordings list.

Pictures are <recordings>/thumbs/<recording id>.jpg, served as /api/thumb/<id>.
They are made one at a time in the background, also for recordings that existed
before, and removed together with their recording.
"""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

log = logging.getLogger("chatrec")

PAUSE = 10            # s between passes over the recordings
TIMEOUT = 60          # s for one ffmpeg call
POSITIONS = (0.3, 0.6, 0.1, 0)   # parts of the length to try, in this order
MIN_BYTES = 4000      # a smaller picture is practically one color, e.g. black


async def grab(video: str, at: float, out: Path) -> int:
    """Save the key frame before second `at`; returns the picture's size, 0 = none."""
    out.unlink(missing_ok=True)
    proc = await asyncio.create_subprocess_exec(
        "nice", "-n", "15", "ffmpeg", "-v", "error", "-y", "-threads", "1", "-noaccurate_seek", "-ss", f"{at:.1f}",
        "-i", video, "-an", "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "5", "-f", "mjpeg", str(out),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(proc.wait(), TIMEOUT)
    except asyncio.TimeoutError:
        return 0
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    return out.stat().st_size if out.exists() else 0


class Thumbnails:
    def __init__(self, main, grab=grab):
        self.main, self.grab = main, grab
        self.dir = Path(main.RECORDINGS_DIR) / "thumbs"
        self._failed: set[tuple] = set()   # (id, file) without a usable picture; tried again after a restart

    def path(self, rec_id: str) -> Path | None:
        """The recording's picture, None if there is none."""
        if rec_id not in self.main.recordings or not re.fullmatch(r"[\w-]+", rec_id):
            return None
        p = self.dir / f"{rec_id}.jpg"
        return p if p.is_file() else None

    async def loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("thumbnails: pass failed: %s", exc)
            await asyncio.sleep(PAUSE)

    def _finished(self, rid: str, rec: dict) -> bool:
        # The channel lets go of a recording once its file has been post-processed.
        ch = self.main.channels.get(rec.get("channel_id")) or {}
        return rec.get("status") in ("completed", "archived", "error") and ch.get("recording_id") != rid

    async def tick(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        for rid, rec in list(self.main.recordings.items()):
            video = rec.get("filepath") or ""
            if self._finished(rid, rec) and (rid, video) not in self._failed and not self.path(rid) \
                    and re.fullmatch(r"[\w-]+", rid) and video and Path(video).is_file():
                if not await self._make(rid, rec, video):
                    self._failed.add((rid, video))
        for p in self.dir.glob("*.jpg"):
            if p.stem not in self.main.recordings:
                p.unlink(missing_ok=True)

    async def _make(self, rid: str, rec: dict, video: str) -> bool:
        length = max(0, (rec.get("ended_at") or 0) - (rec.get("started_at") or rec.get("ended_at") or 0))
        new, best, best_size = self.dir / f"{rid}.new", self.dir / f"{rid}.best", 0
        try:
            for part in POSITIONS:
                size = await self.grab(video, length * part, new)
                if size > best_size:
                    new.replace(best)
                    best_size = size
                if best_size >= MIN_BYTES:
                    break
            if best_size:
                best.replace(self.dir / f"{rid}.jpg")
            return bool(best_size)
        finally:
            new.unlink(missing_ok=True)
            best.unlink(missing_ok=True)
