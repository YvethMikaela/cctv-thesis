import cv2
import numpy as np


class SeatMapper:
    """
    Maps a student's position in the image to a seat ID such as R3-C4.
    Uses the four corners of the seating area (as seen by the camera) and
    a perspective transform onto a rows x cols grid.
    """

    def __init__(self, corners, rows=6, cols=6):
        self.rows = rows
        self.cols = cols
        source = np.array(corners, dtype=np.float32)
        target = np.array([[0, 0], [cols, 0], [cols, rows], [0, rows]], dtype=np.float32)
        self.matrix = cv2.getPerspectiveTransform(source, target)

    @classmethod
    def from_config(cls, config):
        seat_config = config.get("seat_map", {})
        if not seat_config.get("corners"):
            return None
        return cls(seat_config["corners"], seat_config["rows"], seat_config["cols"])

    def seat_for_box(self, box):
        x1, y1, x2, y2 = box
        point = np.array([[[(x1 + x2) / 2, (y1 + y2) / 2]]], dtype=np.float32)
        col, row = cv2.perspectiveTransform(point, self.matrix)[0][0]
        if not (0 <= col < self.cols and 0 <= row < self.rows):
            return None
        return f"R{int(row) + 1}-C{int(col) + 1}"
