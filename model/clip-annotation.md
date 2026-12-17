# Clip Annotation Tool Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn staged clips plus a seat sheet into pictures and `data/labels.csv` rows that `train.py` already accepts, with labels taken from how each clip was recorded and student IDs taken from seat positions.

**Architecture:** Two command-line tools over four small modules in `src/`: seat matching (nearest seat point per detected person), clip-sheet reading and label assignment, an annotator that samples frames and builds rows, and a spot-check report. Detection is passed in as a function, so tests run without a camera or a model.

**Tech Stack:** Python 3.12, OpenCV, NumPy, the existing `src/pose.detect_people` and `src/video_convert.ensure_readable`.

**Spec:** https://claude.ai/artifact/KqpiqQutrKddJ8YVyD8z7y ("COMPROCTOR: Clip Annotation Tool Design")

## Global Constraints

- The camera does not move within a session, and students stay in their seats.
- Existing project libraries only; no new dependencies.
- Every video goes through `src.video_convert.ensure_readable`, so `.MOV` files work.
- Detection for the rows runs on the picture as saved to disk and re-read with `cv2.imread`, the way `src/dataset.py` reads it, never on the in-memory video frame. JPEG compression can change what the pose model finds, and `person_index` has to match what training sees.
- Both scripts start with the same `sys.path.insert(0, <project root>)` line as `scripts/label_sheet.py`.
- Output rows keep exactly the columns `image, person_index, head_label, body_label, participant`. `train.py`, `src/dataset.py` and the model code are not changed.
- `person_index` is the person's position in the list `detect_people(model, frame, track=False)` returns (sorted left to right by box center), the same ordering training uses. Fake detectors in tests follow the same contract.
- 3 pictures per second; drop the first and last second of each clip; match on the center of the person's box; distance limit = half the typical seat spacing in that session.
- Seat files: `sessions/<session>.csv` with columns `id,x,y`. Clip sheet: `clips/clips.csv` with columns `clip,session,head_label,body_label,who`. `who` is a student ID (P01 to P100) or `all`.
- Head labels: normal, head_left, head_right, head_behind, head_forward_peek. Body labels: normal, arm_extended, lean.
- After each run, print label counts and save a sheet of 24 random labeled crops.
- The project is not a git repository, so there are no commit steps. Tests are plain `assert` functions in `tests/test_annotation.py`, run with `python tests/test_annotation.py`.

## Review Focus

Sheet rows are counted with the header as row 1.

1. A person far from every seat (someone walking through) is skipped and gets no row. Pinned in Task 1.
2. Two people near one seat: only the closer one takes the ID. Pinned in Task 1.
3. A typo in a label, an unknown ID in `who`, a session with no seat file, or two clips with the same file name: the run stops before any picture is written, and the message names the sheet row. Pinned in Task 2.
4. Re-running the same clips adds no duplicate rows or pictures. Pinned in Task 4.
5. Detections on the saved JPEG differ from detections on the video frame, so `person_index` would not match what training finds. The annotator detects on the re-read saved picture. Pinned in Task 4. (A clip shorter than two trims also gives no frames and a printed message, not a crash. Pinned in Task 4.)

---

## File Structure

- Create `src/seat_matching.py`: seat file reading and writing, spacing, matching.
- Create `src/clip_sheet.py`: clip sheet reading, validation, label assignment.
- Create `src/spot_check.py`: label counts and the sample sheet.
- Create `src/annotate_clips.py`: frame sampling and row building for one clip.
- Create `scripts/annotate_clips.py`: command-line entry for all clips.
- Create `scripts/mark_seats.py`: click tool that writes a seat file.
- Create `tests/test_annotation.py`.
- Modify `README.md`: add an "Annotating from clips" section.

### Task 1: Seat matching

**Files:**
- Create: `src/seat_matching.py`
- Test: `tests/test_annotation.py`

