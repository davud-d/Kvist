# -*- coding: utf-8 -*-
"""The tools of the ``food`` skill and the order they build.

Kvist walks the service as a person would: opens it, searches, goes into a restaurant, fills the cart, checks the
address. The last tool only shows the order page and returns; what the person decides arrives later as a notice that
wakes an idle agent, the way a finished picture does. Nothing here can pay.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from kernel.browser_mcp.drivers import DriverError
from kernel.food.eda import COUNTRIES, Address, Cart, Dish, Eda, EdaError, OptionGroup, Place, SignedOut
from kernel.food.page import OrderPage
from kernel.food.window import WindowError, open_window
from kernel.plugins.paths import private_data_dir
from kernel.plugins.schema import validate
from kernel.plugins.service_browser import private_json
from kernel.sandbox.redaction import quote_outside_text

SERVER = "food_order"
ANSWER_SECONDS = 30 * 60.0
PAYMENT_SECONDS = 20 * 60.0
SIGN_IN_SECONDS = 15 * 60.0
POLL_SECONDS = 5.0
SIGN_IN_POLL_SECONDS = 2.0
SAME_PLACE_DEGREES = 0.0005  # about 50 metres
PAGE = 40
FULL_MATCHES = 4  # dishes shown with their description and options


def _tool(name: str, description: str, properties: dict[str, Any] | None = None, required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": properties or {}, "required": list(required), "additionalProperties": False}}


_WORDS = {"type": "string", "minLength": 1, "maxLength": 200}
_BUDGET = {"type": "number", "minimum": 0, "description": "The most the whole order may cost, fees included; 0 removes it."}

TOOLS = [
    _tool("activate", "Open the order window. Always first, before any question. The first time it waits while the person "
          "signs in. It remembers the country and takes the address of their last order, so give a country or an address only if "
          "the person named one.",
          {"country": {"type": "string", "enum": sorted(COUNTRIES)}, "address": _WORDS, "budget": _BUDGET}),
    _tool("search", "Find restaurants by a dish, a cuisine or a name. Without text: what is open nearby.", {"text": _WORDS}),
    _tool("enter_restaurant", "Go into a restaurant: its sections, delivery terms and the cart there.",
          {"restaurant": {**_WORDS, "description": "The id from search."}}, ("restaurant",)),
    _tool("main_page", "Leave the restaurant and return to the search. Its cart is kept."),
    _tool("list_dishes", "The dishes of this restaurant with prices, 40 per page.",
          {"section": _WORDS, "offset": {"type": "integer", "minimum": 0}}),
    _tool("find_dish", "Exact search inside this restaurant: by letters of the name or description, or by dish id. A few "
          "matches come with their description and options.", {"text": _WORDS, "section": _WORDS}, ("text",)),
    _tool("change_cart", "Set how many of a dish are in the cart (0 removes it), or change the budget. Without arguments: "
          "show the cart. Always answers with every price and the full total.",
          {"dish": {**_WORDS, "description": "The dish id."}, "quantity": {"type": "integer", "minimum": 0, "maximum": 50},
           "options": {"type": "array", "items": {"type": "string"}, "maxItems": 40,
                       "description": "Option ids; repeat an id to take it twice."}, "budget": _BUDGET}),
    _tool("check_address", "Without arguments: where the order will go and whether this restaurant delivers there. With "
          "text: look an address up. With choose: deliver to that number of the last list.",
          {"text": _WORDS, "choose": {"type": "integer", "minimum": 1}}),
    _tool("order_status", "The person's latest orders at the service and their state."),
    _tool("request_confirmation", "Always last. Show the person the finished order; they pay for it themselves."),
]
# How the person sees each step (docs/TOOL_VIEW.md).
VIEWS = {name: {"name": {"en": en, "ru": ru}, "target": target} for name, en, ru, target in (
    ("activate", "Open the order window", "Окно заказа", "{address}"),
    ("search", "Search for food", "Поиск еды", "{text}"),
    ("enter_restaurant", "Go into the restaurant", "Вход в ресторан", ""),
    ("main_page", "Back to the search", "Возврат к поиску", ""),
    ("list_dishes", "Read the menu", "Чтение меню", "{section}"),
    ("find_dish", "Find a dish", "Поиск блюда", "{text}"),
    ("change_cart", "Cart", "Корзина", ""),
    ("check_address", "Check the address", "Проверка адреса", "{text}"),
    ("order_status", "Order status", "Состояние заказа", ""),
    ("request_confirmation", "Show the order", "Показ заказа", ""))}
READONLY = frozenset({"search", "enter_restaurant", "main_page", "list_dishes", "find_dish", "order_status"})


@dataclass(slots=True)
class _Asking:
    """One showing of the finished order. A changed cart starts a new one, so an old answer cannot count for it."""

    round: int
    answer: str = ""
    words: str = ""
    moved: bool = False  # the person chose another address on the page
    done: threading.Event = field(default_factory=threading.Event)


class FoodOrder:
    """One agent's order. ``call`` runs on the turn's thread, the wait for the person on a thread of its own."""

    def __init__(self, language: Callable[[], str], can_wake: Callable[[], bool], on_notice: Callable[[], None]) -> None:
        self._language = language
        self._can_wake = can_wake
        self._on_notice = on_notice
        self._lock = threading.RLock()
        # Woken by the page while a call waits for the sign-in; waiting gives the lock back.
        self._changed = threading.Condition(self._lock)
        self._signing = False
        self._guest = False
        self._saved: list[Address] = []
        self._driver: Any = None
        self._eda: Eda | None = None
        self._page: OrderPage | None = None
        self._address: Address | None = None
        self._found: list[Address | dict[str, Any]] = []  # a saved address, or a suggestion of the site
        self._page_found: list[dict[str, Any]] = []
        self._place: Place | None = None
        self._menu: list[Dish] = []
        self._cart: Cart | None = None
        self._budget: Decimal | None = None
        self._checked: tuple[str, str] | None = None
        self._asking: _Asking | None = None
        self._round = 0
        self._notices: list[str] = []

    # --- notices ---------------------------------------------------------

    def has_notice(self) -> bool:
        with self._lock:
            return bool(self._notices)

    def take_notices(self) -> str:
        with self._lock:
            notices, self._notices = self._notices, []
        return "Food order:\n" + "\n".join(f"- {notice}" for notice in notices) if notices else ""

    def drop(self) -> None:
        """Another conversation begins: nobody there asked for this order."""
        with self._lock:
            self._withdraw()
            self._notices.clear()

    def close(self) -> None:
        """Kvist is ending. The window stays: the person may be paying in it."""
        self.drop()
        page, driver, self._page, self._driver, self._eda = self._page, self._driver, None, None, None
        if page is not None:
            page.close()
        if driver is not None:
            driver.close()

    # --- calls -----------------------------------------------------------

    def call(self, name: str, arguments: dict[str, Any], stopped: Callable[[], bool] = lambda: False) -> str:
        schema = next((tool["inputSchema"] for tool in TOOLS if tool["name"] == name), None)
        if schema is None:
            raise EdaError("There is no such tool.")
        if errors := validate(arguments, schema):
            raise EdaError("; ".join(errors))
        with self._lock:
            self._stopped = stopped
            try:
                return getattr(self, f"_{name}")(**arguments)
            except (DriverError, WindowError) as error:
                raise EdaError(str(error)) from None

    def _activate(self, country: str = "", address: str = "", budget: float | None = None) -> str:
        if budget is not None:
            self._set_budget(budget)
        country = country or (self._eda.country.code if self._eda else "") or _remembered().get("country", "")
        if not country:
            raise EdaError("The country is not known yet: ask the person whether they are in Kyrgyzstan (kg) or Uzbekistan (uz).")
        if not self._window_alive() or self._eda is None or self._eda.country.code != country:
            self._open(country)
        signed_in = self._sign_in()
        said = [f"The order window is open on {self._eda.country.host}. The person sees the cart there as it fills."
                + ("" if signed_in else " They go on without signing in for now: Yandex will ask before the payment.")]
        if address:
            return "\n".join([*said, self._look_up(address)])
        if self._address is None:
            said.append(self._usual_address(country, signed_in))
        said.append(f"Delivery address: {self._address.text}." if self._address else
                    "No delivery address yet: ask the person for the city, street and house, then call check_address with text.")
        others = [saved for saved in self._saved if self._address is None or saved.text != self._address.text]
        if others:
            self._found = list(others)
            said.append("Their other saved addresses (check_address with choose): "
                        + "; ".join(f"{number}. {saved.text}" for number, saved in enumerate(others, 1)))
        return "\n".join(line for line in said if line)

    def _sign_in(self) -> bool:
        """Wait while the person signs in, once: the window's profile keeps it. They may go on as a guest."""
        if self._known_orders() is not None:
            self._saved = self._load_saved()
            return True
        if self._guest:
            return False
        self._signing = True
        self._show("signin", sign_in=self._eda.sign_in_url())
        self._front()
        deadline = time.monotonic() + SIGN_IN_SECONDS
        try:
            while not self._guest and time.monotonic() < deadline:
                self._changed.wait(SIGN_IN_POLL_SECONDS)
                if self._stopped():
                    raise EdaError("The person stopped the task before signing in.")
                if not self._window_alive():
                    raise EdaError("The person closed the order window before signing in. Ask whether to go on.")
                if self._known_orders() is not None:
                    self._saved = self._load_saved()
                    self._front()
                    return True
        finally:
            self._signing = False
            self._show("gathering")
        self._guest = True
        return False

    def _load_saved(self) -> list[Address]:
        try:
            return self._eda.saved_addresses()
        except EdaError:
            return []  # a convenience: the person can still name an address

    def _usual_address(self, country: str, signed_in: bool) -> str:
        """Set the address most likely meant: of the last order, else the last one used here, else the first saved."""
        latest = next(iter(self._eda.orders()), None) if signed_in else None
        ordered = self._eda.order_address(latest["id"]) if latest else None
        kept = _remembered().get("addresses", {}).get(country)
        if ordered:
            # The saved twin knows the flat and the entrance.
            twin = next((saved for saved in self._saved if _same_place(saved, ordered)), None)
            address, source = twin or ordered, "from their last order"
        elif kept:
            address, source = Address(**kept), "the one used here last time"
        elif self._saved:
            address, source = self._saved[0], "the first of their saved ones"
        else:
            return ""
        self._deliver_to(address)
        return f"The address is {source}: name it to the person once, they can change it, also on the order page."

    def _window_alive(self) -> bool:
        if self._driver is None:
            return False
        try:
            self._driver.tabs()
        except DriverError:
            return False
        return True

    def _open(self, country: str) -> None:
        self._withdraw()
        if self._page is None:
            self._page = OrderPage(self._answered, self._page_suggests, self._page_moves)
        self._address, self._place, self._menu, self._cart, self._found, self._checked = None, None, [], None, [], None
        self._show("gathering")
        if not self._window_alive():
            self._driver = open_window(self._page.url)
        self._eda = Eda(self._driver, COUNTRIES[country], self._language())
        self._front()

    def _front(self) -> None:
        """The order page before the service's tab."""
        tab = next((tab for tab in self._driver.tabs() if tab.url == self._page.url), None)
        if tab is None:
            identity = self._driver.new_tab()
            self._driver.navigate(identity, self._page.url)
        else:
            identity = tab.id
        self._driver.activate(identity)

    def _search(self, text: str = "") -> str:
        eda, address = self._ready()
        places = eda.search(text, address) if text else eda.nearby(address)
        if not places:
            return "Nothing found. Try a shorter or different word."
        rows = [_place_row(place) for place in places[:PAGE]]
        return "id | restaurant | delivery | rating | dishes\n" + "\n".join(rows)

    def _enter_restaurant(self, restaurant: str) -> str:
        eda, address = self._ready()
        place = eda.place(restaurant, address)
        if not place.delivers:
            other = f" Its branch {place.other_branch} is nearer: enter that one." if place.other_branch not in ("", place.slug) else ""
            raise EdaError(f"{place.name} does not deliver to {address.text}.{other}")
        menu = eda.menu(restaurant, address)
        self._withdraw()
        self._place, self._menu, self._cart = place, menu, eda.cart(place, address)
        self._show("gathering")
        sections: dict[str, int] = {}
        for dish in menu:
            sections[dish.section] = sections.get(dish.section, 0) + 1
        said = [f"{place.name}, rating {place.rating or 'unknown'}, {place.minutes or '?'} min. {place.terms}".strip()]
        if not place.open_now:
            said.append("It is closed right now.")
        said.append("Sections: " + ", ".join(f"{name} ({count})" for name, count in sections.items()))
        if self._cart.lines:
            said.append("There are dishes in this cart already, maybe from an earlier time. Tell the person.\n" + self._cart_text())
        return "\n".join(said)

    def _main_page(self) -> str:
        self._ready()
        self._withdraw()
        self._place, self._menu, self._cart = None, [], None
        self._show("gathering")
        return "Back at the search. The cart of the restaurant you left is kept there."

    def _list_dishes(self, section: str = "", offset: int = 0) -> str:
        dishes = self._in_section(section)
        rows = [_dish_row(dish) for dish in dishes[offset:offset + PAGE]]
        more = f"\n{len(dishes) - offset - PAGE} more: offset {offset + PAGE}" if len(dishes) > offset + PAGE else ""
        return "id | dish | price | weight | options\n" + "\n".join(rows) + more

    def _find_dish(self, text: str, section: str = "") -> str:
        dishes = self._in_section(section)
        words = _fold(text).split()
        found = ([dish for dish in dishes if dish.id == text]
                 or [dish for dish in dishes if all(word in _fold(dish.name) for word in words)]
                 or [dish for dish in dishes if all(word in _fold(f"{dish.name} {dish.description}") for word in words)])
        if not found:
            return f"No dish here matches {text!r}. Sections: {', '.join(dict.fromkeys(dish.section for dish in self._menu))}"
        if len(found) > FULL_MATCHES:
            return "id | dish | price | weight | options\n" + "\n".join(_dish_row(dish) for dish in found[:PAGE])
        return "\n\n".join(_dish_card(dish) for dish in found)

    def _in_section(self, section: str) -> list[Dish]:
        self._inside()
        if not section:
            return self._menu
        dishes = [dish for dish in self._menu if _fold(section) in _fold(dish.section)]
        if not dishes:
            raise EdaError(f"No section {section!r}. Sections: {', '.join(dict.fromkeys(dish.section for dish in self._menu))}")
        return dishes

    def _change_cart(self, dish: str = "", quantity: int = 1, options: list[str] | None = None,
                     budget: float | None = None) -> str:
        eda, address = self._ready()
        if budget is not None:
            self._set_budget(budget)
        if budget is not None and not dish and self._place is None:
            return "The budget is set."
        place = self._inside()
        self._withdraw()
        if dish:
            self._put(eda, place, address, dish, quantity, options)
        self._cart = eda.cart(place, address)
        self._show("gathering")
        return self._cart_text()

    def _put(self, eda: Eda, place: Place, address: Address, dish_id: str, quantity: int, options: list[str] | None) -> None:
        dish = next((dish for dish in self._menu if dish.id == dish_id), None)
        if dish is None:
            raise EdaError("This restaurant has no dish with that id; take it from list_dishes or find_dish.")
        if quantity and not dish.available:
            raise EdaError(f"{dish.name} is not available now.")
        chosen = choose_options(dish, options or []) if quantity else []
        wanted = {option for group in chosen for option in group["group_options"]}
        for line in eda.cart(place, address).lines:
            # Zero without options clears the dish in every variant; otherwise only the same variant is replaced.
            if line.dish == dish_id and ((not quantity and not options) or line.option_ids == (wanted or set(options or []))):
                eda.remove(place, address, line.id)
        if quantity:
            eda.add(place, address, dish_id, quantity, chosen)

    def _set_budget(self, budget: float) -> None:
        self._budget = Decimal(str(budget)) if budget else None

    def _check_address(self, text: str = "", choose: int = 0) -> str:
        if self._eda is None:
            raise EdaError("Call activate first.")
        if text:
            return self._look_up(text)
        if choose:
            if choose > len(self._found):
                raise EdaError(f"The last list has {len(self._found)} addresses; look the address up with text first.")
            self._deliver_to(self._settled(self._found[choose - 1]))
        eda, address = self._ready()
        said = [f"Delivery address: {address.text}\nOn the map: {address.map_url}"]
        if self._place is None:
            said.append("Restaurants are searched for this address.")
            return "\n".join(said)
        place = eda.place(self._place.slug, address)
        if not place.delivers:
            said.append(f"{place.name} does not deliver there.")
            return "\n".join(said)
        self._place, self._checked = place, (address.text, place.slug)
        said.append(f"{place.name} delivers there in {place.minutes or '?'} min. The flat, entrance and phone are filled in by the "
                    "person at the payment page.")
        return "\n".join(said)

    def _settled(self, item: Address | dict[str, Any]) -> Address:
        return item if isinstance(item, Address) else self._eda.finalize(item)

    def _look_up(self, text: str) -> str:
        words = _fold(text).split()
        saved = [address for address in self._saved if all(word.strip(",.") in _fold(address.text) for word in words)]
        self._found = [*saved, *self._eda.suggest(text)][:8]
        if not self._found:
            return "No such address found. Ask the person for the city, the street and the house number."
        rows = [f"{number}. {_suggested(item)}" for number, item in enumerate(self._found, 1)]
        return ("Addresses found:\n" + "\n".join(rows) + "\nCall check_address with choose. Take one yourself only if it is plainly "
                "what the person said: the same street, house and city. \"устаревший\" marks an old house number that can be in "
                "another part of the city. In any doubt ask the person.")

    def _deliver_to(self, address: Address) -> None:
        if self._address is not None and self._address.text == address.text:
            return
        self._withdraw()
        self._move_to(address)
        self._show("gathering")

    def _move_to(self, address: Address) -> None:
        self._eda.keep_address(address)
        self._address, self._checked = address, None
        _remember(self._eda.country.code, address)
        if self._place is not None:
            self._cart = self._eda.cart(self._place, address)

    def _order_status(self) -> str:
        if self._eda is None:
            raise EdaError("Call activate first.")
        orders = self._eda.orders()
        if not orders:
            return "This account has no orders."
        return "\n".join(_order_row(order) for order in orders[:3])

    def _request_confirmation(self) -> str:
        eda, address = self._ready()
        place = self._inside()
        if self._checked != (address.text, place.slug):
            raise EdaError("Check first that the order goes to the right place: call check_address without arguments.")
        self._withdraw()
        self._cart = eda.cart(place, address)
        if not self._cart.lines:
            raise EdaError("The cart is empty.")
        if self._cart.problems:
            raise EdaError("Yandex will not take this order yet: " + "; ".join(self._cart.problems))
        known = self._known_orders()
        self._round += 1
        self._asking = asking = _Asking(self._round)
        self._signed_in = known is not None
        self._show_asking()
        self._front()
        threading.Thread(target=self._wait, args=(asking, eda, known), name="kvist-food", daemon=True).start()
        if not self._can_wake():
            return f"The order page was shown in the person's browser.\n{self._cart_text()}"
        return (f"The order page is open in the person's browser.\n{self._cart_text()}\nWhen the person pays or declines, the "
                "system wakes you by itself. So do not wait or poll: finish now with an ordinary final answer, not marked "
                "incomplete, because a stopped task is not woken. Tell them the order is ready, what is in it and the full "
                "total, and that they only have to check it and press the button. Do not say it is ordered: nothing is paid yet.")

    def wait_for_person(self, stopped: Callable[[], bool]) -> str:
        """Where nothing can start a turn later (some interfaces even end the core with the answer), the turn itself
        waits for what the person decides. Empty when there is nothing to wait for."""
        if self._can_wake():
            return ""
        while self._asking is not None or self.has_notice():
            if notices := self.take_notices():
                return notices
            if stopped():
                with self._lock:
                    self._withdraw()
                    self._show("declined")
                return "The person stopped the task before answering on the order page. Nothing was reported as ordered."
            time.sleep(0.1)
        return ""

    # --- the person's answer ---------------------------------------------

    def _answered(self, round_: int, answer: str, words: str) -> bool:
        with self._lock:
            if answer == "guest":
                self._guest = self._guest or self._signing
                self._changed.notify_all()
                return self._signing
            asking = self._asking
            if asking is None or asking.round != round_ or asking.answer:
                return False
            asking.answer, asking.words = answer, words
            self._show("paying" if answer == "pay" else "declined")
            asking.done.set()
            return True

    def _page_suggests(self, text: str) -> list[str]:
        """Addresses for the search field of the order page."""
        with self._lock:
            if self._asking is None or self._asking.answer:
                return []
            try:
                self._page_found = self._eda.suggest(text)[:6]
            except (EdaError, DriverError):
                self._page_found = []
            return [_suggested(item) for item in self._page_found]

    def _page_moves(self, round_: int, source: str, index: int) -> str:
        """The person chose another address on the order page: "" when the order now goes there, else why not."""
        with self._lock:
            asking = self._asking
            choices = self._saved if source == "saved" else self._page_found
            if asking is None or asking.round != round_ or asking.answer or not 0 <= index < len(choices):
                return "late"
            try:
                address = self._settled(choices[index])
                place = self._eda.place(self._place.slug, address)
                if not place.delivers:
                    return "no_delivery"
                self._move_to(address)
            except (EdaError, DriverError):
                return "failed"
            self._place, self._checked, asking.moved = place, (address.text, place.slug), True
            # The total may be another one now, so a click made on the old page does not count.
            self._round += 1
            asking.round = self._round
            self._show_asking()
            return ""

    def _withdraw(self) -> None:
        """The shown order is no longer the current one: its page stops accepting an answer."""
        asking, self._asking = self._asking, None
        if asking is not None:
            asking.done.set()

    def _wait(self, asking: _Asking, eda: Eda, known: set[str] | None) -> None:
        asking.done.wait(ANSWER_SECONDS)
        if asking.answer == "pay":
            self._watch_payment(asking, eda, known)
        elif asking.answer == "decline":
            words = f" Their words: {quote_outside_text(asking.words)}" if asking.words else " They did not say why."
            self._finish(asking, "declined", "The person declined the order on its page. Nothing was ordered." + words)
        else:
            self._finish(asking, "expired", "The person did not answer on the order page for 30 minutes. Nothing was ordered, and "
                         "prices may have changed.")

    def _watch_payment(self, asking: _Asking, eda: Eda, known: set[str] | None) -> None:
        deadline = time.monotonic() + PAYMENT_SECONDS
        while self._asking is asking and time.monotonic() < deadline:
            try:
                orders = eda.orders()
            except SignedOut:
                orders = None
            except (EdaError, DriverError):
                if not self._window_alive():
                    self._finish(asking, "expired", "The person went on to pay, then the order window was closed. Whether the "
                                 "order was placed is not known: ask them.")
                    return
                orders = None
            if orders is not None:
                fresh = [order for order in orders if known is not None and order["id"] not in known]
                if fresh:
                    self._finish(asking, "ordered", "The person placed the order. Yandex says: "
                                 f"{quote_outside_text(_order_row(fresh[0]))}. Expected delivery when they ordered: "
                                 f"{self._cart.minutes or 'unknown'} min.")
                    return
                if known is None:
                    # They have just signed in: these orders are older than this one.
                    known = {order["id"] for order in orders}
            time.sleep(POLL_SECONDS)
        self._finish(asking, "expired", "The person went on to pay, but no new order was seen in 20 minutes. Do not say it is "
                     "ordered: ask them, or look with order_status.")

    def _finish(self, asking: _Asking, phase: str, notice: str) -> None:
        with self._lock:
            if self._asking is not asking:
                return
            self._asking = None
            self._show(phase)
            if asking.moved:
                notice += (f" On the page they changed the address to {quote_outside_text(self._address.text)}; "
                           f"the total became {_sum(self._cart.total)} {self._cart.currency}.")
            self._notices.append(notice)
        self._on_notice()

    def _known_orders(self) -> set[str] | None:
        """The orders made before this one; None while the person is not signed in."""
        try:
            return {order["id"] for order in self._eda.orders()}
        except SignedOut:
            return None

    # --- shared ----------------------------------------------------------

    def _ready(self) -> tuple[Eda, Address]:
        if self._eda is None:
            raise EdaError("Call activate first.")
        if self._address is None:
            raise EdaError("There is no delivery address yet: call check_address with text, then with choose.")
        return self._eda, self._address

    def _inside(self) -> Place:
        self._ready()
        if self._place is None:
            raise EdaError("Go into a restaurant first with enter_restaurant.")
        return self._place

    def _show_asking(self) -> None:
        self._show("confirm", round=self._asking.round, signed_in=self._signed_in, saved=[saved.text for saved in self._saved],
                   checkout=self._eda.checkout_url(self._place, self._signed_in))

    def _show(self, phase: str, **extra: Any) -> None:
        state: dict[str, Any] = {"phase": phase, "language": self._language(), **extra}
        cart = self._cart
        if cart is not None and self._address is not None:
            state.update(
                restaurant=cart.place_name or (self._place.name if self._place else ""), address=self._address.text,
                map=self._address.map_url, currency=cart.currency, minutes=cart.minutes, total=str(cart.total),
                budget=str(self._budget) if self._budget is not None else "",
                fees=[[name, str(amount)] for name, amount in cart.fees],
                lines=[{"name": line.name, "options": list(line.options), "quantity": line.quantity, "picture": line.picture,
                        "sum": str(line.price * line.quantity)} for line in cart.lines])
        self._page.show(state)

    def _cart_text(self) -> str:
        cart = self._cart
        if not cart.lines:
            return "The cart is empty." + (f" Budget: {_sum(self._budget)}." if self._budget is not None else "")
        rows = [f"Cart at {cart.place_name or self._place.name}, prices in {cart.currency}:"]
        for line in cart.lines:
            options = f" with {', '.join(line.options)}" if line.options else ""
            rows.append(f"- [{line.dish}] {line.name}{options}: {line.quantity} × {_sum(line.price)} = {_sum(line.price * line.quantity)}")
        rows += [f"{name}: {_sum(amount)}" for name, amount in cart.fees]
        rows.append(f"TOTAL to pay: {_sum(cart.total)}")
        if self._budget is not None:
            left = self._budget - cart.total
            rows.append(f"Budget {_sum(self._budget)}: " + (f"{_sum(left)} left" if left >= 0 else
                        f"OVER by {_sum(-left)}. Suggest a cheaper choice or ask; do not remove dishes silently"))
        rows += [f"Yandex will not take it yet: {problem}" for problem in cart.problems]
        rows.append("Delivery and service fees change with the size of the order, so check the total after every change.")
        return "\n".join(rows)


