# -*- coding: utf-8 -*-
"""The tools of the ``food`` skill and the order they build.

Kvist walks the service as a person would: finds a restaurant, fills the cart, checks the address. The last tool opens
the order page in the person's browser and returns; what they change, pay or refuse there arrives later as a notice that
wakes an idle agent, the way a finished picture does. Nothing here can pay: the payment page is Yandex's own.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from kernel.browser_mcp.drivers import DriverError
from kernel.context.language_policy import detect_response_language
from kernel.food import signin
from kernel.food.connected import in_cloud, note_connection
from kernel.food.eda import COUNTRIES, Address, Cart, CartLine, Dish, Eda, EdaError, OptionGroup, Place, SignedOut
from kernel.food.page import OrderPage
from kernel.food.window import WindowError
from kernel.plugins.paths import private_data_dir
from kernel.plugins.schema import validate
from kernel.plugins.service_browser import open_browser, private_json
from kernel.sandbox.redaction import quote_outside_text

SERVER = "food_order"
ANSWER_SECONDS = 30 * 60.0
PAYMENT_SECONDS = 20 * 60.0
POLL_SECONDS = 4.0
# Whoever has just paid closes the window at once, and the order appears in the account a moment later. One that takes longer is
# still found before a second payment page would open.
AFTER_CLOSING_SECONDS = 8.0
# How often the account is looked at while the order is in front of the person again.
LOOK_SECONDS = 10.0
# How long the window stays for the bank's confirmation once the order is listed.
CONFIRMING_SECONDS = 180.0
# A try to pay whose end was not seen counts this long, also for the next Kvist: a cloud machine starts one for every message.
UNSETTLED_SECONDS = 3 * 3600.0
_NOT_KNOWN = ("It is not known whether the person paid: they had opened the payment, and Yandex does not show an order yet or does not "
              "answer. Do not say that nothing was ordered and do not put the order together again before it is clear: look with "
              "order_status, or ask them.")
SAME_PLACE_DEGREES = 0.0005  # about 50 metres
PAGE = 40
FULL_MATCHES = 4  # dishes shown with their description and options
MAX_OFFERS = 6
LANGUAGES = ("ru", "en", "ky", "uz")
# Sections whose dishes go with any order: what the page offers to add.
_SIDE_SECTIONS = ("добав", "допол", "соус", "хлеб", "напит", "гарнир", "салат", "sauce", "drink", "bread", "extra")
_ZONES = {
    "ru": "Europe/Kaliningrad Europe/Moscow Europe/Kirov Europe/Volgograd Europe/Astrakhan Europe/Saratov Europe/Ulyanovsk "
          "Europe/Samara Asia/Yekaterinburg Asia/Omsk Asia/Novosibirsk Asia/Barnaul Asia/Tomsk Asia/Novokuznetsk Asia/Krasnoyarsk "
          "Asia/Irkutsk Asia/Chita Asia/Yakutsk Asia/Khandyga Asia/Vladivostok Asia/Ust-Nera Asia/Magadan Asia/Sakhalin "
          "Asia/Srednekolymsk Asia/Kamchatka Asia/Anadyr",
    "kz": "Asia/Almaty Asia/Qyzylorda Asia/Qostanay Asia/Aqtobe Asia/Aqtau Asia/Atyrau Asia/Oral",
    "by": "Europe/Minsk", "uz": "Asia/Tashkent Asia/Samarkand", "kg": "Asia/Bishkek", "am": "Asia/Yerevan",
}


def _tool(name: str, description: str, properties: dict[str, Any] | None = None, required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": properties or {}, "required": list(required), "additionalProperties": False}}


_WORDS = {"type": "string", "minLength": 1, "maxLength": 200}
_BUDGET = {"type": "number", "minimum": 0, "description": "The most the whole order may cost, fees included; 0 removes it."}

TOOLS = [
    _tool("activate", "Begin an order. Always first, before any question. The first time it opens the sign-in in the person's "
          "browser and waits; later it remembers the sign-in, the country and the address of their last order, so give a country "
          "or an address only if the person named one.",
          {"country": {"type": "string", "enum": sorted(COUNTRIES)}, "address": _WORDS, "budget": _BUDGET,
           "language": {"type": "string", "enum": list(LANGUAGES), "description": "The language you speak with the person: "
                        "the dialog and the order page use it."},
           "sign_in_again": {"type": "boolean", "description": "Forget the kept sign-in and ask for a new one."}}, ("language",)),
    _tool("search", "Find restaurants and shops by a dish, a product, a cuisine or a name. Without text: the restaurants open "
          "nearby, or the shops with shops=true (groceries, drinks, pharmacy, flowers).",
          {"text": _WORDS, "shops": {"type": "boolean"}}),
    _tool("enter_restaurant", "Go into a restaurant or a shop: its sections, delivery terms and the cart there.",
          {"restaurant": {**_WORDS, "description": "The id from search."}}, ("restaurant",)),
    _tool("main_page", "Leave the restaurant and return to the search. Its cart is kept."),
    _tool("list_dishes", "The dishes of this restaurant with prices, 40 per page. In a shop: the goods of one section.",
          {"section": _WORDS, "offset": {"type": "integer", "minimum": 0}}),
    _tool("find_dish", "Exact search inside this restaurant or shop: by letters of the name or description, or by dish id. A few "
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
    _tool("request_confirmation", "Always last. Open the finished order in the person's browser; they pay for it themselves."),
    _tool("forget_sign_in", "Delete the Yandex sign-in and the addresses Kvist keeps, when the person asks for it."),
]
# How the person sees each step (docs/TOOL_VIEW.md).
VIEWS = {name: {"name": {"en": en, "ru": ru}, "target": target} for name, en, ru, target in (
    ("activate", "Begin the order", "Начало заказа", "{address}"),
    ("search", "Search for food", "Поиск еды", "{text}"),
    ("enter_restaurant", "Go into the restaurant", "Вход в ресторан", ""),
    ("main_page", "Back to the search", "Возврат к поиску", ""),
    ("list_dishes", "Read the menu", "Чтение меню", "{section}"),
    ("find_dish", "Find a dish", "Поиск блюда", "{text}"),
    ("change_cart", "Cart", "Корзина", ""),
    ("check_address", "Check the address", "Проверка адреса", "{text}"),
    ("order_status", "Order status", "Состояние заказа", ""),
    ("request_confirmation", "Show the order", "Показ заказа", ""),
    ("forget_sign_in", "Forget the sign-in", "Удаление входа", ""))}
READONLY = frozenset({"search", "enter_restaurant", "main_page", "list_dishes", "find_dish", "order_status"})


# What /food says to the person: no model is there to put it into words.
_SAY: dict[str, dict[str, Any]] = {
    "ru": {"country": "Где вы заказываете еду?", "countries": [{"value": one.code, "label": one.name_ru} for one in COUNTRIES.values()],
           "already": "Вход в Яндекс уже сохранён", "choices": [{"value": "keep", "label": "Оставить как есть"},
                                                              {"value": "again", "label": "Войти заново или в другой аккаунт"},
                                                              {"value": "country", "label": "Заказывать в другой стране"},
                                                              {"value": "forget", "label": "Удалить вход и адреса"}],
           "ready": "Готово, вход сохранён. Теперь просто скажите, что заказать, например: «закажи колу и лепёшку».",
           "address": "Адрес доставки:", "no_address": "Адрес спрошу при первом заказе.",
           "guest": "Хорошо, пока без входа. Просто скажите, что заказать: войти понадобится только перед оплатой.",
           "forgotten": "Вход и адреса удалены с этого компьютера. В самом браузере вы остались в аккаунте.",
           "ok": "Понятно", "cancelled": "Вход отменён. Когда будете готовы, введите /food снова.", "failed": "Яндекс Еда не ответила как нужно:",
           "cloud_ready": "Яндекс Еда подключена. Напишите, что заказать, например: «закажи колу и лепёшку».",
           "cloud_guest": "Хорошо, пока без входа. Напишите, что заказать: войти понадобится только перед оплатой."},
    "en": {"country": "Where do you order food?", "countries": [{"value": one.code, "label": one.name_en} for one in COUNTRIES.values()],
           "already": "The Yandex sign-in is already saved", "choices": [{"value": "keep", "label": "Leave it as it is"},
                                                                      {"value": "again", "label": "Sign in again or to another account"},
                                                                      {"value": "country", "label": "Order in another country"},
                                                                      {"value": "forget", "label": "Delete the sign-in and the addresses"}],
           "ready": "Done, the sign-in is saved. Now just say what to order, for example: \"order a cola and some bread\".",
           "address": "The delivery address:", "no_address": "I will ask for the address with the first order.",
           "guest": "Okay, without signing in for now. Just say what to order: the sign-in is needed only before the payment.",
           "forgotten": "The sign-in and the addresses are deleted from this computer. In the browser itself you stay signed in.",
           "ok": "Got it", "cancelled": "The sign-in was cancelled. When you are ready, type /food again.", "failed": "Yandex Eda did not answer properly:",
           "cloud_ready": "Yandex Eda is connected. Write what to order, for example: \"order a cola and some bread\".",
           "cloud_guest": "Okay, without signing in for now. Write what to order: the sign-in is needed only before the payment."},
}


@dataclass(slots=True)
class _Asking:
    """One showing of the finished order. A changed cart starts a new one, so an old answer cannot count for it."""

    round: int
    answer: str = ""
    changed: bool = False  # the person edited the order or the address on the page
    done: threading.Event = field(default_factory=threading.Event)


class FoodOrder:
    """One agent's order. ``call`` runs on the turn's thread, the wait for the person on a thread of its own."""

    def __init__(self, language: Callable[[], str], can_wake: Callable[[], bool], on_notice: Callable[[], None], ui: Any) -> None:
        self._usual_language = language
        self._spoken = ""
        self._can_wake = can_wake
        self._on_notice = on_notice
        self._ui = ui
        self._lock = threading.RLock()
        # Waiting on it for the sign-in gives the lock back, so a stop or an exit gets through.
        self._changed = threading.Condition(self._lock)
        self._eda: Eda | None = None
        self._guest = False
        self._saved: list[Address] = []
        self._address: Address | None = None
        self._found: list[Address | dict[str, Any]] = []  # a saved address, or a suggestion of the site
        self._page_found: list[dict[str, Any]] = []
        self._place: Place | None = None
        self._menu: list[Dish] = []
        self._cart: Cart | None = None
        self._goods: dict[str, int] = {}  # a shop's sections by name; its goods are fetched as they are asked for
        self._sides: list[Dish] = []
        self._budget: Decimal | None = None
        self._checked: tuple[str, str] | None = None
        self._page: OrderPage | None = None
        self._tab: signin.Tab | None = None
        self._pay_window: Any = None  # in Kvist Cloud, while the person pays
        self._asking: _Asking | None = None
        self._round = 0
        self._notices: list[str] = []
        self._stopped: Callable[[], bool] = lambda: False

    def _language(self) -> str:
        return self._spoken or self._usual_language()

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
        self.drop()
        page, eda, tab = self._page, self._eda, self._tab
        self._page = self._eda = self._tab = None
        self._close_payment()
        if page is not None and in_cloud():
            self._ui.print_order_page("")
        if tab is not None:
            # The tab stays with the person; only the connection to the browser ends.
            tab.driver.close()
        if page is not None:
            page.close()
        if eda is not None:
            eda.close()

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

    def _activate(self, language: str, country: str = "", address: str = "", budget: float | None = None,
                  sign_in_again: bool = False) -> str:
        self._spoken = language
        _remember({"language": language})
        if budget is not None:
            self._set_budget(budget)
        country = country or (self._eda.country.code if self._eda else "") or _remembered().get("country", "") or _local_country()
        if not country:
            served = ", ".join(f"{one.name_en} ({one.code})" for one in COUNTRIES.values())
            return f"Not begun yet: ask the person which country they are in, then call activate with it. Served: {served}."
        if self._eda is None or self._eda.country.code != country:
            self._begin(country)
        if sign_in_again:
            self._eda.forget_sign_in()
            _forget_window()  # its browser would sign in to the old account by itself
            self._guest = False
        signed_in = self._sign_in()
        said = ["The person is signed in; Kvist keeps it for the next time." if signed_in else
                "They go on without signing in for now; it will be asked for before the payment."]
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

    def set_up(self, language: str, stopped: Callable[[], bool]) -> str:
        """``/food`` typed by the person: the sign-in, kept from then on. What came of it, in their language."""
        with self._lock:
            self._spoken, self._stopped = language, stopped
            _remember({"language": language})
            say = _SAY["en" if language == "en" else "ru"]
            country = (self._eda.country.code if self._eda else "") or _remembered().get("country", "") or _local_country()
            country = country or self._ui.choose_option(say["country"], say["countries"])
            if country not in COUNTRIES:
                return say["cancelled"]
            if self._eda is None:
                self._begin(country)
            try:
                if self._eda.signed_in and self._sign_in():
                    if in_cloud():
                        # Another account or country begins with "Disconnect" on the settings page.
                        return self._ready_words(say)
                    choice = self._ui.choose_option(say["already"], say["choices"])
                    if choice == "forget":
                        self._forget_sign_in()
                        return self._tell(say, say["forgotten"])
                    if choice == "country":
                        country = self._ui.choose_option(say["country"], say["countries"])
                        if country not in COUNTRIES:
                            return say["cancelled"]
                        self._begin(country)
                    elif choice == "again":
                        self._eda.forget_sign_in()
                    else:
                        return self._tell(say, self._ready_words(say))
                self._guest, self._address = False, None
                if not self._sign_in():
                    return self._tell(say, say["cloud_guest" if in_cloud() else "guest"])
                self._usual_address(country, True)
            except signin.NotSignedIn as error:
                return error.person["en" if language == "en" else "ru"]
            except EdaError as error:
                return f"{say['failed']} {error}"
            _remember({"country": country})
            return self._tell(say, self._ready_words(say))

    def _tell(self, say: dict[str, Any], words: str) -> str:
        """The outcome as a dialog: some interfaces show a command's result for a few seconds only."""
        if in_cloud():
            return words  # it stays in the conversation there
        self._ui.choose_option(words, [{"value": "ok", "label": say["ok"]}])
        return words

    def _ready_words(self, say: dict[str, Any]) -> str:
        if self._address is None:
            self._usual_address(self._eda.country.code, True)
        return say["cloud_ready" if in_cloud() else "ready"] + (f" {say['address']} {self._address.text}." if self._address else f" {say['no_address']}")

    def _begin(self, country: str) -> None:
        self._withdraw()
        if self._eda is not None:
            self._eda.close()
        self._eda = Eda(COUNTRIES[country], self._language())
        self._address, self._place, self._menu, self._cart, self._checked = None, None, [], None, None
        self._found, self._saved = [], []

    def _sign_in(self, may_skip: bool = True) -> bool:
        if self._eda.signed_in:
            try:
                self._eda.orders()
            except SignedOut:
                self._eda.forget_sign_in()  # Yandex ended it
                note_connection("eda", None)
            else:
                self._saved = self._load_saved()
                note_connection("eda", self._eda.country.code)
                return True
        if self._guest and may_skip:
            return False
        if signin.sign_in(self._eda, self._ui, self._language(), self._stopped, self._changed.wait, may_skip):
            self._guest = False
            self._saved = self._load_saved()
            note_connection("eda", self._eda.country.code)
            return True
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

    def _forget_sign_in(self) -> str:
        self._withdraw()
        for country in COUNTRIES.values():
            private_data_dir("food", f"session-{country.host}.json").unlink(missing_ok=True)
        _memory_file().unlink(missing_ok=True)
        _forget_window()
        note_connection("eda", None)
        if self._eda is not None:
            self._eda.forget_sign_in()
        self._address, self._saved, self._guest = None, [], False
        return "The Yandex sign-in and the addresses Kvist kept are deleted. The person stays signed in in their own browser."

    def _search(self, text: str = "", shops: bool = False) -> str:
        eda, address = self._ready()
        places = eda.search(text, address) if text else eda.shops(address) if shops else eda.nearby(address)
        if text and shops:
            places = [place for place in places if place.get("business") != "restaurant"]
        if not places:
            return "Nothing found. Try a shorter or different word."
        return "id | restaurant | delivery | rating | dishes\n" + "\n".join(_place_row(place) for place in places[:PAGE])

    def _enter_restaurant(self, restaurant: str) -> str:
        eda, address = self._ready()
        place = eda.place(restaurant, address)
        if not place.delivers:
            other = f" Its branch {place.other_branch} is nearer: enter that one." if place.other_branch not in ("", place.slug) else ""
            raise EdaError(f"{place.name} does not deliver to {address.text}.{other}")
        menu = [] if place.is_shop else eda.menu(restaurant, address)
        goods = eda.shop_sections(place.slug, address) if place.is_shop else {}
        self._withdraw()
        self._place, self._menu, self._goods, self._cart, self._sides = place, menu, goods, eda.cart(place, address), []
        sections: dict[str, int] = {}
        for dish in menu:
            sections[dish.section] = sections.get(dish.section, 0) + 1
        said = [f"{place.name}, rating {place.rating or 'unknown'}, {place.minutes or '?'} min. {place.terms}".strip()]
        if not place.open_now:
            said.append("It is closed right now.")
        if place.is_shop:
            said.append(f"A shop: find_dish looks its goods up. Sections: {', '.join(goods)}")
        else:
            said.append("Sections: " + ", ".join(f"{name} ({count})" for name, count in sections.items()))
        if self._cart.lines:
            said.append("There are dishes in this cart already, maybe from an earlier time. Tell the person.\n" + self._cart_text())
        return "\n".join(said)

    def _main_page(self) -> str:
        self._ready()
        self._withdraw()
        self._place, self._menu, self._cart = None, [], None
        return "Back at the search. The cart of the restaurant you left is kept there."

    def _list_dishes(self, section: str = "", offset: int = 0) -> str:
        dishes = self._in_section(section)
        rows = [_dish_row(dish) for dish in dishes[offset:offset + PAGE]]
        more = f"\n{len(dishes) - offset - PAGE} more: offset {offset + PAGE}" if len(dishes) > offset + PAGE else ""
        return "id | dish | price | weight | options\n" + "\n".join(rows) + more

    def _find_dish(self, text: str, section: str = "") -> str:
        if self._inside().is_shop:
            goods = self._keep_goods(self._eda.shop_search(self._place.slug, text, self._address))
            if not goods:
                return f"Nothing here matches {text!r}. Sections: {', '.join(self._goods)}"
            return "id | product | price | weight | options\n" + "\n".join(_dish_row(dish) for dish in goods[:PAGE])
        dishes = self._in_section(section)
        words = _fold(text).split()
        found = ([dish for dish in dishes if dish.id == text]
                 or [dish for dish in dishes if all(word in _fold(dish.name) for word in words)]
                 or [dish for dish in dishes if all(word in _fold(f"{dish.name} {dish.description} {dish.contents}") for word in words)])
        if not found:
            return f"No dish here matches {text!r}. Sections: {', '.join(dict.fromkeys(dish.section for dish in self._menu))}"
        if len(found) > FULL_MATCHES:
            return "id | dish | price | weight | options\n" + "\n".join(_dish_row(dish) for dish in found[:PAGE])
        return "\n\n".join(_dish_card(dish) for dish in found)

    def _in_section(self, section: str) -> list[Dish]:
        if self._inside().is_shop:
            name = next((name for name in self._goods if section and _fold(section) in _fold(name)), "")
            if not name:
                raise EdaError(f"Name one section of the shop: {', '.join(self._goods)}")
            return self._keep_goods(self._eda.shop_section(self._place.slug, self._goods[name], self._address))
        if not section:
            return self._menu
        dishes = [dish for dish in self._menu if _fold(section) in _fold(dish.section)]
        if not dishes:
            raise EdaError(f"No section {section!r}. Sections: {', '.join(dict.fromkeys(dish.section for dish in self._menu))}")
        return dishes

    def _keep_goods(self, goods: list[Dish]) -> list[Dish]:
        known = {dish.id for dish in goods}
        self._menu = [*goods, *(dish for dish in self._menu if dish.id not in known)]
        return goods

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
        return self._cart_text()

    def _put(self, eda: Eda, place: Place, address: Address, dish_id: str, quantity: int, options: list[str] | None) -> None:
        dish = next((dish for dish in self._menu if dish.id == dish_id), None)
        if dish is None:
            raise EdaError("There is nothing with that id here; take it from list_dishes or find_dish.")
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
        rows = [f"{number}. {_suggested(item)}{' (saved)' if isinstance(item, Address) else ''}"
                for number, item in enumerate(self._found, 1)]
        return ("Addresses found:\n" + "\n".join(rows) + "\nCall check_address with choose. Take one yourself only if it is plainly "
                "what the person said: the same street, house and city. \"устаревший\" marks an old house number that can be in "
                "another part of the city. In any doubt ask the person.")

    def _deliver_to(self, address: Address) -> None:
        if self._address is not None and self._address.text == address.text:
            return
        self._withdraw()
        self._move_to(address)

    def _move_to(self, address: Address) -> None:
        self._address, self._checked = address, None
        country = self._eda.country.code
        _remember({"country": country, "addresses": {**_remembered().get("addresses", {}), country: asdict(address)}})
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
        if (paid := self._late_order()) is not None:
            _remember({"unsettled": None})
            raise EdaError(f"Not shown: the order they opened the payment for earlier did go through: {quote_outside_text(_order_row(paid))}. "
                           "Tell them that first, and show this one only if they want another order as well.")
        self._withdraw()
        self._cart = eda.cart(place, address)
        if not self._cart.lines:
            raise EdaError("The cart is empty.")
        if self._cart.problems:
            raise EdaError("Yandex will not take this order yet: " + "; ".join(self._cart.problems))
        self._sides = self._side_dishes()
        self._round += 1
        self._asking = asking = _Asking(self._round)
        shown = self._show_page()
        threading.Thread(target=self._wait, args=(asking,), name="kvist-food", daemon=True).start()
        opened = ("The order page is open beside the chat." if in_cloud() else "The order page is open in the person's browser." if shown else
                  f"The browser did not open. Give the person this link to the order page, it works on this computer: {self._page.url}")
        if not self._can_wake() or in_cloud():
            return f"{opened}\n{self._cart_text()}"
        return (f"{opened}\n{self._cart_text()}\nWhen the person pays, or presses that something is wrong, the "
                "system wakes you by itself. So do not wait or poll: finish now with an ordinary final answer, not marked "
                "incomplete, because a stopped task is not woken. Tell them the order is ready, what is in it and the full "
                "total, and that they only have to check it and press the button. Do not say it is ordered: nothing is paid yet.")

    def wait_for_person(self, stopped: Callable[[], bool]) -> str:
        """Where nothing can start a turn later (some interfaces even end the core with the answer), the turn itself
        waits for what the person decides. Empty when there is nothing to wait for."""
        if self._can_wake() and not in_cloud():
            return ""  # a cloud machine ends the core with the answer, and the page with it
        while self._asking is not None or self.has_notice():
            if notices := self.take_notices():
                return notices
            if stopped():
                with self._lock:
                    self._withdraw()
                return "The person stopped the task before answering on the order page. Nothing was reported as ordered."
            time.sleep(0.1)
        return ""

    # --- the order page --------------------------------------------------

    def _show_page(self) -> bool:
        """The page in front of the person: in the browser with the bridge its own tab, elsewhere the usual browser's."""
        if self._page is None:
            self._page = OrderPage(self._page_acts)
        self._publish("confirm")
        if in_cloud():
            self._ui.print_order_page(self._page.url)
            return True
        if self._tab is not None and self._tab.is_open():
            self._tab.driver.activate(self._tab.id)
            return True
        self._tab = signin.open_in_person_browser(self._page.url)
        return self._tab is not None or self._page.is_watched() or open_browser(self._page.url)

    def _page_acts(self, name: str, body: dict[str, Any]) -> dict[str, Any]:
        """What the person does on the page; every change needs the round it was shown with."""
        if name == "suggest":
            return {"found": self._page_suggests(str(body["words"]))}
        if name == "close":
            return self._close_page()
        with self._lock:
            asking = self._asking
            if asking is None or asking.answer or asking.round != int(body["round"]):
                return {"refused": "late"}
            if name in ("pay", "wrong"):
                asking.answer = name
                self._publish("paying" if name == "pay" else "wrong")
                asking.done.set()
                return {"refused": ""}
            change = {"address": self._page_moves, "quantity": self._page_counts, "offer": self._page_adds}[name]
            try:
                refused = change(body)
            except (EdaError, DriverError):
                refused = "failed"
                self._cart = self._reread_cart()
            if refused in ("", "failed"):
                asking.changed = True
                # The total may be another one now, so a click made on the old page does not count.
                self._round += 1
                asking.round = self._round
            self._publish("confirm")
            return {"refused": refused}

    def _reread_cart(self) -> Cart:
        try:
            return self._eda.cart(self._place, self._address)
        except EdaError:
            return self._cart

    def _page_suggests(self, text: str) -> list[str]:
        with self._lock:
            if self._asking is None or self._asking.answer:
                return []
            try:
                self._page_found = self._eda.suggest(text[:200])[:6]
            except EdaError:
                self._page_found = []
            return [_suggested(item) for item in self._page_found]

    def _page_moves(self, body: dict[str, Any]) -> str:
        choices = self._saved if body["source"] == "saved" else self._page_found
        index = int(body["index"])
        if not 0 <= index < len(choices):
            return "late"
        address = self._settled(choices[index])
        place = self._eda.place(self._place.slug, address)
        if not place.delivers:
            return "no_delivery"
        self._move_to(address)
        self._place, self._checked = place, (address.text, place.slug)
        return ""

    def _page_counts(self, body: dict[str, Any]) -> str:
        line = next((line for line in self._cart.lines if line.id == body["line"]), None)
        quantity = int(body["quantity"])
        if line is None or not 0 <= quantity <= 50:
            return "late"
        if quantity:
            self._eda.change(self._place, self._address, line.id, quantity, _site_options(line))
        elif len(self._cart.lines) == 1:
            return "last"
        else:
            self._eda.remove(self._place, self._address, line.id)
        self._cart = self._eda.cart(self._place, self._address)
        return ""

    def _page_adds(self, body: dict[str, Any]) -> str:
        offer = next((offer for offer in self._offers() if offer["id"] == body["offer"]), None)
        if offer is None:
            return "late"
        kind, line_id, rest = offer["id"].split(":", 2)
        if kind == "dish":
            line = next((line for line in self._cart.lines if line.dish == rest), None)
            if line is None:
                self._eda.add(self._place, self._address, rest, 1, [])
            elif len(self._cart.lines) == 1:
                return "last"
            else:
                self._eda.remove(self._place, self._address, line.id)
        else:
            line = next(line for line in self._cart.lines if line.id == line_id)
            group, option = rest.split(":")
            groups = {one["group_id"]: list(one["group_options"]) for one in _site_options(line)}
            picked = groups.setdefault(group, [])
            groups[group] = [one for one in picked if one != option] if offer["on"] else [*picked, option]
            self._eda.change(self._place, self._address, line.id, line.quantity,
                             [{"group_id": key, "group_options": ids} for key, ids in groups.items() if ids])
        self._cart = self._eda.cart(self._place, self._address)
        return ""

    def _side_dishes(self) -> list[Dish]:
        """A few small dishes of this restaurant that go with the order and need no choice of their own."""
        taken = {line.dish for line in self._cart.lines}
        sides: list[Dish] = []
        for word in _SIDE_SECTIONS:
            fitting = [dish for dish in self._menu if word in _fold(dish.section) and dish.available and dish.price > 0
                       and dish.id not in taken and not any(group.required for group in dish.groups)]
            sides += [dish for dish in sorted(fitting, key=lambda dish: dish.price)[:1] if dish not in sides]
        return sides[:3]

    def _offers(self) -> list[dict[str, Any]]:
        """What the restaurant lets add: the free options of the dishes in the cart, then the side dishes."""
        offers = []
        for line in self._cart.lines:
            dish = next((dish for dish in self._menu if dish.id == line.dish), None)
            for group in dish.groups if dish and not dish.section.startswith("Offers") else ():
                full = len([one for key, ids in line.chosen if key == group.id for one in ids]) >= group.most
                offers += [{"id": f"option:{line.id}:{group.id}:{option.id}", "name": option.name, "to": line.name,
                            "price": str(option.price), "on": option.id in line.option_ids}
                           for option in group.options if not group.required and (option.id in line.option_ids or not full)]
        taken = {line.dish for line in self._cart.lines}
        room = max(MAX_OFFERS - len(self._sides), 0)
        return offers[:room] + [{"id": f"dish::{dish.id}", "name": dish.name, "to": "", "price": str(dish.price), "on": dish.id in taken}
                                for dish in self._sides]

    def _publish(self, phase: str) -> None:
        if self._page is None:
            return
        cart, menu = self._cart, {dish.id: dish for dish in self._menu}
        state: dict[str, Any] = {"phase": phase, "language": self._language(), "round": self._asking.round if self._asking else 0}
        if cart is not None and self._place is not None:
            state.update(
                restaurant=cart.place_name or self._place.name, address=self._address.text, map=self._address.map_url,
                saved=[saved.text for saved in self._saved], currency=cart.currency, minutes=cart.minutes or self._place.minutes,
                total=str(cart.total), budget=str(self._budget) if self._budget is not None else "", signed_in=self._eda.signed_in,
                fees=[[name, str(amount)] for name, amount in cart.fees],
                dishes=str(sum((line.price * line.quantity for line in cart.lines), Decimal(0))),
                lines=[{"id": line.id, "name": line.name, "options": list(line.options), "quantity": line.quantity,
                        "price": str(line.price), "weight": line.weight, "picture": line.picture,
                        "contents": menu[line.dish].contents if line.dish in menu else ""} for line in cart.lines],
                offers=self._offers() if phase == "confirm" else [])
        self._page.show(state)

    def _close_page(self) -> dict[str, Any]:
        with self._lock:
            if self._asking is not None and not self._asking.answer:
                return {"refused": "late"}
            tab, self._tab = self._tab, None
        if tab is not None:
            tab.close()
        if in_cloud():
            self._ui.print_order_page("")
        return {"refused": ""}

    # --- the person's answer ---------------------------------------------

    def _withdraw(self) -> None:
        """The shown order is no longer the current one: its page stops accepting an answer."""
        asking, self._asking = self._asking, None
        if asking is not None:
            asking.done.set()
            self._publish("changing")

    def _wait(self, asking: _Asking) -> None:
        while True:
            self._wait_for_answer(asking)
            if asking.answer != "pay":
                break
            if not self._pay(asking):
                return
        if asking.answer == "wrong":
            self._end_unpaid(asking, "wrong", "On the order page the person pressed that something is wrong with the order. Nothing was "
                             "ordered, the cart is kept. Ask them in one short question what is wrong, then fix it and show the order again.")
        else:
            self._end_unpaid(asking, "expired", "The person did not answer on the order page for 30 minutes. Nothing was ordered, and "
                             "prices may have changed.")

    def _wait_for_answer(self, asking: _Asking) -> None:
        """After a try to pay whose end Kvist did not see, the account is looked at meanwhile."""
        deadline = time.monotonic() + ANSWER_SECONDS
        while (left := deadline - time.monotonic()) > 0:
            if asking.done.wait(min(left, LOOK_SECONDS) if self._is_unsettled() else left):
                return
            try:
                paid = self._late_order()
            except EdaError:
                continue  # no answer this time; the next look may get one
            if paid is not None:
                self._ordered(asking, paid)
                return

    def _end_unpaid(self, asking: _Asking, phase: str, notice: str) -> None:
        """An end without an order, unless the account has one after all: "nothing was ordered" must be true when it is said."""
        try:
            paid = self._late_order()
        except EdaError:
            self._finish(asking, "unknown", _NOT_KNOWN)
            return
        if paid is not None:
            self._ordered(asking, paid)
            return
        self._finish(asking, phase, notice)

    def _is_unsettled(self) -> bool:
        return self._eda is not None and _unsettled(self._eda.country.code) is not None

    def _late_order(self) -> dict[str, str] | None:
        """The order that a try to pay left behind, if its end was not seen then."""
        known = _unsettled(self._eda.country.code) if self._eda is not None else None
        if known is None:
            return None
        return next((order for order in self._eda.orders() if order["id"] not in known), None)

    def _pay(self, asking: _Asking) -> bool:
        """Yandex's own payment page, and the wait until the order is among the person's orders. True when they closed
        that page without paying: the order is in front of them again."""
        try:
            with self._lock:
                if self._asking is not asking:
                    return False
                if not self._eda.signed_in:
                    lines = self._cart.lines
                    self._publish("signin")
                    self._stopped = lambda: self._asking is not asking
                    self._sign_in(may_skip=False)
                    self._carry_over(lines)
                paid = self._late_order()
                if paid is not None:
                    self._ordered(asking, paid)  # the time before, after all: never a second payment
                    return False
                if not self._is_unsettled():
                    known = [order["id"] for order in self._eda.orders()]
                    _remember({"unsettled": {"country": self._eda.country.code, "known": known, "at": time.time()}})
                self._open_payment()
                self._publish("paying")
        except (EdaError, DriverError, WindowError) as error:
            self._close_payment()
            if isinstance(error, signin.NotSignedIn) and error.closed_by_person and in_cloud():
                return self._ask_again(asking)  # the order is still what they want
            self._end_unpaid(asking, "failed", f"The payment page did not open: {quote_outside_text(str(error))} Nothing was ordered.")
            return False
        try:
            return self._watch_payment(asking)
        finally:
            self._close_payment()

    def _close_payment(self) -> None:
        window, self._pay_window = self._pay_window, None
        if window is not None:
            window.close()

    def _open_payment(self) -> None:
        url = self._eda.checkout_url(self._place, self._address)
        if not in_cloud():
            signin.open_tab(url).driver.close()
            return
        from kernel.food.cloud_window import PHONE, food_window

        self._pay_window = window = food_window(PHONE, self._ui, self._language())
        host = self._eda.country.host
        if not signin.session_of(window.cookies(host)):
            # The profile the person signed in with usually has it.
            window.set_cookies(self._eda.sign_in_cookies())
        window.show("pay")
        window.navigate(window.front(), url)

    def _carry_over(self, lines: tuple[CartLine, ...]) -> None:
        """Dishes picked before the sign-in belong to no account; put them into the person's cart there."""
        there = {(line.dish, line.option_ids) for line in self._eda.cart(self._place, self._address).lines}
        for line in lines:
            if (line.dish, line.option_ids) not in there:
                self._eda.add(self._place, self._address, line.dish, line.quantity, _site_options(line))
        self._cart = self._eda.cart(self._place, self._address)

    def _watch_payment(self, asking: _Asking) -> bool:
        deadline = time.monotonic() + PAYMENT_SECONDS
        closed_at = seen_at = 0.0
        while self._asking is asking and time.monotonic() < deadline:
            if not closed_at and self._pay_window is not None and self._pay_window.given_up:
                closed_at = time.monotonic()
                self._close_payment()
            try:
                paid = self._late_order()
            except EdaError:
                paid = None  # no answer this time; the next look may get one
            if paid is not None:
                seen_at = seen_at or time.monotonic()
                if not self._still_paying() or time.monotonic() - seen_at > CONFIRMING_SECONDS:
                    self._ordered(asking, paid)
                    return False
            elif closed_at and time.monotonic() - closed_at > AFTER_CLOSING_SECONDS:
                return self._ask_again(asking)
            asking.done.clear()
            asking.done.wait(POLL_SECONDS)
        self._finish(asking, "unknown", "The person went on to pay, but no new order was seen in 20 minutes. Do not say it is "
                     "ordered: ask them, or look with order_status.")
        return False

    def _still_paying(self) -> bool:
        """The window is at the checkout or at the bank. An order may be listed before the bank has its code from the person, and
        closing the window then would take the page for it away."""
        window = self._pay_window
        if window is None:
            return False
        try:
            where = window.evaluate(window.front(), "location.hostname + location.pathname")
        except DriverError:
            return True  # between two pages
        return not where.startswith(self._eda.country.host) or "/checkout" in where

    def _ordered(self, asking: _Asking, order: dict[str, str]) -> None:
        _remember({"unsettled": None})
        self._finish(asking, "ordered", f"The person placed the order. Yandex says: {quote_outside_text(_order_row(order))}. "
                     f"Expected delivery when they ordered: {self._cart.minutes or 'unknown'} min.")

    def _ask_again(self, asking: _Asking) -> bool:
        with self._lock:
            if self._asking is not asking:
                return False
            # They may have changed it on Yandex's page, and a paid cart is an empty one.
            self._cart = self._reread_cart()
            if self._cart.lines:
                asking.answer = ""
                asking.done.clear()
                self._round += 1
                asking.round = self._round
                self._publish("confirm")
                self._ui.person_is_asked(True)
                return True
        self._finish(asking, "unknown", f"The cart at Yandex is empty now, as it is after a payment. {_NOT_KNOWN}")
        return False

    def _finish(self, asking: _Asking, phase: str, notice: str) -> None:
        with self._lock:
            if self._asking is not asking:
                return
            self._publish(phase)
            self._asking = None
            if asking.changed:
                notice += (f" They had changed the order on the page. It went to {quote_outside_text(self._address.text)} and was: "
                           + quote_outside_text(self._cart_text()))
            self._notices.append(notice)
        self._on_notice()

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
    if (place.get("business") or (place.get("brand") or {}).get("business") or "restaurant") != "restaurant":
        name += " (shop)"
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
    rows = [row for row in (_dish_row(dish), dish.description, f"Ingredients: {dish.contents}" if dish.contents else "") if row]
    for group in dish.groups:
        need = f"choose {_bounds(group)}" if group.required else f"optional, up to {group.most}"
        rows.append(f"  {group.name} ({need}): " + "; ".join(f"[{option.id}] {option.name} +{_sum(option.price)}" for option in group.options))
    return "\n".join(rows)


