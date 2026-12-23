"""Make the avatar and name on each channel card link to the channel's page.

Runs during `docker build` on upstream's index.html. The target is the URL the
channel was added with (e.g. https://kick.com/<name>), opened in a new tab.
Fails the build if upstream's card markup changed, so the links cannot silently
disappear.
"""
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/index.html")
s = p.read_text(encoding="utf-8")

EDITS = [
    # Only http(s) URLs become links; without href the <a> is plain text.
    ("  const ini=(name[0]||'?').toUpperCase();\n",
     "  const ini=(name[0]||'?').toUpperCase();\n"
     "  const link=/^https?:\\/\\//i.test(ch.url||'')?`href=\"${esc(ch.url)}\" target=\"_blank\" rel=\"noopener noreferrer\" title=\"${esc(ch.url)}\"`:'';\n"),
    ('    <div class="av">\n', '    <a class="av" ${link} aria-label="${esc(name)}">\n'),
    ('      <div class="plat">${platEmoji(ch.platform)}</div>\n    </div>\n',
     '      <div class="plat">${platEmoji(ch.platform)}</div>\n    </a>\n'),
    ('<div class="cname">${esc(name)}</div>',
     '<div class="cname"><a ${link}>${esc(name)}</a></div>'),
    # The poll rebuilds the grid; doing so mid-press would swallow the click.
    ("l.forEach(c=>channels[c.id]=c);renderChannels()}catch{}}",
     "l.forEach(c=>channels[c.id]=c);if(!document.querySelector('#grid a:active'))renderChannels()}catch{}}"),
    ("</head>",
     "<style>.card a.av,.cname a{color:inherit;text-decoration:none}"
     ".cname a[href]:hover{text-decoration:underline}"
     ".card a.av[href]:hover img,.card a.av[href]:hover .ini{border-color:var(--acc)}</style>\n</head>"),
]

for old, new in EDITS:
    if s.count(old) != 1:
        sys.exit(f"03-channel-links: expected 1 match, found {s.count(old)}: {old.strip()[:70]!r}")
    s = s.replace(old, new)
p.write_text(s, encoding="utf-8")
print("03-channel-links: channel cards linked")
