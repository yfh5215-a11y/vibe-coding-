"""Run combat-loss report and session auto-tuning from logs."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sts2_strategy_engine.auto_tuner import apply_session_tuning


def main() -> None:
    payload = apply_session_tuning()
    print(payload.get("summary", "调参完成"))
    print(f"config/auto_tuning.json 已更新（批次 {payload.get('sessions_tuned')}）")
    print(f"报告: logs/auto_tuning_report.md")


if __name__ == "__main__":
    main()
