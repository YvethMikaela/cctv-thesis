"""Quick check that the CCTV stream opens in OpenCV.

The camera URL holds the CCTV username and password, so it is NOT written in
this file. Set it once in your terminal, then run the script:

    PowerShell:  $env:CCTV_URL = "rtsp://192.168.1.10:554/..."
    Then:        python tools/test_cctv.py
"""
import os
import sys

os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"

import cv2  # noqa: E402

url = os.environ.get("CCTV_URL")
if not url:
    sys.exit("Set CCTV_URL first (see the top of this file).")

cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
if not cap.isOpened():
    sys.exit("Can't open stream")

while True:
    ok, frame = cap.read()
    if not ok:
        print("Frame dropped / stream lost")
        break
    cv2.imshow("CCTV", frame)
    if cv2.waitKey(1) & 0xFF == ord("q"):
        break

cap.release()
cv2.destroyAllWindows()
