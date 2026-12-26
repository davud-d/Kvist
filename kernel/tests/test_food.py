# -*- coding: utf-8 -*-
"""The food order against a stand-in for the site: no browser, no network."""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from kernel.food import eda as eda_module
from kernel.food import link_dialog, signin, site, window
from kernel.food import order as order_module
from kernel.food.eda import Address, Eda, EdaError, SignedOut, read_cart, read_menu, read_place
from kernel.food.order import FoodClient, FoodOrder, choose_options

HOME = Address("Tashkent, Amir Temur Avenue, 107", 41.34, 69.28)
MENU = {"payload": {"categories": [
    {"name": "Offers", "dynamicId": "promo", "items": [{"id": 1, "name": "Лаваш", "price": 37000}]},
    {"name": "Лаваш", "items": [
        {"id": 1, "name": "Лаваш", "decimalPrice": "37000", "description": "Курица, чипсы", "descriptions": [{"title": "Ингредиенты", "text": "курица, лаваш"}], "optionsGroups": [
            {"id": 7, "name": "Extra", "maxSelected": 9, "options": [{"id": 71, "name": "Сыр", "decimalPrice": "3000"}]}]},
        {"id": 2, "name": "Зелёный салат", "decimalPrice": "20000", "decimalPromoPrice": "15000"},
        {"id": 3, "name": "Сет", "decimalPrice": "60000", "optionsGroups": [
            {"id": 8, "name": "Drink", "required": True, "minSelected": 1, "maxSelected": 1,
             "options": [{"id": 81, "name": "Чай"}, {"id": 82, "name": "Кола"}]}]}]},
    {"name": "Соусы", "items": [{"id": 4, "name": "Чесночный соус", "decimalPrice": "5000"}]}]}}


def place(slug="lavash", delivers=True):
    return read_place({"place": {"slug": slug, "name": "Lavash", "business": "restaurant", "brand": {"slug": "lavash"}},
                       "locationParams": {"availableByLocation": delivers, "availableNow": True, "availableSlug": "lavash_near",
                                          "deliveryTime": {"min": 25, "max": 35}}}, slug)


class FakeEda:
    """The site's behaviour the order depends on: fees that fall with the size, options that split lines."""

    def __init__(self, country, _language):
        self.country, self.signed_in, self.placed, self.lines = country, False, [], {}
        self.saved, self.ordered_to = [], None

    def close(self):
        pass

    def forget_sign_in(self):
        self.signed_in = False

    def saved_addresses(self):
        return self.saved

    def order_address(self, _order):
        return self.ordered_to

    def suggest(self, text):
        return [{"title": {"text": "Чуй, 155 (устаревший)"}, "position": [1, 1]}, {"title": {"text": text}, "position": [69.28, 41.34]}]

    def finalize(self, suggestion):
        return Address(suggestion["title"]["text"], suggestion["position"][1], suggestion["position"][0])

    def place(self, slug, address):
        return place(slug, delivers=slug != "far" and address.text != "Самарканд")

    def menu(self, _slug, _address):
        return read_menu(MENU)

    def add(self, _place, _address, dish, quantity, options):
        self.lines[f"line-{len(self.lines)}-{dish}"] = (dish, quantity, options)

    def change(self, _place, _address, line, quantity, options):
        self.lines[line] = (self.lines[line][0], quantity, options)

    def remove(self, _place, _address, line):
        del self.lines[line]

    def cart(self, _place, _address):
        prices = {"1": 37000, "2": 20000, "3": 60000, "4": 5000}
        items = [{"id": line, "item_id": int(dish), "name": f"dish {dish}", "quantity": quantity,
                  "decimal_price": str(prices[dish] + 3000 * sum(group["group_options"].count("71") for group in options)),
                  "item_options": [{"group_id": group["group_id"], "group_options": [
                      {"id": int(option), "name": f"option {option}"} for option in group["group_options"]]} for group in options]}
                 for line, (dish, quantity, options) in self.lines.items()]
        dishes = sum(int(item["decimal_price"]) * item["quantity"] for item in items)
        delivery, service = (0, 4990) if dishes >= 50000 else (7000, 12990)
        return read_cart({"place_slug": "lavash", "items": items, "decimal_subtotal": str(dishes + 1000),
                          "decimal_delivery_fee": str(delivery), "expenses_holding": {"holding_amount": service},
                          "decimal_total": str(dishes + 1000 + delivery + service),
                          "country": {"currency": {"code": "UZS"}}, "delivery_time": {"min": 25, "max": 35}}, "eda.yandex.uz")

    def orders(self):
        if not self.signed_in:
            raise SignedOut("not signed in")
        return self.placed

    def checkout_url(self, _place, address):
        return f"https://eda.yandex.uz/checkout?lat={address.latitude}"


class Browser:
    """The person's browser: the tabs Kvist opened there."""

    def __init__(self):
        self.opened, self.closed = [], []

    def open(self, url):
        self.opened.append(url)
        browser = self
        driver = SimpleNamespace(close=lambda: None, activate=lambda tab: browser.opened.append(f"front {tab}"),
                                 tabs=lambda: [SimpleNamespace(id="t1")] if "t1" not in browser.closed else [],
                                 close_tab=browser.closed.append)
        return signin.Tab(driver, "t1", own_window=False)