def _remembered() -> dict[str, Any]:
    """The language, the country and the last address per country, so nobody types them twice."""
    try:
        kept = json.loads(_memory_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def _remember(news: dict[str, Any]) -> None:
    private_json(_memory_file(), {**_remembered(), **news})


def _unsettled(country: str) -> set[str] | None:
    """The account's orders before a try to pay whose end was not seen; None when there was none lately. An order that is not among
    them means that it was paid."""
    kept = _remembered().get("unsettled")
    if not isinstance(kept, dict) or kept.get("country") != country or time.time() - float(kept.get("at") or 0) > UNSETTLED_SECONDS:
        return None
    return {str(order) for order in kept.get("known") or []}


def usual_language(words: str, otherwise: str) -> str:
    """The language to speak before the model does: of the person's words, of the last order, of the country."""
    return detect_response_language(words) or _remembered().get("language") or ("ru" if _local_country() else otherwise)


def _forget_window() -> None:
    """The profile of the cloud's window keeps the sign-in as well (cloud_window.py)."""
    shutil.rmtree(private_data_dir("food", "window"), ignore_errors=True)


def _memory_file() -> Path:
    return private_data_dir("food", "last.json")


def _local_country() -> str:
    """The country by the computer's time zone, so an obvious question is not asked. Windows names zones differently: asked there."""
    # A cloud machine's own clock says nothing of the person's country; their browser's does.
    zone = os.environ.get("KVIST_USER_TZ", "") if in_cloud() else os.environ.get("TZ", "").lstrip(":") or os.path.realpath("/etc/localtime")
    if not zone:
        return ""
    return next((country for country, names in _ZONES.items() if zone.endswith(tuple(names.split()))), "")


def _site_options(line: CartLine) -> list[dict[str, Any]]:
    return [{"group_id": group, "group_options": list(options)} for group, options in line.chosen if options]


def _same_place(one: Address, other: Address) -> bool:
    return (abs(one.latitude - other.latitude) < SAME_PLACE_DEGREES
            and abs(one.longitude - other.longitude) < SAME_PLACE_DEGREES)


def _suggested(item: Address | dict[str, Any]) -> str:
    if isinstance(item, Address):
        return item.text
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
