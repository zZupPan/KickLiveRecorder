"""Fix recording of YouTube and the quality setting on YouTube and Twitch.

- Upstream turns 1080p / 720p / 480p into a height filter only for its "cam"
  platforms (Kick included). Elsewhere it passes "720p" to yt-dlp as a literal
  format ID, which YouTube does not have, so the recording fails.
- Upstream records YouTube with --live-from-start. That downloads video and audio
  as separate files which are merged only when the stream ends by itself; stopping
  the recording leaves them apart, often with no picture or a broken file. Record
  from the current moment instead, like Kick and Twitch.

Runs during `docker build`; fails the build if upstream's code changed.
"""
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/main.py")
s = p.read_text(encoding="utf-8")
for old, new in [
    ("    elif _height_re and platform in _cam_platforms:\n", "    elif _height_re:\n"),
    ('    _no_live_from_start = (\n        "twitch",', '    _no_live_from_start = (\n        "youtube", "twitch",'),
]:
    if s.count(old) != 1:
        sys.exit(f"08-formats: expected 1 match, found {s.count(old)}: {old.strip()[:70]!r}")
    s = s.replace(old, new)
p.write_text(s, encoding="utf-8")
print("08-formats: quality limits and YouTube recording fixed")
