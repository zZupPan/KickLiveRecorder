"""Kick chat websocket client (Pusher protocol, anonymous).

Protocol (verified 2026-12-21):
1. GET https://kick.com/api/v2/channels/<slug>  -> id, user_id, chatroom.id
   (Cloudflare: use curl_cffi impersonation)
2. Connect wss://ws-us2.pusher.com/app/34bf7a0ff419a2a775b9?protocol=7 (shared
   Pusher app; without the parameter Pusher falls back to a deprecated protocol)
3. Send {"event":"pusher:subscribe","data":{"auth":"","channel":"chatrooms.<chatroom_id>.v2"}}
   for every channel — one connection serves all channels.
4. Chat frames: event "App\\Events\\ChatMessageEvent", data is a JSON *string*.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field

import websockets
from curl_cffi.requests import AsyncSession

log = logging.getLogger("kickws")

WS_URL_DEFAULT = "wss://ws-us2.pusher.com/app/34bf7a0ff419a2a775b9?protocol=7"
STABLE_AFTER = 30  # s; a connection that lived this long resets the reconnect delay
CHANNEL_API = "https://kick.com/api/v2/channels/{slug}"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
EV_CHAT = "App\\Events\\ChatMessageEvent"


@dataclass
class KickChannel:
    slug: str
    chatroom_id: int
    channel_id: int
    user_id: int
    live: bool = False


async def resolve_channel(slug: str) -> KickChannel:
    slug = slug.strip().lower().removeprefix("https://kick.com/").strip("/")
    if not slug or not all(c.isalnum() or c in "-_" for c in slug):
        raise ValueError(f"invalid Kick slug: {slug!r}")
    url = CHANNEL_API.format(slug=slug)
    headers = {"User-Agent": UA, "Accept": "application/json"}
    async with AsyncSession(impersonate="chrome") as s:
        r = await s.get(url, headers=headers)
        if r.status_code in (403, 429, 503):  # plain request blocked -> retry plain
            r = await s.get(url, headers=headers, impersonate="default")
        if r.status_code == 404:
            raise ValueError(f"no Kick channel '{slug}'")
        r.raise_for_status()
        d = r.json()
    return KickChannel(
        slug=d["slug"],
        chatroom_id=int(d["chatroom"]["id"]),
        channel_id=int(d["id"]),
        user_id=int(d["user_id"]),
        live=bool(d.get("is_live")),
    )


class KickChatManager:
    """Maintains one Pusher connection subscribed to all known channels."""

    def __init__(self, on_message, ws_url: str = ""):
        self.on_message = on_message  # async fn(KickChannel, msg_dict)
        self.ws_url = ws_url or WS_URL_DEFAULT
        self.channels: dict[str, KickChannel] = {}
        self._room_to_slug: dict[int, str] = {}
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.connected = False
        self.last_error = ""

    # -- public API ---------------------------------------------------------
    async def add_channel(self, slug: str) -> KickChannel:
        ch = await resolve_channel(slug)
        self.channels[ch.slug] = ch
        self._room_to_slug[ch.chatroom_id] = ch.slug
        if self.connected:
            await self._subscribe(ch)
        log.info("added channel %s (chatroom %s, user_id %s)", ch.slug, ch.chatroom_id, ch.user_id)
        return ch

    async def remove_channel(self, slug: str) -> None:
        ch = self.channels.pop(slug.lower(), None)
        if ch:
            self._room_to_slug.pop(ch.chatroom_id, None)
            if self._ws is not None:
                try:
                    await self._send(self._ws, "pusher:unsubscribe",
                                     {"channel": f"chatrooms.{ch.chatroom_id}.v2"})
                except Exception:
                    pass  # connection already gone — it will be resubscribed on reconnect anyway
        log.info("removed channel %s", slug)

    def start(self) -> None:
        self._stop.clear()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass

    # -- internals ----------------------------------------------------------
    _ws: object = None

    async def _run(self) -> None:
        backoff = 1
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                await self._run_once()
                error = "connection closed by server"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            self.connected = False
            if self._stop.is_set():
                break
            if time.monotonic() - started >= STABLE_AFTER:
                backoff = 1
            self.last_error = error
            log.warning("chat connection error: %s (reconnect in %ss)", error, backoff)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, 60)

    async def _run_once(self) -> None:
        async with websockets.connect(self.ws_url, max_size=2**23, open_timeout=20) as ws:
            self._ws = ws
            for ch in self.channels.values():
                await self._send(ws, "pusher:subscribe",
                                 {"auth": "", "channel": f"chatrooms.{ch.chatroom_id}.v2"})
            self.connected = True
            self.last_error = ""
            log.info("connected to %s (%d channels)", self.ws_url, len(self.channels))
            async for raw in ws:
                await self._dispatch(raw)

    async def _subscribe(self, ch: KickChannel) -> None:
        if self._ws is not None:
            try:
                await self._send(self._ws, "pusher:subscribe",
                                 {"auth": "", "channel": f"chatrooms.{ch.chatroom_id}.v2"})
            except Exception:
                pass

    @staticmethod
    async def _send(ws, event: str, data: dict) -> None:
        await ws.send(json.dumps({"event": event, "data": data}))

    async def _dispatch(self, raw: str | bytes) -> None:
        try:
            frame = json.loads(raw)
        except (ValueError, TypeError):
            return
        ev = frame.get("event", "")
        channel = str(frame.get("channel") or "")
        if ev == "pusher:ping":
            await self._send(self._ws, "pusher:pong", {})
        elif ev == "pusher:error":
            log.warning("pusher error: %s", frame.get("data"))
        elif ev == EV_CHAT:
            room = channel.rsplit(".", 2)[-2] if "." in channel else ""
            slug = self._room_to_slug.get(_safe_int(room))
            if slug is None:
                return
            ch = self.channels.get(slug)
            if ch is None:
                return
            data = frame.get("data")
            if isinstance(data, str):
                data = json.loads(data)
            if isinstance(data, dict):
                try:
                    await self.on_message(ch, data)
                except Exception:
                    log.exception("on_message failed for %s", slug)


def _safe_int(v: str) -> int:
    try:
        return int(v)
    except ValueError:
        return -1