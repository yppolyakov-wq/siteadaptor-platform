"""FB-34.60.11.6: демо устройства «Familie» — ресторан «Sofra» в Касселе (макет E).

Город и улица настоящие, заведение выдумано. Не показано то, для чего в системе нет правил: детская
цена, дети отдельно при брони, еда вместе с бронью, залог за посуду (план §6)."""

from __future__ import annotations

from .demo_pizzeria import _FOOD, dish, drink, tables

AFTERNOON, ALL_DAY = ("16:00", "22:00"), ("11:00", "22:00")
SIZES = ("für 2", "für 4", "für 8")
_HUHN, _FALAFEL, _REIS = "Hähnchen vom Grill", "Falafel", "Gelber Reis"
_CACIK, _BETE, _SALAT = "Cacık", "Rote Bete", "Tomate und Gurke"
_COUSCOUS, _TABOULE, _KARTOFFELN = "Couscous", "Taboulé", "Scharfe Kartoffeln"
_KOEFTE, _SPIESSE, _GEMUESE = "Vegane Köfte im Brot", "Spieße mit Tofu", "Ofengemüse"
_DATTELN = "Dattelkugeln"
_BURGER, _KLEIN = "Falafel-Burger", "Kleines Hähnchen"
_NUDELN, _EIS = "Nudeln mit Tomatensoße", "Eine Kugel Eis"


def _bowl(name, desc, prices, img="", allergens="", **kw):
    """Schüssel in drei Größen: Zahl der Gäste im Kreis."""
    sizes = list(zip(SIZES, prices, strict=True))
    return dish(name, prices[0], desc, img, allergens, variants=sizes, **kw)


def _jug(name, desc, img, *prices):
    item = drink(name, prices[0], 0.5, img)
    item["desc"], item["diets"] = desc, ["vegan", "vegetarisch"]
    item["variants"] = [
        {"label": label, "price": price, "content": litres}
        for label, litres, price in zip(("½ l", "1 l", "2 l"), (0.5, 1, 2), prices, strict=True)
    ]
    return item


def _categories() -> list:
    from .demo_kits import _mg

    sauce = _mg("Soße dazu", [("Joghurt und Knoblauch", "0.00"), ("Chili, scharf", "0.00")], min=1)
    return [
        (
            "Kalt und frisch",
            "kalt-und-frisch",
            [
                _bowl(
                    _CACIK,
                    "Joghurt mit Gurke, Knoblauch und Minze.",
                    ("5.50", "9.90", "18.50"),
                    "raita-soup",
                    "milch",
                    diet="veg",
                ),
                _bowl(
                    _TABOULE,
                    "Petersilie, Bulgur, Zitrone und Olivenöl.",
                    ("6.50", "11.90", "21.90"),
                    "spring-salad",
                    "gluten",
                    diet="vegan",
                ),
                _bowl(
                    _BETE,
                    "Geraspelt, mit Minze und Granatapfelsirup.",
                    ("5.50", "9.90", "18.50"),
                    "beetroot-salad",
                    diet="vegan",
                    additives="konservierungsstoff",
                ),
                _bowl(
                    _SALAT,
                    "Klein geschnitten, mit Petersilie und Zitrone.",
                    ("5.90", "10.90", "19.90"),
                    "cucumber-tomato",
                    diet="vegan",
                ),
            ],
            "cucumber-tomato",
        ),
        (
            "Heiß vom Grill",
            "heiss-vom-grill",
            [
                _bowl(
                    _HUHN,
                    "Über Nacht in Zitrone und Kreuzkümmel, mit Zwiebeln und Limette.",
                    ("14.90", "27.90", "52.00"),
                    "grill-plate",
                    "milch",
                    modifiers=[sauce],
                ),
                _bowl(
                    _FALAFEL,
                    "8, 16 oder 32 Stück, mit Sesamsoße.",
                    ("8.50", "15.90", "29.90"),
                    "vegan-pita",
                    "gluten sesam",
                    diet="vegan",
                ),
                _bowl(
                    _SPIESSE,
                    "Paprika, Zucchini und Champignons.",
                    ("12.90", "24.50", "46.00"),
                    "vegan-skewers",
                    "soja",
                    diet="vegan",
                ),
                _bowl(
                    _KOEFTE,
                    "2, 4 oder 8 Taschen, mit Granatapfel.",
                    ("11.90", "22.50", "42.00"),
                    "vegan-kofta",
                    "gluten soja",
                    diet="vegan",
                ),
                _bowl(
                    "Kebab vom Lamm",
                    "Gehackt, am Spieß gegrillt, mit Sumach-Zwiebeln.",
                    ("16.90", "31.90", "59.00"),
                ),
                _bowl(
                    "Köfte vom Rind",
                    "Mit Petersilie und Joghurt.",
                    ("15.50", "28.90", "54.00"),
                    "",
                    "gluten eier milch",
                ),
            ],
            "grill-plate",
        ),
        (
            "Damit alle satt werden",
            "damit-alle-satt-werden",
            [
                _bowl(
                    _REIS,
                    "Mit Kurkuma und Zwiebeln.",
                    ("5.90", "10.90", "19.90"),
                    "plov-pilaf",
                    diet="vegan",
                ),
                _bowl(
                    _COUSCOUS,
                    "Mit Tomaten, Kräutern und Olivenöl.",
                    ("6.50", "11.90", "21.90"),
                    "couscous-semolina",
                    "gluten",
                    diet="vegan",
                ),
                _bowl(
                    _KARTOFFELN,
                    "Mit Chili und Koriander, auf Wunsch mild.",
                    ("6.50", "11.90", "21.90"),
                    "spiced-potato",
                    diet="vegan",
                ),
                _bowl(
                    _GEMUESE,
                    "Kartoffeln, Karotten und Rote Bete aus dem Ofen.",
                    ("6.90", "12.90", "23.90"),
                    "roasted-veggies",
                    diet="vegan",
                ),
            ],
            "couscous-semolina",
        ),
        (
            "Für Kinder",
            "fuer-kinder",
            [
                dish(
                    _BURGER,
                    "7.50",
                    "Mit Gurke und Karotte zum Knabbern.",
                    "vegetable-fritters",
                    "gluten sesam",
                    diet="vegan",
                ),
                dish(_KLEIN, "7.90", "Ohne Marinade, mit Reis.", ""),
                dish(_NUDELN, "5.90", "So wie zu Hause.", "", "gluten", diet="vegan"),
                dish(_EIS, "1.80", "Vanille oder Erdbeere.", "", "milch", diet="veg"),
            ],
            "vegetable-fritters",
        ),
        (
            "Süßes",
            "suesses",
            [
                _bowl(
                    _DATTELN,
                    "Mit Mandeln und Walnüssen, 4, 8 oder 16 Stück.",
                    ("5.50", "9.90", "18.50"),
                    "energy-balls",
                    "schalenfruechte",
                    diet="vegan",
                ),
            ],
            "energy-balls",
        ),
        (
            "Getränke im Krug",
            "getraenke",
            [
                _jug(
                    "Zitronenlimonade",
                    "Selbst gemacht, im Krug.",
                    "burger-limonade",
                    "4.90",
                    "8.90",
                    "16.50",
                ),
                _jug(
                    "Kräutertee",
                    "Mit Rosmarin und Anis, in der Kanne.",
                    "herbal-tea",
                    "4.50",
                    "7.90",
                    "14.50",
                ),
            ],
            "burger-limonade",
        ),
    ]


