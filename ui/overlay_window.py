"""可拖动、可缩放、可调透明度、可一键穿透锁定的透明 AI 陪玩留言窗。"""
from __future__ import annotations

import html
import threading
from typing import Any

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizeGrip,
    QSlider,
    QSystemTrayIcon,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from core.capture import ScreenOcrCaptureWorker
from core.config import ConfigManager
from core.director import ChatDirector, ChatReply
from core.dsh_memory import DshMemoryBridge
from core.personas import PersonaStore
from ui.dialogs import PersonaEditorDialog, SettingsDialog
from ui.region_picker import RegionPickerOverlay


def _make_tray_icon() -> QIcon:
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
    """主悬浮留言窗：自由拖动、透明背景、鼠标穿透切换、底部双向对话。"""

    # 跨线程安全信号
    sig_append_reply = Signal(object)  # ChatReply
    sig_system_notice = Signal(str)
    sig_game_line_captured = Signal(str)

    def __init__(
        self,
        config: ConfigManager,
        persona_store: PersonaStore,
        memory_bridge: DshMemoryBridge,
        director: ChatDirector,
    ) -> None:
        super().__init__()
        self.config = config
        self.persona_store = persona_store
        self.memory_bridge = memory_bridge
        self.director = director

        self._drag_offset: QPoint | None = None
        self._click_through = False
        self._bg_alpha = int(max(0.15, min(1.0, float(config.get("window", "opacity", default=0.88)))) * 210)
        self._region_picker: RegionPickerOverlay | None = None
        self._clipboard_watching = False
        self._last_clipboard_text = ""

        # OCR 捕获器
        saved_region = config.get("capture", "region", default=None)
        region_tuple = tuple(saved_region) if isinstance(saved_region, list) and len(saved_region) == 4 else None
        self.ocr_worker = ScreenOcrCaptureWorker(
            on_text=lambda txt: self.sig_game_line_captured.emit(txt),
            on_status=lambda msg: self.sig_system_notice.emit(msg),
            region=region_tuple,
            poll_interval_ms=int(config.get("capture", "poll_interval_ms", default=300)),
            stable_ms=int(config.get("capture", "stable_ms", default=500)),
        )

        # 剪贴板轮询定时器（剪贴板模式时使用）
        self._clipboard_timer = QTimer(self)
        self._clipboard_timer.setInterval(450)
        self._clipboard_timer.timeout.connect(self._poll_clipboard)

        self._setup_window()
        self._build_ui()
        self._setup_tray()
        self._connect_signals()
        self._refresh_persona_ui()

        self.append_system_message(
            "悬浮留言窗已就绪：按住顶栏可拖动，右下角可缩放；"
            "底部输入框可直接与当前 AI 对话（多人时可用 @角色名 指定）。"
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
        w = int(self.config.get("window", "width", default=380))
        h = int(self.config.get("window", "height", default=520))
        self.setGeometry(x, y, max(300, w), max(260, h))

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.container = QWidget(self)
        self.container.setObjectName("container")
        outer.addWidget(self.container)

        layout = QVBoxLayout(self.container)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        # 顶部拖动与快捷操作栏
        top_bar = QHBoxLayout()
        top_bar.setSpacing(4)

        self.lbl_title = QLabel("● 阿甜")
        self.lbl_title.setStyleSheet("color: #F8FAFC; font-weight: 600; font-size: 12px;")
        top_bar.addWidget(self.lbl_title)
        top_bar.addStretch(1)

        self.btn_region = self._make_small_btn("划区", "框选 Galgame 对话框区域")
        self.btn_capture = self._make_small_btn("开始捕获", "开启/暂停游戏台词捕获")
        self.btn_persona = self._make_small_btn("搭子/记忆", "选择人数、修改人设、导入 DSH 记忆")
        self.btn_lock = self._make_small_btn("穿透", "开启鼠标穿透防误触（托盘菜单可解锁）")
        self.btn_settings = self._make_small_btn("设置", "配置 LLM API 与捕获参数")
        self.btn_hide = self._make_small_btn("—", "隐藏到系统托盘")

        for btn in (
            self.btn_region,
            self.btn_capture,
            self.btn_persona,
            self.btn_lock,
            self.btn_settings,
            self.btn_hide,
        ):
            top_bar.addWidget(btn)
        layout.addLayout(top_bar)

        # 透明度微调条
        opacity_row = QHBoxLayout()
        opacity_row.setSpacing(6)
        lbl_op = QLabel("透明")
        lbl_op.setStyleSheet("color: rgba(226,232,240,0.7); font-size: 11px;")
        self.slider_opacity = QSlider(Qt.Orientation.Horizontal)
        self.slider_opacity.setRange(25, 230)
        self.slider_opacity.setValue(self._bg_alpha)
        self.slider_opacity.setFixedHeight(14)
        self.slider_opacity.valueChanged.connect(self._on_opacity_changed)
        opacity_row.addWidget(lbl_op)
        opacity_row.addWidget(self.slider_opacity, 1)
        layout.addLayout(opacity_row)

        # 留言显示区域
        self.chat_view = QTextBrowser()
        self.chat_view.setOpenExternalLinks(False)
        self.chat_view.setFrameShape(QTextBrowser.Shape.NoFrame)
        self.chat_view.setStyleSheet(
            """
            QTextBrowser {
                background: transparent;
                color: #F8FAFC;
                border: none;
                selection-background-color: rgba(255, 143, 177, 0.35);
            }
            """
        )
        layout.addWidget(self.chat_view, 1)

        # 底部双向对话栏（单人时自动隐藏目标下拉，多人时可切指定 AI）
        input_row = QHBoxLayout()
        input_row.setSpacing(5)

        self.cmb_target = QComboBox()
        self.cmb_target.setFixedWidth(88)
        self.cmb_target.setStyleSheet(
            """
            QComboBox {
                background: rgba(15, 23, 42, 0.65);
                color: #F8FAFC;
                border: 1px solid rgba(255,255,255,0.16);
                border-radius: 6px;
                padding: 3px 6px;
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
                background: rgba(15, 23, 42, 0.65);
                color: #F8FAFC;
                border: 1px solid rgba(255,255,255,0.16);
                border-radius: 6px;
                padding: 5px 8px;
                font-size: 12px;
            }
            QLineEdit:focus {
                border-color: rgba(255, 143, 177, 0.75);
            }
            """
        )
        input_row.addWidget(self.ed_input, 1)

        self.btn_send = self._make_small_btn("发送", "立即发送给对应 AI")
        input_row.addWidget(self.btn_send)

        grip = QSizeGrip(self)
        grip.setFixedSize(12, 12)
        input_row.addWidget(grip, 0, Qt.AlignmentFlag.AlignBottom)

        layout.addLayout(input_row)
        self._apply_container_style()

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
                border-radius: 5px;
                padding: 2px 7px;
                font-size: 11px;
            }
            QPushButton:hover {
                background: rgba(255, 143, 177, 0.30);
                border-color: rgba(255, 143, 177, 0.65);
            }
            """
        )
        return btn

    def _apply_container_style(self) -> None:
        self.container.setStyleSheet(
            f"""
            QWidget#container {{
                background-color: rgba(15, 18, 28, {self._bg_alpha});
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 12px;
            }}
            """
        )

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(_make_tray_icon(), self)
        menu = QMenu()

        act_show = QAction("显示/置顶留言窗", self)
        act_show.triggered.connect(self._restore_window)
        menu.addAction(act_show)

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
        self.btn_region.clicked.connect(self._start_region_picker)
        self.btn_capture.clicked.connect(self._toggle_capture)
        self.btn_persona.clicked.connect(self._open_persona_dialog)
        self.btn_lock.clicked.connect(lambda: self.set_click_through(not self._click_through))
        self.btn_settings.clicked.connect(self._open_settings_dialog)
        self.btn_hide.clicked.connect(self.hide)
        self.btn_send.clicked.connect(self._on_user_send)
        self.ed_input.returnPressed.connect(self._on_user_send)

        self.sig_append_reply.connect(self._schedule_reply_display)
        self.sig_system_notice.connect(self.append_system_message)
        self.sig_game_line_captured.connect(self._on_game_line_captured)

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

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._save_window_geometry()

    def _save_window_geometry(self) -> None:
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

    def set_click_through(self, enabled: bool) -> None:
        self._click_through = enabled
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, enabled)
        flags = self.windowFlags()
        if enabled:
            flags |= Qt.WindowType.WindowTransparentForInput
            self.append_system_message("已进入鼠标穿透模式（右键点击系统托盘图标可解除穿透）。")
        else:
            flags &= ~Qt.WindowType.WindowTransparentForInput
            self.append_system_message("已解除鼠标穿透，可正常拖动与对话。")
        self.setWindowFlags(flags)
        self.show()

    # ---------- 角色人数 & 目标切换 ----------
    def _refresh_persona_ui(self) -> None:
        active = self.director.get_active_personas()
        names = " · ".join(p.name for p in active)
        self.lbl_title.setText(f"● {names} ({len(active)}人)")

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

    # ---------- 留言渲染 ----------
    def append_system_message(self, text: str) -> None:
        safe = html.escape(text)
        self.chat_view.append(
            f'<div style="color: rgba(148,163,184,0.88); font-size: 11px; margin: 3px 0;">[系统] {safe}</div>'
        )
        self._scroll_bottom()

    def append_user_message(self, text: str, target_label: str = "") -> None:
        safe = html.escape(text)
        prefix = f"你 → {html.escape(target_label)}" if target_label else "你"
        self.chat_view.append(
            f'<div style="margin: 5px 0; font-size: 13px; line-height: 1.45;">'
            f'<span style="color: #93C5FD; font-weight: 600;">{prefix}：</span>'
            f'<span style="color: #F8FAFC;">{safe}</span></div>'
        )
        self._scroll_bottom()

    def _schedule_reply_display(self, reply: ChatReply) -> None:
        if reply.delay_ms > 0:
            QTimer.singleShot(reply.delay_ms, lambda r=reply: self._render_ai_reply(r))
        else:
            self._render_ai_reply(reply)

    def _render_ai_reply(self, reply: ChatReply) -> None:
        color = reply.color or "#FF8FB1"
        name = html.escape(reply.persona_name)
        tag = html.escape(reply.tag)
        body = html.escape(reply.text).replace("\n", "<br/>")
        self.chat_view.append(
            f'<div style="margin: 6px 0; font-size: 13px; line-height: 1.48;">'
            f'<span style="color: {color}; font-weight: 700;">[{tag}] {name}：</span>'
            f'<span style="color: #F8FAFC;">{body}</span></div>'
        )
        self._scroll_bottom()

    def _scroll_bottom(self) -> None:
        bar = self.chat_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    # ---------- 玩家双向对话 ----------
    def _on_user_send(self) -> None:
        text = self.ed_input.text().strip()
        if not text:
            return
        self.ed_input.clear()

        selected_target = str(self.cmb_target.currentData() or "__all__") if self.cmb_target.isVisible() else None
        targets, clean_body = self.director.resolve_user_target(text, selected_target)
        target_label = targets[0].name if len(targets) == 1 else "全员"
        self.append_user_message(clean_body, target_label=target_label)

        def _worker() -> None:
            try:
                replies = self.director.handle_user_chat(text, selected_target_id=selected_target)
                for rep in replies:
                    self.sig_append_reply.emit(rep)
            except Exception as exc:
                self.sig_system_notice.emit(str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    # ---------- 游戏台词捕获 ----------
    def _start_region_picker(self) -> None:
        self._region_picker = RegionPickerOverlay()
        self._region_picker.region_selected.connect(self._on_region_selected)
        self._region_picker.show()

    def _on_region_selected(self, x: int, y: int, w: int, h: int) -> None:
        self.config.set("capture", "region", value=[x, y, w, h])
        self.config.save()
        self.ocr_worker.set_region((x, y, w, h))
        self.append_system_message(f"已保存对话框区域：({x}, {y}, {w}×{h})。点击“开始捕获”即可边推边聊。")

    def _toggle_capture(self) -> None:
        mode = str(self.config.get("capture", "mode", default="ocr"))
        if mode == "clipboard":
            if self._clipboard_watching:
                self._clipboard_watching = False
                self._clipboard_timer.stop()
                self.btn_capture.setText("开始捕获")
                self.append_system_message("已暂停剪贴板监听。")
            else:
                self._clipboard_watching = True
                self._last_clipboard_text = QGuiApplication.clipboard().text().strip()
                self._clipboard_timer.start()
                self.btn_capture.setText("停止捕获")
                self.append_system_message("已开启剪贴板监听（兼容 Textractor / LunaTranslator）。")
            return

        if self.ocr_worker.is_running():
            self.ocr_worker.stop()
            self.btn_capture.setText("开始捕获")
        else:
            if not self.ocr_worker.region:
                self.append_system_message("还没划定对话框区域，正在打开划区工具…")
                self._start_region_picker()
                return
            self.ocr_worker.start()
            self.btn_capture.setText("停止捕获")

    def _poll_clipboard(self) -> None:
        text = QGuiApplication.clipboard().text().strip()
        if text and text != self._last_clipboard_text and len(text) <= 400:
            self._last_clipboard_text = text
            self.sig_game_line_captured.emit(text)

    def _on_game_line_captured(self, line: str) -> None:
        def _worker() -> None:
            try:
                replies = self.director.record_game_line(line)
                for rep in replies:
                    self.sig_append_reply.emit(rep)
            except Exception as exc:
                self.sig_system_notice.emit(str(exc))

        threading.Thread(target=_worker, daemon=True).start()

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
            self.director.llm.update(
                base_url=str(self.config.get("llm", "base_url", default="")),
                api_key=str(self.config.get("llm", "api_key", default="")),
                model=str(self.config.get("llm", "model", default="gemini-2.5-flash")),
                temperature=float(self.config.get("llm", "temperature", default=0.85)),
                max_tokens=int(self.config.get("llm", "max_tokens", default=512)),
                timeout_sec=float(self.config.get("llm", "timeout_sec", default=30)),
            )
            self.director.buffer_lines = int(self.config.get("director", "buffer_lines", default=3))
            self.director.chat_cooldown_sec = float(self.config.get("director", "chat_cooldown_sec", default=12))
            self.director.anti_spoiler = bool(self.config.get("director", "anti_spoiler", default=True))
            self.memory_bridge.set_data_dir(str(self.config.get("dsh_memory", "data_dir", default="")))
            self.append_system_message("设置已保存并立即生效。")

    # ---------- 托盘与退出 ----------
    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._restore_window()

    def _restore_window(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()

    def _quit_app(self) -> None:
        self.ocr_worker.stop()
        self._clipboard_timer.stop()
        self._save_window_geometry()
        self.config.save()
        self.tray.hide()
        QApplication.quit()
