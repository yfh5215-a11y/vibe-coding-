from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .auto_action import AutoAction
from .deck_selection import (
    build_selection_summary,
    describe_combat_pick_context,
    describe_exhaust_pick_context,
    filter_selectable_cards,
    infer_deck_selection_intent,
    is_combat_tempo_selection,
    load_selection,
    parse_required_selection_count,
    parse_selected_indices,
    pick_deck_card,
)
from .map_flow import estimate_upcoming_shops


@dataclass(slots=True)
class EventPickContext:
    hp: int
    max_hp: int
    hp_ratio: float
    gold: int
    floor: int
    shop_ahead: int
    shop_hint: str
    deck: list[dict[str, Any]]
    has_junk: bool


_BLOCKED_EVENT_OPTIONS: dict[str, frozenset[str]] = {
    "BYRDONIS_NEST": frozenset({"TAKE"}),
}

# 基于 run 统计的软偏好（样本量小，作 tie-break 用）
NEOW_CHOICE_BONUS: dict[str, int] = {
    "失物盒": 12, "LOST_COFFER": 12,
    "诅咒珍珠": 8, "CURSED_PEARL": 8,
    "精准剪刀": 4, "PRECISE_SCISSORS": 4,
    "不稳定剪刀": 4, "PRECARIOUS_SHEARS": 4,
    "新叶": 6, "NEW_LEAF": 6,
    "神秘卷轴": 4, "ARCANE_SCROLL": 4,
    "卷轴盒": 2, "SCROLL_BOXES": 2,
    "金色珍珠": -5, "GOLDEN_PEARL": -5,
    "铅制镇纸": -3, "LEAD_PAPERWEIGHT": -3,
    "熔岩石": -3, "LAVA_ROCK": -3,
    "Neow之怒": -8, "NEOWS_TORMENT": -8,
}

ACT1_BOSS_RELIC_BONUS: dict[str, int] = {
    "营养汤": 18, "NUTRITIOUS_SOUP": 18,
    "大～抱抱": 8, "BIIIG_HUG": 8,
    "非常热可可": 6, "VERY_HOT_COCOA": 6,
    "暖手宝": 5, "TOASTY_MITTENS": 5,
    "美味饼干": 0, "YUMMY_COOKIE": 0,
    "故事书": 2, "STORYBOOK": 2,
    "黄金印章": 2, "SEAL_OF_GOLD": 2,
    "黄金指南针": 2, "GOLDEN_COMPASS": 2,
    "南瓜蜡烛": 2, "PUMPKIN_CANDLE": 2,
    "玩具盒": 2, "TOY_BOX": 2,
}

ACT2_BOSS_RELIC_BONUS: dict[str, int] = {
    "血染玫瑰": 10, "BLOOD_SOAKED_ROSE": 10,
    "低语耳环": 6, "WHISPERING_EARRING": 6,
    "音乐盒": 5, "MUSIC_BOX": 5,
    "名贵斗篷": 4, "DISTINGUISHED_CAPE": 4,
    "选择悖论": 4, "CHOICES_PARADOX": 4,
    "领主阳伞": 3, "LORDS_PARASOL": 3,
    "宝石面具": 3, "JEWELED_MASK": 3,
    "小提琴": 2, "FIDDLE": 2,
    "Preserved Fog": 2, "PRESERVED_FOG": 2,
    "枯爪": 2, "SERE_TALON": 2,
}


