from __future__ import annotations

import subprocess
import sys

# 常见 STS2 进程名（Steam / 本地安装）
_STS2_PROCESS_NAMES: tuple[str, ...] = (
    "SlayTheSpire2.exe",
    "Slay the Spire 2.exe",
)


def close_sts2_game() -> tuple[bool, str]:
    """尝试关闭 Slay the Spire 2 客户端（仅 Windows taskkill）。"""
    if sys.platform != "win32":
        return False, "当前系统非 Windows，无法自动关闭游戏进程"

    closed: list[str] = []
    for name in _STS2_PROCESS_NAMES:
        result = subprocess.run(
            ["taskkill", "/IM", name, "/F"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode == 0:
            closed.append(name)

    if closed:
        return True, f"已关闭游戏进程: {', '.join(closed)}"
    return False, "未找到可关闭的 STS2 游戏进程（可能已退出）"
