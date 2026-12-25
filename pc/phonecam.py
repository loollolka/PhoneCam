"""PhoneCam for Windows: receives the video of the phone and shows it as the OBS Virtual Camera.

Protocol, everything stays in the local network:
  UDP 47800  the phone asks everybody with b"PCAM?", the computer answers b"PCAM!" + port + name.
  TCP 47801  the phone: b"PCAM" + version(1) + length of the name(u16) + name,
             then pictures: length(u32) + rotation(u8, steps of 90 degrees) + JPEG;
             rotation 0xFF means that not a picture follows but JSON with the state of the phone
             (list of cameras, zoom, light, resolution, quality).
             The computer answers with commands, one line of JSON for each.
"""

import argparse
import json
import os
import re
import socket
import struct
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from PySide6 import QtCore, QtGui, QtNetwork, QtWidgets

import virtualcam

APP = "PhoneCam"
VERSION = "1.1.0"
TCP_PORT = 47801
UDP_PORT = 47800
MAX_FRAME = 24 * 1024 * 1024
FPS = 30
OBS_SITE = "https://obsproject.com/"

# Shades of graphite and one accent: the signal lamp
DEEP, BG, CARD, RAISED, ACTIVE = "#0f0f10", "#141415", "#19191b", "#232325", "#2e2e31"
TEXT, SECOND, MUTED = "#ededed", "#a1a1a6", "#85858b"
LINE = "rgba(237,237,237,0.08)"
LIVE = "#e5484d"
UI_FONT = '"Segoe UI Variable Text", "Segoe UI"'
MONO_FONT = '"Cascadia Mono", "Consolas"'

SIZES = {"720p": (1280, 720), "1080p": (1920, 1080)}
DEFAULTS = {"lang": "en", "size": "720p", "fill": False, "mirror": False}

lang = "en"


def T(ru: str, en: str) -> str:
    """Every visible text is written in place as a pair."""
    return ru if lang == "ru" else en


def decimal(text: str) -> str:
    return text.replace(".", ",") if lang == "ru" else text


def settings_path() -> Path:
    base = Path(os.environ.get("APPDATA", Path.home())) / APP
    base.mkdir(parents=True, exist_ok=True)
    return base / "settings.json"


def load_settings() -> dict:
    data = dict(DEFAULTS)
    try:
        saved = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = None
    if isinstance(saved, dict):
        # Settings without a language were saved by version 1.0, which had only Russian
        data.update({"lang": "ru", **saved})
    if data["size"] not in SIZES:
        data["size"] = "720p"
    if data["lang"] not in ("en", "ru"):
        data["lang"] = "en"
    return data


# Kinds of cameras that the phone reports, in Russian and in English
CAMERAS = {"main": ("Основная", "Main"), "wide": ("Широкая", "Wide"), "tele": ("Теле", "Tele"),
           "back": ("Задняя", "Back"), "front": ("Фронт", "Front")}


def camera_name(camera: dict) -> str:
    """Name of a camera of the phone in the language of the window.

    Version 1.0 for the phone sends only a finished Russian name, so the kind is found by it.
    """
    label = str(camera.get("label", ""))
    kind, number = camera.get("kind"), camera.get("n")
    if kind not in CAMERAS:
        old = re.fullmatch(r"(\w+)(?: (\d+))?", label)
        kind = next((k for k, (ru, _en) in CAMERAS.items() if old and old[1] == ru), None)
        number = int(old[2]) if old and old[2] else 1
    if kind is None:
        return label
    name = T(*CAMERAS[kind])
    return f"{name} {number}" if isinstance(number, int) and number > 1 else name


