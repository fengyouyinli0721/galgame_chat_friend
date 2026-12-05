"""galgame_chat_friend 启动入口。"""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from core.config import ConfigManager
from core.director import ChatDirector
from core.dsh_memory import DshMemoryBridge
from core.llm_client import OpenAICompatClient
from core.personas import PersonaStore
from ui.overlay_window import CompanionOverlayWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    config = ConfigManager()
    persona_store = PersonaStore()
    memory_bridge = DshMemoryBridge(
        override_dir=str(config.get("dsh_memory", "data_dir", default=""))
    )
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
        active_persona_ids=list(config.get("active_personas", default=["ah_tian"])),
        buffer_lines=int(config.get("director", "buffer_lines", default=3)),
        max_wait_sec=float(config.get("director", "max_wait_sec", default=10)),
        chat_cooldown_sec=float(config.get("director", "chat_cooldown_sec", default=12)),
        anti_spoiler=bool(config.get("director", "anti_spoiler", default=True)),
        max_memory_items=int(config.get("dsh_memory", "max_items_per_persona", default=12)),
    )

    win = CompanionOverlayWindow(
        config=config,
        persona_store=persona_store,
        memory_bridge=memory_bridge,
        director=director,
    )
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
