from __future__ import annotations

import re
from typing import Any

from .map_flow import normalize_node_type

INSATIABLE_ENEMY_IDS: frozenset[str] = frozenset({
    "THE_INSATIABLE",
})
SANDPIT_POWER_IDS: frozenset[str] = frozenset({
    "SANDPIT",
    "SANDPIT_POWER",
})
FRANTIC_ESCAPE_CARD_ID = "FRANTIC_ESCAPE"
SANDPIT_LETHAL_AT_OR_BELOW = 1


def run_floor(state: dict[str, Any]) -> int | None:
    run = state.get("run") or {}
    floor = _optional_int(run.get("floor"))
    if floor is not None:
        return floor
    return _optional_int(state.get("floor"))


def current_map_node(state: dict[str, Any]) -> dict[str, Any] | None:
    map_data = state.get("map") or {}
    current = map_data.get("current_node")
    if isinstance(current, dict):
        return current

    for node in map_data.get("nodes") or []:
        if isinstance(node, dict) and node.get("is_current") is True:
            return node
    return None


def is_boss_combat(state: dict[str, Any]) -> bool:
    map_data = state.get("map") or {}
    current = current_map_node(state)
    if isinstance(current, dict):
        boss = map_data.get("boss_node")
        second_boss = map_data.get("second_boss_node")
        if isinstance(boss, dict) and current.get("row") == boss.get("row") and current.get("col") == boss.get("col"):
            return True
        if (
            isinstance(second_boss, dict)
            and current.get("row") == second_boss.get("row")
            and current.get("col") == second_boss.get("col")
        ):
            return True
        if current.get("is_boss") is True or current.get("is_second_boss") is True:
            return True
        if normalize_node_type(str(current.get("node_type") or "")) == "boss":
            return True

    for node in map_data.get("nodes") or []:
        if not isinstance(node, dict) or node.get("is_current") is not True:
            continue
        if node.get("is_boss") is True or node.get("is_second_boss") is True:
            return True
        if normalize_node_type(str(node.get("node_type") or "")) == "boss":
            return True

    return False


def is_elite_combat(state: dict[str, Any]) -> bool:
    if is_boss_combat(state):
        return False
    node = current_map_node(state)
    if node is None:
        return False
    if node.get("is_elite") is True:
        return True
    return normalize_node_type(str(node.get("node_type") or "")) == "elite"


def is_regular_monster_combat(state: dict[str, Any]) -> bool:
    if is_boss_combat(state) or is_elite_combat(state):
        return False
    node = current_map_node(state)
    if node is None:
        return False
    return normalize_node_type(str(node.get("node_type") or "")) == "monster"


def can_kill_any_enemy_this_turn(state: dict[str, Any]) -> bool:
    from .lethal_sim import build_lethal_analysis

    lethal_analysis = build_lethal_analysis(state)
    recommended = lethal_analysis.get("recommended_kill_line")
    if isinstance(recommended, dict) and recommended.get("can_kill") is True:
        return True
    for line in lethal_analysis.get("kill_lines") or []:
        if isinstance(line, dict) and line.get("can_kill") is True:
            return True
    return False


EARLY_FLOOR_DEFENSE_INCOMING_THRESHOLD = 5
GENERAL_DEFENSE_INCOMING_THRESHOLD = 3
ELITE_DEFENSE_INCOMING_THRESHOLD = 8
ELITE_LOW_HP_RATIO = 0.45
NEXT_TURN_DRAW_PROXY = 5


def combat_has_attack_intent(state: dict[str, Any]) -> bool:
    from .card_ref import _enemy_has_attack_intent

    for enemy in (state.get("combat") or {}).get("enemies") or []:
        if not isinstance(enemy, dict):
            continue
        if enemy.get("is_alive") is False:
            continue
        if (_optional_int(enemy.get("current_hp")) or 0) <= 0:
            continue
        if enemy.get("has_attack_intent") is True or _enemy_has_attack_intent(enemy):
            return True
    return False