def lan_ip() -> str:
    """Address of this computer in the local network, empty without a network. Sends nothing."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def fit(img: np.ndarray, w: int, h: int, fill: bool) -> np.ndarray:
    """Fits the picture into the size of the camera: with black bars or with cut edges."""
    ih, iw = img.shape[:2]
    if (iw, ih) == (w, h):
        return img
    scale = max(w / iw, h / ih) if fill else min(w / iw, h / ih)
    nw, nh = max(1, round(iw * scale)), max(1, round(ih * scale))
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    if fill:
        x, y = (nw - w) // 2, (nh - h) // 2
        return np.ascontiguousarray(resized[y:y + h, x:x + w])
    out = np.zeros((h, w, 3), np.uint8)
    x, y = (w - nw) // 2, (h - nh) // 2
    out[y:y + nh, x:x + nw] = resized
    return out


def idle_frame(w: int, h: int) -> np.ndarray:
    """The "no signal" picture: an empty ring of the signal lamp on almost black."""
    img = np.full((h, w, 3), 16, np.uint8)
    cv2.circle(img, (w // 2, h // 2), h // 24, (110, 110, 110), max(2, h // 360), cv2.LINE_AA)
    return img


ROTATE = {1: cv2.ROTATE_90_CLOCKWISE, 2: cv2.ROTATE_180, 3: cv2.ROTATE_90_COUNTERCLOCKWISE}


class Core:
    """Network and virtual camera. Works in background threads, the window only reads the state."""

    def __init__(self, settings: dict, host: str = "0.0.0.0", tcp_port: int = TCP_PORT,
                 udp_port: int = UDP_PORT, memory: str = virtualcam.MEMORY_NAME) -> None:
        self.settings = settings
        self.host, self.tcp_port, self.udp_port, self.memory = host, tcp_port, udp_port, memory
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.jpeg: bytes | None = None
        self.rot = 0
        self.seq = 0
        self.jpeg_time = 0.0
        self.connected = False
        self.peer_name = ""
        self.src_size = (0, 0)
        self.fps = 0.0
        self.mbit = 0.0
        self.tcp_ok = True
        self.udp_ok = True
        self.driver = ""  # not known yet; then "ok", "broken" or "missing"
        self.driver_files: dict[int, Path] = {}
        self.busy = False
        self.preview: np.ndarray | None = None
        self.preview_seq = 0
        self.conn: socket.socket | None = None
        self.send_lock = threading.Lock()
        self.phone: dict = {}
        self.phone_seq = 0
        self.threads = [threading.Thread(target=t, daemon=True)
                        for t in (self.driver_loop, self.camera_loop, self.server_loop, self.discovery_loop)]

    def start(self) -> None:
        for t in self.threads:
            t.start()

    def shutdown(self) -> None:
        self.stop.set()
        conn = self.conn
        if conn is not None:
            conn.close()  # wakes the thread that waits for the phone; shutdown() alone does not in Windows
        for t in self.threads:
            t.join(timeout=1.5)

    def send(self, **command: object) -> None:
        """Sends a command to the phone (another camera, zoom, focus, light...)."""
        conn = self.conn
        if conn is None:
            return
        try:
            with self.send_lock:
                conn.sendall((json.dumps(command) + "\n").encode("utf-8"))
        except OSError:
            pass

    # --- virtual camera -----------------------------------------------------
    def driver_loop(self) -> None:
        """Watches whether the camera driver of OBS is there: it may be installed while PhoneCam runs."""
        while not self.stop.is_set():
            self.driver, self.driver_files = virtualcam.driver_state()
            self.stop.wait(3.0)

    def camera_loop(self) -> None:
        """Takes the newest picture of the phone for the window and for the virtual camera, 30 times a second."""
        camera: virtualcam.VirtualCamera | None = None
        size: tuple[int, int] | None = None
        idle = frame = nv12 = None
        last_seq, retry_at, calm_until, due = -1, 0.0, 0.0, time.perf_counter()
        while not self.stop.is_set():
            now = time.monotonic()
            if SIZES[self.settings["size"]] != size:
                size = SIZES[self.settings["size"]]
                if camera is not None:
                    camera.close()
                    camera = None
                idle = frame = idle_frame(*size)
                nv12, retry_at, calm_until = None, 0.0, now + 2.0

            with self.lock:
                seq, jpeg, rot, taken = self.seq, self.jpeg, self.rot, self.jpeg_time
            if jpeg is not None and seq != last_seq:
                last_seq = seq
                fresh = self.decode(jpeg, rot, size)
                if fresh is not None:
                    frame, nv12 = fresh, None
                    self.preview, self.preview_seq = frame, self.preview_seq + 1
            elif self.preview is not None and now - taken > 2.0:
                frame, nv12 = idle, None
                self.preview, self.preview_seq = None, self.preview_seq + 1

            if camera is None and now >= retry_at and self.driver in ("ok", "broken"):
                try:
                    camera = virtualcam.VirtualCamera(*size, FPS, self.memory)
                    self.busy = False
                except (virtualcam.CameraBusy, OSError):
                    # After a change of size the programs that show the camera
                    # need a moment to let go of the old memory
                    self.busy = now > calm_until
                    retry_at = now + (2.0 if self.busy else 0.1)
            if camera is not None:
                if nv12 is None:
                    nv12 = virtualcam.to_nv12(frame)
                camera.send(nv12)

            due += 1 / FPS
            left = due - time.perf_counter()
            if left > 0:
                time.sleep(left)
            else:
                due = time.perf_counter()
        if camera is not None:
            camera.close()

    def decode(self, jpeg: bytes, rot: int, size: tuple[int, int]) -> np.ndarray | None:
        """Unpacks a picture, puts it upright and fits it into the size of the camera."""
        try:
            img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                return None
            if rot:
                img = cv2.rotate(img, ROTATE[rot])
            if self.settings["mirror"]:
                img = cv2.flip(img, 1)
            self.src_size = (img.shape[1], img.shape[0])
            return fit(img, *size, bool(self.settings["fill"]))
        except cv2.error:
            return None

    # --- receiving ----------------------------------------------------------
    def bind(self, kind: socket.SocketKind, port: int) -> socket.socket | None:
        """Opens a port, or returns None if another program has it."""
        sock = socket.socket(socket.AF_INET, kind)
        try:
            sock.bind((self.host, port))
        except OSError:
            sock.close()
            return None
        sock.settimeout(0.5)
        return sock

    @staticmethod
    def read_exact(conn: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(min(n - len(buf), 1 << 20))
            if not chunk:
                raise ConnectionError("closed")
            buf += chunk
        return bytes(buf)

    def server_loop(self) -> None:
        while not self.stop.is_set():
            srv = self.bind(socket.SOCK_STREAM, self.tcp_port)
            self.tcp_ok = srv is not None
            if srv is None:
                self.stop.wait(2.0)
                continue
            with srv:
                srv.listen(1)
                self.accept_phones(srv)

    def accept_phones(self, srv: socket.socket) -> None:
        while not self.stop.is_set():
            try:
                conn, _addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                self.serve_phone(conn)
            except (OSError, struct.error, ValueError):
                pass
            finally:
                self.conn = None
                conn.close()
                self.connected, self.fps, self.mbit = False, 0.0, 0.0
                self.phone, self.phone_seq = {}, self.phone_seq + 1

    def serve_phone(self, conn: socket.socket) -> None:
        conn.settimeout(4.0)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self.read_exact(conn, 4) != b"PCAM":
            raise ValueError("bad magic")
        _version, name_len = struct.unpack(">BH", self.read_exact(conn, 3))
        self.peer_name = self.read_exact(conn, name_len).decode("utf-8", "replace")[:40]
        self.conn = conn
        self.connected = True
        frames, size, t0 = 0, 0, time.monotonic()
        while not self.stop.is_set():
            length, rot = struct.unpack(">IB", self.read_exact(conn, 5))
            if not 0 < length <= MAX_FRAME:
                raise ValueError("bad frame length")
            data = self.read_exact(conn, length)
            if rot == 0xFF:
                self.on_phone_state(data)
                continue
            with self.lock:
                self.jpeg, self.rot, self.jpeg_time = data, rot & 3, time.monotonic()
                self.seq += 1
            frames += 1
            size += length
            dt = time.monotonic() - t0
            if dt >= 1.0:
                self.fps, self.mbit = frames / dt, size * 8 / dt / 1e6
                frames, size, t0 = 0, 0, time.monotonic()

    def on_phone_state(self, data: bytes) -> None:
        try:
            state = json.loads(data.decode("utf-8"))
        except ValueError:
            return
        if not isinstance(state, dict):
            return
        self.phone, self.phone_seq = state, self.phone_seq + 1
        # The camera in Windows has the same resolution as the picture of the phone
        key = f"{state.get('resolution')}p"
        if key in SIZES:
            self.settings["size"] = key

    # --- answering the phone that looks for the computer --------------------
    def discovery_loop(self) -> None:
        reply = b"PCAM!" + struct.pack(">H", self.tcp_port) + socket.gethostname().encode("utf-8")
        while not self.stop.is_set():
            sock = self.bind(socket.SOCK_DGRAM, self.udp_port)
            self.udp_ok = sock is not None
            if sock is None:
                self.stop.wait(2.0)
                continue
            with sock:
                while not self.stop.is_set():
                    try:
                        data, addr = sock.recvfrom(64)
                        if data.startswith(b"PCAM?"):
                            sock.sendto(reply, addr)
                    except TimeoutError:
                        continue
                    except OSError:
                        self.stop.wait(0.1)


# --- start with Windows -----------------------------------------------------------
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --tray'
    return f'"{Path(sys.executable).with_name("pythonw.exe")}" "{Path(__file__).resolve()}" --tray'


def autostart_entry() -> str:
    """The command that Windows runs at sign-in, empty if there is none."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return str(winreg.QueryValueEx(key, APP)[0])
    except OSError:
        return ""


