# ComProctor — API Contract (Draft v0.12)

Owner: Backend (Member 2) · Consumers: AI pipeline (Member 1), Flutter app (Member 3)

Handoff notes: [`CHECKLIST_LOREN.md`](CHECKLIST_LOREN.md) (AI pipeline) ·
[`GUIDE_ANDREI.md`](GUIDE_ANDREI.md) (Flutter app) ·
[`backend_client_example.py`](backend_client_example.py) (tested pipeline client)

This is the agreed format for every request and response between the AI
pipeline, the FastAPI backend and the Flutter mobile app. The Flutter app can
be built against the sample payloads here before the AI pipeline is finished.

Scope reminders (from the adviser's review, plus the team's decision to keep seat mapping):

- Output is a **possible risk behavior**, never a confirmation of cheating.
  The professor decides: `Pending` → `Reviewed` or `Dismissed`.
- **Seat mapping is kept** (team decision after the review). Each camera has
  its own seat map, and incidents carry the seat it reports (e.g. `R3-C4`).
- **Overlapping cameras** (team design decision): when two cameras report
  the same behavior at the same seat at the same moment, the professor sees
  **one alert** (section 8a). Every camera's record and evidence is kept.
  Track IDs, counts and everything else stay per camera.
- **No exam timer.** Control flow is only start/stop of a monitoring session.
- Tracking IDs are **temporary and per camera**. The same `track_id` on two
  cameras is two different people as far as the system knows. Student counts
  are reported **per camera only** and are never summed.
- `person_confidence` is the YOLO person-detection score only. No field in this
  API is a "cheating probability".

Status legend: ✅ implemented in `backend/main.py` (covered by tests) ·
🟡 planned (shape agreed here, not coded yet)

---

## 1. Conventions

| Item | Rule |
|---|---|
| Base URL | `http://<processing-pc-LAN-IP>:8000` (LAN only) |
| Format | JSON, UTF-8. CSV only for the export endpoint |
| Timestamps | ISO 8601 **UTC with `Z`**, e.g. `2026-12-06T08:01:13Z`. Inputs without a timezone are treated as UTC |
| IDs | Integers assigned by the backend (`session_id`, `camera_id`, `incident_id`). `track_id` is assigned by the tracker |
| Errors | FastAPI style: `{"detail": "message"}` or `{"detail": {...}}`. Validation errors are `422` |
| Interactive docs | `GET /docs` (Swagger UI), generated from the code |

### Status codes used

| Code | Meaning |
|---|---|
| 200 / 201 | OK / Created |
| 401 | Missing, invalid or expired token / wrong pipeline key |
| 403 | Valid credentials but wrong role (e.g. app trying to post detections, pipeline trying to review) |
| 404 | Session, camera, track or incident not found |
| 409 | Conflict: a session is already running, the session is not running, a camera name is taken, a duplicate incident falls within the cooldown, or evidence was already purged |
| 413 | Evidence image larger than 2 MB |
| 415 | Evidence is not a JPEG |
| 422 | Request body failed validation |
| 503 | Server has no pipeline key configured (`COMPROCTOR_PIPELINE_KEY`) |

### Fixed value lists

| Field | Allowed values |
|---|---|
| `behavior_type` | via `POST /incidents`: `repeated_head_turning`, `sustained_lateral_leaning`. Via `POST /events` (current AI pipeline): `head_left`, `head_right`, `head_behind`, `head_forward_peek`, `lean`, `arm_extended` |
| `review_status` | `Pending`, `Reviewed`, `Dismissed` |
| camera `status` | `online`, `offline` |
| session `status` | `running`, `stopped` |
| `pose_label` (per frame, optional) | `head_left`, `head_right`, `head_behind`, `head_forward_peek`, `arm_extended`, `lean`, `normal` |
| `head_label` (per frame, optional) | `head_left`, `head_right`, `head_behind`, `head_forward_peek`, `normal` |
| `body_label` (per frame, optional) | `lean`, `arm_extended`, `normal` |

