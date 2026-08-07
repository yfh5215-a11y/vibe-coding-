from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .action_utils import extract_action_name
from .auto_action import AutoAction
from .card_meta import survival_context_score
from .chest_flow import RELIC_RARITY_SCORE
from .deck_selection import JUNK_CARD_IDS, removal_score, reward_card_score
from .card_ref import normalize_card_id

GOLD_SPEND_RICH = 300
GOLD_SPEND_HOARDING = 500


@dataclass(slots=True)
class ShopItem:
    kind: str
    index: int
    name: str
    price: int
    card_id: str | None = None
    rarity: str | None = None
    relic_id: str | None = None


def build_shop_summary(state: dict[str, Any]) -> dict[str, Any]:
    shop = state.get("shop") or {}
    run = state.get("run") or {}

    def _items(key: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item in shop.get(key) or []:
            if not isinstance(item, dict):
                continue
            rows.append({
                "index": _shop_item_index(item),
                "name": item.get("name"),
                "price": item.get("price"),
                "is_stocked": _shop_item_in_stock(item),
                "enough_gold": item.get("enough_gold"),
                "available": item.get("available"),
                "card_id": item.get("card_id"),
                "rarity": item.get("rarity"),
                "relic_id": item.get("relic_id"),
                "rules_text": item.get("resolved_rules_text") or item.get("rules_text"),
            })
        return rows

    removal = shop.get("card_removal")
    return {
        "gold": run.get("gold"),
        "floor": run.get("floor"),
        "act": run.get("act"),
        "is_open": shop.get("is_open"),
        "can_open": shop.get("can_open"),
        "can_close": shop.get("can_close"),
        "cards": _items("cards"),
        "relics": _items("relics"),
        "potions": _items("potions"),
        "card_removal": removal if isinstance(removal, dict) else None,
        "empty_potion_slots": _count_empty_potion_slots(run),
    }


class ShopFlow:
    """商店由程序驱动：先打开货架，有钱且值得买就买，花光或没好货再离开。"""

    def __init__(self) -> None:
        self._steps_on_shop = 0
        self._leave_after_close = False

    def reset_if_not_shop(self, screen: str) -> None:
        if screen != "SHOP":
            self._steps_on_shop = 0
            self._leave_after_close = False

    def try_handle(
        self,
        state: dict[str, Any],
        actions: list[dict[str, Any]],
    ) -> AutoAction | None:
        screen = str(state.get("screen", ""))
        if screen != "SHOP":
            return None

        self._steps_on_shop += 1
        names = {extract_action_name(item) for item in actions}
        shop = state.get("shop") or {}
        run = state.get("run") or {}
        deck = [
            card for card in (run.get("deck") or [])
            if isinstance(card, dict)
        ]
        gold = _optional_int(run.get("gold")) or 0
        is_open = shop.get("is_open") is True

        if self._steps_on_shop >= 24:
            return _force_leave_shop(names, shop, reason="商店停留过久，强制离开")

        if not is_open:
            if self._leave_after_close:
                if "proceed" in names:
                    return AutoAction("proceed", reason="购物结束，离开商店返回地图")
                return None

            if "open_shop_inventory" in names and shop.get("can_open") is True:
                return AutoAction("open_shop_inventory", reason="自动打开商店货架")

            return None

        purchase = pick_best_purchase(shop, gold, run, deck=deck)
        if purchase is not None:
            if purchase.kind == "removal":
                action_name = "remove_card_at_shop"
            else:
                action_name = f"buy_{purchase.kind}"
            if action_name in names:
                return AutoAction(
                    action_name,
                    option_index=purchase.index,
                    reason=(
                        f"自动购买 {purchase.name}（{purchase.price} 金，"
                        f"剩余 {gold - purchase.price} 金）"
                    ),
                )

        if not _has_worthwhile_purchase(shop, gold, run, deck=deck):
            self._leave_after_close = True
            if "close_shop_inventory" in names and shop.get("can_close") is True:
                return AutoAction(
                    "close_shop_inventory",
                    reason="没有买得起或值得买的商品，关闭货架准备离开",
                )
            return None

        return None


def pick_best_purchase(
    shop: dict[str, Any],
    gold: int,
    run: dict[str, Any],
    *,
    deck: list[dict[str, Any]] | None = None,
) -> ShopItem | None:
    deck = deck or []
    candidates: list[ShopItem] = []

    for relic in shop.get("relics") or []:
        item = _shop_item_from_row("relic", relic, gold)
        if item is not None:
            candidates.append(item)

    for card in shop.get("cards") or []:
        item = _shop_item_from_row("card", card, gold)
        if item is not None and _is_worth_buying_card(item, run, deck=deck):
            candidates.append(item)

    for potion in shop.get("potions") or []:
        item = _shop_item_from_row("potion", potion, gold)
        if item is not None and _is_worth_buying_potion(item, run):
            candidates.append(item)

    removal = shop.get("card_removal")
    if isinstance(removal, dict) and _should_buy_removal(removal, shop, gold, run, deck):
        price = _optional_int(removal.get("price")) or 9999
        candidates.append(
            ShopItem(
                kind="removal",
                index=0,
                name="删牌服务",
                price=price,
            )
        )

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: (
            _purchase_priority(item),
            -_shop_item_value(item, run, deck),
            item.price,
        )
    )
    return candidates[0]


