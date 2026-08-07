from __future__ import annotations

import re
from typing import Any

from .action_utils import extract_action_name, normalize_action_item

FRANTIC_ESCAPE_CARD_ID = "FRANTIC_ESCAPE"
POWER_CARD_PLAY_VALUE_BONUS = 20

# 状态/诅咒牌（战斗内应尽快处理；虚无牌除外）
STATUS_CARD_IDS: frozenset[str] = frozenset({
    "WOUND",
    "DAZED",
    "SLIMED",
    "BURN",
    "VOID",
    "CLUMSY",
    "INJURY",
    "SHAME",
    "DOUBT",
    "PAIN",
    "REGRET",
    "WRITHE",
    "DECAY",
    "NORMALITY",
    "CURSE",
})

# 高方差牌：优先用稳定 card_id；名称仅作兜底匹配
HIGH_VARIANCE_CARD_IDS: frozenset[str] = frozenset({
    "OFFERING",
    "ACROBATICS",
    "ADRENALINE",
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
})

# 无 card_id 时的显示名兜底（中/英/升级版关键词）
HIGH_VARIANCE_NAME_KEYWORDS: tuple[str, ...] = (
    "offering", "祭品",
    "acrobatics", "杂技",
    "adrenaline", "肾上腺素",
    "calculated gamble", "计算下注",
    "prepared", "准备",
    "battle trance", "战斗专注",
    "pommel strike", "剑柄打击",
    "shrug it off", "耸肩无视",
    "coolheaded", "冷静头脑",
    "skim", "掠过",
    "compile driver", "编译冲击",
    "backflip", "后空翻",
    "escape plan", "逃脱计划",
    "expertise", "专家",
    "deep breath", "深呼吸",
    "secret technique", "密技",
    "secret weapon", "秘武",
    "discovery", "发现",
    "mayhem", "乾坤一掷", "浩劫",
    "havoc", "浩劫",
    "nightmare", "梦魇",
    "reprogram", "重编程",
    "seek", "搜寻",
    "scrawl", "涂鸦",
    "wheel kick", "回旋踢",
    "master reality", "大师现实",
)


def normalize_card_id(card_id: str | None) -> str:
    if not card_id or not str(card_id).strip():
        return ""
    return re.sub(r"[^A-Z0-9_]", "", str(card_id).strip().upper())


def state_hand_has_card_id(state: dict[str, Any]) -> bool:
    for card in iter_hand_cards(state):
        if normalize_card_id(card.get("card_id")):
            return True
    return False


def iter_hand_cards(state: dict[str, Any]) -> list[dict[str, Any]]:
    hand = _raw_combat_hand(state)
    if not isinstance(hand, list):
        return []

    cards: list[dict[str, Any]] = []
    for position, raw in enumerate(hand):
        if not isinstance(raw, dict):
            continue
        card = _normalize_hand_card(raw, position)
        if card is not None:
            cards.append(card)
    return cards


def _raw_combat_hand(state: dict[str, Any]) -> list[Any]:
    combat = state.get("combat") or {}
    hand = combat.get("hand")
    if isinstance(hand, list) and hand:
        return hand

    agent_combat = (state.get("agent_view") or {}).get("combat") or {}
    agent_hand = agent_combat.get("hand")
    if isinstance(agent_hand, list) and agent_hand:
        return agent_hand
    return []


def _normalize_hand_card(raw: dict[str, Any], position: int) -> dict[str, Any] | None:
    index = _optional_int(raw.get("index"))
    if index is None:
        index = _optional_int(raw.get("i"))
    if index is None:
        index = position

    line = _optional_str(raw.get("line"))
    parsed_line = _parse_hand_line(line) if line else {}

    name = _optional_str(raw.get("name")) or parsed_line.get("name")
    rules_text = _optional_str(
        raw.get("resolved_rules_text") or raw.get("rules_text") or parsed_line.get("rules_text")
    )
    energy_cost = _optional_int(raw.get("energy_cost"))
    if energy_cost is None:
        energy_cost = parsed_line.get("energy_cost")

    costs_x = raw.get("costs_x") is True or raw.get("is_x_cost") is True
    if not costs_x:
        costs_x = parsed_line.get("costs_x") is True
    if not costs_x:
        costs_x = card_costs_x({"name": name, "line": line, "card_id": raw.get("card_id")})

    requires_target = raw.get("requires_target")
    if requires_target is None:
        target_hint = raw.get("target")
        requires_target = target_hint not in (None, "", False)
    valid_target_indices = _normalize_target_indices(
        raw.get("valid_target_indices") or raw.get("targets") or []
    )

    playable = raw.get("playable", True) is not False
    if raw.get("why"):
        playable = False

    return {
        "index": index,
        "card_id": _optional_str(raw.get("card_id")),
        "name": name,
        "line": line,
        "card_type": _optional_str(raw.get("card_type")),
        "upgraded": raw.get("upgraded") is True or (name or "").endswith("+"),
        "playable": playable,
        "requires_target": requires_target is True,
        "valid_target_indices": valid_target_indices,
        "energy_cost": energy_cost,
        "costs_x": costs_x,
        "rules_text": rules_text,
        "dynamic_values": raw.get("dynamic_values"),
        "keywords": raw.get("keywords") if isinstance(raw.get("keywords"), list) else [],
    }


def _parse_hand_line(line: str) -> dict[str, Any]:
    text = line.strip()
    if not text:
        return {}

    name = text
    rules_text = None
    energy_cost = None

    if "：" in text:
        name, rules_text = text.split("：", 1)
    elif ": " in text and text.index(": ") < 40:
        name, rules_text = text.split(": ", 1)

    costs_x = False
    cost_match = re.search(r"\[(\d+)费\]", name)
    if cost_match:
        energy_cost = _optional_int(cost_match.group(1))
        name = re.sub(r"\s*\[\d+费\]", "", name).strip()
    elif re.search(r"\[X费\]", name, flags=re.IGNORECASE) or re.search(r"\bX费\b", name):
        energy_cost = None
        costs_x = True
        name = re.sub(r"\s*\[X费\]", "", name, flags=re.IGNORECASE).strip()

    return {
        "name": name.strip() or None,
        "rules_text": (rules_text or "").strip() or None,
        "energy_cost": energy_cost,
        "costs_x": costs_x,
    }


