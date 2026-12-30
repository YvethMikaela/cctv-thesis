import asyncio
import csv
import io
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal

import anyio
from fastapi import (
    Depends,
    FastAPI,
    File,
    HTTPException,
    Query,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import Base, SessionLocal, engine, get_db, upgrade_sqlite_schema
from event_manager import DEFAULT_COOLDOWN_SECONDS, make_evidence_path
from evidence import (
    MAX_EVIDENCE_BYTES,
    is_jpeg,
    purge_expired_evidence,
    resolve_inside_root,
    retention_days,
    save_evidence,
)
from models import CameraStatus, Incident, MonitoringSession, Track, User
from rule_engine import engine as rule_engine, record_rule_event
from pipeline_events import (
    EventAck,
    PipelineEvent,
    event_time_utc,
    read_pipeline_image,
)
from realtime import manager, ping_interval, ping_message, publish, publish_async
from schemas import (
    CameraCount,
    CameraCreate,
    CameraOut,
    CameraStatusUpdate,
    DetectionAck,
    DetectionBatch,
    IncidentCreate,
    IncidentExtend,
    IncidentOut,
    IncidentReviewUpdate,
    LoginRequest,
    PurgeResult,
    RuleIncident,
    RulesOut,
    SessionCreate,
    SessionOut,
    TokenOut,
    UserOut,
)
from security import (
    create_access_token,
    require_any,
    require_pipeline,
    require_professor,
    token_ttl,
    user_from_token,
    verify_password,
)
from timeutil import to_utc
from camera_watchdog import run_watchdog
from cross_camera import (
    attach_if_same_alert,
    group_of,
    merge_window_seconds,
    shown_incident,
    stretch_primary,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    upgrade_sqlite_schema(engine)
    with SessionLocal() as db:
        purge_expired_evidence(db)  # apply the retention policy on startup
    watchdog = asyncio.create_task(run_watchdog(SessionLocal))
    yield
    watchdog.cancel()


app = FastAPI(title="ComProctor Backend", lifespan=lifespan)


@app.middleware("http")
async def server_timing(request, call_next):
    """Add how long the server worked on a request (Server-Timing: app;dur=ms).

    benchmark.py uses it to tell server time apart from network time.
    """
    start = time.perf_counter()
    response = await call_next(request)
    response.headers["Server-Timing"] = f"app;dur={(time.perf_counter() - start) * 1000:.2f}"
    return response

COUNT_NOTE_WINDOW_DEFAULT = 5
INCIDENT_COOLDOWN_SECONDS = DEFAULT_COOLDOWN_SECONDS


# ---------- helpers ----------

def get_session_or_404(db: Session, session_id: int) -> MonitoringSession:
    session = db.get(MonitoringSession, session_id)
    if session is None:
        raise HTTPException(404, "Monitoring session not found.")
    return session


def get_running_session(db: Session, session_id: int) -> MonitoringSession:
    session = get_session_or_404(db, session_id)
    if session.status != "running":
        raise HTTPException(409, "Monitoring session is not running.")
    return session


def get_camera_or_404(db: Session, camera_id: int) -> CameraStatus:
    camera = db.get(CameraStatus, camera_id)
    if camera is None:
        raise HTTPException(404, "Camera not found.")
    return camera


# ---------- home ----------

@app.get("/")
def home():
    return {"message": "ComProctor API is running"}


# ---------- auth ----------

@app.post("/auth/login", response_model=TokenOut)
def login(request: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == request.username).first()
    # Same message for unknown user and wrong password
    if (
        user is None
        or not user.is_active
        or not verify_password(request.password, user.password_hash)
    ):
        raise HTTPException(401, "Incorrect username or password.")
    return TokenOut(
        access_token=create_access_token(user),
        expires_in=token_ttl(),
        user=UserOut.model_validate(user),
    )


@app.get("/auth/me", response_model=UserOut)
def me(user: User = Depends(require_professor)):
    return user


# ---------- cameras ----------

@app.get("/cameras", response_model=list[CameraOut])
def list_cameras(
    db: Session = Depends(get_db), _=Depends(require_any),
):
    return db.query(CameraStatus).order_by(CameraStatus.id).all()


@app.post("/cameras", response_model=CameraOut, status_code=201)
def register_camera(
    request: CameraCreate,
    db: Session = Depends(get_db),
    _=Depends(require_pipeline),
):
    exists = (
        db.query(CameraStatus)
        .filter(CameraStatus.camera_name == request.camera_name)
        .first()
    )
    if exists:
        raise HTTPException(409, "Camera already registered.")

    camera = CameraStatus(
        camera_name=request.camera_name,
        status=request.status,
        last_seen=to_utc() if request.status == "online" else None,
        last_heartbeat=to_utc() if request.status == "online" else None,
    )
    db.add(camera)
    db.commit()
    db.refresh(camera)
    publish("camera.status", CameraOut.model_validate(camera))
    return camera


@app.put("/cameras/{camera_id}/status", response_model=CameraOut)
def update_camera_status(
    camera_id: int,
    request: CameraStatusUpdate,
    db: Session = Depends(get_db),
    _=Depends(require_pipeline),
):
    camera = get_camera_or_404(db, camera_id)
    changed = camera.status != request.status
    camera.status = request.status
    camera.last_seen = to_utc()  # also records when it went offline
    camera.last_heartbeat = camera.last_seen
    db.commit()
    db.refresh(camera)
    if changed:
        publish("camera.status", CameraOut.model_validate(camera))
    return camera


# ---------- monitoring sessions ----------

@app.get("/sessions", response_model=list[SessionOut])
def list_sessions(db: Session = Depends(get_db), _=Depends(require_any)):
    return db.query(MonitoringSession).order_by(MonitoringSession.id).all()


@app.get("/sessions/active", response_model=SessionOut)
def active_session(db: Session = Depends(get_db), _=Depends(require_any)):
    """The running session. The pipeline polls this to know where to send
    detections and when to stop."""
    session = (
        db.query(MonitoringSession)
        .filter(MonitoringSession.status == "running")
        .first()
    )
    if session is None:
        raise HTTPException(404, "No monitoring session is running.")
    return session


@app.post("/sessions/start", response_model=SessionOut, status_code=201)
def start_session(
    request: SessionCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_professor),
):
    active = (
        db.query(MonitoringSession)
        .filter(MonitoringSession.status == "running")
        .first()
    )
    if active:
        raise HTTPException(409, "A monitoring session is already running.")

    session = MonitoringSession(
        session_name=request.session_name,
        status="running",
        started_at=to_utc(),
        started_by=user.id,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    publish("session.status", SessionOut.model_validate(session))
    return session


@app.post("/sessions/{session_id}/stop", response_model=SessionOut)
def stop_session(
    session_id: int,
    db: Session = Depends(get_db),
    _=Depends(require_professor),
):
    session = get_session_or_404(db, session_id)
    if session.status != "running":
        raise HTTPException(409, "This session is not running.")

    session.status = "stopped"
    session.ended_at = to_utc()
    db.commit()
    db.refresh(session)
    rule_engine.forget_session(session.id)
    publish("session.status", SessionOut.model_validate(session))
    return session


# ---------- tracking ingestion (Week 5) ----------

def _shown_payload(db: Session, incident: Incident):
    """(message type, incident the app shows) after a change to `incident`.

    An incident merged into another camera's alert is not shown by itself:
    the app gets the primary, whose also_seen_by lists it."""
    shown = shown_incident(db, incident)
    db.refresh(shown)
    db.expire(shown, ["members"])  # reload also_seen_by
    kind = "incident.updated" if shown is not incident else None
    return kind, IncidentOut.model_validate(shown)


def announce(db: Session, incident: Incident, created: bool) -> None:
    kind, payload = _shown_payload(db, incident)
    publish(kind or ("incident.created" if created else "incident.updated"),
            payload)


async def announce_async(db: Session, incident: Incident) -> None:
    kind, payload = _shown_payload(db, incident)
    await publish_async(kind or "incident.updated", payload)


def pose_summary(obs) -> str | None:
    """Labels of one student in one frame for Track.last_pose_label,
    e.g. "head_left" or "head_left+lean"."""
    return "+".join(obs.labels()) or None


@app.post("/detections", response_model=DetectionAck, status_code=201)
def ingest_detections(
    batch: DetectionBatch,
    db: Session = Depends(get_db),
    _=Depends(require_pipeline),
):
    get_running_session(db, batch.session_id)
    camera = get_camera_or_404(db, batch.camera_id)

    frame_ts = to_utc(batch.frame_ts)
    ids = [t.track_id for t in batch.tracks]

    existing = {}
    if ids:
        rows = (
            db.query(Track)
            .filter(
                Track.session_id == batch.session_id,
                Track.camera_id == batch.camera_id,
                Track.track_id.in_(ids),
            )
            .all()
        )
        existing = {r.track_id: r for r in rows}

    new_tracks = 0
    for obs in batch.tracks:
        bbox = obs.bbox.model_dump()
        track = existing.get(obs.track_id)
        if track is None:
            db.add(
                Track(
                    session_id=batch.session_id,
                    camera_id=batch.camera_id,
                    track_id=obs.track_id,
                    first_seen=frame_ts,
                    last_seen=frame_ts,
                    last_bbox=bbox,
                    last_person_confidence=obs.person_confidence,
                    last_pose_label=pose_summary(obs),
                    last_head_yaw=obs.head_yaw,
                    last_torso_tilt=obs.torso_tilt,
                    last_seat_id=obs.seat_id,
                )
            )
            new_tracks += 1
        else:
            # Ignore out-of-order frames for the "latest" fields
            if frame_ts >= to_utc(track.last_seen):
                track.last_seen = frame_ts
                track.last_bbox = bbox
                track.last_person_confidence = obs.person_confidence
                track.last_pose_label = pose_summary(obs)
                track.last_head_yaw = obs.head_yaw
                track.last_torso_tilt = obs.torso_tilt
                track.last_seat_id = obs.seat_id
            if frame_ts < to_utc(track.first_seen):
                track.first_seen = frame_ts

    came_online = camera.status != "online"
    camera.status = "online"
    camera.last_seen = to_utc()
    camera.last_heartbeat = camera.last_seen
    camera.last_frame_at = camera.last_seen

    # Behavior rules: feed each student's label; rule hits become incidents
    rule_results = []  # (incident, action)
    frame_epoch = frame_ts.timestamp()
    for obs in batch.tracks:
        for hit in rule_engine.observe(batch.session_id, batch.camera_id,
                                       obs.track_id, frame_epoch,
                                       obs.labels() or None):
            incident, action = record_rule_event(
                db, batch.session_id, batch.camera_id, obs.track_id,
                obs.seat_id, hit, INCIDENT_COOLDOWN_SECONDS,
            )
            if action == "created":
                attach_if_same_alert(db, incident)
            else:
                stretch_primary(db, incident)
            rule_results.append((incident, action))

    db.commit()
    if came_online:
        db.refresh(camera)
        publish("camera.status", CameraOut.model_validate(camera))
    for incident, action in rule_results:
        announce(db, incident, created=action == "created")
    return DetectionAck(
        received=len(batch.tracks), new_tracks=new_tracks,
        incidents=[
            RuleIncident(incident_id=i.id, track_id=i.track_id,
                         behavior_type=i.behavior_type, action=action,
                         merged_into=i.merged_into)
            for i, action in rule_results
        ],
    )


@app.get("/rules", response_model=RulesOut)
def current_rules(_=Depends(require_any)):
    """The behavior-rule thresholds in use (set by COMPROCTOR_RULE_*)."""
    c = rule_engine.config
    return RulesOut(
        turn_labels=sorted(c.turn_labels),
        min_turn_seconds=c.min_turn_seconds,
        turn_repetitions=c.turn_repetitions,
        turn_window_seconds=c.turn_window_seconds,
        lean_label=c.lean_label,
        min_lean_seconds=c.min_lean_seconds,
        gap_tolerance_seconds=c.gap_tolerance_seconds,
        incident_cooldown_seconds=INCIDENT_COOLDOWN_SECONDS,
        cross_camera_merge_seconds=merge_window_seconds(),
    )


def _camera_count(
    db: Session, session_id: int, camera: CameraStatus, window_seconds: int
) -> CameraCount:
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=window_seconds)
    base = db.query(Track).filter(
        Track.session_id == session_id, Track.camera_id == camera.id
    )
    return CameraCount(
        session_id=session_id,
        camera_id=camera.id,
        camera_name=camera.camera_name,
        active_tracks=base.filter(Track.last_seen >= cutoff).count(),
        total_tracks_seen=base.count(),
        window_seconds=window_seconds,
    )


@app.get(
    "/sessions/{session_id}/cameras/{camera_id}/counts",
    response_model=CameraCount,
)
def camera_counts(
    session_id: int,
    camera_id: int,
    window_seconds: int = Query(COUNT_NOTE_WINDOW_DEFAULT, ge=1, le=3600),
    db: Session = Depends(get_db),
    _=Depends(require_professor),
):
    get_session_or_404(db, session_id)
    camera = get_camera_or_404(db, camera_id)
    return _camera_count(db, session_id, camera, window_seconds)


@app.get("/sessions/{session_id}/counts", response_model=list[CameraCount])
def all_camera_counts(
    session_id: int,
    window_seconds: int = Query(COUNT_NOTE_WINDOW_DEFAULT, ge=1, le=3600),
    db: Session = Depends(get_db),
    _=Depends(require_professor),
):
    """One entry per camera. Deliberately never summed."""
    get_session_or_404(db, session_id)
    cameras = db.query(CameraStatus).order_by(CameraStatus.id).all()
    return [_camera_count(db, session_id, c, window_seconds) for c in cameras]


# ---------- incidents ----------

def _filtered_incidents(db, session_id, review_status, camera_id,
                        include_merged=False):
    query = db.query(Incident)
    if not include_merged:
        # One row per alert: other cameras' copies are in also_seen_by
        query = query.filter(Incident.merged_into.is_(None))
    if session_id is not None:
        query = query.filter(Incident.session_id == session_id)
    if review_status is not None:
        query = query.filter(Incident.review_status == review_status)
    if camera_id is not None:
        query = query.filter(Incident.camera_id == camera_id)
    return query.order_by(Incident.start_ts.desc(), Incident.id.desc())


@app.post("/incidents", response_model=IncidentOut, status_code=201)
def create_incident(
    request: IncidentCreate,
    db: Session = Depends(get_db),
    _=Depends(require_pipeline),
):
    get_running_session(db, request.session_id)
    get_camera_or_404(db, request.camera_id)

    if request.track_id is not None:
        track = (
            db.query(Track)
            .filter(
                Track.session_id == request.session_id,
                Track.camera_id == request.camera_id,
                Track.track_id == request.track_id,
            )
            .first()
        )
        if track is None:
            raise HTTPException(
                404, "Track not found for this session and camera."
            )

        # Safety net against duplicate alerts: the same person doing the same
        # behavior within the cooldown is one continuous incident. The client
        # should extend it (PUT /incidents/{id}/extend) instead of creating
        # a new one.
        last = (
            db.query(Incident)
            .filter(
                Incident.session_id == request.session_id,
                Incident.camera_id == request.camera_id,
                Incident.track_id == request.track_id,
                Incident.behavior_type == request.behavior_type,
            )
            .order_by(Incident.start_ts.desc(), Incident.id.desc())
            .first()
        )
        if last is not None:
            last_end = to_utc(last.end_ts or last.start_ts)
            gap = timedelta(seconds=INCIDENT_COOLDOWN_SECONDS)
            if to_utc(request.start_ts) <= last_end + gap:
                raise HTTPException(
                    409,
                    detail={
                        "message": "Duplicate incident within cooldown. "
                                   "Extend the existing incident instead.",
                        "existing_incident_id": last.id,
                    },
                )

    incident = Incident(
        session_id=request.session_id,
        camera_id=request.camera_id,
        track_id=request.track_id,
        seat_id=request.seat_id,
        behavior_type=request.behavior_type,
        start_ts=to_utc(request.start_ts),
        end_ts=to_utc(request.end_ts) if request.end_ts else None,
        review_status="Pending",
        evidence_path=request.evidence_path,
    )
    db.add(incident)
    db.flush()
    attach_if_same_alert(db, incident)
    db.commit()
    db.refresh(incident)
    announce(db, incident, created=True)
    return incident


@app.get("/incidents", response_model=list[IncidentOut])
def list_incidents(
    session_id: int | None = None,
    review_status: Literal["Pending", "Reviewed", "Dismissed"] | None = None,
    camera_id: int | None = None,
    include_merged: bool = False,
    db: Session = Depends(get_db),
    _=Depends(require_professor),
):
    return _filtered_incidents(db, session_id, review_status, camera_id,
                               include_merged).all()


# NOTE: /incidents/export must be declared before /incidents/{incident_id}
@app.get("/incidents/export")
def export_incidents(
    session_id: int | None = None,
    review_status: Literal["Pending", "Reviewed", "Dismissed"] | None = None,
    camera_id: int | None = None,
    db: Session = Depends(get_db),
    _=Depends(require_professor),
):
    # Every camera's record, so the report keeps all evidence; the
    # "Merged Into" column shows which rows are the same alert.
    incidents = _filtered_incidents(
        db, session_id, review_status, camera_id, include_merged=True
    ).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Incident ID", "Session ID", "Camera ID", "Camera Name",
        "Track ID (temporary)", "Seat ID", "Behavior Type", "Start", "End",
        "Review Status", "Reviewed At", "Evidence Path", "Review Note",
        "Merged Into",
    ])
    for i in incidents:
        writer.writerow([
            i.id, i.session_id, i.camera_id, i.camera_name,
            "" if i.track_id is None else i.track_id,
            i.seat_id or "",
            i.behavior_type,
            to_utc(i.start_ts).isoformat() if i.start_ts else "",
            to_utc(i.end_ts).isoformat() if i.end_ts else "",
            i.review_status,
            to_utc(i.reviewed_at).isoformat() if i.reviewed_at else "",
            i.evidence_path or "",
            i.review_note or "",
            "" if i.merged_into is None else i.merged_into,
        ])

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition":
                'attachment; filename="comproctor_incidents.csv"'
        },
    )


