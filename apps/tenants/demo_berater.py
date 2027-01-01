"""FB-34: демо «кофе и чай» (макет E «Berater», утверждён 2026-12-23) — Rösterei Aufguss, Karlsruhe.

Первый экран — вопрос; вопросы собирает `catalog/advisor.py` из самих товаров: разделы, обязательный
выбор «Womit kochen Sie?», подборки по вкусу, цена. Обещаний о здоровье нет."""

from __future__ import annotations

_ADDRESS = "Kaiserstraße 9, 76131 Karlsruhe"
_BREW = {
    "handfilter": "Handfilter",
    "maschine": "Filtermaschine",
    "automat": "Vollautomat",
    "stempel": "Stempelkanne",
    "herd": "Herdkanne",
    "bohne": "Ganze Bohne",
}


def _brew(*ways) -> dict:
    """Обязательный выбор помола: он же — второй вопрос («Womit kochen Sie?»)."""
    return {
        "name": "Womit kochen Sie?",
        "min": 1,
        "max": 1,
        "options": [(_BREW[w], "0") for w in ways],
        "style": "chips",
    }


def _bags(small, half, kilo) -> list:
    rows = (("250 g", small, 250), ("500 g", half, 500), ("1 kg", kilo, 1000))
    return [{"label": label, "price": price, "content": n} for label, price, n in rows]


