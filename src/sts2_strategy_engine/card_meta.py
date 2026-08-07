from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from .card_ref import normalize_card_id


@dataclass(frozen=True, slots=True)
class CardRecord:
    card_id: str
    name: str
    card_type: str
    rarity: str
    color: str
    cost: int | None
    damage: int | None
    block: int | None
    cards_draw: int | None
    energy_gain: int | None
    hp_loss: int | None
    description: str
    keywords: tuple[str, ...]


_SURVIVAL_KEYWORD_BONUS: tuple[tuple[str, int], ...] = (
    (r"\bheal\b|恢复|治疗|回血", 18),
    (r"\bmax hp\b|最大生命|生命上限", 14),
    (r"\bdexterity\b|敏捷", 16),
    (r"\bartifact\b|人工制品|神器层", 14),
    (r"\bintangible\b|无形", 22),
    (r"\bplated armor\b|多层护甲|镀层", 16),
    (r"\bmetallicize\b|金属化", 14),
    (r"\bthorns\b|荆棘", 10),
    (r"\bbuffer\b|缓冲", 12),
    (r"\bregen\b|再生", 12),
    (r"\bblur\b|模糊", 14),
    (r"\bretain\b|保留", 8),
    (r"\bexhaust\b|消耗", 4),
    (r"\bdraw\b|抽.*牌", 14),
    (r"\benergy\b|能量", 16),
    (r"\bweak\b|虚弱", 8),
    (r"\bvulnerable\b|易伤", 8),
    (r"\bpoison\b|中毒", 6),
)

_SURVIVAL_KEYWORD_PENALTY: tuple[tuple[str, int], ...] = (
    (r"lose \d+ hp|失去.*生命|自伤", 18),
    (r"unplayable|无法打出", 30),
    (r"ethereal.*exhaust|虚无", 8),
)

_RARITY_BASE: dict[str, int] = {
    "basic": 0,
    "common": 2,
    "uncommon": 6,
    "rare": 10,
    "ancient": 8,
    "starter": 0,
    "status": -40,
    "curse": -50,
}

_TIER_THRESHOLDS: tuple[tuple[str, int], ...] = (
    ("S", 85),
    ("A", 68),
    ("B", 50),
    ("C", 32),
)


def survival_tier(score: int) -> str:
    for label, threshold in _TIER_THRESHOLDS:
        if score >= threshold:
            return label
    return "D"


def card_database_loaded() -> bool:
    return bool(_load_card_database())


def get_card_record(card_id: str | None) -> CardRecord | None:
    normalized = normalize_card_id(card_id)
    if not normalized:
        return None
    return _load_card_database().get(normalized)


def survival_context_score(
    card: dict[str, Any],
    *,
    run: dict[str, Any] | None = None,
    deck: list[dict[str, Any]] | None = None,
) -> tuple[int, list[str]]:
    """基于 cards.json 数据集估算「活得久」价值；无数据时回退规则文本。"""
    run = run or {}
    deck = deck or []
    card_id = normalize_card_id(card.get("card_id"))
    record = get_card_record(card_id)
    reasons: list[str] = []

    if record is not None:
        score = _score_from_record(record, reasons)
    else:
        score = _score_from_runtime_card(card, reasons)
        if score > 0:
            reasons.append("规则文本估算")

    score = _apply_run_context(score, card, record, run=run, deck=deck, reasons=reasons)
    return max(score, -100), reasons


