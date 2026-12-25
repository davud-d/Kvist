# -*- coding: utf-8 -*-
"""Yandex Eda as its own site uses it, called from a tab of the order window.

There is no public interface for ordering, so these are the site's own requests: they may change without notice, and
every reader here tolerates a missing field. The requests are made by the page itself, so the site's cookies, the
cart and the sign-in are the ones the person sees in the window.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote, urlencode

from kernel.browser_mcp.drivers import DriverError

READY_TIMEOUT = 25.0


class EdaError(Exception):
    """The service refused or changed; the message goes to the model."""


class SignedOut(EdaError):
    """Only a signed-in person can see this."""


@dataclass(frozen=True, slots=True)
class Country:
    code: str
    host: str
    passport: str
    bbox: tuple[float, float, float, float]  # west, south, east, north
    center: tuple[float, float]  # the capital: latitude, longitude


COUNTRIES = {
    "kg": Country("kg", "eda.yandex.kg", "passport.yandex.kg", (69.2, 39.1, 80.3, 43.3), (42.8746, 74.6122)),
    "uz": Country("uz", "eda.yandex.uz", "passport.yandex.uz", (55.9, 37.1, 73.2, 45.6), (41.3111, 69.2797)),
}


@dataclass(frozen=True, slots=True)
class Address:
    text: str
    latitude: float
    longitude: float
    # What the site keeps about a chosen address; its checkout reads it back.
    site: dict[str, Any] = field(default_factory=dict)

    @property
    def map_url(self) -> str:
        point = f"{self.longitude},{self.latitude}"
        return "https://yandex.com/maps/?" + urlencode({"pt": point, "ll": point, "z": 17})


@dataclass(frozen=True, slots=True)
class Option:
    id: str
    name: str
    price: Decimal
    repeat: int


@dataclass(frozen=True, slots=True)
class OptionGroup:
    id: str
    name: str
    required: bool
    least: int
    most: int
    options: tuple[Option, ...]


@dataclass(frozen=True, slots=True)
class Dish:
    id: str
    name: str
    section: str
    price: Decimal
    full_price: Decimal
    weight: str
    description: str
    available: bool
    groups: tuple[OptionGroup, ...]


@dataclass(frozen=True, slots=True)
class Place:
    slug: str
    name: str
    brand: str
    business: str
    rating: str
    minutes: str
    delivers: bool
    open_now: bool
    terms: str
    other_branch: str


@dataclass(frozen=True, slots=True)
class CartLine:
    id: str
    dish: str
    name: str
    options: tuple[str, ...]
    option_ids: frozenset[str]
    quantity: int
    price: Decimal
    full_price: Decimal
    picture: str


@dataclass(frozen=True, slots=True)
class Cart:
    place: str
    place_name: str
    currency: str
    lines: tuple[CartLine, ...]
    fees: tuple[tuple[str, Decimal], ...]  # packaging, delivery, service and whatever else makes up the total
    total: Decimal
    minutes: str
    problems: tuple[str, ...]


# Runs in the page. ``eda_web`` is where the site keeps the device id its cart belongs to.
_CALL = """(async () => {
  const [method, url, body, language] = %s;
  let device = '';
  try { device = JSON.parse(decodeURIComponent(document.cookie.match(/eda_web=([^;]+)/)[1])).app.xDeviceId || ''; } catch (_) {}
  const headers = {'Accept': 'application/json', 'Accept-Language': language, 'X-Platform': 'desktop_web', 'X-Device-Id': device};
  if (body !== null) headers['Content-Type'] = 'application/json';
  const reply = await fetch(url, {method, credentials: 'include', headers, body: body === null ? undefined : JSON.stringify(body)});
  return JSON.stringify({status: reply.status, text: await reply.text()});
})()"""

_READY = """JSON.stringify({host: location.host, path: location.pathname,
  ready: document.readyState !== 'loading' && !globalThis.kvistLeaving && document.cookie.includes('xDeviceId')})"""

_KEEP_ADDRESS = """(() => {
  const address = %s;
  const point = {lat: address.lat, lon: address.lon};
  const kept = {...point, selectedAddressGeoPoint: point};
  const cookie = JSON.parse(decodeURIComponent(document.cookie.match(/eda_web=([^;]+)/)[1]));
  Object.assign(cookie.app, kept);
  document.cookie = 'eda_web=' + encodeURIComponent(JSON.stringify(cookie)) + '; path=/; max-age=31536000';
  const stored = JSON.parse(localStorage.getItem('eda_web') || '{"app":{}}');
  stored.app = {...stored.app, ...kept, lastSelectedAddress: address};
  localStorage.setItem('eda_web', JSON.stringify(stored));
  return '';
})()"""


class Eda:
    """One country's site in one tab. Calls may come from two threads: the driver numbers them itself."""

    def __init__(self, driver: Any, country: Country, language: str) -> None:
        self.country = country
        self._driver = driver
        self._language = language
        self._tab = driver.new_tab()
        self._load()

    def _load(self) -> None:
        # Navigation is only started here, so the page being left must not pass for the new one.
        self._driver.evaluate(self._tab, "globalThis.kvistLeaving = true; ''")
        self._driver.navigate(self._tab, f"https://{self.country.host}/")
        self._wait_ready()

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + READY_TIMEOUT
        state: dict[str, Any] = {}
        settled = ""
        while time.monotonic() < deadline:
            try:
                state = json.loads(self._driver.evaluate(self._tab, _READY))
            except DriverError:
                state = {}  # the page is changing under us: the site redirects to its language on the first visit
            if state.get("ready") and state.get("host") == self.country.host:
                # The first visit is sent on to the site's page in the person's language a moment later.
                if settled == state["path"]:
                    return
                settled = state["path"]
            time.sleep(0.3)
        if "captcha" in str(state.get("path", "")):
            raise EdaError(_CAPTCHA)
        raise EdaError(f"{self.country.host} did not load in {READY_TIMEOUT:.0f} s; check the internet connection.")

    def call(self, method: str, path: str, body: Any = None, *, repeatable: bool = True) -> Any:
        """One request. A ``repeatable`` one is sent again when the page was replaced under it: the site reloads
        itself now and then, and what was sent to a page that is gone may or may not have arrived."""
        script = _CALL % json.dumps([method, path, body, self._language])
        try:
            reply = json.loads(self._driver.evaluate(self._tab, script, 30.0))
        except DriverError as error:
            if repeatable and self._tab_is_open():
                self._wait_ready()
                return self.call(method, path, body, repeatable=False)
            raise EdaError(f"The order window did not answer ({error}). If the person closed it, call activate again; "
                           "after a change of the cart look at the cart first.") from None
        try:
            data = json.loads(reply["text"])
        except ValueError:
            data = None
        if reply["status"] == 401:
            raise SignedOut("The person is not signed in to Yandex in the order window.")
        if not isinstance(data, (dict, list)):
            if "captcha" in reply["text"].lower():
                raise EdaError(_CAPTCHA)
            raise EdaError(f"Yandex Eda answered {reply['status']} without data.")
        if reply["status"] >= 400:
            raise EdaError(f"Yandex Eda refused ({reply['status']}): {_message(data) if isinstance(data, dict) else ''}")
        return data

    def _tab_is_open(self) -> bool:
        try:
            return any(tab.id == self._tab for tab in self._driver.tabs())
        except DriverError:
            return False

    # --- address ---------------------------------------------------------

    def suggest(self, text: str) -> list[dict[str, Any]]:
        reply = self.call("POST", "/eats/v1/persuggest/v1/suggest", {
            "action": "user_input", "type": "a", "part": text,
            "state": {"current_mode": "eats", "bbox": list(self.country.bbox)}})
        return [item for item in _list(reply, "results") if len(item.get("position") or []) == 2]

    def finalize(self, suggestion: dict[str, Any]) -> Address:
        reply = self.call("POST", "/eats/v1/persuggest/v1/finalsuggest", {
            "action": "finalize", "type": "a", "part": _text(suggestion.get("title")),
            "prev_log": suggestion.get("log", ""), "position": suggestion["position"],
            "state": {"current_mode": "eats", "bbox": list(self.country.bbox)}})
        found = _list(reply, "results")
        if not found or len(found[0].get("position") or []) != 2:
            raise EdaError("Yandex could not place this address on the map; try another spelling.")
        exact = found[0]
        if str(exact.get("country_code") or "").lower() != self.country.code:
            raise EdaError("This address is in another country than the one chosen in activate.")
        longitude, latitude = exact["position"]
        text = str(exact.get("text") or _text(exact.get("title")))
        site = {"id": None, "lat": latitude, "lon": longitude, "titleText": _text(exact.get("title")), "full": text,
                "short": exact.get("short_text") or text, "building": None, "plot": None,
                **{key: exact.get(key) for key in ("city", "street", "house", "country", "uri", "log")}}
        return Address(text, latitude, longitude, site)

    def saved_addresses(self) -> list[Address]:
        """The addresses of the person's account; ``SignedOut`` before they sign in."""
        return read_addresses(self.call("GET", "/api/v3/user/addresses"))

    def order_address(self, order: str) -> Address | None:
        """Where an earlier order went, if the service says it in a form that can be read."""
        try:
            return read_order_address(self.call("POST", "/eats/v1/addresses/v2/get-order-address-details", {"order_nr": order}))
        except SignedOut:
            raise
        except EdaError:
            return None  # a convenience: the saved addresses remain

    def sign_in_url(self, back: str = "") -> str:
        back = back or f"https://{self.country.host}/"
        return f"https://{self.country.passport}/auth?" + urlencode(
            {"origin": self.country.host, "retpath": back, "backpath": back})

    def keep_address(self, address: Address) -> None:
        """Make the site itself deliver to ``address``, so its checkout opens with it."""
        self._driver.evaluate(self._tab, _KEEP_ADDRESS % json.dumps(address.site))
        # The running page would write its old address back.
        self._load()

    # --- restaurants and dishes ------------------------------------------

    def search(self, text: str, address: Address) -> list[dict[str, Any]]:
        reply = self.call("POST", "/eats/v1/full-text-search/v1/search", {"text": text, "location": _point(address)})
        blocks = [block for block in _list(reply, "blocks") if block.get("type") == "places"]
        return [place for block in blocks for place in _list(block, "payload")]

    def nearby(self, address: Address) -> list[dict[str, Any]]:
        reply = self.call("POST", "/eats/v1/layout-constructor/v1/layout", {"location": _point(address)})
        lists = _list(reply.get("data") or {}, "places_v2_lists")
        return [place for block in lists if "CLOSED" not in str(block.get("template_name"))
                for place in _list(block.get("payload") or {}, "places")]

    def place(self, slug: str, address: Address) -> Place:
        query = urlencode({**_point(address), "shippingType": "delivery"})
        reply = self.call("GET", f"/api/v2/catalog/{quote(slug, safe='')}?{query}")
        return read_place((reply.get("payload") or {}).get("foundPlace") or {}, slug)

    def menu(self, slug: str, address: Address) -> list[Dish]:
        query = urlencode({**_point(address), "autoTranslate": "false"})
        return read_menu(self.call("GET", f"/api/v2/menu/retrieve/{quote(slug, safe='')}?{query}"))

    # --- cart ------------------------------------------------------------

    def cart(self, place: Place, address: Address) -> Cart:
        return read_cart(self.call("GET", f"/api/v1/cart?{_cart_query(place, address)}"), self.country.host)

    def add(self, place: Place, address: Address, dish: str, quantity: int, options: list[dict[str, Any]]) -> None:
        item: dict[str, Any] = {"item_id": dish, "quantity": quantity}
        if options:
            item["item_options"] = options
        self.call("POST", f"/api/v1/cart/add_bulk?{_cart_query(place, address)}",
                  {"items": [item], "place_slug": place.slug, "place_business": place.business}, repeatable=False)

    def remove(self, place: Place, address: Address, line: str) -> None:
        self.call("DELETE", f"/api/v1/cart/{quote(line, safe='')}?{_cart_query(place, address)}")

    # --- orders ----------------------------------------------------------

    def orders(self) -> list[dict[str, str]]:
        """The person's latest orders, newest first; ``SignedOut`` before they sign in."""
        return read_orders(self.call("POST", "/eats/v1/orders-info/v1/orders", {"goods_items_limit": 5}))

    def checkout_url(self, place: Place, signed_in: bool) -> str:
        checkout = f"https://{self.country.host}/checkout?" + urlencode({"placeSlug": place.slug})
        if signed_in:
            return checkout
        # The site sends a signed-out visitor of its checkout to the main page, so the sign-in comes first.
        return self.sign_in_url(checkout + "&auth_from=cart")


