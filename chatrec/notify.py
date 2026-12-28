"""Notifications through ntfy (https://ntfy.sh or a server of your own).

Watches the recorder's state instead of hooking into upstream: a finished pass over
`main.recordings` and `main.channels` tells what has started, finished or failed since
the last one. A recording carries the key "notify" ("open", then "started") until its end
has been reported, so an end that happens during a restart is reported after it.

The settings are kept in <recordings>/notifications.json, readable by the service user
only. The access token is never sent back to the browser or included in an export.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from curl_cffi.requests import AsyncSession
from fastapi import HTTPException
from pydantic import BaseModel

log = logging.getLogger("chatrec")

TICK = 2                    # s between passes
STALLED = 180               # s without new data
CHAT_DOWN = 300             # s without a chat connection
REPEAT = 6 * 3600           # s before the same problem of a channel is reported again
NEW_STREAM = 600            # s offline that make the next live moment a new stream
DISK_WARN, DISK_WARN_GAP = 95, 5   # warn at this % used, or this far below the disk limit
RETRY = (5, 30, 120, 600)   # s between attempts to deliver
MAX_WAITING = 200

EVENTS = {"start": True, "finish": True, "problem": True, "disk": True, "live": False, "category": False}
LOOK = {  # event -> (ntfy priority, tag shown as an emoji)
    "start": (3, "red_circle"), "finish": (3, "white_check_mark"), "problem": (4, "warning"),
    "disk": (4, "floppy_disk"), "live": (3, "satellite"), "category": (2, "label"), "ok": (3, "white_check_mark"),
}
OFFLINE = re.compile(r"offline|not (currently )?live|isn't live|not streaming", re.I)
WORKING = re.compile(r"^\[(Merger|Fixup\w*|VideoConvertor|VideoRemuxer)\]")   # yt-dlp finishing a file


def size(n) -> str:
    n = n or 0
    return f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB"


def span(seconds) -> str:
    m = int(max(0, seconds) // 60)
    return f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min" if m else f"{int(max(0, seconds))} s"


def clean(text: str) -> str:
    """An error text without passwords, URL parameters and yt-dlp's advice for bug reports."""
    text = re.sub(r"\w+://[^\s/@]+@", "", text)
    text = re.sub(r"(https?://[^\s?#]+)[?#]\S*", r"\1", text)
    text = re.sub(r"Failed to perform, curl: \(\d+\) ", "", text)
    text = re.split(r"; please report this issue|\. Use --|\(caused by ", text)[0]
    return re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*)?", "", text).strip()[:400]


class NtfyError(Exception):
    def __init__(self, text: str, final: bool):
        super().__init__(text)
        self.final = final   # trying again would not help


class NtfySettings(BaseModel):
    server: str = ""
    topic: str = ""
    token: str | None = None   # None = keep the saved one
    app_url: str = ""
    events: dict[str, bool] = {}


def _http_url(value: str, what: str) -> str:
    value = value.strip().rstrip("/")
    try:
        u = urlsplit(value)
        host, _ = u.hostname, u.port
    except ValueError:
        host = None
    if not host or u.scheme not in ("http", "https") or u.username or re.search(r"\s", value) or u.query or u.fragment:
        raise HTTPException(400, f"{what} must look like https://example.com")
    return value


def _check_host(server: str) -> None:
    """Like upstream's webhook: never this container itself or a cloud metadata service."""
    host = urlsplit(server).hostname or ""
    try:
        ip = ipaddress.ip_address(host)
        bad = ip.is_loopback or ip.is_link_local or ip.is_unspecified
    except ValueError:
        bad = host == "localhost" or host.endswith(".localhost")
    if bad:
        raise HTTPException(400, "localhost is the container itself; enter the address of the ntfy server in your network")


