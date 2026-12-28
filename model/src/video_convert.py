"""
Make sure a video file can be read by OpenCV. If it cannot (for example an iPhone
.MOV saved as HEVC/H.265), convert it to a normal MP4 (H.264) automatically.
The converted copy is saved next to the original as <name>_h264.mp4 and reused next time.
"""
import os
import shutil
import subprocess

import cv2


def find_ffmpeg():
    """Use ffmpeg if it is installed, otherwise the copy that comes with imageio-ffmpeg."""
    path = shutil.which("ffmpeg")
    if path:
        return path
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def can_read(path, frames_to_check=15):
    """True if OpenCV opens the video and gives real (not black) pictures."""
    capture = cv2.VideoCapture(path)
    try:
        if not capture.isOpened():
            return False
        for _ in range(frames_to_check):
            ok, frame = capture.read()
            if not ok:
                break
            if frame is not None and frame.mean() > 1.0:
                return True
        return False
    finally:
        capture.release()


def convert_to_mp4(path):
    """Convert any video to MP4 (H.264). Returns the path of the converted file."""
    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        raise RuntimeError("This video has to be converted, but ffmpeg was not found.\n"
                           "Fix:  pip install imageio-ffmpeg")

    folder, name = os.path.split(path)
    output = os.path.join(folder, os.path.splitext(name)[0] + "_h264.mp4")
    if os.path.exists(output) and os.path.getmtime(output) >= os.path.getmtime(path):
        print(f"Using the converted copy that already exists: {output}")
        return output

    print(f"Converting {path} to MP4 (H.264). This can take a minute...")
    command = [ffmpeg, "-y", "-i", path, "-c:v", "libx264", "-crf", "20",
               "-pix_fmt", "yuv420p", "-an", output]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        last_lines = "\n".join(result.stderr.strip().splitlines()[-4:])
        raise RuntimeError("ffmpeg could not convert the video:\n" + last_lines)
    print(f"Saved {output}")
    return output


def describe_missing(path):
    """A clear message for a video path that does not exist, with what IS in that folder."""
    folder = os.path.dirname(path) or "."
    message = (f"Video file not found: {path}\n"
               f"The program looks relative to this folder: {os.getcwd()}\n")
    if os.path.isdir(folder):
        videos = [name for name in sorted(os.listdir(folder))
                  if name.lower().endswith((".mov", ".mp4", ".avi", ".mkv", ".m4v", ".wmv"))]
        message += f"Videos found in '{folder}': {videos if videos else 'none'}\n"
        message += "Check the spelling. Windows can hide extensions, so the real name may be copy.mov.mov or copy.MOV."
    else:
        message += (f"The folder '{folder}' does not exist there. Videos normally go in model\\data\\clips; "
                    f"a path you type counts from the folder you started in.")
    return message


def ensure_readable(path, mode="auto"):
    """
    mode "auto":   convert only if OpenCV cannot read the video properly (default)
    mode "always": always convert
    mode "never":  never convert
    Returns the path to use.
    """
    if not os.path.isfile(path):
        raise FileNotFoundError(describe_missing(path))
    if mode == "never":
        return path
    if mode == "always":
        return convert_to_mp4(path)
    if can_read(path):
        return path

    print(f"OpenCV cannot read {path} properly.")
    converted = convert_to_mp4(path)
    if not can_read(converted):
        raise RuntimeError(f"The converted video {converted} still cannot be read.")
    return converted
