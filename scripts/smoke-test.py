#!/usr/bin/env python3
"""Test a built image against live streams, the way a user would use it.

    pip install websockets curl_cffi
    ./scripts/smoke-test.py IMAGE [--old IMAGE] [--json FILE]

Records two live channels each on Kick and Twitch and one on YouTube, then checks the
files, the chat, the login and the web UI in a headless browser. With --old, the data
volume is first created by that image, so the update itself is tested too.

Needs Docker (DOCKER="sudo -n docker" to change the command) and Chrome or Chromium
(CHROME=/path). Takes about five minutes. Exit code 0 = all checks passed.
"""
import argparse
import asyncio
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

DOCKER = shlex.split(os.environ.get("DOCKER", "docker"))
PORT = int(os.environ.get("SMOKE_PORT", "18098"))
BASE = f"http://127.0.0.1:{PORT}"
NAME = "krl-smoke"
NET = "krl-smoke-net"   # network of the tested container, and the container that guards it
GUARD_IMAGE = "krl-smoke-guard"
# The tested image may contain code nobody has read yet: let it reach the internet, but
# neither this host nor the local network. Replies to our own requests are allowed.
GUARD_DOCKERFILE = "FROM alpine:3\nRUN apk add --no-cache iptables\n"
GUARD_RULES = ("iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT && "
               "iptables -A OUTPUT -o lo -j ACCEPT && "
               "for n in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 169.254.0.0/16 172.16.0.0/12 192.168.0.0/16; "
               "do iptables -A OUTPUT -d $n -j REJECT || exit 1; done && echo guarded && exec sleep infinity")
USER, PASSWORD = "smoketest", "Smoke-test-1234"
RECORD_SECONDS = 110
TWITCH_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"  # public id of the Twitch website
YOUTUBE = "https://www.youtube.com/@LofiGirl/live"   # streams around the clock

# Harmless options stay in use, the others must not get through in any spelling.
EXTRA_ARGS = "--limit-rate 50M --netrc-c 'touch /tmp/smoke-ran' -o/tmp/x --no-mtime"

NTFY = "https://ntfy.sh"
TOPIC = "krl-smoke-" + secrets.token_hex(8)

results: dict[str, dict] = {}


def check(name, ok, detail=""):
    results[name] = {"ok": bool(ok), "detail": str(detail)[:600]}
    print(f"{'ok  ' if ok else 'FAIL'} {name}: {str(detail)[:300]}", flush=True)
    return bool(ok)


def docker(*args, ok=True, timeout=180):
    p = subprocess.run([*DOCKER, *args], capture_output=True, text=True, timeout=timeout)
    if ok and p.returncode:
        raise RuntimeError(f"docker {' '.join(args)[:200]}: {(p.stderr or p.stdout).strip()[-400:]}")
    return p.stdout + (p.stderr if args[0] == "logs" else "")


class Api:
    cookie = ""

    def __call__(self, path, method="GET", body=None, headers=None, raw=False):
        h = {"Content-Type": "application/json", **(headers or {})}
        if self.cookie:
            h["Cookie"] = self.cookie
        req = urllib.request.Request(BASE + path, method=method, headers=h,
                                     data=None if body is None else json.dumps(body).encode())
        with urllib.request.urlopen(req, timeout=60) as r:
            if set_cookie := r.headers.get("Set-Cookie"):
                self.cookie = set_cookie.split(";")[0]
            data = r.read()
            return (r.status, data) if raw else json.loads(data or b"null")

    def status(self, path, **kw):
        try:
            return self(path, raw=True, **kw)[0]
        except urllib.error.HTTPError as e:
            return e.code


api = Api()


def guard():
    """Prepare the closed-off network that `start` puts the containers into."""
    p = subprocess.run([*DOCKER, "build", "-q", "-t", GUARD_IMAGE, "-"], input=GUARD_DOCKERFILE,
                       capture_output=True, text=True, timeout=300)
    if p.returncode:
        raise RuntimeError("network guard: " + p.stderr[-400:])
    docker("network", "create", NET)
    docker("run", "-d", "--name", NET, "--network", NET, "--cap-drop", "ALL", "--cap-add", "NET_ADMIN",
           "--cap-add", "NET_RAW", "-p", f"127.0.0.1:{PORT}:8080", GUARD_IMAGE, "sh", "-c", GUARD_RULES)
    for _ in range(20):
        if "guarded" in docker("logs", NET):
            return
        time.sleep(0.5)
    raise RuntimeError("network guard did not start: " + docker("logs", NET)[-400:])


