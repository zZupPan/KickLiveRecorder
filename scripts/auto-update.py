#!/usr/bin/env python3
"""Find newer versions of everything in the image, test them, and release what works.

    ./scripts/auto-update.py run       check, build, test and release (for a scheduler)
    ./scripts/auto-update.py check     only list the available updates
    ./scripts/auto-update.py prepare   write all updates into the working tree
    ./scripts/auto-update.py test      build and test the working tree
    ./scripts/auto-update.py publish [COMMIT]   release exactly what `test` or `run` approved;
                                       a new streamerREC only with its reviewed commit
    ./scripts/auto-update.py hold      skip the newest streamerREC until there is a newer one

Followed: streamerREC releases, the Python base image, Debian packages (ffmpeg) and all
Python libraries. Versions are pinned in the Dockerfile and requirements.txt, so every
release can be rebuilt and its commit shows what changed.

- A new streamerREC, yt-dlp, curl_cffi or websockets is released at once, everything
  else is collected for a week, because each release means a restart of the recorder.
- Libraries must have been public for 3 days, yt-dlp for 1 day. For an urgent yt-dlp fix:
  UPDATE_YTDLP_NOW=1. Nothing from a package runs outside a container (no source builds).
- A build is released only if scripts/smoke-test.py finds nothing that works in the
  published image but not in the new one. If all updates together fail, smaller sets
  are tried, so that a broken library does not hold back a yt-dlp fix.
- A new streamerREC is built and tested, but waits for a review of its changes and
  `publish COMMIT`: tests cannot tell whether foreign code is trustworthy.

`run` resets the working tree to origin/main: use a clone of its own. It ends with the
line {"wakeAgent": false} when there is nothing to report.
Settings: DOCKER, CHROME, REG as in the other scripts; UPDATE_STATE = state folder.
Needs: pip install uv websockets curl_cffi
"""
import datetime as dt
import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("UPDATE_STATE", REPO.parent / "update-state"))
DOCKER = shlex.split(os.environ.get("DOCKER", "docker"))
IMAGE = os.environ.get("REG", "gitea.hrasci.eu/zzuppan") + "/kickliverecorder"
CANDIDATE = f"{IMAGE}:candidate"
UPSTREAM = "co-te/streamerREC"
OWN_LIBS = ["yt-dlp", "curl_cffi", "websockets"]  # what chatrec/ and Kick need on top of streamerREC
URGENT = {"streamerREC", "yt-dlp", "curl-cffi", "websockets"}
MIN_AGE_DAYS, YTDLP_AGE_DAYS, ROUTINE_DAYS, REMIND_DAYS = 3, 1, 7, 7
# Never excused by the published image failing too: without them the build is untested.
REQUIRED = {"test run", "start", "login required", "data kept", "ui"}
MIN_FREE = 6 * 1024**3

DOCKERFILE, LOCK = REPO / "Dockerfile", REPO / "requirements.txt"
RE_BASE = re.compile(r"^FROM (python:[\w.-]+)@(sha256:[0-9a-f]{64})$", re.M)
RE_REF = re.compile(r"^ARG STREAMREC_REF=([0-9a-f]{40})$", re.M)
RE_TAG = re.compile(r"^# streamerREC release: (\S+)$", re.M)
RE_APT = re.compile(r"^ARG APT_REFRESH=(\S+)$", re.M)


def sh(*cmd, timeout=1500, ok=True, **kw):
    p = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout, cwd=REPO, **kw)
    if ok and p.returncode:
        raise RuntimeError(f"{' '.join(map(str, cmd))[:160]}\n{(p.stderr or p.stdout).strip()[-1500:]}")
    return p.stdout.strip()


def git(*a, **kw):
    return sh("git", *a, **kw)


def docker(*a, **kw):
    return sh(*DOCKER, *a, **kw)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "KickLiveRecorder-update"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode()


def load():
    f = STATE / "state.json"
    return json.loads(f.read_text()) if f.exists() else {}


def save(state):
    tmp = STATE / "state.json.tmp"
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE / "state.json")


