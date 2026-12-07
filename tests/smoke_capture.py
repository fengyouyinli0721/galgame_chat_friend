"""OCR 捕获链路冒烟测试：假屏幕 → 帧差判定 → RapidOCR → 回调。

不依赖真实桌面，验证“字换了要能识别出来，而且不会被当成 Skip 静默掉”。
"""
from __future__ import annotations

import sys
import threading
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from core.capture import ScreenOcrCaptureWorker  # noqa: E402

W, H = 720, 220


def _frame(text: str, sub: str) -> Image.Image:
    img = Image.new("RGB", (W, H), (10, 12, 20))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 40)
    except Exception:
        font = ImageFont.load_default()
    draw.text((30, 60), text, fill=(240, 240, 240), font=font)
    draw.text((30, 130), sub, fill=(180, 200, 230), font=font)
    return img


class _Shot:
    def __init__(self, img: Image.Image) -> None:
        self.size = img.size
        self.rgb = img.convert("RGB").tobytes()


class _FakeSct:
    current: Image.Image = _frame("Hello there", "line one")

    def __enter__(self) -> "_FakeSct":
        return self

    def __exit__(self, *_exc) -> bool:
        return False

    def grab(self, _monitor) -> _Shot:
        return _Shot(type(self).current)


def main() -> int:
    fake_mss = types.ModuleType("mss")
    fake_mss.mss = _FakeSct  # type: ignore[attr-defined]
    sys.modules["mss"] = fake_mss

    got: list[str] = []
    statuses: list[str] = []
    lock = threading.Lock()

    worker = ScreenOcrCaptureWorker(
        on_text=lambda t: (lock.acquire(), got.append(t), lock.release()),
        on_status=lambda s: statuses.append(s),
        region=(0, 0, W, H),
        poll_interval_ms=200,
        stable_ms=400,
        sensitivity=1.0,
    )
    worker.start()
    time.sleep(2.0)  # 让首帧稳定，不产生误触发

    # 首帧会被当成“当前这句”读一次，这是预期行为；这里只关心换句之后能否再触发
    with lock:
        got.clear()
        first_round = list(statuses)

    # 换一句（模拟游戏翻到下一句台词）
    _FakeSct.current = _frame("Second line now", "line two")
    deadline = time.time() + 15.0
    while time.time() < deadline:
        with lock:
            if any("second" in t.lower() for t in got):
                break
        time.sleep(0.2)

    worker.stop()

    with lock:
        target = [t for t in got if "second" in t.lower()]

    if not target:
        print(f"FAIL: 换句后没有捕获；已捕获 {got!r}；状态：{statuses[-3:]}")
        return 1

    print(f"CAPTURE OK -> {target[0]!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
