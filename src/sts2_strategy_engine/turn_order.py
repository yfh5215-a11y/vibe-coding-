from __future__ import annotations

import re
from typing import Any

from .card_ref import (
    card_exhausts_on_play,
    draw_pile_top_card,
    normalize_card_id,
    should_dump_status_card,
)

# 已知「本回合先打其他牌后更强/更便宜」的牌
PAYOFF_AFTER_ATTACKS: frozenset[str] = frozenset({
    "FINISHER",
    "STOMP",
    "CONFLAGRATION",
})
PAYOFF_AFTER_SKILLS: frozenset[str] = frozenset({
    "LUNAR_BLAST",
    "PINPOINT",
})
PAYOFF_AFTER_BLOCK: frozenset[str] = frozenset({
    "BODY_SLAM",
})
PAYOFF_AFTER_ENERGY: frozenset[str] = frozenset({
    "HELIX_DRILL",
})
PAYOFF_AFTER_DRAW: frozenset[str] = frozenset({
    "DEATH_MARCH",
})
PAYOFF_AFTER_DISCARD: frozenset[str] = frozenset({
    "MEMENTO_MORI",
})
PAYOFF_AFTER_EXHAUST: frozenset[str] = frozenset({
    "EVIL_EYE",
})

EXHAUST_SETUP_CARD_IDS: frozenset[str] = frozenset({
    "HAVOC",
    "BURNING_PACT",
    "TRUE_GRIT",
    "OFFERING",
})

RULES_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "payoff_after_attacks",
        (
            r"for each attack.*played this turn",
            r"each attack already played",
            r"each other attack.*played this turn",
            r"costs?\s*\d*\s*less.*for each attack played",
            r"每.*攻击.*本回合",
            r"已打出的攻击",
        ),
    ),
    (
        "payoff_after_skills",
        (
            r"for each skill.*played this turn",
            r"each skill already played",
            r"costs?\s*\d*\s*less.*for each skill played",
            r"每.*技能.*本回合",
            r"已打出的技能",
        ),
    ),
    (
        "payoff_after_block",
        (
            r"damage equal to your.*block",
            r"deals?\s*\{?calculateddamage",
            r"等于.*格挡",
            r"与.*格挡.*相同",
        ),
    ),
    (
        "payoff_after_energy",
        (
            r"for each.*energy.*spent this turn",
            r"previously spent this turn",
            r"每.*能量.*本回合",
        ),
    ),
    (
        "payoff_after_draw",
        (
            r"each card drawn.*turn",
            r"drawn during your turn",
            r"本回合.*抽.*牌",
        ),
    ),
    (
        "payoff_after_discard",
        (
            r"discarded this turn",
            r"本回合.*弃",
        ),
    ),
    (
        "payoff_after_exhaust",
        (
            r"exhausted a card this turn",
            r"have exhausted",
            r"本回合.*消耗",
            r"已消耗",
        ),
    ),
)

KIND_NOTES: dict[str, str] = {
    "payoff_after_attacks": "先打出攻击牌，再打出此牌；数值随本回合已打攻击数变化",
    "payoff_after_skills": "先打出技能牌，再打出此牌；数值随本回合已打技能数变化",
    "payoff_after_block": "先打出格挡牌攒格挡，再打出此牌；伤害等于当前格挡",
    "payoff_after_energy": "先消耗能量打出其他牌，再打出此牌；伤害随本回合已用能量增加",
    "payoff_after_draw": "先打出抽牌，再打出此牌；伤害随本回合抽牌数增加",
    "payoff_after_discard": "先弃牌，再打出此牌；伤害随本回合弃牌数增加",
    "payoff_after_exhaust": "先打出能消耗牌的牌，再打出此牌以触发额外效果",
}

SETUP_BY_KIND: dict[str, str] = {
    "payoff_after_attacks": "attack",
    "payoff_after_skills": "skill",
    "payoff_after_block": "block",
    "payoff_after_energy": "any_before",
    "payoff_after_draw": "draw",
    "payoff_after_discard": "discard",
    "payoff_after_exhaust": "exhaust",
}