def _has_worthwhile_purchase(
    shop: dict[str, Any],
    gold: int,
    run: dict[str, Any],
    *,
    deck: list[dict[str, Any]] | None = None,
) -> bool:
    deck = deck or []
    for relic in shop.get("relics") or []:
        if _shop_item_from_row("relic", relic, gold) is not None:
            return True

    for card in shop.get("cards") or []:
        item = _shop_item_from_row("card", card, gold)
        if item is not None and _is_worth_buying_card(item, run, deck=deck):
            return True

    for potion in shop.get("potions") or []:
        item = _shop_item_from_row("potion", potion, gold)
        if item is not None and _is_worth_buying_potion(item, run):
            return True

    removal = shop.get("card_removal")
    if isinstance(removal, dict) and _should_buy_removal(removal, shop, gold, run, deck):
        return True

    return False


def _shop_item_value(
    item: ShopItem,
    run: dict[str, Any],
    deck: list[dict[str, Any]],
) -> int:
    if item.kind == "relic":
        rarity = str(item.rarity or "").lower()
        return RELIC_RARITY_SCORE.get(rarity, 12) + 20

    if item.kind == "card":
        card = {
            "card_id": item.card_id,
            "name": item.name,
            "rarity": item.rarity,
        }
        return reward_card_score(card, deck=deck, run=run)

    if item.kind == "potion":
        return _potion_buy_score(item, run)

    if item.kind == "removal":
        junk_score = max(
            (removal_score(card, deck=deck) for card in deck),
            default=0,
        )
        return min(junk_score, 120)

    return 0


def _potion_buy_score(item: ShopItem, run: dict[str, Any]) -> int:
    score = 18
    floor = _optional_int(run.get("floor")) or 1
    if floor >= 10:
        score += 6
    if _count_empty_potion_slots(run) >= 2:
        score += 4
    return score


def _is_worth_buying_potion(item: ShopItem, run: dict[str, Any]) -> bool:
    if _count_empty_potion_slots(run) <= 0:
        return False
    gold = _optional_int(run.get("gold")) or 0
    if gold >= GOLD_SPEND_RICH:
        return item.price <= gold
    if item.price > 100 and gold < 180:
        return False
    return True


def _should_buy_removal(
    removal: dict[str, Any],
    shop: dict[str, Any],
    gold: int,
    run: dict[str, Any],
    deck: list[dict[str, Any]],
) -> bool:
    if removal.get("used") is True:
        return False
    if not _shop_item_in_stock(removal):
        return False

    price = _optional_int(removal.get("price"))
    if price is None or price > gold:
        return False

    if removal.get("enough_gold") is False:
        return False

    if _has_non_removal_purchase(shop, gold, run, deck):
        return False

    junk_score = max(
        (removal_score(card, deck=deck) for card in deck),
        default=0,
    )
    min_junk = 70
    if gold >= GOLD_SPEND_HOARDING:
        min_junk = 45
    elif gold >= GOLD_SPEND_RICH:
        min_junk = 55
    if junk_score < min_junk:
        return False

    reserve = 40 if gold >= price + 120 else 0
    if gold >= GOLD_SPEND_HOARDING:
        reserve = 0
    elif gold >= GOLD_SPEND_RICH:
        reserve = 20
    return gold >= price + reserve


