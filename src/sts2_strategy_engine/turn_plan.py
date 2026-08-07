from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .action_utils import (
    AI_BLOCKED_ACTIONS,
    extract_action_name,
    is_combat_player_turn_ready,
    normalize_action_item,
)
from .card_ref import (
    card_is_affordable,
    card_play_sort_key,
    effective_card_energy_cost,
    expand_available_actions,
    is_high_variance_card,
    iter_hand_cards,
    normalize_card_id,
    pick_combat_target_heuristic,
    player_energy,
    resolve_card_index,
    validate_play_card,
)


@dataclass(slots=True)
class ResolvedStep:
    action: str
    reason: str = ""
    card_index: int | None = None
    target_index: int | None = None
    option_index: int | None = None
    card_id: str | None = None
    card: str | None = None


@dataclass(slots=True)
class TurnPlanAction:
    action: str
    reason: str = ""
    card_id: str | None = None
    card: str | None = None
    target: str | None = None
    option_index: int | None = None
    card_index: int | None = None
    target_index: int | None = None


@dataclass(slots=True)
class TurnPlan:
    mode: str
    reasoning_summary: str
    actions: list[TurnPlanAction] = field(default_factory=list)


def is_player_combat_turn(state: dict[str, Any], available_actions: list[dict[str, Any]]) -> bool:
    return is_combat_player_turn_ready(state, available_actions)


def should_exit_combat_plan(state: dict[str, Any]) -> bool:
    screen = str(state.get("screen", ""))
    if screen != "COMBAT":
        return True
    if screen in {"REWARD", "MAP", "GAME_OVER", "VICTORY", "CARD_SELECTION", "MODAL"}:
        return True

    combat = state.get("combat") or {}
    if combat.get("is_combat_over") is True:
        return True
    if combat.get("is_player_turn") is False:
        return True

    run = state.get("run") or {}
    if run.get("is_game_over") is True:
        return True

    return False


def parse_turn_plan(parsed: dict[str, Any]) -> TurnPlan:
    if str(parsed.get("mode", "")).strip() != "turn_plan":
        raise ValueError(f"期望 mode=turn_plan，实际: {parsed.get('mode')!r}")

    raw_actions = parsed.get("actions")
    if not isinstance(raw_actions, list):
        raise ValueError("turn_plan 缺少 actions 数组")

    actions: list[TurnPlanAction] = []
    for item in raw_actions:
        if not isinstance(item, dict):
            continue
        action = str(item.get("action", "")).strip().lower()
        if not action:
            continue
        if action in AI_BLOCKED_ACTIONS:
            raise ValueError(f"turn_plan 禁止 {action!r}，请 play_card 或 end_turn")
        card_id = _optional_str(item.get("card_id"))
        card_name = _optional_str(item.get("card"))
        if not card_id and card_name and _looks_like_card_id(card_name):
            card_id, card_name = card_name, None

        actions.append(
            TurnPlanAction(
                action=action,
                reason=str(item.get("reason", "")).strip(),
                card_id=card_id,
                card=card_name,
                target=_optional_str(item.get("target")),
                option_index=_optional_int(item.get("option_index")),
                card_index=_optional_int(item.get("card_index")),
                target_index=_optional_int(item.get("target_index")),
            )
        )

    if not actions:
        raise ValueError("turn_plan.actions 为空")

    return TurnPlan(
        mode="turn_plan",
        reasoning_summary=str(parsed.get("reasoning_summary", "")).strip(),
        actions=actions,
    )


