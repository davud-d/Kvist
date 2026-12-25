# -*- coding: utf-8 -*-
"""Yandex Eda through the requests its own site makes.

There is no public interface for ordering, so these may change without notice, and every reader here tolerates a missing
field. The sign-in and how the requests travel are ``site.Site``'s business.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote, urlencode

from kernel.food.site import Site, SiteError


class EdaError(Exception):
    """The service refused or changed; the message goes to the model."""


class SignedOut(EdaError):
    """Only a signed-in person can see this."""


class NotThere(EdaError):
    """The restaurant or the dish is not served: closed for the night, gone, or another address."""


@dataclass(frozen=True, slots=True)
class Country:
    code: str
    host: str
    passport: str
    bbox: tuple[float, float, float, float]  # west, south, east, north
    name_en: str
    name_ru: str


# The countries the site itself lists. Another one is a line here, its host in COOKIE_HOSTS of the browser bridge, its time
# zones in order.py and its currency in page_files/texts.js.
COUNTRIES = {country.code: country for country in (
    Country("ru", "eda.yandex.ru", "passport.yandex.ru", (19.6, 41.1, 180.0, 81.9), "Russia", "Россия"),
    Country("kz", "eda.yandex.kz", "passport.yandex.kz", (46.4, 40.5, 87.4, 55.5), "Kazakhstan", "Казахстан"),
    Country("by", "eda.yandex.by", "passport.yandex.by", (23.1, 51.2, 32.8, 56.2), "Belarus", "Беларусь"),
    Country("uz", "eda.yandex.uz", "passport.yandex.uz", (55.9, 37.1, 73.2, 45.6), "Uzbekistan", "Узбекистан"),
    Country("kg", "eda.yandex.kg", "passport.yandex.kg", (69.2, 39.1, 80.3, 43.3), "Kyrgyzstan", "Кыргызстан"),
    Country("am", "eats.yandex.com", "passport.yandex.com", (43.4, 38.8, 46.7, 41.4), "Armenia", "Армения"),
)}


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
    contents: str = ""  # what it is made of, only when the restaurant says so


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

    @property
    def is_shop(self) -> bool:
        return self.business != "restaurant"


@dataclass(frozen=True, slots=True)
class CartLine:
    id: str
    dish: str
    name: str
    options: tuple[str, ...]
    chosen: tuple[tuple[str, tuple[str, ...]], ...]  # group id, option ids
    quantity: int
    price: Decimal
    full_price: Decimal
    weight: str
    picture: str

    @property
    def option_ids(self) -> frozenset[str]:
        return frozenset(option for _group, options in self.chosen for option in options)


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


class Eda:
    """One country's service. Calls may come from two threads."""

    def __init__(self, country: Country, language: str) -> None:
        self.country = country
        self._site = Site(country.host, language)

    def call(self, method: str, path: str, body: Any = None, *, repeatable: bool = True) -> Any:
        """One request. A ``repeatable`` one is sent again when no answer came: whether the first arrived is not known."""
        try:
            status, text = self._site.request(method, path, body)
        except SiteError as error:
            if repeatable:
                return self.call(method, path, body, repeatable=False)
            raise EdaError(f"Yandex Eda did not answer ({error}). Check the internet connection; after a change of the cart "
                           "look at the cart first.") from None
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if status == 401:
            raise SignedOut("The person is not signed in to Yandex.")
        if not isinstance(data, (dict, list)):
            if "captcha" in text.lower():
                raise EdaError(_CAPTCHA)
            raise EdaError(f"Yandex Eda answered {status} without data.")
        if status == 404:
            raise NotThere("Yandex Eda has nothing under this id for this address now.")
        if status >= 400:
            raise EdaError(f"Yandex Eda refused ({status}): {_message(data) if isinstance(data, dict) else ''}")
        return data

    # --- sign-in ---------------------------------------------------------

    @property
    def signed_in(self) -> bool:
        return self._site.signed_in

    def take_sign_in(self, cookies: list[dict[str, Any]]) -> bool:
        """Use the sign-in of a browser; it is kept only when the service accepts it."""
        self._site.adopt(cookies)
        try:
            self.orders()
        except SignedOut:
            return False
        self._site.save()
        return True

    def forget_sign_in(self) -> None:
        self._site.forget()

    def sign_in_cookies(self) -> list[dict[str, Any]]:
        """The kept sign-in, for the window the person pays in; the model never gets it."""
        return self._site.cookies()

    def sign_in_url(self) -> str:
        home = f"https://{self.country.host}/"
        return f"https://{self.country.passport}/auth?" + urlencode({"origin": self.country.host, "retpath": home, "backpath": home})

    def close(self) -> None:
        self._site.close()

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

    # --- restaurants and dishes ------------------------------------------

    def search(self, text: str, address: Address) -> list[dict[str, Any]]:
        reply = self.call("POST", "/eats/v1/full-text-search/v1/search", {"text": text, "location": _point(address)})
        blocks = [block for block in _list(reply, "blocks") if block.get("type") == "places"]
        return [place for block in blocks for place in _list(block, "payload") if place.get("business", "restaurant") in _SERVED]

    def nearby(self, address: Address) -> list[dict[str, Any]]:
        reply = self.call("POST", "/eats/v1/layout-constructor/v1/layout", {"location": _point(address)})
        lists = _list(reply.get("data") or {}, "places_v2_lists")
        return [place for block in lists if "CLOSED" not in str(block.get("template_name"))
                for place in _list(block.get("payload") or {}, "places")]

    def shops(self, address: Address) -> list[dict[str, Any]]:
        """Shops are not in the list of places; the main page shows them in rows of their own."""
        reply = self.call("POST", "/eats/v1/layout-constructor/v1/layout", {"location": _point(address)})
        found: dict[str, dict[str, Any]] = {}
        for blocks in (reply.get("data") or {}).values():
            for block in blocks if isinstance(blocks, list) else []:
                payload = block.get("payload") if isinstance(block, dict) else None
                for place in _list(payload, "places"):
                    if (place.get("brand") or {}).get("business") == "shop":
                        found.setdefault(str(place.get("slug")), place)
        return list(found.values())

    def shop_sections(self, slug: str, address: Address) -> dict[str, int]:
        reply = self.call("POST", "/api/v2/menu/goods?auto_translate=false", {"slug": slug, "maxDepth": 0, **_point(address)})
        return {_text(section.get("name")): section["id"] for section in _list(reply.get("payload") or {}, "categories")
                if section.get("available", True) and isinstance(section.get("id"), int)}

    def shop_section(self, slug: str, section: int, address: Address) -> list[Dish]:
        reply = self.call("POST", "/api/v2/menu/goods/get-categories?auto_translate=false", {
            "slug": slug, "categories": [{"id": section, "min_items_count": 1, "max_items_count": 200}], **_point(address)})
        goods = [_dish(item, _text(part.get("name"))) for part in _list(reply, "categories") for item in _list(part, "items")]
        return list({dish.id: dish for dish in goods}.values())

    def shop_search(self, slug: str, text: str, address: Address) -> list[Dish]:
        reply = self.call("POST", "/api/v1/menu/search", {
            "place_slug": slug, "text": text, "location": {"lat": address.latitude, "lon": address.longitude}})
        products = [item for block in _list(reply, "blocks") for item in _list(block.get("payload") or {}, "products")]
        return list({dish.id: dish for dish in (_dish(item, "") for item in products)}.values())

    def place(self, slug: str, address: Address) -> Place:
        query = urlencode({**_point(address), "shippingType": "delivery"})
        try:
            reply = self.call("GET", f"/api/v2/catalog/{quote(slug, safe='')}?{query}")
        except NotThere:
            raise NotThere("This restaurant is not open for this address now. Search again and take one from the list.") from None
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

    def change(self, place: Place, address: Address, line: str, quantity: int, options: list[dict[str, Any]]) -> None:
        self.call("PUT", f"/api/v1/cart/{quote(line, safe='')}?{_cart_query(place, address)}",
                  {"quantity": quantity, "item_options": options})

    def remove(self, place: Place, address: Address, line: str) -> None:
        self.call("DELETE", f"/api/v1/cart/{quote(line, safe='')}?{_cart_query(place, address)}")

    # --- orders ----------------------------------------------------------

    def orders(self) -> list[dict[str, str]]:
        """The person's latest orders, newest first; ``SignedOut`` before they sign in."""
        return read_orders(self.call("POST", "/eats/v1/orders-info/v1/orders", {"goods_items_limit": 5}))

    def checkout_url(self, place: Place, address: Address) -> str:
        """The page where the person pays. The coordinates make it open with this address, not the last one used there."""
        return f"https://{self.country.host}/checkout?" + urlencode(
            {"placeSlug": place.slug, "lat": address.latitude, "lon": address.longitude})


