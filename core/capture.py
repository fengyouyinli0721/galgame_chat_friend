"""汉化 Galgame 文本捕获层：屏幕选区打字机防抖 + RapidOCR，以及剪贴板监听。"""
from __future__ import annotations

from difflib import SequenceMatcher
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
    """后台线程：按 poll_interval_ms 截取对话框区域，等打字机稳定 stable_ms 后跑 OCR。"""

    def __init__(
        self,
        on_text: Callable[[str], None],
        on_status: Callable[[str], None] | None = None,
        region: tuple[int, int, int, int] | None = None,
        poll_interval_ms: int = 300,
        stable_ms: int = 500,
    ) -> None:
        self.on_text = on_text
        self.on_status = on_status
        self.region = region  # (x, y, w, h)
        self.poll_interval_ms = max(120, int(poll_interval_ms))
        self.stable_ms = max(200, int(stable_ms))

        self._ocr = RapidOcrEngine()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_emitted_text: str = ""

    def set_region(self, region: tuple[int, int, int, int] | None) -> None:
        self.region = region

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.is_running():
            return
        if not self.region:
            if self.on_status:
                self.on_status("请先点击顶栏“划区”框选 Galgame 对话框区域。")
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def _run_loop(self) -> None:
        try:
            import mss  # type: ignore
            from PIL import Image  # type: ignore
        except Exception as exc:
            if self.on_status:
                self.on_status(f"缺少截屏依赖 mss/Pillow：{exc}")
            return

        if self.on_status:
            self.on_status("OCR 捕获已开启，等待新台词…")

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

                if diff > 2.8:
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