def assign_plan_card_indices(plan: TurnPlan, state: dict[str, Any]) -> TurnPlan:
    """为 turn_plan 中每张 play_card 分配不重复的 card_index（规划阶段）。"""
    used_indices: set[int] = set()
    assigned: list[TurnPlanAction] = []

    for step in plan.actions:
        if step.action != "play_card":
            assigned.append(step)
            continue

        card_index = resolve_card_index(
            card_id=step.card_id,
            card_name=step.card,
            card_index=step.card_index,
            state=state,
            exclude_indices=used_indices,
        )
        if card_index is not None:
            used_indices.add(card_index)
            assigned.append(
                TurnPlanAction(
                    action=step.action,
                    reason=step.reason,
                    card_id=step.card_id,
                    card=step.card,
                    target=step.target,
                    option_index=step.option_index,
                    card_index=card_index,
                    target_index=step.target_index,
                )
            )
        else:
            assigned.append(step)

    return TurnPlan(
        mode=plan.mode,
        reasoning_summary=plan.reasoning_summary,
        actions=assigned,
    )


def augment_turn_plan(plan: TurnPlan, state: dict[str, Any]) -> TurnPlan:
    """若 AI 计划过早 end_turn，按剩余能量补全可出牌步骤。"""
    actions = list(plan.actions)
    end_turns: list[TurnPlanAction] = []
    while actions and actions[-1].action == "end_turn":
        end_turns.insert(0, actions.pop())

    if not end_turns:
        end_turns = [TurnPlanAction(action="end_turn", reason="结束回合")]

    remaining_energy = player_energy(state)
    if remaining_energy is None or remaining_energy <= 0:
        return TurnPlan(
            mode=plan.mode,
            reasoning_summary=plan.reasoning_summary,
            actions=actions + end_turns,
        )

    hand = iter_hand_cards(state)
    by_index = {card["index"]: card for card in hand}
    used_indices: set[int] = set()

    for step in actions:
        if step.action != "play_card":
            continue
        card_index = resolve_card_index(
            card_id=step.card_id,
            card_name=step.card,
            card_index=step.card_index,
            state=state,
            exclude_indices=used_indices,
        )
        if card_index is None or card_index not in by_index:
            continue
        used_indices.add(card_index)
        cost = effective_card_energy_cost(by_index[card_index], remaining_energy)
        if cost > remaining_energy:
            break
        remaining_energy -= cost

    extras: list[TurnPlanAction] = []
    while remaining_energy > 0:
        candidate = _pick_remaining_energy_card(
            state,
            by_index=by_index,
            planned_indices=used_indices,
            remaining_energy=remaining_energy,
        )
        if candidate is None:
            break
        card = candidate["card"]
        used_indices.add(card["index"])
        cost = effective_card_energy_cost(card, remaining_energy)
        remaining_energy -= cost
        target_index = candidate.get("target_index")
        extras.append(
            TurnPlanAction(
                action="play_card",
                reason="补出牌：用完剩余能量",
                card_id=card.get("card_id"),
                card=card.get("name"),
                card_index=card["index"],
                target=f"enemy_{target_index}" if target_index is not None else None,
                target_index=target_index,
            )
        )

    if not extras:
        return TurnPlan(
            mode=plan.mode,
            reasoning_summary=plan.reasoning_summary,
            actions=actions + end_turns,
        )

    summary = plan.reasoning_summary
    if summary:
        summary = f"{summary}（程序补全 {len(extras)} 张剩余能量出牌）"
    else:
        summary = f"程序补全 {len(extras)} 张剩余能量出牌"

    return TurnPlan(
        mode=plan.mode,
        reasoning_summary=summary,
        actions=actions + extras + end_turns,
    )


def finalize_turn_plan(plan: TurnPlan, state: dict[str, Any]) -> TurnPlan:
    plan = inject_lethal_kill_line(plan, state)
    plan = assign_plan_card_indices(plan, state)
    plan = reorder_plan_play_cards(plan, state)
    plan = augment_turn_plan(plan, state)
    return assign_plan_card_indices(plan, state)


