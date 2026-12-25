"""FB-34 F3: демо «дом одежды» (макет F «Klassik», утверждён 2026-12-23) — Hallmann, Köln.

Товаров немного, у каждого настоящее фото из библиотеки `static/demo/photos`; услуги ателье —
обычные услуги записи, доплата «Ärmel kürzen» — обычная опция товара."""

from __future__ import annotations

_ADDRESS = "Breite Straße 48, 50667 Köln"


def _axes(price, colors, sizes, out=()) -> list:
    """Цвет × размер; `out` — распроданные размеры."""
    return [
        {"color": c, "size": s, "price": price, "stock": 0 if s in out else 6}
        for c in colors
        for s in sizes
    ]


_COLLAR = ("38", "39", "40", "41", "42", "43", "44", "45")
_BODY = ("S", "M", "L", "XL", "XXL")
_WOMEN = ("36", "38", "40", "42", "44")
_WAIST = ("W30", "W32", "W34", "W36", "W38")


def _extra(name, price, label) -> dict:
    return {"name": name, "min": 0, "max": 1, "options": [(label, price)], "style": ""}


_SLEEVE = _extra("Schneiderei", "12.00", "Ärmel kürzen lassen (zwei Tage länger)")
_HEM = _extra("Schneiderei", "14.00", "Hose kürzen lassen (drei Tage länger)")


