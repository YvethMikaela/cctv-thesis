"""
Turn the 17 COCO keypoints of one person into numbers the classifiers can use.

Everything is divided by shoulder width, so it does not matter how far
the student is from the camera.

Left/right in this project means LEFT/RIGHT AS SEEN IN THE IMAGE.
"""
import numpy as np

NOSE, L_EYE, R_EYE, L_EAR, R_EAR = 0, 1, 2, 3, 4
L_SHOULDER, R_SHOULDER, L_ELBOW, R_ELBOW, L_WRIST, R_WRIST = 5, 6, 7, 8, 9, 10

KEYPOINT_NAMES = [
    "nose", "l_eye", "r_eye", "l_ear", "r_ear",
    "l_shoulder", "r_shoulder", "l_elbow", "r_elbow", "l_wrist", "r_wrist",
]

FEATURE_NAMES = [
    "nose_offset_x",        # head turn left/right (nose vs shoulder midpoint)
    "nose_offset_y",
    "left_elbow_angle",     # arm extension
    "right_elbow_angle",
    "left_wrist_dx",        # wrist position relative to its shoulder
    "left_wrist_dy",
    "right_wrist_dx",
    "right_wrist_dy",
    "shoulder_tilt",
    "lean",                 # shoulder midpoint shift from this student's baseline
    "head_extension",       # nose-to-shoulder distance vs baseline (peeking forward)
    "scale_change",         # shoulder width vs baseline (moving toward the camera)
    "neighbor_gap",         # distance to the nearest side-by-side student
    "wrist_to_neighbor",    # nearest wrist to that student's shoulders
    "lean_toward_neighbor", # lean, positive when leaning toward that student
] + [f"conf_{name}" for name in KEYPOINT_NAMES]

# Each classifier only sees the features that matter for its behaviors.
HEAD_FEATURES = [
    "nose_offset_x", "nose_offset_y", "shoulder_tilt", "head_extension", "scale_change",
    "conf_nose", "conf_l_eye", "conf_r_eye", "conf_l_ear", "conf_r_ear",
]
BODY_FEATURES = [
    "left_elbow_angle", "right_elbow_angle",
    "left_wrist_dx", "left_wrist_dy", "right_wrist_dx", "right_wrist_dy",
    "shoulder_tilt", "lean", "scale_change",
    "neighbor_gap", "wrist_to_neighbor", "lean_toward_neighbor",
    "conf_l_shoulder", "conf_r_shoulder", "conf_l_elbow", "conf_r_elbow",
    "conf_l_wrist", "conf_r_wrist",
]

NO_NEIGHBOR = 10.0           # value used when nobody sits beside the student
SAME_ROW_TOLERANCE = 1.0     # a neighbor counts as "beside" if within 1 shoulder width vertically


def shoulder_midpoint_and_width(xy):
    left, right = xy[L_SHOULDER], xy[R_SHOULDER]
    midpoint = (left + right) / 2
    width = float(np.linalg.norm(left - right)) + 1e-6
    return midpoint, width


def shoulder_midpoint_if_visible(xy, conf, min_conf):
    """Used to tell each student where the others are sitting."""
    if not keypoints_visible(conf, [L_SHOULDER, R_SHOULDER], min_conf):
        return None
    return (xy[L_SHOULDER] + xy[R_SHOULDER]) / 2


def elbow_angle(shoulder, elbow, wrist):
    """Angle at the elbow in degrees. About 180 = fully straight arm."""
    upper_arm = shoulder - elbow
    forearm = wrist - elbow
    cosine = np.dot(upper_arm, forearm) / (np.linalg.norm(upper_arm) * np.linalg.norm(forearm) + 1e-6)
    return float(np.degrees(np.arccos(np.clip(cosine, -1, 1))))


def keypoints_visible(conf, indices, min_conf):
    return all(conf[i] >= min_conf for i in indices)