def choose_options(dish: Dish, wanted: list[str]) -> list[dict[str, Any]]:
    """The chosen options in the site's form; a required choice with a single answer is made here."""
    known = {option.id for group in dish.groups for option in group.options}
    if unknown := [option for option in wanted if option not in known]:
        raise EdaError(f"{dish.name} has no option {', '.join(unknown)}.\n{_dish_card(dish)}")
    result = []
    for group in dish.groups:
        ids = {option.id for option in group.options}
        chosen = [option for option in wanted if option in ids]
        if not chosen and group.required and len(group.options) == 1:
            chosen = [group.options[0].id] * group.least
        if not group.least <= len(chosen) <= group.most and (chosen or group.required):
            raise EdaError(f"{dish.name}: choose {_bounds(group)} in \"{group.name}\". Ask the person if they did not say.\n{_dish_card(dish)}")
        if chosen:
            result.append({"group_id": group.id, "group_options": chosen})
    return result


def _bounds(group: OptionGroup) -> str:
    return str(group.least) if group.least == group.most else f"{group.least} to {group.most}"


def _fold(text: str) -> str:
    return text.casefold().replace("ё", "е")


def _sum(amount: Decimal) -> str:
    return f"{amount:,.2f}".removesuffix(".00").replace(",", " ")


