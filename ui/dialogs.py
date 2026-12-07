"""人设工坊、不同游戏独立记忆区管理弹窗与 LLM 基础设置弹窗。"""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.config import ConfigManager
from core.director import ChatDirector
from core.dsh_memory import DshMemoryBridge
from core.game_memory import GameMemoryStore
from core.llm_client import LLMProvider, OpenAICompatClient
from core.personas import Persona, PersonaStore, slugify_persona_id


class PersonaEditorDialog(QDialog):
    """可视化管理 AI 搭子：勾选上场人数（默认1人）、直接修改人设、绑定或导入 DSH 记忆库。"""

    personas_updated = Signal(list)  # active_ids

    def __init__(
        self,
        persona_store: PersonaStore,
        memory_bridge: DshMemoryBridge,
        active_ids: list[str],
        max_memory_items: int = 12,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("AI 搭子人设 & DSH 记忆管理")
        self.resize(840, 580)
        self.store = persona_store
        self.bridge = memory_bridge
        self.active_ids = list(active_ids)
        self.max_memory_items = max_memory_items
        self._current_id: str | None = None

        self._build_ui()
        self._reload_vault_combo()
        self._reload_persona_list()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)

        # 左侧：角色列表（带勾选框控制上场人数）
        left_box = QVBoxLayout()
        left_box.addWidget(QLabel("勾选上场 AI（建议默认选 1 人）："))

        self.list_widget = QListWidget()
        self.list_widget.currentItemChanged.connect(self._on_select_item)
        left_box.addWidget(self.list_widget, 1)

        btn_row = QHBoxLayout()
        btn_add = QPushButton("+ 新建搭子")
        btn_add.clicked.connect(self._on_add_persona)
        btn_del = QPushButton("删除")
        btn_del.clicked.connect(self._on_delete_persona)
        btn_row.addWidget(btn_add)
        btn_row.addWidget(btn_del)
        left_box.addLayout(btn_row)

        root.addLayout(left_box, 1)

        # 右侧：人设与 DSH 记忆编辑表单
        right_box = QVBoxLayout()
        form = QFormLayout()

        self.ed_id = QLineEdit()
        self.ed_id.setPlaceholderText("英文/拼音唯一标识，如 ah_tian")
        self.ed_name = QLineEdit()
        self.ed_tag = QLineEdit()
        self.ed_color = QLineEdit()
        self.ed_color.setPlaceholderText("#FF8FB1")

        self.ed_persona = QTextEdit()
        self.ed_persona.setMinimumHeight(100)
        self.ed_reaction = QLineEdit()
        self.ed_chat = QLineEdit()

        form.addRow("角色 ID：", self.ed_id)
        form.addRow("显示昵称：", self.ed_name)
        form.addRow("标签：", self.ed_tag)
        form.addRow("昵称颜色：", self.ed_color)
        form.addRow("核心人设：", self.ed_persona)
        form.addRow("吐槽风格：", self.ed_reaction)
        form.addRow("聊天风格：", self.ed_chat)

        # DSH 记忆区对接行
        dsh_row = QHBoxLayout()
        self.cmb_vault = QComboBox()
        self.btn_import_dsh = QPushButton("导入为可编辑副本")
        self.btn_import_dsh.setToolTip("把选中的 DSH 记忆库内容复制到下方文本框，方便你自由删改")
        self.btn_import_dsh.clicked.connect(self._on_import_dsh_snapshot)
        dsh_row.addWidget(self.cmb_vault, 1)
        dsh_row.addWidget(self.btn_import_dsh)
        form.addRow("DSH 记忆库：", dsh_row)

        self.ed_custom_memory = QTextEdit()
        self.ed_custom_memory.setPlaceholderText(
            "可留空（留空则动态读取上方绑定的 DSH 记忆库）；\n"
            "也可点击“导入为可编辑副本”后，在这里手动删减或补充你希望该 AI 记住的信息。"
        )
        self.ed_custom_memory.setMinimumHeight(110)
        form.addRow("专属记忆副本：", self.ed_custom_memory)

        right_box.addLayout(form, 1)

        dsh_path_lbl = QLabel(f"当前探测的 DSH 记忆路径：{self.bridge.data_dir}")
        dsh_path_lbl.setStyleSheet("color: #888; font-size: 11px;")
        right_box.addWidget(dsh_path_lbl)

        action_row = QHBoxLayout()
        btn_save_one = QPushButton("保存当前角色")
        btn_save_one.clicked.connect(self._save_current_form)
        btn_apply_close = QPushButton("应用并关闭")
        btn_apply_close.clicked.connect(self._apply_and_close)
        action_row.addStretch(1)
        action_row.addWidget(btn_save_one)
        action_row.addWidget(btn_apply_close)
        right_box.addLayout(action_row)

        root.addLayout(right_box, 2)

    def _reload_vault_combo(self) -> None:
        self.cmb_vault.clear()
        self.cmb_vault.addItem("（不绑定 DSH 记忆库）", "")
        for v in self.bridge.list_vaults():
            self.cmb_vault.addItem(f"{v.icon} {v.name} ({v.memory_count}条)", v.id)

    def _reload_persona_list(self, select_id: str | None = None) -> None:
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        target_row = 0
        for idx, p in enumerate(self.store.list_all()):
            item = QListWidgetItem(f"{p.name} [{p.tag}]")
            item.setData(Qt.ItemDataRole.UserRole, p.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if p.id in self.active_ids else Qt.CheckState.Unchecked
            )
            self.list_widget.addItem(item)
            if select_id and p.id == select_id:
                target_row = idx
        self.list_widget.blockSignals(False)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(target_row)
            self._load_persona_to_form(self.list_widget.currentItem().data(Qt.ItemDataRole.UserRole))

    def _on_select_item(self, current: QListWidgetItem | None, _prev) -> None:
        if current is None:
            return
        pid = current.data(Qt.ItemDataRole.UserRole)
        self._load_persona_to_form(pid)

    def _load_persona_to_form(self, pid: str) -> None:
        p = self.store.get(pid)
        if not p:
            return
        self._current_id = p.id
        self.ed_id.setText(p.id)
        self.ed_name.setText(p.name)
        self.ed_tag.setText(p.tag)
        self.ed_color.setText(p.color)
        self.ed_persona.setPlainText(p.persona)
        self.ed_reaction.setText(p.reaction_style)
        self.ed_chat.setText(p.chat_style)
        self.ed_custom_memory.setPlainText(p.custom_memory)

        idx = self.cmb_vault.findData(p.dsh_memory_vault)
        self.cmb_vault.setCurrentIndex(idx if idx >= 0 else 0)

    def _save_current_form(self) -> bool:
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.warning(self, "提示", "显示昵称不能为空。")
            return False
        pid = slugify_persona_id(self.ed_id.text().strip() or name)
        old_id = self._current_id

        persona = Persona(
            id=pid,
            name=name,
            tag=self.ed_tag.text().strip() or "搭子",
            color=self.ed_color.text().strip() or "#FF8FB1",
            enabled_by_default=(pid in self._checked_ids()),
            persona=self.ed_persona.toPlainText().strip(),
            reaction_style=self.ed_reaction.text().strip(),
            chat_style=self.ed_chat.text().strip(),
            dsh_memory_vault=str(self.cmb_vault.currentData() or ""),
            custom_memory=self.ed_custom_memory.toPlainText().strip(),
        )
        self.store.save(persona)

        # 如果修改了 id，同步勾选状态
        checked = self._checked_ids()
        if old_id and old_id != pid and old_id in checked:
            checked = [pid if x == old_id else x for x in checked]
        self.active_ids = checked or [pid]
        self._reload_persona_list(select_id=pid)
        return True

    def _on_add_persona(self) -> None:
        idx = len(self.store.list_all()) + 1
        new_p = Persona(
            id=f"friend_{idx}",
            name=f"新搭子{idx}",
            tag="自定义",
            color="#34D399",
            persona="你是用户的 Galgame 陪玩搭子，性格自然有趣，说话简短。",
        )
        self.store.save(new_p)
        self.active_ids = self._checked_ids()
        self._reload_persona_list(select_id=new_p.id)

    def _on_delete_persona(self) -> None:
        if not self._current_id:
            return
        if not self.store.delete(self._current_id):
            QMessageBox.information(self, "提示", "至少保留 1 个 AI 搭子。")
            return
        self.active_ids = [pid for pid in self._checked_ids() if pid != self._current_id]
        self._reload_persona_list()

    def _on_import_dsh_snapshot(self) -> None:
        vault_id = str(self.cmb_vault.currentData() or "")
        if not vault_id:
            QMessageBox.information(self, "提示", "请先在左侧下拉框选择一个 DSH 记忆库。")
            return
        text = self.bridge.format_vault_as_prompt_text(vault_id, max_items=self.max_memory_items)
        if not text:
            QMessageBox.information(self, "提示", f"记忆库 `{vault_id}` 当前没有可导入的条目。")
            return
        self.ed_custom_memory.setPlainText(text)

    def _checked_ids(self) -> list[str]:
        ids: list[str] = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                ids.append(item.data(Qt.ItemDataRole.UserRole))
        return ids

    def _apply_and_close(self) -> None:
        if not self._save_current_form():
            return
        checked = self._checked_ids()
        if not checked:
            first_id = self.store.list_all()[0].id
            checked = [first_id]
        self.personas_updated.emit(checked)
        self.accept()


