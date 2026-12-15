# -*- coding: utf-8 -*-
"""The throwaway workspaces the showcase runs start from: notes, sales exports, scanned papers, a cafe note.

    python3 fixtures.py <dir>    # writes <dir>/{en,ru}-{deck,report,papers,landing}
"""
from __future__ import annotations

import csv
import random
import sys
from pathlib import Path

ROOT = Path(sys.argv[1])

NOTES = {
    "en": """# Q3 review — notes for Friday

Petal & Co, online flower shop, 3 people + 2 couriers.

- revenue Q3: $184,200 (Q2: $151,900) — up 21%
- orders: 4,310 (Q2: 3,720), average order $42.7
- best month: September, $71,400 (back-to-school + weddings)
- repeat customers 38% (was 31%) — the loyalty card worked
- top products: peony bouquet (612 orders), "monthly flowers" subscription (390 active), dried-flower boxes (288)
- problems: 47 late deliveries in August (heat, one courier sick), 9 refunds
- ad spend $12,800, from Instagram mostly; cost per order fell from $3.90 to $2.97
- plan Q4: hire 1 courier before Dec 15, Valentine's pre-orders from Jan 10, corporate gift boxes (3 companies already asked)
- target Q4: $230,000
""",
    "ru": """# Итоги 3 квартала — заметки к пятнице

Цветочная лавка «Пион», онлайн-магазин, 3 человека + 2 курьера.

- выручка за квартал: 12,4 млн ₽ (2 кв.: 10,2 млн) — рост 21%
- заказов: 4 310 (было 3 720), средний чек 2 880 ₽
- лучший месяц — сентябрь, 4,8 млн ₽ (1 сентября + свадьбы)
- повторные покупатели 38% (было 31%) — сработала карта лояльности
- топ товаров: букет пионов (612 заказов), подписка «цветы раз в месяц» (390 активных), коробки с сухоцветами (288)
- проблемы: 47 опозданий доставки в августе (жара, курьер болел), 9 возвратов
- реклама 860 тыс. ₽, в основном Instagram; стоимость заказа упала с 262 до 200 ₽
- план на 4 кв.: нанять курьера до 15 декабря, предзаказ к 14 февраля с 10 января, корпоративные подарочные коробки (уже спросили 3 компании)
- цель на 4 кв.: 15,5 млн ₽
""",
}

STORES = {"en": ["Downtown", "Riverside", "Airport"], "ru": ["Центр", "Набережная", "Аэропорт"]}
PRODUCTS = {
    "en": [("Cappuccino", 3.8), ("Latte", 4.2), ("Flat white", 4.0), ("Croissant", 2.9), ("Cheesecake", 5.5), ("Beans 250g", 12.0), ("Americano", 3.0)],
    "ru": [("Капучино", 220), ("Латте", 240), ("Флэт уайт", 230), ("Круассан", 160), ("Чизкейк", 310), ("Зерно 250 г", 790), ("Американо", 170)],
}


def sales(base: Path, lang: str) -> None:
    random.seed(7)
    folder = base / ("exports" if lang == "en" else "выгрузки")
    folder.mkdir(parents=True)
    weeks = ["2026-11-16", "2026-11-23", "2026-11-30", "2026-12-07"]
    for store in STORES[lang]:
        for week in weeks:
            name = f"{store.lower()}_{week}.csv"
            with open(folder / name, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh, delimiter=";" if lang == "ru" else ",")
                w.writerow(["date", "product", "qty", "price"] if lang == "en" else ["дата", "товар", "кол-во", "цена"])
                y, m, d = map(int, week.split("-"))
                for day in range(7):
                    dd = d + day
                    mm, dd2 = (m, dd) if dd <= (30 if m == 11 else 31) else (m + 1, dd - (30 if m == 11 else 31))
                    date = f"{y}-{mm:02d}-{dd2:02d}" if lang == "en" else f"{dd2:02d}.{mm:02d}.{y}"
                    for prod, price in PRODUCTS[lang]:
                        qty = max(0, int(random.gauss(25 if "Air" in store or "Аэро" in store else 18, 6)))
                        w.writerow([date, prod, qty, price])
    note = {
        "en": "Every Monday I copy these into one Excel sheet by hand and make the report for the owners.\n",
        "ru": "Каждый понедельник я руками свожу эти выгрузки в один Excel и делаю отчёт для владельцев.\n",
    }[lang]
    (base / ("README.txt" if lang == "en" else "ПРОЧТИ.txt")).write_text(note, encoding="utf-8")