def survival_pick_bonus(
    card: dict[str, Any],
    *,
    run: dict[str, Any] | None = None,
    deck: list[dict[str, Any]] | None = None,
) -> tuple[int, list[str]]:
    score, reasons = survival_context_score(card, run=run, deck=deck)
    bonus = max(-20, min(40, score // 4))
    tagged = [f"数据集生存+{bonus}" if bonus >= 0 else f"数据集生存{bonus}"]
    tagged.extend(reasons[:2])
    return bonus, tagged


def build_card_survival_summary(
    cards: list[dict[str, Any]],
    *,
    run: dict[str, Any] | None = None,
    deck: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """给 AI 决策用的选牌数据集摘要。"""
    run = run or {}
    deck = deck or []
    rows: list[dict[str, Any]] = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        score, reasons = survival_context_score(card, run=run, deck=deck)
        card_id = normalize_card_id(card.get("card_id"))
        record = get_card_record(card_id)
        rows.append({
            "index": card.get("index"),
            "card_id": card_id or card.get("card_id"),
            "name": card.get("name") or (record.name if record else None),
            "survival_score": score,
            "survival_tier": survival_tier(score),
            "dataset": "cards.json" if record else "rules_fallback",
            "notes": reasons[:4],
        })

    rows.sort(key=lambda item: item.get("survival_score") or 0, reverse=True)
    return {
        "data_source": _database_path_label(),
        "goal": "优先选择 survival_score / survival_tier 更高、能提升生存与续航的牌",
        "ranked_options": rows,
        "recommended_index": rows[0]["index"] if rows else None,
    }


def _score_from_record(record: CardRecord, reasons: list[str]) -> int:
    score = _RARITY_BASE.get(record.rarity.lower(), 0)
    cost = max(record.cost or 0, 0)

    if record.block:
        score += record.block * 4
        reasons.append(f"格挡{record.block}")
    if record.damage:
        score += record.damage * 2
        reasons.append(f"伤害{record.damage}")
    if record.cards_draw:
        score += record.cards_draw * 14
        reasons.append(f"抽{record.cards_draw}牌")
    if record.energy_gain:
        score += record.energy_gain * 16
        reasons.append(f"+{record.energy_gain}能量")
    if record.hp_loss:
        score -= record.hp_loss * 3
        reasons.append(f"自损{record.hp_loss}血")

    if record.card_type.lower() == "power":
        score += 18
        reasons.append("能力牌")

    text = record.description.lower()
    for pattern, bonus in _SURVIVAL_KEYWORD_BONUS:
        if re.search(pattern, text, flags=re.IGNORECASE):
            score += bonus
    for pattern, penalty in _SURVIVAL_KEYWORD_PENALTY:
        if re.search(pattern, text, flags=re.IGNORECASE):
            score -= penalty

    if cost > 0:
        score += int((score / cost) * 0.35)
    elif cost == 0 and score > 0:
        score += 10
        reasons.append("0费")

    return score


def _score_from_runtime_card(card: dict[str, Any], reasons: list[str]) -> int:
    rules = str(
        card.get("resolved_rules_text")
        or card.get("rules_text")
        or card.get("rules")
        or ""
    ).lower()
    score = 0

    block_match = re.search(r"(?:gain|获得)\s*(\d+)\s*(?:block|格挡)", rules, flags=re.IGNORECASE)
    if block_match:
        block = int(block_match.group(1))
        score += block * 4
        reasons.append(f"格挡{block}")

    damage_match = re.search(r"(?:deal|造成)\s*(\d+)\s*(?:damage|伤害|点伤害)", rules, flags=re.IGNORECASE)
    if damage_match:
        damage = int(damage_match.group(1))
        score += damage * 2
        reasons.append(f"伤害{damage}")

    draw_match = re.search(r"draw\s*(\d+)|抽\s*(\d+)\s*张", rules, flags=re.IGNORECASE)
    if draw_match:
        draw = int(draw_match.group(1) or draw_match.group(2))
        score += draw * 14
        reasons.append(f"抽{draw}牌")

    energy_match = re.search(r"gain\s*(\d+)\s*(?:energy|能量)|获得\s*(\d+)\s*点?能量", rules, flags=re.IGNORECASE)
    if energy_match:
        energy = int(energy_match.group(1) or energy_match.group(2))
        score += energy * 16
        reasons.append(f"+{energy}能量")

    card_type = str(card.get("card_type") or "").lower()
    if card_type == "power":
        score += 18
        reasons.append("能力牌")

    for pattern, bonus in _SURVIVAL_KEYWORD_BONUS:
        if re.search(pattern, rules, flags=re.IGNORECASE):
            score += bonus

    return score


def _apply_run_context(
    score: int,
    card: dict[str, Any],
    record: CardRecord | None,
    *,
    run: dict[str, Any],
    deck: list[dict[str, Any]],
    reasons: list[str],
) -> int:
    hp_ratio = _player_hp_ratio(run)
    floor = _optional_int(run.get("floor")) or 1
    character = _run_character_color(run)

    card_type = str(card.get("card_type") or (record.card_type if record else "")).lower()
    rules = str(card.get("rules_text") or (record.description if record else "")).lower()
    has_block = bool(record and record.block) or "block" in rules or "格挡" in rules
    has_damage = bool(record and record.damage) or "damage" in rules or "伤害" in rules

    if hp_ratio is not None and hp_ratio < 0.45:
        if has_block or card_type == "skill":
            score += 16
            reasons.append("低血偏防御")
        if record and record.hp_loss:
            score -= 12

    if hp_ratio is not None and hp_ratio > 0.7 and has_damage and card_type == "attack":
        score += 8
        reasons.append("血量健康可抢伤害")

    if floor <= 3 and card_type == "attack" and has_damage:
        score += 6

    if floor >= 10 and (_has_draw_or_energy(record, rules)):
        score += 10
        reasons.append("中后期续航")

    if character and record and record.color and record.color.lower() not in {"", "colorless", "curse", "status"}:
        if record.color.lower() == character:
            score += 4

    if normalize_card_id(card.get("card_id")) in {normalize_card_id(item.get("card_id")) for item in deck}:
        duplicates = sum(
            1 for item in deck
            if normalize_card_id(item.get("card_id")) == normalize_card_id(card.get("card_id"))
        )
        if duplicates >= 2 and card_type == "attack":
            score -= 6
            reasons.append("攻击牌已偏多")

    return score


def _has_draw_or_energy(record: CardRecord | None, rules: str) -> bool:
    if record and (record.cards_draw or record.energy_gain):
        return True
    return any(token in rules for token in ("draw", "抽", "energy", "能量"))


def _player_hp_ratio(run: dict[str, Any]) -> float | None:
    player = run.get("player")
    if isinstance(player, dict):
        current = _optional_int(player.get("current_hp"))
        maximum = _optional_int(player.get("max_hp"))
        if current is not None and maximum and maximum > 0:
            return current / maximum
    current = _optional_int(run.get("current_hp"))
    maximum = _optional_int(run.get("max_hp"))
    if current is not None and maximum and maximum > 0:
        return current / maximum
    return None


def _run_character_color(run: dict[str, Any]) -> str | None:
    for key in ("character_id", "character", "class", "color"):
        value = run.get(key)
        if value is None:
            continue
        text = str(value).strip().lower()
        if text:
            return text.replace("_", "")
    return None


def _database_path_label() -> str:
    path = _resolve_cards_json_path()
    return str(path) if path else "rules_fallback"


def _resolve_cards_json_path() -> Path | None:
    env_path = os.getenv("CARD_DATA_PATH", "").strip()
    if env_path:
        candidate = Path(env_path)
        if candidate.is_file():
            return candidate

    here = Path(__file__).resolve()
    candidates = [
        here.parents[3] / "data" / "eng" / "cards.json",
        Path(r"D:\STS2-Agent-0.8.0\STS2-Agent-0.8.0\mcp_server\data\eng\cards.json"),
        Path(r"D:\STS2-Agent-0.8.0\mcp_server\data\eng\cards.json"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


@lru_cache(maxsize=1)
def _load_card_database() -> dict[str, CardRecord]:
    path = _resolve_cards_json_path()
    if path is None:
        return {}

    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)

    records: dict[str, CardRecord] = {}
    if not isinstance(payload, list):
        return records

    for item in payload:
        if not isinstance(item, dict):
            continue
        card_id = normalize_card_id(item.get("id"))
        if not card_id:
            continue
        keywords_raw = item.get("keywords") or []
        keywords = tuple(str(keyword) for keyword in keywords_raw if keyword)
        records[card_id] = CardRecord(
            card_id=card_id,
            name=str(item.get("name") or card_id),
            card_type=str(item.get("type") or ""),
            rarity=str(item.get("rarity") or "common").lower(),
            color=str(item.get("color") or "").lower(),
            cost=_optional_int(item.get("cost")),
            damage=_optional_int(item.get("damage")),
            block=_optional_int(item.get("block")),
            cards_draw=_optional_int(item.get("cards_draw")),
            energy_gain=_optional_int(item.get("energy_gain")),
            hp_loss=_optional_int(item.get("hp_loss")),
            description=str(item.get("description") or item.get("description_raw") or ""),
            keywords=keywords,
        )
    return records


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None
