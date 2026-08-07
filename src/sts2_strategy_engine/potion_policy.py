from __future__ import annotations

import re
from typing import Any, Literal

from .action_utils import legal_action_names
from .auto_action import AutoAction
from .combat_policy import (
    expected_incoming_damage_after_block,
    is_boss_combat,
    is_elite_combat,
)
from .card_ref import (
    _enemy_by_index,
    _enemy_vulnerable_stacks,
    card_is_affordable,
    iter_hand_cards,
    pick_combat_target_heuristic,
    player_energy,
)
from .combat_loss_tracker import enemy_labels_from_state
from .tuning_store import get_enemy_potion_urgency

PotionPhase = Literal["turn_start", "early_turn", "before_end_turn"]

REGEN_POTION_ID = "REGEN_POTION"
LOST_HP_REGEN_THRESHOLD = 15
LETHAL_POTION_INCOMING_THRESHOLD = 15
BLOCK_POTION_INCOMING_THRESHOLD = 10
ELITE_BLOCK_POTION_INCOMING_THRESHOLD = 12
NORMAL_BLOCK_POTION_INCOMING_THRESHOLD = 18
NORMAL_REGEN_MISSING_HP_THRESHOLD = 25
ELITE_REGEN_MISSING_HP_THRESHOLD = 12
NORMAL_HEAL_MISSING_HP_THRESHOLD = 30

# 肌肉药水：差一点斩杀时在首张攻击牌前使用
STRENGTH_POTION_KILL_GAP_MAX = 14
# 速度药水：格挡仍不够时在首张防御牌前使用
SPEED_POTION_DEFENSE_GAP_MIN = 4

COMBAT_START_BUFF_IDS: frozenset[str] = frozenset({
    "STRENGTH_POTION",
    "DEXTERITY_POTION",
    REGEN_POTION_ID,
    "FOCUS_POTION",
    "FYSH_OIL",
    "FLEX_POTION",
    "SPEED_POTION",
    "MAZALETHS_GIFT",
    "SOLDIERS_STEW",
    "KINGS_COURAGE",
    "LIQUID_BRONZE",
    "HEART_OF_IRON",
    "BLESSING_OF_THE_FORGE",
    "RADIANT_TINCTURE",
    "STABLE_SERUM",
    "GIGANTIFICATION_POTION",
})

EARLY_TURN_POTION_IDS: frozenset[str] = frozenset({
    "ATTACK_POTION",
    "SKILL_POTION",
    "POWER_POTION",
    "COLORLESS_POTION",
    "ENERGY_POTION",
    "SWIFT_POTION",
    "CURE_ALL",
    "DUPLICATOR",
    "DISTILLED_CHAOS",
    "SNECKO_OIL",
    "OROBIC_ACID",
    "COSMIC_CONCOCTION",
    "CUNNING_POTION",
    "GAMBLERS_BREW",
    "CLARITY",
    "BOTTLED_POTENTIAL",
    "LIQUID_MEMORIES",
    "TOUCH_OF_INSANITY",
    "DROLET_OF_PRECOGNITION",
    "GLOWWATER_POTION",
    "ASHWATER",
    "ENTROPIC_BREW",
})

OFFENSIVE_POTION_IDS: frozenset[str] = frozenset({
    "FIRE_POTION",
    "EXPLOSIVE_AMPOULE",
    "EXPLOSIVE_POTION",
    "POISON_POTION",
    "WEAK_POTION",
    "VULNERABLE_POTION",
    "POTION_OF_BINDING",
    "POTION_OF_DOOM",
    "POTION_SHAPED_ROCK",
    "POWDERED_DEMISE",
})

HEAL_POTION_IDS: frozenset[str] = frozenset({
    "BLOOD_POTION",
    "FRUIT_JUICE",
    "CURE_ALL",
})

# 敌人用药紧迫度由 config/auto_tuning.json 每 10 局自动更新

BLOCK_POTION_IDS: frozenset[str] = frozenset({
    "BLOCK_POTION",
    "SHIP_IN_A_BOTTLE",
    "GUARDIAN_POTION",
})

DEFENSE_POTION_IDS: frozenset[str] = frozenset({
    *BLOCK_POTION_IDS,
    "SHACKLING_POTION",
    "WEAK_POTION",
    "FEAR_POTION",
    "BEETLE_JUICE",
    "GHOST_IN_A_JAR",
    "FORTIFIER",
    "LUCKY_TONIC",
})

SKIP_AUTO_USE_IDS: frozenset[str] = frozenset({
    "FAIRY_IN_A_BOTTLE",
    "FOUL_POTION",
})

# 常见伤害数值兜底（描述解析失败时）
_POTION_DAMAGE_ESTIMATE: dict[str, int] = {
    "FIRE_POTION": 20,
    "EXPLOSIVE_AMPOULE": 10,
    "EXPLOSIVE_POTION": 10,
    "POTION_SHAPED_ROCK": 15,
    "POTION_OF_DOOM": 33,
}


