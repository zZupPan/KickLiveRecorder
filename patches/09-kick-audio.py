"""Stop streamerREC from delaying Kick audio by one second.

Upstream adds `-af adelay=1000|1000` for every "cam" platform to compensate
for Chaturbate's audio segments, and lists Kick among them. Kick streams are
muxed and already in sync, so its recordings end up with audio 1 s late.

Runs during `docker build` (upstream main.py is re-fetched every time). Fails
the build if the delay is still there but the code around it has changed, so
the bug cannot silently come back.
"""
import re
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/main.py")
s = p.read_text(encoding="utf-8")

if "adelay=" not in s:
    print("09-kick-audio: upstream no longer uses adelay, nothing to do")
    sys.exit(0)

s, n = re.subn(
    r'if platform in _cam_platforms:(\s*\n\s*cmd \+= \["--postprocessor-args", "[^"\n]*adelay=)',
    r'if platform in _cam_platforms and platform != "kick":\1',
    s,
)
if n != 1:
    sys.exit(f"09-kick-audio: expected 1 adelay block, matched {n}; update this script")
p.write_text(s, encoding="utf-8")
print("09-kick-audio: audio delay disabled for Kick")