def reorder_plan_play_cards(plan: TurnPlan, state: dict[str, Any]) -> TurnPlan:
    """按战斗机制（沙坑/状态牌/顺序依赖）重排 play_card。"""
    from .turn_order import build_turn_order_planning

    play_steps = [step for step in plan.actions if step.action == "play_card"]
    if len(play_steps) <= 1:
        return plan

    steps_by_index: dict[int, TurnPlanAction] = {}
    for step in play_steps:
        card_index = resolve_card_index(
            card_id=step.card_id,
            card_name=step.card,
            card_index=step.card_index,
            state=state,
        )
        if card_index is not None:
            steps_by_index[card_index] = step

    preferred_indices: list[int] = []
    reorder_reasons: list[str] = []

    from .combat_policy import build_insatiable_sandpit_planning

    sandpit_planning = build_insatiable_sandpit_planning(state)
    if sandpit_planning and sandpit_planning.get("must_play_frantic_escape_before_end_turn"):
        for item in sandpit_planning.get("frantic_escape_in_hand") or []:
            if not isinstance(item, dict):
                continue
            card_index = _optional_int(item.get("card_index"))
            if card_index is not None and card_index not in preferred_indices:
                preferred_indices.append(card_index)
        if preferred_indices:
            reorder_reasons.append("沙坑保命")

    from .card_ref import build_status_card_planning

    status_planning = build_status_card_planning(state)
    if status_planning:
        for item in status_planning.get("hand_status_cards") or []:
            if not isinstance(item, dict):
                continue
            if normalize_card_id(item.get("card_id")) == "SLIMED":
                continue
            if item.get("exhausts_on_play") is not True or item.get("playable") is False:
                continue
            card_index = _optional_int(item.get("card_index"))
            if card_index is not None and card_index not in preferred_indices:
                preferred_indices.append(card_index)
        if any(
            isinstance(item, dict)
            and item.get("exhausts_on_play") is True
            and item.get("playable") is not False
            and normalize_card_id(item.get("card_id")) != "SLIMED"
            for item in (status_planning.get("hand_status_cards") or [])
        ):
            reorder_reasons.append("清状态牌")

    turn_order = build_turn_order_planning(state)
    suggested = turn_order.get("suggested_play_order") if turn_order else None
    if isinstance(suggested, list) and suggested:
        for item in suggested:
            if not isinstance(item, dict):
                continue
            card_index = _optional_int(item.get("card_index"))
            if card_index is None or card_index not in steps_by_index:
                continue
            if card_index not in preferred_indices:
                preferred_indices.append(card_index)
        reorder_reasons.append("顺序依赖")

    for step in play_steps:
        card_index = resolve_card_index(
            card_id=step.card_id,
            card_name=step.card,
            card_index=step.card_index,
            state=state,
        )
        if card_index is not None and card_index not in preferred_indices:
            preferred_indices.append(card_index)

    if not preferred_indices:
        return plan

    reordered = _energy_feasible_card_order(play_steps, state, preferred_indices)
    if reordered == play_steps:
        return plan

    end_turns: list[TurnPlanAction] = []
    others: list[TurnPlanAction] = []
    for step in plan.actions:
        if step.action == "end_turn":
            end_turns.append(step)
        elif step.action != "play_card":
            others.append(step)

    reason_tag = "、".join(dict.fromkeys(reorder_reasons)) or "战斗机制"
    summary = plan.reasoning_summary
    if summary:
        summary = f"{summary}（程序按{reason_tag}重排出牌）"
    else:
        summary = f"程序按{reason_tag}重排出牌"

    return TurnPlan(
        mode=plan.mode,
        reasoning_summary=summary,
        actions=others + reordered + end_turns,
    )


