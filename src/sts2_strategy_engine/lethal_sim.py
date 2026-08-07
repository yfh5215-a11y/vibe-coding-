from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Literal

from .card_ref import (
    _enemy_vulnerable_stacks,
    card_applies_vulnerable_stacks,
    card_costs_x,
    card_energy_gain,
    card_grants_energy,
    effective_card_energy_cost,
    iter_hand_cards,
    marginal_vulnerable_setup_value,
    normalize_card_id,
    pick_combat_target_heuristic,
)
from .turn_order import classify_order_dependency

KillPathEntry = tuple[Literal["card", "potion"], int]

VULN_DAMAGE_MULTIPLIER = 1.5
MAX_SEARCH_DEPTH = 12
MAX_PLAYABLE_FOR_KILL_SEARCH = 6
MAX_KILL_SEARCH_STATES = 6000


@dataclass(frozen=True, slots=True)
class SimState:
    energy: int
    enemy_hp: int
    enemy_block: int
    enemy_vuln: int
    player_strength: int
    player_block: int
    attacks_played: int
    extra_attack_charges: int
    remaining_indices: frozenset[int]
    remaining_energy_potions: frozenset[int]


def build_lethal_analysis(state: dict[str, Any]) -> dict[str, Any]:
    combat = state.get("combat") or {}
    playable_count = sum(
        1 for card in iter_hand_cards(state)
        if card.get("playable") is not False
    )
    if playable_count >= MAX_PLAYABLE_FOR_KILL_SEARCH:
        return {
            "rule": (
                f"手牌可出牌数={playable_count}（≥{MAX_PLAYABLE_FOR_KILL_SEARCH}），"
                "跳过深度斩杀搜索，改由 AI 按 turn_energy_plan 出牌"
            ),
            "search_skipped": True,
            "playable_count": playable_count,
            "vuln_damage_multiplier": VULN_DAMAGE_MULTIPLIER,
        }

    enemies = [
        enemy for enemy in (combat.get("enemies") or [])
        if isinstance(enemy, dict) and enemy.get("is_hittable", True) is not False
        and (_enemy_hp(enemy) is None or _enemy_hp(enemy) > 0)
    ]
    if not enemies:
        return {"rule": "无存活敌人"}

    lines: list[dict[str, Any]] = []
    for enemy in enemies:
        target_index = _optional_int(enemy.get("index"))
        if target_index is None:
            continue
        line = find_kill_line(state, target_index)
        if line is None:
            continue
        lines.append(line)

    if not lines:
        return {
            "rule": "本回合模拟未找到确定性斩杀线（未计入易伤/combo 的 AI 计划可能漏杀）",
            "vuln_damage_multiplier": VULN_DAMAGE_MULTIPLIER,
        }

    killable = [line for line in lines if line.get("can_kill")]
    recommended = _pick_recommended_kill_line(state, enemies, killable or lines)

    return {
        "rule": "程序已模拟易伤/力量/多段/连环拳/终结技及能量药水 combo；can_kill=true 时应优先执行 recommended_kill_line",
        "vuln_damage_multiplier": VULN_DAMAGE_MULTIPLIER,
        "energy_potions_available": len(_energy_potion_by_index(state)),
        "kill_lines": lines,
        "recommended_kill_line": recommended,
    }


