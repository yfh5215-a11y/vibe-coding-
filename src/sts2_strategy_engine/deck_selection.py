from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .card_ref import (
    FRANTIC_ESCAPE_CARD_ID,
    combat_needs_defense,
    is_status_card,
    normalize_card_id,
    player_energy,
    should_dump_status_card,
)
from .card_meta import build_card_survival_summary, get_card_record, survival_pick_bonus
from .card_synergy import analyze_deck_profile, describe_deck_engines, reward_synergy_bonus
from .tuning_store import get_card_historical_bonus, get_card_pair_historical_bonus

# 删牌时优先移除
JUNK_CARD_IDS: frozenset[str] = frozenset({
    "STRIKE",
    "STRIKE_IRONCLAD",
    "STRIKE_SILENT",
    "STRIKE_DEFECT",
    "STRIKE_WATCHER",
    "STRIKE_NECROBINDER",
    "DEFEND",
    "DEFEND_IRONCLAD",
    "DEFEND_SILENT",
    "DEFEND_DEFECT",
    "DEFEND_WATCHER",
    "DEFEND_NECROBINDER",
})

from .card_ref import STATUS_CARD_IDS as STATUS_OR_CURSE_IDS

# 升级/附魔优先保留并强化的核心牌
SYNERGY_CARD_IDS: frozenset[str] = frozenset({
    "BASH",
    "TAUNT",
    "FINISHER",
    "STOMP",
    "CONFLAGRATION",
    "BODY_SLAM",
    "CORRUPTION",
    "ADRENALINE",
    "ACROBATICS",
    "CALCULATED_GAMBLE",
    "PREPARED",
    "BATTLE_TRANCE",
    "POMMEL_STRIKE",
    "SHRUG_IT_OFF",
    "COOLHEADED",
    "SKIM",
    "COMPILE_DRIVER",
    "BACKFLIP",
    "ESCAPE_PLAN",
    "EXPERTISE",
    "DEEP_BREATH",
    "SECRET_TECHNIQUE",
    "SECRET_WEAPON",
    "DISCOVERY",
    "MAYHEM",
    "HAVOC",
    "NIGHTMARE",
    "REPROGRAM",
    "SEEK",
    "SCRAWL",
    "WHEEL_KICK",
    "MASTER_REALITY",
    "LUNAR_BLAST",
    "PINPOINT",
    "HELIX_DRILL",
    "PERFECTED_STRIKE",
    "ASHEN_STRIKE",
    "TWIN_STRIKE",
    "HEAVY_BLADE",
})

# 升级收益与 deck 内特定牌名/类型数量挂钩（非普通数值 delta）
DECK_SCALED_UPGRADE_CARD_IDS: frozenset[str] = frozenset({
    "PERFECTED_STRIKE",
    "ASHEN_STRIKE",
})

REWARD_SKIP_SCORE = -15
ATTACK_SATURATED_MIN = 10
BLOCK_SPARSE_MAX = 4
DECK_MIN_FOR_BALANCE = 8
DRAW_LIGHT_MAX = 3

EARLY_LOW_PRIORITY_SKILL_IDS: frozenset[str] = frozenset({
    "BLOODLETTING",
    "OFFERING",
    "DARK_SHACKLES",
    "DUAL_WIELD",
    "DUALITY",
})

# 起手/base 牌：不参与 run 历史胜率统计，也不吃历史软偏好（打击/防御/痛击）
STARTER_CARD_IDS: frozenset[str] = frozenset(JUNK_CARD_IDS) | frozenset({"BASH"})


@dataclass(slots=True)
class DeckBalance:
    total: int
    attack_count: int
    skill_count: int
    block_card_count: int
    draw_card_count: int
    attack_ratio: float
    needs_defense: bool
    needs_draw: bool
    attack_saturated: bool


def analyze_deck_balance(deck: list[dict[str, Any]], *, floor: int = 1) -> DeckBalance:
    attack_count = sum(1 for card in deck if _is_attack_card(card))
    skill_count = sum(1 for card in deck if _is_skill_card(card))
    block_card_count = sum(1 for card in deck if _is_block_card(card))
    draw_card_count = sum(1 for card in deck if _is_draw_card(card))
    total = len(deck)
    attack_ratio = attack_count / total if total else 0.0

    past_early = floor > 3 and total >= DECK_MIN_FOR_BALANCE
    needs_defense = past_early and attack_count >= 10 and block_card_count <= BLOCK_SPARSE_MAX
    needs_draw = total >= DECK_MIN_FOR_BALANCE and draw_card_count <= DRAW_LIGHT_MAX
    attack_saturated = (
        past_early
        and attack_count >= ATTACK_SATURATED_MIN
        and block_card_count <= BLOCK_SPARSE_MAX
    )

    return DeckBalance(
        total=total,
        attack_count=attack_count,
        skill_count=skill_count,
        block_card_count=block_card_count,
        draw_card_count=draw_card_count,
        attack_ratio=round(attack_ratio, 2),
        needs_defense=needs_defense,
        needs_draw=needs_draw,
        attack_saturated=attack_saturated,
    )


def describe_deck_balance(balance: DeckBalance) -> str:
    parts = [
        f"攻击{balance.attack_count}",
        f"格挡牌{balance.block_card_count}",
        f"抽牌牌{balance.draw_card_count}",
        f"共{balance.total}张",
    ]
    flags: list[str] = []
    if balance.needs_draw:
        flags.append("缺抽牌")
    if balance.needs_defense:
        flags.append("缺防御")
    if balance.attack_saturated:
        flags.append("攻击偏多")
    if flags:
        parts.append("（" + "、".join(flags) + "）")
    return " ".join(parts)


def load_selection(state: dict[str, Any]) -> dict[str, Any]:
    """合并 selection / card_selection 字段（模组两处都可能出现）。"""
    raw = state.get("selection") or state.get("card_selection") or {}
    return dict(raw) if isinstance(raw, dict) else {}


def parse_required_selection_count(selection: dict[str, Any]) -> int:
    """从 selection 字段或 prompt 文案解析需要选几张牌。"""
    for key in (
        "required_count",
        "select_count",
        "max_select",
        "num_to_select",
        "required",
        "max_selections",
    ):
        value = _optional_int(selection.get(key))
        if value is not None and value > 0:
            return value

    prompt = str(selection.get("prompt") or "")
    match = re.search(r"选择[^\d]*(\d+)[^\d]*张", prompt)
    if match:
        return max(1, int(match.group(1)))
    match = re.search(r"select\s+(\d+)\s+cards?", prompt, flags=re.IGNORECASE)
    if match:
        return max(1, int(match.group(1)))
    return 1


