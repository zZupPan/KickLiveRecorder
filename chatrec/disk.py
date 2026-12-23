"""Stop all recording (video and chat) while the disk is too full.

The limit is the `max_disk_percent` setting (0 = off). At the limit every running
recording is stopped and no new one may start; once usage drops RESUME_MARGIN
points below it, recording is allowed again and the monitor picks live channels up
on its next check. patches/06-disk-limit.py wires the setting and the start check into
streamerREC.

Percentages match `df`: used / (used + available). Blocks reserved for root are not
counted as usable, so the "free space left" figures are what recordings can use.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import time

log = logging.getLogger("chatrec")

INTERVAL = 5        # s between checks
RESUME_MARGIN = 2   # percentage points below the limit
FORCE_AFTER = 60    # s before a recording that ignores the stop is killed


class DiskGuard:
    def __init__(self, main, usage=shutil.disk_usage):
        self.main, self._usage = main, usage
        self.paused = False
        self._signalled: dict[tuple, float] = {}  # (rec id, pid) -> time of stop
        self._read_failed = False

    @property
    def limit(self) -> int:
        try:
            return min(99, max(0, int(self.main.settings.get("max_disk_percent") or 0)))
        except (TypeError, ValueError):
            return 0

    @property
    def resume_below(self) -> int:
        return max(1, self.limit - RESUME_MARGIN)

    def _read(self):
        """(percent, used, free), or None if the disk cannot be read."""
        try:
            u = self._usage(str(self.main.RECORDINGS_DIR))
            self._read_failed = False
            return 100 * u.used / ((u.used + u.free) or 1), u.used, u.free
        except OSError as exc:
            if not self._read_failed:
                log.warning("disk limit: cannot read disk usage: %s", exc)
            self._read_failed = True
            return None

    def refresh(self) -> bool:
        """Re-evaluate the limit now; True while recording must not run."""
        now = self._read()
        if not self.limit:
            paused = False
        elif now is None:
            paused = self.paused  # unknown: keep the current state
        else:
            paused = now[0] >= (self.resume_below if self.paused else self.limit)
        if paused != self.paused:
            self.paused = paused
            if paused:
                log.warning("disk limit: %.1f%% used, limit %d%% - stopping all recordings",
                            now[0], self.limit)
            else:
                log.info("disk limit: recording allowed again")
        return paused

    def blocked(self) -> str:
        """Reason why a recording may not start, or an empty string."""
        if not self.refresh():
            return ""
        return f"Disk limit of {self.limit}% reached - recording resumes below {self.resume_below}%"

    def status(self) -> dict:
        self.refresh()
        pct, used, free = self._read() or (None, 0, 0)
        return {"limit": self.limit, "resume_below": self.resume_below if self.limit else None,
                "paused": self.paused, "percent": pct and round(pct, 1),
                "used": used, "free": free}

    def tick(self) -> None:
        if not self.refresh():
            self._signalled.clear()
            return
        now = time.time()
        for rid, rec in list(self.main.recordings.items()):
            if rec.get("status") not in ("recording", "starting"):
                continue
            # Signal each process once: a repeated SIGTERM makes ffmpeg quit
            # without finishing the file.
            key = (rid, rec.get("pid"))
            first = self._signalled.setdefault(key, now)
            if first == now:
                self.main._stop_rec(rec, force=False)
                if isinstance(rec.get("log"), list):
                    rec["log"].append(f"[StreamRec] Disk limit of {self.limit}% reached - stopping recording.")
            elif key[1] and now - first > FORCE_AFTER:
                self.main._stop_rec(rec, force=True)

    async def loop(self) -> None:
        while True:
            try:
                self.tick()
            except Exception as exc:
                log.warning("disk limit: check failed: %s", exc)
            await asyncio.sleep(INTERVAL)
