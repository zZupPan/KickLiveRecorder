"""Replace the "Stream URL" field of upstream's Add Channel dialog with a
platform picker + channel name.

Upstream's index.html is re-fetched at every image build, so this runs during
`docker build` and appends a runtime script before </body>. The script hides
the original #addUrl input and fills it with the composed URL right before
upstream's own doAdd() reads it, so everything else in the dialog is untouched.

Only Kick, Twitch and YouTube are offered. This limits the dialog, not the
recorder: channels of other platforms that already exist keep working.
Fails the build if upstream's dialog changed, so the list cannot silently
turn back into a free URL field.
"""
import sys
from pathlib import Path

p = Path("/app/index.html")
s = p.read_text(encoding="utf-8")

snippet = r"""<script>
/* ── Add Channel: platform + name instead of URL (injected at build time) ── */
(function () {
  var url = document.getElementById('addUrl');
  var box = url && url.closest('.fg');
  if (!box || document.getElementById('addPlat') ||
      typeof doAdd !== 'function' || typeof openAdd !== 'function' || typeof closeAdd !== 'function') return;

  // [label, URL template, host pattern used to recognise pasted URLs]
  var P = [
    ['Kick', 'https://kick.com/{}', /(^|\.)kick\.com$/],
    ['Twitch', 'https://www.twitch.tv/{}', /(^|\.)twitch\.tv$/],
    ['YouTube', 'https://www.youtube.com/@{}/live', /(^|\.)(youtube\.com|youtu\.be)$/]
  ];
  var KEY = 'addPlatform';

  var row = document.createElement('div');
  row.className = 'mrow';
  row.innerHTML = '<div class="fg" style="min-width:0"><label for="addPlat">Platform</label><select id="addPlat"></select></div>' +
    '<div class="fg" style="min-width:0"><label for="addName" id="addNameLbl"></label>' +
    '<input id="addName" autocomplete="off" autocapitalize="off" spellcheck="false" style="width:100%"></div>';
  box.style.display = 'none';
  box.parentNode.insertBefore(row, box);
  var plat = document.getElementById('addPlat'), name = document.getElementById('addName');
  P.forEach(function (x) { plat.add(new Option(x[0], x[0])); });
  try { plat.value = localStorage.getItem(KEY) || 'Kick'; } catch (e) {}
  if (!plat.value) plat.value = 'Kick';

  function label() {
    document.getElementById('addNameLbl').textContent = 'Channel name';
    name.placeholder = plat.value === 'YouTube' ? '@name or channel link' : 'e.g. examplechannel';
  }
  plat.addEventListener('change', function () { label(); name.focus(); });
  label();

  function parse(v) {
    if (!/^(https?:\/\/|([\w-]+\.)*(kick\.com|twitch\.tv|youtube\.com|youtu\.be)\/)/i.test(v)) return null;
    try { return new URL(/^https?:/i.test(v) ? v : 'https://' + v); } catch (e) { return null; }
  }
  function match(u) { return u && P.find(function (x) { return x[2].test(u.hostname); }); }

  // A pasted channel URL selects its platform and is shortened to the name.
  name.addEventListener('input', function () {
    var u = parse(name.value.trim()), hit = match(u);
    if (!hit) return;
    var parts = u.pathname.split('/').filter(Boolean);
    if (!parts.length) return;                           // still being typed
    plat.value = hit[0];
    if (hit[0] === 'YouTube') {
      if (parts[0].length > 1 && parts[0][0] === '@' && (parts.length === 1 || /^(live|streams|videos|featured)$/.test(parts[1])))
        name.value = decodeURIComponent(parts[0].slice(1));
    } else if (parts.length === 1) name.value = parts[0];
    label();
  });

  // Returns the stream URL, or '' when the input is not a channel of a listed platform.
  function compose() {
    var v = name.value.trim(), u = parse(v), hit = match(u);
    // YouTube channels without an @name can only be given as a link.
    if (hit && hit[0] === 'YouTube' && plat.value === 'YouTube') {
      var ch = u.pathname.match(/^\/(@[^\/]+|(?:channel|c|user)\/[^\/]+)/);
      if (ch) return 'https://www.youtube.com/' + ch[1] + '/live';  // the bare link is the whole video list
      return /^\/(watch$|live\/.)/.test(u.pathname) || /youtu\.be$/.test(u.hostname) && u.pathname.length > 1 ? u.href : '';
    }
    v = v.replace(/^@/, '');
    if (!v || /[\s\/?#]/.test(v)) return '';
    return P.find(function (x) { return x[0] === plat.value; })[1].replace('{}', encodeURIComponent(v));
  }

  var origAdd = doAdd, origClose = closeAdd, origOpen = openAdd;
  window.doAdd = function () {
    url.value = compose();
    if (!url.value) {
      if (name.value.trim()) toast(parse(name.value.trim()) && !match(parse(name.value.trim())) ? 'Only Kick, Twitch and YouTube are supported' : 'Enter only the channel name, without spaces or slashes', true);
      name.focus();
      return;
    }
    try { localStorage.setItem(KEY, plat.value); } catch (e) {}
    return origAdd();
  };
  window.closeAdd = function () { origClose(); name.value = ''; };
  window.openAdd = function () { origOpen(); setTimeout(function () { name.focus(); }, 60); };
})();
</script>"""

if "</body>" in s and 'id="addUrl"' in s and "addPlat" not in s:
    p.write_text(s.replace("</body>", snippet + "\n</body>", 1), encoding="utf-8")
    print("02-add-channel-form: injected")
else:
    sys.exit("02-add-channel-form: upstream dialog changed; update this script")