_CAPTCHA = ("Yandex asks to confirm that a person is there. Ask the person to pass the check in the Yandex Eda tab of the "
            "order window, then repeat the call.")


def _point(address: Address) -> dict[str, float]:
    return {"latitude": address.latitude, "longitude": address.longitude}


def _cart_query(place: Place, address: Address) -> str:
    # Without soft_multi, placeSlug and the device id the dish lands in a cart the site does not show.
    return urlencode({"soft_multi": "true", "placeSlug": place.slug, "shippingType": "delivery", "screen": "menu",
                      **_point(address)})


def _list(data: Any, key: str) -> list[dict[str, Any]]:
    value = data.get(key) if isinstance(data, dict) else None
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("text") or value.get("value") or ""
    return " ".join(str(value or "").split())


def _message(data: dict[str, Any]) -> str:
    error = data.get("error")
    nested = error.get("message") if isinstance(error, dict) else error
    return _text(data.get("message") or data.get("err") or nested or data.get("code") or "no reason given")[:300]


def money(value: Any) -> Decimal:
    try:
        return Decimal(str(value if value is not None else 0))
    except InvalidOperation:
        return Decimal(0)


def _coordinates(item: dict[str, Any]) -> tuple[float, float] | None:
    """(latitude, longitude) in any of the forms the service writes them."""
    for place in (item, item.get("location"), item.get("position"), item.get("geo_point"), item.get("coordinates")):
        if isinstance(place, list) and len(place) == 2:
            place = {"lon": place[0], "lat": place[1]}
        if isinstance(place, dict):
            pair = (place.get("latitude", place.get("lat")), place.get("longitude", place.get("lon")))
            try:
                return float(pair[0]), float(pair[1])
            except (TypeError, ValueError):
                continue
    return None