def _energy_feasible_card_order(
    steps: list[TurnPlanAction],
    state: dict[str, Any],
    preferred_indices: list[int],
) -> list[TurnPlanAction]:
    hand_by_index = {card["index"]: card for card in iter_hand_cards(state)}
    steps_by_index: dict[int, TurnPlanAction] = {}
    for step in steps:
        card_index = resolve_card_index(
            card_id=step.card_id,
            card_name=step.card,
            card_index=step.card_index,
            state=state,
        )
        if card_index is not None:
            steps_by_index[card_index] = step

    energy = player_energy(state)
    if energy is None:
        energy = 0

    ordered: list[TurnPlanAction] = []
    used: set[int] = set()
    pending = list(preferred_indices)

    while pending:
        progressed = False
        deferred: list[int] = []
        for card_index in pending:
            if card_index in used or card_index not in steps_by_index:
                continue
            card = hand_by_index.get(card_index)
            if card is None:
                used.add(card_index)
                continue
            cost = effective_card_energy_cost(card, energy)
            if cost > energy:
                deferred.append(card_index)
                continue
            ordered.append(steps_by_index[card_index])
            used.add(card_index)
            energy -= cost
            progressed = True
        if not progressed:
            for card_index in deferred:
                if card_index not in used and card_index in steps_by_index:
                    ordered.append(steps_by_index[card_index])
                    used.add(card_index)
            break
        pending = deferred

    for step in steps:
        card_index = resolve_card_index(
            card_id=step.card_id,
            card_name=step.card,
            card_index=step.card_index,
            state=state,
        )
        if card_index is not None and card_index not in used:
            ordered.append(step)
            used.add(card_index)

    return ordered


def inject_lethal_kill_line(plan: TurnPlan, state: dict[str, Any]) -> TurnPlan:
    from .lethal_sim import MAX_PLAYABLE_FOR_KILL_SEARCH, build_lethal_analysis
    from .card_ref import iter_hand_cards

    playable_count = sum(
        1 for card in iter_hand_cards(state)
        if card.get("playable") is not False
    )
    if playable_count >= MAX_PLAYABLE_FOR_KILL_SEARCH:
        return plan

    analysis = build_lethal_analysis(state)
    recommended = analysis.get("recommended_kill_line")
    if not isinstance(recommended, dict) or recommended.get("can_kill") is not True:
        return plan

    sequence = recommended.get("sequence")
    if not isinstance(sequence, list) or not sequence:
        return plan

    actions: list[TurnPlanAction] = []
    for step in sequence:
        if not isinstance(step, dict):
            continue
        if step.get("action") == "use_potion":
            option_index = _optional_int(step.get("option_index"))
            if option_index is None:
                continue
            actions.append(
                TurnPlanAction(
                    action="use_potion",
                    option_index=option_index,
                    reason=str(step.get("reason") or "斩杀线：使用能量药水获能再输出"),
                )
            )
            continue
        target_index = _optional_int(step.get("target_index"))
        actions.append(
            TurnPlanAction(
                action="play_card",
                card_id=_optional_str(step.get("card_id")),
                card=_optional_str(step.get("name")),
                card_index=_optional_int(step.get("card_index")),
                target=f"enemy_{target_index}" if target_index is not None else None,
                target_index=target_index,
                reason=str(step.get("reason") or "斩杀线：程序模拟验算可击杀"),
            )
        )

    if not actions:
        return plan

    feasible = _filter_feasible_kill_steps(actions, state)
    if not feasible:
        return plan

    feasible.append(TurnPlanAction(action="end_turn", reason="斩杀线执行完毕，结束回合"))
    summary = recommended.get("summary") or "程序验算可斩杀"
    return TurnPlan(
        mode=plan.mode,
        reasoning_summary=f"程序验算斩杀线（含能量药水/易伤/combo）：{summary}",
        actions=feasible,
    )


