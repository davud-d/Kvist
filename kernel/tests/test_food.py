# -*- coding: utf-8 -*-
"""The food order against a stand-in for the site: no browser, no network."""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from kernel.food import eda as eda_module
from kernel.food import order as order_module
from kernel.food import window
from kernel.food.eda import Address, Eda, EdaError, SignedOut, read_cart, read_menu, read_place
from kernel.food.order import FoodClient, FoodOrder, choose_options

HOME = Address("Tashkent, Amir Temur Avenue, 107", 41.34, 69.28)
MENU = {"payload": {"categories": [
    {"name": "Offers", "dynamicId": "promo", "items": [{"id": 1, "name": "Лаваш", "price": 37000}]},
    {"name": "Лаваш", "items": [
        {"id": 1, "name": "Лаваш", "decimalPrice": "37000", "description": "Курица, чипсы", "optionsGroups": [
            {"id": 7, "name": "Extra", "maxSelected": 9, "options": [{"id": 71, "name": "Сыр", "decimalPrice": "3000"}]}]},
        {"id": 2, "name": "Зелёный салат", "decimalPrice": "20000", "decimalPromoPrice": "15000"},
        {"id": 3, "name": "Сет", "decimalPrice": "60000", "optionsGroups": [
            {"id": 8, "name": "Drink", "required": True, "minSelected": 1, "maxSelected": 1,
             "options": [{"id": 81, "name": "Чай"}, {"id": 82, "name": "Кола"}]}]}]}]}}


def place(slug="lavash", delivers=True):
    return read_place({"place": {"slug": slug, "name": "Lavash", "business": "restaurant", "brand": {"slug": "lavash"}},
                       "locationParams": {"availableByLocation": delivers, "availableNow": True, "availableSlug": "lavash_near",
                                          "deliveryTime": {"min": 25, "max": 35}}}, slug)


class FakeEda:
    """The site's behaviour the order depends on: fees that fall with the size, options that split lines."""

    def __init__(self, _driver, country, _language):
        self.country, self.signed_in, self.placed, self.lines = country, False, [], {}
        self.saved, self.ordered_to = [], None

    def saved_addresses(self):
        return self.saved

    def order_address(self, _order):
        return self.ordered_to

    def sign_in_url(self):
        return "https://passport.yandex.uz/auth"

    def suggest(self, text):
        return [{"title": {"text": "Чуй, 155 (устаревший)"}, "position": [1, 1]}, {"title": {"text": text}, "position": [69.28, 41.34]}]

    def finalize(self, suggestion):
        return Address(suggestion["title"]["text"], suggestion["position"][1], suggestion["position"][0])

    def keep_address(self, address):
        self.kept = address

    def place(self, slug, _address):
        return place(slug, delivers=slug != "far" and _address.text != "Самарканд")

    def menu(self, _slug, _address):
        return read_menu(MENU)

    def add(self, _place, _address, dish, quantity, options):
        chosen = tuple(option for group in options for option in group["group_options"])
        self.lines[f"line-{dish}-{chosen}"] = (dish, quantity, chosen)

    def remove(self, _place, _address, line):
        del self.lines[line]

    def cart(self, _place, _address):
        prices = {"1": 37000, "2": 20000, "3": 60000}
        items = [{"id": line, "item_id": int(dish), "name": f"dish {dish}", "quantity": quantity,
                  "decimal_price": str(prices[dish] + 3000 * chosen.count("71")),
                  "item_options": [{"group_options": [{"id": int(option), "name": f"option {option}"} for option in chosen]}]}
                 for line, (dish, quantity, chosen) in self.lines.items()]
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

    def checkout_url(self, _place, signed_in):
        return "https://eda.yandex.uz/checkout" if signed_in else "https://passport.yandex.uz/auth"


class Control:
    def __init__(self):
        self.states, self.stop = [], False

    def awaiting_input(self, waiting):
        self.states.append(waiting)

    def interrupted(self):
        return self.stop


class FakeDriver:
    def __init__(self, url):
        self.open = [SimpleNamespace(id="page", url=url, title="")]
        self.closed = False

    def tabs(self):
        if self.closed:
            raise order_module.DriverError("closed")
        return self.open

    def activate(self, _tab):
        pass

    def close(self):
        pass


@pytest.fixture
def food(monkeypatch, tmp_path):
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(order_module, "open_window", FakeDriver)
    monkeypatch.setattr(order_module, "Eda", FakeEda)
    monkeypatch.setattr(order_module, "POLL_SECONDS", 0.01)
    woken = []
    order = FoodOrder(lambda: "ru", lambda: True, lambda: woken.append(True))
    order.woken = woken
    order._guest = True  # the tests of the sign-in turn it off
    yield order
    order.close()