@app.get("/incidents/{incident_id}", response_model=IncidentOut)
def get_incident(
    incident_id: int,
    db: Session = Depends(get_db),
    _=Depends(require_professor),
):
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found.")
    return incident


@app.put("/incidents/{incident_id}/extend", response_model=IncidentOut)
def extend_incident(
    incident_id: int,
    request: IncidentExtend,
    db: Session = Depends(get_db),
    _=Depends(require_pipeline),
):
    """Move end_ts later while the same behavior continues (never earlier)."""
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found.")

    new_end = to_utc(request.end_ts)
    if new_end < to_utc(incident.start_ts):
        raise HTTPException(422, "end_ts cannot be earlier than start_ts.")
    changed = incident.end_ts is None or new_end > to_utc(incident.end_ts)
    if changed:
        incident.end_ts = new_end
        stretch_primary(db, incident)
    db.commit()
    db.refresh(incident)
    if changed:
        announce(db, incident, created=False)
    return incident


@app.put("/incidents/{incident_id}/review", response_model=IncidentOut)
def review_incident(
    incident_id: int,
    request: IncidentReviewUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_professor),
):
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found.")

    # One decision for the whole alert: every camera's record of it
    # (cross_camera.py) gets the same review.
    now = to_utc()
    for member in group_of(db, incident):
        member.review_status = request.review_status
        if request.review_status == "Pending":
            # Undo: waiting for a decision again. The note is kept so the
            # professor's earlier reasoning is not lost.
            member.reviewed_at = None
            member.reviewed_by = None
        else:
            member.reviewed_at = now
            member.reviewed_by = user.id
        if "review_note" in request.model_fields_set:
            note = (request.review_note or "").strip()
            member.review_note = note or None
    db.commit()
    db.refresh(incident)
    announce(db, incident, created=False)
    return incident


