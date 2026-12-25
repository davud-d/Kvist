# -*- coding: utf-8 -*-
"""Serving the built frontend: locale choice, sign-in redirects, security headers."""
from __future__ import annotations

import pytest
from conftest import dev_login


@pytest.fixture
def dist(tmp_path):
    folder = tmp_path / "dist"
    (folder / "assets" / "fonts").mkdir(parents=True)
    for name in ("pricing.en", "pricing.ru", "app.en", "app.ru"):
        (folder / f"{name}.html").write_text(f"<!doctype html><title>{name}</title>")
    (folder / "assets" / "app.js").write_text("export {};")
    (folder / "assets" / "fonts" / "f.woff2").write_bytes(b"font")
    return folder


def test_pricing_in_the_browsers_language(client_factory, dist):
    client = client_factory(FRONTEND_DIST=str(dist))
    assert "pricing.en" in client.get("/").text
    assert "pricing.ru" in client.get("/", headers={"Accept-Language": "ru-RU,ru;q=0.9"}).text


def test_language_link_is_remembered(client_factory, dist):
    client = client_factory(FRONTEND_DIST=str(dist))
    response = client.get("/?lang=ru", follow_redirects=False)
    assert response.status_code == 303 and response.cookies.get("kc_lang") == "ru"
    assert "pricing.ru" in client.get("/").text


def test_app_screens_need_a_session(client_factory, dist):
    client = client_factory(FRONTEND_DIST=str(dist), AUTH_DEV_LOGIN="true")
    assert client.get("/dashboard", follow_redirects=False).headers["location"] == "/"
    dev_login(client)
    assert "app.en" in client.get("/tasks/12").text
    assert client.get("/", follow_redirects=False).headers["location"] == "/workspace/"
    assert "pricing.en" in client.get("/pricing").text


def test_app_shell_carries_the_signed_in_person(client_factory, dist):
    (dist / "app.en.html").write_text(
        '<!doctype html><script id="boot" type="application/json">null</script>' + "x" * 600)
    client = client_factory(FRONTEND_DIST=str(dist), AUTH_DEV_LOGIN="true")
    dev_login(client)
    page = client.get("/dashboard")
    assert '"login": "dev"' in page.text and "null</script>" not in page.text
    for part in ('"subscription": {"status": "none"', '"providers": [', '"has_tasks": false', '"enabled": false'):
        assert part in page.text
    assert page.headers["content-encoding"] == "gzip"


def test_security_headers_and_caching(client_factory, dist):
    client = client_factory(FRONTEND_DIST=str(dist))
    page = client.get("/")
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-cache"
    font = client.get("/assets/fonts/f.woff2")
    assert font.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_the_workspace_page_is_served_and_may_show_pictures_it_fetched(client_factory, dist):
    (dist / "workspace" / "js").mkdir(parents=True)
    (dist / "workspace" / "index.html").write_text("<!doctype html><title>pixel</title>")
    (dist / "workspace" / "js" / "main.js").write_text("export {};")
    client = client_factory(FRONTEND_DIST=str(dist))
    page = client.get("/workspace/")
    assert "pixel" in page.text and page.headers["cache-control"] == "no-cache"
    assert client.get("/workspace/js/main.js").status_code == 200
    # The agent's screen is drawn from a blob the page fetched itself; nothing else widens what pages may load.
    policy = page.headers["content-security-policy"]
    assert "img-src 'self' data: blob: https://avatars.githubusercontent.com" in policy
    assert "script-src 'self';" in policy and "paddle" not in policy
    # Framed beside the chat: the HTML example and the order page, nothing else; the pictures are the frame's own.
    assert "frame-src http://127.0.0.1:8740/html-preview http://127.0.0.1:8740/order/;" in policy
    assert "yandex" not in policy


def test_the_old_new_task_page_leads_to_the_workspace(client_factory, dist):
    client = client_factory(FRONTEND_DIST=str(dist))
    response = client.get("/new", follow_redirects=False)
    assert response.status_code == 307 and response.headers["location"] == "/workspace/"


def test_an_old_pixel_address_opens_the_same_place_in_the_workspace(client_factory, dist):
    (dist / "workspace").mkdir()
    (dist / "workspace" / "index.html").write_text("<!doctype html><title>pixel</title>")
    client = client_factory(FRONTEND_DIST=str(dist))
    for old, new in (
        ("/pixel", "/workspace/"),
        ("/pixel/", "/workspace/"),
        ("/pixel/s/aB3_xY-9kQ2", "/workspace/s/aB3_xY-9kQ2"),
        ("/pixel/p/7?x=1", "/workspace/p/7?x=1"),
    ):
        response = client.get(old, follow_redirects=False)
        assert response.status_code == 308 and response.headers["location"] == new, old
    assert client.get("/pixel/s/aB3_xY-9kQ2").text.startswith("<!doctype html><title>pixel")


