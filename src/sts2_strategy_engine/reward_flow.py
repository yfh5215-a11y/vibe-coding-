from __future__ import annotations

from typing import Any

from .auto_action import AutoAction
from .card_meta import build_card_survival_summary
from .potion_policy import try_auto_discard_potion_for_reward
from .card_synergy import analyze_deck_profile, describe_deck_engines, reward_synergy_bonus
from .deck_selection import (
    REWARD_SKIP_SCORE,
    build_reward_card_analysis,
    pick_reward_card,
    reward_card_score_detail,
    should_skip_reward_cards,
)


REWARD_CLAIM_PRIORITY: dict[str, int] = {
    "RELIC": 0,
    "GOLD": 1,
    "POTION": 2,
    "SPECIALCARD": 3,
    "REMOVECARD": 4,
    "LINKEDREWARDSET": 5,
    "CARD": 6,
}


class RewardFlow:
    """战斗奖励界面：自动领取金币/遗物/药水并智能选牌。"""

    def try_handle(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> AutoAction | None:
        if str(state.get("screen", "")) != "REWARD":
            return None

        discard = try_auto_discard_potion_for_reward(state, actions)
        if discard is not None:
            return discard

        names = {_action_name(item) for item in actions}
        reward = load_reward_state(state)

        if "choose_reward_card" in names:
            return _handle_card_reward(state, reward, names)

        if "skip_reward_cards" in names and _should_skip_card_reward(state, reward):
            _, skip_reason = _reward_skip_decision(state, reward)
            return AutoAction(
                "skip_reward_cards",
                reason=skip_reason or "三张奖励牌价值都偏低，跳过选牌",
            )

        if "resolve_rewards" in names:
            card_index = _resolve_card_choice_index(state, reward)
            reason = _resolve_reason(reward, card_index)
            return AutoAction(
                action="resolve_rewards",
                option_index=card_index,
                reason=reason,
            )

        if "collect_rewards_and_proceed" in names and not reward.get("pending_card_choice"):
            return AutoAction(
                "collect_rewards_and_proceed",
                reason="一键领取金币/药水/遗物并继续",
            )

        if "claim_reward" in names:
            pick = _next_claimable_reward(reward)
            if pick is not None:
                index = _optional_int(pick.get("index"))
                if index is not None:
                    reward_type = str(pick.get("reward_type") or "?")
                    desc = str(pick.get("description") or pick.get("line") or reward_type)
                    return AutoAction(
                        action="claim_reward",
                        option_index=index,
                        reason=f"领取奖励：{reward_type} {desc}",
                    )

        return None


def load_reward_state(state: dict[str, Any]) -> dict[str, Any]:
    reward = dict(state.get("reward") or {})
    agent_reward = (state.get("agent_view") or {}).get("reward")
    if isinstance(agent_reward, dict):
        if not reward.get("rewards"):
            reward["rewards"] = _normalize_reward_options(agent_reward.get("rewards") or [])
        if not reward.get("card_options") and not reward.get("cards"):
            cards = agent_reward.get("cards") or agent_reward.get("card_options") or []
            reward["card_options"] = _normalize_card_options(cards)
        for key in ("pending_card_choice", "can_proceed"):
            if key not in reward and key in agent_reward:
                reward[key] = agent_reward[key]
    if not reward.get("card_options"):
        cards = reward.get("cards") or []
        reward["card_options"] = _normalize_card_options(cards)
    if not reward.get("rewards"):
        reward["rewards"] = _normalize_reward_options(reward.get("rewards") or [])
    return reward


def build_reward_summary(state: dict[str, Any]) -> dict[str, Any]:
    reward = load_reward_state(state)
    run = state.get("run") or {}
    deck = [c for c in (run.get("deck") or []) if isinstance(c, dict)]
    cards = _card_options(reward)
    profile = analyze_deck_profile(deck)
    analysis = build_reward_card_analysis(cards, deck=deck, run=run) if cards else {}
    pick, score = pick_reward_card(cards, deck=deck, run=run) if cards else (None, None)
    _, synergy_reasons = reward_synergy_bonus(pick, profile) if pick else (0, [])
    survival_meta = build_card_survival_summary(cards, run=run, deck=deck) if cards else None
    return {
        "pending_card_choice": reward.get("pending_card_choice"),
        "can_proceed": reward.get("can_proceed"),
        "rewards": reward.get("rewards") or [],
        "card_options": cards,
        "deck_engines": describe_deck_engines(profile),
        "deck_balance": analysis.get("deck_balance"),
        "card_options_scored": analysis.get("card_options_scored") or [],
        "should_skip": analysis.get("should_skip"),
        "skip_reason": analysis.get("skip_reason"),
        "card_survival_meta": survival_meta,
        "recommended_card_index": pick.get("index") if pick else None,
        "recommended_card_score": score,
        "synergy_reasons": synergy_reasons,
    }


def _reward_skip_decision(
    state: dict[str, Any],
    reward: dict[str, Any],
) -> tuple[bool, str]:
    cards = _card_options(reward)
    if not cards:
        return False, ""
    run = state.get("run") or {}
    deck = [c for c in (run.get("deck") or []) if isinstance(c, dict)]
    return should_skip_reward_cards(cards, deck=deck, run=run)


def _format_pick_reason(
    card: dict[str, Any],
    score: int,
    *,
    deck: list[dict[str, Any]],
    run: dict[str, Any],
) -> str:
    name = str(card.get("name") or card.get("card_id") or "?")
    _, reasons = reward_card_score_detail(card, deck=deck, run=run)
    reason_hint = f"；{'、'.join(reasons)}" if reasons else ""
    return f"选择卡牌奖励：{name}（评分={score}{reason_hint}）"


def _handle_card_reward(
    state: dict[str, Any],
    reward: dict[str, Any],
    names: set[str | None],
) -> AutoAction | None:
    cards = _card_options(reward)
    if not cards:
        return None

    run = state.get("run") or {}
    deck = [c for c in (run.get("deck") or []) if isinstance(c, dict)]
    should_skip, skip_reason = _reward_skip_decision(state, reward)
    if should_skip and "skip_reward_cards" in names:
        return AutoAction(
            "skip_reward_cards",
            reason=skip_reason or "三张奖励牌价值都偏低，跳过选牌",
        )

    pick, score = pick_reward_card(cards, deck=deck, run=run)
    if pick is not None and score is not None and score >= REWARD_SKIP_SCORE:
        index = _optional_int(pick.get("index"))
        if index is not None:
            return AutoAction(
                action="choose_reward_card",
                option_index=index,
                reason=_format_pick_reason(pick, score, deck=deck, run=run),
            )

    if "skip_reward_cards" in names:
        return AutoAction(
            "skip_reward_cards",
            reason=skip_reason or "三张奖励牌价值都偏低，跳过选牌",
        )
    return None


def _resolve_card_choice_index(state: dict[str, Any], reward: dict[str, Any]) -> int | None:
    cards = _card_options(reward)
    if not cards and not reward.get("pending_card_choice"):
        return None

    if not cards:
        return None

    should_skip, _ = _reward_skip_decision(state, reward)
    if should_skip:
        return -1

    run = state.get("run") or {}
    deck = [c for c in (run.get("deck") or []) if isinstance(c, dict)]
    pick, score = pick_reward_card(cards, deck=deck, run=run)
    if pick is None or score is None or score < REWARD_SKIP_SCORE:
        return -1
    index = _optional_int(pick.get("index"))
    return index if index is not None else None


def _should_skip_card_reward(state: dict[str, Any], reward: dict[str, Any]) -> bool:
    should_skip, _ = _reward_skip_decision(state, reward)
    return should_skip


def _next_claimable_reward(reward: dict[str, Any]) -> dict[str, Any] | None:
    options = [
        opt for opt in (reward.get("rewards") or [])
        if isinstance(opt, dict) and opt.get("claimable") is not False
    ]
    if not options:
        options = [opt for opt in (reward.get("rewards") or []) if isinstance(opt, dict)]
    if not options:
        return None

    def sort_key(opt: dict[str, Any]) -> tuple[int, int]:
        reward_type = str(opt.get("reward_type") or _infer_reward_type(str(opt.get("line") or ""))).upper()
        priority = REWARD_CLAIM_PRIORITY.get(reward_type.replace(" ", ""), 9)
        index = _optional_int(opt.get("index")) or 99
        return priority, index

    options.sort(key=sort_key)
    for opt in options:
        reward_type = str(opt.get("reward_type") or "").upper()
        if reward_type == "CARD":
            continue
        if opt.get("claimable") is False:
            continue
        return opt
    return options[0] if options else None


def _resolve_reason(reward: dict[str, Any], card_index: int | None) -> str:
    if card_index == -1:
        return "resolve_rewards：领取非选牌奖励并跳过卡牌"
    if card_index is not None:
        return f"resolve_rewards：领取全部奖励并选择卡牌 index={card_index}"
    pending = reward.get("pending_card_choice")
    if pending:
        return "resolve_rewards：处理奖励流（含选牌）"
    return "resolve_rewards：自动领取全部战斗奖励"


def _card_options(reward: dict[str, Any]) -> list[dict[str, Any]]:
    raw = reward.get("card_options") or reward.get("cards") or []
    return _normalize_card_options(raw)


def _normalize_reward_options(raw: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        line = str(item.get("line") or item.get("description") or "")
        reward_type = str(item.get("reward_type") or _infer_reward_type(line))
        normalized.append({
            "index": _optional_int(item.get("index", item.get("i"))),
            "reward_type": reward_type,
            "description": item.get("description") or line,
            "line": line,
            "claimable": item.get("claimable", item.get("enabled", True)),
        })
    return normalized


def _normalize_card_options(raw: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        normalized.append({
            "index": _optional_int(item.get("index", item.get("i"))),
            "card_id": item.get("card_id") or item.get("id"),
            "name": item.get("name") or item.get("line") or item.get("card_id"),
            "upgraded": item.get("upgraded"),
            "card_type": item.get("card_type") or item.get("type"),
            "rarity": item.get("rarity"),
            "energy_cost": item.get("energy_cost"),
            "rules_text": item.get("rules_text") or item.get("rules"),
            "resolved_rules_text": item.get("resolved_rules_text"),
        })
    return normalized


def _infer_reward_type(text: str) -> str:
    lowered = text.lower()
    if lowered.startswith("gold") or "金币" in lowered:
        return "Gold"
    if lowered.startswith("potion") or "药水" in lowered:
        return "Potion"
    if lowered.startswith("relic") or "遗物" in lowered:
        return "Relic"
    if lowered.startswith("card") or "卡牌" in lowered:
        return "Card"
    return text.split(":", 1)[0].strip() if ":" in text else "Unknown"


def _action_name(item: Any) -> str | None:
    if isinstance(item, str):
        return item.strip().lower() or None
    if isinstance(item, dict):
        for key in ("action", "name", "type"):
            value = item.get(key)
            if value is not None and str(value).strip():
                return str(value).strip().lower()
    return None


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None
