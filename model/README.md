# COMPROCTOR: AI modeling part

```
Camera A ─┐  (one thread per camera, own tracker; track IDs never merged)
Camera B ─┴> YOLO11-pose + ByteTrack -> features -> HEAD + BODY classifiers (per-frame labels)
            -> backend rules + event manager (../backend) -> evidence + incident -> FastAPI -> app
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
```bash
cd ../backend && uvicorn main:app --host 0.0.0.0 --port 8000      # terminal 1 (the one backend)
python run.py --show                                               # terminal 2 (both cameras)
python run.py --show --session-name "Quiz 1"                       # also start a session if none is running
python run.py --source "Camera A=clips/a.mp4" --source "Camera B=clips/b.mp4" --show
python run.py --no-send --show                                     # AI only, nothing sent
```
- Cameras are listed in `configs/config.yaml` -> `cameras` (name + source). Each runs in its own thread.
- Nothing is recorded until a monitoring session is running (started from the mobile app, or `--session-name`).
- The first `baseline.frames` frames per student are calibration (students must sit normally).
- Per-frame head/body labels go to the backend's rules (`../backend/behavior_rules.py`): repeated head turning
  (head_left/right/behind) and sustained lateral leaning (lean). The event manager (`../backend/event_manager.py`)
  turns rule hits into one incident per continuous behavior, then extends it instead of duplicating it.
- For each new incident, an annotated image and the seconds before it (`.mp4`) are saved to `../evidence/`
  at the incident's `evidence_path`.
- Track counts are sent every `backend.detections_interval_seconds` per camera.

### 4. Evaluate on recorded test videos
Fill `data/ground_truth.csv` (see `data/ground_truth_example.csv`), then:
```bash
python eval.py --truth data/ground_truth.csv --tolerance 2.0
```
Writes to `evaluation/events/`: `metrics.csv` (TP/FP/FN, precision, recall, F1 per behavior), `test_results.csv` (every alert and every ground-truth event with its outcome), `confusion_matrix.png`, `efficiency.txt` (FPS, latency).

## Backend (for the app)

There is one backend: `../backend` (FastAPI + SQLite). Its interactive docs are at `http://localhost:8000/docs`.
The pipeline uses `/cameras`, `/sessions`, `/detections`, `/incidents` and `/incidents/{id}/extend`;
the app uses the same API for sessions, per-camera counts, incidents and the Pending/Reviewed/Dismissed review.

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
