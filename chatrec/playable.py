"""Turn finished recordings into files a browser can play.

A stopped recording is raw MPEG-TS under an .mp4 name, which browsers refuse. The
streams are copied into a real MP4 in the background, one file at a time, newest
first. There is no time limit, because a long recording takes long on a slow disk;
upstream gave up after 5 minutes (see patches/11-remux.py). Files that were left raw
earlier, also by a restart, are found and converted the same way.

The index stays at the end of the file: browsers fetch it with a range request, and
moving it to the front would mean writing the whole file twice.
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

log = logging.getLogger("chatrec")

PAUSE = 3                 # s between passes over the recordings
STALLED = 900             # s without any output before ffmpeg is given up
SPARE = 200 * 1024 ** 2   # bytes that must stay free
SUFFIX = ".remux.tmp"

# Where Twitch splices another piece into a stream, single frames can carry a display time
# many hours ahead. MP4 cannot store that and ffmpeg gives up, so such a frame is shown at
# its decoding time instead. Files without such frames come out exactly the same.
FIX_TIMES = ("-bsf:v", "setts=pts='if(gt((PTS-DTS)*TB,10)*not(eq(DTS,NOPTS)),DTS,PTS)'")


def is_raw(path: Path) -> bool:
    """True for MPEG-TS: packets of 188 bytes, each starting with 0x47."""
    try:
        with open(path, "rb") as f:
            head = f.read(188 * 4 + 1)
    except OSError:
        return False
    return len(head) > 188 and all(head[i] == 0x47 for i in range(0, len(head), 188))


class Finalizer:
    def __init__(self, main, guard):
        self.main, self.guard = main, guard
        self._ok: set[tuple] = set()       # (id, file) known to be playable
        self._failed: set[tuple] = set()   # tried again after a restart
        self._waiting: dict[str, int] = {}  # id -> bytes of free space needed
        self._current: tuple | None = None  # (id, source size, output)

    # -- state for the player ------------------------------------------------
    def status(self, rid: str) -> dict:
        rec = self.main.recordings.get(rid) or {}
        path = Path(rec.get("filepath") or "")
        if path.suffix != ".mp4" or (rid, str(path)) in self._ok or not is_raw(path):
            return {"state": "ready"}
        if (rid, str(path)) in self._failed:
            return {"state": "failed"}
        if self._current and self._current[0] == rid:
            _, size, out = self._current
            done = out.stat().st_size if out.exists() else 0
            return {"state": "preparing", "percent": min(99, 100 * done // max(1, size))}
        if rid in self._waiting:
            return {"state": "no_space", "need": self._waiting[rid]}
        return {"state": "queued"}

    # -- work ----------------------------------------------------------------
    def recover(self) -> None:
        """Close recordings that were still running when the server was killed."""
        root = Path(self.main.RECORDINGS_DIR)
        for tmp in root.rglob("*" + SUFFIX):
            tmp.unlink(missing_ok=True)
        for rid, rec in self.main.recordings.items():
            if rec.get("status") not in ("recording", "starting") or rec.get("pid"):
                continue
            path = Path(rec.get("filepath") or "")
            if not rec.get("filepath"):
                path = next((p for p in root.rglob(f"*{rid}*.*") if p.suffix in (".mp4", ".ts", ".mkv")), path)
            if path.is_file() and path.stat().st_size:
                rec.update(status="completed", filepath=str(path), filename=path.name,
                           bytes=path.stat().st_size, ended_at=path.stat().st_mtime)
            else:
                rec.update(status="error", error="Interrupted by a restart",
                           ended_at=rec.get("ended_at") or rec.get("started_at") or rec.get("created_at"))
            log.info("recording %s was interrupted by a restart: %s", rid, rec["status"])

    async def loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("playable: pass failed: %s", exc)
            await asyncio.sleep(PAUSE)

    def _finished(self, rid: str, rec: dict) -> bool:
        ch = self.main.channels.get(rec.get("channel_id")) or {}
        return rec.get("status") in ("completed", "archived", "error") and ch.get("recording_id") != rid

    def _has_space(self, size: int) -> bool:
        now = self.guard._read()
        if now is None:
            return True
        _, used, free = now
        limit = self.guard.limit
        # Passing the disk limit would stop all running recordings.
        return free > size + SPARE and not (limit and 100 * (used + size) / ((used + free) or 1) >= limit)

    async def tick(self) -> None:
        todo = []
        for rid, rec in list(self.main.recordings.items()):
            key = (rid, rec.get("filepath") or "")
            path = Path(key[1])
            if path.suffix != ".mp4" or key in self._ok or key in self._failed or not self._finished(rid, rec):
                continue
            if is_raw(path):
                todo.append((rec.get("ended_at") or 0, rid, path))
            elif path.is_file():
                self._ok.add(key)
        self._waiting = {k: v for k, v in self._waiting.items() if any(k == t[1] for t in todo)}
        for _, rid, path in sorted(todo, reverse=True):
            size = path.stat().st_size
            if self._has_space(size):
                self._waiting.pop(rid, None)
                await self._convert(rid, path, size)
                return   # look again, a newer recording may have finished
            if rid not in self._waiting:
                log.warning("playable: %s needs %.1f GB of free space to be converted", path.name, size / 1e9)
            self._waiting[rid] = size + SPARE

    async def _convert(self, rid: str, path: Path, size: int) -> None:
        out = path.with_name(path.name + SUFFIX)
        self._current = (rid, size, out)
        begun = time.monotonic()
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "nice", "-n", "10", "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(path),
                "-c", "copy", *FIX_TIMES, "-f", "mp4", str(out),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            seen, since = -1, time.monotonic()
            while proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except asyncio.TimeoutError:
                    done = out.stat().st_size if out.exists() else 0
                    if done != seen:
                        seen, since = done, time.monotonic()
                    elif time.monotonic() - since > STALLED:
                        raise RuntimeError("ffmpeg stalled")
            # A complete copy is a little smaller than the source, never half of it.
            if proc.returncode or not out.exists() or out.stat().st_size < size / 2:
                raise RuntimeError(f"ffmpeg exit code {proc.returncode}")
            rec = self.main.recordings.get(rid)
            if not rec or rec.get("filepath") != str(path) or not path.exists():
                return   # deleted or moved meanwhile; a moved file is found again
            out.replace(path)
            rec["bytes"] = path.stat().st_size
            self._ok.add((rid, str(path)))
            self.main._save_state()
            log.info("playable: converted %s (%.1f GB) in %.0f s", path.name, size / 1e9, time.monotonic() - begun)
        except (RuntimeError, OSError) as exc:
            if path.exists():
                self._failed.add((rid, str(path)))
                log.warning("playable: cannot convert %s: %s", path.name, exc)
        finally:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            out.unlink(missing_ok=True)
            self._current = None
