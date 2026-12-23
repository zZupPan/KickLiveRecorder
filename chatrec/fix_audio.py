"""Repair Kick recordings made while streamerREC delayed their audio by 1 s.

    python -m chatrec.fix_audio            # dry run: only lists affected files
    python -m chatrec.fix_audio --apply    # repairs them in place

A file counts as affected when its audio starts with 0.95-1.1 s of digital
silence, which is what the delay inserted. Repaired files no longer match, so
running this again is safe. Streams are copied, not re-encoded. Each file is
replaced only after the new copy has been checked; this needs free space for
one extra copy of the largest file.
"""
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("RECORDINGS_DIR", "/recordings")) / "Kick"


def leading_silence(f: Path) -> float:
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-t", "5", "-i", str(f), "-map", "0:a:0",
         "-af", "silencedetect=n=-90dB:d=0.3", "-f", "null", "-"],
        capture_output=True, text=True, errors="replace")
    start = re.search(r"silence_start: (-?[\d.]+)", r.stderr)
    end = re.search(r"silence_end: ([\d.]+)", r.stderr)
    if not start or not end or float(start[1]) > 0.05:
        return 0.0
    return float(end[1])


def duration(f: Path, stream: str) -> float:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", stream,
         "-show_entries", "stream=duration", "-of", "csv=p=0", str(f)],
        capture_output=True, text=True)
    return float(r.stdout.strip().split("\n")[0].strip(","))


def repair(f: Path) -> None:
    tmp = f.with_name(f.stem + ".avfix.tmp")
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(f), "-ss", "1", "-i", str(f),
             "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
             "-movflags", "+faststart", "-f", "mp4", str(tmp)],
            check=True)
        if abs(duration(tmp, "v:0") - duration(f, "v:0")) > 0.5:
            raise RuntimeError("video length changed")
        if abs(duration(f, "a:0") - duration(tmp, "a:0") - 1) > 0.2:
            raise RuntimeError("unexpected audio length")
        if leading_silence(tmp) > 0.5:
            raise RuntimeError("audio still delayed")
        os.replace(tmp, f)
    finally:
        tmp.unlink(missing_ok=True)


def main() -> int:
    apply = "--apply" in sys.argv[1:]
    found = failed = 0
    for f in sorted(ROOT.rglob("*.mp4")):
        if time.time() - f.stat().st_mtime < 300:
            print(f"skip (recently written)  {f}")
            continue
        if not 0.95 <= leading_silence(f) <= 1.1:
            print(f"ok                       {f}")
            continue
        found += 1
        if not apply:
            print(f"AFFECTED                 {f}")
            continue
        try:
            repair(f)
            print(f"repaired                 {f}")
        except Exception as exc:
            failed += 1
            print(f"FAILED, left unchanged   {f}: {exc}")
    print(f"\n{found} affected, {failed} failed" + ("" if apply else " (dry run, use --apply to repair)"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
