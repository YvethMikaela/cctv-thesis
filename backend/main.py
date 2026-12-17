import csv
import io
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import (
    Depends, FastAPI, File, HTTPException, Query, Request, UploadFile,
)
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from auth import (
    DUMMY_HASH,
    check_login_allowed,
    clear_failed_logins,
    create_access_token,
    record_failed_login,
    require_any,
    require_pipeline,
    require_professor,
    verify_password,
)
from config import settings
from database import Base, engine, get_db
from evidence import (
    MAX_EVIDENCE_BYTES,
    detect_image_type,
    resolve_evidence_path,
    save_evidence,
)
from event_manager import DEFAULT_COOLDOWN_SECONDS
from models import CameraStatus, Incident, MonitoringSession, Track, User
from schemas import (
    check_evidence_path,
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
    SessionCreate,
    SessionOut,
    Token,
    UserOut,
)
from timeutil import to_utc


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="ComProctor Backend", lifespan=lifespan)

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

@app.post("/auth/login", response_model=Token)
def login(
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    username = form.username.strip().lower()
    check_login_allowed(username)

    user = db.query(User).filter(User.username == username).first()
    password_ok = verify_password(
        form.password, user.password_hash if user else DUMMY_HASH
    )
    if user is None or not password_ok or not user.is_active:
        record_failed_login(username)
        raise HTTPException(
            401, "Incorrect username or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    clear_failed_logins(username)
    return Token(
        access_token=create_access_token(user.id),
        expires_in=settings.access_token_minutes * 60,
    )


@app.get("/auth/me", response_model=UserOut)
def me(user: User = Depends(require_professor)):
    return user


# ---------- cameras ----------

@app.get("/cameras", dependencies=[Depends(require_any)], response_model=list[CameraOut])
def list_cameras(db: Session = Depends(get_db)):
    return db.query(CameraStatus).order_by(CameraStatus.id).all()


@app.post("/cameras", dependencies=[Depends(require_any)], response_model=CameraOut, status_code=201)
def register_camera(request: CameraCreate, db: Session = Depends(get_db)):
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
    )
    db.add(camera)
    db.commit()
    db.refresh(camera)
    return camera


@app.put("/cameras/{camera_id}/status", dependencies=[Depends(require_any)], response_model=CameraOut)
def update_camera_status(
    camera_id: int,
    request: CameraStatusUpdate,
    db: Session = Depends(get_db),
):
    camera = get_camera_or_404(db, camera_id)
    camera.status = request.status
    camera.last_seen = to_utc()  # also records when it went offline
    db.commit()
    db.refresh(camera)
    return camera


# ---------- monitoring sessions ----------

@app.get("/sessions", dependencies=[Depends(require_any)], response_model=list[SessionOut])
def list_sessions(db: Session = Depends(get_db)):
    return db.query(MonitoringSession).order_by(MonitoringSession.id).all()


@app.post("/sessions/start", dependencies=[Depends(require_professor)], response_model=SessionOut, status_code=201)
def start_session(request: SessionCreate, db: Session = Depends(get_db)):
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
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


@app.post("/sessions/{session_id}/stop", dependencies=[Depends(require_professor)], response_model=SessionOut)
def stop_session(session_id: int, db: Session = Depends(get_db)):
    session = get_session_or_404(db, session_id)
    if session.status != "running":
        raise HTTPException(409, "This session is not running.")

    session.status = "stopped"
    session.ended_at = to_utc()
    db.commit()
    db.refresh(session)
    return session


# ---------- tracking ingestion (Week 5) ----------

@app.post("/detections", dependencies=[Depends(require_pipeline)], response_model=DetectionAck, status_code=201)
def ingest_detections(batch: DetectionBatch, db: Session = Depends(get_db)):
    get_running_session(db, batch.session_id)
    camera = get_camera_or_404(db, batch.camera_id)

    frame_ts = to_utc(batch.timestamp)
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
        box = list(obs.box)
        track = existing.get(obs.track_id)
        if track is None:
            db.add(
                Track(
                    session_id=batch.session_id,
                    camera_id=batch.camera_id,
                    track_id=obs.track_id,
                    first_seen=frame_ts,
                    last_seen=frame_ts,
                    last_box=box,
                    last_person_confidence=obs.person_confidence,
                    last_head=obs.head,
                    last_body=obs.body,
                    last_head_yaw=obs.head_yaw,
                    last_torso_tilt=obs.torso_tilt,
                )
            )
            new_tracks += 1
        else:
            # Ignore out-of-order frames for the "latest" fields
            if frame_ts >= to_utc(track.last_seen):
                track.last_seen = frame_ts
                track.last_box = box
                track.last_person_confidence = obs.person_confidence
                track.last_head = obs.head
                track.last_body = obs.body
                track.last_head_yaw = obs.head_yaw
                track.last_torso_tilt = obs.torso_tilt
            if frame_ts < to_utc(track.first_seen):
                track.first_seen = frame_ts

    camera.status = "online"
    camera.last_seen = to_utc()

    db.commit()
    return DetectionAck(received=len(batch.tracks), new_tracks=new_tracks)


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


@app.get("/sessions/{session_id}/cameras/{camera_id}/counts", dependencies=[Depends(require_any)],
    response_model=CameraCount,
)
def camera_counts(
    session_id: int,
    camera_id: int,
    window_seconds: int = Query(COUNT_NOTE_WINDOW_DEFAULT, ge=1, le=3600),
    db: Session = Depends(get_db),
):
    get_session_or_404(db, session_id)
    camera = get_camera_or_404(db, camera_id)
    return _camera_count(db, session_id, camera, window_seconds)


@app.get("/sessions/{session_id}/counts", dependencies=[Depends(require_any)], response_model=list[CameraCount])
def all_camera_counts(
    session_id: int,
    window_seconds: int = Query(COUNT_NOTE_WINDOW_DEFAULT, ge=1, le=3600),
    db: Session = Depends(get_db),
):
    """One entry per camera. Deliberately never summed."""
    get_session_or_404(db, session_id)
    cameras = db.query(CameraStatus).order_by(CameraStatus.id).all()
    return [_camera_count(db, session_id, c, window_seconds) for c in cameras]


# ---------- incidents ----------

def _filtered_incidents(db, session_id, review_status, camera_id):
    query = db.query(Incident)
    if session_id is not None:
        query = query.filter(Incident.session_id == session_id)
    if review_status is not None:
        query = query.filter(Incident.review_status == review_status)
    if camera_id is not None:
        query = query.filter(Incident.camera_id == camera_id)
    return query.order_by(Incident.start_ts.desc(), Incident.id.desc())


@app.post("/incidents", dependencies=[Depends(require_pipeline)], response_model=IncidentOut, status_code=201)
def create_incident(request: IncidentCreate, db: Session = Depends(get_db)):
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
        behavior_type=request.behavior_type,
        start_ts=to_utc(request.start_ts),
        end_ts=to_utc(request.end_ts) if request.end_ts else None,
        review_status="Pending",
        evidence_path=request.evidence_path,
    )
    db.add(incident)
    db.commit()
    db.refresh(incident)
    return incident


