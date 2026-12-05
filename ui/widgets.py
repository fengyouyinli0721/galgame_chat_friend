"""平滑动画与实时运作状态组件：呼吸点、流光进度条、淡入消息卡片、打字中气泡、启动过渡窗。"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
)
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)


class PulseDot(QWidget):
    """呼吸脉冲状态指示点：让用户一眼看出程序是空闲、监听中还是思考中。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(14, 14)
        self._color = QColor("#FF8FB1")
        self._pulsing = False
        self._phase = 0.0

        self._timer = QTimer(self)
        self._timer.setInterval(35)
        self._timer.timeout.connect(self._tick)

    def set_state(self, color_hex: str, pulsing: bool) -> None:
        self._color = QColor(color_hex)
        self._pulsing = pulsing
        if pulsing:
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self._phase = 0.0
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.14) % (math.pi * 2)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0

        if self._pulsing:
            wave = (math.sin(self._phase) + 1.0) / 2.0  # 0..1
            halo = QColor(self._color)
            halo.setAlpha(int(40 + 100 * (1.0 - wave)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            r = 3.5 + 3.2 * wave
            p.drawEllipse(QRectF(cx - r, cy - r, r * 2, r * 2))

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        p.drawEllipse(QRectF(cx - 3.3, cy - 3.3, 6.6, 6.6))


class ShimmerBar(QWidget):
    """3px 细长流光运作条：有后台任务（OCR 初始化 / LLM 请求）时平滑流动。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(3)
        self._active = False
        self._pos = -0.35
        self._accent = QColor("#FF8FB1")

        self._timer = QTimer(self)
        self._timer.setInterval(20)
        self._timer.timeout.connect(self._tick)

    def set_active(self, active: bool, accent_hex: str = "#FF8FB1") -> None:
        self._active = active
        self._accent = QColor(accent_hex)
        if active:
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def _tick(self) -> None:
        self._pos += 0.028
        if self._pos > 1.35:
            self._pos = -0.35
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0, 0, self.width(), self.height())

        if not self._active:
            p.fillRect(rect, QColor(255, 255, 255, 16))
            return

        p.fillRect(rect, QColor(255, 255, 255, 24))
        w = max(1.0, float(self.width()))
        center_x = self._pos * w
        span = w * 0.34

        grad = QLinearGradient(center_x - span, 0, center_x + span, 0)
        c0 = QColor(self._accent)
        c0.setAlpha(0)
        c1 = QColor(self._accent)
        c1.setAlpha(235)
        grad.setColorAt(0.0, c0)
        grad.setColorAt(0.5, c1)
        grad.setColorAt(1.0, c0)
        p.fillRect(rect, grad)


class MessageCard(QFrame):
    """单条留言气泡卡片，出场自带平滑淡入过渡动画。"""

    def __init__(
        self,
        kind: str,
        title: str,
        body: str,
        accent_color: str = "#FF8FB1",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("msgCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(3)

        if kind == "system":
            self.setStyleSheet(
                """
                QFrame#msgCard {
                    background: rgba(148, 163, 184, 0.12);
                    border: 1px solid rgba(148, 163, 184, 0.16);
                    border-radius: 8px;
                }
                """
            )
            lbl = QLabel(body)
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lbl.setStyleSheet("color: rgba(203, 213, 225, 0.90); font-size: 11px;")
            layout.addWidget(lbl)
        elif kind == "user":
            self.setStyleSheet(
                """
                QFrame#msgCard {
                    background: rgba(59, 130, 246, 0.18);
                    border: 1px solid rgba(147, 197, 253, 0.28);
                    border-radius: 10px;
                }
                """
            )
            hdr = QLabel(title)
            hdr.setStyleSheet("color: #93C5FD; font-size: 11px; font-weight: 600;")
            txt = QLabel(body)
            txt.setWordWrap(True)
            txt.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            txt.setStyleSheet("color: #F8FAFC; font-size: 13px;")
            layout.addWidget(hdr)
            layout.addWidget(txt)
        else:
            # AI 搭子留言卡片
            self.setStyleSheet(
                f"""
                QFrame#msgCard {{
                    background: rgba(255, 255, 255, 0.08);
                    border: 1px solid rgba(255, 255, 255, 0.14);
                    border-left: 3px solid {accent_color};
                    border-radius: 10px;
                }}
                """
            )
            hdr = QLabel(title)
            hdr.setStyleSheet(f"color: {accent_color}; font-size: 12px; font-weight: 700;")
            txt = QLabel(body)
            txt.setWordWrap(True)
            txt.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            txt.setStyleSheet("color: #F8FAFC; font-size: 13px;")
            layout.addWidget(hdr)
            layout.addWidget(txt)

        # 平滑淡入动画
        self._opacity_effect = QGraphicsOpacityEffect(self)
        self._opacity_effect.setOpacity(0.0)
        self.setGraphicsEffect(self._opacity_effect)

        self._fade_anim = QPropertyAnimation(self._opacity_effect, b"opacity", self)
        self._fade_anim.setDuration(240)
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim.start()


class TypingIndicatorCard(QFrame):
    """AI 正在思考/输入时的动态气泡（带三点波浪跳动 + 实时秒数计时）。"""

    def __init__(self, who: str, accent_color: str = "#FF8FB1", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("typingCard")
        self._who = who
        self._started_at = time.monotonic()
        self._step = 0

        self.setStyleSheet(
            f"""
            QFrame#typingCard {{
                background: rgba(255, 255, 255, 0.06);
                border: 1px dashed rgba(255, 255, 255, 0.22);
                border-left: 3px solid {accent_color};
                border-radius: 10px;
            }}
            """
        )

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 7, 10, 7)
        row.setSpacing(6)

        self.dot = PulseDot(self)
        self.dot.set_state(accent_color, pulsing=True)
        self.label = QLabel(f"{who} 正在组织语言…")
        self.label.setStyleSheet(f"color: {accent_color}; font-size: 12px; font-weight: 600;")

        row.addWidget(self.dot)
        row.addWidget(self.label, 1)

        self._timer = QTimer(self)
        self._timer.setInterval(260)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._fade = QPropertyAnimation(self._effect, b"opacity", self)
        self._fade.setDuration(180)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.start()

    def _tick(self) -> None:
        self._step = (self._step + 1) % 4
        dots = "·" * (self._step + 1)
        elapsed = time.monotonic() - self._started_at
        self.label.setText(f"{self._who} 正在组织语言 {dots}  ({elapsed:.1f}s)")


class SplashOverlay(QWidget):
    """双击启动瞬间立即显示的轻量半透明过渡窗，彻底消除“点击后以为没启动”的焦虑。"""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(320, 126)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)

        top = QHBoxLayout()
        self.dot = PulseDot(self)
        self.dot.set_state("#FF8FB1", pulsing=True)
        self.lbl_title = QLabel("Galgame 陪玩搭子")
        self.lbl_title.setStyleSheet("color: #F8FAFC; font-size: 15px; font-weight: 700;")
        top.addWidget(self.dot)
        top.addWidget(self.lbl_title, 1)
        layout.addLayout(top)

        self.lbl_status = QLabel("正在唤醒悬浮留言窗…")
        self.lbl_status.setStyleSheet("color: rgba(226, 232, 240, 0.85); font-size: 12px;")
        layout.addWidget(self.lbl_status)

        self.bar = ShimmerBar(self)
        self.bar.set_active(True, "#FF8FB1")
        layout.addWidget(self.bar)

        self.setWindowOpacity(0.0)
        self._fade_in = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_in.setDuration(220)
        self._fade_in.setStartValue(0.0)
        self._fade_in.setEndValue(0.96)
        self._fade_in.setEasingCurve(QEasingCurve.Type.OutCubic)

    def show_centered(self) -> None:
        screen = self.screen().availableGeometry()
        x = screen.center().x() - self.width() // 2
        y = screen.center().y() - self.height() // 2
        self.move(x, y)
        self.show()
        self._fade_in.start()

    def set_status(self, text: str) -> None:
        self.lbl_status.setText(text)

    def fade_out_and_close(self) -> None:
        self._fade_out = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_out.setDuration(220)
        self._fade_out.setStartValue(self.windowOpacity())
        self._fade_out.setEndValue(0.0)
        self._fade_out.setEasingCurve(QEasingCurve.Type.InCubic)
        self._fade_out.finished.connect(self.close)
        self._fade_out.start()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(1, 1, self.width() - 2, self.height() - 2), 14, 14)
        p.fillPath(path, QColor(15, 18, 28, 228))
        p.setPen(QColor(255, 255, 255, 42))
        p.drawPath(path)
