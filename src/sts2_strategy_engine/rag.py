from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .action_utils import extract_action_name, legal_action_names

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_KNOWLEDGE_DIR = _PROJECT_ROOT / "knowledge"

_RAG_DISCLAIMER = (
    "以下 RAG 内容是历史经验和策略笔记，只能作为参考。"
    "如果与当前局面或 available_actions 冲突，以当前局面和 available_actions 为准。"
)

# 敌人 ID/名称 → 知识文件 stem 与额外关键词
_ENEMY_KNOWLEDGE: dict[str, tuple[str, ...]] = {
    "GREMLIN_NOB": ("gremlin_nob", "nob", "地精", "大块头"),
    "GREMLIN_NOB_HARD": ("gremlin_nob", "nob"),
    "SENTRY": ("sentries", "sentinel", "哨兵"),
    "SENTRIES": ("sentries", "sentinel", "哨兵"),
    "LAGAVULIN": ("lagavulin", "乐加维林"),
    "THE_INSATIABLE": ("insatiable", "sandpit", "沙虫", "沙坑"),
}

# 界面 → 优先知识目录与关键词
_SCREEN_HINTS: dict[str, tuple[str, ...]] = {
    "COMBAT": ("combat",),
    "MAP": ("routing", "path", "路线", "精英", "商店"),
    "REWARD": ("cards", "选牌", "reward", "奖励"),
    "CARD_SELECTION": ("cards", "选牌", "删牌", "升级"),
    "SHOP": ("cards", "shop", "商店", "删牌"),
    "EVENT": ("routing", "event", "事件"),
    "REST": ("routing", "rest", "火堆", "睡觉"),
    "GAME_OVER": ("run_reviews", "失败", "复盘"),
}

# 合法操作名 → 关键词
_ACTION_KEYWORDS: dict[str, tuple[str, ...]] = {
    "choose_map_node": ("路线", "path", "地图", "精英", "商店"),
    "choose_reward_card": ("选牌", "reward", "奖励", "skip"),
    "skip_reward_cards": ("选牌", "skip", "跳过"),
    "buy_card": ("选牌", "商店", "buy"),
    "buy_relic": ("商店", "relic", "遗物"),
    "select_deck_card": ("删牌", "升级", "选牌"),
    "play_card": ("combat", "出牌", "攻击", "格挡"),
    "end_turn": ("combat", "回合"),
}


@dataclass(slots=True)
class RagChunk:
    source_file: str
    section_title: str
    text: str
    score: int
    matched_keywords: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RagResult:
    enabled: bool
    query_keywords: list[str] = field(default_factory=list)
    chunks: list[RagChunk] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)
    prompt_text: str = ""
    truncated: bool = False

    @property
    def hit(self) -> bool:
        return bool(self.chunks)


