from __future__ import annotations

from typing import Any

from .auto_action import AutoAction
from .config import Settings


class CharacterSelectFlow:
    """角色选择：选对角色 → 调进阶 → embark，避免重复 select_character。"""

    def __init__(self) -> None:
        self._repeat_selects = 0
        self._last_selected_id: str | None = None

    def reset_if_not_character_select(self, screen: str) -> None:
        if screen != "CHARACTER_SELECT":
            self._repeat_selects = 0
            self._last_selected_id = None

    def try_handle(
        self,
        settings: Settings,
        state: dict[str, Any],
        names: set[str | None],
    ) -> AutoAction | None:
        cs = state.get("character_select") or {}
        selected_id = _optional_str(cs.get("selected_character_id"))

        if selected_id == self._last_selected_id:
            self._repeat_selects += 1
        else:
            self._repeat_selects = 0
            self._last_selected_id = selected_id

        if self._repeat_selects >= 4 and "embark" in names and cs.get("can_embark") is True:
            return AutoAction("embark", reason="角色已选，跳过重复选角直接出发")

        if "select_character" in names:
            target_index = _resolve_target_index(cs, settings)
            if target_index is not None and not _is_index_selected(cs, target_index):
                return AutoAction(
                    action="select_character",
                    option_index=target_index,
                    reason=f"自动选择角色索引 {target_index}",
                )

        if settings.target_ascension > 0 and "increase_ascension" in names:
            current = _ascension(cs)
            if current < settings.target_ascension:
                return AutoAction(
                    "increase_ascension",
                    reason=f"自动提升进阶 {current} -> {current + 1}",
                )

        if "embark" in names and cs.get("can_embark") is True and _character_is_chosen(cs, settings):
            return AutoAction("embark", reason="自动出发开始冒险")

        return None


def _character_is_chosen(cs: dict[str, Any], settings: Settings) -> bool:
    target_index = _resolve_target_index(cs, settings)
    if target_index is None:
        return _optional_str(cs.get("selected_character_id")) is not None
    return _is_index_selected(cs, target_index)


def _resolve_target_index(cs: dict[str, Any], settings: Settings) -> int | None:
    characters = _character_options(cs)
    if not characters:
        return settings.target_character_index

    preferred = settings.target_character_index
    if preferred is not None and _is_unlocked(characters, preferred):
        return preferred

    for character in characters:
        index = _optional_int(character.get("index"))
        if index is not None and character.get("is_locked") is not True:
            return index

    if preferred is not None:
        return preferred
    return _optional_int(characters[0].get("index"))


def _is_index_selected(cs: dict[str, Any], index: int) -> bool:
    for character in _character_options(cs):
        if _optional_int(character.get("index")) != index:
            continue
        if character.get("is_selected") is True:
            return True
        selected_id = _optional_str(cs.get("selected_character_id"))
        character_id = _optional_str(character.get("character_id"))
        if selected_id and character_id and selected_id == character_id:
            return True
    return False


def _is_unlocked(characters: list[dict[str, Any]], index: int) -> bool:
    for character in characters:
        if _optional_int(character.get("index")) == index:
            return character.get("is_locked") is not True
    return False


def _character_options(cs: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        character
        for character in (cs.get("characters") or [])
        if isinstance(character, dict)
    ]


def _ascension(cs: dict[str, Any]) -> int:
    for key in ("ascension", "ascension_level", "selected_ascension"):
        value = cs.get(key)
        if isinstance(value, int):
            return value
    return 0


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
