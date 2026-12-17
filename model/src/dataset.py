"""Build the training CSV (features + head_label + body_label + participant) from labelled pictures."""
import os

import cv2
import pandas as pd

from src.features import (FEATURE_NAMES, baseline_from_samples, baseline_sample, extract_features,
                          shoulder_midpoint_if_visible)
from src.pose import detect_people, load_pose_model


def build_dataset(labels_csv, images_dir, pose_model_path, out_csv, min_conf=0.3):
    labels = pd.read_csv(labels_csv)
    labels["head_label"] = labels["head_label"].fillna("normal")
    labels["body_label"] = labels["body_label"].fillna("normal")
    labels = labels.dropna(subset=["participant"])
    model = load_pose_model(pose_model_path)

    people_cache = {}  # image -> detected people, so each picture runs through YOLO once
    samples, skipped = [], 0

    # Pass 1: keypoints for every labelled person
    for row in labels.itertuples():
        if row.image not in people_cache:
            frame = cv2.imread(os.path.join(images_dir, row.image))
            people_cache[row.image] = detect_people(model, frame, track=False) if frame is not None else []

        people = people_cache[row.image]
        index = int(row.person_index)
        if index >= len(people):
            skipped += 1
            continue

        # Neighbors = the other people in the same picture.
        others = []
        for other_index, other in enumerate(people):
            if other_index == index:
                continue
            midpoint = shoulder_midpoint_if_visible(other["xy"], other["conf"], min_conf)
            if midpoint is not None:
                others.append(midpoint)

        samples.append({"xy": people[index]["xy"], "conf": people[index]["conf"], "others": others,
                        "head": str(row.head_label).strip(), "body": str(row.body_label).strip(),
                        "participant": str(row.participant)})

    # Baseline per participant = median over their pictures where both labels are "normal"
    baselines = {}
    for participant in {s["participant"] for s in samples}:
        normal = [baseline_sample(s["xy"]) for s in samples
                  if s["participant"] == participant and s["head"] == "normal" and s["body"] == "normal"
                  and extract_features(s["xy"], s["conf"], None, min_conf) is not None]
        baselines[participant] = baseline_from_samples(normal) if normal else None

    # Pass 2: features
    rows = []
    for s in samples:
        features = extract_features(s["xy"], s["conf"], baselines[s["participant"]], min_conf, s["others"])
        if features is None:
            skipped += 1
            continue
        rows.append(features + [s["head"], s["body"], s["participant"]])

    columns = FEATURE_NAMES + ["head_label", "body_label", "participant"]
    pd.DataFrame(rows, columns=columns).to_csv(out_csv, index=False)
    print(f"Saved {len(rows)} samples to {out_csv} (skipped {skipped}: person not found or shoulders not visible)")