def parse_selected_indices(selection: dict[str, Any], cards: list[dict[str, Any]]) -> set[int]:
    """已选中的牌 index（来自 state 或单卡 is_selected 标记）。"""
    indices: set[int] = set()

    for key in ("selected_indices", "selected_indexes", "picked_indices", "chosen_indices"):
        raw = selection.get(key)
        if not isinstance(raw, list):
            continue
        for item in raw:
            idx = _optional_int(item)
            if idx is not None:
                indices.add(idx)

    for card in cards:
        idx = _optional_int(card.get("index"))
        if idx is None:
            continue
        if card.get("is_selected") is True or card.get("selected") is True:
            indices.add(idx)

    return indices


def filter_selectable_cards(
    cards: list[dict[str, Any]],
    *,
    exclude_indices: set[int] | frozenset[int] | None = None,
) -> list[dict[str, Any]]:
    """过滤掉已选/不可选的牌，用于多选事件第二张及以后。"""
    exclude = set(exclude_indices or ())
    filtered: list[dict[str, Any]] = []

    for card in cards:
        idx = _optional_int(card.get("index"))
        if idx is not None and idx in exclude:
            continue
        if card.get("is_selected") is True or card.get("selected") is True:
            continue
        if card.get("can_select") is False or card.get("selectable") is False:
            continue
        if card.get("disabled") is True or card.get("is_disabled") is True:
            continue
        filtered.append(card)

    if filtered:
        return filtered

    fallback: list[dict[str, Any]] = []
    for card in cards:
        idx = _optional_int(card.get("index"))
        if idx is not None and idx in exclude:
            continue
        fallback.append(card)
    return fallback


def infer_deck_selection_intent(*, kind: str, prompt: str) -> str:
    kind_text = str(kind or "").strip().lower()
    prompt_text = str(prompt or "").strip().lower()

    if kind_text == "deck_upgrade_select":
        return "upgrade"
    if kind_text == "deck_enchant_select":
        return "enchant"
    if kind_text == "deck_transform_select":
        return "transform"
    if kind_text in {"combat_hand_upgrade_select"}:
        return "upgrade"

    remove_tokens = (
        "remove", "delete", "purge", "exhaust from deck", "lose a card",
        "删", "移除", "舍弃", "去掉", "销毁",
    )
    upgrade_tokens = ("upgrade", "forge", "smith", "升级", "锻造", "强化")
    enchant_tokens = ("enchant", "附魔", "enhance", "铭刻")
    transform_tokens = ("transform", "变化", "转化", "transmute")

    if any(token in prompt_text for token in remove_tokens):
        return "remove"
    if any(token in prompt_text for token in upgrade_tokens):
        return "upgrade"
    if any(token in prompt_text for token in enchant_tokens):
        return "enchant"
    if any(token in prompt_text for token in transform_tokens):
        return "transform"
    if kind_text == "deck_card_select":
        return "remove"
    if is_combat_exhaust_selection(kind=kind_text, prompt=prompt_text):
        return "exhaust"
    return "generic"


COMBAT_TEMPO_SELECTION_KINDS: frozenset[str] = frozenset({
    "combat_hand_select",
    "choose_card_select",
})

COMBAT_CHOOSE_PROMPT_TOKENS: tuple[str, ...] = (
    "add to your hand",
    "add a card",
    "choose a card to add",
    "put into your hand",
    "copy",
    "discover",
    "retrieve",
    "gain a copy",
    "加入手牌",
    "发现",
    "检索",
    "获得",
    "复制",
    "选一张牌加入",
)

COMBAT_EXHAUST_PROMPT_TOKENS: tuple[str, ...] = (
    "exhaust",
    "consume",
    "burn",
    "discard a card",
    "lose a card",
    "remove a card from your hand",
    "消耗",
    "焚毁",
    "烧",
    "舍弃",
    "弃掉",
    "移除一张",
)


def is_combat_tempo_selection(kind: str) -> bool:
    return str(kind or "").strip().lower() in COMBAT_TEMPO_SELECTION_KINDS


def is_combat_exhaust_selection(*, kind: str, prompt: str) -> bool:
    """战斗内选手牌用于消耗/烧牌（烙印、燃烧契约等），而非发现加牌。"""
    kind_text = str(kind or "").strip().lower()
    prompt_text = str(prompt or "").strip().lower()

    if any(token in prompt_text for token in COMBAT_CHOOSE_PROMPT_TOKENS):
        return False
    if any(token in prompt_text for token in COMBAT_EXHAUST_PROMPT_TOKENS):
        return True
    if kind_text == "combat_hand_select":
        return True
    return False


def pick_deck_card(
    cards: list[dict[str, Any]],
    *,
    kind: str = "",
    prompt: str = "",
    deck: list[dict[str, Any]] | None = None,
    state: dict[str, Any] | None = None,
    smith_count: int = 0,
    exclude_indices: set[int] | frozenset[int] | None = None,
) -> dict[str, Any] | None:
    if not cards:
        return None

    deck = deck or []
    pool = filter_selectable_cards(cards, exclude_indices=exclude_indices)
    if not pool:
        return None

    intent = infer_deck_selection_intent(kind=kind, prompt=prompt)

    if intent in {"remove", "exhaust"}:
        scorer = (
            (lambda card: exhaust_pick_score(card, deck=deck, state=state))
            if intent == "exhaust"
            else (lambda card: removal_score(card, deck=deck))
        )
        return _pick_best(pool, scorer, exclude_indices=exclude_indices)
    if intent in {"upgrade", "enchant"}:
        return _pick_best(
            pool,
            lambda card: upgrade_score(
                card,
                deck=deck,
                intent=intent,
                smith_count=smith_count,
            ),
            exclude_indices=exclude_indices,
        )
    if intent == "transform":
        return _pick_best(
            pool,
            lambda card: transform_score(card, deck=deck),
            exclude_indices=exclude_indices,
        )

    if is_combat_tempo_selection(kind) and state is not None:
        return (
            _pick_best(
                pool,
                lambda card: combat_hand_pick_score(card, state=state, deck=deck),
                exclude_indices=exclude_indices,
            )
            or pool[0]
        )

    return (
        _pick_best(
            pool,
            lambda card: generic_deck_score(card, deck=deck),
            exclude_indices=exclude_indices,
        )
        or pool[0]
    )