def cleanup():
    docker("rm", "-f", NAME, NET, ok=False)
    docker("volume", "rm", "-f", NAME, ok=False)
    docker("network", "rm", NET, ok=False)


def start(image):
    docker("rm", "-f", NAME, ok=False)
    docker("run", "-d", "--name", NAME, "--network", f"container:{NET}", "--memory", "3g", "--pids-limit", "1000",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "-v", f"{NAME}:/recordings", image)
    for _ in range(60):
        try:
            return api("/api/health")
        except Exception:
            time.sleep(1)
    raise RuntimeError("did not start: " + docker("logs", "--tail", "15", NAME, ok=False)[-500:])


async def live_channels():
    """Two live channels per site, with 7TV emotes of their own if possible, and the size
    of 7TV's global set; a site that cannot be asked returns an empty list."""
    from curl_cffi.requests import AsyncSession

    kick, twitch, common = [], [], 0

    async def pick(s, site, found):
        own = []
        for name, uid in found:
            try:
                d = (await s.get(f"https://7tv.io/v3/users/{site}/{uid}")).json()
                own.append(len((d.get("emote_set") or {}).get("emotes") or []) >= 20)
            except Exception:
                own.append(False)
        ranked = sorted(zip(own, found), key=lambda x: not x[0])[:2]
        return [(name, has) for has, (name, _) in ranked]

    async with AsyncSession(impersonate="chrome", timeout=30) as s:
        try:
            d = (await s.get("https://kick.com/stream/livestreams/en?page=1&limit=10&sort=desc",
                             headers={"Accept": "application/json"})).json()
            kick = await pick(s, "kick", [(x["channel"]["slug"], x["channel"].get("user_id")) for x in d.get("data", d)])
        except Exception as e:
            print("kick live list:", e)
        try:
            r = await s.post("https://gql.twitch.tv/gql", headers={"Client-ID": TWITCH_CLIENT_ID},
                             json={"query": "{streams(first:10){edges{node{broadcaster{id login}}}}}"})
            twitch = await pick(s, "twitch", [(e["node"]["broadcaster"]["login"], e["node"]["broadcaster"]["id"])
                                              for e in r.json()["data"]["streams"]["edges"]])
        except Exception as e:
            print("twitch live list:", e)
        try:
            common = len((await s.get("https://7tv.io/v3/emote-sets/global")).json()["emotes"])
        except Exception as e:
            print("7TV global set:", e)
    return kick, twitch, common


# A raw recording in which two frames have a display time 16 hours ahead, as Twitch sends it
# at times where it splices a stream. Written into the volume while the recorder is stopped.
SPLICED = """
import json, subprocess
f = "/recordings/spliced.mp4"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x180:r=30", "-f", "lavfi", "-i", "sine",
                "-t", "20", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                "-bsf:v", "setts=pts='if(between(N,300,301),PTS+57000/TB,PTS)'", "-f", "mpegts", f], check=True)
s = json.load(open("/recordings/state.json"))
s["recordings"]["spliced"] = {"id": "spliced", "channel_id": "", "url": "", "platform": "Twitch", "status": "completed",
                              "created_at": 1, "started_at": 1, "ended_at": 21, "bytes": 1, "filepath": f, "filename": "spliced.mp4", "log": []}
s["channels"]["fake"] = {"id": "fake", "url": "FAKE_URL", "platform": "Kick", "display_name": "interrupted", "username": "interrupted",
                         "monitoring": False, "created_at": 1}
json.dump(s, open("/recordings/state.json", "w"))
"""


