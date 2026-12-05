"""微信截图式全屏拉框选区工具，带清晰操作步骤横幅与实时尺寸提示。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget


class RegionPickerOverlay(QWidget):
    """全屏半透明遮罩，拖动鼠标框选对话框区域后发出 region_selected(x, y, w, h)。"""

    region_selected = Signal(int, int, int, int)
    cancelled = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.CrossCursor)

        geo = QGuiApplication.primaryScreen().virtualGeometry()
        self.setGeometry(geo)

        self._origin: QPoint | None = None
        self._current: QPoint | None = None

    def _selection_rect(self) -> QRect:
        if self._origin is None or self._current is None:
            return QRect()
        return QRect(self._origin, self._current).normalized()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 125))

        rect = self._selection_rect()
        if not rect.isNull() and rect.width() > 4 and rect.height() > 4:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            painter.fillRect(rect, Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

            pen = QPen(QColor("#FF8FB1"), 2.5, Qt.PenStyle.SolidLine)
            painter.setPen(pen)
            painter.drawRect(rect)

            # 在选框左上角显示实时尺寸徽章
            badge_text = f" {rect.width()} × {rect.height()} px · 松开左键保存 "
            badge_w = max(190, len(badge_text) * 9)
            badge_h = 26
            bx = max(12, min(rect.left(), self.width() - badge_w - 12))
            by = rect.top() - badge_h - 6 if rect.top() > badge_h + 12 else rect.bottom() + 6
            badge_rect = QRectF(bx, by, badge_w, badge_h)
            path = QPainterPath()
            path.addRoundedRect(badge_rect, 6, 6)
            painter.fillPath(path, QColor(15, 18, 28, 230))
            painter.setPen(QColor("#FF8FB1"))
            painter.setFont(QFont("Microsoft YaHei UI", 9, QFont.Weight.Bold))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge_text)

        # 顶部居中醒目操作指南横幅
        banner_w = min(640, self.width() - 40)
        banner_h = 74
        banner_rect = QRectF((self.width() - banner_w) / 2.0, 26, banner_w, banner_h)
        banner_path = QPainterPath()
        banner_path.addRoundedRect(banner_rect, 12, 12)
        painter.fillPath(banner_path, QColor(15, 18, 28, 232))
        painter.setPen(QPen(QColor(255, 143, 177, 170), 1.2))
        painter.drawPath(banner_path)

        title_rect = QRectF(banner_rect.left() + 16, banner_rect.top() + 10, banner_rect.width() - 32, 24)
        sub_rect = QRectF(banner_rect.left() + 16, banner_rect.top() + 38, banner_rect.width() - 32, 26)

        painter.setPen(QColor("#FF8FB1"))
        painter.setFont(QFont("Microsoft YaHei UI", 11, QFont.Weight.Bold))
        painter.drawText(
            title_rect,
            Qt.AlignmentFlag.AlignCenter,
            "框选 Galgame 对话框区域（按住鼠标左键拖动，松手保存）",
        )

        painter.setPen(QColor("#E2E8F0"))
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        painter.drawText(
            sub_rect,
            Qt.AlignmentFlag.AlignCenter,
            "小技巧：把【角色名 + 台词正文】框进去即可，尽量避开大幅晃动的立绘背景 · 右键或 ESC 取消",
        )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.position().toPoint()
            self._current = self._origin
            self.update()
        elif event.button() == Qt.MouseButton.RightButton:
            self.cancelled.emit()
            self.close()

    def mouseMoveEvent(self, event) -> None:
        if self._origin is not None:
            self._current = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._origin is not None:
            self._current = event.position().toPoint()
            rect = self._selection_rect()
            self.close()
            if rect.width() >= 20 and rect.height() >= 20:
                top_left = self.mapToGlobal(rect.topLeft())
                self.region_selected.emit(top_left.x(), top_left.y(), rect.width(), rect.height())
            else:
                self.cancelled.emit()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            self.close()
