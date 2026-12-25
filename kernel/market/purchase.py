# -*- coding: utf-8 -*-
"""The tools of the ``marketplace`` skill: find a thing on Ozon or Wildberries, look at it, fill the cart.

Each shop has a place and a lock of its own, so the two can be searched at the same time. The last tool puts the shop's own
cart in front of the person: the pickup point, the delivery day and the payment are chosen there, by them.
"""
from __future__ import annotations

import re
import threading
from decimal import Decimal
from typing import Any, Callable

from kernel.food.connected import in_cloud
from kernel.market.shop import SHOPS, DriverError, ShopError, ShopTab, WindowError, amount
from kernel.plugins.schema import validate
from kernel.sandbox.redaction import quote_outside_text

SERVER = "marketplace"
SORTS = ("popular", "cheap", "expensive", "rating", "new")


def _tool(name: str, description: str, properties: dict[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": properties, "required": list(required), "additionalProperties": False}}


_SHOP = {"type": "string", "enum": sorted(SHOPS), "description": "ozon, or wb for Wildberries."}
_PRODUCT = {"type": "string", "description": "The id from search, like wb:12801485."}
_PRICE = {"type": "number", "minimum": 0}
_BUDGET = {"type": "number", "minimum": 0, "description": "The most this shop's cart may cost; 0 removes it."}

TOOLS = [
    _tool("search", "Search one shop. The two shops can be searched in the same step to compare them.",
          {"shop": _SHOP, "text": {"type": "string", "minLength": 1, "maxLength": 200},
           "sort": {"type": "string", "enum": list(SORTS)}, "min_price": _PRICE, "max_price": _PRICE,
           "page": {"type": "integer", "minimum": 1, "maximum": 20}}, ("shop", "text")),
    _tool("look", "One product: price, delivery, seller, sizes, other variants, characteristics, description.",
          {"product": _PRODUCT}, ("product",)),
    _tool("cart", "What is in the shop's cart now, with prices and the total.", {"shop": _SHOP}, ("shop",)),
    _tool("change_cart", "Set how many of a product are in its shop's cart (0 removes it). Answers with the whole cart.",
          {"product": _PRODUCT, "quantity": {"type": "integer", "minimum": 0, "maximum": 30},
           "size": {"type": "string", "maxLength": 40, "description": "Wildberries only, as `look` names it. On Ozon "
                    "each size is a product of its own: take its id from the variants."}, "budget": _BUDGET},
          ("product", "quantity")),
    _tool("show_cart", "Always last. Put the shop's cart in front of the person, in their browser: they check it, choose the "
          "pickup point and pay.", {"shop": _SHOP}, ("shop",)),
    _tool("order_status", "The page of the person's orders in the shop, as text.", {"shop": _SHOP}, ("shop",)),
    _tool("forget_sign_in", "Delete the sign-in Kvist keeps for a shop, when the person asks for it.", {"shop": _SHOP}, ("shop",)),
]
# How the person sees each step (docs/TOOL_VIEW.md); the numbers of goods and the codes of shops would say nothing to them.
VIEWS = {name: {"name": {"en": en, "ru": ru}, "target": target} for name, en, ru, target in (
    ("search", "Search the shop", "Поиск в магазине", "{text}"),
    ("look", "Look at a product", "Просмотр товара", ""),
    ("cart", "Read the cart", "Чтение корзины", ""),
    ("change_cart", "Change the cart", "Изменение корзины", ""),
    ("show_cart", "Show the cart", "Показ корзины", ""),
    ("order_status", "Order status", "Состояние заказа", ""),
    ("forget_sign_in", "Forget the sign-in", "Удаление входа", ""))}
READONLY = frozenset({"search", "look", "cart", "order_status"})


class Purchase:
    """One agent's shopping."""

    def __init__(self, ui: Any, language: Callable[[], str]) -> None:
        self._ui, self._language = ui, language
        self._lock = threading.Lock()
        self._tabs: dict[str, ShopTab] = {}
        self._budgets: dict[str, Decimal] = {}
        self._added: set[tuple[str, str]] = set()

    def drop(self) -> None:
        """Another conversation begins: its budget and its picks are not this one's."""
        with self._lock:
            tabs, self._tabs = self._tabs, {}
            self._budgets.clear()
            self._added.clear()
        for tab in tabs.values():
            tab.close()

    def rest(self) -> None:
        """A task ended: a view nobody sees is closed, so it takes no memory and another Kvist can use the sign-in."""
        with self._lock:
            tabs = [tab for tab in self._tabs.values() if tab.unseen]
        for tab in tabs:
            with tab.lock:
                tab.close()

    def connect(self, code: str, language: str, stopped: Callable[[], bool]) -> str:
        """The sign-in to a shop at the person's own word, before anything is bought. What came of it, in their language."""
        with self._lock:
            tab = self._tabs.setdefault(code, ShopTab(SHOPS[code], self._ui, lambda: language))
        ru, name = language == "ru", SHOPS[code].name
        with tab.lock:
            tab.stopped = stopped
            try:
                tab.need_account()
            except (ShopError, DriverError, WindowError):
                return (f"Вход в {name} не завершён. Скажите, когда захотите попробовать ещё раз." if ru else
                        f"You did not finish signing in to {name}. Tell me when you want to try again.")
            finally:
                tab.close()
        return (f"{name} подключён. Напишите, что найти, например: «чайник до 2000 рублей»." if ru else
                f"{name} is connected. Write what to find, for example: \"a kettle up to 2000 roubles\".")

    def call(self, name: str, arguments: dict[str, Any], stopped: Callable[[], bool] = lambda: False) -> str:
        schema = next((tool["inputSchema"] for tool in TOOLS if tool["name"] == name), None)
        if schema is None:
            raise ShopError("There is no such tool.")
        if errors := validate(arguments, schema):
            raise ShopError("; ".join(errors))
        code = arguments.get("shop") or _named(arguments["product"])[0]
        with self._lock:
            tab = self._tabs.setdefault(code, ShopTab(SHOPS[code], self._ui, self._language))
        with tab.lock:
            tab.stopped = stopped
            given = {key: value for key, value in arguments.items() if key != "shop"}
            try:
                return getattr(self, f"_{name}")(tab, **given)
            except (DriverError, WindowError) as error:
                raise ShopError(f"The browser did not do it: {error}") from None

    def _search(self, tab: ShopTab, text: str, sort: str = "popular", min_price: float = 0, max_price: float = 0,
                page: int = 1) -> str:
        found = tab.results(text, sort, min_price, max_price, page)
        # The shops filter by a price before some of the discounts, so a cheaper one is right and a dearer one is not.
        fitting = [item for item in found if _within(item["price"], max_price)]
        if not fitting:
            return (f"{tab.shop.name} found nothing" + (f" up to this price; {len(found)} dearer" if found else "")
                    + ". Try other words.")
        rows = [" | ".join((f"{tab.shop.code}:{item['id']}", quote_outside_text(item["name"]), item["price"], item["rating"],
                            item["reviews"], item["delivery"])) for item in fitting]
        return f"{_place(tab)}\nid | product | price | rating | reviews | delivery\n" + "\n".join(rows)

    def _look(self, tab: ShopTab, product: str) -> str:
        item = tab.product(_named(product)[1])
        if not item["name"]:
            raise ShopError(f"{tab.shop.name} has no such product now.")
        rows = [f"{product} {quote_outside_text(item['name'])}" + ("" if item["available"] else " (not available now)"), _place(tab)]
        rows += [f"{title}: {quote_outside_text(item[key])}" for title, key in (
            ("Price", "price"), ("Rating", "rating"), ("Delivery", "delivery"), ("Seller", "seller")) if item[key]]
        if len(item["sizes"]) > 1:
            rows.append("Sizes, one must be chosen: " + "; ".join(_size(size) for size in item["sizes"]))
        if item["variants"]:
            rows.append("Variants:\n" + "\n".join(_variant(tab.shop.code, one) for one in item["variants"]))
        if item["facts"]:
            rows.append("Characteristics: " + quote_outside_text("; ".join(f"{name}: {value}" for name, value in item["facts"])))
        if item["description"]:
            rows.append(f"The seller's description: {quote_outside_text(item['description'])}")
        return "\n".join(rows)

    def _cart(self, tab: ShopTab) -> str:
        tab.need_account()
        return self._cart_text(tab, tab.cart())

    def _change_cart(self, tab: ShopTab, product: str, quantity: int, size: str = "", budget: float | None = None) -> str:
        if budget is not None:
            self._set_budget(tab.shop.code, budget)
        tab.need_account()
        number = _named(product)[1]
        line = _find(tab.lines(), number, size)
        if not quantity:
            if line is None:
                raise ShopError("This product is not in the cart.")
            tab.remove(line["line"])
        else:
            if line is None:
                tab.put(number, size)
                line = _find(tab.lines(), number, size)
                if line is None:
                    raise ShopError(f"{tab.shop.name} did not put it into the cart. The person can press the button on its page: "
                                    f"{tab.shop.home.rstrip('/')}{tab.shop.product.format(number)}")
                self._added.add((tab.shop.code, line["line"]))
            tab.set_quantity(line["line"], line["quantity"], quantity)
        cart = tab.cart()
        # The cart itself says what came of it, not the buttons.
        there = next((one["quantity"] for one in cart["lines"] if line["line"] == one["line"]), 0)
        note = "" if there == quantity else (f"NOT DONE: the cart holds {there} of it, not {quantity}. The shop may have no more; repeat once, "
                                             "then tell the person.\n")
        return note + self._cart_text(tab, cart)

    def _show_cart(self, tab: ShopTab) -> str:
        tab.need_account()
        cart = tab.cart()
        if not cart["lines"]:
            raise ShopError("The cart is empty.")
        link = tab.shop.home.rstrip("/") + tab.shop.cart
        where = (f"Give the person this link to the cart, as a link they can press: {link}" if in_cloud() else
                 f"The cart of {tab.shop.name} is open in the person's browser." if tab.show_cart() else
                 f"No browser opened. Give the person the link to the cart: {link}")
        same = (f" It is the cart of their account, so it is the same in the {tab.shop.name} app on their phone: say so, since their browser "
                "may not be signed in.") if tab.unseen else ""
        return (f"{self._cart_text(tab, cart)}\n\n{where}{same} Finish now: say what is in it and the total, and that they choose the pickup "
                "point and pay there themselves. Nothing is ordered yet, and Kvist is not told when they pay: order_status shows it if they ask.")

    def _forget_sign_in(self, tab: ShopTab) -> str:
        if not tab.unseen:
            raise ShopError(f"Kvist keeps no sign-in for {tab.shop.name}: it is the one of the person's browser, and they sign out there.")
        tab.forget()
        return f"The sign-in to {tab.shop.name} is deleted here. The person stays signed in on their other devices."

    def _order_status(self, tab: ShopTab) -> str:
        tab.need_account()
        signed_in, text = tab.orders()
        if not signed_in:
            return f"The person is not signed in to {tab.shop.name} in this browser, so their orders are not shown."
        return f"The page of orders at {tab.shop.name}, as it is shown: {quote_outside_text(text)}"

    def _set_budget(self, code: str, budget: float) -> None:
        if budget:
            self._budgets[code] = Decimal(str(budget))
        else:
            self._budgets.pop(code, None)

    def _cart_text(self, tab: ShopTab, cart: dict[str, Any]) -> str:
        code = tab.shop.code
        budget = self._budgets.get(code)
        if not cart["lines"]:
            said = f"The cart of {tab.shop.name} is empty."
        else:
            rows = [f"Cart at {tab.shop.name}:"]
            for line in cart["lines"]:
                marks = ["" if (code, line["line"]) in self._added else "was here before you",
                         "" if line["chosen"] else "not ticked, so not in the total"]
                marked = "".join(f" ({mark})" for mark in marks if mark)
                name = quote_outside_text(", ".join(part for part in (line["name"], line["options"]) if part))
                rows.append(f"- {code}:{line['id']} {name}: {line['quantity']} pcs, {line['price']}{marked}")
            rows.append(f"TOTAL of the ticked goods: {cart['total']}" if cart["total"] else
                        f"The total could not be read. The shop says: {quote_outside_text(cart['summary'])}")
            if not cart["sure"]:
                rows.append("These sums do not agree with each other, so the page may not have shown the final ones: call cart again "
                            "before you name any of them, and if it stays so, say that the exact total is on the shop's page.")
            rows.append("The shop can count another total at the checkout: paid delivery, or no discount of its own card or wallet.")
            said = "\n".join(rows)
        total = amount(cart["total"]) if cart["sure"] else None
        if budget is not None and total is not None:
            left = budget - total
            said += f"\nBudget {_sum(budget)}: " + (f"{_sum(left)} left" if left >= 0 else
                    f"OVER by {_sum(-left)}. Suggest a cheaper choice or ask; do not remove goods silently")
        if not cart["signed_in"]:
            said += f"\nThe person is not signed in to {tab.shop.name} here. " + (
                "The next call asks them to." if tab.unseen else "They do it themselves in the cart, before they pay.")
        return said


def _named(product: str) -> tuple[str, str]:
    """The shop and the number of ``wb:12801485``; the number becomes a part of an address, so nothing else passes."""
    found = re.fullmatch(r"([a-z]+):([0-9]{1,15})", product)
    if found is None or found[1] not in SHOPS:
        raise ShopError("A product is named by its id from search, like wb:12801485.")
    return found[1], found[2]


def _within(price: str, high: float) -> bool:
    cost = amount(price)
    return cost is None or not high or cost <= Decimal(str(high))


def _find(cart: list[dict[str, Any]], number: str, size: str) -> dict[str, Any] | None:
    """The product's line; the size is the last word of what the cart writes under the name."""
    lines = [line for line in cart if line["id"] == number]
    if size:
        return next((line for line in lines if line["options"].split(",")[-1].strip().casefold() == size.casefold()), None)
    if len(lines) > 1:
        raise ShopError("The cart has several sizes of it, name one: " + "; ".join(line["options"] for line in lines))
    return lines[0] if lines else None


def _place(tab: ShopTab) -> str:
    where = quote_outside_text(tab.where())
    return f"Prices and dates are for: {where or 'a place the shop did not name'}."


def _size(size: dict[str, Any]) -> str:
    return size["name"] + (f" ({size['note']})" if size["note"] else "") + ("" if size["available"] else " (sold out)")


def _variant(code: str, one: dict[str, Any]) -> str:
    marks = ("" if one["available"] else " (sold out)") + (" (this one)" if one["current"] else "")
    return f"- {code}:{one['id']} {quote_outside_text(': '.join(part for part in (one['kind'], one['name']) if part))}{marks}"


def _sum(value: Decimal) -> str:
    return f"{value:,.2f}".removesuffix(".00").replace(",", " ")


class MarketClient:
    """The tools in the place of an MCP server's: same registry and rules, no process to start."""

    resource = None
    tools_changed = False
    views = VIEWS

    def __init__(self, purchase: Purchase) -> None:
        self._purchase = purchase

    def list_tools(self) -> list[dict[str, Any]]:
        return TOOLS

    def call_tool(self, name: str, arguments: dict[str, Any], control: Any) -> dict[str, Any]:
        try:
            text, failed = self._purchase.call(name, arguments, control.interrupted), False
        except ShopError as error:
            text, failed = str(error), True
        return {"isError": failed, "content": [{"type": "text", "text": text}]}

    def stop(self) -> None:
        self._purchase.rest()