# A fake live stream on the container's own address. Its URL contains kick.com, which is how
# streamerREC tells platforms apart. It fails while /tmp/down exists.
FAKE_URL = "http://127.0.0.1:9000/kick.com/krl-smoke-interrupted/live.m3u8"
FAKE_LIVE = """
import datetime, http.server, os, subprocess, time
subprocess.run("mkdir -p /tmp/l; ffmpeg -v error -y -f lavfi -i testsrc=s=320x180:r=15 -f lavfi -i sine -t 160 -c:v libx264 "
               "-preset ultrafast -g 30 -c:a aac -f hls -hls_time 2 -hls_list_size 0 -hls_segment_filename /tmp/l/%d.ts /tmp/l/a.m3u8", shell=True, check=True)
begin = time.time()
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        n = int((time.time() - begin) / 2) + 6
        if os.path.exists("/tmp/down"): code, data = 502, b""
        elif self.path.endswith(".m3u8"):
            code, data = 200, ("#EXTM3U\\n#EXT-X-TARGETDURATION:2\\n#EXT-X-MEDIA-SEQUENCE:%d\\n" % (n - 6)
                               + "".join("#EXT-X-PROGRAM-DATE-TIME:%s\\n#EXTINF:2.0,\\n%d.ts\\n" % (
                                   datetime.datetime.fromtimestamp(begin + 2 * (i - 6), datetime.UTC).isoformat(), i) for i in range(n - 6, n))).encode()
        else: code, data = 200, open("/tmp/l/" + os.path.basename(self.path), "rb").read()
        self.send_response(code)
        self.send_header("Content-Type", "application/vnd.apple.mpegurl" if self.path.endswith("8") else "video/mp2t")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
http.server.ThreadingHTTPServer(("127.0.0.1", 9000), H).serve_forever()
"""


def check_interrupted():
    """A stream that drops for a few seconds must end up as one recording of the full length."""
    try:
        api("/api/settings", "PATCH", {"resume_minutes": 5})
        docker("exec", "-d", NAME, "python", "-c", FAKE_LIVE)
        for _ in range(60):
            time.sleep(1)
            if docker("exec", NAME, "curl", "-s", FAKE_URL, ok=False).startswith("#EXTM3U"):
                break
        api("/api/channels/fake/record", "POST")
        time.sleep(20)
        docker("exec", NAME, "touch", "/tmp/down")
        time.sleep(8)
        waited = [bool(x.get("waiting_since")) for x in api("/api/recordings") if x["channel_id"] == "fake"]
        docker("exec", NAME, "rm", "/tmp/down")
        time.sleep(30)
        api("/api/channels/fake/stop", "POST")
        for _ in range(20):
            time.sleep(2)
            recs = [x for x in api("/api/recordings") if x["channel_id"] == "fake"]
            if all(x["status"] != "recording" and "parts" not in x for x in recs):
                break
        out = docker("exec", NAME, "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "json",
                     recs[0]["filepath"], ok=False)
        lengths = {s["codec_type"]: float(s["duration"]) for s in json.loads(out or "{}").get("streams", [])}
        clock = recs[0]["ended_at"] - recs[0]["started_at"]
        files = docker("exec", NAME, "sh", "-c", "find /recordings -path '*interrupted*' -type f | wc -l").strip()
        check("interrupted stream", waited == [True] and len(recs) == 1 and len(recs[0].get("gaps") or []) == 1 and files == "1"
              and len(lengths) == 2 and all(abs(x - clock) < 8 for x in lengths.values()),
              f"{len(recs)} recording(s), {files} file(s), waited: {waited}, gaps: {len(recs[0].get('gaps') or [])}, "
              f"lengths {lengths}, clock {clock:.0f} s")
        sync = recs[0].get("sync") or []
        check("chat and video in step", len(sync) == 2 and sync[0][0] == 0 and 0 < recs[0]["started_at"] - sync[0][1] < 12,
              f"file begins {recs[0]['started_at'] - sync[0][1]:.1f} s before the start, {sync}" if sync else "not measured")
        for x in recs:
            api(f"/api/recordings/{x['id']}", "DELETE")
        api("/api/channels/fake", "DELETE")
    except Exception as e:
        check("interrupted stream", False, f"{type(e).__name__}: {e}")


# What the player marks as a chat peak: a burst of many people, not one person writing a lot.
PEAKS = """(()=>{const t=[];for(let i=0;i<1800;i+=2)t.push([i,'u'+i%40]);for(let k=60;k<1800;k+=90)for(let i=0;i<15;i++)t.push([k+i,'w'+i]);for(let i=0;i<30;i+=.2)t.push([900+i,'v'+i]);
for(let i=0;i<30;i+=.2)t.push([400+i,'spam']);return JSON.stringify(chatPeaks(t,1800,[]).peaks.map(p=>Math.round(p.from/60)))})()"""


