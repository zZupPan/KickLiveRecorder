"""Keep one recording going when a stream drops and comes back.

With the setting `resume_minutes` above 0, an MP4 recording of a Kick or Twitch stream
that ends by itself stays open: the channel is checked every CHECK seconds and, once it
is live again, the next file is recorded into the same recording. When the stream stays
away for longer, or the recording is stopped, it is closed and chatrec/playable.py joins
the files. patches/15-resume.py calls this from streamerREC's run_recording.

While that goes on, the recording has these extra keys:
  part           {"stem", "at"}: file being written (without its ending) and its start
  parts          [{"path", "at", "end", "bytes", "sync"}, ...]: finished files, in order
  waiting_since  end of the last file, only while waiting for the stream
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from . import sync

log = logging.getLogger("chatrec")

PLATFORMS = ("kick", "twitch")
CHECK = 10       # s between checks whether the stream is back
FIRST_CHECK = 2  # s after the drop; many last only a moment
MAX_MINUTES = 60


def earlier(rec: dict) -> int:
    """Bytes in the finished files of a recording that is still running."""
    return sum(p["bytes"] for p in rec.get("parts") or ())


def close(rec: dict) -> None:
    """Finish a recording that consists of rec["parts"]."""
    parts = rec["parts"]
    rec.pop("waiting_since", None)
    rec.pop("part", None)
    rec.pop("error", None)
    rec.update(status="completed", filepath=parts[0]["path"], filename=Path(parts[0]["path"]).name,
               bytes=earlier(rec), ended_at=parts[-1]["end"])
    if len(parts) == 1:
        single(rec)


def single(rec: dict) -> None:
    """Only the first file is left, so the recording is an ordinary one."""
    if found := rec.pop("parts")[0].get("sync"):
        rec["sync"] = found


class Resumer:
    def __init__(self, main, blocked):
        self.main, self.blocked = main, blocked

    @property
    def minutes(self) -> int:
        try:
            return min(MAX_MINUTES, max(0, int(self.main.settings.get("resume_minutes") or 0)))
        except (TypeError, ValueError):
            return 0

    def wanted(self, rec: dict) -> bool:
        return self.minutes > 0 and rec.get("format") == "mp4" and (rec.get("platform") or "").lower() in PLATFORMS

    def begin(self, rec: dict, stem: str) -> None:
        """A file is about to be recorded."""
        rec.pop("waiting_since", None)
        sync.begin(rec)
        if rec.get("parts") or self.wanted(rec):
            rec["part"] = {"stem": stem, "at": time.time()}
            self.main._save_state()

    def _time_is_up(self, rec: dict) -> bool:
        ch = self.main.channels.get(rec.get("channel_id")) or {}
        limit = int(ch.get("max_duration") or self.main.settings.get("max_duration") or 0) * 60
        return bool(limit) and time.time() - (rec.get("started_at") or time.time()) >= limit

    def _over(self, rec: dict) -> bool:
        return bool(rec.get("stopping")) or rec.get("status") != "recording" or not self.wanted(rec) \
            or rec.get("channel_id") not in self.main.channels or self._time_is_up(rec) \
            or time.time() - rec["waiting_since"] > 60 * self.minutes

    async def again(self, rec: dict) -> bool:
        """A file has ended. True = the stream is back, record the next one."""
        part = rec.pop("part", None)
        found = sync.end(rec)
        path = Path(rec.get("filepath") or "")
        if part and rec.get("filepath") and path.is_file() and path.stat().st_size:
            rec.setdefault("parts", []).append(
                {"path": str(path), "at": part["at"], "end": rec["ended_at"], "bytes": path.stat().st_size, "sync": found})
        if not rec.get("parts"):
            if found:
                rec["sync"] = found
            return False   # nothing recorded yet: streamerREC's own retry takes care of it
        back = False
        if rec.get("error") != "Cancelled" and not rec.get("stopping"):
            rec.update(status="recording", waiting_since=rec["parts"][-1]["end"], bytes=earlier(rec), speed=None)
            rec.pop("error", None)
            rec["log"].append(f"[StreamRec] Stream interrupted, waiting up to {self.minutes} min for it to return.")
            self.main._save_state()
            back = await self._wait(rec)
        if back:
            rec["log"].append("[StreamRec] The stream is back, the recording continues.")
            rec["filepath"] = rec["filename"] = None
            return True
        close(rec)
        return False

    async def _wait(self, rec: dict) -> bool:
        proxy = (self.main.channels.get(rec.get("channel_id")) or {}).get("proxy") or self.main.settings.get("proxy", "")
        check = time.monotonic() + FIRST_CHECK
        while not self._over(rec):
            if time.monotonic() >= check:
                live = not self.blocked() and await self.main.check_is_live(rec["url"], proxy=proxy)
                if live and not self._over(rec):
                    return True
                check = time.monotonic() + CHECK
            await asyncio.sleep(0.5)
        return False

    def recover(self, rec: dict) -> bool:
        """After a crash: close a recording from the files that are there; False = none."""
        part = rec.pop("part", None)
        found = rec.pop("sync", None)
        parts = [p for p in rec.get("parts") or [] if Path(p["path"]).is_file()]
        if part:
            stem = Path(part["stem"])
            path = next((p for p in stem.parent.glob(stem.name + ".*") if p.suffix == ".mp4" and p.stat().st_size), None)
            if path and str(path) not in [p["path"] for p in parts]:
                parts.append({"path": str(path), "at": part["at"], "end": path.stat().st_mtime,
                              "bytes": path.stat().st_size, "sync": found})
        rec["parts"] = parts
        if not parts:
            del rec["parts"]
            return False
        close(rec)
        return True
