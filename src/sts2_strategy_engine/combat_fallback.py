from __future__ import annotations

from typing import Any

from .action_utils import AI_BLOCKED_ACTIONS, extract_action_name, filter_actions_for_ai, legal_action_names
from .card_ref import card_is_affordable, card_play_sort_key, expand_available_actions, iter_hand_cards, pick_combat_target_heuristic, player_energy, validate_play_card
from .combat_policy import defense_priority_level
from .strategy_engine import StrategyDecision


def fallback_combat_decision(
    state: dict[str, Any],
    available_actions: list[dict[str, Any]],
) -> StrategyDecision | None:
    """AI 失败或犹豫时：尽量出牌，没有可出的牌就 end_turn。绝不 save_and_quit。"""
    ai_actions = filter_actions_for_ai(state, available_actions)
    names = legal_action_names(ai_actions)
    if not names or names <= AI_BLOCKED_ACTIONS:
        return None

    if "play_card" in names:
        play = _pick_play_card(state, available_actions)
        if play is not None:
            defense_priority = defense_priority_level(state)
            if defense_priority == "high":
                reason = "兜底：优先格挡/减战损出牌"
            elif defense_priority == "moderate":
                reason = "兜底：精英适度攻防并用"
            else:
                reason = "兜底：优先打出可出牌"
            return StrategyDecision(
                action="play_card",
                card_index=play["card_index"],
                target_index=play.get("target_index"),
                reason=reason,
                screen_summary="战斗兜底出牌",
            )

    if "end_turn" in names:
        return StrategyDecision(
            action="end_turn",
            reason="兜底：无牌可出或能量已用完，结束回合",
            screen_summary="战斗兜底结束回合",
        )

    return None


def _pick_play_card(
    state: dict[str, Any],
    available_actions: list[dict[str, Any]],
) -> dict[str, int] | None:
    combat = state.get("combat") or {}
    hand = iter_hand_cards(state)
    by_index = {card["index"]: card for card in hand}

    energy = player_energy(state)
    candidates: list[dict[str, Any]] = []
    for item in expand_available_actions(state, available_actions):
        if extract_action_name(item) != "play_card":
            continue
        card_index = _optional_int(item.get("card_index"))
        if card_index is None or card_index not in by_index:
            continue
        card = by_index[card_index]
        if not card["playable"]:
            continue
        if not card_is_affordable(card, energy):
            continue
        from .combat_policy import should_avoid_self_damage_card

        if should_avoid_self_damage_card(state, card):
            continue
        target_index = _default_target(card, state)
        if not validate_play_card(state, card_index, target_index):
            continue
        candidates.append({
            "card_index": card_index,
            "target_index": target_index,
            "card": card,
            "priority": card_play_sort_key(card, state),
        })

    if not candidates:
        return None

    candidates.sort(key=lambda item: item["priority"])
    best = candidates[0]
    result: dict[str, int] = {"card_index": best["card_index"]}
    if best.get("target_index") is not None:
        result["target_index"] = best["target_index"]
    return result


def _default_target(card: dict[str, Any], state: dict[str, Any]) -> int | None:
    if not card["requires_target"]:
        return None
    preferred = pick_combat_target_heuristic(state)
    valid_targets = card.get("valid_target_indices") or []
    if preferred is not None:
        if not valid_targets or preferred in valid_targets:
            return preferred
    if isinstance(valid_targets, list) and valid_targets:
        first = valid_targets[0]
        if isinstance(first, int):
            return first
    return preferred if preferred is not None else 0


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None
