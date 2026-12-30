"""Store how many chat peaks the player marks (`chat_peaks`, chosen in chatrec/pages/watch.html).

Runs after 15-resume.py; fails the build if upstream's code changed.
"""
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/app/main.py")
s = p.read_text(encoding="utf-8")
for old, new in [
    ('    "resume_minutes":   0,   # 0 = off\n', '    "resume_minutes":   0,   # 0 = off\n    "chat_peaks":       "few",\n'),
    ('    resume_minutes:   Optional[int]  = None\n',
     '    resume_minutes:   Optional[int]  = None\n    chat_peaks:       Optional[str]  = None\n'),
    ('"resume_minutes": int,\n', '"resume_minutes": int, "chat_peaks": str,\n'),
]:
    if s.count(old) != 1:
        sys.exit(f"16-chat-peaks: expected 1 match, found {s.count(old)}: {old.strip()[:70]!r}")
    s = s.replace(old, new)
p.write_text(s, encoding="utf-8")
print("16-chat-peaks: setting added")