def card_costs_x(card: dict[str, Any]) -> bool:
    if card.get("costs_x") is True or card.get("is_x_cost") is True:
        return True
    for text in (str(card.get("name") or ""), str(card.get("line") or "")):
        if re.search(r"\[X费\]", text, flags=re.IGNORECASE) or re.search(r"\bX费\b", text):
            return True
    return normalize_card_id(card.get("card_id")) in ENERGY_X_COST_CARD_IDS


def effective_card_energy_cost(card: dict[str, Any], current_energy: int | None = None) -> int:
    """卡牌打出时实际消耗的能量；X 费卡消耗当前全部剩余能量。"""
    if card_costs_x(card):
        return max(0, current_energy if current_energy is not None else 0)
    return _optional_int(card.get("energy_cost")) or 0


def card_is_affordable(card: dict[str, Any], current_energy: int | None) -> bool:
    if current_energy is None:
        return True
    if card.get("playable") is False:
        return False
    if card_costs_x(card):
        return True
    cost = _optional_int(card.get("energy_cost"))
    if cost is None:
        return True
    return cost <= current_energy


ENERGY_X_COST_CARD_IDS: frozenset[str] = frozenset({
    "WHIRLWIND",
})

# 获得能量类牌（放血、祭品、肾上腺素等）
ENERGY_RAMP_CARD_IDS: frozenset[str] = frozenset({
    "BLOODLETTING",
    "OFFERING",
    "ADRENALINE",
    "FESTER",
    "BERSERK",
    "DARK_EMBRACE",
    "REAPER_FORM",
    "SOUL_STORM",
    "MAD_SCIENCE",
})


def card_grants_energy(card: dict[str, Any]) -> bool:
    card_id = normalize_card_id(card.get("card_id"))
    if card_id and card_id in ENERGY_RAMP_CARD_IDS:
        return True
    from .card_meta import get_card_record

    record = get_card_record(card_id) if card_id else None
    if record is not None and record.energy_gain and record.energy_gain > 0:
        return True

    rules = str(card.get("resolved_rules_text") or card.get("rules_text") or card.get("line") or "").lower()
    name = str(card.get("name") or "").lower()
    if "放血" in name or "bloodletting" in name:
        return True
    return bool(
        re.search(r"gain\s+\d*\s*energy|gain\s*\[energy", rules)
        or re.search(r"获得\s*\d*\s*点?\s*能量", rules)
    )


def card_energy_gain(card: dict[str, Any]) -> int:
    from .card_meta import get_card_record

    card_id = normalize_card_id(card.get("card_id"))
    record = get_card_record(card_id) if card_id else None
    if record is not None and record.energy_gain:
        return record.energy_gain

    for dynamic_value in card.get("dynamic_values") or []:
        if not isinstance(dynamic_value, dict):
            continue
        name = str(dynamic_value.get("name") or "").strip().lower()
        if name not in {"energy", "energygain"}:
            continue
        value = (
            _optional_int(dynamic_value.get("current_value"))
            or _optional_int(dynamic_value.get("enchanted_value"))
            or _optional_int(dynamic_value.get("base_value"))
        )
        if value is not None and value > 0:
            return value

    rules = str(card.get("resolved_rules_text") or card.get("rules_text") or card.get("line") or "")
    match = re.search(
        r"gain\s+(\d+)\s+energy|gain\s*\[energy:(\d+)\]|获得\s*(\d+)\s*点?\s*能量",
        rules,
        flags=re.IGNORECASE,
    )
    if match:
        return _optional_int(match.group(1)) or _optional_int(match.group(2)) or _optional_int(match.group(3)) or 0

    if card_id == "BLOODLETTING":
        return 3 if card.get("upgraded") else 2
    if card_id == "OFFERING":
        return 2
    if card_id == "ADRENALINE":
        return 2 if card.get("upgraded") else 1
    return 0


def card_rules_text(card: dict[str, Any]) -> str:
    return str(card.get("resolved_rules_text") or card.get("rules_text") or "")


def card_has_ethereal(card: dict[str, Any]) -> bool:
    keywords = card.get("keywords") or []
    if isinstance(keywords, list):
        for keyword in keywords:
            text = str(keyword).strip().lower()
            if text in {"ethereal", "虚无"} or "ethereal" in text:
                return True
    rules = card_rules_text(card).lower()
    return "ethereal" in rules or "虚无" in rules


def is_status_card(card: dict[str, Any]) -> bool:
    card_type = str(card.get("card_type") or "").lower()
    if card_type in {"status", "curse"}:
        return True
    card_id = normalize_card_id(card.get("card_id"))
    if card_id in STATUS_CARD_IDS:
        return True
    rules = card_rules_text(card).lower()
    if any(token in rules for token in ("status", "curse", "状态", "诅咒")):
        return True
    from .card_meta import get_card_record

    record = get_card_record(card_id)
    if record is not None and str(record.rarity or "").lower() in {"status", "curse"}:
        return True
    return False


def is_power_card(card: dict[str, Any]) -> bool:
    card_type = str(card.get("card_type") or "").lower()
    if card_type == "power":
        return True
    card_id = normalize_card_id(card.get("card_id"))
    if not card_id:
        return False
    from .card_meta import get_card_record

    record = get_card_record(card_id)
    return record is not None and str(record.card_type or "").lower() == "power"


def card_exhausts_on_play(card: dict[str, Any]) -> bool:
    card_id = normalize_card_id(card.get("card_id"))
    if card_id in {"TRUE_GRIT", "BURNING_PACT", "OFFERING", "SLIMED"}:
        return True
    rules = card_rules_text(card).lower()
    keywords = card.get("keywords") or []
    if isinstance(keywords, list) and any("exhaust" in str(keyword).lower() for keyword in keywords):
        return True
    return "exhaust" in rules or "消耗" in rules


