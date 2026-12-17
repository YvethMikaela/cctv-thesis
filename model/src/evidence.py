import os
from collections import deque
from datetime import datetime

import cv2


def save_evidence(frame, box, track_id, behavior, out_dir):
    """Save the frame with the flagged student boxed and labelled. Returns the file path."""
    os.makedirs(out_dir, exist_ok=True)
    image = frame.copy()
    x1, y1, x2, y2 = [int(v) for v in box]
    cv2.rectangle(image, (x1, y1), (x2, y2), (0, 0, 255), 3)
    cv2.putText(image, f"ID {track_id}: {behavior}", (x1, max(y1 - 10, 20)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)

    name = f"{datetime.now():%Y%m%d_%H%M%S_%f}_id{track_id}_{behavior}.jpg"
    path = os.path.join(out_dir, name)
    cv2.imwrite(path, image)
    return path


class ClipBuffer:
    """Keeps the last few seconds of frames so a clip BEFORE the alert can be saved (CCTV-style replay)."""

    def __init__(self, seconds, fps, max_width=960):
        self.fps = fps
        self.max_width = max_width
        self.frames = deque(maxlen=int(seconds * fps))
        self._last_kept = None

    def add(self, frame, timestamp=None):
        """Keep at most `fps` frames per second of real time, so a saved clip
        is really `seconds` long and plays at normal speed, whatever the
        camera's frame rate. Without a timestamp every frame is kept."""
        if timestamp is not None:
            if self._last_kept is not None and timestamp - self._last_kept < 1.0 / self.fps - 1e-6:
                return
            self._last_kept = timestamp
        height, width = frame.shape[:2]
        if width > self.max_width:
            scale = self.max_width / width
            frame = cv2.resize(frame, (self.max_width, int(height * scale)))
        self.frames.append(frame.copy())

    def save(self, out_dir, track_id, behavior):
        name = f"{datetime.now():%Y%m%d_%H%M%S_%f}_id{track_id}_{behavior}.mp4"
        return self.save_to(os.path.join(out_dir, name))

    def save_to(self, path):
        """Write the buffered frames to `path` (.mp4). Returns the path, or None if empty."""
        if not self.frames:
            return None
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        height, width = self.frames[0].shape[:2]
        writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), self.fps, (width, height))
        for frame in self.frames:
            writer.write(frame)
        writer.release()
        return path

    def clear(self):
        self.frames.clear()
        self._last_kept = None