**Interfaces:**
- Produces:
  - `class Seat(NamedTuple)`: `id: str`, `x: float`, `y: float`
  - `load_session(path: str) -> list[Seat]`: raises `ValueError` naming the ID on a duplicate ID, and on fewer than 2 seats
  - `save_session(seats: list[Seat], path: str) -> None`
  - `seat_spacing(seats: list[Seat]) -> float`
  - `match_people_to_seats(people: list[dict], seats: list[Seat]) -> dict[int, str]`: `people` items have `"box": [x1, y1, x2, y2]`; the result maps an index in `people` to a seat ID

- [ ] **Step 1: Write the failing tests** (create the file, with the runner at the bottom)

```python
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.seat_matching import Seat, load_session, save_session, seat_spacing, match_people_to_seats

SEATS = [Seat("P12", 100, 100), Seat("P03", 300, 100), Seat("P44", 500, 100),
         Seat("P07", 100, 300), Seat("P91", 300, 300), Seat("P56", 500, 300)]

def person(cx, cy):
    return {"box": [cx - 40, cy - 40, cx + 40, cy + 40]}

def test_nearest_seat_gets_the_id():
    assert match_people_to_seats([person(105, 98), person(298, 103)], SEATS) == {0: "P12", 1: "P03"}

def test_person_far_from_every_seat_is_skipped():
    assert match_people_to_seats([person(100, 100), person(900, 900)], SEATS) == {0: "P12"}

def test_two_people_near_one_seat_only_the_closer_matches():
    assert match_people_to_seats([person(140, 100), person(110, 100)], SEATS) == {1: "P12"}

def test_seat_spacing_is_median_nearest_neighbour_distance():
    assert seat_spacing(SEATS) == 200

def test_session_file_round_trip_and_duplicate_ids():
    path = os.path.join(tempfile.mkdtemp(), "A.csv")
    save_session(SEATS, path)
    assert load_session(path) == SEATS
    save_session(SEATS + [Seat("P12", 50, 50)], path)
    try:
        load_session(path)
        raise AssertionError("expected ValueError")
    except ValueError as error:
        assert "P12" in str(error)

if __name__ == "__main__":
    for name, function in list(globals().items()):
        if name.startswith("test_"):
            function()
            print("PASS", name)
    print("ALL ANNOTATION TESTS PASSED")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python tests/test_annotation.py`
Expected: `ModuleNotFoundError: No module named 'src.seat_matching'`

- [ ] **Step 3: Implement `src/seat_matching.py`** with the signatures above. `seat_spacing` is the median, over seats, of the distance to the nearest other seat. `match_people_to_seats` lists every (person, seat) pair within half the spacing, sorts by distance, and accepts a pair only when neither the person nor the seat is already used.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python tests/test_annotation.py`
Expected: five `PASS` lines, then `ALL ANNOTATION TESTS PASSED`

### Task 2: Clip sheet

**Files:**
- Create: `src/clip_sheet.py`
- Test: `tests/test_annotation.py`

**Interfaces:**
- Consumes: `Seat` from Task 1
- Produces:
  - `class ClipRow(NamedTuple)`: `clip: str`, `session: str`, `head_label: str`, `body_label: str`, `who: str`
  - `read_clip_sheet(path: str) -> list[ClipRow]`: raises `ValueError` naming the sheet row for an unknown label, a `who` that is not `all` or an ID matching `P` plus 2 or 3 digits, or two clips with the same file name (without folder or extension)
  - `labels_for(row: ClipRow, seat_id: str) -> tuple[str, str]`: the row's `(head_label, body_label)` when `who` is `all` or equals `seat_id`, otherwise `("normal", "normal")`
  - `check_against_sessions(rows: list[ClipRow], sessions: dict[str, list[Seat]]) -> None`: raises `ValueError` naming the row for a session missing from `sessions`, or a `who` ID that is not a seat in that session

- [ ] **Step 1: Write the failing tests**

```python
from src.clip_sheet import ClipRow, read_clip_sheet, labels_for, check_against_sessions

def write_sheet(lines):
    path = os.path.join(tempfile.mkdtemp(), "clips.csv")
    open(path, "w").write("clip,session,head_label,body_label,who\n" + "\n".join(lines) + "\n")
    return path

