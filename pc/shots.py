"""Pictures of the window for the README, with a made-up phone and a drawn scene instead of a camera.

PhoneCam.exe --shots <folder> --lang=en
"""

import os
from pathlib import Path

from PySide6 import QtCore, QtGui

QPointF, QRectF, Qt = QtCore.QPointF, QtCore.QRectF, QtCore.Qt


def make(program, folder: Path, lang: str) -> None:
    """Saves the window in several states. Nothing appears on the screen; no port, camera or setting is touched."""
    folder.mkdir(parents=True, exist_ok=True)
    # The same size on every PC, whatever the scale of its screen is
    os.environ.update(QT_ENABLE_HIGHDPI_SCALING="0", QT_SCALE_FACTOR="1.5")
    program.lang = lang
    program.lan_ip = lambda: "192.168.1.10"
    app = program.make_app()
    # The scene goes the same way as a picture of the phone
    data = QtCore.QBuffer()
    data.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
    draw_scene(1920, 1080).save(data, "PNG")
    frame = program.Core(dict(program.DEFAULTS)).decode(bytes(data.data()), 0, (1920, 1080))
    name = program.T("Мой телефон", "My phone")
    phone = {"cameras": [{"id": str(i), "kind": kind, "n": 1} for i, kind in enumerate(("wide", "main", "tele", "front"))],
             "camera": "1", "zoom": 1.6, "zoomMin": 1.0, "zoomMax": 8.0, "torch": False, "hasFlash": True,
             "resolution": 1080, "quality": 80}
    on = {"connected": True, "peer_name": name, "phone": phone, "phone_seq": 1}
    live = {**on, "preview": frame, "preview_seq": 1, "src_size": (1920, 1080), "fps": 30.0, "mbit": 41.7}
    states = {
        "live": live,
        "waiting": {},
        "no-obs": {**live, "driver": "missing"},
        "busy": {**live, "busy": True},
        "broken": {"driver": "broken"},
        "no-picture": on,
        "port": {"tcp_ok": False},
        "search-port": {"udp_ok": False},
        "small": live,
        "small-no-obs": {"driver": "missing"},
    }
    for title, state in states.items():
        core = program.Core({**program.DEFAULTS, "lang": lang, "size": "1080p"})
        for key, value in {"driver": "ok", **state}.items():
            setattr(core, key, value)
        window = program.Window(core, core.settings, autostart=True)
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.resize(*((900, 460) if title.startswith("small") else (1200, 660)))
        window.show()
        window.refresh()
        app.processEvents()
        window.grab().save(str(folder / f"{title}.png"))
        window.hide()


def draw_scene(width: int, height: int) -> QtGui.QImage:
    """Somebody with headphones in a room. Drawn for 1600 x 900, scaled to the asked size."""
    size = QtCore.QSize(width, height)
    back = QtGui.QImage(1600, 900, QtGui.QImage.Format.Format_RGB888)
    p = QtGui.QPainter(back)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    _room(p)
    p.end()
    # Small and large again: the room behind the person is out of focus
    smooth = Qt.TransformationMode.SmoothTransformation
    keep = Qt.AspectRatioMode.IgnoreAspectRatio
    image = back.scaled(200, 112, keep, smooth).scaled(size, keep, smooth)
    p = QtGui.QPainter(image)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.scale(width / 1600, height / 900)
    _person(p)
    p.end()
    return image.convertToFormat(QtGui.QImage.Format.Format_RGB888)


def _fill(p: QtGui.QPainter, color: str) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QColor(color))


def _room(p: QtGui.QPainter) -> None:
    wall = QtGui.QLinearGradient(0, 0, 1600, 900)
    wall.setColorAt(0, QtGui.QColor("#587b84"))
    wall.setColorAt(1, QtGui.QColor("#2f4650"))
    p.fillRect(0, 0, 1600, 900, wall)

    # Window with the evening sky
    _fill(p, "#e9e2d6")
    p.drawRect(QRectF(90, 70, 400, 520))
    sky = QtGui.QLinearGradient(0, 90, 0, 570)
    sky.setColorAt(0, QtGui.QColor("#6f8fc0"))
    sky.setColorAt(0.65, QtGui.QColor("#f0b48a"))
    sky.setColorAt(1, QtGui.QColor("#f7d6a6"))
    p.fillRect(QRectF(110, 90, 360, 480), sky)
    for x, y, w, color in ((110, 420, 90, "#4a5878"), (190, 360, 80, "#3d4a68"), (265, 450, 95, "#53617f"),
                           (350, 390, 70, "#414e6d"), (415, 440, 55, "#4d5a79")):
        _fill(p, color)
        p.drawRect(QRectF(x, y, w, 570 - y))
    _fill(p, "#e9e2d6")
    p.drawRect(QRectF(282, 90, 16, 480))
    p.drawRect(QRectF(110, 300, 360, 14))

    # Shelves with books
    for y, books in ((330, ((1130, 34, 150, "#c8553d"), (1168, 26, 170, "#e3b23c"), (1198, 40, 140, "#7ba05b"),
                            (1242, 30, 160, "#d9d2c3"), (1276, 36, 145, "#5b7db1"))),
                     (580, ((1330, 32, 150, "#e08e45"), (1366, 40, 165, "#8f5a7a"), (1410, 28, 140, "#d9d2c3"),
                            (1442, 38, 155, "#4f8a8b")))):
        for x, w, h, color in books:
            _fill(p, color)
            p.drawRect(QRectF(x, y - h, w, h))
        _fill(p, "#a9764a")
        p.drawRect(QRectF(1110, y, 420, 18))

    # Plant
    _fill(p, "#c96f4a")
    p.drawPolygon([QPointF(1385, 250), QPointF(1485, 250), QPointF(1470, 330), QPointF(1400, 330)])
    for angle, length, color in ((-58, 150, "#4f8f5b"), (-28, 180, "#63a86a"), (0, 200, "#4f8f5b"),
                                 (28, 175, "#63a86a"), (56, 150, "#4f8f5b")):
        p.save()
        p.translate(1435, 255)
        p.rotate(angle)
        _fill(p, color)
        p.drawEllipse(QRectF(-20, -length, 40, length))
        p.restore()

    # Lamp and its light
    glow = QtGui.QRadialGradient(QPointF(1210, 640), 420)
    glow.setColorAt(0, QtGui.QColor(255, 214, 140, 190))
    glow.setColorAt(1, QtGui.QColor(255, 214, 140, 0))
    p.fillRect(0, 0, 1600, 900, glow)
    _fill(p, "#ffe3ae")
    p.drawPolygon([QPointF(1160, 590), QPointF(1260, 590), QPointF(1300, 710), QPointF(1120, 710)])
    _fill(p, "#6d5140")
    p.drawRect(QRectF(1202, 710, 16, 190))