def _filter_feasible_kill_steps(
    steps: list[TurnPlanAction],
    state: dict[str, Any],
) -> list[TurnPlanAction]:
    from .potion_policy import iter_lethal_energy_potions, potion_energy_gain

    energy = player_energy(state)
    if energy is None:
        energy = 0

    by_index = {card["index"]: card for card in iter_hand_cards(state)}
    potion_by_index = {
        _optional_int(potion.get("index")): potion
        for potion in iter_lethal_energy_potions(state)
        if _optional_int(potion.get("index")) is not None
    }
    used_indices: set[int] = set()
    used_potions: set[int] = set()
    feasible: list[TurnPlanAction] = []

    for step in steps:
        if step.action == "use_potion":
            option_index = step.option_index
            if option_index is None or option_index in used_potions:
                break
            potion = potion_by_index.get(option_index)
            if potion is None:
                break
            gain = potion_energy_gain(potion)
            if gain <= 0:
                break
            energy += gain
            used_potions.add(option_index)
            # 仅虚拟计入能量，不把 use_potion 写入可执行计划（运行时可能只有 discard_potion）
            continue

        if step.action != "play_card":
            continue
        card_index = resolve_card_index(
            card_id=step.card_id,
            card_name=step.card,
            card_index=step.card_index,
            state=state,
            exclude_indices=used_indices,
        )
        if card_index is None or card_index not in by_index:
            break
        card = by_index[card_index]
        if not card["playable"]:
            break
        cost = effective_card_energy_cost(card, energy)
        if cost > energy:
            break
        energy -= cost
        used_indices.add(card_index)
        feasible.append(
            TurnPlanAction(
                action="play_card",
                reason=step.reason,
                card_id=step.card_id,
                card=step.card,
                target=step.target,
                option_index=step.option_index,
                card_index=card_index,
                target_index=step.target_index,
            )
        )
    return feasible


def kill_plan_energy_shortfall(
    steps: list[TurnPlanAction],
    state: dict[str, Any],
) -> int:
    """模拟执行计划中的 play_card 后，还差多少能量（斩杀线虚拟药水后的缺口）。"""
    energy = player_energy(state)
    if energy is None:
        energy = 0

    by_index = {card["index"]: card for card in iter_hand_cards(state)}
    used_indices: set[int] = set()
    max_deficit = 0

    for step in steps:
        if step.action == "use_potion":
            from .potion_policy import iter_lethal_energy_potions, potion_energy_gain

            option_index = step.option_index
            if option_index is None:
                continue
            potion = next(
                (
                    p
                    for p in iter_lethal_energy_potions(state)
                    if _optional_int(p.get("index")) == option_index
                ),
                None,
            )
            if potion is None:
                continue
            gain = potion_energy_gain(potion)
            if gain > 0:
                energy += gain
            continue

        if step.action != "play_card":
            continue

        card_index = resolve_card_index(
            card_id=step.card_id,
            card_name=step.card,
            card_index=step.card_index,
            state=state,
            exclude_indices=used_indices,
        )
        if card_index is None or card_index not in by_index:
            break
        card = by_index[card_index]
        if not card["playable"]:
            break
        cost = effective_card_energy_cost(card, energy)
        if cost > energy:
            max_deficit = max(max_deficit, cost - energy)
            break
        energy -= cost
        used_indices.add(card_index)

    return max_deficit


def _filter_feasible_play_steps(
    steps: list[TurnPlanAction],
    state: dict[str, Any],
) -> list[TurnPlanAction]:
    return _filter_feasible_kill_steps(steps, state)


def _pick_remaining_energy_card(
    state: dict[str, Any],
    *,
    by_index: dict[int, dict[str, Any]],
    planned_indices: set[int],
    remaining_energy: int,
) -> dict[str, Any] | None:
    from .card_ref import card_grants_energy, card_energy_gain
    from .turn_order import is_attack_card

    unplayed_attack_min_cost = None
    for card in by_index.values():
        if card["index"] in planned_indices or not card["playable"] or not is_attack_card(card):
            continue
        cost = effective_card_energy_cost(card, remaining_energy)
        if cost > remaining_energy:
            if unplayed_attack_min_cost is None or cost < unplayed_attack_min_cost:
                unplayed_attack_min_cost = cost
    needs_energy_ramp = (
        unplayed_attack_min_cost is not None
        and unplayed_attack_min_cost > remaining_energy
    )

    best: dict[str, Any] | None = None
    best_priority: tuple[int, ...] | None = None

    for card in by_index.values():
        if card["index"] in planned_indices or not card["playable"]:
            continue
        from .combat_policy import should_avoid_self_damage_card

        if should_avoid_self_damage_card(state, card):
            continue
        cost = effective_card_energy_cost(card, remaining_energy)
        if cost > remaining_energy:
            continue
        target_index = None
        if card["requires_target"]:
            target_index = pick_combat_target_heuristic(state)
            valid_targets = card.get("valid_target_indices") or []
            if valid_targets and target_index is not None and target_index not in valid_targets:
                target_index = valid_targets[0]
            if valid_targets and target_index is None:
                target_index = valid_targets[0]
        priority: tuple[int, ...] = card_play_sort_key(card, state)
        if needs_energy_ramp and card_grants_energy(card) and card_energy_gain(card) > 0:
            priority = (0, 0, -card_energy_gain(card), card["index"])
        if best is None or best_priority is None or priority < best_priority:
            best = {"card": card, "target_index": target_index}
            best_priority = priority

    return best