@app.get("/incidents", dependencies=[Depends(require_any)], response_model=list[IncidentOut])
def list_incidents(
    session_id: int | None = None,
    review_status: Literal["Pending", "Reviewed", "Dismissed"] | None = None,
    camera_id: int | None = None,
    db: Session = Depends(get_db),
):
    return _filtered_incidents(db, session_id, review_status, camera_id).all()


# NOTE: /incidents/export must be declared before /incidents/{incident_id}
@app.get("/incidents/export", dependencies=[Depends(require_professor)])
def export_incidents(
    session_id: int | None = None,
    review_status: Literal["Pending", "Reviewed", "Dismissed"] | None = None,
    camera_id: int | None = None,
    db: Session = Depends(get_db),
):
    incidents = _filtered_incidents(
        db, session_id, review_status, camera_id
    ).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Incident ID", "Session ID", "Camera ID", "Camera Name",
        "Track ID (temporary)", "Behavior Type", "Start", "End",
        "Review Status", "Reviewed At", "Evidence Path",
    ])
    for i in incidents:
        writer.writerow([
            i.id, i.session_id, i.camera_id, i.camera_name,
            "" if i.track_id is None else i.track_id,
            i.behavior_type,
            to_utc(i.start_ts).isoformat() if i.start_ts else "",
            to_utc(i.end_ts).isoformat() if i.end_ts else "",
            i.review_status,
            to_utc(i.reviewed_at).isoformat() if i.reviewed_at else "",
            i.evidence_path or "",
        ])

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition":
                'attachment; filename="comproctor_incidents.csv"'
        },
    )


