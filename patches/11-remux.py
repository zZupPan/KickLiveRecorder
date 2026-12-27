"""Leave finished .mp4 recordings to chatrec/playable.py.

Upstream rewrites each finished file itself but gives up after 5 minutes without a
word, so a long recording stays raw MPEG-TS and no browser plays it. The channel also
cannot record again meanwhile. Other formats keep upstream's step with a longer limit and
the same repair of frame times as in chatrec/playable.py.

Runs after 06-disk-limit.py, which changes the same line; fails the build if it changed.
"""
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/main.py")
s = p.read_text(encoding="utf-8")
for old, new in [
    ("REMUX_TIMEOUT        = 300\n", "REMUX_TIMEOUT        = 6 * 3600\nfrom chatrec.playable import FIX_TIMES\n"),
    ('"ffmpeg", "-i", fp, "-c", "copy", "-movflags", "+faststart",\n',
     '"ffmpeg", "-i", fp, "-c", "copy", *FIX_TIMES, "-movflags", "+faststart",\n'),
    ('"ffmpeg", "-i", fp, "-c", "copy",\n                        "-movflags"',
     '"ffmpeg", "-i", fp, "-c", "copy", *FIX_TIMES,\n                        "-movflags"'),
    ('        fp = rec.get("filepath", "")\n        if fp and Path(fp).exists() and _fits_copy(rec, fp):\n            suffix    = Path(fp).suffix\n',
     '        fp = rec.get("filepath", "")\n        if fp and not fp.endswith(".mp4") and Path(fp).exists() and _fits_copy(rec, fp):\n            suffix    = Path(fp).suffix\n'),
]:
    if s.count(old) != 1:
        sys.exit(f"11-remux: expected 1 match, found {s.count(old)}: {old.strip()[:70]!r}")
    s = s.replace(old, new)
p.write_text(s, encoding="utf-8")
print("11-remux: finished MP4 files are converted by chatrec")
