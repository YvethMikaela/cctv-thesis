# ComProctor — ERD / Database Schema (Draft v0.5)

Database: **SQLite** (single processing PC), accessed with SQLAlchemy.
Evidence **images are files**, not database rows. The database stores only the
relative path to each file.

Status legend: ✅ table/column exists in `backend/models.py`

An existing `comproctor.db` from before v0.2 is upgraded automatically on
server start (the new columns are added; no data is lost).

## Diagram

```mermaid
erDiagram
    USERS ||--o{ INCIDENTS : "reviews"
    MONITORING_SESSIONS ||--o{ TRACKS : "has"
    MONITORING_SESSIONS ||--o{ INCIDENTS : "has"
    CAMERA_STATUS ||--o{ TRACKS : "sees"
    CAMERA_STATUS ||--o{ INCIDENTS : "source of"
    TRACKS ||--o{ INCIDENTS : "flagged as"
    INCIDENTS |o--o{ INCIDENTS : "same alert, other camera"

    USERS {
        int id PK
        string username UK
        string password_hash
        string full_name
        string role "professor"
        bool is_active
        datetime created_at
    }

    MONITORING_SESSIONS {
        int id PK
        string session_name
        string status "running | stopped"
        datetime started_at
        datetime ended_at
        int started_by FK "users.id"
    }

    CAMERA_STATUS {
        int id PK
        string camera_name UK
        string status "online | offline"
        datetime last_seen
        datetime last_heartbeat
        datetime last_frame_at
    }

    TRACKS {
        int id PK
        int session_id FK
        int camera_id FK
        int track_id "temporary, per camera"
        datetime first_seen
        datetime last_seen
        json last_bbox
        float last_person_confidence "YOLO person score only"
        string last_pose_label
        float last_head_yaw
        float last_torso_tilt
        string last_seat_id
    }

    INCIDENTS {
        int id PK
        int session_id FK
        int camera_id FK
        int track_id "matches tracks(session, camera, track_id)"
        string seat_id "R3-C4, from that camera's seat map"
        string behavior_type
        datetime start_ts
        datetime end_ts
        string review_status "Pending | Reviewed | Dismissed"
        datetime reviewed_at
        int reviewed_by FK "users.id"
        text review_note
        string evidence_path "relative path in protected storage"
        bool evidence_uploaded
        datetime evidence_deleted_at "retention purge"
        string external_id UK "pipeline event_id"
        int merged_into FK "incidents.id, overlapping cameras"
    }
```

## Tables

### `users` ✅ — professor accounts
| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| username | TEXT UNIQUE NOT NULL | |
| password_hash | TEXT NOT NULL | PBKDF2-SHA256 with random salt, never the plain password |
| full_name | TEXT | |
| role | TEXT NOT NULL | `professor` (only role for now) |
| is_active | BOOLEAN NOT NULL | `false` blocks login and existing tokens |
| created_at | DATETIME | UTC |

### `monitoring_sessions` ✅
| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| session_name | TEXT NOT NULL | e.g. "IT 3A – Midterm Exam" |
| status | TEXT NOT NULL | `running` / `stopped`; only one `running` at a time (enforced in the API) |
| started_at | DATETIME | UTC |
| ended_at | DATETIME | UTC, null while running |
| started_by | INTEGER FK → users.id | who pressed Start |

No exam timer: a session is only started and stopped.

### `camera_status` ✅
| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| camera_name | TEXT UNIQUE NOT NULL | "Camera A", "Camera B" |
| status | TEXT NOT NULL | `online` / `offline` |
| last_seen | DATETIME | last time anything arrived from this camera (status, detections or an alert) |
| last_heartbeat | DATETIME | last detections or status report; alerts do not count. The watchdog only watches cameras that have one |
| last_frame_at | DATETIME | last frame batch (`POST /detections`); status reports do not change it |

