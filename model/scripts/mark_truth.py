"""
Mark ground truth for eval.py while watching a test video.

    python scripts/mark_truth.py data/clips/notes_DSC_0033.mov
    python scripts/mark_truth.py data/clips/notes_DSC_0033.mov --replace   # redo this video

Keys (click the video window first):
    1 head_left   2 head_right   3 head_behind   4 head_forward_peek   5 arm_extended   6 lean
        press once when the behavior STARTS, press the same key again when it ENDS
    space       pause / play
    a / d       back / forward 5 s      (left / right arrow keys also work)
    , / .       one frame back / forward (while paused)
    [ / ]       slower / faster playback
    u           undo the last finished mark
    q           save and quit           (Esc: quit WITHOUT saving)

Rows are written to data/ground_truth.csv as  video,behavior,start_s,end_s
Times are video time (frame number / FPS), exactly the clock eval.py uses for alerts.
Rows already in the file for other videos are kept.
"""
import argparse
import csv
import os
import sys

import cv2

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.video_convert import ensure_readable
from src.workdir import MODEL_DIR, work_from_model_dir

BEHAVIORS = {ord("1"): "head_left", ord("2"): "head_right", ord("3"): "head_behind",
             ord("4"): "head_forward_peek", ord("5"): "arm_extended", ord("6"): "lean"}
COLUMNS = ["video", "behavior", "start_s", "end_s"]
LEFT_ARROW, RIGHT_ARROW = 2424832, 2555904    # cv2.waitKeyEx codes on Windows
SKIP_SECONDS = 5.0
MAX_WINDOW_WIDTH = 1280

parser = argparse.ArgumentParser()
parser.add_argument("video")
parser.add_argument("--truth", default="data/ground_truth.csv")
parser.add_argument("--replace", action="store_true",
                    help="delete this video's existing rows instead of adding to them")
args = parser.parse_args()
work_from_model_dir(args, parser, ["video", "truth"])


def csv_video_path(path):
    """Path as eval.py will open it: relative to model\\ when inside it, with forward slashes."""
    path = os.path.abspath(path)
    try:
        relative = os.path.relpath(path, MODEL_DIR)
        if not relative.startswith(".."):
            path = relative
    except ValueError:      # different drive
        pass
    return path.replace("\\", "/")


def load_rows(path):
    if not os.path.isfile(path):
        return []
    with open(path, newline="") as file:
        return list(csv.DictReader(file))


video_key = csv_video_path(args.video)
readable = ensure_readable(args.video)     # same conversion eval.py does, so frame numbers match
cap = cv2.VideoCapture(readable)
if not cap.isOpened():
    raise SystemExit(f"Cannot open {args.video}")
fps = cap.get(cv2.CAP_PROP_FPS) or 30
total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0

all_rows = load_rows(args.truth)
existing = [r for r in all_rows if r["video"] == video_key]
if existing and not args.replace:
    print(f"[info] {video_key} already has {len(existing)} rows in {args.truth}; new marks are "
          f"added to them (use --replace to start this video over).")

marks = []          # finished: (behavior, start_s, end_s)
open_marks = {}     # behavior -> start_s
paused = False
speed = 1.0
frame_index = -1
frame = None
saved = False


def seek(target):
    global frame_index, frame
    target = max(0, min(target, total_frames - 1 if total_frames else target))
    cap.set(cv2.CAP_PROP_POS_FRAMES, target)
    ok, new_frame = cap.read()
    if ok:
        frame_index, frame = target, new_frame


def draw(image, now):
    scale = min(1.0, MAX_WINDOW_WIDTH / image.shape[1])
    view = cv2.resize(image, None, fx=scale, fy=scale) if scale < 1 else image.copy()
    length = f" / {total_frames / fps:.1f}" if total_frames else ""
    lines = [f"{now:7.2f} s{length}   {'PAUSED' if paused else f'x{speed:g}'}   frame {frame_index}"]
    for behavior, start in open_marks.items():
        lines.append(f"RECORDING {behavior} since {start:.2f} s  (press its key again to end)")
    for behavior, start, end in marks[-3:]:
        lines.append(f"marked {behavior} {start:.2f}-{end:.2f} s")
    lines.append("1 left 2 right 3 behind 4 peek 5 arm 6 lean | space pause | a/d 5s | ,/. frame | u undo | q save")
    for i, text in enumerate(lines):
        y = 28 + 26 * i
        color = (0, 0, 255) if text.startswith("RECORDING") else (255, 255, 255)
        cv2.putText(view, text, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 4)
        cv2.putText(view, text, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 1)
    return view


seek(0)
window = "mark ground truth"
cv2.namedWindow(window)
print(__doc__.split("Rows are")[0])

while True:
    now = frame_index / fps
    cv2.imshow(window, draw(frame, now))
    key = cv2.waitKeyEx(0 if paused else max(1, int(1000 / (fps * speed))))
    if cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) < 1:
        break                                   # window closed with X: same as Esc

    if key == -1:                               # no key
        if not paused:
            ok, new_frame = cap.read()
            if ok:
                frame_index, frame = frame_index + 1, new_frame
            else:
                paused = True                   # end of video: stay on the last frame
        continue

    char = key & 0xFF if key < 256 else None
    if char in BEHAVIORS:
        behavior = BEHAVIORS[char]
        if behavior in open_marks:
            start = open_marks.pop(behavior)
            if now > start:
                marks.append((behavior, start, now))
                print(f"marked {behavior} {start:.2f}-{now:.2f} s")
            else:
                print(f"[warning] {behavior} ended before it started; not saved")
        else:
            open_marks[behavior] = now
            print(f"start  {behavior} at {now:.2f} s")
    elif char == ord(" "):
        paused = not paused
    elif char == ord("a") or key == LEFT_ARROW:
        seek(frame_index - int(SKIP_SECONDS * fps))
    elif char == ord("d") or key == RIGHT_ARROW:
        seek(frame_index + int(SKIP_SECONDS * fps))
    elif char == ord(","):
        paused = True
        seek(frame_index - 1)
    elif char == ord("."):
        paused = True
        seek(frame_index + 1)
    elif char == ord("["):
        speed = max(0.25, speed / 2)
    elif char == ord("]"):
        speed = min(4.0, speed * 2)
    elif char == ord("u"):
        if marks:
            behavior, start, end = marks.pop()
            print(f"undone {behavior} {start:.2f}-{end:.2f} s")
    elif char == ord("q"):
        saved = True
        break
    elif char == 27:                            # Esc
        break

end_time = frame_index / fps
cap.release()
cv2.destroyAllWindows()

if not saved:
    print("Quit without saving; data/ground_truth.csv is unchanged.")
    sys.exit(0)

for behavior, start in open_marks.items():      # still recording at quit: end it now
    if end_time > start:
        marks.append((behavior, start, end_time))
        print(f"[info] {behavior} was still open; ended at {end_time:.2f} s")

kept = [r for r in all_rows if not (args.replace and r["video"] == video_key)]
new_rows = [{"video": video_key, "behavior": b, "start_s": f"{s:.2f}", "end_s": f"{e:.2f}"}
            for b, s, e in sorted(marks, key=lambda m: m[1])]
os.makedirs(os.path.dirname(os.path.abspath(args.truth)), exist_ok=True)
with open(args.truth, "w", newline="") as file:
    writer = csv.DictWriter(file, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerows(kept + new_rows)

print(f"Saved {len(new_rows)} new rows for {video_key} to {args.truth} "
      f"({len(kept) + len(new_rows)} rows in total).")