def _categories(p) -> list:
    def item(name, price, desc, img, *, facts="", vat="7.00", **kw):
        return {**p(name, price, desc, img, vat=vat, **kw), "facts": facts}

    def coffee(name, prices, desc, img, ways, facts, **kw):
        return item(
            name,
            prices[0],
            desc,
            img,
            unit="g",
            content=250,
            variants=_bags(*prices),
            variant_style="list",
            modifiers=[_brew(*ways)],
            facts=facts,
            ingredients="Röstkaffee",
            **kw,
        )

    def tea(name, price, desc, img, facts, **kw):
        return item(name, price, desc, img, unit="g", content=100, facts=facts, **kw)

    kaffee = [
        coffee(
            "Morgenlicht",
            ("8.90", "16.90", "31.90"),
            "Haselnuss, Kakao, Karamell. Der Kaffee, bei dem niemand am Tisch die Nase rümpft.",
            ["coffee", "kaffee-morgenlicht-filter", "kaffee-bohnen-schale"],
            ("handfilter", "maschine", "automat", "bohne"),
            "So gelingt er im Handfilter\n15 g | mittelfein gemahlen, das sind zwei gehäufte "
            "Löffel\n94 °C | Wasser aufkochen und eine halbe Minute stehen lassen\n"
            "3 min | langsam in Kreisen auf 250 ml aufgießen\n2 von 5 | Kräftig\n"
            "1 von 5 | Fruchtig\nTipp | 15 g auf einen Becher, das Wasser kurz abkühlen lassen.",
            origin="Brasilien und Guatemala",
        ),
        coffee(
            "Werkbank",
            ("9.50", "17.90", "33.90"),
            "Zartbitter, geröstete Mandel. Für Espresso und alles mit Milch.",
            "kaffee-werkbank-espresso",
            ("automat", "herd", "bohne"),
            "So gelingt er in der Herdkanne\n16 g | fein gemahlen, nicht andrücken\n"
            "5 min | bei mittlerer Hitze, bis es gluckert\n5 von 5 | Kräftig\n"
            "1 von 5 | Fruchtig\nTipp | Die Herdkanne mit heißem Wasser füllen, dann wird er nicht "
            "bitter.",
            origin="Indien und Brasilien",
        ),
        coffee(
            "Abendrot, entkoffeiniert",
            ("9.90", "18.50", "34.90"),
            "Nougat, Toast. Schmeckt auch um neun Uhr abends.",
            "kaffee-abendrot-entkoffeiniert",
            ("handfilter", "maschine", "automat", "stempel", "herd", "bohne"),
            "2 von 5 | Kräftig\n1 von 5 | Fruchtig\n"
            "Tipp | In der Stempelkanne nach vier Minuten herunterdrücken.",
            origin="Kolumbien",
        ),
        coffee(
            "Fruchtig hell",
            ("11.90", "22.50", "42.90"),
            "Johannisbeere, Honig. Hell geröstet, für alle, die Neues mögen.",
            "espressotasse-klein-paar",
            ("handfilter", "stempel", "bohne"),
            "2 von 5 | Kräftig\n4 von 5 | Fruchtig\n"
            "Tipp | Etwas gröber mahlen, dann bleibt die Frucht klar.",
            origin="Äthiopien",
        ),
        coffee(
            "Kohlenkeller",
            ("8.50", "15.90", "29.90"),
            "Lakritz, dunkle Schokolade. Lang geröstet, für den Vollautomaten.",
            "espresso",
            ("automat", "herd", "bohne"),
            "4 von 5 | Kräftig\n1 von 5 | Fruchtig\nTipp | Mit heißer Milch wird er rund und süß.",
            origin="Brasilien und Uganda",
        ),
    ]
    tee = [
        tea(
            "Sencha Nebel",
            "7.50",
            "Frisches Gras, ein Hauch Süße. Grüner Tee für Kanne und Becher.",
            "tee-nebel-sencha",
            "So gelingt er in der Kanne\n4 g | auf einen Becher, ein gehäufter Teelöffel\n"
            "70 °C | nie kochend\n2 min | dann herausnehmen\n2 von 5 | Kräftig\n"
            "2 von 5 | Fruchtig\nTipp | Nur 70 °C heißes Wasser, sonst wird er bitter.",
            ingredients="Grüner Tee",
            origin="Japan",
        ),
        tea(
            "Feldrand, Kräuter",
            "5.90",
            "Thymian, Minze, Zitrone. Warm oder kalt, ohne Koffein.",
            "tee-feldrand-kraeuter",
            "2 von 5 | Kräftig\n3 von 5 | Fruchtig\n"
            "Tipp | Acht Minuten zugedeckt ziehen lassen, mit kochendem Wasser.",
            ingredients="Zitronenmelisse, Minze, Thymian, Zitronenschale",
        ),
        tea(
            "Ofenwärme, Rooibos",
            "6.50",
            "Vanille, Orange. Rund und süß, auch mit Milch.",
            "tee-ofenwaerme-rooibos",
            "3 von 5 | Kräftig\n1 von 5 | Fruchtig\n"
            "Tipp | Er wird nicht bitter, auch wenn Sie ihn vergessen.",
            ingredients="Rooibos, Orangenschalen, Vanillestücke",
            origin="Südafrika",
        ),
        tea(
            "Zweite Ernte, Darjeeling",
            "9.80",
            "Muskat, reife Traube. Schwarzer Tee für den Nachmittag.",
            "tee-zweite-ernte-darjeeling",
            "4 von 5 | Kräftig\n3 von 5 | Fruchtig\nTipp | Drei Minuten reichen, danach wird er herb.",
            ingredients="Schwarzer Tee",
            origin="Indien",
        ),
    ]
    geschirr = [
        item(
            "Becher, Steinzeug",
            "24.00",
            "Liegt warm in der Hand, fasst 250 ml.",
            "becher-glaeser-regal",
            vat="19.00",
        ),
        item(
            "Becher, 2 Stück",
            "18.00",
            "Weißes Porzellan, spülmaschinenfest.",
            "becher-faust-steinzeug",
            vat="19.00",
        ),
        item(
            "Handfilter mit Glaskanne",
            "39.00",
            "Weiße Keramik, für zwei Becher.",
            "handfilter-kegel-keramik",
            vat="19.00",
        ),
        item(
            "Teekanne, schwarz",
            "38.00",
            "Mit Sieb, für vier Becher.",
            "teekanne-bauch-steinzeug",
            vat="19.00",
        ),
        item("Latte-Glas", "9.00", "Mit Henkel, 300 ml.", "latte", vat="19.00"),
    ]
    suesses = [
        item(
            "Milchschokolade",
            "3.90",
            "Gebrochen und gewogen, schmilzt langsam.",
            "schokolade-weide-milch",
            unit="g",
            content=100,
            allergens=["milch"],
            ingredients="Zucker, Kakaobutter, Vollmilchpulver, Kakaomasse",
        ),
        item(
            "Dunkle Schokolade, 75 %",
            "4.50",
            "Nur Kakao und Rohrzucker.",
            "suesses-schokolade-tafel",
            unit="g",
            content=100,
            ingredients="Kakaomasse, Rohrzucker, Kakaobutter",
        ),
        item(
            "Lindenhonig",
            "9.80",
            "Aus dem Karlsruher Wald, mild und hell.",
            "honig-lindenbluete-glas",
            unit="g",
            content=500,
            origin="Deutschland",
        ),
    ]
    proben = [
        item(
            "Probierpaket, fünf Sorten",
            "12.50",
            "Fünfmal 50 g: drei Kaffees, zwei Tees. Was schmeckt, bestellen Sie danach als große "
            "Tüte.",
            "tee-blaetter-loeffel",
            unit="g",
            content=250,
            ingredients="Röstkaffee, Grüner Tee, Kräutertee",
        ),
    ]
    # витрина ставит новое первым: засеваем с конца, чтобы раздел открывался первым товаром
    for goods in (kaffee, tee, geschirr, suesses):
        goods.reverse()
    return [
        ("Kaffee", "kaffee", kaffee, [], "Filter, Espresso oder mit Milch", "", "latte-art"),
        ("Tee", "tee", tee, [], "Grün, Kräuter oder Rooibos", "", "tee-nebel-sencha"),
        (
            "Kannen & Becher",
            "kannen-becher",
            geschirr,
            [],
            "Für den Tisch und den Herd",
            "",
            "becher-faust-detail",
        ),
        (
            "Süßes dazu",
            "suesses",
            suesses,
            [],
            "Schokolade und Honig",
            "",
            "schokolade-weide-milch",
        ),
        ("Zum Probieren", "probieren", proben, [], "Kleine Tüten", "", "tee-blaetter-loeffel"),
    ]