def set_autostart(on: bool) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, APP, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(key, APP)
            except OSError:
                pass


def refresh_autostart() -> None:
    """The folder of the program may have been moved since "Start with Windows" was turned on."""
    old = re.match(r'"([^"]+)"', autostart_entry())
    if old and getattr(sys, "frozen", False) and not Path(old[1]).exists():
        set_autostart(True)


# --- window -----------------------------------------------------------------------
def app_icon() -> QtGui.QIcon:
    """A lens with the signal dot: a flat sign without gradients."""
    icon = QtGui.QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pm = QtGui.QPixmap(size, size)
        pm.fill(QtCore.Qt.GlobalColor.transparent)
        p = QtGui.QPainter(pm)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor(CARD))
        p.drawRoundedRect(QtCore.QRectF(0, 0, size, size), size * 0.22, size * 0.22)
        pen = QtGui.QPen(QtGui.QColor(TEXT), max(1.5, size * 0.08))
        p.setPen(pen)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        r = size * 0.27
        p.drawEllipse(QtCore.QPointF(size / 2, size / 2), r, r)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor(LIVE))
        d = size * 0.1
        p.drawEllipse(QtCore.QPointF(size / 2, size / 2), d, d)
        p.end()
        icon.addPixmap(pm)
    return icon


class Tally(QtWidgets.QWidget):
    """The signal lamp: a red dot while live, an empty ring while waiting."""

    def __init__(self) -> None:
        super().__init__()
        self.live = False
        self.setFixedSize(12, 12)

    def set_live(self, live: bool) -> None:
        if live != self.live:
            self.live = live
            self.update()

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        if self.live:
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(QtGui.QColor(LIVE))
            p.drawEllipse(QtCore.QRectF(1, 1, 10, 10))
        else:
            p.setPen(QtGui.QPen(QtGui.QColor(MUTED), 1.5))
            p.drawEllipse(QtCore.QRectF(1.75, 1.75, 8.5, 8.5))