def should_dump_status_card(card: dict[str, Any]) -> bool:
    """非虚无状态/诅咒牌应尽快消耗或弃置。"""
    if normalize_card_id(card.get("card_id")) == FRANTIC_ESCAPE_CARD_ID:
        return False
    return is_status_card(card) and not card_has_ethereal(card)


def draw_pile_top_card(state: dict[str, Any]) -> dict[str, Any] | None:
    pile = iter_draw_pile_cards(state)
    return pile[0] if pile else None


def build_status_card_planning(state: dict[str, Any]) -> dict[str, Any] | None:
    hand = iter_hand_cards(state)
    to_dump = [
        card for card in hand
        if should_dump_status_card(card)
    ]
    if not to_dump:
        top = draw_pile_top_card(state)
        if top is None or not should_dump_status_card(top):
            return None
    else:
        top = draw_pile_top_card(state)

    entries: list[dict[str, Any]] = []
    for card in to_dump:
        entry: dict[str, Any] = {
            "card_index": card["index"],
            "card_id": card.get("card_id"),
            "name": card.get("name"),
            "playable": card.get("playable"),
            "has_ethereal": card_has_ethereal(card),
            "exhausts_on_play": card_exhausts_on_play(card),
        }
        if card.get("playable") and card_exhausts_on_play(card):
            entry["hint"] = "可打出并消耗，优先清掉"
        elif not card.get("playable"):
            entry["hint"] = "无法打出，优先用破灭/弃牌效果处理"
        else:
            entry["hint"] = "尽快消耗或弃置"
        entries.append(entry)

    result: dict[str, Any] = {
        "rule": "非虚无状态/诅咒牌通常无用或带负面效果，应优先消耗或弃置；虚无牌回合末自动消散，不必专门浪费能量",
        "hand_status_cards": entries,
    }
    if top is not None and should_dump_status_card(top):
        result["draw_pile_top"] = {
            "card_id": top.get("card_id"),
            "name": top.get("name"),
            "hint": "抽牌堆顶为状态牌时，优先用破灭消耗",
        }
    return result


def player_energy(state: dict[str, Any]) -> int | None:
    combat = state.get("combat") or {}
    player = combat.get("player") or {}
    energy = _optional_int(player.get("energy"))
    if energy is not None:
        return energy

    agent_player = ((state.get("agent_view") or {}).get("combat") or {}).get("player") or {}
    return _optional_int(agent_player.get("energy"))


def build_turn_energy_plan(state: dict[str, Any]) -> dict[str, Any]:
    hand = iter_hand_cards(state)
    energy = player_energy(state)
    playable = [card for card in hand if card["playable"]]
    affordable = [card for card in playable if card_is_affordable(card, energy)]

    return {
        "energy": energy,
        "hand_total": len(hand),
        "playable_total": len(playable),
        "affordable_total": len(affordable),
        "rule": "必须用完能量或打出所有当前可出的牌后再 end_turn；hand_total 是完整手牌数，不可遗漏",
        "playable_cards": [
            {
                "card_index": card["index"],
                "card_id": card.get("card_id"),
                "name": card.get("name"),
                "energy_cost": card.get("energy_cost"),
                "costs_x": card.get("costs_x") is True,
                "effective_energy_cost": effective_card_energy_cost(card, energy),
                "requires_target": card["requires_target"],
                "valid_target_indices": card.get("valid_target_indices") or [],
            }
            for card in playable
        ],
        "unplayable_cards": [
            {
                "card_index": card["index"],
                "card_id": card.get("card_id"),
                "name": card.get("name"),
                "line": card.get("line"),
            }
            for card in hand
            if not card["playable"]
        ],
    }


def build_hand_card_summary(state: dict[str, Any]) -> list[dict[str, Any]]:
    """给 AI 的手牌摘要：优先展示 card_id。"""
    summary: list[dict[str, Any]] = []
    for card in iter_hand_cards(state):
        entry: dict[str, Any] = {
            "card_index": card["index"],
            "card_id": card.get("card_id") or None,
            "upgraded": card["upgraded"],
            "playable": card["playable"],
            "requires_target": card["requires_target"],
        }
        if card.get("name"):
            entry["name"] = card["name"]
        if card.get("line"):
            entry["line"] = card["line"]
        if card.get("costs_x") is True:
            entry["costs_x"] = True
            entry["effective_energy_cost"] = effective_card_energy_cost(card, player_energy(state))
        elif card.get("energy_cost") is not None:
            entry["energy_cost"] = card["energy_cost"]
        if card.get("rules_text"):
            entry["rules_text"] = card["rules_text"]
        dynamic_values = _summarize_card_dynamic_values(card.get("dynamic_values"))
        if dynamic_values:
            entry["dynamic_values"] = dynamic_values
        if card.get("card_type"):
            entry["card_type"] = card["card_type"]
        if is_status_card(card):
            entry["is_status_card"] = True
            entry["has_ethereal"] = card_has_ethereal(card)
            if should_dump_status_card(card):
                entry["disposal_priority"] = "high"
        if card["requires_target"]:
            entry["valid_target_indices"] = card["valid_target_indices"]
        summary.append(entry)
    return summary


