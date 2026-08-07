from __future__ import annotations

from dataclasses import dataclass, field

from typing import Any

from .card_ref import normalize_card_id


# 奖励选牌：已有引擎时，优先拿能联动的牌
SHIV_ENGINE_REWARD_BOOST: dict[str, int] = {
    "ACCURACY": 48,
    "PHANTOM_BLADES": 42,
    "INFINITE_BLADES": 32,
    "BLADE_DANCE": 28,
    "CLOAK_AND_DAGGER": 22,
    "SHIV": 18,
}

FEEL_NO_PAIN_REWARD_BOOST: dict[str, int] = {
    "CORRUPTION": 40,
    "BURNING_PACT": 34,
    "OFFERING": 34,
    "FEEDING_FRENZY": 28,
    "TRUE_GRIT": 26,
    "SENTINEL": 24,
}

SHIV_GENERATOR_CARD_IDS: frozenset[str] = frozenset({
    "BLADE_DANCE",
    "CLOAK_AND_DAGGER",
    "INFINITE_BLADES",
    "SHIV",
})


@dataclass(slots=True)
class DeckProfile:
    shiv_count: int = 0
    shiv_generator_count: int = 0
    exhaust_count: int = 0
    has_feel_no_pain: bool = False
    active_engines: list[str] = field(default_factory=list)


def analyze_deck_profile(deck: list[dict[str, Any]]) -> DeckProfile:
    shiv_count = 0
    shiv_generator_count = 0
    exhaust_count = 0
    has_feel_no_pain = False

    for card in deck:
        if not isinstance(card, dict):
            continue
        card_id = normalize_card_id(card.get("card_id"))
        if card_id == "FEEL_NO_PAIN":
            has_feel_no_pain = True
        if _is_shiv_card(card):
            shiv_count += 1
        if _generates_shiv(card):
            shiv_generator_count += 1
        if _has_exhaust(card):
            exhaust_count += 1

    engines: list[str] = []
    if shiv_count > 0 or shiv_generator_count >= 2:
        engines.append("shiv")
    if has_feel_no_pain:
        engines.append("feel_no_pain")
    elif exhaust_count >= 3:
        engines.append("exhaust")

    return DeckProfile(
        shiv_count=shiv_count,
        shiv_generator_count=shiv_generator_count,
        exhaust_count=exhaust_count,
        has_feel_no_pain=has_feel_no_pain,
        active_engines=engines,
    )


def reward_synergy_bonus(
    card: dict[str, Any],
    profile: DeckProfile,
) -> tuple[int, list[str]]:
    bonus = 0
    reasons: list[str] = []
    card_id = normalize_card_id(card.get("card_id"))

    if "shiv" in profile.active_engines:
        if card_id in SHIV_ENGINE_REWARD_BOOST:
            value = SHIV_ENGINE_REWARD_BOOST[card_id]
            bonus += value
            reasons.append(f"小刀联动+{value}")
        elif _generates_shiv(card):
            bonus += 16
            reasons.append("补充小刀来源+16")
        elif _buffs_shiv(card):
            bonus += 12
            reasons.append("强化小刀+12")

    if profile.has_feel_no_pain:
        if card_id in FEEL_NO_PAIN_REWARD_BOOST:
            value = FEEL_NO_PAIN_REWARD_BOOST[card_id]
            bonus += value
            reasons.append(f"无惧疼痛联动+{value}")
        elif _has_exhaust(card):
            bonus += 36
            reasons.append("无惧疼痛×消耗牌+36")
    elif "exhaust" in profile.active_engines and _has_exhaust(card):
        bonus += 14
        reasons.append("消耗体系+14")

    return bonus, reasons


def describe_deck_engines(profile: DeckProfile) -> str:
    if not profile.active_engines:
        return "无明显联动轴"
    labels: list[str] = []
    if "shiv" in profile.active_engines:
        labels.append(f"小刀轴(小刀{profile.shiv_count}张/产刀{profile.shiv_generator_count}张)")
    if profile.has_feel_no_pain:
        labels.append("无惧疼痛消耗轴")
    elif "exhaust" in profile.active_engines:
        labels.append(f"消耗牌{profile.exhaust_count}张")
    return "；".join(labels)


def _rules(card: dict[str, Any]) -> str:
    return str(
        card.get("resolved_rules_text")
        or card.get("rules_text")
        or card.get("rules")
        or ""
    ).lower()


def _is_shiv_card(card: dict[str, Any]) -> bool:
    return normalize_card_id(card.get("card_id")) == "SHIV"


def _generates_shiv(card: dict[str, Any]) -> bool:
    card_id = normalize_card_id(card.get("card_id"))
    if card_id in SHIV_GENERATOR_CARD_IDS:
        return True
    rules = _rules(card)
    return "add" in rules and "shiv" in rules


def _buffs_shiv(card: dict[str, Any]) -> bool:
    rules = _rules(card)
    return "shiv" in rules and ("damage" in rules or "additional" in rules or "retain" in rules)


def _has_exhaust(card: dict[str, Any]) -> bool:
    rules = _rules(card)
    if "exhaust" in rules or "消耗" in rules:
        return True
    keywords = card.get("keywords")
    if isinstance(keywords, list):
        return any("exhaust" in str(keyword).lower() for keyword in keywords)
    return False