def _categories(p) -> list:
    hemden = [
        p(
            "Leinenhemd, gestreift",
            "79.00",
            "Leichtes Leinen, vorgewaschen und deshalb von Anfang an weich. Kentkragen, "
            "Perlmuttknöpfe, gerader Saum. Offen über dem T-Shirt oder unter dem Sakko.",
            ["haus-m-shirt-linen", "hemd-sund-leinen", "haus-herren"],
            variants=_axes("79.00", ("Hellblau", "Weiß"), _COLLAR, out=("44",)),
            modifiers=[_SLEEVE],
            material="100 % Leinen",
            care="30 °C, feucht bügeln",
            origin="Portugal",
        ),
        p(
            "Hemd, Kentkragen",
            "69.00",
            "Bügelleichte Baumwolle für jeden Tag im Büro. Der Kragen hält auch ohne Krawatte.",
            "polo-deich-pique",
            variants=_axes("69.00", ("Weiß", "Hellblau"), _COLLAR),
            modifiers=[_SLEEVE],
            material="100 % Baumwolle, bügelleicht",
            care="40 °C, bügelleicht",
            origin="Portugal",
        ),
        p(
            "Hemd, Button-down",
            "75.00",
            "Feines Muster, geknöpfter Kragen, etwas weiterer Schnitt.",
            "haus-herren-hemden",
            variants=_axes("75.00", ("Weiß",), _COLLAR, out=("38",)),
            modifiers=[_SLEEVE],
            material="100 % Baumwolle",
            care="40 °C, warm bügeln",
        ),
    ]
    pullover = [
        p(
            "Rundhalspullover",
            "99.00",
            "Merinowolle, die nicht kratzt. Schmale Bündchen, glatt gestrickt.",
            "sweater",
            variants=_axes("99.00", ("Beige", "Navy"), _BODY),
            material="100 % Merinowolle",
            care="Wollprogramm, liegend trocknen",
            origin="Italien",
        ),
        p(
            "Streifenpullover",
            "89.00",
            "Grob gestrickte Baumwolle, breite Streifen.",
            "haus-herren-strick",
            variants=_axes("89.00", ("Navy",), _BODY, out=("XXL",)),
            material="100 % Baumwolle",
            care="30 °C, liegend trocknen",
        ),
        p(
            "Wollpullover, gerippt",
            "129.00",
            "Schwere Schurwolle für kalte Tage.",
            "pullover-kliff-wolle",
            variants=_axes("129.00", ("Beige",), _BODY),
            material="100 % Schurwolle",
            care="Wollprogramm, liegend trocknen",
        ),
    ]
    hosen = [
        p(
            "Jeans, gerade",
            "89.00",
            "Fester Stoff, gerades Bein, mittlere Leibhöhe.",
            "jeans",
            variants=_axes("89.00", ("Blau",), _WAIST),
            modifiers=[_HEM],
            material="99 % Baumwolle, 1 % Elasthan",
            care="30 °C, auf links",
        ),
        p(
            "Chino",
            "85.00",
            "Baumwolltwill mit etwas Stretch, schmal, aber nicht eng.",
            "hose-anker-chino",
            variants=_axes("85.00", ("Beige",), _WAIST),
            modifiers=[_HEM],
            material="98 % Baumwolle, 2 % Elasthan",
            care="30 °C",
        ),
        p(
            "Wollhose, grau",
            "139.00",
            "Fällt sauber und knittert kaum. Passt zum Sakko und zum Pullover.",
            "haus-business-schuhe",
            variants=_axes("139.00", ("Grau",), _WAIST),
            modifiers=[_HEM],
            material="100 % Schurwolle",
            care="Reinigung",
        ),
    ]
    anzuege = [
        p(
            "Anzug, marine",
            "449.00",
            "Zweiteilig, halb gefüttert. Wir stecken ihn ab und ändern ihn im Haus.",
            "haus-herren-jacken",
            variants=_axes("449.00", ("Navy",), ("46", "48", "50", "52", "54", "56")),
            modifiers=[
                {**_SLEEVE, "name": "Schneiderei: Ärmel"},
                {**_HEM, "name": "Schneiderei: Hose"},
            ],
            material="100 % Schurwolle Super 110",
            care="Reinigung",
            origin="Italien",
        ),
        p(
            "T-Shirt",
            "29.00",
            "Dicht gestrickte Bio-Baumwolle, blickdicht, enger Halsausschnitt.",
            "tshirt",
            variants=_axes("29.00", ("Weiß", "Navy"), _BODY),
            material="100 % Bio-Baumwolle",
            care="40 °C",
        ),
    ]
    damen_strick = [
        p(
            "Strickjacke mit Zopf",
            "119.00",
            "Zopfmuster, Holzknöpfe, kurzer gerader Schnitt.",
            "cardigan",
            variants=_axes("119.00", ("Creme",), _WOMEN),
            material="100 % Schurwolle",
            care="Wollprogramm, liegend trocknen",
        ),
        p(
            "Cardigan, lang",
            "129.00",
            "Offen getragen, mit zwei tiefen Taschen.",
            "cardigan-moor-grobstrick",
            variants=_axes("129.00", ("Grau",), _WOMEN, out=("44",)),
            material="70 % Schurwolle, 30 % Alpaka",
            care="Handwäsche",
        ),
        p(
            "Feinstrickpullover",
            "85.00",
            "Leichter Pullover aus Baumwolle, gerade und etwas kürzer.",
            "pullover-duenung-feinstrick",
            variants=_axes("85.00", ("Creme",), _WOMEN),
            material="100 % Baumwolle",
            care="30 °C, liegend trocknen",
        ),
    ]
    damen_kleider = [
        p(
            "Sommerkleid, knielang",
            "99.00",
            "Weich fallend, ärmellos, mit Unterkleid.",
            "haus-w-dress",
            variants=_axes("99.00", ("Gelb",), _WOMEN),
            modifiers=[_extra("Schneiderei", "19.00", "Saum kürzen lassen (drei Tage länger)")],
            material="100 % Viskose",
            care="30 °C, auf links",
        ),
        p(
            "Wollmantel, gerade",
            "279.00",
            "Ein Mantel ohne Schnörkel: Reverskragen, zwei Knöpfe, gerade geschnitten.",
            "jacken-westen-garderobe",
            variants=_axes("279.00", ("Rosa",), _WOMEN),
            modifiers=[_SLEEVE],
            material="80 % Schurwolle, 20 % Polyamid",
            care="Reinigung",
        ),
    ]
    schuhe = [
        p(
            "Derby, glattes Leder",
            "179.00",
            "Rahmengenäht, deshalb kann unser Schuster sie neu besohlen.",
            "haus-shoes-derby",
            variants=_axes("179.00", ("Schwarz",), ("40", "41", "42", "43", "44", "45")),
            material="Rindsleder, Sohle Leder",
            care="Mit Schuhcreme pflegen",
        ),
        p(
            "Slipper, hell",
            "99.00",
            "Weiches Leder und weiche Sohle, auch ohne Strümpfe bequem.",
            "haus-shoes-loafer",
            variants=_axes("99.00", ("Weiß",), ("36", "37", "38", "39", "40", "41")),
            material="Rindsleder, Sohle Gummi",
            care="Mit Schuhcreme pflegen",
        ),
        p(
            "Oxford, cognac",
            "189.00",
            "Glattes Kalbsleder, geschlossene Schnürung.",
            "bereich-halbschuhe",
            variants=_axes("189.00", ("Cognac",), ("40", "41", "42", "43", "44", "45")),
            material="Kalbsleder, Sohle Leder",
            care="Mit Schuhcreme pflegen",
        ),
    ]
    leder = [
        p(
            "Aktentasche",
            "249.00",
            "Zwei Fächer und Platz für einen Ordner. Das Leder dunkelt mit den Jahren nach.",
            "haus-taschen",
            stock=7,
            material="Rindsleder, pflanzlich gegerbt",
            care="Mit Lederfett pflegen",
        ),
        p(
            "Ledergürtel, cognac",
            "59.00",
            "3,5 cm breit, Schnalle aus Messing. Kürzen kostet nichts.",
            "leather-belt",
            variants=_axes("59.00", ("Cognac",), ("85", "95", "105")),
            material="Rindsleder, pflanzlich gegerbt",
        ),
        p(
            "Geldbörse",
            "55.00",
            "Acht Karten, zwei Scheinfächer, Münzfach mit Druckknopf.",
            "haus-wallet",
            stock=14,
            material="Rindsleder",
        ),
        p(
            "Handtasche",
            "189.00",
            "Geprägtes Leder, kurze Henkel, langer Gurt liegt bei.",
            "haus-bag-shopper",
            stock=5,
            material="Rindsleder, geprägt",
        ),
        p(
            "Armbanduhr, Lederband",
            "119.00",
            "Holzgehäuse, Band aus Leder in zwei Längen.",
            "haus-watch-leather",
            stock=9,
            material="Holz, Rindsleder",
        ),
    ]
    schals = [
        p(
            "Wollschal",
            "49.00",
            "180 cm lang, weich und leicht.",
            "wool-scarf",
            stock=16,
            material="100 % Lambswool",
            care="Handwäsche",
        ),
        p(
            "Karoschal",
            "45.00",
            "Mit Fransen, 190 cm lang.",
            "schal-zeder",
            stock=12,
            material="80 % Wolle, 20 % Polyamid",
            care="Handwäsche",
        ),
    ]
    return [
        (
            "Damen",
            "damen",
            [],
            [
                ("Strick", "damen-strick", damen_strick, "cardigan"),
                ("Kleider & Mäntel", "damen-kleider", damen_kleider, "haus-w-dress"),
                ("Schals", "damen-schals", schals, "schal-zeder"),
            ],
            "Strick, Kleider, Mäntel und Schals",
            "",
            "cardigan-moor-grobstrick",
        ),
        (
            "Herren",
            "herren",
            [],
            [
                ("Hemden", "herren-hemden", hemden, "haus-herren-hemden"),
                ("Pullover", "herren-pullover", pullover, "sweater"),
                ("Hosen", "herren-hosen", hosen, "jeans"),
                ("Anzüge & Shirts", "herren-anzuege", anzuege, "haus-herren-jacken"),
            ],
            "Anzüge, Hemden, Pullover und Hosen",
            "",
            "haus-herren-jacken",
        ),
        ("Schuhe", "schuhe", schuhe, [], "Rahmengenäht oder weich", "", "haus-shoes-derby"),
        (
            "Taschen & Gürtel",
            "lederwaren",
            leder,
            [],
            "Leder, das schöner wird",
            "",
            "haus-taschen",
        ),
    ]


