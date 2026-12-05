"""生成应用图标并在 Windows 桌面创建无黑框一键启动快捷方式。"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = PROJECT_ROOT / "assets"
ICON_PATH = ASSETS_DIR / "app_icon.ico"


def generate_icon(path: Path = ICON_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 圆角深色底 + 粉紫描边
    draw.rounded_rectangle((12, 12, 244, 244), radius=56, fill=(20, 24, 38, 255), outline=(255, 143, 177, 255), width=10)
    # 对话气泡主体
    draw.rounded_rectangle((48, 60, 208, 174), radius=34, fill=(255, 143, 177, 255))
    draw.polygon([(92, 170), (74, 206), (126, 170)], fill=(255, 143, 177, 255))
    # 气泡内三个圆点（呼应打字动画）
    for cx in (92, 128, 164):
        draw.ellipse((cx - 12, 105, cx + 12, 129), fill=(20, 24, 38, 255))

    img.save(
        path,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    return path


def create_desktop_shortcut() -> Path:
    icon_file = generate_icon()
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
    return lnk_path


if __name__ == "__main__":
    shortcut = create_desktop_shortcut()
    print(f"Created desktop shortcut: {shortcut}")
