from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap


_ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def _render_icon(size: int) -> QImage:
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)

    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    margin = size * 0.07
    outer = QRectF(margin, margin, size - margin * 2, size - margin * 2)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#17202a"))
    painter.drawRoundedRect(outer, size * 0.18, size * 0.18)

    panel = QRectF(size * 0.19, size * 0.19, size * 0.62, size * 0.48)
    painter.setBrush(QColor("#20b8a6"))
    painter.drawRoundedRect(panel, size * 0.09, size * 0.09)

    inset = QRectF(size * 0.28, size * 0.29, size * 0.44, size * 0.20)
    painter.setBrush(QColor("#eafbf8"))
    painter.drawRoundedRect(inset, size * 0.045, size * 0.045)

    painter.setBrush(QColor("#20b8a6"))
    painter.drawEllipse(QRectF(size * 0.34, size * 0.35, size * 0.07, size * 0.07))
    painter.drawEllipse(QRectF(size * 0.59, size * 0.35, size * 0.07, size * 0.07))

    pen = QPen(QColor("#eafbf8"), max(1.0, size * 0.055))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    for x in (0.33, 0.50, 0.67):
        painter.drawLine(
            int(size * x),
            int(size * 0.73),
            int(size * x),
            int(size * 0.82),
        )

    painter.end()
    return image


def create_app_icon() -> QIcon:
    icon = QIcon()
    for size in _ICON_SIZES:
        pixmap = QPixmap.fromImage(_render_icon(size))
        icon.addPixmap(pixmap)
    return icon


def write_windows_icon(path: str | Path, size: int = 256) -> Path:
    target = Path(path).expanduser().absolute()
    target.parent.mkdir(parents=True, exist_ok=True)
    image = _render_icon(size)
    if not image.save(str(target), "ICO"):
        raise RuntimeError(f"Unable to write ICO file: {target}")
    return target
