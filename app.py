"""galgame_chat_friend 启动入口（带即时启动过渡动画窗，绝不让用户干等）。"""
from __future__ import annotations

import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from ui.widgets import SplashOverlay


def main() -> int:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    # 双击瞬间立即弹出半透明启动过渡窗，告知用户程序已响应
    splash = SplashOverlay()
    splash.show_centered()
    app.processEvents()

    holder: dict[str, object] = {}

    def _step_load_core() -> None:
        splash.set_status("正在载入人设卡与 DSH 记忆库…")
        app.processEvents()

        from core.config import ConfigManager
        from core.director import ChatDirector
        from core.dsh_memory import DshMemoryBridge
        from core.game_memory import GameMemoryStore
        from core.llm_client import OpenAICompatClient
        from core.personas import PersonaStore
        from ui.overlay_window import CompanionOverlayWindow

        config = ConfigManager()
        persona_store = PersonaStore()
        memory_bridge = DshMemoryBridge(
            override_dir=str(config.get("dsh_memory", "data_dir", default=""))
        )
        game_memory = GameMemoryStore()
        current_game_id = str(config.get("current_game", default="default_game") or "default_game")
        game_memory.ensure_game(current_game_id)

        llm_client = OpenAICompatClient(
            base_url=str(config.get("llm", "base_url", default="https://api.openai.com/v1")),
            api_key=str(config.get("llm", "api_key", default="")),
            model=str(config.get("llm", "model", default="gemini-2.5-flash")),
            temperature=float(config.get("llm", "temperature", default=0.85)),
            max_tokens=int(config.get("llm", "max_tokens", default=512)),
            timeout_sec=float(config.get("llm", "timeout_sec", default=30)),
        )
        director = ChatDirector(
            llm_client=llm_client,
            persona_store=persona_store,
            memory_bridge=memory_bridge,
            game_memory=game_memory,
            current_game_id=current_game_id,
            active_persona_ids=list(config.get("active_personas", default=["ah_tian"])),
            buffer_lines=int(config.get("director", "buffer_lines", default=3)),
            max_wait_sec=float(config.get("director", "max_wait_sec", default=10)),
            chat_cooldown_sec=float(config.get("director", "chat_cooldown_sec", default=12)),
            anti_spoiler=bool(config.get("director", "anti_spoiler", default=True)),
            nsfw_mode=str(config.get("director", "nsfw_mode", default="mute")),
            max_memory_items=int(config.get("dsh_memory", "max_items_per_persona", default=12)),
        )

        splash.set_status("准备就绪，正在展开透明留言窗…")
        app.processEvents()

        win = CompanionOverlayWindow(
            config=config,
            persona_store=persona_store,
            memory_bridge=memory_bridge,
            game_memory=game_memory,
            director=director,
        )
        holder["win"] = win

        def _reveal() -> None:
            splash.fade_out_and_close()
            win.show_animated()

        QTimer.singleShot(260, _reveal)

    QTimer.singleShot(80, _step_load_core)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
