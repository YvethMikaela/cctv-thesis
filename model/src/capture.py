import os
import time

import cv2

from src.video_convert import ensure_readable


def read_frames(source):
    """Yield (frame, timestamp_seconds) from a webcam, RTSP URL or video file."""
    if isinstance(source, str) and source.isdigit():
        source = int(source)
    elif isinstance(source, str) and os.path.isfile(source):
        source = ensure_readable(source)  # converts .MOV/HEVC videos if OpenCV cannot read them

    cap = cv2.VideoCapture(source)
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video source: {source}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    is_file = isinstance(source, str) and os.path.isfile(source)
    start_time = time.time()
    frame_index = 0

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            # For files use video time (needed for evaluation); for live use wall time.
            timestamp = frame_index / fps if is_file else time.time() - start_time
            yield frame, timestamp
            frame_index += 1
    finally:
        cap.release()
