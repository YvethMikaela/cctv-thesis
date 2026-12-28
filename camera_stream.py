"""
COMPROCTOR - IP camera integration (Video Acquisition module)

What this file does:
  1. CameraStream  - reads an RTSP stream in a background thread, always keeps
                     only the newest frame (no lag buildup), reconnects if the
                     camera drops.
  2. start_recorder - records the camera's main stream to 5-minute MP4 files
                     using ffmpeg with no re-encoding (near-zero CPU). This is
                     the "CCTV" footage the proctor rewatches.
  3. extract_clip  - cuts a short clip around an alert timestamp from those
                     recordings, so the app can show what happened.
  4. main()        - demo: opens both cameras, shows them side by side.

Cameras come from the model's camera configs (model/configs/cam01.yaml, ...):
  camera.source         -> live view / inference
  camera.record_source  -> recording (optional; camera.source if missing)
The password is filled in from the environment variable in the config
(PowerShell: $env:CAM01_PASSWORD = "..."), the same as for run.py.

Requirements:
  pip install opencv-python
  ffmpeg installed and on PATH (for recording/clips)
"""

import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent
MODEL_DIR = ROOT / "model"
sys.path.insert(0, str(MODEL_DIR))
# Same camera opening as the pipeline: RTSP over TCP, 5 s open/read timeouts, hidden passwords.
from src.capture import NETWORK_TIMEOUT_MS, hide_password, open_capture  # noqa: E402
from src.config import load_config  # noqa: E402

# ---------------------------------------------------------------------------
# Which cameras to use: display name -> model config. Edit only this.
# ---------------------------------------------------------------------------
CAMERA_CONFIGS = {
    "front": MODEL_DIR / "configs" / "cam01.yaml",
    # "overhead": MODEL_DIR / "configs" / "cam02.yaml",
}

RECORDINGS_DIR = ROOT / "recordings"
SEGMENT_SECONDS = 300  # one recording file per 5 minutes


def load_cameras():
    """{name: (view_url, record_url)} from the camera configs."""
    cameras = {}
    for name, path in CAMERA_CONFIGS.items():
        try:
            camera = load_config(path)["camera"]
        except RuntimeError as error:       # e.g. CAM01_PASSWORD not set
            raise SystemExit(str(error))
        cameras[name] = (camera["source"], camera.get("record_source", camera["source"]))
    return cameras


class CameraStream:
    """Grabs frames from one RTSP camera in a background thread."""

    def __init__(self, name, url, reconnect_delay=2.0):
        self.name = name
        self.url = url
        self.reconnect_delay = reconnect_delay

        self.frame = None
        self.frame_time = 0.0      # time.time() when the frame arrived
        self.connected = False

        self._lock = threading.Lock()
        self._running = False
        self._thread = None

    def start(self):
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=3)

    def read(self):
        """Return (frame, timestamp). frame is None if nothing received yet."""
        with self._lock:
            if self.frame is None:
                return None, 0.0
            return self.frame.copy(), self.frame_time

    def is_stale(self, max_age=2.0):
        """True if no new frame for max_age seconds (camera frozen/dropped)."""
        return time.time() - self.frame_time > max_age

    def _loop(self):
        while self._running:
            cap = open_capture(self.url)   # TCP + 5 s timeouts instead of 30 s hangs

            if not cap.isOpened():
                print(f"[{self.name}] cannot connect, retrying in {self.reconnect_delay}s")
                self.connected = False
                time.sleep(self.reconnect_delay)
                continue

            print(f"[{self.name}] connected")
            self.connected = True

            while self._running:
                ok, frame = cap.read()
                if not ok:
                    print(f"[{self.name}] stream lost, reconnecting")
                    break
                with self._lock:
                    self.frame = frame
                    self.frame_time = time.time()

            self.connected = False
            cap.release()
            time.sleep(self.reconnect_delay)


def read_synced(streams, max_skew=0.2):
    """
    Get one frame from every camera, only if they were captured within
    max_skew seconds of each other. Returns dict {name: frame} or None.
    Use this when the overhead and front views must describe the same moment.
    """
    results = {name: s.read() for name, s in streams.items()}
    times = [t for _, t in results.values()]

    if any(frame is None for frame, _ in results.values()):
        return None
    if max(times) - min(times) > max_skew:
        return None
    return {name: frame for name, (frame, _) in results.items()}


