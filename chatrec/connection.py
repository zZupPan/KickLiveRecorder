"""Shared base of the chat clients: one WebSocket per platform, kept connected."""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger("chatrec")

STABLE_AFTER = 30  # s; a connection that lived this long resets the reconnect delay


class ChatConnection:
    """Subclasses implement _run_once(): connect, subscribe, read until closed."""

    name = "chat"

    def __init__(self, on_message):
        self.on_message = on_message  # async fn(channel, message)
        self.channels: dict = {}      # storage key -> channel
        self.connected = False
        self.last_error = ""
        self._ws = None
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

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

    async def _run_once(self) -> None:
        raise NotImplementedError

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
            log.warning("%s chat connection error: %s (reconnect in %ss)", self.name, error, backoff)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, 60)
