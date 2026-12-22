"""Camera watchdog.

While a monitoring session is running, a camera that has sent nothing (no
POST /detections, no status update) for COMPROCTOR_CAMERA_TIMEOUT_SECONDS is
marked offline by the backend itself and a camera.status message is pushed to
the app. This covers the case where the AI pipeline crashes or loses the feed
without being able to report it.

The pipeline keeps a camera "alive" by sending /detections regularly, even
with an empty tracks list when nobody is in view. When detections arrive
again, the camera goes back online on its own (see ingest_detections).

The clock starts at the later of the camera's last heartbeat and the
session's start, so a camera is never flagged in the first seconds of a
session before the pipeline has had time to begin.

Only cameras that have sent at least one heartbeat are watched. A camera
known only from alerts (POST /events) has no regular signal, so silence there
means nothing and its status is left as it is.

Settings (environment variables):

    COMPROCTOR_CAMERA_TIMEOUT_SECONDS   default 15; 0 turns the watchdog off
    COMPROCTOR_WATCHDOG_INTERVAL        seconds between checks, default 5
"""
import logging
import os
from datetime import datetime, timedelta

import anyio

import realtime
from models import CameraStatus, MonitoringSession
from schemas import CameraOut
from timeutil import to_utc

log = logging.getLogger("comproctor.watchdog")

DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_INTERVAL_SECONDS = 5


def camera_timeout() -> float:
    return float(os.getenv(
        "COMPROCTOR_CAMERA_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS
    ))


def check_interval() -> float:
    return float(os.getenv(
        "COMPROCTOR_WATCHDOG_INTERVAL", DEFAULT_INTERVAL_SECONDS
    ))


def mark_stale_cameras(
    db, timeout: float | None = None, now: datetime | None = None
) -> list[CameraOut]:
    """Mark silent cameras offline. Returns the cameras that changed."""
    timeout = camera_timeout() if timeout is None else timeout
    if timeout <= 0:
        return []
    session = (
        db.query(MonitoringSession)
        .filter(MonitoringSession.status == "running")
        .first()
    )
    if session is None:
        return []  # nothing is being monitored, so silence is expected

    now = to_utc(now)
    limit = timedelta(seconds=timeout)
    started = to_utc(session.started_at) if session.started_at else now
    changed = []
    for camera in (
        db.query(CameraStatus)
        .filter(
            CameraStatus.status == "online",
            CameraStatus.last_heartbeat.is_not(None),
        )
        .all()
    ):
        heard_from = max(to_utc(camera.last_heartbeat), started)
        if now - heard_from > limit:
            camera.status = "offline"
            # last_seen keeps the time we last heard from it (not now), so
            # the app can show "offline since ..."
            changed.append(camera)
    if changed:
        db.commit()
    return [CameraOut.model_validate(c) for c in changed]


async def watchdog_tick(session_factory) -> list[CameraOut]:
    def run():
        with session_factory() as db:
            return mark_stale_cameras(db)

    changed = await anyio.to_thread.run_sync(run)
    for camera in changed:
        log.warning("Camera %s marked offline (no data for %ss)",
                    camera.camera_name, camera_timeout())
        await realtime.publish_async("camera.status", camera)
    return changed


async def run_watchdog(session_factory) -> None:
    """Runs for the whole life of the server (started in main.lifespan)."""
    while True:
        await anyio.sleep(check_interval())
        try:
            await watchdog_tick(session_factory)
        except Exception:
            log.exception("Camera watchdog check failed")
