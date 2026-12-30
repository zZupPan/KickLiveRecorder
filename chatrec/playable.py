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
import json
import logging
import time
import uuid
from pathlib import Path

from . import sync
from .resume import single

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


async def run(*cmd: str) -> tuple[bytes, str]:
    proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), 120)
    except asyncio.TimeoutError:
        raise RuntimeError(f"{cmd[0]} takes too long") from None
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    return out, err.decode("utf-8", "replace")


async def ffprobe(path: Path, entries: str) -> dict:
    out, _ = await run("ffprobe", "-v", "error", "-show_entries", entries, "-of", "json", str(path))
    return json.loads(out or b"{}")


async def probe(path: Path, clock: float) -> tuple[float, tuple]:
    """(length in s, format) of a recorded file; files of the same format can be joined.
    `clock` is how long recording it took."""
    try:
        info = await ffprobe(path, "format=duration:stream=codec_type,codec_name,width,height,pix_fmt,sample_rate,channels")
        seconds = float(info["format"]["duration"])
    except (RuntimeError, ValueError, KeyError):
        return 0.0, ()
    streams = [s for s in info.get("streams", []) if s.get("codec_type") in ("video", "audio")]
    if not any(s["codec_type"] == "video" for s in streams):
        return 0.0, ()
    if seconds > clock + 120:   # broken times, see FIX_TIMES
        seconds = clock
    keys = ("codec_name", "width", "height", "pix_fmt", "sample_rate", "channels")
    # Joining MPEG-TS with real MP4 would lose the sound.
    return seconds, (is_raw(path), *sorted(tuple(str(s.get(k)) for k in keys) for s in streams))


