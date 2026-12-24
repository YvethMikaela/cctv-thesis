# Backend API changes for the Flutter app

For: Andrei (Member 3) · From: Yveth (Member 2) · Answers `ComProctor_Backend_Requests_for_Yveth.md`

The full API is in [`docs/API_CONTRACT.md`](../docs/API_CONTRACT.md) and the
app guide in [`docs/GUIDE_ANDREI.md`](../docs/GUIDE_ANDREI.md). This file lists
only what changed for your requests. Everything here is on `main`.

**Important:** the backend you read before was the old one on `main`. The
current backend (login, protected evidence, WebSocket, camera watchdog,
server-side behavior rules) was merged on 2026-12-22. Please `git pull` and
use `docs/API_CONTRACT.md` as the reference.

---

## R1. Review note ✅

`PUT /incidents/{incident_id}/review` (professor token)

```json
// request
{ "review_status": "Dismissed", "review_note": "Student was stretching." }

// 200 response: the incident object, now with review_note
{ "id": 42, "review_status": "Dismissed",
  "reviewed_at": "2026-12-22T03:15:09Z", "reviewed_by": 1,
  "review_note": "Student was stretching.", ... }
```

| `review_note` sent | Result |
|---|---|
| field left out | the saved note is kept |
| text (≤ 2000 characters) | saved; spaces at the ends removed |
| `""`, only spaces, or `null` | note cleared (`null`) |
| more than 2000 characters, or not text | `422` |

- `review_note` (string or `null`) is now in **every incident object**:
  `GET /incidents`, `GET /incidents/{id}`, the review reply, and the WebSocket
  `incident.updated` message.
- `reviewed_at` (UTC ISO 8601 with `Z`) was already there and is set on every review.
- CSV export (`GET /incidents/export`) has a new last column, **Review Note**.
- Existing databases get the new column automatically on server start.

## R2. Back to Pending ✅

`PUT /incidents/{incident_id}/review` now also accepts `"Pending"`, so a
professor can undo a decision.

```json
// request
{ "review_status": "Pending" }

// 200 response
{ "id": 42, "review_status": "Pending",
  "reviewed_at": null, "reviewed_by": null,
  "review_note": "Student was stretching.", ... }
```

- Setting `Pending` clears `reviewed_at` and `reviewed_by`.
- **The note is kept** (your question 3). The professor's earlier reasoning is
  not lost; send `"review_note": ""` in the same request to clear it too.
- Accepted values are exactly `Pending`, `Reviewed`, `Dismissed`. Anything
  else (`"pending"`, `""`, `null`, …) → `422`.
- The app gets `incident.updated` over the WebSocket, as for any review.

## R3. Score ✅ (done differently, please read)

The `score` that `model/src/backend_client.py` sends is **YOLO's person
confidence** ("how sure the detector is that this box is a person"), set in
`model/src/pose.py`. It is not a behavior score. The backend now accepts it
under that name and stores it as the track's `person_confidence`.

There is **no `behavior_score`** in incidents, on purpose:

- An incident from the behavior rules covers many frames (for example three
  head turns within 60 s), so there is no single classifier confidence for it.
- A number next to an alert reads like "how likely this student cheated",
  which the adviser's rule forbids. `confidence` in `POST /events` alerts is
  also accepted but never stored or shown.

Nothing changes in the app: incident objects have no score field, as before.

## R4. Before / During / After frames ⏸️ (later)

Not done now. Evidence is one JPEG per incident, from
`GET /incidents/{incident_id}/evidence` (professor token, never a public
URL). Several frames need the pipeline to keep frames from before the alert
(`model/src/evidence.py` has a `ClipBuffer` for that), so this needs Loren too.
Please build the detail screen for one image now; if the team still wants
three frames after Week 8, the list will be added as a new field and the
single image will keep working.

## R5. Camera frames ✅

`GET /cameras` (and `camera.status` on the WebSocket) now include
`last_frame_at`:

```json
{ "id": 1, "camera_name": "CAM01", "status": "online",
  "last_seen": "2026-12-22T03:15:09Z", "last_frame_at": "2026-12-22T03:15:09Z" }
```

- `last_frame_at` (UTC ISO 8601 or `null`): the last frame batch received from
  that camera. While a session runs, the pipeline sends about 5 per second,
  so it keeps advancing. Status reports do not move it.
- `status` already goes `offline` on its own after **15 s** without frames
  (camera watchdog), and the app gets `camera.status` over the WebSocket when
  that happens.
- There is no `connection_status` field. Suggested rule for the app while a
  session is running:

  | Condition | Show |
  |---|---|
  | `status` = `online` and `last_frame_at` < 5 s ago | Connected |
  | `status` = `online` and `last_frame_at` ≥ 5 s ago | Reconnecting / frames frozen |
  | `status` = `offline` | Disconnected |

  Compare with the server's clock (the `ping` message has `server_time`)
  rather than the phone's, in case the phone's clock is off.