---

## 2. Who calls what

| Endpoint group | AI pipeline | Flutter app |
|---|:-:|:-:|
| Auth | service key ✅ | login ✅ |
| Cameras: register, status update | ✅ | read only |
| Sessions: start, stop | – | ✅ |
| Sessions: list, active | ✅ | ✅ |
| Detections (per-frame tracks) | ✅ | – |
| Counts | – | ✅ |
| Incidents: create, extend | ✅ | – |
| Behavior-rule thresholds (`GET /rules`) | ✅ | ✅ |
| Alerts in the pipeline's own format (`POST /events`) | ✅ | – |
| Incidents: list, detail, review, export | – | ✅ |
| Evidence: upload | ✅ | – |
| Evidence: view, purge | – | ✅ |
| WebSocket alerts | – | ✅ |

---

## 3. Authentication ✅

Two kinds of callers:

1. **Professor (Flutter app):** logs in with username and password and gets a
   bearer token (JWT, HS256, valid 8 hours by default).
2. **AI pipeline (same PC):** sends a fixed service key in the header
   `X-API-Key`. It never logs in as a professor.

Every endpoint except `GET /` and `POST /auth/login` needs one of the two.
There is no sign-up endpoint: professor accounts are made on the processing
PC with `python create_user.py <username> "<Full Name>"`. Passwords are stored
as PBKDF2-SHA256 hashes, never in plain text.

Server settings (environment variables on the processing PC):

| Variable | Purpose | Default |
|---|---|---|
| `COMPROCTOR_SECRET_KEY` | signs login tokens | random per start (all logins end on restart) |
| `COMPROCTOR_PIPELINE_KEY` | the pipeline's `X-API-Key` | none: pipeline endpoints answer `503` |
| `COMPROCTOR_TOKEN_TTL` | token lifetime, seconds | `28800` (8 h) |
| `COMPROCTOR_EVIDENCE_DIR` | protected image folder | `./evidence_store` |
| `COMPROCTOR_EVIDENCE_RETENTION_DAYS` | days to keep images after a session ends | `30` |
| `COMPROCTOR_CAMERA_TIMEOUT_SECONDS` | camera watchdog: silence before a camera is marked `offline` (`0` = off) | `15` |
| `COMPROCTOR_WATCHDOG_INTERVAL` | seconds between watchdog checks | `5` |
| `COMPROCTOR_RULE_MIN_TURN_SECONDS` | how long one head turn must last | `1.0` |
| `COMPROCTOR_RULE_TURN_REPETITIONS` | turns needed for repeated head turning | `3` |
| `COMPROCTOR_RULE_TURN_WINDOW_SECONDS` | ...within this many seconds | `60` |
| `COMPROCTOR_RULE_MIN_LEAN_SECONDS` | continuous lean needed | `5.0` |
| `COMPROCTOR_RULE_GAP_TOLERANCE_SECONDS` | longest missing stretch that does not break a turn or lean | `0.5` |
| `COMPROCTOR_CROSS_CAMERA_MERGE_SECONDS` | overlapping cameras: same seat and behavior this close in time is one alert (`0` = off) | `10` |

### `POST /auth/login` ✅

```json
// request
{ "username": "prof.santos", "password": "••••••••" }

// 200 response
{
  "access_token": "eyJhbGciOi...",
  "token_type": "bearer",
  "expires_in": 28800,
  "user": { "id": 1, "username": "prof.santos", "full_name": "Prof. Santos" }
}
```

`401` with the same message for a wrong username or a wrong password. Every
app request afterwards sends `Authorization: Bearer <access_token>`. When any
request returns `401`, the app should go back to the login screen.

### `GET /auth/me` ✅

Returns the `user` object above. The app uses it to check whether a saved
token is still valid when it opens.

---

## 4. Cameras