# ---------- alerts in the AI pipeline's own format ----------

@app.post("/events", response_model=EventAck)
def receive_pipeline_event(
    event: PipelineEvent,
    db: Session = Depends(get_db),
    _=Depends(require_pipeline),
):
    """Alert from model/src/pipeline.py, in the format it already sends.

    See pipeline_events.py for how each field is translated. A repeat of the
    same behavior by the same student within the cooldown extends the open
    incident instead of making a new one.
    """
    duplicate = (
        db.query(Incident).filter(Incident.external_id == event.event_id).first()
    )
    if duplicate is not None:
        return EventAck(action="duplicate", incident_id=duplicate.id,
                        session_id=duplicate.session_id,
                        camera_id=duplicate.camera_id,
                        has_evidence=duplicate.has_evidence)

    session = (
        db.query(MonitoringSession)
        .filter(MonitoringSession.status == "running")
        .first()
    )
    if session is None:
        raise HTTPException(
            409, "No monitoring session is running. Start one in the app.")

    ts = event_time_utc(event.timestamp)
    now = to_utc()

    camera = (
        db.query(CameraStatus)
        .filter(CameraStatus.camera_name == event.camera_id)
        .first()
    )
    new_camera = camera is None
    if new_camera:
        # First alert from this camera: register it. It has sent no
        # heartbeat, so the watchdog leaves it alone.
        camera = CameraStatus(camera_name=event.camera_id, status="online",
                              last_seen=now)
        db.add(camera)
        db.flush()
    else:
        camera.last_seen = now

    track = (
        db.query(Track)
        .filter(Track.session_id == session.id,
                Track.camera_id == camera.id,
                Track.track_id == event.track_id)
        .first()
    )
    if track is None:
        db.add(Track(session_id=session.id, camera_id=camera.id,
                     track_id=event.track_id, first_seen=ts, last_seen=ts))
    elif ts > to_utc(track.last_seen):
        track.last_seen = ts

    # Same student, same behavior, still within the cooldown: one incident
    last = (
        db.query(Incident)
        .filter(Incident.session_id == session.id,
                Incident.camera_id == camera.id,
                Incident.track_id == event.track_id,
                Incident.behavior_type == event.behavior)
        .order_by(Incident.start_ts.desc(), Incident.id.desc())
        .first()
    )
    cooldown = timedelta(seconds=INCIDENT_COOLDOWN_SECONDS)
    if last is not None and ts <= to_utc(last.end_ts or last.start_ts) + cooldown:
        incident, action = last, "extended"
        if incident.end_ts is None or ts > to_utc(incident.end_ts):
            incident.end_ts = ts
        if incident.seat_id is None and event.seat_id:
            incident.seat_id = event.seat_id
        stretch_primary(db, incident)
    else:
        incident = Incident(
            session_id=session.id, camera_id=camera.id,
            track_id=event.track_id, seat_id=event.seat_id,
            behavior_type=event.behavior,
            start_ts=ts, end_ts=ts, review_status="Pending",
            external_id=event.event_id,
        )
        db.add(incident)
        db.flush()
        attach_if_same_alert(db, incident)
        action = "created"

    if not incident.has_evidence and incident.evidence_deleted_at is None:
        image = read_pipeline_image(event.evidence_path)
        if image is not None:
            path = make_evidence_path(session.id, camera.id, event.track_id,
                                      event.behavior, ts.timestamp())
            try:
                save_evidence(path, image)
                incident.evidence_path = path
                incident.evidence_uploaded = True
            except (OSError, ValueError):
                pass  # the incident is still saved; only the image is missing

    try:
        db.commit()
    except IntegrityError:
        # The same event_id arrived twice at the same moment
        db.rollback()
        incident = (
            db.query(Incident)
            .filter(Incident.external_id == event.event_id).one()
        )
        return EventAck(action="duplicate", incident_id=incident.id,
                        session_id=incident.session_id,
                        camera_id=incident.camera_id,
                        has_evidence=incident.has_evidence)
    db.refresh(incident)

    if new_camera:
        db.refresh(camera)
        publish("camera.status", CameraOut.model_validate(camera))
    announce(db, incident, created=action == "created")
    return EventAck(action=action, incident_id=incident.id,
                    session_id=session.id, camera_id=camera.id,
                    has_evidence=incident.has_evidence)