def is_potion_bar_full(state: dict[str, Any]) -> bool:
    potions = _occupied_potions(state)
    if not potions:
        return False
    slots = (state.get("run") or {}).get("potions") or []
    slot_count = len([slot for slot in slots if isinstance(slot, dict)])
    if slot_count <= 0:
        return False
    return len(potions) >= slot_count


def has_usable_potion(state: dict[str, Any], actions: list[Any] | None = None) -> bool:
    names = legal_action_names(actions or [])
    if "use_potion" in names:
        return True
    return any(potion.get("can_use") is True for potion in _occupied_potions(state))


def should_allow_discard_potion(
    state: dict[str, Any],
    actions: list[Any] | None = None,
) -> bool:
    """仅奖励界面药水栏已满、且没有更该先用的药水时，才允许 discard_potion。"""
    names = legal_action_names(actions or [])
    if "discard_potion" not in names:
        return False

    screen = str(state.get("screen", ""))
    if screen in {"COMBAT", "MAP", "CARD_SELECTION", "SHOP", "REST", "EVENT", "CHEST", "MAIN_MENU"}:
        return False

    if has_usable_potion(state, actions):
        return False

    if not is_potion_bar_full(state):
        return False

    if screen == "REWARD":
        return bool(names & {"claim_reward", "resolve_rewards", "collect_rewards_and_proceed"})

    return False


def try_auto_use_potion(
    state: dict[str, Any],
    actions: list[dict[str, Any]],
    *,
    phase: PotionPhase,
) -> AutoAction | None:
    """该用药时用 use_potion，绝不 discard_potion。"""
    if str(state.get("screen", "")) != "COMBAT":
        return None

    names = legal_action_names(actions)
    if "use_potion" not in names:
        return None

    if phase == "turn_start":
        if not names & {"play_card", "end_turn"}:
            return None
        if not _is_combat_turn_start(state):
            return None

    if phase == "early_turn":
        if "play_card" not in names:
            return None
        if not _is_early_in_turn(state):
            return None

    if phase == "before_end_turn":
        if "end_turn" not in names:
            return None

    pick = _find_potion_to_use(state, phase=phase)
    if pick is None:
        return None

    index = _optional_int(pick.get("index"))
    if index is None:
        return None

    target_index = _optional_int(pick.get("target_index"))
    potion = _potion_by_index(state, index)
    if potion is not None and potion_requires_target(potion) and target_index is None:
        return None

    return AutoAction(
        action="use_potion",
        option_index=index,
        target_index=target_index,
        reason=str(pick.get("reason") or "自动使用药水"),
    )


def try_auto_use_potion_before_play_card(
    state: dict[str, Any],
    actions: list[dict[str, Any]],
    *,
    card_id: str | None = None,
    card_index: int | None = None,
) -> AutoAction | None:
    """打出攻击/防御牌前：肌肉药水补斩杀缺口，速度药水补格挡缺口。"""
    if str(state.get("screen", "")) != "COMBAT":
        return None
    if "use_potion" not in legal_action_names(actions):
        return None
    if "play_card" not in legal_action_names(actions):
        return None

    card = _hand_card_for_play(state, card_id=card_id, card_index=card_index)
    if card is None:
        return None

    pick = _pick_before_play_card_potion(state, _usable_potions(state), card=card)
    if pick is None:
        return None

    index = _optional_int(pick.get("index"))
    if index is None:
        return None

    target_index = _optional_int(pick.get("target_index"))
    potion = _potion_by_index(state, index)
    if potion is not None and potion_requires_target(potion) and target_index is None:
        return None

    return AutoAction(
        action="use_potion",
        option_index=index,
        target_index=target_index,
        reason=str(pick.get("reason") or "出牌前自动使用药水"),
    )


def try_auto_discard_potion_for_reward(
    state: dict[str, Any],
    actions: list[dict[str, Any]],
) -> AutoAction | None:
    """奖励界面栏满：丢弃最低保留价值药水以腾位，不丢仍该保留的再生/治疗药。"""
    if not should_allow_discard_potion(state, actions):
        return None

    index = pick_potion_discard_index(state)
    if index is None:
        return None

    return AutoAction(
        action="discard_potion",
        option_index=index,
        reason="药水栏已满，丢弃最低价值药水以领取奖励（非战斗丢药）",
    )


def pick_potion_discard_index(state: dict[str, Any]) -> int | None:
    candidates: list[tuple[tuple[int, int], int]] = []
    missing_hp = _missing_hp(state)

    for potion in _occupied_potions(state):
        if potion.get("can_discard") is not True:
            continue
        index = _optional_int(potion.get("index"))
        if index is None:
            continue
        candidates.append((_potion_discard_sort_key(potion, missing_hp=missing_hp), index))

    if not candidates:
        return None

    candidates.sort()
    return candidates[0][1]


def _find_potion_to_use(state: dict[str, Any], *, phase: PotionPhase) -> dict[str, Any] | None:
    missing_hp = _missing_hp(state)
    potions = [p for p in _usable_potions(state) if _potion_id(p) not in SKIP_AUTO_USE_IDS]
    if not potions:
        return None

    if phase == "turn_start":
        return _pick_turn_start_potion(state, potions, missing_hp=missing_hp)

    if phase == "early_turn":
        return _pick_early_turn_potion(state, potions)

    if phase == "before_end_turn":
        return _pick_before_end_turn_potion(state, potions, missing_hp=missing_hp)

    return None


