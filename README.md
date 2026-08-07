# STS2 Strategy Engine

《杀戮尖塔 2》AI 自动跑局引擎 — 用可编辑的策略文件驱动 LLM 决策，配合大量程序化规则（地图、商店、事件、斩杀模拟等），并记录完整思考日志。

依赖 [STS2-Agent](https://github.com/CharTyr/STS2-Agent) 模组提供游戏接口。

## 仓库结构

```text
vibe coding project/          ← 统一仓库根目录
  main.py                     ← 启动入口（菜单：安装依赖 / 运行）
  config/
    decision_points.json      ← 游戏策略（主要编辑这个）
    auto_tuning.json          ← 自动调参结果（跑局后生成/更新）
  src/sts2_strategy_engine/   ← 主力代码（36 个模块）
  knowledge/                  ← RAG 本地知识库
  scripts/                    ← 工具脚本
  logs/                       ← 运行日志（含历史跑局记录）
```

## 快速开始

### 1. 安装游戏模组

将 STS2AIAgent 的 3 个文件放入游戏 `mods/` 文件夹，启动游戏，确认：

```text
http://127.0.0.1:8080/health
```

### 2. 配置环境

```powershell
cd "F:\vibe coding project"
copy .env.example .env
```

编辑 `.env` 填入 `OPENAI_API_KEY`。

### 3. 安装依赖

```powershell
python -m pip install -e .
```

或在 `python main.py` 菜单里选 **1**。

### 4. 编辑策略

打开 `config/decision_points.json`，按界面（战斗/地图/商店等）编写规则。

### 5. 运行

```powershell
python main.py
```

选 **2** 开始运行。程序会**从主菜单自动开始**（需 `AUTO_START_GAME=true`），默认**每次启动连续进行 10 局**（`MAX_RUNS_PER_SESSION=10`，设为 `0` 表示不限）。

日志输出在 `logs/strategy_*.md` 和 `logs/strategy_*.jsonl`。

## 战斗整回合规划

默认开启（`.env` 中 `PLAN_PER_TURN=true`）。在**战斗玩家回合**时，AI 会一次返回整回合出牌顺序，程序逐步执行；每步执行后重新读取游戏状态。

| 情况 | 行为 |
|------|------|
| 某步操作不再合法 | 停止当前计划，重新 `plan_turn()` |
| 打出高方差牌（祭品、杂技等） | 自动重规划 |
| 执行 `end_turn` | 结束本回合计划 |
| 规划连续失败 2 次 | 退回单步 `decide()` |
| 相同 turn_plan 重复 3 次 | 强制 `end_turn`（防卡死） |

关闭整回合规划：`.env` 设 `PLAN_PER_TURN=false`。

## 如何改进策略

1. 跑一局，看 `logs/strategy_*.md` 里 AI 的「策略要点分析」
2. 修改 `config/decision_points.json` 或 `knowledge/` 下的 markdown
3. 重新运行（运行中按 `P` 可暂停并重载策略配置）

## 前置要求

- Python 3.11+
- Slay the Spire 2 + STS2-Agent 模组
- OpenAI 兼容 API 密钥
