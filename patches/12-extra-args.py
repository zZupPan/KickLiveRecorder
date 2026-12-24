"""Check the extra yt-dlp arguments with chatrec/ytargs.py before upstream's own check.

Runs during `docker build`; fails the build if upstream's code changed.
"""
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/main.py")
s = p.read_text(encoding="utf-8")
old = "                parts = shlex.split(extra, posix=not IS_WINDOWS)\n"
new = old + ("                from chatrec.ytargs import safe\n"
             "                parts = await asyncio.to_thread(safe, parts)\n")
if s.count(old) != 1 or s.count("cmd += parts") != 1:
    sys.exit("12-extra-args: upstream's handling of extra_args has changed")
p.write_text(s.replace(old, new), encoding="utf-8")
print("12-extra-args: extra yt-dlp arguments are checked by chatrec")
