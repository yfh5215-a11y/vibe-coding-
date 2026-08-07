from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from .deck_selection import infer_deck_selection_intent, load_selection
from .strategy_engine import StrategyDecision
from .utf8_io import dumps_json


class RunHistoryTracker:
    """记录每局选牌、阵亡楼层、最终牌组等，供后续迭代策略。"""

    def __init__(self, logs_dir: Path, *, strategy_log_path: Path | None = None) -> None:
        self._logs_dir = logs_dir
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        self._jsonl_path = self._logs_dir / "run_history.jsonl"
        self._summary_path = self._logs_dir / "run_history_summary.md"
        self._strategy_log_path = strategy_log_path
        self._current: dict[str, Any] | None = None
        self._last_run_id: str | None = None
        self._ensure_summary_header()

    @property
    def jsonl_path(self) -> Path:
        return self._jsonl_path

    @property
    def summary_path(self) -> Path:
        return self._summary_path

    def set_strategy_log_path(self, path: Path) -> None:
        self._strategy_log_path = path

    def finalize_run_end_if_active(self, state: dict[str, Any], *, screen: str) -> bool:
        """GAME_OVER/VICTORY 时写入本局记录；已结算则跳过。"""
        if self._current is None:
            return False
        if screen not in {"GAME_OVER", "VICTORY"}:
            return False
        self.finalize_from_state(state, screen=screen)
        return True

    def observe_before_action(
        self,
        state: dict[str, Any],
        decision: StrategyDecision,
        *,
        screen: str,
    ) -> None:
        run_id = _state_run_id(state)
        if run_id and run_id != self._last_run_id and self._current is not None:
            self._finalize_current(state, outcome="interrupted", screen=screen)

        self._ensure_run(state, screen=screen)
        if self._current is None:
            return

        floor = _run_floor(state)
        if floor is not None:
            self._current["max_floor"] = max(
                _optional_int(self._current.get("max_floor")) or 0,
                floor,
            )
            self._current["last_floor"] = floor

        action = str(decision.action or "").strip().lower()
        record = self._build_action_record(state, decision, screen=screen, floor=floor)
        if record is not None:
            self._current.setdefault("events", []).append(record)

    def finalize_from_state(self, state: dict[str, Any], *, screen: str) -> None:
        if self._current is None:
            self._ensure_run(state, screen=screen)
        if self._current is None:
            return

        if screen == "VICTORY":
            self._finalize_current(state, outcome="victory", screen=screen)
            return

        game_over = state.get("game_over") or {}
        if isinstance(game_over, dict) and game_over.get("is_victory") is True:
            self._finalize_current(state, outcome="victory", screen=screen)
            return

        run = state.get("run") or {}
        if run.get("is_game_over") is True or screen == "GAME_OVER":
            self._finalize_current(state, outcome="death", screen=screen)

    def _ensure_run(self, state: dict[str, Any], *, screen: str = "") -> None:
        run = state.get("run") or {}
        run_id = _state_run_id(state)
        floor = _run_floor(state)
        character_id = _run_character_id(run)

        if self._current is not None:
            if run_id and run_id == self._current.get("run_id"):
                return
            if not run_id and floor is not None and character_id:
                if not self._current.get("character_id"):
                    self._current["character_id"] = character_id
                return

        if not run_id and floor is None and not character_id:
            return
        if screen in {"MAIN_MENU", "CHARACTER_SELECT"} and floor is None:
            return

        self._current = {
            "run_id": run_id or f"unknown_{datetime.now().strftime('%Y%m%d-%H%M%S')}",
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "character_id": character_id,
            "character_name": run.get("character_name"),
            "ascension": run.get("ascension"),
            "max_floor": floor or 0,
            "last_floor": floor,
            "events": [],
        }
        self._last_run_id = self._current["run_id"]

    def record_combat_end(self, record: dict[str, Any]) -> None:
        if self._current is None:
            return
        event = {
            "type": "combat_end",
            "floor": record.get("floor"),
            "screen": "COMBAT",
            "enemy_key": record.get("enemy_key"),
            "enemies": record.get("enemies") or [],
            "hp_start": record.get("hp_start"),
            "hp_end": record.get("hp_end"),
            "hp_loss": record.get("hp_loss"),
            "turns": record.get("turns"),
            "potions_used": record.get("potions_used"),
        }
        self._current.setdefault("events", []).append(event)

    def _build_action_record(
        self,
        state: dict[str, Any],
        decision: StrategyDecision,
        *,
        screen: str,
        floor: int | None,
    ) -> dict[str, Any] | None:
        action = str(decision.action or "").strip().lower()
        option_index = decision.option_index

        if action == "select_character":
            character = _pick_character(state, option_index)
            return {
                "type": "select_character",
                "floor": floor,
                "screen": screen,
                **character,
            }

        if action == "embark":
            return {"type": "run_start", "floor": floor, "screen": screen}

        if action == "choose_reward_card":
            card = _pick_reward_card(state, option_index)
            return {
                "type": "card_reward_pick",
                "floor": floor,
                "screen": screen,
                **card,
            }

        if action == "skip_reward_cards":
            return {"type": "card_reward_skip", "floor": floor, "screen": screen}

        if action == "select_deck_card":
            card = _pick_selection_card(state, option_index)
            selection = load_selection(state)
            kind = str(selection.get("kind") or "")
            prompt = str(selection.get("prompt") or "")
            intent = infer_deck_selection_intent(kind=kind, prompt=prompt)
            return {
                "type": f"deck_{intent}",
                "floor": floor,
                "screen": screen,
                "selection_kind": kind,
                "selection_prompt": prompt,
                **card,
            }

        if action == "buy_card":
            card = _pick_shop_card(state, option_index)
            return {"type": "shop_buy_card", "floor": floor, "screen": screen, **card}

        if action == "buy_relic":
            relic = _pick_shop_relic(state, option_index)
            return {"type": "shop_buy_relic", "floor": floor, "screen": screen, **relic}

        if action == "remove_card_at_shop":
            return {"type": "shop_remove_card", "floor": floor, "screen": screen}

        if action == "choose_rest_option":
            rest = _pick_rest_option(state, option_index)
            return {"type": "rest_choice", "floor": floor, "screen": screen, **rest}

        if action == "choose_map_node":
            node = _pick_map_node(state, option_index)
            return {"type": "map_choice", "floor": floor, "screen": screen, **node}

        return None

    def _finalize_current(
        self,
        state: dict[str, Any],
        *,
        outcome: str,
        screen: str,
    ) -> None:
        if self._current is None:
            return

        run = state.get("run") or {}
        game_over = state.get("game_over") or {}

        end_floor = (
            _optional_int(game_over.get("floor"))
            or _run_floor(run)
            or _optional_int(self._current.get("last_floor"))
            or _optional_int(self._current.get("max_floor"))
        )

        record: dict[str, Any] = {
            **self._current,
            "ended_at": datetime.now().isoformat(timespec="seconds"),
            "outcome": outcome,
            "end_screen": screen,
            "end_floor": end_floor,
            "death_floor": end_floor if outcome == "death" else None,
            "victory_floor": end_floor if outcome == "victory" else None,
            "max_floor": max(
                _optional_int(self._current.get("max_floor")) or 0,
                end_floor or 0,
            ),
            "final_hp": _run_hp(run),
            "final_gold": run.get("gold"),
            "final_deck": _summarize_deck(run.get("deck") or []),
            "final_relics": _summarize_relics(run.get("relics") or []),
            "strategy_log": str(self._strategy_log_path) if self._strategy_log_path else None,
            "card_picks": [
                event for event in self._current.get("events", [])
                if event.get("type") in {
                    "card_reward_pick",
                    "shop_buy_card",
                    "deck_upgrade",
                    "deck_enchant",
                }
            ],
            "deck_removals": [
                event for event in self._current.get("events", [])
                if event.get("type") in {"deck_remove", "shop_remove_card"}
            ],
        }

        self._append_jsonl(record)
        self._append_summary(record)
        self._current = None

    def _append_jsonl(self, record: dict[str, Any]) -> None:
        with self._jsonl_path.open("a", encoding="utf-8") as handle:
            handle.write(dumps_json(record) + "\n")

    def _ensure_summary_header(self) -> None:
        if self._summary_path.exists():
            return
        self._summary_path.write_text(
            "# 对局历史摘要\n\n"
            "用于回顾选牌、阵亡楼层、最终牌组，方便迭代 `config/decision_points.json`。\n\n"
            "完整结构化数据见同目录 `run_history.jsonl`。\n\n---\n\n",
            encoding="utf-8",
        )

    def _append_summary(self, record: dict[str, Any]) -> None:
        outcome = record.get("outcome", "?")
        outcome_label = {
            "victory": "通关",
            "death": "阵亡",
            "interrupted": "中断",
        }.get(str(outcome), str(outcome))

        floor = record.get("end_floor") or record.get("max_floor") or "?"
        character = record.get("character_name") or record.get("character_id") or "?"
        ascension = record.get("ascension")
        asc_text = f" A{ascension}" if ascension is not None else ""

        lines = [
            f"## {record.get('started_at', '?')} — {outcome_label} 第{floor}层",
            "",
            f"- 角色: {character}{asc_text}",
            f"- 结果: {outcome_label}（{record.get('end_screen', '?')}）",
            f"- 阵亡/结束楼层: {floor}",
            f"- 最终生命: {record.get('final_hp', '?')}",
            f"- 最终金币: {record.get('final_gold', '?')}",
        ]

        picks = record.get("card_picks") or []
        if picks:
            lines.append("- 选牌记录:")
            for pick in picks:
                label = pick.get("name") or pick.get("card_id") or "?"
                pick_floor = pick.get("floor", "?")
                pick_type = pick.get("type", "pick")
                lines.append(f"  - 第{pick_floor}层 [{pick_type}] {label}")

        removals = record.get("deck_removals") or []
        if removals:
            lines.append("- 删牌记录:")
            for item in removals:
                label = item.get("name") or item.get("card_id") or item.get("type")
                item_floor = item.get("floor", "?")
                lines.append(f"  - 第{item_floor}层 {label}")

        deck = record.get("final_deck") or []
        if deck:
            deck_text = ", ".join(
                f"{card.get('name') or card.get('card_id') or '?'}"
                f"{'+' if card.get('upgraded') else ''}"
                for card in deck[:40]
            )
            if len(deck) > 40:
                deck_text += f" …共{len(deck)}张"
            lines.append(f"- 最终牌组: {deck_text}")

        relics = record.get("final_relics") or []
        if relics:
            lines.append(
                "- 最终遗物: "
                + ", ".join(relic.get("name") or relic.get("relic_id") or "?" for relic in relics)
            )

        if record.get("strategy_log"):
            lines.append(f"- 详细日志: `{record['strategy_log']}`")

        lines.extend(["", "---", ""])
        with self._summary_path.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")


