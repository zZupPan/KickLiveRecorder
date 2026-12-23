"""Recordings: replace the Preview button with "Play + chat", which opens the player
with synced chat replay (/chatrec/watch/<id>); plain "Play" where no chat is recorded.

Also makes /#recordings open the Recordings tab, so that both the player's back
link and the browser's Back button return there, and loads the list after login.
Runs during `docker build`; fails the build if upstream's markup changed.
"""
import re
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/index.html")
s = p.read_text(encoding="utf-8")


def swap(pattern, new, what):
    global s
    s, n = re.subn(pattern, lambda m: new, s)
    if n != 1:
        sys.exit(f"01-play-button: expected 1 {what}, matched {n}; update this script")


swap(r'[ ]*<button class="ibtn" title="Preview".*?</button>\n', "", "Preview button")
swap(r'    <div class="rec-act">\n',
     '    <div class="rec-act">\n'
     """      <a class="ibtn play" href="/chatrec/watch/${r.id}" onclick="history.replaceState(null,'','#recordings')">"""
     '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M7 4.5v15l12-7.5z"/></svg>'
     "${['kick','twitch'].includes((r.platform||'').toLowerCase())?'Play + chat':'Play'}</a>\n",
     "recording action row")
swap(r"toast\('Logged in'\);await loadAcc\(\);closeAcc\(\);fetchChannels\(\)",
     "toast('Logged in');await loadAcc();closeAcc();fetchChannels();fetchRecordings()", "login handler")
swap(r"</head>",
     "<style>.rec-act a.play{width:auto;padding:0 10px;gap:6px;display:inline-flex;align-items:center;justify-content:center;"
     "white-space:nowrap;font-size:12px;font-weight:600;text-decoration:none;color:#fff;background:var(--acc);border-color:var(--acc);margin-right:auto}"
     "</style>\n</head>", "</head>")
swap(r"</body>", """<script>
(function(){
  function open(){if(location.hash!=='#recordings')return;switchView('recordings');history.replaceState(null,'',location.pathname)}
  open();addEventListener('pageshow',open);addEventListener('hashchange',open);
})();
</script>
</body>""", "</body>")
p.write_text(s, encoding="utf-8")
print("01-play-button: Play + chat button added")
