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
