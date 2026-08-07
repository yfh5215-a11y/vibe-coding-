from __future__ import annotations

from typing import Any

from .action_utils import extract_action_name
from .auto_action import AutoAction
from .client import Sts2Client
from .config import Settings
from .character_select_flow import CharacterSelectFlow
from .combat_prep import try_auto_combat_prep, try_auto_combat_regen_potion
from .event_flow import CardSelectionFlow, EventFlow
from .chest_flow import ChestFlow
from .map_flow import MapFlow
from .rest_flow import RestFlow
from .reward_flow import RewardFlow
from .shop_flow import ShopFlow


# 各界面操作说明，会一并发给 AI 参考
SCREEN_PLAYBOOKS: dict[str, str] = {
    "MAIN_MENU": """
【主菜单】开始游戏流程：
1. 若有 continue_run（继续冒险）→ 优先继续未完成的对局
2. 否则若有 open_character_select → 打开角色选择开始新局
3. 若被时间线挡住：open_timeline → choose_timeline_epoch → confirm_timeline_overlay → close_main_menu_submenu
4. 不要用战斗或地图操作
""".strip(),
    "CHARACTER_SELECT": """
【角色选择】流程：
1. select_character（option_index = 角色索引，从 0 开始）
2. 按需 increase_ascension / decrease_ascension 调整进阶
3. 等 can_embark = true 后执行 embark 开始冒险
""".strip(),
    "MAP": """
【地图】由程序自动选路（进层时规划整层路线，之后按计划走）。
优先级：火堆 RestSite > 问号 Event/Unknown > 商店（金币>230）> 普通战斗 > 精英（血量低时严格回避）。
option_index 必须来自 map.available_nodes[].index。
""".strip(),
    "REWARD": """
【战斗奖励】由程序自动处理。
1. 优先 resolve_rewards 或 collect_rewards_and_proceed 领取金币/药水/遗物
2. 选牌时按牌组联动 + 攻防平衡评分（缺抽牌/缺防御加分，攻击饱和减分），日志展示每张牌评分理由
3. 攻击牌偏多且三张奖励仍以攻击为主、最高评分偏低时 skip_reward_cards
4. 前3层在无强联动时仍偏攻击牌；中后期平衡攻防
5. 不要用 proceed 离开奖励界面
""".strip(),
    "CHEST": """
【宝箱房】由程序自动处理。
1. open_chest 打开宝箱
2. choose_treasure_relic 选遗物（优先 Rare > Uncommon > Common）
3. proceed 离开回地图
""".strip(),
    "SHOP": """
【商店】由程序自动处理，你通常不会进入此界面决策。
1. 进店先 open_shop_inventory 打开货架，不要立刻 proceed
2. 有钱且商品值得买 → buy_relic / buy_card / buy_potion / remove_card_at_shop
3. 花光金币，或货架上已无值得买的商品 → close_shop_inventory
4. 关闭货架后再 proceed 离开回地图
""".strip(),
    "EVENT": """
【事件/问号房】由程序自动处理。
1. choose_event_option 按选项效果评分（非固定选第一项）：低血优先回血；升级/删牌加权；后续有商店时提高金币选项权重
2. 日志会展示评分与理由（如「血量偏低优先回血」「规划路线含商店」）
3. event.is_finished=true 时选离开(proceed)回地图
4. 若触发 CARD_SELECTION，按删牌/升级/附魔规则选牌
""".strip(),
    "CARD_SELECTION": """
【牌库选牌】由程序自动处理（事件/商店删牌/火堆升级/战斗中发现/烙印烧牌等触发）。
用 select_deck_card，option_index 来自 selection.cards[].index。
- prompt 若要求选多张（如「选择2张牌来移除」），程序会依次选不同 index，直到选满
- combat_hand_select 且为烧牌/消耗（烙印、燃烧契约等）：优先负面状态诅咒、基础打击防御、低作用牌；沙坑越少越保留狂乱逃离，沙坑充裕或可斩杀时可消耗
- choose_card_select / 发现加牌：按本回合即时价值；敌人无攻击意图→优先伤害/抽牌，有威胁→优先格挡
- 删牌优先删最没用牌；升级/附魔优先提升幅度大或有 combo 的牌
""".strip(),
    "MODAL": """
【弹窗】优先处理：
1. confirm_modal 确认，或 dismiss_modal 关闭
2. 弹窗消失前不要做其它决策
""".strip(),
    "REST": """
【休息点（火堆）】由程序自动处理。
1. 血量 < 20：HEAL（睡觉）
2. Boss 前最后一个火堆且血量 < 45：HEAL（为 Boss 战储备血量）
3. 血量 20–40：倾向 HEAL
4. 血量 ≥ 20 且不满足上条：SMITH（锻造）→ CARD_SELECTION 自动选升级牌
5. 完成后 proceed 离开
""".strip(),
    "COMBAT": """
【战斗】最高优先：出牌 → end_turn（禁止 save_and_quit / 重开 SL）
0. 程序自动：战斗第一回合/Boss 战每回合开始先用开局增益药水（力量/敏捷/再生等），再用卡牌/能量药水
0b. 程序自动：出牌后 end_turn 前，预计受伤>10 用格挡药；致死风险用防御药；可斩杀/补刀用伤害药
1. 用当前能量尽量打出可出的牌，然后 end_turn；普通小怪 defense_priority=high 优先格挡；精英/Boss defense_priority=moderate 攻防并用（不能只防不输出）
2. 就算 end_turn 会死，也要 play_card 打完再 end_turn
3. 只有「本回合能斩杀」与「尽量出牌」同级最高优先
4. 规划顺序：斩杀 → 无厌沙虫沙坑≤2 时狂乱逃离 → 顺序依赖 setup → payoff → 不能杀则集火低血 → 攻击/功能/抽牌/高费 → 有余力再防御 → end_turn
4a. 无厌沙虫：沙坑(Sandpit)归零瞬间死亡；狂乱逃离使沙坑+1，沙坑≤1 时 end_turn 前必须打出（仅次于斩杀）
4b. 精英残血且 next_turn_kill_projection 显示下回合可斩杀时，当轮适当防御
5. 读 combat_context.turn_order_planning 与 hand.dynamic_values；多敌人看 multi_enemy_targeting
6. play_card 用 card_id；多张同名加 card_index
7. 若出现 CARD_SELECTION 先完成选牌
""".strip(),
}


