import os
import re
import threading
import time

import cv2

from src.video_convert import ensure_readable

# RTSP over TCP: UDP drops packets on busy networks/Wi-Fi, which gives grey or smeared frames.
# setdefault: a value already set in the shell wins.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

NETWORK_TIMEOUT_MS = 5000   # give up opening/reading a network camera after 5 s instead of ~30 s


def hide_password(source):
    """
    Hide the login so logs never show it:
    rtsp://user:secret@host/...      -> rtsp://***@host/...
    rtsp://host/...&password=secret&... -> rtsp://host/...&password=***&...
    """
    if not isinstance(source, str):
        return source
    source = re.sub(r"//[^/]*@", "//***@", source)
    return re.sub(r"(?i)(password|pwd|pass)=[^&?]*", r"\1=***", source)


def open_capture(source):
    if isinstance(source, str) and source.lower().startswith(("rtsp://", "rtsps://")):
        return cv2.VideoCapture(source, cv2.CAP_FFMPEG,
                                [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, NETWORK_TIMEOUT_MS,
                                 cv2.CAP_PROP_READ_TIMEOUT_MSEC, NETWORK_TIMEOUT_MS])
    return cv2.VideoCapture(source)


def read_frames(source, on_lost=None, retry_seconds=3.0):
    """
    Yield (frame, timestamp_seconds) from a webcam, RTSP URL or video file.

    Video file: every frame in order, stops at the end; timestamp = video time.
    Live camera: a background thread keeps reading and only the NEWEST frame is yielded,
    so a pipeline slower than the camera skips frames instead of falling behind real time.
    When the camera is lost, on_lost() is called (e.g. to report it offline) and the camera
    is reopened every retry_seconds. It never stops by itself. Timestamp = wall time.
    """
    if isinstance(source, str) and source.isdigit():
        source = int(source)
    elif isinstance(source, str) and os.path.isfile(source):
        source = ensure_readable(source)  # converts .MOV/HEVC videos if OpenCV cannot read them

    cap = open_capture(source)
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video source: {hide_password(source)}")

    if isinstance(source, str) and os.path.isfile(source):
        yield from _file_frames(cap)
    else:
        yield from _LiveReader(source, cap, retry_seconds).frames(on_lost)


def _file_frames(cap):
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    frame_index = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            yield frame, frame_index / fps   # video time: needed for evaluation
            frame_index += 1
    finally:
        cap.release()


class _LiveReader:
    """Reads a live camera in a thread and keeps only the latest frame."""

    def __init__(self, source, cap, retry_seconds):
        self.source = source
        self.retry_seconds = retry_seconds
        self.start_time = time.time()
        self._condition = threading.Condition()
        self._stop = threading.Event()
        self._frame = None
        self._timestamp = 0.0
        self._sequence = 0      # +1 for every frame read
        self._losses = 0        # +1 every time the camera is lost
        self._thread = threading.Thread(target=self._run, args=(cap,), daemon=True)
        self._thread.start()

    def _publish(self, frame):
        with self._condition:
            self._frame = frame
            self._timestamp = time.time() - self.start_time
            self._sequence += 1
            self._condition.notify_all()

    def _run(self, cap):
        name = hide_password(self.source)
        while not self._stop.is_set():
            ok, frame = cap.read()
            if ok:
                self._publish(frame)
                continue
            print(f"[warning] lost video source {name}, retrying every {self.retry_seconds:g} s")
            with self._condition:
                self._losses += 1
                self._condition.notify_all()
            cap.release()
            while not self._stop.wait(self.retry_seconds):
                cap = open_capture(self.source)
                if cap.isOpened():
                    ok, frame = cap.read()
                    if ok:
                        print(f"[info] video source {name} is back")
                        self._publish(frame)
                        break
                cap.release()
        cap.release()

    def frames(self, on_lost):
        seen_sequence, seen_losses = 0, 0
        try:
            while True:
                with self._condition:
                    # Short timeouts keep Ctrl+C working while waiting.
                    while (self._sequence == seen_sequence and self._losses == seen_losses
                           and self._thread.is_alive()):
                        self._condition.wait(0.5)
                    if not self._thread.is_alive():
                        return
                    losses = self._losses
                    new_frame = self._sequence != seen_sequence
                    frame, timestamp = self._frame, self._timestamp
                    seen_sequence = self._sequence
                # on_lost runs here, in the caller's thread, not in the reader thread.
                if losses != seen_losses:
                    seen_losses = losses
                    if on_lost is not None:
                        on_lost()
                if new_frame:
                    yield frame, timestamp
        finally:
            self._stop.set()
            self._thread.join(timeout=NETWORK_TIMEOUT_MS / 1000 + 1)
