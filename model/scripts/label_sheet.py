"""
Prepare pictures for labelling.

    python scripts/label_sheet.py --images data/images

For every picture it saves a copy in data/annotated/ with a number drawn on each
detected person, and it writes data/labels_template.csv with head_label and
body_label already set to "normal". Open the annotated pictures, change only the
labels that apply, fill in the `participant` column, and save as data/labels.csv.

head_label: normal, head_left, head_right, head_behind, head_forward_peek
body_label: normal, arm_extended, lean
(left/right as seen in the image)
"""
import argparse
import os
import sys

import cv2
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.config import load_config
from src.pose import detect_people, load_pose_model
from src.workdir import work_from_model_dir

parser = argparse.ArgumentParser()
parser.add_argument("--config", default="configs/config.yaml")
parser.add_argument("--images", default="data/images")
parser.add_argument("--out", default="data/annotated")
parser.add_argument("--template", default="data/labels_template.csv")
args = parser.parse_args()
work_from_model_dir(args, parser, ["config", "images", "out", "template"])   # works from any folder

config = load_config(args.config)
model = load_pose_model(config["models"]["pose"])
os.makedirs(args.out, exist_ok=True)

rows = []
for name in sorted(os.listdir(args.images)):
    if not name.lower().endswith((".jpg", ".jpeg", ".png")):
        continue
    frame = cv2.imread(os.path.join(args.images, name))
    if frame is None:
        continue
    for person in detect_people(model, frame, track=False):
        x1, y1, x2, y2 = [int(v) for v in person["box"]]
        cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 0), 2)
        cv2.putText(frame, str(person["track_id"]), (x1 + 5, y1 + 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 255, 255), 3)
        rows.append({"image": name, "person_index": person["track_id"], "head_label": "normal", "body_label": "normal", "participant": ""})
    cv2.imwrite(os.path.join(args.out, name), frame)

pd.DataFrame(rows).to_csv(args.template, index=False)
print(f"Wrote {len(rows)} rows to {args.template}. Annotated pictures are in {args.out}/")