# Clicks in the middle of the second of two categories: must go there, not to its start.
CATEGORY_CLICK = """(()=>{const v=document.querySelector('video');categoryMarks({categories:[{t:0,name:'A'},{t:20,name:'B'}]},0,v);
const s=document.querySelectorAll('#cats .bar i')[1].getBoundingClientRect(),o={clientX:s.left+s.width/2,clientY:s.top+3,button:0,bubbles:true,pointerType:'mouse'};
for(const e of ['pointerdown','pointerup'])document.querySelector('#cats .bar').dispatchEvent(new PointerEvent(e,o));
return Math.abs(v.currentTime-(20+v.duration)/2)<2})()"""


def add_spliced(image):
    docker("run", "--rm", "--network", "none", "-v", f"{NAME}:/recordings", image, "python", "-c", SPLICED.replace("FAKE_URL", FAKE_URL))


def check_spliced():
    state = ""
    for _ in range(20):
        state = api("/api/playable/spliced")["state"]
        if state in ("ready", "failed"):
            break
        time.sleep(2)
    out = docker("exec", NAME, "ffprobe", "-v", "error", "-show_entries", "format=format_name,duration", "-of", "json",
                 "/recordings/spliced.mp4", ok=False)
    f = json.loads(out or "{}").get("format", {})
    check("convert spliced stream", state == "ready" and "mp4" in f.get("format_name", "") and 19 < float(f["duration"]) < 21,
          f"{state}, {f}")
    api("/api/recordings/spliced", "DELETE")


def check_recordings():
    kick, twitch, common = asyncio.run(live_channels())
    urls = {"Kick": [f"https://kick.com/{c}" for c, _ in kick],
            "Twitch": [f"https://www.twitch.tv/{c}" for c, _ in twitch], "YouTube": [YOUTUBE]}
    for u in sum(urls.values(), []):
        try:
            api("/api/channels", "POST", {"url": u, "quality": "480p", "monitoring": True, "record_now": True,
                                          "extra_args": EXTRA_ARGS, "format": "ts" if u in urls["Kick"] else ""})
        except Exception as e:
            print("add", u, e)
    time.sleep(RECORD_SECONDS)
    ps = docker("exec", NAME, "sh", "-c", "cat /proc/[0-9]*/cmdline 2>/dev/null | tr '\\0' ' '; ls /tmp")
    check("extra arguments", "--limit-rate 50M --no-mtime" in ps and "netrc" not in ps and "smoke-ran" not in ps,
          "harmless ones used, dangerous ones removed" if "--limit-rate" in ps else "not used")
    # Pause monitoring first, otherwise the monitor starts a new recording right away.
    chans = api("/api/channels")
    for c in chans:
        api(f"/api/channels/{c['id']}", "PATCH", {"monitoring": False})
        api.status(f"/api/channels/{c['id']}/stop", method="POST")
    for _ in range(30):
        recs = api("/api/recordings")
        if all(r["status"] not in ("recording", "starting") for r in recs):
            break
        time.sleep(3)
    for _ in range(20):  # remux, then the pictures
        time.sleep(5)
        if all(api.status(f"/api/thumb/{r['id']}") == 200 and api(f"/api/playable/{r['id']}")["state"] == "ready"
               for r in api("/api/recordings")):
            break
    done = {}
    for site in urls:
        good, why = [], [] if urls[site] else ["no live channel found"]
        for r in (r for r in api("/api/recordings") if (r.get("platform") or "").lower() == site.lower()):
            out = docker("exec", NAME, "sh", "-c",
                         'f=$(find /recordings -name "*$0*" -type f | head -1); '
                         'ffprobe -v error -show_entries stream=codec_type:format=duration,format_name -of json "$f"', r["id"], ok=False)
            try:
                probe = json.loads(out)
                kinds = sorted(s["codec_type"] for s in probe["streams"] if s["codec_type"] in ("audio", "video"))
                secs = float(probe["format"]["duration"])
            except (ValueError, KeyError):
                kinds, secs, probe = [], 0, {"format": {}}
            code = api.status(f"/api/files/{r['id']}", headers={"Range": "bytes=0-99"})
            mp4 = "mp4" in probe["format"].get("format_name", "")
            why.append(f"{r['status']} {kinds} {secs:.0f}s, playback HTTP {code}{'' if mp4 else ', NOT MP4'}")
            if r["status"] == "completed" and kinds == ["audio", "video"] and secs > 30 and code == 206 and mp4:
                good.append(r)
        check(f"record {site}", good, "; ".join(why) or "no recording was made")
        if good:
            done[site] = good[0]["id"]
    for site in ("Kick", "Twitch"):
        marks = [[c["name"] for c in r.get("categories") or []] for r in api("/api/recordings") if r.get("platform") == site]
        check(f"categories {site}", any(marks), f"per recording: {marks}")
    for site, names in (("Kick", kick), ("Twitch", [(f"twitch.{t}", own) for t, own in twitch])):
        counts, emotes = [], []
        for n, own in names:
            try:
                m = api(f"/chatrec/messages/{n}?limit=2000")["messages"]
                counts.append(len(m))
                emotes.append((api(f"/chatrec/emotes/{n}")["count"], own))
            except Exception as e:
                print("chat", site, e)
        # A handful of lines is not enough: subscription notices alone can produce those.
        check(f"chat {site}", max(counts, default=0) >= 15, f"messages per channel: {counts}")
        check(f"7TV {site}", emotes and all(n > common if own else n for n, own in emotes),
              f"(emotes, channel has its own) per channel: {emotes}, global set: {common}")
    return done