DOCS = {
    "en": [
        ("scan_0012.txt", "INVOICE No. 2291\nFrom: Greenline Office Supply LLC\nTo: Petal & Co\nDate: 2026-11-02\nPaper A4 x 20, toner x 4\nTotal due: $412.60\nPayment due: 2026-11-30"),
        ("IMG_4471.txt", "ACT of completed works No. 88\nContractor: FixIt Plumbing\nCustomer: Petal & Co\nDate: 2026-11-18\nReplacement of the water heater in the shop.\nAmount: $1,180.00. Paid in full."),
        ("doc(3).txt", "SERVICE AGREEMENT No. 14/26\nParties: Petal & Co and BrightAds Agency\nSigned: 2026-10-01, valid until 2027-09-30\nMonthly fee: $900, due on the 5th of each month."),
        ("download.txt", "INVOICE #A-5532\nBrightAds Agency -> Petal & Co\nDate: 2026-12-01\nAdvertising services, December 2026\nAmount: $900.00\nDue: 2026-12-05"),
        ("scan_0013.txt", "INVOICE No. 7710\nFrom: CityPower Electric\nAccount: Petal & Co, 14 Elm St\nPeriod: November 2026\nAmount: $286.40\nDue date: 2026-12-20"),
        ("Untitled.txt", "Receipt\nFlowerHub Wholesale\n2026-12-03\nPeonies 200 stems, eucalyptus 50\nPaid by card: $1,940.00"),
        ("scan_0014.txt", "INVOICE 2026-339\nFrom: Rentals & Co (landlord)\nTo: Petal & Co\nRent for December 2026, unit 14 Elm St\nAmount: $2,400.00\nDue: 2026-12-01"),
        ("whatsapp_photo.txt", "NOTICE\nCity Tax Office\nTo: Petal & Co\nQuarterly sales tax return for Q3 2026 is due 2026-12-25.\nLate filing penalty: 5% per month."),
        ("IMG_4480.txt", "INVOICE No. 2310\nFrom: Greenline Office Supply LLC\nTo: Petal & Co\nDate: 2026-12-04\nGift boxes x 300\nTotal due: $1,050.00\nPayment due: 2027-01-04"),
        ("contract_final_FINAL.txt", "LEASE AGREEMENT\nLandlord: Rentals & Co\nTenant: Petal & Co\nPremises: 14 Elm St, 62 sq m\nTerm: 2025-01-01 to 2026-12-31\nRent: $2,400 per month, due on the 1st.\nRenewal must be requested in writing 30 days before the end of term."),
        ("scan_0015.txt", "INVOICE No. 5521\nFrom: QuickVan Logistics\nTo: Petal & Co\nCourier van rent, November 2026\nAmount: $640.00\nDue: 2026-12-10"),
    ],
    "ru": [
        ("скан_0012.txt", "СЧЁТ № 2291\nПоставщик: ООО «Канцлайн»\nПокупатель: ИП Соколова (цветочная лавка «Пион»)\nДата: 02.11.2026\nБумага А4 x 20, картриджи x 4\nК оплате: 31 450,00 ₽\nОплатить до: 30.11.2026"),
        ("IMG_4471.txt", "АКТ выполненных работ № 88\nИсполнитель: ИП Гаврилов (сантехника)\nЗаказчик: ИП Соколова\nДата: 18.11.2026\nЗамена водонагревателя в магазине.\nСумма: 89 000,00 ₽. Оплачено полностью."),
        ("документ(3).txt", "ДОГОВОР оказания услуг № 14/26\nСтороны: ИП Соколова и ООО «Яркая реклама»\nПодписан: 01.10.2026, действует до 30.09.2027\nАбонентская плата: 68 000 ₽ в месяц, до 5 числа."),
        ("download.txt", "СЧЁТ № Р-5532\nООО «Яркая реклама» → ИП Соколова\nДата: 01.12.2026\nРекламные услуги, декабрь 2026\nСумма: 68 000,00 ₽\nСрок оплаты: 05.12.2026"),
        ("скан_0013.txt", "СЧЁТ № 7710\nПАО «Горэнергосбыт»\nЛицевой счёт: ИП Соколова, ул. Ленина, 14\nПериод: ноябрь 2026\nСумма: 21 760,40 ₽\nОплатить до: 20.12.2026"),
        ("Без названия.txt", "Кассовый чек\nОптовая база «ФлораХаб»\n03.12.2026\nПионы 200 шт., эвкалипт 50 шт.\nОплата картой: 147 300,00 ₽"),
        ("скан_0014.txt", "СЧЁТ № 2026-339\nАрендодатель: ООО «Аренда-Плюс»\nАрендатор: ИП Соколова\nАренда за декабрь 2026, ул. Ленина, 14\nСумма: 180 000,00 ₽\nСрок оплаты: 01.12.2026"),
        ("фото_ватсап.txt", "ТРЕБОВАНИЕ\nИФНС № 7 по г. Москве\nИП Соколова\nПредставить декларацию по УСН за 2026 год до 25.04.2027.\nУплатить авансовый платёж за 9 месяцев до 28.10.2026 — не уплачен.\nПени начисляются за каждый день просрочки."),
        ("IMG_4480.txt", "СЧЁТ № 2310\nПоставщик: ООО «Канцлайн»\nПокупатель: ИП Соколова\nДата: 04.12.2026\nПодарочные коробки x 300\nК оплате: 79 800,00 ₽\nОплатить до: 04.01.2027"),
        ("договор_финал_ФИНАЛ.txt", "ДОГОВОР АРЕНДЫ\nАрендодатель: ООО «Аренда-Плюс»\nАрендатор: ИП Соколова\nПомещение: ул. Ленина, 14, 62 кв. м\nСрок: с 01.01.2025 по 31.12.2026\nАрендная плата: 180 000 ₽ в месяц, до 1 числа.\nО продлении арендатор уведомляет письменно не позднее чем за 30 дней до окончания срока."),
        ("скан_0015.txt", "СЧЁТ № 5521\nООО «БыстроВэн»\nИП Соколова\nАренда курьерского фургона, ноябрь 2026\nСумма: 48 600,00 ₽\nСрок оплаты: 10.12.2026"),
    ],
}

