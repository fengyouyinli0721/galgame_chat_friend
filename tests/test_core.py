"""核心业务逻辑单元测试（无 GUI 依赖，可在任意 Python 环境快速验证）。"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import unittest
import uuid

from core.capture import SkipDetector
from core.content_guard import is_nsfw_line
from core.director import ChatDirector
from core.dsh_memory import DshMemoryBridge
from core.game_memory import GameMemoryStore
from core.llm_client import LLMError
from core.personas import Persona, PersonaStore


class _FakeLLM:
    def __init__(self, reply_text: str) -> None:
        self.reply_text = reply_text
        self.calls: list[list[dict[str, str]]] = []

    def chat_completion(self, messages: list[dict[str, str]]) -> str:
        self.calls.append(messages)
        return self.reply_text


class CoreLogicTests(unittest.TestCase):
    def setUp(self) -> None:
        base_tmp = Path(__file__).resolve().parent.parent / ".test_tmp"
        base_tmp.mkdir(parents=True, exist_ok=True)
        self.root = base_tmp / f"case_{uuid.uuid4().hex[:8]}"
        self.root.mkdir(parents=True, exist_ok=True)

        # 构造模拟 DSH 记忆库目录
        self.dsh_dir = self.root / "gemini-memory"
        (self.dsh_dir / "vaults" / "daily").mkdir(parents=True)
        (self.dsh_dir / "vaults.json").write_text(
            json.dumps(
                [{"id": "daily", "name": "日常聊天", "icon": "💬", "description": "日常记忆"}],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (self.dsh_dir / "vaults" / "daily" / "memories.json").write_text(
            json.dumps(
                [
                    {
                        "id": "m1",
                        "category": "preference",
                        "content": "喜欢纯爱系和悬疑推理系 Galgame，讨厌胃疼 NTR",
                        "pinned": True,
                        "importance": 0.9,
                    }
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        # 构造临时角色库
        self.personas_dir = self.root / "personas"
        self.store = PersonaStore(self.personas_dir)
        self.store.save(
            Persona(
                id="ah_tian",
                name="阿甜",
                tag="专属搭子",
                color="#FF8FB1",
                enabled_by_default=True,
                persona="温柔带点毒舌的搭子",
                dsh_memory_vault="daily",
            )
        )
        self.store.save(
            Persona(
                id="lao_k",
                name="老K",
                tag="列文虎克",
                color="#60A5FA",
                persona="专注抓伏笔的推理搭子",
            )
        )
        self.bridge = DshMemoryBridge(str(self.dsh_dir))

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        parent = self.root.parent
        if parent.exists() and not any(parent.iterdir()):
            parent.rmdir()

    def test_dsh_memory_bridge_discovery_and_format(self) -> None:
        vaults = self.bridge.list_vaults()
        self.assertEqual(len(vaults), 1)
        self.assertEqual(vaults[0].id, "daily")
        self.assertEqual(vaults[0].memory_count, 1)

        prompt_text = self.bridge.format_vault_as_prompt_text("daily")
        self.assertIn("喜欢纯爱系和悬疑推理系 Galgame", prompt_text)

    def test_single_persona_default_and_memory_injection(self) -> None:
        fake_llm = _FakeLLM("这糖也太甜了吧！")
        director = ChatDirector(
            llm_client=fake_llm,  # type: ignore[arg-type]
            persona_store=self.store,
            memory_bridge=self.bridge,
            active_persona_ids=["ah_tian"],
            buffer_lines=2,
        )
        # 第一句普通台词先缓冲
        self.assertEqual(director.record_game_line("今天天气真好。", now=10.0), [])
        # 第二句触发
        replies = director.record_game_line("放学一起回家吧。", now=12.0)
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0].persona_id, "ah_tian")
        self.assertEqual(replies[0].text, "这糖也太甜了吧！")
        # 校验 DSH 记忆确实注入到 system prompt 中
        system_msg = fake_llm.calls[0][0]["content"]
        self.assertIn("喜欢纯爱系和悬疑推理系 Galgame", system_msg)
        self.assertIn("绝对防剧透铁律", system_msg)

    def test_user_direct_chat_mention_and_cooldown(self) -> None:
        fake_llm = _FakeLLM("我觉得她刚才躲闪的眼神绝对有鬼。")
        director = ChatDirector(
            llm_client=fake_llm,  # type: ignore[arg-type]
            persona_store=self.store,
            memory_bridge=self.bridge,
            active_persona_ids=["ah_tian", "lao_k"],
            buffer_lines=1,
            chat_cooldown_sec=10.0,
        )
        # 使用 @老K 定向对话
        replies = director.handle_user_chat("@老K 你觉得她撒谎了吗？", now=100.0)
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0].persona_id, "lao_k")

        # 冷却期内收到游戏台词不会打断聊天
        self.assertEqual(director.record_game_line("她转身跑了！！", now=105.0), [])
        # 冷却期结束后恢复自动反应
        fake_llm.reply_text = json.dumps(
            [
                {"id": "ah_tian", "text": "快追上去啊！", "delay_ms": 0},
                {"id": "lao_k", "text": "不对，她兜里掉东西了。", "delay_ms": 900},
            ],
            ensure_ascii=False,
        )
        auto_replies = director.record_game_line("地上留下一把钥匙。", now=115.0)
        self.assertEqual(len(auto_replies), 2)
        self.assertEqual([r.persona_id for r in auto_replies], ["ah_tian", "lao_k"])

    def test_game_memory_isolation_and_summary(self) -> None:
        gm = GameMemoryStore(self.root / "game_memories.db")
        g1 = gm.create_game("千恋万花", notes="正在推丛雨线", summary="丛雨是村雨丸的守护灵。")
        g2 = gm.create_game("命运石之门", notes="刚到第3章", summary="冈部伦太郎发了第一条 D-Mail。")

        fake_llm = _FakeLLM("丛雨太可爱了！")
        director = ChatDirector(
            llm_client=fake_llm,  # type: ignore[arg-type]
            persona_store=self.store,
            memory_bridge=self.bridge,
            game_memory=gm,
            current_game_id=g1.id,
            active_persona_ids=["ah_tian"],
            buffer_lines=1,
        )
        director.record_game_line("丛雨：吾辈才不是小孩子！", now=10.0)
        sys_g1 = fake_llm.calls[-1][0]["content"]
        self.assertIn("丛雨是村雨丸的守护灵", sys_g1)
        self.assertNotIn("D-Mail", sys_g1)

        # 切换到第二部游戏：上下文与记忆必须完全隔离
        director.switch_game(g2.id)
        fake_llm.reply_text = "世界线变动了！"
        director.record_game_line("助手：这根本不科学！", now=20.0)
        sys_g2 = fake_llm.calls[-1][0]["content"]
        user_g2 = fake_llm.calls[-1][1]["content"]
        self.assertIn("D-Mail", sys_g2)
        self.assertNotIn("丛雨", sys_g2)
        self.assertNotIn("吾辈才不是小孩子", user_g2)

        # AI 提炼长期记忆写回 SQLite
        fake_llm.reply_text = "- 已触发 D-Mail，助手对时间机器表示怀疑。"
        new_sum = director.summarize_current_game()
        self.assertIn("助手对时间机器表示怀疑", new_sum)
        reloaded = gm.get_game(g2.id)
        self.assertIsNotNone(reloaded)
        self.assertEqual(reloaded.summary, new_sum)

    def test_skip_detector_ctrl_and_burst_mode(self) -> None:
        det = SkipDetector(enabled=True, burst_window_sec=1.5, burst_threshold=4, resume_quiet_sec=1.2)
        # 1) 按住 Ctrl 立刻进入快进静默
        skipping, changed = det.update(changed=False, ctrl_down=True, now=1.0)
        self.assertTrue(skipping)
        self.assertTrue(changed)
        # 松开 Ctrl 后未满静默恢复时间仍保持跳过
        skipping, _ = det.update(changed=False, ctrl_down=False, now=1.5)
        self.assertTrue(skipping)
        # 画面彻底停稳 1.2s 后自动退出快进
        skipping, changed = det.update(changed=False, ctrl_down=False, now=2.3)
        self.assertFalse(skipping)
        self.assertTrue(changed)

        # 2) 游戏内点 SKIP 按钮（没按 Ctrl，但 1.5s 内连续翻页 >=4 次）
        for t in (10.0, 10.3, 10.6):
            skipping, _ = det.update(changed=True, ctrl_down=False, now=t)
            self.assertFalse(skipping)
        skipping, changed = det.update(changed=True, ctrl_down=False, now=10.9)
        self.assertTrue(skipping)
        self.assertTrue(changed)

    def test_nsfw_mute_sanitize_and_safety_fallback(self) -> None:
        self.assertFalse(is_nsfw_line("放学一起去吃拉面吧，今天我请客！"))
        self.assertTrue(is_nsfw_line("她的呼吸急促，发出细碎的娇喘，大腿内侧已经湿透。"))

        fake_llm = _FakeLLM("正常吐槽")
        director = ChatDirector(
            llm_client=fake_llm,  # type: ignore[arg-type]
            persona_store=self.store,
            memory_bridge=self.bridge,
            active_persona_ids=["ah_tian"],
            buffer_lines=1,
            nsfw_mode="mute",
        )
        # 首次遇到 R18：本地回避提示，绝不发给 LLM
        reps = director.record_game_line("她的呼吸急促，发出细碎的娇喘，大腿内侧已经湿透。", now=1.0)
        self.assertEqual(len(reps), 1)
        self.assertIn("回避", reps[0].text)
        self.assertEqual(len(fake_llm.calls), 0)

        # 连续处于 R18 片段中：彻底静默不刷屏
        reps2 = director.record_game_line("继续发出呻吟与喘息，下体湿润。", now=2.0)
        self.assertEqual(reps2, [])
        self.assertEqual(len(fake_llm.calls), 0)

        # 回归正常剧情 2 句后自动恢复陪玩
        self.assertEqual(director.record_game_line("第二天清晨，阳光洒进房间。", now=3.0), [])
        resumed = director.record_game_line("早安，昨晚睡得好吗？", now=4.0)
        self.assertEqual(len(resumed), 1)
        self.assertEqual(len(fake_llm.calls), 1)

        # 即使关闭本地过滤，遇到 API 审核拦截也能优雅兜底不弹生硬报错
        class _BlockedLLM:
            def chat_completion(self, _messages):
                raise LLMError("LLM 返回 HTTP 400：PROHIBITED_CONTENT safety filter")

        director_off = ChatDirector(
            llm_client=_BlockedLLM(),  # type: ignore[arg-type]
            persona_store=self.store,
            memory_bridge=self.bridge,
            active_persona_ids=["ah_tian"],
            buffer_lines=1,
            nsfw_mode="off",
        )
        fallback = director_off.record_game_line("触发审核的台词", now=5.0)
        self.assertEqual(len(fallback), 1)
        self.assertIn("回避", fallback[0].text)


class _FakeResponse:
    def __init__(self, status_code: int, text: str = "", payload: dict | None = None) -> None:
        self.status_code = status_code
        self.text = text
        self._payload = payload or {}

    def json(self) -> dict:
        return self._payload


class _FakeHttpxClient:
    """按 URL 模拟超时 / 5xx / 正常响应，用来验证多渠道路由。"""

    behaviour: dict[str, str] = {}
    calls: list[str] = []
    payloads: list[dict] = []

    def __init__(self, timeout=None) -> None:
        self.timeout = timeout

    def __enter__(self) -> "_FakeHttpxClient":
        return self

    def __exit__(self, *_exc) -> bool:
        return False

    def post(self, url: str, headers=None, json=None) -> _FakeResponse:  # noqa: A002
        type(self).calls.append(url)
        type(self).payloads.append(dict(json or {}))
        mode = type(self).behaviour.get(url, "ok")
        if mode == "timeout":
            import httpx

            raise httpx.TimeoutException("模拟超时")
        if mode == "5xx":
            return _FakeResponse(503, "busy")
        return _FakeResponse(
            200, "", {"choices": [{"message": {"content": f"来自 {url}"}}]}
        )


class ProviderRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        _FakeHttpxClient.calls = []
        _FakeHttpxClient.payloads = []
        _FakeHttpxClient.behaviour = {}

    def _client(self, providers: list[dict], on_switch=None):
        from core.llm_client import MultiProviderClient, providers_from_config

        cfg = {"temperature": 0.85, "max_tokens": 128, "timeout_sec": 5}
        parsed = providers_from_config({**cfg, **providers})
        return MultiProviderClient(parsed, timeout_sec=5, on_switch=on_switch)

    def test_providers_from_config_primary_plus_backup(self) -> None:
        from core.llm_client import providers_from_config

        providers = providers_from_config(
            {
                "base_url": "https://a.example/v1",
                "api_key": "k1",
                "model": "m1",
                "providers": [
                    {"name": "备用", "base_url": "https://b.example/v1", "api_key": "k2", "model": "m2"},
                    {"name": "空的", "base_url": "", "api_key": "", "model": ""},
                    {  # 与主渠道重复，应被去重
                        "name": "重复",
                        "base_url": "https://a.example/v1/",
                        "api_key": "k1",
                        "model": "m1",
                    },
                ],
            }
        )
        self.assertEqual([p.name for p in providers], ["主渠道", "备用"])

    def test_timeout_switches_to_backup(self) -> None:
        from unittest import mock

        switched: list[tuple[str, str]] = []
        client = self._client(
            {
                "base_url": "https://a.example/v1",
                "api_key": "k1",
                "model": "m1",
                "providers": [
                    {"name": "备用B", "base_url": "https://b.example/v1", "api_key": "k2", "model": "m2"}
                ],
            },
            on_switch=lambda name, reason: switched.append((name, reason)),
        )
        _FakeHttpxClient.behaviour = {"https://a.example/v1/chat/completions": "timeout"}

        with mock.patch("core.llm_client.httpx.Client", _FakeHttpxClient):
            text = client.chat_completion([{"role": "user", "content": "hi"}])

        self.assertIn("b.example", text)
        self.assertEqual(client.active_name, "备用B")
        self.assertTrue(switched and switched[0][0] == "备用B")

        # 粘性：下次直接从备用 B 开始，不再先踩超时的 A
        _FakeHttpxClient.calls = []
        with mock.patch("core.llm_client.httpx.Client", _FakeHttpxClient):
            client.chat_completion([{"role": "user", "content": "again"}])
        self.assertEqual(_FakeHttpxClient.calls, ["https://b.example/v1/chat/completions"])

    def test_all_providers_fail_raises(self) -> None:
        from unittest import mock

        client = self._client(
            {
                "base_url": "https://a.example/v1",
                "api_key": "k1",
                "model": "m1",
                "providers": [
                    {"name": "备用B", "base_url": "https://b.example/v1", "api_key": "k2", "model": "m2"}
                ],
            }
        )
        _FakeHttpxClient.behaviour = {
            "https://a.example/v1/chat/completions": "timeout",
            "https://b.example/v1/chat/completions": "5xx",
        }
        with mock.patch("core.llm_client.httpx.Client", _FakeHttpxClient):
            with self.assertRaises(LLMError) as ctx:
                client.chat_completion([{"role": "user", "content": "hi"}])
        self.assertIn("所有渠道都失败了", str(ctx.exception))
        self.assertIn("超时", str(ctx.exception))

    def test_extra_body_is_forwarded(self) -> None:
        from unittest import mock

        client = self._client(
            {
                "base_url": "https://a.example/v1",
                "api_key": "k1",
                "model": "deepseek-flash",
                "extra_body": {"thinking": {"type": "disabled"}},
                "providers": [],
            }
        )
        with mock.patch("core.llm_client.httpx.Client", _FakeHttpxClient):
            client.chat_completion([{"role": "user", "content": "hi"}])

        payload = _FakeHttpxClient.payloads[-1]
        self.assertEqual(payload.get("thinking"), {"type": "disabled"})
        self.assertEqual(payload.get("model"), "deepseek-flash")
        self.assertEqual(payload.get("messages"), [{"role": "user", "content": "hi"}])

    def test_extra_body_can_drop_temperature(self) -> None:
        """模型拒收 temperature 时，只补发一次不带 temperature 的请求。"""
        from unittest import mock

        client = self._client(
            {"base_url": "https://a.example/v1", "api_key": "k1", "model": "m1", "providers": []}
        )
        calls = {"n": 0}

        class _TempRejecting(_FakeHttpxClient):
            def post(self, url, headers=None, json=None):  # noqa: A002
                calls["n"] += 1
                super().post(url, headers, json)
                if "temperature" in (json or {}):
                    return _FakeResponse(400, "model does not support non-default temperature")
                return _FakeResponse(200, "", {"choices": [{"message": {"content": "ok"}}]})

        with mock.patch("core.llm_client.httpx.Client", _TempRejecting):
            text = client.chat_completion([{"role": "user", "content": "hi"}])
        self.assertEqual(text, "ok")
        self.assertEqual(calls["n"], 2)

    def test_single_provider_still_works(self) -> None:
        from unittest import mock

        client = self._client(
            {"base_url": "https://a.example/v1", "api_key": "k1", "model": "m1", "providers": []}
        )
        self.assertTrue(client.is_configured())
        with mock.patch("core.llm_client.httpx.Client", _FakeHttpxClient):
            text = client.chat_completion([{"role": "user", "content": "hi"}])
        self.assertIn("a.example", text)


class CaptureDetectionTests(unittest.TestCase):
    """帧差判定：字变了要能触发，打字机不能被误判成 Skip。"""

    @staticmethod
    def _dialog_frame(glyph_shift: int = 0):
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (1000, 250), (12, 14, 22))
        draw = ImageDraw.Draw(img)
        # 模拟一行中文：8 个字，每个字用 3 条细横线近似笔画（覆盖率接近真实文字）
        for i in range(8):
            x = 80 + i * 100 + glyph_shift
            for row in range(3):
                y = 172 + row * 10
                draw.rectangle([x, y, x + 40, y + 4], fill=(240, 240, 240))
        return img

    def test_identical_frames_are_quiet(self) -> None:
        from core.capture import classify_frame_change, frame_delta, to_change_view

        view = to_change_view(self._dialog_frame())
        ratio, mean_diff = frame_delta(view, view)
        self.assertEqual(ratio, 0.0)
        self.assertEqual(mean_diff, 0.0)
        changed, big = classify_frame_change(ratio, mean_diff, 0.002, 0.08)
        self.assertFalse(changed)
        self.assertFalse(big)

    def test_text_line_swap_triggers_but_is_not_skip_signal(self) -> None:
        from core.capture import classify_frame_change, frame_delta, to_change_view

        view_a = to_change_view(self._dialog_frame(0))
        view_b = to_change_view(self._dialog_frame(50))
        ratio, mean_diff = frame_delta(view_a, view_b)
        self.assertGreater(ratio, 0.002, f"一行字变化应有足够占比，实际 {ratio:.4f}")
        changed, big = classify_frame_change(ratio, mean_diff, 0.002, 0.08)
        self.assertTrue(changed, "换了一句必须触发 OCR")
        self.assertFalse(big, "单行变化不能算快进信号，否则打字机全程静默")

    def test_full_screen_flip_counts_as_big_change(self) -> None:
        from PIL import ImageOps

        from core.capture import classify_frame_change, frame_delta, to_change_view

        frame = self._dialog_frame()
        view_a = to_change_view(frame)
        view_b = to_change_view(ImageOps.invert(frame))
        ratio, mean_diff = frame_delta(view_a, view_b)
        changed, big = classify_frame_change(ratio, mean_diff, 0.002, 0.08)
        self.assertTrue(changed)
        self.assertTrue(big, "整屏翻转应进入快进判定")

    def test_skip_detector_ignores_typewriter_but_catches_burst(self) -> None:
        from core.capture import SkipDetector

        # 打字机：20 次小变化（只算 changed，不算 big）
        typo = SkipDetector()
        for i in range(20):
            skipping, _ = typo.update(changed=False, ctrl_down=False, now=i * 0.3)
            self.assertFalse(skipping, "逐字出字不应被判成快进")

        # 连点翻页：1.5 秒内 4 次整屏变化
        burst = SkipDetector()
        states = []
        for i in range(6):
            skipping, _ = burst.update(changed=True, ctrl_down=False, now=i * 0.35)
            states.append(skipping)
        self.assertTrue(states[-1], "高频整屏翻页应触发快进静默")

    def test_sensitivity_lowers_threshold(self) -> None:
        from core.capture import ScreenOcrCaptureWorker

        worker = ScreenOcrCaptureWorker(on_text=lambda _t: None, sensitivity=1.0)
        base = worker.change_ratio
        worker.set_sensitivity(2.0)
        self.assertAlmostEqual(worker.change_ratio, base / 2, places=6)
        worker.set_sensitivity(0.5)
        self.assertAlmostEqual(worker.change_ratio, base * 2, places=6)


class AutoRegionTests(unittest.TestCase):
    """自动划区：从整屏 OCR 框里挑出底部对话框（含角色名）。"""

    @staticmethod
    def _box(x1, y1, x2, y2):
        return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]

    def test_picks_dialogue_block_and_skips_top_ui(self) -> None:
        from core.capture import detect_dialogue_region

        boxes = [
            (self._box(37, 31, 507, 60), "【汉化组】若能与你再次相见 ver1.0", 1.0),
            (self._box(23, 72, 484, 108), "系统(S) 文字显示(C) 画面(V) 帮助(H)", 0.93),
            (self._box(1703, 390, 2330, 415), "OCR 监听中 · 画面变化 0.00%", 0.95),
            (self._box(302, 1145, 427, 1215), "未喜", 1.0),
            (self._box(261, 1263, 1720, 1319), "「我放学后打算去问，结果那时候老师已经开始社团活动了。", 0.99),
            (self._box(295, 1335, 726, 1397), "所以没能问成。」", 0.94),
            (self._box(63, 1523, 101, 1546), "-16°", 0.83),
        ]
        region = detect_dialogue_region(boxes, 2560, 1600)
        self.assertIsNotNone(region)
        x, y, w, h = region
        self.assertLessEqual(y, 1145, "角色名应被包含进来")
        self.assertGreaterEqual(y + h, 1397, "两行台词都要覆盖")
        self.assertLessEqual(x, 261)
        self.assertGreaterEqual(x + w, 1720)
        self.assertNotIn(y, range(0, 400), "不能把标题栏/顶部 UI 框进来")

    def test_ignores_short_ui_labels_when_no_dialogue(self) -> None:
        from core.capture import detect_dialogue_region

        boxes = [
            (self._box(37, 31, 507, 60), "标题栏", 1.0),
            (self._box(2409, 1551, 2526, 1585), "2026/12/8", 0.9),
        ]
        self.assertIsNone(detect_dialogue_region(boxes, 2560, 1600))

    def test_empty_boxes_returns_none(self) -> None:
        from core.capture import detect_dialogue_region

        self.assertIsNone(detect_dialogue_region([], 1920, 1080))


if __name__ == "__main__":
    unittest.main()