def berater_kit(kit_cls, product):
    """Кит «Aufguss»; класс и строитель товара — из `demo_kits` (импорт оттуда был бы круговым)."""
    categories = _categories(product)
    names = [item["name"] for category in categories for item in category[2]]
    at = names.index
    hero = {
        "image_kw": "latte-art",
        "title": "Was trinken Sie gern?",
        "text": "Ein paar kurze Fragen, dann schlagen wir Ihnen drei Sorten vor.",
        "button_label": "Alles ansehen",
        "button_url": "/sortiment/",
    }

    def taste(name, *goods):
        return (name, {"products": [at(g) for g in goods]})

    return kit_cls(
        key="coffee_shop",
        label="Aufguss",
        business_type="online_shop",
        accent="#1f6b4a",
        subdomain="aufguss",
        look="berater",
        bundle="berater",
        card_style="katalog",
        hero_image_kw=hero["image_kw"],
        hero_title=hero["title"],
        hero_text=hero["text"],
        heroes=[hero],
        nav_style="panel",
        categories=categories,
        collections=[
            taste("Nussig", "Morgenlicht", "Abendrot, entkoffeiniert"),
            taste("Schokoladig", "Werkbank", "Kohlenkeller"),
            taste("Fruchtig", "Fruchtig hell", "Zweite Ernte, Darjeeling"),
            taste("Frisch", "Sencha Nebel", "Feldrand, Kräuter"),
            taste("Würzig", "Ofenwärme, Rooibos", "Feldrand, Kräuter", "Kohlenkeller"),
        ],
        featured=("Morgenlicht", "Werkbank", "Abendrot, entkoffeiniert", "Sencha Nebel"),
        promo_count=0,
        address=_ADDRESS,
        city="Karlsruhe",
        opening_hours_text="Mo–Sa 9:00–18:00",
        opening_hours={d: ("09:00", "18:00") for d in range(0, 6)},
        enable_modules=["orders", "inbox"],
        enable_finder=True,
        shipping=_shipping(),
        delivery={"enabled": True, "fee_cents": 390, "free_cents": 3500, "min_cents": 0},
        section_titles={"products": "Oder nach Geschmack", "process": "So gelingt er"},
        section_intros={"process": "Für einen Becher mit 250 ml"},
        section_layouts={
            "products": {"cols": 1, "rows": 4},
            "categories": {"cols": 5, "rows": 1},
        },
        process=[
            ("Handfilter", "Kaffee: 15 g · Wasser: 94 °C · Zeit: 3 min"),
            ("Stempelkanne", "Kaffee: 17 g · Wasser: 95 °C · Zeit: 4 min"),
            ("Grüner Tee", "Tee: 4 g · Wasser: 70 °C · Zeit: 2 min"),
            ("Kräutertee", "Tee: 5 g · Wasser: 100 °C · Zeit: 8 min"),
        ],
        home_blocks=[
            {
                "after": "products",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/barista-woman.webp",
                    "title": "Lieber jemanden fragen?",
                    "body": "Jana röstet unseren Kaffee und kennt jede Sorte. Rufen Sie an oder "
                    "kommen Sie vorbei: Kaiserstraße 9, Montag bis Samstag, 9 bis 18 Uhr.",
                },
            },
            {
                "after": "process",
                "pin": True,
                "key": "list",
                "data": {
                    "source": "products",
                    "category": "probieren",
                    "title": "Fünf kleine Tüten zum Probieren",
                    "limit": 1,
                    "cols": 1,
                    "out": "grid",
                },
            },
        ],
        about_title="Aufguss",
        about_text="Jana Albrecht röstet seit 2014 in der Kaiserstraße, dienstags und freitags. "
        "Den Tee sucht ihr Bruder Emil aus.",
        product_reviews=[
            (at("Morgenlicht"), 5, "Nadine K.", "nadine@example.com", "Mild, wie beschrieben."),
            (at("Werkbank"), 5, "Jonas W.", "jonas@example.com", "Endlich Crema."),
        ],
        faq=[
            (
                "Wie lange bleibt der Kaffee frisch?",
                "Ganze Bohnen etwa acht Wochen, gemahlen zwei. Die Tüte gut verschließen, nicht in "
                "den Kühlschrank stellen.",
            ),
            ("Mahlen Sie für mich?", "Ja. Wählen Sie beim Kaffee, womit Sie kochen."),
        ],
        config_patch={"catalog_title": "Alle Sorten", "primary_module": "catalog"},
        sections_off=["promotions", "reviews"],
        menus=_menus(),
        seed_records=True,
    )


