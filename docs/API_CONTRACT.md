# ComProctor — API Contract (Draft v0.1)

Owner: Backend (Member 2) · Consumers: AI pipeline (Member 1), Flutter app (Member 3)

This is the agreed format for every request and response between the AI
pipeline, the FastAPI backend and the Flutter mobile app. The Flutter app can
be built against the sample payloads here before the AI pipeline is finished.

Scope reminders (from the adviser's review):

- Output is a **possible risk behavior**, never a confirmation of cheating.
  The professor decides: `Pending` → `Reviewed` or `Dismissed`.
- **No seat mapping, no seat IDs, no exam timer.** Control flow is only
  start/stop of a monitoring session.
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
| 401 | 🟡 Missing or invalid token |
| 403 | 🟡 Token valid but wrong role (e.g. app trying to post detections) |
| 404 | Session, camera, track or incident not found |
| 409 | Conflict: a session is already running, the session is not running, a camera name is taken, or a duplicate incident falls within the cooldown |
| 422 | Request body failed validation |

### Fixed value lists

| Field | Allowed values |
|---|---|
| `behavior_type` | `repeated_head_turning`, `sustained_lateral_leaning` |
| `review_status` | `Pending`, `Reviewed`, `Dismissed` |
| camera `status` | `online`, `offline` |
| session `status` | `running`, `stopped` |
| `pose_label` (per frame, optional) | `head_left`, `head_right`, `head_behind`, `head_forward_peek`, `arm_extended`, `lean`, `normal` |

---

## 2. Who calls what

| Endpoint group | AI pipeline | Flutter app |
|---|:-:|:-:|
| Auth | service key 🟡 | login 🟡 |
| Cameras: register, status update | ✅ | read only |
| Sessions: start, stop | – | ✅ |
| Detections (per-frame tracks) | ✅ | – |
| Counts | – | ✅ |
| Incidents: create, extend | ✅ | – |
| Incidents: list, detail, review, export | – | ✅ |
| Evidence: upload | 🟡 | – |
| Evidence: view | – | 🟡 |
| WebSocket alerts | – | 🟡 |

---

## 3. Authentication 🟡

Two kinds of callers:

1. **Professor (Flutter app):** logs in with username and password and gets a
   bearer token.
2. **AI pipeline (same PC):** sends a fixed service key in the header
   `X-API-Key`. It never logs in as a professor.

### `POST /auth/login` 🟡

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

`401` for a wrong username or password. Every app request afterwards sends
`Authorization: Bearer <access_token>`.

### `GET /auth/me` 🟡

Returns the `user` object above. The app uses it to check whether a saved
token is still valid when it opens.

---

## 4. Cameras

### `GET /cameras` ✅

```json
[
  { "id": 1, "camera_name": "Camera A", "status": "online",  "last_seen": "2026-12-06T08:01:13Z" },
  { "id": 2, "camera_name": "Camera B", "status": "offline", "last_seen": "2026-12-06T07:59:40Z" }
]
```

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

---

## 5. Monitoring sessions

Only one session can be `running` at a time.

### `POST /sessions/start` ✅ (app)

```json
// request
{ "session_name": "IT 3A – Midterm Exam" }

// 201 response
{ "id": 7, "session_name": "IT 3A – Midterm Exam", "status": "running",
  "started_at": "2026-12-06T08:00:00Z", "ended_at": null }
```

`409` if a session is already running.

### `POST /sessions/{session_id}/stop` ✅ (app)

Returns the session with `status: "stopped"` and `ended_at` set. `409` if it
is not running.

### `GET /sessions` ✅

List of session objects, oldest first.

### `GET /sessions/active` 🟡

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
      "pose_label": "head_left",
      "head_yaw": -38.5,
      "torso_tilt": 4.0
    }
  ]
}
```

| Field | Rule |
|---|---|
| `tracks` | 0 to 200 items, no duplicate `track_id` in one frame |
| `bbox` | pixels, `x2 > x1`, `y2 > y1` |
| `person_confidence` | 0 to 1, YOLO person score only |
| `pose_label`, `head_yaw`, `torso_tilt` | optional; `null` means "not reliable", never "suspicious". Yaw −180…180°, tilt −90…90° |

```json
// 201 response
{ "received": 1, "new_tracks": 1 }
```

Recommended rate: about 1–2 batches per second per camera (not every frame).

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
  "behavior_type": "repeated_head_turning",
  "start_ts": "2026-12-06T08:01:10Z",
  "end_ts": "2026-12-06T08:01:19Z",
  "review_status": "Pending",
  "reviewed_at": null,
  "evidence_path": "session7/camera1/track4_repeated_head_turning_1796457670.jpg"
}
```

`evidence_path` is a path **relative to protected evidence storage**. The app
must not build a URL from it; it uses the evidence endpoint in section 9.

