"""Zeichnet das App-Symbol und schreibt ein .iconset (wird von build.sh zu .icns gewandelt)."""
import os
import sys

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen

out = sys.argv[1]
os.makedirs(out, exist_ok=True)
app = QGuiApplication(["icon", "-platform", "offscreen"])


def draw(size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.scale(size / 1024, size / 1024)
    grad = QLinearGradient(0, 100, 0, 924)
    grad.setColorAt(0, QColor("#3b4252"))
    grad.setColorAt(1, QColor("#1f232b"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawRoundedRect(QRectF(100, 100, 824, 824), 185, 185)

    # links Pixelraster, rechts glatte Kurve – „aus Pixeln werden Pfade“
    cell = 78
    pixels = [(3, 7), (3, 6), (4, 6), (4, 5), (5, 5), (5, 4), (6, 4), (6, 3)]
    p.setBrush(QColor("#f2c94c"))
    for cx, cy in pixels:
        p.drawRect(QRectF(100 + cx * cell - 40, 150 + cy * cell, cell - 6, cell - 6))

    path = QPainterPath(QPointF(250, 740))
    path.cubicTo(QPointF(420, 720), QPointF(430, 330), QPointF(600, 300))
    path.cubicTo(QPointF(720, 280), QPointF(760, 420), QPointF(800, 520))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("#ffffff"), 34, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawPath(path)
    p.setPen(QPen(QColor("#1f232b"), 12))
    p.setBrush(QColor("#56ccf2"))
    for pt in (QPointF(250, 740), QPointF(600, 300), QPointF(800, 520)):
        p.drawEllipse(pt, 44, 44)
    p.end()
    return img


for base in (16, 32, 128, 256, 512):
    draw(base).save(os.path.join(out, f"icon_{base}x{base}.png"))
    draw(base * 2).save(os.path.join(out, f"icon_{base}x{base}@2x.png"))