def _set(name, description, price, dishes, **extra) -> dict:
    """Набор без выбора: всё стоит на столе. Напитков нет — у них другая ставка НДС."""
    return {
        "name": name,
        "description": description,
        "price": price,
        "vat": _FOOD,
        "groups": [{"label": name, "included": True, "products": list(dishes)}],
        **extra,
    }


def _combos() -> list[dict]:
    five = (_KARTOFFELN, _CACIK, _SALAT, _FALAFEL, _REIS)
    seven = (_KOEFTE, _TABOULE, _HUHN, _CACIK, _BETE, _COUSCOUS, _REIS)
    eight = (_HUHN, _CACIK, _SALAT, _REIS, _FALAFEL, _BETE, _COUSCOUS, _TABOULE)
    large = (_DATTELN, _GEMUESE, _SPIESSE, _HUHN, _FALAFEL, _KOEFTE, *eight[1:4], *eight[5:])
    each = {"per_person": True}
    return [
        _set(
            "Familientisch",
            "Acht Schüsseln in der Mitte, jeder nimmt sich. Wir füllen nach.",
            "22.00",
            eight,
            min_persons=2,
            photos=["grill-plate"],
            **each,
        ),
        _set(
            "Zu zweit", "Fünf Schüsseln und warmes Brot.", "44.00", five, photos=["spiced-potato"]
        ),
        _set(
            "Zu viert",
            "Sieben Schüsseln, zweimal vom Grill, und warmes Brot.",
            "88.00",
            seven,
            photos=["vegan-kofta"],
        ),
        _set(
            "Die große Runde",
            "Für acht: zwölf Schüsseln, viermal vom Grill, und zum Schluss Dattelkugeln.",
            "176.00",
            large,
            photos=["vegan-skewers"],
        ),
        _set(
            "Die lange Tafel",
            "Für Geburtstag, Taufe und Zuckerfest: Essen in die Mitte, bis alle satt sind.",
            "24.00",
            (_SPIESSE, _GEMUESE, _HUHN, _COUSCOUS, _SALAT, _CACIK),
            min_persons=10,
            photos=["roasted-veggies"],
            **each,
        ),
    ]