def resolve_plan_step(
    step: TurnPlanAction,
    state: dict[str, Any],
    available_actions: list[dict[str, Any]],
    *,
    exclude_card_indices: set[int] | None = None,
) -> ResolvedStep | None:
    action_name = step.action.strip().lower()
    if action_name in AI_BLOCKED_ACTIONS:
        return None
    expanded_actions = expand_available_actions(state, available_actions)
    legal = [item for item in expanded_actions if extract_action_name(item) == action_name]
    if not legal:
        return None

    card_index = step.card_index
    target_index = step.target_index
    option_index = step.option_index

    if action_name == "play_card":
        card_index = resolve_card_index(
            card_id=step.card_id,
            card_name=step.card,
            card_index=card_index,
            state=state,
            exclude_indices=exclude_card_indices,
        )
        if card_index is None:
            return None
        target_index = target_index if target_index is not None else _parse_target_index(step.target)
        if not _play_card_legal(legal, state, card_index, target_index):
            return None

    elif action_name in {"use_potion", "discard_potion"}:
        option_index = option_index if option_index is not None else card_index
        if option_index is None:
            return None
        target_index = target_index if target_index is not None else _parse_target_index(step.target)
        if not _option_action_legal(legal, option_index, target_index):
            return None

    elif action_name == "end_turn":
        if "end_turn" not in {extract_action_name(item) for item in legal}:
            return None

    else:
        matched = legal[0]
        option_index = option_index if option_index is not None else _optional_int(matched.get("option_index"))
        target_index = target_index if target_index is not None else _optional_int(matched.get("target_index"))

    return ResolvedStep(
        action=action_name,
        card_index=card_index if action_name == "play_card" else None,
        target_index=target_index,
        option_index=option_index if action_name not in {"play_card", "end_turn"} else None,
        reason=step.reason,
        card_id=step.card_id,
        card=step.card,
    )


def resolve_or_substitute_plan_step(
    step: TurnPlanAction,
    state: dict[str, Any],
    available_actions: list[dict[str, Any]],
    *,
    exclude_card_indices: set[int] | None = None,
) -> tuple[ResolvedStep | None, bool]:
    """解析计划步骤；play_card 失败时尝试按当前状态选替代牌。"""
    resolved = resolve_plan_step(
        step,
        state,
        available_actions,
        exclude_card_indices=exclude_card_indices,
    )
    if resolved is not None:
        return resolved, False
    if step.action != "play_card":
        return None, False

    substitute = pick_substitute_play_step(
        state,
        available_actions,
        exclude_card_indices=exclude_card_indices,
        planned_step=step,
    )
    if substitute is None:
        return None, False
    return substitute, True


