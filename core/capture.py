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


def to_change_view(img, width: int = 320):
    """把截图压成足够保留笔画宽度的灰度图（默认 320 宽），用于帧差检测。"""
    try:
        from PIL import Image  # type: ignore
    except Exception:
        return None
    w, h = img.size
    if w <= 0 or h <= 0:
        return None
    scale = float(width) / float(w)
    height = max(8, int(round(h * scale)))
    return img.convert("L").resize((width, height), Image.Resampling.BILINEAR)


def frame_delta(view_a, view_b, pixel_threshold: int = 18) -> tuple[float, float]:
    """比较两帧灰度视图，返回（变化像素占比 0~1，平均像素差 0~255）。

    只看“有多少像素变了”而不是整幅平均差：一行字里换掉半句，整幅的平均差可能很小，
    但变化像素占比会明显跳起来——这正是 Galgame 打字机/翻页的特征。
    """
    if view_a is None or view_b is None or view_a.size != view_b.size:
        return 1.0, 255.0
    try:
        import numpy as np  # type: ignore

        a = np.asarray(view_a, dtype=np.int16)
        b = np.asarray(view_b, dtype=np.int16)
        diff = np.abs(a - b)
        total = diff.size or 1
        return float((diff >= pixel_threshold).sum()) / total, float(diff.mean())
    except Exception:
        pass

    ba = view_a.tobytes()
    bb = view_b.tobytes()
    total = len(ba) or 1
    changed = 0
    acc = 0
    for x, y in zip(ba, bb):
        d = x - y
        if d < 0:
            d = -d
        acc += d
        if d >= pixel_threshold:
            changed += 1
    return changed / total, acc / total


def classify_frame_change(
    ratio: float,
    mean_diff: float,
    change_ratio: float,
    big_change_ratio: float,
    mean_threshold: float = 6.0,
    big_mean_threshold: float = 18.0,
) -> tuple[bool, bool]:
    """把帧差判成（这一帧算变了, 算明显大改）。

    打字机式的逐字变化只满足前者，不会触发 Skip 判定；
    整屏翻页/场景切换才同时满足后者。
    """
    changed = ratio >= change_ratio or mean_diff >= mean_threshold
    big = ratio >= big_change_ratio or mean_diff >= big_mean_threshold
    return changed, big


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
        burst_window_sec: float = 2.0,
        burst_threshold: int = 6,
        resume_quiet_sec: float = 1.2,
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
        boxes = self.recognize_boxes(pil_image)
        return " ".join(text for _box, text, _score in boxes).strip()

    def recognize_boxes(self, pil_image) -> list[tuple[list, str, float]]:
        """返回 [(四点框, 文本, 置信度)]，用于自动定位对话框。"""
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
        out: list[tuple[list, str, float]] = []
        for item in result or []:
            if len(item) < 2:
                continue
            text = str(item[1]).strip()
            if not text:
                continue
            score = float(item[2]) if len(item) >= 3 else 0.0
            out.append((item[0], text, score))
        return out