def expect_error(function, *needles):
    try:
        function()
        raise AssertionError("expected ValueError")
    except ValueError as error:
        for needle in needles:
            assert needle in str(error), str(error)

def test_clip_sheet_reads_rows():
    rows = read_clip_sheet(write_sheet(["clips/take01.mov,A,head_right,normal,all"]))
    assert rows == [ClipRow("clips/take01.mov", "A", "head_right", "normal", "all")]

def test_bad_label_names_the_row():
    expect_error(lambda: read_clip_sheet(write_sheet(["clips/a.mov,A,head_right,normal,all",
                                                      "clips/b.mov,A,head_rigth,normal,all"])), "row 3", "head_rigth")

def test_bad_who_and_duplicate_clip_names_rejected():
    expect_error(lambda: read_clip_sheet(write_sheet(["clips/a.mov,A,normal,lean,student7"])), "row 2")
    expect_error(lambda: read_clip_sheet(write_sheet(["clips/a.mov,A,normal,lean,all", "other/a.mp4,A,normal,lean,all"])), "row 3")

def test_labels_for_performer_and_everyone_else():
    row = ClipRow("c.mov", "A", "head_left", "lean", "P07")
    assert labels_for(row, "P07") == ("head_left", "lean")
    assert labels_for(row, "P03") == ("normal", "normal")
    assert labels_for(row._replace(who="all"), "P03") == ("head_left", "lean")

def test_unknown_student_or_session_fails_before_any_work():
    sessions = {"A": SEATS}
    expect_error(lambda: check_against_sessions([ClipRow("c.mov", "A", "normal", "lean", "P99")], sessions), "row 2", "P99")
    expect_error(lambda: check_against_sessions([ClipRow("c.mov", "B", "normal", "lean", "all")], sessions), "row 2", "B")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python tests/test_annotation.py`
Expected: `ModuleNotFoundError: No module named 'src.clip_sheet'`

- [ ] **Step 3: Implement `src/clip_sheet.py`** with the signatures above. Sheet row numbers are `index + 2` (the header is row 1). Label sets and the ID pattern come from Global Constraints.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python tests/test_annotation.py`
Expected: ten `PASS` lines, then `ALL ANNOTATION TESTS PASSED`

### Task 3: Spot check

**Files:**
- Create: `src/spot_check.py`
- Test: `tests/test_annotation.py`

**Interfaces:**
- Produces:
  - `label_counts(rows: list[dict]) -> str`: rows have the keys `head_label`, `body_label`, `participant`. Returns text with three headed sections (`head_label`, `body_label`, `participant`), each line formatted `<value>: <count>`
  - `save_spot_check_sheet(samples: list[tuple[np.ndarray, str]], path: str, columns: int = 6) -> None`: each sample is `(crop image, caption)`. Each tile is 160 px wide, caption written on the tile, so the sheet width is `columns * 160`

- [ ] **Step 1: Write the failing tests**

```python
import cv2, numpy as np
from src.spot_check import label_counts, save_spot_check_sheet

def test_label_counts_lists_each_label_and_participant():
    rows = [{"head_label": "head_left", "body_label": "normal", "participant": "P07"},
            {"head_label": "head_left", "body_label": "lean", "participant": "P07"},
            {"head_label": "normal", "body_label": "normal", "participant": "P03"}]
    text = label_counts(rows)
    assert "head_left: 2" in text and "normal: 1" in text and "lean: 1" in text and "P07: 2" in text

def test_spot_check_sheet_is_written():
    path = os.path.join(tempfile.mkdtemp(), "sheet.jpg")
    samples = [(np.full((90, 60, 3), 120, np.uint8), f"P0{i} head_left/normal") for i in range(7)]
    save_spot_check_sheet(samples, path, columns=6)
    assert cv2.imread(path).shape[1] == 6 * 160
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python tests/test_annotation.py`
Expected: `ModuleNotFoundError: No module named 'src.spot_check'`

