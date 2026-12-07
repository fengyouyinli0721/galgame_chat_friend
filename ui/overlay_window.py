"""可拖动、可缩放、可调透明度、带平滑过渡动画与实时运作反馈的透明 AI 陪玩留言窗。"""
from __future__ import annotations

import ctypes
from pathlib import Path
import sys
import threading
import time

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSlider,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from core.capture import (
    ScreenOcrCaptureWorker,
    detect_dialogue_region,
    is_ctrl_key_down,
)
from core.config import ConfigManager, PROJECT_ROOT
from core.director import ChatDirector, ChatReply
from core.dsh_memory import DshMemoryBridge
from core.game_memory import GameMemoryStore
from core.personas import PersonaStore
from ui.dialogs import GameMemoryDialog, PersonaEditorDialog, SettingsDialog
from ui.region_picker import RegionPickerOverlay
from ui.widgets import MessageCard, PulseDot, ShimmerBar, TypingIndicatorCard


def _make_tray_icon() -> QIcon:
    png_path = PROJECT_ROOT / "assets" / "app_icon.png"
    ico_path = PROJECT_ROOT / "assets" / "app_icon.ico"
    for p in (png_path, ico_path):
        if p.exists():
            icon = QIcon(str(p))
            if not icon.isNull():
                return icon
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#FF8FB1"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(2, 2, 28, 28, 8, 8)
    p.setPen(QColor("#1A1B26"))
    p.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "G")
    p.end()
    return QIcon(pix)


