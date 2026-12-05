"""DSH (dsh-gemini-memory) 记忆区探测、读取与按角色导入桥接器。

兼容 dsh-gemini-memory v2.0 物理目录结构：
  <DSH_HOME>/gemini-memory/
    ├── vaults.json
    └── vaults/<vaultId>/memories.json
以及旧版单文件：
  <DSH_HOME>/gemini-memory/memories.json
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any


CATEGORY_LABELS = {
    "identity": "称呼与身份",
    "promise": "约定与默契",
    "preference": "喜好与雷区",
    "emotion": "情绪与近况",
    "moment": "共同经历与小梗",
    "life": "背景与日常",
}


@dataclass
class DshVaultInfo:
    id: str
    name: str
    icon: str = "🧠"
    description: str = ""
    memory_count: int = 0


def resolve_dsh_memory_dir(override_dir: str = "") -> Path:
    if override_dir and override_dir.strip():
        return Path(override_dir.strip()).expanduser()
    dsh_home = os.environ.get("DSH_HOME")
    if dsh_home:
        return Path(dsh_home).expanduser() / "gemini-memory"
    return Path.home() / ".dsh" / "gemini-memory"


def _safe_read_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            return default
        return json.loads(text)
    except Exception:
        return default


def _extract_memory_list(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if isinstance(raw, dict):
        for key in ("memories", "items", "data"):
            val = raw.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
    return []


class DshMemoryBridge:
    """只读访问 DSH 记忆库，支持列出记忆库与格式化导出供指定 AI 使用。"""

    def __init__(self, override_dir: str = "") -> None:
        self.data_dir = resolve_dsh_memory_dir(override_dir)

    def set_data_dir(self, override_dir: str = "") -> None:
        self.data_dir = resolve_dsh_memory_dir(override_dir)

    def exists(self) -> bool:
        return self.data_dir.exists()

    def list_vaults(self) -> list[DshVaultInfo]:
        vaults_file = self.data_dir / "vaults.json"
        vaults_root = self.data_dir / "vaults"
        found: dict[str, DshVaultInfo] = {}

        raw_vaults = _safe_read_json(vaults_file, None)
        vault_entries: list[dict[str, Any]] = []
        if isinstance(raw_vaults, list):
            vault_entries = [v for v in raw_vaults if isinstance(v, dict)]
        elif isinstance(raw_vaults, dict) and isinstance(raw_vaults.get("vaults"), list):
            vault_entries = [v for v in raw_vaults["vaults"] if isinstance(v, dict)]

        for entry in vault_entries:
            vid = str(entry.get("id") or "").strip()
            if not vid or vid == "__none__":
                continue
            mems = self.load_vault_memories(vid)
            found[vid] = DshVaultInfo(
                id=vid,
                name=str(entry.get("name") or vid),
                icon=str(entry.get("icon") or "🧠"),
                description=str(entry.get("description") or ""),
                memory_count=len(mems),
            )

        # 兜底扫描 vaults/ 子目录（防止未写入 vaults.json 的自定义库漏掉）
        if vaults_root.exists():
            for child in sorted(vaults_root.iterdir()):
                if not child.is_dir():
                    continue
                vid = child.name
                if vid in found or vid == "__none__":
                    continue
                mem_file = child / "memories.json"
                if mem_file.exists():
                    mems = self.load_vault_memories(vid)
                    found[vid] = DshVaultInfo(
                        id=vid,
                        name=vid,
                        icon="📁",
                        description="自动发现的 DSH 记忆库",
                        memory_count=len(mems),
                    )

        # 兼容旧版单文件 memories.json
        legacy_file = self.data_dir / "memories.json"
        if not found and legacy_file.exists():
            mems = _extract_memory_list(_safe_read_json(legacy_file, []))
            found["legacy"] = DshVaultInfo(
                id="legacy",
                name="默认记忆库 (legacy)",
                icon="🧠",
                description="旧版单文件 DSH 记忆库",
                memory_count=len(mems),
            )

        return list(found.values())

    def load_vault_memories(self, vault_id: str) -> list[dict[str, Any]]:
        if not vault_id or vault_id == "__none__":
            return []
        if vault_id == "legacy":
            path = self.data_dir / "memories.json"
        else:
            path = self.data_dir / "vaults" / vault_id / "memories.json"
        return _extract_memory_list(_safe_read_json(path, []))

    def format_vault_as_prompt_text(
        self,
        vault_id: str,
        max_items: int = 12,
    ) -> str:
        """把指定 DSH 记忆库按置顶/重要度排序并格式化为可读 Markdown 片段。"""
        items = self.load_vault_memories(vault_id)
        if not items:
            return ""

        def _sort_key(item: dict[str, Any]) -> tuple[int, float, str]:
            pinned = 1 if item.get("pinned") else 0
            importance = float(item.get("importance") or item.get("weight") or 0.5)
            updated = str(item.get("updatedAt") or item.get("createdAt") or "")
            return (pinned, importance, updated)

        ordered = sorted(items, key=_sort_key, reverse=True)
        lines: list[str] = []
        for item in ordered[: max(1, max_items)]:
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            cat_key = str(item.get("category") or "life")
            cat_label = CATEGORY_LABELS.get(cat_key, cat_key)
            pin_mark = "★ " if item.get("pinned") else ""
            lines.append(f"- {pin_mark}[{cat_label}] {content}")
        return "\n".join(lines)
