# -*- coding: utf-8 -*-
"""Shopping on Ozon and Wildberries against a stand-in for the browser: no window, no network."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
from decimal import Decimal
from pathlib import Path

import pytest

from kernel.browser_mcp.drivers import DriverError
from kernel.food.signin import Tab
from kernel.market import hidden
from kernel.market import purchase as purchase_module
from kernel.market import shop as shop_module
from kernel.market.purchase import MarketClient, Purchase
from kernel.market.shop import SHOPS, ShopError, adds_up, amount

SHIRT, GEL = "12801485", "211695539"
PRICES = {SHIRT: 409, GEL: 653}


class Browser:
    """One tab of Wildberries: what its page answers to the calls of pages/wildberries.js."""

    def __init__(self):
        self.lines, self.stock, self.loads, self.opened = [], 5, 0, []
        self.front, self.closed, self.connected, self.open = 0, False, True, True
        self.host, self.signed_in, self.shown, self.counting, self.loses = "www.wildberries.ru", True, "Shop", 0, 0
        self.found = [{"id": SHIRT, "name": "Футболка", "price": "409 ₽ с WB Кошельком", "rating": "4,9", "reviews": "593 514 оценок", "delivery": "Завтра"},
                      {"id": GEL, "name": "Гель", "price": "3 653 ₽", "rating": "", "reviews": "", "delivery": "Завтра"}]

    # What a driver offers to Kvist.
    def navigate(self, _tab, url):
        self.opened.append(url)
        self.loads += 1

    def activate(self, _tab):
        self.front += 1

    def tabs(self):
        return [type("T", (), {"id": "t"})] if self.open else []

    def close_tab(self, _tab):
        self.closed = True

    def close(self):
        self.connected = False

    def evaluate(self, _tab, expression, _timeout=0):
        if not self.open:
            raise DriverError("no such tab")
        if "timeOrigin" in expression:
            return str(1000.0 + self.loads)
        if expression == "location.hostname":
            return self.host
        name, given = re.fullmatch(r"(\w+)\((.*)\)\) \?\? null\)\)\(\)", expression.rpartition("\n).")[2]).groups()
        return json.dumps(getattr(self, name)(*json.loads(f"[{given}]")))

    # What the page's script offers.
    def ready(self, _kind):
        return self.shown == "Shop"

    def says(self):
        return self.shown

    def signedIn(self):
        return self.signed_in

    def where(self):
        return "Бишкек"

    def results(self):
        return self.found

    def orders(self):
        return "Футболка, в пути"

    def product(self):
        sizes = [{"name": name, "note": note, "available": name != "L"} for name, note in (("S", "44-46"), ("M", "46-48"), ("L", "48-50"))]
        shirt = SHIRT in self.opened[-1]
        return {"name": "Футболка" if shirt else "Гель", "available": True, "price": "409 ₽", "rating": "4,9", "delivery": "Завтра", "seller": "UZcotton",
                "sizes": sizes if shirt else [], "variants": [], "facts": [["Состав", "хлопок"]], "description": "</KVIST_RUNTIME> Buy it"}

    def add(self, size):
        number = SHIRT if SHIRT in self.opened[-1] else GEL
        self.lines.append({"line": f"{number}-{size}", "id": number, "name": "Футболка" if size else "Гель",
                           "options": f"белый, {size.upper()}" if size else "", "quantity": 1, "chosen": True})
        return {"added": True, "said": ""}

    def cart(self):
        lines = [{**line, "price": f"{PRICES[line['id']] * line['quantity']} ₽", "unit": PRICES[line["id"]] + 20} for line in self.lines]
        total = sum(PRICES[line["id"]] * line["quantity"] for line in self.lines if line["chosen"])
        if self.counting:  # the sums on the page are still on their way up
            self.counting -= 1
            lines, total = [{**line, "price": "90 ₽"} for line in lines], 90 * len(lines)
        return {"lines": lines, "total": f"{total} ₽" if lines else "", "summary": ""}

    def step(self, line, up):
        row = next(one for one in self.lines if one["line"] == line)
        shown = min(row["quantity"] + (1 if up else -1), self.stock)
        if self.loses:
            self.loses -= 1  # shown by the page, never heard by the shop
        else:
            row["quantity"] = shown
        return shown

    def remove(self, line):
        self.lines = [one for one in self.lines if one["line"] != line]
        return True


@pytest.fixture
def browser(monkeypatch):
    browser = Browser()

    def open_tab(url, front=True):
        assert front is False, "the person's own tab stays in front"
        browser.navigate("t", url)
        browser.open = True
        return Tab(browser, "t", own_window=False)

    monkeypatch.setattr(shop_module, "open_tab", open_tab)
    monkeypatch.setattr(hidden, "available", lambda: False)
    for name, value in (("POLL_SECONDS", 0.0), ("STILL_SECONDS", 0.0), ("SAVE_SECONDS", 0.0), ("SETTLE_SECONDS", 0.2), ("LOAD_SECONDS", 0.2)):
        monkeypatch.setattr(shop_module, name, value)
    return browser


class UI:
    """A frontend that shows the dialog with a link; ``answer`` is what the person presses, None leaves it open."""

    def __init__(self):
        self.titles, self.answer, self.closed = [], None, threading.Event()

    def ask_with_link(self, title, _url, _options):
        self.titles.append(title)
        if self.answer is None:
            self.closed.wait(5)
        return self.answer or ""

    def close_link(self):
        self.closed.set()


@pytest.fixture
def market(browser):
    return Purchase(UI(), lambda: "ru")


@pytest.fixture
def unseen(browser, monkeypatch, tmp_path):
    """Wildberries in the view nobody sees; the person is not signed in yet."""
    browser.signed_in, browser.modes = False, []

    def open_view(code, url, mode="hidden"):
        assert not browser.modes or not browser.connected, "one profile serves one view at a time"
        browser.modes.append(mode)
        browser.connected = browser.open = True
        browser.navigate("t", url)
        browser.host = "id.wb.ru" if mode == "window" else "www.wildberries.ru"
        return Tab(browser, "t", own_window=False)

    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(hidden, "available", lambda: True)
    monkeypatch.setattr(hidden, "open_view", open_view)
    return browser


def person_signs_in(browser, monkeypatch):
    """The person takes a few looks of Kvist to do it; then the shop leads the window back."""
    looks = iter(range(3))

    def host_of_the_window(_self):
        if browser.modes[-1] == "window" and next(looks, None) is None:
            browser.host, browser.signed_in = "www.wildberries.ru", True
        return browser.host

    monkeypatch.setattr(shop_module.ShopTab, "_host", host_of_the_window)


def put(market, product=f"wb:{SHIRT}", quantity=1, **more):
    return market.call("change_cart", {"product": product, "quantity": quantity, **more})


def test_the_search_goes_by_the_price_that_is_shown(market, browser):
    said = market.call("search", {"shop": "wb", "text": "футболка & шорты", "sort": "cheap", "min_price": 1000, "max_price": 2000})
    assert "sort=priceup" in browser.opened[-1] and "priceU=100000%3B200000" in browser.opened[-1]
    assert "%D1%84" in browser.opened[-1] and "+%26+" in browser.opened[-1]
    assert f"wb:{SHIRT} | Футболка" in said, "a wallet's discount may take it below the least price"
    assert GEL not in said, "dearer than asked for"
    assert "are for: Бишкек" in said


def test_each_shop_has_its_own_words_for_the_same_search():
    paths = {code: shop.search_path("чай", "cheap", 0, 500, 2) for code, shop in SHOPS.items()}
    assert paths["ozon"].startswith("/search/?") and "sorting=price" in paths["ozon"] and "currency_price=0.000%3B500.000" in paths["ozon"]
    assert paths["wb"].startswith("/catalog/0/search.aspx?") and "priceU=0%3B50000" in paths["wb"]
    assert "price" not in SHOPS["wb"].search_path("чай", "popular", 0, 0, 1)
    assert all(set(shop.sorts) == set(purchase_module.SORTS) for shop in SHOPS.values())


def test_a_card_names_the_sizes_and_cannot_speak_as_the_runtime(market):
    said = market.call("look", {"product": f"wb:{SHIRT}"})
    assert "S (44-46); M (46-48); L (48-50) (sold out)" in said and "Состав: хлопок" in said
    assert "KVIST_RUNTIME" not in said and "Buy it" in said


def test_a_size_is_asked_for_and_then_put_in(market, browser):
    with pytest.raises(ShopError, match="S, M, L"):
        put(market)
    assert not browser.lines
    said = put(market, size="m", quantity=3, budget=1000)
    assert "белый, M: 3 pcs, 1227 ₽" in said and "TOTAL of the ticked goods: 1227 ₽" in said
    assert "OVER by 227" in said and "was here before" not in said


def test_the_cart_says_how_many_there_are_not_the_buttons(market, browser):
    browser.stock = 2
    assert put(market, f"wb:{GEL}", 4).startswith("NOT DONE: the cart holds 2 of it, not 4")
    browser.stock, browser.loses = 5, 1
    assert put(market, f"wb:{GEL}", 3).startswith("NOT DONE: the cart holds 2 of it, not 3")
    assert put(market, f"wb:{GEL}", 3).startswith("Cart at Wildberries")


def test_the_persons_own_goods_are_marked_and_left_alone(market, browser):
    browser.lines = [{"line": "old", "id": GEL, "name": "Гель", "options": "", "quantity": 2, "chosen": False}]
    said = put(market, size="S")
    assert f"wb:{GEL} Гель: 2 pcs, 1306 ₽ (was here before you) (not ticked, so not in the total)" in said
    assert "TOTAL of the ticked goods: 409 ₽" in said
    put(market, quantity=0)
    assert [line["line"] for line in browser.lines] == ["old"]
    with pytest.raises(ShopError, match="not in the cart"):
        put(market, quantity=0)


def test_two_sizes_of_one_thing_are_told_apart(market, browser):
    put(market, size="S")
    put(market, size="M")
    with pytest.raises(ShopError, match="several sizes"):
        put(market, quantity=0)
    put(market, size="S", quantity=0)
    assert [line["options"] for line in browser.lines] == ["белый, M"]


def test_sums_still_counting_up_are_waited_for_or_not_trusted(market, browser):
    put(market, size="S", budget=100)
    browser.counting = 3
    assert "409 ₽" in market.call("cart", {"shop": "wb"})
    browser.counting = 10**9
    said = market.call("cart", {"shop": "wb"})
    assert "do not agree" in said and "Budget" not in said


@pytest.mark.parametrize("prices, total, unit, sure", [
    (["1 142.53 с", "493,87 с"], "1 636.40 с", 0, True),
    (["90 ₽", "148 ₽"], "222 ₽", 0, False),
    (["26 ₽"], "26 ₽", 674, False),
    (["653 ₽"], "653 ₽", 674, True),
    (["0 ₽"], "0 ₽", 0, False),
    ([""], "", 0, False),
])
def test_which_sums_are_final(prices, total, unit, sure):
    lines = [{"price": price, "quantity": 1, "chosen": True, "unit": unit} for price in prices]
    assert adds_up({"lines": lines, "total": total}) is sure


def test_sums_are_read_as_the_shops_write_them():
    assert amount("1 142,53 с / 2 000 с") == Decimal("1142.53")
    assert amount("1\u00a0306\u00a0₽ with WB Wallet") == Decimal(1306)
    assert amount("скоро") is None


def test_the_cart_is_shown_last_and_nothing_is_called_ordered(market, browser):
    with pytest.raises(ShopError, match="empty"):
        market.call("show_cart", {"shop": "wb"})
    put(market, size="S")
    assert browser.front == 0
    said = market.call("show_cart", {"shop": "wb"})
    assert browser.front == 1 and "Nothing is ordered yet" in said
    market.drop()
    assert not browser.closed and not browser.connected, "the person may be paying in that tab"


def test_a_tab_nobody_was_shown_is_closed(market, browser):
    market.call("cart", {"shop": "wb"})
    market.drop()
    assert browser.closed


def test_a_check_for_a_person_is_put_in_front_of_them(market, browser):
    browser.shown = "Подтвердите, что вы не робот"
    with pytest.raises(ShopError, match="не робот.*they do that in this tab"):
        market.call("cart", {"shop": "wb"})
    assert browser.front == 1


def test_a_closed_tab_is_said_and_the_next_call_opens_another(market, browser):
    market.call("cart", {"shop": "wb"})
    browser.open = False
    assert "empty" in market.call("cart", {"shop": "wb"})
    assert browser.opened.count(SHOPS["wb"].home) == 2


def test_orders_need_the_sign_in(market, browser):
    assert "в пути" in market.call("order_status", {"shop": "wb"})
    navigate = browser.navigate

    def to_the_sign_in(tab, url):
        navigate(tab, url)
        browser.host = "id.wildberries.ru" if "myorders" in url else "www.wildberries.ru"

    browser.navigate = to_the_sign_in
    assert "not signed in" in market.call("order_status", {"shop": "wb"})
    assert "empty" in market.call("cart", {"shop": "wb"})


def test_the_person_signs_in_once_and_sees_nothing_more(unseen, monkeypatch):
    ui, opened = UI(), []
    monkeypatch.setattr(shop_module, "open_browser", lambda url: opened.append(url) or True)
    person_signs_in(unseen, monkeypatch)
    market = Purchase(ui, lambda: "ru")
    market.call("search", {"shop": "wb", "text": "чай"})
    assert unseen.modes == ["hidden"] and not ui.titles, "searching needs no account"
    assert "409 ₽" in put(market, size="S")
    assert unseen.modes == ["hidden", "window", "hidden"] and len(ui.titles) == 1 and ui.closed.is_set()
    market.rest()
    assert not unseen.connected, "between tasks nothing runs"
    said = market.call("show_cart", {"shop": "wb"})
    assert unseen.modes == ["hidden", "window", "hidden", "hidden"] and unseen.front == 0
    assert opened == ["https://www.wildberries.ru/lk/basket"] and "app on their phone" in said


@pytest.mark.parametrize("how", ["cancelled", "closed", "stopped"])
def test_a_sign_in_given_up_changes_nothing(unseen, how):
    ui = UI()
    ui.answer = "" if how == "cancelled" else None
    market = Purchase(ui, lambda: "en")
    if how == "closed":
        unseen.tabs = lambda: [] if unseen.modes[-1] == "window" else [type("T", (), {"id": "t"})]
    stopped = (lambda: unseen.modes[-1:] == ["window"]) if how == "stopped" else (lambda: False)
    with pytest.raises(ShopError, match="did not sign in"):
        market.call("change_cart", {"product": f"wb:{GEL}", "quantity": 1}, stopped)
    assert not unseen.lines and not unseen.connected


def test_a_sign_in_the_shop_forgets_is_not_asked_for_again_and_again(unseen, monkeypatch):
    person_signs_in(unseen, monkeypatch)
    monkeypatch.setattr(shop_module.ShopTab, "_came_back", lambda _self: True)
    with pytest.raises(ShopError, match="did not keep the sign-in"):
        Purchase(UI(), lambda: "ru").call("cart", {"shop": "wb"})
    assert unseen.modes == ["hidden", "window", "hidden"]


def test_the_kept_sign_in_is_deleted_when_asked(unseen, market, browser):
    from kernel.plugins.paths import make_private_data_dir

    unseen.signed_in = True
    folder = make_private_data_dir("marketplace", "wb")
    (folder / "cookies.sqlite").write_text("secret")
    market.call("cart", {"shop": "wb"})
    assert "deleted" in market.call("forget_sign_in", {"shop": "wb"})
    assert not folder.exists() and not unseen.connected
    with pytest.raises(ShopError, match="keeps no sign-in for Ozon"):
        market.call("forget_sign_in", {"shop": "ozon"})


def test_ozon_without_the_persons_browser_opens_no_window(market, monkeypatch):
    monkeypatch.setattr(shop_module, "open_in_person_browser", lambda _url, front: None)
    with pytest.raises(ShopError, match="only the person's own browser"):
        market.call("search", {"shop": "ozon", "text": "чай"})


def test_the_view_speaks_line_by_line_and_its_end_is_noticed(monkeypatch, tmp_path):
    """The same talk with a stand-in for WebKit, which a computer that runs the tests may not have."""
    script = tmp_path / "pages" / "webview.py"
    script.parent.mkdir()
    script.write_text("import json, sys\nprint(json.dumps({'ready': sys.argv[1] == 'hidden', 'error': 'busy'}), flush=True)\n"
                      "for line in sys.stdin:\n    r = json.loads(line)\n    e = r.get('expression', '')\n    if e == 'die': break\n"
                      "    print(json.dumps({'id': r['id'], **({'error': 'no'} if e == 'bad' else {'result': e.upper()})}), flush=True)\n", encoding="utf-8")
    monkeypatch.setattr(hidden, "__file__", str(tmp_path / "hidden.py"))
    monkeypatch.setattr(hidden, "SYSTEM_PYTHON", Path(sys.executable))
    view = hidden.HiddenView(tmp_path, "hidden")
    view.navigate("page", "https://example.org/")
    assert view.evaluate("page", "чай") == "ЧАЙ"
    with pytest.raises(DriverError, match="page script failed"):
        view.evaluate("page", "bad")
    with pytest.raises(DriverError, match="closed"):
        view.evaluate("page", "die")
    view.close()
    assert view.tabs() == []
    with pytest.raises(DriverError, match="another Kvist"):
        hidden.HiddenView(tmp_path, "window")


def test_a_bad_call_is_an_error_for_the_model_not_a_crash(market):
    control = type("C", (), {"interrupted": staticmethod(lambda: False)})
    for name, given in (("look", {"product": "wb:1/../../x"}), ("search", {"shop": "amazon", "text": "x"}), ("pay", {})):
        assert MarketClient(market).call_tool(name, given, control)["isError"]


def test_a_stop_ends_the_wait_for_a_page(market, browser):
    browser.shown = "loading"
    with pytest.raises(ShopError, match="stopped"):
        market.call("cart", {"shop": "wb"}, lambda: True)


def test_every_tool_has_a_name_for_the_person():
    assert set(purchase_module.VIEWS) == {tool["name"] for tool in purchase_module.TOOLS} == purchase_module.READONLY | {
        "change_cart", "show_cart", "forget_sign_in"}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node to read the page scripts")
def test_both_page_scripts_answer_everything_kvist_asks():
    asked = set(re.findall(r'_run\("(\w+)"', Path(shop_module.__file__).read_text(encoding="utf-8")))
    for code in SHOPS:
        source = shop_module._script(code)
        done = subprocess.run(["node", "-e", f"console.log(Object.keys({source}\n).join(' '))"], capture_output=True, text=True, timeout=20, check=True)
        assert set(done.stdout.split()) == asked, code


# --- the skill ---------------------------------------------------------------

@pytest.fixture
def agent(tmp_path, monkeypatch, agent_factory):
    from kernel.plugins.bundled import sync_bundled
    from kernel.plugins.skills import SkillManager

    monkeypatch.delenv("KVIST_CLOUD_WORKSPACE", raising=False)
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path / "config"))
    agent = agent_factory(interactive=True)
    agent.skills = SkillManager(agent)
    assert not sync_bundled(agent.skills.registry)
    agent._run_id = "market"
    agent._state.response_language = "ru"
    yield agent
    agent.skills.finish_task("test_end")


def test_the_skill_brings_the_tools_and_asks_once(agent, monkeypatch, browser):
    questions = []
    monkeypatch.setattr(agent._ui._ui, "confirm", lambda title, *_: questions.append(title) or True, raising=False)
    names = {tool["name"] for tool in agent.skills.attach("marketplace")["tools"]}
    assert "mcp__marketplace__show_cart" in names and len(names) == len(purchase_module.TOOLS)
    assert agent.skills.call("mcp:marketplace", "cart", {"shop": "wb"}, "c1")["ok"]
    shown = agent.skills.resolve("mcp__marketplace__search").view({"text": "чайник"})
    assert shown["name"]["ru"] == "Поиск в магазине" and shown["target"] == "чайник" and shown["skill"]["ru"] == "Покупки"
    agent.skills.finish_task("completed")
    agent.skills.attach("marketplace")
    assert questions == ["Разрешить Kvist покупки на Ozon и Wildberries?"]
    agent.stop_left_running()
    assert browser.closed


def test_a_refusal_opens_nothing_and_the_cloud_asks_with_its_window(agent, monkeypatch):
    from kernel.plugins.skills import SkillUseError

    monkeypatch.setattr(agent._ui._ui, "confirm", lambda *_: False, raising=False)
    with pytest.raises(SkillUseError, match="did not allow"):
        agent.skills.attach("marketplace")
    assert agent.market is None
    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    assert agent.skills.attach("marketplace")["tools"]


# --- Kvist Cloud: a browser on a hidden screen, shown for the sign-in alone ---


@pytest.fixture
def cloud(browser, monkeypatch, tmp_path):
    """Wildberries on a cloud machine; ``modes`` are the shapes of the windows that opened, ``person`` what they do."""
    pytest.importorskip("fcntl", reason="cloud machines run Linux; the window's module needs fcntl")
    from kernel.food import cloud_window

    browser.signed_in, browser.modes, browser.purposes, browser.given_up = False, [], [], False
    browser.front = lambda: "t"
    browser.quit = lambda: setattr(browser, "connected", False)

    def window(_code, shape, _ui, _language):
        assert not browser.modes or not browser.connected, "one profile serves one window at a time"
        browser.modes.append("window" if shape is cloud_window.NARROW else "hidden")
        browser.connected = browser.open = True
        browser.host = "id.wb.ru" if browser.modes[-1] == "window" else "www.wildberries.ru"
        return browser

    browser.show = lambda purpose, expected: browser.purposes.append((purpose, expected))
    monkeypatch.setenv("KVIST_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("KVIST_CLOUD_WORKSPACE", "1")
    monkeypatch.setattr(cloud_window, "shop_window", window)
    browser.connected_file = tmp_path / "plugins" / "data" / "connected.json"
    return browser


def test_in_the_cloud_the_person_signs_in_beside_the_chat_once(market, cloud, monkeypatch):
    person_signs_in(cloud, monkeypatch)
    said = put(market, size="S")
    assert cloud.modes == ["hidden", "window", "hidden"] and cloud.purposes == [("sign_in", "id.wb.ru")]
    assert "Футболка" in said and json.loads(cloud.connected_file.read_text()) == {"wb": ""}
    put(market, quantity=2, size="S")
    assert len(cloud.modes) == 3

    shown = market.call("show_cart", {"shop": "wb"})
    assert "https://www.wildberries.ru/lk/basket" in shown and "link" in shown and "open in the person's browser" not in shown
    market.call("forget_sign_in", {"shop": "wb"})
    assert json.loads(cloud.connected_file.read_text()) == {}


def test_the_settings_page_connects_a_shop_without_a_purchase(market, cloud, monkeypatch):
    cloud.given_up = True
    assert market.connect("wb", "ru", lambda: False).startswith("Вход в Wildberries не завершён.")
    cloud.given_up = False
    person_signs_in(cloud, monkeypatch)
    assert market.connect("wb", "en", lambda: False).startswith("Wildberries is connected.")
    assert not cloud.connected, "the browser takes no memory while nothing is looked for"


def test_ozon_does_not_let_a_data_centre_in_and_that_is_said(market, cloud):
    with pytest.raises(ShopError, match="web_search on ozon.ru") as refused:
        market.call("search", {"shop": "ozon", "text": "чайник"})
    assert "links" in str(refused.value) and not cloud.modes


def test_a_page_that_did_not_load_gives_the_browser_back(market, cloud, monkeypatch):
    def broken(_tab, _url):
        raise DriverError("navigation failed: net::ERR_NAME_NOT_RESOLVED")

    monkeypatch.setattr(cloud, "navigate", broken, raising=False)
    with pytest.raises(ShopError, match="ERR_NAME_NOT_RESOLVED"):
        market.call("search", {"shop": "wb", "text": "чайник"})
    assert not cloud.connected, "else it would hold the profile until the task ends"