def one(pattern, text):
    found = pattern.findall(text)
    if len(found) != 1:
        raise RuntimeError(f"Dockerfile: expected one line matching {pattern.pattern}, found {len(found)}")
    return found[0]


def number(tag):
    return tuple(int(x) for x in re.findall(r"\d+", tag))


def pins(text):
    return dict(re.findall(r"^([\w.-]+)==([^\s;\\]+)", text, re.M))


# -- finding updates ------------------------------------------------------------------

def upstream_release(cur_tag, cur_ref, held=""):
    """(tag, commit) of the newest release that is not on hold, never older than the current one."""
    tag = json.loads(fetch(f"https://api.github.com/repos/{UPSTREAM}/releases/latest"))["tag_name"]
    if tag == held or number(tag) < number(cur_tag):
        return cur_tag, cur_ref
    refs = dict(reversed(x.split("\t")) for x in git(
        "ls-remote", f"https://github.com/{UPSTREAM}.git", f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}").splitlines())
    return tag, refs.get(f"refs/tags/{tag}^{{}}") or refs[f"refs/tags/{tag}"]


def compile_lock(ref, only=()):
    """Newest versions that fit together, as the text of requirements.txt."""
    reqs = fetch(f"https://raw.githubusercontent.com/{UPSTREAM}/{ref}/requirements.txt")
    names = [m[1] for x in reqs.splitlines() if (m := re.match(r"\s*([\w.-]+(?:\[[\w,.-]+\])?)", x))]
    now = dt.datetime.now(dt.timezone.utc)
    ytdlp = now - dt.timedelta(days=0 if os.environ.get("UPDATE_YTDLP_NOW") else YTDLP_AGE_DAYS)
    pinned = pins(LOCK.read_text()).get("yt-dlp") if LOCK.exists() else None
    own = [f"yt-dlp>={pinned}" if pinned and x == "yt-dlp" else x for x in OWN_LIBS]   # never go back
    work = STATE / "requirements.txt"
    work.write_text(LOCK.read_text() if LOCK.exists() else "")
    sh("uv", "pip", "compile", "-", "-o", work, "--quiet", "--no-build", "--python-platform", "linux", "--python-version", "3.12",
       "--generate-hashes", "--no-annotate", "--custom-compile-command", "scripts/auto-update.py prepare",
       "--exclude-newer", (now - dt.timedelta(days=MIN_AGE_DAYS)).strftime("%Y-%m-%dT00:00:00Z"),
       "--exclude-newer-package", f"yt-dlp={ytdlp.strftime('%Y-%m-%dT%H:%M:%SZ')}",
       *([x for p in only for x in ("--upgrade-package", p)] or ["--upgrade"]),
       input="\n".join(names + own) + "\n")
    return work.read_text()


def find(held=""):
    text = DOCKERFILE.read_text()
    (base, digest), ref, tag = one(RE_BASE, text), one(RE_REF, text), one(RE_TAG, text)
    new_tag, new_ref = upstream_release(tag, ref, held)
    new_digest = docker("buildx", "imagetools", "inspect", base, "--format", "{{.Manifest.Digest}}")
    docker("pull", "-q", f"{IMAGE}:latest")
    apt = docker("run", "--rm", "-u", "0", "--entrypoint", "sh", f"{IMAGE}:latest", "-c",
                 "apt-get update -qq && apt-get -s -o APT::Get::Show-User-Simulation-Note=no upgrade")
    apt = re.findall(r"^Inst (\S+) \[(\S+)\] \((\S+)", apt, re.M)
    up = {"ref": new_ref, "tag": new_tag, "digest": new_digest, "apt": bool(apt or new_digest != digest),
          "lock": compile_lock(new_ref)}
    changes = {}
    if new_ref != ref:
        changes["streamerREC"] = f"{tag} -> {new_tag}"
    old, new = pins(LOCK.read_text()), pins(up["lock"])
    for name in sorted(old.keys() | new.keys(), key=lambda n: (n not in URGENT, n)):
        if old.get(name) != new.get(name):
            changes[name] = f"{old.get(name, 'new')} -> {new.get(name, 'removed')}"
    if new_digest != digest:
        changes["Python base image"] = "rebuilt"
    for name, was, now in apt:
        changes[f"{name} (Debian)"] = f"{was} -> {now}"
    return up, changes


def apply(up):
    s = DOCKERFILE.read_text()
    s = RE_BASE.sub(lambda m: f"FROM {m[1]}@{up['digest']}", s)
    s = RE_REF.sub(f"ARG STREAMREC_REF={up['ref']}", s)
    s = RE_TAG.sub(f"# streamerREC release: {up['tag']}", s)
    if up["apt"]:
        s = RE_APT.sub(f"ARG APT_REFRESH={dt.date.today()}", s)
    DOCKERFILE.write_text(s)
    LOCK.write_text(up["lock"])


def reset():
    git("fetch", "-q", "origin", "main")
    git("checkout", "-q", "-B", "main", "origin/main")
    git("reset", "-q", "--hard", "origin/main")
    git("clean", "-qfd")


# -- testing --------------------------------------------------------------------------

def smoke(image):
    out = STATE / "smoke.json"
    out.unlink(missing_ok=True)
    p = subprocess.run([sys.executable, REPO / "scripts" / "smoke-test.py", image, "--old", f"{IMAGE}:latest",
                        "--json", out], capture_output=True, text=True, timeout=1200)
    with open(STATE / "smoke.log", "a") as f:
        f.write(f"\n=== {dt.datetime.now():%F %T} {image}\n{p.stdout}{p.stderr}")
    if not out.exists():
        raise RuntimeError("smoke test crashed: " + p.stderr[-800:])
    return {k: v["detail"] for k, v in json.loads(out.read_text()).items() if not v["ok"]}


def build_and_test(baseline):
    """'' if the working tree can be released, else the reason. baseline caches the published image's failures."""
    if shutil.disk_usage("/").free < MIN_FREE:
        raise RuntimeError("less than 6 GB free disk space")
    try:
        docker("build", "-t", CANDIDATE, ".")
    except RuntimeError as e:
        return f"The build failed:\n{e}"
    failed = smoke(CANDIDATE)
    if failed:
        # Sites and live channels fail on their own at times: compare with the published
        # image, and believe a new failure only when it happens twice.
        if "failed" not in baseline:
            baseline["failed"] = smoke(f"{IMAGE}:latest")
        if failed.keys() - baseline["failed"].keys() or REQUIRED & failed.keys():
            again = smoke(CANDIDATE)
            failed = {k: v for k, v in again.items() if k in failed}
        new = {k: v for k, v in failed.items() if k not in baseline["failed"] or k in REQUIRED}
        if new:
            return "Broken by the update, or not testable:\n" + "\n".join(f"- {k}: {v}" for k, v in new.items())
        if {"record Kick", "record Twitch"} <= failed.keys():
            return "Neither Kick nor Twitch could be recorded, also not with the published image."
    return ""


def tree():
    git("add", "-A")
    return git("write-tree")


def approve(state, message):
    """Remember what was tested. `review` is the new streamerREC commit someone has to read first."""
    ref = one(RE_REF, DOCKERFILE.read_text())
    review = ref if ref != one(RE_REF, git("show", "HEAD:Dockerfile")) else ""
    state["approved"] = {"tree": tree(), "parent": git("rev-parse", "HEAD"), "message": message,
                         "image": docker("image", "inspect", CANDIDATE, "--format", "{{.Id}}"), "review": review}
    save(state)
    return review


# -- releasing ------------------------------------------------------------------------

def digest_of(tag):
    return docker("buildx", "imagetools", "inspect", f"{IMAGE}:{tag}", "--format", "{{.Manifest.Digest}}")


def finish(state):
    """Point `latest` at the released commit's image; repeated by the next run if it fails."""
    tag = state["finish"]
    docker("pull", "-q", f"{IMAGE}:{tag}")
    docker("tag", f"{IMAGE}:{tag}", f"{IMAGE}:latest")
    docker("push", "-q", f"{IMAGE}:latest")
    if digest_of(tag) != digest_of("latest"):
        raise RuntimeError(f"registry: latest is not {tag}")
    del state["finish"]
    save(state)


def publish(state, reviewed=""):
    a = state.get("approved")
    if not a:
        raise RuntimeError("nothing approved: run `test` first")
    if a["review"] and reviewed != a["review"]:
        raise RuntimeError(f"this build has a new streamerREC, commit {a['review']}. Read its changes, "
                           f"then run `publish {a['review']}`")
    git("fetch", "-q", "origin", "main")
    if a["parent"] != git("rev-parse", "origin/main") or a["parent"] != git("rev-parse", "HEAD"):
        raise RuntimeError("main has changed since the test: start again with `run`")
    if tree() != a["tree"] or docker("image", "inspect", CANDIDATE, "--format", "{{.Id}}") != a["image"]:
        raise RuntimeError("files or image have changed since the test: run `test` again")
    latest = docker("image", "inspect", f"{IMAGE}:latest", "--format", "{{.Id}}")
    rollback = next((t for t, i in (x.split() for x in docker("images", IMAGE, "--no-trunc", "--format", "{{.Tag}} {{.ID}}").splitlines())
                     if i == latest and re.fullmatch(r"[0-9a-f]{7}", t)), state.get("released", "unknown"))
    git("commit", "-q", "-m", a["message"])
    tag = git("rev-parse", "--short=7", "HEAD")
    docker("tag", CANDIDATE, f"{IMAGE}:{tag}")
    docker("push", "-q", f"{IMAGE}:{tag}")
    git("push", "-q", "origin", "HEAD:main")
    state.pop("approved")
    state.update(finish=tag, released=tag, released_at=time.time())
    save(state)
    finish(state)
    docker("rmi", CANDIDATE, ok=False)
    for old in docker("images", IMAGE, "--format", "{{.Tag}}").splitlines()[4:]:
        if re.fullmatch(r"[0-9a-f]{7}", old) and old != tag:
            docker("rmi", f"{IMAGE}:{old}", ok=False)
    return f"RELEASED {IMAGE}:{tag} (also latest). Rollback tag: {rollback}\n{a['message']}"


def message(changes):
    top = [f"{k} {v.split(' -> ')[-1]}" for k, v in changes.items() if k in URGENT]
    rest = len(changes) - len(top)
    title = "Update " + ", ".join(top + ([f"{rest} {'other ' * bool(top)}package{'s' * (rest > 1)}"] if rest else []))
    return title + "\n\n" + "\n".join(f"- {k}: {v}" for k, v in changes.items())


def upstream_diff(old_ref, new_ref):
    out = STATE / f"streamerREC-{new_ref}.diff"
    out.write_text(fetch(f"https://github.com/{UPSTREAM}/compare/{old_ref}...{new_ref}.diff"))
    return out


# -- commands -------------------------------------------------------------------------

def run(state):
    if "finish" in state:
        finish(state)
        print(f"RELEASED {IMAGE}:{state['released']}: finished an interrupted release\n")
    reset()
    old_ref = one(RE_REF, DOCKERFILE.read_text())
    up, changes = find(state.get("held", ""))
    due = time.time() - state.get("released_at", 0) > ROUTINE_DAYS * 86400
    if not changes or not (due or URGENT & changes.keys()):
        return
    signature = json.dumps(changes, sort_keys=True)
    blocked = state.get("blocked", {})
    known = blocked.get("signature") == signature
    if known and time.time() - blocked["tried"] < 86400 * 0.9:
        return

    sets = [("all updates", up)]
    if "streamerREC" in changes:
        sets.append(("everything except streamerREC", None))
    if {"yt-dlp", "curl-cffi", "websockets"} & changes.keys():
        sets.append(("only yt-dlp, curl_cffi and websockets", None))
    baseline, problems, done = {}, [], {}
    for name, cand in sets:
        reset()
        text = DOCKERFILE.read_text()
        stay = {"ref": old_ref, "tag": one(RE_TAG, text)}
        if name.startswith("everything"):
            cand = {**up, **stay, "lock": compile_lock(old_ref)}
        elif name.startswith("only"):
            cand = {**stay, "digest": one(RE_BASE, text)[1], "apt": False, "lock": compile_lock(old_ref, OWN_LIBS)}
        apply(cand)
        if not git("status", "--porcelain"):
            continue
        why = build_and_test(baseline)
        if why:
            problems.append(f"FAILED with {name}:\n{why}")
            continue
        old, new = pins(git("show", "HEAD:requirements.txt")), pins(cand["lock"])
        done = {k: v for k, v in changes.items()
                if (cand["ref"] != old_ref if k == "streamerREC" else old.get(k) != new.get(k)
                    if k in old or k in new else cand["apt"])}
        if review := approve(state, message(done)):
            print(f"REVIEW NEEDED: streamerREC {changes['streamerREC']} is built and all tests passed. Not released yet.\n"
                  f"Diff: {upstream_diff(old_ref, review)}\nAfter reading it: publish {review}\n\n{message(done)}")
        else:
            print(publish(state))
        break
    if baseline.get("failed"):
        problems.append("Also failing with the version published so far, so not caused by an update:\n"
                        + "\n".join(f"- {k}: {v}" for k, v in baseline["failed"].items()))
    if any(p.startswith("FAILED") for p in problems):
        first = blocked.get("reported", 0) if known else 0
        report = time.time() - first > REMIND_DAYS * 86400
        # What is still open after a partial release is what the next run will find.
        left = {k: v for k, v in changes.items() if k not in done}
        state["blocked"] = {"signature": json.dumps(left, sort_keys=True), "tried": time.time(),
                            "reported": time.time() if report else first}
        if report or "approved" in state:
            print("\nNOT RELEASED\n" + "\n\n".join(problems) + "\n\nAll available updates:\n"
                  + "\n".join(f"- {k}: {v}" for k, v in changes.items()))
    else:
        state.pop("blocked", None)
        if problems:
            print("\n" + "\n\n".join(problems))
    save(state)


def main():
    cmd = sys.argv[1] if len(sys.argv) == 2 or sys.argv[1:2] == ["publish"] and len(sys.argv) == 3 else ""
    if cmd not in ("run", "check", "prepare", "test", "publish", "hold"):
        sys.exit(__doc__)
    STATE.mkdir(parents=True, exist_ok=True)
    lock = open(STATE / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("another update is running")
    state = load()
    if cmd == "run":
        import contextlib
        import io
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                run(state)
        except Exception as e:
            # One bad night (network, registry) is not worth a message, three are.
            state = load()
            state["errors"] = state.get("errors", 0) + 1
            save(state)
            print(f"{type(e).__name__}: {e}", file=sys.stderr)
            if state["errors"] % 7 == 3 or "finish" in state or out.getvalue():
                print(out.getvalue() + f"\nUPDATE CHECK FAILED ({state['errors']} times in a row): {type(e).__name__}: {e}")
                return
        else:
            state = load()
            if state.pop("errors", None):
                save(state)
        text = out.getvalue().strip()
        print(text or 'Nothing to report.\n{"wakeAgent": false}')
    elif cmd == "check":
        print("\n".join(f"{k}: {v}" for k, v in find()[1].items()) or "up to date")
    elif cmd == "prepare":
        reset()
        up, changes = find(state.get("held", ""))
        apply(up)
        state["prepared"] = message(changes) if changes else ""
        save(state)
        print(state["prepared"] or "up to date")
    elif cmd == "test":
        state.pop("approved", None)
        save(state)
        baseline = {}
        why = build_and_test(baseline)
        if baseline.get("failed"):
            print("Fails with the published image too:", json.dumps(baseline["failed"], indent=1))
        if why:
            sys.exit(why)
        review = approve(state, state.get("prepared") or "Update")
        if review:
            print(f"Diff: {upstream_diff(one(RE_REF, git('show', 'HEAD:Dockerfile')), review)}")
        print(f"All tests passed. `{f'publish {review}'.strip()}` releases this build.")
    elif cmd == "hold":
        state.pop("approved", None)
        state["held"] = json.loads(fetch(f"https://api.github.com/repos/{UPSTREAM}/releases/latest"))["tag_name"]
        save(state)
        print(f"streamerREC {state['held']} is skipped until a newer release.")
    else:
        print(publish(state, *sys.argv[2:]))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        sys.exit(f"Error: {e}")