def _pick_turn_start_potion(
    state: dict[str, Any],
    potions: list[dict[str, Any]],
    *,
    missing_hp: int | None,
) -> dict[str, Any] | None:
    """战斗回合开始：Boss/精英才积极用增益药；普通战尽量留存药水。"""
    boss = is_boss_combat(state)
    elite = is_elite_combat(state)

    if not boss and not elite:
        regen_threshold = max(
            10,
            NORMAL_REGEN_MISSING_HP_THRESHOLD - _encounter_potion_urgency_bonus(state) * 2,
        )
        if missing_hp is not None and missing_hp >= regen_threshold:
            for potion in potions:
                if _is_regen_potion(potion):
                    return _potion_pick(
                        potion,
                        state,
                        reason=f"普通战失血较多（{missing_hp}），使用再生药水",
                    )
        return None

    if elite and not boss:
        priority_checks: tuple[tuple[Any, str], ...] = (
            (
                lambda p: _is_regen_potion(p) and (missing_hp or 0) >= ELITE_REGEN_MISSING_HP_THRESHOLD,
                "精英战开局自动使用再生药水",
            ),
        )
        for predicate, reason in priority_checks:
            for potion in potions:
                if not predicate(potion):
                    continue
                return _potion_pick(potion, state, reason=reason)
        return None

    priority_checks: tuple[tuple[Any, str], ...] = (
        (
            lambda p: _is_regen_potion(p) and (missing_hp or 0) >= LOST_HP_REGEN_THRESHOLD,
            "Boss 战开局自动使用再生药水",
        ),
        (
            lambda p: _is_combat_start_buff(p)
            and not _is_muscle_strength_potion(p)
            and not _is_speed_potion(p),
            "Boss 战开局自动使用增益药水",
        ),
    )

    for predicate, reason in priority_checks:
        for potion in potions:
            if not predicate(potion):
                continue
            return _potion_pick(potion, state, reason=reason)
    return None