### `GET /cameras` ✅

```json
[
  { "id": 1, "camera_name": "Camera A", "status": "online",  "last_seen": "2026-12-06T08:01:13Z",
    "last_frame_at": "2026-12-06T08:01:13Z" },
  { "id": 2, "camera_name": "Camera B", "status": "offline", "last_seen": "2026-12-06T07:59:40Z",
    "last_frame_at": "2026-12-06T07:59:21Z" }
]
```

- `last_seen`: when the backend last heard from the camera (frames, status
  reports, registration).
- `last_frame_at`: when the backend last received a frame batch
  (`POST /detections`) from it, or `null` if never. Status reports do not move
  it. While a session runs it advances about 5 times per second; if it stops
  advancing, the camera's frames have stopped, even before the watchdog marks
  the camera `offline` (section 4, after 15 s). The app can poll
  `GET /cameras` to show this; the WebSocket only sends `camera.status` when
  `status` changes.

### `POST /cameras` ✅ (pipeline, at startup)

```json
// request
{ "camera_name": "Camera A", "status": "online" }
```

`201` returns the camera object. `409` if the name is already registered; the
pipeline should then call `GET /cameras` and reuse the existing `id`.

### `PUT /cameras/{camera_id}/status` ✅ (pipeline)

```json
{ "status": "offline" }
```

Send this when a capture worker loses its feed, and `online` when it
reconnects. `last_seen` is updated on every change. Any `POST /detections` for
a camera also marks it `online`.

### Camera watchdog ✅

While a session is running, the backend marks a camera `offline` by itself
if it has had no heartbeat from it (no detections, no status update) for 15 s,
and pushes `camera.status` to the app. This covers a crashed pipeline or a
lost feed that was never reported. `last_seen` keeps the time the camera was
last heard from, so the app can show "offline since …". The camera goes back
`online` with its next detections. The 15 s count from the session start at
the earliest, so cameras are not flagged while the pipeline is starting.
Alerts sent to `POST /events` are **not** a heartbeat. A camera that has only
ever sent alerts is not watched, because silence there just means nobody
misbehaved; its status stays as it is.

---

## 5. Monitoring sessions

Only one session can be `running` at a time.

### `POST /sessions/start` ✅ (app)

```json
// request
{ "session_name": "IT 3A – Midterm Exam" }

// 201 response
{ "id": 7, "session_name": "IT 3A – Midterm Exam", "status": "running",
  "started_at": "2026-12-06T08:00:00Z", "ended_at": null, "started_by": 1 }
```

`409` if a session is already running.

### `POST /sessions/{session_id}/stop` ✅ (app)

Returns the session with `status: "stopped"` and `ended_at` set. `409` if it
is not running.

### `GET /sessions` ✅

List of session objects, oldest first.

### `GET /sessions/active` ✅

Returns the running session or `404`. The pipeline polls this to know which
`session_id` to send detections to, and whether to stop sending.

---

## 6. Detections (per-frame tracking data) ✅

### `POST /detections` (pipeline)

One request = **all tracked people in one frame from one camera**. The
session must be `running` (`409` otherwise).

```json
{
  "session_id": 7,
  "camera_id": 1,
  "frame_ts": "2026-12-06T08:01:13.250Z",
  "tracks": [
    {
      "track_id": 4,
      "bbox": { "x1": 312, "y1": 120, "x2": 401, "y2": 330 },
      "person_confidence": 0.91,
      "head_label": "head_left",
      "body_label": "lean",
      "head_yaw": -38.5,
      "torso_tilt": 4.0,
      "seat_id": "R3-C4"
    }
  ]
}
```

