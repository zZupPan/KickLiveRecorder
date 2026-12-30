"""Let a recording go on after the stream was interrupted, see chatrec/resume.py.

run_recording records one file and then finishes the recording. Here it may instead
record a further file into the same recording; start time and log then carry on. Adds the
setting to main.py and to Settings, and shows the wait on the channel card.

Runs after 06-disk-limit.py; fails the build if upstream's code changed.
"""
import sys
from pathlib import Path

MAIN = [
    ('    "max_disk_percent": 0,   # 0 = no limit\n',
     '    "max_disk_percent": 0,   # 0 = no limit\n    "resume_minutes":   0,   # 0 = off\n'),
    ('    max_disk_percent: Optional[int]  = None\n',
     '    max_disk_percent: Optional[int]  = None\n    resume_minutes:   Optional[int]  = None\n'),
    ('"max_disk_percent": int,\n', '"max_disk_percent": int, "resume_minutes": int,\n'),
    # Files of an unfinished recording must not be forgotten when the server is killed.
    ('        if rec.get("status") in ("completed", "error", "archived"):\n            saved_recordings',
     '        if rec.get("status") in ("completed", "error", "archived") or rec.get("part") or rec.get("parts"):\n            saved_recordings'),
    ('def _start_blocked() -> str:\n', '_resumer = None   # set by chatrec.app\n\n\ndef _start_blocked() -> str:\n'),
    ('async def run_recording(rec_id: str):\n',
     'async def run_recording(rec_id: str):\n    while await _record_file(rec_id):\n        pass\n\n\n'
     'async def _record_file(rec_id: str):\n    """Record one file; True = the stream was interrupted and is back."""\n'),
    # The file is converted afterwards anyway; doing it here would delay the next one.
    ('"--fixup", "force" if fmt == "mp4" else "warn",\n',
     '"--fixup", "never" if _resumer.wanted(rec) else "force" if fmt == "mp4" else "warn",\n'),
    ('    rec["started_at"] = time.time()\n    rec["log"]        = []\n',
     '    rec["started_at"] = rec.get("started_at") or time.time()\n    rec["log"]        = rec.get("log") or []\n'
     '    _resumer.begin(rec, str(rec_dir / stem))\n'),
    ('                            rec["bytes"] = sz\n', '                            rec["bytes"] = sz + _earlier(rec)\n'),
    # chatrec/sync.py reads ffmpeg's output
    ('                rec["log"].append(line)\n', '                rec["log"].append(line)\n                _sync_line(rec, line)\n'),
    ('                await asyncio.sleep(max_dur_mins * 60)\n',
     '                await asyncio.sleep(max(0, rec["started_at"] + max_dur_mins * 60 - time.time()))\n'),
    ('        # Remux to fix containers and move moov atom to file start for\n',
     '        if await _resumer.again(rec):\n            return True\n\n'
     '        # Remux to fix containers and move moov atom to file start for\n'),
    ('                channels[ch_id]["is_live"]      = True\n',
     '                channels[ch_id]["is_live"]      = not r.get("waiting_since")\n'),
    ('            c["rec_status"]  = r["status"]\n',
     '            c["rec_status"]  = r["status"]\n            c["rec_waiting"] = bool(r.get("waiting_since"))\n'),
    ('REMUX_TIMEOUT        = 6 * 3600\n', 'REMUX_TIMEOUT        = 6 * 3600\nfrom chatrec.resume import earlier as _earlier\nfrom chatrec.sync import line as _sync_line\n'),
]
TWICE = ('rec["bytes"] = int(v * u)\n', 'rec["bytes"] = int(v * u) + _earlier(rec)\n')

HTML = [
    ('            <div class="srow"><div class="lbl"><b>Auto-Stop Stalled</b>',
     '            <div class="srow"><div class="lbl"><b>Continue After an Interruption</b>'
     '<span>How long to wait for a Kick or Twitch stream to come back and keep it in one recording (0 = off). MP4 only.</span></div>'
     '<div style="display:flex;gap:6px;align-items:center">'
     '<input class="tin" type="number" id="in-resume" min="0" max="60" inputmode="numeric" style="width:70px">min</div></div>\n'
     '            <div class="srow"><div class="lbl"><b>Auto-Stop Stalled</b>'),
    ("    $('in-maxdur').value=settings.max_duration??0;\n",
     "    $('in-maxdur').value=settings.max_duration??0;\n    $('in-resume').value=settings.resume_minutes??0;\n"),
    ("      max_duration:+$('in-maxdur').value||0,",
     "      max_duration:+$('in-maxdur').value||0,resume_minutes:Math.min(60,Math.max(0,Math.round(+$('in-resume').value||0))),"),
    ("const on=!!ch.is_live||ch.rec_status==='recording',", "const on=!ch.rec_waiting&&(!!ch.is_live||ch.rec_status==='recording'),"),
    ("${isRec?'REC':ch.is_live?", "${isRec?ch.rec_waiting?'WAITING':'REC':ch.is_live?"),
    ('<span class="metric">⚡ ${esc(ch.rec_speed||\'—\')}</span>',
     '<span class="metric">${ch.rec_waiting?\'Interrupted, waiting for the stream\':\'⚡ \'+esc(ch.rec_speed||\'—\')}</span>'),
]


def patch(path, edits):
    s = path.read_text(encoding="utf-8")
    for old, new, *count in edits:
        if s.count(old) != (count[0] if count else 1):
            sys.exit(f"15-resume: {path.name}: unexpected number of matches, {s.count(old)}: {old.strip()[:70]!r}")
        s = s.replace(old, new)
    path.write_text(s, encoding="utf-8")


app = Path(sys.argv[1] if len(sys.argv) > 1 else "/app")
patch(app / "main.py", [*MAIN, (*TWICE, 2)])
patch(app / "index.html", HTML)
print("15-resume: recordings continue after an interruption")