def _state_run_id(state: dict[str, Any]) -> str | None:
    run_id = state.get("run_id")
    if run_id:
        return str(run_id)
    session = state.get("session") or {}
    if isinstance(session, dict) and session.get("phase") == "run":
        return str(state.get("run_id") or "")
    return None


def _run_floor(run_or_state: dict[str, Any]) -> int | None:
    if "floor" in run_or_state:
        return _optional_int(run_or_state.get("floor"))
    run = run_or_state.get("run") if isinstance(run_or_state.get("run"), dict) else None
    if run:
        return _optional_int(run.get("floor"))
    return None


def _run_character_id(run: dict[str, Any]) -> str | None:
    character_id = run.get("character_id")
    if character_id:
        return str(character_id)
    player = run.get("player")
    if isinstance(player, dict) and player.get("character_id"):
        return str(player.get("character_id"))
    return None


def _run_hp(run: dict[str, Any]) -> Any:
    player = run.get("player")
    if isinstance(player, dict):
        hp = player.get("current_hp")
        if hp is not None:
            return hp
    return run.get("current_hp")


def _pick_by_index(items: Any, option_index: int | None) -> dict[str, Any] | None:
    if not isinstance(items, list) or option_index is None:
        return None
    for item in items:
        if not isinstance(item, dict):
            continue
        index = _optional_int(item.get("index"))
        if index is None:
            index = _optional_int(item.get("i"))
        if index == option_index:
            return item
    if 0 <= option_index < len(items) and isinstance(items[option_index], dict):
        return items[option_index]
    return None