@pytest.fixture
def food(monkeypatch, tmp_path):
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(order_module, "Eda", FakeEda)
    monkeypatch.setattr(order_module, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(order_module, "_local_country", lambda: "")
    browser = Browser()
    monkeypatch.setattr(signin, "open_in_person_browser", browser.open)
    monkeypatch.setattr(signin, "open_tab", browser.open)
    monkeypatch.setattr(signin, "sign_in", lambda *_args: pytest.fail("no sign-in was expected"))
    woken = []
    order = FoodOrder(lambda: "ru", lambda: True, lambda: woken.append(True), SimpleNamespace())
    order.woken, order.browser = woken, browser
    order._guest = True  # the tests of the sign-in turn it off
    yield order
    order.close()


class Control:
    def __init__(self):
        self.states, self.stop = [], False

    def awaiting_input(self, waiting):
        self.states.append(waiting)

    def interrupted(self):
        return self.stop


def post(food, name, **body):
    host = food._page.url.split("/", 3)
    request = urllib.request.Request(food._page.url + name, json.dumps(body).encode(), {"Origin": "/".join(host[:3])})
    with urllib.request.urlopen(request, timeout=5) as reply:
        return json.load(reply)


def activate(food, **arguments):
    return food.call("activate", {"language": "ru", **arguments})


@pytest.mark.parametrize("reply", [
    [{"id": 5, "full_text": "Чуй 419", "location": {"latitude": 42.8, "longitude": 74.6}, "entrance": "2"}],
    {"addresses": [{"id": 5, "text": "Чуй 419", "position": [74.6, 42.8], "entrance": "2"}, {"text": "no point"}]}])
def test_saved_addresses_are_read_in_the_forms_the_service_uses(reply):
    [address] = eda_module.read_addresses(reply)
    assert (address.text, address.latitude, address.longitude) == ("Чуй 419", 42.8, 74.6)
    assert address.site["id"] == 5 and address.site["entrance"] == "2"


def test_an_orders_address_is_found_wherever_it_lies_and_missing_is_no_error():
    found = eda_module.read_order_address({"order": {"delivery": [{"address": {"full_text": "Чуй 1", "location": {"lat": 1, "lon": 2}}}]}})
    assert found.text == "Чуй 1" and found.latitude == 1.0
    assert eda_module.read_order_address({"order": {"sum": 5}, "x": []}) is None


SAVED = [Address("Чуй 419, кв 5", 42.8762, 74.6145, {"id": 11}), Address("Манаса 40", 42.86, 74.59, {"id": 12})]


def until(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "it did not happen"
        time.sleep(0.01)


def test_the_first_time_signs_in_and_takes_the_last_orders_address(food, monkeypatch):
    def sign_in(eda, *_args):
        eda.signed_in, eda.saved, eda.ordered_to = True, SAVED[::-1], Address("Чуй проспект, 419", 42.87621, 74.61453)
        eda.placed = [{"id": "7", "restaurant": "Faiza", "date": "", "total": "", "status": "Delivered"}]
        return True

    food._guest = False
    monkeypatch.setattr(signin, "sign_in", sign_in)
    text = activate(food, country="kg")

    assert "signed in" in text and "Delivery address: Чуй 419, кв 5" in text and "last order" in text and "1. Манаса 40" in text
    assert food._address.site == {"id": 11}, "the saved address brings its flat along"
    monkeypatch.setattr(signin, "sign_in", lambda *_args: pytest.fail("asked twice"))
    activate(food)


def test_a_sign_in_that_yandex_ended_is_asked_for_again(food, monkeypatch):
    activate(food, country="kg")
    asked = []
    food._guest = False
    food._eda.signed_in = True

    def ended():
        raise SignedOut("ended")

    monkeypatch.setattr(food._eda, "orders", ended)
    monkeypatch.setattr(signin, "sign_in", lambda *_args: asked.append(1))
    activate(food)
    assert asked == [1]


def test_the_country_and_the_address_are_remembered_for_the_next_kvist(food):
    fill(food)
    again = FoodOrder(lambda: "ru", lambda: True, lambda: None, SimpleNamespace())
    again._guest = True
    try:
        text = activate(again)
        assert again._eda.country.code == "uz" and "Delivery address: Amir Temur 107" in text
    finally:
        again.close()


def test_forgetting_deletes_the_sign_in_and_the_addresses(food, tmp_path):
    fill(food)
    kept = tmp_path / "config" / "plugins" / "data" / "food"
    (kept / "session-eda.yandex.uz.json").write_text("{}")
    food.call("forget_sign_in", {})
    assert not list(kept.iterdir())


def test_the_time_zone_answers_for_the_country(food, monkeypatch):
    assert "ask the person" in activate(food)
    monkeypatch.undo()
    monkeypatch.setenv("TZ", ":Asia/Bishkek")
    assert order_module._local_country() == "kg"
    for zone, country in (("Asia/Tashkent", "uz"), ("Europe/Moscow", "ru"), ("Asia/Vladivostok", "ru"), ("Asia/Almaty", "kz"),
                          ("Europe/Minsk", "by"), ("Asia/Yerevan", "am")):
        monkeypatch.setenv("TZ", zone)
        assert order_module._local_country() == country
    monkeypatch.setenv("TZ", "Europe/Paris")
    assert order_module._local_country() == ""


def test_another_address_can_be_chosen_on_the_order_page(food):
    fill(food)
    food._saved = SAVED
    ask(food)
    before = state(food)
    assert before["saved"] == ["Чуй 419, кв 5", "Манаса 40"]

    assert post(food, "address", round=before["round"], source="saved", index=1) == {"refused": ""}
    after = state(food)
    assert after["address"] == "Манаса 40" and after["phase"] == "confirm" and after["round"] > before["round"]

    assert post(food, "suggest", round=0, words="Навои 1")["found"][1].startswith("Навои 1")
    assert post(food, "address", round=after["round"], source="found", index=1) == {"refused": ""}
    post(food, "wrong", round=state(food)["round"])
    assert "It went to Навои 1" in notice(food)


def test_an_address_the_restaurant_does_not_serve_changes_nothing(food):
    fill(food)
    food._saved = [Address("Самарканд", 39.65, 66.96)]
    ask(food)
    shown = state(food)

    assert post(food, "address", round=shown["round"], source="saved", index=0) == {"refused": "no_delivery"}
    assert state(food)["address"] == shown["address"]
    assert post(food, "wrong", round=shown["round"]) == {"refused": ""}


def fill(food, **cart):
    activate(food, country="uz", address="Amir Temur 107")
    food.call("check_address", {"choose": 2})
    food.call("enter_restaurant", {"restaurant": "lavash"})
    return food.call("change_cart", cart or {"dish": "1", "quantity": 1})


def ask(food):
    food.call("check_address", {})
    return food.call("request_confirmation", {})


def state(food):
    with urllib.request.urlopen(food._page.url + "state", timeout=5) as reply:
        return json.load(reply)


def notice(food):
    deadline = time.monotonic() + 5
    while not food.has_notice():
        assert time.monotonic() < deadline, "no notice came"
        time.sleep(0.01)
    return food.take_notices()


def test_the_total_counts_every_fee_and_is_what_the_budget_is_compared_with(food):
    text = fill(food, dish="1", quantity=1, budget=50000)

    assert "packaging: 1 000" in text and "delivery: 7 000" in text and "service: 12 990" in text
    assert "TOTAL to pay: 57 990" in text and "OVER by 7 990" in text


def test_quantity_replaces_and_zero_removes(food):
    fill(food, dish="1", quantity=2, options=["71"])
    text = food.call("change_cart", {"dish": "1", "quantity": 1, "options": ["71"]})
    assert "1 × 40 000 = 40 000" in text and text.count("[1]") == 1

    food.call("change_cart", {"dish": "1", "quantity": 1})
    assert len(food._cart.lines) == 2, "another choice of options is another line"
    assert "empty" in food.call("change_cart", {"dish": "1", "quantity": 0})


def test_a_required_choice_is_asked_for_not_guessed():
    dish = next(dish for dish in read_menu(MENU) if dish.id == "3")

    with pytest.raises(EdaError, match="choose 1 in \"Drink\""):
        choose_options(dish, [])
    assert choose_options(dish, ["82"]) == [{"group_id": "8", "group_options": ["82"]}]
    with pytest.raises(EdaError, match="no option 99"):
        choose_options(dish, ["99"])


def test_dish_search_goes_by_letters_and_keeps_to_the_section(food):
    fill(food)

    assert "Зелёный салат | 15 000 (was 20 000)" in food.call("find_dish", {"text": "зелен"})
    assert "[71] Сыр +3 000" in food.call("find_dish", {"text": "чипсы"}), "the description is searched too"
    assert "No dish here" in food.call("find_dish", {"text": "пицца"})
    assert food.call("list_dishes", {"section": "лаваш"}).count("\n") == 3, "an offer repeats no dish"


def test_confirmation_needs_a_checked_address_and_a_full_cart(food):
    fill(food)
    with pytest.raises(EdaError, match="check_address"):
        food.call("request_confirmation", {})
    food.call("check_address", {"choose": 1})
    food.call("change_cart", {"dish": "1", "quantity": 0})
    with pytest.raises(EdaError, match="empty"):
        food.call("request_confirmation", {})


def test_a_restaurant_that_does_not_deliver_there_names_its_near_branch(food):
    fill(food)
    with pytest.raises(EdaError, match="lavash_near"):
        food.call("enter_restaurant", {"restaurant": "far"})


def test_something_wrong_wakes_the_agent_to_ask(food):
    fill(food)
    assert "Do not say it is ordered" in ask(food)
    shown = state(food)
    assert shown["phase"] == "confirm" and shown["total"] == "57990" and shown["lines"][0]["contents"] == "курица, лаваш"
    assert food.browser.opened == [food._page.url]

    assert post(food, "wrong", round=shown["round"]) == {"refused": ""}
    told = notice(food)
    assert "something is wrong" in told and "Ask them" in told and food.woken
    assert state(food)["phase"] == "wrong"
    post(food, "close", round=0)
    assert food.browser.closed == ["t1"], "the page's tab is closed for the person"


def test_paying_reports_only_an_order_that_appeared(food):
    fill(food)
    site = food._eda
    site.signed_in, old = True, {"id": "old", "restaurant": "Old", "date": "", "total": "", "status": "Delivered"}
    site.placed = [old]
    ask(food)
    post(food, "pay", round=state(food)["round"])
    until(lambda: food.browser.opened[-1].startswith("https://eda.yandex.uz/checkout"))
    time.sleep(0.1)
    assert not food.has_notice(), "going to the payment page is not an order"
    assert state(food)["phase"] == "paying"

    site.placed = [{"id": "new", "restaurant": "Lavash", "date": "", "total": "57990", "status": "Accepted"}, old]
    told = notice(food)
    assert "placed the order" in told and "Accepted" in told and "Old" not in told
    assert state(food)["phase"] == "ordered"


def test_a_guest_signs_in_before_the_payment_and_keeps_the_dishes(food, monkeypatch):
    fill(food, dish="1", quantity=2, options=["71"])
    ask(food)

    def sign_in(eda, *_args):
        eda.signed_in, eda.lines = True, {}  # the account's own cart is empty
        return True

    monkeypatch.setattr(signin, "sign_in", sign_in)
    post(food, "pay", round=state(food)["round"])
    until(lambda: "checkout" in food.browser.opened[-1])
    assert list(food._eda.lines.values()) == [("1", 2, [{"group_id": "7", "group_options": ["71"]}])]


def test_a_sign_in_given_up_at_the_payment_is_reported(food, monkeypatch):
    fill(food)
    ask(food)

    def sign_in(*_args):
        raise EdaError("The person cancelled the sign-in.")

    monkeypatch.setattr(signin, "sign_in", sign_in)
    post(food, "pay", round=state(food)["round"])
    assert "Nothing was ordered" in notice(food) and state(food)["phase"] == "failed"


def test_the_person_changes_the_order_on_the_page(food):
    fill(food)
    ask(food)
    shown = state(food)
    line = shown["lines"][0]["id"]
    assert post(food, "quantity", round=shown["round"], line=line, quantity=2) == {"refused": ""}
    after = state(food)
    assert after["lines"][0]["quantity"] == 2 and after["total"] == str(74000 + 1000 + 4990)
    assert post(food, "pay", round=shown["round"]) == {"refused": "late"}, "the click was made on the old total"

    offers = {offer["name"]: offer for offer in after["offers"]}
    assert offers["Сыр"]["to"] == "dish 1" and not offers["Сыр"]["on"]
    post(food, "offer", round=after["round"], offer=offers["Сыр"]["id"])
    post(food, "offer", round=state(food)["round"], offer=offers["Чесночный соус"]["id"])
    chosen = {offer["name"]: offer["on"] for offer in state(food)["offers"]}
    assert chosen == {"Сыр": True, "Чесночный соус": True}
    post(food, "offer", round=state(food)["round"], offer=offers["Сыр"]["id"])
    assert {offer["name"]: offer["on"] for offer in state(food)["offers"]}["Сыр"] is False

    post(food, "wrong", round=state(food)["round"])
    told = notice(food)
    assert "had changed the order" in told and "2 × 37 000" in told and "dish 4" in told


def test_the_last_dish_is_not_taken_out_on_the_page(food):
    fill(food)
    ask(food)
    shown = state(food)
    assert post(food, "quantity", round=shown["round"], line=shown["lines"][0]["id"], quantity=0) == {"refused": "last"}
    assert state(food)["round"] == shown["round"]


def test_a_changed_cart_takes_the_shown_order_back(food):
    fill(food)
    ask(food)
    shown = state(food)
    food.call("change_cart", {"dish": "1", "quantity": 2})

    assert post(food, "pay", round=shown["round"]) == {"refused": "late"}
    assert state(food)["phase"] == "changing"
    ask(food)
    assert food.browser.opened == [food._page.url, "front t1"], "the same tab comes to the front"
    assert not food.has_notice()


def test_the_page_answers_nobody_else(food):
    fill(food)
    ask(food)
    body = json.dumps({"round": state(food)["round"]}).encode()
    root = "/".join(food._page.url.split("/")[:3])
    for url, headers, code in ((food._page.url + "pay", {"Origin": "https://evil.example"}, 403), (food._page.url + "pay", {}, 403),
                               (food._page.url + "delete", {"Origin": root}, 400), (root + "/state", None, 404),
                               (food._page.url + "../order.py", None, 404)):
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(urllib.request.Request(url, body if headers is not None else None, headers or {}), timeout=5)
        assert refused.value.code == code


def test_the_page_brings_all_its_files_and_allows_no_inline_code(food):
    fill(food)
    ask(food)
    with urllib.request.urlopen(food._page.url, timeout=5) as reply:
        html, policy = reply.read().decode(), reply.headers["Content-Security-Policy"]
    assert "unsafe-inline" not in policy and "<style" not in html and "onclick" not in html
    for name in ("style.css", "app.js", "texts.js", "GolosText.woff2", "SofiaSansCondensed-Black.woff2"):
        with urllib.request.urlopen(food._page.url + name, timeout=5) as reply:
            assert reply.read()


def shown_from_a_thread(food):
    """request_confirmation as an interface without wake-ups runs it: the call itself waits."""
    food._can_wake = lambda: False
    fill(food)
    food.call("check_address", {})
    control, result = Control(), []
    worker = threading.Thread(target=lambda: result.append(FoodClient(food).call_tool("request_confirmation", {}, control)))
    worker.start()
    until(lambda: food._page and state(food)["phase"] == "confirm")
    return control, worker, result


def test_without_wakeups_the_call_itself_waits_for_the_person(food):
    control, worker, result = shown_from_a_thread(food)
    assert worker.is_alive() and control.states == [True]

    post(food, "wrong", round=state(food)["round"])
    worker.join(5)
    assert "something is wrong" in result[0]["content"][0]["text"] and control.states == [True, False]
    assert not food.has_notice(), "told once"


def test_a_stop_ends_the_wait_and_the_page_takes_no_answer(food):
    control, worker, result = shown_from_a_thread(food)
    round_ = state(food)["round"]
    control.stop = True
    worker.join(5)

    assert "stopped the task" in result[0]["content"][0]["text"]
    assert post(food, "pay", round=round_) == {"refused": "late"}


def test_a_bad_call_is_an_error_for_the_model_not_a_crash(food):
    client = FoodClient(food)
    for name, arguments in (("pay", {}), ("activate", {"country": "fr", "language": "ru"}), ("search", {"text": "плов"})):
        assert client.call_tool(name, arguments, Control())["isError"]


def test_every_tool_has_a_name_for_the_person():
    assert set(order_module.VIEWS) == {tool["name"] for tool in order_module.TOOLS}


def test_every_country_is_known_everywhere_it_must_be():
    from pathlib import Path

    from kernel.food import page

    kernel = Path(page.__file__).parents[1]
    bridge = (kernel / "browser_mcp/firefox/bridge.js").read_text(encoding="utf-8")
    hosts = bridge.split("COOKIE_HOSTS = new Set([")[1].split("])")[0]
    skill = (kernel / "skills_bundled/food/SKILL.md").read_text(encoding="utf-8")
    for country in eda_module.COUNTRIES.values():
        assert f'"{country.host}"' in hosts and f"https://{country.host} " in page._POLICY
        assert f"(`{country.code}`)" in skill and country.code in order_module._ZONES
    assert hosts.count('"') == 2 * len(eda_module.COUNTRIES), "the bridge gives the cookies of no other site"


def test_a_rounded_service_fee_is_made_exact_by_the_total():
    cart = read_cart({"items": [{"id": 1, "item_id": 1, "name": "A", "price": 25}], "decimal_subtotal": "25", "decimal_total": "26.5",
                      "expenses_holding": {"holding_amount": 2}}, "eda.yandex.by")

    assert dict(cart.fees) == {"delivery": 0, "service": Decimal("1.5")}


def test_the_real_total_stands_when_a_fee_has_no_name():
    cart = read_cart({"items": [{"id": 1, "item_id": 1, "name": "A", "price": 100, "decimal_promo_price": "90"}],
                      "decimal_subtotal": "100", "decimal_total": "120.50"}, "eda.yandex.kg")

    assert dict(cart.fees) == {"delivery": 0, "other": Decimal("30.50")} and cart.total == Decimal("120.50")


@pytest.fixture
def web(monkeypatch, tmp_path):
    """The delivery site behind a transport of its own; ``sent`` is what reached it."""
    import httpx

    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    web = SimpleNamespace(sent=[], answer=lambda _request: httpx.Response(200, text="{}"))

    def reach(request):
        web.sent.append(request)
        return web.answer(request)

    real = httpx.Client
    monkeypatch.setattr(site.httpx, "Client", lambda **options: real(transport=httpx.MockTransport(reach), **options))
    return web


@pytest.mark.parametrize(("status", "text", "error", "said"), [
    (401, "{}", SignedOut, "not signed in"), (200, "<html>SmartCaptcha</html>", EdaError, "that a person is there"),
    (400, '{"message": "Closed"}', EdaError, "Closed"), (502, "<html>", EdaError, "502")])
def test_what_the_site_refuses_is_said_plainly(web, status, text, error, said):
    import httpx

    web.answer = lambda _request: httpx.Response(status, text=text)
    with pytest.raises(error, match=said):
        Eda(eda_module.COUNTRIES["kg"], "ru").orders()


def test_a_lost_answer_repeats_a_question_but_never_an_addition(web):
    import httpx

    def lost(_request):
        if len(web.sent) == 1:
            raise httpx.ReadTimeout("late")
        return httpx.Response(200, text='{"orders": []}')

    web.answer = lost
    eda = Eda(eda_module.COUNTRIES["kg"], "ru")
    assert eda.orders() == [] and len(web.sent) == 2
    web.sent.clear()
    with pytest.raises(EdaError, match="look at the cart"):
        eda.add(place(), HOME, "1", 1, [])
    assert len(web.sent) == 1, "a dish sent twice would be paid for twice"


COOKIES = [{"name": "Session_id", "value": "SECRET", "domain": ".yandex.kg", "path": "/"},
           {"name": "eda_web", "value": "%7B%22app%22%3A%7B%22xDeviceId%22%3A%22dev-1%22%7D%7D", "domain": "eda.yandex.kg", "path": "/"},
           {"name": "foreign", "value": "x", "domain": ".example.com", "path": "/"}]


def test_the_sign_in_is_kept_privately_and_sent_to_the_site_alone(web, tmp_path):
    import httpx

    web.answer = lambda _request: httpx.Response(200, text='{"orders": []}')
    eda = Eda(eda_module.COUNTRIES["kg"], "ru")
    assert eda.take_sign_in(COOKIES) and eda.signed_in
    sent = web.sent[-1]
    assert sent.url.host == "eda.yandex.kg" and sent.url.scheme == "https"
    assert "Session_id=SECRET" in sent.headers["cookie"] and "foreign" not in sent.headers["cookie"]
    assert sent.headers["x-device-id"] == "dev-1", "the browser and Kvist see one cart"

    [kept] = (tmp_path / "config" / "plugins" / "data" / "food").glob("session-*.json")
    if os.name == "posix":
        assert kept.stat().st_mode & 0o077 == 0
    again = Eda(eda_module.COUNTRIES["kg"], "ru")
    again.orders()
    assert again.signed_in and "Session_id=SECRET" in web.sent[-1].headers["cookie"]
    Eda(eda_module.COUNTRIES["uz"], "ru").search("плов", HOME)
    assert "SECRET" not in str(web.sent[-1].headers.raw), "the other country's site is another host"
    again.forget_sign_in()
    assert not kept.exists()


def test_a_sign_in_the_site_does_not_accept_is_not_kept(web, tmp_path):
    import httpx

    web.answer = lambda _request: httpx.Response(401, text="{}")
    assert Eda(eda_module.COUNTRIES["kg"], "ru").take_sign_in(COOKIES) is False
    assert not list((tmp_path / "config").rglob("session-*.json"))


class Asked:
    """An interface with the waiting dialog: ``answers`` are what the person presses."""

    def __init__(self, *answers):
        self.answers, self.titles, self.closed = list(answers), [], threading.Event()

    def ask_with_link(self, title, link, options):
        self.titles.append(title)
        self.link, self.options = link, options
        if self.answers:
            return self.answers.pop(0)
        self.closed.clear()
        self.closed.wait(5)
        return None

    def close_link(self):
        self.closed.set()


def signing_in(monkeypatch, ui, cookies, accepted=True, **options):
    tab = SimpleNamespace(cookies=lambda _host: cookies.pop(0) if len(cookies) > 1 else cookies[0], close=lambda: closed.append(1))
    closed = []
    monkeypatch.setattr(signin, "open_tab", lambda url: tab)
    monkeypatch.setattr(signin, "open_bridge", lambda: None)
    eda = SimpleNamespace(sign_in_url=lambda: "https://passport.yandex.kg/auth", country=eda_module.COUNTRIES["kg"],
                          take_sign_in=lambda _cookies: accepted)
    try:
        return signin.sign_in(eda, ui, "ru", lambda: False, lambda _seconds: time.sleep(0.01), **options)
    finally:
        assert closed == [1], "the sign-in tab is closed however it ends"


def test_the_wait_for_the_sign_in_ends_by_itself_and_closes_its_dialog(monkeypatch):
    ui = Asked()
    assert signing_in(monkeypatch, ui, [[], COOKIES[:1], COOKIES]) is True
    assert ui.closed.is_set() and "Нажмите C" in ui.titles[0] and ui.link == "https://passport.yandex.kg/auth"
    assert ui.options[0]["key"] == "c" and [option["value"] for option in ui.options] == ["copy", "guest"]


def test_the_link_is_copied_and_the_dialog_stays(monkeypatch):
    copied = []
    monkeypatch.setattr(link_dialog, "copy_text", lambda text: copied.append(text) or True)
    ui = Asked("copy", "guest")
    assert signing_in(monkeypatch, ui, [[]]) is False
    assert copied == ["https://passport.yandex.kg/auth"] and "скопирована" in ui.titles[1]


def test_a_closed_dialog_cancels_the_sign_in(monkeypatch):
    with pytest.raises(EdaError, match="stopped before"):
        signing_in(monkeypatch, Asked(None), [[]])


def test_an_interface_without_the_dialog_shows_the_link(monkeypatch):
    said = []
    ui = SimpleNamespace(print_narration=said.append)
    assert signing_in(monkeypatch, ui, [COOKIES]) is True
    assert "https://passport.yandex.kg/auth" in said[0]


def test_an_old_bridge_is_waited_for_until_the_browser_is_restarted(monkeypatch):
    def refuse(_host):
        raise signin.DriverError("cookies: no method cookies")

    old = SimpleNamespace(product="Waterfox 140.6.0", cookies=refuse, close=lambda: None)
    new = SimpleNamespace(product="Waterfox 140.6.0", cookies=lambda _host: [], close=lambda: None)
    running = [old, old, None, None]  # restarting: for a while there is no browser at all
    ui = Asked()
    opened = []
    tab = SimpleNamespace(cookies=lambda _host: COOKIES, close=lambda: None)
    monkeypatch.setattr(signin, "open_bridge", lambda: running.pop(0) if running else new)
    monkeypatch.setattr(signin, "open_tab", lambda url: opened.append(url) or tab)
    eda = SimpleNamespace(sign_in_url=lambda: "https://passport.yandex.kg/auth", country=eda_module.COUNTRIES["kg"],
                          take_sign_in=lambda _cookies: True)
    assert signin.sign_in(eda, ui, "ru", lambda: False, lambda _seconds: time.sleep(0.01)) is True
    assert "Закройте Waterfox" in ui.titles[0] and len(opened) == 1 and not running


@pytest.mark.parametrize(("platform", "variables", "installed", "chromium"), [
    ("win32", ("PROGRAMFILES(X86)",), "Microsoft/Edge/Application/msedge.exe", True),
    ("win32", ("PROGRAMFILES",), "Mozilla Firefox/firefox.exe", False),
    ("darwin", (), "Applications/Google Chrome.app/Contents/MacOS/Google Chrome", True),
    ("darwin", (), "Applications/Firefox.app/Contents/MacOS/firefox", False)])
def test_installed_browsers_are_found_on_windows_and_macos(monkeypatch, tmp_path, platform, variables, installed, chromium):
    monkeypatch.delenv(window.OVERRIDE, raising=False)
    for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        monkeypatch.delenv(name, raising=False)
    for name in variables:
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(window.sys, "platform", platform)
    monkeypatch.setattr(window.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(window, "host_program", lambda _name: None)
    monkeypatch.setattr(window, "_default_browser", lambda: "")
    if platform == "darwin":
        monkeypatch.setattr(window, "_mac_places", lambda real=window._mac_places: [
            place for place in real() if str(place.path).startswith(str(tmp_path))])
    program = tmp_path / installed
    program.parent.mkdir(parents=True)
    program.touch()

    assert window.find_browser() == window.Browser(program, chromium)


@pytest.mark.parametrize(("platform", "name", "chromium", "folder"), [
    ("freebsd15", "chrome", True, None), ("netbsd10", "firefox", False, None),
    ("openbsd7", "chrome", True, ".config/chromium/kvist-food"), ("openbsd7", "firefox", False, ".mozilla/kvist-food")])
def test_the_bsds_use_their_package_and_its_allowed_folder(monkeypatch, tmp_path, platform, name, chromium, folder):
    monkeypatch.delenv(window.OVERRIDE, raising=False)
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(window.sys, "platform", platform)
    monkeypatch.setattr(window.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(window, "host_program", lambda asked: f"/usr/local/bin/{name}" if asked == name else None)

    browser = window.find_browser()

    assert browser == window.Browser(Path(f"/usr/local/bin/{name}"), chromium)
    profile = window.profile_dir(browser)
    assert profile.is_dir()
    assert profile == tmp_path / folder if folder else profile.is_relative_to(tmp_path / "config")


def test_the_usual_browser_is_taken_before_the_others(monkeypatch):
    monkeypatch.delenv(window.OVERRIDE, raising=False)
    monkeypatch.setattr(window.sys, "platform", "linux")
    installed = {"google-chrome-stable": "/usr/bin/google-chrome-stable", "waterfox": "/opt/waterfox/waterfox"}
    monkeypatch.setattr(window, "host_program", lambda name: installed.get(name, "/usr/bin/xdg-settings" if name == "xdg-settings" else None))
    monkeypatch.setattr(window.subprocess, "run", lambda *_args, **_options: SimpleNamespace(stdout="userapp-Waterfox-0SH6J3.desktop\n"))
    assert window.find_browser() == window.Browser(Path("/opt/waterfox/waterfox"), False)
    monkeypatch.setattr(window.subprocess, "run", lambda *_args, **_options: SimpleNamespace(stdout="org.gnome.Epiphany.desktop\n"))
    assert window.find_browser().chromium, "an unknown usual browser changes nothing"


def test_no_browser_and_no_desktop_are_explained(monkeypatch, tmp_path):
    monkeypatch.setattr(window, "find_browser", lambda: None)
    with pytest.raises(window.WindowError, match="Chrome, Edge"):
        window.open_window("http://127.0.0.1/")
    monkeypatch.setattr(window, "find_browser", lambda: window.Browser(tmp_path / "chrome", True))
    monkeypatch.setattr(window.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    with pytest.raises(window.WindowError, match="graphical desktop"):
        window.open_window("http://127.0.0.1/")


@pytest.fixture
def agent(tmp_path, monkeypatch, agent_factory):
    from kernel.plugins.bundled import sync_bundled
    from kernel.plugins.skills import SkillManager

    monkeypatch.delenv("KVIST_CLOUD_WORKSPACE", raising=False)
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    agent = agent_factory(interactive=True)
    agent.skills = SkillManager(agent)
    assert not sync_bundled(agent.skills.registry)
    agent._run_id = "food"
    agent._state.response_language = "ru"
    yield agent
    agent.skills.finish_task("test_end")


def test_the_skill_brings_the_tools_and_asks_once(agent, monkeypatch):
    questions = []
    monkeypatch.setattr(agent._ui._ui, "confirm", lambda title, *_: questions.append(title) or True, raising=False)

    attached = agent.skills.attach("food")
    names = {tool["name"] for tool in attached["tools"]}
    assert "mcp__food_order__request_confirmation" in names and len(names) == len(order_module.TOOLS)
    assert agent.skills.call("mcp:food_order", "search", {"text": "плов"}, "c1")["ok"] is False, "activate comes first"
    shown = agent.skills.resolve("mcp__food_order__search").view({"text": "плов"})
    assert shown["name"]["ru"] == "Поиск еды" and shown["target"] == "плов" and shown["skill"]["ru"] == "Заказ еды"
    agent.skills.finish_task("completed")
    agent.skills.attach("food")

    assert questions == ["Разрешить Kvist заказывать еду?"]


def test_a_refusal_opens_nothing_and_the_cloud_asks_with_its_window(agent, monkeypatch):
    from kernel.plugins.skills import SkillUseError

    monkeypatch.setattr(agent._ui._ui, "confirm", lambda *_: False, raising=False)
    with pytest.raises(SkillUseError):
        agent.skills.attach("food")
    assert agent.food is None
    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    assert agent.skills.attach("food")["tools"], "the sign-in window beside the chat is the question there"


def test_the_answer_is_news_that_wakes_the_agent(agent):
    from kernel.agent.agent_runtime import _collect_food_note

    agent.food = SimpleNamespace(has_notice=lambda: True, take_notices=lambda: "Food order:\n- declined", drop=lambda: None,
                                 close=lambda: None)
    assert agent.has_background_news()
    _collect_food_note(agent)
    assert "declined" in agent._state.job_note


def test_the_command_is_the_cores_own_everywhere(monkeypatch):
    from kernel.main import STDIO_COMMANDS
    from kernel.protocol.core_manifest import build_manifest

    def offered():
        return {entry["name"]: entry.get("via") for entry in build_manifest(commands=tuple(STDIO_COMMANDS))["slash_commands"]}

    monkeypatch.delenv("KVIST_CLOUD_WORKSPACE", raising=False)
    assert offered()["food"] == "core" and "wildberries" not in offered(), "a shop's sign-in opens with the first cart"
    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    assert offered()["food"] == offered()["wildberries"] == "core"


@pytest.fixture
def command(agent, monkeypatch):
    """/food in an agent whose model must never be asked; ``asked`` are the questions, ``answers`` the choices."""
    command = SimpleNamespace(asked=[], answers=[], told=[], allow=True)
    monkeypatch.setattr(agent, "_run_turn", lambda *_args, **_options: pytest.fail("the model was asked"))
    monkeypatch.setattr(agent, "confirm_action", lambda *_: pytest.fail("the classifier was asked"))
    monkeypatch.setattr(order_module, "Eda", FakeEda)
    monkeypatch.setattr(order_module, "_local_country", lambda: "kg")

    def confirm(title, *_):
        command.asked.append(title)
        return command.allow

    def choose(title, options, *_):
        if options[0]["value"] == "ok":
            command.told.append(title)
            return "ok"
        command.asked.append(title)
        return command.answers.pop(0)

    def sign_in(eda, _ui, language, *_rest):
        command.asked.append(f"sign-in {language}")
        eda.signed_in, eda.saved = True, SAVED
        return True

    monkeypatch.setattr(agent._ui._ui, "confirm", confirm, raising=False)
    monkeypatch.setattr(agent._ui._ui, "choose_option", choose, raising=False)
    monkeypatch.setattr(signin, "sign_in", sign_in)
    command.type = lambda words="": agent.skills.sign_in_for_food(words)
    command.agent = agent
    return command


def test_the_command_signs_in_and_is_done(command):
    said = command.type()
    assert command.asked == ["Разрешить Kvist заказывать еду?", "sign-in ru"]
    assert command.told == [said], "the outcome stays on the screen until it is read"
    assert said.startswith("Готово, вход сохранён.") and "Адрес доставки: Чуй 419, кв 5." in said
    assert not command.agent.skills.mcp_attached, "the tools come with the order, not with the sign-in"

    command.asked.clear()
    command.answers = ["keep"]
    assert command.type().startswith("Готово") and command.asked == ["Вход в Яндекс уже сохранён"]
    command.answers = ["forget"]
    assert "удалены" in command.type()
    assert command.agent.food._eda.signed_in is False


def test_the_permission_is_the_persons_even_in_auto_mode(command, monkeypatch):
    monkeypatch.setattr(type(command.agent), "auto_approval", property(lambda _agent: True))
    command.allow = False
    assert command.type() == "Хорошо, ничего не сохраняю. Если передумаете, введите /food снова."
    assert command.asked == ["Разрешить Kvist заказывать еду?"]


def test_the_command_asks_for_a_country_it_cannot_tell(command, monkeypatch):
    monkeypatch.setattr(order_module, "_local_country", lambda: "")
    command.answers = ["uz"]
    assert "Done" in command.type("please")
    assert "Where do you order food?" in command.asked and command.agent.food._eda.country.code == "uz"


def test_the_command_moves_to_another_country(command):
    command.type()
    command.asked.clear()
    command.answers = ["country", "kz"]
    assert command.type().startswith("Готово") and command.agent.food._eda.country.code == "kz"
    assert command.asked == ["Вход в Яндекс уже сохранён", "Где вы заказываете еду?", "sign-in ru"]
    assert order_module._remembered()["country"] == "kz"


def test_a_cancelled_or_postponed_sign_in_is_said_plainly(command, monkeypatch):
    monkeypatch.setattr(signin, "sign_in", lambda *_args: False)
    assert "пока без входа" in command.type()

    def cancelled(*_args):
        raise signin.NotSignedIn("for the model", "Вход отменён.", "Cancelled.")

    monkeypatch.setattr(signin, "sign_in", cancelled)
    assert command.type() == "Вход отменён."


COLA = {"id": 0, "uid": "d9e0-cola", "name": "Напиток Coca-Cola 2 л", "available": True, "decimalPrice": "176.00",
        "decimalPromoPrice": "158.00", "optionGroups": [], "weight": "2 л"}


def test_a_shop_is_searched_not_read_whole(food, monkeypatch):
    asked = []
    shop = replace(place("aziya"), business="shop", name="Азия")
    monkeypatch.setattr(FakeEda, "place", lambda *_args: shop)
    monkeypatch.setattr(FakeEda, "menu", lambda *_args: pytest.fail("a shop has no menu"))
    monkeypatch.setattr(FakeEda, "shop_sections", lambda *_args: {"Вода и напитки": 12881}, raising=False)
    goods = [eda_module._dish(COLA, "")]
    monkeypatch.setattr(FakeEda, "shop_search", lambda _self, slug, text, _address: asked.append((slug, text)) or goods, raising=False)
    monkeypatch.setattr(FakeEda, "shop_section", lambda _self, _slug, section, _address: asked.append(section) or goods, raising=False)
    activate(food, country="kg", address="Чуй")
    food.call("check_address", {"choose": 2})

    assert "A shop" in food.call("enter_restaurant", {"restaurant": "aziya"})
    assert "d9e0-cola | Напиток Coca-Cola 2 л | 158 (was 176) | 2 л" in food.call("find_dish", {"text": "кола"})
    assert "Coca-Cola" in food.call("list_dishes", {"section": "напитки"})
    assert asked == [("aziya", "кола"), 12881]
    with pytest.raises(EdaError, match="Вода и напитки"):
        food.call("list_dishes", {})
    food._put(food._eda, shop, food._address, "d9e0-cola", 1, None)
    assert [line[0] for line in food._eda.lines.values()] == ["d9e0-cola"]


def test_a_shops_line_in_the_cart_is_known_by_its_long_id():
    cart = read_cart({"items": [{"id": 5, "item_id": 0, "item_uid": "d9e0-cola", "name": "Cola", "decimal_price": "176", "place_menu_item": {
        "picture": {"uri": "https://avatars.mds.yandex.net/get-eda/1/2/{w}x{h}"}}}], "decimal_total": "176"}, "eda.yandex.kg")
    assert cart.lines[0].dish == "d9e0-cola" and cart.lines[0].picture == "https://avatars.mds.yandex.net/get-eda/1/2/300x300"
    assert eda_module._picture("https://elsewhere.example/x.png", "eda.yandex.kg") == ""


def test_a_browser_still_starting_is_waited_for(monkeypatch):
    tries = []

    def new_tab():
        tries.append(1)
        if len(tries) < 3:
            raise signin.DriverError("new_tab: gBrowser is undefined")
        return "t1"

    driver = SimpleNamespace(new_tab=new_tab, navigate=lambda *_args: None, activate=lambda _tab: None, close=lambda: None)
    monkeypatch.setattr(signin, "open_bridge", lambda: driver)
    monkeypatch.setattr(signin.time, "sleep", lambda _seconds: None)
    assert signin.open_in_person_browser("https://example.org").id == "t1" and len(tries) == 3


def test_yandexs_own_grocery_is_left_out(web):
    import httpx

    places = [{"slug": "a", "business": "restaurant"}, {"slug": "b", "business": "shop"}, {"slug": "c", "business": "yango_tech_grocery"}]
    web.answer = lambda _request: httpx.Response(200, json={"blocks": [{"type": "places", "payload": places}]})
    found = Eda(eda_module.COUNTRIES["kg"], "ru").search("кола", HOME)
    assert [place["slug"] for place in found] == ["a", "b"]


# --- Kvist Cloud: the window and the page beside the chat --------------------


class Window:
    """kernel/food/cloud_window.py without a browser: ``person`` is what they do, asked at each look."""

    def __init__(self, person=lambda window: None):
        self.opened, self.purpose, self.expected, self.closed, self.given_up, self.jar, self.given = [], "", "", False, False, [], []
        self.person = person
        self.where = "eda.yandex.uz/orders/new"  # Yandex leads there once the order is taken

    def front(self):
        return "page"

    def evaluate(self, _tab, _expression):
        return self.where

    def navigate(self, _tab, url):
        self.opened.append(url)

    def show(self, purpose, expected=""):
        self.purpose, self.expected = purpose, expected

    def cookies(self, _host):
        self.person(self)
        return self.jar

    def set_cookies(self, cookies):
        self.given = cookies

    def close(self):
        self.closed = True


@pytest.fixture
def cloud(food, monkeypatch):
    """The food order in Kvist Cloud. ``windows`` are those that opened, ``pages`` the order page's comings and goings."""
    pytest.importorskip("fcntl", reason="cloud machines run Linux; the window's module needs fcntl")
    from kernel.food import cloud_window

    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    monkeypatch.setattr(order_module, "AFTER_CLOSING_SECONDS", 0.2)
    monkeypatch.setattr(order_module, "LOOK_SECONDS", 0.05)
    cloud = SimpleNamespace(windows=[], pages=[], asked=[], person=lambda _window: None)
    monkeypatch.setattr(cloud_window, "food_window", lambda _shape, _ui, _language: cloud.windows.append(Window(cloud.person)) or cloud.windows[-1])
    food._ui = SimpleNamespace(print_order_page=cloud.pages.append, person_is_asked=cloud.asked.append)
    FakeEda.sign_in_cookies = lambda _self: COOKIES
    yield cloud
    del FakeEda.sign_in_cookies


def test_in_the_cloud_the_window_closes_when_the_person_is_in(cloud):
    taken = []
    eda = SimpleNamespace(country=eda_module.COUNTRIES["kg"], sign_in_url=lambda: "https://passport.yandex.kg/auth?origin=x",
                          take_sign_in=lambda cookies: taken.append(cookies) or True)

    def person(window):
        window.jar = COOKIES

    cloud.person = person
    # The real one: the fixture ``food`` forbids it.
    import kernel.food.signin as real
    assert real._sign_in_beside_chat(eda, None, "ru", lambda: False, lambda _s: None, True)
    [window] = cloud.windows
    assert window.opened == ["https://passport.yandex.kg/auth?origin=x&language=ru"]
    assert (window.purpose, window.expected, window.closed, taken) == ("sign_in", "passport.yandex.kg", True, [COOKIES])


@pytest.mark.parametrize("may_skip", [True, False])
def test_closing_the_window_goes_on_without_the_sign_in_or_ends_it(cloud, may_skip):
    eda = SimpleNamespace(country=eda_module.COUNTRIES["kg"], sign_in_url=lambda: "https://passport.yandex.kg/auth?origin=x")

    def person(window):
        window.given_up = True

    cloud.person = person
    if may_skip:
        assert signin._sign_in_beside_chat(eda, None, "ru", lambda: False, lambda _s: None, True) is False
    else:
        with pytest.raises(signin.NotSignedIn) as refused:
            signin._sign_in_beside_chat(eda, None, "ru", lambda: False, lambda _s: None, False)
        assert "/food" not in refused.value.person["ru"], "nobody there has learned commands"
    assert cloud.windows[0].closed


def test_the_order_and_its_payment_stay_beside_the_chat(cloud, food):
    fill(food)
    food.call("check_address", {})
    food._eda.signed_in = True
    client, control, result = FoodClient(food), Control(), []
    turn = threading.Thread(target=lambda: result.append(client.call_tool("request_confirmation", {}, control)))
    turn.start()
    until(lambda: food._page is not None and cloud.pages == [food._page.url])
    assert not food.browser.opened, "a cloud machine has no browser of the person's"

    # Pay, change one's mind, pay again.
    post(food, "pay", round=state(food)["round"])
    until(lambda: cloud.windows and cloud.windows[-1].purpose == "pay")
    first = cloud.windows[-1]
    assert "checkout" in first.opened[-1] and first.given == COOKIES, "a profile that lost the sign-in gets the kept one"
    until(lambda: state(food)["phase"] == "paying")
    first.given_up = True
    until(lambda: state(food)["phase"] == "confirm")
    assert first.closed and turn.is_alive() and cloud.asked[-1] is True
    post(food, "pay", round=state(food)["round"])
    until(lambda: len(cloud.windows) == 2 and state(food)["phase"] == "paying")
    food._eda.placed = [{"id": "new", "restaurant": "Lavash", "date": "", "total": "57990", "status": "Accepted"}]
    turn.join(5)
    assert "placed the order" in result[0]["content"][0]["text"], "the turn itself waits: the core ends with its answer"
    assert cloud.windows[1].closed and state(food)["phase"] == "ordered"
    post(food, "close")
    assert cloud.pages[-1] == ""


PAID = {"id": "new", "restaurant": "Lavash", "date": "", "total": "57990", "status": "Accepted"}


def test_whoever_closes_the_window_right_after_paying_has_ordered(cloud, food, monkeypatch):
    monkeypatch.setattr(order_module, "AFTER_CLOSING_SECONDS", 5.0)
    fill(food)
    food.call("check_address", {})
    food._eda.signed_in = True
    food.call("request_confirmation", {})
    post(food, "pay", round=state(food)["round"])
    until(lambda: cloud.windows and state(food)["phase"] == "paying")
    cloud.windows[0].given_up = True
    until(lambda: cloud.windows[0].closed)
    assert state(food)["phase"] == "paying", "the button to pay is not back while the order may still appear"
    food._eda.placed = [PAID]
    assert "placed the order" in notice(food)


def paid_and_closed(cloud, food):
    """The payment was opened and closed, and no order was seen: the order is in front of the person again."""
    fill(food)
    food.call("check_address", {})
    food._eda.signed_in = True
    food._eda.placed = [{**PAID, "id": "yesterday"}]
    food.call("request_confirmation", {})
    post(food, "pay", round=state(food)["round"])
    until(lambda: cloud.windows and state(food)["phase"] == "paying")
    cloud.windows[0].given_up = True
    until(lambda: state(food)["phase"] == "confirm")


def test_an_order_that_appeared_late_is_found_by_itself(cloud, food):
    paid_and_closed(cloud, food)
    food._eda.placed = [PAID, {**PAID, "id": "yesterday"}]  # Yandex took longer than Kvist waited
    assert "placed the order" in notice(food) and state(food)["phase"] == "ordered"
    assert len(cloud.windows) == 1, "no second payment page"


def test_nothing_was_ordered_is_said_only_when_it_is_known(cloud, food, monkeypatch):
    paid_and_closed(cloud, food)

    def silent():
        raise EdaError("Yandex Eda did not answer")

    monkeypatch.setattr(food._eda, "orders", silent)
    post(food, "wrong", round=state(food)["round"])
    told = notice(food)
    assert "not known whether the person paid" in told and "Nothing was ordered" not in told
    assert state(food)["phase"] == "unknown"


def test_the_next_kvist_knows_of_a_payment_whose_end_was_not_seen(cloud, food):
    paid_and_closed(cloud, food)
    post(food, "wrong", round=state(food)["round"])
    assert "Nothing was ordered" in notice(food), "the account was asked and had no order"
    # A cloud machine starts a new Kvist for the next message; the order is there by now.
    again = FoodOrder(lambda: "ru", lambda: True, lambda: None, food._ui)
    again._eda, again._address, again._place, again._menu, again._checked = food._eda, food._address, food._place, food._menu, food._checked
    food._eda.placed = [PAID, {**PAID, "id": "yesterday"}]
    with pytest.raises(EdaError, match="did go through.*Lavash"):
        again.call("request_confirmation", {})
    again.call("request_confirmation", {})  # another order, if they want one
    again.drop()


def test_a_paid_cart_that_is_empty_is_not_offered_again(cloud, food, monkeypatch):
    fill(food)
    food.call("check_address", {})
    food._eda.signed_in = True
    food.call("request_confirmation", {})
    post(food, "pay", round=state(food)["round"])
    until(lambda: cloud.windows and state(food)["phase"] == "paying")
    food._eda.lines = {}
    cloud.windows[0].given_up = True
    assert "empty now, as it is after a payment" in notice(food) and state(food)["phase"] == "unknown"


def test_the_window_stays_while_the_bank_asks_for_its_code(cloud, food):
    fill(food)
    food.call("check_address", {})
    food._eda.signed_in = True
    food.call("request_confirmation", {})
    post(food, "pay", round=state(food)["round"])
    until(lambda: cloud.windows and state(food)["phase"] == "paying")
    [window] = cloud.windows
    window.where = "3ds.bank.example/confirm"
    food._eda.placed = [PAID]  # listed before it is paid
    time.sleep(0.15)
    assert not window.closed and state(food)["phase"] == "paying"
    window.where = "eda.yandex.uz/orders/new"
    assert "placed the order" in notice(food) and window.closed


def test_a_window_that_cannot_open_is_said_and_not_taken_for_a_refusal(cloud, food, monkeypatch):
    fill(food)
    food.call("check_address", {})

    def sign_in(*_args):
        raise signin.NotSignedIn("The sign-in window did not open: busy", "", "")

    monkeypatch.setattr(signin, "sign_in", sign_in)
    food.call("request_confirmation", {})
    post(food, "pay", round=state(food)["round"])
    assert "did not open: busy" in notice(food) and state(food)["phase"] == "failed"


def test_another_account_does_not_get_the_old_window_profile(cloud, food, tmp_path, monkeypatch):
    from kernel.plugins.paths import make_private_data_dir

    activate(food, country="kg")
    profile = make_private_data_dir("food", "window")
    seen = []
    food._guest = False
    monkeypatch.setattr(signin, "sign_in", lambda *_args: seen.append(profile.exists()) or False)
    activate(food, sign_in_again=True)
    assert seen == [False]


def test_a_closed_sign_in_at_the_payment_leaves_the_order_there(cloud, food, monkeypatch):
    fill(food)
    food.call("check_address", {})

    def sign_in(*_args):
        raise signin._stopped()

    monkeypatch.setattr(signin, "sign_in", sign_in)
    food.call("request_confirmation", {})
    before = state(food)["round"]
    post(food, "pay", round=before)
    until(lambda: state(food)["phase"] == "confirm" and state(food)["round"] > before)


def test_the_cloud_command_asks_nothing_it_need_not(command, monkeypatch, tmp_path):
    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    said = command.type("ru")
    assert command.asked == ["sign-in ru"] and not command.told, "no permission dialog before the window and none after it"
    assert said.startswith("Яндекс Еда подключена.") and "Чуй 419, кв 5" in said and "/food" not in said
    connected = tmp_path / "config" / "plugins" / "data" / "connected.json"
    assert json.loads(connected.read_text()) == {"eda": "kg"}
    assert command.type("en").startswith("Yandex Eda is connected.") and command.asked == ["sign-in ru"]
    command.agent.food.call("forget_sign_in", {})
    assert json.loads(connected.read_text()) == {}


def test_the_country_in_the_cloud_is_the_persons_not_the_machines(monkeypatch):
    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    monkeypatch.setenv("TZ", "Europe/Moscow")
    monkeypatch.setenv("KVIST_USER_TZ", "Asia/Bishkek")
    assert order_module._local_country() == "kg"
    monkeypatch.delenv("KVIST_USER_TZ")
    assert order_module._local_country() == ""


def test_a_sign_in_the_person_deleted_is_not_written_back(web, tmp_path):
    import httpx

    web.answer = lambda _request: httpx.Response(200, text='{"orders": []}', headers={"Set-Cookie": f"renewed={len(web.sent)}; Path=/"})
    eda = Eda(eda_module.COUNTRIES["kg"], "ru")
    assert eda.take_sign_in(COOKIES)
    [kept] = (tmp_path / "config" / "plugins" / "data" / "food").glob("session-*.json")
    kept.unlink()  # "Disconnect" on the cloud's settings page, while a task still runs
    eda.orders()
    assert not kept.exists()