def build_turn_order_planning(state: dict[str, Any]) -> dict[str, Any] | None:
    combat = state.get("combat") or {}
    hand = combat.get("hand") or []
    if not isinstance(hand, list) or len(hand) <= 1:
        return None

    player = combat.get("player") or {}
    turn_stats = {
        "cards_played_this_turn": _optional_int(player.get("cards_played_this_turn")) or 0,
        "attacks_played_this_turn": _optional_int(player.get("attacks_played_this_turn")) or 0,
        "skills_played_this_turn": _optional_int(player.get("skills_played_this_turn")) or 0,
        "current_block": _optional_int(player.get("block")) or 0,
        "current_energy": _optional_int(player.get("energy")) or 0,
    }

    enriched: list[dict[str, Any]] = []
    for position, raw in enumerate(hand):
        if not isinstance(raw, dict):
            continue
        card = _enrich_hand_card(raw, position)
        dependency = classify_order_dependency(card)
        if dependency is not None:
            card["order_dependency"] = dependency
        enriched.append(card)

    order_dependent = [card for card in enriched if card.get("order_dependency")]
    if not order_dependent:
        return None

    suggested = _suggest_play_order(enriched, turn_stats, state=state)
    return {
        "rule": "部分卡牌在本回合打出其他牌后费用/伤害会变化；规划 turn_plan 时必须考虑出牌顺序",
        "turn_stats": turn_stats,
        "order_dependent_cards": [
            _format_order_dependent_card(card, turn_stats, enriched)
            for card in order_dependent
        ],
        "suggested_play_order": suggested,
        "planning_tips": _planning_tips(order_dependent),
    }


def classify_order_dependency(card: dict[str, Any]) -> dict[str, Any] | None:
    card_id = normalize_card_id(card.get("card_id"))
    if card_id in PAYOFF_AFTER_ATTACKS:
        return _dependency("payoff_after_attacks", card)
    if card_id in PAYOFF_AFTER_SKILLS:
        return _dependency("payoff_after_skills", card)
    if card_id in PAYOFF_AFTER_BLOCK:
        return _dependency("payoff_after_block", card)
    if card_id in PAYOFF_AFTER_ENERGY:
        return _dependency("payoff_after_energy", card)
    if card_id in PAYOFF_AFTER_DRAW:
        return _dependency("payoff_after_draw", card)
    if card_id in PAYOFF_AFTER_DISCARD:
        return _dependency("payoff_after_discard", card)
    if card_id in PAYOFF_AFTER_EXHAUST:
        return _dependency("payoff_after_exhaust", card)

    rules = str(card.get("rules_text") or "").lower()
    for kind, patterns in RULES_PATTERNS:
        if any(re.search(pattern, rules, flags=re.IGNORECASE) for pattern in patterns):
            return _dependency(kind, card)
    return None


def _dependency(kind: str, card: dict[str, Any]) -> dict[str, Any]:
    setup = SETUP_BY_KIND.get(kind, "any_before")
    return {
        "kind": kind,
        "play_after": setup,
        "planning_note": KIND_NOTES.get(kind, "先打出能强化此牌的牌，再打出此牌"),
        "dynamic_values": _summarize_dynamic_values(card.get("dynamic_values")),
    }