def _names(categories) -> list:
    out = []
    for category in categories:
        out += [item["name"] for item in category[2]]
        for child in category[3]:
            out += [item["name"] for item in child[2]]
    return out


def klassik_kit(kit_cls, product):
    """Кит «Hallmann»; класс и строитель товара — из `demo_kits` (импорт оттуда был бы круговым)."""
    categories = _categories(product)
    at = _names(categories).index
    leather = ("Aktentasche", "Ledergürtel, cognac", "Geldbörse", "Armbanduhr, Lederband")
    return kit_cls(
        key="fashion_house",
        label="Hallmann",
        business_type="clothing",
        accent="#2c4a7c",
        subdomain="hallmann",
        look="klassik",
        bundle="klassik",
        card_style="katalog",
        variant_style="axes",
        hero_image_kw="hemd-sund-leinen",
        hero_title="Hallmann",
        hero_text="Damen- und Herrenkleidung mit eigener Schneiderei.",
        heroes=[
            {
                "image_kw": "hemd-sund-leinen",
                "title": "Hemden, die jedes Jahr passen",
                "text": "Leinen und Baumwolle, gerade geschnitten. Kürzen und enger nähen "
                "übernimmt unsere Schneiderei.",
                "button_label": "Hemden ansehen",
                "button_url": "/sortiment/herren-hemden/",
            }
        ],
        nav_style="panel",
        categories=categories,
        featured=(
            "Leinenhemd, gestreift",
            "Rundhalspullover",
            "Strickjacke mit Zopf",
            "Derby, glattes Leder",
        ),
        promo_count=0,
        address=_ADDRESS,
        city="Köln",
        opening_hours_text="Mo–Fr 10:00–19:00 · Sa 10:00–18:00",
        opening_hours={
            **{d: ("10:00", "19:00") for d in range(5)},
            5: ("10:00", "18:00"),
        },
        services=[
            ("Hose kürzen", 15, "14.00", "Fertig in drei Tagen, bei Eile am selben Tag."),
            ("Hemd enger nähen", 20, "18.00", "Wir stecken ab, während Sie es tragen."),
            ("Knopf annähen", 5, "0.00", "Dauert fünf Minuten. Sie können warten."),
            ("Beratung und Maßnehmen", 45, "0.00", "Wir messen Hals, Arm und Taille in Ruhe."),
        ],
        resources=[
            {
                "name": "Schneiderei",
                "type": "staff",
                "start": "10:00",
                "end": "18:00",
                "slot": 15,
                "weekdays": range(0, 6),
            }
        ],
        enable_modules=["orders", "booking", "inbox"],
        enable_categories_section=True,
        shipping=[
            {
                "kind": "carrier",
                "carrier": "dhl",
                "service": "home",
                "fee_cents": 490,
                "free_from_cents": 8000,
                "delivery_time": "2–3 Werktage",
                "days_min": 1,
                "days_max": 2,
                "cutoff": "14:00",
                "ship_region": "NW",
            },
            {"kind": "pickup"},
        ],
        delivery={"enabled": True, "fee_cents": 490, "free_cents": 8000, "min_cents": 0},
        payments={
            "vorkasse": True,
            "bank_holder": "Hallmann Moden GmbH",
            "bank_iban": "DE02 1203 0000 0000 2020 51",
            "bank_bic": "DUSSDEDDXXX",
            "invoice_b2b": True,
        },
        section_titles={
            "products": "Unsere Klassiker",
            "services": "Service im Haus",
            "categories": "Damen und Herren",
        },
        section_layouts={
            "products": {"preset": "cols4", "rows": 1},
            "services": {"preset": "cols4"},
            "categories": {"preset": "cols2", "rows": 1},
        },
        collections=[("Leder, das schöner wird", {"products": [at(n) for n in leather]})],
        home_blocks=[
            {
                "after": "products",
                "pin": True,
                "key": "list",
                "data": {
                    "source": "products",
                    "collection": "leder-das-schoner-wird",
                    "title": "Leder, das schöner wird",
                    "intro": "Taschen, Gürtel und Uhren aus pflanzlich gegerbtem Leder. Nach "
                    "Jahren reparieren wir sie gern.",
                    "cols": 4,
                    "rows": 1,
                },
            },
            {
                "after": "services",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/fashion-boutique.webp",
                    "title": "Kommen Sie vorbei",
                    "body": "Wir beraten Sie in Ruhe und messen Hals, Arm und Taille.\n\n"
                    "Breite Straße 48, Köln\nMo–Fr 10–19 Uhr, Sa 10–18 Uhr",
                },
            },
        ],
        product_reviews=[
            (
                at("Leinenhemd, gestreift"),
                5,
                "Jörg M.",
                "joerg@example.com",
                "Sitzt am Hals genau. Nach dem Waschen nicht eingelaufen.",
            ),
            (
                at("Leinenhemd, gestreift"),
                4,
                "Stefan B.",
                "stefan@example.com",
                "Schöner Stoff, knittert natürlich.",
            ),
            (at("Rundhalspullover"), 5, "Miriam K.", "miriam@example.com", "Kratzt nicht."),
            (at("Derby, glattes Leder"), 5, "Jörg M.", "joerg@example.com", "Saubere Naht."),
        ],
        reviews_seed=[
            (5, "Hose in zwei Tagen gekürzt, sitzt genau.", "miriam@example.com"),
            (5, "Ruhige Beratung, nichts aufgedrängt.", "stefan@example.com"),
            (4, "Gute Auswahl an Hemden.", "joerg@example.com"),
        ],
        faq=[
            (
                "Wie finde ich meine Kragenweite?",
                "Legen Sie ein Maßband dort um den Hals, wo der Kragen sitzt, und geben Sie "
                "einen Finger Luft dazu. Das Maß in Zentimetern ist Ihre Größe.",
            ),
            (
                "Kann ich geänderte Ware zurückgeben?",
                "Ungeänderte Ware nehmen wir zurück. Was wir auf Ihr Maß geändert haben, "
                "besprechen Sie bitte vorher mit uns.",
            ),
        ],
        size_tables={
            "herren-hemden": "Kragenweite (cm) | Brust (cm) | Ärmel (cm)\n38 | 94–97 | 64\n"
            "39 | 98–101 | 65\n40 | 102–105 | 65\n41 | 106–109 | 66\n42 | 110–113 | 66\n"
            "43 | 114–117 | 67\n44 | 118–121 | 67\n45 | 122–125 | 68",
        },
        config_patch={
            "catalog_page_style": "navigator",
            "site_defaults": {"category_page_style": "navigator"},
        },
        sections_off=["promotions"],
        menus=_menus(),
        seed_records=True,
    )