def build_combat_context_summary(state: dict[str, Any]) -> dict[str, Any]:
    combat = state.get("combat") or {}
    player = combat.get("player") or {}
    enemies: list[dict[str, Any]] = []
    for enemy in combat.get("enemies") or []:
        if not isinstance(enemy, dict):
            continue
        enemies.append({
            "index": enemy.get("index"),
            "name": enemy.get("name"),
            "current_hp": enemy.get("current_hp"),
            "max_hp": enemy.get("max_hp"),
            "hp": f"{enemy.get('current_hp')}/{enemy.get('max_hp')}",
            "block": enemy.get("block"),
            "intent": enemy.get("intent") or enemy.get("move_id"),
            "intents": enemy.get("intents"),
            "has_attack_intent": _enemy_has_attack_intent(enemy),
            "is_hittable": enemy.get("is_hittable", True),
            "vulnerable_stacks": _enemy_vulnerable_stacks(enemy),
            "powers": enemy.get("powers"),
        })
    from .lethal_sim import build_lethal_analysis, estimate_turn_damage_for_context

    lethal_analysis = build_lethal_analysis(state)
    max_kill_damage = _max_damage_from_lethal_analysis(lethal_analysis)
    if max_kill_damage <= 0 and not lethal_analysis.get("search_skipped"):
        max_kill_damage = estimate_turn_damage_for_context(state)

    targeting = _build_multi_enemy_targeting(
        enemies,
        max_kill_damage=max_kill_damage,
        state=None,
    )
    result: dict[str, Any] = {
        "player": {
            "hp": player.get("current_hp", player.get("hp")),
            "max_hp": player.get("max_hp"),
            "block": player.get("block"),
            "energy": player.get("energy"),
            "cards_played_this_turn": player.get("cards_played_this_turn"),
            "attacks_played_this_turn": player.get("attacks_played_this_turn"),
            "skills_played_this_turn": player.get("skills_played_this_turn"),
        },
        "lethal_risks": combat.get("lethal_risks"),
        "end_turn_will_kill_player": combat.get("end_turn_will_kill_player"),
        "enemies": enemies,
        "hand": build_hand_card_summary(state),
        "turn_energy_plan": build_turn_energy_plan(state),
    }
    if targeting is not None:
        result["multi_enemy_targeting"] = targeting

    from .turn_order import build_turn_order_planning

    turn_order = build_turn_order_planning(state)
    if turn_order is not None:
        result["turn_order_planning"] = turn_order

    if lethal_analysis:
        result["lethal_analysis"] = lethal_analysis

    from .combat_policy import build_combat_strategy_summary

    result["combat_strategy"] = build_combat_strategy_summary(state)

    status_planning = build_status_card_planning(state)
    if status_planning is not None:
        result["status_card_planning"] = status_planning

    from .combat_policy import build_insatiable_sandpit_planning

    sandpit_planning = build_insatiable_sandpit_planning(state)
    if sandpit_planning is not None:
        result["insatiable_sandpit_planning"] = sandpit_planning

    return result


def _max_damage_from_lethal_analysis(lethal_analysis: dict[str, Any]) -> int:
    best = 0
    for line in lethal_analysis.get("kill_lines") or []:
        if not isinstance(line, dict):
            continue
        value = (
            _optional_int(line.get("total_damage_dealt"))
            or _optional_int(line.get("estimated_max_damage"))
            or 0
        )
        best = max(best, value)
    recommended = lethal_analysis.get("recommended_kill_line")
    if isinstance(recommended, dict) and recommended.get("can_kill") is True:
        value = (
            _optional_int(recommended.get("total_damage_dealt"))
            or _optional_int(recommended.get("estimated_max_damage"))
            or 0
        )
        best = max(best, value)
    return best


def pick_combat_target_heuristic(state: dict[str, Any]) -> int | None:
    """轻量集火目标：不触发斩杀模拟，避免与伤害估算互相递归。"""
    combat = state.get("combat") or {}
    enemies = [
        enemy for enemy in (combat.get("enemies") or [])
        if isinstance(enemy, dict) and enemy.get("is_hittable", True) is not False
    ]
    if not enemies:
        return None

    attackers = [enemy for enemy in enemies if _enemy_has_attack_intent(enemy)]
    pool = attackers if attackers else enemies
    ordered = _sort_enemies_for_focus(pool)
    index = _optional_int(ordered[0].get("index"))
    return index if index is not None else 0


def pick_combat_target_index(
    state: dict[str, Any],
    *,
    max_kill_damage: int | None = None,
) -> int | None:
    """多敌人集火：优先有攻击意图；无法斩杀时优先低血量。"""
    combat = state.get("combat") or {}
    enemies = [
        enemy for enemy in (combat.get("enemies") or [])
        if isinstance(enemy, dict) and enemy.get("is_hittable", True) is not False
    ]
    if not enemies:
        return None

    if max_kill_damage is None:
        from .lethal_sim import estimate_turn_damage_for_context

        max_kill_damage = estimate_turn_damage_for_context(state)

    summary = _build_multi_enemy_targeting([
        {
            "index": enemy.get("index"),
            "name": enemy.get("name"),
            "current_hp": enemy.get("current_hp"),
            "block": enemy.get("block"),
            "has_attack_intent": _enemy_has_attack_intent(enemy),
        }
        for enemy in enemies
    ], max_kill_damage=max_kill_damage, state=None)
    if summary and summary.get("recommended_target_index") is not None:
        return _optional_int(summary["recommended_target_index"])

    return pick_combat_target_heuristic(state)


