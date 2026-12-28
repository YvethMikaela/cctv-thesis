import os
os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"
import cv2

USER = "ahau"
# The password is not stored here. PowerShell: $env:CAM01_PASSWORD = "..."
PASS = os.environ.get("CAM01_PASSWORD")
if not PASS:
    raise SystemExit('Camera password not set. PowerShell: $env:CAM01_PASSWORD = "..."')
IP = "192.168.1.10"

paths = [
    "",
    "stream1", "stream2",
    "h264", "h264Preview_01_main",
    "live", "live/ch00_0", "live/ch00_1",
    "11", "12",
    "ch0_0.h264", "onvif1",
    "Streaming/Channels/101", "Streaming/Channels/102",
    "cam/realmonitor?channel=1&subtype=0",
    "cam/realmonitor?channel=1&subtype=1",
    "user=admin_password=_channel=1_stream=0.sdp",
]

for path in paths:
    url = f"rtsp://{USER}:{PASS}@{IP}:554/{path}"
    shown = f"rtsp://{USER}:***@{IP}:554/{path}"   # never print the password
    cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
    ok, frame = cap.read() if cap.isOpened() else (False, None)
    cap.release()

    if ok:
        height, width = frame.shape[:2]
        print(f"WORKS: {shown}  ({width}x{height})")
    else:
        print(f"no:    {shown}")