# ---------------------------------------------------------------------------
# Recording (CCTV footage) and clip extraction
# ---------------------------------------------------------------------------
def start_recorder(name, url):
    """
    Record the main stream into time-named MP4 segments, e.g.
    recordings/front/front_20261218_154200.mp4
    '-c copy' means no re-encoding, so this barely uses CPU/GPU.
    Returns the ffmpeg process; call .terminate() to stop.
    """
    out_dir = RECORDINGS_DIR / name
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        "ffmpeg", "-loglevel", "error",
        "-rtsp_transport", "tcp",
        "-timeout", str(NETWORK_TIMEOUT_MS * 1000),   # microseconds: give up after 5 s of silence
        "-i", url,
        "-c", "copy",
        "-an",                                  # drop audio
        "-f", "segment",
        "-segment_time", str(SEGMENT_SECONDS),
        "-reset_timestamps", "1",
        "-strftime", "1",
        str(out_dir / f"{name}_%Y%m%d_%H%M%S.mp4"),
    ]
    # ffmpeg puts the input URL (with the password) in its error messages,
    # so its output goes through hide_password() before it is printed.
    process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               text=True, errors="replace")

    def forward_errors():
        for line in process.stderr:
            print(f"[{name} recorder] {hide_password(line.rstrip())}")

    threading.Thread(target=forward_errors, daemon=True).start()
    return process


def extract_clip(name, alert_time, before=5, after=5):
    """
    Cut a clip from `before` seconds to `after` seconds around alert_time
    (a datetime). Returns the clip path, or None if no recording covers it.
    Note: call this at least `after` seconds after the alert, and the clip
    must not cross into the next segment file (fine for a 10 s clip).
    """
    out_dir = RECORDINGS_DIR / name
    segments = sorted(out_dir.glob(f"{name}_*.mp4"))

    # Find the segment whose start time is the latest one before the alert
    chosen, chosen_start = None, None
    for seg in segments:
        stamp = seg.stem.replace(f"{name}_", "")
        seg_start = datetime.strptime(stamp, "%Y%m%d_%H%M%S")
        if seg_start <= alert_time:
            chosen, chosen_start = seg, seg_start

    if chosen is None:
        return None

    offset = max(0.0, (alert_time - chosen_start).total_seconds() - before)
    clip_dir = RECORDINGS_DIR / "clips"
    clip_dir.mkdir(parents=True, exist_ok=True)
    clip_path = clip_dir / f"{name}_{alert_time:%Y%m%d_%H%M%S}.mp4"

    cmd = [
        "ffmpeg", "-loglevel", "error", "-y",
        "-ss", f"{offset:.2f}",
        "-i", str(chosen),
        "-t", str(before + after),
        "-c", "copy",
        str(clip_path),
    ]
    subprocess.run(cmd, check=True)
    return clip_path


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------
def main():
    cameras = load_cameras()
    streams = {
        name: CameraStream(name, view_url).start()
        for name, (view_url, _) in cameras.items()
    }
    recorders = [start_recorder(name, record_url) for name, (_, record_url) in cameras.items()
                 if isinstance(record_url, str) and record_url.lower().startswith("rtsp")]

    print("Press q to quit")
    try:
        while True:
            frames = read_synced(streams)
            if frames is None:
                time.sleep(0.01)
                continue

            # >>> Your pipeline goes here: person detection, tracking, pose, etc.
            # for name, frame in frames.items():
            #     results = model(frame)

            # Show both views side by side (resized to the same height)
            views = [cv2.resize(f, (640, 360)) for f in frames.values()]
            cv2.imshow("COMPROCTOR - cameras", cv2.hconcat(views))

            for name, s in streams.items():
                if s.is_stale():
                    print(f"[WARN] {name} has no new frames")

            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
    finally:
        for s in streams.values():
            s.stop()
        for r in recorders:
            r.terminate()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()