# ---------- evidence (protected storage) ----------

def get_incident_or_404(db: Session, incident_id: int) -> Incident:
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found.")
    return incident


@app.post("/incidents/{incident_id}/evidence", response_model=IncidentOut)
async def upload_evidence(
    incident_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _=Depends(require_pipeline),
):
    incident = get_incident_or_404(db, incident_id)
    if incident.evidence_deleted_at is not None:
        raise HTTPException(409, "Evidence for this incident was already purged.")

    data = await file.read(MAX_EVIDENCE_BYTES + 1)
    if len(data) > MAX_EVIDENCE_BYTES:
        raise HTTPException(413, "Evidence image is larger than 2 MB.")
    if not is_jpeg(data):
        raise HTTPException(415, "Evidence must be a JPEG image.")

    # The backend owns the file name; reuse the path the pipeline was given
    # by the Event Manager, or make one now.
    path = incident.evidence_path or make_evidence_path(
        incident.session_id, incident.camera_id,
        incident.track_id if incident.track_id is not None else 0,
        incident.behavior_type, to_utc(incident.start_ts).timestamp(),
    )
    try:
        save_evidence(path, data)
    except ValueError:
        raise HTTPException(422, "Invalid evidence path.")

    incident.evidence_path = path
    incident.evidence_uploaded = True
    db.commit()
    db.refresh(incident)
    await announce_async(db, incident)
    return incident