def expected_incoming_damage_after_block(state: dict[str, Any]) -> int:
    combat = state.get("combat") or {}
    player = combat.get("player") or {}
    player_block = _optional_int(player.get("block")) or 0
    max_damage = 0

    for risk in combat.get("lethal_risks") or []:
        if not isinstance(risk, dict):
            continue
        after_block = _optional_int(risk.get("damage_after_block"))
        if after_block is not None:
            max_damage = max(max_damage, after_block)
            continue
        incoming = _optional_int(risk.get("incoming_damage"))
        if incoming is not None:
            max_damage = max(max_damage, max(0, incoming - player_block))

    intent_total = 0
    for enemy in combat.get("enemies") or []:
        if not isinstance(enemy, dict):
            continue
        if enemy.get("is_alive") is False:
            continue
        if (_optional_int(enemy.get("current_hp")) or 0) <= 0:
            continue
        for intent in enemy.get("intents") or []:
            if not isinstance(intent, dict):
                continue
            intent_type = str(intent.get("intent_type") or "").lower()
            if intent_type and intent_type not in {"attack", "unknown"}:
                label = " ".join(
                    str(intent.get(key) or "")
                    for key in ("title", "description", "label", "text")
                ).lower()
                if not any(token in label for token in ("攻击", "伤害", "attack", "damage", "strike")):
                    continue
            damage = _optional_int(intent.get("total_damage"))
            if damage is not None and damage > 0:
                intent_total += damage

    if intent_total > 0:
        max_damage = max(max_damage, max(0, intent_total - player_block))

    return max_damage


def defense_priority_level(state: dict[str, Any]) -> str | None:
    """防御权重：小怪 high，精英/Boss moderate（仍需输出，不能只防）。"""
    if can_kill_any_enemy_this_turn(state):
        return None
    if would_die_from_incoming_damage(state):
        if is_elite_combat(state) or is_boss_combat(state):
            return "moderate"
        return "high"

    if elite_setup_defend_for_next_turn_kill(state):
        return "moderate"

    if early_floor_prioritize_defense(state):
        return "high"

    if not combat_has_attack_intent(state):
        return None

    incoming = expected_incoming_damage_after_block(state)
    if is_elite_combat(state) or is_boss_combat(state):
        if incoming >= ELITE_DEFENSE_INCOMING_THRESHOLD:
            return "moderate"
        return None

    if incoming >= GENERAL_DEFENSE_INCOMING_THRESHOLD:
        return "high"
    return None


def prioritize_defense_over_attack(state: dict[str, Any]) -> bool:
    """是否进入防御加权出牌（精英为适度防御，小怪为优先防御）。"""
    return defense_priority_level(state) is not None


def would_die_from_incoming_damage(state: dict[str, Any]) -> bool:
    combat = state.get("combat") or {}
    if combat.get("end_turn_will_kill_player") is True:
        return True

    player = combat.get("player") or {}
    hp = _optional_int(player.get("current_hp"))
    if hp is None:
        return False
    incoming = expected_incoming_damage_after_block(state)
    return incoming >= hp


def elite_setup_defend_for_next_turn_kill(state: dict[str, Any]) -> bool:
    """精英残血 setup：本回合杀不掉，但下回合抽牌堆伤害够斩杀时当轮适当防御。"""
    projection = estimate_next_turn_kill_projection(state)
    return projection is not None and projection.get("should_defend_this_turn") is True


def estimate_next_turn_kill_projection(state: dict[str, Any]) -> dict[str, Any] | None:
    from .card_ref import (
        effective_enemy_hp,
        enemy_by_index,
        pick_combat_target_heuristic,
    )
    from .lethal_sim import estimate_lethal_turn_damage

    if not is_elite_combat(state) and not is_boss_combat(state):
        return None

    target_index = pick_combat_target_heuristic(state)
    if target_index is None:
        return None

    enemy = enemy_by_index(state, target_index)
    if enemy is None:
        return None

    effective_hp = effective_enemy_hp(enemy)
    max_hp = _optional_int(enemy.get("max_hp")) or effective_hp
    low_hp_cap = max(15, int(max_hp * ELITE_LOW_HP_RATIO))
    if effective_hp > low_hp_cap:
        return None

    this_turn_damage = estimate_lethal_turn_damage(state, target_index=target_index)
    if this_turn_damage >= effective_hp:
        return None

    next_turn_damage = estimate_draw_pile_turn_damage(state, target_index=target_index)
    if next_turn_damage < effective_hp:
        return None

    incoming = expected_incoming_damage_after_block(state)
    player = (state.get("combat") or {}).get("player") or {}
    player_hp = _optional_int(player.get("current_hp"))
    survivable = player_hp is None or player_hp > incoming

    return {
        "target_index": target_index,
        "target_name": enemy.get("name"),
        "effective_hp": effective_hp,
        "max_hp": max_hp,
        "this_turn_max_damage": this_turn_damage,
        "next_turn_estimated_damage": next_turn_damage,
        "expected_incoming_damage_after_block": incoming,
        "draw_pile_size": len(_likely_next_turn_cards(state)),
        "can_kill_next_turn": True,
        "should_defend_this_turn": survivable,
        "rule": (
            f"精英残血({effective_hp}/{max_hp})：本回合最高伤害 {this_turn_damage} 不足斩杀，"
            f"下回合抽牌堆估算伤害 {next_turn_damage} 可击杀；当轮适当防御活到下回合斩杀。"
        ),
    }