| Field | Rule |
|---|---|
| `tracks` | 0 to 200 items, no duplicate `track_id` in one frame |
| `bbox` | pixels, `x2 > x1`, `y2 > y1` |
| `person_confidence` | optional; 0 to 1, YOLO person score only. Also accepted under the name `score` (what `model/src/backend_client.py` sends). Not used by the rules or counts, and never shown in incidents |
| `head_label`, `body_label` | optional; the pipeline's two classifiers, sent as they are. A student can turn and lean in the same frame, and both rules see it |
| `pose_label` | optional; one label instead of `head_label`/`body_label` (used by `simulate_pipeline.py`). Sending both styles in one track → `422` |
| labels, `head_yaw`, `torso_tilt` | `null` means "not reliable", never "suspicious". Yaw −180…180°, tilt −90…90°. An unknown label → `422` for the whole batch |
| `seat_id` | optional; seat from this camera's seat map (`R3-C4`) |

```json
// 201 response
{ "received": 1, "new_tracks": 0,
  "incidents": [
    { "incident_id": 12, "track_id": 4,
      "behavior_type": "repeated_head_turning", "action": "created",
      "merged_into": null }
  ] }
```

`merged_into` is the other camera's incident when this one is the same
alert (section 8a). Upload the evidence for every `"created"` one anyway:
each camera keeps its own image.

`incidents` lists what the behavior rules (section 6a) created or extended
from this batch; it is usually empty. For each `"created"` one, the pipeline
uploads the current frame with `POST /incidents/{id}/evidence`.

**Rate: about 5 batches per second per camera** (every frame is not needed).
The rules measure time between labels: with the default 0.5 s gap tolerance,
batches more than 0.5 s apart break every head turn, so 1–2 per second is not
enough. If the pipeline cannot keep up, raise
`COMPROCTOR_RULE_GAP_TOLERANCE_SECONDS` instead.

**Send a batch even when nobody is detected** (`"tracks": []`): it is the
camera's heartbeat. A camera with no batch for 15 s is marked `offline` by
the watchdog (section 4).

---

## 6a. Behavior rules (run by the server) ✅

The server feeds every label (`head_label` and `body_label`, or `pose_label`) to the temporal rules in
`backend/behavior_rules.py`, one rolling state per session, camera and
student (`track_id`). The same `track_id` on two cameras is never combined.
A rule hit becomes an incident (`Pending`), or extends the open one if the
same student repeats the same behavior within the 30 s cooldown.

| Behavior (`behavior_type`) | Rule (defaults) |
|---|---|
| `repeated_head_turning` | a **turn** is `head_left`, `head_right` or `head_behind` held for **≥ 1 s**; **3 turns within 60 s** make an incident. Quick glances (< 1 s) and one long turn do not |
| `sustained_lateral_leaning` | `lean` held continuously for **≥ 5 s** |

- Short gaps (≤ 0.5 s of missing or other labels) do not break a turn or lean.
- `null` labels are "no reliable data" and never count as suspicious.
- A batch older than one already received for that student is skipped.
- Stopping the session clears the rule state.
- All numbers are first drafts, to be calibrated with labeled test videos and
  normal-movement controls (Weeks 13–14). They can be changed with the
  `COMPROCTOR_RULE_*` settings (section 3) without editing code.

### `GET /rules` ✅ (pipeline or app)

The thresholds in use right now:

```json
{ "turn_labels": ["head_behind", "head_left", "head_right"],
  "min_turn_seconds": 1.0, "turn_repetitions": 3, "turn_window_seconds": 60.0,
  "lean_label": "lean", "min_lean_seconds": 5.0,
  "gap_tolerance_seconds": 0.5, "incident_cooldown_seconds": 30.0,
  "cross_camera_merge_seconds": 10.0 }
```

---

## 7. Per-camera counts ✅ (app)

### `GET /sessions/{session_id}/counts?window_seconds=5`

