# COMPROCTOR: AI modeling part

```
Frame -> YOLO11-pose + ByteTrack -> features -> HEAD classifier ─┐
                                              └> BODY classifier ─┴-> majority vote -> alert + evidence -> FastAPI -> app
```

- **Head classifier:** `normal`, `head_left`, `head_right`, `head_behind`, `head_forward_peek`
- **Body classifier:** `normal`, `arm_extended`, `lean`
- A student can trigger one head alert and one body alert at the same time (e.g., leaning and turning the head).
- Each classifier only sees the features relevant to it (see `HEAD_FEATURES` / `BODY_FEATURES` in `src/features.py`).
- Left/right = as seen in the image.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python tests/test_core.py        # self-test with synthetic data, should end with ALL TESTS PASSED
```

The first run downloads `yolo11n-pose.pt` automatically. To keep it in `models/`, download it once and place it there (path is set in `configs/config.yaml`).

## Workflow

### 1. Label your pictures
```bash
python scripts/label_sheet.py --images data/images
```
- Open the pictures in `data/annotated/`: each person has a number.
- In `data/labels_template.csv`, `head_label` and `body_label` start as `normal`. Change only what applies, fill in `participant`, save as `data/labels.csv`. (See `data/labels_example.csv`.)
- Every participant needs several pictures where both labels are `normal`. They define that person's baseline for `lean` and `head_forward_peek`.
- Use several participants. The test split is by participant.

### 2. Train
```bash
python train.py --labels data/labels.csv --images data/images
```
Trains both classifiers and writes, for each, to `evaluation/head/` and `evaluation/body/`:
`classification_report.txt`, `metrics.csv`, `confusion_matrix.png`, `test_results.csv`
(measured on participants held out of training). Models are saved to `models/`.

### 3. Run
The real server is `backend/` (not `src/api.py`, which is an old prototype kept only for the self-test).

```powershell
# Window 1, from backend\
$env:COMPROCTOR_SECRET_KEY = "<long random text>"
$env:COMPROCTOR_PIPELINE_KEY = "<pipeline key>"
python -m uvicorn main:app --host 0.0.0.0 --port 8000
# In Swagger (http://localhost:8000/docs): log in, then POST /sessions/start

# Window 2, from model\
$env:COMPROCTOR_PIPELINE_KEY = "<same pipeline key>"
python run.py --source data/clips/k1.mp4 --show
python run.py --source data/clips/k1.mp4 --show --no-send   # offline test, sends nothing
```
- Never put the pipeline key in `config.yaml`. Without it every request gets 401 (printed as a warning).
- The pipeline registers its camera (`camera.id`) and sends nothing until a session is active.
- About 5 times per second it sends every student's raw head/body label to `POST /detections`.
  The backend turns them into `repeated_head_turning` and `sustained_lateral_leaning` incidents;
  the pipeline then uploads the evidence image. Single-label alerts still go to `POST /events`.
- A lost live camera is reported offline and reopened every 3 s; a video file just ends.
- **Two cameras = two pipelines:** copy `configs/config.yaml` to e.g. `configs/cam02.yaml`, change
  `camera.id` (CAM02), `camera.source` and `seat_map.corners`, and run
  `python run.py --config configs/cam02.yaml` in a second window.
- **Camera passwords** are not stored in the configs: `configs/cam01.yaml` / `cam02.yaml` use
  `${CAM01_PASSWORD}` / `${CAM02_PASSWORD}`, filled in from the shell when the config loads
  (`$env:CAM01_PASSWORD = "..."`). URL-encode special characters (`#` -> `%23`, `@` -> `%40`).
  Logs print RTSP URLs as `rtsp://***@host/...`.
- The first `baseline.frames` frames per student are calibration (students must sit normally).
- Majority vote (`configs/config.yaml` -> `temporal`): an alert fires when 90% of a student's last 20 frames show the same behavior, then a cooldown applies. One flickering frame does not break it.
- Alerts save an annotated image plus the 5 seconds before the alert to `evidence/`, and post to the API.

### 4. Evaluate on recorded test videos
Mark what happens in each test video (writes `data/ground_truth.csv`; keys are shown in the window):
```bash
python scripts/mark_truth.py data/clips/notes_DSC_0033.mov
```
Press 1-6 when a behavior starts and the same key when it ends; `q` saves. Use videos of
participants that were not used for training. Then:
```bash
python eval.py --truth data/ground_truth.csv --tolerance 2.0
```
Writes to `evaluation/events/`: `metrics.csv` (TP/FP/FN, precision, recall, F1 per behavior), `test_results.csv` (every alert and every ground-truth event with its outcome), `confusion_matrix.png`, `efficiency.txt` (FPS, latency).

### 5. Seat mapping
Set `seat_map.corners` in the config to the four corners of the seating area as seen by each camera (top-left, top-right, bottom-right, bottom-left, in pixels). Events then carry seat IDs like `R3-C4`. One config per camera. If two cameras flag the same seat, merge those alerts in the API by seat and time window.

## API (for the app)

| Method | Path | Purpose |
|---|---|---|
| POST | `/events` | pipeline sends an alert (has `category`: head or body) |
| GET | `/events?status=Pending` | list alerts |
| PATCH | `/events/{id}/status` | `Pending`, `Reviewed` or `Dismissed` |
| GET | `/evidence/<file>` | image/clip for the alert |

Interactive docs: `http://localhost:8000/docs`

## Jetson deployment
```bash
yolo export model=models/yolo11n-pose.pt format=engine half=True
```
Set `models.pose` to the `.engine` file and benchmark with `run.py` (FPS and latency print every 30 frames).

## Known limits (state these in the thesis)
- `head_forward_peek` and `lean` use posture proxies; expect more false alerts than head turns.
- Accuracy depends on camera angle, resolution and distance. Retrain on footage from the final camera positions.
- Head direction comes from nose/eye/ear keypoints. If back-row faces are too small to read, add a dedicated head-pose model as an extra feature source.
- The system flags predefined behaviors; it does not decide whether a student is cheating.