def _address(item: dict[str, Any]) -> Address | None:
    point = _coordinates(item)
    text = _text(item.get("full_text") or item.get("full") or item.get("text") or item.get("short_text") or item.get("title"))
    if point is None or not text:
        return None
    # With its id the site loads the flat, the entrance and the comment the person saved with the address.
    site = {"id": item.get("id"), "lat": point[0], "lon": point[1], "full": text,
            "short": _text(item.get("short_text") or item.get("title")) or text, "titleText": _text(item.get("title")) or text,
            **{key: item.get(key) for key in ("city", "street", "house", "building", "plot", "country", "uri", "entrance", "floor",
                                              "office", "doorcode", "comment")}}
    return Address(text, point[0], point[1], site)


def read_addresses(reply: Any) -> list[Address]:
    items = reply if isinstance(reply, list) else _list(reply, "addresses") or _list(reply, "items")
    return [address for item in items if isinstance(item, dict) and (address := _address(item)) is not None]


def read_order_address(reply: Any) -> Address | None:
    """The first address anywhere in the reply: its exact nesting is the site's own business."""
    if isinstance(reply, dict):
        return _address(reply) or next((found for value in reply.values() if (found := read_order_address(value))), None)
    if isinstance(reply, list):
        return next((found for value in reply if (found := read_order_address(value))), None)
    return None