def combat_hand_pick_score(
    card: dict[str, Any],
    *,
    state: dict[str, Any],
    deck: list[dict[str, Any]] | None = None,
) -> int:
    """战斗内临时选牌（发现/思维发散等）：按本回合即时价值，而非长期卡组构筑。"""
    deck = deck or []
    needs_defense = combat_needs_defense(state)
    energy = player_energy(state)
    cost = _optional_int(card.get("energy_cost"))
    record = get_card_record(normalize_card_id(card.get("card_id")))
    if cost is None and record is not None:
        cost = record.cost

    rules = _rules(card)
    card_type = str(card.get("card_type") or (record.card_type if record else "")).lower()
    damage = _primary_damage(card) or (record.damage if record else None) or 0
    block = _primary_block(card) or (record.block if record else None) or 0
    draw = _primary_draw(card) or (record.cards_draw if record else None) or 0
    energy_gain = (record.energy_gain if record else None) or 0

    score = 0
    if cost is not None and energy is not None and cost > energy:
        score -= 120

    if needs_defense:
        score += block * 6
        score += damage * 3
        score += draw * 14
        score += energy_gain * 16
        if card_type == "skill" and block > 0:
            score += 12
    else:
        score += damage * 10
        score += draw * 24
        score += energy_gain * 18
        if card_type == "attack":
            score += 28
        if _is_multi_hit(rules, card):
            score += 12
        if block > 0 and damage <= 0:
            score -= 35
        if _is_pure_block_card(card, block=block):
            score -= 45
        if cost == 0 and damage <= 0 and block > 0:
            score -= 25

    if cost == 0 and (damage > 0 or draw > 0 or energy_gain > 0):
        score += 15

    if cost is not None and energy is not None and cost <= energy:
        score += 8

    card_id = normalize_card_id(card.get("card_id"))
    if card_id in SYNERGY_CARD_IDS:
        score += 6

    return score


def describe_combat_pick_context(state: dict[str, Any]) -> str:
    if combat_needs_defense(state):
        return "敌人有攻击威胁，优先即时格挡/伤害"
    return "本回合无攻击意图，优先即时伤害/抽牌"


def describe_exhaust_pick_context(state: dict[str, Any] | None) -> str:
    if state is None:
        return "优先消耗负面/状态诅咒/基础打击防御/低作用牌，保留核心 combo"
    from .combat_policy import (
        can_kill_any_enemy_this_turn,
        frantic_escape_exhaust_resistance,
        is_insatiable_sandpit_combat,
        player_sandpit_amount,
    )

    if can_kill_any_enemy_this_turn(state):
        return "本回合可斩杀，烧牌优先负面与低作用牌（狂乱逃离可消耗）"
    if is_insatiable_sandpit_combat(state):
        amount = player_sandpit_amount(state)
        resistance = frantic_escape_exhaust_resistance(state)
        if resistance >= 200:
            return f"沙坑{amount}层偏低，狂乱逃离保命重要，烧牌时尽量保留"
        if resistance >= 50:
            return f"沙坑{amount}层，狂乱逃离有一定价值，仅在其他牌更差时再消耗"
        return f"沙坑{amount}层较充裕，狂乱逃离可与其他低作用牌一并考虑消耗"
    return "优先消耗负面/状态诅咒/基础打击防御/低作用牌，保留核心 combo"


def exhaust_pick_score(
    card: dict[str, Any],
    *,
    deck: list[dict[str, Any]] | None = None,
    state: dict[str, Any] | None = None,
) -> int:
    """战斗内指定烧牌：分数越高越应该被消耗。"""
    deck = deck or []
    score = removal_score(card, deck=deck)
    card_id = normalize_card_id(card.get("card_id"))

    if card_id != FRANTIC_ESCAPE_CARD_ID:
        if should_dump_status_card(card):
            score = max(score, 250)
        elif is_status_card(card):
            score = max(score, 200)

    if state is not None:
        energy = player_energy(state)
        cost = _optional_int(card.get("energy_cost"))
        if cost is not None and energy is not None and cost > energy:
            score += 30

        tempo = combat_hand_pick_score(card, state=state, deck=deck)
        if tempo > 40:
            score -= tempo // 3
        elif tempo > 20:
            score -= tempo // 4

    if card_id == FRANTIC_ESCAPE_CARD_ID and state is not None:
        from .combat_policy import frantic_escape_exhaust_resistance

        score -= frantic_escape_exhaust_resistance(state)

    return score


def removal_score(card: dict[str, Any], *, deck: list[dict[str, Any]] | None = None) -> int:
    """分数越高越应该被删。"""
    deck = deck or []
    card_id = normalize_card_id(card.get("card_id"))
    rules = _rules(card)
    score = 0

    if card_id in STATUS_OR_CURSE_IDS:
        score += 200
    if card_id in JUNK_CARD_IDS:
        score += 80
    if "strike" in card_id.lower() and card.get("upgraded") is not True:
        score += 70
    if "defend" in card_id.lower() and card.get("upgraded") is not True:
        score += 65

    if _is_status_or_curse_rules(rules):
        score += 150

    if card.get("upgraded") is True:
        score -= 35

    if card_id in SYNERGY_CARD_IDS:
        score -= 80

    if _has_draw_or_energy(rules):
        score -= 45
    if _has_scaling_or_combo(rules):
        score -= 40

    rarity = str(card.get("rarity") or "").lower()
    if rarity == "rare":
        score -= 50
    elif rarity == "uncommon":
        score -= 20

    if card_id:
        duplicates = sum(
            1 for item in deck
            if normalize_card_id(item.get("card_id")) == card_id
        )
        if duplicates >= 3 and card_id in JUNK_CARD_IDS:
            score += 15 * (duplicates - 2)

    cost = _optional_int(card.get("energy_cost")) or 0
    damage = _primary_damage(card)
    if cost >= 2 and damage is not None and damage <= 6:
        score += 20

    if cost >= 3 and damage is None and "block" not in rules and "格挡" not in rules:
        score += 15

    return score


def upgrade_score(
    card: dict[str, Any],
    *,
    deck: list[dict[str, Any]] | None = None,
    intent: str = "upgrade",
    smith_count: int = 0,
) -> int:
    """分数越高越值得升级/附魔。"""
    if card.get("upgraded") is True:
        return -999

    deck = deck or []
    card_id = normalize_card_id(card.get("card_id"))
    rules = _rules(card)
    score = 0

    score += _estimate_upgrade_quality(card, deck=deck)
    score += _deck_synergy_bonus(card_id, deck)

    if card_id in SYNERGY_CARD_IDS:
        score += 25
    score += _upgrade_status_bonus(card, rules)
    if _has_draw_or_energy(rules):
        score += 18
    if _has_scaling_or_combo(rules):
        score += 16
    if _is_multi_hit(rules, card):
        score += 12

    rarity = str(card.get("rarity") or "").lower()
    if rarity == "rare":
        score += 15
    elif rarity == "uncommon":
        score += 8

    card_type = str(card.get("card_type") or "").lower()
    if card_type == "attack" and not _is_basic_strike(card_id):
        score += 6
    if card_type == "power":
        score += 10

    if _is_basic_strike(card_id) or _is_basic_defend(card_id):
        score -= 35

    if smith_count > 1:
        if _has_draw_or_energy(rules):
            score += 22
        if "block" in rules.lower() or "格挡" in rules:
            score += 14
        if _is_basic_strike(card_id):
            score -= 25

    if intent == "enchant" and card_type == "attack":
        score += 5

    return score


