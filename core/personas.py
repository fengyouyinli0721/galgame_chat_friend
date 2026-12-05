"""AI 搭子人设（角色卡）加载、保存与热更新管理。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import re
from typing import Iterable

import yaml

from .config import PERSONAS_DIR

SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_\-]+")


@dataclass
class Persona:
    id: str
    name: str
    tag: str = "搭子"
    color: str = "#FF8FB1"
    enabled_by_default: bool = False
    persona: str = ""
    reaction_style: str = "自动评论游戏台词时每次 1~2 句，简短有活人感（一般不超过 35 字）。"
    chat_style: str = "当用户主动找你聊天或讨论剧情时，自然接茬，回复 2~4 句。"
    # 绑定的 DSH 记忆库 ID（如 daily / roleplay / coding / 自定义 vault id）
    dsh_memory_vault: str = ""
    # 从 DSH 导入后可由用户自由编辑的独立记忆文本（留空则动态读取绑定库）
    custom_memory: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict, fallback_id: str = "persona") -> "Persona":
        pid = str(data.get("id") or fallback_id).strip() or fallback_id
        return cls(
            id=pid,
            name=str(data.get("name") or pid).strip(),
            tag=str(data.get("tag") or "搭子").strip(),
            color=str(data.get("color") or "#FF8FB1").strip(),
            enabled_by_default=bool(data.get("enabled_by_default", False)),
            persona=str(data.get("persona") or "").strip(),
            reaction_style=str(
                data.get("reaction_style")
                or "自动评论游戏台词时每次 1~2 句，简短有活人感（一般不超过 35 字）。"
            ).strip(),
            chat_style=str(
                data.get("chat_style")
                or "当用户主动找你聊天或讨论剧情时，自然接茬，回复 2~4 句。"
            ).strip(),
            dsh_memory_vault=str(data.get("dsh_memory_vault") or "").strip(),
            custom_memory=str(data.get("custom_memory") or "").strip(),
        )


def slugify_persona_id(raw: str) -> str:
    cleaned = SAFE_ID_RE.sub("_", (raw or "").strip().lower()).strip("_")
    return cleaned or "custom_friend"


class PersonaStore:
    """管理 personas/*.yaml 角色卡，支持热加载与实时保存。"""

    def __init__(self, personas_dir: Path | None = None) -> None:
        self.dir = personas_dir or PERSONAS_DIR
        self.dir.mkdir(parents=True, exist_ok=True)
        self._personas: dict[str, Persona] = {}
        self.reload()

    def reload(self) -> list[Persona]:
        loaded: dict[str, Persona] = {}
        for path in sorted(self.dir.glob("*.yaml")):
            try:
                raw = yaml.safe_load(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    continue
                p = Persona.from_dict(raw, fallback_id=path.stem)
                loaded[p.id] = p
            except Exception:
                continue
        if not loaded:
            default_p = Persona(
                id="ah_tian",
                name="阿甜",
                tag="专属搭子",
                color="#FF8FB1",
                enabled_by_default=True,
                persona="你是陪用户推 Galgame 的亲密搭子，温柔带点小毒舌，说话简短有活人感。",
            )
            loaded[default_p.id] = default_p
            self._write_persona_file(default_p)
        self._personas = loaded
        return self.list_all()

    def list_all(self) -> list[Persona]:
        return list(self._personas.values())

    def get(self, persona_id: str) -> Persona | None:
        return self._personas.get(persona_id)

    def find_by_name_or_id(self, token: str) -> Persona | None:
        key = (token or "").strip().lower()
        if not key:
            return None
        for p in self._personas.values():
            if p.id.lower() == key or p.name.lower() == key:
                return p
        return None

    def get_active(self, active_ids: Iterable[str]) -> list[Persona]:
        selected: list[Persona] = []
        seen: set[str] = set()
        for pid in active_ids or []:
            if pid in self._personas and pid not in seen:
                selected.append(self._personas[pid])
                seen.add(pid)
        if not selected:
            # 兜底：保证至少有 1 个默认搭子在线
            defaults = [p for p in self._personas.values() if p.enabled_by_default]
            first = defaults[0] if defaults else next(iter(self._personas.values()))
            selected.append(first)
        return selected

    def save(self, persona: Persona) -> Persona:
        persona.id = slugify_persona_id(persona.id or persona.name)
        self._personas[persona.id] = persona
        self._write_persona_file(persona)
        return persona

    def delete(self, persona_id: str) -> bool:
        if persona_id not in self._personas or len(self._personas) <= 1:
            return False
        del self._personas[persona_id]
        path = self.dir / f"{persona_id}.yaml"
        if path.exists():
            path.unlink()
        return True

    def _write_persona_file(self, persona: Persona) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / f"{persona.id}.yaml"
        text = yaml.safe_dump(
            persona.to_dict(),
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
        )
        path.write_text(text, encoding="utf-8")
