from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from .action_utils import (
    AUTO_HANDLE_SCREENS,
    AI_BLOCKED_ACTIONS,
    filter_actions_for_ai,
    has_valid_actions,
    is_ready_for_ai,
    legal_action_names,
)
from .auto_tuner import apply_session_tuning
from .combat_loss_tracker import CombatLossTracker
from .combat_prep import (
    is_combat_draw_transition,
    try_auto_combat_early_potion,
    try_auto_combat_lethal_energy_potion,
    try_auto_combat_potion_before_end_turn,
    try_auto_combat_potion_before_play_card,
    try_auto_combat_regen_potion,
)
from .game_process import close_sts2_game
from .map_flow import is_map_waiting
from .card_ref import is_high_variance_card
from .client import Sts2ApiError, Sts2Client
from .combat_fallback import fallback_combat_decision
from .config import Settings
from .game_flow import GameFlow
from .pause_control import PauseController
from .run_history import RunHistoryTracker
from .strategy_engine import StrategyDecision, StrategyEngine
from .strategy_log import StrategyLogger
from .tuning_store import load_tuning_data, tuning_summary_lines
from .turn_plan import (
    ResolvedStep,
    TurnPlanAction,
    is_player_combat_turn,
    kill_plan_energy_shortfall,
    resolve_or_substitute_plan_step,
    should_exit_combat_plan,
)

_CONTINUE_RUN_SETTLE_SECONDS = 2.0
_CONTINUE_RUN_MAX_WAIT_SECONDS = 10.0
_MAX_COMBAT_TURN_REPLANS = 4