def test_the_header_offers_sign_in_or_the_dashboard(client_factory, dist):
    (dist / "pricing.en.html").write_text(
        "<!doctype html><!--guest--><a class=\"chip\" href=\"/auth/choose?next=/dashboard\">Sign in</a><!--/guest-->"
        "<!--member--><a class=\"chip\" href=\"/dashboard\">Open your dashboard</a><!--/member-->")
    client = client_factory(FRONTEND_DIST=str(dist), AUTH_DEV_LOGIN="true")
    page = client.get("/", headers={"Accept-Language": "en"}).text
    assert 'href="/auth/choose?next=/dashboard">Sign in<' in page
    assert "Open your dashboard" not in page
    dev_login(client)
    page = client.get("/pricing", headers={"Accept-Language": "en"}).text
    assert 'href="/dashboard">Open your dashboard<' in page
    assert ">Sign in<" not in page


def test_missing_build_is_a_clear_message(client_factory, tmp_path):
    client = client_factory(FRONTEND_DIST=str(tmp_path / "nothing"))
    response = client.get("/")
    assert response.status_code == 503 and "npm run build" in response.text


def test_html_preview_has_its_own_script_policy(client_factory):
    client = client_factory()
    response = client.get("/html-preview")
    assert response.status_code == 200
    policy = response.headers["content-security-policy"]
    assert "sandbox allow-scripts;" in policy
    assert "default-src 'none'; script-src 'unsafe-inline';" in policy
    assert "form-action 'none'" in policy and "base-uri 'none'" in policy
    assert "allow-same-origin" not in policy
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "/html-preview" not in client.get("/").headers["content-security-policy"]


def test_the_landing_page_has_snow_from_december_20_to_january_8():
    from datetime import UTC, datetime

    from kvist_cloud import web

    days = {(2026, 12, 19): False, (2026, 12, 20): True, (2027, 1, 8): True, (2027, 1, 9): False}
    for (year, month, day), snows in days.items():
        assert web.is_new_year(datetime(year, month, day, tzinfo=UTC)) is snows


def test_the_landing_page_names_the_prices_this_server_charges(client_factory, dist):
    from platega_fake import PLATEGA

    (dist / "pricing.ru.html").write_text("<!doctype html><!--rub:start-->1<!--/rub--> <!--rub:max-->2<!--/rub-->")
    charged = {**PLATEGA, "PLATEGA_PRICE_START": "1490", "PLATEGA_PRICE_MAX": "9900.50"}
    page = client_factory(FRONTEND_DIST=str(dist), **charged).get("/", headers={"Accept-Language": "ru"}).text
    assert "1\u00a0490 9\u00a0900,50" in page


SHOP_PICTURES = ("https://eda.yandex.ru", "https://eda.yandex.kz", "https://eda.yandex.by", "https://eda.yandex.uz",
                 "https://eda.yandex.kg", "https://eats.yandex.com", "https://avatars.mds.yandex.net")


def test_the_order_page_is_served_with_a_policy_of_its_own(client_factory, dist):
    (dist / "order").mkdir()
    (dist / "order" / "index.html").write_text("<!doctype html><title>order</title>")
    (dist / "order" / "app.js").write_text("export {};")
    client = client_factory(FRONTEND_DIST=str(dist))
    page = client.get("/order/?at=/api/tasks/1/pages/food/")
    assert "<title>order</title>" in page.text and page.headers["cache-control"] == "no-cache"
    assert page.headers["content-security-policy"] == (
        "default-src 'none'; style-src 'self'; script-src 'self'; font-src 'self'; connect-src 'self'; "
        f"img-src {' '.join(SHOP_PICTURES)}; frame-ancestors 'self' vscode-webview: vscode-file: file:; "
        "base-uri 'none'; form-action 'none'")
    script = client.get("/order/app.js")
    assert script.status_code == 200 and "default-src 'none'" in script.headers["content-security-policy"]
    # The shop's pictures are for that page alone.
    assert "yandex" not in client.get("/").headers["content-security-policy"]


def test_without_a_built_order_page_there_is_none(client_factory, dist):
    client = client_factory(FRONTEND_DIST=str(dist))
    assert client.get("/order/").status_code == 404