class Monitor(QtWidgets.QWidget):
    """The live picture in the frame of a viewfinder, the only bright place of the window."""

    clicked = QtCore.Signal(float, float)

    def __init__(self) -> None:
        super().__init__()
        self.image: QtGui.QImage | None = None
        self.lines = ("", "", "")
        self.box = QtCore.QRectF()
        self.focus_point: QtCore.QPointF | None = None
        self.focus_timer = QtCore.QTimer(self, interval=1200, singleShot=True)
        self.focus_timer.timeout.connect(self.hide_focus)
        self.setMinimumSize(480, 270)

    def set_lines(self, title: str, text: str, mono: str) -> None:
        """What to say while there is no picture."""
        if (title, text, mono) != self.lines:
            self.lines = (title, text, mono)
            self.update()

    def hide_focus(self) -> None:
        self.focus_point = None
        self.update()

    def show_focus(self, fx: float, fy: float) -> None:
        """Shows the focus frame at a point (parts of the width and height of the picture)."""
        self.focus_point = QtCore.QPointF(fx, fy)
        self.focus_timer.start()
        self.update()

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        pos = e.position()
        if self.image is not None and self.box.contains(pos):
            self.clicked.emit((pos.x() - self.box.left()) / self.box.width(),
                              (pos.y() - self.box.top()) / self.box.height())

    def set_frame(self, frame: np.ndarray | None) -> None:
        if frame is None:
            self.image = None
        else:
            h, w = frame.shape[:2]
            self.image = QtGui.QImage(frame.data, w, h, 3 * w, QtGui.QImage.Format.Format_BGR888).copy()
        self.update()

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        area = QtCore.QRectF(self.rect())
        # A 16:9 frame that fits into the free space
        w = min(area.width(), area.height() * 16 / 9)
        h = w * 9 / 16
        box = QtCore.QRectF(area.center().x() - w / 2, area.top(), w, h)
        self.box = box
        path = QtGui.QPainterPath()
        path.addRoundedRect(box, 12, 12)
        p.fillPath(path, QtGui.QColor("#000000"))
        if self.image is not None:
            p.save()
            p.setClipPath(path)
            p.drawImage(box, self.image)
            p.restore()
        else:
            self.paint_empty(p, box)
        p.setPen(QtGui.QPen(QtGui.QColor(237, 237, 237, 20), 1))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)
        self.paint_marks(p, box.adjusted(16, 16, -16, -16))
        if self.focus_point is not None and self.image is not None:
            cx = box.left() + self.focus_point.x() * box.width()
            cy = box.top() + self.focus_point.y() * box.height()
            p.setPen(QtGui.QPen(QtGui.QColor(TEXT), 1.5))
            p.drawRect(QtCore.QRectF(cx - 28, cy - 28, 56, 56))

    @staticmethod
    def paint_marks(p: QtGui.QPainter, r: QtCore.QRectF) -> None:
        """Corners of the viewfinder."""
        pen = QtGui.QPen(QtGui.QColor(237, 237, 237, 150), 1.5)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.FlatCap)
        p.setPen(pen)
        n = 16.0
        for x, y, dx, dy in ((r.left(), r.top(), 1, 1), (r.right(), r.top(), -1, 1),
                             (r.left(), r.bottom(), 1, -1), (r.right(), r.bottom(), -1, -1)):
            p.drawLine(QtCore.QPointF(x, y), QtCore.QPointF(x + n * dx, y))
            p.drawLine(QtCore.QPointF(x, y), QtCore.QPointF(x, y + n * dy))

    def paint_empty(self, p: QtGui.QPainter, box: QtCore.QRectF) -> None:
        """Three centred lines; a long one is wrapped."""
        title, text, mono = (QtGui.QFont(self.font()) for _ in range(3))
        title.setPixelSize(20)
        title.setWeight(QtGui.QFont.Weight.Medium)
        text.setPixelSize(14)
        mono.setFamilies(["Cascadia Mono", "Consolas"])
        mono.setPixelSize(12)
        flags = QtCore.Qt.AlignmentFlag.AlignHCenter | QtCore.Qt.AlignmentFlag.AlignTop | \
            QtCore.Qt.TextFlag.TextWordWrap
        width = box.width() - 80
        blocks = []
        for words, font, color, gap in zip(self.lines, (title, text, mono), (TEXT, SECOND, MUTED), (8, 16, 0)):
            if words:
                room = QtCore.QRectF(0, 0, width, 1000)
                height = QtGui.QFontMetricsF(font).boundingRect(room, int(flags), words).height()
                blocks.append((words, font, color, height, gap))
        y = box.center().y() - sum(b[3] + b[4] for b in blocks) / 2
        for words, font, color, height, gap in blocks:
            p.setFont(font)
            p.setPen(QtGui.QColor(color))
            p.drawText(QtCore.QRectF(box.left() + 40, y, width, height + 2), int(flags), words)
            y += height + gap


class Segmented(QtWidgets.QFrame):
    """A choice between a few options."""

    changed = QtCore.Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("segmented")
        self.row = QtWidgets.QHBoxLayout(self)
        self.row.setContentsMargins(2, 2, 2, 2)
        self.row.setSpacing(2)
        self.group = QtWidgets.QButtonGroup(self)
        self.group.buttonClicked.connect(self.on_click)
        self.values: list[object] = []
        self.value: object = None

    def on_click(self, button: QtWidgets.QAbstractButton) -> None:
        self.value = button.property("val")
        self.changed.emit(self.value)

    def set_options(self, options: list[tuple[str, object]]) -> None:
        """Sets the options; the same values with other names (another language) keep their buttons."""
        values = [v for _label, v in options]
        if values != self.values:
            self.values = values
            for b in self.group.buttons():
                self.group.removeButton(b)
                self.row.removeWidget(b)
                b.hide()
                b.deleteLater()
            for val in values:
                b = QtWidgets.QPushButton()
                b.setCheckable(True)
                b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                b.setProperty("val", val)
                self.group.addButton(b)
                self.row.addWidget(b, 1)
        for b, (label, _val) in zip(self.group.buttons(), options):
            if b.text() != label:
                b.setText(label)
        self.set_value(self.value)

    def set_value(self, value: object) -> None:
        """Marks an option without the signal."""
        self.value = value
        for b in self.group.buttons():
            b.setChecked(b.property("val") == value)


class Switch(QtWidgets.QAbstractButton):
    def __init__(self, checked: bool) -> None:
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(36, 20)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        on = self.isChecked()
        p.setPen(QtGui.QPen(QtGui.QColor(237, 237, 237, 20), 1) if not on else QtCore.Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor(TEXT if on else RAISED))
        p.drawRoundedRect(QtCore.QRectF(0.5, 0.5, 35, 19), 9.5, 9.5)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor(BG if on else MUTED))
        p.drawEllipse(QtCore.QRectF(19 if on else 3, 3, 14, 14))
        if self.hasFocus():
            p.setPen(QtGui.QPen(QtGui.QColor(SECOND), 1))
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QtCore.QRectF(0.5, 0.5, 35, 19), 9.5, 9.5)


