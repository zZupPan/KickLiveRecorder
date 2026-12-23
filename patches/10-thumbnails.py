"""Recordings: show a picture from the video on each card, or the channel's profile
picture while there is none. Clicking it opens the player; upstream shows only an
icon there and downloads the file.

The pictures are made by chatrec/thumbs.py. They lie on top of each other, so one that
fails to load uncovers the next: video picture, profile picture, upstream's icon.
Runs during `docker build`; fails the build if upstream's markup changed.
"""
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/index.html")
s = p.read_text(encoding="utf-8")

ICON_END = '<path d="M10 12l4 3-4 3z"/></svg>\n'
EDITS = [
    ("""    <div class="rec-thumb" onclick="${r.filepath?`window.open('/api/download/${r.id}')`:''}">\n""",
     """    <a class="rec-thumb" ${r.filepath?`href="/chatrec/watch/${r.id}" title="Play" onclick="history.replaceState(null,'','#recordings')"`:''}>\n"""),
    (ICON_END, ICON_END +
     """      ${/^https?:/i.test(r.channel_avatar||'')?`<img class="pic" src="${esc(r.channel_avatar)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">`:''}\n"""
     """      <img class="vid" src="/api/thumb/${r.id}" alt="" loading="lazy" onerror="this.remove()">\n"""),
    ('      <span class="dur">${size}</span>\n    </div>\n', '      <span class="dur">${size}</span>\n    </a>\n'),
    ("</head>",
     "<style>.rec-thumb{overflow:hidden}.rec-thumb:not([href]){cursor:default}"
     ".rec-thumb .pic{position:absolute;top:50%;left:50%;transform:translate(-50%,-50%);width:auto;height:56%;aspect-ratio:1;border-radius:50%;object-fit:cover;background:var(--panel2)}"
     ".rec-thumb .vid{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}</style>\n</head>"),
]

for old, new in EDITS:
    if s.count(old) != 1:
        sys.exit(f"10-thumbnails: expected 1 match, found {s.count(old)}: {old.strip()[:70]!r}")
    s = s.replace(old, new)
p.write_text(s, encoding="utf-8")
print("10-thumbnails: pictures added to recordings")
