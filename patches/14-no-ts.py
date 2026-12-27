"""Remove the recording format TS, which never worked.

yt-dlp does not accept it (`--merge-output-format ts`), so every such recording failed at
once. Channels and settings that still say TS record as MP4 and are shown that way.

Runs during `docker build`; fails the build if upstream's code changed.
"""
import sys
from pathlib import Path

OPTION = '<option value="ts">TS</option>'
MAIN = [
    ('            "format":  ch.get("format")  or settings["default_format"],\n',
     '            "format":  "mp4" if (f := ch.get("format") or settings["default_format"]) in ("ts", "") else f,\n'),
]
HTML = [
    ('<select class="sel" id="in-format"><option value="mp4">MP4</option><option value="mkv">MKV</option>' + OPTION,
     '<select class="sel" id="in-format"><option value="mp4">MP4</option><option value="mkv">MKV</option>'),
    ('<select id="addF"><option value="">Default</option><option value="mp4">MP4</option><option value="mkv">MKV</option>' + OPTION,
     '<select id="addF"><option value="">Default</option><option value="mp4">MP4</option><option value="mkv">MKV</option>'),
    ('<select id="chF"><option value="">Default</option><option value="mp4">MP4</option><option value="mkv">MKV</option>' + OPTION,
     '<select id="chF"><option value="">Default</option><option value="mp4">MP4</option><option value="mkv">MKV</option>'),
    ("$('in-format').value=settings.default_format??'mp4';", "$('in-format').value=settings.default_format==='mkv'?'mkv':'mp4';"),
    ("$('chF').value=c.format||'';", "$('chF').value=c.format==='ts'?'mp4':c.format||'';"),
]


def patch(path, edits):
    s = path.read_text(encoding="utf-8")
    for old, new in edits:
        if s.count(old) != 1:
            sys.exit(f"14-no-ts: {path.name}: expected 1 match, found {s.count(old)}: {old.strip()[:70]!r}")
        s = s.replace(old, new)
    path.write_text(s, encoding="utf-8")


app = Path(sys.argv[1] if len(sys.argv) > 1 else "/app")
patch(app / "main.py", MAIN)
patch(app / "index.html", HTML)
print("14-no-ts: format TS removed")