def _menus() -> dict:
    def category(label, slug):
        return {"label": label, "type": "category", "auto": True, "target": slug}

    def link(label, url):
        return {"label": label, "type": "url", "target": url}

    top = [
        category("Damen", "damen"),
        category("Herren", "herren"),
        category("Schuhe", "schuhe"),
        category("Taschen & Gürtel", "lederwaren"),
        {"label": "Schneiderei", "type": "archetype", "target": "booking"},
        {"label": "Bewertungen", "type": "page", "target": "reviews"},
    ]
    return {
        "top": {"style": "panel", "sticky": True, "items": top},
        "footer": {
            "columns": [
                {
                    "label": "Sortiment",
                    "items": [{k: v for k, v in i.items() if k != "auto"} for i in top[:4]],
                },
                {
                    "label": "Service",
                    "items": [
                        link("Schneiderei", "/termin/"),
                        link("Versand", "/versand/"),
                        link("Rückgabe", "/widerruf/"),
                    ],
                },
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                {"label": "Sortiment", "type": "archetype", "target": "catalog", "icon": "🛍️"},
                {"label": "Schneiderei", "type": "archetype", "target": "booking", "icon": "🧵"},
                {"label": "Korb", "type": "archetype", "target": "orders", "icon": "🧺"},
            ],
        },
    }
