from __future__ import annotations

from typing import Any

from .action_utils import legal_action_names
from .auto_action import AutoAction
from .potion_policy import (
    LOST_HP_REGEN_THRESHOLD,
    try_auto_use_potion,
    try_auto_use_potion_before_play_card,
)


def try_auto_combat_prep(
    state: dict[str, Any],
    actions: list[dict[str, Any]],
) -> AutoAction | None:
    """战斗入场/抽牌过渡：等待 play_card 就绪，不做任何操作。"""
    if str(state.get("screen", "")) != "COMBAT":
        return None

    if is_combat_draw_transition(state, actions):
        return None

    return None


def try_auto_combat_regen_potion(
    state: dict[str, Any],
    actions: list[dict[str, Any]],
) -> AutoAction | None:
    """战斗第一回合：Boss/精英才优先开局增益药水，普通战尽量留存。"""
    return try_auto_use_potion(state, actions, phase="turn_start")


def try_auto_combat_early_potion(
    state: dict[str, Any],
    actions: list[dict[str, Any]],
) -> AutoAction | None:
    """回合初：仅 Boss/精英在缺能量出牌时用卡牌/能量药。"""
    return try_auto_use_potion(state, actions, phase="early_turn")


def try_auto_combat_potion_before_play_card(
    state: dict[str, Any],
    actions: list[dict[str, Any]],
    *,
    card_id: str | None = None,
    card_index: int | None = None,
) -> AutoAction | None:
    """打出攻击/防御牌前：肌肉药水补伤害缺口，速度药水补格挡缺口。"""
    return try_auto_use_potion_before_play_card(
        state,
        actions,
        card_id=card_id,
        card_index=card_index,
    )


def try_auto_combat_potion_before_end_turn(
    state: dict[str, Any],
    actions: list[dict[str, Any]],
) -> AutoAction | None:
    """出牌后、end_turn 前：致死风险或大量失血时 use_potion。"""
    return try_auto_use_potion(state, actions, phase="before_end_turn")


def try_auto_combat_lethal_energy_potion(
    state: dict[str, Any],
    actions: list[dict[str, Any]],
    *,
    energy_needed: int = 1,
) -> AutoAction | None:
    """斩杀线执行前：自动饮用能量药水补足缺口（不依赖计划中的 use_potion 步骤）。"""
    from .potion_policy import try_auto_lethal_energy_potion_for_kill_plan

    return try_auto_lethal_energy_potion_for_kill_plan(
        state,
        actions,
        energy_needed=energy_needed,
    )


def is_combat_draw_transition(state: dict[str, Any], actions: list[Any]) -> bool:
    """战斗入场/抽牌动画：尚无 play_card/end_turn，应等待而非做其它操作。"""
    if str(state.get("screen", "")) != "COMBAT":
        return False

    names = legal_action_names(actions)
    return not bool(names & {"play_card", "end_turn"})


# 兼容旧引用
REGEN_POTION_ID = "REGEN_POTION"
LOST_HP_REGEN_THRESHOLD = LOST_HP_REGEN_THRESHOLD