class GameRunner:
    """主循环：自动流程 → 战斗回合规划 / 单步决策 → 执行 → 写日志。"""

    def __init__(
        self,
        settings: Settings,
        client: Sts2Client,
        engine: StrategyEngine,
        logger: StrategyLogger,
        game_flow: GameFlow | None = None,
        run_history: RunHistoryTracker | None = None,
    ) -> None:
        self._settings = settings
        self._client = client
        self._engine = engine
        self._logger = logger
        self._game_flow = game_flow or GameFlow()
        self._run_history = run_history
        if self._run_history is not None:
            self._run_history.set_strategy_log_path(logger.path)
        self._completed_runs = 0
        self._combat_loss = CombatLossTracker()
        self._logged_combat_snapshot = False
        self._pause = PauseController(
            settings.pause_hotkey,
            enabled=settings.pause_hotkey_enabled,
            on_resume=self._reload_strategy_on_resume,
        )

    def _reload_strategy_on_resume(self) -> None:
        try:
            self._engine.reload_strategy()
            print(f"已重新加载策略: {self._engine.config_path}")
            self._logger.write("## 暂停恢复\n已重新加载 decision_points.json")
        except Exception as exc:  # noqa: BLE001
            print(f"重新加载策略失败: {exc}")

    def _sleep(self, seconds: float) -> None:
        self._pause.sleep(seconds)

    def _wait_with_fast_poll(
        self,
        step: int,
        reason: str,
        predicate: Callable[[dict[str, Any], list[dict[str, Any]], str], bool],
        *,
        screen: str = "",
    ) -> bool:
        """动画/过渡期间快速轮询状态，就绪后立即继续（不傻等 1 秒）。"""
        print(f"[{step}] {reason}，快速轮询 ({self._settings.transition_poll_seconds}s)...")
        deadline = time.monotonic() + self._settings.transition_timeout_seconds
        while time.monotonic() < deadline:
            self._pause.tick()
            try:
                state = self._client.get_state()
                current_screen = str(state.get("screen", screen or "UNKNOWN"))
                actions = self._client.get_available_actions(state)
            except Sts2ApiError:
                self._sleep(self._settings.transition_poll_seconds)
                continue

            if predicate(state, actions, current_screen):
                return True
            self._sleep(self._settings.transition_poll_seconds)

        print(f"[{step}] 等待超时: {reason}")
        return False

    def run(self) -> str:
        print("等待游戏模组...")
        self._client.wait_until_ready()
        load_tuning_data(force_reload=True)
        for line in tuning_summary_lines():
            print(line)
        print(f"策略文件: {self._engine.config_path}")
        print(f"日志: {self._logger.path}")
        print(f"对局记录: {self._run_history.jsonl_path if self._run_history else '未启用'}")
        print(f"自动开局: {'开' if self._settings.auto_start_game else '关'}")
        quota = self._settings.max_runs_per_session
        if quota > 0:
            print(f"连续对局: {quota} 局（完成 {quota} 局后自动停止）")
            if self._settings.close_game_after_session:
                print("跑满局数后将自动关闭 STS2 游戏客户端")
        else:
            print("连续对局: 不限")
        print(f"战斗回合规划: {'开' if self._settings.plan_per_turn else '关'}")
        print(
            f"RAG 知识库: {'开' if self._settings.use_rag else '关'}"
            f"（上限 {self._settings.rag_max_chars} 字符）"
        )
        if self._pause.enabled:
            print(f"暂停热键: 按 {self._pause.key_label} 暂停/继续（恢复时重载策略配置）")
        elif self._settings.pause_hotkey_enabled:
            print("暂停热键: 当前终端不支持（仅 Windows 控制台可用）")
        print(
            "动画加速: 程序已用快速轮询(TRANSITION_POLL_SECONDS)；"
            "游戏动画本身请在游戏设置开 Fast Mode 或安装加速模组"
        )
        import sts2_strategy_engine.combat_prep as _combat_prep
        import sts2_strategy_engine.action_utils as _action_utils
        import sts2_strategy_engine.rest_flow as _rest_flow
        import sts2_strategy_engine.reward_flow as _reward_flow
        import sts2_strategy_engine.chest_flow as _chest_flow
        import sts2_strategy_engine.card_ref as _card_ref
        import sts2_strategy_engine.lethal_sim as _lethal_sim
        print(f"引擎模块: {_action_utils.__file__}")
        print(f"战斗准备: {_combat_prep.__file__}")
        print(f"战斗分析: {_card_ref.__file__}")
        print(f"斩杀模拟: {_lethal_sim.__file__}")
        print(f"火堆模块: {_rest_flow.__file__}")
        print(f"奖励模块: {_reward_flow.__file__}")
        print(f"宝箱模块: {_chest_flow.__file__}")

        for step in range(1, self._settings.max_steps_per_run + 1):
            self._pause.tick()
            state = self._client.get_state()
            screen = str(state.get("screen", "UNKNOWN"))

            actions = self._client.get_available_actions(state)
            if not has_valid_actions(actions):
                self._logger.log_available_actions(
                    screen=screen,
                    actions=actions,
                    state=state,
                    tag="等待",
                )
                self._wait_with_fast_poll(
                    step,
                    f"无合法操作 ({screen})",
                    lambda s, a, _sc: has_valid_actions(a),
                    screen=screen,
                )
                continue

            self._maybe_finalize_run(state, screen)
            self._observe_combat_loss(state, screen)

            if self._session_run_quota_reached() and screen == "MAIN_MENU":
                self._stop_after_run_quota(step)
                return "quota"

            if self._try_execute_auto(step, state, actions, screen):
                continue

            if self._should_stop_runner(state, screen):
                self._logger.write(f"## 结束\n步数={step} 界面={screen}")
                return "stopped"

            if screen in {"GAME_OVER", "VICTORY", "MAIN_MENU"}:
                self._logger.log_available_actions(
                    screen=screen,
                    actions=actions,
                    state=state,
                    tag="结算/主菜单",
                )
                print(
                    f"[{step}] 等待 {screen} 自动流程，"
                    f"可用操作: {sorted(legal_action_names(actions))}"
                )
                self._wait_with_fast_poll(
                    step,
                    f"{screen} 等待继续/返回主菜单",
                    lambda s, a, sc: (
                        self._game_flow.try_auto_handle(
                            self._client,
                            self._settings,
                            s,
                            a,
                            completed_runs=self._completed_runs,
                        ) is not None
                    ),
                    screen=screen,
                )
                continue

            if screen in AUTO_HANDLE_SCREENS:
                if screen == "MAP" and is_map_waiting(state):
                    self._wait_with_fast_poll(
                        step,
                        "地图移动中",
                        lambda s, a, sc: sc == "MAP" and not is_map_waiting(s),
                        screen=screen,
                    )
                    continue
                wait_reason = "无自动动作"
                self._wait_with_fast_poll(
                    step,
                    f"{screen} {wait_reason}",
                    lambda s, a, sc: (
                        self._game_flow.try_auto_handle(
                            self._client,
                            self._settings,
                            s,
                            a,
                            completed_runs=self._completed_runs,
                        ) is not None
                        or (sc == "REST" and self._game_flow.decide_rest(s, a) is not None)
                        or (sc == "REWARD" and self._game_flow.decide_reward(s, a) is not None)
                        or (sc == "CHEST" and self._game_flow.decide_chest(s, a) is not None)
                        or sc not in AUTO_HANDLE_SCREENS
                    ),
                    screen=screen,
                )
                continue

            playbook = self._game_flow.get_playbook(screen)

            if self._settings.plan_per_turn and is_player_combat_turn(state, actions):
                handled = self._run_combat_turn_plan(step, screen, state, actions, playbook)
                if handled:
                    continue

            if not is_ready_for_ai(state, actions):
                self._logger.log_available_actions(
                    screen=screen,
                    actions=actions,
                    state=state,
                    tag="跳过AI",
                )
                wait_reason = "状态未稳定"
                if screen == "MAP" and is_map_waiting(state):
                    wait_reason = "地图移动中"
                elif screen == "COMBAT" and is_combat_draw_transition(state, actions):
                    wait_reason = "战斗抽牌过渡中"
                elif screen == "REST":
                    wait_reason = "火堆界面等待选项加载"
                ai_actions = filter_actions_for_ai(state, actions)
                print(
                    f"[{step}] {wait_reason} ({screen})，"
                    f"原始: {sorted(legal_action_names(actions))}，"
                    f"可决策: {sorted(legal_action_names(ai_actions))}"
                )
                self._wait_with_fast_poll(
                    step,
                    wait_reason,
                    lambda s, a, sc: (
                        self._game_flow.decide_chest(s, a) is not None
                        if str(s.get("screen", sc)) == "CHEST"
                        else (
                            self._game_flow.decide_reward(s, a) is not None
                            if str(s.get("screen", sc)) == "REWARD"
                            else (
                                self._game_flow.decide_rest(s, a) is not None
                                if str(s.get("screen", sc)) == "REST"
                                else is_ready_for_ai(s, a)
                            )
                        )
                    ),
                    screen=screen,
                )
                continue

            self._logger.log_available_actions(screen=screen, actions=actions, state=state, tag="决策前")
            decision = self._decide(state, actions, playbook, screen=screen)
            if decision is None:
                self._logger.write("## 决策失败\n连续 3 次 AI 决策失败，等待后重试。")
                self._sleep(2.0)
                continue
            try:
                self._act(decision, state=state, screen=screen, actions=actions)
            except Sts2ApiError as exc:
                self._logger.write(f"!! 操作失败: {decision.action} | {exc}")
                print(f"[{step}] 操作失败 ({decision.action}): {exc}")
                self._sleep(1.0)
                continue
            self._logger.log(screen=screen, state=state, actions=actions, decision=decision)
            print(f"[{step}] {screen} -> {decision.action} | {decision.reason}")
            self._sleep(self._settings.step_delay_seconds)

        return "max_steps"

    def _run_combat_turn_plan(
        self,
        step: int,
        screen: str,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
        playbook: str,
    ) -> bool:
        plan_failures = 0
        turn_replans = 0
        last_turn_plan_summary: str | None = None
        duplicate_summary_count = 0

        while is_player_combat_turn(state, actions):
            self._combat_loss.note_combat_turn()
            if self._try_auto_combat_potion(
                step,
                screen,
                state,
                actions,
                try_auto_combat_regen_potion,
                tag="自动开局药",
            ):
                state = self._client.get_state()
                screen = str(state.get("screen", "UNKNOWN"))
                actions = self._client.get_available_actions(state)
                if should_exit_combat_plan(state) or not is_player_combat_turn(state, actions):
                    return True
                continue

            if self._try_auto_combat_potion(
                step,
                screen,
                state,
                actions,
                try_auto_combat_early_potion,
                tag="自动功能药",
            ):
                state = self._client.get_state()
                screen = str(state.get("screen", "UNKNOWN"))
                actions = self._client.get_available_actions(state)
                if should_exit_combat_plan(state) or not is_player_combat_turn(state, actions):
                    return True
                continue

            if plan_failures >= 2:
                self._logger.log_fallback("连续两次回合规划失败，退回单步决策或战斗兜底")
                fallback = fallback_combat_decision(state, actions)
                if fallback is not None:
                    self._act(fallback, state=state, screen=screen, actions=actions)
                    self._logger.log(
                        screen=screen,
                        state=state,
                        actions=actions,
                        decision=fallback,
                        tag="fallback出牌",
                    )
                    print(f"[{step}] {screen} -> {fallback.action} | [兜底] {fallback.reason}")
                    self._sleep(self._settings.step_delay_seconds)
                    return True
                if not is_ready_for_ai(state, actions):
                    return True
                self._logger.log_available_actions(
                    screen=screen,
                    actions=actions,
                    state=state,
                    tag="fallback决策前",
                )
                decision = self._decide(state, actions, playbook, screen=screen)
                if decision is None:
                    return True
                self._act(decision, state=state, screen=screen, actions=actions)
                self._logger.log(
                    screen=screen,
                    state=state,
                    actions=actions,
                    decision=decision,
                    tag="fallback",
                )
                print(f"[{step}] {screen} -> {decision.action} | [fallback] {decision.reason}")
                self._sleep(self._settings.step_delay_seconds)
                return True

            try:
                self._logger.log_available_actions(
                    screen=screen,
                    actions=actions,
                    state=state,
                    tag="turn_plan前",
                )
                plan = self._engine.plan_turn(state, actions, screen_playbook=playbook)
            except Exception as exc:  # noqa: BLE001
                plan_failures += 1
                import traceback

                detail = traceback.format_exc(limit=8)
                print(f"[{step}] 回合规划失败 ({plan_failures}/2): {exc}")
                self._logger.write(f"### 回合规划异常 ({plan_failures}/2)\n```\n{detail}\n```\n")
                continue

            if not plan.actions:
                plan_failures += 1
                print(f"[{step}] 回合规划返回空 actions ({plan_failures}/2)")
                continue

            plan_failures = 0
            summary = plan.reasoning_summary or ""
            if summary == last_turn_plan_summary:
                duplicate_summary_count += 1
            else:
                duplicate_summary_count = 0
                last_turn_plan_summary = summary
            if duplicate_summary_count >= 2:
                self._logger.log_replan("重复生成相同 turn_plan，强制 end_turn")
                self._force_end_combat_turn(step)
                return True

            self._logger.log_turn_plan(plan)
            print(f"[{step}] COMBAT turn_plan: {plan.reasoning_summary}")

            if "程序验算斩杀线" in summary:
                for _ in range(3):
                    state = self._client.get_state()
                    screen = str(state.get("screen", "UNKNOWN"))
                    actions = self._client.get_available_actions(state)
                    if should_exit_combat_plan(state) or not is_player_combat_turn(state, actions):
                        return True
                    deficit = kill_plan_energy_shortfall(plan.actions, state)
                    if deficit <= 0:
                        break
                    if not self._try_auto_combat_potion(
                        step,
                        screen,
                        state,
                        actions,
                        lambda s, a, need=deficit: try_auto_combat_lethal_energy_potion(
                            s, a, energy_needed=need
                        ),
                        tag="斩杀能量药",
                    ):
                        break
                    state = self._client.get_state()
                    screen = str(state.get("screen", "UNKNOWN"))
                    actions = self._client.get_available_actions(state)
                    if should_exit_combat_plan(state) or not is_player_combat_turn(state, actions):
                        return True

            replan_needed = False
            used_card_indices: set[int] = set()

            for plan_index, plan_step in enumerate(plan.actions, start=1):
                state = self._client.get_state()
                screen = str(state.get("screen", "UNKNOWN"))
                actions = self._client.get_available_actions(state)

                if should_exit_combat_plan(state) or not is_player_combat_turn(state, actions):
                    self._logger.log_replan("战斗结束、离开战斗界面或进入非玩家回合，停止当前计划")
                    return True

                if plan_step.action == "end_turn":
                    self._drain_remaining_energy_before_end_turn(
                        step=step,
                        plan_index=plan_index,
                        screen=screen,
                    )
                    state = self._client.get_state()
                    screen = str(state.get("screen", "UNKNOWN"))
                    actions = self._client.get_available_actions(state)
                    if should_exit_combat_plan(state) or not is_player_combat_turn(state, actions):
                        self._logger.log_replan("补出牌后已离开玩家战斗回合，停止当前计划")
                        return True
                    if self._try_auto_combat_potion(
                        step,
                        screen,
                        state,
                        actions,
                        try_auto_combat_potion_before_end_turn,
                        tag="自动用药",
                    ):
                        state = self._client.get_state()
                        screen = str(state.get("screen", "UNKNOWN"))
                        actions = self._client.get_available_actions(state)
                        if should_exit_combat_plan(state) or not is_player_combat_turn(state, actions):
                            self._logger.log_replan("自动用药后已离开玩家战斗回合，停止当前计划")
                            return True

                resolved, substituted = resolve_or_substitute_plan_step(
                    plan_step,
                    state,
                    actions,
                    exclude_card_indices=used_card_indices,
                )
                if resolved is None:
                    if plan_step.action == "play_card":
                        self._logger.log_plan_step_result(
                            plan_index=plan_index,
                            action_name=plan_step.action,
                            reason=plan_step.reason,
                            success=False,
                            detail="步骤不可行且无替代，跳过该步继续计划",
                        )
                        continue

                    if plan_step.action == "use_potion":
                        deficit = kill_plan_energy_shortfall(
                            plan.actions[plan_index - 1 :],
                            state,
                        )
                        if deficit > 0 and self._try_auto_combat_potion(
                            step,
                            screen,
                            state,
                            actions,
                            lambda s, a, need=deficit: try_auto_combat_lethal_energy_potion(
                                s, a, energy_needed=need
                            ),
                            tag="斩杀能量药",
                        ):
                            state = self._client.get_state()
                            screen = str(state.get("screen", "UNKNOWN"))
                            actions = self._client.get_available_actions(state)
                            if should_exit_combat_plan(state) or not is_player_combat_turn(
                                state, actions
                            ):
                                return True
                            continue

                        self._logger.log_plan_step_result(
                            plan_index=plan_index,
                            action_name=plan_step.action,
                            reason=plan_step.reason,
                            success=False,
                            detail="use_potion 不可用，跳过（能量药应由自动用药处理）",
                        )
                        continue

                    self._logger.log_replan(
                        f"计划步骤 {plan_index} `{plan_step.action}` 不在当前 available_actions 中"
                    )
                    self._logger.log_plan_step_result(
                        plan_index=plan_index,
                        action_name=plan_step.action,
                        reason=plan_step.reason,
                        success=False,
                        detail="步骤非法，停止当前计划",
                    )
                    replan_needed = True
                    break

                if substituted:
                    self._logger.log_replan(
                        f"计划步骤 {plan_index} 原计划不可行，改用替代出牌"
                    )

                decision = _resolved_to_decision(resolved)
                step_reason = resolved.reason if substituted else plan_step.reason
                try:
                    self._act(decision, state=state, screen=screen, actions=actions)
                    if decision.action == "play_card" and decision.card_index is not None:
                        used_card_indices.add(decision.card_index)
                    self._logger.log_plan_step_result(
                        plan_index=plan_index,
                        action_name=decision.action,
                        reason=plan_step.reason,
                        success=True,
                    )
                    print(
                        f"[{step}.{plan_index}] COMBAT -> {decision.action}"
                        f"{_format_plan_card_label(resolved)}"
                        f" | {step_reason}"
                    )
                except Sts2ApiError as exc:
                    self._logger.log_plan_step_result(
                        plan_index=plan_index,
                        action_name=plan_step.action,
                        reason=plan_step.reason,
                        success=False,
                        detail=str(exc),
                    )
                    replan_needed = True
                    break

                self._sleep(self._settings.step_delay_seconds)

                if plan_step.action == "end_turn":
                    self._logger.log_replan("已执行 end_turn，结束当前回合计划")
                    return True

                if is_high_variance_card(
                    card_id=plan_step.card_id,
                    card_name=plan_step.card,
                ):
                    label = plan_step.card_id or plan_step.card or "unknown"
                    self._logger.log_replan(
                        f"触发重规划：卡牌 `{label}` 会改变手牌/能量/可用动作"
                    )
                    replan_needed = True
                    break

                state = self._client.get_state()
                if should_exit_combat_plan(state):
                    self._logger.log_replan("执行后局面已离开玩家战斗回合，停止当前计划")
                    return True

            if replan_needed:
                turn_replans += 1
                if turn_replans >= _MAX_COMBAT_TURN_REPLANS:
                    self._logger.log_replan(
                        f"本回合重规划已达 {turn_replans} 次，强制 end_turn"
                    )
                    self._force_end_combat_turn(step)
                    return True
                continue

            state = self._client.get_state()
            actions = self._client.get_available_actions(state)
            if is_player_combat_turn(state, actions):
                self._logger.log_replan("计划已执行完毕但仍在玩家回合，强制结束回合")
                self._force_end_combat_turn(step)
                return True
            return True

        return True

    def _force_end_combat_turn(self, step: int) -> None:
        """耗尽剩余能量、尝试 end_turn 前用药，然后结束回合，避免 turn_plan 死循环。"""
        stall_guard = 0
        while stall_guard < 12:
            stall_guard += 1
            state = self._client.get_state()
            screen = str(state.get("screen", "UNKNOWN"))
            actions = self._client.get_available_actions(state)
            if should_exit_combat_plan(state) or not is_player_combat_turn(state, actions):
                return

            names = legal_action_names(actions)
            if "play_card" in names:
                extra = fallback_combat_decision(state, actions)
                if extra is not None and extra.action == "play_card":
                    try:
                        self._act(extra, state=state, screen=screen, actions=actions)
                    except Sts2ApiError:
                        pass
                    else:
                        self._logger.log_plan_step_result(
                            plan_index=0,
                            action_name="play_card",
                            reason=extra.reason or "强制补出牌",
                            success=True,
                            detail="强制结束回合前补出牌",
                        )
                        print(
                            f"[{step}] COMBAT -> play_card"
                            f" | [强制补出牌] {extra.reason}"
                        )
                        self._sleep(self._settings.step_delay_seconds)
                        continue

            if self._try_auto_combat_potion(
                step,
                screen,
                state,
                actions,
                try_auto_combat_potion_before_end_turn,
                tag="强制结束用药",
            ):
                continue

            if "end_turn" in legal_action_names(actions):
                decision = StrategyDecision(
                    action="end_turn",
                    reason="强制结束回合（避免计划循环）",
                )
                try:
                    self._act(decision, state=state, screen=screen, actions=actions)
                except Sts2ApiError as exc:
                    self._logger.write(f"!! 强制 end_turn 失败: {exc}")
                    print(f"[{step}] 强制 end_turn 失败: {exc}")
                    return
                self._logger.log_plan_step_result(
                    plan_index=0,
                    action_name="end_turn",
                    reason=decision.reason,
                    success=True,
                    detail="强制结束回合",
                )
                print(f"[{step}] COMBAT -> end_turn | [强制] {decision.reason}")
                self._sleep(self._settings.step_delay_seconds)
                return
            return

    def _drain_remaining_energy_before_end_turn(
        self,
        *,
        step: int,
        plan_index: int,
        screen: str,
    ) -> None:
        """执行 end_turn 前用剩余能量补出牌，避免 AI 计划遗漏。"""
        extra_index = 0
        while True:
            state = self._client.get_state()
            actions = self._client.get_available_actions(state)
            if not is_player_combat_turn(state, actions):
                return
            if "play_card" not in legal_action_names(actions):
                return

            extra = fallback_combat_decision(state, actions)
            if extra is None or extra.action != "play_card":
                return

            try:
                self._act(extra, state=state, screen=screen, actions=actions)
            except Sts2ApiError:
                return

            extra_index += 1
            self._logger.log_plan_step_result(
                plan_index=plan_index,
                action_name="play_card",
                reason=extra.reason or "补出牌：用完剩余能量",
                success=True,
                detail="end_turn 前自动补出牌",
            )
            print(
                f"[{step}.{plan_index}.{extra_index}] COMBAT -> play_card"
                f" | [补出牌] {extra.reason}"
            )
            self._sleep(self._settings.step_delay_seconds)

    def _try_auto_combat_potion(
        self,
        step: int | str,
        screen: str,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
        picker: Callable[[dict[str, Any], list[dict[str, Any]]], Any],
        *,
        tag: str = "自动",
    ) -> bool:
        auto = picker(state, actions)
        if auto is None:
            return False

        decision = _auto_to_decision(auto)
        before_state = state
        try:
            self._act(decision, state=state, screen=screen, actions=actions)
        except Sts2ApiError as exc:
            self._logger.write(f"!! 自动操作失败: {decision.action} | {exc}")
            print(f"[{step}] 自动操作失败 ({decision.action}): {exc}")
            self._sleep(1.0)
            return True

        if decision.action == "use_potion" and decision.option_index is not None:
            self._combat_loss.note_potion_used()
            from .potion_policy import verify_potion_action_applied

            after_state = self._client.get_state()
            if not verify_potion_action_applied(
                before_state,
                after_state,
                option_index=decision.option_index,
            ):
                detail = (
                    f"option_index={decision.option_index}"
                    f" target_index={decision.target_index}"
                )
                self._logger.write(f"!! 用药未生效: {detail} | {decision.reason}")
                print(f"[{step}] 用药未生效 ({detail})")
                self._sleep(0.5)
                return False

        self._logger.log(
            screen=screen,
            state=state,
            actions=actions,
            decision=decision,
            tag=tag,
        )
        print(f"[{step}] {screen} -> {decision.action} | [{tag}] {decision.reason}")
        self._sleep(self._settings.step_delay_seconds)
        return True

    def _try_execute_auto(
        self,
        step: int | str,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
        screen: str,
    ) -> bool:
        auto = self._game_flow.try_auto_handle(
            self._client,
            self._settings,
            state,
            actions,
            completed_runs=self._completed_runs,
        )
        if auto is None and screen == "REST":
            auto = self._game_flow.decide_rest(state, actions)
        if auto is None and screen == "REWARD":
            auto = self._game_flow.decide_reward(state, actions)
        if auto is None and screen == "CHEST":
            auto = self._game_flow.decide_chest(state, actions)
        if auto is None:
            return False

        decision = _auto_to_decision(auto)
        try:
            self._act(decision, state=state, screen=screen, actions=actions)
        except Sts2ApiError as exc:
            self._logger.write(f"!! 自动操作失败: {decision.action} | {exc}")
            print(f"[{step}] 自动操作失败 ({decision.action}): {exc}")
            self._sleep(1.0)
            return True

        self._logger.log(screen=screen, state=state, actions=actions, decision=decision, tag="自动")
        print(f"[{step}] {screen} -> {decision.action} | [自动] {decision.reason}")
        if auto.action == "return_to_main_menu":
            print("本局结束，返回主菜单；自动开局开启时将开始下一局")
        if auto.action == "continue_run":
            self._settle_after_continue_run()
        self._sleep(self._settings.step_delay_seconds)
        return True

    def _settle_after_continue_run(self) -> None:
        deadline = time.monotonic() + _CONTINUE_RUN_MAX_WAIT_SECONDS
        while time.monotonic() < deadline:
            self._pause.tick()
            state = self._client.get_state()
            screen = str(state.get("screen", "UNKNOWN"))
            if screen == "MAIN_MENU":
                self._sleep(0.5)
                continue
            actions = self._client.get_available_actions(state)
            if not has_valid_actions(actions):
                self._sleep(0.5)
                continue
            self._try_execute_auto("continue", state, actions, screen)
            return
        self._sleep(_CONTINUE_RUN_SETTLE_SECONDS)

    def _decide(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
        playbook: str,
        *,
        screen: str = "",
    ) -> StrategyDecision | None:
        screen = screen or str(state.get("screen", "UNKNOWN"))
        last_error = "未知错误"
        for attempt in range(3):
            try:
                return self._engine.decide(state, actions, screen_playbook=playbook)
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
                print(f"决策失败 ({attempt + 1}/3): {exc}")
                self._logger.log_decision_failure(
                    screen=screen,
                    error=last_error,
                    attempt=attempt + 1,
                    actions=actions,
                )
        print(f"决策放弃: {last_error}")
        if screen == "COMBAT":
            fallback = fallback_combat_decision(state, actions)
            if fallback is not None:
                print(f"战斗兜底: {fallback.action} | {fallback.reason}")
                self._logger.log_decision_failure(
                    screen=screen,
                    error=f"使用战斗兜底: {fallback.reason}",
                    attempt=4,
                    actions=actions,
                )
                return fallback
        return None

    def _act(
        self,
        d: StrategyDecision,
        *,
        state: dict[str, Any] | None = None,
        screen: str = "",
        actions: list[dict[str, Any]] | None = None,
    ) -> None:
        if d.action in AI_BLOCKED_ACTIONS:
            raise ValueError(f"禁止执行 {d.action!r}，请继续正常游戏")
        if d.action == "discard_potion":
            from .potion_policy import should_allow_discard_potion

            if state is None or not should_allow_discard_potion(state, actions or []):
                raise ValueError("禁止 discard_potion：药水栏未满、仍可用药水，或非奖励腾位场景")
        if (
            d.action == "play_card"
            and screen == "COMBAT"
            and state is not None
            and actions
        ):
            pre = try_auto_combat_potion_before_play_card(
                state,
                actions,
                card_index=d.card_index,
            )
            if pre is not None:
                pre_decision = _auto_to_decision(pre)
                if self._run_history is not None:
                    self._run_history.observe_before_action(state, pre_decision, screen=screen)
                self._client.execute_action(
                    pre_decision.action,
                    card_index=pre_decision.card_index,
                    target_index=pre_decision.target_index,
                    option_index=pre_decision.option_index,
                )
                self._combat_loss.note_potion_used()
                self._logger.log(
                    screen=screen,
                    state=state,
                    actions=actions,
                    decision=pre_decision,
                    tag="出牌前用药",
                )
                print(f"{screen} -> {pre_decision.action} | [出牌前用药] {pre_decision.reason}")
                state = self._client.get_state()
                screen = str(state.get("screen", screen))
                actions = self._client.get_available_actions(state) or actions
        if self._run_history is not None and state is not None:
            self._run_history.observe_before_action(state, d, screen=screen)
        try:
            self._client.execute_action(
                d.action,
                card_index=d.card_index,
                target_index=d.target_index,
                option_index=d.option_index,
            )
        except Sts2ApiError as exc:
            self._logger.write(f"!! 操作失败: {d.action} | {exc}")
            raise
        if d.action == "choose_map_node" and state is not None:
            self._game_flow.notify_map_choice(state, d.option_index)

    def _observe_combat_loss(self, state: dict[str, Any], screen: str) -> None:
        record = self._combat_loss.observe(state, screen=screen)
        if screen == "COMBAT" and self._combat_loss.has_active_combat() and not self._logged_combat_snapshot:
            self._logger.log_combat_snapshot(self._combat_loss.combat_snapshot_for_log(state))
            self._logged_combat_snapshot = True
        if screen != "COMBAT":
            self._logged_combat_snapshot = False
        if record is None:
            return
        self._logger.log_combat_end(record)
        if self._run_history is not None:
            self._run_history.record_combat_end(record)

    def _maybe_finalize_run(self, state: dict[str, Any], screen: str) -> None:
        if self._run_history is None:
            return
        if self._run_history.finalize_run_end_if_active(state, screen=screen):
            self._completed_runs += 1
            quota = self._settings.max_runs_per_session
            progress = (
                f"（{self._completed_runs}/{quota}）"
                if quota > 0
                else f"（第 {self._completed_runs} 局）"
            )
            print(f"本局已写入 logs/run_history.jsonl 与 run_history_summary.md{progress}")

    def _session_run_quota_reached(self) -> bool:
        quota = self._settings.max_runs_per_session
        return quota > 0 and self._completed_runs >= quota

    def _stop_after_run_quota(self, step: int) -> None:
        quota = self._settings.max_runs_per_session
        message = f"已完成 {self._completed_runs} 局，达到本次上限 {quota} 局，停止。"
        print(message)
        self._logger.write(f"## 结束\n步数={step} {message}")

        if self._settings.auto_tune_after_session:
            try:
                payload = apply_session_tuning(runs_in_session=self._completed_runs)
                print(f"自动调参完成: {payload.get('summary', '')}")
                print(f"  配置已写入 config/auto_tuning.json")
                print(f"  报告 logs/auto_tuning_report.md")
                self._logger.write("## 自动调参")
                for line in tuning_summary_lines():
                    self._logger.write(line)
                self._logger.write(f"- 摘要: {payload.get('summary', '')}")
            except Exception as exc:  # noqa: BLE001
                print(f"自动调参失败: {exc}")
                self._logger.write(f"## 自动调参失败\n{exc}")

        if self._settings.close_game_after_session:
            ok, detail = close_sts2_game()
            print(detail)
            self._logger.write(f"## 关闭游戏\n{'成功' if ok else '未关闭'}: {detail}")

    def _should_stop_runner(self, state: dict[str, Any], screen: str) -> bool:
        if self._settings.auto_start_game or self._settings.max_runs_per_session > 0:
            return False
        if screen == "VICTORY":
            return True
        if screen == "GAME_OVER":
            return True
        run = state.get("run") or {}
        return run.get("is_game_over") is True


def _format_plan_card_label(step: TurnPlanAction | ResolvedStep) -> str:
    if step.card_id:
        label = f" ({step.card_id})"
        if isinstance(step, ResolvedStep) and step.card_index is not None:
            label = f" ({step.card_id}#{step.card_index})"
        return label
    if step.card:
        return f" ({step.card})"
    return ""


def _auto_to_decision(auto: AutoAction) -> StrategyDecision:
    return StrategyDecision(
        action=auto.action,
        card_index=auto.card_index,
        target_index=auto.target_index,
        option_index=auto.option_index,
        reason=auto.reason,
        screen_summary="程序自动流程",
    )


def _resolved_to_decision(resolved: ResolvedStep) -> StrategyDecision:
    return StrategyDecision(
        action=resolved.action,
        card_index=resolved.card_index,
        target_index=resolved.target_index,
        option_index=resolved.option_index,
        reason=resolved.reason,
        screen_summary="回合计划步骤",
    )