STYLE = f"""
* {{ font-family: {UI_FONT}; font-size: 14px; color: {TEXT}; }}
#window {{ background: {BG}; }}
#side {{ background: {DEEP}; border-left: 1px solid {LINE}; }}
#scroll, #scroll > QWidget > QWidget {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {ACTIVE}; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
#wordmark {{ font-size: 16px; font-weight: 600; }}
#section {{ font-size: 12px; color: {MUTED}; }}
#label {{ font-size: 13px; color: {SECOND}; }}
#status {{ font-size: 14px; font-weight: 500; }}
#readout {{ font-family: {MONO_FONT}; font-size: 12px; color: {MUTED}; }}
#note {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 12px; }}
#note[alert="true"] {{ border-color: rgba(229,72,77,0.55); }}
#noteTitle {{ font-size: 13px; font-weight: 600; }}
#noteText {{ font-size: 13px; color: {SECOND}; }}
#noteMono {{ font-family: {MONO_FONT}; font-size: 13px; color: {TEXT}; }}
#segmented {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 8px; }}
#segmented QPushButton {{ background: transparent; border: 1px solid transparent; border-radius: 6px;
    min-height: 28px; font-size: 13px; color: {SECOND}; padding: 0 4px; }}
#segmented QPushButton:hover {{ color: {TEXT}; }}
#segmented QPushButton:checked {{ background: {ACTIVE}; border-color: {LINE}; color: {TEXT}; }}
#segmented QPushButton:focus {{ border-color: rgba(237,237,237,0.3); }}
#segmented QPushButton:disabled {{ color: #5c5c61; }}
#segmented QLabel {{ font-family: {MONO_FONT}; font-size: 13px; color: {TEXT}; }}
#tool {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 8px; min-height: 32px;
    padding: 0 16px; font-size: 13px; color: {TEXT}; }}
#tool:hover {{ background: {RAISED}; }}
#tool:pressed {{ background: {ACTIVE}; }}
#tool:checked, #main {{ background: {TEXT}; color: {BG}; border-color: {TEXT}; }}
#tool:disabled {{ color: #5c5c61; }}
#tool:focus {{ border-color: rgba(237,237,237,0.3); }}
#main {{ border: none; border-radius: 8px; min-height: 32px; font-size: 13px; font-weight: 600; }}
#main:hover {{ background: #ffffff; }}
#main:pressed {{ background: #c8c8ca; }}
QMenu {{ background: {CARD}; border: 1px solid {LINE}; padding: 4px; }}
QMenu::item {{ padding: 6px 16px; border-radius: 6px; }}
QMenu::item:selected {{ background: {ACTIVE}; }}
"""