def nearest_side_neighbor(midpoint, width, other_midpoints):
    """Closest student sitting beside this one (roughly the same row). Returns (midpoint, distance) or (None, None)."""
    best, best_distance = None, None
    for other in other_midpoints or []:
        offset = other - midpoint
        if abs(offset[1]) > SAME_ROW_TOLERANCE * width:
            continue
        distance = float(np.linalg.norm(offset))
        if best is None or distance < best_distance:
            best, best_distance = other, distance
    return best, best_distance


# ---------- baseline: how this student normally sits ----------

def baseline_sample(xy):
    midpoint, width = shoulder_midpoint_and_width(xy)
    head_distance = float(np.linalg.norm(xy[NOSE] - midpoint)) / width
    return [float(midpoint[0]), width, head_distance]


def baseline_from_samples(samples):
    mid_x, width, head_distance = np.median(np.array(samples), axis=0)
    return {
        "shoulder_mid_x": float(mid_x),
        "shoulder_width": float(width),
        "head_distance": float(head_distance),
    }


class Baseline:
    """Collects the first N frames of a student, then freezes the median."""

    def __init__(self, n_frames):
        self.n_frames = n_frames
        self.samples = []
        self.values = None

    @property
    def ready(self):
        return self.values is not None

    def add(self, xy, conf, min_conf):
        if self.ready:
            return
        if not keypoints_visible(conf, [NOSE, L_SHOULDER, R_SHOULDER], min_conf):
            return
        self.samples.append(baseline_sample(xy))
        if len(self.samples) >= self.n_frames:
            self.values = baseline_from_samples(self.samples)


# ---------- features ----------

def extract_features(xy, conf, baseline=None, min_conf=0.3, other_midpoints=None):
    """
    Return a list of numbers in FEATURE_NAMES order, or None if shoulders are not visible.
    other_midpoints = shoulder midpoints of the OTHER students in the same frame.
    """
    if not keypoints_visible(conf, [L_SHOULDER, R_SHOULDER], min_conf):
        return None

    midpoint, width = shoulder_midpoint_and_width(xy)
    nose_offset = (xy[NOSE] - midpoint) / width
    left_wrist = (xy[L_WRIST] - xy[L_SHOULDER]) / width
    right_wrist = (xy[R_WRIST] - xy[R_SHOULDER]) / width
    shoulder_tilt = (xy[R_SHOULDER][1] - xy[L_SHOULDER][1]) / width

    lean, head_extension, scale_change = 0.0, 1.0, 1.0
    if baseline is not None:
        lean = (midpoint[0] - baseline["shoulder_mid_x"]) / width
        head_distance = float(np.linalg.norm(xy[NOSE] - midpoint)) / width
        head_extension = head_distance / (baseline["head_distance"] + 1e-6)
        scale_change = width / baseline["shoulder_width"]

    neighbor_gap, wrist_to_neighbor, lean_toward_neighbor = NO_NEIGHBOR, NO_NEIGHBOR, 0.0
    neighbor, distance = nearest_side_neighbor(midpoint, width, other_midpoints)
    if neighbor is not None:
        neighbor_gap = distance / width
        wrist_to_neighbor = min(np.linalg.norm(xy[L_WRIST] - neighbor),
                                np.linalg.norm(xy[R_WRIST] - neighbor)) / width
        lean_toward_neighbor = lean * float(np.sign(neighbor[0] - midpoint[0]))

    features = [
        nose_offset[0], nose_offset[1],
        elbow_angle(xy[L_SHOULDER], xy[L_ELBOW], xy[L_WRIST]),
        elbow_angle(xy[R_SHOULDER], xy[R_ELBOW], xy[R_WRIST]),
        left_wrist[0], left_wrist[1],
        right_wrist[0], right_wrist[1],
        shoulder_tilt,
        lean, head_extension, scale_change,
        neighbor_gap, wrist_to_neighbor, lean_toward_neighbor,
    ]
    features += [float(conf[i]) for i in range(len(KEYPOINT_NAMES))]
    return [float(value) for value in features]
