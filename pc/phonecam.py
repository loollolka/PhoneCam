"""PhoneCam для ПК: принимает видео с телефона и отдаёт его в OBS Virtual Camera.

Протокол (всё по локальной сети):
  UDP 47800  телефон шлёт широковещательно b"PCAM?", ПК отвечает b"PCAM!" + порт + имя.
  TCP 47801  телефон: b"PCAM" + версия(1) + длина имени(u16) + имя,
             далее кадры: длина(u32) + поворот(u8, шаги по 90°) + JPEG;
             поворот 0xFF означает не кадр, а JSON с состоянием телефона
             (список камер, зум, фонарик, разрешение, качество).
             ПК в ответ шлёт команды: по одной JSON-строке на команду.
"""

import json
import os
import socket
import struct
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import pyvirtualcam
from PySide6 import QtCore, QtGui, QtNetwork, QtWidgets

APP = "PhoneCam"
TCP_PORT = 47801
UDP_PORT = 47800
MAX_FRAME = 24 * 1024 * 1024

# Графитовая шкала и один акцент — сигнальная лампа
DEEP, BG, CARD, RAISED, ACTIVE = "#0f0f10", "#141415", "#19191b", "#232325", "#2e2e31"
TEXT, SECOND, MUTED = "#ededed", "#a1a1a6", "#85858b"
LINE = "rgba(237,237,237,0.08)"
LIVE = "#e5484d"
UI_FONT = '"Segoe UI Variable Text", "Segoe UI"'
MONO_FONT = '"Cascadia Mono", "Consolas"'

SIZES = {"720p": (1280, 720), "1080p": (1920, 1080)}
DEFAULTS = {"size": "720p", "fill": False, "mirror": False}


def settings_path() -> Path:
    base = Path(os.environ.get("APPDATA", Path.home())) / APP
    base.mkdir(parents=True, exist_ok=True)
    return base / "settings.json"


