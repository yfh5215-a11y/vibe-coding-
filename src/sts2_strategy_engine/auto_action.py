from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class AutoAction:
    """程序自动执行的操作（不经过 AI）。"""

    action: str
    reason: str
    card_index: int | None = None
    target_index: int | None = None
    option_index: int | None = None
