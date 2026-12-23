"""Show live state on each channel card: a dot on the avatar and "Live for 2h 5m"
or "Last live 3d ago" under the name (exact time in the tooltip).

Runs during `docker build` on upstream's index.html; the last_live / live_since
fields come from chatrec/live.py. Replaces upstream's "<n> ago", which is the time
of the last check and would read as "last live"; it moves to the tooltip.
Fails the build if upstream's card markup changed.
"""
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/index.html")
s = p.read_text(encoding="utf-8")

EDITS = [
    ("function card(ch){\n",
     "function span(s){s=Math.max(0,~~s);const d=~~(s/86400),h=~~(s%86400/3600),m=~~(s%3600/60);return d?d+'d'+(d<7&&h?' '+h+'h':''):h?h+'h'+(m?' '+m+'m':''):m?m+'m':'<1m'}\n"
     "function liveInfo(ch,on){\n"
     "  const now=Date.now()/1e3,at=t=>new Date(t*1e3).toLocaleString();\n"
     "  const chk=ch.last_checked?'\\nChecked '+ago(ch.last_checked)+' ago':'';\n"
     "  if(on)return{t:ch.live_since?'Live for '+span(now-ch.live_since):'Live now',tip:(ch.live_since?'Live since '+at(ch.live_since):'Live now')+chk};\n"
     "  if(ch.last_live)return{t:'Last live '+span(now-ch.last_live)+' ago',tip:'Last live '+at(ch.last_live)+chk};\n"
     "  return{t:'Last live unknown',tip:'No past stream found'+chk};\n"
     "}\n"
     "function card(ch){\n"),
    ("  const mon=ch.monitoring!==false;\n",
     "  const mon=ch.monitoring!==false;\n"
     "  const on=!!ch.is_live||ch.rec_status==='recording',li=liveInfo(ch,on);\n"),
    ("      <div class=\"plat\">${platEmoji(ch.platform)}</div>\n",
     "      <div class=\"plat\">${platEmoji(ch.platform)}</div>\n"
     "      <i class=\"ldot ${on?'on':''}\"></i>\n"),
    ("<div class=\"csub\">${esc(ch.platform||'')} · ${ago(ch.last_checked)} ago</div>",
     "<div class=\"csub\" title=\"${esc(li.tip)}\">${esc(ch.platform||'')} · <span class=\"${on?'lon':''}\">${esc(li.t)}</span></div>"),
    ("</head>",
     "<style>.ldot{position:absolute;top:-4px;right:-4px;width:12px;height:12px;border-radius:50%;background:var(--mut);border:2px solid var(--card)}"
     ".ldot.on{background:var(--ok);animation:pulse 1.6s infinite}.csub .lon{color:var(--ok);font-weight:600}</style>\n</head>"),
]

for old, new in EDITS:
    if s.count(old) != 1:
        sys.exit(f"04-live-status: expected 1 match, found {s.count(old)}: {old.strip()[:70]!r}")
    s = s.replace(old, new)
p.write_text(s, encoding="utf-8")
print("04-live-status: live state added to channel cards")
