"""汉化 Galgame 文本捕获层：屏幕选区打字机防抖 + Skip 快进自动静默 + RapidOCR。"""
from __future__ import annotations

from collections import deque
import ctypes
from difflib import SequenceMatcher
import sys
import threading
import time
from typing import Callable, Optional


def text_similarity(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def image_diff_score(img_a, img_b) -> float:
    """快速计算两张灰度缩略图的平均像素差（0~255）。"""
    if img_a is None or img_b is None:
        return 255.0
    if img_a.size != img_b.size:
        return 255.0
    bytes_a = img_a.tobytes()
    bytes_b = img_b.tobytes()
    if not bytes_a:
        return 0.0
    total = sum(abs(x - y) for x, y in zip(bytes_a, bytes_b))
    return total / len(bytes_a)


def is_ctrl_key_down() -> bool:
    """检测是否按住 Ctrl 键（绝大多数 Galgame 引擎的默认快进 Skip 键）。"""
    if sys.platform != "win32":
        return False
    VK_CONTROL = 0x11
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
    except Exception:
        return False


class SkipDetector:
    """快进（Skip）状态检测器：同时拦截“按住 Ctrl 快进”与“点击游戏内 SKIP 按钮高频翻页”。"""

    def __init__(
        self,
        enabled: bool = True,
        burst_window_sec: float = 1.6,
        burst_threshold: int = 4,
        resume_quiet_sec: float = 1.5,
    ) -> None:
        self.enabled = bool(enabled)
        self.burst_window_sec = float(burst_window_sec)
        self.burst_threshold = max(2, int(burst_threshold))
        self.resume_quiet_sec = float(resume_quiet_sec)

        self._change_timestamps: deque[float] = deque(maxlen=20)
        self._skipping: bool = False
        self._last_activity_ts: float = 0.0

    @property
    def is_skipping(self) -> bool:
        return self._skipping

    def reset(self) -> None:
        self._change_timestamps.clear()
        self._skipping = False
        self._last_activity_ts = 0.0

    def update(self, *, changed: bool, ctrl_down: bool, now: float | None = None) -> tuple[bool, bool]:
        """更新一帧状态，返回 (当前是否处于快进静默中, 状态是否刚刚发生变化)。"""
        if not self.enabled:
            was = self._skipping
            self._skipping = False
            return False, was

        ts = time.monotonic() if now is None else now
        was_skipping = self._skipping

        if ctrl_down:
            self._skipping = True
            self._last_activity_ts = ts
            return True, (not was_skipping)

        if changed:
            self._last_activity_ts = ts
            self._change_timestamps.append(ts)
            while self._change_timestamps and (ts - self._change_timestamps[0]) > self.burst_window_sec:
                self._change_timestamps.popleft()
            if len(self._change_timestamps) >= self.burst_threshold:
                self._skipping = True
                return True, (not was_skipping)

        if self._skipping:
            # 只有画面彻底停稳达到 resume_quiet_sec 才退出快进静默
            if (ts - self._last_activity_ts) >= self.resume_quiet_sec:
                self._skipping = False
                self._change_timestamps.clear()
                return False, True
            return True, False

        return False, False


class RapidOcrEngine:
    """懒加载 RapidOCR 引擎（未安装时给出友好提示，不影响纯聊天模式使用）。"""

    def __init__(self) -> None:
        self._engine = None
        self._init_error: str | None = None

    def recognize(self, pil_image) -> str:
        if self._engine is None and self._init_error is None:
            try:
                from rapidocr_onnxruntime import RapidOCR  # type: ignore

                self._engine = RapidOCR()
            except Exception as exc:
                self._init_error = (
                    f"未检测到 rapidocr-onnxruntime（{exc}）。"
                    "可运行 `pip install rapidocr-onnxruntime` 启用屏幕中文 OCR，或切到剪贴板模式。"
                )
        if self._init_error:
            raise RuntimeError(self._init_error)

        import numpy as np  # type: ignore

        arr = np.array(pil_image.convert("RGB"))
        result, _ = self._engine(arr)
        if not result:
            return ""
        lines = [str(item[1]).strip() for item in result if len(item) >= 2 and str(item[1]).strip()]
        return " ".join(lines).strip()


class ScreenOcrCaptureWorker:
    """后台线程：按 poll_interval_ms 截取对话框区域，等打字机稳定 stable_ms 后跑 OCR；自动忽略 Skip 快进。"""

    def __init__(
        self,
        on_text: Callable[[str], None],
        on_status: Callable[[str], None] | None = None,
        on_skip_changed: Callable[[bool], None] | None = None,
        region: tuple[int, int, int, int] | None = None,
        poll_interval_ms: int = 300,
        stable_ms: int = 500,
        ignore_skip: bool = True,
    ) -> None:
        self.on_text = on_text
        self.on_status = on_status
        self.on_skip_changed = on_skip_changed
        self.region = region  # (x, y, w, h)
        self.poll_interval_ms = max(120, int(poll_interval_ms))
        self.stable_ms = max(200, int(stable_ms))

        self.skip_detector = SkipDetector(enabled=ignore_skip)
        self._ocr = RapidOcrEngine()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_emitted_text: str = ""

    def set_region(self, region: tuple[int, int, int, int] | None) -> None:
        self.region = region

    def set_ignore_skip(self, enabled: bool) -> None:
        self.skip_detector.enabled = bool(enabled)
        if not enabled:
            self.skip_detector.reset()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.is_running():
            return
        if not self.region:
            if self.on_status:
                self.on_status("请先点击顶栏“划区”框选 Galgame 对话框区域。")
            return
        self.skip_detector.reset()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        self.skip_detector.reset()

    def _run_loop(self) -> None:
        try:
            import mss  # type: ignore
            from PIL import Image  # type: ignore
        except Exception as exc:
            if self.on_status:
                self.on_status(f"缺少截屏依赖 mss/Pillow：{exc}")
            return

        if self.on_status:
            self.on_status("OCR 捕获已开启，等待新台词…（按 Ctrl 或游戏 Skip 快进时会自动静默）")

        prev_thumb = None
        dirty = False
        last_change_ts = 0.0

        with mss.mss() as sct:
            while not self._stop_event.is_set():
                if not self.region:
                    time.sleep(0.3)
                    continue
                x, y, w, h = self.region
                if w < 10 or h < 10:
                    time.sleep(0.3)
                    continue

                monitor = {"left": int(x), "top": int(y), "width": int(w), "height": int(h)}
                shot = sct.grab(monitor)
                img = Image.frombytes("RGB", shot.size, shot.rgb)
                thumb = img.convert("L").resize((96, 32))

                now = time.monotonic()
                diff = image_diff_score(prev_thumb, thumb)
                prev_thumb = thumb

                changed = diff > 2.8
                skipping, state_changed = self.skip_detector.update(
                    changed=changed,
                    ctrl_down=is_ctrl_key_down(),
                    now=now,
                )
                if state_changed and self.on_skip_changed:
                    self.on_skip_changed(skipping)

                if skipping:
                    # 快进中：彻底丢弃中间画面，不触发 OCR
                    dirty = False
                    time.sleep(self.poll_interval_ms / 1000.0)
                    continue

                if changed:
                    dirty = True
                    last_change_ts = now
                elif dirty and (now - last_change_ts) * 1000.0 >= self.stable_ms:
                    dirty = False
                    try:
                        text = self._ocr.recognize(img)
                    except Exception as exc:
                        if self.on_status:
                            self.on_status(str(exc))
                        self._stop_event.set()
                        break

                    if text and text_similarity(text, self._last_emitted_text) < 0.88:
                        self._last_emitted_text = text
                        self.on_text(text)

                time.sleep(self.poll_interval_ms / 1000.0)

        if self.on_status:
            self.on_status("OCR 捕获已暂停。")
