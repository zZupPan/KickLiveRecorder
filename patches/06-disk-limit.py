"""Add the "stop recording when the disk is N % full" setting to streamerREC.

Runs during `docker build` on upstream's main.py and index.html; the limit itself is
enforced by chatrec/disk.py. main.py gets the setting, a start check, and a guard
for the copy made of every finished recording: that copy needs as much free space
as the recording, so without it stopping at the limit could fill the disk anyway.
Fails the build if upstream's code changed.
"""
import sys
from pathlib import Path

MAIN = [
    ('    "auto_stop_stalled": False,\n}\n',
     '    "auto_stop_stalled": False,\n    "max_disk_percent": 0,   # 0 = no limit\n}\n\n\n'
     'def _start_blocked() -> str:\n'
     '    """Reason why recordings may not start now; replaced by chatrec.app."""\n'
     '    return ""\n\n\n'
     'def _fits_copy(rec: dict, fp: str) -> bool:\n'
     '    """Room for a temporary copy of fp, next to the other files being finished?"""\n'
     '    try:\n'
     '        others = sum(r.get("bytes") or 0 for r in recordings.values()\n'
     '                     if r is not rec and r.get("status") not in ("recording", "starting")\n'
     '                     and (channels.get(r.get("channel_id")) or {}).get("recording_id") == r.get("id"))\n'
     '        ok = shutil.disk_usage(str(RECORDINGS_DIR)).free > Path(fp).stat().st_size + others + 100 * 1024**2\n'
     '    except OSError:\n'
     '        return True\n'
     '    if not ok:\n'
     '        logger.warning("Not enough free space to post-process %s, keeping it as recorded", fp)\n'
     '        rec["log"].append("[StreamRec] Not enough free space to post-process, file kept as recorded.")\n'
     '    return ok\n'),
    ("    auto_stop_stalled: Optional[bool] = None\n",
     "    auto_stop_stalled: Optional[bool] = None\n    max_disk_percent: Optional[int]  = None\n"),
    ('"webhook_url": str, "auto_stop_stalled": bool,\n',
     '"webhook_url": str, "auto_stop_stalled": bool, "max_disk_percent": int,\n'),
    ('        rec_id = str(uuid.uuid4())[:8]\n        recordings[rec_id] = {\n            "id": rec_id, "channel_id": ch_id,\n            "url": ch["url"]',
     '        if _start_blocked():\n            return None\n'
     '        rec_id = str(uuid.uuid4())[:8]\n        recordings[rec_id] = {\n            "id": rec_id, "channel_id": ch_id,\n            "url": ch["url"]'),
    ('        raise HTTPException(400, "Already recording")\n    rec_id = await _start_recording_for_channel(ch_id)\n',
     '        raise HTTPException(400, "Already recording")\n    if why := _start_blocked():\n        raise HTTPException(507, why)\n'
     '    rec_id = await _start_recording_for_channel(ch_id)\n'),
    ('    if is_live and not channels[ch_id].get("recording_id"):\n',
     '    if is_live and not channels[ch_id].get("recording_id") and not _start_blocked():\n'),
    ('        if fp and Path(fp).exists():\n            suffix    = Path(fp).suffix\n',
     '        if fp and Path(fp).exists() and _fits_copy(rec, fp):\n            suffix    = Path(fp).suffix\n'),
    ('        if auto_convert and fp and not fp.endswith(".mp4") and Path(fp).exists():\n',
     '        if auto_convert and fp and not fp.endswith(".mp4") and Path(fp).exists() and _fits_copy(rec, fp):\n'),
]

HTML = [
    ('            <div class="srow"><div class="lbl"><b>Disk Usage</b>',
     '            <div class="srow"><div class="lbl"><b>Stop recording when disk is full</b>'
     '<span>Stops all video and chat recording at this disk usage (0 = off)</span>'
     '<span id="dlInfo" style="white-space:pre-line"></span></div>'
     '<div style="display:flex;gap:6px;align-items:center">'
     '<input class="tin" type="number" id="in-disklimit" min="0" max="99" inputmode="numeric" style="width:70px" oninput="diskLimitInfo()">%</div></div>\n'
     '            <div class="srow"><div class="lbl"><b>Disk Usage</b>'),
    ("    $('in-retention').value=settings.retention_days??0;\n",
     "    $('in-retention').value=settings.retention_days??0;\n    $('in-disklimit').value=settings.max_disk_percent??0;\n"),
    ("retention_days:+$('in-retention').value||0,\n",
     "retention_days:+$('in-retention').value||0,max_disk_percent:diskLimitVal(),\n"),
    ("    toast('Settings saved');fetchSlots();\n",
     "    $('in-disklimit').value=diskLimitVal();toast('Settings saved');fetchSlots();fetchGuard();\n"),
    ("async function fetchDisk(){",
     "let guard=null;\n"
     "function diskLimitVal(){return Math.min(99,Math.max(0,Math.round(+$('in-disklimit').value||0)))}\n"
     "function diskLimitInfo(){\n"
     "  if(!guard||guard.percent==null){$('dlInfo').textContent='';return}\n"
     "  const v=diskLimitVal(),size=guard.used+guard.free,left=p=>fmtB(size*(100-p)/100);\n"
     "  let t=v?`At ${v}% there will be ${left(v)} free of ${fmtB(size)}.`:`Off. For example, 90% would leave ${left(90)} free of ${fmtB(size)}.`;\n"
     "  t+=`\\nNow ${guard.percent}% used, ${fmtB(guard.free)} free.`;\n"
     "  if(v&&guard.percent>=v)t+='\\nThe disk is already above this limit: saving stops all recordings.';\n"
     "  else if(v)t+=`\\nRecording resumes below ${Math.max(1,v-2)}%.`;\n"
     "  $('dlInfo').textContent=t;\n"
     "}\n"
     "async function fetchGuard(){try{\n"
     "  guard=await api('/api/disk-limit');\n"
     "  $('diskBar').hidden=!guard.paused;\n"
     "  if(guard.paused)$('diskBar').textContent=`Recording stopped: disk ${guard.percent}% full (limit ${guard.limit}%). Resumes below ${guard.resume_below}%.`;\n"
     "  diskLimitInfo();\n"
     "}catch{}}\n"
     "async function fetchDisk(){"),
    ("  fetchDisk();loadCookies();fetchYd();\n", "  fetchDisk();fetchGuard();loadCookies();fetchYd();\n"),
    ("  fetchChannels();fetchSlots();\n", "  fetchChannels();fetchSlots();fetchGuard();\n"),
    ("fetchChannels(),loadAcc(),fetchSlots()]", "fetchChannels(),loadAcc(),fetchSlots(),fetchGuard()]"),
    ('<div class="main">\n', '<div id="diskBar" role="alert" hidden></div>\n<div class="main">\n'),
    ("</head>",
     "<style>#diskBar{padding:9px 14px;background:var(--acc);color:#fff;font-size:13px;font-weight:600;text-align:center}</style>\n</head>"),
]


def patch(path, edits):
    p = Path(path)
    s = p.read_text(encoding="utf-8")
    for old, new in edits:
        if s.count(old) != 1:
            sys.exit(f"06-disk-limit: {p.name}: expected 1 match, found {s.count(old)}: {old.strip()[:70]!r}")
        s = s.replace(old, new)
    p.write_text(s, encoding="utf-8")


app = Path(sys.argv[1] if len(sys.argv) > 1 else "/app")
patch(app / "main.py", MAIN)
patch(app / "index.html", HTML)
print("06-disk-limit: disk limit setting added")
