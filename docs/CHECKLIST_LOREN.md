# Checklist: AI pipeline (`model/`) → backend

For: Loren (Member 1) · From: Yveth (Member 2, backend) · Matches `API_CONTRACT.md` v0.12

The backend accepts what `model/` sends today (`POST /events`). The items below
connect the pipeline to the parts of the system that the adviser asked for:
the **measurable behaviors** (repeated head turning, sustained leaning), the
**camera watchdog**, and the **per-camera counts**.

A working reference for items 1–7 is in
[`docs/backend_client_example.py`](backend_client_example.py). It takes
`Pipeline.process()`'s `detections` **exactly as they are today**. Tested
against the real backend with that format: a student who turned while leaning
produced one `repeated_head_turning` and one `sustained_lateral_leaning`
incident, each with an evidence image. You can copy it into
`model/src/backend_client.py` and change it as needed.

**Shortest path:** item 1, then copy the example and call it from `run.py`
(usage at the top of the file). That covers items 2, 3, 5, 6 and 7.

Priority: **🔴 needed now** · 🟡 needed before the two-camera test · ⚪ cleanup

---

## 🔴 1. Send the pipeline key (`X-API-Key`)

Every backend endpoint except login needs it. Without it, every alert gets
`401`, and right now `src/events.py` hides that because it ignores HTTP
error codes.

```python
# src/events.py
import os
API_KEY = os.environ.get("COMPROCTOR_PIPELINE_KEY", "")

requests.post(url, json=event, headers={"X-API-Key": API_KEY}, timeout=3)
```

Also print the status when it is not 2xx, so a wrong key shows up:

```python
reply = requests.post(...)
if reply.status_code >= 400:
    print(f"[warning] backend said {reply.status_code}: {reply.text[:200]}")
```

The key is whatever is set in `COMPROCTOR_PIPELINE_KEY` on the PC running the
backend. Set the same value in the window that runs `run.py`. **Do not put the
real key in `config.yaml` or commit it.**

✅ Done when: an alert from `run.py` appears in `GET /incidents` in Swagger.

## 🔴 2. Send `POST /detections` about 5 times per second

This is what turns single labels into the adviser's measurable behaviors. The
backend runs the temporal rules (`backend/behavior_rules.py`):

| Behavior | Rule (defaults) |
|---|---|
| `repeated_head_turning` | `head_left` / `head_right` / `head_behind` held ≥ 1 s, **3 times within 60 s** |
| `sustained_lateral_leaning` | `lean` held **≥ 5 s** continuously |

The rules measure time between batches, so **about 5 per second per camera** is
needed. At fewer than 2 per second, every turn is broken by the 0.5 s gap
tolerance. You do not need to send every frame; the example's `submit()`
limits itself to 5 per second.

One batch = all students in one frame of one camera:

```json
{
  "session_id": 7,
  "camera_id": 1,
  "frame_ts": "2026-12-18T06:03:07.250Z",
  "tracks": [
    { "track_id": 3,
      "bbox": {"x1": 100, "y1": 120, "x2": 300, "y2": 500},
      "head_label": "head_left",
      "body_label": "normal",
      "seat_id": "R2-C3" }
  ]
}
```

Notes:

- `frame_ts` must be **UTC**: `datetime.now(timezone.utc)`. Not `datetime.now()`.
- `box` from `detect_people` is a list `[x1, y1, x2, y2]`; the backend wants
  the `bbox` object above. Coordinates must be ≥ 0 and `x2 > x1`, `y2 > y1`.
- Do the HTTP in a background thread so the video loop never waits (the
  example uses one worker thread and drops old batches when the network is slow).

## 🔴 3. Send the head and body labels as they are

The backend takes the two classifier outputs separately, so **no conversion
is needed**: `detections` from `Pipeline.process()` already has `head` and
`body`. A student who turns their head while leaning counts for both rules.

| Pipeline output | Sent as |
|---|---|
| `head`: `head_left`, `head_right`, `head_behind`, `head_forward_peek`, `normal` | `head_label` |
| `body`: `lean`, `arm_extended`, `normal` | `body_label` |
| `calibrating` | `null` (no reliable data, never suspicious) |
| anything else (e.g. a typo) | `null`, and the example prints a warning once |

Send the label **after** the `min_confidence` check (already done in
`Pipeline.process`), and **before** the `EventFilter` majority vote: the
server needs the raw per-frame label, not the voted alert. The example's
`to_track()` does all of this.

An unknown label in a track makes the backend reject the whole batch (`422`),
which is why the example turns it into `null`. See item 10 for typos found in
`data/labels.csv`.

## 🟡 4. Add the seat to `detections` (person score optional)

- **`seat_id`**: in `Pipeline.process()`, add
  `"seat_id": self.seat_mapper.seat_for_box(person["box"]) if self.seat_mapper else None`
  to each `detections.append({...})`. Same code as in `_make_event`, but for
  every student, not only alerted ones. Without it, incidents from
  `/detections` have no seat.
- **`score`** (optional): the YOLO person confidence. The backend accepts
  tracks without it. If you want it stored, add
  `"score": float(result.boxes.conf[i])` in `detect_people` (`src/pose.py`)
  and copy it into `detections`. The rules and counts do not use it.

## 🔴 5. Upload evidence for incidents the server creates