def _person(p: QtGui.QPainter) -> None:
    skin, shade, hair, cloth = "#e6b391", "#d49c7a", "#3b2b28", "#d8803a"

    # Shoulders
    body = QtGui.QPainterPath(QPointF(430, 900))
    body.cubicTo(QPointF(450, 720), QPointF(560, 690), QPointF(690, 655))
    body.lineTo(QPointF(910, 655))
    body.cubicTo(QPointF(1040, 690), QPointF(1150, 720), QPointF(1170, 900))
    _fill(p, cloth)
    p.drawPath(body)
    _fill(p, "#b96829")
    p.drawChord(QRectF(655, 575, 290, 170), 180 * 16, 180 * 16)
    _fill(p, "#f3ede2")
    p.drawChord(QRectF(672, 570, 256, 150), 180 * 16, 180 * 16)

    # Neck and head
    neck = QtGui.QPainterPath(QPointF(735, 520))
    neck.cubicTo(QPointF(735, 610), QPointF(730, 630), QPointF(688, 644))
    neck.cubicTo(QPointF(750, 700), QPointF(850, 700), QPointF(912, 644))
    neck.cubicTo(QPointF(870, 630), QPointF(865, 610), QPointF(865, 520))
    _fill(p, shade)
    p.drawPath(neck)
    _fill(p, skin)
    p.drawEllipse(QRectF(652, 395, 46, 80))
    p.drawEllipse(QRectF(902, 395, 46, 80))
    p.drawRoundedRect(QRectF(672, 250, 256, 330), 122, 135)

    # Hair
    top = QtGui.QPainterPath(QPointF(664, 400))
    top.cubicTo(QPointF(640, 200), QPointF(730, 175), QPointF(812, 180))
    top.cubicTo(QPointF(920, 180), QPointF(960, 250), QPointF(936, 400))
    top.cubicTo(QPointF(925, 335), QPointF(900, 318), QPointF(862, 300))
    top.cubicTo(QPointF(800, 330), QPointF(720, 325), QPointF(692, 312))
    top.cubicTo(QPointF(676, 335), QPointF(670, 360), QPointF(664, 400))
    _fill(p, hair)
    p.drawPath(top)

    # Face
    for x in (748, 852):
        _fill(p, "#2c2322")
        p.drawEllipse(QRectF(x - 10, 402, 20, 26))
        _fill(p, "#ffffff")
        p.drawEllipse(QRectF(x - 1, 406, 7, 8))
    pen = QtGui.QPen(QtGui.QColor(hair), 9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawArc(QRectF(722, 368, 52, 30), 35 * 16, 110 * 16)
    p.drawArc(QRectF(826, 368, 52, 30), 35 * 16, 110 * 16)
    p.setPen(QtGui.QPen(QtGui.QColor(shade), 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawArc(QRectF(784, 430, 34, 42), 200 * 16, 140 * 16)
    p.setPen(QtGui.QPen(QtGui.QColor("#a4513f"), 9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawArc(QRectF(752, 470, 96, 58), 205 * 16, 130 * 16)

    # Headphones
    p.setPen(QtGui.QPen(QtGui.QColor("#23262b"), 24, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
    p.drawArc(QRectF(640, 160, 320, 420), 2 * 16, 176 * 16)
    for x in (622, 922):
        _fill(p, "#23262b")
        p.drawRoundedRect(QRectF(x, 360, 56, 128), 26, 26)
        _fill(p, "#3b4048")
        p.drawRoundedRect(QRectF(x + 12, 382, 32, 84), 16, 16)