def _menus() -> dict:
    from .demo_theke import _translated

    family = {"label": "Familientisch", "type": "page", "target": "combos"}
    card = {"label": "Karte", "type": "archetype", "target": "catalog"}
    kids = {"label": "Für Kinder", "type": "url", "target": "/sortiment/fuer-kinder/"}
    feast = {"label": "Feiern", "type": "url", "target": "/anfrage/"}
    visit = {"label": "Besuch", "type": "anchor", "target": "/#kontakt"}
    table = {"label": "Tisch reservieren", "type": "url", "target": "/termin/tisch/"}
    return _translated(
        {
            "top": {
                "style": "panel",
                "sticky": True,
                "items": [family, card, kids, feast, table, visit],
            },
            "footer": {
                "columns": [
                    {**family, "items": [family, card, kids]},
                    {**visit, "items": [table, feast, visit]},
                ]
            },
            "bottom": {
                "enabled": True,
                "items": [
                    {**table, "label": "Tisch", "icon": "📅"},
                    {**card, "icon": "📖"},
                    {"label": "Korb", "type": "archetype", "target": "orders", "icon": "🧺"},
                ],
            },
        }
    )


def _rooms() -> list[dict]:
    """Стол на два часа, начинать можно каждый час: окна сдвинуты на час. Выходные — с одиннадцати."""
    from datetime import time

    week = (("16:00", "22:00"), ("17:00", "21:00"))
    end = (("11:00", "21:00"), ("12:00", "22:00"))
    clock = [(time.fromisoformat(a), time.fromisoformat(b)) for a, b in end]
    return [
        {**row, "seats": seats, "by_day": {5: clock, 6: clock}}
        for row, seats in zip(tables(week, range(1, 7)), (2, 4, 4, 6, 8, 9), strict=True)
    ]


def sofra_kit(kit_cls):
    hero = {
        "title": "Viele Schüsseln, ein Tisch",
        "text": "Alles kommt in die Mitte, jeder nimmt sich. Wie viele sind Sie?",
    }
    return kit_cls(
        key="family_table",
        label="Sofra",
        business_type="restaurant",
        accent="#2b45c4",
        subdomain="sofra",
        look="familie",
        bundle="familie",
        hero_image_kw="grill-plate",
        hero_title=hero["title"],
        hero_text=hero["text"],
        heroes=[{"image_kw": "grill-plate", **hero}],
        menus=_menus(),
        nav_style="panel",
        categories=_categories(),
        featured=(_BURGER, _KLEIN, _NUDELN, _EIS),
        section_data={"products": {"only": "featured"}},
        promo_count=0,
        combos=_combos(),
        address="Friedrich-Ebert-Straße 71, 34119 Kassel",
        city="Kassel",
        opening_hours_text="Di–Fr 16–22 Uhr, Sa und So 11–22 Uhr, Montag Ruhetag",
        opening_hours={
            **dict.fromkeys(range(1, 5), AFTERNOON),
            **dict.fromkeys((5, 6), ALL_DAY),
        },
        enable_modules=["orders", "booking", "jobs"],
        shipping=[{"kind": "pickup"}],
        section_titles={"products": "Kinder essen, was sie kennen"},
        section_intros={
            "products": "Nicht scharf, nichts vermischt, Soße extra. Wer satt ist, darf in die Spielecke."
        },
        cta={
            "title": "Geburtstag, Taufe, Zuckerfest",
            "text": "Ab 10 Gästen decken wir eine lange Tafel, im Saal bis 40, auf der Terrasse bis 30. "
            "Den Kuchen dürfen Sie mitbringen.",
            "button_label": "Feier anfragen",
            "button_url": "/anfrage/",
        },
        about_title="Kommen Sie, wie Sie sind",
        about_text="Der Eingang ist ohne Stufe, die Haltestelle liegt vor der Tür. Hochstühle und "
        "Malsachen sind da, der Kinderwagen darf mit an den Tisch.",
        faq=[
            (
                "Kann der ganze Tisch vegan essen?",
                "Ja. Schreiben Sie es bei der Reservierung dazu, dann decken wir ohne Fleisch und Joghurt.",
            ),
            (
                "Was ist mit Resten?",
                "Bleibt etwas übrig, packen wir es ein.",
            ),
        ],
        config_patch={
            "menu_labels": True,
            "primary_module": "booking",
            "catalog_title": "Was kommt in die Mitte?",
            "catalog_intro": "Jede Schüssel gibt es in drei Größen. Die Zahl sagt, für wie viele sie als "
            "Teil des Essens reicht.",
            "pickup_slots": {"on": True, "step": 30, "capacity": 4, "lead": 45, "days": 7},
            "booking": {"tables": {"instant_max": 8, "online_max": 9}},
        },
        section_layouts={"categories": {"preset": "cols3"}},
        sections_off=["reviews", "promotions"],
        resources=_rooms(),
        seed_records=True,
    )