def _build_multi_enemy_targeting(
    enemies: list[dict[str, Any]],
    *,
    max_kill_damage: int | None = None,
    state: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    alive = [
        enemy for enemy in enemies
        if _optional_int(enemy.get("current_hp")) is None or _optional_int(enemy.get("current_hp")) > 0
    ]
    if len(alive) <= 1:
        return None

    killable = [
        enemy for enemy in alive
        if _enemy_killable_this_turn(state, enemy, max_kill_damage=max_kill_damage)
    ]

    if _is_kin_squad_enemies(alive):
        mode = "kin_left_to_right"
        ordered_alive = _sort_kin_squad_enemies(alive)
        if killable:
            killable_set = {id(enemy) for enemy in killable}
            pool = [enemy for enemy in ordered_alive if id(enemy) in killable_set]
            ordered = pool + [enemy for enemy in ordered_alive if id(enemy) not in killable_set]
        else:
            ordered = ordered_alive
    elif killable:
        attackers = [enemy for enemy in killable if enemy.get("has_attack_intent") is True]
        pool = attackers if attackers else killable
        mode = "kill_attack_intent" if attackers else "kill_lowest"
        ordered = _sort_enemies_for_focus(pool) + [
            enemy for enemy in _sort_enemies_for_focus(alive) if enemy not in pool
        ]
    else:
        mode = "focus_lowest_hp"
        ordered = _sort_enemies_for_focus(alive)

    if not ordered:
        return None

    top = ordered[0]
    return {
        "rule": (
            "多敌人：同族小队从左到右集火；能斩杀时优先击杀有攻击意图的敌人；"
            "本回合无法击杀任何人时，集中伤害打血量最低的敌人"
        ),
        "mode": mode,
        "estimated_turn_damage": max_kill_damage,
        "recommended_target_index": top.get("index"),
        "recommended_target_name": top.get("name"),
        "priority": [
            {
                "target_index": enemy.get("index"),
                "name": enemy.get("name"),
                "current_hp": enemy.get("current_hp"),
                "block": enemy.get("block"),
                "effective_hp": _effective_hp(enemy),
                "has_attack_intent": enemy.get("has_attack_intent"),
                "killable_this_turn": enemy in killable,
                "reason": _target_reason(enemy, mode=mode, killable=killable),
            }
            for enemy in ordered
        ],
    }


def _target_reason(
    enemy: dict[str, Any],
    *,
    mode: str,
    killable: list[dict[str, Any]],
) -> str:
    if mode == "kin_left_to_right":
        return "同族小队：从左到右依次集火，不优先大体型"
    if mode == "kill_attack_intent":
        return "本回合可斩杀且有攻击意图，优先减员"
    if mode == "kill_lowest":
        return "本回合可斩杀（无攻击意图敌人可杀时集火最低血量）"
    if enemy in killable:
        return "本回合可斩杀"
    return "本回合无法斩杀，集火最低血量"


def _is_kin_squad_enemies(enemies: list[dict[str, Any]]) -> bool:
    if len(enemies) < 2:
        return False
    kin_count = 0
    for enemy in enemies:
        name = str(enemy.get("name") or "").lower()
        enemy_id = str(enemy.get("enemy_id") or enemy.get("id") or "").lower()
        if any(token in name for token in ("kin follower", "kin priest", "同族")):
            kin_count += 1
        elif "kin" in enemy_id:
            kin_count += 1
    return kin_count >= 2


def _sort_kin_squad_enemies(enemies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        enemies,
        key=lambda enemy: _optional_int(enemy.get("index")) or 0,
    )


def _sort_enemies_for_focus(enemies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if _is_kin_squad_enemies(enemies):
        return _sort_kin_squad_enemies(enemies)
    return sorted(
        enemies,
        key=lambda enemy: (
            _effective_hp(enemy),
            _optional_int(enemy.get("index")) or 0,
        ),
    )


def iter_draw_pile_cards(state: dict[str, Any]) -> list[dict[str, Any]]:
    """读取抽牌堆卡牌（优先 agent_view.combat.draw_cards）。"""
    for source in _combat_pile_sources(state, "draw"):
        if source:
            return source
    return []


def iter_discard_pile_cards(state: dict[str, Any]) -> list[dict[str, Any]]:
    """读取弃牌堆卡牌。"""
    for source in _combat_pile_sources(state, "discard"):
        if source:
            return source
    return []


def _combat_pile_sources(state: dict[str, Any], pile: str) -> list[list[dict[str, Any]]]:
    key = f"{pile}_cards"
    agent_view = state.get("agent_view") or {}
    agent_combat = agent_view.get("combat") or {}
    agent_run = agent_view.get("run") or {}
    piles = agent_run.get("piles") or {}
    combat = state.get("combat") or {}

    candidates: list[Any] = [
        agent_combat.get(key),
        piles.get(key),
        combat.get(key),
    ]
    results: list[list[dict[str, Any]]] = []
    for raw in candidates:
        if not isinstance(raw, list) or not raw:
            continue
        normalized = [_normalize_pile_card(item) for item in raw if isinstance(item, dict)]
        normalized = [card for card in normalized if card.get("card_id") or card.get("name")]
        if normalized:
            results.append(normalized)
    return results


def _normalize_pile_card(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "card_id": _optional_str(raw.get("card_id")),
        "name": _optional_str(raw.get("name")),
        "card_type": _optional_str(raw.get("card_type")),
        "upgraded": raw.get("upgraded") is True,
        "energy_cost": _optional_int(raw.get("energy_cost")),
        "rules_text": _optional_str(raw.get("resolved_rules_text") or raw.get("rules_text")),
        "dynamic_values": raw.get("dynamic_values"),
    }


def estimate_pile_card_damage(
    card: dict[str, Any],
    *,
    strength: int = 0,
    vulnerable_stacks: int = 0,
) -> int:
    damage = _card_damage_value(card)
    if damage is None or damage <= 0:
        from .card_meta import get_card_record

        record = get_card_record(normalize_card_id(card.get("card_id")))
        if record is None or not record.damage:
            return 0
        damage = record.damage
        if card.get("upgraded"):
            damage += max(2, damage // 3)

    raw = max(0, damage + strength)
    if vulnerable_stacks > 0:
        return max(0, int(raw * 1.5))
    return raw


def effective_enemy_hp(enemy: dict[str, Any]) -> int:
    return _effective_hp(enemy)


def enemy_by_index(state: dict[str, Any], target_index: int) -> dict[str, Any] | None:
    return _enemy_by_index(state, target_index)


def _effective_hp(enemy: dict[str, Any]) -> int:
    hp = _optional_int(enemy.get("current_hp")) or 0
    block = _optional_int(enemy.get("block")) or 0
    return hp + block


def _estimate_max_turn_damage(state: dict[str, Any]) -> int:
    """估算本回合对推荐目标可打出的总伤害（含易伤/combo 模拟）。"""
    from .lethal_sim import estimate_turn_damage_for_context

    return estimate_turn_damage_for_context(state)


def _enemy_vulnerable_stacks(enemy: dict[str, Any]) -> int:
    for power in enemy.get("powers") or []:
        if not isinstance(power, dict):
            continue
        power_id = str(power.get("power_id") or "").upper()
        name = str(power.get("name") or "").lower()
        if "VULNERABLE" in power_id or "易伤" in name or "vulnerable" in name:
            return _optional_int(power.get("amount")) or 1
    return 0


def _enemy_by_index(state: dict[str, Any], target_index: int) -> dict[str, Any] | None:
    for enemy in (state.get("combat") or {}).get("enemies") or []:
        if isinstance(enemy, dict) and enemy.get("index") == target_index:
            return enemy
    return None


def card_applies_vulnerable_stacks(card: dict[str, Any]) -> int:
    for dynamic_value in card.get("dynamic_values") or []:
        if not isinstance(dynamic_value, dict):
            continue
        name = str(dynamic_value.get("name") or "").strip().lower()
        if name in {"vulnerablepower", "vulnerable"}:
            value = _optional_int(dynamic_value.get("current_value")) or _optional_int(dynamic_value.get("base_value"))
            if value is not None and value > 0:
                return value
    rules = str(card.get("resolved_rules_text") or card.get("rules_text") or "")
    for pattern in (
        r"apply\s+(\d+)\s+vulnerable",
        r"(\d+)\s*层?\s*易伤",
        r"易伤.*?(\d+)",
    ):
        match = re.search(pattern, rules, flags=re.IGNORECASE)
        if match:
            value = _optional_int(match.group(1))
            if value is not None:
                return value
    if normalize_card_id(card.get("card_id")) == "BASH":
        return 2
    return 0


def marginal_vulnerable_setup_value(card: dict[str, Any], existing_vuln: int) -> int:
    """挂易伤的 setup 价值；目标已有易伤时边际收益显著下降。"""
    stacks = card_applies_vulnerable_stacks(card)
    if stacks <= 0:
        return 0
    if existing_vuln <= 0:
        return stacks * 10
    return max(1, stacks * 2)


def _enemy_killable_this_turn(
    state: dict[str, Any] | None,
    enemy: dict[str, Any],
    *,
    max_kill_damage: int | None = None,
    allow_lethal_lookup: bool = False,
) -> bool:
    if max_kill_damage is not None and max_kill_damage > 0:
        return _effective_hp(enemy) <= max_kill_damage
    if allow_lethal_lookup and state is not None:
        target_index = _optional_int(enemy.get("index"))
        if target_index is not None:
            from .lethal_sim import find_kill_line

            line = find_kill_line(state, target_index)
            if line and line.get("can_kill"):
                return True
    return False


def _card_damage_value(card: dict[str, Any]) -> int | None:
    for dynamic_value in card.get("dynamic_values") or []:
        if not isinstance(dynamic_value, dict):
            continue
        name = str(dynamic_value.get("name") or "").strip().lower()
        if name not in ("damage", "dmg", "calculateddamage"):
            continue
        value = (
            _optional_int(dynamic_value.get("current_value"))
            or _optional_int(dynamic_value.get("enchanted_value"))
            or _optional_int(dynamic_value.get("base_value"))
        )
        if value is not None and value > 0:
            return value

    rules = str(card.get("resolved_rules_text") or card.get("rules_text") or "")
    parsed = _parse_damage_from_rules(rules)
    if parsed is not None:
        return parsed

    card_id = normalize_card_id(card.get("card_id"))
    if card_id == "STRIKE":
        return 6
    if card_id == "STRIKE_P":
        return 9
    return None


def _parse_damage_from_rules(rules: str) -> int | None:
    if not rules.strip():
        return None

    patterns = (
        r"(?:deal|deals|造成)\s*(\d+)\s*(?:damage|点伤害|伤害)",
        r"(\d+)\s*(?:damage|点伤害|伤害)",
        r"伤害\s*(\d+)",
    )
    best: int | None = None
    for pattern in patterns:
        for match in re.finditer(pattern, rules, flags=re.IGNORECASE):
            value = _optional_int(match.group(1))
            if value is not None and (best is None or value > best):
                best = value
    return best


def _summarize_card_dynamic_values(values: Any) -> list[dict[str, Any]] | None:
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


def combat_needs_defense(state: dict[str, Any]) -> bool:
    """当前战斗是否应优先拿防/格挡（有攻击意图或存在致死风险）。"""
    combat = state.get("combat") or {}
    if combat.get("end_turn_will_kill_player") is True:
        return True
    lethal_risks = combat.get("lethal_risks")
    if isinstance(lethal_risks, list) and lethal_risks:
        return True
    for enemy in combat.get("enemies") or []:
        if isinstance(enemy, dict) and (
            enemy.get("has_attack_intent") is True or _enemy_has_attack_intent(enemy)
        ):
            return True
    return False


def _enemy_has_attack_intent(enemy: dict[str, Any]) -> bool:
    for intent in enemy.get("intents") or []:
        if not isinstance(intent, dict):
            continue
        intent_type = str(intent.get("intent_type") or "").strip().lower()
        if intent_type == "attack":
            return True
        label = " ".join(
            str(intent.get(key) or "")
            for key in ("title", "description", "label", "text")
        ).lower()
        if any(token in label for token in ("攻击", "伤害", "attack", "damage", "strike")):
            return True

    move_id = str(enemy.get("move_id") or enemy.get("intent") or "").upper()
    if any(token in move_id for token in ("ATTACK", "STAB", "BITE", "PECK", "SLASH", "HIT")):
        return True
    return False


def expand_available_actions(
    state: dict[str, Any],
    available_actions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """把通用 play_card 展开为带 card_index/card_id 的可出牌项。"""
    expanded: list[dict[str, Any]] = []
    has_play_card = False

    for item in available_actions:
        action_name = extract_action_name(item)
        if action_name != "play_card":
            normalized = normalize_action_item(item)
            if normalized:
                expanded.append(normalized)
            continue

        has_play_card = True
        if isinstance(item, dict) and item.get("card_index") is not None:
            expanded.append(dict(item))
            continue

    if not has_play_card:
        return [
            item
            for raw in available_actions
            if (item := normalize_action_item(raw)) is not None
        ]

    playable = [card for card in iter_hand_cards(state) if card["playable"]]
    if playable:
        for card in playable:
            expanded.append({
                "action": "play_card",
                "card_index": card["index"],
                "card_id": card.get("card_id"),
                "requires_target": card["requires_target"],
                "valid_target_indices": card["valid_target_indices"],
            })
    else:
        expanded.append({"action": "play_card", "requires_index": True})

    return expanded


def resolve_card_index(
    *,
    card_id: str | None,
    card_name: str | None,
    card_index: int | None,
    state: dict[str, Any],
    exclude_indices: set[int] | None = None,
) -> int | None:
    exclude = exclude_indices or set()
    hand = [
        card for card in iter_hand_cards(state)
        if card["index"] not in exclude
    ]
    if not hand:
        return None

    by_index = {card["index"]: card for card in hand}
    normalized_id = normalize_card_id(card_id)

    if normalized_id:
        id_matches = [
            card for card in hand
            if card["playable"] and normalize_card_id(card.get("card_id")) == normalized_id
        ]
        if id_matches:
            return sorted(
                id_matches,
                key=lambda item: card_play_sort_key(item, state),
            )[0]["index"]

    if card_index is not None and card_index not in exclude and card_index in by_index:
        card = by_index[card_index]
        if card["playable"] and _card_matches_ref(card, normalized_id=normalized_id, name_ref=card_name, card_id=card_id):
            return card_index

    name_ref = card_name or (card_id if card_id and not normalized_id else None)
    if name_ref:
        matched = _match_card_index_by_name(name_ref, hand)
        if matched is not None:
            return matched

    return None


def exhausted_card_this_turn(state: dict[str, Any]) -> bool:
    """本回合是否已消耗过牌（用于邪眼等联动估值）。"""
    combat = state.get("combat") or {}
    for key in ("exhaust_cards",):
        pile = combat.get(key)
        if isinstance(pile, list) and pile:
            return True

    agent_combat = (state.get("agent_view") or {}).get("combat") or {}
    for key in ("exhaust_cards", "exhaust"):
        pile = agent_combat.get(key)
        if isinstance(pile, list) and pile:
            return True
    return False


def estimate_card_play_value(card: dict[str, Any], state: dict[str, Any] | None = None) -> int:
    """估算单张牌即时价值（格挡+伤害+易伤 setup），同费排序时优先打出更高者。"""
    card_id = normalize_card_id(card.get("card_id"))
    if card_id == FRANTIC_ESCAPE_CARD_ID and state is not None:
        from .combat_policy import can_kill_any_enemy_this_turn, frantic_escape_play_urgency

        if can_kill_any_enemy_this_turn(state):
            return 15
        urgency = frantic_escape_play_urgency(state)
        if urgency == "critical":
            return 200
        if urgency == "high":
            return 120
        if urgency == "moderate":
            return 60
        if urgency == "low":
            return 25

    if should_dump_status_card(card):
        card_id = normalize_card_id(card.get("card_id"))
        if card_id == "SLIMED":
            if card.get("playable") and card_exhausts_on_play(card):
                return 0
            if card.get("playable"):
                return 6
            return -20
        if card.get("playable") and card_exhausts_on_play(card):
            return 2
        return -30
    if is_status_card(card) and card_has_ethereal(card):
        return -5

    block = _card_block_value(card, state)
    energy = player_energy(state) if state is not None else None
    damage = _card_damage_value(card) or 0
    if card_costs_x(card) and energy is not None and damage > 0:
        damage *= max(0, energy)
    debuff = 0
    if state is not None:
        target_index = pick_combat_target_heuristic(state)
        enemy = _enemy_by_index(state, target_index)
        existing_vuln = _enemy_vulnerable_stacks(enemy) if enemy else 0
        debuff = marginal_vulnerable_setup_value(card, existing_vuln)
    value = block + damage + debuff
    if is_power_card(card):
        value += POWER_CARD_PLAY_VALUE_BONUS
    return value


def hand_has_exhaust_payoff_without_setup(state: dict[str, Any]) -> bool:
    """手牌有邪眼且仍有破灭类消耗牌可打、本回合尚未消耗。"""
    if exhausted_card_this_turn(state):
        return False
    has_evil_eye = False
    has_exhaust_setup = False
    for card in iter_hand_cards(state):
        card_id = normalize_card_id(card.get("card_id"))
        if card_id == "EVIL_EYE":
            has_evil_eye = True
        if card_id in EXHAUST_SETUP_CARD_IDS:
            has_exhaust_setup = True
    return has_evil_eye and has_exhaust_setup


def card_play_sort_key(card: dict[str, Any], state: dict[str, Any] | None = None) -> tuple[int, int, int, int]:
    """排序键越小越优先出牌。同费用优先数值更高的一张。"""
    from .combat_policy import defense_priority_level, should_avoid_self_damage_card
    from .turn_order import classify_order_dependency, is_attack_card, is_block_card, is_skill_card

    if state is not None and should_avoid_self_damage_card(state, card):
        return (99, 99, 0, card["index"])

    cost = effective_card_energy_cost(card, player_energy(state))
    value = estimate_card_play_value(card, state)
    card_id = normalize_card_id(card.get("card_id"))

    if card_id == FRANTIC_ESCAPE_CARD_ID and state is not None:
        from .combat_policy import can_kill_any_enemy_this_turn, frantic_escape_play_urgency

        if can_kill_any_enemy_this_turn(state):
            return (1, cost, -value, card["index"])
        urgency = frantic_escape_play_urgency(state)
        if urgency == "critical":
            return (-6, cost, -value, card["index"])
        if urgency == "high":
            return (-5, cost, -value, card["index"])
        if urgency == "moderate":
            return (-4, cost, -value, card["index"])
        if urgency == "low":
            return (-3, cost, -value, card["index"])

    if should_dump_status_card(card):
        card_id = normalize_card_id(card.get("card_id"))
        if card_id == "SLIMED":
            if card.get("playable") and card_exhausts_on_play(card):
                return (8, cost, -value, card["index"])
            if card.get("playable"):
                return (9, cost, -value, card["index"])
            return (98, cost, 0, card["index"])
        if card.get("playable") and card_exhausts_on_play(card):
            return (-2, cost, -value, card["index"])
        if card.get("playable"):
            return (-1, cost, -value, card["index"])
        return (98, cost, 0, card["index"])

    if is_status_card(card) and card_has_ethereal(card):
        return (90, cost, -value, card["index"])

    if state is not None and hand_has_exhaust_payoff_without_setup(state):
        if card_id in EXHAUST_SETUP_CARD_IDS:
            return (0, cost, -value, card["index"])
        if card_id == "EVIL_EYE":
            return (2, cost, -value, card["index"])
        if is_block_card(card):
            return (3, cost, -value, card["index"])

    dependency = classify_order_dependency(card)
    if dependency is not None:
        play_after = dependency.get("play_after")
        if play_after == "exhaust":
            if state is not None and exhausted_card_this_turn(state):
                order_rank = 1
            else:
                order_rank = 2
        elif play_after in {"block", "attack", "skill", "draw", "discard"}:
            order_rank = 1
        else:
            order_rank = 1
    elif state is not None and defense_priority_level(state) == "high":
        block = _card_block_value(card, state)
        if is_block_card(card) and block > 0:
            order_rank = 0
        elif is_skill_card(card):
            order_rank = 1
        elif is_attack_card(card):
            order_rank = 3
        else:
            order_rank = 2
    elif state is not None and defense_priority_level(state) == "moderate":
        if is_attack_card(card):
            order_rank = 0
        elif is_skill_card(card):
            order_rank = 1
        elif is_block_card(card):
            order_rank = 2
        else:
            order_rank = 2
    else:
        if card_id in EXHAUST_SETUP_CARD_IDS:
            order_rank = 0
        else:
            order_rank = 1

    if is_power_card(card):
        order_rank = max(0, order_rank - 1)

    return (order_rank, cost, -value, card["index"])


EXHAUST_SETUP_CARD_IDS: frozenset[str] = frozenset({
    "HAVOC",
    "BURNING_PACT",
    "TRUE_GRIT",
    "OFFERING",
})


def _card_block_value(card: dict[str, Any], state: dict[str, Any] | None = None) -> int:
    for dynamic_value in card.get("dynamic_values") or []:
        if not isinstance(dynamic_value, dict):
            continue
        name = str(dynamic_value.get("name") or "").strip().lower()
        if name != "block":
            continue
        value = (
            _optional_int(dynamic_value.get("current_value"))
            or _optional_int(dynamic_value.get("enchanted_value"))
            or _optional_int(dynamic_value.get("base_value"))
        )
        if value is not None and value > 0:
            block = value
            break
    else:
        block = _parse_block_from_rules(
            str(card.get("resolved_rules_text") or card.get("rules_text") or "")
        ) or 0

    card_id = normalize_card_id(card.get("card_id"))
    if card_id == "EVIL_EYE":
        base = block or 8
        if state is not None and exhausted_card_this_turn(state):
            return base * 2
        return base

    return block


def _parse_block_from_rules(rules: str) -> int | None:
    if not rules.strip():
        return None

    patterns = (
        r"gain\s+(\d+)\s*block",
        r"获得\s*(\d+)\s*点?格挡",
        r"获得\s*(\d+)\s*格挡",
        r"(\d+)\s*点?格挡",
    )
    values: list[int] = []
    for pattern in patterns:
        for match in re.finditer(pattern, rules, flags=re.IGNORECASE):
            value = _optional_int(match.group(1))
            if value is not None:
                values.append(value)
    if not values:
        return None
    return sum(values)


def _card_matches_ref(
    card: dict[str, Any],
    *,
    normalized_id: str,
    name_ref: str | None,
    card_id: str | None,
) -> bool:
    if normalized_id:
        return normalize_card_id(card.get("card_id")) == normalized_id
    if name_ref:
        return _match_card_index_by_name(name_ref, [card]) == card["index"]
    if card_id:
        return str(card.get("name") or "").strip().lower() == str(card_id).strip().lower()
    return True


def validate_play_card(
    state: dict[str, Any],
    card_index: int,
    target_index: int | None,
) -> bool:
    by_index = {card["index"]: card for card in iter_hand_cards(state)}
    card = by_index.get(card_index)
    if card is None or not card["playable"]:
        return False
    if card["requires_target"] and target_index is None:
        return False
    valid_targets = card["valid_target_indices"]
    if valid_targets and target_index is not None and target_index not in valid_targets:
        return False
    return True


def is_high_variance_card(
    *,
    card_id: str | None = None,
    card_name: str | None = None,
    card_ref: str | None = None,
) -> bool:
    """判断是否高方差牌：先看 card_id，再用显示名兜底。"""
    normalized_id = normalize_card_id(card_id or "")
    if normalized_id:
        if normalized_id in HIGH_VARIANCE_CARD_IDS:
            return True
        lowered_id = normalized_id.lower()
        if any(keyword.replace(" ", "_") in lowered_id for keyword in HIGH_VARIANCE_NAME_KEYWORDS):
            return True

    for ref in (card_name, card_ref, card_id if not normalized_id else None):
        if not ref or not str(ref).strip():
            continue
        normalized = str(ref).strip().lower()
        if any(keyword in normalized for keyword in HIGH_VARIANCE_NAME_KEYWORDS):
            return True
    return False


def _match_card_index_by_name(
    card_ref: str,
    hand: list[dict[str, Any]],
) -> int | None:
    base_name, upgraded_hint = _split_upgraded_display_name(card_ref)
    if not base_name:
        return None

    matched: list[dict[str, Any]] = []
    for card in hand:
        names = _display_name_variants(card.get("name"))
        if base_name not in names:
            continue
        if upgraded_hint is None or card["upgraded"] == upgraded_hint:
            matched.append(card)

    if len(matched) == 1:
        return matched[0]["index"]
    return None


def _split_upgraded_display_name(card_ref: str) -> tuple[str, bool | None]:
    text = str(card_ref).strip()
    upgraded: bool | None = None

    if text.endswith("+") or text.endswith("＋"):
        upgraded = True
        text = text[:-1].strip()
    elif text.lower().endswith(" upgraded"):
        upgraded = True
        text = text[:-9].strip()
    elif text.endswith("（升级）") or text.endswith("(升级)"):
        upgraded = True
        text = re.sub(r"[（(]升级[）)]$", "", text).strip()

    return text.lower(), upgraded


def _display_name_variants(name: str | None) -> set[str]:
    if not name or not str(name).strip():
        return set()
    base = str(name).strip().lower()
    return {base, f"{base}+", f"{base}＋"}


def _normalize_target_indices(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    indices: list[int] = []
    for item in value:
        parsed = _optional_int(item)
        if parsed is not None:
            indices.append(parsed)
    return indices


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
