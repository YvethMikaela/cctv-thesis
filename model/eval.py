"""
Event-level evaluation on recorded test videos.

ground_truth.csv columns:  video,behavior,start_s,end_s
An alert counts as correct if it has the same behavior and fires between
(start_s - tolerance) and (end_s + tolerance).

    python eval.py --truth data/ground_truth.csv --tolerance 2.0

Outputs (in evaluation/events/):
    metrics.csv, test_results.csv, confusion_matrix.png, efficiency.txt
"""
import argparse
import os
import time
from collections import defaultdict

import pandas as pd

from src.capture import read_frames
from src.config import load_config
from src.pipeline import Pipeline
from src.reporting import save_confusion_matrix
from src.workdir import work_from_model_dir

parser = argparse.ArgumentParser()
parser.add_argument("--config", default="configs/config.yaml")
parser.add_argument("--truth", default="data/ground_truth.csv")
parser.add_argument("--tolerance", type=float, default=2.0)
parser.add_argument("--out", default="evaluation/events")
args = parser.parse_args()
work_from_model_dir(args, parser, ["config", "truth", "out"])   # works from any folder


def category_of(behavior):
    return "head" if behavior.startswith("head_") else "body"


def in_window(event, gt):
    return gt["start_s"] - args.tolerance <= event["video_time_s"] <= gt["end_s"] + args.tolerance


config = load_config(args.config)
truth = pd.read_csv(args.truth)
pipeline = Pipeline(config, save_files=False)
os.makedirs(args.out, exist_ok=True)

counts = defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0})
confusion = defaultdict(int)  # (true, predicted) -> count
result_rows = []
frames, total_time = 0, 0.0

for video, video_truth in truth.groupby("video"):
    pipeline.reset()
    events = []
    for frame, timestamp in read_frames(video):
        start = time.perf_counter()
        frame_events, _ = pipeline.process(frame, timestamp)
        total_time += time.perf_counter() - start
        frames += 1
        events += frame_events

    ground_truth = video_truth.to_dict("records")
    gt_status = [None] * len(ground_truth)
    event_status = [None] * len(events)

    # Pass 1: same behavior inside the time window = correct detection
    for e, event in enumerate(events):
        for g, gt in enumerate(ground_truth):
            if gt_status[g] is None and gt["behavior"] == event["behavior"] and in_window(event, gt):
                gt_status[g], event_status[e] = "TP", "TP"
                break

    # Pass 2: wrong behavior of the same kind (head vs head, body vs body) = confusion
    for e, event in enumerate(events):
        if event_status[e]:
            continue
        event_status[e] = "FP"
        confusion[("none", event["behavior"])] += 1  # default: false alarm
        for g, gt in enumerate(ground_truth):
            if (gt_status[g] is None and in_window(event, gt)
                    and category_of(gt["behavior"]) == category_of(event["behavior"])):
                gt_status[g] = "confused"
                confusion[("none", event["behavior"])] -= 1
                confusion[(gt["behavior"], event["behavior"])] += 1
                break

    for e, event in enumerate(events):
        if event_status[e] == "TP":
            counts[event["behavior"]]["tp"] += 1
            confusion[(event["behavior"], event["behavior"])] += 1
        else:
            counts[event["behavior"]]["fp"] += 1
        result_rows.append({"video": video, "type": "alert", "behavior": event["behavior"],
                            "time_s": event["video_time_s"], "outcome": event_status[e],
                            "confidence": event["confidence"]})

    for g, gt in enumerate(ground_truth):
        if gt_status[g] is None:
            confusion[(gt["behavior"], "missed")] += 1
        if gt_status[g] != "TP":
            counts[gt["behavior"]]["fn"] += 1
        result_rows.append({"video": video, "type": "ground_truth", "behavior": gt["behavior"],
                            "time_s": f"{gt['start_s']}-{gt['end_s']}",
                            "outcome": {"TP": "detected", "confused": "wrong behavior", None: "missed"}[gt_status[g]],
                            "confidence": ""})


def metrics(tp, fp, fn):
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


rows, total = [], {"tp": 0, "fp": 0, "fn": 0}
print(f"\n{'behavior':<22}{'TP':>4}{'FP':>4}{'FN':>4}{'prec':>8}{'recall':>8}{'F1':>8}")
for behavior, c in sorted(counts.items()):
    p, r, f = metrics(**c)
    print(f"{behavior:<22}{c['tp']:>4}{c['fp']:>4}{c['fn']:>4}{p:>8.2f}{r:>8.2f}{f:>8.2f}")
    rows.append({"behavior": behavior, **c, "precision": p, "recall": r, "f1": f})
    for key in total:
        total[key] += c[key]
p, r, f = metrics(**total)
print(f"{'ALL':<22}{total['tp']:>4}{total['fp']:>4}{total['fn']:>4}{p:>8.2f}{r:>8.2f}{f:>8.2f}")
rows.append({"behavior": "ALL", **total, "precision": p, "recall": r, "f1": f})

pd.DataFrame(rows).round(3).to_csv(os.path.join(args.out, "metrics.csv"), index=False)
pd.DataFrame(result_rows).to_csv(os.path.join(args.out, "test_results.csv"), index=False)

# Confusion matrix: rows = what really happened, columns = what the system did.
behaviors = sorted({b for pair in confusion for b in pair} - {"none", "missed"})
row_labels, col_labels = behaviors + ["none"], behaviors + ["missed"]
matrix = [[confusion.get((t, p_), 0) for p_ in col_labels] for t in row_labels]
save_confusion_matrix(matrix, row_labels, col_labels, os.path.join(args.out, "confusion_matrix.png"),
                      "Event-level confusion (none = no behavior happened)",
                      ylabel="True behavior", xlabel="System output")

if frames:
    summary = (f"frames: {frames}\nFPS: {frames / total_time:.1f}\n"
               f"latency per frame: {total_time / frames * 1000:.0f} ms\n"
               f"average per stage: {pipeline.stage_report()}\n")
    print("\nEfficiency:\n" + summary)
    with open(os.path.join(args.out, "efficiency.txt"), "w") as file:
        file.write(summary)
print(f"Saved results to {args.out}/")