class RagRetriever:
    """轻量关键词 RAG：扫描 knowledge/*.md，按局面匹配段落。"""

    def __init__(
        self,
        *,
        knowledge_dir: Path | None = None,
        enabled: bool = True,
        max_chars: int = 3000,
        max_chunks: int = 5,
    ) -> None:
        self._knowledge_dir = Path(knowledge_dir) if knowledge_dir else _DEFAULT_KNOWLEDGE_DIR
        self._enabled = enabled
        self._max_chars = max(200, max_chars)
        self._max_chunks = max(1, min(max_chunks, 10))
        self._documents: list[tuple[str, str, list[tuple[str, str]]]] | None = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    def reload(self) -> None:
        self._documents = None

    def retrieve(
        self,
        state: dict[str, Any],
        available_actions: list[dict[str, Any]] | None = None,
    ) -> RagResult:
        if not self._enabled:
            return RagResult(enabled=False)

        keywords = self._build_keywords(state, available_actions or [])
        docs = self._load_documents()
        if not docs:
            return RagResult(
                enabled=True,
                query_keywords=keywords,
                prompt_text="",
            )

        scored: list[RagChunk] = []
        for rel_path, _full_text, sections in docs:
            for section_title, section_text in sections:
                score, matched = _score_section(
                    rel_path,
                    section_title,
                    section_text,
                    keywords,
                    state,
                )
                if score <= 0:
                    continue
                scored.append(RagChunk(
                    source_file=rel_path,
                    section_title=section_title,
                    text=section_text.strip(),
                    score=score,
                    matched_keywords=matched,
                ))

        scored.sort(key=lambda c: (-c.score, c.source_file, c.section_title))
        top = scored[: self._max_chunks]

        prompt_text, truncated = _format_prompt(top, self._max_chars)
        source_files = list(dict.fromkeys(c.source_file for c in top))

        return RagResult(
            enabled=True,
            query_keywords=keywords,
            chunks=top,
            source_files=source_files,
            prompt_text=prompt_text,
            truncated=truncated,
        )

    def _load_documents(self) -> list[tuple[str, str, list[tuple[str, str]]]]:
        if self._documents is not None:
            return self._documents

        documents: list[tuple[str, str, list[tuple[str, str]]]] = []
        root = self._knowledge_dir
        if not root.is_dir():
            self._documents = []
            return self._documents

        for path in sorted(root.rglob("*.md")):
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            rel = path.relative_to(root).as_posix()
            documents.append((rel, text, _split_sections(text)))

        self._documents = documents
        return self._documents

    def _build_keywords(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> list[str]:
        tokens: set[str] = set()

        screen = str(state.get("screen") or "").upper()
        if screen:
            tokens.add(screen.lower())
            for hint in _SCREEN_HINTS.get(screen, ()):
                tokens.add(hint)

        run = state.get("run") or {}
        floor = _optional_int(run.get("floor"))
        if floor is not None:
            tokens.add(f"floor_{floor}")
            if floor <= 17:
                tokens.add("act1")
                tokens.add("一层")
            if floor <= 8:
                tokens.add("early")
                tokens.add("前期")

        hp = _optional_int(run.get("current_hp")) or _optional_int(run.get("hp"))
        max_hp = _optional_int(run.get("max_hp"))
        if hp is not None and max_hp and max_hp > 0:
            if hp < max_hp * 0.5:
                tokens.update({"low_hp", "低血", "回血", "睡觉", "精英"})
            if hp < 35:
                tokens.update({"critical_hp", "贪精英"})

        ascension = _optional_int(run.get("ascension"))
        if ascension is not None and ascension >= 10:
            tokens.add("高进阶")

        combat = state.get("combat") or {}
        for enemy in combat.get("enemies") or []:
            if not isinstance(enemy, dict):
                continue
            enemy_id = str(enemy.get("enemy_id") or enemy.get("id") or "").upper()
            enemy_name = str(enemy.get("name") or "").lower()
            if enemy_id:
                tokens.add(enemy_id.lower())
            if enemy_name:
                tokens.add(enemy_name)
            for key, hints in _ENEMY_KNOWLEDGE.items():
                if key in enemy_id or key.lower() in enemy_name:
                    tokens.update(hints)

        for card in _iter_hand_cards(state):
            card_id = str(card.get("card_id") or "").lower()
            card_name = str(card.get("name") or "").lower()
            if card_id:
                tokens.add(card_id)
            if card_name:
                tokens.add(card_name)

        deck = run.get("deck") or []
        if isinstance(deck, list):
            attack_count = sum(
                1 for c in deck
                if isinstance(c, dict) and str(c.get("card_type") or "").lower() == "attack"
            )
            if attack_count >= 11:
                tokens.update({"attack_saturated", "攻击饱和", "格挡", "选牌"})

        for action_name in legal_action_names(actions):
            tokens.add(action_name)
            for kw in _ACTION_KEYWORDS.get(action_name, ()):
                tokens.add(kw)

        if state.get("rewards") or state.get("reward"):
            tokens.update({"reward", "选牌", "奖励", "cards"})
        if state.get("shop"):
            tokens.update({"shop", "商店", "删牌"})
        if state.get("event"):
            tokens.update({"event", "事件"})
        if state.get("card_selection") or state.get("selection"):
            tokens.update({"选牌", "删牌", "升级", "cards"})

        return sorted(tokens)


def build_rag_prompt_section(result: RagResult) -> str:
    """组装注入 user prompt 的 RAG 段落；无命中时返回空字符串。"""
    if not result.enabled:
        return ""
    if not result.hit:
        return (
            f"{_RAG_DISCLAIMER}\n\n"
            "【RAG 策略笔记】\n无相关 RAG 命中。"
        )
    parts = [
        _RAG_DISCLAIMER,
        "",
        "【RAG 策略笔记】",
        f"检索关键词: {', '.join(result.query_keywords[:24])}"
        + (" …" if len(result.query_keywords) > 24 else ""),
        f"命中文件: {', '.join(result.source_files)}",
        "",
        result.prompt_text,
    ]
    if result.truncated:
        parts.append("（内容已按 RAG_MAX_CHARS 截断）")
    return "\n".join(parts)


def _split_sections(text: str) -> list[tuple[str, str]]:
    """按 ## / ### 标题切分段落。"""
    sections: list[tuple[str, str]] = []
    current_title = "概述"
    current_lines: list[str] = []

    for line in text.splitlines():
        if re.match(r"^#{1,3}\s+", line):
            if current_lines:
                body = "\n".join(current_lines).strip()
                if body:
                    sections.append((current_title, body))
            current_title = re.sub(r"^#{1,3}\s+", "", line).strip() or "概述"
            current_lines = []
        else:
            current_lines.append(line)

    if current_lines:
        body = "\n".join(current_lines).strip()
        if body:
            sections.append((current_title, body))

    if not sections and text.strip():
        sections.append(("概述", text.strip()))

    return sections


def _score_section(
    rel_path: str,
    section_title: str,
    section_text: str,
    keywords: list[str],
    state: dict[str, Any],
) -> tuple[int, list[str]]:
    blob = f"{rel_path} {section_title} {section_text}".lower()
    score = 0
    matched: list[str] = []

    for kw in keywords:
        kw_lower = kw.lower()
        if len(kw_lower) < 2 and kw_lower not in {"hp"}:
            continue
        if kw_lower in blob or kw_lower.replace("_", " ") in blob:
            weight = 3 if kw_lower in rel_path.lower() else 2
            if kw_lower in section_title.lower():
                weight += 2
            score += weight
            matched.append(kw)

    # 路径与界面的弱匹配
    screen = str(state.get("screen") or "").upper()
    path_lower = rel_path.lower()
    if screen == "COMBAT" and path_lower.startswith("combat/"):
        score += 2
    if screen == "MAP" and "routing" in path_lower:
        score += 3
    if screen in {"REWARD", "CARD_SELECTION", "SHOP"} and "cards" in path_lower:
        score += 3
    if screen == "GAME_OVER" and "run_reviews" in path_lower:
        score += 4

    # 文件名 stem 匹配
    stem = Path(rel_path).stem.lower()
    for kw in keywords:
        if kw.lower().replace("_", "") in stem.replace("_", ""):
            score += 5
            matched.append(kw)

    return score, list(dict.fromkeys(matched))


def _format_prompt(chunks: list[RagChunk], max_chars: int) -> tuple[str, bool]:
    if not chunks:
        return "", False

    parts: list[str] = []
    total = 0
    truncated = False

    for chunk in chunks:
        header = f"### [{chunk.source_file}] {chunk.section_title}"
        if chunk.matched_keywords:
            header += f" (命中: {', '.join(chunk.matched_keywords[:8])})"
        block = f"{header}\n{chunk.text}"
        if total + len(block) + 2 > max_chars:
            remaining = max_chars - total - len(header) - 10
            if remaining > 80:
                parts.append(f"{header}\n{chunk.text[:remaining]}…")
                truncated = True
            else:
                truncated = True
            break
        parts.append(block)
        total += len(block) + 2

    return "\n\n".join(parts), truncated


def _iter_hand_cards(state: dict[str, Any]) -> list[dict[str, Any]]:
    combat = state.get("combat") or {}
    hand = combat.get("hand")
    if not isinstance(hand, list):
        return []
    return [c for c in hand if isinstance(c, dict)]


def _optional_int(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None