def read_place(found: dict[str, Any], slug: str) -> Place:
    place = found.get("place") or {}
    where = found.get("locationParams") or {}
    times = where.get("deliveryTime") or {}
    brand = place.get("brand") or {}
    if not place:
        raise EdaError(f"There is no restaurant {slug!r}; take its id from search.")
    return Place(
        slug=str(place.get("slug") or slug), name=_text(place.get("name")), brand=str(brand.get("slug") or ""),
        business=str(place.get("business") or brand.get("business") or "restaurant"), rating=_text(place.get("rating")),
        minutes=f"{times['min']}–{times['max']}" if times.get("min") and times.get("max") else "",
        delivers=bool(where.get("availableByLocation", where.get("available"))),
        open_now=bool(where.get("availableNow", where.get("available"))),
        terms=_text(place.get("deliveryConditions")), other_branch=str(where.get("availableSlug") or ""))


def read_menu(reply: dict[str, Any]) -> list[Dish]:
    dishes: dict[str, Dish] = {}
    for section in _list(reply.get("payload") or {}, "categories"):
        promo = section.get("dynamicId") == "promo"
        for item in _list(section, "items"):
            dish = _dish(item, _text(section.get("name")))
            # The offers section repeats dishes of the real sections.
            if dish.id not in dishes or not promo:
                dishes[dish.id] = dish
    return list(dishes.values())


