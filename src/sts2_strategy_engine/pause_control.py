from __future__ import annotations

import sys
import time
from collections.abc import Callable


class PauseController:
    """控制台热键暂停：默认按 P 切换暂停/继续。"""

    def __init__(
        self,
        key: str = "p",
        *,
        enabled: bool = True,
        on_resume: Callable[[], None] | None = None,
    ) -> None:
        self._key = (key[:1] or "p").lower()
        self._enabled = enabled
        self._paused = False
        self._on_resume = on_resume
        self._backend = _KeyboardBackend.create()

    @property
    def enabled(self) -> bool:
        return self._enabled and self._backend.available

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def key_label(self) -> str:
        return self._key.upper()

    def tick(self) -> None:
        """每轮主循环开头调用：检测按键，暂停时阻塞直到再按一次。"""
        if not self.enabled:
            return

        self._poll_toggle()
        while self._paused:
            time.sleep(0.08)
            if self._poll_toggle():
                break

    def sleep(self, seconds: float) -> None:
        """可中断的 sleep：暂停期间不会傻等整段 delay。"""
        if seconds <= 0 or not self.enabled:
            time.sleep(seconds)
            return

        deadline = time.monotonic() + seconds
        while True:
            self.tick()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.08, remaining))

    def _poll_toggle(self) -> bool:
        if self._backend.read_key() != self._key:
            return False

        self._paused = not self._paused
        if self._paused:
            print(
                f"\n{'=' * 50}\n"
                f"[暂停] 已暂停（按 {self.key_label} 继续）\n"
                f"  · 可修改 config/decision_points.json\n"
                f"  · 可让我改代码后执行: python -m pip install -e .\n"
                f"  · 继续时会自动重新加载策略配置\n"
                f"  · 若改了 Python 源码，建议暂停后 Ctrl+C 退出再重新 python main.py\n"
                f"{'=' * 50}"
            )
        else:
            print(f"\n[继续] 程序恢复运行（按 {self.key_label} 可再次暂停）")
            if self._on_resume is not None:
                self._on_resume()
        return not self._paused


class _KeyboardBackend:
    def __init__(self, available: bool) -> None:
        self.available = available

    @classmethod
    def create(cls) -> _KeyboardBackend:
        if sys.platform == "win32":
            return _WindowsKeyboardBackend()
        return _KeyboardBackend(available=False)

    def read_key(self) -> str | None:
        return None


class _WindowsKeyboardBackend(_KeyboardBackend):
    def __init__(self) -> None:
        super().__init__(available=True)
        import msvcrt  # noqa: PLC0415

        self._msvcrt = msvcrt

    def read_key(self) -> str | None:
        if not self._msvcrt.kbhit():
            return None
        raw = self._msvcrt.getch()
        if raw in {b"\x00", b"\xe0"}:
            if self._msvcrt.kbhit():
                self._msvcrt.getch()
            return None
        try:
            text = raw.decode("utf-8", errors="ignore")
        except Exception:  # noqa: BLE001
            return None
        return text.lower() if text else None