class SettingsDialog(QDialog):
    """LLM 多渠道（主渠道 + 备用渠道自动切换）、DSH 记忆目录与捕获/节流设置弹窗。"""

    _sig_test_done = Signal(str)

    def __init__(self, config: ConfigManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("连接与陪玩设置")
        self.resize(660, 620)
        self.config = config
        self._build_ui()
        self._sig_test_done.connect(self._on_test_done)

    # ---------- UI ----------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.ed_base_url = QLineEdit(str(self.config.get("llm", "base_url", default="")))
        self.ed_api_key = QLineEdit(str(self.config.get("llm", "api_key", default="")))
        self.ed_api_key.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self.ed_model = QLineEdit(str(self.config.get("llm", "model", default="gemini-2.5-flash")))

        self.sp_temp = QDoubleSpinBox()
        self.sp_temp.setRange(0.0, 2.0)
        self.sp_temp.setSingleStep(0.05)
        self.sp_temp.setValue(float(self.config.get("llm", "temperature", default=0.85)))

        self.sp_timeout = QSpinBox()
        self.sp_timeout.setRange(5, 300)
        self.sp_timeout.setSuffix(" 秒")
        self.sp_timeout.setValue(int(self.config.get("llm", "timeout_sec", default=30)))

        self.cmb_capture_mode = QComboBox()
        self.cmb_capture_mode.addItem("屏幕 OCR（汉化 Galgame 推荐）", "ocr")
        self.cmb_capture_mode.addItem("剪贴板监听（Textractor / Luna）", "clipboard")
        cur_mode = str(self.config.get("capture", "mode", default="ocr"))
        self.cmb_capture_mode.setCurrentIndex(0 if cur_mode == "ocr" else 1)

        self.sp_buffer_lines = QSpinBox()
        self.sp_buffer_lines.setRange(1, 10)
        self.sp_buffer_lines.setValue(int(self.config.get("director", "buffer_lines", default=3)))

        self.sp_cooldown = QSpinBox()
        self.sp_cooldown.setRange(0, 60)
        self.sp_cooldown.setValue(int(self.config.get("director", "chat_cooldown_sec", default=12)))

        self.chk_anti_spoiler = QCheckBox("开启严格防剧透铁律")
        self.chk_anti_spoiler.setChecked(bool(self.config.get("director", "anti_spoiler", default=True)))

        self.chk_ignore_skip = QCheckBox("按 Ctrl 或游戏 Skip 快进时自动静默不读")
        self.chk_ignore_skip.setChecked(bool(self.config.get("capture", "ignore_skip", default=True)))

        self.sp_sensitivity = QDoubleSpinBox()
        self.sp_sensitivity.setRange(0.5, 3.0)
        self.sp_sensitivity.setSingleStep(0.1)
        self.sp_sensitivity.setValue(float(self.config.get("capture", "sensitivity", default=1.0)))
        self.sp_sensitivity.setToolTip("越高越容易判定“这一句变了”；一个字都没触发时先调高")

        self.chk_debug_capture = QCheckBox("状态栏显示画面变化率（排查“为什么没触发”）")
        self.chk_debug_capture.setChecked(bool(self.config.get("capture", "debug", default=False)))

        self.chk_compact = QCheckBox("开始捕获后自动收起成迷你透明窗（按 Win 键展开）")
        self.chk_compact.setChecked(bool(self.config.get("window", "auto_compact", default=True)))

        self.cmb_nsfw_mode = QComboBox()
        self.cmb_nsfw_mode.addItem("静默回避（不发给AI、不污染记忆，推荐）", "mute")
        self.cmb_nsfw_mode.addItem("脱敏占位（不传原文，仅记录“亲密互动”保连贯）", "sanitize")
        self.cmb_nsfw_mode.addItem("不拦截（仅在 API 触发审核拦截时兜底回避）", "off")
        cur_nsfw = str(self.config.get("director", "nsfw_mode", default="mute"))
        nsfw_idx = self.cmb_nsfw_mode.findData(cur_nsfw)
        self.cmb_nsfw_mode.setCurrentIndex(nsfw_idx if nsfw_idx >= 0 else 0)

        self.ed_dsh_dir = QLineEdit(str(self.config.get("dsh_memory", "data_dir", default="")))
        self.ed_dsh_dir.setPlaceholderText("留空自动探测 ~/.dsh/gemini-memory")

        form.addRow("主渠道 Base URL：", self.ed_base_url)
        form.addRow("主渠道 API Key：", self.ed_api_key)
        form.addRow("主渠道模型名：", self.ed_model)
        form.addRow("单次超时：", self.sp_timeout)
        form.addRow("温度：", self.sp_temp)
        form.addRow("捕获模式：", self.cmb_capture_mode)
        form.addRow("快进保护：", self.chk_ignore_skip)
        form.addRow("捕获灵敏度：", self.sp_sensitivity)
        form.addRow("", self.chk_debug_capture)
        form.addRow("", self.chk_compact)
        form.addRow("攒几句自动吐槽：", self.sp_buffer_lines)
        form.addRow("聊天保护期(秒)：", self.sp_cooldown)
        form.addRow("遇到 R18 内容：", self.cmb_nsfw_mode)
        form.addRow("", self.chk_anti_spoiler)
        form.addRow("DSH 记忆目录：", self.ed_dsh_dir)

        layout.addLayout(form)

        # ---------- 备用渠道 ----------
        layout.addWidget(
            QLabel(
                "备用渠道（主渠道超时 / 连不上 / 被限流 / 5xx 时，按表格顺序自动切换；成功后优先用它）："
            )
        )
        self.tbl_providers = QTableWidget(0, 5)
        self.tbl_providers.setHorizontalHeaderLabels(["启用", "名称", "Base URL", "模型", "API Key"])
        header = self.tbl_providers.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.tbl_providers.verticalHeader().setVisible(False)
        self.tbl_providers.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        layout.addWidget(self.tbl_providers, 1)

        btn_row = QHBoxLayout()
        btn_add = QPushButton("＋ 添加渠道")
        btn_add.clicked.connect(lambda: self._add_provider_row({}))
        btn_del = QPushButton("－ 删除选中")
        btn_del.clicked.connect(self._remove_selected_provider)
        btn_dup = QPushButton("复制选中")
        btn_dup.clicked.connect(self._duplicate_selected_provider)
        btn_test = QPushButton("测试选中")
        btn_test.clicked.connect(self._test_selected_provider)
        for b in (btn_add, btn_del, btn_dup, btn_test):
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        self._load_providers()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ---------- 备用渠道表 ----------
    def _load_providers(self) -> None:
        self.tbl_providers.setRowCount(0)
        for raw in self.config.get("llm", "providers", default=[]) or []:
            if isinstance(raw, dict):
                self._add_provider_row(raw)

    def _add_provider_row(self, raw: dict) -> None:
        row = self.tbl_providers.rowCount()
        self.tbl_providers.insertRow(row)

        chk_item = QTableWidgetItem("")
        chk_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
        chk_item.setCheckState(
            Qt.CheckState.Checked if raw.get("enabled", True) else Qt.CheckState.Unchecked
        )
        self.tbl_providers.setItem(row, 0, chk_item)
        self.tbl_providers.setItem(row, 1, QTableWidgetItem(str(raw.get("name") or f"渠道{row + 1}")))
        self.tbl_providers.setItem(row, 2, QTableWidgetItem(str(raw.get("base_url") or "")))
        self.tbl_providers.setItem(row, 3, QTableWidgetItem(str(raw.get("model") or "")))
        self.tbl_providers.setItem(row, 4, QTableWidgetItem(str(raw.get("api_key") or "")))

    def _remove_selected_provider(self) -> None:
        rows = sorted({i.row() for i in self.tbl_providers.selectedIndexes()}, reverse=True)
        for r in rows:
            self.tbl_providers.removeRow(r)

    def _duplicate_selected_provider(self) -> None:
        rows = sorted({i.row() for i in self.tbl_providers.selectedIndexes()})
        if not rows:
            return
        self._add_provider_row(self._row_to_dict(rows[0]))

    def _row_to_dict(self, row: int) -> dict:
        def cell(col: int) -> str:
            item = self.tbl_providers.item(row, col)
            return (item.text().strip() if item else "")

        chk = self.tbl_providers.item(row, 0)
        return {
            "enabled": bool(chk and chk.checkState() == Qt.CheckState.Checked),
            "name": cell(1) or f"渠道{row + 1}",
            "base_url": cell(2),
            "model": cell(3),
            "api_key": cell(4),
        }

    def _collect_providers(self) -> list[dict]:
        out: list[dict] = []
        for row in range(self.tbl_providers.rowCount()):
            data = self._row_to_dict(row)
            if data["base_url"] and data["model"] and data["api_key"]:
                out.append(data)
        return out

    def _test_selected_provider(self) -> None:
        rows = sorted({i.row() for i in self.tbl_providers.selectedIndexes()})
        if not rows:
            QMessageBox.information(self, "测试渠道", "先在表格里选中一行要测试的渠道。")
            return
        data = self._row_to_dict(rows[0])
        provider = LLMProvider.from_dict(data, rows[0])
        self._sig_test_done.emit(f"正在测试「{provider.name}」…")

        def _worker() -> None:
            client = OpenAICompatClient(
                base_url=provider.base_url,
                api_key=provider.api_key,
                model=provider.model,
                timeout_sec=float(self.sp_timeout.value()),
                name=provider.name,
            )
            ok, msg = client.probe()
            prefix = "✅ 可用" if ok else "❌ 不可用"
            self._sig_test_done.emit(f"{prefix}：「{provider.name}」 {msg}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_test_done(self, message: str) -> None:
        QMessageBox.information(self, "测试渠道", message)

    # ---------- 保存 ----------
    def _on_save(self) -> None:
        self.config.set("llm", "name", value="主渠道")
        self.config.set("llm", "base_url", value=self.ed_base_url.text().strip())
        self.config.set("llm", "api_key", value=self.ed_api_key.text().strip())
        self.config.set("llm", "model", value=self.ed_model.text().strip())
        self.config.set("llm", "temperature", value=self.sp_temp.value())
        self.config.set("llm", "timeout_sec", value=self.sp_timeout.value())
        self.config.set("llm", "providers", value=self._collect_providers())
        self.config.set("capture", "mode", value=self.cmb_capture_mode.currentData())
        self.config.set("capture", "ignore_skip", value=self.chk_ignore_skip.isChecked())
        self.config.set("capture", "sensitivity", value=self.sp_sensitivity.value())
        self.config.set("capture", "debug", value=self.chk_debug_capture.isChecked())
        self.config.set("window", "auto_compact", value=self.chk_compact.isChecked())
        self.config.set("director", "buffer_lines", value=self.sp_buffer_lines.value())
        self.config.set("director", "chat_cooldown_sec", value=self.sp_cooldown.value())
        self.config.set("director", "anti_spoiler", value=self.chk_anti_spoiler.isChecked())
        self.config.set("director", "nsfw_mode", value=self.cmb_nsfw_mode.currentData())
        self.config.set("dsh_memory", "data_dir", value=self.ed_dsh_dir.text().strip())
        self.config.save()
        self.accept()


class GameMemoryDialog(QDialog):
    """按游戏划分独立记忆区：新建/切换/删除游戏档案，编辑剧情备注、AI提炼长期记忆与管理历史。"""

    game_selected = Signal(str)  # selected game_id
    _sig_summary_done = Signal(str, str)  # (summary_text, error_msg)

    def __init__(
        self,
        game_memory: GameMemoryStore,
        director: ChatDirector,
        current_game_id: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("不同游戏独立记忆区管理")
        self.resize(840, 560)
        self.store = game_memory
        self.director = director
        self.current_game_id = current_game_id
        self._viewing_id: str | None = None

        self._sig_summary_done.connect(self._on_summary_done)
        self._build_ui()
        self._reload_list(select_id=current_game_id)

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)

        # 左侧：游戏列表
        left = QVBoxLayout()
        left.addWidget(QLabel("游戏独立记忆区（每部作品完全隔离）："))
        self.list_widget = QListWidget()
        self.list_widget.currentItemChanged.connect(self._on_select_game)
        left.addWidget(self.list_widget, 1)

        left_btns = QHBoxLayout()
        btn_new = QPushButton("+ 新建游戏")
        btn_new.clicked.connect(self._on_new_game)
        btn_del = QPushButton("删除")
        btn_del.clicked.connect(self._on_delete_game)
        left_btns.addWidget(btn_new)
        left_btns.addWidget(btn_del)
        left.addLayout(left_btns)
        root.addLayout(left, 1)

        # 右侧：当前选中游戏的记忆详情
        right = QVBoxLayout()
        form = QFormLayout()

        self.ed_name = QLineEdit()
        self.lbl_meta = QLabel("")
        self.lbl_meta.setStyleSheet("color: #888; font-size: 11px;")

        self.ed_notes = QTextEdit()
        self.ed_notes.setMaximumHeight(88)
        self.ed_notes.setPlaceholderText(
            "可记录你当前推到哪条线/哪一章、对角色的印象（会直接喂给搭子，绝不与其他游戏混淆）"
        )

        self.ed_summary = QTextEdit()
        self.ed_summary.setMinimumHeight(170)
        self.ed_summary.setPlaceholderText(
            "本作已沉淀的剧情节点、人物关系与未解伏笔。\n"
            "既可手动编辑，也可点击下方「AI 提炼近期剧情」自动总结更新。"
        )

        form.addRow("游戏名称：", self.ed_name)
        form.addRow("档案状态：", self.lbl_meta)
        form.addRow("进度与备注：", self.ed_notes)
        form.addRow("本作长期记忆：", self.ed_summary)
        right.addLayout(form, 1)

        tools_row = QHBoxLayout()
        self.btn_summarize = QPushButton("AI 提炼近期剧情")
        self.btn_summarize.setToolTip("让当前 LLM 把这部游戏最近的台词与对话总结进本作长期记忆区")
        self.btn_summarize.clicked.connect(self._on_ai_summarize)

        btn_clear_events = QPushButton("清空本作时间线")
        btn_clear_events.clicked.connect(self._on_clear_events)

        btn_save = QPushButton("保存修改")
        btn_save.clicked.connect(self._save_current)

        btn_switch = QPushButton("切换到这部游戏并关闭")
        btn_switch.setStyleSheet("font-weight: 700;")
        btn_switch.clicked.connect(self._switch_and_close)

        tools_row.addWidget(self.btn_summarize)
        tools_row.addWidget(btn_clear_events)
        tools_row.addStretch(1)
        tools_row.addWidget(btn_save)
        tools_row.addWidget(btn_switch)
        right.addLayout(tools_row)

        root.addLayout(right, 2)

    def _reload_list(self, select_id: str | None = None) -> None:
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        target_row = 0
        for idx, g in enumerate(self.store.list_games()):
            active_mark = "★ " if g.id == self.current_game_id else ""
            item = QListWidgetItem(f"{active_mark}{g.name}  ({g.event_count}条记录)")
            item.setData(Qt.ItemDataRole.UserRole, g.id)
            self.list_widget.addItem(item)
            if select_id and g.id == select_id:
                target_row = idx
        self.list_widget.blockSignals(False)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(target_row)
            gid = self.list_widget.currentItem().data(Qt.ItemDataRole.UserRole)
            self._load_game(gid)

    def _on_select_game(self, current: QListWidgetItem | None, _prev) -> None:
        if current is None:
            return
        self._load_game(current.data(Qt.ItemDataRole.UserRole))

    def _load_game(self, game_id: str) -> None:
        g = self.store.get_game(game_id)
        if g is None:
            return
        self._viewing_id = g.id
        self.ed_name.setText(g.name)
        self.ed_notes.setPlainText(g.notes)
        self.ed_summary.setPlainText(g.summary)
        region_txt = (
            f"专属划区 ({g.capture_region[2]}×{g.capture_region[3]})"
            if g.capture_region
            else "未划区"
        )
        self.lbl_meta.setText(f"ID: {g.id} ｜ 时间线记录: {g.event_count} 条 ｜ {region_txt}")

    def _save_current(self) -> bool:
        if not self._viewing_id:
            return False
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.warning(self, "提示", "游戏名称不能为空。")
            return False
        self.store.update_game(
            self._viewing_id,
            name=name,
            notes=self.ed_notes.toPlainText(),
            summary=self.ed_summary.toPlainText(),
        )
        self._reload_list(select_id=self._viewing_id)
        return True

    def _on_new_game(self) -> None:
        name, ok = QInputDialog.getText(self, "新建游戏记忆区", "请输入 Galgame 名称（如：千恋万花 / 命运石之门）：")
        if not ok or not name.strip():
            return
        profile = self.store.create_game(name.strip())
        self._reload_list(select_id=profile.id)

    def _on_delete_game(self) -> None:
        if not self._viewing_id:
            return
        g = self.store.get_game(self._viewing_id)
        if not g:
            return
        ans = QMessageBox.question(
            self,
            "确认删除",
            f"确定删除《{g.name}》的独立记忆区与所有历史时间线吗？",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if not self.store.delete_game(self._viewing_id):
            QMessageBox.information(self, "提示", "至少需要保留 1 个游戏档案。")
            return
        remaining = self.store.list_games()
        next_id = remaining[0].id
        if self.current_game_id == self._viewing_id:
            self.current_game_id = next_id
            self.game_selected.emit(next_id)
        self._reload_list(select_id=next_id)

    def _on_clear_events(self) -> None:
        if not self._viewing_id:
            return
        ans = QMessageBox.question(
            self,
            "确认清空",
            "清空本作的历史时间线记录（保留长期记忆摘要与划区设置）？",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.store.clear_events(self._viewing_id)
        if self._viewing_id == self.director.current_game_id:
            self.director.switch_game(self._viewing_id)
        self._reload_list(select_id=self._viewing_id)

    def _on_ai_summarize(self) -> None:
        if not self._viewing_id:
            return
        self._save_current()
        target_id = self._viewing_id
        self.btn_summarize.setEnabled(False)
        self.btn_summarize.setText("正在提炼中…")

        def _worker() -> None:
            try:
                old_id = self.director.current_game_id
                if target_id != old_id:
                    self.director.switch_game(target_id)
                summary = self.director.summarize_current_game()
                if target_id != old_id:
                    self.director.switch_game(old_id)
                self._sig_summary_done.emit(summary, "")
            except Exception as exc:
                self._sig_summary_done.emit("", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_summary_done(self, summary: str, err: str) -> None:
        self.btn_summarize.setEnabled(True)
        self.btn_summarize.setText("AI 提炼近期剧情")
        if err:
            QMessageBox.warning(self, "提炼失败", err)
            return
        if summary:
            self.ed_summary.setPlainText(summary)
        else:
            QMessageBox.information(self, "提示", "这部游戏还没有足够的对话记录可供提炼。")

    def _switch_and_close(self) -> None:
        if not self._save_current() or not self._viewing_id:
            return
        self.current_game_id = self._viewing_id
        self.game_selected.emit(self._viewing_id)
        self.accept()
