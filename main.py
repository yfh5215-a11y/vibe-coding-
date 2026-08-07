from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from sts2_strategy_engine.utf8_io import configure_utf8_stdio  # noqa: E402

configure_utf8_stdio()

from sts2_strategy_engine.client import Sts2Client  # noqa: E402
from sts2_strategy_engine.config import Settings  # noqa: E402
from sts2_strategy_engine.runner import GameRunner  # noqa: E402
from sts2_strategy_engine.run_history import RunHistoryTracker  # noqa: E402
from sts2_strategy_engine.strategy_engine import StrategyEngine  # noqa: E402
from sts2_strategy_engine.strategy_log import StrategyLogger  # noqa: E402


def _print_banner() -> None:
    print("=" * 50)
    print("STS2 Strategy Engine")
    print("=" * 50)


def _print_menu() -> None:
    print()
    print("请选择：")
    print("  1. 进入程序（安装/更新依赖，首次使用选这个）")
    print("  2. 开始程序（运行策略引擎）")
    print("  0. 退出")
    print()


def _install_dependencies() -> None:
    print("正在安装/更新依赖，请稍候...")
    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-e", "."],
            cwd=ROOT,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        print(f"安装失败: {exc}")
        return

    env_file = ROOT / ".env"
    example_file = ROOT / ".env.example"
    if not env_file.exists() and example_file.exists():
        print()
        print("提示：尚未创建 .env 配置文件。")
        print(f"请复制 {example_file.name} 为 .env，并填入 OPENAI_API_KEY。")
    print("安装完成。现在可以输入 2 开始运行。")


def _run_engine() -> str:
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        print(f"配置错误: {exc}")
        print("请先完成选项 1 安装依赖，并检查 .env 配置。")
        return "error"

    logs_dir = ROOT / "logs"
    _bootstrap = StrategyEngine(settings)
    logger = StrategyLogger(logs_dir, goal=_bootstrap.goal)
    engine = StrategyEngine(settings, logger=logger)
    run_history = RunHistoryTracker(logs_dir, strategy_log_path=logger.path)
    runner = GameRunner(
        settings,
        Sts2Client(settings.sts2_api_base_url),
        engine,
        logger,
        run_history=run_history,
    )

    try:
        return runner.run()
    except KeyboardInterrupt:
        print("\n已停止运行。")
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"运行出错: {exc}")
        logger.write(f"## 异常\n{exc}")
        return "error"


def main() -> None:
    _print_banner()
    print("关闭本窗口不必重启电脑；运行结束后会回到此菜单，输入 2 即可再次开始。")
    print("默认每次启动连续进行 10 局；跑满后自动调参并可选自动开始下一批。")

    while True:
        _print_menu()
        try:
            choice = input("请输入选项 [0/1/2]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见。")
            return

        if choice == "1":
            _install_dependencies()
            continue

        if choice == "2":
            try:
                settings = Settings.from_env()
            except ValueError:
                settings = None
            while True:
                try:
                    reason = _run_engine()
                except KeyboardInterrupt:
                    break
                if reason != "quota":
                    break
                if settings is None or not settings.auto_restart_after_session:
                    print()
                    print("本批已结束并完成自动调参。输入 2 开始下一批（将使用最新权重）。")
                    break
                print()
                print("自动开始下一批（已应用最新调参）...")
            continue

        if choice == "0":
            print("再见。")
            return

        print("无效输入，请输入 1、2 或 0。")


if __name__ == "__main__":
    main()
