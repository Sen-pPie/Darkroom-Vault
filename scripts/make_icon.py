"""Generate the multi-resolution fox creature Windows icon (`assets/dark_room_vault.ico`)."""

from __future__ import annotations

import os
import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication


def render_fox_png(size: int) -> bytes:
    """Render a square transparent PNG of the Dark Room Vault fox icon."""
    img = QImage(size, size, QImage.Format.Format_RGBA8888)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = float(size)

    # Dark slate rounded app badge with subtle blue border
    p.setPen(QPen(QColor("#3b82f6"), max(1.5, s * 0.045)))
    p.setBrush(QColor("#0f172a"))
    p.drawRoundedRect(QRectF(s * 0.06, s * 0.06, s * 0.88, s * 0.88), s * 0.22, s * 0.22)

    # Fluffy tail behind fox
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#fb923c"))
    p.drawEllipse(QRectF(s * 0.56, s * 0.52, s * 0.26, s * 0.22))
    p.setBrush(QColor("#fef3c7"))
    p.drawEllipse(QRectF(s * 0.70, s * 0.54, s * 0.12, s * 0.12))

    # Fox head/body
    p.setPen(QPen(QColor("#ea580c"), max(1.0, s * 0.02)))
    p.setBrush(QColor("#f97316"))
    p.drawEllipse(QRectF(s * 0.20, s * 0.30, s * 0.54, s * 0.48))

    # Pointy fox ears
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#ea580c"))
    for ex in (0.24, 0.52):
        ear = QPainterPath()
        ear.moveTo(s * ex, s * 0.40)
        ear.lineTo(s * (ex + 0.09), s * 0.15)
        ear.lineTo(s * (ex + 0.18), s * 0.40)
        ear.closeSubpath()
        p.drawPath(ear)

    # Cream chest/muzzle patch
    p.setBrush(QColor("#ffedd5"))
    p.drawEllipse(QRectF(s * 0.31, s * 0.53, s * 0.32, s * 0.22))

    # Eyes with crisp white glints
    for eye_x in (0.35, 0.53):
        p.setBrush(QColor("#0f172a"))
        p.drawEllipse(QRectF(s * eye_x, s * 0.44, s * 0.085, s * 0.085))
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QRectF(s * (eye_x + 0.025), s * 0.455, s * 0.032, s * 0.032))

    p.end()

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def build_ico(output_path: Path) -> None:
    """Write a multi-size Windows ICO file."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _ = QApplication.instance() or QApplication([])

    sizes = (16, 32, 48, 64, 256)
    frames = [(sz, render_fox_png(sz)) for sz in sizes]
    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = bytearray()
    blob = bytearray()
    for sz, data in frames:
        dim = 0 if sz >= 256 else sz
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        blob += data
        offset += len(data)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(header + bytes(entries) + bytes(blob))


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    build_ico(root / "assets" / "dark_room_vault.ico")
