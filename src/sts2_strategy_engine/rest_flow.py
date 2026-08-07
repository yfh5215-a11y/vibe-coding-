from __future__ import annotations

import re
from typing import Any

from .auto_action import AutoAction
from .map_flow import is_last_rest_before_boss


class RestFlow:
    """休息点（火堆）自动选择：睡觉 / 锻造。"""

    def __init__(self) -> None:
        self._smith_count = 0

    @property
    def smith_count(self) -> int:
        return self._smith_count

    def reset_on_new_run(self) -> None:
        self._smith_count = 0

    def try_handle(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> AutoAction | None:
        if str(state.get("screen", "")) != "REST":
            return None

        names = {_action_name(item) for item in actions}

        if "choose_rest_option" in names:
            options = load_rest_options(state)
            pick = _pick_rest_option(state, options, smith_count=self._smith_count)
            if pick is None:
                pick = _fallback_rest_option(state)

            option_id = str(pick.get("option_id") or "").upper()
            if option_id == "SMITH":
                self._smith_count += 1

            index = _optional_int(pick.get("index"))
            if index is None:
                return None

            return AutoAction(
                action="choose_rest_option",
                option_index=index,
                reason=_rest_reason(state, pick, smith_count=self._smith_count),
            )

        if "proceed" in names:
            return AutoAction("proceed", reason="离开休息点")

        return None


def load_rest_options(state: dict[str, Any]) -> list[dict[str, Any]]:
    """从 state.rest 或 agent_view.rest 读取火堆选项。"""
    options: list[dict[str, Any]] = []

    rest = state.get("rest")
    if isinstance(rest, dict):
        options.extend(_normalize_rest_options(rest.get("options") or []))

    agent_rest = (state.get("agent_view") or {}).get("rest")
    if isinstance(agent_rest, dict):
        options.extend(_normalize_agent_rest_options(agent_rest.get("options") or []))

    return _dedupe_rest_options(options)


def build_rest_summary(state: dict[str, Any]) -> dict[str, Any]:
    rest = state.get("rest") or {}
    run = state.get("run") or {}
    options = load_rest_options(state)
    return {
        "hp": _player_hp(run),
        "max_hp": _player_max_hp(run),
        "floor": run.get("floor"),
        "is_last_rest_before_boss": is_last_rest_before_boss(state),
        "options": [
            {
                "index": opt.get("index"),
                "option_id": opt.get("option_id"),
                "title": opt.get("title"),
                "description": opt.get("description"),
                "is_enabled": opt.get("is_enabled"),
            }
            for opt in options
        ],
    }


def _normalize_rest_options(raw: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        index = _optional_int(item.get("index"))
        if index is None:
            index = _optional_int(item.get("i"))
        option_id = str(item.get("option_id") or item.get("id") or "").strip()
        title = str(item.get("title") or item.get("line") or "").strip()
        if not option_id and title:
            option_id = _infer_option_id(title)
        normalized.append({
            "index": index,
            "option_id": option_id,
            "title": title,
            "description": item.get("description"),
            "is_enabled": item.get("is_enabled", item.get("enabled", True)),
        })
    return normalized


def _normalize_agent_rest_options(raw: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        line = str(item.get("line") or item.get("title") or "").strip()
        index = _optional_int(item.get("i"))
        if index is None:
            index = _optional_int(item.get("index"))
        normalized.append({
            "index": index,
            "option_id": _infer_option_id(line),
            "title": line.split(":")[0].strip() if ":" in line else line,
            "description": line,
            "is_enabled": item.get("enabled", item.get("is_enabled", True)),
        })
    return normalized


def _dedupe_rest_options(options: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[int | None, str]] = set()
    deduped: list[dict[str, Any]] = []
    for opt in options:
        index = _optional_int(opt.get("index"))
        option_id = str(opt.get("option_id") or "").upper()
        key = (index, option_id)
        if key in seen:
            continue
        seen.add(key)
        if index is not None:
            deduped.append(opt)
    deduped.sort(key=lambda item: _optional_int(item.get("index")) or 99)
    return deduped


def _fallback_rest_option(state: dict[str, Any]) -> dict[str, Any]:
    """state 里暂时没有 rest.options 时，按血量默认选休息/锻造。"""
    hp = _player_hp(state.get("run") or {})
    if hp is not None and hp < 40:
        return {
            "index": 0,
            "option_id": "HEAL",
            "title": "Rest",
            "is_enabled": True,
            "_fallback": True,
        }
    if hp is not None and hp < 45 and is_last_rest_before_boss(state):
        return {
            "index": 0,
            "option_id": "HEAL",
            "title": "Rest",
            "is_enabled": True,
            "_fallback": True,
            "_last_rest_before_boss": True,
        }
    return {
        "index": 1,
        "option_id": "SMITH",
        "title": "Smith",
        "is_enabled": True,
        "_fallback": True,
    }


def _infer_option_id(text: str) -> str:
    lowered = text.lower()
    if any(token in lowered for token in ("smith", "forge", "upgrade", "锻造", "升级")):
        return "SMITH"
    if any(token in lowered for token in ("rest", "heal", "sleep", "睡觉", "休息", "回血")):
        return "HEAL"
    if re.search(r"\brest\b", lowered):
        return "HEAL"
    return text.upper() or "UNKNOWN"


def _pick_rest_option(
    state: dict[str, Any],
    options: list[dict[str, Any]],
    *,
    smith_count: int,
) -> dict[str, Any] | None:
    enabled = [
        opt for opt in options
        if opt.get("is_locked") is not True and opt.get("is_enabled") is not False
    ]
    if not enabled:
        enabled = [opt for opt in options if opt.get("is_enabled") is not False]
    if not enabled:
        return None

    heal = _find_option(enabled, ("HEAL", "REST", "SLEEP"))
    smith = _find_option(enabled, ("SMITH", "FORGE"))
    hp = _player_hp(state.get("run") or {})
    last_rest = is_last_rest_before_boss(state)

    if hp is not None and hp < 20 and heal is not None:
        return heal

    if heal is not None and hp is not None and last_rest:
        max_hp = _player_max_hp(state.get("run") or {})
        if max_hp is None or hp < max_hp:
            pick = dict(heal)
            pick["_last_rest_before_boss"] = True
            return pick

    if heal is not None and smith is not None and hp is not None and hp < 50:
        return heal

    if smith is not None and (hp is None or hp >= 20):
        return smith

    if heal is not None:
        return heal
    return enabled[0]


def _find_option(
    options: list[dict[str, Any]],
    tokens: tuple[str, ...],
) -> dict[str, Any] | None:
    for opt in options:
        option_id = str(opt.get("option_id") or "").upper()
        title = str(opt.get("title") or "").upper()
        if any(token in option_id or token in title for token in tokens):
            return opt
        if option_id in tokens:
            return opt
    return None


def _rest_reason(
    state: dict[str, Any],
    option: dict[str, Any],
    *,
    smith_count: int,
) -> str:
    option_id = str(option.get("option_id") or "").upper()
    title = str(option.get("title") or option_id)
    hp = _player_hp(state.get("run") or {})
    if option.get("_fallback"):
        return f"火堆选项未同步，按血量({hp})默认选择：{title} (index={option.get('index')})"
    if option.get("_last_rest_before_boss"):
        return f"Boss前最后一个火堆，优先回满血：{title} (hp={hp})"
    if option_id == "HEAL" or "REST" in option_id or "SLEEP" in option_id:
        return f"血量偏低({hp})，选择睡觉：{title}"
    if option_id == "SMITH":
        if smith_count <= 1:
            return f"第{smith_count}次锻造，优先升级攻击牌：{title}"
        return f"后续火堆锻造，优先升级过牌/加费或防御：{title}"
    return f"自动选择休息选项：{title}"


def _player_hp(run: dict[str, Any]) -> int | None:
    player = run.get("player")
    if isinstance(player, dict):
        hp = _optional_int(player.get("current_hp"))
        if hp is not None:
            return hp
    return _optional_int(run.get("current_hp"))


def _player_max_hp(run: dict[str, Any]) -> int | None:
    player = run.get("player")
    if isinstance(player, dict):
        hp = _optional_int(player.get("max_hp"))
        if hp is not None:
            return hp
    return _optional_int(run.get("max_hp"))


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