def _has_non_removal_purchase(
    shop: dict[str, Any],
    gold: int,
    run: dict[str, Any],
    deck: list[dict[str, Any]],
) -> bool:
    for relic in shop.get("relics") or []:
        if _shop_item_from_row("relic", relic, gold) is not None:
            return True

    for card in shop.get("cards") or []:
        item = _shop_item_from_row("card", card, gold)
        if item is not None and _is_worth_buying_card(item, run, deck=deck):
            return True

    for potion in shop.get("potions") or []:
        item = _shop_item_from_row("potion", potion, gold)
        if item is not None and _is_worth_buying_potion(item, run):
            return True

    return False


def _is_worth_buying_card(
    item: ShopItem,
    run: dict[str, Any],
    *,
    deck: list[dict[str, Any]] | None = None,
) -> bool:
    deck = deck or []
    card_id = normalize_card_id(item.card_id or "")
    if card_id in JUNK_CARD_IDS:
        return False

    card = {
        "card_id": item.card_id,
        "name": item.name,
        "rarity": item.rarity,
    }
    score = reward_card_score(card, deck=deck, run=run)
    gold = _optional_int(run.get("gold")) or 0
    if gold >= GOLD_SPEND_HOARDING:
        return score >= 5
    if gold >= GOLD_SPEND_RICH:
        return score >= 10

    if score >= 35:
        return True

    rarity = str(item.rarity or "").lower()
    if rarity in {"rare", "uncommon"}:
        return score >= 20

    floor = _optional_int(run.get("floor")) or 0
    if floor <= 18:
        return score >= 15

    meta_score, _ = survival_context_score(card, run=run)
    return meta_score >= 45


def _purchase_priority(item: ShopItem) -> int:
    if item.kind == "relic":
        return 0
    if item.kind == "card":
        return 1
    if item.kind == "potion":
        return 2
    return 3


def _shop_item_from_row(kind: str, row: Any, gold: int) -> ShopItem | None:
    if not isinstance(row, dict):
        return None
    if not _shop_item_in_stock(row):
        return None
    if not _shop_item_affordable(row, gold):
        return None

    price = _optional_int(row.get("price"))
    index = _shop_item_index(row)
    if price is None or index is None:
        return None

    return ShopItem(
        kind=kind,
        index=index,
        name=str(row.get("name") or kind),
        price=price,
        card_id=_optional_str(row.get("card_id")),
        rarity=_optional_str(row.get("rarity")),
        relic_id=_optional_str(row.get("relic_id")),
    )


def _shop_item_in_stock(row: dict[str, Any]) -> bool:
    if row.get("used") is True:
        return False
    if row.get("is_stocked") is False:
        return False
    if row.get("stocked") is False:
        return False
    if row.get("available") is False:
        return False
    return True


def _shop_item_affordable(row: dict[str, Any], gold: int) -> bool:
    if row.get("enough_gold") is False:
        return False
    if row.get("affordable") is False:
        return False
    price = _optional_int(row.get("price"))
    if price is None:
        return False
    return price <= gold


def _shop_item_index(row: dict[str, Any]) -> int | None:
    return _optional_int(row.get("index", row.get("i")))


def _count_empty_potion_slots(run: dict[str, Any]) -> int:
    potions = run.get("potions") or []
    if not isinstance(potions, list) or not potions:
        return 3
    empty = 0
    for potion in potions:
        if not isinstance(potion, dict):
            continue
        if potion.get("occupied") is False:
            empty += 1
            continue
        if not potion.get("potion_id") and not potion.get("name"):
            empty += 1
    return empty


def _leave_shop(
    names: set[str | None],
    shop: dict[str, Any],
    *,
    reason: str,
) -> AutoAction | None:
    if shop.get("is_open") is True and "close_shop_inventory" in names:
        return AutoAction("close_shop_inventory", reason=reason)
    if "proceed" in names:
        return AutoAction("proceed", reason=reason)
    return None


def _force_leave_shop(
    names: set[str | None],
    shop: dict[str, Any],
    *,
    reason: str,
) -> AutoAction | None:
    action = _leave_shop(names, shop, reason=reason)
    if action is not None:
        return action
    if "proceed" in names:
        return AutoAction("proceed", reason=reason)
    return None


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
