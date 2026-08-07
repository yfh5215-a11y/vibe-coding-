"""Track per-combat HP loss and enemy identity for run analytics."""
from __future__ import annotations

import re
from typing import Any

from .card_ref import build_combat_context_summary

_ENEMY_CN_MARKERS = (
    "史莱姆", "虫", "兽", "鸟", "祭司", "信徒", "地精", "哨兵", "蟾蜍",
    "骷髅", "构造", "幻灵", "雕像", "菌子", "蛮兽", "巨像", "墨宝",
    "伏地", "啃兽", "扼杀", "草蜢", "狂徒", "异螨", "沙虫", "乐加维林",
    "大块头", "无厌", "同族",
)

_ENEMY_ID_HINTS = (
    "slime", "beetle", "wurm", "gremlin", "sentry", "lagavulin", "insatiable",
    "byrdonis", "nibbit", "chomper", "colossus", "vantom", "tunneler", "kin_",
    "louse", "bowlbug", "flyconid", "mawler", "hellraiser", "spiny_toad",
    "exoskeleton", "ovicopter", "thieving_hopper", "slithering", "bygone",
    "cubex", "eye_with", "fogmog", "molten_fist", "raider", "hopper", "toad",
    "strangler", "effigy", "construct", "nob", "sentr",
)

_CARD_NOISE_IDS = {
    "greed", "barricade", "demon_form", "attack_saturated", "howl_from_beyond",
    "infernal_blade", "headbutt", "shrug_it_off", "normality", "clumsy",
    "battle_trance", "knowledge", "fiend_fire", "unmovable", "stone_armor",
    "ultimate_defend", "gold_axe", "restlessness", "tremble", "bash",
    "defend_ironclad", "strike_ironclad", "true_grit", "low_hp", "critical_hp",
}


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _player_hp(state: dict[str, Any]) -> int | None:
    combat = state.get("combat") or {}
    player = combat.get("player") or {}
    hp = _optional_int(player.get("current_hp"))
    if hp is not None:
        return hp
    hp = _optional_int(player.get("hp"))
    if hp is not None:
        return hp
    run = state.get("run") or {}
    player = run.get("player") or {}
    if isinstance(player, dict):
        hp = _optional_int(player.get("current_hp"))
        if hp is not None:
            return hp
    return _optional_int(run.get("current_hp")) or _optional_int(run.get("hp"))


def _run_floor(state: dict[str, Any]) -> int | None:
    run = state.get("run") or {}
    return _optional_int(run.get("floor")) or _optional_int(state.get("floor"))


def enemy_labels_from_state(state: dict[str, Any]) -> list[str]:
    combat = state.get("combat") or {}
    labels: list[str] = []
    for enemy in combat.get("enemies") or []:
        if not isinstance(enemy, dict):
            continue
        name = str(enemy.get("name") or "").strip()
        enemy_id = str(enemy.get("enemy_id") or enemy.get("id") or "").strip()
        if name:
            labels.append(name)
        elif enemy_id:
            labels.append(enemy_id)
    return labels


def enemy_key_from_state(state: dict[str, Any]) -> str:
    labels = enemy_labels_from_state(state)
    if not labels:
        return "(未识别敌人)"
    return " + ".join(sorted(set(labels)))


def extract_enemies_from_rag_keywords(keywords: list[str]) -> list[str]:
    """Best-effort enemy extraction from RAG keywords (legacy logs)."""
    cn_enemies: list[str] = []
    en_candidates: list[str] = []
    for kw in keywords:
        if re.search(r"[\u4e00-\u9fff]", kw):
            if any(marker in kw for marker in _ENEMY_CN_MARKERS):
                cn_enemies.append(kw)
            continue
        lowered = kw.lower()
        if lowered in _CARD_NOISE_IDS:
            continue
        if re.fullmatch(r"[a-z][a-z0-9_]*", lowered) and any(h in lowered for h in _ENEMY_ID_HINTS):
            en_candidates.append(lowered)
    if cn_enemies:
        return sorted(set(cn_enemies))
    return sorted(set(en_candidates))


class CombatLossTracker:
    def __init__(self) -> None:
        self._active: dict[str, Any] | None = None
        self._last_screen: str = ""

    def has_active_combat(self) -> bool:
        return self._active is not None

    def observe(self, state: dict[str, Any], *, screen: str) -> dict[str, Any] | None:
        """Call each runner loop with fresh state. Returns combat_end record when a fight ends."""
        record: dict[str, Any] | None = None
        if screen == "COMBAT":
            if self._active is None:
                self._active = {
                    "hp_start": _player_hp(state),
                    "floor": _run_floor(state),
                    "enemies": enemy_labels_from_state(state),
                    "enemy_key": enemy_key_from_state(state),
                    "turns": 0,
                    "potions_used": 0,
                }
            elif self._active.get("enemies") != enemy_labels_from_state(state):
                record = self._finalize(state)
                self._active = {
                    "hp_start": _player_hp(state),
                    "floor": _run_floor(state),
                    "enemies": enemy_labels_from_state(state),
                    "enemy_key": enemy_key_from_state(state),
                    "turns": 0,
                    "potions_used": 0,
                }
        elif self._last_screen == "COMBAT" and screen != "COMBAT":
            record = self._finalize(state)

        self._last_screen = screen
        return record

    def note_combat_turn(self) -> None:
        if self._active is not None:
            self._active["turns"] = int(self._active.get("turns") or 0) + 1

    def note_potion_used(self) -> None:
        if self._active is not None:
            self._active["potions_used"] = int(self._active.get("potions_used") or 0) + 1

    def _finalize(self, state: dict[str, Any]) -> dict[str, Any] | None:
        if self._active is None:
            return None
        hp_end = _player_hp(state)
        hp_start = _optional_int(self._active.get("hp_start"))
        hp_loss = None
        if hp_start is not None and hp_end is not None and hp_end <= hp_start:
            hp_loss = hp_start - hp_end
        record = {
            "type": "combat_end",
            "enemy_key": self._active.get("enemy_key") or "(未识别敌人)",
            "enemies": list(self._active.get("enemies") or []),
            "floor": self._active.get("floor"),
            "hp_start": hp_start,
            "hp_end": hp_end,
            "hp_loss": hp_loss,
            "turns": self._active.get("turns") or 0,
            "potions_used": self._active.get("potions_used") or 0,
        }
        self._active = None
        return record

    def combat_snapshot_for_log(self, state: dict[str, Any]) -> dict[str, Any]:
        ctx = build_combat_context_summary(state)
        return {
            "type": "combat_snapshot",
            "floor": _run_floor(state),
            "hp_start": _player_hp(state),
            "enemies": enemy_labels_from_state(state),
            "enemy_key": enemy_key_from_state(state),
            "combat_strategy": (ctx.get("combat_strategy") or {}),
        }