### `tracks` ✅ — temporary per-camera tracker IDs
| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | |
| session_id | INTEGER FK → monitoring_sessions.id | |
| camera_id | INTEGER FK → camera_status.id | |
| track_id | INTEGER NOT NULL | from ByteTrack, **unique only within (session, camera)** |
| first_seen / last_seen | DATETIME | UTC |
| last_bbox | JSON | `{x1, y1, x2, y2}` in pixels |
| last_person_confidence | REAL | YOLO person-detection score only |
| last_pose_label | TEXT | latest per-frame label(s), e.g. `head_left` or `head_left+lean`; may be null |
| last_head_yaw | REAL | degrees, may be null |
| last_torso_tilt | REAL | degrees, may be null |
| last_seat_id | TEXT | latest seat from this camera's seat map, may be null |

Constraint: `UNIQUE (session_id, camera_id, track_id)`. The same `track_id`
on two cameras is two separate rows: there is **no cross-camera identity
matching**. Per-camera counts are computed from this table.

### `incidents` ✅ — possible risk behavior events
| Column | Type | Notes |
|---|---|---|
| id | INTEGER PK | the unique incident ID |
| session_id | INTEGER FK → monitoring_sessions.id | |
| camera_id | INTEGER FK → camera_status.id | |
| track_id | INTEGER | logical link to `tracks` through (session_id, camera_id, track_id) |
| seat_id | TEXT | seat from that camera's seat map, e.g. `R3-C4`; null if none |
| behavior_type | TEXT NOT NULL | `repeated_head_turning` / `sustained_lateral_leaning`, or the pipeline's alert label from `POST /events` (`head_left`, `lean`, …) |
| start_ts / end_ts | DATETIME | event start and end; `end_ts` grows while the behavior continues |
| review_status | TEXT NOT NULL | CHECK in (`Pending`, `Reviewed`, `Dismissed`), default `Pending` |
| reviewed_at | DATETIME | set when the professor reviews |
| reviewed_by | INTEGER FK → users.id | which professor reviewed |
| review_note | TEXT | professor's note on the review, ≤ 2000 characters, may be null |
| evidence_path | TEXT | relative path, e.g. `session7/camera1/track4_repeated_head_turning_1796457670.jpg` |
| evidence_uploaded | BOOLEAN NOT NULL | `true` once the image file is actually stored |
| evidence_deleted_at | DATETIME | set when the image is removed under the retention policy |
| external_id | TEXT UNIQUE | `event_id` from the AI pipeline; stops a repeated post from making a second incident |
| merged_into | INTEGER FK → incidents.id | set when another camera already reported the same alert (same seat, behavior and moment); null for the alert the app shows |

No confidence or "cheating score" column, on purpose: an incident means a
temporal rule was met and the professor must review it.

## Design decisions (for the adviser's comments)

| Adviser comment | How the schema handles it |
|---|---|
| ERD for sessions, cameras, incidents, evidence, review status | Tables above; evidence is a file path on `incidents` |
| Separate incident metadata from image files | Images live in protected local storage; DB holds only the relative path |
| Independent tracking IDs per camera | `tracks` unique per (session, camera, track_id) |
| Per-camera count, not a unique classroom count | Counts are queried per `camera_id` and never summed |
| Possible risk behavior, professor decides | `review_status` defaults to `Pending`; only the app can set `Reviewed`/`Dismissed` |
| No exam timer | No timer columns anywhere |
| Seat mapping kept (team decision) | `incidents.seat_id` from each camera's own seat map |
| Overlapping cameras (team decision) | `incidents.merged_into`: another camera's record of the same alert (same seat, behavior and moment) points to the first one; both records and images are kept |
| Duplicate alerts / event start-end | One row per continuous event: `start_ts`/`end_ts`, a 30 s cooldown check before inserting |
| Retention and deletion | `evidence_deleted_at` records when an image was purged; the incident row is kept |
| Limited access to images | Only a logged-in professor can fetch an image; `reviewed_by` records who reviewed |