The `/detections` reply lists what the rules decided:

```json
{ "received": 1, "new_tracks": 0,
  "incidents": [ { "incident_id": 12, "track_id": 3,
                   "behavior_type": "repeated_head_turning", "action": "created" } ] }
```

For each `"created"`, upload the current frame (with that student's box drawn) as JPEG:

```python
requests.post(f"{base}/incidents/{incident_id}/evidence",
              files={"file": ("evidence.jpg", jpeg_bytes, "image/jpeg")},
              headers={"X-API-Key": API_KEY}, timeout=3)
```

Max **2 MB**, must be a real JPEG. Resize to ≤ 1280 px wide at quality 85
(`jpeg_bytes()` in the example). `"extended"` needs no upload.

## 🟡 6. Register the camera and follow the session

- At start: `POST /cameras` with `{"camera_name": "CAM01", "status": "online"}`
  and keep the numeric `id`. On `409` (already registered), find it in `GET /cameras`.
  Use the same name as `camera.id` in `config.yaml`, so alerts from `/events` and
  `/detections` land on the same camera.
- Every ~2 s: `GET /sessions/active`. `404` = no exam running → send nothing.
  Otherwise use its `id` as `session_id`. A `409` from `/detections` means the
  professor just stopped the session.

## 🟡 7. Heartbeat: send a batch even with nobody detected

Send `"tracks": []` when the frame has no people. While a session is running,
a camera with **no batch for 15 s** is marked `offline` on the professor's phone.

## 🟡 8. Report a lost camera instead of stopping

`src/capture.py` leaves the loop the first time `cap.read()` fails, so the
pipeline just ends. For a live camera (RTSP or webcam):

- send `PUT /cameras/{id}/status` with `{"status": "offline"}`,
- wait a few seconds, reopen `cv2.VideoCapture(source)`, and continue,
- the next `/detections` marks the camera `online` again by itself.

Keep the current behavior (stop at the end) for video files.

## 🟡 9. Two cameras = two pipelines

Run one `run.py` per camera, each with its own config: different `camera.id`
(`CAM01`, `CAM02`), `camera.source` and `seat_map.corners`. Track IDs of the
two cameras are never combined by the backend.

**Seat numbering must be the same on both cameras.** When both cameras flag
the same seat, behavior and moment, the backend shows the professor one alert
(`API_CONTRACT.md` §8a). That only works if the same physical seat gets the
same ID (e.g. `R2-C3`) from both seat maps, so calibrate the `corners` of
each camera against one seating plan of the whole room.

## ⚪ 10. Small things found while reviewing

- `configs/config.yaml`: `vote_ratio: 0.9` but the comment says 80%. Fix one.
- `seat_map.corners` is `null`, so `seat_id` is always `null` now. Fill it in
  per camera once the cameras are mounted.
- `timestamp` in `_make_event` uses `datetime.now()` without a timezone. The
  backend treats it as this PC's local time, which is fine while both run on the
  same PC; `datetime.now(timezone.utc).isoformat()` is safer.
- `data/labels.csv` has label typos: `head_righ` (1 row), `head_lright`
  (1 row), and 1 row with blank labels. If the classifier was trained on it,
  it may output those labels. Fix the rows and retrain; `data/keypoints.csv`
  is clean.
- Very few examples for some labels in `data/labels.csv`: `arm_extended` 4,
  `head_forward_peek` 12, `head_behind` 17, `lean` 66 (out of about 2,000).
  Expect weak results for these until more are labeled.
- `confidence` in alerts is accepted but **not stored or shown**, so it cannot
  look like a probability of cheating. No change needed; just do not expect it in the app.
- `clip_path` (MP4) is not used by the backend; evidence is a single JPEG.
  Saving clips locally is fine (team decision, `API_CONTRACT.md` §13 item 4).
- `src/api.py` is a separate prototype server. The real one is `backend/`;
  consider removing or renaming `src/api.py` so nobody runs the wrong one.

## ⚪ 11. Keep or drop `POST /events`?

Once `/detections` works, the server makes the two adviser behaviors itself.
The `/events` alerts (`head_left`, `arm_extended`, …) would then add a second,
single-label incident for the same moment. Decide as a team whether to keep
sending them (`API_CONTRACT.md` §13 item 7). Until then, keep sending both.

---

## How to test against the backend

On the same PC (two PowerShell windows):

```powershell
# Window 1: backend (from backend\)
$env:COMPROCTOR_SECRET_KEY = "<long random text>"
$env:COMPROCTOR_PIPELINE_KEY = "<same key as Window 2>"
python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

1. In Swagger (`http://localhost:8000/docs`), log in and run `POST /sessions/start`.
2. Window 2 (from `model\`): set `$env:COMPROCTOR_PIPELINE_KEY` to the same key,
   then `python run.py --source <test video> --show`.
3. Check in Swagger: `GET /cameras` (camera `online`), `GET /incidents`
   (`repeated_head_turning` / `sustained_lateral_leaning`, `seat_id`,
   `has_evidence: true`), `GET /rules` (the thresholds in use).

Without a real camera, `backend/simulate_pipeline.py` shows what correct traffic looks like.

Questions → Yveth. Thresholds can be changed with `COMPROCTOR_RULE_*` settings
without code changes (`API_CONTRACT.md` §3).