def _pick_early_turn_potion(
    state: dict[str, Any],
    potions: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """回合初：致死威胁优先速度/格挡药；Boss/精英缺能量时用功能药。"""
    lethal_pick = _pick_lethal_defense_potion(state, potions)
    if lethal_pick is not None:
        return lethal_pick

    if not is_boss_combat(state) and not is_elite_combat(state):
        return None

    if is_boss_combat(state) and any(_is_combat_start_buff(p) for p in potions):
        return None

    energy = _player_energy(state)
    if is_elite_combat(state) and not is_boss_combat(state):
        if energy not in (0, 1):
            return None
        if energy == 1 and _can_play_cards(state):
            return None

    for potion in potions:
        if not _is_early_turn_potion(potion):
            continue
        potion_id = _potion_id(potion)
        if potion_id == "ENERGY_POTION" and energy is not None and energy >= 2:
            continue
        if potion_id in {"ATTACK_POTION", "SKILL_POTION", "POWER_POTION", "COLORLESS_POTION"}:
            if energy == 0:
                return _potion_pick(potion, state, reason="Boss/精英回合初使用卡牌药水补充出牌")
            if energy is not None and energy <= 1 and not _can_play_cards(state):
                return _potion_pick(potion, state, reason="Boss/精英回合初使用卡牌药水补充出牌")
        if potion_id in {"SWIFT_POTION", "CURE_ALL", "SNECKO_OIL", "BOTTLED_POTENTIAL"}:
            if is_boss_combat(state) or energy == 0:
                return _potion_pick(potion, state, reason="Boss/精英回合初使用抽牌/功能药水")
        if potion_id == "ENERGY_POTION" and energy is not None and energy <= 1:
            if is_boss_combat(state) or not _can_play_cards(state):
                return _potion_pick(potion, state, reason="Boss/精英回合初使用能量药水")
        if potion_id == "DUPLICATOR" and _hand_has_attacks(state) and is_boss_combat(state):
            return _potion_pick(potion, state, reason="Boss 战回合初使用复制药水配合攻击")
        if potion_id == "GIGANTIFICATION_POTION" and _hand_has_attacks(state) and is_boss_combat(state):
            return _potion_pick(potion, state, reason="Boss 战回合初使用巨大化药水配合攻击")
    return None


def _pick_before_end_turn_potion(
    state: dict[str, Any],
    potions: list[dict[str, Any]],
    *,
    missing_hp: int | None,
) -> dict[str, Any] | None:
    """出牌后、end_turn 前：致死优先格挡药，再斩杀/治疗。"""
    if _should_use_block_potion(state):
        block_potions = [p for p in potions if _is_block_potion(p)]
        if block_potions:
            incoming = expected_incoming_damage_after_block(state)
            threshold = _block_potion_incoming_threshold(state)
            return _potion_pick(
                block_potions[0],
                state,
                reason=f"预计本回合受伤 {incoming} 点（>{threshold}），自动使用格挡药水",
            )

    if _combat_needs_potion_defense(state):
        for potion in potions:
            if _is_defense_potion(potion) and not _is_block_potion(potion):
                return _potion_pick(potion, state, reason="结束回合前存在致死风险，自动使用防御类药水")

    lethal_no_block = _combat_will_kill_player(state) and not _hand_has_playable_block(state)
    if not lethal_no_block:
        kill = _pick_offensive_kill_potion(state, potions)
        if kill is not None:
            return kill

    heal_threshold = (
        20
        if is_boss_combat(state) or is_elite_combat(state)
        else NORMAL_HEAL_MISSING_HP_THRESHOLD
    )
    if missing_hp is not None and missing_hp >= heal_threshold:
        for potion in potions:
            if _is_heal_potion(potion):
                return _potion_pick(
                    potion,
                    state,
                    reason=f"结束回合前血量损失较多（{missing_hp}），自动使用治疗药水",
                )

    if _can_play_cards(state):
        return None

    if not lethal_no_block and (is_boss_combat(state) or is_elite_combat(state)):
        return _pick_offensive_kill_potion(state, potions, allow_chip=True)

    return None


def _pick_lethal_defense_potion(
    state: dict[str, Any],
    potions: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """预计致死且格挡不足：无防御牌时也先喝速度/格挡药，不要先打攻击。"""
    if not _enemy_has_attack_intent(state):
        return None
    incoming = expected_incoming_damage_after_block(state)
    if not _combat_will_kill_player(state) and incoming < LETHAL_POTION_INCOMING_THRESHOLD:
        return None

    usable = [p for p in potions if _potion_id(p) not in SKIP_AUTO_USE_IDS]
    if not usable:
        return None

    has_block = _hand_has_playable_block(state)
    if has_block and _should_use_speed_before_block(state):
        for potion in usable:
            if _is_speed_potion(potion):
                return _potion_pick(
                    potion,
                    state,
                    reason=f"预计受伤 {incoming} 点，打出格挡牌前使用速度药水",
                )

    if not has_block:
        for potion in usable:
            if _is_speed_potion(potion):
                return _potion_pick(
                    potion,
                    state,
                    reason=f"手牌无防御牌且预计受伤 {incoming} 点，使用速度药水",
                )
        if _should_use_block_potion(state):
            block_potions = [p for p in usable if _is_block_potion(p)]
            if block_potions:
                return _potion_pick(
                    block_potions[0],
                    state,
                    reason=f"手牌无防御牌且预计受伤 {incoming} 点，使用格挡药水",
                )
    return None


def _pick_before_play_card_potion(
    state: dict[str, Any],
    potions: list[dict[str, Any]],
    *,
    card: dict[str, Any],
) -> dict[str, Any] | None:
    from .turn_order import is_attack_card, is_block_card

    usable = [p for p in potions if _potion_id(p) not in SKIP_AUTO_USE_IDS]
    if not usable:
        return None

    if is_block_card(card) and _should_use_speed_before_block(state):
        for potion in usable:
            if not _is_speed_potion(potion):
                continue
            incoming = expected_incoming_damage_after_block(state)
            return _potion_pick(
                potion,
                state,
                reason=f"防御不够（预计仍受伤 {incoming} 点），打出格挡牌前使用速度药水",
            )

    if is_attack_card(card):
        if _combat_will_kill_player(state) and not _hand_has_playable_block(state):
            return None
        if not _should_use_strength_before_attack(state):
            return None
        gap = _missing_damage_to_kill(state)
        for potion in usable:
            if not _is_muscle_strength_potion(potion):
                continue
            gap_text = f"{gap} 点" if gap is not None else "少量"
            return _potion_pick(
                potion,
                state,
                reason=f"差一点伤害无法斩杀（差 {gap_text}），打出攻击牌前使用肌肉药水",
            )

    return None


def _pick_offensive_kill_potion(
    state: dict[str, Any],
    potions: list[dict[str, Any]],
    *,
    allow_chip: bool = False,
) -> dict[str, Any] | None:
    enemies = _living_enemies(state)
    if not enemies:
        return None

    best: dict[str, Any] | None = None
    best_score = -1

    for potion in potions:
        if not _is_offensive_potion(potion):
            continue
        damage = _estimate_potion_damage(potion)
        if damage is not None and damage > 0:
            for enemy in enemies:
                enemy_idx = _optional_int(enemy.get("index"))
                if enemy_idx is None:
                    continue
                hp = _effective_hp(enemy)
                if hp <= 0:
                    continue
                if hp <= damage:
                    score = 100 + damage
                elif allow_chip and hp <= damage * 2:
                    score = 40 + damage
                else:
                    continue
                target = _pick_potion_target(
                    potion,
                    state,
                    preferred_enemy_index=enemy_idx,
                )
                if target is None and potion_requires_target(potion):
                    continue
                if score > best_score:
                    best_score = score
                    name = str(potion.get("name") or _potion_id(potion))
                    best = _potion_pick(
                        potion,
                        state,
                        target_index=target,
                        reason=f"用药完成斩杀/补刀：{name}（约{damage}伤）",
                    )
            continue

        if _is_debuff_potion(potion) and _enemy_has_attack_intent(state):
            if not is_boss_combat(state) and not is_elite_combat(state):
                continue
            target = _pick_potion_target(potion, state)
            if target is None and potion_requires_target(potion):
                continue
            score = 35
            if _is_vulnerable_potion(potion):
                target_enemy = _enemy_by_index(state, target) if target is not None else None
                if target_enemy is not None and _enemy_vulnerable_stacks(target_enemy) > 0:
                    score = 8
            if score > best_score:
                best_score = score
                name = str(potion.get("name") or _potion_id(potion))
                best = _potion_pick(
                    potion,
                    state,
                    target_index=target,
                    reason=f"结束回合前对威胁敌人使用减益药水：{name}",
                )

    return best


def _potion_pick(
    potion: dict[str, Any],
    state: dict[str, Any],
    *,
    reason: str,
    target_index: int | None = None,
) -> dict[str, Any]:
    if target_index is None:
        target_index = _pick_potion_target(potion, state)
    return {
        "index": potion.get("index"),
        "target_index": target_index,
        "reason": reason,
    }


def potion_requires_target(potion: dict[str, Any]) -> bool:
    """攻击/减益药水需选敌；模组 state 未必标 requires_target。"""
    if potion.get("requires_target") is True:
        return True
    return _is_offensive_potion(potion) or _is_debuff_potion(potion)


def _pick_potion_target(
    potion: dict[str, Any],
    state: dict[str, Any],
    *,
    preferred_enemy_index: int | None = None,
) -> int | None:
    if not potion_requires_target(potion):
        return None

    valid = [
        idx for idx in (_optional_int(v) for v in (potion.get("valid_target_indices") or []))
        if idx is not None
    ]

    if preferred_enemy_index is not None:
        if not valid or preferred_enemy_index in valid:
            return preferred_enemy_index

    if not valid:
        if preferred_enemy_index is not None:
            return preferred_enemy_index
        return pick_combat_target_heuristic(state)

    if len(valid) == 1:
        return valid[0]

    if _is_offensive_potion(potion):
        enemies = {_optional_int(e.get("index")): e for e in _living_enemies(state)}
        best_idx = None
        best_hp = None
        for idx in valid:
            enemy = enemies.get(idx)
            if enemy is None:
                continue
            hp = _effective_hp(enemy)
            if best_hp is None or hp < best_hp:
                best_hp = hp
                best_idx = idx
        if best_idx is not None:
            return best_idx

    return valid[0]


def _potion_by_index(state: dict[str, Any], option_index: int) -> dict[str, Any] | None:
    for potion in _occupied_potions(state):
        if _optional_int(potion.get("index")) == option_index:
            return potion
    return None


def verify_potion_action_applied(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    option_index: int,
) -> bool:
    """用药后槽位清空、换瓶或 can_use 变 False 视为成功。"""
    before_potion = _potion_by_index(before, option_index)
    if before_potion is None:
        return False
    after_potion = _potion_by_index(after, option_index)
    if after_potion is None or after_potion.get("occupied") is False:
        return True
    if _potion_id(before_potion) != _potion_id(after_potion):
        return True
    if before_potion.get("can_use") is True and after_potion.get("can_use") is not True:
        return True
    return False


def _potion_discard_sort_key(potion: dict[str, Any], *, missing_hp: int | None) -> tuple[int, int]:
    """排序越小越优先丢弃。"""
    potion_id = _potion_id(potion)
    rarity = str(potion.get("rarity") or "").lower()
    rarity_rank = {"common": 0, "uncommon": 1, "rare": 2}.get(rarity, 1)
    index = _optional_int(potion.get("index")) or 0

    if _is_regen_potion(potion) and missing_hp is not None and missing_hp > LOST_HP_REGEN_THRESHOLD:
        return (99, index)
    if _is_heal_potion(potion) and missing_hp is not None and missing_hp >= 20:
        return (90, index)
    if _is_combat_start_buff(potion):
        return (80, index)
    if _is_block_potion(potion):
        return (40, index)
    if potion_id in OFFENSIVE_POTION_IDS:
        return (10, index)
    if potion_id in EARLY_TURN_POTION_IDS:
        return (20, index)
    return (rarity_rank, -index)


def _combat_needs_potion_defense(state: dict[str, Any]) -> bool:
    if _combat_will_kill_player(state):
        return True
    lethal_risks = (state.get("combat") or {}).get("lethal_risks") or []
    if not isinstance(lethal_risks, list):
        return False
    for risk in lethal_risks:
        if not isinstance(risk, dict):
            continue
        if risk.get("will_kill_player") is True:
            return True
        incoming = _optional_int(risk.get("incoming_damage")) or _optional_int(risk.get("damage_after_block"))
        if incoming is not None and incoming >= LETHAL_POTION_INCOMING_THRESHOLD:
            return True
    return False


def _encounter_potion_urgency_bonus(state: dict[str, Any]) -> int:
    bonus = 0
    urgency = get_enemy_potion_urgency()
    for label in enemy_labels_from_state(state):
        for key, value in urgency.items():
            if key in label:
                bonus = max(bonus, value)
    return bonus


def _block_potion_incoming_threshold(state: dict[str, Any]) -> int:
    if is_boss_combat(state):
        base = BLOCK_POTION_INCOMING_THRESHOLD
    elif is_elite_combat(state):
        base = ELITE_BLOCK_POTION_INCOMING_THRESHOLD
    else:
        base = NORMAL_BLOCK_POTION_INCOMING_THRESHOLD
    return max(5, base - _encounter_potion_urgency_bonus(state))


def _should_use_block_potion(state: dict[str, Any]) -> bool:
    if _combat_will_kill_player(state):
        return True
    return expected_incoming_damage_after_block(state) > _block_potion_incoming_threshold(state)


def _combat_will_kill_player(state: dict[str, Any]) -> bool:
    combat = state.get("combat") or {}
    if combat.get("end_turn_will_kill_player") is True:
        return True
    for risk in combat.get("lethal_risks") or []:
        if isinstance(risk, dict) and risk.get("will_kill_player") is True:
            return True
    return False


def _is_combat_turn_start(state: dict[str, Any]) -> bool:
    if not _is_early_in_turn(state):
        return False
    if is_boss_combat(state) or is_elite_combat(state):
        return True
    turn = _combat_turn_number(state)
    return turn is None or turn <= 1


def _is_early_in_turn(state: dict[str, Any]) -> bool:
    combat = state.get("combat") or {}
    player = combat.get("player") or {}
    cards_played = _optional_int(player.get("cards_played_this_turn"))
    return cards_played in (None, 0)


def _combat_turn_number(state: dict[str, Any]) -> int | None:
    turn = _optional_int(state.get("turn"))
    if turn is not None:
        return turn
    combat = state.get("combat") or {}
    return _optional_int(combat.get("turn"))


def _can_play_cards(state: dict[str, Any]) -> bool:
    energy = player_energy(state)
    if energy is None:
        return True
    for card in iter_hand_cards(state):
        if card.get("playable") is True and card_is_affordable(card, energy):
            return True
    return False


def _hand_has_attacks(state: dict[str, Any]) -> bool:
    for card in (state.get("combat") or {}).get("hand") or []:
        if not isinstance(card, dict):
            continue
        if str(card.get("card_type") or "").lower() == "attack":
            return True
        card_id = str(card.get("card_id") or "").upper()
        if "STRIKE" in card_id or card_id.endswith("_ATTACK"):
            return True
    return False


def _should_use_dexterity(state: dict[str, Any]) -> bool:
    if _enemy_has_attack_intent(state):
        return True
    for card in (state.get("combat") or {}).get("hand") or []:
        if not isinstance(card, dict):
            continue
        rules = str(card.get("rules_text") or card.get("resolved_rules_text") or "").lower()
        if "block" in rules or "格挡" in rules:
            return True
    return False


def _enemy_has_attack_intent(state: dict[str, Any]) -> bool:
    for enemy in (state.get("combat") or {}).get("enemies") or []:
        if isinstance(enemy, dict) and enemy.get("has_attack_intent") is True:
            return True
    return False


def _player_energy(state: dict[str, Any]) -> int | None:
    player = (state.get("combat") or {}).get("player") or {}
    return _optional_int(player.get("energy"))


def _living_enemies(state: dict[str, Any]) -> list[dict[str, Any]]:
    enemies: list[dict[str, Any]] = []
    for enemy in (state.get("combat") or {}).get("enemies") or []:
        if not isinstance(enemy, dict):
            continue
        if enemy.get("is_hittable") is False:
            continue
        if (_optional_int(enemy.get("current_hp")) or 0) > 0:
            enemies.append(enemy)
    return enemies


def _effective_hp(enemy: dict[str, Any]) -> int:
    hp = _optional_int(enemy.get("current_hp")) or 0
    block = _optional_int(enemy.get("block")) or 0
    return max(0, hp + block)


def _estimate_potion_damage(potion: dict[str, Any]) -> int | None:
    potion_id = _potion_id(potion)
    if potion_id in _POTION_DAMAGE_ESTIMATE:
        return _POTION_DAMAGE_ESTIMATE[potion_id]

    text = _potion_text(potion)
    match = re.search(r"deal\s+(\d+)\s+damage|造成\s*(\d+)\s*点?伤害", text, flags=re.IGNORECASE)
    if match:
        return _optional_int(match.group(1) or match.group(2))
    match = re.search(r"(\d+)\s*(?:damage|点伤害|伤害)", text, flags=re.IGNORECASE)
    if match:
        return _optional_int(match.group(1))
    return None


def _is_combat_start_buff(potion: dict[str, Any]) -> bool:
    if _potion_id(potion) in COMBAT_START_BUFF_IDS:
        return True
    text = _potion_text(potion)
    return bool(
        re.search(
            r"strength|dexterity|regen|focus|ritual|thorns|plating|replay|upgrade.*hand",
            text,
            flags=re.IGNORECASE,
        )
        or any(token in text for token in ("力量", "敏捷", "再生", "聚焦", "仪式", "荆棘", "升级"))
    )


def _is_early_turn_potion(potion: dict[str, Any]) -> bool:
    if _potion_id(potion) in EARLY_TURN_POTION_IDS:
        return True
    text = _potion_text(potion)
    return bool(
        re.search(r"draw|choose.*card|add.*hand|gain.*energy|抽.*牌|能量", text, flags=re.IGNORECASE)
    )


def _is_offensive_potion(potion: dict[str, Any]) -> bool:
    if _potion_id(potion) in OFFENSIVE_POTION_IDS:
        return True
    text = _potion_text(potion)
    return bool(re.search(r"deal\s+\d+\s+damage|造成.*伤害|apply.*vulnerable|apply.*weak|易伤|虚弱", text, flags=re.IGNORECASE))


def _is_debuff_potion(potion: dict[str, Any]) -> bool:
    potion_id = _potion_id(potion)
    if potion_id in {"WEAK_POTION", "VULNERABLE_POTION", "POTION_OF_BINDING", "SHACKLING_POTION"}:
        return True
    text = _potion_text(potion)
    return any(token in text for token in ("weak", "vulnerable", "虚弱", "易伤"))


def _is_vulnerable_potion(potion: dict[str, Any]) -> bool:
    potion_id = _potion_id(potion)
    if potion_id == "VULNERABLE_POTION":
        return True
    text = _potion_text(potion)
    return "vulnerable" in text or "易伤" in text


def _is_strength_potion(potion: dict[str, Any]) -> bool:
    potion_id = _potion_id(potion)
    if potion_id in {"STRENGTH_POTION", "FLEX_POTION"}:
        return True
    text = _potion_text(potion)
    return "strength" in text or "力量" in text


def _is_muscle_strength_potion(potion: dict[str, Any]) -> bool:
    """肌肉药水（力量药水）：出牌前补伤害，不在回合开局自动喝。"""
    potion_id = _potion_id(potion)
    if potion_id == "STRENGTH_POTION":
        return True
    text = _potion_text(potion)
    return "肌肉" in text


def _is_speed_potion(potion: dict[str, Any]) -> bool:
    """速度药水：出牌前补格挡，不在回合开局自动喝。"""
    potion_id = _potion_id(potion)
    if potion_id == "SPEED_POTION":
        return True
    text = _potion_text(potion)
    return "速度" in text


def _is_dexterity_potion(potion: dict[str, Any]) -> bool:
    potion_id = _potion_id(potion)
    if potion_id == "DEXTERITY_POTION":
        return True
    text = _potion_text(potion)
    return "dexterity" in text or "敏捷" in text


def _hand_card_for_play(
    state: dict[str, Any],
    *,
    card_id: str | None = None,
    card_index: int | None = None,
) -> dict[str, Any] | None:
    from .card_ref import normalize_card_id

    if card_index is not None:
        for card in iter_hand_cards(state):
            if card.get("index") == card_index:
                return card
    if card_id:
        target_id = normalize_card_id(card_id)
        for card in iter_hand_cards(state):
            if normalize_card_id(card.get("card_id")) == target_id:
                return card
    return None


def _attacks_played_this_turn(state: dict[str, Any]) -> int:
    player = (state.get("combat") or {}).get("player") or {}
    return _optional_int(player.get("attacks_played_this_turn")) or 0


def _missing_damage_to_kill(state: dict[str, Any]) -> int | None:
    from .lethal_sim import build_lethal_analysis

    analysis = build_lethal_analysis(state)
    best_gap: int | None = None

    for line in analysis.get("kill_lines") or []:
        if not isinstance(line, dict) or line.get("can_kill"):
            continue
        effective_hp = _optional_int(line.get("effective_hp")) or 0
        max_damage = (
            _optional_int(line.get("estimated_max_damage"))
            or _optional_int(line.get("max_damage"))
            or 0
        )
        if effective_hp <= 0:
            continue
        gap = effective_hp - max_damage
        if gap > 0 and (best_gap is None or gap < best_gap):
            best_gap = gap

    recommended = analysis.get("recommended_kill_line")
    if isinstance(recommended, dict) and not recommended.get("can_kill"):
        effective_hp = _optional_int(recommended.get("effective_hp")) or 0
        max_damage = (
            _optional_int(recommended.get("estimated_max_damage"))
            or _optional_int(recommended.get("max_damage"))
            or 0
        )
        if effective_hp > max_damage:
            gap = effective_hp - max_damage
            if best_gap is None or gap < best_gap:
                best_gap = gap

    return best_gap


def _should_use_strength_before_attack(state: dict[str, Any]) -> bool:
    from .combat_policy import can_kill_any_enemy_this_turn

    if _combat_will_kill_player(state):
        return False
    if not _hand_has_attacks(state):
        return False
    if can_kill_any_enemy_this_turn(state):
        return False
    if _attacks_played_this_turn(state) > 0:
        return False
    gap = _missing_damage_to_kill(state)
    if gap is None or gap <= 0:
        return False
    return gap <= STRENGTH_POTION_KILL_GAP_MAX


def _should_use_speed_before_block(state: dict[str, Any]) -> bool:
    if not _enemy_has_attack_intent(state):
        return False
    incoming = expected_incoming_damage_after_block(state)
    threshold = max(
        SPEED_POTION_DEFENSE_GAP_MIN,
        _block_potion_incoming_threshold(state) - 6,
    )
    return incoming >= threshold


def _hand_has_playable_block(state: dict[str, Any]) -> bool:
    from .combat_policy import should_avoid_self_damage_card
    from .turn_order import is_block_card

    energy = player_energy(state)
    for card in iter_hand_cards(state):
        if card.get("playable") is not True:
            continue
        if not is_block_card(card):
            continue
        if should_avoid_self_damage_card(state, card):
            continue
        if not card_is_affordable(card, energy):
            continue
        return True
    return False


def _missing_hp(state: dict[str, Any]) -> int | None:
    combat = state.get("combat") or {}
    player = combat.get("player") or {}
    current = _optional_int(player.get("current_hp"))
    maximum = _optional_int(player.get("max_hp"))
    if current is None or maximum is None:
        run = state.get("run") or {}
        current = _optional_int(run.get("current_hp"))
        maximum = _optional_int(run.get("max_hp"))
    if current is None or maximum is None:
        return None
    return max(0, maximum - current)


def _usable_potions(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in _occupied_potions(state) if p.get("can_use") is True]


def iter_lethal_energy_potions(state: dict[str, Any]) -> list[dict[str, Any]]:
    """斩杀验算可用的能量药水（战斗中使用后获能以便多打牌）。"""
    potions: list[dict[str, Any]] = []
    for potion in _usable_potions(state):
        if not _is_lethal_energy_potion(potion):
            continue
        if _optional_int(potion.get("index")) is None:
            continue
        potions.append(potion)
    return potions


def try_auto_lethal_energy_potion_for_kill_plan(
    state: dict[str, Any],
    actions: list[dict[str, Any]],
    *,
    energy_needed: int = 1,
) -> AutoAction | None:
    """斩杀线：缺能量且可用 use_potion 时自动喝能量药。"""
    if str(state.get("screen", "")) != "COMBAT":
        return None
    if "use_potion" not in legal_action_names(actions):
        return None
    if energy_needed <= 0:
        return None

    best: dict[str, Any] | None = None
    best_gain = 0
    for potion in iter_lethal_energy_potions(state):
        gain = potion_energy_gain(potion)
        if gain <= 0:
            continue
        if gain > best_gain:
            best_gain = gain
            best = potion

    if best is None:
        return None

    index = _optional_int(best.get("index"))
    if index is None:
        return None

    return AutoAction(
        action="use_potion",
        option_index=index,
        reason=f"斩杀线：自动使用能量药水（计划缺 {energy_needed} 能量）",
    )


def potion_energy_gain(potion: dict[str, Any]) -> int:
    potion_id = _potion_id(potion)
    if potion_id == "ENERGY_POTION":
        return 2

    text = _potion_text(potion)
    match = re.search(
        r"gain\s+(\d+)\s+energy|gain\s*\[energy:(\d+)\]|获得\s*(\d+)\s*点?\s*能量",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        return _optional_int(match.group(1) or match.group(2) or match.group(3)) or 0
    if "energy" in text or "能量" in text:
        return 2
    return 0


def _is_lethal_energy_potion(potion: dict[str, Any]) -> bool:
    if _potion_id(potion) == "ENERGY_POTION":
        return True
    if _is_offensive_potion(potion) or _is_heal_potion(potion) or _is_block_potion(potion):
        return False
    return potion_energy_gain(potion) > 0


def _occupied_potions(state: dict[str, Any]) -> list[dict[str, Any]]:
    potions = (state.get("run") or {}).get("potions") or []
    occupied: list[dict[str, Any]] = []
    for potion in potions:
        if not isinstance(potion, dict):
            continue
        if potion.get("occupied") is False:
            continue
        if potion.get("potion_id") or potion.get("name"):
            occupied.append(potion)
            continue
        if potion.get("occupied") is True:
            occupied.append(potion)
    return occupied


def _potion_id(potion: dict[str, Any]) -> str:
    return str(potion.get("potion_id") or "").upper()


def _is_regen_potion(potion: dict[str, Any]) -> bool:
    if _potion_id(potion) == REGEN_POTION_ID:
        return True
    name = str(potion.get("name") or "").lower()
    return "regen" in name or "再生" in name


def _is_heal_potion(potion: dict[str, Any]) -> bool:
    if _potion_id(potion) in HEAL_POTION_IDS:
        return True
    text = _potion_text(potion)
    return bool(re.search(r"heal|治疗|回血|恢复", text, flags=re.IGNORECASE))


def _is_block_potion(potion: dict[str, Any]) -> bool:
    if _potion_id(potion) in BLOCK_POTION_IDS:
        return True
    text = _potion_text(potion)
    return "block" in text or "格挡" in text


def _is_defense_potion(potion: dict[str, Any]) -> bool:
    if _potion_id(potion) in DEFENSE_POTION_IDS:
        return True
    text = _potion_text(potion)
    return any(token in text for token in ("weak", "虚弱", "shackling", "intangible", "无形", "buffer", "缓冲"))


def _potion_text(potion: dict[str, Any]) -> str:
    return str(
        potion.get("description")
        or potion.get("line")
        or potion.get("name")
        or ""
    ).lower()


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None
