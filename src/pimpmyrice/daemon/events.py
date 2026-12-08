from __future__ import annotations

import asyncio
import json
import logging

from fastapi import WebSocket

log = logging.getLogger(__name__)


class WebSocketHub:
    """Track websocket clients and broadcast JSON messages."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self._connections.add(websocket)

    async def disconnect(self, websocket: WebSocket) -> None:
        async with self._lock:
            self._connections.discard(websocket)

    async def send(self, websocket: WebSocket, payload: dict[str, object]) -> None:
        await websocket.send_text(json.dumps(payload))

    async def broadcast(self, payload: dict[str, object]) -> None:
        message = json.dumps(payload)
        async with self._lock:
            connections = list(self._connections)

        stale: list[WebSocket] = []
        for conn in connections:
            try:
                await conn.send_text(message)
            except Exception:
                stale.append(conn)

        if stale:
            async with self._lock:
                for conn in stale:
                    self._connections.discard(conn)
            log.debug("dropped %s stale websocket connection(s)", len(stale))