def estimate_draw_pile_turn_damage(
    state: dict[str, Any],
    *,
    target_index: int | None = None,
) -> int:
    from .card_ref import (
        _enemy_vulnerable_stacks,
        enemy_by_index,
        estimate_pile_card_damage,
        normalize_card_id,
        pick_combat_target_heuristic,
    )
    from .turn_order import is_attack_card

    if target_index is None:
        target_index = pick_combat_target_heuristic(state)

    enemy = enemy_by_index(state, target_index) if target_index is not None else None
    vuln = _enemy_vulnerable_stacks(enemy) if enemy else 0
    strength = _player_strength(state)

    proxy_hand = _likely_next_turn_cards(state)
    if not proxy_hand:
        return 0

    energy = _player_turn_energy(state)
    attacks: list[tuple[int, int, str]] = []
    for card in proxy_hand:
        card_type = str(card.get("card_type") or "").lower()
        if card_type and card_type != "attack" and not is_attack_card(card):
            continue
        per_hit = estimate_pile_card_damage(card, strength=strength, vulnerable_stacks=vuln)
        if per_hit <= 0:
            continue
        cost = _pile_card_energy_cost(card, energy)
        attacks.append((cost, -per_hit, normalize_card_id(card.get("card_id")) or ""))

    if not attacks:
        return 0

    attacks.sort()
    remaining = energy
    used_ids: set[str] = set()
    total = 0
    for cost, neg_damage, card_id in attacks:
        if cost > remaining:
            continue
        if card_id and card_id in used_ids:
            continue
        remaining -= cost
        total += -neg_damage
        if card_id:
            used_ids.add(card_id)

    conservative = 0
    for _cost, neg_damage, _card_id in attacks[:3]:
        conservative += -neg_damage
    return max(total, min(conservative, total + 6))


def _likely_next_turn_cards(state: dict[str, Any]) -> list[dict[str, Any]]:
    from .card_ref import iter_discard_pile_cards, iter_draw_pile_cards

    draw = iter_draw_pile_cards(state)
    if draw:
        return draw[:NEXT_TURN_DRAW_PROXY]

    discard = iter_discard_pile_cards(state)
    if discard:
        return discard[:NEXT_TURN_DRAW_PROXY]
    return []


def _player_strength(state: dict[str, Any]) -> int:
    player = (state.get("combat") or {}).get("player") or {}
    total = 0
    for power in player.get("powers") or []:
        if not isinstance(power, dict):
            continue
        power_id = str(power.get("power_id") or "").upper()
        name = str(power.get("name") or "")
        if "STRENGTH" in power_id or "力量" in name:
            total += _optional_int(power.get("amount")) or 0
    return total


def _player_turn_energy(state: dict[str, Any]) -> int:
    combat = state.get("combat") or {}
    player = combat.get("player") or {}
    energy = _optional_int(player.get("energy"))
    if energy is not None and energy > 0:
        return energy
    run = state.get("run") or {}
    return _optional_int(run.get("max_energy")) or 3


def _pile_card_energy_cost(card: dict[str, Any], current_energy: int) -> int:
    from .card_ref import effective_card_energy_cost

    return effective_card_energy_cost(card, current_energy)


def card_self_damage_amount(card: dict[str, Any]) -> int:
    from .card_meta import get_card_record
    from .card_ref import normalize_card_id

    card_id = normalize_card_id(card.get("card_id"))
    record = get_card_record(card_id) if card_id else None
    if record is not None and record.hp_loss:
        return record.hp_loss

    rules = " ".join(
        str(card.get(key) or "")
        for key in ("rules", "description", "text")
    ).lower()
    match = re.search(r"lose\s+(\d+)\s+hp|失去\s*(\d+)\s*点?\s*生命", rules)
    if match:
        return int(match.group(1) or match.group(2))
    return 0


