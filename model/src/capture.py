import os
import time

import cv2

from src.video_convert import ensure_readable


def read_frames(source, on_lost=None, retry_seconds=3.0):
    """
    Yield (frame, timestamp_seconds) from a webcam, RTSP URL or video file.

    Video file: stops at the end.
    Live camera: when a frame cannot be read, calls on_lost() (e.g. to report the camera
    offline), waits retry_seconds, reopens the source and continues. It never stops by itself.
    """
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
                if is_file:
                    break
                print(f"[warning] lost video source {source}, retrying every {retry_seconds:.0f} s")
                if on_lost is not None:
                    on_lost()
                cap.release()
                while True:
                    time.sleep(retry_seconds)
                    cap = cv2.VideoCapture(source)
                    if cap.isOpened():
                        ok, frame = cap.read()
                        if ok:
                            print(f"[info] video source {source} is back")
                            break
                    cap.release()
            # For files use video time (needed for evaluation); for live use wall time.
            timestamp = frame_index / fps if is_file else time.time() - start_time
            yield frame, timestamp
            frame_index += 1
    finally:
        cap.release()
