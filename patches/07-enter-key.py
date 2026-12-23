"""Let Enter confirm upstream's dialogs (log in, create account, change password,
add channel, channel settings).

The dialogs are plain <div>s without a <form>, so Enter in a field does nothing.
It now clicks the dialog's visible main button.
Runs during `docker build`; fails the build if upstream's markup changed.
"""
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/index.html")
s = p.read_text(encoding="utf-8")
old = "function closeAcc(){"
new = """document.addEventListener('keydown',e=>{
  if(e.key!=='Enter'||e.repeat||e.isComposing||!e.target.matches('.ov.open .modal input'))return;
  const b=[...e.target.closest('.modal').querySelectorAll('.btn-acc')].find(b=>b.offsetParent&&!b.disabled);
  if(b){e.preventDefault();b.click()}
});
""" + old
if s.count(old) != 1 or 'onclick="loginAcc()">Log In</button>' not in s:
    sys.exit("07-enter-key: upstream's dialogs changed; update this script")
p.write_text(s.replace(old, new), encoding="utf-8")
print("07-enter-key: Enter confirms dialogs")