def transform_score(card: dict[str, Any], *, deck: list[dict[str, Any]] | None = None) -> int:
    """变化牌：优先拿当前价值最低的牌去赌。"""
    return removal_score(card, deck=deck)


def generic_deck_score(card: dict[str, Any], *, deck: list[dict[str, Any]] | None = None) -> int:
    deck = deck or []
    score = upgrade_score(card, deck=deck) - removal_score(card, deck=deck)
    meta_bonus, _ = survival_pick_bonus(card, deck=deck)
    return score + meta_bonus


def reward_card_score(
    card: dict[str, Any],
    *,
    deck: list[dict[str, Any]] | None = None,
    run: dict[str, Any] | None = None,
) -> int:
    """战斗后选牌评分：联动优先，前3层偏攻击，中后期平衡攻防与抽牌。"""
    score, _ = _reward_card_score_breakdown(card, deck=deck, run=run)
    return score


def _reward_card_score_breakdown(
    card: dict[str, Any],
    *,
    deck: list[dict[str, Any]] | None = None,
    run: dict[str, Any] | None = None,
) -> tuple[int, list[str]]:
    deck = deck or []
    run = run or {}
    reasons: list[str] = []

    score = upgrade_score(card, deck=deck) - removal_score(card, deck=deck)
    profile = analyze_deck_profile(deck)
    synergy_bonus, synergy_reasons = reward_synergy_bonus(card, profile)
    score += synergy_bonus
    reasons.extend(synergy_reasons)

    meta_bonus, meta_reasons = survival_pick_bonus(card, run=run, deck=deck)
    score += meta_bonus
    reasons.extend(meta_reasons)

    floor = _optional_int(run.get("floor")) or 1
    card_type = str(card.get("card_type") or "").lower()
    card_id = normalize_card_id(card.get("card_id"))
    rules = _rules(card)
    balance = analyze_deck_balance(deck, floor=floor)

    draw_amount = _primary_draw(card) or 0
    block_amount = _primary_block(card) or 0
    has_draw = draw_amount > 0 or _is_draw_card(card)
    has_block = block_amount > 0 or _is_block_card(card)
    record = get_card_record(card_id) if card_id else None
    if draw_amount <= 0 and record and record.cards_draw:
        draw_amount = record.cards_draw
        has_draw = True

    if floor <= 3 and card_type == "attack" and synergy_bonus < 20:
        score += 35
        reasons.append("前3层补攻击+35")
    if floor <= 3 and card_id in EARLY_LOW_PRIORITY_SKILL_IDS:
        score -= 30
        reasons.append("前3层优先攻击，功能技-30")
    elif floor <= 3 and card_type == "skill" and not has_block and not has_draw:
        score -= 18
        reasons.append("前3层非攻防技能-18")
    if floor <= 3 and card_id in JUNK_CARD_IDS:
        score -= 25
        reasons.append("前期低质基础牌-25")

    if balance.needs_draw and has_draw:
        bonus = draw_amount * 14 + 18
        score += bonus
        reasons.append(f"卡组缺抽牌({balance.draw_card_count}张)+{bonus}")
    elif floor >= 8 and has_draw:
        bonus = draw_amount * 10 + 12
        score += bonus
        reasons.append(f"中后期补抽牌+{bonus}")
    elif floor >= 8 and _has_draw_or_energy(rules) and not has_draw:
        score += 8
        reasons.append("中后期功能牌+8")

    draw_cards = balance.draw_card_count
    if draw_cards >= 4 and ("energy" in rules.lower() or "能量" in rules):
        score += 18
        reasons.append("抽牌已够，优先加费+18")
    elif draw_cards >= 4 and _has_draw_or_energy(rules) and not ("energy" in rules.lower() or "能量" in rules):
        score -= 8
        reasons.append("抽牌已够，再拿抽牌-8")

    if balance.needs_defense and has_block:
        bonus = 22 + block_amount * 4
        score += bonus
        reasons.append(f"卡组缺防御，格挡牌+{bonus}")
    elif balance.attack_saturated and has_block:
        bonus = 30 + block_amount * 3
        score += bonus
        reasons.append(f"攻击偏多，补格挡+{bonus}")
    elif floor > 3 and card_type == "skill" and has_block:
        score += 10 + block_amount
        reasons.append(f"中后期技能格挡+{10 + block_amount}")

    if balance.attack_saturated and _is_attack_card(card) and synergy_bonus < 20:
        penalty = 40
        score -= penalty
        reasons.append(f"攻击牌已饱和-{penalty}")
    elif balance.needs_defense and _is_attack_card(card) and not has_block and synergy_bonus < 15:
        score -= 12
        reasons.append("缺防御时纯攻击-12")

    if card_type == "skill" and has_draw and not has_block and floor > 3:
        score += 6
        reasons.append("功能技能+6")

    hist_bonus, hist_reasons = historical_pick_bonus(card_id, deck=deck)
    score += hist_bonus
    reasons.extend(hist_reasons)

    return score, reasons


def historical_pick_bonus(
    card_id: str | None,
    *,
    deck: list[dict[str, Any]] | None = None,
) -> tuple[int, list[str]]:
    """run 历史终局表现软偏好（低权重；起手/base 牌不计入）。"""
    if not card_id or card_id in STARTER_CARD_IDS:
        return 0, []

    deck = deck or []
    deck_ids = {
        normalize_card_id(item.get("card_id"))
        for item in deck
        if item.get("card_id")
    }
    deck_ids.discard("")

    bonus = get_card_historical_bonus().get(card_id, 0)
    reasons: list[str] = []
    if bonus:
        reasons.append(f"历史run软参考{'+' if bonus > 0 else ''}{bonus}")

    pair_bonus = 0
    for pair, value in get_card_pair_historical_bonus().items():
        if card_id in pair and pair.intersection(deck_ids):
            pair_bonus = max(pair_bonus, value)
    if pair_bonus:
        bonus += pair_bonus
        reasons.append(f"历史组合软参考+{pair_bonus}")

    return bonus, reasons


