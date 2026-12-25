"""Add ntfy to Settings > Notifications.

Runs during `docker build` on upstream's index.html; chatrec/notify.py sends the
messages and keeps the settings. Fails the build if upstream's code changed.
"""
import sys
from pathlib import Path

EVENTS = [
    ("start", "Recording starts", "Once the first data has arrived"),
    ("finish", "Recording finishes", "With length and file size"),
    ("problem", "Something goes wrong", "Failed or stuck recordings, lost chat connection, files that cannot be played, with the reason"),
    ("disk", "Disk space", "Almost full, recording stopped by the disk limit, recording allowed again"),
    ("live", "Channel goes live", "Also paused Kick channels, which are not recorded"),
    ("category", "Category changes", "While a Kick or Twitch stream is being recorded"),
]


def row(title, text, control):
    return (f'            <div class="srow"><div class="lbl"><b>{title}</b><span>{text}</span></div>{control}</div>\n')


def field(name, placeholder, more=""):
    return (f'<input class="tin" id="nt-{name}" placeholder="{placeholder}" style="width:240px;flex-shrink:0" '
            f'autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false"{more}>')


PANE = '        <div class="sgroup" id="pane-notify" style="display:none">\n'
BOX = (
    '          <h3>ntfy</h3>\n          <div class="sbox">\n'
    + row("Topic", "Subscribe to the same topic in the ntfy app. On ntfy.sh anyone who knows the name can read it, "
                   "so choose one that is hard to guess. Empty = off", field("topic", "my-recorder-x7k2p9"))
    + row("Server", "ntfy.sh or your own server", field("server", "https://ntfy.sh", ' inputmode="url"'))
    + row("Access token", "Only for protected topics",
          field("token", "tk_\u2026", ' type="password" onfocus="this.select()"').replace('autocomplete="off"', 'autocomplete="new-password"'))
    + row("Address of this app", "Optional. Tapping a notification then opens the recording", field("app", "https://\u2026", ' inputmode="url"'))
    + row("Test", '<span id="nt-state">Sends a message with the values above</span>',
          '<button class="btn btn-ghost" id="nt-test" onclick="testNtfy()">Send test</button>')
    + '          </div>\n          <h3 style="margin-top:20px">Send to ntfy when</h3>\n          <div class="sbox">\n'
    + "".join(row(t, d, f'<div class="sw" id="nt-ev-{k}" data-ev="{k}" onclick="tgl(this)"></div>') for k, t, d in EVENTS)
    + '          </div>\n          <h3 style="margin-top:20px">Webhooks</h3>\n'
)

SCRIPT = """let ntfyLoaded=false;
const NT_MASK='\u2022'.repeat(12),ntSwitches=()=>[...document.querySelectorAll('[data-ev]')];
function showNtfy(n){
  $('nt-topic').value=n.topic;$('nt-server').value=n.server;$('nt-app').value=n.app_url;
  $('nt-app').placeholder=location.origin;
  $('nt-token').value=n.has_token?NT_MASK:'';
  ntSwitches().forEach(s=>s.classList.toggle('on',!!n.events[s.dataset.ev]));
  $('nt-state').textContent=n.last_error?'Last message failed: '+n.last_error:'Sends a message with the values above';
  $('nt-state').style.color=n.last_error?'var(--acc)':'';
  ntfyLoaded=true;
}
function ntfyForm(){
  const token=$('nt-token').value.trim();
  return JSON.stringify({topic:$('nt-topic').value,server:$('nt-server').value,app_url:$('nt-app').value,
    ...(token===NT_MASK?{}:{token}),events:Object.fromEntries(ntSwitches().map(s=>[s.dataset.ev,s.classList.contains('on')]))});
}
async function loadNtfy(){ntfyLoaded=false;try{showNtfy(await api('/api/notifications'))}catch{}}
async function saveNtfy(){if(ntfyLoaded)showNtfy(await api('/api/notifications',{method:'PUT',headers:{'Content-Type':'application/json'},body:ntfyForm()}))}
async function testNtfy(){
  const b=$('nt-test');b.disabled=true;
  try{await api('/api/notifications/test',{method:'POST',headers:{'Content-Type':'application/json'},body:ntfyForm()});
    $('nt-state').textContent='Sent. Check your phone, then save.';$('nt-state').style.color='';toast('Test sent')}
  catch(e){$('nt-state').textContent=e.message;$('nt-state').style.color='var(--acc)';toast(e.message,true)}
  b.disabled=false;
}
"""

EDITS = [
    (PANE + "          <h3>Webhooks</h3>\n", PANE + BOX),
    ("  fetchDisk();fetchGuard();loadCookies();fetchYd();\n", "  fetchDisk();fetchGuard();loadCookies();fetchYd();loadNtfy();\n"),
    ("    $('in-disklimit').value=diskLimitVal();toast('Settings saved')",
     "    await saveNtfy();\n    $('in-disklimit').value=diskLimitVal();toast('Settings saved')"),
    ("async function testHook(){", SCRIPT + "async function testHook(){"),
]

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/index.html")
s = p.read_text(encoding="utf-8")
for old, new in EDITS:
    if s.count(old) != 1:
        sys.exit(f"13-ntfy: expected 1 match, found {s.count(old)}: {old.strip()[:70]!r}")
    s = s.replace(old, new)
p.write_text(s, encoding="utf-8")
print("13-ntfy: ntfy settings added")