```json
[
  { "session_id": 7, "camera_id": 1, "camera_name": "Camera A",
    "active_tracks": 18, "total_tracks_seen": 23, "window_seconds": 5,
    "note": "Per-camera count only. Not a unique classroom count; cameras are never merged." },
  { "session_id": 7, "camera_id": 2, "camera_name": "Camera B",
    "active_tracks": 15, "total_tracks_seen": 19, "window_seconds": 5,
    "note": "Per-camera count only. Not a unique classroom count; cameras are never merged." }
]
```

- `active_tracks`: people seen in the last `window_seconds` (1–3600, default 5).
- `total_tracks_seen`: tracker IDs created this session. This can be higher
  than the real number of people because IDs change after occlusion.
- The app must show these **per camera** and must not add them together.

`GET /sessions/{session_id}/cameras/{camera_id}/counts` returns one object.

---

## 8. Incidents (possible risk behavior)

### Incident object

```json
{
  "id": 42,
  "session_id": 7,
  "camera_id": 1,
  "camera_name": "Camera A",
  "track_id": 4,
  "seat_id": "R3-C4",
  "behavior_type": "repeated_head_turning",
  "start_ts": "2026-12-06T08:01:10Z",
  "end_ts": "2026-12-06T08:01:19Z",
  "review_status": "Pending",
  "reviewed_at": null,
  "reviewed_by": null,
  "review_note": null,
  "evidence_path": "session7/camera1/track4_repeated_head_turning_1796457670.jpg",
  "has_evidence": true,
  "evidence_deleted_at": null,
  "merged_into": null,
  "also_seen_by": [
    { "incident_id": 43, "camera_id": 2, "camera_name": "Camera B",
      "track_id": 9, "has_evidence": true }
  ]
}
```

`merged_into` and `also_seen_by` are for overlapping cameras (section 8a).
For an incident only one camera saw, they are `null` and `[]`.

`evidence_path` is a path **relative to protected evidence storage**. The app
must not build a URL from it. If `has_evidence` is `true`, it loads the image
from `GET /incidents/{id}/evidence` (section 9).

`seat_id` is the seat from that camera's seat map (`R<row>-C<column>`), or
`null` when the camera has no seat map or the student is outside it.

### `POST /incidents` ✅ (pipeline)

```json
{
  "session_id": 7,
  "camera_id": 1,
  "track_id": 4,
  "seat_id": "R3-C4",
  "behavior_type": "repeated_head_turning",
  "start_ts": "2026-12-06T08:01:10Z",
  "end_ts": null,
  "evidence_path": null
}
```

New incidents always start as `Pending`. Rules:

- The session must be running (`409`), and the camera and track must exist
  (`404`).
- **Duplicate guard:** if the same session, camera, track and behavior already
  has an incident that ended less than **30 s** before this `start_ts`, the
  backend returns `409`:

  ```json
  { "detail": { "message": "Duplicate incident within cooldown. Extend the existing incident instead.",
                "existing_incident_id": 41 } }
  ```

  The pipeline should then call `PUT /incidents/41/extend`.

### `PUT /incidents/{incident_id}/extend` ✅ (pipeline)

```json
{ "end_ts": "2026-12-06T08:01:25Z" }
```

Moves `end_ts` later while the behavior continues. It never moves it earlier.

### `GET /incidents` ✅ (app)

Optional filters: `session_id`, `camera_id`,
`review_status=Pending|Reviewed|Dismissed`. Newest first.

One row per **alert**: records merged into another camera's incident
(section 8a) are left out; they are in that incident's `also_seen_by`.
`include_merged=true` lists every record.

### `GET /incidents/{incident_id}` ✅ (app)

A single incident object, or `404`.

### `PUT /incidents/{incident_id}/review` ✅ (app)

```json
{ "review_status": "Dismissed", "review_note": "Student was stretching." }
```

`review_status` is `Reviewed`, `Dismissed` or `Pending` (any other value →
`422`). For `Reviewed` and `Dismissed`, `reviewed_at` is set to now and
`reviewed_by` to the logged-in professor's user ID.

