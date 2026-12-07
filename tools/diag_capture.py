"""诊断：截取当前选区，看看到底抓到了什么、OCR 能读出什么。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import mss  # noqa: E402
from PIL import Image, ImageStat  # noqa: E402

from core.config import ConfigManager  # noqa: E402

OUT = Path(r"C:\Users\64868\Documents\deepseek harness\galgame_chat_friend\.test_tmp")
OUT.mkdir(exist_ok=True)

cfg = ConfigManager()
region = cfg.get("capture", "region", default=None)
print("region:", region)

with mss.mss() as sct:
    mon = sct.monitors[1]
    print("screen:", mon)
    full = sct.grab(mon)
    full_img = Image.frombytes("RGB", full.size, full.rgb)
    full_img.save(OUT / "diag_full.png")

    if region and len(region) == 4:
        x, y, w, h = (int(v) for v in region)
        shot = sct.grab({"left": x, "top": y, "width": w, "height": h})
        img = Image.frombytes("RGB", shot.size, shot.rgb)
        img.save(OUT / "diag_region.png")
        gray = img.convert("L")
        st = ImageStat.Stat(gray)
        print(f"region size={img.size} mean={st.mean[0]:.1f} stddev={st.stddev[0]:.1f} "
              f"min={gray.getextrema()[0]} max={gray.getextrema()[1]}")
        hist = gray.histogram()
        dark = sum(hist[:60]) / max(1, sum(hist))
        bright = sum(hist[195:]) / max(1, sum(hist))
        print(f"暗部占比={dark:.2%} 亮部占比={bright:.2%}")

        try:
            from core.capture import RapidOcrEngine

            eng = RapidOcrEngine()
            text = eng.recognize(img)
            print("OCR:", repr(text))
        except Exception as exc:  # noqa: BLE001
            print("OCR ERR:", exc)
    else:
        print("没有配置选区")
print("saved to", OUT)
