# -*- coding: utf-8 -*-
"""One shop's pages, read and pressed as a person would.

Both shops check that a real browser is there and turn plain requests away, their own page's included. Kvist does not
imitate one, so where it works depends on what a shop accepts as it is:

- Wildberries accepts a plain WebKit view that is not on the screen (``hidden``). The person signs in once, in a window that
  closes by itself. Without that view, a tab of their browser or a window of another one.
- Ozon accepts only the person's own browser, so it needs the Kvist bridge and works in a tab behind theirs.

In Kvist Cloud there is neither: Wildberries opens in a browser on a hidden screen of the person's machine there, which is
shown to them for the sign-in alone (food/cloud_window.py). Ozon turns the addresses of data centres away.
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

from kernel.browser_mcp.drivers import DriverError
from kernel.food.connected import in_cloud, note_connection
from kernel.food.link_dialog import LinkDialog
from kernel.food.signin import Tab, open_in_person_browser, open_tab
from kernel.food.window import WindowError
from kernel.market import hidden
from kernel.plugins.service_browser import open_browser
from kernel.sandbox.redaction import quote_outside_text

LOAD_SECONDS = 25.0
POLL_SECONDS = 0.3
SETTLE_SECONDS = 9.0
STILL_SECONDS = 1.2
STEPS = 40
# A change shows on the page at once and reaches the shop a moment later; leaving the page before that loses it.
SAVE_SECONDS = 1.5
SIGN_IN_SECONDS = 15 * 60.0
# How much of the price without the shop's own wallet or card a price with it is at least.
LEAST_SHARE = Decimal("0.6")


class ShopError(Exception):
    """The shop refused or changed; the message goes to the model."""


class Elsewhere(ShopError):
    """The shop led to a site of another name, for example its sign-in."""


@dataclass(frozen=True, slots=True)
class Shop:
    code: str
    name: str
    home: str
    domains: tuple[str, ...]  # a shop may lead to the site of the person's country
    product: str
    cart: str
    orders: str
    sorts: dict[str, str]
    unseen: bool  # whether it serves a view that is not on the screen
    sign_in_host: str

    def search_path(self, text: str, sort: str, low: float, high: float, page: int) -> str:
        top = high or 10_000_000
        if self.code == "wb":
            query = {"page": page, "sort": self.sorts[sort], "search": text}
            prices = {"priceU": f"{low * 100:.0f};{top * 100:.0f}"}
            path = "/catalog/0/search.aspx"
        else:
            query = {"text": text, "sorting": self.sorts[sort], "page": page}
            prices = {"currency_price": f"{low:.3f};{top:.3f}"}
            path = "/search/"
        return f"{path}?" + urlencode({**query, **(prices if low or high else {})})


SHOPS = {shop.code: shop for shop in (
    Shop("ozon", "Ozon", "https://www.ozon.ru/", ("ozon.ru", "ozon.com", "ozon.by", "ozon.kz"), "/product/{}/", "/cart", "/my/orderlist",
         {"popular": "score", "cheap": "price", "expensive": "price_desc", "rating": "rating", "new": "new"}, unseen=False, sign_in_host="ozon.ru"),
    Shop("wb", "Wildberries", "https://www.wildberries.ru/", ("wildberries.ru",), "/catalog/{}/detail.aspx", "/lk/basket",
         "/lk/myorders/delivery",
         {"popular": "popular", "cheap": "priceup", "expensive": "pricedown", "rating": "rate", "new": "newly"}, unseen=True, sign_in_host="id.wb.ru"),
)}
_SCRIPTS = {"ozon": "ozon.js", "wb": "wildberries.js"}


@lru_cache(maxsize=None)
def _script(code: str) -> str:
    return (Path(__file__).with_name("pages") / _SCRIPTS[code]).read_text(encoding="utf-8")


class ShopTab:
    """Where Kvist has one shop open: a view nobody sees, or a tab that stays behind the person's own."""

    def __init__(self, shop: Shop, ui: Any, language: Callable[[], str]) -> None:
        self.shop = shop
        self.unseen = shop.unseen and (in_cloud() or hidden.available())
        self._ui, self._language = ui, language
        self._signed_in = False
        self.lock = threading.RLock()
        self.stopped: Callable[[], bool] = lambda: False
        self._tab: Tab | None = None
        self._origin = ""
        self._shown = False

    # --- pages -----------------------------------------------------------

    def results(self, text: str, sort: str, low: float, high: float, page: int) -> list[dict[str, str]]:
        self._open(self.shop.search_path(text, sort, low, high, page), "search")
        return self._run("results")

    def product(self, number: str) -> dict[str, Any]:
        self._open(self.shop.product.format(number), "product")
        return self._run("product")

    def lines(self) -> list[dict[str, Any]]:
        """What lies in the cart, without waiting for its prices."""
        self._open(self.shop.cart, "cart")
        found = self._run("cart")["lines"]
        if not found:
            # An account's cart may arrive a moment after the page.
            time.sleep(STILL_SECONDS)
            found = self._run("cart")["lines"]
        return found

    def cart(self) -> dict[str, Any]:
        """The cart; ``sure`` is false when its numbers did not come to agree with each other."""
        self._open(self.shop.cart, "cart")
        deadline = time.monotonic() + SETTLE_SECONDS
        cart, since = self._run("cart"), time.monotonic()
        while True:
            time.sleep(POLL_SECONDS)
            now = self._run("cart")
            if now != cart:
                cart, since = now, time.monotonic()
            still = time.monotonic() - since >= STILL_SECONDS
            sure = still and adds_up(cart)
            if sure or time.monotonic() > deadline or self.stopped():
                self._signed_in = self._run("signedIn")
                return {**cart, "sure": sure, "signed_in": self._signed_in}

    def orders(self) -> tuple[bool, str]:
        try:
            self._open(self.shop.orders, "orders")
        except Elsewhere:
            return False, ""
        return self._run("signedIn"), self._run("orders")

    def where(self) -> str:
        """The delivery place the page shows: prices and dates are for it."""
        return self._run("where")

    # --- the sign-in -----------------------------------------------------

    def need_account(self) -> None:
        """A cart in a view nobody sees is of use only in the person's account, so they sign in before the first one."""
        if not self.unseen or self._signed_in:
            return
        self._open(self.shop.cart, "cart")
        self._signed_in = self._run("signedIn")
        if self._signed_in:
            note_connection(self.shop.code, "")
            return
        note_connection(self.shop.code, None)
        self.close()
        if in_cloud():
            self._sign_in_beside_chat()
        else:
            self._sign_in()
        self._open(self.shop.cart, "cart")
        self._signed_in = self._run("signedIn")
        note_connection(self.shop.code, "" if self._signed_in else None)
        if not self._signed_in:
            raise ShopError(f"{self.shop.name} did not keep the sign-in. Tell the person; do not ask them to sign in again and again.")

    def _sign_in(self) -> None:
        """The one window: it opens at the shop's own sign-in and closes when the person is in."""
        ru = self._language() == "ru"
        # The page of orders leads a guest to the sign-in and back.
        window = hidden.open_view(self.shop.code, self.shop.home.rstrip("/") + self.shop.orders, "window")
        dialog = LinkDialog(self._ui, "ru" if ru else "en",
                            f"Войдите в {self.shop.name} в открывшемся окне. Это нужно один раз, окно закроется само." if ru else
                            f"Sign in to {self.shop.name} in the window that opened. It is needed once, the window closes by itself.",
                            "", [("", "Отменить" if ru else "Cancel")])
        self._tab = window
        try:
            self._wait_until_signed_in(lambda: dialog.answer is not None)
        finally:
            dialog.close()
            self.close()

    def _sign_in_beside_chat(self) -> None:
        """The same in Kvist Cloud, where the window is its own dialog."""
        from kernel.food.cloud_window import NARROW

        self._tab = self._cloud_tab(NARROW)
        window = self._tab.driver
        try:
            window.show("sign_in", self.shop.sign_in_host)
            window.navigate(self._tab.id, self.shop.home.rstrip("/") + self.shop.orders)
            self._wait_until_signed_in(lambda: window.given_up)
        finally:
            self.close()

    def _wait_until_signed_in(self, refused: Callable[[], bool]) -> None:
        deadline, seen = time.monotonic() + SIGN_IN_SECONDS, 0
        # Twice in a row: a page that is still being put together may look like either.
        while seen < 2:
            if self.stopped() or refused() or not self._tab.is_open() or time.monotonic() > deadline:
                raise ShopError(f"The person did not sign in to {self.shop.name}. Ask whether to go on; searching works without it.")
            time.sleep(SAVE_SECONDS)
            seen = seen + 1 if self._came_back() else 0

    def _came_back(self) -> bool:
        try:
            return self._on_its_site() and self._run("signedIn")
        except (Elsewhere, DriverError):
            return False  # at the sign-in, or between two pages

    def forget(self) -> None:
        self.close()
        self._signed_in = False
        hidden.forget(self.shop.code)
        note_connection(self.shop.code, None)

    # --- the cart --------------------------------------------------------

    def put(self, number: str, size: str) -> None:
        product = self.product(number)
        sizes = [one["name"] for one in product["sizes"]]
        if len(sizes) > 1 and size.casefold() not in [name.casefold() for name in sizes]:
            raise ShopError(f"Name one size of {product['name']}: {', '.join(sizes)}. Ask the person if they did not say.")
        if not product["available"]:
            raise ShopError(f"{product['name']} is not available now.")
        done = self._run("add", size if len(sizes) > 1 else "")
        if not done["added"]:
            said = f" The page says: {quote_outside_text(done['said'])}" if done["said"] else ""
            raise ShopError(f"{self.shop.name} did not put it into the cart.{said}")
        time.sleep(SAVE_SECONDS)

    def set_quantity(self, line: str, now: int, wanted: int) -> None:
        """Press plus or minus until it is ``wanted`` or the shop stops. The cart page is open."""
        if now == wanted:
            return
        for _ in range(STEPS):
            if now == wanted or self.stopped():
                break
            reached = self._run("step", line, now < wanted)
            if reached == now or not reached:
                break
            now = reached
        time.sleep(SAVE_SECONDS)

    def remove(self, line: str) -> None:
        if not self._run("remove", line):
            raise ShopError(f"{self.shop.name} did not take it out of the cart. Look at the cart before you go on.")
        time.sleep(SAVE_SECONDS)

    # --- the tab ---------------------------------------------------------

    def show_cart(self) -> bool:
        """Put the cart in front of the person; False when no browser opened."""
        if in_cloud():
            return False  # they open it themselves, by the link
        if self.unseen:
            # The cart is the account's, so it is the same in the browser they use every day.
            return open_browser(self.shop.home.rstrip("/") + self.shop.cart)
        self.show()
        return True

    def show(self) -> None:
        if self._tab is not None:
            self._shown = True
            self._tab.driver.activate(self._tab.id)

    def close(self) -> None:
        tab, self._tab = self._tab, None
        if tab is None:
            return
        if self._shown:
            tab.driver.close()  # the person may be paying there; only the connection ends
        else:
            tab.close()

    def _open(self, path: str, kind: str) -> None:
        if self._tab is None or not self._tab.is_open():
            if in_cloud():
                self.close()  # a browser that died still holds its display and its profile
            self._tab, self._shown = self._new_tab(), False
            self._wait("home", 0.0)
            self._origin = f"https://{self._host()}"
        born = self._born()
        self._tab.driver.navigate(self._tab.id, self._origin + path)
        self._wait(kind, born)

    def _cloud_tab(self, shape: Any) -> Tab:
        from kernel.food.cloud_window import shop_window

        window = shop_window(self.shop.code, shape, self._ui, self._language())
        try:
            return Tab(window, window.front(), own_window=True)
        except DriverError:
            window.close()
            raise

    def _new_tab(self) -> Tab:
        if in_cloud():
            return self._new_cloud_tab()
        if self.unseen:
            return hidden.open_view(self.shop.code, self.shop.home)
        if self.shop.unseen:
            return open_tab(self.shop.home, front=False)
        tab = open_in_person_browser(self.shop.home, front=False)
        if tab is None:
            raise ShopError(f"{self.shop.name} serves only the person's own browser, and none with the Kvist bridge is running. It works "
                            "in Firefox, Waterfox and LibreWolf on Linux, macOS and BSD: `kvist --browser-bridge install`, then a "
                            "restart of that browser. Say it once and go on with the other shop.")
        return tab

    def _new_cloud_tab(self) -> Tab:
        from kernel.food.cloud_window import DESK

        if not self.shop.unseen:
            raise ShopError(f"{self.shop.name} turns away computers in a data centre, and in Kvist Cloud you work on one. So find the thing "
                            f"with web_search on ozon.ru, give the person two or three links and say once that they put it into the cart "
                            "in their own Ozon app. Do not open its site with the browser skill either: it answers the same.")
        tab = self._cloud_tab(DESK)
        try:
            tab.driver.navigate(tab.id, self.shop.home)
        except DriverError:
            tab.close()  # else it would hold the profile, and every later try would find it taken
            raise
        return tab

    def _wait(self, kind: str, born: float) -> None:
        """Until the page that replaced the one loaded at ``born`` shows what is asked for."""
        deadline = time.monotonic() + LOAD_SECONDS
        while time.monotonic() < deadline:
            if self.stopped():
                raise ShopError("The person stopped the task.")
            try:
                if self._born() != born and self._on_its_site() and self._run("ready", kind):
                    return
            except DriverError:
                # Between two pages there is nothing to ask; a closed tab never answers again.
                if not self._tab.is_open():
                    gone, self._tab = self._tab, None
                    if in_cloud():
                        gone.close()
                    raise ShopError(f"The person closed the tab of {self.shop.name}. Ask whether to go on.") from None
            time.sleep(POLL_SECONDS)
        raise ShopError(self._not_shown())

    def _not_shown(self) -> str:
        try:
            said = quote_outside_text(self._run("says"))
            if not self.unseen:
                self.show()
        except DriverError:
            said = "nothing"
        advice = ("Repeat the call once in a minute. If it stays so, tell the person that the shop does not let Kvist in now."
                  if self.unseen else
                  "If it asks to confirm that a person is there, they do that in this tab, now in front of them; then repeat the call. "
                  "Do not repeat it before that.")
        return f"{self.shop.name} did not show the page in {LOAD_SECONDS:.0f} s. It says: {said}. {advice}"

    def _on_its_site(self) -> bool:
        host = self._host()
        if not host:
            return False  # still the empty page
        if not any(host == domain or host.endswith(f".{domain}") for domain in self.shop.domains) or host.startswith("id."):
            raise Elsewhere(f"The tab of {self.shop.name} is on another site now: {host}.")
        return True

    def _host(self) -> str:
        return self._tab.driver.evaluate(self._tab.id, "location.hostname")

    def _born(self) -> float:
        return float(self._tab.driver.evaluate(self._tab.id, "String(performance.timeOrigin)"))

    def _run(self, name: str, *arguments: Any) -> Any:
        given = ", ".join(json.dumps(argument) for argument in arguments)
        return json.loads(self._tab.driver.evaluate(
            self._tab.id, f"(async () => JSON.stringify((await ({_script(self.shop.code)}).{name}({given})) ?? null))()", 20.0))


def amount(price: str) -> Decimal | None:
    """The first sum in what a shop writes: "1 142,53 с", "409 ₽ with WB Wallet"."""
    found = re.search(r"\d[\d\s]*(?:[.,]\d{1,2}(?!\d))?", price)
    return Decimal(re.sub(r"\s", "", found[0]).replace(",", ".")) if found else None


def adds_up(cart: dict[str, Any]) -> bool:
    """Whether the numbers are final. A page may count them up from zero for show and stop halfway in a tab behind others."""
    if not cart["lines"]:
        return True
    prices = [amount(line["price"]) for line in cart["lines"]]
    total = amount(cart["total"])
    if total is None or None in prices:
        return False
    if any(price < LEAST_SHARE * Decimal(str(line.get("unit") or 0)) * line["quantity"] for price, line in zip(prices, cart["lines"], strict=True)):
        return False
    ticked = sum((price for price, line in zip(prices, cart["lines"], strict=True) if line["chosen"]), Decimal(0))
    return total > 0 and abs(total - ticked) <= len(prices)


__all__ = ["SHOPS", "DriverError", "Shop", "ShopError", "ShopTab", "WindowError", "adds_up", "amount"]