class Notifier:
    def __init__(self, main, guard=None, finalizer=None, managers=None, post=None):
        self.main, self.guard, self.finalizer = main, guard, finalizer
        self.managers = managers or {}
        self._post = post or self._post_ntfy
        self.path = Path(main.RECORDINGS_DIR) / "notifications.json"
        self.conf = {"server": "https://ntfy.sh", "topic": "", "token": "", "app_url": "", "events": dict(EVENTS)}
        self.last_error = ""
        self._out: deque = deque(maxlen=MAX_WAITING)
        self._wake = asyncio.Event()
        self._begun = time.time()
        self._first = True
        self._seen: set[str] = set()
        self._data: dict[str, tuple] = {}       # recording -> (bytes, time of the last change)
        self._marks: dict[str, int] = {}        # recording -> categories already reported
        self._told: dict[tuple, float] = {}     # (channel or recording, problem) -> time
        self._ended: dict[str, float] = {}      # channel -> end of its last good recording
        self._live: dict[str, float] = {}       # channel -> last time it was live
        self._down: dict[str, float] = {}       # platform -> chat connection lost at
        self._paused = self._disk_low = False
        self.load()

    # -- settings ------------------------------------------------------------
    def load(self) -> None:
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            for k in ("server", "topic", "token", "app_url"):
                if isinstance(saved.get(k), str):
                    self.conf[k] = saved[k]
            self.conf["events"].update({k: bool(v) for k, v in (saved.get("events") or {}).items() if k in EVENTS})
        except FileNotFoundError:
            pass
        except Exception as exc:
            log.warning("notifications: cannot read %s: %s", self.path.name, exc)

    def public(self) -> dict:
        return {**{k: v for k, v in self.conf.items() if k != "token"},
                "has_token": bool(self.conf["token"]), "last_error": self.last_error}

    def _merged(self, req: NtfySettings) -> dict:
        """The checked settings of a request; a pasted topic address is split up."""
        server, topic = req.server.strip() or "https://ntfy.sh", req.topic.strip()
        if "://" in topic:
            server, _, topic = topic.rstrip("/").rpartition("/")
        server = _http_url(server, "The ntfy server")
        _check_host(server)
        if urlsplit(server).path:
            raise HTTPException(400, "The ntfy server is an address without a path; the topic has its own field")
        if topic and not re.fullmatch(r"[-_A-Za-z0-9]{1,64}", topic):
            raise HTTPException(400, "The ntfy topic may contain only letters, digits, - and _ (up to 64)")
        token = self.conf["token"] if req.token is None else req.token.strip()
        if token and req.token is None and server != self.conf["server"]:
            raise HTTPException(400, "The ntfy server has changed: enter its access token, or empty the field")
        if not re.fullmatch(r"[\x21-\x7e]{0,200}", token):
            raise HTTPException(400, "The ntfy access token contains invalid characters")
        return {"server": server, "topic": topic, "token": token,
                "app_url": _http_url(req.app_url, "The link to this app") if req.app_url.strip() else "",
                "events": {**self.conf["events"], **{k: v for k, v in req.events.items() if k in EVENTS}}}

    async def get(self) -> dict:
        return self.public()

    async def save(self, req: NtfySettings) -> dict:
        conf = self._merged(req)
        tmp = self.path.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            json.dump(conf, f, indent=1)
        tmp.replace(self.path)
        if any(conf[k] != self.conf[k] for k in ("server", "topic", "token")):
            self.last_error = ""
            self._out.clear()
        self.conf = conf
        return self.public()

    async def test(self, req: NtfySettings) -> dict:
        """Send a message with the settings of the form, saved or not."""
        conf = self._merged(req)
        if not conf["topic"]:
            raise HTTPException(400, "Enter an ntfy topic first")
        try:
            await self._post(conf, self._message(conf, "ok", "Test notification",
                                                 "Notifications from your stream recorder arrive here.", conf["app_url"]))
        except NtfyError as exc:
            raise HTTPException(502, str(exc))
        return {"ok": True}

    # -- sending -------------------------------------------------------------
    @staticmethod
    def _message(conf: dict, look: str, title: str, text: str, link: str = "") -> dict:
        priority, tag = LOOK[look]
        msg = {"topic": conf["topic"], "title": title[:200], "message": text[:1000] or title[:200],
               "priority": priority, "tags": [tag]}
        if re.match(r"https?://", link or ""):
            msg["click"] = link
        return msg

    def send(self, event: str, title: str, text: str, link: str = "", look: str = "") -> None:
        if self.conf["topic"] and self.conf["events"].get(event):
            self._out.append((time.time(), self._message(self.conf, look or event, title, text, link)))
            self._wake.set()

    async def _post_ntfy(self, conf: dict, msg: dict) -> None:
        headers = {"Authorization": f"Bearer {conf['token']}"} if conf["token"] else {}
        try:
            async with AsyncSession() as s:
                r = await s.post(conf["server"] + "/", json=msg, headers=headers, timeout=15, allow_redirects=False)
        except Exception as exc:
            raise NtfyError(f"Cannot reach {conf['server']}: {clean(re.split(r'[.] See https', str(exc))[0])}", False)
        if r.status_code == 200:
            return
        if 300 <= r.status_code < 400:
            raise NtfyError(f"{conf['server']} redirects to another address; enter that one (often https instead of http)", True)
        try:
            why = str(r.json()["error"])[:200]
        except Exception:
            why = "is this an ntfy server?"
        if r.status_code in (401, 403):
            why = "the topic is protected; enter an access token" if not conf["token"] else "the access token was refused or may not write to this topic"
        raise NtfyError(f"ntfy answered {r.status_code}: {why}", r.status_code < 500 and r.status_code not in (408, 429))

    async def deliver(self) -> None:
        """Send what waits, oldest first, and keep trying while the server cannot be reached."""
        attempt = 0
        while True:
            while not self._out:
                self._wake.clear()
                await self._wake.wait()
            item = self._out[0]
            try:
                await self._post(self.conf, item[1])
                self.last_error, attempt, done = "", 0, True
            except NtfyError as exc:
                if str(exc) != self.last_error:
                    log.warning("notifications: %s", exc)
                self.last_error = str(exc)
                done = exc.final or time.time() - item[0] > 24 * 3600
            except Exception as exc:
                log.warning("notifications: message dropped: %s", exc)
                done = True
            if done:
                if self._out and self._out[0] is item:
                    self._out.popleft()
            else:
                await asyncio.sleep(RETRY[min(attempt, len(RETRY) - 1)])
                attempt += 1

    # -- watching ------------------------------------------------------------
    async def loop(self) -> None:
        sender = asyncio.create_task(self.deliver())
        try:
            while True:
                try:
                    self.tick()
                except Exception as exc:
                    log.warning("notifications: pass failed: %s", exc)
                await asyncio.sleep(TICK)
        finally:
            sender.cancel()

    def _name(self, rec: dict) -> str:
        ch = self.main.channels.get(rec.get("channel_id")) or {}
        return ch.get("display_name") or ch.get("username") or re.sub(r"^https?://(www\.)?", "", rec.get("url") or "") or "channel"

    def _watch_link(self, rid: str) -> str:
        return f"{self.conf['app_url']}/chatrec/watch/{rid}" if self.conf["app_url"] else ""

    def problem(self, key: tuple, title: str, text: str, link: str = "") -> None:
        now = time.time()
        if now - self._told.get(key, 0) >= REPEAT:
            self._told[key] = now
            self.send("problem", title, text, link)

    def tick(self) -> None:
        now = time.time()
        for rid, rec in list(self.main.recordings.items()):
            active = rec.get("status") in ("starting", "recording")
            if rid not in self._seen:
                self._seen.add(rid)
                if "notify" not in rec and (active or not self._first) and not rec.get("split_from"):
                    rec["notify"] = "open"
            if "notify" in rec:
                self._recording(rid, rec, active, now)
        gone = self._seen - self.main.recordings.keys()
        self._seen -= gone
        for rid in gone:
            self._data.pop(rid, None)
            self._marks.pop(rid, None)
        self._channels(now)
        self._disk()
        self._chat(now)
        self._conversion()
        self._first = False

    def _recording(self, rid: str, rec: dict, active: bool, now: float) -> None:
        cid, name = rec.get("channel_id"), self._name(rec)
        begun = rec.get("started_at") or now
        if active:
            got = rec.get("bytes") or 0
            if got and rec["notify"] != "started":   # not before there is really something to keep
                rec["notify"] = "started"
                self.main._save_state()
                self._told = {k: t for k, t in self._told.items() if k[0] != cid}
                self.send("start", f"Recording started: {name}", self._where(rec), rec.get("url"))
            if self._data.get(rid, (None, 0))[0] != got or rec.get("waiting_since"):
                self._data[rid] = (got, now)
            elif now - self._data[rid][1] >= STALLED and rec.get("status") == "recording" and not rec.get("stopping") \
                    and not any(WORKING.match(x) for x in (rec.get("log") or [])[-30:]):
                self.problem((rid, "stalled"), f"No data: {name}",
                             f"The recording has received nothing for {span(now - self._data[rid][1])}. "
                             "The stream may have ended or the connection may be down.", rec.get("url"))
            self._categories(rid, rec, name)
            return
        ch = self.main.channels.get(cid) or {}
        if ch.get("recording_id") == rid:
            return   # the file is still being finished
        started = rec.pop("notify") == "started"
        self._data.pop(rid, None)
        self._marks.pop(rid, None)
        self.main._save_state()
        if rec.get("status") == "error":
            why = next((clean(x) for x in reversed(rec.get("log") or []) if x.startswith("ERROR")), "") \
                or clean(str(rec.get("error") or "")) or "unknown error"
            if OFFLINE.search(why) and (rec.get("auto") or now - self._ended.get(cid, 0) < NEW_STREAM):
                return   # the stream ended just as a new recording began
            again = self.main.settings.get("auto_retry", True) and ch.get("monitoring", True)
            self.problem((cid, "failed"), f"Recording failed: {name}",
                         why + ("\nTrying again automatically." if again else ""), rec.get("url"))
        elif started or rec.get("bytes"):
            self._ended[cid] = now
            text = f"{span((rec.get('ended_at') or now) - begun)}, {size(rec.get('bytes'))}"
            if drops := len(rec.get("parts") or "1") - 1:
                text += f"\nThe stream was interrupted {drops}×, the parts are being joined."
            if self._first:
                text += "\nIt ended because the recorder was restarted."
            self.send("finish", f"Recording finished: {name}", text, self._watch_link(rid))

    @staticmethod
    def _where(rec: dict) -> str:
        cats = rec.get("categories") or []
        return " · ".join(x for x in (rec.get("platform"), cats[-1].get("name") if cats else "", rec.get("quality")) if x)

    def _categories(self, rid: str, rec: dict, name: str) -> None:
        cats = rec.get("categories") or []
        before = self._marks.get(rid, len(cats) if self._first else 1)
        if len(cats) > before:
            self.send("category", f"New category: {name}", str(cats[-1].get("name") or "none"), rec.get("url"))
        self._marks[rid] = max(before, len(cats))

    def _channels(self, now: float) -> None:
        for cid, ch in list(self.main.channels.items()):
            if cid not in self._live:
                self._live[cid] = max(ch.get("last_live") or 0, ch.get("created_at") or 0) if self._first \
                    else ch.get("created_at") or now
            if ch.get("is_live"):
                if now - self._live[cid] > NEW_STREAM:
                    self.send("live", f"Live: {self._name({'channel_id': cid, 'url': ch.get('url')})}",
                              ch.get("platform") or "", ch.get("url"))
                self._live[cid] = now

    def _disk(self) -> None:
        if not self.guard or not (usage := self.guard._read()):
            return
        percent, _, free = usage
        limit, paused = self.guard.limit, self.guard.paused
        left = f"The disk is {percent:.0f}% full, {size(free)} free."
        warn_at = limit - DISK_WARN_GAP if limit > DISK_WARN_GAP else limit or DISK_WARN
        if paused != self._paused:
            self._paused = paused
            if paused:
                self._disk_low = True
                self.send("disk", "Recording stopped: disk is full",
                          f"{left} It has reached your limit of {limit}%. Recording resumes below {self.guard.resume_below}%.",
                          self.conf["app_url"])
            else:
                self.send("disk", "Recording is allowed again", left, self.conf["app_url"], look="ok")
        elif not paused and percent >= warn_at and not self._disk_low:
            self._disk_low = True
            self.send("disk", "Disk is almost full",
                      left + (f" Recording stops at {limit}%." if limit else " No disk limit is set."), self.conf["app_url"])
        elif percent < warn_at - 2:
            self._disk_low = False

    def _chat(self, now: float) -> None:
        for platform, m in self.managers.items():
            if m.connected or not m.channels:
                self._down.pop(platform, None)
                if (platform, "chat") in self._told and m.connected:
                    del self._told[(platform, "chat")]
                    self.send("problem", f"{platform.capitalize()} chat is recorded again", "The connection is back.",
                              self.conf["app_url"], look="ok")
            elif now - self._down.setdefault(platform, now) >= CHAT_DOWN:
                self.problem((platform, "chat"), f"{platform.capitalize()} chat is not being recorded",
                             f"No connection to the chat for {span(now - self._down[platform])}. Video is not affected."
                             + (f"\n{clean(m.last_error)}" if m.last_error else ""), self.conf["app_url"])

    def _conversion(self) -> None:
        if not self.finalizer:
            return
        waiting = dict(self.finalizer._waiting)
        for rid in {k[0] for k in self.finalizer._failed} | waiting.keys():
            rec = self.main.recordings.get(rid)
            if not rec or (rec.get("ended_at") or 0) < self._begun or (rid, "convert") in self._told:
                continue   # old recordings would be reported again after every restart
            why = f"Preparing it needs {size(waiting[rid])} of free space." if rid in waiting \
                else "The file could not be converted. It is kept as recorded and can still be downloaded."
            self.problem((rid, "convert"), f"Not playable in the browser: {self._name(rec)}", why, self._watch_link(rid))
