"""生成精美圆角应用图标并在 Windows 桌面创建无黑框一键启动快捷方式。"""
from __future__ import annotations

import ctypes
from pathlib import Path
import shutil
import subprocess
import sys

from PIL import Image, ImageDraw, ImageOps

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = PROJECT_ROOT / "assets"
SOURCE_IMAGE_PATH = ASSETS_DIR / "icon_source.png"
ICON_PNG_PATH = ASSETS_DIR / "app_icon.png"
ICON_PATH = ASSETS_DIR / "app_icon.ico"


def _build_rounded_avatar_icon(source_img: Image.Image, size: int = 256) -> Image.Image:
    """将源图居中裁剪为正方形，制作带柔和圆角与粉白双层描边的高清图标。"""
    # 留出少量外边距用于圆角边框，视觉上更干净耐看
    pad = max(4, size // 32)
    inner = size - pad * 2
    radius = int(inner * 0.24)

    # 居中裁剪并高质量缩放（偏向角色面部中心，略微上移 2% 保留猫耳与发饰）
    src = source_img.convert("RGBA")
    w, h = src.size
    side = min(w, h)
    left = (w - side) // 2
    top = max(0, int((h - side) * 0.35))
    cropped = src.crop((left, top, left + side, top + side))
    resized = ImageOps.fit(cropped, (inner, inner), method=Image.Resampling.LANCZOS)

    # 圆角遮罩
    mask = Image.new("L", (inner, inner), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle((0, 0, inner - 1, inner - 1), radius=radius, fill=255)

    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    # 外层微阴影
    shadow_draw = ImageDraw.Draw(canvas)
    shadow_draw.rounded_rectangle(
        (pad + 1, pad + 3, size - pad + 1, size - pad + 2),
        radius=radius,
        fill=(15, 18, 28, 70),
    )

    canvas.paste(resized, (pad, pad), mask)

    # 柔和双层描边（外层柔粉 + 内层半透白，桌面深浅壁纸都清晰）
    border_draw = ImageDraw.Draw(canvas)
    border_draw.rounded_rectangle(
        (pad, pad, size - pad - 1, size - pad - 1),
        radius=radius,
        outline=(255, 168, 198, 245),
        width=max(3, size // 42),
    )
    inset = pad + max(2, size // 64)
    border_draw.rounded_rectangle(
        (inset, inset, size - inset - 1, size - inset - 1),
        radius=max(4, radius - 3),
        outline=(255, 255, 255, 130),
        width=max(1, size // 128),
    )
    return canvas


def generate_icon(source_image: Path | None = None, path: Path = ICON_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if source_image and source_image.exists():
        shutil.copy2(source_image, SOURCE_IMAGE_PATH)

    if SOURCE_IMAGE_PATH.exists():
        with Image.open(SOURCE_IMAGE_PATH) as src:
            icon_256 = _build_rounded_avatar_icon(src, size=256)
    else:
        # 兜底矢量图标
        size = 256
        icon_256 = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(icon_256)
        draw.rounded_rectangle(
            (12, 12, 244, 244),
            radius=56,
            fill=(20, 24, 38, 255),
            outline=(255, 143, 177, 255),
            width=10,
        )
        draw.rounded_rectangle((48, 60, 208, 174), radius=34, fill=(255, 143, 177, 255))
        draw.polygon([(92, 170), (74, 206), (126, 170)], fill=(255, 143, 177, 255))
        for cx in (92, 128, 164):
            draw.ellipse((cx - 12, 105, cx + 12, 129), fill=(20, 24, 38, 255))

    icon_256.save(ICON_PNG_PATH, format="PNG")
    icon_256.save(
        path,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    return path


def _notify_shell_icon_refresh() -> None:
    if sys.platform != "win32":
        return
    try:
        SHCNE_ASSOCCHANGED = 0x08000000
        SHCNF_IDLIST = 0x0000
        ctypes.windll.shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, None, None)
    except Exception:
        pass


def create_desktop_shortcut(source_image: Path | None = None) -> Path:
    icon_file = generate_icon(source_image=source_image)
    python_exe = Path(sys.executable)
    pythonw_exe = python_exe.with_name("pythonw.exe")
    launcher = pythonw_exe if pythonw_exe.exists() else python_exe
    app_py = PROJECT_ROOT / "app.py"

    desktop = Path.home() / "Desktop"
    lnk_path = desktop / "Galgame陪玩搭子.lnk"

    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut('{str(lnk_path).replace(chr(39), chr(39)*2)}'); "
        f"$sc.TargetPath = '{str(launcher).replace(chr(39), chr(39)*2)}'; "
        f"$sc.Arguments = '\"{str(app_py).replace(chr(39), chr(39)*2)}\"'; "
        f"$sc.WorkingDirectory = '{str(PROJECT_ROOT).replace(chr(39), chr(39)*2)}'; "
        f"$sc.IconLocation = '{str(icon_file).replace(chr(39), chr(39)*2)},0'; "
        "$sc.Description = '启动 Galgame AI 透明陪玩留言窗'; "
        "$sc.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        check=True,
    )
    _notify_shell_icon_refresh()
    return lnk_path


if __name__ == "__main__":
    src_arg = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    shortcut = create_desktop_shortcut(source_image=src_arg)
    print(f"Created desktop shortcut: {shortcut}")