- [ ] **Step 3: Implement `src/spot_check.py`** with the signatures above. Resize each crop to fit its tile, keeping its shape.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python tests/test_annotation.py`
Expected: twelve `PASS` lines, then `ALL ANNOTATION TESTS PASSED`

### Task 4: Annotator and command-line entry

**Files:**
- Create: `src/annotate_clips.py`, `scripts/annotate_clips.py`
- Test: `tests/test_annotation.py`

**Interfaces:**
- Consumes: `Seat`, `match_people_to_seats` (Task 1); `ClipRow`, `read_clip_sheet`, `labels_for`, `check_against_sessions` (Task 2); `label_counts`, `save_spot_check_sheet` (Task 3); `detect_people`, `load_pose_model` from `src/pose.py`; `ensure_readable` from `src/video_convert.py`
- Produces:
  - `class AnnotatedPerson(NamedTuple)`: `row: dict` (keys `image, person_index, head_label, body_label, participant`), `box: list[float]`
  - `sample_frame_indices(frame_count: int, video_fps: float, fps: float, trim_s: float) -> list[int]`
  - `annotate_clip(row: ClipRow, seats: list[Seat], detect: Callable[[np.ndarray], list[dict]], images_dir: str, existing_images: set[str], fps: float = 3.0, trim_s: float = 1.0) -> list[AnnotatedPerson]`: saves each kept frame as `<clip file stem>_<frame index, 6 digits>.jpg` in `images_dir`, re-reads it with `cv2.imread`, and calls `detect` on that re-read picture; skips frames whose name is in `existing_images`

- [ ] **Step 1: Write the failing tests**

```python
from src.annotate_clips import sample_frame_indices, annotate_clip

def make_video(seconds, fps=30):
    path = os.path.join(tempfile.mkdtemp(), "take.mp4")
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), fps, (640, 360))
    noise = np.random.default_rng(0)
    for _ in range(int(seconds * fps)):
        writer.write(noise.integers(0, 255, (360, 640, 3), dtype=np.uint8))  # noise, so JPEG changes the pixels
    writer.release()
    return path

def fake_detect(frame):  # six people on the seat positions, sorted left to right as detect_people does
    return sorted((person(seat.x, seat.y) for seat in SEATS), key=lambda p: (p["box"][0], p["box"][1]))

def test_sample_frame_indices_trims_both_ends():
    indices = sample_frame_indices(300, 30.0, 3.0, 1.0)
    assert indices[0] == 30 and indices[-1] == 270 and len(indices) == 25

def test_only_the_named_student_gets_the_clip_labels():
    images = tempfile.mkdtemp()
    row = ClipRow(make_video(10), "A", "head_left", "lean", "P07")
    annotated = annotate_clip(row, SEATS, fake_detect, images, set())
    rows = [a.row for a in annotated]
    assert len(rows) == 25 * 6 and len(os.listdir(images)) == 25
    assert all((r["head_label"], r["body_label"]) == ("head_left", "lean") for r in rows if r["participant"] == "P07")
    assert all((r["head_label"], r["body_label"]) == ("normal", "normal") for r in rows if r["participant"] != "P07")
    assert {r["person_index"] for r in rows if r["participant"] == "P07"} == {1}

def test_rerun_adds_no_rows_or_pictures():
    images = tempfile.mkdtemp()
    row = ClipRow(make_video(10), "A", "head_left", "normal", "all")
    first = annotate_clip(row, SEATS, fake_detect, images, set())
    again = annotate_clip(row, SEATS, fake_detect, images, {a.row["image"] for a in first})
    assert again == [] and len(os.listdir(images)) == 25

def test_detection_runs_on_the_saved_picture_not_the_video_frame():
    seen = []
    def recording_detect(frame):
        seen.append(frame.copy())
        return fake_detect(frame)
    images = tempfile.mkdtemp()
    annotate_clip(ClipRow(make_video(4), "A", "head_left", "normal", "all"), SEATS, recording_detect, images, set())
    saved = sorted(os.listdir(images))
    assert len(seen) == len(saved) > 0
    assert all(np.array_equal(frame, cv2.imread(os.path.join(images, name))) for frame, name in zip(seen, saved))