- Counts stay per camera: `GET /sessions/{session_id}/counts`.

## R6. Login ✅ (already there, with two differences)

- `POST /auth/login` with **`username`** and `password` (not email):

  ```json
  { "username": "prof.santos", "password": "••••••••" }
  ```

  → `{ "access_token", "token_type": "bearer", "expires_in": 28800, "user": {...} }`
- Wrong username or password → **401** `{"detail": "Incorrect username or password."}`.
  A malformed body is `422`; server problems are `5xx`. Only real login
  failures are `401`.
- Every other endpoint except `GET /` needs `Authorization: Bearer <token>`;
  missing, invalid or expired → `401`. `GET /auth/me` checks a saved token.
- Passwords are stored as salted **PBKDF2-SHA256** hashes (200,000 rounds,
  Python standard library). It is a recommended password hash like bcrypt and
  argon2, so no extra package is needed.
- Accounts are made on the processing PC: `python create_user.py <username> "<Full Name>"`.

## R7. WebSocket ✅ (already there, with different names)

| You asked for | The backend has |
|---|---|
| `/ws?token=...` | **`/ws/alerts?token=<access_token>`** |
| `incident.created` | `incident.created` (same shape as `GET /incidents`) |
| `camera.status` | `camera.status` (same shape as `GET /cameras`) |
| `review.updated` | **`incident.updated`**: the whole incident after any change (review, note, end time moved, image arrived) |
| bad token → close code 4401 | refused at the handshake (HTTP 403), or closed with code **1008** |
| – | also `session.status` (session started/stopped) and `ping` every 15 s |

Messages are not replayed after a disconnect; reload by REST after
reconnecting, as you planned. Details: `docs/API_CONTRACT.md` section 10 and
`docs/GUIDE_ANDREI.md` section 4.

## Answers to your questions

1. **"Not started" sessions:** they do not exist. A session is only created by
   `POST /sessions/start`, so it always has `started_at`. When nothing is
   running, `GET /sessions/active` answers `404`; show "No session running".
2. **Starting twice:** the backend refuses with **409** ("A monitoring session
   is already running."). It never stops the old one by itself.
3. **Note when going back to Pending:** kept (see R2).
4. **Score name:** see R3; there is no behavior score.
5. **Evidence:** stored on the processing PC in `evidence_store/` (not a
   public folder), only the relative path is in SQLite. Served only by
   `GET /incidents/{id}/evidence` with a professor token. Deleted
   **30 days after the session ends** (setting
   `COMPROCTOR_EVIDENCE_RETENTION_DAYS`, final number to agree with the
   adviser), on every server start and with `POST /evidence/purge`. The
   incident record stays; `has_evidence` becomes `false` and
   `evidence_deleted_at` is set.
6. **Polling cameras:** polling `GET /cameras` every 5 s is fine (one small
   query). Status changes also arrive at once as `camera.status`.

## Seat mapping

Your list says "no seat mapping". The team decided after the adviser's
review to **keep** seat mapping, so the backend keeps `seat_id` (e.g.
`R3-C4`, or `null`) on incidents, and Loren's pipeline sends it. The seat is
also how two overlapping cameras are recognized as one alert (below).
If this should change, let's decide it together before anyone removes it.
The app can simply show `seat_id` when it is not `null`.

## Lean direction

Agreed: the rule is "sustained lateral leaning" (`behavior_type`
`sustained_lateral_leaning`): a lean held for 5 s or more. The backend does not
say toward whom.

## Overlapping cameras: one alert ✅ (new, team design)

When two cameras see the same student, both used to make an incident. Now the
professor sees **one alert**. Full rules: `docs/API_CONTRACT.md` section 8a.

Same alert = same session, same `behavior_type`, same `seat_id` (not null),
different cameras, at about the same time (within 10 s).

Changes for the app:

- Every incident object has two new fields:

  ```json
  "merged_into": null,
  "also_seen_by": [
    { "incident_id": 43, "camera_id": 2, "camera_name": "Camera B",
      "track_id": 9, "has_evidence": true }
  ]
  ```

  For an incident only one camera saw: `null` and `[]`.
- `GET /incidents` returns **one row per alert** (the primary). The other
  camera's record is in `also_seen_by`. `?include_merged=true` lists every record.
- WebSocket: `incident.created` comes **once**. When the other camera's copy
  arrives, changes or gets its image, you get `incident.updated` for the
  **primary**, with the new `also_seen_by`. So you never get a second card.
- Detail screen: show the primary's image and each `also_seen_by` image
  (`GET /incidents/{incident_id}/evidence` where `has_evidence` is `true`).
- Review: one `PUT /incidents/{id}/review` applies to every camera's record.
- CSV export keeps every record, with a new last column **Merged Into**.
- `GET /rules` has `cross_camera_merge_seconds` (`0` = merging off).
