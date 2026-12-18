# Checklist: AI pipeline (`model/`) → backend

For: Loren (Member 1) · From: Yveth (Member 2, backend) · Matches `API_CONTRACT.md` v0.8

The backend accepts what `model/` sends today (`POST /events`). The items below
connect the pipeline to the parts of the system that the adviser asked for:
the **measurable behaviors** (repeated head turning, sustained leaning), the
**camera watchdog**, and the **per-camera counts**.

A working reference for items 1–7 is in
[`docs/backend_client_example.py`](backend_client_example.py). It was tested
against the real backend: it created one `repeated_head_turning` and one
`sustained_lateral_leaning` incident, both with seat `R2-C3` and an evidence
image. You can copy it into `model/src/backend_client.py` and change it as needed.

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
      "person_confidence": 0.91,
      "pose_label": "head_left",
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

## 🔴 3. One `pose_label` per student per frame

The pipeline has two labels per student (head classifier and body
classifier); `/detections` takes one. The example uses `pose_label_for()`:

| Pipeline output | `pose_label` sent |
|---|---|
| head or body is `calibrating` | `null` (no reliable data, never suspicious) |
| head is `head_left` / `head_right` / `head_behind` | that head label |
| otherwise body is `lean` | `lean` |
| otherwise head is `head_forward_peek` | `head_forward_peek` |
| otherwise body is `arm_extended` | `arm_extended` |
| otherwise | `normal` |

Send the label **after** the `min_confidence` check (already done in
`Pipeline.process`), and **before** the `EventFilter` majority vote: the
server needs the raw per-frame label, not the voted alert.

⚠️ **To agree on:** a student who turns their head *while* leaning is sent as
turning, so their lean timer breaks. If this happens often in the test videos,
tell Yveth and the backend can accept `head_label` and `body_label` separately.

## 🔴 4. Add the person score and seat to `detections`

`Pipeline.process()` returns `detections` with `track_id`, `box`, `head`,
`body`. Two more fields are needed:

- **`score`**: the YOLO person confidence. `detect_people` in `src/pose.py`
  does not return it yet. Add it from `result.boxes.conf`:

  ```python
  scores = result.boxes.conf.cpu().numpy()
  ...
  people.append({..., "score": float(scores[i])})
  ```

  and copy it into each `detections.append({...})` in `src/pipeline.py`.
- **`seat_id`**: `self.seat_mapper.seat_for_box(person["box"])` (or `None`
  when there is no seat map). Same code as in `_make_event`, but for every
  student, not only alerted ones.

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
(`CAM01`, `CAM02`), `camera.source` and `seat_map.corners`. Track IDs and
seats of the two cameras are never combined by the backend.

## ⚪ 10. Small things found while reviewing

- `configs/config.yaml`: `vote_ratio: 0.9` but the comment says 80%. Fix one.
- `seat_map.corners` is `null`, so `seat_id` is always `null` now. Fill it in
  per camera once the cameras are mounted.
- `timestamp` in `_make_event` uses `datetime.now()` without a timezone. The
  backend treats it as this PC's local time, which is fine while both run on the
  same PC; `datetime.now(timezone.utc).isoformat()` is safer.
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