def find_kill_line(state: dict[str, Any], target_index: int) -> dict[str, Any] | None:
    cards = [
        card for card in iter_hand_cards(state)
        if card.get("playable") is not False and _card_can_target(card, target_index)
    ]
    if not cards:
        return None
    if len(cards) >= MAX_PLAYABLE_FOR_KILL_SEARCH:
        return _fast_kill_line_estimate(state, target_index, cards)

    card_by_index = {card["index"]: card for card in cards}
    potion_by_index = _energy_potion_by_index(state)
    initial = _initial_sim_state(state, target_index, frozenset(card_by_index), potion_by_index)
    sequence = _search_kill_sequence(initial, card_by_index, potion_by_index, target_index)
    if sequence is None:
        max_damage = _estimate_max_damage_from_state(initial, card_by_index, potion_by_index, target_index)
        enemy = _enemy_by_index(state, target_index)
        if enemy is None:
            return None
        effective_hp = _effective_hp(enemy)
        return {
            "target_index": target_index,
            "target_name": enemy.get("name"),
            "can_kill": False,
            "effective_hp": effective_hp,
            "estimated_max_damage": max_damage,
            "existing_vulnerable": _enemy_vulnerable_stacks(enemy),
            "summary": f"模拟最高伤害 {max_damage}，不足以击杀 {effective_hp} 有效生命",
        }

    final = initial
    steps: list[dict[str, Any]] = []
    for kind, item_index in sequence:
        if kind == "potion":
            potion = potion_by_index[item_index]
            final = _simulate_energy_potion_use(final, item_index, potion)
            if final is None:
                break
            steps.append(_format_potion_kill_step(potion, final))
            continue
        card = card_by_index[item_index]
        final = _simulate_card_play(final, card, target_index)
        if final is None:
            break
        steps.append(_format_kill_step(card, target_index, final))

    enemy = _enemy_by_index(state, target_index)
    return {
        "target_index": target_index,
        "target_name": enemy.get("name") if enemy else None,
        "can_kill": True,
        "effective_hp": _effective_hp(enemy) if enemy else None,
        "total_damage_dealt": _total_damage_dealt(
            state, target_index, sequence, card_by_index, potion_by_index
        ),
        "existing_vulnerable": _enemy_vulnerable_stacks(enemy) if enemy else 0,
        "sequence": steps,
        "summary": " → ".join(
            (
                f"{step.get('potion_id') or step.get('name')}(+能量)"
                if step.get("action") == "use_potion"
                else f"{step.get('card_id') or step.get('name')}({step.get('projected_damage', 0)})"
            )
            for step in steps
        ),
    }


def estimate_turn_damage_for_context(state: dict[str, Any]) -> int:
    """给战斗上下文用的伤害估算：只用 heuristic 目标，不再回调 pick_combat_target_index。"""
    target_index = pick_combat_target_heuristic(state)
    if target_index is None:
        return _estimate_greedy_damage(state)
    return estimate_lethal_turn_damage(state, target_index=target_index)


def estimate_lethal_turn_damage(state: dict[str, Any], *, target_index: int | None = None) -> int:
    if target_index is None:
        target_index = pick_combat_target_heuristic(state)
    if target_index is None:
        return _estimate_greedy_damage(state)

    line = find_kill_line(state, target_index)
    if line and line.get("can_kill"):
        return line.get("total_damage_dealt") or line.get("estimated_max_damage") or 0
    if line:
        return _optional_int(line.get("estimated_max_damage")) or 0
    return _estimate_greedy_damage(state, target_index=target_index)


