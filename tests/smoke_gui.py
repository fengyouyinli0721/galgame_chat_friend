"""GUI 冒烟测试：离屏构造主窗与设置窗，验证迷你模式与多渠道设置不崩。"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.config import ConfigManager  # noqa: E402
from core.director import ChatDirector  # noqa: E402
from core.dsh_memory import DshMemoryBridge  # noqa: E402
from core.game_memory import GameMemoryStore  # noqa: E402
from core.llm_client import build_llm_client  # noqa: E402
from core.personas import PersonaStore  # noqa: E402
from ui.dialogs import SettingsDialog  # noqa: E402
from ui.overlay_window import CompanionOverlayWindow  # noqa: E402


def main() -> int:
    app = QApplication([])
    tmp = Path(tempfile.mkdtemp(prefix="gcf_smoke_"))
    cfg_path = tmp / "config.yaml"
    cfg_path.write_text(
        "llm:\n"
        "  name: 主渠道\n"
        "  base_url: https://a.example/v1\n"
        "  api_key: k1\n"
        "  model: m1\n"
        "  providers:\n"
        "    - name: 备用B\n"
        "      base_url: https://b.example/v1\n"
        "      api_key: k2\n"
        "      model: m2\n"
        "      enabled: true\n"
        "active_personas: [ah_tian]\n"
        "window:\n"
        "  auto_compact: true\n",
        encoding="utf-8",
    )
    config = ConfigManager(cfg_path)
    persona_store = PersonaStore()
    bridge = DshMemoryBridge(override_dir=str(tmp / "mem"))
    mem = GameMemoryStore(tmp / "game.db")
    mem.ensure_game("smoke_game")
    llm = build_llm_client(config.get("llm", default={}))
    director = ChatDirector(
        llm_client=llm,
        persona_store=persona_store,
        memory_bridge=bridge,
        game_memory=mem,
        current_game_id="smoke_game",
        active_persona_ids=["ah_tian"],
    )

    win = CompanionOverlayWindow(
        config=config,
        persona_store=persona_store,
        memory_bridge=bridge,
        game_memory=mem,
        director=director,
    )
    win.show()
    app.processEvents()
    assert not win._compact, "初始不应是迷你模式"

    before = win.geometry()
    win._maybe_auto_compact()
    app.processEvents()
    assert win._compact, "auto_compact 开启时应进入迷你模式"
    assert abs(win.height() - 196) <= 2, f"迷你窗高度异常: {win.height()}"
    assert not win.btn_capture.isVisible(), "迷你模式应隐藏顶栏按钮"
    assert win.ed_input.isVisible(), "迷你模式必须保留输入框"
    assert win.scroll_area.isVisible(), "迷你模式必须保留留言区"

    win.exit_compact_mode(reason="windows_key")
    app.processEvents()
    assert not win._compact, "按 Win 应展开"
    assert win.btn_capture.isVisible(), "展开后顶栏按钮应恢复"
    assert win.geometry().width() == before.width(), "展开后应恢复原尺寸"

    # 设置窗：多渠道表格读取与收集
    dlg = SettingsDialog(config, parent=win)
    assert dlg.tbl_providers.rowCount() == 1, f"备用渠道行数异常: {dlg.tbl_providers.rowCount()}"
    dlg._add_provider_row({"name": "备用C", "base_url": "https://c.example/v1", "model": "m3", "api_key": "k3"})
    rows = dlg._collect_providers()
    assert [r["name"] for r in rows] == ["备用B", "备用C"], rows
    dlg._on_save()
    saved = config.get("llm", "providers", default=[])
    assert len(saved) == 2, saved
    assert config.get("window", "auto_compact") is True

    # 保存后路由客户端应按新配置重建
    llm.update_from_config(config.get("llm", default={}))
    assert len(llm.providers) == 3, [p.name for p in llm.providers]
    assert "共 3 条渠道" in llm.describe(), llm.describe()

    win._quit_app()
    print("SMOKE OK", llm.describe())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