class Finalizer:
    def __init__(self, main, guard, resumer=None):
        self.main, self.guard, self.resumer = main, guard, resumer
        self._parts: dict[str, set[str]] = {}   # id -> files not joined yet
        self._ok: set[tuple] = set()       # (id, file) known to be playable
        self._failed: set[tuple] = set()   # tried again after a restart
        self._waiting: dict[str, int] = {}  # id -> bytes of free space needed
        self._current: tuple | None = None  # (id, source size, output)

    # -- state for the player ------------------------------------------------
    def status(self, rid: str) -> dict:
        rec = self.main.recordings.get(rid) or {}
        path = Path(rec.get("filepath") or "")
        if path.suffix != ".mp4" or (rid, str(path)) in self._ok or not (is_raw(path) or rec.get("parts")):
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
            if self.resumer and rec.get("status") != "archived" and (rec.get("parts") or rec.get("part")) \
                    and self.resumer.recover(rec):
                log.info("recording %s: %d file(s) to finish", rid, len(rec.get("parts") or "1"))
                continue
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
        self._forget()
        todo = []
        for rid, rec in list(self.main.recordings.items()):
            key = (rid, rec.get("filepath") or "")
            path = Path(key[1])
            if path.suffix != ".mp4" or key in self._ok or key in self._failed or not self._finished(rid, rec):
                continue
            if rec.get("parts") or is_raw(path):
                todo.append((rec.get("ended_at") or 0, rid, path))
            elif path.is_file():
                self._ok.add(key)
        self._waiting = {k: v for k, v in self._waiting.items() if any(k == t[1] for t in todo)}
        for _, rid, path in sorted(todo, reverse=True):
            rec = self.main.recordings.get(rid)
            if not rec or not path.is_file():
                continue
            if rec.get("parts"):
                await self._sort(rid, rec, path)
            parts = rec.get("parts") or []
            size = path.stat().st_size + sum(Path(p["path"]).stat().st_size for p in parts[1:])
            if self._has_space(size):
                self._waiting.pop(rid, None)
                await self._convert(rid, path, size, parts)
                return   # look again, a newer recording may have finished
            if rid not in self._waiting:
                log.warning("playable: %s needs %.1f GB of free space to be converted", path.name, size / 1e9)
            self._waiting[rid] = size + SPARE

    # -- recordings made of several files, see resume.py -----------------------
    def _forget(self) -> None:
        """Delete the remaining files of recordings that were deleted before they were joined."""
        recs = self.main.recordings
        now = {rid: {p["path"] for p in r["parts"]} for rid, r in recs.items() if r.get("parts")}
        for rid, paths in self._parts.items():
            if rid not in recs:
                used = {r.get("filepath") for r in recs.values()}.union(*now.values())
                for p in paths - used:
                    Path(p).unlink(missing_ok=True)
        self._parts = now

    async def _sort(self, rid: str, rec: dict, path: Path) -> None:
        """Measure the files. The first one that does not match, for example after a change
        of the resolution, and all after it become a recording of their own."""
        parts = rec["parts"]
        parts[0]["path"] = str(path)   # it may have been archived meanwhile
        kept, form = [], None
        for i, p in enumerate(parts):
            file = Path(p["path"])
            if i and not file.is_file():
                continue
            p["seconds"], this = await probe(file, p["end"] - p["at"])
            if i and not p["seconds"]:
                log.warning("playable: %s has no usable picture and sound, left out", file.name)
                continue
            if form and this != form:
                self._split(rid, rec, parts[i:])
                break
            form = this
            kept.append(p)
        if len(kept) > 1:
            rec["parts"] = kept
        else:
            rec["parts"] = kept
            single(rec)
        rec.update(ended_at=kept[-1]["end"], bytes=sum(p["bytes"] for p in kept))
        self.main._save_state()

    def _split(self, rid: str, rec: dict, parts: list[dict]) -> None:
        new, at = uuid.uuid4().hex[:8], parts[0]["at"]
        cats = rec.get("categories") or []
        first = next((c for c in reversed(cats) if c["t"] <= at), None)
        copy = {k: v for k, v in rec.items() if k not in ("notify", "gaps", "part", "waiting_since", "sync")}
        copy.update(id=new, split_from=rid, created_at=at, started_at=at, log=[], parts=parts,
                    filepath=parts[0]["path"], filename=Path(parts[0]["path"]).name,
                    bytes=sum(p["bytes"] for p in parts), ended_at=parts[-1]["end"],
                    categories=([{**first, "t": at}] if first else []) + [c for c in cats if c["t"] > at])
        if len(parts) == 1:
            single(copy)
        self.main.recordings[new] = copy
        log.info("playable: %s continues as recording %s, its files cannot be joined", rid, new)

    async def _check_joined(self, out: Path, parts: list[dict], starts: list[float]) -> None:
        """Both tracks must be complete and the picture must be readable after every join."""
        end = starts[-1] + parts[-1]["seconds"]
        info = await ffprobe(out, "stream=codec_type,duration")
        for s in info.get("streams", []):
            if abs(float(s.get("duration") or 0) - end) > 3 + end * 0.002:
                raise RuntimeError(f"joined {s['codec_type']} lasts {s.get('duration')} s instead of {end:.0f}")
        for at in starts[1:]:
            _, err = await run("nice", "-n", "10", "ffmpeg", "-nostdin", "-v", "error", "-ss", f"{at:.3f}", "-t", "4",
                               "-i", str(out), "-f", "null", "-")
            if err.count("\n") > 20:
                raise RuntimeError(f"joined file is damaged at {at:.0f} s")

    async def _convert(self, rid: str, path: Path, size: int, parts: list[dict] = ()) -> None:
        out = path.with_name(path.name + SUFFIX)
        todo = path.with_name(path.name + ".list" + SUFFIX)
        source, starts = ("-i", str(path)), []
        self._current = (rid, size, out)
        begun = time.monotonic()
        proc = None
        try:
            if parts:
                # An interruption stays in the video as a still picture, so that the
                # time in the video matches the clock, which chat and categories follow.
                for p in parts:
                    starts.append(max(starts[-1] + parts[len(starts) - 1]["seconds"], sync.began(p) - sync.began(parts[0])) if starts else 0.0)
                lines = []
                for i, p in enumerate(parts):
                    lines.append("file '" + p["path"].replace("'", "'\\''") + "'")
                    if i + 1 < len(parts):
                        lines.append(f"duration {starts[i + 1] - starts[i]:.3f}")
                todo.write_text("\n".join(lines) + "\n", encoding="utf-8")
                source = ("-f", "concat", "-safe", "0", "-i", str(todo))
            proc = await asyncio.create_subprocess_exec(
                "nice", "-n", "10", "ffmpeg", "-nostdin", "-v", "error", "-y", *source,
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
            if parts:
                await self._check_joined(out, parts, starts)
            rec = self.main.recordings.get(rid)
            if not rec or rec.get("filepath") != str(path) or not path.exists():
                return   # deleted or moved meanwhile; a moved file is found again
            out.replace(path)
            rec["bytes"] = path.stat().st_size
            if parts:
                begin = rec.get("started_at") or parts[0]["at"]
                gaps = [(begin + starts[i] + p["seconds"], begin + starts[i + 1]) for i, p in enumerate(parts[:-1])]
                rec["gaps"] = [{"from": a, "to": b} for a, b in gaps if b - a >= 1]
                del rec["parts"]
                if found := sync.join(parts, starts):
                    rec["sync"] = found
                for p in parts[1:]:
                    Path(p["path"]).unlink(missing_ok=True)
            self._ok.add((rid, str(path)))
            self.main._save_state()
            log.info("playable: " + (f"joined {len(parts)} files into" if parts else "converted") + " %s (%.1f GB) in %.0f s", path.name, size / 1e9, time.monotonic() - begun)
        except (RuntimeError, OSError) as exc:
            rec = self.main.recordings.get(rid)
            if parts and rec and rec.get("parts"):
                log.warning("playable: cannot join the files of %s, keeping them apart: %s", rid, exc)
                for p in parts[1:]:
                    self._split(rid, rec, [p])
                single(rec)
                rec.update(bytes=parts[0]["bytes"], ended_at=parts[0]["end"])
                self.main._save_state()
            elif path.exists():
                self._failed.add((rid, str(path)))
                log.warning("playable: cannot convert %s: %s", path.name, exc)
        finally:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            out.unlink(missing_ok=True)
            todo.unlink(missing_ok=True)
            self._current = None