def load_settings() -> dict:
    data = dict(DEFAULTS)
    try:
        data.update(json.loads(settings_path().read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    if data["size"] not in SIZES:
        data["size"] = "720p"
    return data


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def fit(img: np.ndarray, w: int, h: int, fill: bool) -> np.ndarray:
    """Вписывает кадр в размер камеры: с чёрными полями или с обрезкой краёв."""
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
    """Кадр «нет сигнала»: пустое кольцо сигнальной лампы на почти чёрном фоне."""
    img = np.full((h, w, 3), 16, np.uint8)
    cv2.circle(img, (w // 2, h // 2), h // 24, (110, 110, 110), max(2, h // 360), cv2.LINE_AA)
    return img


ROTATE = {1: cv2.ROTATE_90_CLOCKWISE, 2: cv2.ROTATE_180, 3: cv2.ROTATE_90_COUNTERCLOCKWISE}


class Core:
    """Сеть и виртуальная камера. Работает в фоновых потоках, окно только читает состояние."""

    def __init__(self, settings: dict) -> None:
        self.settings = settings
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.reopen = threading.Event()
        self.jpeg: bytes | None = None
        self.rot = 0
        self.seq = 0
        self.jpeg_time = 0.0
        self.connected = False
        self.peer_name = ""
        self.src_size = (0, 0)
        self.fps = 0.0
        self.mbit = 0.0
        self.cam_error = ""
        self.net_error = ""
        self.preview: np.ndarray | None = None
        self.preview_seq = 0
        self.conn: socket.socket | None = None
        self.send_lock = threading.Lock()
        self.phone: dict = {}
        self.phone_seq = 0
        self.threads = [threading.Thread(target=t, daemon=True)
                        for t in (self.camera_loop, self.server_loop, self.discovery_loop)]

    def start(self) -> None:
        for t in self.threads:
            t.start()

    def shutdown(self) -> None:
        self.stop.set()
        for t in self.threads:
            t.join(timeout=1.5)

    def send(self, **command: object) -> None:
        """Отправляет телефону команду (смена камеры, зум, фокус, фонарик...)."""
        conn = self.conn
        if conn is None:
            return
        try:
            with self.send_lock:
                conn.sendall((json.dumps(command) + "\n").encode("utf-8"))
        except OSError:
            pass

    # --- виртуальная камера -------------------------------------------------
    def camera_loop(self) -> None:
        while not self.stop.is_set():
            w, h = SIZES[self.settings["size"]]
            self.reopen.clear()
            try:
                cam = pyvirtualcam.Camera(width=w, height=h, fps=30,
                                          fmt=pyvirtualcam.PixelFormat.BGR, backend="obs")
            except Exception as e:  # noqa: BLE001 - причину показываем в окне
                self.cam_error = str(e)
                self.stop.wait(2.0)
                continue
            self.cam_error = ""
            idle = idle_frame(w, h)
            frame, last_seq = idle, -1
            with cam:
                while not self.stop.is_set() and not self.reopen.is_set():
                    with self.lock:
                        seq, jpeg, rot, t = self.seq, self.jpeg, self.rot, self.jpeg_time
                    if jpeg is not None and seq != last_seq:
                        last_seq = seq
                        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
                        if img is not None:
                            if rot:
                                img = cv2.rotate(img, ROTATE[rot])
                            if self.settings["mirror"]:
                                img = cv2.flip(img, 1)
                            self.src_size = (img.shape[1], img.shape[0])
                            frame = fit(img, w, h, bool(self.settings["fill"]))
                            self.preview, self.preview_seq = frame, seq
                    elif frame is not idle and time.monotonic() - t > 2.0:
                        frame = idle
                        self.preview, self.preview_seq = None, self.preview_seq + 1
                    cam.send(frame)
                    cam.sleep_until_next_frame()

    # --- приём видео --------------------------------------------------------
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
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("0.0.0.0", TCP_PORT))
        except OSError:
            self.net_error = "Порт занят: возможно, PhoneCam уже запущен"
            return
        srv.listen(1)
        srv.settimeout(0.5)
        while not self.stop.is_set():
            try:
                conn, _addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self.serve_phone(conn)
            except (OSError, ConnectionError, struct.error, ValueError):
                pass
            finally:
                self.conn = None
                conn.close()
                self.connected, self.fps, self.mbit = False, 0.0, 0.0
                self.phone, self.phone_seq = {}, self.phone_seq + 1
        srv.close()

    def serve_phone(self, conn: socket.socket) -> None:
        conn.settimeout(4.0)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self.read_exact(conn, 4) != b"PCAM":
            raise ValueError("bad magic")
        _version, name_len = struct.unpack(">BH", self.read_exact(conn, 3))
        self.peer_name = self.read_exact(conn, name_len).decode("utf-8", "replace")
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
        # Камера в Windows идёт в том же разрешении, что снимает телефон
        key = f"{state.get('resolution')}p"
        if key in SIZES and key != self.settings["size"]:
            self.settings["size"] = key
            self.reopen.set()

    # --- поиск ПК телефоном -------------------------------------------------
    def discovery_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", UDP_PORT))
        except OSError:
            return
        sock.settimeout(0.5)
        reply = b"PCAM!" + struct.pack(">H", TCP_PORT) + socket.gethostname().encode("utf-8")
        while not self.stop.is_set():
            try:
                data, addr = sock.recvfrom(64)
            except socket.timeout:
                continue
            except OSError:
                continue
            if data.startswith(b"PCAM?"):
                try:
                    sock.sendto(reply, addr)
                except OSError:
                    pass
        sock.close()


# --- драйвер камеры OBS ---------------------------------------------------------
VCAM_CLSID = "{A3FCE0F5-3493-419F-958A-ABA1250EC20B}"


def _reg_default(path: str) -> str:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            return str(winreg.QueryValueEx(key, "")[0])
    except OSError:
        return ""


def vcam_status() -> tuple[str, dict[str, Path]]:
    """Проверяет, что Windows найдёт драйвер камеры OBS.

    Возвращает состояние ("ok", "broken" — запись в реестре указывает на
    несуществующий файл, обычно после обновления OBS; "missing" — OBS не найден)
    и найденные файлы драйвера для повторной регистрации.
    """
    registered = {
        "64": _reg_default(rf"SOFTWARE\Classes\CLSID\{VCAM_CLSID}\InprocServer32"),
        "32": _reg_default(rf"SOFTWARE\Classes\WOW6432Node\CLSID\{VCAM_CLSID}\InprocServer32"),
    }
    if registered["64"] and Path(registered["64"]).is_file() and \
            (not registered["32"] or Path(registered["32"]).is_file()):
        return "ok", {}
    found: dict[str, Path] = {}
    obs_dir = _reg_default(r"SOFTWARE\OBS Studio")
    if obs_dir and Path(obs_dir).is_dir():
        for bits in ("64", "32"):
            for dll in Path(obs_dir).rglob(f"obs-virtualcam-module{bits}.dll"):
                found[bits] = dll
                break
    return ("broken" if "64" in found else "missing"), found


def vcam_repair(found: dict[str, Path]) -> bool:
    """Регистрирует драйвер заново; Windows спросит разрешение администратора."""
    import ctypes
    windir = os.environ.get("SystemRoot", r"C:\Windows")
    parts = [f'"{windir}\\System32\\regsvr32.exe" /s "{found["64"]}"']
    if "32" in found:
        parts.append(f'"{windir}\\SysWOW64\\regsvr32.exe" /s "{found["32"]}"')
    # cmd снимает внешнюю пару кавычек, поэтому вся команда заключена в ещё одни
    params = '/c "' + " & ".join(parts) + '"'
    result = ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", params, None, 0)
    return result > 32


# --- автозапуск ---------------------------------------------------------------
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --tray'
    return f'"{Path(sys.executable).with_name("pythonw.exe")}" "{Path(__file__).resolve()}" --tray'


def autostart_enabled() -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, APP)
            return True
    except OSError:
        return False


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


# --- интерфейс ----------------------------------------------------------------
def app_icon() -> QtGui.QIcon:
    """Объектив с сигнальной точкой: плоский знак без градиентов."""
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
    """Сигнальная лампа: красная точка в эфире, пустое кольцо в ожидании."""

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
    """Живая картинка в рамке видоискателя — единственное яркое место окна."""

    clicked = QtCore.Signal(float, float)

    def __init__(self) -> None:
        super().__init__()
        self.image: QtGui.QImage | None = None
        self.host = ""
        self.box = QtCore.QRectF()
        self.focus_point: QtCore.QPointF | None = None
        self.focus_timer = QtCore.QTimer(self, interval=1200, singleShot=True)
        self.focus_timer.timeout.connect(self.hide_focus)
        self.setMinimumSize(480, 270)

    def hide_focus(self) -> None:
        self.focus_point = None
        self.update()

    def show_focus(self, fx: float, fy: float) -> None:
        """Рамка наводки в точке (доли ширины и высоты картинки)."""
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
        # Рамка 16:9, вписанная в доступное место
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
        """Уголки видоискателя."""
        pen = QtGui.QPen(QtGui.QColor(237, 237, 237, 150), 1.5)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.FlatCap)
        p.setPen(pen)
        n = 16.0
        for x, y, dx, dy in ((r.left(), r.top(), 1, 1), (r.right(), r.top(), -1, 1),
                             (r.left(), r.bottom(), 1, -1), (r.right(), r.bottom(), -1, -1)):
            p.drawLine(QtCore.QPointF(x, y), QtCore.QPointF(x + n * dx, y))
            p.drawLine(QtCore.QPointF(x, y), QtCore.QPointF(x, y + n * dy))

    def paint_empty(self, p: QtGui.QPainter, box: QtCore.QRectF) -> None:
        center = QtCore.Qt.AlignmentFlag.AlignHCenter | QtCore.Qt.AlignmentFlag.AlignTop
        y = box.center().y() - 44
        font = QtGui.QFont(self.font())
        font.setPixelSize(20)
        font.setWeight(QtGui.QFont.Weight.Medium)
        p.setFont(font)
        p.setPen(QtGui.QColor(TEXT))
        p.drawText(QtCore.QRectF(box.left(), y, box.width(), 28), center, "Откройте PhoneCam на телефоне")
        font.setPixelSize(14)
        font.setWeight(QtGui.QFont.Weight.Normal)
        p.setFont(font)
        p.setPen(QtGui.QColor(SECOND))
        p.drawText(QtCore.QRectF(box.left(), y + 36, box.width(), 20), center,
                   "Телефон и компьютер должны быть в одной сети Wi-Fi")
        mono = QtGui.QFont("Cascadia Mono")
        mono.setStyleHint(QtGui.QFont.StyleHint.Monospace)
        mono.setPixelSize(12)
        p.setFont(mono)
        p.setPen(QtGui.QColor(MUTED))
        p.drawText(QtCore.QRectF(box.left(), y + 72, box.width(), 16), center, f"Этот компьютер  {self.host}")


class Segmented(QtWidgets.QFrame):
    """Переключатель из нескольких вариантов."""

    changed = QtCore.Signal(object)

    def __init__(self, options: list[tuple[str, object]], value: object) -> None:
        super().__init__()
        self.setObjectName("segmented")
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(2)
        self.row = row
        self.group = QtWidgets.QButtonGroup(self)
        self.group.buttonClicked.connect(lambda b: self.changed.emit(b.property("val")))
        self.options: list[tuple[str, object]] = []
        self.set_options(options, value)

    def set_options(self, options: list[tuple[str, object]], value: object) -> None:
        """Заменяет набор вариантов (например, список камер телефона)."""
        if options != self.options:
            self.options = list(options)
            for b in self.group.buttons():
                self.group.removeButton(b)
                b.deleteLater()
            for label, val in options:
                b = QtWidgets.QPushButton(label)
                b.setCheckable(True)
                b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                b.setProperty("val", val)
                self.group.addButton(b)
                self.row.addWidget(b, 1)
        self.set_value(value)

    def set_value(self, value: object) -> None:
        """Отмечает вариант без сигнала changed."""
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
#wordmark {{ font-size: 16px; font-weight: 600; }}
#section {{ font-size: 12px; color: {MUTED}; }}
#label {{ font-size: 13px; color: {SECOND}; }}
#status {{ font-size: 14px; font-weight: 500; }}
#readout {{ font-family: {MONO_FONT}; font-size: 12px; color: {MUTED}; }}
#note {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 12px; }}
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
#tool:checked {{ background: {TEXT}; color: {BG}; border-color: {TEXT}; }}
#tool:disabled {{ color: #5c5c61; }}
#tool:focus {{ border-color: rgba(237,237,237,0.3); }}
QMenu {{ background: {CARD}; border: 1px solid {LINE}; padding: 4px; }}
QMenu::item {{ padding: 6px 16px; border-radius: 6px; }}
QMenu::item:selected {{ background: {ACTIVE}; }}
"""


class Window(QtWidgets.QWidget):
    def __init__(self, core: Core, settings: dict) -> None:
        super().__init__()
        self.core, self.settings = core, settings
        self.shown_seq = -1
        self.shown_phone = -1
        self.really_quit = False
        self.setObjectName("window")
        self.setWindowTitle(APP)
        self.setWindowIcon(app_icon())
        self.resize(1080, 640)
        self.setMinimumSize(940, 600)

        root = QtWidgets.QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Левая часть: строка состояния и картинка
        main = QtWidgets.QVBoxLayout()
        main.setContentsMargins(24, 0, 24, 24)
        main.setSpacing(0)
        head = QtWidgets.QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(10)
        self.tally = Tally()
        self.status = QtWidgets.QLabel("Ожидание телефона", objectName="status")
        self.readout = QtWidgets.QLabel("", objectName="readout")
        head.addWidget(self.tally)
        head.addWidget(self.status)
        head.addStretch(1)
        head.addWidget(self.readout)
        head_box = QtWidgets.QWidget()
        head_box.setFixedHeight(56)
        head_box.setLayout(head)
        self.monitor = Monitor()
        self.monitor.host = lan_ip()
        self.monitor.clicked.connect(self.on_monitor_click)
        main.addWidget(head_box)
        main.addWidget(self.monitor, 1)

        # Управление телефоном: камера, зум, фокус, фонарик
        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(0, 16, 0, 0)
        bar.setSpacing(8)
        self.camera_seg = Segmented([], None)
        self.camera_seg.changed.connect(lambda v: self.core.send(cmd="camera", id=v))
        zoom_box = QtWidgets.QFrame(objectName="segmented")
        zoom_row = QtWidgets.QHBoxLayout(zoom_box)
        zoom_row.setContentsMargins(2, 2, 2, 2)
        zoom_row.setSpacing(2)
        self.zoom_out = QtWidgets.QPushButton("−")
        self.zoom_in = QtWidgets.QPushButton("+")
        self.zoom_value = QtWidgets.QLabel("1,0×")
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
        self.focus_btn = QtWidgets.QPushButton("Фокус", objectName="tool")
        self.focus_btn.clicked.connect(lambda: self.focus_at(0.5, 0.5))
        self.torch_btn = QtWidgets.QPushButton("Фонарик", objectName="tool")
        self.torch_btn.setCheckable(True)
        self.torch_btn.clicked.connect(lambda on: self.core.send(cmd="torch", on=bool(on)))
        for b in (self.focus_btn, self.torch_btn):
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        bar.addWidget(self.camera_seg, 1)
        bar.addWidget(zoom_box)
        bar.addWidget(self.focus_btn)
        bar.addWidget(self.torch_btn)
        self.phone_controls = (self.camera_seg, self.zoom_out, self.zoom_in, self.focus_btn, self.torch_btn)
        main.addLayout(bar)
        root.addLayout(main, 1)

        # Правая панель: настройки
        side = QtWidgets.QFrame(objectName="side")
        side.setFixedWidth(272)
        col = QtWidgets.QVBoxLayout(side)
        col.setContentsMargins(20, 0, 20, 20)
        col.setSpacing(0)
        mark = QtWidgets.QLabel(APP, objectName="wordmark")
        mark.setFixedHeight(56)
        col.addWidget(mark)

        col.addSpacing(8)
        col.addWidget(QtWidgets.QLabel("Картинка", objectName="section"))
        col.addSpacing(12)
        self.size_seg = Segmented([("720p", "720p"), ("1080p", "1080p")], settings["size"])
        self.add_field(col, "Разрешение", self.size_seg, self.set_size)
        self.quality_seg = Segmented([("Эконом", 60), ("Обычное", 80), ("Высокое", 92)], 80)
        self.add_field(col, "Качество", self.quality_seg, lambda v: self.core.send(cmd="quality", value=v))
        self.add_field(col, "Кадр", Segmented([("С полями", False), ("Заполнить", True)], bool(settings["fill"])),
                       lambda v: self.change("fill", v))
        self.add_switch(col, "Отразить по горизонтали", bool(settings["mirror"]),
                        lambda v: self.change("mirror", v))

        col.addSpacing(24)
        col.addWidget(QtWidgets.QLabel("Программа", objectName="section"))
        col.addSpacing(12)
        self.add_switch(col, "Запускать вместе с Windows", autostart_enabled(), set_autostart)
        col.addStretch(1)

        note = QtWidgets.QFrame(objectName="note")
        nl = QtWidgets.QVBoxLayout(note)
        nl.setContentsMargins(16, 12, 16, 12)
        nl.setSpacing(4)
        self.note_text = QtWidgets.QLabel("В Discord, Zoom и браузере выберите камеру", objectName="noteText")
        self.note_text.setWordWrap(True)
        self.note_mono = QtWidgets.QLabel("OBS Virtual Camera", objectName="noteMono")
        self.repair_btn = QtWidgets.QPushButton("Исправить", objectName="tool")
        self.repair_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.repair_btn.clicked.connect(self.repair_vcam)
        self.repair_btn.hide()
        nl.addWidget(self.note_text)
        nl.addWidget(self.note_mono)
        nl.addSpacing(4)
        nl.addWidget(self.repair_btn)
        col.addWidget(note)
        self.vcam_state, self.vcam_files = vcam_status()
        self.vcam_timer = QtCore.QTimer(self, interval=3000)
        self.vcam_timer.timeout.connect(self.check_vcam)
        self.vcam_timer.start()
        root.addWidget(side)

        self.tray = QtWidgets.QSystemTrayIcon(app_icon(), self)
        self.tray.setToolTip(APP)
        menu = QtWidgets.QMenu()
        menu.addAction("Открыть PhoneCam", self.show_window)
        menu.addAction("Выйти", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.on_tray)
        self.tray.show()

        self.timer = QtCore.QTimer(self, interval=40)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    @staticmethod
    def add_field(col: QtWidgets.QVBoxLayout, label: str, control: Segmented, on_change) -> None:
        col.addWidget(QtWidgets.QLabel(label, objectName="label"))
        col.addSpacing(8)
        col.addWidget(control)
        col.addSpacing(16)
        control.changed.connect(on_change)

    @staticmethod
    def add_switch(col: QtWidgets.QVBoxLayout, label: str, value: bool, on_change) -> None:
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        text = QtWidgets.QLabel(label, objectName="label")
        sw = Switch(value)
        sw.toggled.connect(on_change)
        row.addWidget(text, 1)
        row.addWidget(sw)
        box = QtWidgets.QWidget()
        box.setFixedHeight(32)
        box.setLayout(row)
        col.addWidget(box)

    def change(self, key: str, value: object, reopen: bool = False) -> None:
        self.settings[key] = value
        try:
            settings_path().write_text(json.dumps(self.settings), encoding="utf-8")
        except OSError:
            pass
        if reopen:
            self.core.reopen.set()

    def set_size(self, size: str) -> None:
        """Одно разрешение на всё: телефон снимает, камера в Windows отдаёт."""
        self.change("size", size, reopen=True)
        self.core.send(cmd="resolution", value=int(size.rstrip("p")))

    def focus_at(self, x: float, y: float) -> None:
        """Наводит фокус; x, y — доли ширины и высоты исходной картинки телефона."""
        self.core.send(cmd="focus", x=x, y=y)

    def on_monitor_click(self, fx: float, fy: float) -> None:
        # Переводим точку окна в точку исходного кадра: убираем поля/обрезку и отражение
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

    def show_phone_state(self) -> None:
        """Повторяет на ПК то, что сейчас выставлено на телефоне."""
        phone = self.core.phone
        connected = bool(phone)
        cameras = [(str(c.get("label", "")), c.get("id")) for c in phone.get("cameras", [])]
        self.camera_seg.set_options(cameras, phone.get("camera"))
        zoom = float(phone.get("zoom", 1.0))
        self.zoom_value.setText(f"{zoom:.1f}×".replace(".", ","))
        for w in self.phone_controls:
            w.setEnabled(connected)
        if connected:
            self.zoom_out.setEnabled(zoom > float(phone.get("zoomMin", 1.0)) + 0.01)
            self.zoom_in.setEnabled(zoom < float(phone.get("zoomMax", 1.0)) - 0.01)
            self.torch_btn.setEnabled(bool(phone.get("hasFlash")))
            self.quality_seg.set_value(phone.get("quality"))
        self.torch_btn.setChecked(bool(phone.get("torch")))
        self.size_seg.set_value(self.settings["size"])

    def check_vcam(self) -> None:
        self.vcam_state, self.vcam_files = vcam_status()

    def repair_vcam(self) -> None:
        if self.vcam_files and vcam_repair(self.vcam_files):
            # Окно Windows с вопросом открыто; проверяем результат чаще, пока ждём ответа
            self.vcam_timer.setInterval(1000)
            QtCore.QTimer.singleShot(30000, lambda: self.vcam_timer.setInterval(3000))

    def refresh(self) -> None:
        core = self.core
        if core.phone_seq != self.shown_phone:
            self.shown_phone = core.phone_seq
            self.show_phone_state()
        live = core.connected and core.preview is not None
        self.tally.set_live(live)
        if core.net_error:
            self.status.setText(core.net_error)
        elif core.connected:
            self.status.setText(f"В эфире · {core.peer_name}" if live else f"Подключение · {core.peer_name}")
        else:
            self.status.setText("Ожидание телефона")
        if live:
            w, h = core.src_size
            self.readout.setText(f"{w}×{h}   {core.fps:4.1f} к/с   {core.mbit:4.1f} Мбит/с".replace(".", ","))
        else:
            self.readout.setText("")
        self.repair_btn.setVisible(self.vcam_state == "broken" and not core.cam_error)
        if core.cam_error:
            self.note_text.setText("Виртуальная камера занята. Закройте OBS или выключите в нём виртуальную камеру")
            self.note_mono.setText("Повтор каждые 2 с")
        elif self.vcam_state == "broken":
            self.note_text.setText("После обновления OBS драйвер камеры остался по старому адресу, "
                                   "и другие программы её не видят")
            self.note_mono.setText("OBS Virtual Camera")
        elif self.vcam_state == "missing":
            self.note_text.setText("Драйвер камеры OBS не найден. Установите или переустановите OBS Studio")
            self.note_mono.setText("obsproject.com")
        else:
            self.note_text.setText("В Discord, Zoom и браузере выберите камеру")
            self.note_mono.setText("OBS Virtual Camera")
        if core.preview_seq != self.shown_seq and self.isVisible():
            self.shown_seq = core.preview_seq
            self.monitor.set_frame(core.preview)
        self.tray.setToolTip(f"{APP}: в эфире" if live else f"{APP}: ожидание телефона")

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
        # Крестик сворачивает в трей, чтобы камера продолжала работать
        if not self.really_quit and self.tray.isVisible():
            e.ignore()
            self.hide()
            if not self.settings.get("tray_hint_shown"):
                self.tray.showMessage(APP, "PhoneCam работает в трее. Выйти можно через значок рядом с часами",
                                      app_icon(), 4000)
                self.change("tray_hint_shown", True)
            return
        self.timer.stop()
        self.tray.hide()
        self.core.shutdown()
        e.accept()
        QtWidgets.QApplication.quit()


INSTANCE_KEY = f"{APP}-{os.environ.get('USERNAME', 'user')}"


def wake_running_copy(show: bool) -> bool:
    """Если PhoneCam уже запущен, просит его показать окно. True — копия нашлась."""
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


def main() -> None:
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName(APP)
    app.setQuitOnLastWindowClosed(False)
    # Вторая копия не сможет занять ни сеть, ни камеру: вместо неё открываем первую
    if wake_running_copy(show="--tray" not in sys.argv):
        return
    QtNetwork.QLocalServer.removeServer(INSTANCE_KEY)
    server = QtNetwork.QLocalServer()
    server.listen(INSTANCE_KEY)
    try:
        app.styleHints().setColorScheme(QtCore.Qt.ColorScheme.Dark)
    except AttributeError:
        pass
    app.setStyleSheet(STYLE)

    settings = load_settings()
    core = Core(settings)
    core.start()
    win = Window(core, settings)

    def on_wake() -> None:
        conn = server.nextPendingConnection()
        if conn is None:
            return
        conn.readyRead.connect(win.show_window)
        conn.disconnected.connect(conn.deleteLater)

    server.newConnection.connect(on_wake)
    if "--tray" not in sys.argv:
        win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