def reward_card_score_detail(
    card: dict[str, Any],
    *,
    deck: list[dict[str, Any]] | None = None,
    run: dict[str, Any] | None = None,
) -> tuple[int, list[str]]:
    return _reward_card_score_breakdown(card, deck=deck, run=run)


def should_skip_reward_cards(
    cards: list[dict[str, Any]],
    *,
    deck: list[dict[str, Any]] | None = None,
    run: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """攻击牌偏多且缺防御时，若三张奖励都无法有效补强则跳过。"""
    if not cards:
        return False, ""

    deck = deck or []
    run = run or {}
    floor = _optional_int(run.get("floor")) or 1
    if floor <= 3:
        return False, ""

    balance = analyze_deck_balance(deck, floor=floor)
    if not balance.attack_saturated:
        return False, ""

    ranked: list[tuple[dict[str, Any], int, list[str]]] = []
    for card in cards:
        score, reasons = _reward_card_score_breakdown(card, deck=deck, run=run)
        ranked.append((card, score, reasons))

    ranked.sort(key=lambda item: item[1], reverse=True)
    best_card, best_score, best_reasons = ranked[0]
    balance_hint = describe_deck_balance(balance)
    profile = analyze_deck_profile(deck)
    synergy_bonus, _ = reward_synergy_bonus(best_card, profile)

    all_attack_offers = all(
        _is_attack_card(card) and not _card_adds_defense(card) and not _is_draw_card(card)
        for card in cards
    )

    if balance.attack_saturated and all_attack_offers:
        if synergy_bonus >= 30:
            return False, ""
        names = "、".join(str(card.get("name") or card.get("card_id") or "?") for card in cards)
        return True, (
            f"{balance_hint}，三张奖励({names})全是攻击牌且卡组已缺防御，跳过选牌"
        )

    if best_score >= 45:
        return False, ""

    if synergy_bonus >= 25 and best_score >= REWARD_SKIP_SCORE:
        return False, ""

    if _card_adds_defense(best_card) and best_score >= 18:
        return False, ""

    if balance.needs_draw and _is_draw_card(best_card) and best_score >= 20:
        return False, ""

    if (
        _is_attack_card(best_card)
        and not _card_adds_defense(best_card)
        and best_score < 28
    ):
        names = "、".join(str(card.get("name") or card.get("card_id") or "?") for card in cards)
        return True, (
            f"{balance_hint}，三张奖励({names})以攻击为主且最高评分仅{best_score}，跳过选牌"
        )

    if best_score < REWARD_SKIP_SCORE:
        return True, f"{balance_hint}，最高评分{best_score}偏低，跳过选牌"

    return False, ""


def build_reward_card_analysis(
    cards: list[dict[str, Any]],
    *,
    deck: list[dict[str, Any]] | None = None,
    run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    deck = deck or []
    run = run or {}
    floor = _optional_int(run.get("floor")) or 1
    balance = analyze_deck_balance(deck, floor=floor)
    options: list[dict[str, Any]] = []
    for card in cards:
        score, reasons = _reward_card_score_breakdown(card, deck=deck, run=run)
        options.append({
            "index": card.get("index"),
            "card_id": card.get("card_id"),
            "name": card.get("name"),
            "score": score,
            "reasons": reasons,
        })
    options.sort(key=lambda item: item.get("score") or 0, reverse=True)
    pick, pick_score = pick_reward_card(cards, deck=deck, run=run)
    skip, skip_reason = should_skip_reward_cards(cards, deck=deck, run=run)
    return {
        "deck_balance": {
            "attack_count": balance.attack_count,
            "block_card_count": balance.block_card_count,
            "draw_card_count": balance.draw_card_count,
            "total": balance.total,
            "needs_defense": balance.needs_defense,
            "needs_draw": balance.needs_draw,
            "attack_saturated": balance.attack_saturated,
            "summary": describe_deck_balance(balance),
        },
        "card_options_scored": options,
        "recommended_card_index": pick.get("index") if pick else None,
        "recommended_card_score": pick_score,
        "should_skip": skip,
        "skip_reason": skip_reason or None,
    }


def pick_reward_card(
    cards: list[dict[str, Any]],
    *,
    deck: list[dict[str, Any]] | None = None,
    run: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, int | None]:
    if not cards:
        return None, None
    deck = deck or []
    run = run or {}
    best = _pick_best(cards, lambda card: reward_card_score(card, deck=deck, run=run))
    if best is None:
        return None, None
    return best, reward_card_score(best, deck=deck, run=run)


def build_selection_summary(state: dict[str, Any]) -> dict[str, Any] | None:
    selection = load_selection(state)
    if not selection:
        return None

    cards = [
        card for card in (selection.get("cards") or [])
        if isinstance(card, dict)
    ]
    if not cards:
        return None

    kind = str(selection.get("kind") or "")
    prompt = str(selection.get("prompt") or "")
    required_count = parse_required_selection_count(selection)
    selected_indices = sorted(parse_selected_indices(selection, cards))
    deck = [
        card for card in ((state.get("run") or {}).get("deck") or [])
        if isinstance(card, dict)
    ]
    intent = infer_deck_selection_intent(kind=kind, prompt=prompt)
    recommended = pick_deck_card(cards, kind=kind, prompt=prompt, deck=deck, state=state)

    scored = []
    for card in cards:
        if intent == "remove":
            score = removal_score(card, deck=deck)
        elif intent == "exhaust":
            score = exhaust_pick_score(card, deck=deck, state=state)
        elif intent in {"upgrade", "enchant"}:
            score = upgrade_score(card, deck=deck, intent=intent)
        elif intent == "transform":
            score = transform_score(card, deck=deck)
        elif is_combat_tempo_selection(kind):
            score = combat_hand_pick_score(card, state=state, deck=deck)
        else:
            score = generic_deck_score(card, deck=deck)
        scored.append({
            "index": card.get("index"),
            "card_id": card.get("card_id"),
            "name": card.get("name"),
            "score": score,
            "upgraded": card.get("upgraded"),
        })

    survival_meta = build_card_survival_summary(
        cards,
        run=state.get("run") or {},
        deck=deck,
    ) if intent == "generic" and not is_combat_tempo_selection(kind) else None

    scored.sort(key=lambda item: item["score"], reverse=True)
    return {
        "kind": kind,
        "prompt": prompt,
        "intent": intent,
        "required_count": required_count,
        "selected_indices": selected_indices,
        "remaining_count": max(0, required_count - len(selected_indices)),
        "combat_pick_context": (
            describe_exhaust_pick_context(state)
            if intent == "exhaust"
            else describe_combat_pick_context(state)
            if is_combat_tempo_selection(kind)
            else None
        ),
        "recommended_index": recommended.get("index") if recommended else None,
        "recommended_card_id": recommended.get("card_id") if recommended else None,
        "ranked_cards": scored,
        "card_survival_meta": survival_meta,
        "rule": _intent_rule(intent, kind=kind),
    }


def _intent_rule(intent: str, *, kind: str = "") -> str:
    if intent == "exhaust":
        return (
            "战斗内烧牌/消耗：优先负面状态诅咒、基础打击防御、高费低收益与重复废牌；"
            "保留 synergy 核心牌；沙坑越少越勿耗狂乱逃离，沙坑充裕或可斩杀时可消耗"
        )
    if is_combat_tempo_selection(kind):
        return "战斗内选牌：按本回合即时价值；无攻击意图优先伤害/抽牌，有威胁再拿格挡"
    return {
        "remove": "删牌：优先删除最没用/重复/状态curse/基础打击防御",
        "upgrade": "升级：优先提升幅度大、与卡组有combo的核心牌",
        "enchant": "附魔/增强：优先核心输出、过牌、加费或combo牌",
        "transform": "变化：优先拿当前价值最低的牌去变化",
    }.get(intent, "按牌面价值选择")


def _primary_block(card: dict[str, Any]) -> int | None:
    for item in card.get("dynamic_values") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").lower()
        if name != "block":
            continue
        value = _optional_int(item.get("current_value")) or _optional_int(item.get("base_value"))
        if value is not None:
            return value

    rules = _rules(card)
    match = re.search(r"gain\s+(\d+)\s+block|获得\s*(\d+)\s*点?格挡", rules, flags=re.IGNORECASE)
    if match:
        return _optional_int(match.group(1) or match.group(2))
    return None


def _primary_draw(card: dict[str, Any]) -> int | None:
    for item in card.get("dynamic_values") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").lower()
        if name != "draw":
            continue
        value = _optional_int(item.get("current_value")) or _optional_int(item.get("base_value"))
        if value is not None:
            return value

    rules = _rules(card)
    match = re.search(r"draw\s+(\d+)|抽\s*(\d+)\s*张", rules, flags=re.IGNORECASE)
    if match:
        return _optional_int(match.group(1) or match.group(2))
    return None


def _is_pure_block_card(card: dict[str, Any], *, block: int = 0) -> bool:
    card_id = normalize_card_id(card.get("card_id"))
    if card_id in {"FLAME_BARRIER", "DEFEND_IRONCLAD", "DEFEND", "IMPERVIOUS", "BARRICADE"}:
        return True
    rules = _rules(card)
    has_block = block > 0 or "block" in rules or "格挡" in rules
    has_damage = (_primary_damage(card) or 0) > 0 or "damage" in rules or "伤害" in rules
    has_draw = (_primary_draw(card) or 0) > 0 or "draw" in rules or "抽" in rules
    return has_block and not has_damage and not has_draw


def _pick_best(
    cards: list[dict[str, Any]],
    scorer: Any,
    *,
    exclude_indices: set[int] | frozenset[int] | None = None,
) -> dict[str, Any] | None:
    exclude = set(exclude_indices or ())
    best: dict[str, Any] | None = None
    best_score: int | None = None
    for card in cards:
        idx = _optional_int(card.get("index"))
        if idx is not None and idx in exclude:
            continue
        score = scorer(card)
        if best is None or best_score is None or score > best_score:
            best = card
            best_score = score
        elif score == best_score and best is not None:
            best_idx = _optional_int(best.get("index"))
            card_idx = _optional_int(card.get("index"))
            if best_idx is None:
                best_idx = 999
            if card_idx is None:
                card_idx = 999
            if card_idx < best_idx:
                best = card
    return best


def _deck_synergy_bonus(card_id: str, deck: list[dict[str, Any]]) -> int:
    if not card_id:
        return 0

    attack_count = sum(1 for card in deck if _is_attack_card(card))
    skill_count = sum(1 for card in deck if _is_skill_card(card))

    if card_id in {"FINISHER", "STOMP", "CONFLAGRATION"}:
        return min(attack_count, 12)
    if card_id in {"LUNAR_BLAST", "PINPOINT"}:
        return min(skill_count, 12)
    if card_id == "BODY_SLAM":
        block_cards = sum(1 for card in deck if "block" in _rules(card) or "格挡" in _rules(card))
        return min(block_cards * 2, 10)
    if card_id == "PERFECTED_STRIKE":
        return min(_count_strike_cards_in_deck(deck) * 3, 36)
    if card_id == "ASHEN_STRIKE":
        exhaust_cards = sum(1 for card in deck if _has_exhaust_keyword(card))
        return min(exhaust_cards * 3, 30)
    return 0


def _estimate_upgrade_quality(card: dict[str, Any], *, deck: list[dict[str, Any]] | None = None) -> int:
    """综合升级收益：按效果类型加权，易伤/虚弱/增益略高于纯数值。"""
    deck = deck or []
    rules = _rules(card)
    total = 0
    matched = False

    for item in card.get("dynamic_values") or []:
        if not isinstance(item, dict):
            continue
        stat_name = str(item.get("name") or "")
        base = _optional_int(item.get("base_value"))
        enchanted = _optional_int(item.get("enchanted_value"))
        current = _optional_int(item.get("current_value"))
        if base is None:
            continue
        upgraded = enchanted if enchanted is not None and enchanted != base else None
        if upgraded is None and current is not None and current != base:
            upgraded = current
        if upgraded is None or upgraded <= base:
            continue
        delta = upgraded - base
        weight = _upgrade_stat_weight(stat_name)
        scale = _deck_scale_factor(card, deck, rules, stat_name=stat_name)
        total += delta * weight * scale
        matched = True

    if not matched:
        total += _estimate_upgrade_delta(card) * 4
        total += _estimate_rules_scaling_upgrade_bonus(card, deck, rules)

    total += _upgrade_bonus_from_rules(rules)
    return total


def _upgrade_stat_weight(name: str) -> int:
    """各升级属性分值：同档位的 debuff / buff / 功能 / 基础数值。"""
    lowered = name.lower().replace("_", "")
    weights: tuple[tuple[str, int], ...] = (
        # 敌人 debuff
        ("vulnerable", 9),
        ("weak", 9),
        ("frail", 8),
        ("poison", 7),
        ("bind", 7),
        ("mark", 7),
        # 自身 buff / 能力
        ("strength", 10),
        ("dexterity", 9),
        ("artifact", 10),
        ("focus", 10),
        ("platedarmor", 9),
        ("metallicize", 8),
        ("thorns", 7),
        ("buffer", 9),
        ("ritual", 8),
        # 功能
        ("draw", 12),
        ("energy", 13),
        ("calculatedhits", 8),
        ("hits", 8),
        ("magicnumber", 9),
        # 基础数值
        ("damage", 4),
        ("calculateddamage", 4),
        ("block", 3),
    )
    for key, weight in weights:
        if key in lowered:
            return weight
    return 2


def _upgrade_bonus_from_rules(rules: str) -> int:
    if not rules.strip():
        return 0
    bonus = 0
    for pattern, weight in (
        (r"vulnerable\s*\+?\s*(\d+)", 9),
        (r"易伤.*?\+?\s*(\d+)", 9),
        (r"weak\s*\+?\s*(\d+)", 9),
        (r"虚弱.*?\+?\s*(\d+)", 9),
        (r"frail\s*\+?\s*(\d+)", 8),
        (r"脆弱.*?\+?\s*(\d+)", 8),
        (r"strength\s*\+?\s*(\d+)", 10),
        (r"力量.*?\+?\s*(\d+)", 10),
        (r"dexterity\s*\+?\s*(\d+)", 9),
        (r"敏捷.*?\+?\s*(\d+)", 9),
        (r"artifact\s*\+?\s*(\d+)", 10),
        (r"人工制品.*?\+?\s*(\d+)", 10),
        (r"draw\s*\+?\s*(\d+)", 12),
        (r"抽.*?\+?\s*(\d+)", 12),
        (r"energy\s*\+?\s*(\d+)", 13),
        (r"能量.*?\+?\s*(\d+)", 13),
    ):
        for match in re.finditer(pattern, rules, flags=re.IGNORECASE):
            delta = _optional_int(match.group(1))
            if delta is not None and delta > 0:
                bonus += delta * weight
    return bonus


def _upgrade_status_bonus(card: dict[str, Any], rules: str) -> int:
    """升级后新增或强化状态类效果的小额加分（避免与 quality 重复计太高）。"""
    bonus = 0
    for item in card.get("dynamic_values") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        base = _optional_int(item.get("base_value"))
        upgraded = _optional_int(item.get("enchanted_value")) or _optional_int(item.get("current_value"))
        if base is None or upgraded is None or upgraded <= base:
            continue
        if _is_debuff_stat(name):
            bonus += 4
        elif _is_buff_stat(name):
            bonus += 5
    if bonus:
        return bonus

    lowered = rules.lower()
    if any(token in lowered for token in ("vulnerable", "易伤", "weak", "虚弱", "frail", "脆弱")):
        return 4
    if any(token in lowered for token in ("strength", "力量", "dexterity", "敏捷", "artifact")):
        return 5
    return 0


def _is_debuff_stat(name: str) -> bool:
    lowered = name.lower()
    return any(token in lowered for token in ("vulnerable", "weak", "frail", "poison", "bind", "mark"))


def _is_buff_stat(name: str) -> bool:
    lowered = name.lower()
    return any(
        token in lowered
        for token in ("strength", "dexterity", "artifact", "focus", "metallicize", "thorns", "plated", "buffer", "ritual")
    )


def _estimate_upgrade_delta(card: dict[str, Any]) -> int:
    for item in card.get("dynamic_values") or []:
        if not isinstance(item, dict):
            continue
        base = _optional_int(item.get("base_value"))
        enchanted = _optional_int(item.get("enchanted_value"))
        current = _optional_int(item.get("current_value"))
        if base is None:
            continue
        upgraded = enchanted if enchanted is not None and enchanted != base else None
        if upgraded is None and current is not None and current != base:
            upgraded = current
        if upgraded is not None and upgraded > base:
            return upgraded - base

    rules = _rules(card)
    numbers = [int(match.group(1)) for match in re.finditer(r"\b(\d+)\b", rules)]
    if len(numbers) >= 2:
        return max(numbers[1] - numbers[0], 0)

    card_id = normalize_card_id(card.get("card_id"))
    if "STRIKE" in card_id:
        return 3
    if "DEFEND" in card_id:
        return 3
    return 2


def _primary_damage(card: dict[str, Any]) -> int | None:
    for item in card.get("dynamic_values") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").lower()
        if name not in {"damage", "calculateddamage"}:
            continue
        value = _optional_int(item.get("current_value")) or _optional_int(item.get("base_value"))
        if value is not None:
            return value

    rules = _rules(card)
    match = re.search(r"deal\s+(\d+)\s+damage|造成\s*(\d+)\s*点?伤害", rules, flags=re.IGNORECASE)
    if match:
        return _optional_int(match.group(1) or match.group(2))
    return None


def _is_attack_card(card: dict[str, Any]) -> bool:
    if str(card.get("card_type") or "").lower() == "attack":
        return True
    rules = _rules(card)
    return "damage" in rules or "伤害" in rules


def _is_skill_card(card: dict[str, Any]) -> bool:
    if str(card.get("card_type") or "").lower() == "skill":
        return True
    rules = _rules(card)
    return "draw" in rules or "抽" in rules


def _is_block_card(card: dict[str, Any]) -> bool:
    if (_primary_block(card) or 0) > 0:
        return True
    rules = _rules(card).lower()
    return "block" in rules or "格挡" in rules


def _is_draw_card(card: dict[str, Any]) -> bool:
    if (_primary_draw(card) or 0) > 0:
        return True
    rules = _rules(card).lower()
    return "draw" in rules or "抽" in rules


def _card_adds_defense(card: dict[str, Any]) -> bool:
    return _is_block_card(card) or _is_pure_block_card(card, block=_primary_block(card) or 0)


def _is_multi_hit(rules: str, card: dict[str, Any]) -> bool:
    if re.search(r"(\d+)\s+times|hit.*?(\d+)|次", rules, flags=re.IGNORECASE):
        return True
    for item in card.get("dynamic_values") or []:
        if str(item.get("name") or "") in {"CalculatedHits", "Hits"}:
            value = _optional_int(item.get("current_value")) or _optional_int(item.get("base_value"))
            if value is not None and value > 1:
                return True
    return False


def _has_draw_or_energy(rules: str) -> bool:
    lowered = rules.lower()
    return any(token in lowered for token in ("draw", "energy", "抽", "能量"))


def _has_scaling_or_combo(rules: str) -> bool:
    lowered = rules.lower()
    if any(
        token in lowered
        for token in (
            "for each",
            "whenever",
            "each time",
            "already played",
            "containing",
            "additional damage for",
            "每",
            "每当",
            "每次",
            "含有",
            "额外",
        )
    ):
        return True
    return bool(re.search(r"strike|打击", lowered, flags=re.IGNORECASE))


def _is_basic_strike(card_id: str) -> bool:
    normalized = normalize_card_id(card_id)
    return normalized in JUNK_CARD_IDS and "STRIKE" in normalized


def _is_basic_defend(card_id: str) -> bool:
    normalized = normalize_card_id(card_id)
    return normalized in JUNK_CARD_IDS and "DEFEND" in normalized


def _count_strike_cards_in_deck(deck: list[dict[str, Any]]) -> int:
    return sum(1 for card in deck if _card_contains_strike_name(card))


def _card_contains_strike_name(card: dict[str, Any]) -> bool:
    card_id = normalize_card_id(card.get("card_id"))
    name = str(card.get("name") or "")
    if "STRIKE" in card_id:
        return True
    return "打击" in name


def _has_exhaust_keyword(card: dict[str, Any]) -> bool:
    card_id = normalize_card_id(card.get("card_id"))
    if card_id in {"TRUE_GRIT", "BURNING_PACT", "OFFERING", "CORRUPTION", "SENTINEL", "FEED"}:
        return True
    rules = _rules(card).lower()
    keywords = card.get("keywords")
    if isinstance(keywords, list) and any("exhaust" in str(keyword).lower() for keyword in keywords):
        return True
    return "exhaust" in rules or "消耗" in rules


def _is_per_strike_scaling_card(card_id: str, rules: str) -> bool:
    if card_id in {"PERFECTED_STRIKE"}:
        return True
    lowered = rules.lower()
    return bool(
        re.search(
            r"containing\s+[「\"']?strike|"
            r"additional\s+damage\s+for\s+(?:all\s+)?(?:your\s+)?cards?\s+containing|"
            r"含有.*?strike|含有.*?打击|"
            r"名称.*?打击",
            lowered,
            flags=re.IGNORECASE,
        )
    )


def _is_per_exhaust_scaling_card(card_id: str, rules: str) -> bool:
    if card_id in {"ASHEN_STRIKE"}:
        return True
    lowered = rules.lower()
    return "exhaust pile" in lowered or "消耗堆" in lowered or "for each card in your exhaust" in lowered


def _deck_scale_factor(
    card: dict[str, Any],
    deck: list[dict[str, Any]],
    rules: str,
    *,
    stat_name: str,
) -> int:
    card_id = normalize_card_id(card.get("card_id"))
    lowered_name = stat_name.lower()

    if _is_per_strike_scaling_card(card_id, rules):
        if lowered_name == "damage":
            return 1
        return min(max(_count_strike_cards_in_deck(deck), 1), 18)

    if _is_per_exhaust_scaling_card(card_id, rules):
        if lowered_name == "damage" and not _is_per_exhaust_scaling_card(card_id, rules):
            return 1
        exhaust_count = sum(1 for item in deck if _has_exhaust_keyword(item))
        return min(max(exhaust_count, 1), 15)

    if card_id in {"FINISHER", "STOMP", "CONFLAGRATION"} and lowered_name != "damage":
        attack_count = sum(1 for item in deck if _is_attack_card(item))
        return min(max(attack_count, 1), 12)

    if card_id in {"LUNAR_BLAST", "PINPOINT"} and lowered_name != "damage":
        skill_count = sum(1 for item in deck if _is_skill_card(item))
        return min(max(skill_count, 1), 12)

    return 1


def _upgrade_rules_text(card: dict[str, Any]) -> str:
    for key in (
        "upgraded_rules_text",
        "enchanted_rules_text",
        "rules_text_upgraded",
        "preview_rules_text",
        "upgraded_description",
    ):
        value = card.get(key)
        if value:
            return str(value)
    return ""


def _extract_per_strike_bonus(rules: str) -> int | None:
    patterns = (
        r"deals?\s+(\d+)\s+additional\s+damage\s+for\s+(?:all\s+)?(?:your\s+)?cards?\s+containing",
        r"额外.*?(\d+)\s*点?伤害.*?打击",
        r"打击.*?额外.*?(\d+)\s*点?伤害",
        r"含有.*?打击.*?(\d+)\s*点?伤害",
    )
    for pattern in patterns:
        match = re.search(pattern, rules, flags=re.IGNORECASE)
        if match:
            return _optional_int(match.group(1))
    return None


def _extract_per_exhaust_bonus(rules: str) -> int | None:
    patterns = (
        r"deals?\s+(\d+)\s+additional\s+damage\s+for\s+each\s+card\s+in\s+your\s+exhaust",
        r"消耗堆.*?额外.*?(\d+)\s*点?伤害",
        r"每张消耗堆.*?(\d+)\s*点?伤害",
    )
    for pattern in patterns:
        match = re.search(pattern, rules, flags=re.IGNORECASE)
        if match:
            return _optional_int(match.group(1))
    return None


def _estimate_rules_scaling_upgrade_bonus(
    card: dict[str, Any],
    deck: list[dict[str, Any]],
    rules: str,
) -> int:
    """从规则文本对比推断「每张牌 +N」类升级收益（dynamic_values 未给出 delta 时兜底）。"""
    card_id = normalize_card_id(card.get("card_id"))
    upgraded_rules = _upgrade_rules_text(card)
    base_rules = str(card.get("rules_text") or rules)

    if upgraded_rules and upgraded_rules.strip() != base_rules.strip():
        if _is_per_strike_scaling_card(card_id, base_rules) or _is_per_strike_scaling_card(card_id, upgraded_rules):
            base_bonus = _extract_per_strike_bonus(base_rules)
            upgraded_bonus = _extract_per_strike_bonus(upgraded_rules)
            if base_bonus is not None and upgraded_bonus is not None and upgraded_bonus > base_bonus:
                delta = upgraded_bonus - base_bonus
                return delta * min(_count_strike_cards_in_deck(deck), 18) * 6

        if _is_per_exhaust_scaling_card(card_id, base_rules) or _is_per_exhaust_scaling_card(card_id, upgraded_rules):
            base_bonus = _extract_per_exhaust_bonus(base_rules)
            upgraded_bonus = _extract_per_exhaust_bonus(upgraded_rules)
            if base_bonus is not None and upgraded_bonus is not None and upgraded_bonus > base_bonus:
                delta = upgraded_bonus - base_bonus
                exhaust_count = sum(1 for item in deck if _has_exhaust_keyword(item))
                return delta * min(exhaust_count, 15) * 6

    return 0


def _is_status_or_curse_rules(rules: str) -> bool:
    lowered = rules.lower()
    return any(
        token in lowered
        for token in (
            "unplayable", "ethereal", "status", "curse",
            "无法打出", "状态", "诅咒", "虚无",
        )
    )


def _rules(card: dict[str, Any]) -> str:
    return str(card.get("resolved_rules_text") or card.get("rules_text") or "")


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None
