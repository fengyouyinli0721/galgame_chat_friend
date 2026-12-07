"""核心编排层：可选人数（默认 1 人）+ 双向对话路由 + 防打断节流 + 防剧透。"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import re
import time
from typing import Callable

from .content_guard import (
    VALID_NSFW_MODES,
    build_avoidance_line,
    is_nsfw_line,
    is_safety_block_error,
)
from .dsh_memory import DshMemoryBridge
from .game_memory import GameMemoryStore, GameProfile
from .llm_client import LLMError, OpenAICompatClient, parse_json_payload
from .personas import Persona, PersonaStore

MENTION_RE = re.compile(r"^@([^\s@:：]+)\s*(.*)$", re.DOTALL)
HIGH_ENERGY_RE = re.compile(r"[！!？?]{2,}|喜欢你|告白|杀了|背叛|真相|死了|分手|结婚|骗我")


@dataclass
class ChatReply:
    persona_id: str
    persona_name: str
    tag: str
    color: str
    text: str
    delay_ms: int = 0


@dataclass
class TimelineEvent:
    kind: str  # "game" | "user" | "ai"
    speaker: str
    text: str
    target: str = ""
    timestamp: float = 0.0


class ChatDirector:
    """统一管理游戏剧情流、玩家主动对话与 AI 搭子响应。"""

    def __init__(
        self,
        llm_client: OpenAICompatClient,
        persona_store: PersonaStore,
        memory_bridge: DshMemoryBridge,
        game_memory: GameMemoryStore | None = None,
        current_game_id: str = "default_game",
        active_persona_ids: list[str] | None = None,
        buffer_lines: int = 3,
        max_wait_sec: float = 10.0,
        chat_cooldown_sec: float = 12.0,
        anti_spoiler: bool = True,
        nsfw_mode: str = "mute",
        max_memory_items: int = 12,
    ) -> None:
        self.llm = llm_client
        self.persona_store = persona_store
        self.memory_bridge = memory_bridge
        self.game_memory = game_memory

        self.active_persona_ids: list[str] = list(active_persona_ids or ["ah_tian"])
        self.buffer_lines = max(1, int(buffer_lines))
        self.max_wait_sec = max(2.0, float(max_wait_sec))
        self.chat_cooldown_sec = max(0.0, float(chat_cooldown_sec))
        self.anti_spoiler = bool(anti_spoiler)
        self.nsfw_mode = nsfw_mode if nsfw_mode in VALID_NSFW_MODES else "mute"
        self.max_memory_items = max(1, int(max_memory_items))

        self.current_game_id: str = current_game_id or "default_game"
        self.timeline: deque[TimelineEvent] = deque(maxlen=40)
        self._pending_game_lines: list[str] = []
        self._last_auto_trigger_at: float = 0.0
        self._last_user_chat_at: float = 0.0
        self._in_nsfw_scene: bool = False
        self._nsfw_quiet_normal_count: int = 0

        if self.game_memory is not None:
            self.switch_game(self.current_game_id)

    def switch_game(self, game_id: str) -> GameProfile | None:
        """切换到指定游戏的独立记忆区：清空内存缓冲并载入该游戏专属历史时间线，绝不串戏。"""
        gid = (game_id or "").strip() or "default_game"
        self.current_game_id = gid
        self.timeline.clear()
        self._pending_game_lines.clear()
        self._last_auto_trigger_at = 0.0
        self._last_user_chat_at = 0.0
        self._in_nsfw_scene = False
        self._nsfw_quiet_normal_count = 0

        if self.game_memory is None:
            return None

        profile = self.game_memory.ensure_game(gid)
        recent = self.game_memory.get_recent_events(gid, limit=40)
        for ev in recent:
            self.timeline.append(
                TimelineEvent(
                    kind=ev.kind,
                    speaker=ev.speaker,
                    text=ev.text,
                    target=ev.target,
                    timestamp=ev.created_at,
                )
            )
        return profile

    def _append_timeline(self, event: TimelineEvent) -> None:
        self.timeline.append(event)
        if self.game_memory is not None:
            self.game_memory.append_event(
                game_id=self.current_game_id,
                kind=event.kind,
                speaker=event.speaker,
                text=event.text,
                target=event.target,
            )

    def summarize_current_game(self) -> str:
        """调用 LLM 将当前游戏的近期剧情与玩家观点提炼沉淀到本作专属长期记忆区。"""
        if self.game_memory is None:
            return ""
        profile = self.game_memory.ensure_game(self.current_game_id)
        recent = self.game_memory.get_recent_events(self.current_game_id, limit=50)
        if not recent:
            return profile.summary

        lines: list[str] = []
        for ev in recent:
            if ev.kind == "game":
                lines.append(f"[游戏台词] {ev.text}")
            elif ev.kind == "user":
                lines.append(f"[玩家] {ev.text}")
            else:
                lines.append(f"[{ev.speaker}] {ev.text}")

        existing = profile.summary.strip() or "（暂无历史摘要）"
        messages = [
            {
                "role": "system",
                "content": (
                    "你是 Galgame 剧情记忆整理助手。请根据【已有剧情记忆】和【最新记录】，"
                    "合并提炼出一份简洁清晰、按要点排列的中文长期记忆（200~350字以内），"
                    "包含：1) 已推进的关键剧情节点；2) 主要登场角色印象与关系；"
                    "3) 未解伏笔与玩家的猜测/Flag。严禁剧透记录之外的任何原作信息。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"【游戏档案】《{profile.name}》\n\n"
                    f"【已有剧情记忆】\n{existing}\n\n"
                    f"【最新时间线记录】\n" + "\n".join(lines)
                ),
            },
        ]
        new_summary = self.llm.chat_completion(messages).strip()
        if new_summary:
            self.game_memory.update_game(self.current_game_id, summary=new_summary)
        return new_summary

    def get_active_personas(self) -> list[Persona]:
        return self.persona_store.get_active(self.active_persona_ids)

    def set_active_persona_ids(self, ids: list[str]) -> list[Persona]:
        self.active_persona_ids = list(ids)
        return self.get_active_personas()

    def record_game_line(self, text: str, now: float | None = None) -> list[ChatReply]:
        """接收一条游戏台词；先做 R18 策略判断，再按节流与对话保护期决定是否触发 AI 自动吐槽。"""
        cleaned = (text or "").strip()
        if not cleaned:
            return []
        ts = time.monotonic() if now is None else now

        # R18 / 成人剧情本地处理（mute 静默回避 / sanitize 脱敏占位 / off 不拦截）
        if self.nsfw_mode != "off" and is_nsfw_line(cleaned):
            self._nsfw_quiet_normal_count = 0
            first_enter = not self._in_nsfw_scene
            self._in_nsfw_scene = True
            self._pending_game_lines.clear()
            if first_enter:
                if self.nsfw_mode == "sanitize":
                    self._append_timeline(
                        TimelineEvent(
                            kind="game",
                            speaker="游戏",
                            text="（角色之间进入亲密互动片段，原文已本地脱敏省略）",
                            timestamp=ts,
                        )
                    )
                active = self.get_active_personas()
                lead = active[0]
                return [
                    ChatReply(
                        persona_id=lead.id,
                        persona_name=lead.name,
                        tag=lead.tag,
                        color=lead.color,
                        text=build_avoidance_line(lead.name, self.nsfw_mode),
                        delay_ms=0,
                    )
                ]
            return []

        if self._in_nsfw_scene:
            # 连续出现 2 句正常台词后视为已离开 R18 片段，恢复正常陪玩
            self._nsfw_quiet_normal_count += 1
            if self._nsfw_quiet_normal_count < 2:
                return []
            self._in_nsfw_scene = False
            self._nsfw_quiet_normal_count = 0

        self._append_timeline(TimelineEvent(kind="game", speaker="游戏", text=cleaned, timestamp=ts))
        self._pending_game_lines.append(cleaned)

        # 对话保护期内（玩家刚和 AI 聊过），先攒着不抢话
        if self._last_user_chat_at > 0 and (ts - self._last_user_chat_at) < self.chat_cooldown_sec:
            return []

        is_high_energy = bool(HIGH_ENERGY_RE.search(cleaned))
        enough_lines = len(self._pending_game_lines) >= self.buffer_lines
        waited_long = (
            self._last_auto_trigger_at > 0
            and (ts - self._last_auto_trigger_at) >= self.max_wait_sec
            and len(self._pending_game_lines) >= 1
        )

        if is_high_energy or enough_lines or waited_long:
            return self.flush_game_reaction(now=ts)
        return []

    def flush_game_reaction(self, now: float | None = None) -> list[ChatReply]:
        if not self._pending_game_lines:
            return []
        ts = time.monotonic() if now is None else now
        recent_batch = list(self._pending_game_lines)
        self._pending_game_lines.clear()
        self._last_auto_trigger_at = ts

        personas = self.get_active_personas()
        messages = self._build_messages(
            personas=personas,
            mode="reaction",
            focus_lines=recent_batch,
        )
        try:
            raw = self.llm.chat_completion(messages)
        except LLMError as exc:
            if is_safety_block_error(str(exc)):
                lead = personas[0]
                return [
                    ChatReply(
                        persona_id=lead.id,
                        persona_name=lead.name,
                        tag=lead.tag,
                        color=lead.color,
                        text=f"（{lead.name}红着脸别过头）这段画面太刺激被系统屏蔽啦，我先回避一下～",
                        delay_ms=0,
                    )
                ]
            raise
        replies = self._parse_replies(raw, personas)
        for rep in replies:
            self._append_timeline(
                TimelineEvent(kind="ai", speaker=rep.persona_name, text=rep.text, timestamp=ts)
            )
        return replies

    def resolve_user_target(
        self,
        user_text: str,
        selected_target_id: str | None = None,
    ) -> tuple[list[Persona], str]:
        """解析玩家发言目标：支持 @角色名 优先，否则按界面选中的目标，否则按当前启用人设。"""
        text = (user_text or "").strip()
        active = self.get_active_personas()

        # 1) 检查 @角色名 前缀
        match = MENTION_RE.match(text)
        if match:
            token, body = match.group(1), match.group(2).strip()
            target = self.persona_store.find_by_name_or_id(token)
            if target is not None:
                return [target], body or text

        # 2) 界面明确指定了某一个 AI
        if selected_target_id and selected_target_id != "__all__":
            target = self.persona_store.get(selected_target_id)
            if target is not None:
                return [target], text

        # 3) 默认返回当前所有激活的 AI（1 人模式下就是那个唯一搭子）
        return active, text

    def handle_user_chat(
        self,
        user_text: str,
        selected_target_id: str | None = None,
        now: float | None = None,
    ) -> list[ChatReply]:
        """玩家主动发起对话：最高优先级、立刻请求对应 AI 并刷新对话保护期。"""
        raw_text = (user_text or "").strip()
        if not raw_text:
            return []
        ts = time.monotonic() if now is None else now
        self._last_user_chat_at = ts

        targets, clean_body = self.resolve_user_target(raw_text, selected_target_id)
        target_label = targets[0].name if len(targets) == 1 else "全员"
        self._append_timeline(
            TimelineEvent(
                kind="user",
                speaker="你",
                text=clean_body,
                target=target_label,
                timestamp=ts,
            )
        )

        messages = self._build_messages(
            personas=targets,
            mode="chat",
            user_message=clean_body,
        )
        raw = self.llm.chat_completion(messages)
        replies = self._parse_replies(raw, targets)
        for rep in replies:
            self._append_timeline(
                TimelineEvent(kind="ai", speaker=rep.persona_name, text=rep.text, timestamp=ts)
            )
        return replies

    def _resolve_persona_memory(self, persona: Persona) -> str:
        # 优先使用用户可编辑的独立记忆文本；否则动态读取绑定的 DSH 记忆库
        if persona.custom_memory.strip():
            return persona.custom_memory.strip()
        if persona.dsh_memory_vault.strip():
            return self.memory_bridge.format_vault_as_prompt_text(
                persona.dsh_memory_vault.strip(),
                max_items=self.max_memory_items,
            )
        return ""

    def _build_messages(
        self,
        personas: list[Persona],
        mode: str,
        focus_lines: list[str] | None = None,
        user_message: str = "",
    ) -> list[dict[str, str]]:
        is_single = len(personas) == 1
        anti_spoiler_rule = (
            "【绝对防剧透铁律】你只能基于下面已出现的游戏台词进行吐槽、感叹或合理猜测。"
            "严禁引用你训练数据中关于任何 Galgame 原作的后续剧情、真凶或结局，绝不提前剧透！"
            if self.anti_spoiler
            else ""
        )

        game_mem_text = (
            self.game_memory.format_game_memory_block(self.current_game_id)
            if self.game_memory is not None
            else ""
        )
        game_mem_section = f"\n【当前游戏独立记忆区（与其他游戏完全隔离）】\n{game_mem_text}\n" if game_mem_text else ""

        if is_single:
            p = personas[0]
            mem_text = self._resolve_persona_memory(p)
            mem_section = f"\n【你对玩家的已有记忆（来自 DSH / 自定义）】\n{mem_text}\n" if mem_text else ""
            style_rule = p.reaction_style if mode == "reaction" else p.chat_style
            system_prompt = (
                f"你现在扮演用户的 Galgame 陪玩搭子「{p.name}」（标签：{p.tag}）。\n"
                f"【人设】\n{p.persona}\n"
                f"{mem_section}"
                f"{game_mem_section}"
                f"【回复要求】\n{style_rule}\n"
                f"{anti_spoiler_rule}\n"
                "直接输出你要发在悬浮留言窗里的自然口语回复文本，不要加角色名前缀，不要使用 Markdown 标题。"
            )
        else:
            persona_blocks: list[str] = []
            for p in personas:
                mem_text = self._resolve_persona_memory(p)
                mem_hint = f"\n  已知玩家记忆：\n  {mem_text.replace(chr(10), chr(10) + '  ')}" if mem_text else ""
                style_rule = p.reaction_style if mode == "reaction" else p.chat_style
                persona_blocks.append(
                    f"- id={p.id}, 昵称={p.name}（{p.tag}）：{p.persona.replace(chr(10), ' ')} "
                    f"风格要求：{style_rule}{mem_hint}"
                )
            system_prompt = (
                "你是一个 Galgame 陪玩小群的导演，需要以以下多位性格迥异的搭子身份发表简短留言，"
                "可以互相接梗或各抒己见：\n"
                + "\n".join(persona_blocks)
                + f"{game_mem_section}"
                + f"\n{anti_spoiler_rule}\n"
                "请严格输出 JSON 数组，每个元素格式为："
                '{"id": "角色id", "text": "留言内容", "delay_ms": 0}。'
                "delay_ms 可设为 0、900、1800 营造错峰发言感。不要输出 JSON 以外的解释文字。"
            )

        # 拼接时间线上下文
        history_lines: list[str] = []
        for ev in list(self.timeline)[-24:]:
            if ev.kind == "game":
                history_lines.append(f"[游戏台词] {ev.text}")
            elif ev.kind == "user":
                to_part = f"（对 {ev.target}）" if ev.target else ""
                history_lines.append(f"[玩家{to_part}] {ev.text}")
            else:
                history_lines.append(f"[{ev.speaker}] {ev.text}")

        timeline_block = "\n".join(history_lines) if history_lines else "（暂无游戏台词，当前为自由聊天）"

        if mode == "reaction":
            latest_block = "\n".join(f"- {line}" for line in (focus_lines or []))
            user_prompt = (
                f"【近期时间线】\n{timeline_block}\n\n"
                f"【刚刚出现的新台词】\n{latest_block}\n\n"
                "请以陪玩搭子身份给出简短自然的留言反馈。"
            )
        else:
            user_prompt = (
                f"【近期时间线】\n{timeline_block}\n\n"
                f"【玩家刚刚对你说】\n{user_message}\n\n"
                "请直接回应玩家的话。"
            )

        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    def _parse_replies(self, raw_text: str, personas: list[Persona]) -> list[ChatReply]:
        if not personas:
            return []

        # 单人模式：直接输出自然文本（也容错解析 JSON）
        if len(personas) == 1:
            p = personas[0]
            cleaned = (raw_text or "").strip()
            parsed = parse_json_payload(cleaned)
            if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                cleaned = str(parsed[0].get("text") or cleaned).strip()
            elif isinstance(parsed, dict) and parsed.get("text"):
                cleaned = str(parsed["text"]).strip()
            if not cleaned:
                return []
            return [
                ChatReply(
                    persona_id=p.id,
                    persona_name=p.name,
                    tag=p.tag,
                    color=p.color,
                    text=cleaned,
                    delay_ms=0,
                )
            ]

        # 多人模式：解析 JSON 数组
        parsed = parse_json_payload(raw_text)
        by_id = {p.id: p for p in personas}
        by_name = {p.name: p for p in personas}
        replies: list[ChatReply] = []

        if isinstance(parsed, list):
            for idx, item in enumerate(parsed):
                if not isinstance(item, dict):
                    continue
                text = str(item.get("text") or "").strip()
                if not text:
                    continue
                pid = str(item.get("id") or "").strip()
                pname = str(item.get("name") or "").strip()
                persona = by_id.get(pid) or by_name.get(pname) or personas[idx % len(personas)]
                delay = int(item.get("delay_ms") or (idx * 900))
                replies.append(
                    ChatReply(
                        persona_id=persona.id,
                        persona_name=persona.name,
                        tag=persona.tag,
                        color=persona.color,
                        text=text,
                        delay_ms=max(0, min(delay, 6000)),
                    )
                )

        if not replies and (raw_text or "").strip():
            first = personas[0]
            replies.append(
                ChatReply(
                    persona_id=first.id,
                    persona_name=first.name,
                    tag=first.tag,
                    color=first.color,
                    text=raw_text.strip(),
                    delay_ms=0,
                )
            )
        return replies
