"""Real-time alerts to the Flutter app over WebSocket (/ws/alerts).

Message format (see docs/API_CONTRACT.md, section 10):

    {"type": "incident.created", "data": {...incident...}}
    {"type": "incident.updated", "data": {...incident...}}
    {"type": "camera.status",    "data": {...camera...}}
    {"type": "session.status",   "data": {...session...}}
    {"type": "ping",             "data": {"server_time": "...Z"}}

The WebSocket is only a fast "something changed" signal. The database stays
the source of truth: after reconnecting, the app re-fetches GET /incidents,
so nothing is lost when the network drops.
"""
import logging
import os

import anyio
from fastapi import WebSocket
from pydantic import BaseModel

from timeutil import to_utc

log = logging.getLogger("comproctor.realtime")

MAX_CONNECTIONS = 20
SEND_TIMEOUT_SECONDS = 2.0


def ping_interval() -> float:
    return float(os.getenv("COMPROCTOR_WS_PING_SECONDS", 15))


def ping_message() -> dict:
    return {"type": "ping",
            "data": {"server_time": to_utc().isoformat().replace("+00:00", "Z")}}


class ConnectionManager:
    def __init__(self):
        self._clients: set[WebSocket] = set()
        self._lock = anyio.Lock()

    @property
    def count(self) -> int:
        return len(self._clients)

    async def add(self, ws: WebSocket) -> bool:
        async with self._lock:
            if len(self._clients) >= MAX_CONNECTIONS:
                return False
            self._clients.add(ws)
            return True

    async def remove(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def broadcast(self, message: dict) -> None:
        async with self._lock:
            clients = list(self._clients)
        dead = []
        for ws in clients:
            try:
                # A slow or dead phone must not hold up the others
                with anyio.fail_after(SEND_TIMEOUT_SECONDS):
                    await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            await self.remove(ws)


manager = ConnectionManager()


def _message(event_type: str, payload: BaseModel) -> dict:
    return {"type": event_type, "data": payload.model_dump(mode="json")}


async def publish_async(event_type: str, payload: BaseModel) -> None:
    """For async endpoints."""
    if manager.count:
        await manager.broadcast(_message(event_type, payload))


def publish(event_type: str, payload: BaseModel) -> None:
    """For normal (sync) endpoints, which FastAPI runs in a worker thread.

    Called only after the database commit, so the app never hears about
    something it cannot fetch. A failure here never fails the request: the
    record is saved and the app will see it on its next fetch.
    """
    if not manager.count:
        return
    try:
        anyio.from_thread.run(manager.broadcast, _message(event_type, payload))
    except Exception:
        log.exception("Could not send %s over WebSocket", event_type)
