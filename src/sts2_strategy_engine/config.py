from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(_PROJECT_ROOT / ".env")


_PLACEHOLDER_API_KEYS = frozenset({
    "你的密钥",
    "your-api-key",
    "sk-your-key-here",
    "sk-replace-me",
})


def _validate_openai_api_key(api_key: str) -> None:
    if api_key in _PLACEHOLDER_API_KEYS:
        raise ValueError(
            "OPENAI_API_KEY 仍是占位符（你的密钥）。请编辑 .env，填入真实的 OpenAI API Key（仅英文/数字）。"
        )
    try:
        api_key.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError(
            "OPENAI_API_KEY 含有非 ASCII 字符，无法用于 HTTP 请求。"
            "请检查 .env 是否仍写着中文占位符「你的密钥」，并替换为真实 API Key。"
        ) from exc


def _optional_int(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    return int(raw)


def _env_flag(name: str, default: bool = True) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    openai_api_key: str
    openai_base_url: str
    openai_model: str
    sts2_api_base_url: str
    target_ascension: int
    target_character_index: int | None
    auto_start_game: bool
    max_runs_per_session: int
    close_game_after_session: bool
    auto_tune_after_session: bool
    auto_restart_after_session: bool
    plan_per_turn: bool
    pause_hotkey_enabled: bool
    pause_hotkey: str
    step_delay_seconds: float
    transition_poll_seconds: float
    transition_timeout_seconds: float
    max_steps_per_run: int
    use_rag: bool
    rag_max_chars: int

    @classmethod
    def from_env(cls) -> Settings:
        api_key = os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise ValueError(
                "缺少 OPENAI_API_KEY。请复制 .env.example 为 .env 并填入你的 AI 密钥。"
            )
        _validate_openai_api_key(api_key)

        return cls(
            openai_api_key=api_key,
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip(),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o").strip(),
            sts2_api_base_url=os.getenv("STS2_API_BASE_URL", "http://127.0.0.1:8080").strip(),
            target_ascension=int(os.getenv("TARGET_ASCENSION", "0")),
            target_character_index=_optional_int("TARGET_CHARACTER_INDEX"),
            auto_start_game=_env_flag("AUTO_START_GAME", default=True),
            max_runs_per_session=int(os.getenv("MAX_RUNS_PER_SESSION", "10")),
            close_game_after_session=_env_flag("CLOSE_GAME_AFTER_SESSION", default=True),
            auto_tune_after_session=_env_flag("AUTO_TUNE_AFTER_SESSION", default=True),
            auto_restart_after_session=_env_flag("AUTO_RESTART_AFTER_SESSION", default=True),
            plan_per_turn=_env_flag("PLAN_PER_TURN", default=True),
            pause_hotkey_enabled=_env_flag("PAUSE_HOTKEY_ENABLED", default=True),
            pause_hotkey=os.getenv("PAUSE_HOTKEY", "p").strip().lower() or "p",
            step_delay_seconds=float(os.getenv("STEP_DELAY_SECONDS", "0.3")),
            transition_poll_seconds=float(os.getenv("TRANSITION_POLL_SECONDS", "0.08")),
            transition_timeout_seconds=float(os.getenv("TRANSITION_TIMEOUT_SECONDS", "30")),
            max_steps_per_run=int(os.getenv("MAX_STEPS_PER_RUN", "2000")),
            use_rag=_env_flag("USE_RAG", default=True),
            rag_max_chars=int(os.getenv("RAG_MAX_CHARS", "3000")),
        )
