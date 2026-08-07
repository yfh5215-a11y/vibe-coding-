from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from openai import OpenAI, RateLimitError

from .action_utils import filter_actions_for_ai, legal_action_names, ACTIONS_REQUIRING_OPTION_INDEX, extract_action_name
from .card_ref import (
    build_combat_context_summary,
    expand_available_actions,
    iter_hand_cards,
    state_hand_has_card_id,
)
from .config import Settings
from .rag import RagRetriever, RagResult, build_rag_prompt_section
from .reward_flow import build_reward_summary
from .shop_flow import build_shop_summary
from .turn_plan import TurnPlan, finalize_turn_plan, parse_turn_plan
from .utf8_io import dumps_json

if TYPE_CHECKING:
    from .strategy_log import StrategyLogger


@dataclass(slots=True)
class StrategyDecision:
    action: str
    card_index: int | None = None
    target_index: int | None = None
    option_index: int | None = None
    reason: str = ""
    screen_summary: str = ""
    options_considered: list[dict[str, Any]] = field(default_factory=list)
    decision_point_analysis: list[dict[str, Any]] = field(default_factory=list)
    rejected_alternative: str = ""
    risk: str = ""
    follow_up_plan: str = ""


class StrategyEngine:
    """读取 config/decision_points.json，调用 AI 按策略做决策。"""

    def __init__(
        self,
        settings: Settings,
        config_path: Path | None = None,
        *,
        logger: StrategyLogger | None = None,
    ) -> None:
        self._settings = settings
        self._client = OpenAI(api_key=settings.openai_api_key, base_url=settings.openai_base_url)
        self._config_path = config_path or _default_config_path()
        self._strategy = self._load_strategy(self._config_path)
        self._logger = logger
        self._rag = RagRetriever(
            enabled=settings.use_rag,
            max_chars=settings.rag_max_chars,
        )
        self._last_rag_result: RagResult | None = None

    @property
    def config_path(self) -> Path:
        return self._config_path

    @property
    def goal(self) -> str:
        return str(self._strategy.get("goal", "稳定通关"))

    def reload_strategy(self) -> None:
        self._strategy = self._load_strategy(self._config_path)
        self._rag.reload()

    @property
    def last_rag_result(self) -> RagResult | None:
        return self._last_rag_result

    def decide(
        self,
        state: dict[str, Any],
        available_actions: list[dict[str, Any]],
        *,
        screen_playbook: str = "",
    ) -> StrategyDecision:
        ai_actions = filter_actions_for_ai(state, available_actions)
        points = self._collect_points(str(state.get("screen", "UNKNOWN")))
        rag_result = self._retrieve_rag(state, ai_actions, context="decide")
        response = self._chat_completion(
            model=self._settings.openai_model,
            temperature=0.2,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": self._system_prompt(points)},
                {"role": "user", "content": self._user_prompt(
                    state, ai_actions, points, screen_playbook, rag_result=rag_result
                )},
            ],
        )
        parsed = json.loads(response.choices[0].message.content or "{}")
        return self._parse(parsed, ai_actions)

    def plan_turn(
        self,
        state: dict[str, Any],
        available_actions: list[dict[str, Any]],
        *,
        screen_playbook: str = "",
    ) -> TurnPlan:
        screen = str(state.get("screen", "UNKNOWN"))
        if screen != "COMBAT":
            raise ValueError("plan_turn 只能在战斗界面使用")

        ai_actions = filter_actions_for_ai(state, available_actions)
        if "play_card" not in legal_action_names(ai_actions) and "end_turn" not in legal_action_names(ai_actions):
            raise ValueError("当前不是可出牌战斗回合，请等待状态稳定")

        points = self._collect_points(screen)
        rag_result = self._retrieve_rag(state, ai_actions, context="plan_turn")
        response = self._chat_completion(
            model=self._settings.openai_model,
            temperature=0.2,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": self._turn_plan_system_prompt(points)},
                {"role": "user", "content": self._turn_plan_user_prompt(
                    state, ai_actions, points, screen_playbook, rag_result=rag_result
                )},
            ],
        )
        parsed = json.loads(response.choices[0].message.content or "{}")
        plan = parse_turn_plan(parsed)
        return finalize_turn_plan(plan, state)

    def _chat_completion(self, **kwargs: Any) -> Any:
        last_error: Exception | None = None
        for attempt in range(5):
            try:
                return self._client.chat.completions.create(**kwargs)
            except RateLimitError as exc:
                last_error = exc
                wait_seconds = _rate_limit_wait_seconds(str(exc), attempt)
                time.sleep(wait_seconds)
        if last_error is not None:
            raise last_error
        raise RuntimeError("OpenAI 请求失败")

    def _turn_plan_system_prompt(self, points: list[dict[str, Any]]) -> str:
        text = "\n".join(
            f"- [{p.get('id', '?')}] {p.get('title', '')}（{p.get('weight', '中')}）: {p.get('description', '')}"
            for p in points
        ) or "- 按通用高阶战斗思路规划。"
        return f"""
你是《杀戮尖塔 2》战斗回合规划 AI。总目标：{self.goal}

请为【当前整个玩家回合】制定完整 action 计划，而不是只规划一步。

必须考虑的策略要点：
{text}

硬性规则：
1. 只使用当前合法操作里存在的 action 名称。
2. 任何时候禁止 save_and_quit、abandon_run；禁止因怕掉血/防御不够而想重开。
3. 最高优先：用当前能量尽量 play_card，最后 end_turn。普通小怪 defense_priority=high 时优先格挡减战损；精英/Boss defense_priority=moderate 时攻防并用，不能只防御不输出，但权重低于小怪。
4. 精英残血且本回合无法斩杀时：读 next_turn_kill_projection；若下回合抽牌堆估算伤害可击杀，则当轮适当防御活到下回合斩杀。
5. 就算 end_turn 会死，也要先 play_card 再用完能量，最后 end_turn。
6. 禁止在仍有能量且还有可出牌时 end_turn；必须阅读 turn_energy_plan（hand_total、playable_cards、energy）。
7. turn_plan 必须覆盖本回合所有应打出的牌，不要只打一张就 end_turn。
8. 只有本回合能斩杀时，斩杀与「尽量出牌」同级最高优先；多敌人时优先斩杀 has_attack_intent=true 的敌人。若 lethal_analysis.recommended_kill_line.can_kill=true，必须按 sequence 顺序执行，不要拆成 Bash+Strike 却漏算易伤后伤害。
9. 本回合无法击杀任何敌人时，集中伤害打 current_hp+block 最低的目标（见 multi_enemy_targeting）；同族小队(Kin Follower/Priest)必须从左到右按 index 集火，不要先打大体型 Priest。
10. 手牌有顺序依赖牌（turn_order_planning）时：必须严格按 suggested_play_order 出牌；有邪眼时先打破灭/消耗牌再打邪眼（双倍格挡），最后才打普通防御；读 dynamic_values 与 projected_if_optimal_order。
11. 同等费用优先打出数值更高的一张（格挡或伤害更大者优先，如邪眼优先于防御）。
12. 读 status_card_planning：非虚无状态/诅咒牌优先消耗或弃置；可打出并消耗的状态牌先清掉（黏液 SLIMED 例外——优先打攻击牌，能量富余或回合末再打黏液）；抽牌堆顶是状态牌时优先用破灭；虚无状态牌回合末自动消散，不必浪费能量。
13. 读 insatiable_sandpit_planning：无厌沙虫战沙坑归零即死；狂乱逃离(FRANTIC_ESCAPE)使沙坑+1延缓死亡，沙坑≤2 时必须在 end_turn 前打出（仅次于本回合斩杀）。
14. play_card 必须写 card_id（与手牌 card_id 完全一致）；需要目标时写 target（如 enemy_0，优先 recommended_target_index）。
15. 手牌里若有多张相同 card_id，必须额外写 card_index 区分。
16. 仅当手牌没有 card_id 时，才退回用 card 写显示名。
17. 计划最后一步必须是 end_turn。
18. 不要规划敌人回合的操作。
19. 用中文写 reasoning_summary 和每一步 reason。

必须返回严格 JSON：
{{
  "mode": "turn_plan",
  "reasoning_summary": "本回合总体思路",
  "actions": [
    {{
      "action": "play_card",
      "card_id": "STRIKE_IRONCLAD",
      "target": "enemy_0",
      "reason": "先造成伤害"
    }},
    {{
      "action": "end_turn",
      "reason": "能量用完，结束回合"
    }}
  ]
}}
""".strip()

    def _retrieve_rag(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
        *,
        context: str,
    ) -> RagResult:
        result = self._rag.retrieve(state, actions)
        self._last_rag_result = result
        if self._logger is not None:
            self._logger.log_rag_retrieval(
                screen=str(state.get("screen", "UNKNOWN")),
                result=result,
                context=context,
            )
        return result

    def _turn_plan_user_prompt(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
        points: list[dict[str, Any]],
        screen_playbook: str = "",
        *,
        rag_result: RagResult | None = None,
    ) -> str:
        compact = {k: state.get(k) for k in (
            "session", "screen", "run", "combat", "modal", "card_selection",
        )}
        combat_context = build_combat_context_summary(state)
        expanded_actions = expand_available_actions(state, actions)
        playable_options = [
            item for item in expanded_actions
            if extract_action_name(item) == "play_card"
        ]
        card_id_rule = (
            "手牌含稳定 card_id：play_card 必须用 card_id，不要用显示名。"
            if state_hand_has_card_id(state)
            else "手牌无 card_id：play_card 可用 card 写显示名（中/英/升级版）。"
        )
        parts = [
            f"游戏状态：\n{dumps_json(compact, indent=2)}",
            f"战斗决策上下文：\n{dumps_json(combat_context, indent=2)}",
            f"当前可出牌列表（共 {len(playable_options)} 项，含 card_index）：\n{dumps_json(playable_options, indent=2)}",
            card_id_rule,
            f"策略要点：\n{dumps_json(points, indent=2)}",
            f"当前合法操作（已过滤 save_and_quit/abandon_run）：\n{dumps_json(actions, indent=2)}",
        ]
        if screen_playbook:
            parts.append(f"战斗操作指南：\n{screen_playbook}")
        rag_section = build_rag_prompt_section(rag_result) if rag_result is not None else ""
        if rag_section:
            parts.append(rag_section)
        hand_count = len(iter_hand_cards(state))
        energy = (combat_context.get("turn_energy_plan") or {}).get("energy")
        parts.append(
            f"硬性提醒：当前手牌 {hand_count} 张，能量 {energy}；"
            "turn_plan 必须规划打出所有能出的牌后再 end_turn，不可浪费能量。"
        )
        parts.append("请输出完整 turn_plan JSON，覆盖本回合从出牌到 end_turn 的序列。")
        return "\n\n".join(parts)

    def _load_strategy(self, path: Path) -> dict[str, Any]:
        if not path.exists():
            return {"goal": "稳定通关", "global": [], "by_screen": {}}
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def _collect_points(self, screen: str) -> list[dict[str, Any]]:
        points: list[dict[str, Any]] = []
        for item in self._strategy.get("global", []):
            if isinstance(item, dict):
                points.append(item)
        by_screen = self._strategy.get("by_screen", {})
        if isinstance(by_screen, dict):
            for item in by_screen.get(screen, []):
                if isinstance(item, dict):
                    points.append(item)
        return points

    def _system_prompt(self, points: list[dict[str, Any]]) -> str:
        text = "\n".join(
            f"- [{p.get('id', '?')}] {p.get('title', '')}（{p.get('weight', '中')}）: {p.get('description', '')}"
            for p in points
        ) or "- 按通用高阶思路决策。"
        return f"""
你是《杀戮尖塔 2》策略执行 AI。总目标：{self.goal}

必须逐条考虑以下策略要点，并在 decision_point_analysis 里说明影响：
{text}

硬性规则：
1. 只能选合法操作列表里的 action。
2. 任何时候禁止 save_and_quit、abandon_run；禁止因怕掉血而想重开。
3. 战斗中最高优先：play_card 尽量打完牌，再 end_turn。掉血多少都接受，不要纠结防御。
4. 就算 end_turn 会死，也要打完牌再 end_turn。
5. 索引必须与合法操作一致，不需要的填 null。
6. buy_card / buy_relic / buy_potion / choose_map_node 等带选项的操作必须填写 option_index（对应 state 里商品的 index 字段）。
7. play_card 优先用 card_index；参考手牌 card_id 与 rules_text 识别卡牌。
8. 每次只执行一个操作。
9. 分析用中文。

返回合法 JSON，包含：screen_summary, options_considered, decision_point_analysis,
action, card_index, target_index, option_index, chosen_reason,
rejected_alternative, risk, follow_up_plan。
""".strip()

    def _user_prompt(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
        points: list[dict[str, Any]],
        screen_playbook: str = "",
        *,
        rag_result: RagResult | None = None,
    ) -> str:
        compact = {k: state.get(k) for k in (
            "session", "screen", "run", "combat", "map", "rewards", "reward",
            "shop", "event", "rest", "modal", "card_selection",
            "character_select", "chest",
        )}
        parts = [
            f"游戏状态：\n{dumps_json(compact, indent=2)}",
            f"策略要点：\n{dumps_json(points, indent=2)}",
            f"合法操作（已过滤 save_and_quit/abandon_run）：\n{dumps_json(actions, indent=2)}",
        ]
        if str(state.get("screen", "")) == "COMBAT":
            combat_context = build_combat_context_summary(state)
            parts.insert(1, f"战斗决策上下文：\n{dumps_json(combat_context, indent=2)}")
        if screen_playbook:
            parts.append(f"本界面操作指南：\n{screen_playbook}")
        rag_section = build_rag_prompt_section(rag_result) if rag_result is not None else ""
        if rag_section:
            parts.append(rag_section)
        screen_name = str(state.get("screen", ""))
        if screen_name == "SHOP":
            parts.insert(1, f"商店商品（option_index 用 index 字段）：\n{dumps_json(build_shop_summary(state), indent=2)}")
        if screen_name == "REWARD":
            parts.insert(
                1,
                "卡牌奖励数据集参考（含 deck_balance 攻防平衡与 card_options_scored 每张牌评分理由）：\n"
                f"{dumps_json(build_reward_summary(state), indent=2)}",
            )
        parts.append("请分析至少 2 个候选方案后给出最终决策。")
        return "\n\n".join(parts)

    def _parse(self, parsed: dict[str, Any], actions: list[dict[str, Any]]) -> StrategyDecision:
        action = str(parsed.get("action", "")).strip().lower()
        legal = legal_action_names(actions)
        if not legal:
            raise ValueError("当前没有合法操作，请等待状态稳定后重试")
        if action in {"save_and_quit", "abandon_run"}:
            raise ValueError(f"禁止选择 {action!r}，请继续正常游戏")
        if action not in legal:
            raise ValueError(f"非法操作 {action!r}，合法: {sorted(legal)}")
        option_index = _opt_int(parsed.get("option_index"))
        if action in ACTIONS_REQUIRING_OPTION_INDEX and option_index is None:
            raise ValueError(f"{action!r} 必须提供 option_index（见 state/map/shop/reward 对应列表的 index）")
        return StrategyDecision(
            action=action,
            card_index=_opt_int(parsed.get("card_index")),
            target_index=_opt_int(parsed.get("target_index")),
            option_index=option_index,
            reason=str(parsed.get("chosen_reason", "")).strip(),
            screen_summary=str(parsed.get("screen_summary", "")).strip(),
            options_considered=_normalize_options_list(parsed.get("options_considered")),
            decision_point_analysis=_normalize_analysis_list(parsed.get("decision_point_analysis")),
            rejected_alternative=str(parsed.get("rejected_alternative", "")).strip(),
            risk=str(parsed.get("risk", "")).strip(),
            follow_up_plan=str(parsed.get("follow_up_plan", "")).strip(),
        )


def _rate_limit_wait_seconds(message: str, attempt: int) -> float:
    match = re.search(r"try again in (\d+(?:\.\d+)?)s", message, re.IGNORECASE)
    if match:
        return float(match.group(1)) + 0.5
    return min(15.0, 2.0 * (attempt + 1))


def _default_config_path() -> Path:
    return Path(__file__).resolve().parents[2] / "config" / "decision_points.json"


def _normalize_analysis_list(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    items: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if isinstance(item, dict):
            items.append(item)
        elif isinstance(item, str) and item.strip():
            items.append({"point_id": f"item_{index + 1}", "analysis": item.strip()})
    return items


def _normalize_options_list(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    items: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if isinstance(item, dict):
            items.append(item)
        elif isinstance(item, str) and item.strip():
            items.append({"action": item.strip(), "score": "?", "pros": "", "cons": ""})
    return items


def _opt_int(v: Any) -> int | None:
    if v is None or v == "" or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    if isinstance(v, str) and re.fullmatch(r"-?\d+", v.strip()):
        return int(v.strip())
    return None
