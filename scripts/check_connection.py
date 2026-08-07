from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sts2_strategy_engine.client import Sts2Client  # noqa: E402
from sts2_strategy_engine.config import Settings  # noqa: E402


def main() -> None:
    settings = Settings.from_env()
    client = Sts2Client(settings.sts2_api_base_url)
    try:
        health = client.get_health()
        state = client.get_state()
        actions = client.get_available_actions()
    except Exception as exc:  # noqa: BLE001
        print(f"连接失败: {exc}")
        sys.exit(1)
    print("连接成功")
    print(f"health: {health}")
    print(f"screen: {state.get('screen')}")
    print(f"actions: {len(actions)}")


if __name__ == "__main__":
    main()
