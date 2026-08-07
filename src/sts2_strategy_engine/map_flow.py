from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .auto_action import AutoAction


# 数值越小越优先（用于单步 tie-break）
NODE_TYPE_PRIORITY: dict[str, int] = {
    "rest": 0,
    "event": 1,
    "treasure": 2,
    "shop": 3,
    "monster": 4,
    "unknown": 5,
    "elite": 6,
    "boss": 7,
}

SHOP_GOLD_HIGH = 300
SHOP_GOLD_MEDIUM = 230
SHOP_GOLD_LOW = 180
REST_ROUTE_BASE_COST = -3.8
EVENT_ROUTE_COST = -2.6


@dataclass
class RoutePlan:
    """从当前位置到 Boss 的整层路线（坐标序列，不含当前站）。"""

    steps: list[tuple[int, int]] = field(default_factory=list)
    map_generation_count: int | None = None
    origin: tuple[int, int] | None = None
    hp_at_plan: int | None = None
    floor_at_plan: int | None = None
    gold_at_plan: int | None = None
    summary: str = ""


class MapFlow:
    """地图选路：进层时规划整层路线，之后按计划前进。"""

    def __init__(self) -> None:
        self._plan = RoutePlan()

    def reset_on_new_run(self) -> None:
        self._plan = RoutePlan()

    def try_handle(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> AutoAction | None:
        if str(state.get("screen", "")) != "MAP":
            return None
        if is_map_waiting(state):
            return None

        names = {_action_name(item) for item in actions}
        if "choose_map_node" not in names:
            return None

        map_data = state.get("map") or {}
        run = state.get("run") or {}
        available = [
            node for node in (map_data.get("available_nodes") or [])
            if isinstance(node, dict) and _optional_int(node.get("index")) is not None
        ]
        if not available:
            return None

        if len(available) == 1:
            node = available[0]
            return _choose_node(node, reason="只有一条路，直接前进")

        self._ensure_route_plan(state, map_data, run, force=_should_replan_at_entry(map_data))

        pick = _pick_node_from_plan(available, self._plan.steps)
        if pick is None:
            self._ensure_route_plan(state, map_data, run, force=True)
            pick = _pick_node_from_plan(available, self._plan.steps)

        if pick is None:
            pick = min(
                available,
                key=lambda node: score_available_node(node, map_data, run),
            )

        node_type = normalize_node_type(str(pick.get("node_type") or ""))
        plan_hint = ""
        if self._plan.summary:
            plan_hint = f"；{self._plan.summary}"
        return _choose_node(
            pick,
            reason=f"按计划选路：{node_type}{plan_hint}",
        )

    def _ensure_route_plan(
        self,
        state: dict[str, Any],
        map_data: dict[str, Any],
        run: dict[str, Any],
        *,
        force: bool,
    ) -> None:
        current = _current_coord(map_data)
        if current is None:
            return

        map_gen = _optional_int(map_data.get("map_generation_count"))
        hp = _player_hp(run)
        floor = _optional_int(run.get("floor"))
        gold = _optional_int(run.get("gold")) or 0

        if not force and self._plan.steps and self._plan.origin == current:
            if map_gen is not None and self._plan.map_generation_count == map_gen:
                next_step = self._plan.steps[0] if self._plan.steps else None
                if next_step is None or _coord_in_available(map_data, next_step):
                    if not _should_replan_for_gold(self._plan.gold_at_plan, gold):
                        return

        steps, summary = plan_floor_route(map_data, run)
        self._plan = RoutePlan(
            steps=steps,
            map_generation_count=map_gen,
            origin=current,
            hp_at_plan=hp,
            floor_at_plan=floor,
            gold_at_plan=gold,
            summary=summary,
        )

    def advance_plan_after_move(self, target_coord: tuple[int, int] | None) -> None:
        if target_coord is None or not self._plan.steps:
            return
        if self._plan.steps[0] == target_coord:
            self._plan.steps = self._plan.steps[1:]


def build_map_summary(state: dict[str, Any]) -> dict[str, Any]:
    map_data = state.get("map") or {}
    run = state.get("run") or {}
    available: list[dict[str, Any]] = []
    for node in map_data.get("available_nodes") or []:
        if not isinstance(node, dict):
            continue
        available.append({
            "index": node.get("index"),
            "node_type": node.get("node_type"),
            "normalized_type": normalize_node_type(str(node.get("node_type") or "")),
            "row": node.get("row"),
            "col": node.get("col"),
            "state": node.get("state"),
            "route_score": round(score_available_node(node, map_data, run), 2),
        })
    available.sort(key=lambda item: item.get("route_score", 99))

    steps, summary = plan_floor_route(map_data, run)
    return {
        "gold": run.get("gold"),
        "hp": _player_hp(run),
        "floor": run.get("floor"),
        "act": run.get("act"),
        "is_traveling": map_data.get("is_traveling"),
        "is_travel_enabled": map_data.get("is_travel_enabled"),
        "boss_node": map_data.get("boss_node"),
        "planned_route": [
            {"row": row, "col": col, "node_type": _node_type_at(map_data, row, col)}
            for row, col in steps[:8]
        ],
        "plan_summary": summary,
        "available_nodes": available,
    }


def plan_floor_route(
    map_data: dict[str, Any],
    run: dict[str, Any],
) -> tuple[list[tuple[int, int]], str]:
    """从当前位置规划到 Boss 的整层最优路线。"""
    graph = _build_node_graph(map_data)
    current = _current_coord(map_data)
    boss = _boss_coord(map_data)
    if current is None or boss is None or current not in graph:
        return [], "无法读取当前位置或 Boss"

    hp = _player_hp(run)
    gold = _optional_int(run.get("gold")) or 0
    memo: dict[tuple[int, int], tuple[float, list[tuple[int, int]]]] = {}

    def best_from(coord: tuple[int, int]) -> tuple[float, list[tuple[int, int]]]:
        if coord in memo:
            return memo[coord]
        if coord == boss:
            memo[coord] = (0.0, [])
            return memo[coord]

        node = graph.get(coord)
        if node is None:
            memo[coord] = (float("inf"), [])
            return memo[coord]

        best_cost = float("inf")
        best_path: list[tuple[int, int]] = []
        for child in _child_coords(node):
            if child not in graph:
                continue
            tail_cost, tail_path = best_from(child)
            step_cost = node_route_cost(graph[child], hp=hp, gold=gold)
            total = step_cost + tail_cost
            if total < best_cost or (
                total == best_cost
                and _path_tiebreak(graph, [child, *tail_path], gold=gold)
                < _path_tiebreak(graph, best_path, gold=gold)
            ):
                best_cost = total
                best_path = [child, *tail_path]

        memo[coord] = (best_cost, best_path)
        return memo[coord]

    _, path = best_from(current)
    if not path:
        return [], "未找到通往 Boss 的路线"

    counts = _count_types_on_path(graph, path)
    summary = (
        f"整层规划 {len(path)} 步："
        f"火堆×{counts['rest']} 商店×{counts['shop']} 问号×{counts['event']} 精英×{counts['elite']}"
    )
    if gold >= SHOP_GOLD_MEDIUM and counts["shop"] == 0:
        summary += "（钱多但本路线无商店，已尽量兼顾）"
    return path, summary


def score_available_node(
    node: dict[str, Any],
    map_data: dict[str, Any],
    run: dict[str, Any],
) -> float:
    """单步评分（仅作兜底）；数值越小越优先。"""
    node_type = normalize_node_type(str(node.get("node_type") or ""))
    score = float(NODE_TYPE_PRIORITY.get(node_type, 9))

    row = _optional_int(node.get("row"))
    col = _optional_int(node.get("col"))
    hp = _player_hp(run)
    gold = _optional_int(run.get("gold")) or 0

    if row is not None and col is not None:
        graph = _build_node_graph(map_data)
        coord = (row, col)
        if coord in graph:
            _, tail = _best_path_from_coord(graph, coord, _boss_coord(map_data), hp, gold)
            if tail:
                score += sum(node_route_cost(graph[c], hp=hp, gold=gold) for c in tail[:4]) * 0.15
        future = _count_future_node_types(map_data, row, col, depth=8)
        score -= future.get("rest", 0) * 0.7
        score -= future.get("event", 0) * 0.35
        score -= future.get("shop", 0) * _future_shop_weight(gold)
        score += future.get("elite", 0) * 0.55

    if node_type == "elite":
        if hp < 20:
            score += 10.0
        elif hp < 40:
            score += 5.0
        else:
            score += 1.5

    if node_type == "shop":
        score -= _shop_node_bonus(gold)

    if node_type == "rest":
        score -= 1.4
        if hp < 40:
            score -= 0.8

    if node_type == "event":
        score -= 1.0

    return score


def normalize_node_type(raw: str) -> str:
    text = str(raw or "").strip().upper()
    if not text:
        return "unknown"
    if "REST" in text:
        return "rest"
    if text in {"EVENT", "UNKNOWN"} or "EVENT" in text:
        return "event"
    if text == "SHOP":
        return "shop"
    if text == "ELITE":
        return "elite"
    if text == "MONSTER":
        return "monster"
    if text == "TREASURE":
        return "treasure"
    if text == "BOSS":
        return "boss"
    return "unknown"


def node_route_cost(node: dict[str, Any], *, hp: int, gold: int) -> float:
    node_type = normalize_node_type(str(node.get("node_type") or ""))
    if node_type == "rest":
        cost = REST_ROUTE_BASE_COST
        if hp < 40:
            cost -= 0.6
        elif hp < 60:
            cost -= 0.3
        return cost
    if node_type == "event":
        return EVENT_ROUTE_COST
    if node_type == "treasure":
        return -1.2
    if node_type == "shop":
        return _shop_route_cost(gold)
    if node_type == "elite":
        if hp < 20:
            return 9.0
        if hp < 40:
            return 5.0
        return 1.8
    if node_type == "monster":
        return 0.2
    if node_type == "unknown":
        return -1.2
    if node_type == "boss":
        return 0.0
    return 1.0


def _shop_route_cost(gold: int) -> float:
    """金币越多，商店在整层规划里越值得绕路。"""
    if gold >= SHOP_GOLD_HIGH:
        return -2.9
    if gold >= SHOP_GOLD_MEDIUM:
        return -2.4
    if gold >= SHOP_GOLD_LOW:
        return -1.4
    return 0.6


def _shop_node_bonus(gold: int) -> float:
    if gold >= SHOP_GOLD_HIGH:
        return 3.2
    if gold >= SHOP_GOLD_MEDIUM:
        return 2.6
    if gold >= SHOP_GOLD_LOW:
        return 1.4
    return 0.0


def _future_shop_weight(gold: int) -> float:
    if gold >= SHOP_GOLD_HIGH:
        return 0.75
    if gold >= SHOP_GOLD_MEDIUM:
        return 0.6
    if gold >= SHOP_GOLD_LOW:
        return 0.35
    return 0.1


def _should_replan_for_gold(old_gold: int | None, new_gold: int) -> bool:
    """金币跨过商店优先阈值时，重新规划剩余路线。"""
    old = old_gold or 0
    thresholds = (SHOP_GOLD_LOW, SHOP_GOLD_MEDIUM, SHOP_GOLD_HIGH)
    old_band = sum(1 for t in thresholds if old >= t)
    new_band = sum(1 for t in thresholds if new_gold >= t)
    return old_band != new_band


def is_last_rest_before_boss(state: dict[str, Any]) -> bool:
    """当前位置到 Boss 的优先后续路线中，是否已没有更多火堆。"""
    map_data = state.get("map") or {}
    run = state.get("run") or {}
    graph = _build_node_graph(map_data)
    current = _current_coord(map_data)
    boss = _boss_coord(map_data)
    if current is None or boss is None or current not in graph:
        return False

    hp = _player_hp(run)
    gold = _optional_int(run.get("gold")) or 0
    _, path = _best_path_from_coord(graph, current, boss, hp, gold)
    if not path and current != boss:
        return False
    counts = _count_types_on_path(graph, path)
    return counts.get("rest", 0) == 0


def is_map_waiting(state: dict[str, Any]) -> bool:
    if str(state.get("screen", "")) != "MAP":
        return False
    map_data = state.get("map") or {}
    if map_data.get("is_traveling") is True:
        return True
    if map_data.get("is_travel_enabled") is False:
        return True
    return False


def _should_replan_at_entry(map_data: dict[str, Any]) -> bool:
    current = _current_coord(map_data)
    start = _coord_from_payload(map_data.get("starting_node"))
    if current is None:
        return True
    if start is not None and current == start:
        return True
    row = current[0]
    return row <= 1


def _pick_node_from_plan(
    available: list[dict[str, Any]],
    plan_steps: list[tuple[int, int]],
) -> dict[str, Any] | None:
    if not plan_steps:
        return None
    target = plan_steps[0]
    for node in available:
        row = _optional_int(node.get("row"))
        col = _optional_int(node.get("col"))
        if row is not None and col is not None and (row, col) == target:
            return node
    return None


def _coord_in_available(map_data: dict[str, Any], coord: tuple[int, int]) -> bool:
    for node in map_data.get("available_nodes") or []:
        if not isinstance(node, dict):
            continue
        row = _optional_int(node.get("row"))
        col = _optional_int(node.get("col"))
        if row is not None and col is not None and (row, col) == coord:
            return True
    return False


def _best_path_from_coord(
    graph: dict[tuple[int, int], dict[str, Any]],
    start: tuple[int, int],
    boss: tuple[int, int] | None,
    hp: int,
    gold: int,
) -> tuple[float, list[tuple[int, int]]]:
    if boss is None or start not in graph:
        return float("inf"), []
    memo: dict[tuple[int, int], tuple[float, list[tuple[int, int]]]] = {}

    def best_from(coord: tuple[int, int]) -> tuple[float, list[tuple[int, int]]]:
        if coord in memo:
            return memo[coord]
        if coord == boss:
            memo[coord] = (0.0, [])
            return memo[coord]
        node = graph.get(coord)
        if node is None:
            memo[coord] = (float("inf"), [])
            return memo[coord]
        best_cost = float("inf")
        best_path: list[tuple[int, int]] = []
        for child in _child_coords(node):
            if child not in graph:
                continue
            tail_cost, tail_path = best_from(child)
            total = node_route_cost(graph[child], hp=hp, gold=gold) + tail_cost
            if total < best_cost or (
                total == best_cost
                and _path_tiebreak(graph, [child, *tail_path], gold=gold)
                < _path_tiebreak(graph, best_path, gold=gold)
            ):
                best_cost = total
                best_path = [child, *tail_path]
        memo[coord] = (best_cost, best_path)
        return memo[coord]

    return best_from(start)


def _path_tiebreak(
    graph: dict[tuple[int, int], dict[str, Any]],
    path: list[tuple[int, int]],
    *,
    gold: int = 0,
) -> tuple[int, int, int, int]:
    rests = events = shops = elites = 0
    for coord in path:
        node_type = normalize_node_type(str(graph.get(coord, {}).get("node_type") or ""))
        if node_type == "rest":
            rests += 1
        elif node_type == "event":
            events += 1
        elif node_type == "shop":
            shops += 1
        elif node_type == "elite":
            elites += 1
        elif node_type == "unknown":
            events += 1

    if gold >= SHOP_GOLD_MEDIUM:
        return (-rests, -shops, -events, elites)
    if gold >= SHOP_GOLD_LOW:
        return (-rests, -events, -shops, elites)
    return (-rests, -events, elites, shops)


def _count_types_on_path(
    graph: dict[tuple[int, int], dict[str, Any]],
    path: list[tuple[int, int]],
) -> dict[str, int]:
    counts = {"rest": 0, "event": 0, "elite": 0, "shop": 0, "monster": 0}
    for coord in path:
        node_type = normalize_node_type(str(graph.get(coord, {}).get("node_type") or ""))
        if node_type in counts:
            counts[node_type] += 1
        elif node_type == "unknown":
            counts["event"] += 1
    return counts


def _count_future_node_types(
    map_data: dict[str, Any],
    row: int,
    col: int,
    *,
    depth: int,
) -> dict[str, int]:
    graph = _build_node_graph(map_data)
    counts: dict[str, int] = {"rest": 0, "event": 0, "elite": 0, "shop": 0}
    visited: set[tuple[int, int]] = set()
    frontier: list[tuple[int, int, int]] = [(row, col, 0)]

    while frontier:
        r, c, d = frontier.pop(0)
        if (r, c) in visited or d > depth:
            continue
        visited.add((r, c))

        node = graph.get((r, c))
        if node is None:
            continue

        if d > 0:
            node_type = normalize_node_type(str(node.get("node_type") or ""))
            if node_type == "rest":
                counts["rest"] += 1
            elif node_type == "event":
                counts["event"] += 1
            elif node_type == "elite":
                counts["elite"] += 1
            elif node_type == "shop":
                counts["shop"] += 1
            elif node_type == "unknown":
                counts["event"] += 1

        if d == depth:
            continue

        for child in _child_coords(node):
            frontier.append((child[0], child[1], d + 1))

    return counts


def estimate_upcoming_shops(state: dict[str, Any], *, depth: int = 8) -> tuple[int, str]:
    """估算当前路线前方还有多少商店（供事件选金币等决策）。"""
    map_data = state.get("map") or {}
    run = state.get("run") or {}
    current = _current_coord(map_data)
    bfs_count = 0
    if current is not None:
        bfs_count = _count_future_node_types(
            map_data,
            current[0],
            current[1],
            depth=depth,
        ).get("shop", 0)

    planned_shops = 0
    steps, _ = plan_floor_route(map_data, run)
    for row, col in steps[:6]:
        if normalize_node_type(_node_type_at(map_data, row, col)) == "shop":
            planned_shops += 1

    count = max(bfs_count, planned_shops)
    if planned_shops > 0:
        hint = f"规划路线含{planned_shops}个商店"
    elif bfs_count > 0:
        hint = f"前方约{bfs_count}个商店"
    else:
        hint = "近期无商店"
    return count, hint


def _build_node_graph(map_data: dict[str, Any]) -> dict[tuple[int, int], dict[str, Any]]:
    graph: dict[tuple[int, int], dict[str, Any]] = {}
    for node in map_data.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        row = _optional_int(node.get("row"))
        col = _optional_int(node.get("col"))
        if row is None or col is None:
            continue
        graph[(row, col)] = node
    return graph


def _child_coords(node: dict[str, Any]) -> list[tuple[int, int]]:
    coords: list[tuple[int, int]] = []
    for child in node.get("children") or []:
        if not isinstance(child, dict):
            continue
        row = _optional_int(child.get("row"))
        col = _optional_int(child.get("col"))
        if row is not None and col is not None:
            coords.append((row, col))
    return coords


def _current_coord(map_data: dict[str, Any]) -> tuple[int, int] | None:
    return _coord_from_payload(map_data.get("current_node"))


def _boss_coord(map_data: dict[str, Any]) -> tuple[int, int] | None:
    return _coord_from_payload(map_data.get("boss_node"))


def _coord_from_payload(payload: Any) -> tuple[int, int] | None:
    if not isinstance(payload, dict):
        return None
    row = _optional_int(payload.get("row"))
    col = _optional_int(payload.get("col"))
    if row is None or col is None:
        return None
    return row, col


def _node_type_at(map_data: dict[str, Any], row: int, col: int) -> str:
    for node in map_data.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        if _optional_int(node.get("row")) == row and _optional_int(node.get("col")) == col:
            return str(node.get("node_type") or "")
    return ""


def _choose_node(node: dict[str, Any], *, reason: str) -> AutoAction:
    index = _optional_int(node.get("index"))
    node_type = str(node.get("node_type") or "?")
    return AutoAction(
        action="choose_map_node",
        option_index=index,
        reason=f"{reason} → {node_type} (index={index})",
    )


def _player_hp(run: dict[str, Any]) -> int:
    player = run.get("player")
    if isinstance(player, dict):
        hp = _optional_int(player.get("current_hp"))
        if hp is not None:
            return hp
    return _optional_int(run.get("current_hp")) or 100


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
