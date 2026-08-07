from __future__ import annotations

from typing import Any

_ACTION_NAME_FIELDS = ("action", "name", "type", "id", "action_type")

COMBAT_PLAYER_ACTIONS = frozenset({
    "play_card",
    "end_turn",
    "use_potion",
    "discard_potion",
})

COMBAT_PRIMARY_ACTIONS = frozenset({
    "play_card",
    "end_turn",
})

AI_BLOCKED_ACTIONS = frozenset({
    "save_and_quit",
    "abandon_run",
})

AUTO_HANDLE_SCREENS = frozenset({
    "MAP",
    "EVENT",
    "CARD_SELECTION",
    "SHOP",
    "CHARACTER_SELECT",
    "REST",
    "REWARD",
    "CHEST",
    "MODAL",
})

ACTIONS_REQUIRING_OPTION_INDEX = frozenset({
    "choose_map_node",
    "claim_reward",
    "choose_reward_card",
    "select_deck_card",
    "choose_treasure_relic",
    "choose_event_option",
    "choose_rest_option",
    "resolve_rewards",
    "skip_reward_cards",
    "buy_card",
    "buy_relic",
    "buy_potion",
    "use_potion",
    "discard_potion",
    "select_character",
})


def extract_action_name(item: Any) -> str | None:
    if isinstance(item, str):
        text = item.strip()
        return text.lower() if text else None
    if isinstance(item, dict):
        for field in _ACTION_NAME_FIELDS:
            value = item.get(field)
            if value is not None and str(value).strip():
                return str(value).strip().lower()
    return None


def normalize_action_item(item: Any) -> dict[str, Any] | None:
    name = extract_action_name(item)
    if not name:
        return None
    if isinstance(item, dict):
        normalized = dict(item)
    else:
        normalized = {}
    normalized["action"] = name
    if not normalized.get("name"):
        normalized["name"] = name
    return normalized


def normalize_available_actions(raw: list[Any] | None) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    normalized: list[dict[str, Any]] = []
    for item in raw:
        action = normalize_action_item(item)
        if action is not None:
            normalized.append(action)
    return normalized


def legal_action_names(actions: list[Any]) -> set[str]:
    return {
        name
        for item in actions
        if (name := extract_action_name(item)) is not None
    }


def has_valid_actions(actions: list[Any]) -> bool:
    return bool(legal_action_names(actions))


def filter_actions_for_ai(
    state: dict[str, Any],
    actions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """给 AI 的合法操作：屏蔽 save_and_quit / abandon_run，以及不应执行的 discard_potion。"""
    from .potion_policy import should_allow_discard_potion

    allow_discard = should_allow_discard_potion(state, actions)
    filtered: list[dict[str, Any]] = []
    for item in actions:
        name = extract_action_name(item)
        if not name or name in AI_BLOCKED_ACTIONS:
            continue
        if name == "discard_potion" and not allow_discard:
            continue
        if isinstance(item, dict):
            filtered.append(dict(item))
        else:
            filtered.append({"action": name, "name": name})
    return filtered


def is_combat_player_turn_ready(state: dict[str, Any], actions: list[Any]) -> bool:
    if str(state.get("screen", "")) != "COMBAT":
        return False
    names = legal_action_names(actions)
    return bool(names & COMBAT_PRIMARY_ACTIONS)


def is_ready_for_ai(state: dict[str, Any], actions: list[Any]) -> bool:
    names = legal_action_names(actions)
    if not names:
        return False
    screen = str(state.get("screen", "UNKNOWN"))
    if screen == "REST":
        return bool(names & {"choose_rest_option", "proceed"})
    if screen == "REWARD":
        return bool(names & {
            "resolve_rewards",
            "collect_rewards_and_proceed",
            "claim_reward",
            "choose_reward_card",
            "skip_reward_cards",
        })
    if screen == "CHEST":
        return bool(names & {"open_chest", "choose_treasure_relic", "proceed"})
    if screen == "MAP":
        map_data = state.get("map") or {}
        if map_data.get("is_traveling") is True:
            return False
        if map_data.get("is_travel_enabled") is False:
            return False
    if names & COMBAT_PRIMARY_ACTIONS and screen != "COMBAT":
        return False
    if screen == "COMBAT":
        from .combat_prep import is_combat_draw_transition

        if is_combat_draw_transition(state, actions):
            return False
        if not is_combat_player_turn_ready(state, actions):
            return False
        ai_actions = filter_actions_for_ai(state, actions if isinstance(actions, list) else [])
        return bool(legal_action_names(ai_actions))
    ai_actions = filter_actions_for_ai(state, actions if isinstance(actions, list) else [])
    return bool(legal_action_names(ai_actions))