def _shipping() -> list:
    """Способы доставки; имя и срок — на языках сайта (из словаря кита)."""
    from .demo_i18n import t

    rows = [
        {
            "kind": "courier",
            "name": "Versand",
            "fee_cents": 390,
            "free_from_cents": 3500,
            "delivery_time": "2–3 Werktage",
            "days_min": 2,
            "days_max": 3,
        },
        {"kind": "pickup", "name": "Im Laden abholen", "delivery_time": "Mo–Sa, 9–18 Uhr"},
    ]
    for row in rows:
        for field in ("name", "delivery_time"):
            words = {loc: t(row[field], loc) for loc in ("en", "ru", "uk", "tr")}
            row[f"{field}_i18n"] = {loc: word for loc, word in words.items() if word}
    return rows


def _menus() -> dict:
    from .demo_i18n import t

    def named(label, **node):
        """Пункт меню с подписью на языках сайта — из того же словаря, что и весь кит."""
        names = {loc: t(label, loc) for loc in ("en", "ru", "uk", "tr")}
        return {"label": label, "label_i18n": {k: v for k, v in names.items() if v}, **node}

    def category(label, slug):
        return named(label, type="category", auto=True, target=slug)

    top = [
        category("Kaffee", "kaffee"),
        category("Tee", "tee"),
        category("Kannen & Becher", "kannen-becher"),
        category("Süßes dazu", "suesses"),
        category("Zum Probieren", "probieren"),
        named("Über uns", type="page", target="about"),
    ]
    return {
        "top": {"style": "panel", "sticky": True, "items": top},
        "footer": {
            "columns": [
                named(
                    "Sortiment",
                    items=[{k: v for k, v in i.items() if k != "auto"} for i in top[:5]],
                ),
                named(
                    "Hilfe",
                    items=[
                        named("Beratung", type="url", target="/finder/"),
                        named("Versand", type="url", target="/versand/"),
                        named("Über uns", type="page", target="about"),
                        named("Kontakt", type="page", target="contact"),
                    ],
                ),
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                named("Sortiment", type="archetype", target="catalog", icon="☕"),
                named("Korb", type="archetype", target="orders", icon="🧺"),
            ],
        },
    }
