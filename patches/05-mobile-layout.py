"""Make upstream's UI usable on phones, and fix two controls that do nothing.

Runs during `docker build` on upstream's index.html, after the other card patches.
- Phones (<= 720 px wide): tabs move to a bottom bar, one-row toolbar, single
  column cards, dialogs open as bottom sheets.
- Touch screens of any size: controls are at least 40 px.
- Phones held sideways: shorter bars.
- Settings: upstream defines saveSettings() but no button calls it, so changes
  were silently lost. Adds a Save button.
- Account button: upstream calls openWelcome(), which does not exist.
Mouse-driven desktop layout is otherwise unchanged. Fails the build if upstream's
markup changed. Reference device: Galaxy S25 Ultra, 412 x 891 CSS px.
"""
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/index.html")
s = p.read_text(encoding="utf-8")


def icon(paths):
    svg = ("%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' "
           "stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E" + paths + "%3C/svg%3E")
    return f'url("data:image/svg+xml,{svg}")'


ICONS = {
    "channels": icon("%3Crect x='3' y='3' width='7' height='7' rx='1.5'/%3E%3Crect x='14' y='3' width='7' height='7' rx='1.5'/%3E"
                     "%3Crect x='3' y='14' width='7' height='7' rx='1.5'/%3E%3Crect x='14' y='14' width='7' height='7' rx='1.5'/%3E"),
    "recordings": icon("%3Crect x='2' y='6' width='14' height='12' rx='2'/%3E%3Cpath d='M16 10.5l6-3.5v10l-6-3.5z'/%3E"),
    "settings": icon("%3Cpath d='M4 6h10M18 6h2M4 12h2M10 12h10M4 18h8M16 18h4'/%3E%3Ccircle cx='16' cy='6' r='2'/%3E"
                     "%3Ccircle cx='8' cy='12' r='2'/%3E%3Ccircle cx='14' cy='18' r='2'/%3E"),
}

CSS = """
.set-save{position:sticky;bottom:0;display:flex;justify-content:flex-end;padding:12px 0;background:var(--bg)}
.set-body{padding-bottom:0}
.sw,.srow .btn{flex-shrink:0}

/* touch screens of any size */
@media(max-width:720px),(pointer:coarse){
  .btn,.hd-btn,.tin,select.sel,.search input,.fg input,.fg select{height:42px}
  .hd-btn{width:42px}
  .user-chip,.nav-btn,.set-nav button{min-height:42px}
  .ibtn,.rec-act .ibtn{width:42px;height:42px}
  .ibtn svg{width:17px;height:17px}
  .sw{width:44px;height:26px}
  .sw::after{width:20px;height:20px;top:3px;left:3px}
  .sw.on::after{transform:translateX(18px)}
  .sw::before{content:'';position:absolute;top:-8px;left:-6px;width:56px;height:42px}
  .search input,select.sel,.tin,.fg input,.fg select{font-size:16px}
}

/* phones */
@media(max-width:720px){
  .shell{height:100vh;height:100dvh;padding-bottom:58px}
  header{height:52px}
  nav{position:fixed;left:0;right:0;bottom:0;height:58px;margin:0;gap:0;z-index:300;background:var(--panel);border-top:1px solid var(--line)}
  .nav-btn{position:relative;flex:1;min-width:0;padding:0;border-radius:0;font-size:11px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px}
  .nav-btn.active{color:var(--acc);background:none;box-shadow:none}
  .nav-btn::before{content:'';width:22px;height:22px;background:currentColor;-webkit-mask:var(--ico) center/contain no-repeat;mask:var(--ico) center/contain no-repeat}
  .nav-btn .dot{position:absolute;top:8px;left:50%;margin-left:12px;width:7px;height:7px}
  .toolbar{flex-wrap:nowrap;gap:8px;padding:8px 12px}
  .toolbar .search{max-width:none;min-width:0}
  .toolbar .tb-spacer{display:none}
  .toolbar select.sel{width:132px;flex-shrink:0;font-size:14px}
  .toolbar .btn-acc{width:42px;padding:0;gap:0;justify-content:center;flex-shrink:0;font-size:0}
  .toolbar .btn-acc svg{width:18px;height:18px}
  .grid,.rec-grid{grid-template-columns:minmax(0,1fr)}
  .cname{font-size:15px}.csub{font-size:12px}
  .cact-l{font-size:13px;gap:12px}
  .rec-card{display:grid;grid-template-columns:104px minmax(0,1fr)}
  .rec-thumb{aspect-ratio:auto;min-height:78px}
  .rec-thumb .dur{bottom:5px;right:5px}.rec-thumb .fav{top:5px;right:5px}
  .rec-body{justify-content:center}
  .rec-name{white-space:normal;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
  .rec-act{grid-column:1/-1;justify-content:space-between;padding:6px 10px}
  .set-nav{scrollbar-width:none}
  .set-body{padding:14px 12px 0;min-height:0}
  .srow{padding:12px 14px}
  .srow .lbl b{font-size:14px}.srow .lbl span{font-size:12.5px}
  .srow:has(>input.tin),.srow:has(>a.btn),.srow:has(>#diskText){flex-direction:column;align-items:stretch;gap:10px}
  .srow>input.tin{width:100%!important}
  .srow>a.btn{justify-content:center}
  .set-save .btn{flex:1;justify-content:center}
  .ov{align-items:flex-end;padding:0}
  .modal{max-width:none;max-height:92vh;max-height:92dvh;border-radius:16px 16px 0 0;border-width:1px 0 0;padding:20px 16px}
  .mrow>*{min-width:0}
  .fg input,.fg select{width:100%}
  .log-drawer{height:60vh;height:60dvh}
  .log-hd{height:48px}
  #toast{left:12px;right:12px;bottom:70px;max-width:none;text-align:center}
}
/* on-screen keyboard open: give the tab bar's space to the form */
@media(max-width:720px) and (max-height:560px){
  .shell:has(input:focus){padding-bottom:0}
  .shell:has(input:focus) nav{display:none}
}
/* phones held sideways */
@media(max-height:500px) and (orientation:landscape){
  .shell{height:100vh;height:100dvh}
  header{height:46px}
  .toolbar{padding:5px 12px}
  .scroll{padding:10px 12px}
  .set-nav{padding:6px 8px;overflow-y:auto}
  .set-save{padding:6px 0}
  .log-drawer{height:75vh;height:75dvh}
}
"""
CSS += "".join(f"#tab-{k}{{--ico:{v}}}\n" for k, v in ICONS.items())

EDITS = [
    ('content="width=device-width, initial-scale=1.0"',
     'content="width=device-width, initial-scale=1.0, interactive-widget=resizes-content"'),
    ('onclick="openWelcome()"', 'onclick="openAcc()" title="Account"'),
    # end of the last settings pane: closes .sbox, .sgroup, .set-body, .set-wrap, view
    ("                GitHub Issues\n              </a></div>\n          </div>\n        </div>\n      </div>\n",
     "                GitHub Issues\n              </a></div>\n          </div>\n        </div>\n"
     '        <div class="set-save"><button class="btn btn-acc" id="setSave" onclick="saveSettings()">Save settings</button></div>\n      </div>\n'),
    ("</head>", "<style>" + CSS + "</style>\n</head>"),
]

for old, new in EDITS:
    if s.count(old) != 1:
        sys.exit(f"05-mobile-layout: expected 1 match, found {s.count(old)}: {old.strip()[:70]!r}")
    s = s.replace(old, new)
p.write_text(s, encoding="utf-8")
print("05-mobile-layout: phone layout, Save button and account button added")
