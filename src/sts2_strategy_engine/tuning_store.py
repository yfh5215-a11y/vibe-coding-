"""Load auto-tuned weights (enemy potion urgency, card historical bonuses)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
TUNING_PATH = _PROJECT_ROOT / "config" / "auto_tuning.json"

DEFAULT_ENEMY_POTION_URGENCY: dict[str, int] = {
    "多尼斯异鸟": 5,
    "墨影幻灵": 5,
    "同族祭司": 4,
    "同族神官": 4,
    "同族追随者": 4,
    "同族信徒": 4,
    "啃咬机": 4,
    "棘刺蟾蜍": 4,
    "地道虫": 4,
    "旧日雕像": 4,
    "毛绒伏地虫": 3,
    "缩小甲虫": 2,
    "飞蝇菌子": 2,
}

DEFAULT_CARD_HISTORICAL_BONUS: dict[str, int] = {
    "BREAKTHROUGH": 4,
    "BODY_SLAM": 4,
    "BARRICADE": 3,
    "SETUP_STRIKE": 3,
    "BULLY": 3,
    "TWIN_STRIKE": 3,
    "PERFECTED_STRIKE": 3,
    "ANGER": 3,
    "POMMEL_STRIKE": 3,
    "RAMPAGE": 2,
    "IRON_WAVE": 2,
    "FEED": 2,
    "ARMAMENTS": 2,
    "FEEL_NO_PAIN": 2,
    "EVIL_EYE": 2,
    "BRAND": 2,
    "PILLAGE": 2,
    "FIGHT_ME": -3,
    "STAMPEDE": -2,
    "THUNDERCLAP": -2,
    "BLOODLETTING": -2,
    "HAVOC": 1,
}

DEFAULT_CARD_PAIR_HISTORICAL_BONUS: dict[frozenset[str], int] = {
    frozenset({"BREAKTHROUGH", "PERFECTED_STRIKE"}): 2,
    frozenset({"BODY_SLAM", "BREAKTHROUGH"}): 2,
    frozenset({"BODY_SLAM", "PERFECTED_STRIKE"}): 2,
    frozenset({"BARRICADE", "BREAKTHROUGH"}): 2,
    frozenset({"BARRICADE", "BODY_SLAM"}): 2,
    frozenset({"ANGER", "BLOODLETTING"}): 2,
    frozenset({"ANGER", "BREAKTHROUGH"}): 2,
    frozenset({"BLOODLETTING", "BREAKTHROUGH"}): 2,
    frozenset({"POMMEL_STRIKE", "PERFECTED_STRIKE"}): 2,
    frozenset({"BULLY", "RAMPAGE"}): 2,
    frozenset({"ANGER", "FEEL_NO_PAIN"}): 2,
    frozenset({"PILLAGE", "HAVOC"}): 2,
}

_cache: dict[str, Any] | None = None


def pair_key(pair: frozenset[str]) -> str:
    return "|".join(sorted(pair))


def _parse_pair_key(key: str) -> frozenset[str]:
    return frozenset(part.strip() for part in key.split("|") if part.strip())


def _read_file() -> dict[str, Any]:
    if not TUNING_PATH.exists():
        return {}
    try:
        data = json.loads(TUNING_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def load_tuning_data(*, force_reload: bool = False) -> dict[str, Any]:
    global _cache
    if _cache is not None and not force_reload:
        return _cache
    _cache = _read_file()
    return _cache


def invalidate_tuning_cache() -> None:
    global _cache
    _cache = None


def save_tuning_data(data: dict[str, Any]) -> None:
    global _cache
    TUNING_PATH.parent.mkdir(parents=True, exist_ok=True)
    TUNING_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    _cache = data


def get_enemy_potion_urgency() -> dict[str, int]:
    data = load_tuning_data()
    merged = dict(DEFAULT_ENEMY_POTION_URGENCY)
    overrides = data.get("enemy_potion_urgency") or {}
    if isinstance(overrides, dict):
        for key, value in overrides.items():
            try:
                merged[str(key)] = int(value)
            except (TypeError, ValueError):
                continue
    return merged


def get_card_historical_bonus() -> dict[str, int]:
    data = load_tuning_data()
    merged = dict(DEFAULT_CARD_HISTORICAL_BONUS)
    overrides = data.get("card_historical_bonus") or {}
    if isinstance(overrides, dict):
        for key, value in overrides.items():
            try:
                merged[str(key)] = int(value)
            except (TypeError, ValueError):
                continue
    return merged


def get_card_pair_historical_bonus() -> dict[frozenset[str], int]:
    data = load_tuning_data()
    merged = dict(DEFAULT_CARD_PAIR_HISTORICAL_BONUS)
    overrides = data.get("card_pair_historical_bonus") or {}
    if isinstance(overrides, dict):
        for key, value in overrides.items():
            try:
                pair = _parse_pair_key(str(key))
                if len(pair) >= 2:
                    merged[pair] = int(value)
            except (TypeError, ValueError):
                continue
    return merged


def tuning_summary_lines() -> list[str]:
    data = load_tuning_data()
    if not data:
        return ["自动调参: 尚无历史调参文件，使用内置默认软权重。"]
    lines = [
        f"自动调参: 上次更新 {data.get('updated_at', '?')}",
        f"  分析局数 {data.get('runs_analyzed', '?')} | 调参批次 {data.get('sessions_tuned', '?')}",
    ]
    summary = data.get("summary")
    if summary:
        lines.append(f"  {summary}")
    return lines