def _suggest_play_order(cards: list[dict[str, Any]], turn_stats: dict[str, Any], *, state: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    payoffs = [card for card in cards if card.get("order_dependency")]
    payoff_kinds = {card["order_dependency"]["kind"] for card in payoffs}

    setup_attacks = _filter_setup(cards, payoffs, _is_attack_card)
    setup_skills = _filter_setup(cards, payoffs, _is_skill_card)
    setup_blocks = _filter_setup(cards, payoffs, _is_block_card)
    setup_draws = _filter_setup(cards, payoffs, _is_draw_card)
    setup_exhaust = _filter_exhaust_setup(cards, payoffs)
    setup_status_exhaust = _filter_hand_status_exhaust(cards, payoffs)
    setup_status_exhaust_early = [
        card for card in setup_status_exhaust
        if normalize_card_id(card.get("card_id")) != "SLIMED"
    ]
    setup_slimed = [
        card for card in setup_status_exhaust
        if normalize_card_id(card.get("card_id")) == "SLIMED"
    ]

    ordered: list[dict[str, Any]] = []
    if setup_status_exhaust_early:
        ordered.extend(_sort_setup(setup_status_exhaust_early, turn_stats, state=state))
    if "payoff_after_exhaust" in payoff_kinds:
        ordered.extend(_sort_setup(setup_exhaust, turn_stats, state=state))
    if "payoff_after_block" in payoff_kinds:
        ordered.extend(_sort_setup(setup_blocks, turn_stats, state=state))
    if "payoff_after_attacks" in payoff_kinds:
        ordered.extend(_sort_setup(setup_attacks, turn_stats, state=state))
    if "payoff_after_skills" in payoff_kinds:
        ordered.extend(_sort_setup(setup_skills, turn_stats, state=state))
    if "payoff_after_draw" in payoff_kinds:
        ordered.extend(_sort_setup(setup_draws, turn_stats, state=state))

    ordered.extend(_sort_payoffs(payoffs, turn_stats, cards))

    seen = {card["card_index"] for card in ordered}
    remaining = [card for card in cards if card["card_index"] not in seen]
    ordered.extend(_sort_setup(remaining, turn_stats, state=state))

    if setup_slimed:
        ordered.extend(_sort_setup(setup_slimed, turn_stats, state=state))

    return [
        {
            "step": index + 1,
            "card_index": card["card_index"],
            "card_id": card.get("card_id"),
            "name": card.get("name"),
            "reason": _step_reason(card, payoff_kinds),
        }
        for index, card in enumerate(ordered)
    ]


def _format_order_dependent_card(
    card: dict[str, Any],
    turn_stats: dict[str, Any],
    all_cards: list[dict[str, Any]],
) -> dict[str, Any]:
    dependency = card["order_dependency"]
    kind = dependency["kind"]
    entry: dict[str, Any] = {
        "card_index": card["card_index"],
        "card_id": card.get("card_id"),
        "name": card.get("name"),
        "energy_cost": card.get("energy_cost"),
        "kind": kind,
        "play_after": dependency["play_after"],
        "planning_note": dependency["planning_note"],
        "dynamic_values": dependency.get("dynamic_values"),
    }

    projection = _project_values(card, kind, turn_stats, all_cards)
    if projection:
        entry["projected_if_optimal_order"] = projection
    return entry


def _project_values(
    card: dict[str, Any],
    kind: str,
    turn_stats: dict[str, Any],
    all_cards: list[dict[str, Any]],
) -> dict[str, Any] | None:
    attacks_in_hand = sum(1 for item in all_cards if _is_attack_card(item) and not item.get("order_dependency"))
    skills_in_hand = sum(1 for item in all_cards if _is_skill_card(item) and not item.get("order_dependency"))
    block_in_hand = sum(_block_value(item) for item in all_cards if _is_block_card(item))

    attacks_played = turn_stats["attacks_played_this_turn"]
    skills_played = turn_stats["skills_played_this_turn"]
    base_cost = _optional_int(card.get("energy_cost")) or 0

    if kind == "payoff_after_attacks":
        total_attacks = attacks_played + attacks_in_hand
        per_hit = _dynamic_int(card, ("Damage", "CalculatedDamage")) or 6
        return {
            "attacks_before_this_card": total_attacks,
            "projected_hits_or_damage_multiplier": total_attacks,
            "projected_total_damage_hint": per_hit * max(total_attacks, 0),
            "projected_energy_cost_hint": max(0, base_cost - total_attacks),
        }
    if kind == "payoff_after_skills":
        total_skills = skills_played + skills_in_hand
        per_hit = _dynamic_int(card, ("Damage", "CalculatedHits")) or 4
        return {
            "skills_before_this_card": total_skills,
            "projected_hits_or_damage_multiplier": total_skills,
            "projected_total_damage_hint": per_hit * max(total_skills, 0),
            "projected_energy_cost_hint": max(0, base_cost - total_skills),
        }
    if kind == "payoff_after_block":
        projected_block = turn_stats["current_block"] + block_in_hand
        return {
            "projected_block_before_play": projected_block,
            "projected_damage_hint": projected_block,
        }
    return None


def _planning_tips(order_dependent: list[dict[str, Any]]) -> list[str]:
    tips: list[str] = []
    kinds = {card["order_dependency"]["kind"] for card in order_dependent}
    if "payoff_after_attacks" in kinds:
        tips.append("手牌有终结技/踩踏/焚身等：先打攻击牌，最后打它们以最大化伤害或降低费用")
    if "payoff_after_skills" in kinds:
        tips.append("手牌有依赖技能计数的牌：先打技能牌，再打它们")
    if "payoff_after_block" in kinds:
        tips.append("手牌有全身撞击：先打格挡牌，再打全身撞击")
    if "payoff_after_energy" in kinds:
        tips.append("手牌有螺旋钻等：先消耗能量打出其他牌，最后打出螺旋钻")
    if "payoff_after_exhaust" in kinds:
        tips.append("手牌有邪眼等：先打出破灭/消耗牌，再打出邪眼以获得双倍格挡")
    tips.append("非虚无状态/诅咒牌应尽快消耗或弃置；虚无状态牌回合末自动消散，不必专门处理")
    if len(order_dependent) > 1:
        tips.append("多张顺序依赖牌同时存在时，先完成 setup（攻击/技能/格挡），再按 suggested_play_order 打出 payoff 牌")
    return tips


def _enrich_hand_card(raw: dict[str, Any], position: int) -> dict[str, Any]:
    card_index = _optional_int(raw.get("index"))
    if card_index is None:
        card_index = _optional_int(raw.get("i"))
    if card_index is None:
        card_index = position

    return {
        "card_index": card_index,
        "card_id": _optional_str(raw.get("card_id")),
        "name": _optional_str(raw.get("name")),
        "card_type": _optional_str(raw.get("card_type")),
        "playable": raw.get("playable", True) is not False,
        "energy_cost": _optional_int(raw.get("energy_cost")),
        "costs_x": raw.get("costs_x") is True or raw.get("is_x_cost") is True,
        "rules_text": _optional_str(raw.get("resolved_rules_text") or raw.get("rules_text")),
        "dynamic_values": raw.get("dynamic_values"),
    }


def _summarize_dynamic_values(values: Any) -> list[dict[str, Any]] | None:
    if not isinstance(values, list) or not values:
        return None
    summary: list[dict[str, Any]] = []
    for item in values:
        if not isinstance(item, dict):
            continue
        name = _optional_str(item.get("name"))
        if not name:
            continue
        summary.append({
            "name": name,
            "current_value": _optional_int(item.get("current_value")),
            "base_value": _optional_int(item.get("base_value")),
            "is_modified": item.get("is_modified") is True,
        })
    return summary or None


def _filter_setup(
    cards: list[dict[str, Any]],
    payoffs: list[dict[str, Any]],
    predicate: Any,
) -> list[dict[str, Any]]:
    payoff_indices = {card["card_index"] for card in payoffs}
    return [card for card in cards if card["card_index"] not in payoff_indices and predicate(card)]


def _filter_hand_status_exhaust(
    cards: list[dict[str, Any]],
    payoffs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    payoff_indices = {card["card_index"] for card in payoffs}
    return [
        card for card in cards
        if card["card_index"] not in payoff_indices
        and should_dump_status_card(card)
        and card.get("playable") is not False
        and card_exhausts_on_play(card)
    ]


def _filter_exhaust_setup(
    cards: list[dict[str, Any]],
    payoffs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    payoff_indices = {card["card_index"] for card in payoffs}
    return [
        card for card in cards
        if card["card_index"] not in payoff_indices
        and normalize_card_id(card.get("card_id")) in EXHAUST_SETUP_CARD_IDS
    ]


def _sort_setup(cards: list[dict[str, Any]], turn_stats: dict[str, Any] | None = None, *, state: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    from .card_ref import effective_card_energy_cost, estimate_card_play_value, is_power_card
    from .combat_policy import defense_priority_level

    current_energy = turn_stats.get("current_energy") if turn_stats else None
    defense_priority = defense_priority_level(state) if state is not None else None

    def disposal_tier(card: dict[str, Any]) -> int:
        if state is None:
            return 1
        card_id = normalize_card_id(card.get("card_id"))
        if card_id == "HAVOC":
            top = draw_pile_top_card(state)
            if top is not None and should_dump_status_card(top):
                return 0
        if should_dump_status_card(card) and card_exhausts_on_play(card):
            return 0
        return 1

    def category(card: dict[str, Any]) -> int:
        if defense_priority == "high":
            if _is_block_card(card):
                return 0
            if is_power_card(card):
                return 1
            if _is_skill_card(card):
                return 1
            if _is_attack_card(card):
                return 3
            return 2
        if defense_priority == "moderate":
            if _is_attack_card(card):
                return 0
            if is_power_card(card):
                return 1
            if _is_skill_card(card):
                return 1
            if _is_block_card(card):
                return 2
            return 2
        if _is_attack_card(card):
            return 0
        if is_power_card(card):
            return 0
        if _is_skill_card(card):
            return 1
        return 2

    return sorted(
        cards,
        key=lambda card: (
            disposal_tier(card),
            category(card),
            effective_card_energy_cost(card, current_energy),
            -estimate_card_play_value(card, state),
            card["card_index"],
        ),
    )


def _sort_payoffs(
    payoffs: list[dict[str, Any]],
    turn_stats: dict[str, Any],
    all_cards: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    priority = {
        "payoff_after_block": 0,
        "payoff_after_exhaust": 0,
        "payoff_after_attacks": 1,
        "payoff_after_skills": 1,
        "payoff_after_draw": 2,
        "payoff_after_discard": 2,
        "payoff_after_energy": 3,
    }
    return sorted(
        payoffs,
        key=lambda card: (
            priority.get(card["order_dependency"]["kind"], 9),
            -(_projected_value(card, turn_stats, all_cards)),
            card["card_index"],
        ),
    )


def _projected_value(
    card: dict[str, Any],
    turn_stats: dict[str, Any],
    all_cards: list[dict[str, Any]],
) -> int:
    projection = _project_values(card, card["order_dependency"]["kind"], turn_stats, all_cards)
    if not projection:
        return 0
    return (
        _optional_int(projection.get("projected_total_damage_hint"))
        or _optional_int(projection.get("projected_damage_hint"))
        or 0
    )


def _step_reason(card: dict[str, Any], payoff_kinds: set[str]) -> str:
    dependency = card.get("order_dependency")
    if dependency:
        return dependency["planning_note"]
    if "payoff_after_block" in payoff_kinds and _is_block_card(card):
        return "先攒格挡，再打出全身撞击类牌"
    if "payoff_after_attacks" in payoff_kinds and _is_attack_card(card):
        return "先打攻击牌，强化终结技/踩踏等"
    if "payoff_after_skills" in payoff_kinds and _is_skill_card(card):
        return "先打技能牌，强化依赖技能计数的牌"
    if "payoff_after_draw" in payoff_kinds and _is_draw_card(card):
        return "先抽牌，强化依赖抽牌计数的牌"
    return "补位出牌"


def is_attack_card(card: dict[str, Any]) -> bool:
    return _is_attack_card(card)


def is_skill_card(card: dict[str, Any]) -> bool:
    return _is_skill_card(card)


def is_block_card(card: dict[str, Any]) -> bool:
    return _is_block_card(card)


def is_draw_card(card: dict[str, Any]) -> bool:
    return _is_draw_card(card)


def _is_attack_card(card: dict[str, Any]) -> bool:
    card_type = str(card.get("card_type") or "").lower()
    if card_type == "attack":
        return True
    card_id = normalize_card_id(card.get("card_id"))
    if card_id and ("STRIKE" in card_id or card_id.endswith("_ATTACK")):
        return True
    rules = str(card.get("rules_text") or "").lower()
    return "deal" in rules and "damage" in rules and "block" not in rules.split("damage")[0]


def _is_skill_card(card: dict[str, Any]) -> bool:
    card_type = str(card.get("card_type") or "").lower()
    if card_type == "skill":
        return True
    rules = str(card.get("rules_text") or "").lower()
    return "draw" in rules or "抽" in rules or "skill" in rules


def _is_block_card(card: dict[str, Any]) -> bool:
    card_id = normalize_card_id(card.get("card_id"))
    if card_id and ("DEFEND" in card_id or "BLOCK" in card_id):
        return True
    rules = str(card.get("rules_text") or "").lower()
    return "gain" in rules and "block" in rules or "格挡" in rules


def _is_draw_card(card: dict[str, Any]) -> bool:
    rules = str(card.get("rules_text") or "").lower()
    return "draw" in rules or "抽" in rules


def _block_value(card: dict[str, Any]) -> int:
    return _dynamic_int(card, ("Block",)) or 0


def _dynamic_int(card: dict[str, Any], names: tuple[str, ...]) -> int | None:
    for item in card.get("dynamic_values") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if name not in names:
            continue
        value = _optional_int(item.get("current_value")) or _optional_int(item.get("base_value"))
        if value is not None:
            return value
    return None


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return None