class CompanionOverlayWindow(QWidget):
    """主悬浮留言窗：自由拖动、透明背景、平滑动画、实时运作状态反馈、鼠标穿透切换、底部双向对话。"""

    # 跨线程安全信号
    sig_append_reply = Signal(object)  # ChatReply
    sig_system_notice = Signal(str)
    sig_game_line_captured = Signal(str)
    sig_busy_changed = Signal(bool, str, str)  # (is_busy, status_text, accent_color)
    sig_typing_start = Signal(str, str)        # (who, accent_color)
    sig_typing_stop = Signal()
    sig_skip_changed = Signal(bool)            # True = 正在快进静默
    sig_llm_switch = Signal(str, str)          # (切到的渠道名, 之前失败原因)

    def __init__(
        self,
        config: ConfigManager,
        persona_store: PersonaStore,
        memory_bridge: DshMemoryBridge,
        game_memory: GameMemoryStore,
        director: ChatDirector,
    ) -> None:
        super().__init__()
        self.config = config
        self.persona_store = persona_store
        self.memory_bridge = memory_bridge
        self.game_memory = game_memory
        self.director = director

        self._drag_offset: QPoint | None = None
        self._click_through = False
        self._bg_alpha = int(max(0.15, min(1.0, float(config.get("window", "opacity", default=0.88)))) * 210)
        self._region_picker: RegionPickerOverlay | None = None
        self._clipboard_watching = False
        self._last_clipboard_text = ""
        self._typing_card: TypingIndicatorCard | None = None
        self._scroll_anim: QPropertyAnimation | None = None
        self._win_anim: QPropertyAnimation | None = None
        self._active_requests = 0
        self._busy_started_at = 0.0
        self._busy_base_text = ""

        # OCR 捕获器：优先载入当前游戏专属划区，没有则回退到全局划区
        cur_profile = self.game_memory.ensure_game(self.director.current_game_id)
        saved_region = cur_profile.capture_region or config.get("capture", "region", default=None)
        region_tuple = tuple(saved_region) if isinstance(saved_region, list) and len(saved_region) == 4 else None
        self.ocr_worker = ScreenOcrCaptureWorker(
            on_text=lambda txt: self.sig_game_line_captured.emit(txt),
            on_status=lambda msg: self.sig_system_notice.emit(msg),
            on_skip_changed=lambda skipping: self.sig_skip_changed.emit(skipping),
            region=region_tuple,
            poll_interval_ms=int(config.get("capture", "poll_interval_ms", default=300)),
            stable_ms=int(config.get("capture", "stable_ms", default=500)),
            ignore_skip=bool(config.get("capture", "ignore_skip", default=True)),
            sensitivity=float(config.get("capture", "sensitivity", default=1.0)),
            debug=bool(config.get("capture", "debug", default=False)),
        )

        # 剪贴板轮询定时器
        self._clipboard_timer = QTimer(self)
        self._clipboard_timer.setInterval(450)
        self._clipboard_timer.timeout.connect(self._poll_clipboard)

        # 耗时状态计时刷新器（每秒跳动，让用户直观知道程序仍在响应）
        self._busy_timer = QTimer(self)
        self._busy_timer.setInterval(250)
        self._busy_timer.timeout.connect(self._refresh_busy_elapsed)

        # 穿透模式下监听 Windows 键（左/右 Win 键），按下即自动解除穿透
        self._win_key_was_down = False
        self._win_key_timer = QTimer(self)
        self._win_key_timer.setInterval(50)
        self._win_key_timer.timeout.connect(self._poll_windows_key)

        # 全屏/无边框游戏置顶守护：定期无抢焦重新把悬浮窗推到 HWND_TOPMOST 顶部
        self._topmost_timer = QTimer(self)
        self._topmost_timer.setInterval(800)
        self._topmost_timer.timeout.connect(self._ensure_win32_topmost)

        self._auto_start_after_pick = False

        # 捕获迷你模式：开始捕获后收起成一条透明小窗，按 Windows 键或双击展开
        self._compact = False
        self._compact_saved_geometry = None
        self._compact_hidden: list[QWidget] = []
        self._compact_auto_hidden = True

        # 渠道自动切换时给出可见提示（从工作线程出发，用信号回主线程）
        try:
            self.director.llm.on_switch = lambda name, reason: self.sig_llm_switch.emit(name, reason)
        except Exception:
            pass

        self._setup_window()
        self._build_ui()
        self._setup_tray()
        self._connect_signals()
        self._refresh_persona_ui()
        self._refresh_game_selector()
        self._set_idle_status()
        if self.config.get("window", "always_on_top", default=True):
            self._topmost_timer.start()

        self.append_system_message(
            "【3步快速上手】\n"
            "① 选游戏 & 划区：先在上方选好当前游戏记忆区 → 点「划区」，按住左键框住对话框松手。\n"
            "② 开始捕获：点「开始捕获」，程序自动识别新台词并按游戏隔离记忆（绝不串戏）。\n"
            "③ 全屏提示：已开启强力置顶守护（兼容无边框全屏）；若某些老 Galgame 是“独占全屏”把悬浮窗盖住了，在游戏设置里改成「窗口化 / 无边框全屏」即可正常悬浮！"
        )

    def _setup_window(self) -> None:
        self.setWindowTitle("Galgame AI 陪玩留言窗")
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if self.config.get("window", "always_on_top", default=True):
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        x = int(self.config.get("window", "x", default=1120))
        y = int(self.config.get("window", "y", default=120))
        w = int(self.config.get("window", "width", default=390))
        h = int(self.config.get("window", "height", default=540))
        self.setGeometry(x, y, max(320, w), max(280, h))

    def show_animated(self) -> None:
        """平滑淡入主悬浮窗。"""
        self.setWindowOpacity(0.0)
        self.show()
        self._ensure_win32_topmost()
        self._win_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._win_anim.setDuration(260)
        self._win_anim.setStartValue(0.0)
        self._win_anim.setEndValue(1.0)
        self._win_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._win_anim.start()

    def hide_animated(self) -> None:
        """平滑淡出到系统托盘。"""
        self._win_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._win_anim.setDuration(180)
        self._win_anim.setStartValue(self.windowOpacity())
        self._win_anim.setEndValue(0.0)
        self._win_anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._win_anim.finished.connect(self.hide)
        self._win_anim.start()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.container = QWidget(self)
        self.container.setObjectName("container")
        outer.addWidget(self.container)

        layout = QVBoxLayout(self.container)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        # 1) 顶部拖动与快捷操作栏
        top_bar = QHBoxLayout()
        top_bar.setSpacing(4)

        self.lbl_title = QLabel("阿甜")
        self.lbl_title.setStyleSheet("color: #F8FAFC; font-weight: 700; font-size: 12px;")
        top_bar.addWidget(self.lbl_title)
        top_bar.addStretch(1)

        self.btn_region = self._make_small_btn(
            "划区",
            "【第1步】先打开 Galgame 露出对话框，点击后按住鼠标左键框选【角色名+台词】区域，松手即保存（右键/ESC取消）",
        )
        self.btn_auto_region = self._make_small_btn(
            "自动",
            "自动识别屏幕底部的对话框并直接开跑（游戏窗口移动过、换了分辨率、或不想手动拉框时用这个）",
        )
        self.btn_capture = self._make_small_btn(
            "开始捕获",
            "【第2步】开启/暂停自动读取游戏台词（OCR模式会自动识别框选区新台词；也可在「设置」切剪贴板模式）",
        )
        self.btn_persona = self._make_small_btn("搭子/记忆", "选择人数、修改人设、导入 DSH 记忆")
        self.btn_lock = self._make_small_btn("穿透", "开启鼠标穿透防误触（按 Windows 键立即解除）")
        self.btn_settings = self._make_small_btn("设置", "配置 LLM API 与捕获参数")
        self.btn_help = self._make_small_btn("?", "查看划区、开始捕获与快捷操作说明")
        self.btn_hide = self._make_small_btn("—", "隐藏到系统托盘")

        for btn in (
            self.btn_region,
            self.btn_auto_region,
            self.btn_capture,
            self.btn_persona,
            self.btn_lock,
            self.btn_settings,
            self.btn_help,
            self.btn_hide,
        ):
            top_bar.addWidget(btn)
        layout.addLayout(top_bar)

        # 1.5) 不同游戏独立记忆区快捷切换栏
        game_row = QHBoxLayout()
        game_row.setSpacing(5)
        self.lbl_game = QLabel("记忆区")
        self.lbl_game.setStyleSheet("color: rgba(255, 168, 198, 0.92); font-size: 11px; font-weight: 600;")
        self.cmb_game = QComboBox()
        self.cmb_game.setToolTip("切换不同 Galgame 的独立记忆区，剧情上下文与划区互不串戏")
        self.cmb_game.setStyleSheet(
            """
            QComboBox {
                background: rgba(15, 23, 42, 0.62);
                color: #F8FAFC;
                border: 1px solid rgba(255, 168, 198, 0.28);
                border-radius: 6px;
                padding: 2px 7px;
                font-size: 11px;
            }
            """
        )
        self.btn_game_mem = self._make_small_btn("游戏记忆", "新建/管理不同游戏的独立记忆区、编辑备注与 AI 提炼剧情")
        game_row.addWidget(self.lbl_game)
        game_row.addWidget(self.cmb_game, 1)
        game_row.addWidget(self.btn_game_mem)
        layout.addLayout(game_row)

        # 2) 实时运作状态条 + 流光条（彻底消除“不知道是不是卡了”的感觉）
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        self.pulse_dot = PulseDot(self)
        self.lbl_status = QLabel("就绪 · 可直接对话")
        self.lbl_status.setStyleSheet("color: rgba(226, 232, 240, 0.85); font-size: 11px;")

        self.lbl_op = QLabel("透明")
        self.lbl_op.setStyleSheet("color: rgba(148, 163, 184, 0.8); font-size: 11px;")
        self.slider_opacity = QSlider(Qt.Orientation.Horizontal)
        self.slider_opacity.setRange(25, 230)
        self.slider_opacity.setValue(self._bg_alpha)
        self.slider_opacity.setFixedWidth(72)
        self.slider_opacity.setFixedHeight(14)
        self.slider_opacity.valueChanged.connect(self._on_opacity_changed)

        status_row.addWidget(self.pulse_dot)
        status_row.addWidget(self.lbl_status, 1)
        status_row.addWidget(self.lbl_op)
        status_row.addWidget(self.slider_opacity)
        layout.addLayout(status_row)

        self.shimmer_bar = ShimmerBar(self)
        layout.addWidget(self.shimmer_bar)

        # 3) 卡片式留言滚动区（带淡入和平滑滚底）
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setStyleSheet(
            """
            QScrollArea { background: transparent; border: none; }
            QScrollArea > QWidget > QWidget { background: transparent; }
            QScrollBar:vertical {
                background: transparent;
                width: 6px;
                margin: 2px 0;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 0.22);
                border-radius: 3px;
                min-height: 24px;
            }
            QScrollBar::handle:vertical:hover {
                background: rgba(255, 143, 177, 0.55);
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
            """
        )

        self.messages_host = QWidget()
        self.messages_layout = QVBoxLayout(self.messages_host)
        self.messages_layout.setContentsMargins(0, 4, 4, 4)
        self.messages_layout.setSpacing(7)
        self.messages_layout.addStretch(1)
        self.scroll_area.setWidget(self.messages_host)
        layout.addWidget(self.scroll_area, 1)

        # 4) 底部双向对话栏
        input_row = QHBoxLayout()
        input_row.setSpacing(5)

        self.cmb_target = QComboBox()
        self.cmb_target.setFixedWidth(88)
        self.cmb_target.setStyleSheet(
            """
            QComboBox {
                background: rgba(15, 23, 42, 0.68);
                color: #F8FAFC;
                border: 1px solid rgba(255,255,255,0.16);
                border-radius: 6px;
                padding: 4px 6px;
                font-size: 12px;
            }
            """
        )
        input_row.addWidget(self.cmb_target)

        self.ed_input = QLineEdit()
        self.ed_input.setPlaceholderText("跟搭子聊两句…（回车发送）")
        self.ed_input.setStyleSheet(
            """
            QLineEdit {
                background: rgba(15, 23, 42, 0.68);
                color: #F8FAFC;
                border: 1px solid rgba(255,255,255,0.16);
                border-radius: 7px;
                padding: 6px 9px;
                font-size: 12px;
            }
            QLineEdit:focus {
                border-color: rgba(255, 143, 177, 0.85);
            }
            """
        )
        input_row.addWidget(self.ed_input, 1)

        self.btn_send = self._make_small_btn("发送", "立即发送给对应 AI")
        self.btn_send.setFixedHeight(28)
        input_row.addWidget(self.btn_send)

        grip = QSizeGrip(self)
        grip.setFixedSize(12, 12)
        input_row.addWidget(grip, 0, Qt.AlignmentFlag.AlignBottom)

        layout.addLayout(input_row)
        self._apply_container_style()

        # 迷你模式下要收起来的控件（只留状态条 + 留言 + 输入框）
        self._compact_hidden = [
            self.btn_region,
            self.btn_auto_region,
            self.btn_capture,
            self.btn_persona,
            self.btn_lock,
            self.btn_settings,
            self.btn_help,
            self.btn_hide,
            self.lbl_title,
            self.lbl_game,
            self.cmb_game,
            self.btn_game_mem,
            self.lbl_op,
            self.slider_opacity,
            self.shimmer_bar,
        ]

    def _make_small_btn(self, text: str, tooltip: str) -> QPushButton:
        btn = QPushButton(text)
        btn.setToolTip(tooltip)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(
            """
            QPushButton {
                background: rgba(255, 255, 255, 0.10);
                color: #F1F5F9;
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 6px;
                padding: 3px 8px;
                font-size: 11px;
            }
            QPushButton:hover {
                background: rgba(255, 143, 177, 0.30);
                border-color: rgba(255, 143, 177, 0.68);
            }
            QPushButton:pressed {
                background: rgba(255, 143, 177, 0.48);
            }
            QPushButton:disabled {
                color: rgba(148, 163, 184, 0.6);
                background: rgba(255, 255, 255, 0.05);
            }
            """
        )
        return btn

    def _apply_container_style(self) -> None:
        self.container.setStyleSheet(
            f"""
            QWidget#container {{
                background-color: rgba(15, 18, 28, {self._bg_alpha});
                border: 1px solid rgba(255, 255, 255, 0.18);
                border-radius: 13px;
            }}
            """
        )

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(_make_tray_icon(), self)
        menu = QMenu()

        act_show = QAction("显示/置顶留言窗", self)
        act_show.triggered.connect(self._restore_window)
        menu.addAction(act_show)

        self.act_compact = QAction("收起/展开迷你模式", self)
        self.act_compact.triggered.connect(self.toggle_compact)
        menu.addAction(self.act_compact)

        act_capture = QAction("开始/停止捕获", self)
        act_capture.triggered.connect(self._toggle_capture)
        menu.addAction(act_capture)

        self.act_unlock = QAction("解除鼠标穿透", self)
        self.act_unlock.triggered.connect(lambda: self.set_click_through(False))
        menu.addAction(self.act_unlock)

        act_persona = QAction("搭子人设 & DSH 记忆", self)
        act_persona.triggered.connect(self._open_persona_dialog)
        menu.addAction(act_persona)

        menu.addSeparator()
        act_quit = QAction("退出", self)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        self.tray.setToolTip("Galgame AI 陪玩留言窗")
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _connect_signals(self) -> None:
        self.btn_region.clicked.connect(lambda: self._start_region_picker(auto_start=False))
        self.btn_auto_region.clicked.connect(self._auto_detect_region)
        self.btn_capture.clicked.connect(self._toggle_capture)
        self.btn_persona.clicked.connect(self._open_persona_dialog)
        self.btn_game_mem.clicked.connect(self._open_game_memory_dialog)
        self.cmb_game.currentIndexChanged.connect(self._on_game_combo_changed)
        self.btn_lock.clicked.connect(lambda: self.set_click_through(not self._click_through))
        self.btn_settings.clicked.connect(self._open_settings_dialog)
        self.btn_help.clicked.connect(self._show_usage_guide)
        self.btn_hide.clicked.connect(self.hide_animated)
        self.btn_send.clicked.connect(self._on_user_send)
        self.ed_input.returnPressed.connect(self._on_user_send)

        self.sig_append_reply.connect(self._schedule_reply_display)
        self.sig_system_notice.connect(self.append_system_message)
        self.sig_game_line_captured.connect(self._on_game_line_captured)
        self.sig_busy_changed.connect(self._on_busy_changed)
        self.sig_typing_start.connect(self._show_typing_card)
        self.sig_typing_stop.connect(self._hide_typing_card)
        self.sig_skip_changed.connect(self._on_skip_state_changed)
        self.sig_llm_switch.connect(self._on_llm_switch)

    # ---------- 运作状态反馈 ----------
    def _set_idle_status(self) -> None:
        if self.ocr_worker.is_running() or self._clipboard_watching:
            mode_txt = "剪贴板监听中" if self._clipboard_watching else "OCR 监听中"
            self.pulse_dot.set_state("#34D399", pulsing=True)
            self.lbl_status.setText(f"{mode_txt} · 等待游戏新台词")
            self.shimmer_bar.set_active(False)
        else:
            self.pulse_dot.set_state("#94A3B8", pulsing=False)
            self.lbl_status.setText("就绪 · 可直接对话或点“开始捕获”")
            self.shimmer_bar.set_active(False)

    def _on_busy_changed(self, is_busy: bool, text: str, accent: str) -> None:
        if is_busy:
            self._active_requests += 1
            self._busy_started_at = time.monotonic()
            self._busy_base_text = text
            self.pulse_dot.set_state(accent, pulsing=True)
            self.shimmer_bar.set_active(True, accent)
            self.lbl_status.setText(f"{text} (0.0s)")
            self._busy_timer.start()
        else:
            self._active_requests = max(0, self._active_requests - 1)
            if self._active_requests == 0:
                self._busy_timer.stop()
                self._set_idle_status()

    def _refresh_busy_elapsed(self) -> None:
        if self._active_requests <= 0:
            self._busy_timer.stop()
            return
        elapsed = time.monotonic() - self._busy_started_at
        self.lbl_status.setText(f"{self._busy_base_text} ({elapsed:.1f}s)")

    # ---------- 鼠标拖动 ----------
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._click_through:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, _event) -> None:
        if self._drag_offset is not None:
            self._drag_offset = None
            self._save_window_geometry()

    def mouseDoubleClickEvent(self, event) -> None:
        if self._compact and event.button() == Qt.MouseButton.LeftButton:
            self.exit_compact_mode(reason="double_click")
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._save_window_geometry()

    def _save_window_geometry(self) -> None:
        if self._compact:
            return  # 迷你模式下不覆盖用户原来的完整窗尺寸
        geo = self.geometry()
        self.config.set("window", "x", value=geo.x())
        self.config.set("window", "y", value=geo.y())
        self.config.set("window", "width", value=geo.width())
        self.config.set("window", "height", value=geo.height())
        self.config.set("window", "opacity", value=round(self._bg_alpha / 210.0, 2))

    # ---------- 透明度与鼠标穿透 ----------
    def _on_opacity_changed(self, value: int) -> None:
        self._bg_alpha = value
        self._apply_container_style()
        self._save_window_geometry()

    def _ensure_win32_topmost(self) -> None:
        """无抢焦强制保持在全屏/无边框游戏窗口之上（HWND_TOPMOST + SWP_NOACTIVATE）。"""
        if sys.platform != "win32" or not self.isVisible():
            return
        if not self.config.get("window", "always_on_top", default=True):
            return
        # 若正在框选区域，不要压住全屏选区遮罩
        if self._region_picker is not None and self._region_picker.isVisible():
            return
        hwnd = int(self.winId())
        if not hwnd:
            return
        HWND_TOPMOST = -1
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040
        try:
            ctypes.windll.user32.SetWindowPos(
                hwnd,
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
        except Exception:
            pass

    def _apply_win32_click_through(self, enabled: bool) -> None:
        """通过 Win32 WS_EX_TRANSPARENT 直接切换鼠标穿透，避免 Qt setWindowFlags 重建窗口导致异常。"""
        if sys.platform != "win32":
            return
        hwnd = int(self.winId())
        if not hwnd:
            return
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        WS_EX_TRANSPARENT = 0x00000020
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOZORDER = 0x0004
        SWP_FRAMECHANGED = 0x0020

        user32 = ctypes.windll.user32
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if enabled:
            new_style = ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT
        else:
            new_style = ex_style & ~WS_EX_TRANSPARENT
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
        HWND_TOPMOST = -1
        SWP_NOACTIVATE = 0x0010
        user32.SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )

    def _is_windows_key_down(self) -> bool:
        if sys.platform != "win32":
            return False
        VK_LWIN = 0x5B
        VK_RWIN = 0x5C
        user32 = ctypes.windll.user32
        return bool(
            (user32.GetAsyncKeyState(VK_LWIN) & 0x8000)
            or (user32.GetAsyncKeyState(VK_RWIN) & 0x8000)
        )

    def _poll_windows_key(self) -> None:
        if not (self._click_through or self._compact):
            self._win_key_timer.stop()
            self._win_key_was_down = False
            return
        is_down = self._is_windows_key_down()
        if is_down and not self._win_key_was_down:
            self._win_key_was_down = True
            # 迷你捕获态：按 Win 直接展开回原桌面上的完整留言窗
            if self._compact:
                self.exit_compact_mode(reason="windows_key")
            if self._click_through:
                self.set_click_through(False)
            self.raise_()
        elif not is_down:
            self._win_key_was_down = False

    def set_click_through(self, enabled: bool) -> None:
        if self._click_through == enabled:
            return
        self._click_through = enabled
        self._drag_offset = None
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, enabled)
        self._apply_win32_click_through(enabled)

        if enabled:
            self.btn_lock.setText("已穿透")
            self._win_key_was_down = self._is_windows_key_down()
            self._win_key_timer.start()
            self.append_system_message("已开启鼠标穿透（按一下键盘 Windows 键即可立即解除穿透）。")
            self.pulse_dot.set_state("#FBBF24", pulsing=True)
            self.lbl_status.setText("鼠标穿透中 · 按 Windows 键解除")
        else:
            self._win_key_timer.stop()
            self._win_key_was_down = False
            self.btn_lock.setText("穿透")
            self.append_system_message("已解除鼠标穿透，可正常拖动、滚动与对话。")
            self._set_idle_status()

    # ---------- 捕获迷你模式（收起成一条透明小窗，Win 键展开） ----------
    def toggle_compact(self) -> None:
        if self._compact:
            self.exit_compact_mode(reason="manual")
        else:
            self.enter_compact_mode()

    def _maybe_auto_compact(self) -> None:
        """按设置决定是否在开始捕获时自动收起。"""
        if bool(self.config.get("window", "auto_compact", default=True)):
            self.enter_compact_mode()

    def enter_compact_mode(self, silent: bool = False) -> None:
        """开始捕获后收起：只留状态条 + 搭子留言 + 输入框，不挡游戏画面。"""
        if self._compact:
            return
        self._compact = True
        self._compact_saved_geometry = self.geometry()
        for widget in self._compact_hidden:
            widget.setVisible(False)

        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else self.geometry()
        width = min(420, max(320, self.width()))
        height = 196
        self.setGeometry(
            avail.x() + avail.width() - width - 24,
            avail.y() + avail.height() - height - 24,
            width,
            height,
        )
        self._avoid_capture_region()
        self.lbl_status.setText("捕获中 · 迷你模式（按 Win 或双击展开）")
        self.pulse_dot.set_state("#34D399", pulsing=True)

        self._win_key_was_down = self._is_windows_key_down()
        self._win_key_timer.start()
        self.raise_()
        if not silent:
            self.append_system_message(
                "已收起到迷你模式：只留这条透明小窗显示搭子的话和输入框，不再挡游戏。\n"
                "按一下键盘 Windows 键（或双击小窗 / 托盘菜单「展开留言窗」）即可恢复完整界面。"
            )

    def exit_compact_mode(self, reason: str = "") -> None:
        if not self._compact:
            return
        self._compact = False
        for widget in self._compact_hidden:
            widget.setVisible(True)
        if self._compact_saved_geometry is not None:
            self.setGeometry(self._compact_saved_geometry)
            self._compact_saved_geometry = None
        self._set_idle_status()
        if not self._click_through:
            self._win_key_timer.stop()
            self._win_key_was_down = False
        if reason == "windows_key":
            self.append_system_message("已按 Windows 键展开完整留言窗。")
        self.raise_()

    def _avoid_capture_region(self) -> None:
        """别让留言窗自己压住被识别的对话框，否则 OCR 会把窗里的字也读进去。"""
        region = getattr(self.ocr_worker, "region", None)
        if not region or len(region) != 4:
            return
        rx, ry, rw, rh = (int(v) for v in region)
        area = QRect(rx, ry, rw, rh)
        geo = self.frameGeometry()
        if not geo.intersects(area):
            return

        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else area
        gap = 12
        candidates = [
            (geo.x(), ry - geo.height() - gap),   # 选区上方
            (rx - geo.width() - gap, geo.y()),    # 选区左侧
            (rx + rw + gap, geo.y()),             # 选区右侧
            (geo.x(), ry + rh + gap),             # 选区下方
            (avail.x() + avail.width() - geo.width() - 24, avail.y() + 24),
        ]
        for x, y in candidates:
            if x < avail.x() - 4 or y < avail.y() - 4:
                continue
            if x + geo.width() > avail.x() + avail.width() + 4:
                continue
            if y + geo.height() > avail.y() + avail.height() + 4:
                continue
            if not QRect(x, y, geo.width(), geo.height()).intersects(area):
                self.move(x, y)
                return

    def _on_llm_switch(self, name: str, reason: str) -> None:
        """某条渠道超时/失败后自动切到下一条时的可见提示。"""
        hint = f"（原因：{reason.split(' | ')[0][:60]}）" if reason else ""
        self.append_system_message(f"LLM 渠道已自动切换到「{name}」{hint}")

    # ---------- 角色人数 & 目标切换 ----------
    def _refresh_persona_ui(self) -> None:
        active = self.director.get_active_personas()
        names = " · ".join(p.name for p in active)
        self.lbl_title.setText(f"{names} ({len(active)}人)")

        self.cmb_target.clear()
        if len(active) <= 1:
            self.cmb_target.setVisible(False)
            p = active[0]
            self.ed_input.setPlaceholderText(f"直接和 {p.name} 聊两句…（回车发送）")
        else:
            self.cmb_target.setVisible(True)
            self.cmb_target.addItem("对全员", "__all__")
            for p in active:
                self.cmb_target.addItem(f"对 {p.name}", p.id)
            self.ed_input.setPlaceholderText("发消息（也可输入 @角色名 指定单聊）…")

    # ---------- 卡片消息渲染 + 平滑滚动 ----------
    def _insert_card(self, widget: QWidget) -> None:
        # 始终插在底部 stretch 之前，最多保留 80 条防内存增长
        insert_idx = max(0, self.messages_layout.count() - 1)
        if self._typing_card is not None and widget is not self._typing_card:
            typing_idx = self.messages_layout.indexOf(self._typing_card)
            if typing_idx >= 0:
                insert_idx = typing_idx
        self.messages_layout.insertWidget(insert_idx, widget)

        while self.messages_layout.count() > 82:
            item = self.messages_layout.takeAt(0)
            if item and item.widget() is not None and item.widget() is not self._typing_card:
                item.widget().deleteLater()

        QTimer.singleShot(25, self._smooth_scroll_to_bottom)

    def _smooth_scroll_to_bottom(self) -> None:
        bar = self.scroll_area.verticalScrollBar()
        target = bar.maximum()
        if target <= bar.value():
            bar.setValue(target)
            return
        if self._scroll_anim is not None:
            self._scroll_anim.stop()
        self._scroll_anim = QPropertyAnimation(bar, b"value", self)
        self._scroll_anim.setDuration(220)
        self._scroll_anim.setStartValue(bar.value())
        self._scroll_anim.setEndValue(target)
        self._scroll_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._scroll_anim.start()

    def append_system_message(self, text: str) -> None:
        card = MessageCard("system", "", text, parent=self.messages_host)
        self._insert_card(card)

    def append_user_message(self, text: str, target_label: str = "") -> None:
        title = f"你 → {target_label}" if target_label else "你"
        card = MessageCard("user", title, text, parent=self.messages_host)
        self._insert_card(card)

    def _show_typing_card(self, who: str, accent: str) -> None:
        self._hide_typing_card()
        self._typing_card = TypingIndicatorCard(who, accent, parent=self.messages_host)
        self._insert_card(self._typing_card)

    def _hide_typing_card(self) -> None:
        if self._typing_card is not None:
            self.messages_layout.removeWidget(self._typing_card)
            self._typing_card.deleteLater()
            self._typing_card = None

    def _schedule_reply_display(self, reply: ChatReply) -> None:
        if reply.delay_ms > 0:
            QTimer.singleShot(reply.delay_ms, lambda r=reply: self._render_ai_reply(r))
        else:
            self._render_ai_reply(reply)

    def _render_ai_reply(self, reply: ChatReply) -> None:
        title = f"[{reply.tag}] {reply.persona_name}"
        card = MessageCard("ai", title, reply.text, accent_color=reply.color or "#FF8FB1", parent=self.messages_host)
        self._insert_card(card)

    # ---------- 玩家双向对话 ----------
    def _on_user_send(self) -> None:
        text = self.ed_input.text().strip()
        if not text:
            return
        self.ed_input.clear()

        selected_target = str(self.cmb_target.currentData() or "__all__") if self.cmb_target.isVisible() else None
        targets, clean_body = self.director.resolve_user_target(text, selected_target)
        target_label = targets[0].name if len(targets) == 1 else "全员"
        accent = targets[0].color if targets else "#FF8FB1"

        self.append_user_message(clean_body, target_label=target_label)
        self.sig_busy_changed.emit(True, f"{target_label} 正在思考回复", accent)
        self.sig_typing_start.emit(target_label, accent)

        def _worker() -> None:
            try:
                replies = self.director.handle_user_chat(text, selected_target_id=selected_target)
                self.sig_typing_stop.emit()
                for rep in replies:
                    self.sig_append_reply.emit(rep)
            except Exception as exc:
                self.sig_typing_stop.emit()
                self.sig_system_notice.emit(str(exc))
            finally:
                self.sig_busy_changed.emit(False, "", accent)

        threading.Thread(target=_worker, daemon=True).start()

    # ---------- 游戏台词捕获 ----------
    def _show_usage_guide(self) -> None:
        buf_lines = int(self.config.get("director", "buffer_lines", default=3))
        mode = str(self.config.get("capture", "mode", default="ocr"))
        mode_desc = "屏幕 OCR（适合汉化 Galgame）" if mode == "ocr" else "剪贴板监听（适合 Textractor / Luna）"
        region = self.ocr_worker.region
        region_desc = f"已划区 ({region[0]}, {region[1]}, {region[2]}×{region[3]})" if region else "尚未划区"
        self.append_system_message(
            "【使用指南 · 划区与捕获】\n"
            f"• 当前模式：{mode_desc} ｜ 区域状态：{region_desc}\n"
            "• 怎么「划区」：先把 Galgame 切出来并显示一句台词 → 点「划区」→ 按住左键把【角色名 + 台词正文】框住松手（尽量避开立绘背景；右键/ESC取消）。\n"
            f"• 怎么「开始捕获」：划好区后点「开始捕获」，正常推进游戏即可。程序等每句打字机播完自动识别，日常每攒 {buf_lines} 句或遇到高能台词会自动冒泡（不想刷屏可在「设置」里调句数）。\n"
            "• 怎么「防误触 & 聊剧情」：点「穿透」后鼠标会直接点穿窗口不挡游戏，按一下键盘 Windows 键立刻解除穿透；随时可在底部输入框找搭子聊天。"
        )

    def _start_region_picker(self, auto_start: bool = False) -> None:
        self._auto_start_after_pick = auto_start
        self.lbl_status.setText("正在框选对话框区域…（按住左键拖动，右键/ESC 取消）")
        self._region_picker = RegionPickerOverlay()
        self._region_picker.region_selected.connect(self._on_region_selected)
        self._region_picker.cancelled.connect(self._on_region_cancelled)
        self._region_picker.show()

    def _on_region_cancelled(self) -> None:
        self._auto_start_after_pick = False
        self._set_idle_status()

    def _auto_detect_region(self) -> None:
        """整屏 OCR 一次，自动框出屏幕底部的对话框并直接开始捕获。"""
        try:
            import mss  # type: ignore
            from PIL import Image  # type: ignore
        except Exception as exc:  # noqa: BLE001
            self.append_system_message(f"缺少截屏依赖 mss/Pillow：{exc}")
            return

        self.lbl_status.setText("正在自动识别对话框…（首次加载 OCR 模型要几秒）")
        QApplication.processEvents()
        try:
            with mss.mss() as sct:
                mon = sct.monitors[1]
                shot = sct.grab(mon)
                img = Image.frombytes("RGB", shot.size, shot.rgb)
            boxes = self.ocr_worker._ocr.recognize_boxes(img)
            region = detect_dialogue_region(boxes, img.width, img.height)
        except Exception as exc:  # noqa: BLE001
            self.append_system_message(f"自动识别失败：{exc}")
            self._set_idle_status()
            return

        if not region:
            self.append_system_message(
                "屏幕下半部分没找到成片的文字。确认游戏正显示着台词再点一次「自动」；"
                "还不行就用「划区」手动框住角色名+台词。"
            )
            self._set_idle_status()
            return

        self._auto_start_after_pick = True
        self._on_region_selected(*region, auto=True)
        self._avoid_capture_region()

    def _on_region_selected(self, x: int, y: int, w: int, h: int, auto: bool = False) -> None:
        self.config.set("capture", "region", value=[x, y, w, h])
        self.config.save()
        self.game_memory.update_game(self.director.current_game_id, capture_region=[x, y, w, h])
        self.ocr_worker.set_region((x, y, w, h))
        if self._auto_start_after_pick:
            self._auto_start_after_pick = False
            how = "自动识别到" if auto else "已框选"
            self.append_system_message(
                f"{how}对话框 ({w}×{h})，正在自动开启 OCR 捕获…"
                "你现在正常点游戏推剧情，搭子就会自动看台词陪你吐槽！"
            )
            self.ocr_worker.start()
            self.btn_capture.setText("停止捕获")
            self._maybe_auto_compact()
            self._avoid_capture_region()
        else:
            how = "自动识别并保存" if auto else "已保存"
            self.append_system_message(
                f"{how}对话框区域：({x}, {y}, {w}×{h})。\n"
                "下一步：点击顶栏「开始捕获」，再切回游戏正常推剧情即可（以后换游戏窗口位置再重新划区）。"
            )
        self._set_idle_status()

    def _toggle_capture(self) -> None:
        mode = str(self.config.get("capture", "mode", default="ocr"))
        if mode == "clipboard":
            if self._clipboard_watching:
                self._clipboard_watching = False
                self._clipboard_timer.stop()
                self.btn_capture.setText("开始捕获")
                self.append_system_message("已暂停剪贴板监听。")
                self.exit_compact_mode(reason="capture_stop")
            else:
                self._clipboard_watching = True
                self._last_clipboard_text = QGuiApplication.clipboard().text().strip()
                self._clipboard_timer.start()
                self.btn_capture.setText("停止捕获")
                self.append_system_message(
                    "已开启剪贴板监听：在 Textractor / LunaTranslator 中开启“自动复制到剪贴板”，"
                    "推游戏时搭子就会自动收到新台词。"
                )
                self._maybe_auto_compact()
            self._set_idle_status()
            return

        if self.ocr_worker.is_running():
            self.ocr_worker.stop()
            self.btn_capture.setText("开始捕获")
            self.exit_compact_mode(reason="capture_stop")
            self._set_idle_status()
        else:
            if not self.ocr_worker.region:
                self.append_system_message(
                    "你还没划定 Galgame 对话框区域！正在为你打开划区遮罩："
                    "请按住左键框住游戏底部【角色名+台词】后松手，框完会自动开始捕获。"
                )
                self._start_region_picker(auto_start=True)
                return
            buf_lines = int(self.config.get("director", "buffer_lines", default=3))
            self.append_system_message(
                f"正在开启 OCR 捕获（首次启动加载模型需 2~5 秒，请稍候）…\n"
                f"切回游戏正常推剧情即可，每攒 {buf_lines} 句或遇到高能台词搭子会自动留言。"
            )
            self.ocr_worker.start()
            self.btn_capture.setText("停止捕获")
            self._maybe_auto_compact()
            self._avoid_capture_region()
            self._set_idle_status()

    def _on_skip_state_changed(self, skipping: bool) -> None:
        if skipping:
            self.pulse_dot.set_state("#FBBF24", pulsing=False)
            self.lbl_status.setText("检测到快进 (Skip) · 静默不读")
        else:
            if self._active_requests == 0:
                self._set_idle_status()

    def _poll_clipboard(self) -> None:
        if bool(self.config.get("capture", "ignore_skip", default=True)) and is_ctrl_key_down():
            return
        text = QGuiApplication.clipboard().text().strip()
        if text and text != self._last_clipboard_text and len(text) <= 400:
            self._last_clipboard_text = text
            self.sig_game_line_captured.emit(text)

    def _on_game_line_captured(self, line: str) -> None:
        active = self.director.get_active_personas()
        who = active[0].name if len(active) == 1 else "搭子们"
        accent = active[0].color if active else "#FF8FB1"
        self.lbl_status.setText(f"捕获到新台词：{line[:18]}…")

        def _worker() -> None:
            try:
                self.sig_busy_changed.emit(True, f"{who} 正在看新剧情", accent)
                replies = self.director.record_game_line(line)
                for rep in replies:
                    self.sig_append_reply.emit(rep)
            except Exception as exc:
                self.sig_system_notice.emit(str(exc))
            finally:
                self.sig_busy_changed.emit(False, "", accent)

        threading.Thread(target=_worker, daemon=True).start()

    # ---------- 不同游戏独立记忆区切换 ----------
    def _refresh_game_selector(self) -> None:
        self.cmb_game.blockSignals(True)
        self.cmb_game.clear()
        games = self.game_memory.list_games()
        cur_id = self.director.current_game_id
        target_idx = 0
        for idx, g in enumerate(games):
            self.cmb_game.addItem(f"《{g.name}》 ({g.event_count}条)", g.id)
            if g.id == cur_id:
                target_idx = idx
        if self.cmb_game.count() > 0:
            self.cmb_game.setCurrentIndex(target_idx)
        self.cmb_game.blockSignals(False)

    def _on_game_combo_changed(self, _index: int) -> None:
        gid = str(self.cmb_game.currentData() or "")
        if gid and gid != self.director.current_game_id:
            self._switch_to_game(gid)

    def _open_game_memory_dialog(self) -> None:
        dlg = GameMemoryDialog(
            game_memory=self.game_memory,
            director=self.director,
            current_game_id=self.director.current_game_id,
            parent=self,
        )
        dlg.game_selected.connect(self._switch_to_game)
        dlg.exec()
        self._refresh_game_selector()

    def _switch_to_game(self, game_id: str) -> None:
        profile = self.director.switch_game(game_id)
        if profile is None:
            return
        self.config.set("current_game", value=profile.id)
        self.config.save()

        # 同步恢复该游戏专属划区（若该游戏尚未划区则保留当前划区方便直接使用）
        if profile.capture_region and len(profile.capture_region) == 4:
            self.ocr_worker.set_region(tuple(profile.capture_region))
            self.config.set("capture", "region", value=list(profile.capture_region))
            self.config.save()

        self._refresh_game_selector()
        region_hint = (
            f"已自动恢复本作专属划区 ({profile.capture_region[2]}×{profile.capture_region[3]})"
            if profile.capture_region
            else "本作尚未单独划区（可直接点「划区」绑定）"
        )
        summary_hint = "已载入本作长期记忆" if profile.summary.strip() else "暂无剧情摘要（可在「游戏记忆」中填写或 AI 提炼）"
        self.append_system_message(
            f"已切换到独立记忆区《{profile.name}》：{summary_hint}，历史时间线 {profile.event_count} 条，{region_hint}。"
        )

    # ---------- 弹窗：人设与设置 ----------
    def _open_persona_dialog(self) -> None:
        dlg = PersonaEditorDialog(
            persona_store=self.persona_store,
            memory_bridge=self.memory_bridge,
            active_ids=self.director.active_persona_ids,
            max_memory_items=int(self.config.get("dsh_memory", "max_items_per_persona", default=12)),
            parent=self,
        )
        dlg.personas_updated.connect(self._on_personas_updated)
        dlg.exec()

    def _on_personas_updated(self, active_ids: list[str]) -> None:
        self.config.set("active_personas", value=active_ids)
        self.config.save()
        self.director.set_active_persona_ids(active_ids)
        self._refresh_persona_ui()
        names = "、".join(p.name for p in self.director.get_active_personas())
        self.append_system_message(f"已更新当前上场 AI：{names}")

    def _open_settings_dialog(self) -> None:
        dlg = SettingsDialog(self.config, parent=self)
        if dlg.exec():
            llm_cfg = self.config.get("llm", default={}) or {}
            self.director.llm.update_from_config(llm_cfg)
            self.director.buffer_lines = int(self.config.get("director", "buffer_lines", default=3))
            self.director.chat_cooldown_sec = float(self.config.get("director", "chat_cooldown_sec", default=12))
            self.director.anti_spoiler = bool(self.config.get("director", "anti_spoiler", default=True))
            self.director.nsfw_mode = str(self.config.get("director", "nsfw_mode", default="mute"))
            self.ocr_worker.set_ignore_skip(bool(self.config.get("capture", "ignore_skip", default=True)))
            self.ocr_worker.set_sensitivity(float(self.config.get("capture", "sensitivity", default=1.0)))
            self.ocr_worker.debug = bool(self.config.get("capture", "debug", default=False))
            self.memory_bridge.set_data_dir(str(self.config.get("dsh_memory", "data_dir", default="")))
            channels = getattr(self.director.llm, "describe", lambda: "")()
            self.append_system_message(
                "设置已保存并立即生效。" + (f"当前渠道：{channels}（超时会自动切下一条）" if channels else "")
            )

    # ---------- 托盘与退出 ----------
    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._restore_window()

    def _restore_window(self) -> None:
        if self._compact:
            self.exit_compact_mode(reason="tray")
        self.show_animated()
        self.raise_()
        self.activateWindow()

    def _quit_app(self) -> None:
        self.ocr_worker.stop()
        self._clipboard_timer.stop()
        self._busy_timer.stop()
        self._win_key_timer.stop()
        self._topmost_timer.stop()
        self._save_window_geometry()
        self.config.save()
        self.tray.hide()
        QApplication.quit()