_CAPTCHA = ("Yandex asks to confirm that a person is there. Ask the person to open Yandex Eda in their browser and pass the check, "
            "then call activate with sign_in_again.")


# Yandex's own grocery (Alma Go, Lavka) is in the same lists, but its goods come from another service.
_SERVED = frozenset({"restaurant", "shop"})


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


# The menu heads this part in the language asked for.
_CONTENTS_TITLES = frozenset({"состав", "ингредиенты", "ingredients", "composition", "курамы", "tarkibi"})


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
        id=str(item.get("id") or item.get("uid")), name=_text(item.get("name")), section=section, price=money(promo) if promo else full,
        full_price=full, weight=_text(item.get("weight")), description=_text(item.get("description")),
        available=bool(item.get("available", True)), groups=tuple(_group(group) for group in _list(item, "optionsGroups") or _list(item, "optionGroups")),
        contents=next((_text(part) for part in _list(item, "descriptions")
                       if _text(part.get("title")).casefold() in _CONTENTS_TITLES), ""))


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
    other = total - known
    if service and abs(other) < 1:
        service, other = service + other, Decimal(0)  # this one fee comes rounded to a whole number
    fees = [("packaging", packaging), ("delivery", delivery), ("service", service), ("other", other)]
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
    groups = _list(item, "item_options")
    picture = str(((item.get("place_menu_item") or {}).get("picture") or {}).get("uri") or "")
    return CartLine(
        id=str(item.get("id")), dish=str(item.get("item_id") or item.get("item_uid")), name=_text(item.get("name")),
        options=tuple(_text(option.get("name")) for group in groups for option in _list(group, "group_options")),
        chosen=tuple((str(group.get("group_id")), tuple(
            str(option.get("id")) for option in _list(group, "group_options") for _ in range(int(option.get("quantity") or 1))))
            for group in groups),
        quantity=int(item.get("quantity") or 1), weight=_text(item.get("weight")),
        price=money(item["decimal_promo_price"]) if item.get("decimal_promo_price") else full, full_price=full,
        picture=_picture(picture, host))


def _picture(address: str, host: str) -> str:
    """Dishes have a path on the site itself, goods of shops a full address on Yandex's picture host."""
    address = address.replace("{w}", "300").replace("{h}", "300")
    if address.startswith("/images/"):
        return f"https://{host}{address}"
    return address if address.startswith("https://avatars.mds.yandex.net/") else ""


def read_orders(reply: dict[str, Any]) -> list[dict[str, str]]:
    orders = []
    for order in _list(reply, "orders"):
        general = (order.get("widgets") or {}).get("general") or {}
        row = {"restaurant": _text(general.get("name")), "date": _text(general.get("date")),
               "total": _text(general.get("cost_value")), "status": _text(general.get("status"))}
        row["id"] = str(order.get("order_nr") or order.get("id") or f"{row['restaurant']} {row['date']}")
        orders.append(row)
    return orders
