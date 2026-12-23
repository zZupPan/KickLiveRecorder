"""Twitch chat client (IRC over WebSocket, anonymous).

Protocol (verified 2026-12-23):
1. Connect wss://irc-ws.chat.twitch.tv, request message tags, log in as
   "justinfan<number>" (read-only guest, no account or token), JOIN #<login>.
   One connection serves all channels; joins are limited to 20 per 10 s.
2. Chat lines are PRIVMSG; USERNOTICE carries e.g. resubscription messages.
   The tags hold the id, time, name, color, badges and emote positions.
3. Badge images and the numeric user id (needed for 7TV) come from the GraphQL
   API of the Twitch website, with the website's public client id.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import random
import re
from dataclasses import dataclass, field

import websockets
from curl_cffi.requests import AsyncSession

from .connection import ChatConnection

log = logging.getLogger("twitchchat")

WS_URL = "wss://irc-ws.chat.twitch.tv:443"
GQL_URL = "https://gql.twitch.tv/gql"
CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"
GQL_QUERY = """query($login: String!) {
  user(login: $login) { id broadcastBadges { setID version title imageURL(size: DOUBLE) } }
  badges { setID version title imageURL(size: DOUBLE) }
}"""
# Storage key prefix. Kick names cannot contain a dot, so a Twitch channel never
# shares a chat log with the Kick channel of the same name.
PREFIX = "twitch."
JOIN_INTERVAL = 0.55  # s
_UNESCAPE = {"s": " ", ":": ";", "r": "\r", "n": "\n", "\\": "\\"}


@dataclass
class TwitchChannel:
    slug: str      # storage key, "twitch.<login>"
    login: str
    user_id: int
    badges: dict = field(default_factory=dict)  # "set/version" -> {name, image}


def login_of(url: str) -> str:
    """Channel login from a twitch.tv URL, or an empty string."""
    m = re.search(r"twitch\.tv/(?!videos/)([A-Za-z0-9_]{1,25})(?:[/?#]|$)", url or "")
    return m.group(1).lower() if m else ""


async def resolve_channel(slug: str) -> TwitchChannel:
    login = slug.removeprefix(PREFIX).lower()
    if not re.fullmatch(r"[a-z0-9_]{1,25}", login):
        raise ValueError(f"invalid Twitch channel: {login!r}")
    async with AsyncSession(impersonate="chrome") as s:
        r = await s.post(GQL_URL, headers={"Client-ID": CLIENT_ID}, timeout=20,
                         json={"query": GQL_QUERY, "variables": {"login": login}})
    r.raise_for_status()
    data = r.json().get("data")
    if not data:
        raise RuntimeError("Twitch API returned no data")
    user = data.get("user")
    if not user:
        raise ValueError(f"no Twitch channel '{login}'")
    badges = {}
    for b in (data.get("badges") or []) + (user.get("broadcastBadges") or []):  # channel wins
        if b:
            badges[f"{b['setID']}/{b['version']}"] = {"name": b.get("title") or b["setID"],
                                                      "image": b.get("imageURL") or ""}
    return TwitchChannel(PREFIX + login, login, int(user["id"]), badges)


def parse_line(line: str) -> tuple[dict, str, str, list[str]]:
    """IRC line -> (tags, sender login, command, parameters)."""
    tags, sender = {}, ""
    if line.startswith("@"):
        raw, _, line = line[1:].partition(" ")
        for item in raw.split(";"):
            key, _, value = item.partition("=")
            tags[key] = re.sub(r"\\(.?)", lambda m: _UNESCAPE.get(m[1], m[1]), value)
    if line.startswith(":"):
        prefix, _, line = line[1:].partition(" ")
        sender = prefix.partition("!")[0]
    head, sep, trailing = line.partition(" :")
    params = head.split()
    command = params.pop(0) if params else ""
    return tags, sender, command, params + ([trailing] if sep else [])


def parse_emotes(tag: str) -> list:
    """"25:0-4,6-10/1902:12-16" -> [[id, first, last], ...] ordered by position."""
    out = []
    for item in filter(None, tag.split("/")):
        emote_id, _, ranges = item.rpartition(":")
        for rng in ranges.split(","):
            first, _, last = rng.partition("-")
            if emote_id and first.isdigit() and last.isdigit():
                out.append([emote_id, int(first), int(last)])
    return sorted(out, key=lambda e: e[1])


def to_message(ch: TwitchChannel, tags: dict, sender: str, text: str) -> dict:
    """The log entry of one chat message."""
    if text.startswith("\x01ACTION "):  # "/me ..."
        text = text[8:].rstrip("\x01")
    login = tags.get("login") or sender
    name = tags.get("display-name", "").strip() or login
    if name.lower() != login.lower():  # localized display name
        name = f"{name} ({login})"
    if tags.get("tmi-sent-ts", "").isdigit():
        sent = dt.datetime.fromtimestamp(int(tags["tmi-sent-ts"]) / 1000, dt.UTC)
    else:
        sent = dt.datetime.now(dt.UTC)
    msg = {
        "t": sent.isoformat(timespec="milliseconds"),
        "id": tags.get("id"),
        "user": name,
        "color": tags.get("color", ""),
        "badges": [ch.badges.get(b) or {"name": b.partition("/")[0], "image": ""}
                   for b in tags.get("badges", "").split(",") if b],
        "content": text,
    }
    emotes = parse_emotes(tags.get("emotes", ""))
    if emotes:
        msg["emotes"] = emotes
    return msg


class TwitchChatManager(ChatConnection):
    """Maintains one IRC connection joined to all known channels."""

    name = "Twitch"

    def __init__(self, on_message, ws_url: str = WS_URL):
        super().__init__(on_message)
        self.ws_url = ws_url
        self._join_lock = asyncio.Lock()
        self._wanted = asyncio.Event()  # set while there is a channel to record

    async def add_channel(self, slug: str) -> TwitchChannel:
        ch = await resolve_channel(slug)
        self.channels[ch.slug] = ch
        self._wanted.set()
        if self.connected:
            await self._join(self._ws, ch)
        log.info("added channel %s (user_id %s)", ch.login, ch.user_id)
        return ch

    async def remove_channel(self, slug: str) -> None:
        ch = self.channels.pop(slug, None)
        if not self.channels:
            self._wanted.clear()
        if ch and self.connected:
            try:
                await self._ws.send(f"PART #{ch.login}")
            except Exception:
                pass  # connection already gone, it will not be joined again

    async def _join(self, ws, ch: TwitchChannel) -> None:
        async with self._join_lock:
            if self.channels.get(ch.slug) is not ch:
                return  # removed while waiting
            try:
                await ws.send(f"JOIN #{ch.login}")
            except websockets.ConnectionClosed:
                return  # the next connection joins every channel
            await asyncio.sleep(JOIN_INTERVAL)

    async def _run_once(self) -> None:
        await self._wanted.wait()  # no connection while no Twitch channel is monitored
        async with websockets.connect(self.ws_url, max_size=2**23, open_timeout=20) as ws:
            self._ws = ws
            await ws.send("CAP REQ :twitch.tv/tags twitch.tv/commands")
            await ws.send(f"NICK justinfan{random.randint(10000, 99999)}")
            joins = None
            try:
                async for raw in ws:
                    text = raw if isinstance(raw, str) else raw.decode("utf-8", "replace")
                    for line in filter(None, text.split("\r\n")):
                        tags, sender, command, params = parse_line(line)
                        if command == "PING":
                            await ws.send("PONG :" + (params[-1] if params else ""))
                        elif command == "001":  # logged in
                            self.connected, self.last_error = True, ""
                            log.info("connected to %s (%d channels)", self.ws_url, len(self.channels))
                            joins = asyncio.create_task(self._join_all(ws))
                        elif command == "RECONNECT":  # server is about to restart
                            return
                        elif command in ("PRIVMSG", "USERNOTICE") and len(params) > 1:
                            await self._message(tags, sender, params)
            finally:
                self.connected = False
                if joins is not None:
                    joins.cancel()

    async def _join_all(self, ws) -> None:
        for ch in list(self.channels.values()):
            await self._join(ws, ch)

    async def _message(self, tags: dict, sender: str, params: list[str]) -> None:
        ch = self.channels.get(PREFIX + params[0].lstrip("#").lower())
        if ch is None:
            return
        try:
            await self.on_message(ch, to_message(ch, tags, sender, params[1]))
        except Exception:
            log.exception("on_message failed for %s", ch.login)
