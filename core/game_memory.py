"""按游戏强隔离的 SQLite 记忆区存储引擎。

每部 Galgame 拥有完全独立的：
  1. 档案元数据（名称、人工备注/当前推线进度）
  2. 剧情长期摘要 & 伏笔记忆（summary，可由用户编辑或一键 AI 提炼）
  3. 专属对话框划区坐标（capture_region，换游戏自动恢复对应选区）
  4. 独立时间线记录（events 表按 game_id 隔离，重启后不丢失）
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

from .config import DATA_DIR

SAFE_GAME_ID_RE = re.compile(r"[^a-zA-Z0-9_\u4e00-\u9fff\-]+")


@dataclass
class GameProfile:
    id: str
    name: str
    notes: str = ""
    summary: str = ""
    capture_region: list[int] | None = None
    event_count: int = 0
    created_at: float = 0.0
    updated_at: float = 0.0


@dataclass
class StoredEvent:
    id: int
    game_id: str
    kind: str  # "game" | "user" | "ai"
    speaker: str
    text: str
    target: str = ""
    created_at: float = 0.0


def slugify_game_id(name: str) -> str:
    cleaned = SAFE_GAME_ID_RE.sub("_", (name or "").strip()).strip("_")
    return cleaned[:48] or f"game_{int(time.time())}"


class GameMemoryStore:
    """线程安全的按游戏隔离 SQLite 记忆库。"""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or (DATA_DIR / "game_memories.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()
        self.ensure_game("default_game", "默认游戏")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS games (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    capture_region TEXT DEFAULT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    game_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    speaker TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '',
                    text TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    FOREIGN KEY (game_id) REFERENCES games(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_events_game_id_id
                    ON events (game_id, id);
                """
            )

    def _row_to_profile(self, row: sqlite3.Row, event_count: int = 0) -> GameProfile:
        region_raw = row["capture_region"]
        region: list[int] | None = None
        if region_raw:
            try:
                parsed = json.loads(region_raw)
                if isinstance(parsed, list) and len(parsed) == 4:
                    region = [int(v) for v in parsed]
            except Exception:
                region = None
        return GameProfile(
            id=str(row["id"]),
            name=str(row["name"]),
            notes=str(row["notes"] or ""),
            summary=str(row["summary"] or ""),
            capture_region=region,
            event_count=int(event_count),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    def ensure_game(self, game_id: str, name: str | None = None) -> GameProfile:
        gid = (game_id or "").strip() or "default_game"
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM games WHERE id = ?", (gid,)).fetchone()
            if row is not None:
                cnt = conn.execute("SELECT COUNT(*) FROM events WHERE game_id = ?", (gid,)).fetchone()[0]
                return self._row_to_profile(row, cnt)
            display = (name or gid).strip() or gid
            conn.execute(
                """
                INSERT INTO games (id, name, notes, summary, capture_region, created_at, updated_at)
                VALUES (?, ?, '', '', NULL, ?, ?)
                """,
                (gid, display, now, now),
            )
            row = conn.execute("SELECT * FROM games WHERE id = ?", (gid,)).fetchone()
            return self._row_to_profile(row, 0)

    def create_game(self, name: str, notes: str = "", summary: str = "") -> GameProfile:
        display = (name or "").strip()
        if not display:
            raise ValueError("游戏名称不能为空")
        base_id = slugify_game_id(display)
        now = time.time()
        with self._lock, self._connect() as conn:
            gid = base_id
            suffix = 2
            while conn.execute("SELECT 1 FROM games WHERE id = ?", (gid,)).fetchone():
                gid = f"{base_id}_{suffix}"
                suffix += 1
            conn.execute(
                """
                INSERT INTO games (id, name, notes, summary, capture_region, created_at, updated_at)
                VALUES (?, ?, ?, ?, NULL, ?, ?)
                """,
                (gid, display, notes.strip(), summary.strip(), now, now),
            )
            row = conn.execute("SELECT * FROM games WHERE id = ?", (gid,)).fetchone()
            return self._row_to_profile(row, 0)

    def list_games(self) -> list[GameProfile]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT g.*, COUNT(e.id) AS ev_count
                FROM games g
                LEFT JOIN events e ON e.game_id = g.id
                GROUP BY g.id
                ORDER BY g.updated_at DESC, g.created_at ASC
                """
            ).fetchall()
            return [self._row_to_profile(r, r["ev_count"]) for r in rows]

    def get_game(self, game_id: str) -> GameProfile | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
            if row is None:
                return None
            cnt = conn.execute("SELECT COUNT(*) FROM events WHERE game_id = ?", (game_id,)).fetchone()[0]
            return self._row_to_profile(row, cnt)

    def update_game(
        self,
        game_id: str,
        *,
        name: str | None = None,
        notes: str | None = None,
        summary: str | None = None,
        capture_region: Any = ...,
    ) -> GameProfile | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
            if row is None:
                return None
            new_name = row["name"] if name is None else (name.strip() or row["name"])
            new_notes = row["notes"] if notes is None else notes.strip()
            new_summary = row["summary"] if summary is None else summary.strip()
            if capture_region is ...:
                new_region_raw = row["capture_region"]
            elif capture_region is None:
                new_region_raw = None
            else:
                new_region_raw = json.dumps([int(v) for v in capture_region])

            now = time.time()
            conn.execute(
                """
                UPDATE games
                SET name = ?, notes = ?, summary = ?, capture_region = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_name, new_notes, new_summary, new_region_raw, now, game_id),
            )
            updated = conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
            cnt = conn.execute("SELECT COUNT(*) FROM events WHERE game_id = ?", (game_id,)).fetchone()[0]
            return self._row_to_profile(updated, cnt)

    def delete_game(self, game_id: str) -> bool:
        with self._lock, self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]
            if total <= 1:
                return False
            cur = conn.execute("DELETE FROM games WHERE id = ?", (game_id,))
            return cur.rowcount > 0

    def append_event(
        self,
        game_id: str,
        kind: str,
        speaker: str,
        text: str,
        target: str = "",
        created_at: float | None = None,
    ) -> int:
        ts = time.time() if created_at is None else float(created_at)
        self.ensure_game(game_id)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO events (game_id, kind, speaker, target, text, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (game_id, kind, speaker, target, text, ts),
            )
            conn.execute("UPDATE games SET updated_at = ? WHERE id = ?", (ts, game_id))
            return int(cur.lastrowid)

    def get_recent_events(self, game_id: str, limit: int = 40) -> list[StoredEvent]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, game_id, kind, speaker, target, text, created_at
                FROM events
                WHERE game_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (game_id, max(1, int(limit))),
            ).fetchall()
        events = [
            StoredEvent(
                id=int(r["id"]),
                game_id=str(r["game_id"]),
                kind=str(r["kind"]),
                speaker=str(r["speaker"]),
                target=str(r["target"] or ""),
                text=str(r["text"]),
                created_at=float(r["created_at"]),
            )
            for r in reversed(rows)
        ]
        return events

    def clear_events(self, game_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM events WHERE game_id = ?", (game_id,))
            conn.execute("UPDATE games SET updated_at = ? WHERE id = ?", (time.time(), game_id))

    def format_game_memory_block(self, game_id: str) -> str:
        """拼接当前游戏专属的记忆块，供注入 System Prompt。"""
        profile = self.get_game(game_id)
        if profile is None:
            return ""
        parts: list[str] = [f"当前游玩档案：《{profile.name}》"]
        if profile.notes.strip():
            parts.append(f"玩家备注/进度：\n{profile.notes.strip()}")
        if profile.summary.strip():
            parts.append(f"本作已沉淀剧情记忆与伏笔：\n{profile.summary.strip()}")
        return "\n\n".join(parts)