def should_avoid_self_damage_card(state: dict[str, Any], card: dict[str, Any]) -> bool:
    self_damage = card_self_damage_amount(card)
    if self_damage <= 0:
        return False

    combat = state.get("combat") or {}
    player = combat.get("player") or {}
    hp = _optional_int(player.get("current_hp"))
    max_hp = _optional_int(player.get("max_hp"))
    if hp is None:
        return False

    if hp - self_damage <= 0:
        return True
    if combat.get("end_turn_will_kill_player") is True:
        return True
    if hp <= self_damage + 3:
        return True

    incoming = expected_incoming_damage_after_block(state)
    if incoming > 0:
        hp_floor = max(5, int((max_hp or 70) * 0.25))
        if hp - self_damage - incoming < hp_floor:
            return True
    return False


def early_floor_prioritize_defense(state: dict[str, Any]) -> bool:
    """前3层普通小怪：有攻击意图、无法斩杀且预计受伤≥5 时优先防御。"""
    floor = run_floor(state)
    if floor is None or floor > 3:
        return False
    if not is_regular_monster_combat(state):
        return False
    if can_kill_any_enemy_this_turn(state):
        return False
    if not combat_has_attack_intent(state):
        return False
    if expected_incoming_damage_after_block(state) < EARLY_FLOOR_DEFENSE_INCOMING_THRESHOLD:
        return False
    return True


def build_combat_strategy_summary(state: dict[str, Any]) -> dict[str, Any]:
    floor = run_floor(state)
    incoming = expected_incoming_damage_after_block(state)
    has_attack_intent = combat_has_attack_intent(state)
    can_kill = can_kill_any_enemy_this_turn(state)
    is_regular = is_regular_monster_combat(state)
    early_defense_mode = early_floor_prioritize_defense(state)
    defense_priority = defense_priority_level(state)
    defense_mode = defense_priority is not None
    next_turn_projection = estimate_next_turn_kill_projection(state)
    summary: dict[str, Any] = {
        "floor": floor,
        "is_regular_monster": is_regular,
        "is_elite": is_elite_combat(state),
        "is_boss": is_boss_combat(state),
        "can_kill_this_turn": can_kill,
        "has_attack_intent": has_attack_intent,
        "expected_incoming_damage_after_block": incoming,
        "early_floor_defense_mode": early_defense_mode,
        "defense_mode": defense_mode,
        "defense_priority": defense_priority,
    }
    if next_turn_projection is not None:
        summary["next_turn_kill_projection"] = next_turn_projection
    if early_defense_mode:
        summary["rule"] = (
            f"前3层普通小怪：敌人有攻击意图、本回合无法斩杀、预计受伤 {incoming} 点（≥{EARLY_FLOOR_DEFENSE_INCOMING_THRESHOLD}）："
            "优先打出格挡/防御牌，再考虑功能牌与攻击牌。"
        )
    elif next_turn_projection is not None and defense_mode:
        summary["rule"] = str(next_turn_projection.get("rule") or "精英残血 setup：当轮适当防御，下回合斩杀。")
    elif defense_priority == "moderate":
        summary["rule"] = (
            f"精英/Boss 战：不能只防御不输出，但预计受伤 {incoming} 点（≥{ELITE_DEFENSE_INCOMING_THRESHOLD}）或致死/setup 风险时"
            "应适度打格挡，与攻击/功能牌并用。"
        )
    elif defense_priority == "high":
        summary["rule"] = (
            f"普通小怪无法斩杀：敌人有攻击意图、预计受伤 {incoming} 点（≥{GENERAL_DEFENSE_INCOMING_THRESHOLD}）或致死风险："
            "优先格挡/防御减战损，再输出；低血时避免自伤牌。"
        )
    elif (
        floor is not None
        and floor <= 3
        and is_regular
        and not can_kill
    ):
        if not has_attack_intent:
            reason = "敌人无攻击意图"
        else:
            reason = f"预计受伤 {incoming} 点（<{EARLY_FLOOR_DEFENSE_INCOMING_THRESHOLD}）"
        summary["rule"] = f"前3层普通小怪且无法斩杀（{reason}）：优先攻击输出。"
    sandpit_planning = build_insatiable_sandpit_planning(state)
    if sandpit_planning is not None:
        summary["insatiable_sandpit"] = sandpit_planning
        if sandpit_planning.get("end_turn_lethal") is True:
            summary["rule"] = str(sandpit_planning.get("rule"))
    return summary


def _is_sandpit_power(power: dict[str, Any]) -> bool:
    power_id = str(power.get("power_id") or "").upper()
    if power_id in SANDPIT_POWER_IDS or "SANDPIT" in power_id:
        return True
    name = str(power.get("name") or "")
    return name in {"Sandpit", "沙坑"}