def pick_substitute_play_step(
    state: dict[str, Any],
    available_actions: list[dict[str, Any]],
    *,
    exclude_card_indices: set[int] | None = None,
    planned_step: TurnPlanAction | None = None,
) -> ResolvedStep | None:
    from .card_ref import EXHAUST_SETUP_CARD_IDS, exhausted_card_this_turn, normalize_card_id

    allowed_ids = _substitute_allowed_card_ids(planned_step, state)
    if allowed_ids is not None and not allowed_ids:
        return None

    hand = iter_hand_cards(state)
    by_index = {card["index"]: card for card in hand}
    energy = player_energy(state)
    excluded = exclude_card_indices or set()

    best: ResolvedStep | None = None
    best_priority: tuple[int, int, int, int] | None = None

    for item in expand_available_actions(state, available_actions):
        if extract_action_name(item) != "play_card":
            continue
        card_index = _optional_int(item.get("card_index"))
        if card_index is None or card_index in excluded or card_index not in by_index:
            continue
        card = by_index[card_index]
        if not card["playable"] or not card_is_affordable(card, energy):
            continue
        card_id = normalize_card_id(card.get("card_id"))
        if allowed_ids is not None and card_id not in allowed_ids:
            continue
        from .combat_policy import should_avoid_self_damage_card

        if should_avoid_self_damage_card(state, card):
            continue

        target_index = _optional_int(item.get("target_index"))
        if target_index is None and card["requires_target"]:
            target_index = pick_combat_target_heuristic(state)
            valid_targets = card.get("valid_target_indices") or []
            if valid_targets and target_index is not None and target_index not in valid_targets:
                target_index = valid_targets[0]
            if valid_targets and target_index is None:
                target_index = valid_targets[0]
        if not validate_play_card(state, card_index, target_index):
            continue

        priority = card_play_sort_key(card, state)
        if best is None or best_priority is None or priority < best_priority:
            best = ResolvedStep(
                action="play_card",
                card_index=card_index,
                target_index=target_index,
                reason="原计划不可行，改用当前可出牌",
                card_id=card.get("card_id"),
                card=card.get("name"),
            )
            best_priority = priority

    return best


def _substitute_allowed_card_ids(
    planned_step: TurnPlanAction | None,
    state: dict[str, Any],
) -> set[str] | None:
    """返回允许替代的 card_id 集合；None 表示任意；空集表示禁止替代。"""
    from .card_ref import EXHAUST_SETUP_CARD_IDS, exhausted_card_this_turn, normalize_card_id

    if planned_step is None:
        return None

    planned_id = normalize_card_id(planned_step.card_id)
    if not planned_id:
        return None

    hand_ids = {
        normalize_card_id(card.get("card_id"))
        for card in iter_hand_cards(state)
    }

    if planned_id in EXHAUST_SETUP_CARD_IDS:
        remaining = hand_ids & EXHAUST_SETUP_CARD_IDS
        if not remaining:
            return set()
        return set(EXHAUST_SETUP_CARD_IDS)

    if planned_id == "EVIL_EYE":
        if not exhausted_card_this_turn(state) and (hand_ids & EXHAUST_SETUP_CARD_IDS):
            return set()
        return {"EVIL_EYE"}

    return None


def _play_card_legal(
    legal_actions: list[dict[str, Any]],
    state: dict[str, Any],
    card_index: int,
    target_index: int | None,
) -> bool:
    matched_in_actions = False
    for item in legal_actions:
        if _optional_int(item.get("card_index")) != card_index:
            continue
        matched_in_actions = True
        requires_target = item.get("requires_target") is True
        if requires_target and target_index is None:
            return False
        valid_targets = item.get("valid_target_indices")
        if isinstance(valid_targets, list) and valid_targets and target_index is not None:
            if target_index not in valid_targets:
                return False
        return True

    if matched_in_actions:
        return False
    return validate_play_card(state, card_index, target_index)


def _option_action_legal(
    legal_actions: list[dict[str, Any]],
    option_index: int,
    target_index: int | None,
) -> bool:
    for item in legal_actions:
        if _optional_int(item.get("option_index")) != option_index:
            continue
        requires_target = item.get("requires_target") is True
        if requires_target and target_index is None:
            return False
        return True
    return False


def _looks_like_card_id(value: str) -> bool:
    text = value.strip()
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]+", text))


def _parse_target_index(target: str | None) -> int | None:
    if target is None or not str(target).strip():
        return None

    text = str(target).strip().lower()
    for pattern in (
        r"enemy_(\d+)",
        r"player_(\d+)",
        r"target_(\d+)",
        r"^(\d+)$",
    ):
        match = re.search(pattern, text)
        if match:
            return int(match.group(1))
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