MENU = {
    "en": "Birch — coffee shop\n12 Harbour Lane\nopen 8:00–22:00, breakfast until noon\nwe roast our own beans on Thursdays\nespresso $2.5, cappuccino $3.8, flat white $4, filter $3.2\ncardamom bun $3, cheesecake $5.5, avocado toast $8\ninstagram @birch.coffee, phone +1 555 0142\n",
    "ru": "Кофейня «Берёза»\nул. Пушкина, 12\nоткрыты 8:00–22:00, завтраки до 12:00\nобжариваем зерно сами по четвергам\nэспрессо 150 ₽, капучино 220 ₽, флэт уайт 230 ₽, фильтр 190 ₽\nбулочка с кардамоном 160 ₽, чизкейк 310 ₽, тост с авокадо 420 ₽\ninstagram @bereza.coffee, телефон +7 900 000-01-42\n",
}


def main() -> None:
    for lang in ("en", "ru"):
        deck = ROOT / f"{lang}-deck"
        deck.mkdir(parents=True)
        (deck / ("notes.md" if lang == "en" else "заметки.md")).write_text(NOTES[lang], encoding="utf-8")
        sales(ROOT / f"{lang}-report", lang)
        inbox = ROOT / f"{lang}-papers" / ("inbox" if lang == "en" else "входящие")
        inbox.mkdir(parents=True)
        for name, text in DOCS[lang]:
            (inbox / name).write_text(text + "\n", encoding="utf-8")
        cafe = ROOT / f"{lang}-landing"
        cafe.mkdir(parents=True)
        (cafe / ("about.txt" if lang == "en" else "о нас.txt")).write_text(MENU[lang], encoding="utf-8")


if __name__ == "__main__":
    main()