### `POST /incidents` ✅ (pipeline)

```json
{
  "session_id": 7,
  "camera_id": 1,
  "track_id": 4,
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

### `GET /incidents/{incident_id}` ✅ (app)

A single incident object, or `404`.

### `PUT /incidents/{incident_id}/review` ✅ (app)

```json
{ "review_status": "Dismissed" }
```

Only `Reviewed` or `Dismissed` are accepted. `reviewed_at` is set to now.
🟡 With auth in place, `reviewed_by` (user ID) will also be recorded.

### `GET /incidents/export` ✅ (app)

Same filters as the list. Returns `text/csv` as
`comproctor_incidents.csv` with the columns: Incident ID, Session ID,
Camera ID, Camera Name, Track ID (temporary), Behavior Type, Start, End,
Review Status, Reviewed At, Evidence Path.

---

## 9. Evidence images 🟡

Images are stored as files on the processing PC, outside any public folder.
The database stores only the relative path.

### `POST /incidents/{incident_id}/evidence` 🟡 (pipeline)

`multipart/form-data` with field `file` (JPEG, max 2 MB). The backend saves it
as `evidence/session<s>/camera<c>/track<t>_<behavior>_<unix_start>.jpg` (same naming as `make_evidence_path` in `backend/event_manager.py`), records it, and returns
the incident object.

### `GET /incidents/{incident_id}/evidence` 🟡 (app)

Requires a professor token. Returns `image/jpeg`. `404` if there is no image
or it has been deleted under the retention policy.

### Retention 🟡

Evidence is kept for a fixed number of days after the session ends (value to
be set with the adviser), then the file is deleted and `evidence_deleted_at`
is set. The incident record itself is kept for the report.

---

## 10. Real-time alerts — WebSocket 🟡

### `WS /ws/alerts?token=<access_token>`

The server sends JSON messages:

```json
{ "type": "incident.created", "data": { /* incident object */ } }
{ "type": "incident.updated", "data": { /* incident object */ } }
{ "type": "camera.status",    "data": { "id": 2, "camera_name": "Camera B", "status": "offline", "last_seen": "..." } }
{ "type": "session.status",   "data": { /* session object */ } }
{ "type": "ping",             "data": { "server_time": "2026-12-06T08:01:30Z" } }
```

- `ping` every 15 s. If the app gets nothing for 30 s it shows an
  **Offline / Disconnected** banner and reconnects (1 s, 2 s, 4 s … up to 30 s).
- After reconnecting, the app calls `GET /incidents?session_id=…` to fetch
  anything it missed, so no incident is lost during a network drop.

---

## 11. Sequence: from camera to professor review

1. App: `POST /sessions/start` → gets `session_id`.
2. Pipeline: `GET /sessions/active` → starts sending
   `POST /detections` per camera.
3. Pipeline's behavior rules and event manager decide that a temporal rule is
   met → `POST /incidents` (then `POST /incidents/{id}/evidence`).
4. Backend saves it as `Pending` → WebSocket `incident.created` to the app.
5. Behavior continues → pipeline `PUT /incidents/{id}/extend`.
6. Professor opens it: `GET /incidents/{id}` and `GET /incidents/{id}/evidence`
   → `PUT /incidents/{id}/review` with `Reviewed` or `Dismissed`.
7. App: `POST /sessions/{id}/stop` → `GET /incidents/export`.

---

## 12. Integration note for the AI pipeline (`model/`)

`model/src/api.py` is a separate prototype server (`POST /events`,
`PATCH /events/{id}/status`) and still has `seat_id`. With this contract the
pipeline should post to the backend in `backend/` and stop running its own
server. Field mapping:

| `model/` event field | Backend |
|---|---|
| `camera_id` (text, e.g. "cam1") | register once with `POST /cameras`, then use the returned integer `id` |
| `track_id` | `track_id` (the track must have been sent in `/detections` first) |
| `behavior` (`head_left`, `lean`, …) | per-frame → `pose_label` in `/detections`. Incidents use only `repeated_head_turning` or `sustained_lateral_leaning` |
| `timestamp` | `start_ts` |
| `evidence_path` / `clip_path` | upload with `POST /incidents/{id}/evidence` |
| `confidence` | not sent with incidents. The person score goes in `/detections` as `person_confidence` |
| `seat_id` | **remove** (out of scope) |
| `status` | always starts as `Pending` on the backend; only the professor changes it |

---

## 13. Open items to agree on as a team

1. Final `behavior_type` names (must match the pipeline exactly).
2. How often the pipeline sends `/detections` (proposed: 1–2 per second per camera).
3. Evidence retention period, and who besides the professor may view images.
4. Whether short evidence clips are needed or a single image is enough.
5. Token lifetime (proposed: 8 hours, about one exam day).
