"""After each session, recompute soft weights from logs and persist for the next batch."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime
from itertools import combinations
from pathlib import Path
from typing import Any

from .combat_loss_tracker import extract_enemies_from_rag_keywords
from .deck_selection import STARTER_CARD_IDS
from .tuning_store import (
    DEFAULT_CARD_HISTORICAL_BONUS,
    DEFAULT_ENEMY_POTION_URGENCY,
    load_tuning_data,
    pair_key,
    save_tuning_data,
)

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
LOGS_DIR = _PROJECT_ROOT / "logs"
REPORT_PATH = LOGS_DIR / "auto_tuning_report.md"


def _load_run_history(path: Path | None = None) -> list[dict[str, Any]]:
    jsonl = path or (LOGS_DIR / "run_history.jsonl")
    if not jsonl.exists():
        return []
    runs: list[dict[str, Any]] = []
    for line in jsonl.read_text(encoding="utf-8").splitlines():
        if line.strip():
            runs.append(json.loads(line))
    return runs


def _parse_strategy_encounters(path: Path) -> list[dict[str, Any]]:
    encounters: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None

    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue

        rec_type = rec.get("type")
        screen = str(rec.get("screen") or "")

        if rec_type == "combat_end":
            encounters.append({
                "enemies": rec.get("enemies") or [],
                "enemy_key": rec.get("enemy_key") or "(未识别敌人)",
                "floor": rec.get("floor"),
                "turns": rec.get("turns") or 0,
                "potions": rec.get("potions_used") or 0,
                "hp_loss": rec.get("hp_loss"),
                "incoming_damage_sum": 0,
            })
            cur = None
            continue

        if rec_type == "rag_retrieval" and screen == "COMBAT" and rec.get("context") == "plan_turn":
            keywords = rec.get("query_keywords") or []
            enemies = extract_enemies_from_rag_keywords(keywords)
            floor = None
            for kw in keywords:
                match = re.match(r"floor_(\d+)", kw)
                if match:
                    floor = int(match.group(1))
            key = tuple(sorted(enemies))
            if cur is None or key != cur.get("enemy_key_tuple"):
                if cur is not None:
                    encounters.append(cur)
                cur = {
                    "enemies": enemies,
                    "enemy_key_tuple": key,
                    "enemy_key": " + ".join(enemies) if enemies else "(未识别敌人)",
                    "floor": floor,
                    "turns": 0,
                    "potions": 0,
                    "hp_loss": None,
                    "incoming_damage_sum": 0,
                }
            if floor and cur["floor"] is None:
                cur["floor"] = floor

        elif rec_type == "turn_plan" and cur is not None:
            text = str(rec.get("reasoning_summary") or "")
            for match in re.finditer(r"受伤(\d+)点", text):
                cur["incoming_damage_sum"] += int(match.group(1))

        elif rec_type == "single_step" and screen == "COMBAT" and cur is not None:
            cur["turns"] += 1
            decision = rec.get("decision") or {}
            if decision.get("action") == "use_potion":
                cur["potions"] += 1
            reason = str(decision.get("reason") or "")
            for match in re.finditer(r"受伤(\d+)点", reason):
                cur["incoming_damage_sum"] += int(match.group(1))

        elif rec_type == "single_step" and screen == "REWARD" and cur is not None:
            encounters.append(cur)
            cur = None
        elif rec_type in {"single_step", "available_actions"} and screen not in {"", "COMBAT"} and cur is not None:
            encounters.append(cur)
            cur = None

    if cur is not None:
        encounters.append(cur)
    return encounters


def collect_combat_encounters(*, logs_dir: Path | None = None) -> list[dict[str, Any]]:
    logs = logs_dir or LOGS_DIR
    encounters: list[dict[str, Any]] = []
    for path in sorted(logs.glob("strategy_*.jsonl")):
        encounters.extend(_parse_strategy_encounters(path))

    runs = _load_run_history(logs / "run_history.jsonl")
    for run in runs:
        for event in run.get("events") or []:
            if event.get("type") != "combat_end":
                continue
            encounters.append({
                "enemies": event.get("enemies") or [],
                "enemy_key": event.get("enemy_key") or "(未识别敌人)",
                "floor": event.get("floor"),
                "turns": event.get("turns") or 0,
                "potions": event.get("potions_used") or 0,
                "hp_loss": event.get("hp_loss"),
                "incoming_damage_sum": 0,
            })
    return encounters


def _aggregate_enemy_stats(encounters: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    agg: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"n": 0, "hp_loss_sum": 0.0, "hp_loss_n": 0, "incoming_sum": 0.0}
    )
    for enc in encounters:
        enemies = enc.get("enemies") or []
        if not enemies:
            enemies = [enc.get("enemy_key") or "(未识别敌人)"]
        share_incoming = (enc.get("incoming_damage_sum") or 0) / len(enemies)
        share_hp = None
        if enc.get("hp_loss") is not None:
            share_hp = enc["hp_loss"] / len(enemies)
        for enemy in enemies:
            if enemy in {"(未识别敌人)"}:
                continue
            bucket = agg[enemy]
            bucket["n"] += 1
            bucket["incoming_sum"] += share_incoming
            if share_hp is not None:
                bucket["hp_loss_sum"] += share_hp
                bucket["hp_loss_n"] += 1
    return agg


def compute_enemy_potion_urgency(encounters: list[dict[str, Any]]) -> dict[str, int]:
    agg = _aggregate_enemy_stats(encounters)
    urgency: dict[str, int] = {}
    for enemy, stats in agg.items():
        n = stats["n"]
        if n < 1:
            continue
        if stats["hp_loss_n"] >= 2:
            score = stats["hp_loss_sum"] / stats["hp_loss_n"]
        elif stats["hp_loss_n"] == 1:
            score = stats["hp_loss_sum"]
        else:
            score = stats["incoming_sum"] / n * 0.5
        if n < 2:
            score *= 0.7
        if score >= 20:
            value = 5
        elif score >= 12:
            value = 4
        elif score >= 8:
            value = 3
        elif score >= 5:
            value = 2
        elif score >= 2:
            value = 1
        else:
            value = 0
        if value > 0:
            urgency[enemy] = value
    return urgency


def compute_card_bonuses(runs: list[dict[str, Any]]) -> dict[str, int]:
    floors: list[int] = []
    card_floors: dict[str, list[int]] = defaultdict(list)

    for run in runs:
        floor = _optional_int(run.get("end_floor")) or _optional_int(run.get("max_floor"))
        deck = run.get("final_deck") or []
        if floor is None or not deck:
            continue
        floors.append(floor)
        seen: set[str] = set()
        for card in deck:
            if not isinstance(card, dict):
                continue
            card_id = str(card.get("card_id") or "").strip()
            if not card_id or card_id in STARTER_CARD_IDS or card_id in seen:
                continue
            seen.add(card_id)
            card_floors[card_id].append(floor)

    if len(floors) < 3:
        return {}

    baseline = sum(floors) / len(floors)
    bonuses: dict[str, int] = {}
    for card_id, card_floor_list in card_floors.items():
        if len(card_floor_list) < 2:
            continue
        avg = sum(card_floor_list) / len(card_floor_list)
        delta = avg - baseline
        bonus = max(-3, min(4, round(delta / 4)))
        if bonus != 0:
            bonuses[card_id] = bonus
    return bonuses


def compute_card_pair_bonuses(runs: list[dict[str, Any]]) -> dict[str, int]:
    floors: list[int] = []
    pair_floors: dict[frozenset[str], list[int]] = defaultdict(list)

    for run in runs:
        floor = _optional_int(run.get("end_floor")) or _optional_int(run.get("max_floor"))
        deck = run.get("final_deck") or []
        if floor is None or not deck:
            continue
        floors.append(floor)
        ids = sorted({
            str(card.get("card_id") or "").strip()
            for card in deck
            if isinstance(card, dict)
            and card.get("card_id")
            and str(card.get("card_id")) not in STARTER_CARD_IDS
        })
        for a, b in combinations(ids, 2):
            pair_floors[frozenset({a, b})].append(floor)

    if len(floors) < 3:
        return {}

    baseline = sum(floors) / len(floors)
    bonuses: dict[str, int] = {}
    for pair, pair_floor_list in pair_floors.items():
        if len(pair_floor_list) < 2:
            continue
        avg = sum(pair_floor_list) / len(pair_floor_list)
        delta = avg - baseline
        bonus = max(0, min(2, round(delta / 6)))
        if bonus > 0:
            bonuses[pair_key(pair)] = bonus
    return bonuses


def _blend_int_dict(
    computed: dict[str, int],
    previous: dict[str, int],
    default: dict[str, int],
    *,
    alpha: float = 0.6,
) -> dict[str, int]:
    keys = set(computed) | set(previous) | set(default)
    merged: dict[str, int] = {}
    for key in keys:
        new_v = computed.get(key)
        old_v = previous.get(key, default.get(key, 0))
        if new_v is None:
            if old_v:
                merged[key] = old_v
            continue
        if old_v:
            merged[key] = max(-3, min(5, round(alpha * new_v + (1 - alpha) * old_v)))
        else:
            merged[key] = new_v
    return {k: v for k, v in merged.items() if v != 0}


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def apply_session_tuning(
    *,
    logs_dir: Path | None = None,
    runs_in_session: int | None = None,
) -> dict[str, Any]:
    logs = logs_dir or LOGS_DIR
    runs = _load_run_history(logs / "run_history.jsonl")
    encounters = collect_combat_encounters(logs_dir=logs)

    prev = load_tuning_data(force_reload=True)
    prev_enemy = prev.get("enemy_potion_urgency") if isinstance(prev.get("enemy_potion_urgency"), dict) else {}
    prev_cards = prev.get("card_historical_bonus") if isinstance(prev.get("card_historical_bonus"), dict) else {}
    prev_pairs = prev.get("card_pair_historical_bonus") if isinstance(prev.get("card_pair_historical_bonus"), dict) else {}

    computed_enemy = compute_enemy_potion_urgency(encounters)
    computed_cards = compute_card_bonuses(runs)
    computed_pairs = compute_card_pair_bonuses(runs)

    enemy_urgency = _blend_int_dict(
        {k: int(v) for k, v in computed_enemy.items()},
        {k: int(v) for k, v in prev_enemy.items()},
        DEFAULT_ENEMY_POTION_URGENCY,
    )
    card_bonus = _blend_int_dict(
        computed_cards,
        {k: int(v) for k, v in prev_cards.items()},
        DEFAULT_CARD_HISTORICAL_BONUS,
    )
    pair_bonus = _blend_int_dict(
        computed_pairs,
        {k: int(v) for k, v in prev_pairs.items()},
        {},
        alpha=0.7,
    )

    top_enemy = sorted(computed_enemy.items(), key=lambda item: -item[1])[:3]
    summary = (
        f"战斗{len(encounters)}场/局数{len(runs)}；"
        f"高战损敌人 {', '.join(f'{k}({v})' for k, v in top_enemy) or '暂无'}"
    )

    payload: dict[str, Any] = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "sessions_tuned": int(prev.get("sessions_tuned") or 0) + 1,
        "runs_analyzed": len(runs),
        "runs_in_last_session": runs_in_session,
        "combats_analyzed": len(encounters),
        "summary": summary,
        "enemy_potion_urgency": enemy_urgency,
        "card_historical_bonus": card_bonus,
        "card_pair_historical_bonus": pair_bonus,
    }
    save_tuning_data(payload)
    _write_report(payload, computed_enemy=computed_enemy, computed_cards=computed_cards)
    _write_combat_stats(encounters, runs)
    return payload


def _write_report(
    payload: dict[str, Any],
    *,
    computed_enemy: dict[str, int],
    computed_cards: dict[str, int],
) -> None:
    lines = [
        "# 自动调参报告",
        "",
        f"- 更新时间: {payload.get('updated_at')}",
        f"- 调参批次: {payload.get('sessions_tuned')}",
        f"- 分析局数: {payload.get('runs_analyzed')}（本批 {payload.get('runs_in_last_session')}）",
        f"- 战斗样本: {payload.get('combats_analyzed')}",
        f"- 摘要: {payload.get('summary')}",
        "",
        "## 敌人用药紧迫度（下批生效）",
        "",
    ]
    for enemy, value in sorted(
        (payload.get("enemy_potion_urgency") or {}).items(),
        key=lambda item: -item[1],
    )[:20]:
        raw = computed_enemy.get(enemy, "—")
        lines.append(f"- {enemy}: {value}（本批计算 {raw}）")

    lines.extend(["", "## 卡牌软偏好（下批生效）", ""])
    for card_id, value in sorted(
        (payload.get("card_historical_bonus") or {}).items(),
        key=lambda item: -abs(item[1]),
    )[:20]:
        raw = computed_cards.get(card_id, "—")
        lines.append(f"- {card_id}: {value:+d}（本批计算 {raw}）")

    lines.extend([
        "",
        "## 说明",
        "- 每跑满 `MAX_RUNS_PER_SESSION` 局后自动更新 `config/auto_tuning.json`",
        "- 新权重与历史值按 60% 新 / 40% 旧混合，避免样本过少剧烈摇摆",
        "- 下批开局自动加载，无需手改代码",
    ])
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_combat_stats(encounters: list[dict[str, Any]], runs: list[dict[str, Any]]) -> None:
    agg = _aggregate_enemy_stats(encounters)
    lines = [
        "# 敌人战损统计",
        "",
        f"- 战斗样本: {len(encounters)}",
        f"- run_history 局数: {len(runs)}",
        "",
        "| 敌人 | n | 实际战损均值 | 预计受伤/战 |",
        "|------|---|-------------|------------|",
    ]
    rows = []
    for enemy, d in agg.items():
        n = d["n"]
        avg_hp = d["hp_loss_sum"] / d["hp_loss_n"] if d["hp_loss_n"] else None
        avg_incoming = d["incoming_sum"] / n if n else 0
        rows.append((enemy, n, avg_hp, avg_incoming))
    rows.sort(key=lambda r: (-(r[2] or r[3] * 0.5), -r[1]))
    for enemy, n, avg_hp, avg_incoming in rows[:40]:
        loss_s = f"{avg_hp:.1f}" if avg_hp is not None else "—"
        lines.append(f"| {enemy} | {n} | {loss_s} | {avg_incoming:.1f} |")
    out = LOGS_DIR / "combat_loss_stats.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