def test_clip_shorter_than_two_trims_gives_no_frames():
    row = ClipRow(make_video(1.5), "A", "head_left", "normal", "all")
    assert annotate_clip(row, SEATS, fake_detect, tempfile.mkdtemp(), set()) == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python tests/test_annotation.py`
Expected: `ModuleNotFoundError: No module named 'src.annotate_clips'`

- [ ] **Step 3: Implement `sample_frame_indices` and `annotate_clip` in `src/annotate_clips.py`.** Keep every `step = round(video_fps / fps)`-th frame whose time (index / video_fps) is at least `trim_s` and at most duration minus `trim_s`. Per kept frame: `detect(frame)`, `match_people_to_seats`, and one row per matched person with `participant` = seat ID and labels from `labels_for`. Save the frame, re-read it with `cv2.imread`, and run `detect` on that picture; keep the picture only if at least one person matched, and delete it otherwise.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python tests/test_annotation.py`
Expected: seventeen `PASS` lines, then `ALL ANNOTATION TESTS PASSED`

- [ ] **Step 5: Write `scripts/annotate_clips.py`.** Arguments: `--clips clips/clips.csv`, `--sessions sessions`, `--images data/images`, `--labels data/labels.csv`, `--fps 3`, `--trim 1`, `--config configs/config.yaml`. Flow: `read_clip_sheet`, load every session file the sheet names, `check_against_sessions`, then per clip `ensure_readable`, `annotate_clip` with `lambda frame: detect_people(model, frame, track=False)`, and append rows to the labels file (header only if the file is new; existing image names are read from it first). Print `Clip <name> is too short (needs more than 2 x trim seconds), skipped` for an empty result from a short clip. At the end print `label_counts` of the new rows and save 24 random crops (cut with each person's box from the saved picture, caption `<participant> <head>/<body>`) to `data/spot_check.jpg`.

- [ ] **Step 6: Verify the entry point on a real clip**

Run: `python scripts/annotate_clips.py`
Expected: a count table, `data/spot_check.jpg` written, new rows at the bottom of `data/labels.csv`, and a second run adding no new rows.

### Task 5: Seat marking tool and README

**Files:**
- Create: `scripts/mark_seats.py`
- Modify: `README.md`
- Test: `tests/test_annotation.py`

**Interfaces:**
- Consumes: `Seat`, `save_session` (Task 1)
- Produces: command `python scripts/mark_seats.py <image or video> --session <name> [--out sessions]`. It shows one still picture (the first frame of a video). Click on a student's upper body, type the ID in the terminal; `u` undoes the last point, `s` saves `sessions/<name>.csv`, `q` quits without saving.

- [ ] **Step 1: Write the failing test**

```python
import subprocess

def test_mark_seats_script_starts_and_explains_itself():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    result = subprocess.run([sys.executable, os.path.join(root, "scripts", "mark_seats.py"), "--help"],
                            capture_output=True, text=True)
    assert result.returncode == 0 and "--session" in result.stdout
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python tests/test_annotation.py`
Expected: `AssertionError` (the script does not exist yet)

- [ ] **Step 3: Implement `scripts/mark_seats.py`** with `argparse` and an OpenCV mouse callback. Typed IDs must match `P` plus 2 or 3 digits, and a repeated ID is refused with a message. It saves through `save_session`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python tests/test_annotation.py`
Expected: eighteen `PASS` lines, then `ALL ANNOTATION TESTS PASSED`

- [ ] **Step 5: Verify the click tool by hand**

Run: `python scripts/mark_seats.py clips/<a video> --session A`, click two students, type `P12` and `P03`, press `s`.
Expected: `sessions/A.csv` with the header `id,x,y` and two rows.

- [ ] **Step 6: Add the README section "Annotating from clips"** covering the three files (seat file, clip sheet, command), the order to run them, and the habit of keeping a few sessions out of training for the final test.