`Pending` **undoes** an earlier decision: `reviewed_at` and `reviewed_by`
become `null` and the incident appears under `review_status=Pending` again.
The note is kept unless the same request changes it.

For an overlapping-camera alert (section 8a), the review is applied to
**every camera's record** of it, whichever `incident_id` is sent.

`review_note` is optional, the professor's own text (at most 2000
characters, spaces at the ends removed):

| Sent | Result |
|---|---|
| field left out | the saved note is kept |
| text | saved as the note |
| `""`, only spaces, or `null` | the note is cleared (`null`) |

### `GET /incidents/export` ✅ (app)

Same filters as the list. Returns `text/csv` as
`comproctor_incidents.csv` with the columns: Incident ID, Session ID,
Camera ID, Camera Name, Track ID (temporary), Seat ID, Behavior Type, Start, End,
Review Status, Reviewed At, Evidence Path, Review Note, Merged Into.

The export lists **every** camera's record, so no evidence is left out of a
report. Rows with a number in **Merged Into** are the same alert as that
incident.

---

## 8a. Overlapping cameras: one alert ✅

Two cameras can see the same student. Each pipeline reports the behavior,
so the server would make two incidents for one moment. Instead, the second
record is attached to the first (`backend/cross_camera.py`).

They are the **same alert** when all of these hold:

| Condition | Why |
|---|---|
| same monitoring session and same `behavior_type` | |
| same `seat_id`, and it is not `null` | the seat is the only link between two cameras; no seat → never merged |
| **different** cameras | two students on one camera are never merged |
| times overlap, allowing 10 s of difference (`COMPROCTOR_CROSS_CAMERA_MERGE_SECONDS`) | the two pipelines do not fire at exactly the same instant |

What happens:

- The first incident is the **primary**. The other gets `merged_into` = the
  primary's `id` and is listed in the primary's `also_seen_by`.
- **Nothing is deleted.** Each camera's record keeps its own track, times
  and evidence image (`GET /incidents/{its id}/evidence`).
- `GET /incidents` shows only the primary (one row per alert).
- The WebSocket sends `incident.created` once, for the primary. When another
  camera's copy arrives, changes or gets its image, the app gets
  `incident.updated` **for the primary** (with the new `also_seen_by`).
- The primary's `end_ts` is the latest end of all cameras.
- A review is applied to every record of the alert. A copy that arrives
  after the professor already reviewed the alert takes the same decision.

⚠️ **Seat maps must use one numbering for the whole room**: the same
physical seat must be, for example, `R2-C3` on both cameras. Calibrate each
camera's `seat_map.corners` (`model/configs/`) with that in mind. If the
numbering differs, two different students could be shown as one alert.
Set `COMPROCTOR_CROSS_CAMERA_MERGE_SECONDS=0` to turn merging off.

## 9. Evidence images ✅

Images are stored as files on the processing PC, outside any public folder.
The database stores only the relative path.

### `POST /incidents/{incident_id}/evidence` ✅ (pipeline)

`multipart/form-data` with field `file` (JPEG, max 2 MB). The backend saves it
as `evidence/session<s>/camera<c>/track<t>_<behavior>_<unix_start>.jpg` (same naming as `make_evidence_path` in `backend/event_manager.py`), records it, and returns
the incident object with `has_evidence: true`. If the incident was created
with an `evidence_path`, that path is reused. The file is checked to be a
real JPEG (`415` otherwise) and at most 2 MB (`413`). Uploading again replaces
the image. `409` if the evidence was already purged.

### `GET /incidents/{incident_id}/evidence` ✅ (app)

Requires a professor token (the pipeline key gets `403`). Returns
`image/jpeg` with `Cache-Control: no-store`. `404` if there is no image or it
has been deleted under the retention policy. There is no public `/evidence`
folder.

### Retention ✅

