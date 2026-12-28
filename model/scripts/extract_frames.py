r"""
Turn a video into training pictures.

Run from model\ (it also works from any other folder; paths you type count from where you are):

  Just extract frames (then label them with label_sheet.py):
      python scripts\extract_frames.py data\clips\p01_session1.mp4 --tag P01_session1 --fps 3

  Extract AND label automatically (ONE person in the video, behaviors at known times):
      python scripts\extract_frames.py data\clips\p01_session1.mp4 --tag P01_session1 --fps 3 --segments data\clips\p01_session1_segments.csv

The segments file lists when each behavior happens (seconds from the start of the video):

      start_s,end_s,head_label,body_label
      12.0,15.5,head_left,normal
      30.0,33.0,normal,arm_extended

Every frame inside a segment gets that segment's labels. Every other frame is
labelled normal. Frames within --margin seconds of a segment edge are skipped,
because it is unclear whether the person is already turning or not yet.
Labels are appended to data/labels.csv, pictures go to data/images/.

.MOV / HEVC videos (iPhone) are converted to MP4 automatically when OpenCV cannot
read them. Use --convert always to force it, or --convert never to skip it.
"""
import argparse
import csv
import os
import sys

import cv2

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.video_convert import ensure_readable
from src.workdir import work_from_model_dir

parser = argparse.ArgumentParser()
parser.add_argument("video")
parser.add_argument("--tag", required=True, help="participant or session ID, e.g. P01_session1 (use a new tag per video)")
parser.add_argument("--fps", type=float, default=3.0, help="pictures to keep per second of video")
parser.add_argument("--start", type=float, default=0.0, help="first second to use")
parser.add_argument("--end", type=float, default=None, help="last second to use")
parser.add_argument("--segments", default=None, help="CSV with start_s,end_s,head_label,body_label")
parser.add_argument("--margin", type=float, default=0.5, help="seconds to skip around each segment edge")
parser.add_argument("--images", default="data/images")
parser.add_argument("--labels", default="data/labels.csv")
parser.add_argument("--convert", choices=["auto", "always", "never"], default="auto",
                    help="auto = convert .MOV/HEVC videos only if OpenCV cannot read them")
parser.add_argument("--max-width", type=int, default=1920, help="shrink pictures wider than this")
args = parser.parse_args()
work_from_model_dir(args, parser, ["video", "segments", "images", "labels"])   # works from any folder

segments = []
if args.segments:
    with open(args.segments, newline="") as file:
        for row in csv.DictReader(file):
            segments.append((float(row["start_s"]), float(row["end_s"]),
                             row["head_label"].strip(), row["body_label"].strip()))


def label_for(time_s):
    """Return (head_label, body_label), or None to skip an unclear frame."""
    for start, end, head, body in segments:
        if start <= time_s <= end:
            if time_s - start < args.margin or end - time_s < args.margin:
                return None
            return head, body
    for start, end, _, _ in segments:
        if start - args.margin < time_s < start or end < time_s < end + args.margin:
            return None
    return "normal", "normal"


video_path = ensure_readable(args.video, args.convert)
video = cv2.VideoCapture(video_path)
if not video.isOpened():
    sys.exit(f"Cannot open the video: {args.video}")
video_fps = video.get(cv2.CAP_PROP_FPS) or 30
step = max(1, round(video_fps / args.fps))
print(f"Video runs at {video_fps:.0f} FPS, keeping every {step}th frame (about {video_fps / step:.1f} pictures per second).")

os.makedirs(args.images, exist_ok=True)
already_labelled = set()
write_header = not os.path.exists(args.labels)
if not write_header:
    with open(args.labels, newline="") as file:
        already_labelled = {row["image"] for row in csv.DictReader(file)}

labels_file = open(args.labels, "a", newline="")
writer = csv.writer(labels_file)
if write_header:
    writer.writerow(["image", "person_index", "head_label", "body_label", "participant"])

saved, skipped_unclear, frame_index = 0, 0, 0
while True:
    ok, frame = video.read()
    if not ok:
        break
    time_s = frame_index / video_fps
    frame_index += 1

    if time_s < args.start or (args.end is not None and time_s > args.end):
        continue
    if (frame_index - 1) % step != 0:
        continue

    labels = label_for(time_s) if args.segments else None
    if args.segments and labels is None:
        skipped_unclear += 1
        continue

    name = f"{args.tag}_{frame_index - 1:06d}.jpg"
    height, width = frame.shape[:2]
    if width > args.max_width:
        frame = cv2.resize(frame, (args.max_width, int(height * args.max_width / width)))
    cv2.imwrite(os.path.join(args.images, name), frame)
    saved += 1

    if labels and name not in already_labelled:
        writer.writerow([name, 0, labels[0], labels[1], args.tag])  # person_index 0 = the one person

labels_file.close()
video.release()
print(f"Saved {saved} pictures to {args.images}.")
if args.segments:
    print(f"Skipped {skipped_unclear} unclear frames near segment edges.")
    print(f"Labels appended to {args.labels}. This assumes exactly ONE person is visible in the video.")
else:
    print("Next: python scripts\\label_sheet.py --images data\\images")