def player_sandpit_amount(state: dict[str, Any]) -> int | None:
    player = (state.get("combat") or {}).get("player") or {}
    for power in player.get("powers") or []:
        if not isinstance(power, dict):
            continue
        if _is_sandpit_power(power):
            return _optional_int(power.get("amount"))
    return None


def is_insatiable_sandpit_combat(state: dict[str, Any]) -> bool:
    if player_sandpit_amount(state) is not None:
        return True
    for enemy in (state.get("combat") or {}).get("enemies") or []:
        if not isinstance(enemy, dict):
            continue
        enemy_id = str(enemy.get("enemy_id") or enemy.get("id") or "").upper()
        name = str(enemy.get("name") or "")
        if enemy_id in INSATIABLE_ENEMY_IDS:
            return True
        if "无厌" in name or "insatiable" in name.lower():
            return True
    return False


def sandpit_end_turn_lethal(state: dict[str, Any]) -> bool:
    amount = player_sandpit_amount(state)
    if amount is not None and amount <= SANDPIT_LETHAL_AT_OR_BELOW:
        return True
    for risk in (state.get("combat") or {}).get("lethal_risks") or []:
        if not isinstance(risk, dict):
            continue
        if str(risk.get("risk_id") or "") == "sandpit_countdown":
            return risk.get("will_kill_player") is True
    return False


def iter_frantic_escape_cards(state: dict[str, Any]) -> list[dict[str, Any]]:
    from .card_ref import iter_hand_cards, normalize_card_id

    return [
        card for card in iter_hand_cards(state)
        if normalize_card_id(card.get("card_id")) == FRANTIC_ESCAPE_CARD_ID
        and card.get("playable") is not False
    ]


def frantic_escape_play_urgency(state: dict[str, Any]) -> str | None:
    """critical/high/moderate/low；无沙坑战或手牌无狂乱逃离则 None。"""
    if not is_insatiable_sandpit_combat(state) or not iter_frantic_escape_cards(state):
        return None
    amount = player_sandpit_amount(state)
    if amount is None:
        return "moderate"
    if amount <= 1 or sandpit_end_turn_lethal(state):
        return "critical"
    if amount <= 2:
        return "high"
    if amount <= 3:
        return "moderate"
    return "low"


def frantic_escape_exhaust_resistance(state: dict[str, Any]) -> int:
    """烧牌评分减分：越大越不应被烙印等消耗。沙坑越少越重要；可斩杀时不保留。"""
    if not is_insatiable_sandpit_combat(state) or not iter_frantic_escape_cards(state):
        return 0
    if can_kill_any_enemy_this_turn(state):
        return 0

    amount = player_sandpit_amount(state)
    if amount is None:
        return 120
    if amount <= 1 or sandpit_end_turn_lethal(state):
        return 280
    if amount == 2:
        return 200
    if amount == 3:
        return 120
    if amount == 4:
        return 50
    return 0


def build_insatiable_sandpit_planning(state: dict[str, Any]) -> dict[str, Any] | None:
    if not is_insatiable_sandpit_combat(state):
        return None

    amount = player_sandpit_amount(state)
    frantic_cards = iter_frantic_escape_cards(state)
    urgency = frantic_escape_play_urgency(state)

    result: dict[str, Any] = {
        "rule": (
            "无厌沙虫战：玩家身上的沙坑(Sandpit)每回合会减少；归零则瞬间死亡（与格挡无关）。"
            "狂乱逃离(FRANTIC_ESCAPE)使沙坑+1以延缓死亡，每次打出后该牌费用+1。"
            "沙坑≤1 时必须在 end_turn 前打出狂乱逃离（若手牌有且能量够），否则本回合结束即死；"
            "本回合能击杀 Boss 则仍优先斩杀。"
        ),
        "sandpit_amount": amount,
        "end_turn_lethal": sandpit_end_turn_lethal(state),
        "urgency": urgency,
    }
    if frantic_cards:
        result["frantic_escape_in_hand"] = [
            {
                "card_index": card["index"],
                "energy_cost": card.get("energy_cost"),
                "effective_energy_cost": card.get("energy_cost"),
            }
            for card in frantic_cards
        ]
        result["must_play_frantic_escape_before_end_turn"] = (
            urgency in {"critical", "high"}
            and not can_kill_any_enemy_this_turn(state)
        )
    elif urgency in {"critical", "high"}:
        result["warning"] = "沙坑即将归零但手牌无狂乱逃离，优先输出争取击杀或降低战损"
    return result


def _optional_int(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None