@app.get(
    "/incidents/{incident_id}/evidence",
    response_class=FileResponse,
    responses={200: {"content": {"image/jpeg": {}}}},
)
def get_evidence(
    incident_id: int,
    db: Session = Depends(get_db),
    _=Depends(require_professor),
):
    incident = get_incident_or_404(db, incident_id)
    if not incident.has_evidence:
        raise HTTPException(404, "No evidence image for this incident.")
    try:
        full = resolve_inside_root(incident.evidence_path)
    except ValueError:
        raise HTTPException(404, "No evidence image for this incident.")
    if not full.is_file():
        raise HTTPException(404, "Evidence file is missing.")
    return FileResponse(
        full,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/evidence/purge", response_model=PurgeResult)
def purge_evidence(
    db: Session = Depends(get_db),
    _=Depends(require_professor),
):
    """Apply the retention policy now (it also runs on every startup)."""
    days = retention_days()
    return PurgeResult(deleted=purge_expired_evidence(db, days),
                       retention_days=days)


# ---------- real-time alerts (WebSocket) ----------

WS_POLICY_VIOLATION = 1008  # standard close code: not allowed
WS_TRY_AGAIN_LATER = 1013


@app.websocket("/ws/alerts")
async def alerts_socket(
    websocket: WebSocket,
    token: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    """Professor-only stream of incident, camera and session changes.

    Token: ?token=<access_token>, or an "Authorization: Bearer" header.
    A ping is sent right after connecting and then every 15 s, so the app can
    tell a quiet classroom from a dropped connection.
    """
    if token is None:
        auth = websocket.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    user = user_from_token(token, db) if token else None
    db.close()  # do not hold a DB session for the whole connection
    if user is None:
        await websocket.close(code=WS_POLICY_VIOLATION)
        return

    await websocket.accept()
    if not await manager.add(websocket):
        await websocket.close(code=WS_TRY_AGAIN_LATER,
                              reason="Too many connections.")
        return
    try:
        await websocket.send_json(ping_message())
        while True:
            # The app does not need to send anything. Anything it sends is
            # ignored; silence just means it is time for the next ping.
            try:
                with anyio.fail_after(ping_interval()):
                    message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
            except TimeoutError:
                await websocket.send_json(ping_message())
    except WebSocketDisconnect:
        pass
    finally:
        await manager.remove(websocket)