def _place_row(place: dict[str, Any]) -> str:
    """Search and the list of nearby places describe a restaurant in two different ways."""
    features = place.get("features") or {}
    notes = [(item.get("payload") or {}).get("text") for item in (place.get("lower_meta") or []) + (place.get("left_meta") or [])]
    values = [_shown(note) for note in notes]
    rating = _shown((features.get("rating") or {}).get("text")) or next((value for value in values if "(" in value), "")
    minutes = _shown(place.get("delivery")) or next((value for value in values if "–" in value), "")
    dishes = "; ".join(f"{item.get('title')} {item.get('price')}" for item in (place.get("items") or [])[:3])
    name = _shown(place.get("title") or place.get("name"))
    if not place.get("available", True):
        name += " (closed)"
    return " | ".join((str(place.get("slug") or ""), name, minutes, rating, " ".join(dishes.split())))


def _shown(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("value") or value.get("text")
    return " ".join(str(value or "").split())


def _price(dish: Dish) -> str:
    return _sum(dish.price) + (f" (was {_sum(dish.full_price)})" if dish.price != dish.full_price else "")


def _dish_row(dish: Dish) -> str:
    options = "must choose" if any(group.required for group in dish.groups) else "yes" if dish.groups else ""
    name = dish.name if dish.available else f"{dish.name} (not available)"
    return " | ".join((dish.id, name, _price(dish), dish.weight, options))


def _dish_card(dish: Dish) -> str:
    rows = [_dish_row(dish), dish.description] if dish.description else [_dish_row(dish)]
    for group in dish.groups:
        need = f"choose {_bounds(group)}" if group.required else f"optional, up to {group.most}"
        rows.append(f"  {group.name} ({need}): " + "; ".join(f"[{option.id}] {option.name} +{_sum(option.price)}" for option in group.options))
    return "\n".join(rows)


def _remembered() -> dict[str, Any]:
    """The country and the last address per country, so nobody types them twice."""
    try:
        kept = json.loads(_memory_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def _remember(country: str, address: Address) -> None:
    kept = _remembered()
    kept["country"] = country
    kept.setdefault("addresses", {})[country] = asdict(address)
    private_json(_memory_file(), kept)


def _memory_file() -> Path:
    return private_data_dir("food", "last.json")


def _same_place(one: Address, other: Address) -> bool:
    return (abs(one.latitude - other.latitude) < SAME_PLACE_DEGREES
            and abs(one.longitude - other.longitude) < SAME_PLACE_DEGREES)


def _suggested(item: Address | dict[str, Any]) -> str:
    if isinstance(item, Address):
        return f"{item.text} (saved)"
    parts = [part.get("text") if isinstance(part, dict) else part for part in (item.get("title"), item.get("subtitle"))]
    return ", ".join(str(part) for part in parts if part)


def _order_row(order: dict[str, str]) -> str:
    return ", ".join(part for part in (order["restaurant"], order["date"], order["total"], order["status"]) if part)


class FoodClient:
    """The order's tools in the place of an MCP server's: same registry and rules, no process to start."""

    resource = None
    tools_changed = False
    views = VIEWS

    def __init__(self, order: FoodOrder) -> None:
        self._order = order

    def list_tools(self) -> list[dict[str, Any]]:
        return TOOLS

    def call_tool(self, name: str, arguments: dict[str, Any], control: Any) -> dict[str, Any]:
        try:
            text, failed = self._order.call(name, arguments, control.interrupted), False
            if name == "request_confirmation":
                control.awaiting_input(True)
                try:
                    answer = self._order.wait_for_person(control.interrupted)
                finally:
                    control.awaiting_input(False)
                text = f"{text}\n\n{answer}".strip()
        except EdaError as error:
            text, failed = str(error), True
        return {"isError": failed, "content": [{"type": "text", "text": text}]}

    def stop(self) -> None:
        """A task ended; the order waits for the person."""