Images are kept for `COMPROCTOR_EVIDENCE_RETENTION_DAYS` (default 30, final
value to be set with the adviser) after the session ends. Then the file is
deleted and `evidence_deleted_at` is set; the incident record itself is kept
for the report. The purge runs every time the server starts, and on demand:

### `POST /evidence/purge` ✅ (app)

```json
{ "deleted": 3, "retention_days": 30 }
```

---

## 10. Real-time alerts — WebSocket ✅

### `WS /ws/alerts?token=<access_token>`

Professor token only. The token can also be sent as an
`Authorization: Bearer <access_token>` header if the WebSocket library allows
headers. A missing, invalid or expired token (or only the pipeline key) is
refused during the handshake (HTTP 403 / close code `1008`): the app should
then go back to the login screen. At most 20 phones can be connected; the
21st is closed with code `1013` ("try again later").

The server sends JSON messages. The app does not need to send anything;
anything it sends is ignored.

```json
{ "type": "incident.created", "data": { /* incident object */ } }
{ "type": "incident.updated", "data": { /* incident object */ } }
{ "type": "camera.status",    "data": { "id": 2, "camera_name": "Camera B", "status": "offline", "last_seen": "..." } }
{ "type": "session.status",   "data": { /* session object */ } }
{ "type": "ping",             "data": { "server_time": "2026-12-06T08:01:30Z" } }
```

`data` has exactly the same shape as the REST responses (incident object in
section 8, camera in section 4, session in section 5), so the app can reuse
its models.

| Message | Sent when |
|---|---|
| `ping` | right after connecting, then every 15 s with no other traffic |
| `incident.created` | the pipeline creates an incident (always `Pending`) |
| `incident.updated` | the incident's end time moves later, its evidence image is uploaded (`has_evidence` becomes `true`), a professor reviews it, or another camera's record of the same alert arrives or changes (section 8a; `data` is the primary) |
| `camera.status` | a camera is registered, or its status really changes (`offline` → `online` on the first detections, the pipeline reports it `offline`, or the watchdog marks it `offline` after 15 s of silence) |
| `session.status` | a session is started or stopped |

Nothing is sent for rejected requests (e.g. a duplicate incident) or for
updates that change nothing.

App behavior (Flutter side):

- If nothing arrives for 30 s, show an **Offline / Disconnected** banner and
  reconnect with back-off (1 s, 2 s, 4 s … up to 30 s).
- After every (re)connect, call `GET /incidents?session_id=…` and
  `GET /cameras` to catch up. The WebSocket is only a fast signal; the
  database is the source of truth, so nothing is lost during a network drop.
- Several phones can be connected at once; each gets every message.

---

## 11. Sequence: from camera to professor review

1. App: `POST /sessions/start` → gets `session_id`.
2. Pipeline: `GET /sessions/active` → sends `POST /detections` about 5 times
   per second per camera, with each student's `head_label`/`body_label` (and `seat_id`).
3. Server's behavior rules (section 6a) decide that a temporal rule is met →
   incident saved as `Pending` → WebSocket `incident.created` to the app. The
   `/detections` reply names the incident.
4. Pipeline uploads the frame: `POST /incidents/{id}/evidence` → WebSocket
   `incident.updated` (`has_evidence: true`).
5. Behavior continues → the server extends the same incident.
6. Professor opens it: `GET /incidents/{id}` and `GET /incidents/{id}/evidence`
   → `PUT /incidents/{id}/review` with `Reviewed` or `Dismissed`.
7. App: `POST /sessions/{id}/stop` → `GET /incidents/export`.

---

## 12. Alerts in the AI pipeline's own format — `POST /events` ✅

The pipeline in `model/` (`src/pipeline.py`, `src/events.py`) already posts one
JSON object per alert to `config["api"]["url"]`
(`http://localhost:8000/events`). The backend accepts that payload as it is,
so the pipeline does not have to change its format.