class EventFlow:
    """事件房由程序驱动：选未锁定选项，完成后离开回地图。"""

    def __init__(self) -> None:
        self._steps_on_event = 0
        self._last_event_id: str | None = None

    def reset_if_not_event(self, screen: str) -> None:
        if screen != "EVENT":
            self._steps_on_event = 0
            self._last_event_id = None

    def try_handle(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> AutoAction | None:
        if str(state.get("screen", "")) != "EVENT":
            return None

        names = {_action_name(item) for item in actions}
        if "choose_event_option" not in names:
            return None

        event = state.get("event") or {}
        event_id = str(event.get("event_id") or event.get("title") or "")
        if event_id != self._last_event_id:
            self._last_event_id = event_id
            self._steps_on_event = 0
        self._steps_on_event += 1

        options = [
            opt for opt in (event.get("options") or [])
            if isinstance(opt, dict)
        ]
        if not options:
            return None

        if self._steps_on_event >= 15:
            pick = _pick_proceed_option(options) or _pick_first_unlocked(options)
            if pick is not None:
                return _choose_option(pick, reason="事件停留过久，自动离开")

        if event.get("is_finished") is True:
            pick = _pick_proceed_option(options) or _pick_first_unlocked(options)
            if pick is not None:
                return _choose_option(pick, reason="事件已完成，离开回地图")
            return None

        pick, score, reasons = _pick_best_option(
            options,
            state=state,
            steps_on_event=self._steps_on_event,
        )
        if pick is not None:
            return _choose_option(
                pick,
                reason=_format_event_pick_reason(pick, score=score, reasons=reasons, ctx=_event_context(state)),
            )
        return None

class CardSelectionFlow:
    """牌库选牌界面：事件/商店/火堆触发的选牌自动完成。"""

    def __init__(self) -> None:
        self._session_key: str | None = None
        self._picked_indices: set[int] = set()
        self._last_pick_index: int | None = None
        self._repeat_pick_count = 0

    def reset_if_not_card_selection(self, screen: str) -> None:
        if screen != "CARD_SELECTION":
            self._reset_session()

    def _reset_session(self) -> None:
        self._session_key = None
        self._picked_indices = set()
        self._last_pick_index = None
        self._repeat_pick_count = 0

    def try_handle(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
        *,
        smith_count: int = 0,
    ) -> AutoAction | None:
        if str(state.get("screen", "")) != "CARD_SELECTION":
            return None

        names = {_action_name(item) for item in actions}
        if "select_deck_card" not in names:
            return None

        selection = load_selection(state)
        cards = [
            card for card in (selection.get("cards") or [])
            if isinstance(card, dict)
        ]
        if not cards:
            return None

        kind = str(selection.get("kind") or "")
        prompt = str(selection.get("prompt") or "")
        session_key = f"{kind}|{prompt}"
        if session_key != self._session_key:
            self._session_key = session_key
            self._picked_indices = set()
            self._last_pick_index = None
            self._repeat_pick_count = 0

        required_count = parse_required_selection_count(selection)
        state_selected = parse_selected_indices(selection, cards)
        exclude_indices = self._picked_indices | state_selected

        deck = [
            card for card in ((state.get("run") or {}).get("deck") or [])
            if isinstance(card, dict)
        ]
        pick = pick_deck_card(
            cards,
            kind=kind,
            prompt=prompt,
            deck=deck,
            state=state,
            smith_count=smith_count,
            exclude_indices=exclude_indices,
        )

        if pick is None and required_count > 1:
            pool = filter_selectable_cards(cards, exclude_indices=exclude_indices)
            if pool:
                pick = pool[0]

        if pick is None:
            return None

        index = _optional_int(pick.get("index"))
        if index is None:
            return None

        if index == self._last_pick_index:
            self._repeat_pick_count += 1
        else:
            self._repeat_pick_count = 0
            self._last_pick_index = index

        if required_count > 1 and self._repeat_pick_count >= 1:
            fallback = _pick_next_unselected(cards, exclude_indices | {index})
            if fallback is not None:
                fallback_index = _optional_int(fallback.get("index"))
                if fallback_index is not None:
                    pick = fallback
                    index = fallback_index
                    self._last_pick_index = index
                    self._repeat_pick_count = 0

        self._picked_indices.add(index)

        name = str(pick.get("name") or pick.get("card_id") or "卡牌")
        intent = infer_deck_selection_intent(kind=kind, prompt=prompt)
        intent_label = {
            "remove": "删牌",
            "exhaust": "烧牌/消耗",
            "upgrade": "升级",
            "enchant": "附魔/增强",
            "transform": "变化",
        }.get(intent, "选牌")
        context_hint = ""
        if intent == "exhaust":
            context_hint = f"；{describe_exhaust_pick_context(state)}"
        elif is_combat_tempo_selection(kind):
            context_hint = f"；{describe_combat_pick_context(state)}"

        progress_hint = ""
        if required_count > 1:
            picked_so_far = len(exclude_indices) + 1
            progress_hint = f"（{picked_so_far}/{required_count}）"

        return AutoAction(
            action="select_deck_card",
            option_index=index,
            reason=f"自动{intent_label}：{name}{progress_hint}{context_hint}",
        )


def _pick_next_unselected(
    cards: list[dict[str, Any]],
    exclude_indices: set[int],
) -> dict[str, Any] | None:
    for card in sorted(cards, key=_card_index_sort_key):
        idx = _optional_int(card.get("index"))
        if idx is None or idx in exclude_indices:
            continue
        return card
    return None


def _card_index_sort_key(card: dict[str, Any]) -> int:
    idx = _optional_int(card.get("index"))
    return idx if idx is not None else 999


def build_event_summary(state: dict[str, Any]) -> dict[str, Any]:
    event = state.get("event") or {}
    options: list[dict[str, Any]] = []
    for opt in event.get("options") or []:
        if not isinstance(opt, dict):
            continue
        text = _option_text_blob(opt)
        hints = sorted(_event_option_effect_hints(text))
        score, reasons = _event_option_score(
            opt,
            ctx=_event_context(state),
            event_id=str(event.get("event_id") or ""),
        )
        options.append({
            "index": opt.get("index"),
            "title": opt.get("title"),
            "description": opt.get("description"),
            "is_locked": opt.get("is_locked"),
            "is_proceed": opt.get("is_proceed"),
            "will_kill_player": opt.get("will_kill_player"),
            "effect_hints": hints,
            "score": score,
            "score_reasons": reasons,
        })
    summary = {
        "event_id": event.get("event_id"),
        "title": event.get("title"),
        "description": event.get("description"),
        "is_finished": event.get("is_finished"),
        "options": options,
    }
    selection_summary = build_selection_summary(state)
    if selection_summary is not None:
        summary["card_selection"] = selection_summary
    return summary


def _pick_best_option(
    options: list[dict[str, Any]],
    *,
    state: dict[str, Any],
    steps_on_event: int = 1,
) -> tuple[dict[str, Any] | None, int, list[str]]:
    ctx = _event_context(state)
    event = state.get("event") or {}
    event_id = str(event.get("event_id") or "")
    event_title = str(event.get("title") or event.get("description") or "")
    unlocked = [opt for opt in options if opt.get("is_locked") is not True]
    if not unlocked:
        return None, 0, []

    safe = [
        opt for opt in unlocked
        if opt.get("will_kill_player") is not True or ctx.hp > 25
    ]
    pool = safe or unlocked
    pool = [opt for opt in pool if not _is_blocked_event_option(event_id, opt)]
    if not pool:
        return None, 0, []

    non_proceed = [opt for opt in pool if not _is_proceed_option(opt)]
    if non_proceed:
        ranked: list[tuple[int, int, dict[str, Any], list[str]]] = []
        for opt in non_proceed:
            score, reasons = _event_option_score(
                opt,
                ctx=ctx,
                event_id=event_id,
                event_title=event_title,
                steps_on_event=steps_on_event,
            )
            ranked.append((score, _option_tiebreak_key(opt), opt, reasons))
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        best_score, _, pick, reasons = ranked[0]
        return pick, best_score, reasons

    pick = _pick_proceed_option(pool)
    if pick is not None:
        return pick, 0, ["事件已完成，离开"]
    return pool[0], 0, ["兜底选择"]

def _event_context(state: dict[str, Any]) -> EventPickContext:
    run = state.get("run") or {}
    hp = _player_hp(run)
    max_hp = _player_max_hp(run)
    shop_ahead, shop_hint = estimate_upcoming_shops(state)
    deck = [card for card in (run.get("deck") or []) if isinstance(card, dict)]
    return EventPickContext(
        hp=hp,
        max_hp=max_hp,
        hp_ratio=hp / max_hp if max_hp > 0 else 1.0,
        gold=_optional_int(run.get("gold")) or 0,
        floor=_optional_int(run.get("floor")) or 1,
        shop_ahead=shop_ahead,
        shop_hint=shop_hint,
        deck=deck,
        has_junk=_deck_has_removable_junk(deck),
    )


def _strip_rich_text_markup(text: str) -> str:
    """去掉 [gold]/[blue] 等富文本标记，避免把高亮标签当成金币效果。"""
    cleaned = re.sub(r"\[/?[^\]]+\]", "", str(text or ""))
    return re.sub(r"\s+", " ", cleaned).strip()


def _normalize_event_text(text: str) -> str:
    return _strip_rich_text_markup(text)


def _named_choice_bonus(text: str, bonus_map: dict[str, int]) -> tuple[int, str | None]:
    normalized = _normalize_event_text(text)
    lowered = normalized.lower()
    best_bonus = 0
    best_name: str | None = None
    for name, bonus in bonus_map.items():
        key = name.lower()
        if key in lowered or name in normalized:
            if bonus > best_bonus or best_name is None:
                best_bonus = bonus
                best_name = name
    return best_bonus, best_name


def _special_event_bonus(
    *,
    event_id: str,
    event_title: str = "",
    option: dict[str, Any],
    ctx: EventPickContext,
    steps_on_event: int = 1,
) -> tuple[int, list[str]]:
    text = _option_text_blob(option)
    event_key = str(event_id or "").upper()
    reasons: list[str] = []
    bonus = 0

    if event_key == "NEOW" or "neow" in event_key.lower() or "捏奥" in text:
        neow_bonus, neow_name = _named_choice_bonus(text, NEOW_CHOICE_BONUS)
        if neow_name:
            if neow_name in {"金色珍珠", "GOLDEN_PEARL"} and ctx.gold < 100:
                neow_bonus = 15
                reasons.append("开局金币少，金色珍珠+15")
            elif neow_bonus != 0:
                reasons.append(f"捏奥统计偏好({neow_name}){'+' if neow_bonus > 0 else ''}{neow_bonus}")
            bonus += neow_bonus

    if event_key == "TEZCATARA":
        relic_bonus, relic_name = _named_choice_bonus(text, ACT1_BOSS_RELIC_BONUS)
        if relic_name is not None and relic_bonus != 0:
            bonus += relic_bonus
            reasons.append(f"一层Boss遗物统计({relic_name}){'+' if relic_bonus > 0 else ''}{relic_bonus}")

    if event_key == "VAKUU":
        relic_bonus, relic_name = _named_choice_bonus(text, ACT2_BOSS_RELIC_BONUS)
        if relic_name is not None and relic_bonus != 0:
            bonus += relic_bonus
            reasons.append(f"二层Boss遗物统计({relic_name})+{relic_bonus}")

    tablet_bonus, tablet_reasons = _tablet_of_truth_bonus(
        event_id=event_id,
        event_title=event_title,
        option=option,
        ctx=ctx,
        steps_on_event=steps_on_event,
    )
    bonus += tablet_bonus
    reasons.extend(tablet_reasons)

    return bonus, reasons


def _event_option_score(
    option: dict[str, Any],
    *,
    ctx: EventPickContext,
    event_id: str = "",
    event_title: str = "",
    steps_on_event: int = 1,
) -> tuple[int, list[str]]:
    if _is_blocked_event_option(event_id, option):
        return -999, ["固定策略：不选带走这颗蛋"]

    text = _normalize_event_text(_option_text_blob(option))
    hints = _event_option_effect_hints(text)
    score = 0
    reasons: list[str] = []

    heal_amount = _parse_heal_amount(text)
    if heal_amount is None and "heal" in hints:
        heal_amount = _first_number_in_text(text)
    gold_amount = _parse_gold_amount(text)

    if "heal" in hints:
        if ctx.hp_ratio < 0.35:
            bonus = 58 + min(heal_amount or 12, 20)
            score += bonus
            reasons.append(f"血量偏低({ctx.hp}/{ctx.max_hp})，优先回血+{bonus}")
        elif ctx.hp_ratio < 0.55:
            bonus = 42 + min(heal_amount or 8, 12)
            score += bonus
            reasons.append(f"血量一般({ctx.hp}/{ctx.max_hp})，回血+{bonus}")
        elif ctx.hp_ratio < 0.75:
            score += 22
            reasons.append("中等血量，回血有价值")
        else:
            score += 6
            reasons.append("血量充足，回血次要")

    if "max_hp_gain" in hints:
        if ctx.hp_ratio < 0.5:
            score += 18
            reasons.append("低血时补最大生命")
        else:
            score += 12
            reasons.append("增加最大生命")

    if "max_hp_loss" in hints:
        if _is_catastrophic_max_hp_loss(text):
            score -= 180
            reasons.append("最大生命毁灭性损失-180")
        else:
            loss_amount = _parse_max_hp_loss_amount(text) or 5
            penalty = 18 + loss_amount * 5
            if ctx.max_hp <= 55:
                penalty += 18
            if ctx.hp_ratio < 0.6:
                penalty += 10
            score -= penalty
            reasons.append(f"失去最大生命{loss_amount}点-{penalty}")

    if "upgrade" in hints:
        score += 34
        reasons.append("升级卡牌")
        if "max_hp_loss" in hints and not _is_catastrophic_max_hp_loss(text):
            score -= 20
            reasons.append("升级需付出永久失血代价-20")

    if "upgrade_all" in hints:
        score += 48
        reasons.append("升级全部卡牌")
        if "max_hp_loss" in hints:
            score -= 40
            reasons.append("全牌升级伴随极大失血风险-40")

    if "enchant" in hints:
        score += 28
        reasons.append("附魔/强化卡牌")

    if "remove_card" in hints:
        if ctx.has_junk:
            score += 42
            reasons.append("卡组有废牌，删牌优先")
        else:
            score += 24
            reasons.append("删牌精简卡组")

    if "transform" in hints:
        score += 16 if ctx.has_junk else 10
        reasons.append("变化卡牌")

    if "gold" in hints:
        gold_bonus = 14 + min(gold_amount or 0, 40) // 5
        if ctx.shop_ahead > 0:
            shop_bonus = min(36, 14 * ctx.shop_ahead)
            score += gold_bonus + shop_bonus
            reasons.append(f"{ctx.shop_hint}，金币+{gold_bonus + shop_bonus}")
        elif ctx.gold < 180:
            score += gold_bonus + 12
            reasons.append(f"金币偏少({ctx.gold})，拿金币+{gold_bonus + 12}")
        else:
            score += gold_bonus
            reasons.append(f"拿金币+{gold_bonus}")

    if "relic" in hints:
        score += 30
        reasons.append("获得遗物")

    if "card_reward" in hints and not hints & {"upgrade", "remove_card", "enchant", "transform"}:
        score += 20 if ctx.floor <= 10 else 16
        reasons.append("获得卡牌")

    if "potion" in hints:
        score += 14
        reasons.append("获得药水")

    if "damage" in hints or "hp_loss" in hints:
        penalty = 28 if ctx.hp_ratio < 0.5 else 16
        score -= penalty
        reasons.append(f"有受伤风险-{penalty}")

    if "curse" in hints or "injury" in hints:
        score -= 45
        reasons.append("curse/负面牌-45")

    if "random_risk" in hints:
        score -= 8
        reasons.append("随机结果偏风险")

    if option.get("has_relic_preview") is True:
        score += 10
        reasons.append("可见遗物预览+10")

    if option.get("will_kill_player") is True:
        score -= 120
        reasons.append("可能致死-120")

    special_bonus, special_reasons = _special_event_bonus(
        event_id=event_id,
        event_title=event_title,
        option=option,
        ctx=ctx,
        steps_on_event=steps_on_event,
    )
    if special_bonus:
        score += special_bonus
    reasons.extend(special_reasons)

    if not hints or hints == {"unknown"}:
        score += 4
        reasons.append("效果不明，低优先")

    return score, reasons


def _event_option_effect_hints(text: str) -> set[str]:
    lowered = _normalize_event_text(text).lower()
    hints: set[str] = set()

    if any(token in lowered for token in (
        "heal", "rest", "sleep", "recover",
        "恢复", "治疗", "回血", "回复", "睡觉", "疗伤", "休憩",
    )) or re.search(r"(?:恢复|回复|heal)\s*\d+", lowered):
        hints.add("heal")
    if _parse_heal_amount(text) is not None:
        hints.add("heal")
    if _has_gold_currency_effect(lowered):
        hints.add("gold")
    if any(token in lowered for token in ("relic", "遗物")) or re.search(
        r"obtain\s+(?!.*\b(?:card|deck|potion)\b)",
        lowered,
    ):
        hints.add("relic")
    if any(token in lowered for token in (
        "remove", "delete", "purge", "lose a card",
        "删", "移除", "舍弃", "去掉", "销毁",
    )):
        hints.add("remove_card")
    if any(token in lowered for token in ("upgrade", "forge", "smith", "升级", "锻造", "强化牌")):
        hints.add("upgrade")
    if any(token in lowered for token in (
        "upgrade all", "upgrade every", "upgrade your entire",
        "升级所有", "升级全部", "升级你的所有", "升级你的全部",
    )):
        hints.add("upgrade_all")
    if any(token in lowered for token in ("enchant", "enhance", "附魔", "铭刻")):
        hints.add("enchant")
    if any(token in lowered for token in ("transform", "变化", "转化", "transmute")):
        hints.add("transform")
    if any(token in lowered for token in ("potion", "药水")):
        hints.add("potion")
    if any(token in lowered for token in (
        "add a card", "add card", "获得一张", "选一张牌", "加入牌组", "获得牌", "获得一张牌",
    )) or re.search(r"add\s+.+\s+to\s+your\s+deck", lowered):
        hints.add("card_reward")
    elif re.search(
        r"choose\s+.+\s+(?:of\s+)?\d+\s+random\s+cards?\s+to\s+add\s+to\s+your\s+deck",
        lowered,
    ):
        hints.add("card_reward")
    elif re.search(r"获得.*牌|一张.*牌", lowered) and "upgrade" not in lowered and "remove" not in lowered:
        hints.add("card_reward")
    if _has_max_hp_loss(text):
        hints.add("max_hp_loss")
    elif _has_max_hp_gain(text):
        hints.add("max_hp_gain")
    if any(token in lowered for token in (
        "lose hp", "lose health", "take damage", "damage yourself",
        "失去生命", "失去血量", "受到伤害", "自伤", "损失生命",
    )):
        hints.add("hp_loss")
    if "damage" in lowered or "伤害" in lowered:
        if "deal" in lowered or "造成" in lowered or "受到" in lowered:
            hints.add("damage")
    if any(token in lowered for token in ("curse", "status", "wound", "诅咒", "状态牌", "伤口")):
        hints.add("curse")
    if any(token in lowered for token in ("random", "随机", " gamble", "赌", "可能")):
        hints.add("random_risk")

    if not hints:
        hints.add("unknown")
    return hints


def _is_blocked_event_option(event_id: str, option: dict[str, Any]) -> bool:
    blocked_ids = _BLOCKED_EVENT_OPTIONS.get(str(event_id or "").upper())
    if not blocked_ids:
        return False

    option_keys = {
        str(option.get("text_key") or "").upper(),
        str(option.get("option_id") or "").upper(),
    }
    if option_keys & blocked_ids:
        return True

    title = str(option.get("title") or "").lower()
    if "take the egg" in title or "带走这颗蛋" in title:
        return "TAKE" in blocked_ids
    return False


def _event_option_effect_hint(text: str) -> str:
    hints = _event_option_effect_hints(text)
    if "unknown" in hints and len(hints) > 1:
        hints.discard("unknown")
    priority = (
        "heal", "remove_card", "upgrade", "upgrade_all", "enchant", "relic", "gold",
        "card_reward", "max_hp_gain", "max_hp_loss", "potion", "transform", "damage", "hp_loss",
        "curse", "random_risk", "unknown",
    )
    for key in priority:
        if key in hints:
            return key
    return "unknown"


def _option_text_blob(option: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in (
        "title",
        "description",
        "text",
        "line",
        "result",
        "preview",
        "tooltip",
        "rules_text",
        "resolved_rules_text",
        "dynamic_values",
        "outcome",
        "effect",
    ):
        value = option.get(key)
        if value:
            parts.append(str(value))
    for item in option.get("lines") or []:
        parts.append(str(item))
    for item in option.get("effects") or []:
        if isinstance(item, dict):
            for key in ("type", "description", "text", "summary", "line", "rules_text", "resolved_rules_text"):
                if item.get(key):
                    parts.append(str(item.get(key)))
        else:
            parts.append(str(item))
    return " ".join(parts)


def _option_key(option: dict[str, Any]) -> str:
    return str(option.get("option_id") or option.get("text_key") or "").upper()


def _has_max_hp_loss(text: str) -> bool:
    lowered = _normalize_event_text(text).lower()
    if _is_catastrophic_max_hp_loss(lowered):
        return True
    loss_patterns = (
        r"lose\s+\d+\s+max(?:imum)?\s+hp",
        r"lose\s+max(?:imum)?\s+hp",
        r"reduce\s+max(?:imum)?\s+hp",
        r"max(?:imum)?\s+hp\s*[-−–]",
        r"失去\s*\d+\s*点?\s*最大生命",
        r"失去\s*最大生命",
        r"减少\s*\d+\s*点?\s*最大生命",
        r"减少\s*最大生命",
        r"降低\s*生命上限",
        r"减少\s*生命上限",
        r"失去\s*生命上限",
    )
    return any(re.search(pattern, lowered) for pattern in loss_patterns)


def _has_max_hp_gain(text: str) -> bool:
    lowered = _normalize_event_text(text).lower()
    if _has_max_hp_loss(text):
        return False
    gain_patterns = (
        r"gain\s+\d+\s+max(?:imum)?\s+hp",
        r"increase\s+max(?:imum)?\s+hp",
        r"获得\s*\d+\s*点?\s*最大生命",
        r"增加\s*\d+\s*点?\s*最大生命",
        r"增加\s*生命上限",
        r"提高\s*生命上限",
    )
    if any(re.search(pattern, lowered) for pattern in gain_patterns):
        return True
    return any(
        token in lowered
        for token in ("max hp", "最大生命", "生命上限", "max health")
    )


def _is_catastrophic_max_hp_loss(text: str) -> bool:
    lowered = _normalize_event_text(text).lower()
    catastrophic_patterns = (
        r"max(?:imum)?\s+hp\s+to\s+1",
        r"set\s+max(?:imum)?\s+hp\s+to\s+1",
        r"最大生命变为\s*1",
        r"变为\s*1\s*点?\s*最大生命",
        r"all but 1",
        r"lose\s+everything",
        r"失去一切",
        r"代价.*一切",
    )
    return any(re.search(pattern, lowered) for pattern in catastrophic_patterns)


def _parse_max_hp_loss_amount(text: str) -> int | None:
    if _is_catastrophic_max_hp_loss(text):
        return None
    normalized = _normalize_event_text(text)
    patterns = (
        r"lose\s+(\d+)\s+max(?:imum)?\s+hp",
        r"失去\s*(\d+)\s*点?\s*最大生命",
        r"减少\s*(\d+)\s*点?\s*最大生命",
    )
    for pattern in patterns:
        match = re.search(pattern, normalized, flags=re.IGNORECASE)
        if match:
            return _optional_int(match.group(1))
    return None


def _is_tablet_of_truth_event(event_id: str, text: str, event_title: str = "") -> bool:
    event_key = str(event_id or "").upper().replace(" ", "_")
    if event_key in {"TABLET_OF_TRUTH", "TABLETOFTRUTH"}:
        return True
    combined = f"{event_title} {text}"
    normalized = _normalize_event_text(combined)
    return "真理石板" in normalized or "tablet of truth" in normalized.lower()


def _is_tablet_smash_option(option: dict[str, Any]) -> bool:
    if _option_key(option) in {"SMASH"}:
        return True
    text = _normalize_event_text(_option_text_blob(option)).lower()
    return any(token in text for token in ("砸碎", "smash", "治愈能量", "焕然一新"))


def _is_tablet_decipher_option(option: dict[str, Any]) -> bool:
    if _option_key(option) in {
        "DECIPHER",
        "KEEP_DECIPHERING",
        "CONTINUE_DECIPHERING",
        "KIN'S_MANTRA",
        "READ",
    }:
        return True
    text = _normalize_event_text(_option_text_blob(option)).lower()
    title = str(option.get("title") or "").lower()
    return any(
        token in text or token in title
        for token in ("解读", "decipher", "真言", "继续解读", "keep deciphering")
    )


def _is_tablet_leave_option(option: dict[str, Any]) -> bool:
    if _option_key(option) in {"GIVE_UP", "STOP", "LEAVE", "LOSE_EVERYTHING"}:
        return True
    text = _normalize_event_text(_option_text_blob(option)).lower()
    title = str(option.get("title") or "").lower()
    return any(
        token in text or token in title
        for token in (
            "抛下一切", "放弃", "give up", "stop reading", "停止阅读", "停止解读", "离开",
        )
    )


def _tablet_of_truth_bonus(
    *,
    event_id: str,
    event_title: str = "",
    option: dict[str, Any],
    ctx: EventPickContext,
    steps_on_event: int,
) -> tuple[int, list[str]]:
    text = _option_text_blob(option)
    if not _is_tablet_of_truth_event(event_id, text, event_title=event_title):
        return 0, []

    bonus = 0
    reasons: list[str] = []

    if _is_tablet_smash_option(option):
        heal_amount = _parse_heal_amount(text) or 20
        if ctx.hp_ratio < 0.55:
            bonus += 50 + min(heal_amount, 20)
            reasons.append(f"真理石板血量偏低，优先砸碎回血+{bonus}")
        elif ctx.hp_ratio < 0.85:
            bonus += 32
            reasons.append("真理石板中等血量，砸碎回血+32")
        else:
            bonus += 10
            reasons.append("真理石板满血时砸碎收益一般+10")
        return bonus, reasons

    if _is_tablet_leave_option(option):
        if steps_on_event >= 2:
            bonus += 55
            reasons.append(f"真理石板已解读{steps_on_event}次，优先收手+55")
        else:
            bonus += 18
            reasons.append("真理石板可适时停止解读+18")
        return bonus, reasons

    if _is_tablet_decipher_option(option):
        loss_amount = _parse_max_hp_loss_amount(text) or 3
        if steps_on_event >= 2:
            repeat_penalty = min(70, 22 * (steps_on_event - 1))
            bonus -= repeat_penalty
            reasons.append(f"真理石板已连续解读，递减收益-{repeat_penalty}")
        if ctx.max_hp <= loss_amount + 25:
            bonus -= 80
            reasons.append("真理石板再失血会过于危险-80")
        elif loss_amount >= 12:
            bonus -= 45
            reasons.append(f"真理石板失血{loss_amount}点代价过高-45")
        elif loss_amount >= 6:
            bonus -= 25
            reasons.append(f"真理石板失血{loss_amount}点偏重-25")
        elif steps_on_event <= 1 and ctx.max_hp >= 75 and ctx.hp_ratio >= 0.75:
            bonus += 6
            reasons.append("真理石板首次解读且血线健康，可小幅考虑+6")
        else:
            bonus -= 18
            reasons.append("真理石板解读默认偏保守-18")

    return bonus, reasons


def _has_gold_currency_effect(lowered: str) -> bool:
    return _parse_gold_amount(lowered) is not None


def _parse_heal_amount(text: str) -> int | None:
    text = _normalize_event_text(text)
    patterns = (
        r"heal\s+(\d+)",
        r"recover\s+(\d+)",
        r"恢复\s*(\d+)\s*点?生命",
        r"回复\s*(\d+)\s*点?生命",
        r"治疗\s*(\d+)",
        r"回血\s*(\d+)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return _optional_int(match.group(1))
    return None


def _parse_gold_amount(text: str) -> int | None:
    text = _normalize_event_text(text)
    patterns = (
        r"gain\s+(\d+)\s+gold\b",
        r"获得\s*(\d+)\s*(?:枚)?金币",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return _optional_int(match.group(1))
    return None


def _first_number_in_text(text: str) -> int | None:
    match = re.search(r"(\d+)", text)
    if match:
        return _optional_int(match.group(1))
    return None


def _option_tiebreak_key(option: dict[str, Any]) -> int:
    text = _normalize_event_text(_option_text_blob(option))
    hints = _event_option_effect_hints(text)
    if "unknown" in hints:
        hints.discard("unknown")
    return len(hints) * 10 + (_parse_heal_amount(text) or 0) + (_parse_gold_amount(text) or 0)


def _format_event_pick_reason(
    option: dict[str, Any],
    *,
    score: int,
    reasons: list[str],
    ctx: EventPickContext,
) -> str:
    title = str(option.get("title") or option.get("description") or "选项")
    hint = _event_option_effect_hint(_option_text_blob(option))
    detail = "、".join(reasons[:3]) if reasons else f"效果={hint}"
    return f"事件选项评分{score}（{detail}）：{title}"


def _is_proceed_option(option: dict[str, Any]) -> bool:
    if option.get("is_proceed") is True:
        return True
    text = _option_text_blob(option).lower()
    return any(token in text for token in (
        "proceed", "leave", "continue", "exit",
        "离开", "继续冒险", "返回地图", "结束",
    ))

def _deck_has_removable_junk(deck: list[dict[str, Any]]) -> bool:
    from .card_ref import normalize_card_id
    from .deck_selection import JUNK_CARD_IDS, STATUS_OR_CURSE_IDS

    for card in deck:
        card_id = normalize_card_id(card.get("card_id"))
        if card_id in JUNK_CARD_IDS or card_id in STATUS_OR_CURSE_IDS:
            return True
    return False


def _pick_proceed_option(options: list[dict[str, Any]]) -> dict[str, Any] | None:
    for opt in options:
        if opt.get("is_locked") is True:
            continue
        if _is_proceed_option(opt):
            return opt
    return None

def _pick_first_unlocked(options: list[dict[str, Any]]) -> dict[str, Any] | None:
    for opt in options:
        if opt.get("is_locked") is not True:
            return opt
    return None


def _choose_option(option: dict[str, Any], *, reason: str) -> AutoAction:
    index = _optional_int(option.get("index"))
    title = str(option.get("title") or option.get("description") or "选项")
    return AutoAction(
        action="choose_event_option",
        option_index=index,
        reason=f"{reason}：{title}",
    )


def _player_hp(run: dict[str, Any]) -> int:
    player = run.get("player")
    if isinstance(player, dict):
        hp = _optional_int(player.get("current_hp"))
        if hp is not None:
            return hp
    return _optional_int(run.get("current_hp")) or 100


def _player_max_hp(run: dict[str, Any]) -> int:
    player = run.get("player")
    if isinstance(player, dict):
        hp = _optional_int(player.get("max_hp"))
        if hp is not None:
            return hp
    return _optional_int(run.get("max_hp")) or max(_player_hp(run), 100)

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
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None
