"""人设工坊与 DSH 记忆导入弹窗 + LLM 基础设置弹窗。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.config import ConfigManager
from core.dsh_memory import DshMemoryBridge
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
    """LLM 接口、DSH 记忆目录与捕获/节流设置弹窗。"""

    def __init__(self, config: ConfigManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("连接与陪玩设置")
        self.resize(500, 420)
        self.config = config
        self._build_ui()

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

        self.ed_dsh_dir = QLineEdit(str(self.config.get("dsh_memory", "data_dir", default="")))
        self.ed_dsh_dir.setPlaceholderText("留空自动探测 ~/.dsh/gemini-memory")

        form.addRow("API Base URL：", self.ed_base_url)
        form.addRow("API Key：", self.ed_api_key)
        form.addRow("模型名：", self.ed_model)
        form.addRow("温度：", self.sp_temp)
        form.addRow("捕获模式：", self.cmb_capture_mode)
        form.addRow("攒几句自动吐槽：", self.sp_buffer_lines)
        form.addRow("聊天保护期(秒)：", self.sp_cooldown)
        form.addRow("", self.chk_anti_spoiler)
        form.addRow("DSH 记忆目录：", self.ed_dsh_dir)

        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_save(self) -> None:
        self.config.set("llm", "base_url", value=self.ed_base_url.text().strip())
        self.config.set("llm", "api_key", value=self.ed_api_key.text().strip())
        self.config.set("llm", "model", value=self.ed_model.text().strip())
        self.config.set("llm", "temperature", value=self.sp_temp.value())
        self.config.set("capture", "mode", value=self.cmb_capture_mode.currentData())
        self.config.set("director", "buffer_lines", value=self.sp_buffer_lines.value())
        self.config.set("director", "chat_cooldown_sec", value=self.sp_cooldown.value())
        self.config.set("director", "anti_spoiler", value=self.chk_anti_spoiler.isChecked())
        self.config.set("dsh_memory", "data_dir", value=self.ed_dsh_dir.text().strip())
        self.config.save()
        self.accept()
