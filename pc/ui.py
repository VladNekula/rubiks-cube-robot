import random

import serial
from PyQt5.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QPainter, QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from scan import CameraWorker
from solv import FACE_COLORS, solve_cube


SERIAL_PORT = "COM5"
SERIAL_BAUDRATE = 115200
SCRAMBLE_MOVES = 7
SCAN_ORDER = "ULBRFD"
UNKNOWN_COLOR_FALLBACK = "Y"

COLOR_STYLES = {
    "W": "#FFFFFF", "Y": "#FFFF00", "R": "#FF0000",
    "O": "#FF8800", "G": "#00AA00", "B": "#0066FF",
}


class ColorSquare(QPushButton):
    def __init__(self, color, size):
        super().__init__()
        self.setFixedSize(size, size)
        self.set_color(color)
        self.clicked.connect(self.next_color)

    def set_color(self, color):
        self.color = color
        self.setStyleSheet(
            f"background-color: {COLOR_STYLES[color]}; border: 1px solid #222;"
        )

    def next_color(self):
        colors = tuple(COLOR_STYLES)
        index = (colors.index(self.color) + 1) % len(colors)
        self.set_color(colors[index])


class FaceWidget(QWidget):
    def __init__(self, color):
        super().__init__()
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.center_color = color
        self.squares = []

        for row in range(3):
            cells = []
            for column in range(3):
                square = ColorSquare(color, 46)
                square.setEnabled((row, column) != (1, 1))
                layout.addWidget(square, row, column)
                cells.append(square)
            self.squares.append(cells)

    def get_face(self):
        return [[square.color for square in row] for row in self.squares]

    def set_face(self, rows):
        for row, colors in enumerate(rows):
            for column, color in enumerate(colors):
                if (row, column) == (1, 1):
                    color = self.center_color
                elif color == "?":
                    color = UNKNOWN_COLOR_FALLBACK
                self.squares[row][column].set_color(color)


