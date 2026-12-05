from collections import Counter
from queue import Empty, Queue
from threading import Lock
from time import monotonic

import cv2
import numpy as np
from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtGui import QImage


CAMERA_INDEX = 1
CELL_SIZE_PX = 80
GRID_OFFSET_X = 0
GRID_OFFSET_Y = 0
CAMERA_ROLL_DEGREES = 0
# Число поворотов на 90° против часовой стрелки от кадра камеры.
FACE_ROTATION_CCW = dict.fromkeys("ULBRFD", 0)
WARMUP_FRAMES = 8
SAMPLE_FRAMES = 7
PREVIEW_INTERVAL = 0.04


def detect_color(h, s, v):
    if v < 50:
        return "?"
    if s < 50:
        return "W" if v > 150 else "?"
    if h < 10 or h >= 170:
        return "R"
    if h < 25:
        return "O"
    if h < 40:
        return "Y"
    if h < 85:
        return "G"
    if h < 140:
        return "B"
    return "?"


def prepare_frame(frame):
    if not CAMERA_ROLL_DEGREES:
        return frame

    height, width = frame.shape[:2]
    matrix = cv2.getRotationMatrix2D(
        (width / 2, height / 2), CAMERA_ROLL_DEGREES, 1
    )
    return cv2.warpAffine(frame, matrix, (width, height))


def grid_boxes(frame):
    height, width = frame.shape[:2]
    size = CELL_SIZE_PX
    x0 = (width - 3 * size) // 2 + GRID_OFFSET_X
    y0 = (height - 3 * size) // 2 + GRID_OFFSET_Y
    return [(x0 + col * size, y0 + row * size, size)
            for row in range(3) for col in range(3)]


def sample_face(frame):
    height, width = frame.shape[:2]
    boxes = grid_boxes(frame)
    x0, y0, size = boxes[0]
    if x0 < 0 or y0 < 0 or x0 + 3 * size > width or y0 + 3 * size > height:
        raise ValueError("Сетка камеры выходит за границы кадра.")

    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    margin = size // 4
    cells = []

    for x, y, size in boxes:
        roi = hsv[y + margin:y + size - margin, x + margin:x + size - margin]
        colors = Counter(
            detect_color(h, s, v) for h, s, v in roi[::4, ::4].reshape(-1, 3)
        )
        color, count = colors.most_common(1)[0]
        cells.append(color if count * 2 > sum(colors.values()) else "?")

    return cells


class CameraWorker(QThread):
    ready = pyqtSignal()
    face_read = pyqtSignal(int, str, object)
    failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.requests = Queue()
        self.preview_lock = Lock()
        self.latest_preview = None
        self.last_preview_at = 0.0

    def capture(self, scan_id, face):
        self.requests.put((scan_id, face))

    def take_preview(self):
        with self.preview_lock:
            preview = self.latest_preview
            self.latest_preview = None
        return preview

    def update_preview(self, frame):
        now = monotonic()
        if now - self.last_preview_at < PREVIEW_INTERVAL:
            return
        self.last_preview_at = now

        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        for x, y, size in grid_boxes(frame):
            cv2.rectangle(rgb, (x, y), (x + size, y + size), (255, 255, 255), 2)

        height, width = rgb.shape[:2]
        image = QImage(rgb.data, width, height, rgb.strides[0], QImage.Format_RGB888)
        with self.preview_lock:
            self.latest_preview = image.copy()

    def run(self):
        camera = None
        try:
            camera = cv2.VideoCapture(CAMERA_INDEX)
            if not camera.isOpened():
                raise RuntimeError(f"Камера {CAMERA_INDEX} не открылась.")

            for _ in range(WARMUP_FRAMES):
                if self.isInterruptionRequested():
                    return
                self.update_preview(prepare_frame(self.read_frame(camera)))

            self.ready.emit()
            while not self.isInterruptionRequested():
                try:
                    scan_id, face = self.requests.get_nowait()
                except Empty:
                    self.update_preview(prepare_frame(self.read_frame(camera)))
                    continue

                self.read_face(camera, scan_id, face)

        except (RuntimeError, ValueError, cv2.error) as error:
            if not self.isInterruptionRequested():
                self.failed.emit(str(error))
        finally:
            if camera is not None:
                camera.release()

    @staticmethod
    def read_frame(camera):
        ok, frame = camera.read()
        if not ok or frame is None:
            raise RuntimeError("Камера перестала отдавать кадры.")
        return frame

    def read_face(self, camera, scan_id, face):
        votes = [Counter() for _ in range(9)]

        for _ in range(SAMPLE_FRAMES):
            if self.isInterruptionRequested():
                return
            frame = prepare_frame(self.read_frame(camera))
            self.update_preview(frame)
            colors = sample_face(frame)
            for cell, color in zip(votes, colors):
                cell[color] += 1

        result = []
        for cell in votes:
            color, count = cell.most_common(1)[0]
            if count * 2 <= SAMPLE_FRAMES:
                color = "?"
            result.append(color)

        rows = np.array(result).reshape(3, 3)
        rows = np.rot90(rows, FACE_ROTATION_CCW[face]).tolist()
        self.face_read.emit(scan_id, face, rows)