def setup_notifications():
    """Send the messages of this run to a random topic, and cause a problem to report."""
    try:
        api("/api/notifications", "PUT", {"topic": TOPIC, "server": NTFY, "token": ""})
        api("/api/notifications/test", "POST", {"topic": TOPIC, "server": NTFY})
        cid = api("/api/channels")[0]["id"]   # does not exist on Kick
        api(f"/api/channels/{cid}/record", "POST")
        for _ in range(20):
            time.sleep(3)
            if all(x["status"] == "error" for x in api("/api/recordings")):
                break
        time.sleep(5)
        for x in api("/api/recordings"):
            api(f"/api/recordings/{x['id']}", "DELETE")
    except Exception as e:
        print("notifications:", e)


def check_notifications():
    try:
        with urllib.request.urlopen(f"{NTFY}/{TOPIC}/json?poll=1", timeout=30) as r:
            titles = [json.loads(x).get("title", "") for x in r.read().splitlines()]
    except Exception as e:
        return check("notifications", False, e)
    kinds = ("Test notification", "Recording failed", "Recording started", "Recording finished")
    counts = {k: sum(t.startswith(k) for t in titles) for k in kinds}
    check("notifications", all(counts.values()), counts)


class Browser:
    """Just enough of the Chrome DevTools Protocol to click through the UI."""

    def __enter__(self):
        from websockets.sync.client import connect

        exe = os.environ.get("CHROME") or next(filter(None, map(shutil.which, (
            "google-chrome", "chromium", "chromium-browser", "chrome"))), None)
        if not exe:
            raise RuntimeError("no Chrome or Chromium found, set CHROME=/path/to/chrome")
        self.dir = tempfile.mkdtemp(prefix="krl-smoke-")
        self.proc = subprocess.Popen([exe, "--headless=new", *(["--no-sandbox"] if os.geteuid() == 0 else []), "--disable-gpu", "--mute-audio",
                                      "--autoplay-policy=no-user-gesture-required", "--remote-debugging-port=0",
                                      f"--user-data-dir={self.dir}", "about:blank"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = Path(self.dir, "DevToolsActivePort")
        for _ in range(60):
            if port_file.exists() and port_file.read_text().strip():
                break
            time.sleep(0.5)
        port = port_file.read_text().split()[0]
        pages = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
        self.conn = connect(next(p for p in pages if p["type"] == "page")["webSocketDebuggerUrl"], max_size=None)
        self.ws = self.conn.__enter__()
        self.n, self.errors = 0, []
        self.cdp("Runtime.enable")
        self.cdp("Page.enable")
        return self

    def __exit__(self, *_):
        self.proc.kill()
        self.proc.wait()
        shutil.rmtree(self.dir, ignore_errors=True)

    def cdp(self, method, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            m = json.loads(self.ws.recv(timeout=60))
            if m.get("method") == "Runtime.exceptionThrown":
                d = m["params"]["exceptionDetails"]
                self.errors.append((d.get("exception", {}).get("description") or d.get("text", ""))[:200])
            if m.get("id") == self.n:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error']}")
                return m["result"]

    def js(self, expr):
        r = self.cdp("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            raise RuntimeError(f"{expr[:80]}: {r['exceptionDetails'].get('exception', {}).get('description', '')[:200]}")
        return r["result"].get("value")

    def wait(self, expr, seconds=15):
        """Wait until the expression is true; a page that is still loading counts as not yet."""
        end = time.time() + seconds
        while time.time() < end:
            try:
                if self.js(expr):
                    return True
            except RuntimeError:
                pass
            time.sleep(0.3)
        return False

    def open(self, path):
        self.cdp("Page.navigate", url=BASE + path)
        time.sleep(1)
        self.wait("document.readyState==='complete'")

    def enter(self):
        for t in ("rawKeyDown", "char", "keyUp"):
            self.cdp("Input.dispatchKeyEvent", type=t, key="Enter", code="Enter", windowsVirtualKeyCode=13,
                     **({"text": "\r"} if t == "char" else {}))


def check_chat_search(b, site):
    """Click the name of the last message, search in the user's messages, then in the whole chat."""
    n = "document.querySelectorAll('#found .msg').length"
    name = b.js("[...document.querySelectorAll('#chatlog .u')].at(-1)?.textContent")
    b.js("[...document.querySelectorAll('#chatlog .u')].at(-1)?.click()")
    own = b.js(f"document.getElementById('chatlog').hidden&&{n}>0&&"
               f"[...document.querySelectorAll('#found .u')].every(u=>u.textContent==={json.dumps(name)})")
    of_user = b.js(n)

    def search(text):
        b.js(f"document.getElementById('findText').value={json.dumps(text)};"
             "document.getElementById('findText').dispatchEvent(new Event('input'))")

    search("no such text 7f3a9")
    none = b.wait(f"{n}===0&&document.querySelector('#found .hint')!=null")
    b.js("document.getElementById('findBtn').click()")
    back = b.js("!document.getElementById('chatlog').hidden&&document.getElementById('found').hidden")
    b.js("document.getElementById('findBtn').click()")
    search((name or "").upper())
    everywhere = b.wait(f"{n}>={of_user}&&document.querySelectorAll('#found mark').length>0")
    b.js("document.querySelector('video').currentTime=0;document.querySelector('#found .msg:last-of-type')?.click()")
    jumped = b.wait("document.querySelector('video').currentTime>0")
    check(f"ui chat search {site}", own and none and back and everywhere and jumped,
          f"{of_user} messages of the user: {own}, no result: {none}, back: {back}, found in all: {everywhere}, jump: {jumped}")


def check_ui(done):
    with Browser() as b:
        b.open("/")
        b.js("openAcc()")
        b.wait("document.getElementById('alUser')?.offsetParent!=null")
        b.js(f"document.getElementById('alUser').value={USER!r};document.getElementById('alPass').value={PASSWORD!r};"
             "document.getElementById('alPass').focus()")
        b.enter()
        logged_in = b.wait("!document.getElementById('accOv').classList.contains('open')")
        check("ui login with Enter", logged_in and b.wait("document.querySelectorAll('.ldot').length>0"),
              "channel cards with live dot: " + str(b.js("document.querySelectorAll('.ldot').length")))
        b.js("openAdd()")
        platforms = b.js("[...document.querySelectorAll('#addPlat option')].map(o=>o.value).join()")
        check("ui add channel", platforms == "Kick,Twitch,YouTube", platforms)
        b.js("closeAdd();switchView('settings')")
        check("ui disk limit", b.wait("document.getElementById('in-disklimit').value==='99'"),
              b.js("document.getElementById('in-disklimit').value"))
        b.js("openCh(Object.values(channels).find(c=>c.format==='ts')?.id)")
        formats = b.js("[...['in-format','addF','chF'].map(i=>[...document.getElementById(i).options].map(o=>o.value).join('/')),"
                       "document.getElementById('in-format').value,document.getElementById('chF').value].join()")
        b.js("closeCh()")
        check("ui formats", formats == "mp4/mkv,/mp4/mkv,/mp4/mkv,mp4,mp4", formats)
        b.js("setPane('notify',document.querySelector('[data-pane=notify]'))")
        shown = b.wait(f"document.getElementById('nt-topic')?.value==={TOPIC!r}")
        b.js("document.getElementById('nt-ev-live')?.click();saveSettings()")
        saved = b.wait("fetch('/api/notifications').then(r=>r.json()).then(n=>n.events.live)")
        check("ui notifications", shown and saved, f"topic shown: {shown}, switch saved: {saved}")
        b.cdp("Emulation.setDeviceMetricsOverride", width=412, height=891, deviceScaleFactor=2, mobile=True)
        wide = []
        for view in ("channels", "recordings", "settings"):
            b.js(f"switchView('{view}')")
            time.sleep(1)
            if b.js("document.documentElement.scrollWidth") > 412:
                wide.append(view)
        check("ui phone width", not wide, wide or "no sideways scrolling")
        b.cdp("Emulation.clearDeviceMetricsOverride")
        b.open("/#recordings")
        b.js("document.querySelectorAll('img.vid').forEach(i=>i.loading='eager')")
        n = "document.querySelectorAll('.rec-card').length"
        loaded = "[...document.querySelectorAll('img.vid')].filter(i=>i.naturalWidth>0).length"
        check("ui recording pictures", b.wait(f"{n}>0&&{loaded}==={n}"), f"{b.js(loaded)} of {b.js(n)} recordings")
        b.cdp("Emulation.setDeviceMetricsOverride", width=412, height=891, deviceScaleFactor=2, mobile=True)
        time.sleep(1)
        tallest = b.js("Math.max(...[...document.querySelectorAll('.rec-card')].map(c=>c.offsetHeight))")
        check("ui phone recording cards", tallest < 300, f"tallest {tallest} px")
        b.cdp("Emulation.clearDeviceMetricsOverride")
        for site, label in (("Kick", "Play + chat"), ("Twitch", "Play + chat"), ("YouTube", "Play")):
            if site not in done:
                continue  # already reported as a failed recording
            b.open("/#recordings")
            sel = f"document.querySelector('a.play[href$=\"{done[site]}\"]')"
            b.wait(f"{sel}?.offsetParent!=null")
            text = b.js(f"{sel}?.innerText.trim()")
            b.js(f"{sel}.click()")
            b.wait("location.pathname.startsWith('/chatrec/watch/')&&document.querySelector('video')?.duration>30")
            b.js("(()=>{const v=document.querySelector('video');v.muted=true;v.currentTime=v.duration-5;"
                 "v.dispatchEvent(new Event('timeupdate'))})()")
            played = b.wait("document.querySelector('video').readyState>=2||document.querySelector('video').error")
            err = b.js("document.querySelector('video').error?.message||''")
            # Chromium builds without H.264 cannot decode the video; ffprobe has checked the file.
            chat = site == "YouTube" or b.wait("document.querySelectorAll('.msg').length>0")
            cats = b.js("document.querySelectorAll('#cats .chips button').length")
            check(f"ui player {site}", text == label and chat and (site != "Kick" or cats),
                  f"button {text!r}, {b.js('document.querySelectorAll(`.msg`).length')} messages, {cats} category marks, "
                  f"video {'loaded' if played and not err else err or 'not loaded'}")
            if site != "YouTube":
                check_chat_search(b, site)
            if site == "Kick":
                peaks, graph = b.js(PEAKS), b.js("document.querySelector('#act .plot svg')!=null")
                b.js("(()=>{const s=document.getElementById('peakMode');s.value='many';s.dispatchEvent(new Event('change',{bubbles:true}))})()")
                time.sleep(2)
                small = b.js("innerWidth+'x'+innerHeight")   # the bar is hidden in a low window
                b.cdp("Emulation.setDeviceMetricsOverride", width=1280, height=800, deviceScaleFactor=1, mobile=False)
                check("ui category bar", b.js(CATEGORY_CLICK), f"at {b.js('document.querySelector(`video`).currentTime')} s, window was {small}")
                # Chrome keeps the arrow keys after a click on the video's timeline
                x, y = json.loads(b.js("(()=>{const r=document.querySelector('video').getBoundingClientRect();return JSON.stringify([r.left+r.width/2,r.bottom-18])})()"))
                for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
                    b.cdp("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="none" if kind == "mouseMoved" else "left", clickCount=1)
                time.sleep(1)
                b.js("document.querySelector('video').currentTime=50")
                time.sleep(1)
                steps = []
                for key, code in (("ArrowRight", 39), ("ArrowLeft", 37)):
                    for kind in ("rawKeyDown", "keyUp"):
                        b.cdp("Input.dispatchKeyEvent", type=kind, key=key, code=key, windowsVirtualKeyCode=code)
                    time.sleep(1)
                    steps.append(round(b.js("document.querySelector('video').currentTime")))
                check("ui arrow keys", steps == [60, 50], f"from 50 s to {steps}")
                b.cdp("Emulation.clearDeviceMetricsOverride")
                places = b.js("(()=>{const a=aligner({platform:'Kick',sync:[[0,100],[50,160]]},105),o=aligner({platform:'Kick'},105.5);"
                              "return [a(100),a(155),a(160),a(170),o(100)].join()})()")
                check("ui chat placement", places == "105,155,155,165,105.5", places)
                saved = api("/api/settings")["chat_peaks"]
                check("ui chat activity", peaks == "[15]" and graph and saved == "many",
                      f"peaks at minute {peaks}, graph shown: {graph}, choice saved: {saved}")
        b.open("/chatrec")
        check("ui chat overview", b.wait("/Twitch/.test(document.body.innerText)&&/Kick/.test(document.body.innerText)"))
        check("ui no script errors", not b.errors, "; ".join(b.errors))


def run(image, old):
    cleanup()
    guard()
    start(old or image)
    api("/api/account", "POST", {"username": USER, "password": PASSWORD, "confirm_password": PASSWORD})
    api("/api/settings", "PATCH", {"max_disk_percent": 99, "default_format": "ts"})   # TS must become MP4
    api("/api/channels", "POST", {"url": "https://kick.com/smoke-test-paused", "monitoring": False, "record_now": False})
    time.sleep(6)
    docker("stop", "-t", "20", NAME)
    add_spliced(image)
    api.cookie = ""
    check("start", start(image), "healthy")
    codes = [api.status(p) for p in ("/api/channels", "/api/recordings", "/api/settings", "/chatrec/status")]
    check("login required", set(codes) == {401}, codes)
    docker("exec", NAME, "sh", "-c", "mkdir -p ~/.cache && echo x > ~/.cache/smoke.json")
    codes = [api.status(p) for p in ("/", "/index.html", "/.cache/smoke.json", "/main.py", "/chatrec/app.py")]
    check("only the web page is public", codes == [200, 200, 404, 404, 404], codes)
    api("/api/account/login", "POST", {"username": USER, "password": PASSWORD})
    kept = [c["url"] for c in api("/api/channels") if c["id"] != "fake"]
    limit = api("/api/settings").get("max_disk_percent")
    check("data kept", kept == ["https://kick.com/smoke-test-paused"] and limit == 99, f"{kept}, disk limit {limit}")
    check_spliced()
    check_interrupted()
    setup_notifications()
    done = check_recordings()
    check_notifications()
    try:
        check_ui(done)
    except Exception as e:
        check("ui", False, f"{type(e).__name__}: {e}")
    log = docker("logs", NAME)
    bad = [x for x in log.splitlines() if x.startswith("Traceback") or "Exception in ASGI" in x or "on_message failed" in x]
    check("log", not bad, f"{len(bad)} tracebacks" + (": " + log[log.index(bad[0]):][:500] if bad else ""))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--old", help="image that creates the data volume")
    ap.add_argument("--json", help="write the results to this file")
    a = ap.parse_args()
    try:
        run(a.image, a.old)
    except Exception as e:
        check("test run", False, f"{type(e).__name__}: {e}")
    finally:
        cleanup()
    if a.json:
        Path(a.json).write_text(json.dumps(results, indent=1, ensure_ascii=False))
    failed = [k for k, v in results.items() if not v["ok"]]
    print(f"{len(results) - len(failed)} passed, {len(failed)} failed")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