class GameFlow:
    """处理开局、选角、弹窗、商店等可自动完成的流程。"""

    def __init__(self) -> None:
        self._shop_flow = ShopFlow()
        self._map_flow = MapFlow()
        self._event_flow = EventFlow()
        self._card_selection_flow = CardSelectionFlow()
        self._character_select_flow = CharacterSelectFlow()
        self._rest_flow = RestFlow()
        self._reward_flow = RewardFlow()
        self._chest_flow = ChestFlow()

    def try_auto_handle(
        self,
        client: Sts2Client,
        settings: Settings,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
        *,
        completed_runs: int = 0,
    ) -> AutoAction | None:
        screen = str(state.get("screen", "UNKNOWN"))
        self._shop_flow.reset_if_not_shop(screen)
        self._event_flow.reset_if_not_event(screen)
        self._card_selection_flow.reset_if_not_card_selection(screen)
        self._character_select_flow.reset_if_not_character_select(screen)
        names = {extract_action_name(a) for a in actions}

        if screen == "MODAL":
            return self._handle_modal(names)
        if screen == "COMBAT":
            prep = try_auto_combat_prep(state, actions)
            if prep is not None:
                return prep
            regen = try_auto_combat_regen_potion(state, actions)
            if regen is not None:
                return regen
        if screen == "MAIN_MENU":
            return self._handle_main_menu(names, settings, completed_runs=completed_runs)
        if screen == "GAME_OVER":
            return self._handle_run_end_screen(names, reason_prefix="阵亡结算")
        if screen == "VICTORY":
            return self._handle_run_end_screen(names, reason_prefix="通关结算")
        if screen == "CHARACTER_SELECT":
            auto = self._character_select_flow.try_handle(settings, state, names)
            if auto is not None and auto.action == "embark":
                self._rest_flow.reset_on_new_run()
                self._map_flow.reset_on_new_run()
            return auto
        if screen == "CARD_SELECTION":
            return self._card_selection_flow.try_handle(
                state,
                actions,
                smith_count=self._rest_flow.smith_count,
            )
        if screen == "EVENT":
            return self._event_flow.try_handle(state, actions)
        if screen == "MAP":
            return self._map_flow.try_handle(state, actions)
        if screen == "SHOP":
            return self._shop_flow.try_handle(state, actions)
        if screen == "REST":
            auto = self._rest_flow.try_handle(state, actions)
            if auto is not None:
                return auto
            return self._rest_fallback_action(state, actions)
        if screen == "REWARD":
            auto = self._reward_flow.try_handle(state, actions)
            if auto is not None:
                return auto
            return self._reward_fallback_action(state, actions)
        if screen == "CHEST":
            auto = self._chest_flow.try_handle(state, actions)
            if auto is not None:
                return auto
            return self._chest_fallback_action(state, actions)
        return None

    def decide_chest(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> AutoAction | None:
        auto = self._chest_flow.try_handle(state, actions)
        if auto is not None:
            return auto
        return self._chest_fallback_action(state, actions)

    @staticmethod
    def _chest_fallback_action(
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> AutoAction | None:
        names = {extract_action_name(a) for a in actions}
        if "open_chest" in names:
            return AutoAction("open_chest", reason="打开宝箱（兜底）")
        if "choose_treasure_relic" in names:
            return AutoAction(
                action="choose_treasure_relic",
                option_index=0,
                reason="选择第一个宝箱遗物（兜底）",
            )
        if "proceed" in names:
            return AutoAction("proceed", reason="离开宝箱房（兜底）")
        return None

    def decide_reward(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> AutoAction | None:
        auto = self._reward_flow.try_handle(state, actions)
        if auto is not None:
            return auto
        return self._reward_fallback_action(state, actions)

    @staticmethod
    def _reward_fallback_action(
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> AutoAction | None:
        names = {extract_action_name(a) for a in actions}
        if "resolve_rewards" in names:
            return AutoAction("resolve_rewards", reason="自动处理全部战斗奖励（兜底）")
        if "collect_rewards_and_proceed" in names:
            return AutoAction("collect_rewards_and_proceed", reason="一键领取奖励并继续（兜底）")
        if "claim_reward" in names:
            return AutoAction("claim_reward", option_index=0, reason="领取第一个可领奖励（兜底）")
        return None

    def decide_rest(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> AutoAction | None:
        auto = self._rest_flow.try_handle(state, actions)
        if auto is not None:
            return auto
        return self._rest_fallback_action(state, actions)

    @staticmethod
    def _rest_fallback_action(
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> AutoAction | None:
        from .rest_flow import _fallback_rest_option, _rest_reason

        names = {extract_action_name(a) for a in actions}
        if "choose_rest_option" not in names:
            if "proceed" in names:
                return AutoAction("proceed", reason="离开休息点")
            return None

        pick = _fallback_rest_option(state)
        index = pick.get("index")
        if not isinstance(index, int):
            return None
        return AutoAction(
            action="choose_rest_option",
            option_index=index,
            reason=_rest_reason(state, pick, smith_count=0),
        )

    def notify_map_choice(self, state: dict[str, Any], option_index: int | None) -> None:
        if option_index is None:
            return
        map_data = state.get("map") or {}
        target: tuple[int, int] | None = None
        for node in map_data.get("available_nodes") or []:
            if not isinstance(node, dict):
                continue
            if node.get("index") == option_index:
                row = node.get("row")
                col = node.get("col")
                if isinstance(row, int) and isinstance(col, int):
                    target = (row, col)
                    break
        self._map_flow.advance_plan_after_move(target)

    def get_playbook(self, screen: str) -> str:
        return SCREEN_PLAYBOOKS.get(screen, "")

    @staticmethod
    def _handle_modal(names: set[str | None]) -> AutoAction | None:
        if "confirm_modal" in names:
            return AutoAction("confirm_modal", reason="自动确认弹窗")
        if "dismiss_modal" in names:
            return AutoAction("dismiss_modal", reason="自动关闭弹窗")
        return None

    @staticmethod
    def _handle_main_menu(
        names: set[str | None],
        settings: Settings,
        *,
        completed_runs: int = 0,
    ) -> AutoAction | None:
        quota = settings.max_runs_per_session
        if quota > 0 and completed_runs >= quota:
            return None

        prefer_new_run = quota > 0 and completed_runs > 0

        if not prefer_new_run and "continue_run" in names:
            return AutoAction("continue_run", reason="自动继续未完成的对局")
        if settings.auto_start_game and "open_character_select" in names:
            if prefer_new_run:
                return AutoAction(
                    "open_character_select",
                    reason="上局已结束，自动开新局（跳过继续旧存档）",
                )
            return AutoAction("open_character_select", reason="自动打开角色选择开始新局")
        if prefer_new_run and "continue_run" in names:
            return AutoAction(
                "continue_run",
                reason="无法开新局，尝试继续（兜底）",
            )
        return None

    @staticmethod
    def _handle_run_end_screen(
        names: set[str | None],
        *,
        reason_prefix: str,
    ) -> AutoAction | None:
        if "return_to_main_menu" in names:
            return AutoAction(
                "return_to_main_menu",
                reason=f"自动从{reason_prefix}返回主菜单",
            )
        if "proceed" in names:
            return AutoAction("proceed", reason=f"自动从{reason_prefix}继续（proceed）")
        if "confirm_modal" in names:
            return AutoAction("confirm_modal", reason=f"自动确认{reason_prefix}弹窗")
        if "dismiss_modal" in names:
            return AutoAction("dismiss_modal", reason=f"自动关闭{reason_prefix}弹窗")
        return None
