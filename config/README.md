# 策略配置说明

## 核心文件

- `decision_points.json` — **游戏策略主文件**

## 已支持的游戏流程

| 界面 | 功能 | 主要操作 |
|------|------|----------|
| `MAIN_MENU` | 开始游戏 | `continue_run` / `open_character_select` |
| `CHARACTER_SELECT` | 选择角色、调进阶、出发 | `select_character` / `increase_ascension` / `embark` |
| `MAP` | 选择路线 | `choose_map_node` |
| `REWARD` | 拾取金币/药水/遗物/卡牌 | `claim_reward` / `collect_rewards_and_proceed` / `choose_reward_card` |
| `CHEST` | 宝箱遗物 | `open_chest` / `choose_treasure_relic` / `proceed` |
| `COMBAT` | 战斗 | `play_card` / `end_turn` / `use_potion` |
| `SHOP` | 商店购物 | `buy_relic` / `buy_card` / `buy_potion` |
| `MODAL` | 弹窗 | `confirm_modal` / `dismiss_modal` |

## 自动流程（不需 AI）

程序会在以下情况**自动操作**（见 `game_flow.py`）：

- 主菜单：自动继续对局或打开角色选择
- 角色选择：自动选角色、调进阶、出发
- 弹窗：自动确认或关闭

地图选路和奖励拾取由 **AI + 策略规则** 决策。

## 环境变量（.env）

| 变量 | 说明 |
|------|------|
| `AUTO_START_GAME` | `true` 时从主菜单自动开新局 |
| `TARGET_CHARACTER_INDEX` | 自动选择的角色索引（从 0 开始） |
| `TARGET_ASCENSION` | 自动调整到的进阶等级 |