def post(food, name, **body):
    host = food._page.url.rsplit("/", 1)[0]
    request = urllib.request.Request(f"{food._page.url}/{name}", json.dumps(body).encode(), {"Origin": host})
    with urllib.request.urlopen(request, timeout=5) as reply:
        return json.load(reply)


def until(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "it did not happen"
        time.sleep(0.01)


def activating(food, monkeypatch, **arguments):
    """activate on a thread of its own, waiting for the sign-in."""
    food._guest = False
    monkeypatch.setattr(order_module, "SIGN_IN_POLL_SECONDS", 0.01)
    control, result = Control(), []
    call = lambda: result.append(FoodClient(food).call_tool("activate", arguments, control)["content"][0]["text"])  # noqa: E731
    worker = threading.Thread(target=call)
    worker.start()
    until(lambda: food._page and state(food)["phase"] == "signin" or not worker.is_alive())
    return control, worker, result


SAVED = [Address("Чуй 419, кв 5", 42.8762, 74.6145, {"id": 11}), Address("Манаса 40", 42.86, 74.59, {"id": 12})]


def test_the_first_time_waits_for_the_sign_in_and_takes_the_last_orders_address(food, monkeypatch):
    _control, worker, result = activating(food, monkeypatch, country="kg")
    assert worker.is_alive() and state(food)["sign_in"].startswith("https://passport.")
    site = food._eda
    site.placed = [{"id": "7", "restaurant": "Faiza", "date": "", "total": "", "status": "Delivered"}]
    site.saved, site.ordered_to = SAVED[::-1], Address("Чуй проспект, 419", 42.87621, 74.61453)
    site.signed_in = True
    worker.join(5)

    assert "Delivery address: Чуй 419, кв 5" in result[0] and "last order" in result[0]
    assert "1. Манаса 40" in result[0]
    assert site.kept.site == {"id": 11}, "the saved address brings its flat along"


def test_the_country_and_the_address_are_remembered_for_the_next_kvist(food, monkeypatch):
    fill(food)
    again = FoodOrder(lambda: "ru", lambda: True, lambda: None)
    again._guest = True
    try:
        text = again.call("activate", {})
        assert again._eda.country.code == "uz" and "Delivery address: Amir Temur 107" in text
    finally:
        again.close()


def test_an_unknown_country_is_asked_for(food):
    with pytest.raises(EdaError, match="ask the person"):
        food.call("activate", {})


def test_the_person_may_go_on_without_signing_in(food, monkeypatch):
    _control, worker, result = activating(food, monkeypatch, country="kg")
    assert post(food, "answer", answer="guest") == {"counted": True}
    worker.join(5)
    assert "without signing in" in result[0] and state(food)["phase"] == "gathering"


def test_a_stop_ends_the_wait_for_the_sign_in(food, monkeypatch):
    control, worker, result = activating(food, monkeypatch, country="kg")
    control.stop = True
    worker.join(5)
    assert "stopped the task" in result[0]


def test_another_address_can_be_chosen_on_the_order_page(food):
    fill(food)
    food._saved = SAVED
    ask(food)
    before = state(food)
    assert before["saved"] == ["Чуй 419, кв 5", "Манаса 40"]

    assert post(food, "address", round=before["round"], source="saved", index=1) == {"refused": ""}
    after = state(food)
    assert after["address"] == "Манаса 40" and after["phase"] == "confirm" and after["round"] > before["round"]
    assert answer(food, round=before["round"], answer="pay") is False, "the total may have changed since that click"

    assert post(food, "suggest", words="Навои 1")["found"][1].startswith("Навои 1")
    assert post(food, "address", round=after["round"], source="found", index=1) == {"refused": ""}
    answer(food, round=state(food)["round"], answer="decline")
    assert "changed the address to Навои 1" in notice(food)


def test_an_address_the_restaurant_does_not_serve_changes_nothing(food):
    fill(food)
    food._saved = [Address("Самарканд", 39.65, 66.96)]
    ask(food)
    shown = state(food)

    assert post(food, "address", round=shown["round"], source="saved", index=0) == {"refused": "no_delivery"}
    assert state(food)["address"] == shown["address"]
    assert post(food, "address", round=shown["round"], source="saved", index=9) == {"refused": "late"}
    assert answer(food, round=shown["round"], answer="decline") is True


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


def fill(food, **cart):
    food.call("activate", {"country": "uz", "address": "Amir Temur 107"})
    food.call("check_address", {"choose": 2})
    food.call("enter_restaurant", {"restaurant": "lavash"})
    return food.call("change_cart", cart or {"dish": "1", "quantity": 1})


def ask(food):
    food.call("check_address", {})
    return food.call("request_confirmation", {})


def state(food):
    with urllib.request.urlopen(food._page.url + "/state", timeout=5) as reply:
        return json.load(reply)


def answer(food, origin=None, **body):
    host = food._page.url.rsplit("/", 1)[0]
    request = urllib.request.Request(food._page.url + "/answer", json.dumps(body).encode(), {"Origin": origin or host})
    with urllib.request.urlopen(request, timeout=5) as reply:
        return json.load(reply)["counted"]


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


def test_a_decline_wakes_with_the_persons_words(food):
    fill(food)
    text = ask(food)
    assert "Do not say it is ordered" in text
    shown = state(food)
    assert shown["phase"] == "confirm" and shown["total"] == "57990" and shown["signed_in"] is False

    assert answer(food, round=shown["round"], answer="decline", words="без лука") is True
    told = notice(food)
    assert "declined" in told and "без лука" in told and food.woken
    assert state(food)["phase"] == "declined"


def test_paying_reports_only_an_order_that_appeared(food):
    fill(food)
    site = food._eda
    site.signed_in, old = True, {"id": "old", "restaurant": "Old", "date": "", "total": "", "status": "Delivered"}
    site.placed = [old]
    ask(food)
    answer(food, round=state(food)["round"], answer="pay")
    time.sleep(0.1)
    assert not food.has_notice(), "going to the payment page is not an order"

    site.placed = [{"id": "new", "restaurant": "Lavash", "date": "", "total": "57990", "status": "Accepted"}, old]
    told = notice(food)
    assert "placed the order" in told and "Accepted" in told and "Old" not in told
    assert state(food)["phase"] == "ordered"


def test_orders_made_before_the_sign_in_are_not_taken_for_this_one(food):
    fill(food)
    ask(food)
    answer(food, round=state(food)["round"], answer="pay")
    food._eda.placed = [{"id": "old", "restaurant": "Old", "date": "", "total": "", "status": "Delivered"}]
    food._eda.signed_in = True
    time.sleep(0.1)
    assert not food.has_notice()


def test_a_closed_window_is_not_reported_as_an_order(food, monkeypatch):
    fill(food)
    ask(food)

    def gone():
        raise EdaError("no window")

    monkeypatch.setattr(food._eda, "orders", gone)
    food._driver.closed = True
    answer(food, round=state(food)["round"], answer="pay")
    assert "not known" in notice(food)


def test_a_changed_cart_takes_the_shown_order_back(food):
    fill(food)
    ask(food)
    shown = state(food)
    food.call("change_cart", {"dish": "1", "quantity": 2})

    assert answer(food, round=shown["round"], answer="pay") is False
    assert state(food)["phase"] == "gathering"
    assert not food.has_notice()


def test_the_page_answers_nobody_else(food):
    fill(food)
    ask(food)
    round_ = state(food)["round"]
    with pytest.raises(urllib.error.HTTPError) as refused:
        answer(food, origin="https://evil.example", round=round_, answer="pay")
    assert refused.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as unknown:
        urllib.request.urlopen(food._page.url.rsplit("/", 1)[0] + "/state", timeout=5)
    assert unknown.value.code == 404


def shown_from_a_thread(food):
    """request_confirmation as an interface without wake-ups runs it: the call itself waits."""
    food._can_wake = lambda: False
    fill(food)
    food.call("check_address", {})
    control, result = Control(), []
    worker = threading.Thread(target=lambda: result.append(FoodClient(food).call_tool("request_confirmation", {}, control)))
    worker.start()
    deadline = time.monotonic() + 5
    while state(food)["phase"] != "confirm":
        assert time.monotonic() < deadline
        time.sleep(0.01)
    return control, worker, result


def test_without_wakeups_the_call_itself_waits_for_the_person(food):
    control, worker, result = shown_from_a_thread(food)
    assert worker.is_alive() and control.states == [True]

    answer(food, round=state(food)["round"], answer="decline", words="без лука")
    worker.join(5)
    assert "без лука" in result[0]["content"][0]["text"] and control.states == [True, False]
    assert not food.has_notice(), "told once"


def test_a_stop_ends_the_wait_and_the_page_takes_no_answer(food):
    control, worker, result = shown_from_a_thread(food)
    round_ = state(food)["round"]
    control.stop = True
    worker.join(5)

    assert "stopped the task" in result[0]["content"][0]["text"]
    assert answer(food, round=round_, answer="pay") is False


def test_a_bad_call_is_an_error_for_the_model_not_a_crash(food):
    client = FoodClient(food)
    for name, arguments in (("pay", {}), ("activate", {"country": "ru"}), ("search", {"text": "плов"})):
        assert client.call_tool(name, arguments, Control())["isError"]


def test_every_tool_has_a_name_for_the_person():
    assert set(order_module.VIEWS) == {tool["name"] for tool in order_module.TOOLS}


def test_the_real_total_stands_when_a_fee_has_no_name():
    cart = read_cart({"items": [{"id": 1, "item_id": 1, "name": "A", "price": 100, "decimal_promo_price": "90"}],
                      "decimal_subtotal": "100", "decimal_total": "120.50"}, "eda.yandex.kg")

    assert dict(cart.fees) == {"delivery": 0, "other": Decimal("30.50")} and cart.total == Decimal("120.50")


class ScriptedDriver:
    def __init__(self, status, text):
        self.reply = json.dumps({"status": status, "text": text})

    def new_tab(self):
        return "tab"

    def navigate(self, _tab, _url):
        pass

    def evaluate(self, _tab, script, _timeout=15.0):
        if script == eda_module._READY:
            return json.dumps({"host": "eda.yandex.kg", "path": "/", "ready": True})
        return self.reply if "fetch(" in script else ""


@pytest.mark.parametrize(("status", "text", "error", "said"), [
    (401, "{}", SignedOut, "not signed in"), (200, "<html>SmartCaptcha</html>", EdaError, "that a person is there"),
    (400, '{"message": "Closed"}', EdaError, "Closed"), (502, "<html>", EdaError, "502")])
def test_what_the_site_refuses_is_said_plainly(status, text, error, said):
    site = Eda(ScriptedDriver(status, text), eda_module.COUNTRIES["kg"], "ru")
    with pytest.raises(error, match=said):
        site.orders()


def test_a_reload_repeats_a_question_but_never_an_addition():
    class Reloading(ScriptedDriver):
        sent = 0

        def tabs(self):
            return [SimpleNamespace(id="tab")]

        def evaluate(self, tab, script, timeout=15.0):
            if "fetch(" in script:
                self.sent += 1
                if self.sent == 1:
                    raise eda_module.DriverError("NetworkError")
            return super().evaluate(tab, script, timeout)

    asking, adding = Reloading(200, '{"orders": []}'), Reloading(200, "{}")
    assert Eda(asking, eda_module.COUNTRIES["kg"], "ru").orders() == [] and asking.sent == 2
    with pytest.raises(EdaError, match="look at the cart"):
        Eda(adding, eda_module.COUNTRIES["kg"], "ru").add(place(), HOME, "1", 1, [])
    assert adding.sent == 1, "a dish sent twice would be paid for twice"


def test_a_signed_out_person_signs_in_on_the_way_to_the_payment():
    site = Eda(ScriptedDriver(200, "{}"), eda_module.COUNTRIES["kg"], "ru")
    assert site.checkout_url(place(), True).startswith("https://eda.yandex.kg/checkout?")
    assert site.checkout_url(place(), False).startswith("https://passport.yandex.kg/auth?")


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
    monkeypatch.setattr(agent, "confirm_action", lambda title, *_: questions.append(title) or True)

    attached = agent.skills.attach("food")
    names = {tool["name"] for tool in attached["tools"]}
    assert "mcp__food_order__request_confirmation" in names and len(names) == len(order_module.TOOLS)
    assert agent.skills.call("mcp:food_order", "search", {"text": "плов"}, "c1")["ok"] is False, "activate comes first"
    shown = agent.skills.resolve("mcp__food_order__search").view({"text": "плов"})
    assert shown["name"]["ru"] == "Поиск еды" and shown["target"] == "плов" and shown["skill"]["ru"] == "Заказ еды"
    agent.skills.finish_task("completed")
    agent.skills.attach("food")

    assert questions == ["Открыть окно для заказа еды?"]


def test_a_refusal_and_the_cloud_open_nothing(agent, monkeypatch):
    from kernel.plugins.skills import SkillUseError

    monkeypatch.setattr(agent, "confirm_action", lambda *_: False)
    with pytest.raises(SkillUseError):
        agent.skills.attach("food")
    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    with pytest.raises(SkillUseError, match="own computer"):
        agent.skills.attach("food")
    assert agent.food is None


def test_the_answer_is_news_that_wakes_the_agent(agent):
    from kernel.agent.agent_runtime import _collect_food_note

    agent.food = SimpleNamespace(has_notice=lambda: True, take_notices=lambda: "Food order:\n- declined", drop=lambda: None,
                                 close=lambda: None)
    assert agent.has_background_news()
    _collect_food_note(agent)
    assert "declined" in agent._state.job_note


def test_every_frontend_learns_of_the_command_and_the_cloud_does_not(monkeypatch):
    from kernel.protocol.core_manifest import build_manifest

    def offered():
        return {entry["name"]: entry.get("via") for entry in build_manifest(commands=("role",))["slash_commands"]}

    monkeypatch.delenv("KVIST_CLOUD_WORKSPACE", raising=False)
    assert offered()["food"] == "goal"
    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    assert "food" not in offered()
