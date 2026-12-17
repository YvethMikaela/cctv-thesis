import numpy as np


def load_pose_model(path):
    from ultralytics import YOLO  # imported here so other modules work without it
    return YOLO(path)


def detect_people(model, frame, track=True):
    """
    Return a list of people in the frame:
        {"track_id": int, "box": [x1, y1, x2, y2], "box_conf": float,
         "xy": (17, 2), "conf": (17,)}

    track=True  -> video: uses ByteTrack, IDs stay the same across frames.
    track=False -> still pictures: people are sorted left to right, and
                   track_id is their position in that order.
    """
    if track:
        result = model.track(frame, persist=True, tracker="bytetrack.yaml", verbose=False)[0]
    else:
        result = model(frame, verbose=False)[0]

    if result.boxes is None or result.keypoints is None or len(result.boxes) == 0:
        return []

    boxes = result.boxes.xyxy.cpu().numpy()
    box_conf = result.boxes.conf.cpu().numpy() if result.boxes.conf is not None else np.ones(len(boxes))
    keypoints_xy = result.keypoints.xy.cpu().numpy()
    if result.keypoints.conf is not None:
        keypoints_conf = result.keypoints.conf.cpu().numpy()
    else:
        keypoints_conf = np.ones(keypoints_xy.shape[:2])
    ids = result.boxes.id.cpu().numpy().astype(int) if result.boxes.id is not None else None

    people = []
    for i in range(len(boxes)):
        people.append({
            "track_id": int(ids[i]) if ids is not None else i,
            "box": boxes[i].tolist(),
            "box_conf": float(box_conf[i]),  # YOLO person score, not a cheating score
            "xy": keypoints_xy[i],
            "conf": keypoints_conf[i],
        })

    if not track:
        people.sort(key=lambda p: (p["box"][0] + p["box"][2]) / 2)
        for index, person in enumerate(people):
            person["track_id"] = index
    return people
