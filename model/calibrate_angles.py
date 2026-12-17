"""
STEP 6: measure what head-turn angle gives what number, for YOUR camera and seat.
Put this file in the project root, then run:

    python trial_5_calibrate_angles.py            (or add a camera number: ... 1)

The screen tells you which angle to turn your head to. Hold the pose still,
press SPACE, and keep still for about one second. It then moves to the next angle.
Press q to stop early. Results go to calibration_angles.csv.

Angle convention (same as the labels): turning toward the RIGHT side of the screen
is positive, toward the LEFT side is negative. 0 = how you sit while taking an exam.
"""
import csv
import statistics
import sys

import cv2

from src.features import FEATURE_NAMES, extract_features
from src.pose import detect_people, load_pose_model

FRAMES_PER_ANGLE = 30
ANGLES = [0, 15, 30, 45, 60, 90, -15, -30, -45, -60, -90]
NOSE_X = FEATURE_NAMES.index("nose_offset_x")

camera_index = int(sys.argv[1]) if len(sys.argv) > 1 else 0
camera = cv2.VideoCapture(camera_index)
model = load_pose_model("models/yolo11n-pose.pt")

results = []       # (angle, median, lowest, highest, count)
step = 0
collecting = False
samples = []

while step < len(ANGLES):
    ok, frame = camera.read()
    if not ok:
        break

    # Use the biggest person in the picture (you)
    people = detect_people(model, frame, track=False)
    live_value = None
    if people:
        person = max(people, key=lambda p: (p["box"][2] - p["box"][0]) * (p["box"][3] - p["box"][1]))
        features = extract_features(person["xy"], person["conf"])
        if features is not None:
            live_value = features[NOSE_X]

    if collecting and live_value is not None:
        samples.append(live_value)
        if len(samples) >= FRAMES_PER_ANGLE:
            results.append((ANGLES[step], statistics.median(samples), min(samples), max(samples), len(samples)))
            print(f"{ANGLES[step]:>4} deg -> nose_offset_x = {statistics.median(samples):+.2f}")
            step += 1
            collecting, samples = False, []
            continue

    angle = ANGLES[step]
    side = "RIGHT side of the screen" if angle > 0 else "LEFT side of the screen" if angle < 0 else "straight (exam posture)"
    lines = [f"Angle {step + 1}/{len(ANGLES)}: turn about {abs(angle)} deg, {side}",
             "Hold still, then press SPACE" if not collecting else f"Recording... {len(samples)}/{FRAMES_PER_ANGLE}",
             f"live nose_offset_x: {live_value:+.2f}" if live_value is not None else "no person / shoulders not visible"]
    for i, line in enumerate(lines):
        cv2.putText(frame, line, (10, 30 + 30 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    cv2.imshow("trial 5 - angle calibration (q to stop)", frame)

    key = cv2.waitKey(1) & 0xFF
    if key == ord("q"):
        break
    if key == ord(" ") and not collecting:
        collecting, samples = True, []

camera.release()
cv2.destroyAllWindows()

if not results:
    sys.exit("No readings were recorded.")

with open("calibration_angles.csv", "w", newline="") as file:
    writer = csv.writer(file)
    writer.writerow(["angle_deg", "nose_offset_x_median", "lowest", "highest", "frames"])
    for angle, median, low, high, count in sorted(results):
        writer.writerow([angle, round(median, 3), round(low, 3), round(high, 3), count])

print("\n angle   nose_offset_x (median)   range")
for angle, median, low, high, _ in sorted(results):
    print(f"{angle:>5}   {median:>+10.2f}             {low:+.2f} to {high:+.2f}")

# Left and right averaged, as a starting point for a gate
by_angle = {angle: median for angle, median, *_ in results}
print("\nStarting points for a threshold (average of left and right):")
for angle in (15, 30, 45, 60, 90):
    if angle in by_angle and -angle in by_angle:
        print(f"  turn of {angle:>2} deg  ->  |nose_offset_x| about {(abs(by_angle[angle]) + abs(by_angle[-angle])) / 2:.2f}")
print("\nSaved calibration_angles.csv")