def _summarize_card(card: dict[str, Any] | None) -> dict[str, Any]:
    if not card:
        return {}
    return {
        "card_id": card.get("card_id"),
        "name": card.get("name"),
        "upgraded": card.get("upgraded"),
        "option_index": card.get("index", card.get("i")),
    }


def _pick_character(state: dict[str, Any], option_index: int | None) -> dict[str, Any]:
    payload = state.get("character_select") or {}
    picked = _pick_by_index(payload.get("characters") or [], option_index)
    if not picked:
        return {"option_index": option_index}
    return {
        "character_id": picked.get("character_id"),
        "character_name": picked.get("name"),
        "option_index": option_index,
    }


def _pick_reward_card(state: dict[str, Any], option_index: int | None) -> dict[str, Any]:
    reward = state.get("reward") or {}
    cards = reward.get("cards") or reward.get("card_options") or []
    return _summarize_card(_pick_by_index(cards, option_index))


def _pick_selection_card(state: dict[str, Any], option_index: int | None) -> dict[str, Any]:
    selection = load_selection(state)
    return _summarize_card(_pick_by_index(selection.get("cards") or [], option_index))


def _pick_shop_card(state: dict[str, Any], option_index: int | None) -> dict[str, Any]:
    shop = state.get("shop") or {}
    card = _pick_by_index(shop.get("cards") or [], option_index)
    if not card:
        return {"option_index": option_index}
    summary = _summarize_card(card)
    summary["price"] = card.get("price")
    return summary