class Window(QtWidgets.QWidget):
    def __init__(self, core: Core, settings: dict, autostart: bool) -> None:
        super().__init__()
        self.core, self.settings = core, settings
        self.texts: list = []
        self.shown_seq = -1
        self.shown_phone = -1
        self.address = lan_ip()
        self.tray: QtWidgets.QSystemTrayIcon | None = None
        self.really_quit = False
        self.setObjectName("window")
        self.setWindowTitle(APP)
        self.setWindowIcon(app_icon())
        self.setMinimumSize(900, 460)
        screen = self.screen().availableGeometry()
        self.resize(min(1200, screen.width() - 40), min(660, screen.height() - 60))

        root = QtWidgets.QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addLayout(self.build_main(), 1)
        root.addWidget(self.build_side(autostart))

        self.timer = QtCore.QTimer(self, interval=40)
        self.timer.timeout.connect(self.refresh)
        self.address_timer = QtCore.QTimer(self, interval=3000)
        self.address_timer.timeout.connect(self.check_address)

    def text(self, show) -> None:
        """Calls show now and again after the language was switched."""
        self.texts.append(show)
        show()

    def set_language(self, value: str) -> None:
        global lang
        lang = value
        self.change("lang", value)
        self.retext()

    def retext(self) -> None:
        for show in self.texts:
            show()
        self.shown_phone = -1
        self.refresh()

    # --- building -----------------------------------------------------------
    def build_main(self) -> QtWidgets.QVBoxLayout:
        """Left part: the status line, the picture and the controls of the phone."""
        main = QtWidgets.QVBoxLayout()
        main.setContentsMargins(24, 0, 24, 24)
        main.setSpacing(0)
        head = QtWidgets.QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(10)
        self.tally = Tally()
        self.status = QtWidgets.QLabel(objectName="status", textFormat=QtCore.Qt.TextFormat.PlainText)
        self.readout = QtWidgets.QLabel(objectName="readout")
        head.addWidget(self.tally)
        head.addWidget(self.status)
        head.addStretch(1)
        head.addWidget(self.readout)
        head_box = QtWidgets.QWidget()
        head_box.setFixedHeight(56)
        head_box.setLayout(head)
        self.monitor = Monitor()
        self.monitor.clicked.connect(self.on_monitor_click)
        main.addWidget(head_box)
        main.addWidget(self.monitor, 1)

        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(0, 16, 0, 0)
        bar.setSpacing(8)
        self.camera_seg = Segmented()
        self.camera_seg.changed.connect(lambda v: self.core.send(cmd="camera", id=v))
        zoom_box = QtWidgets.QFrame(objectName="segmented")
        zoom_row = QtWidgets.QHBoxLayout(zoom_box)
        zoom_row.setContentsMargins(2, 2, 2, 2)
        zoom_row.setSpacing(2)
        self.zoom_out = QtWidgets.QPushButton("−")
        self.zoom_in = QtWidgets.QPushButton("+")
        self.zoom_value = QtWidgets.QLabel()
        self.zoom_value.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.zoom_value.setFixedWidth(52)
        for b, step in ((self.zoom_out, -1), (self.zoom_in, 1)):
            b.setFixedWidth(36)
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            b.setAutoRepeat(True)
            b.clicked.connect(lambda _=False, d=step: self.core.send(cmd="zoom", dir=d))
        zoom_row.addWidget(self.zoom_out)
        zoom_row.addWidget(self.zoom_value)
        zoom_row.addWidget(self.zoom_in)
        self.focus_btn = QtWidgets.QPushButton(objectName="tool")
        self.focus_btn.clicked.connect(lambda: self.focus_at(0.5, 0.5))
        self.text(lambda: self.focus_btn.setText(T("Фокус", "Focus")))
        self.torch_btn = QtWidgets.QPushButton(objectName="tool")
        self.torch_btn.setCheckable(True)
        self.torch_btn.clicked.connect(lambda on: self.core.send(cmd="torch", on=bool(on)))
        self.text(lambda: self.torch_btn.setText(T("Фонарик", "Light")))
        for b in (self.focus_btn, self.torch_btn):
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        bar.addWidget(self.camera_seg, 1)
        bar.addWidget(zoom_box)
        bar.addWidget(self.focus_btn)
        bar.addWidget(self.torch_btn)
        self.phone_controls = (self.camera_seg, self.zoom_out, self.zoom_in, self.focus_btn, self.torch_btn)
        main.addLayout(bar)
        return main

    def build_side(self, autostart: bool) -> QtWidgets.QFrame:
        """Right panel: the settings, which scroll in a low window, and the card about the virtual camera."""
        settings = self.settings
        side = QtWidgets.QFrame(objectName="side")
        side.setFixedWidth(272)
        outer = QtWidgets.QVBoxLayout(side)
        outer.setContentsMargins(0, 0, 0, 20)
        outer.setSpacing(0)
        mark = QtWidgets.QHBoxLayout()
        mark.setContentsMargins(20, 0, 20, 0)
        mark.addWidget(QtWidgets.QLabel(APP, objectName="wordmark"), 1)
        mark.addWidget(QtWidgets.QLabel(VERSION, objectName="readout"))
        mark_box = QtWidgets.QWidget()
        mark_box.setFixedHeight(56)
        mark_box.setLayout(mark)
        outer.addWidget(mark_box)

        inner = QtWidgets.QWidget()
        col = QtWidgets.QVBoxLayout(inner)
        col.setContentsMargins(20, 4, 20, 8)
        col.setSpacing(0)
        scroll = QtWidgets.QScrollArea(objectName="scroll", widgetResizable=True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

        self.add_head(col, lambda: T("Картинка", "Picture"))
        self.size_seg = self.add_field(
            col, lambda: T("Разрешение", "Resolution"), lambda: [("720p", "720p"), ("1080p", "1080p")],
            settings["size"], self.set_size)
        self.quality_seg = self.add_field(
            col, lambda: T("Качество", "Quality"),
            lambda: [(T("Эконом", "Low"), 60), (T("Обычное", "Normal"), 80), (T("Высокое", "High"), 92)],
            80, lambda v: self.core.send(cmd="quality", value=v))
        self.add_field(
            col, lambda: T("Кадр", "Frame"),
            lambda: [(T("С полями", "With bars"), False), (T("Заполнить", "Fill"), True)],
            bool(settings["fill"]), lambda v: self.change("fill", v))
        mirror = Switch(bool(settings["mirror"]))
        mirror.toggled.connect(lambda v: self.change("mirror", v))
        self.add_row(col, lambda: T("Отразить по горизонтали", "Mirror the picture"), mirror)

        col.addSpacing(12)
        self.add_head(col, lambda: T("Программа", "Program"))
        lang_seg = Segmented()
        lang_seg.set_options([("English", "en"), ("Русский", "ru")])
        lang_seg.set_value(settings["lang"])
        lang_seg.setFixedWidth(148)
        lang_seg.changed.connect(self.set_language)
        self.add_row(col, lambda: T("Язык", "Language"), lang_seg)
        start = Switch(autostart)
        start.toggled.connect(set_autostart)
        self.add_row(col, lambda: T("Запускать вместе с Windows", "Start with Windows"), start)
        col.addStretch(1)

        self.note = QtWidgets.QFrame(objectName="note")
        nl = QtWidgets.QVBoxLayout(self.note)
        nl.setContentsMargins(16, 12, 16, 14)
        nl.setSpacing(4)
        self.note_title = QtWidgets.QLabel(objectName="noteTitle", wordWrap=True)
        self.note_text = QtWidgets.QLabel(objectName="noteText", wordWrap=True)
        self.note_mono = QtWidgets.QLabel(objectName="noteMono")
        self.note_btn = QtWidgets.QPushButton(objectName="main")
        self.note_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.note_btn.clicked.connect(self.on_note_button)
        for w in (self.note_title, self.note_text, self.note_mono):
            nl.addWidget(w)
        nl.addSpacing(6)
        nl.addWidget(self.note_btn)
        frame = QtWidgets.QHBoxLayout()
        frame.setContentsMargins(20, 0, 20, 0)
        frame.addWidget(self.note)
        outer.addLayout(frame)
        return side

    def add_label(self, name: str, words) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(objectName=name)
        self.text(lambda: label.setText(words()))
        return label

    def add_head(self, col: QtWidgets.QVBoxLayout, words) -> None:
        col.addWidget(self.add_label("section", words))
        col.addSpacing(8)

    def add_field(self, col: QtWidgets.QVBoxLayout, words, options, value: object, on_change) -> Segmented:
        seg = Segmented()
        self.text(lambda: seg.set_options(options()))
        seg.set_value(value)
        seg.changed.connect(on_change)
        col.addWidget(self.add_label("label", words))
        col.addSpacing(6)
        col.addWidget(seg)
        col.addSpacing(12)
        return seg

    def add_row(self, col: QtWidgets.QVBoxLayout, words, control: QtWidgets.QWidget) -> None:
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.add_label("label", words), 1)
        row.addWidget(control)
        box = QtWidgets.QWidget()
        box.setFixedHeight(38)
        box.setLayout(row)
        col.addWidget(box)

    def add_tray(self) -> None:
        self.tray = QtWidgets.QSystemTrayIcon(app_icon(), self)
        menu = QtWidgets.QMenu(self)
        show = menu.addAction("", self.show_window)
        leave = menu.addAction("", self.quit)
        self.text(lambda: show.setText(T("Открыть PhoneCam", "Open PhoneCam")))
        self.text(lambda: leave.setText(T("Выйти", "Exit")))
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.on_tray)
        self.tray.show()

    # --- actions ------------------------------------------------------------
    def change(self, key: str, value: object) -> None:
        self.settings[key] = value
        try:
            settings_path().write_text(json.dumps(self.settings), encoding="utf-8")
        except OSError:
            pass

    def set_size(self, size: str) -> None:
        """One resolution for everything: the phone records in it and the camera in Windows has it."""
        self.change("size", size)
        self.core.send(cmd="resolution", value=int(size.rstrip("p")))

    def focus_at(self, x: float, y: float) -> None:
        """Focuses; x, y are parts of the width and height of the original picture of the phone."""
        self.core.send(cmd="focus", x=x, y=y)

    def on_monitor_click(self, fx: float, fy: float) -> None:
        # From a point in the window to a point of the original picture: take away bars or cuts and the mirroring
        w, h = self.core.src_size
        out_w, out_h = SIZES[self.settings["size"]]
        if not w or not h:
            return
        scale = max(out_w / w, out_h / h) if self.settings["fill"] else min(out_w / w, out_h / h)
        x = (fx * out_w - (out_w - w * scale) / 2) / (w * scale)
        y = (fy * out_h - (out_h - h * scale) / 2) / (h * scale)
        if not (0 <= x <= 1 and 0 <= y <= 1):
            return
        if self.settings["mirror"]:
            x = 1 - x
        self.monitor.show_focus(fx, fy)
        self.focus_at(x, y)

    def on_note_button(self) -> None:
        if self.core.driver == "broken":
            virtualcam.repair_driver(self.core.driver_files)
        else:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl(OBS_SITE))

    def check_address(self) -> None:
        """The computer may get a network or another address while the program runs."""
        if not self.core.connected:
            self.address = lan_ip()

    # --- showing the state --------------------------------------------------
    def show_phone_state(self) -> None:
        """Repeats on the computer what is set on the phone."""
        phone = self.core.phone
        connected = bool(phone)
        cameras = [(camera_name(c), c.get("id")) for c in phone.get("cameras", []) if isinstance(c, dict)]
        self.camera_seg.set_options(cameras or [(T("Камеры телефона", "Cameras of the phone"), "")])
        self.camera_seg.set_value(phone.get("camera"))
        zoom = float(phone.get("zoom", 1.0))
        self.zoom_value.setText(decimal(f"{zoom:.1f}×"))
        for w in self.phone_controls:
            w.setEnabled(connected)
        if connected:
            self.zoom_out.setEnabled(zoom > float(phone.get("zoomMin", 1.0)) + 0.01)
            self.zoom_in.setEnabled(zoom < float(phone.get("zoomMax", 1.0)) - 0.01)
            self.torch_btn.setEnabled(bool(phone.get("hasFlash")))
            self.quality_seg.set_value(phone.get("quality"))
        self.torch_btn.setChecked(bool(phone.get("torch")))
        self.size_seg.set_value(self.settings["size"])

    def show_note(self) -> None:
        """The card about the virtual camera: what to choose in other programs, or what is missing."""
        core = self.core
        title = mono = button = ""
        if core.driver == "missing":
            title = T("Нужна программа OBS Studio", "OBS Studio is needed")
            text = T("Её драйвер показывает картинку телефона как камеру Windows. Установите OBS, запускать его не нужно",
                     "Its driver shows the picture of the phone as a camera in Windows. "
                     "Install OBS, you do not have to run it")
            button = T("Открыть obsproject.com", "Open obsproject.com")
        elif core.driver == "broken":
            title = T("Windows не находит драйвер OBS", "Windows cannot find the OBS driver")
            text = T("После обновления OBS он лежит в другом месте, поэтому программы не видят камеру",
                     "It moved with an update of OBS, so other programs do not see the camera")
            button = T("Исправить", "Repair")
        elif core.busy:
            title = T("Виртуальная камера занята", "The virtual camera is taken")
            text = T("Закройте OBS или выключите в нём виртуальную камеру", "Close OBS or turn off its virtual camera")
            mono = T("Повтор каждые 2 с", "Trying again every 2 s")
        else:
            text = T("В Discord, Zoom и браузере выберите камеру", "In Discord, Zoom or a browser choose the camera")
            mono = "OBS Virtual Camera"
        for label, words in ((self.note_title, title), (self.note_text, text), (self.note_mono, mono)):
            label.setText(words)
            label.setVisible(bool(words))
        self.note_btn.setText(button)
        self.note_btn.setVisible(bool(button))
        if self.note.property("alert") != bool(title):
            self.note.setProperty("alert", bool(title))
            self.note.style().polish(self.note)

    def show_empty(self) -> None:
        """What stands in place of the picture."""
        core = self.core
        if not core.tcp_ok:
            self.monitor.set_lines(
                T(f"Порт {TCP_PORT} занят другой программой", f"Port {TCP_PORT} is taken by another program"),
                T("Без него телефон не подключится. PhoneCam пробует снова каждые 2 с",
                  "The phone cannot connect without it. PhoneCam tries again every 2 s"), "")
        elif core.connected:
            self.monitor.set_lines(
                T("Телефон подключён, но картинки нет", "The phone is connected but sends no picture"),
                T("Посмотрите на его экран: камеру может использовать другое приложение",
                  "Look at its screen: another app may be using the camera"), "")
        else:
            self.monitor.set_lines(
                T("Откройте PhoneCam на телефоне", "Open PhoneCam on the phone"),
                T("Телефон и компьютер должны быть в одной сети", "The phone and the computer must be in the same network")
                if core.udp_ok else
                T(f"Порт {UDP_PORT} занят, поэтому введите на телефоне адрес компьютера",
                  f"Port {UDP_PORT} is taken, so enter the address of this computer on the phone"),
                f"{T('Этот компьютер', 'This computer')}  {self.address}" if self.address else
                T("Нет сети", "No network"))

    def refresh(self) -> None:
        core = self.core
        if core.phone_seq != self.shown_phone:
            self.shown_phone = core.phone_seq
            self.show_phone_state()
        live = core.connected and core.preview is not None
        self.tally.set_live(live)
        if live:
            self.status.setText(f"{T('В эфире', 'Live')} · {core.peer_name}")
            w, h = core.src_size
            self.readout.setText(decimal(f"{w}×{h}   {core.fps:4.1f} {T('к/с', 'fps')}   "
                                         f"{core.mbit:4.1f} {T('Мбит/с', 'Mbit/s')}"))
        else:
            self.status.setText(f"{T('Подключено', 'Connected')} · {core.peer_name}" if core.connected else
                                T("Ожидание телефона", "Waiting for the phone"))
            self.readout.setText("")
        self.show_note()
        self.show_empty()
        if core.preview_seq != self.shown_seq and self.isVisible():
            self.shown_seq = core.preview_seq
            self.monitor.set_frame(core.preview)
        tip = f"{APP}: {T('в эфире', 'live') if live else T('ожидание телефона', 'waiting for the phone')}"
        if self.tray is not None and self.tray.toolTip() != tip:
            self.tray.setToolTip(tip)

    # --- window and tray ----------------------------------------------------
    def on_tray(self, reason: QtWidgets.QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QtWidgets.QSystemTrayIcon.ActivationReason.Trigger,
                      QtWidgets.QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_window()

    def show_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit(self) -> None:
        self.really_quit = True
        self.close()

    def closeEvent(self, e: QtGui.QCloseEvent) -> None:
        # The close button hides the window in the tray, so that the camera goes on working
        if not self.really_quit and self.tray is not None and self.tray.isVisible():
            e.ignore()
            self.hide()
            if not self.settings.get("tray_hint_shown"):
                self.tray.showMessage(APP, T("PhoneCam работает в трее. Выйти можно через значок рядом с часами",
                                             "PhoneCam goes on in the tray. To exit, right-click the icon near the clock"),
                                      app_icon(), 4000)
                self.change("tray_hint_shown", True)
            return
        self.timer.stop()
        if self.tray is not None:
            self.tray.hide()
        self.core.shutdown()
        e.accept()
        QtWidgets.QApplication.quit()


INSTANCE_KEY = f"{APP}-{os.environ.get('USERNAME', 'user')}"


def wake_running_copy(show: bool) -> bool:
    """If PhoneCam runs already, asks it to show its window. True means that there is such a copy."""
    sock = QtNetwork.QLocalSocket()
    sock.connectToServer(INSTANCE_KEY)
    if not sock.waitForConnected(500):
        return False
    if show:
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(500)
    sock.disconnectFromServer()
    return True


def make_app() -> QtWidgets.QApplication:
    app = QtWidgets.QApplication(sys.argv[:1])
    app.setApplicationName(APP)
    app.setQuitOnLastWindowClosed(False)
    try:
        app.styleHints().setColorScheme(QtCore.Qt.ColorScheme.Dark)
    except AttributeError:
        pass
    app.setStyleSheet(STYLE)
    return app


def main() -> None:
    global lang
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--tray", action="store_true")
    parser.add_argument("--shots")
    parser.add_argument("--lang", choices=("en", "ru"), default="en")
    args, _others = parser.parse_known_args()
    if args.shots:
        # Saves pictures of the window with a made-up phone and leaves; nothing on the PC is touched
        import shots
        shots.make(sys.modules[__name__], Path(args.shots), args.lang)
        return

    app = make_app()
    # A second copy could take neither the ports nor the camera: open the window of the first one instead
    if wake_running_copy(show=not args.tray):
        return
    QtNetwork.QLocalServer.removeServer(INSTANCE_KEY)
    server = QtNetwork.QLocalServer()
    server.listen(INSTANCE_KEY)

    settings = load_settings()
    lang = settings["lang"]
    refresh_autostart()
    core = Core(settings)
    core.start()
    win = Window(core, settings, bool(autostart_entry()))
    win.add_tray()
    win.timer.start()
    win.address_timer.start()

    def on_wake() -> None:
        conn = server.nextPendingConnection()
        if conn is None:
            return
        conn.readyRead.connect(win.show_window)
        conn.disconnected.connect(conn.deleteLater)

    server.newConnection.connect(on_wake)
    if not args.tray:
        win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
