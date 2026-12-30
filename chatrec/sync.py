"""Find out which real time a recorded picture belongs to, so that chat and video match.

A recording does not begin with the moment it was started: the platform hands out the last
few seconds first. Kick and Twitch write the real time of every piece into the playlist, and
ffmpeg prints those lines and the length of the file so far. All pieces listed so far end at
the "edge"; the file reaches it whenever a piece is complete. So the real time at which the
file begins is the smallest (edge - length) of the last WINDOW seconds.

rec["sync"] = [[position in the file, real time], ...]; more than one entry when pieces were
lost on the way. chatrec/pages/watch.html places chat and categories with it.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from collections import deque

WINDOW = 20    # s of the file
SHIFT = 1.5    # s; a smaller change is not worth a new entry
MAX_OFF = 120  # s; a platform clock further away is not believed

_DATE = re.compile(r"#EXT-X-PROGRAM-DATE-TIME:([0-9T:.+-]+Z?)")
_TIME = re.compile(r"\btime=(\d+):(\d+):(\d+(?:\.\d+)?)\s+bitrate=")


class _Clock:
    def __init__(self):
        self.last = self.edge = 0.0
        self.step = 2.0
        self.samples: deque[tuple[float, float]] = deque()


_clocks: dict[str, _Clock] = {}


def begin(rec: dict) -> None:
    """A new file is about to be recorded."""
    rec.pop("sync", None)
    _clocks[rec["id"]] = _Clock()


def end(rec: dict) -> list | None:
    """The file is finished; returns what belongs to it."""
    _clocks.pop(rec["id"], None)
    return rec.pop("sync", None)


def line(rec: dict, text: str) -> None:
    """Read one line that ffmpeg printed."""
    clock = _clocks.get(rec.get("id"))
    if clock is None:
        return
    if found := _DATE.search(text):
        try:
            t = dt.datetime.fromisoformat(found[1].replace("Z", "+00:00")).timestamp()
        except ValueError:
            return
        if 0 < t - clock.last <= 15:
            clock.step = t - clock.last
        clock.last = t
        clock.edge = max(clock.edge, t + clock.step)
    elif clock.edge and (found := _TIME.search(text)):
        pos = int(found[1]) * 3600 + int(found[2]) * 60 + float(found[3])
        if abs(time.time() - clock.edge) < MAX_OFF:
            _measure(rec, clock, pos)


def _measure(rec: dict, clock: _Clock, pos: float) -> None:
    samples = clock.samples
    samples.append((pos, clock.edge - pos))
    while samples[0][0] < pos - WINDOW:
        samples.popleft()
    if pos < 8:
        return
    begin_at = min(s[1] for s in samples)
    sync = rec.get("sync")
    if not sync:
        rec["sync"] = [[0.0, round(begin_at, 2)]]
        return
    at, real = sync[-1]
    change = begin_at - (real - at)
    if -SHIFT < change < 0:
        sync[-1] = [at, round(at + begin_at, 2)]      # the same, only measured better
    elif abs(change) >= SHIFT:
        at = round(samples[0][0] if change > 0 else pos, 2)
        sync.append([at, round(at + begin_at, 2)])


def join(parts: list[dict], starts: list[float]) -> list | None:
    """The entries for a file joined from `parts`, which begin at `starts`."""
    if not all(p.get("sync") for p in parts):
        return None
    return [[round(start + pos, 2), real] for p, start in zip(parts, starts) for pos, real in p["sync"]]


def began(part: dict) -> float:
    """Real time of the first picture, or else when recording it was started."""
    return part["sync"][0][1] - part["sync"][0][0] if part.get("sync") else part["at"]