def _pick_recommended_kill_line(
    state: dict[str, Any],
    enemies: list[dict[str, Any]],
    lines: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not lines:
        return None

    killable = [line for line in lines if line.get("can_kill")]
    pool = killable or lines
    if len(enemies) == 1:
        return pool[0]

    by_index = {line["target_index"]: line for line in pool}
    recommended_target = pick_combat_target_heuristic(state)
    if recommended_target is not None and recommended_target in by_index:
        preferred = by_index[recommended_target]
        if preferred.get("can_kill"):
            return preferred

    attackers = [
        enemy for enemy in enemies
        if enemy.get("has_attack_intent") is True and _optional_int(enemy.get("index")) in by_index
    ]
    for enemy in sorted(attackers, key=_effective_hp):
        index = _optional_int(enemy.get("index"))
        if index is not None and by_index[index].get("can_kill"):
            return by_index[index]

    return sorted(pool, key=lambda line: (not line.get("can_kill"), line.get("effective_hp") or 999))[0]


def _search_kill_sequence(
    initial: SimState,
    card_by_index: dict[int, dict[str, Any]],
    potion_by_index: dict[int, dict[str, Any]],
    target_index: int,
) -> list[KillPathEntry] | None:
    best: list[KillPathEntry] | None = None
    stack: list[tuple[SimState, list[KillPathEntry]]] = [(initial, [])]
    states_explored = 0

    while stack:
        states_explored += 1
        if states_explored > MAX_KILL_SEARCH_STATES:
            break

        sim, path = stack.pop()
        if sim.enemy_hp <= 0:
            if best is None or len(path) < len(best):
                best = list(path)
            continue
        if len(path) >= MAX_SEARCH_DEPTH:
            continue
        if _effective_hp_from_sim(sim) > _max_remaining_damage(
            sim, card_by_index, potion_by_index, target_index
        ):
            continue

        for card_index in reversed(_ordered_search_cards(sim, card_by_index)):
            if card_index not in sim.remaining_indices:
                continue
            card = card_by_index[card_index]
            new_sim = _simulate_card_play(sim, card, target_index)
            if new_sim is None:
                continue
            stack.append((new_sim, path + [("card", card_index)]))

        if _energy_potion_useful(sim, card_by_index):
            for potion_index in sorted(sim.remaining_energy_potions, reverse=True):
                potion = potion_by_index.get(potion_index)
                if potion is None:
                    continue
                new_sim = _simulate_energy_potion_use(sim, potion_index, potion)
                if new_sim is None:
                    continue
                stack.append((new_sim, path + [("potion", potion_index)]))

    return best


def _fast_kill_line_estimate(
    state: dict[str, Any],
    target_index: int,
    cards: list[dict[str, Any]],
) -> dict[str, Any]:
    """大手牌时快速估算：贪心模拟，不做全排列搜索。"""
    card_by_index = {card["index"]: card for card in cards}
    potion_by_index = _energy_potion_by_index(state)
    initial = _initial_sim_state(state, target_index, frozenset(card_by_index), potion_by_index)
    max_damage = _estimate_max_damage_from_state(initial, card_by_index, potion_by_index, target_index)
    enemy = _enemy_by_index(state, target_index) or {}
    effective_hp = _effective_hp(enemy)
    return {
        "target_index": target_index,
        "target_name": enemy.get("name"),
        "can_kill": max_damage >= effective_hp and effective_hp > 0,
        "effective_hp": effective_hp,
        "estimated_max_damage": max_damage,
        "existing_vulnerable": _enemy_vulnerable_stacks(enemy),
        "summary": f"大手牌快速估算最高伤害 {max_damage}（有效生命 {effective_hp}）",
        "fast_estimate": True,
    }


def _card_search_category(card: dict[str, Any], sim: SimState) -> int:
    if card_grants_energy(card) and card_energy_gain(card) > 0:
        return 0
    if normalize_card_id(card.get("card_id")) == "ONE_TWO_PUNCH":
        return 0
    vuln_stacks = _card_vulnerable_stacks(card)
    if vuln_stacks > 0:
        if sim.enemy_vuln <= 0:
            return 0
        if _is_attack_card(card) or (_card_damage_value(card, sim) or 0) > 0:
            return 1
        return 4
    dependency = classify_order_dependency(card)
    if dependency is not None:
        play_after = dependency.get("play_after")
        if play_after in {"attack", "skill", "block", "exhaust", "draw", "discard"}:
            return 2
        return 3
    if _is_attack_card(card):
        return 1
    return 4


def _initial_sim_state(
    state: dict[str, Any],
    target_index: int,
    remaining_indices: frozenset[int],
    potion_by_index: dict[int, dict[str, Any]] | None = None,
) -> SimState:
    enemy = _enemy_by_index(state, target_index) or {}
    player = (state.get("combat") or {}).get("player") or {}
    potions = potion_by_index if potion_by_index is not None else _energy_potion_by_index(state)
    return SimState(
        energy=_optional_int(player.get("energy")) or 0,
        enemy_hp=_optional_int(enemy.get("current_hp")) or 0,
        enemy_block=_optional_int(enemy.get("block")) or 0,
        enemy_vuln=_enemy_vulnerable_stacks(enemy),
        player_strength=_player_strength(player),
        player_block=_optional_int(player.get("block")) or 0,
        attacks_played=_optional_int(player.get("attacks_played_this_turn")) or 0,
        extra_attack_charges=0,
        remaining_indices=remaining_indices,
        remaining_energy_potions=frozenset(potions),
    )


def _simulate_card_play(sim: SimState, card: dict[str, Any], target_index: int) -> SimState | None:
    if card["index"] not in sim.remaining_indices:
        return None
    if not _card_can_target(card, target_index):
        return None

    cost = _effective_card_cost(card, sim)
    if cost > sim.energy:
        return None

    new_sim = replace(
        sim,
        energy=sim.energy - cost,
        remaining_indices=sim.remaining_indices - {card["index"]},
    )

    card_id = normalize_card_id(card.get("card_id"))
    if card_id == "ONE_TWO_PUNCH":
        charges = _one_two_punch_charges(card)
        return replace(new_sim, extra_attack_charges=new_sim.extra_attack_charges + charges)

    if _is_attack_card(card) or _card_damage_value(card, sim) > 0:
        repeats = 1 + (1 if new_sim.extra_attack_charges > 0 else 0)
        for _ in range(repeats):
            new_sim = _apply_attack_card(new_sim, card, energy_spent=cost)
            if new_sim.extra_attack_charges > 0:
                new_sim = replace(new_sim, extra_attack_charges=new_sim.extra_attack_charges - 1)
        return replace(new_sim, attacks_played=new_sim.attacks_played + 1)

    if card_grants_energy(card):
        gain = card_energy_gain(card)
        if gain > 0:
            return replace(new_sim, energy=new_sim.energy + gain)

    block_gain = _card_block_value(card)
    if block_gain > 0:
        return replace(new_sim, player_block=new_sim.player_block + block_gain)

    vuln = _card_vulnerable_stacks(card)
    if vuln > 0:
        return replace(new_sim, enemy_vuln=new_sim.enemy_vuln + vuln)

    return new_sim


def _energy_potion_by_index(state: dict[str, Any]) -> dict[int, dict[str, Any]]:
    from .potion_policy import iter_lethal_energy_potions

    potions: dict[int, dict[str, Any]] = {}
    for potion in iter_lethal_energy_potions(state):
        index = _optional_int(potion.get("index"))
        if index is not None:
            potions[index] = potion
    return potions


def _simulate_energy_potion_use(
    sim: SimState,
    potion_index: int,
    potion: dict[str, Any],
) -> SimState | None:
    from .potion_policy import potion_energy_gain

    if potion_index not in sim.remaining_energy_potions:
        return None
    gain = potion_energy_gain(potion)
    if gain <= 0:
        return None
    return replace(
        sim,
        energy=sim.energy + gain,
        remaining_energy_potions=sim.remaining_energy_potions - {potion_index},
    )


def _apply_all_energy_potions_greedy(
    sim: SimState,
    potion_by_index: dict[int, dict[str, Any]],
) -> SimState:
    working = sim
    for potion_index in sorted(sim.remaining_energy_potions):
        potion = potion_by_index.get(potion_index)
        if potion is None:
            continue
        updated = _simulate_energy_potion_use(working, potion_index, potion)
        if updated is not None:
            working = updated
    return working


def _energy_potion_useful(
    sim: SimState,
    card_by_index: dict[int, dict[str, Any]],
) -> bool:
    if not sim.remaining_energy_potions or not sim.remaining_indices:
        return False
    for card_index in sim.remaining_indices:
        card = card_by_index.get(card_index)
        if card is None:
            continue
        cost = _effective_card_cost(card, sim)
        if cost <= sim.energy:
            continue
        if _is_attack_card(card) or (_card_damage_value(card, sim) or 0) > 0:
            return True
        if card_grants_energy(card) and card_energy_gain(card) > 0:
            return True
        if _card_vulnerable_stacks(card) > 0:
            return True
        if normalize_card_id(card.get("card_id")) == "ONE_TWO_PUNCH":
            return True
    return False


def _apply_attack_card(sim: SimState, card: dict[str, Any], *, energy_spent: int | None = None) -> SimState:
    card_id = normalize_card_id(card.get("card_id"))
    if card_id == "FINISHER":
        per_hit = _card_damage_value(card, sim) or 6
        hits = max(sim.attacks_played, 0)
        total = per_hit * hits
        new_sim = _deal_damage(sim, total)
        return new_sim

    if card_id == "BODY_SLAM":
        total = sim.player_block
        return _deal_damage(sim, total)

    hits = _card_hit_count(card, energy_spent=energy_spent)
    per_hit = _card_damage_value(card, sim)
    if card_id == "BASH" or _card_vulnerable_stacks(card) > 0:
        vuln_stacks = _card_vulnerable_stacks(card)
        total = 0
        current = sim
        for _ in range(max(hits, 1)):
            total += _hit_damage(per_hit or 0, current.enemy_vuln, current.player_strength)
        current = _deal_damage(sim, total)
        if vuln_stacks > 0:
            current = replace(current, enemy_vuln=current.enemy_vuln + vuln_stacks)
        return current

    total = 0
    current = sim
    for _ in range(max(hits, 1)):
        total += _hit_damage(per_hit or 0, current.enemy_vuln, current.player_strength)
    return _deal_damage(sim, total)


def _deal_damage(sim: SimState, damage: int) -> SimState:
    if damage <= 0:
        return sim
    block = sim.enemy_block
    hp = sim.enemy_hp
    if block >= damage:
        return replace(sim, enemy_block=block - damage)
    remaining = damage - block
    return replace(sim, enemy_block=0, enemy_hp=max(0, hp - remaining))


def _hit_damage(base_damage: int, vuln_stacks: int, strength: int) -> int:
    raw = max(0, base_damage + strength)
    if vuln_stacks <= 0:
        return raw
    return max(0, int(raw * VULN_DAMAGE_MULTIPLIER))


def _max_remaining_damage(
    sim: SimState,
    card_by_index: dict[int, dict[str, Any]],
    potion_by_index: dict[int, dict[str, Any]],
    target_index: int,
) -> int:
    """能量感知伤害上界（用于剪枝），会模拟放血/能量药水获能后再打攻击。"""
    return _estimate_max_damage_from_state(sim, card_by_index, potion_by_index, target_index)


def _estimate_max_damage_from_state(
    sim: SimState,
    card_by_index: dict[int, dict[str, Any]],
    potion_by_index: dict[int, dict[str, Any]],
    target_index: int,
) -> int:
    start_hp = _effective_hp_from_sim(sim)
    best = 0
    for energy_first in (True, False):
        working = _apply_all_energy_potions_greedy(sim, potion_by_index)
        while True:
            progressed = False
            for card_index in _ordered_search_cards(working, card_by_index, energy_first=energy_first):
                if card_index not in working.remaining_indices:
                    continue
                card = card_by_index[card_index]
                new_sim = _simulate_card_play(working, card, target_index)
                if new_sim is None:
                    continue
                if not _sim_play_advances(working, new_sim, card):
                    continue
                working = new_sim
                progressed = True
                break
            if not progressed:
                break
        best = max(best, max(0, start_hp - _effective_hp_from_sim(working)))
    return best


def _sim_play_advances(before: SimState, after: SimState, card: dict[str, Any]) -> bool:
    if _effective_hp_from_sim(after) < _effective_hp_from_sim(before):
        return True
    if after.energy > before.energy:
        return True
    if after.enemy_vuln > before.enemy_vuln:
        return True
    if after.extra_attack_charges > before.extra_attack_charges:
        return True
    if after.player_block > before.player_block and normalize_card_id(card.get("card_id")) == "BODY_SLAM":
        return True
    return False


def _ordered_search_cards(
    sim: SimState,
    card_by_index: dict[int, dict[str, Any]],
    *,
    energy_first: bool = True,
) -> list[int]:
    def sort_key(card_index: int) -> tuple[int, int, int, int]:
        card = card_by_index[card_index]
        category = _card_search_category(card, sim)
        if not energy_first and card_grants_energy(card):
            category = 5
        cost = effective_card_energy_cost(card, sim.energy)
        value = (_card_damage_value(card, sim) or 0) + marginal_vulnerable_setup_value(card, sim.enemy_vuln)
        if card_grants_energy(card):
            value += card_energy_gain(card) * 8
        return (category, cost, -value, card_index)

    return sorted(sim.remaining_indices, key=sort_key)


def _estimate_greedy_damage(state: dict[str, Any], *, target_index: int | None = None) -> int:
    if target_index is None:
        target_index = pick_combat_target_heuristic(state)
    if target_index is None:
        return 0
    cards = [card for card in iter_hand_cards(state) if card.get("playable") is not False]
    card_by_index = {card["index"]: card for card in cards if _card_can_target(card, target_index)}
    potion_by_index = _energy_potion_by_index(state)
    initial = _initial_sim_state(state, target_index, frozenset(card_by_index), potion_by_index)
    return _estimate_max_damage_from_state(initial, card_by_index, potion_by_index, target_index)


def _total_damage_dealt(
    state: dict[str, Any],
    target_index: int,
    sequence: list[KillPathEntry],
    card_by_index: dict[int, dict[str, Any]],
    potion_by_index: dict[int, dict[str, Any]],
) -> int:
    enemy = _enemy_by_index(state, target_index) or {}
    before = _effective_hp(enemy)
    sim = _initial_sim_state(state, target_index, frozenset(card_by_index), potion_by_index)
    for kind, item_index in sequence:
        if kind == "potion":
            potion = potion_by_index.get(item_index)
            if potion is None:
                continue
            sim = _simulate_energy_potion_use(sim, item_index, potion) or sim
            continue
        sim = _simulate_card_play(sim, card_by_index[item_index], target_index) or sim
    return max(0, before - _effective_hp_from_sim(sim))


def _format_potion_kill_step(potion: dict[str, Any], sim: SimState) -> dict[str, Any]:
    from .potion_policy import potion_energy_gain

    gain = potion_energy_gain(potion)
    return {
        "action": "use_potion",
        "option_index": potion.get("index"),
        "potion_id": potion.get("potion_id"),
        "name": potion.get("name"),
        "energy_gain": gain,
        "projected_energy": sim.energy,
        "reason": f"斩杀线：使用能量药水(+{gain})再输出",
    }


def _format_kill_step(card: dict[str, Any], target_index: int, sim: SimState) -> dict[str, Any]:
    return {
        "card_index": card["index"],
        "card_id": card.get("card_id"),
        "name": card.get("name"),
        "target_index": target_index,
        "projected_damage": _card_damage_value(card, sim),
        "reason": _kill_step_reason(card),
    }


def _kill_step_reason(card: dict[str, Any]) -> str:
    card_id = normalize_card_id(card.get("card_id"))
    if card_grants_energy(card):
        return "斩杀线：先获能量再输出"
    if card_id == "BASH" or _card_vulnerable_stacks(card) > 0:
        return "斩杀线：先上易伤/减益再输出"
    if card_id == "ONE_TWO_PUNCH":
        return "斩杀线：连环拳使下一张攻击额外触发"
    if card_id == "FINISHER":
        return "斩杀线：终结技按本回合已打攻击数结算"
    if _is_attack_card(card):
        return "斩杀线：输出伤害"
    return "斩杀线：setup"


def _effective_card_cost(card: dict[str, Any], sim: SimState) -> int:
    card_id = normalize_card_id(card.get("card_id"))
    if card_costs_x(card):
        return sim.energy
    base = _optional_int(card.get("energy_cost")) or 0
    if card_id == "STOMP":
        return max(0, base - sim.attacks_played)
    dependency = classify_order_dependency(card)
    if dependency and dependency.get("kind") == "payoff_after_skills":
        return max(0, base - sim.attacks_played)
    return base


def _card_damage_value(card: dict[str, Any], sim: SimState | None = None) -> int:
    for dynamic_value in card.get("dynamic_values") or []:
        if not isinstance(dynamic_value, dict):
            continue
        name = str(dynamic_value.get("name") or "").strip().lower()
        if name not in {"damage", "dmg", "calculateddamage"}:
            continue
        value = (
            _optional_int(dynamic_value.get("current_value"))
            or _optional_int(dynamic_value.get("enchanted_value"))
            or _optional_int(dynamic_value.get("base_value"))
        )
        if value is not None and value > 0:
            if normalize_card_id(card.get("card_id")) == "FINISHER" and sim is not None:
                return value * max(sim.attacks_played, 0)
            return value

    rules = str(card.get("resolved_rules_text") or card.get("rules_text") or "")
    parsed = _parse_damage_from_rules(rules)
    if parsed is not None:
        if normalize_card_id(card.get("card_id")) == "FINISHER" and sim is not None:
            return parsed * max(sim.attacks_played, 0)
        return parsed

    card_id = normalize_card_id(card.get("card_id"))
    if card_id == "STRIKE" or card_id.endswith("_STRIKE") or "STRIKE_" in card_id:
        return 6
    if card_id == "BODY_SLAM" and sim is not None:
        return sim.player_block
    return 0


def _card_hit_count(card: dict[str, Any], *, energy_spent: int | None = None) -> int:
    if card_costs_x(card):
        if energy_spent is not None:
            return max(0, energy_spent)
        for dynamic_value in card.get("dynamic_values") or []:
            if not isinstance(dynamic_value, dict):
                continue
            name = str(dynamic_value.get("name") or "").strip().lower()
            if name in {"repeat", "calculatedhits", "hits"}:
                value = _optional_int(dynamic_value.get("current_value")) or _optional_int(dynamic_value.get("base_value"))
                if value is not None and value >= 0:
                    return value
        return 0
    for dynamic_value in card.get("dynamic_values") or []:
        if not isinstance(dynamic_value, dict):
            continue
        name = str(dynamic_value.get("name") or "").strip().lower()
        if name in {"calculatedhits", "hits"}:
            value = _optional_int(dynamic_value.get("current_value")) or _optional_int(dynamic_value.get("base_value"))
            if value is not None and value > 0:
                return value
    rules = str(card.get("resolved_rules_text") or card.get("rules_text") or "").lower()
    if "twice" in rules or "两次" in rules or "2次" in rules:
        return 2
    if normalize_card_id(card.get("card_id")) == "TWIN_STRIKE":
        return 2
    return 1


def _card_vulnerable_stacks(card: dict[str, Any]) -> int:
    return card_applies_vulnerable_stacks(card)


def _card_block_value(card: dict[str, Any]) -> int:
    for dynamic_value in card.get("dynamic_values") or []:
        if not isinstance(dynamic_value, dict):
            continue
        if str(dynamic_value.get("name") or "").strip().lower() != "block":
            continue
        value = _optional_int(dynamic_value.get("current_value")) or _optional_int(dynamic_value.get("base_value"))
        if value is not None:
            return value
    return 0


def _one_two_punch_charges(card: dict[str, Any]) -> int:
    for dynamic_value in card.get("dynamic_values") or []:
        if not isinstance(dynamic_value, dict):
            continue
        name = str(dynamic_value.get("name") or "").strip().lower()
        if name == "attacks":
            value = _optional_int(dynamic_value.get("current_value")) or _optional_int(dynamic_value.get("base_value"))
            if value is not None and value > 0:
                return value
    if card.get("upgraded") is True:
        return 2
    return 1


def _is_attack_card(card: dict[str, Any]) -> bool:
    card_type = str(card.get("card_type") or "").lower()
    if card_type == "attack":
        return True
    card_id = normalize_card_id(card.get("card_id"))
    if card_id and ("STRIKE" in card_id or card_id.endswith("_ATTACK")):
        return True
    rules = str(card.get("resolved_rules_text") or card.get("rules_text") or "").lower()
    return ("damage" in rules or "伤害" in rules) and ("block" not in rules or "damage" in rules.split("block")[0])


def _card_can_target(card: dict[str, Any], target_index: int) -> bool:
    if card.get("requires_target") is not True:
        return True
    valid = card.get("valid_target_indices") or []
    if not valid:
        return True
    return target_index in valid


def _enemy_by_index(state: dict[str, Any], target_index: int) -> dict[str, Any] | None:
    for enemy in (state.get("combat") or {}).get("enemies") or []:
        if isinstance(enemy, dict) and enemy.get("index") == target_index:
            return enemy
    return None


def _player_strength(player: dict[str, Any]) -> int:
    total = 0
    for power in player.get("powers") or []:
        if not isinstance(power, dict):
            continue
        power_id = str(power.get("power_id") or "").upper()
        name = str(power.get("name") or "").lower()
        if "STRENGTH" in power_id or "力量" in name:
            total += _optional_int(power.get("amount")) or 0
    return total


def _effective_hp(enemy: dict[str, Any] | None) -> int:
    if enemy is None:
        return 0
    return (_optional_int(enemy.get("current_hp")) or 0) + (_optional_int(enemy.get("block")) or 0)


def _effective_hp_from_sim(sim: SimState) -> int:
    return max(0, sim.enemy_hp) + max(0, sim.enemy_block)


def _enemy_hp(enemy: dict[str, Any]) -> int | None:
    return _optional_int(enemy.get("current_hp"))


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


def _optional_int(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None