@app.get("/incidents/{incident_id}", dependencies=[Depends(require_any)], response_model=IncidentOut)
def get_incident(incident_id: int, db: Session = Depends(get_db)):
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found.")
    return incident


# ---------- evidence (Week 11) ----------

@app.post(
    "/incidents/{incident_id}/evidence",
    response_model=IncidentOut,
    dependencies=[Depends(require_pipeline)],
)
def upload_evidence(
    incident_id: int,
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """The AI pipeline attaches the annotated image to an incident."""
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found.")

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_EVIDENCE_BYTES + 100_000:
        raise HTTPException(413, "Evidence image is too large (max 5 MB).")
    data = file.file.read(MAX_EVIDENCE_BYTES + 1)
    if len(data) > MAX_EVIDENCE_BYTES:
        raise HTTPException(413, "Evidence image is too large (max 5 MB).")

    kind = detect_image_type(data[:16])
    if kind is None:
        raise HTTPException(415, "Evidence must be a JPEG or PNG image.")
    ext, _ = kind

    relative = incident.evidence_path or (
        f"session{incident.session_id}/camera{incident.camera_id}/"
        f"incident{incident.id}.{ext}"
    )
    try:
        check_evidence_path(relative)
        save_evidence(relative, data)
    except ValueError:
        raise HTTPException(422, "Unsafe evidence path on this incident.")

    incident.evidence_path = relative
    db.commit()
    db.refresh(incident)
    return incident


@app.get(
    "/incidents/{incident_id}/evidence",
    dependencies=[Depends(require_professor)],
)
def get_evidence(incident_id: int, db: Session = Depends(get_db)):
    """The professor's app downloads the image here (login required)."""
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found.")

    path = resolve_evidence_path(incident.evidence_path)
    if path is None or not path.is_file():
        raise HTTPException(404, "No evidence image for this incident.")

    with open(path, "rb") as f:
        kind = detect_image_type(f.read(16))
    if kind is None:
        raise HTTPException(415, "Stored evidence is not a valid image.")

    return FileResponse(
        path,
        media_type=kind[1],
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.put("/incidents/{incident_id}/extend", dependencies=[Depends(require_pipeline)], response_model=IncidentOut)
def extend_incident(
    incident_id: int,
    request: IncidentExtend,
    db: Session = Depends(get_db),
):
    """Move end_ts later while the same behavior continues (never earlier)."""
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found.")

    new_end = to_utc(request.end_ts)
    if new_end < to_utc(incident.start_ts):
        raise HTTPException(422, "end_ts cannot be earlier than start_ts.")
    if incident.end_ts is None or new_end > to_utc(incident.end_ts):
        incident.end_ts = new_end
    db.commit()
    db.refresh(incident)
    return incident


@app.put("/incidents/{incident_id}/review", dependencies=[Depends(require_professor)], response_model=IncidentOut)
def review_incident(
    incident_id: int,
    request: IncidentReviewUpdate,
    db: Session = Depends(get_db),
):
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(404, "Incident not found.")

    incident.review_status = request.review_status
    incident.reviewed_at = to_utc()
    db.commit()
    db.refresh(incident)
    return incident