def _dish(item: dict[str, Any], section: str) -> Dish:
    full = money(item.get("decimalPrice") or item.get("price"))
    promo = item.get("decimalPromoPrice") or item.get("promoPrice")
    return Dish(
        id=str(item.get("id")), name=_text(item.get("name")), section=section, price=money(promo) if promo else full,
        full_price=full, weight=_text(item.get("weight")), description=_text(item.get("description")),
        available=bool(item.get("available", True)), groups=tuple(_group(group) for group in _list(item, "optionsGroups")))


def _group(group: dict[str, Any]) -> OptionGroup:
    options = tuple(Option(str(option.get("id")), _text(option.get("name")),
                           money(option.get("decimalPrice") or option.get("price")), int(option.get("multiplier") or 1))
                    for option in _list(group, "options"))
    required = bool(group.get("required"))
    least = int(group.get("minSelected") or (1 if required else 0))
    most = int(group.get("maxSelected") or sum(option.repeat for option in options))
    return OptionGroup(str(group.get("id")), _text(group.get("name")), required, least, most, options)


def read_cart(reply: dict[str, Any], host: str) -> Cart:
    data = reply.get("cart") if isinstance(reply.get("cart"), dict) else reply
    lines = tuple(_line(item, host) for item in _list(data, "items"))
    total = money(data.get("decimal_total"))
    # The subtotal is the dishes at their full price plus the packaging, which has no exact field of its own.
    dishes = sum((line.full_price * line.quantity for line in lines), Decimal(0))
    packaging = max(money(data.get("decimal_subtotal")) - dishes, Decimal(0))
    delivery = money(data.get("decimal_delivery_fee"))
    service = money((data.get("expenses_holding") or {}).get("holding_amount"))
    known = sum((line.price * line.quantity for line in lines), Decimal(0)) + packaging + delivery + service
    fees = [("packaging", packaging), ("delivery", delivery), ("service", service), ("other", total - known)]
    times = data.get("delivery_time") or {}
    place = data.get("place") or {}
    problems = tuple(_text(item.get("text") or item.get("message") or item.get("type"))
                     for item in _list(data.get("requirements") or {}, "violated_constraints"))
    return Cart(
        place=str(data.get("place_slug") or place.get("slug") or ""), place_name=_text(place.get("name")),
        currency=str((((data.get("country") or {}).get("currency")) or {}).get("code") or ""), lines=lines,
        # Delivery is named even when free: the person looks for it.
        fees=tuple((name, amount) for name, amount in fees if amount or name == "delivery"), total=total,
        minutes=f"{times['min']}–{times['max']}" if times.get("min") and times.get("max") else "", problems=problems)


def _line(item: dict[str, Any], host: str) -> CartLine:
    full = money(item.get("decimal_price") or item.get("price"))
    chosen = [option for group in _list(item, "item_options") for option in _list(group, "group_options")]
    picture = str(((item.get("place_menu_item") or {}).get("picture") or {}).get("uri") or "")
    return CartLine(
        id=str(item.get("id")), dish=str(item.get("item_id")), name=_text(item.get("name")),
        options=tuple(_text(option.get("name")) for option in chosen),
        option_ids=frozenset(str(option.get("id")) for option in chosen), quantity=int(item.get("quantity") or 1),
        price=money(item["decimal_promo_price"]) if item.get("decimal_promo_price") else full, full_price=full,
        picture=f"https://{host}{picture.replace('{w}', '300').replace('{h}', '300')}" if picture.startswith("/images/") else "")


def read_orders(reply: dict[str, Any]) -> list[dict[str, str]]:
    orders = []
    for order in _list(reply, "orders"):
        general = (order.get("widgets") or {}).get("general") or {}
        row = {"restaurant": _text(general.get("name")), "date": _text(general.get("date")),
               "total": _text(general.get("cost_value")), "status": _text(general.get("status"))}
        row["id"] = str(order.get("order_nr") or order.get("id") or f"{row['restaurant']} {row['date']}")
        orders.append(row)
    return orders
