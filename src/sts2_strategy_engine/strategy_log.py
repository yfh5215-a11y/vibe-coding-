from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .strategy_engine import StrategyDecision
from .turn_plan import TurnPlan
from .utf8_io import dumps_json

if TYPE_CHECKING:
    from .rag import RagResult


class StrategyLogger:
    """记录每一步策略决策，方便复盘和改进。"""

    def __init__(self, logs_dir: Path, goal: str = "") -> None:
        self._logs_dir = logs_dir
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self._md = self._logs_dir / f"strategy_{stamp}.md"
        self._jsonl = self._logs_dir / f"strategy_{stamp}.jsonl"
        self._step = 0
        self._md.write_text(
            f"# STS2 策略决策日志\n\n"
            f"- 时间: {datetime.now():%Y-%m-%d %H:%M:%S}\n"
            f"- 目标: {goal or '未设置'}\n"
            f"- 改策略请编辑: `config/decision_points.json`\n"
            f"- 改 RAG 知识请编辑: `knowledge/` 文件夹\n\n---\n\n",
            encoding="utf-8",
        )

    @property
    def path(self) -> Path:
        return self._md

    @property
    def jsonl_path(self) -> Path:
        return self._jsonl

    def log(
        self,
        *,
        screen: str,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
        decision: StrategyDecision,
        tag: str = "",
    ) -> None:
        self._step += 1
        prefix = f" [{tag}]" if tag else ""
        lines = [
            f"## 第 {self._step} 步{prefix}",
            f"- 界面: `{screen}`",
            f"- 局面: {decision.screen_summary or '—'}",
            f"- 操作: `{decision.action}`",
            f"- 理由: {decision.reason or '—'}",
        ]
        if decision.risk:
            lines.append(f"- 风险: {decision.risk}")
        if decision.decision_point_analysis:
            lines.append("\n### 策略要点分析")
            for item in decision.decision_point_analysis:
                if isinstance(item, dict):
                    lines.append(
                        f"- **{item.get('point_id', '?')}**: {item.get('analysis', '')}"
                    )
                else:
                    lines.append(f"- {item}")
        if decision.options_considered:
            lines.append("\n### 备选方案")
            for i, o in enumerate(decision.options_considered, 1):
                if isinstance(o, dict):
                    lines.append(
                        f"{i}. `{o.get('action')}` 得分{o.get('score', '?')} "
                        f"优:{o.get('pros', '')} 缺:{o.get('cons', '')}"
                    )
                else:
                    lines.append(f"{i}. {o}")
        lines.extend(["", "---", ""])
        self._append_md(lines)
        self._append_jsonl({
            "step": self._step,
            "type": "single_step",
            "tag": tag,
            "screen": screen,
            "decision": _to_log_dict(decision),
            "actions": actions,
        })

    def log_turn_plan(self, plan: TurnPlan) -> None:
        lines = [
            "### 回合计划 turn_plan",
            f"- 总体思路: {plan.reasoning_summary or '—'}",
            "- 计划步骤:",
        ]
        for i, action in enumerate(plan.actions, 1):
            card_part = ""
            if action.card_id:
                card_part = f" card_id={action.card_id}"
            elif action.card:
                card_part = f" card={action.card}"
            target_part = f" target={action.target}" if action.target else ""
            lines.append(
                f"  {i}. `{action.action}`{card_part}{target_part} — {action.reason or '—'}"
            )
        lines.extend(["", "---", ""])
        self._append_md(lines)
        self._append_jsonl({
            "type": "turn_plan",
            "reasoning_summary": plan.reasoning_summary,
            "actions": [_to_log_dict(action) for action in plan.actions],
        })

    def log_plan_step_result(
        self,
        *,
        plan_index: int,
        action_name: str,
        reason: str,
        success: bool,
        detail: str = "",
    ) -> None:
        status = "成功" if success else "失败"
        lines = [
            f"- 计划步骤 {plan_index}: `{action_name}` — {status}",
            f"  - 理由: {reason or '—'}",
        ]
        if detail:
            lines.append(f"  - 详情: {detail}")
        self._append_md(lines)
        self._append_jsonl({
            "type": "plan_step_result",
            "plan_index": plan_index,
            "action": action_name,
            "reason": reason,
            "success": success,
            "detail": detail,
        })

    def log_replan(self, reason: str) -> None:
        lines = [f"**触发重规划**: {reason}", ""]
        self._append_md(lines)
        self._append_jsonl({"type": "replan", "reason": reason})

    def log_fallback(self, reason: str) -> None:
        lines = [f"**退回单步决策 fallback**: {reason}", ""]
        self._append_md(lines)
        self._append_jsonl({"type": "fallback", "reason": reason})

    def log_available_actions(
        self,
        *,
        screen: str,
        actions: list[dict[str, Any]],
        state: dict[str, Any] | None = None,
        tag: str = "",
    ) -> None:
        prefix = f" [{tag}]" if tag else ""
        state_actions = None
        if isinstance(state, dict):
            state_actions = state.get("available_actions") or state.get("actions")
        lines = [
            f"### 可用操作 raw{prefix}",
            f"- 界面: `{screen}`",
            f"- /actions/available 解析后: {dumps_json(actions)}",
        ]
        if state_actions is not None:
            lines.append(f"- state 中原始列表: {dumps_json(state_actions)}")
        if isinstance(state, dict) and str(state.get("screen", "")) == "COMBAT":
            from .card_ref import build_turn_energy_plan, iter_hand_cards

            hand = iter_hand_cards(state)
            energy_plan = build_turn_energy_plan(state)
            lines.append(
                f"- 手牌摘要: total={len(hand)} playable={energy_plan.get('playable_total')} "
                f"energy={energy_plan.get('energy')}"
            )
        lines.extend(["", "---", ""])
        self._append_md(lines)
        self._append_jsonl({
            "type": "available_actions",
            "tag": tag,
            "screen": screen,
            "actions": actions,
            "state_actions": state_actions,
        })

    def log_rag_retrieval(
        self,
        *,
        screen: str,
        result: RagResult,
        context: str = "",
    ) -> None:
        """记录 RAG 检索结果（decide / plan_turn 前）。"""
        context_label = f" [{context}]" if context else ""
        lines = [
            f"### RAG 检索{context_label}",
            f"- 界面: `{screen}`",
            f"- RAG 开关: {'开' if result.enabled else '关'}",
        ]
        if not result.enabled:
            lines.extend(["- 状态: 未启用 RAG", "", "---", ""])
            self._append_md(lines)
            self._append_jsonl({
                "type": "rag_retrieval",
                "screen": screen,
                "context": context,
                "enabled": False,
                "hit": False,
                "message": "RAG 未启用",
            })
            return

        if not result.hit:
            lines.extend([
                "- 命中: 无相关 RAG 命中",
                f"- 检索关键词: {', '.join(result.query_keywords[:30]) or '—'}",
                "",
                "---",
                "",
            ])
            self._append_jsonl({
                "type": "rag_retrieval",
                "screen": screen,
                "context": context,
                "enabled": True,
                "hit": False,
                "query_keywords": result.query_keywords,
                "message": "无相关 RAG 命中",
            })
            self._append_md(lines)
            return

        lines.append(f"- 命中文件: {', '.join(result.source_files)}")
        lines.append(f"- 检索关键词: {', '.join(result.query_keywords[:30])}")
        if result.truncated:
            lines.append("- 注: 内容已按 RAG_MAX_CHARS 截断")
        lines.append("- 使用片段:")
        for chunk in result.chunks:
            preview = chunk.text.replace("\n", " ")[:120]
            kw = f" [{', '.join(chunk.matched_keywords[:6])}]" if chunk.matched_keywords else ""
            lines.append(
                f"  - `{chunk.source_file}` / {chunk.section_title}{kw} (分={chunk.score}): {preview}…"
            )
        lines.extend(["", "---", ""])
        self._append_md(lines)
        self._append_jsonl({
            "type": "rag_retrieval",
            "screen": screen,
            "context": context,
            "enabled": True,
            "hit": True,
            "query_keywords": result.query_keywords,
            "source_files": result.source_files,
            "truncated": result.truncated,
            "chunks": [
                {
                    "source_file": c.source_file,
                    "section_title": c.section_title,
                    "score": c.score,
                    "matched_keywords": c.matched_keywords,
                    "text_preview": c.text[:200],
                }
                for c in result.chunks
            ],
        })

    def log_decision_failure(
        self,
        *,
        screen: str,
        error: str,
        attempt: int,
        actions: list[dict[str, Any]],
    ) -> None:
        lines = [
            f"**决策失败** 第 {attempt} 次",
            f"- 界面: `{screen}`",
            f"- 错误: {error}",
            f"- 合法操作: {dumps_json(actions)}",
            "",
        ]
        self._append_md(lines)
        self._append_jsonl({
            "type": "decision_failure",
            "screen": screen,
            "attempt": attempt,
            "error": error,
            "actions": actions,
        })

    def log_combat_snapshot(self, snapshot: dict[str, Any]) -> None:
        enemy_key = snapshot.get("enemy_key") or "(未识别)"
        hp = snapshot.get("hp_start")
        floor = snapshot.get("floor")
        lines = [
            "### 战斗快照 combat_snapshot",
            f"- 楼层: {floor if floor is not None else '?'}",
            f"- 战前HP: {hp if hp is not None else '?'}",
            f"- 敌人: {enemy_key}",
            "",
            "---",
            "",
        ]
        self._append_md(lines)
        self._append_jsonl(snapshot)

    def log_combat_end(self, record: dict[str, Any]) -> None:
        lines = [
            "### 战斗结束 combat_end",
            f"- 敌人: {record.get('enemy_key', '?')}",
            f"- 楼层: {record.get('floor', '?')}",
            f"- 战损: {record.get('hp_loss', '?')} ({record.get('hp_start')} → {record.get('hp_end')})",
            f"- 回合: {record.get('turns', '?')} | 用药: {record.get('potions_used', 0)}",
            "",
            "---",
            "",
        ]
        self._append_md(lines)
        self._append_jsonl(record)


    def _append_md(self, lines: list[str]) -> None:
        with self._md.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
            if lines and not lines[-1].endswith("\n"):
                handle.write("\n")

    def _append_jsonl(self, record: dict[str, Any]) -> None:
        with self._jsonl.open("a", encoding="utf-8") as handle:
            handle.write(dumps_json(record) + "\n")


def _to_log_dict(obj: Any) -> dict[str, Any]:
    if is_dataclass(obj):
        return asdict(obj)
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    raise TypeError(f"无法序列化为日志字典: {type(obj)!r}")
