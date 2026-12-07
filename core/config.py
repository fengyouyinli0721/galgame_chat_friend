"""配置加载与持久化管理。"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"
EXAMPLE_CONFIG_PATH = PROJECT_ROOT / "config.example.yaml"
PERSONAS_DIR = PROJECT_ROOT / "personas"
DATA_DIR = PROJECT_ROOT / "data"

DEFAULT_CONFIG: dict[str, Any] = {
    "llm": {
        "name": "主渠道",
        "base_url": "https://api.openai.com/v1",
        "api_key": "",
        "model": "gemini-2.5-flash",
        "temperature": 0.85,
        "max_tokens": 512,
        "timeout_sec": 30,
        # 备用渠道：任一条超时/断连/5xx 时自动切换
        "providers": [],
    },
    "active_personas": ["ah_tian"],
    "current_game": "default_game",
    "dsh_memory": {
        "data_dir": "",
        "max_items_per_persona": 12,
    },
    "capture": {
        "mode": "ocr",
        "poll_interval_ms": 300,
        "stable_ms": 500,
        "region": None,
        "ignore_skip": True,
        # 越高越容易把“这一句变了”判定出来（0.2 ~ 3.0）
        "sensitivity": 1.0,
        # 在状态栏实时显示画面变化率，便于排查“为什么没触发”
        "debug": False,
    },
    "director": {
        "buffer_lines": 3,
        "max_wait_sec": 10,
        "chat_cooldown_sec": 12,
        "anti_spoiler": True,
        "nsfw_mode": "mute",
    },
    "window": {
        "x": 1120,
        "y": 120,
        "width": 380,
        "height": 520,
        "opacity": 0.88,
        "font_size": 13,
        "always_on_top": True,
        # 开始捕获后自动收起成迷你透明窗（按 Win 键 / 双击展开）
        "auto_compact": True,
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


class ConfigManager:
    """负责 config.yaml 的安全读写与默认补全。"""

    def __init__(self, config_path: Path | None = None) -> None:
        self.path = config_path or DEFAULT_CONFIG_PATH
        self.data: dict[str, Any] = self.load()

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            if EXAMPLE_CONFIG_PATH.exists():
                self.path.write_text(
                    EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"),
                    encoding="utf-8",
                )
            else:
                self.save_raw(DEFAULT_CONFIG)

        try:
            raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        except Exception:
            raw = {}
        self.data = _deep_merge(DEFAULT_CONFIG, raw if isinstance(raw, dict) else {})
        return self.data

    def save(self) -> None:
        self.save_raw(self.data)

    def save_raw(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = yaml.safe_dump(
            payload,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
        )
        self.path.write_text(text, encoding="utf-8")

    def get(self, *keys: str, default: Any = None) -> Any:
        node: Any = self.data
        for k in keys:
            if not isinstance(node, dict) or k not in node:
                return default
            node = node[k]
        return node

    def set(self, *keys: str, value: Any) -> None:
        if not keys:
            return
        node = self.data
        for k in keys[:-1]:
            if k not in node or not isinstance(node[k], dict):
                node[k] = {}
            node = node[k]
        node[keys[-1]] = value