class CameraPreview(QLabel):
    def __init__(self):
        super().__init__("Подключение камеры…")
        self.frame = QPixmap()
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(320, 220)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setStyleSheet(
            "background: #e9edf3; border: 1px solid #cbd5e1;"
            "border-radius: 6px; color: #334155; font-size: 22px;"
        )

    def set_frame(self, image):
        self.frame = QPixmap.fromImage(image)
        if self.text():
            self.clear()
        self.update()

    def show_message(self, message):
        self.frame = QPixmap()
        self.setText(message)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.frame.isNull():
            return
        target = self.contentsRect().adjusted(7, 7, -7, -7)
        picture = self.frame.scaled(
            target.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        painter = QPainter(self)
        painter.drawPixmap(target.center() - picture.rect().center(), picture)


class SerialReader(QThread):
    received = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, port, parent=None):
        super().__init__(parent)
        self.port = port

    def run(self):
        buffer = bytearray()
        try:
            while not self.isInterruptionRequested():
                chunk = self.port.readline()
                if not chunk:
                    continue
                buffer.extend(chunk)
                if chunk.endswith(b"\n"):
                    self.received.emit(buffer.decode("utf-8", errors="replace").strip())
                    buffer.clear()
        except (serial.SerialException, OSError) as error:
            if not self.isInterruptionRequested():
                self.failed.emit(str(error))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Rubik Cube Solver")
        self.resize(1200, 740)

        self.port = None
        self.reader = None
        self.camera = None
        self.camera_available = False
        self.closing_camera = False
        self.waiting_for_shutdown = False
        self.scan_id = 0
        self.online = False
        self.claws_closed = False

        self.job = None
        self.pending = None
        self.paused = False
        self.stopping = False
        self.stop_error = None
        self.suspended_command = None
        self.suspended_reply = None
        self.scan_capture_face = None

        self.moves = []
        self.moves_done = 0
        self.scanned_faces = {}
        self.seconds = 0

        self.build_ui()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_timer)
        self.command_timer = QTimer(self)
        self.command_timer.setSingleShot(True)
        self.command_timer.timeout.connect(self.command_timed_out)
        self.preview_timer = QTimer(self)
        self.preview_timer.timeout.connect(self.update_preview)
        self.shutdown_timer = QTimer(self)
        self.shutdown_timer.setSingleShot(True)
        self.shutdown_timer.timeout.connect(self.finish_shutdown)
        self.refresh_buttons()
        self.connect_robot()
        self.start_camera()

    def build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(18, 12, 18, 12)
        root.setSpacing(22)
        left = QVBoxLayout()
        right = QVBoxLayout()
        left.setSpacing(6)
        right.setSpacing(8)
        root.addLayout(left, 1)
        root.addLayout(right, 1)

        header = QHBoxLayout()
        header.setSpacing(14)
        left.addLayout(header)

        self.timer_label = QLabel("00:00")
        self.timer_label.setAlignment(Qt.AlignCenter)
        self.timer_label.setMinimumWidth(146)
        self.timer_label.setStyleSheet("font-size: 50px; font-weight: bold;")
        header.addWidget(self.timer_label)

        self.status_label = QLabel("Подключение к ESP32…")
        self.status_label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self.status_label.setWordWrap(True)
        self.status_label.setMinimumHeight(64)
        self.status_label.setStyleSheet("font-size: 22px;")
        header.addWidget(self.status_label, 1)

        cube = QWidget()
        grid = QGridLayout(cube)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        positions = {"U": (0, 1), "L": (1, 0), "F": (1, 1),
                     "R": (1, 2), "B": (1, 3), "D": (2, 1)}
        self.faces = {}
        for face, position in positions.items():
            widget = FaceWidget(FACE_COLORS[face])
            self.faces[face] = widget
            grid.addWidget(widget, *position)
        left.addWidget(cube, alignment=Qt.AlignCenter)

        controls = QGridLayout()
        controls.setSpacing(6)
        for column in range(6):
            controls.setColumnStretch(column, 1)
        left.addLayout(controls)

        self.scan_button = self.add_button("Сканировать", self.start_scan)
        self.solve_button = self.add_button("Собрать", self.start_solve)
        self.scramble_button = self.add_button("Перемешать", self.start_scramble)
        self.open_button = self.add_button("Открыть клешни", self.open_claws)
        self.close_button = self.add_button("Закрыть клешни", self.close_claws)
        self.continue_button = self.add_button("Продолжить", self.resume_job)
        self.stop_button = self.add_button("Остановить", self.request_stop)

        controls.addWidget(self.scan_button, 0, 0, 1, 2)
        controls.addWidget(self.solve_button, 0, 2, 1, 2)
        controls.addWidget(self.scramble_button, 0, 4, 1, 2)
        controls.addWidget(self.open_button, 1, 0, 1, 3)
        controls.addWidget(self.close_button, 1, 3, 1, 3)
        controls.addWidget(self.continue_button, 2, 0, 1, 2)
        controls.addWidget(self.stop_button, 2, 2, 1, 2)

        self.pause_label = QLabel("Пауза")
        self.pause_label.setStyleSheet("font-size: 20px;")
        self.pause_combo = QComboBox()
        self.pause_combo.setMinimumHeight(36)
        self.pause_combo.setStyleSheet("font-size: 20px;")
        self.pause_combo.addItem("Каждый ход", 1)
        self.pause_combo.addItem("Каждые 2 хода", 2)
        self.pause_combo.addItem("Каждые 3 хода", 3)
        self.pause_combo.addItem("Без пауз", 0)
        self.pause_combo.setCurrentIndex(self.pause_combo.findData(1))
        pause_controls = QVBoxLayout()
        pause_controls.setSpacing(2)
        pause_controls.addWidget(self.pause_label)
        pause_controls.addWidget(self.pause_combo)
        controls.addLayout(pause_controls, 2, 4, 1, 2)
        left.addStretch()

        self.preview_label = CameraPreview()
        right.addWidget(self.preview_label, 1)

        algorithm_title = QLabel("Алгоритм")
        algorithm_title.setStyleSheet("font-size: 25px; font-weight: bold;")
        right.addWidget(algorithm_title)

        self.moves_label = QLabel("")
        self.moves_label.setWordWrap(True)
        self.moves_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.moves_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.moves_label.setMinimumHeight(108)
        self.moves_label.setStyleSheet("font-size: 24px;")
        right.addWidget(self.moves_label)

    @staticmethod
    def add_button(label, action):
        button = QPushButton(label)
        button.setMinimumHeight(50)
        button.setStyleSheet("font-size: 21px; padding: 5px 10px;")
        button.clicked.connect(action)
        return button

    def update_timer(self):
        self.seconds += 1
        minutes, seconds = divmod(self.seconds, 60)
        self.timer_label.setText(f"{minutes:02}:{seconds:02}")

    def refresh_buttons(self):
        idle = self.online and self.job is None and self.pending is None
        on_hold = self.online and self.paused and not self.stopping and self.pending is None
        can_adjust_claws = idle or on_hold
        self.solve_button.setEnabled(idle)
        self.scramble_button.setEnabled(idle)
        self.scan_button.setEnabled(
            idle and (self.camera_available or self.camera is None)
        )
        self.open_button.setEnabled(can_adjust_claws and self.claws_closed)
        self.close_button.setEnabled(can_adjust_claws and not self.claws_closed)
        self.continue_button.setEnabled(on_hold and self.claws_closed)
        self.stop_button.setEnabled(
            self.online and self.job is not None and not self.stopping and not self.paused
        )

    def connect_robot(self):
        try:
            self.port = serial.Serial(SERIAL_PORT, SERIAL_BAUDRATE, timeout=0.15,
                                      write_timeout=1)
        except (serial.SerialException, OSError) as error:
            self.status_label.setText(f"Ошибка подключения к {SERIAL_PORT}. {error}")
            return

        self.reader = SerialReader(self.port, self)
        self.reader.received.connect(self.handle_line)
        self.reader.failed.connect(self.connection_failed)
        self.reader.start()
        self.command_timer.start(10000)
        QTimer.singleShot(2200, self.ping_robot)

    def ping_robot(self):
        if not self.online and self.command_timer.isActive():
            self.write_line("PING")

    def write_line(self, command):
        try:
            self.port.write((command + "\n").encode("ascii"))
        except (serial.SerialException, OSError) as error:
            self.connection_failed(str(error))

    def send(self, command):
        self.pending = command.split()[0]
        self.command_timer.start(90000)
        self.refresh_buttons()
        self.write_line(command)

    def handle_line(self, line):
        if self.closing_camera:
            if line == "OK SHUTDOWN":
                self.finish_shutdown()
            return
        print(f"ESP32: {line}")

        if line == "READY" and self.online:
            self.connection_failed("ESP32 перезапустилась во время подключения.")
            return
        if not self.online:
            if self.command_timer.isActive() and line in ("READY", "OK PING"):
                self.online = True
                self.command_timer.stop()
                self.status_label.setText("Робот подключён")
                self.refresh_buttons()
            return

        fields = line.split()
        if self.stopping and line != f"OK {self.pending}":
            # Команда могла завершиться до того, как плата прочитала STOP.
            if self.pending == "STOP" and fields[:2] == ["OK", self.suspended_command]:
                self.suspended_reply = line
            return

        if line.startswith("ERR "):
            self.command_timer.stop()
            self.pending = None
            if self.job == "scan":
                self.request_stop(error=f"Ошибка сканирования. {line}")
            else:
                self.finish_job(f"Ошибка ESP32. {line}")
            return

        if len(fields) < 2 or fields[0] != "OK" or fields[1] != self.pending:
            return

        command = self.pending
        self.pending = None
        self.command_timer.stop()

        if command == "CLOSE":
            self.claws_closed = True
            if self.paused:
                self.show_pause()
            elif self.job == "scan":
                self.send("SCAN_START")
            elif self.job in ("solve", "scramble"):
                self.timer.start(1000)
                self.send_next_move()
            else:
                self.status_label.setText("Клешни закрыты")
        elif command == "OPEN":
            self.claws_closed = False
            if self.paused:
                self.status_label.setText("Сохраните положение кубика. Закройте клешни и нажмите «Продолжить».")
            else:
                self.status_label.setText("Клешни открыты")
        elif command in ("MOVE", "MOVE_LAST"):
            self.move_finished()
        elif command == "SCAN_START":
            self.send_next_scan_step()
        elif command == "SCAN_NEXT":
            self.scan_step_finished(fields[2] if len(fields) == 3 else "")
        elif command == "STOP":
            self.claws_closed = True
            self.stopping = False
            self.paused = True
            self.show_pause()
        elif command == "ABORT":
            self.claws_closed = True
            self.finish_job(self.stop_error or "Операция отменена.")

        self.refresh_buttons()

    def open_claws(self):
        self.status_label.setText("Открытие клешней…")
        self.send("OPEN")

    def close_claws(self):
        self.status_label.setText("Закрытие клешней…")
        self.send("CLOSE")

    def start_solve(self):
        try:
            cube = {face: widget.get_face() for face, widget in self.faces.items()}
            moves = solve_cube(cube).split()
        except (ValueError, KeyError) as error:
            self.status_label.setText(f"Ошибка решения. {error}")
            return

        self.moves_label.setText("Сборка: " + (" ".join(moves) or "кубик уже собран"))
        if moves:
            self.start_moves("solve", moves)
        else:
            self.status_label.setText("Кубик уже собран")

    def start_scramble(self):
        sequence = []
        previous = ""
        for _ in range(SCRAMBLE_MOVES):
            face = random.choice([face for face in "RLUDFB" if face != previous])
            sequence.append(face + random.choice(("", "'")))
            previous = face

        self.moves_label.setText("Перемешивание: " + " ".join(sequence))
        self.start_moves("scramble", sequence)

    def start_moves(self, job, moves):
        self.job = job
        self.moves = moves
        self.moves_done = 0
        self.seconds = 0
        self.timer_label.setText("00:00")
        self.close_claws()

    def send_next_move(self):
        move = self.moves[self.moves_done]
        operation = "Сборка" if self.job == "solve" else "Перемешивание"
        self.status_label.setText(
            f"{operation}. Ход {self.moves_done + 1} из {len(self.moves)} ({move})"
        )
        last_solve_move = self.job == "solve" and self.moves_done + 1 == len(self.moves)
        command = "MOVE_LAST" if last_solve_move else "MOVE"
        self.send(f"{command} {move}")

    def move_finished(self):
        self.moves_done += 1
        if self.moves_done == len(self.moves):
            message = "Сборка завершена" if self.job == "solve" else "Перемешивание завершено"
            self.finish_job(message)
        elif self.should_pause(self.moves_done, len(self.moves)):
            self.timer.stop()
            self.paused = True
            self.show_pause()
        else:
            self.send_next_move()

    def should_pause(self, completed, total):
        every = self.pause_combo.currentData()
        return bool(every and completed < total and completed % every == 0)

    def show_pause(self):
        if self.suspended_command and self.job != "scan":
            self.status_label.setText(
                f"Остановка на ходе {self.moves[self.moves_done]}. Нажмите «Продолжить»."
            )
            return

        if self.job == "scan":
            next_face = SCAN_ORDER[len(self.scanned_faces)]
            self.status_label.setText(
                f"Считано граней: {len(self.scanned_faces)} из {len(SCAN_ORDER)}. "
                f"Следующая грань: {next_face}. "
                "Проверьте кубик и нажмите «Продолжить»."
            )
            return

        instruction = "Поправьте кубик" if self.job == "solve" else "Проверьте кубик"
        self.status_label.setText(
            f"Пауза после {self.moves_done} из {len(self.moves)} ходов. "
            f"{instruction} и нажмите «Продолжить»."
        )

    def resume_job(self):
        self.paused = False
        if self.job != "scan":
            self.timer.start(1000)

        if self.suspended_command is not None:
            self.pending = self.suspended_command
            reply = self.suspended_reply
            self.suspended_command = None
            self.suspended_reply = None
            self.command_timer.start(90000)
            self.refresh_buttons()
            if reply:
                self.handle_line(reply)
            else:
                step = (f"поворот к грани {SCAN_ORDER[len(self.scanned_faces)]}"
                        if self.job == "scan" else f"ход {self.moves[self.moves_done]}")
                self.status_label.setText(f"Продолжается {step}…")
                self.write_line("RESUME")
            return

        if self.job == "scan":
            if self.scan_capture_face:
                self.capture_scan_face(self.scan_capture_face)
            elif len(self.scanned_faces) == 0:
                if self.camera_available:
                    self.close_claws()
                else:
                    self.status_label.setText("Подключение камеры…")
                    self.command_timer.start(15000)
                    if self.camera is None:
                        self.start_camera()
            else:
                self.send_next_scan_step()
            self.refresh_buttons()
            return

        self.send_next_move()

    def start_camera(self):
        self.preview_label.show_message("Подключение камеры…")
        self.camera = CameraWorker(self)
        self.camera.ready.connect(self.camera_ready)
        self.camera.failed.connect(self.camera_failed)
        self.camera.face_read.connect(self.face_read)
        self.camera.finished.connect(self.camera_finished)
        self.preview_timer.start(40)
        self.refresh_buttons()
        self.camera.start()

    def start_scan(self):
        self.job = "scan"
        self.scan_id += 1
        self.scanned_faces = {}
        if self.camera_available:
            self.close_claws()
        else:
            self.status_label.setText("Подключение камеры…")
            self.command_timer.start(15000)
            self.start_camera()

    def camera_ready(self):
        if self.closing_camera:
            return
        self.camera_available = True
        if self.job == "scan" and not self.stopping and not self.paused:
            self.close_claws()
        self.refresh_buttons()

    def camera_failed(self, error):
        if self.closing_camera:
            return
        was_available = self.camera_available
        self.camera_available = False
        self.preview_timer.stop()
        self.preview_label.show_message(f"Камера недоступна\n{error}")
        if self.job == "scan" and not self.stopping:
            if was_available:
                self.request_stop(error=f"Ошибка камеры. {error}")
            else:
                self.finish_job(f"Ошибка камеры. {error}")
        self.refresh_buttons()

    def camera_finished(self):
        self.camera.deleteLater()
        self.camera = None
        self.camera_available = False
        self.preview_timer.stop()
        if self.closing_camera:
            self.close()
            return
        self.refresh_buttons()

    def scan_step_finished(self, face):
        if face == "-":
            self.send_next_scan_step()
        elif len(self.scanned_faces) < len(SCAN_ORDER) and face == SCAN_ORDER[len(self.scanned_faces)]:
            self.capture_scan_face(face)
        else:
            self.request_stop(error="Прошивка вернула неожиданный шаг сканирования.")

    def send_next_scan_step(self):
        face = SCAN_ORDER[len(self.scanned_faces)]
        self.status_label.setText(f"Поворот к грани {face} для сканирования…")
        self.send("SCAN_NEXT")

    def capture_scan_face(self, face):
        if not self.camera_available:
            self.request_stop(error="Камера недоступна.")
            return
        self.scan_capture_face = face
        self.status_label.setText(f"Сканирование грани {face}…")
        self.command_timer.start(15000)
        self.camera.capture(self.scan_id, face)

    def update_preview(self):
        image = self.camera.take_preview() if self.camera is not None else None
        if image is not None:
            self.preview_label.set_frame(image)

    def finish_scan(self):
        if self.scanned_faces.keys() != self.faces.keys():
            self.finish_job("Сканирование завершилось до считывания всех граней.")
            return

        for face, rows in self.scanned_faces.items():
            self.faces[face].set_face(rows)

        self.finish_job("Сканирование завершено. Кубик остался на грани D. "
                        "Проверьте развёртку перед запуском.")

    def face_read(self, scan_id, face, rows):
        if (self.closing_camera or self.job != "scan" or self.stopping or self.paused or
                scan_id != self.scan_id or face != self.scan_capture_face):
            return
        self.command_timer.stop()
        self.scan_capture_face = None

        self.scanned_faces[face] = rows
        if len(self.scanned_faces) == len(SCAN_ORDER):
            self.finish_scan()
        elif self.should_pause(len(self.scanned_faces), len(SCAN_ORDER)):
            self.paused = True
            self.show_pause()
            self.refresh_buttons()
        else:
            self.send_next_scan_step()

    def request_stop(self, checked=False, *, error=None):
        if self.stopping:
            return

        self.stopping = True
        self.stop_error = error
        self.suspended_command = self.pending
        self.suspended_reply = None
        self.scan_id += 1
        self.timer.stop()
        self.status_label.setText("Остановка. Клешни возвращаются в центр и зажимают кубик…")
        self.send("ABORT" if error else "STOP")

    def finish_job(self, message):
        self.timer.stop()
        self.command_timer.stop()
        self.job = None
        self.pending = None
        self.paused = False
        self.stopping = False
        self.stop_error = None
        self.suspended_command = None
        self.suspended_reply = None
        self.scan_capture_face = None
        self.status_label.setText(message)
        self.refresh_buttons()

    def command_timed_out(self):
        if self.job == "scan" and not self.stopping and self.pending is None:
            self.request_stop(error="Камера не ответила вовремя.")
        else:
            self.connection_failed("Нет подтверждения от ESP32.")

    def connection_failed(self, error):
        self.online = False
        if self.closing_camera:
            self.finish_shutdown()
        else:
            self.finish_job(f"{error} Проверьте робота и откройте приложение заново.")

    def finish_shutdown(self):
        self.waiting_for_shutdown = False
        self.shutdown_timer.stop()
        if self.camera is None:
            QTimer.singleShot(0, self.close)

    def closeEvent(self, event):
        if not self.closing_camera:
            self.closing_camera = True
            self.hide()
            self.timer.stop()
            self.command_timer.stop()
            self.preview_timer.stop()
            if self.port is not None:
                self.waiting_for_shutdown = True
                self.shutdown_timer.start(5500)
                self.write_line("SHUTDOWN")
        if self.camera is not None:
            event.ignore()
            self.camera.requestInterruption()
            return

        if self.waiting_for_shutdown:
            event.ignore()
            return

        if self.reader is not None:
            self.reader.requestInterruption()
            self.reader.wait()
        if self.port is not None:
            self.port.close()
        event.accept()
        QTimer.singleShot(0, QApplication.instance().quit)