def _pick_shop_relic(state: dict[str, Any], option_index: int | None) -> dict[str, Any]:
    shop = state.get("shop") or {}
    relic = _pick_by_index(shop.get("relics") or [], option_index)
    if not relic:
        return {"option_index": option_index}
    return {
        "relic_id": relic.get("relic_id"),
        "name": relic.get("name"),
        "price": relic.get("price"),
        "option_index": option_index,
    }


def _pick_rest_option(state: dict[str, Any], option_index: int | None) -> dict[str, Any]:
    rest = state.get("rest") or {}
    option = _pick_by_index(rest.get("options") or [], option_index)
    if not option:
        return {"option_index": option_index}
    return {
        "option_id": option.get("option_id"),
        "title": option.get("title"),
        "option_index": option_index,
    }


def _pick_map_node(state: dict[str, Any], option_index: int | None) -> dict[str, Any]:
    map_data = state.get("map") or {}
    node = _pick_by_index(map_data.get("available_nodes") or [], option_index)
    if not node:
        return {"option_index": option_index}
    return {
        "node_type": node.get("node_type") or node.get("type"),
        "label": node.get("label") or node.get("name"),
        "option_index": option_index,
    }


def _summarize_deck(deck: list[Any]) -> list[dict[str, Any]]:
    summary: list[dict[str, Any]] = []
    for card in deck:
        if not isinstance(card, dict):
            continue
        summary.append({
            "card_id": card.get("card_id"),
            "name": card.get("name"),
            "upgraded": card.get("upgraded"),
        })
    return summary


def _summarize_relics(relics: list[Any]) -> list[dict[str, Any]]:
    summary: list[dict[str, Any]] = []
    for relic in relics:
        if not isinstance(relic, dict):
            continue
        summary.append({
            "relic_id": relic.get("relic_id"),
            "name": relic.get("name"),
        })
    return summary


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None