def detect_dialogue_region(
    boxes: list[tuple[list, str, float]],
    screen_w: int,
    screen_h: int,
    min_chars: int = 6,
    bottom_ratio: float = 0.55,
) -> tuple[int, int, int, int] | None:
    """从整屏 OCR 结果里猜出底部对话框：取最靠下、字最多的一段文本块。

    只在屏幕下半部分找（排除标题栏、菜单、状态栏），返回屏幕坐标 (x, y, w, h)。
    """
    if not boxes:
        return None

    def bbox(box):
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        return min(xs), min(ys), max(xs), max(ys)

    items = []
    for box, text, score in boxes:
        x1, y1, x2, y2 = bbox(box)
        cy = (y1 + y2) / 2.0
        width = x2 - x1
        if cy < screen_h * bottom_ratio:
            continue
        if width < screen_w * 0.02 or len(text.strip()) < 2:
            continue
        items.append({"x1": x1, "y1": y1, "x2": x2, "y2": y2, "text": text.strip(), "cy": cy,
                      "h": max(1.0, y2 - y1)})

    if not items:
        return None

    items.sort(key=lambda it: it["cy"])

    def x_overlap(a: dict, b: dict) -> float:
        left = max(a["x1"], b["x1"])
        right = min(a["x2"], b["x2"])
        if right <= left:
            return 0.0
        narrow = min(a["x2"] - a["x1"], b["x2"] - b["x1"]) or 1.0
        return (right - left) / narrow

    # 按“行”聚类：垂直间距不超过一行半、且横向有重叠，就并成同一个对话框
    groups: list[list[dict]] = [[items[0]]]
    for it in items[1:]:
        prev = groups[-1][-1]
        line_h = max(prev["h"], it["h"])
        close = (it["cy"] - prev["cy"]) <= line_h * 1.6
        if close and x_overlap(prev, it) > 0.15:
            groups[-1].append(it)
        else:
            groups.append([it])

    def group_text_len(g):
        return sum(len(x["text"]) for x in g)

    best = max(groups, key=group_text_len)
    if group_text_len(best) < min_chars:
        return None

    x1 = min(it["x1"] for it in best)
    y1 = min(it["y1"] for it in best)
    x2 = max(it["x2"] for it in best)
    y2 = max(it["y2"] for it in best)

    # 对话框通常横跨大半个屏幕；窄条（日期、图标旁的小字）不算
    if (x2 - x1) < screen_w * 0.2:
        return None

    pad_x, pad_y = 14, 10
    x = max(0, int(x1) - pad_x)
    y = max(0, int(y1) - pad_y)
    w = min(screen_w - x, int(x2 - x1) + pad_x * 2)
    h = min(screen_h - y, int(y2 - y1) + pad_y * 2)
    if w < 40 or h < 16:
        return None
    return x, y, w, h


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
        sensitivity: float = 1.0,
        debug: bool = False,
    ) -> None:
        self.on_text = on_text
        self.on_status = on_status
        self.on_skip_changed = on_skip_changed
        self.region = region  # (x, y, w, h)
        self.poll_interval_ms = max(120, int(poll_interval_ms))
        self.stable_ms = max(200, int(stable_ms))

        # 灵敏度：数值越大越容易判定“这一句变了”（0.2 ~ 3.0）
        self.sensitivity = max(0.2, min(3.0, float(sensitivity)))
        # 默认只要 0.2% 的像素发生变化就算换了一句（320 宽的图约 60 个像素）
        self.change_ratio = 0.002 / self.sensitivity
        # 明显大改（整屏翻页/场景切换）才计入快进判定，避免打字机被误判成 Skip
        self.big_change_ratio = 0.08 / self.sensitivity
        self.mean_threshold = 6.0
        self.pixel_threshold = 18
        self.debug = bool(debug)

        self._last_debug_ts = 0.0
        self._empty_ocr_streak = 0
        self.skip_detector = SkipDetector(enabled=ignore_skip)
        self._ocr = RapidOcrEngine()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_emitted_text: str = ""

    def set_sensitivity(self, value: float) -> None:
        self.sensitivity = max(0.2, min(3.0, float(value)))
        self.change_ratio = 0.002 / self.sensitivity
        self.big_change_ratio = 0.08 / self.sensitivity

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

        prev_view = None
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
                view = to_change_view(img)

                now = time.monotonic()
                ratio, mean_diff = frame_delta(prev_view, view, self.pixel_threshold)
                prev_view = view

                # 一行字换掉半句：整幅平均差很小，但“变化像素占比”会明显跳起来
                changed, big_change = classify_frame_change(
                    ratio,
                    mean_diff,
                    self.change_ratio,
                    self.big_change_ratio,
                    self.mean_threshold,
                )

                skipping, state_changed = self.skip_detector.update(
                    changed=big_change,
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
                        self._empty_ocr_streak = 0
                        self.on_text(text)
                    elif not text:
                        self._empty_ocr_streak += 1
                        if self._empty_ocr_streak == 2 and self.on_status:
                            self.on_status(
                                "选区里没识别到文字：多半是选区偏了或游戏窗口动过，点顶栏「自动」重新定位对话框。"
                            )

                if self.debug and (now - self._last_debug_ts) >= 1.0 and self.on_status:
                    self._last_debug_ts = now
                    self.on_status(
                        f"OCR 监听中 · 画面变化 {ratio * 100:.2f}%"
                        f"（触发阈值 {self.change_ratio * 100:.2f}%，灵敏度 x{self.sensitivity:.1f}）"
                    )

                time.sleep(self.poll_interval_ms / 1000.0)

        if self.on_status:
            self.on_status("OCR 捕获已暂停。")