```json
// request (exactly what Pipeline._make_event builds)
{
  "event_id": "3f1c2a9e-...",
  "timestamp": "2026-12-18T14:03:07",
  "video_time_s": 12.5,
  "camera_id": "CAM01",
  "track_id": 3,
  "seat_id": "R3-C4",
  "category": "head",
  "behavior": "head_left",
  "confidence": 0.873,
  "evidence_path": "evidence\\20261218_140307_123456_id3_head_left.jpg",
  "clip_path": "evidence\\20261218_140307_123456_id3_head_left.mp4"
}

// 200 response
{ "ok": true, "action": "created", "incident_id": 12,
  "session_id": 7, "camera_id": 1, "has_evidence": true }
```

How each field is used:

| Pipeline field | Backend |
|---|---|
| `camera_id` (`"CAM01"`) | camera **name**; registered automatically on its first alert |
| (no session field) | the running monitoring session. None running → `409` |
| `track_id` | per-camera track in that session (created if new) |
| `behavior` | the incident's `behavior_type`, kept as the pipeline's label |
| `timestamp` | no timezone = this PC's local time (pipeline and backend run on the same PC), stored as UTC |
| `evidence_path` | the JPEG is **copied** into protected storage. Only the file name is used, looked up in `model/evidence/` (`COMPROCTOR_PIPELINE_EVIDENCE_DIR`), so no other file can be read |
| `event_id` | stored; posting the same event again returns `action: "duplicate"` and makes no second incident |
| `category`, `video_time_s` | accepted, not stored |
| `seat_id` | stored on the incident (`R3-C4`, or `null`). If the first alert had none, a later alert of the same incident fills it in |
| `confidence` | accepted, **ignored** (must not look like a probability of cheating) |
| `clip_path` | accepted, not used (evidence is a single JPEG) |

Rules:

- Needs the pipeline key in `X-API-Key` (`401` without it). This is the one
  change the pipeline needs: add the header in `src/events.py`.
- Same camera, same student (`track_id`), same `behavior` within 30 s of the
  open incident → that incident is **extended** (`action: "extended"`)
  instead of creating a new one.
- `behavior: "normal"` or an unknown label → `422`.
- The app gets `incident.created` / `incident.updated` (and `camera.status`
  for a new camera) over the WebSocket, as with `POST /incidents`.

Limits of this route compared with `/detections` + `/incidents`:

- The backend only learns about a student when they trigger an alert, so
  per-camera counts include only alerted students.
- Alerts are not a heartbeat, so the camera watchdog does not watch these
  cameras (section 4).
- `behavior` is a single-label alert from the pipeline's majority vote
  (e.g. `head_left` for most of 20 frames). It is not yet the adviser's
  "repeated head turning" (several turns within a time window) or
  "sustained lateral leaning" definitions. Those rules run on
  `POST /detections` (section 6a), so sending `/detections` gives the
  adviser's measurable behaviors.
- `arm_extended` and `head_forward_peek` are outside the two behaviors in the
  approved scope; confirm with the adviser before reporting them.

---

## 13. Open items to agree on as a team

1. Final `behavior_type` names (must match the pipeline exactly).
2. How often the pipeline sends `/detections`: about 5 per second per camera (section 6), to be checked on the processing PC with two cameras.
3. Evidence retention period (default is 30 days for now), and who besides the professor may view images.
4. Whether short evidence clips are needed or a single image is enough.
5. Token lifetime (proposed: 8 hours, about one exam day).
6. Camera watchdog timeout: 15 s for now; adjust after the two-camera
   benchmark shows the real frame rate.
7. Which alert labels count as incidents (`arm_extended`,
   `head_forward_peek`?). With `/detections`, only the two rule-based
   behaviors in section 6a become incidents; decide whether `POST /events`
   alerts are still needed once the pipeline sends `/detections`.
8. What head angle each label means (`head_left` = at least how many
   degrees?), using `model/calibration_angles.csv`, so the turn rule can be
   stated in degrees for the adviser.
