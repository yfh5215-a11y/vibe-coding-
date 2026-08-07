from __future__ import annotations

from typing import Any

from .auto_action import AutoAction


RELIC_RARITY_SCORE: dict[str, int] = {
    "boss": 40,
    "rare": 30,
    "special": 28,
    "uncommon": 20,
    "shop": 12,
    "common": 10,
    "starter": 5,
}


class ChestFlow:
    """宝箱房：开宝箱 → 选遗物 → 离开。"""

    def try_handle(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> AutoAction | None:
        if str(state.get("screen", "")) != "CHEST":
            return None

        names = {_action_name(item) for item in actions}
        chest = load_chest_state(state)

        if "proceed" in names and _should_leave_chest(chest, names):
            return AutoAction("proceed", reason="宝箱遗物已领取，离开宝箱房")

        if "choose_treasure_relic" in names:
            pick = _pick_best_relic(chest)
            if pick is not None:
                index = _optional_int(pick.get("index"))
                if index is not None:
                    name = str(pick.get("name") or pick.get("relic_id") or "?")
                    rarity = str(pick.get("rarity") or "?")
                    return AutoAction(
                        action="choose_treasure_relic",
                        option_index=index,
                        reason=f"选择宝箱遗物：{name} [{rarity}]",
                    )
            if "proceed" in names:
                return AutoAction("proceed", reason="无可用遗物选项，离开宝箱房")

        if "open_chest" in names and not chest.get("is_opened"):
            return AutoAction("open_chest", reason="打开宝箱")

        if "open_chest" in names:
            return AutoAction("open_chest", reason="打开宝箱（兜底）")

        if "choose_treasure_relic" in names:
            return AutoAction(
                action="choose_treasure_relic",
                option_index=0,
                reason="选择第一个宝箱遗物（兜底）",
            )

        if "proceed" in names:
            return AutoAction("proceed", reason="离开宝箱房")

        return None


def load_chest_state(state: dict[str, Any]) -> dict[str, Any]:
    chest = dict(state.get("chest") or {})
    agent_chest = (state.get("agent_view") or {}).get("chest")
    if isinstance(agent_chest, dict):
        if "is_opened" not in chest and "opened" in agent_chest:
            chest["is_opened"] = agent_chest["opened"]
        if "has_relic_been_claimed" not in chest and "claimed" in agent_chest:
            chest["has_relic_been_claimed"] = agent_chest["claimed"]
        if not chest.get("relic_options"):
            chest["relic_options"] = _normalize_relic_options(agent_chest.get("relics") or [])
    if not chest.get("relic_options"):
        chest["relic_options"] = _normalize_relic_options(chest.get("relic_options") or [])
    return chest


def build_chest_summary(state: dict[str, Any]) -> dict[str, Any]:
    chest = load_chest_state(state)
    pick = _pick_best_relic(chest)
    return {
        "is_opened": chest.get("is_opened"),
        "has_relic_been_claimed": chest.get("has_relic_been_claimed"),
        "relic_options": chest.get("relic_options") or [],
        "recommended_index": pick.get("index") if pick else None,
    }


def _should_leave_chest(chest: dict[str, Any], names: set[str | None]) -> bool:
    if chest.get("has_relic_been_claimed") is True:
        return True
    if chest.get("is_opened") is True and not chest.get("relic_options"):
        return True
    if "choose_treasure_relic" not in names and "open_chest" not in names:
        return chest.get("is_opened") is True
    return False


def _pick_best_relic(chest: dict[str, Any]) -> dict[str, Any] | None:
    options = [
        opt for opt in (chest.get("relic_options") or [])
        if isinstance(opt, dict)
    ]
    if not options:
        return None

    def score(opt: dict[str, Any]) -> tuple[int, int]:
        rarity = str(opt.get("rarity") or "").lower()
        rarity_score = RELIC_RARITY_SCORE.get(rarity, 8)
        index = _optional_int(opt.get("index")) or 99
        return rarity_score, -index

    return max(options, key=score)


def _normalize_relic_options(raw: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        line = str(item.get("line") or item.get("name") or "")
        name = str(item.get("name") or line.split("[", 1)[0].strip() or item.get("relic_id") or "")
        rarity = str(item.get("rarity") or "")
        if not rarity and "[" in line and line.endswith("]"):
            rarity = line.rsplit("[", 1)[-1].rstrip("]").strip()
        normalized.append({
            "index": _optional_int(item.get("index", item.get("i"))),
            "relic_id": item.get("relic_id") or item.get("id"),
            "name": name,
            "rarity": rarity,
            "line": line,
        })
    return normalized


def _action_name(item: Any) -> str | None:
    if isinstance(item, str):
        return item.strip().lower() or None
    if isinstance(item, dict):
        for key in ("action", "name", "type"):
            value = item.get(key)
            if value is not None and str(value).strip():
                return str(value).strip().lower()
    return None


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None
