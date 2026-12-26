"""FB-34: демо «магазин находок» (макет C «Outlet», утверждён 2026-12-23) — Glücksgriff, Duisburg.

Восемнадцать остатков: цена акции против обычной, честный остаток, состояние коробки. Новинки
письмом — обычная рассылка с подтверждением."""

from __future__ import annotations

_ADDRESS = "Ruhrorter Straße 88, 47059 Duisburg"
_KARTON = "Karton mit Delle, Inhalt neu und geprüft"


def _sizes(names, stocks) -> list:
    """Размеры без своей цены: акция товара действует на каждый."""
    return [
        {"color": "", "size": size, "price": None, "stock": stock}
        for size, stock in zip(names, stocks, strict=True)
    ]


def _categories(p) -> list:
    def item(*args, facts="", now="", **kw):
        return {**p(*args, **kw), "facts": facts, "now": now}

    schuhe = [
        item(
            "Blinkschuh Rot",
            "39.90",
            "Leuchtet bei jedem Schritt. Mit Klettverschluss, ohne Schleifenkampf.",
            ["gg-blinkschuh", "gg-blinkschuh-riemen", "gg-blinkschuh-sohle", "gg-blinkschuh-seite"],
            variants=_sizes(
                ("28", "29", "30", "31", "32", "33", "34", "35"), (14, 0, 18, 11, 16, 20, 0, 17)
            ),
            condition="neu_ohne_ovp",
            note=_KARTON,
            facts="7 Farben | per Knopf umschaltbar\n8 Stunden | Licht, dann per USB laden\n"
            "Rutschfest | Sohle aus Gummi\nFällt klein aus | eine Nummer größer nehmen",
            now="19.90",
        ),
        item(
            "Zehensandale Weiß",
            "12.90",
            "Weiche Sohle, trocknet in Minuten.",
            "gg-zehensandale",
            variants=_sizes(("37", "38", "39", "40", "41"), (9, 12, 10, 8, 5)),
            now="5.90",
        ),
        item(
            "Gummistiefel Blau",
            "29.90",
            "Für Pfützen, Garten und Wattwanderung.",
            "gg-gummistiefel",
            variants=_sizes(("38", "39", "40", "41", "42"), (6, 9, 11, 8, 4)),
            now="14.90",
        ),
        item(
            "Ballerina Bunt",
            "24.90",
            "Letzte Paare aus der Vorsaison. Farbe, die auf dem Foto vorn steht.",
            "gg-ballerina",
            variants=_sizes(("37", "38", "39"), (3, 4, 2)),
            now="12.90",
        ),
    ]
    kleidung = [
        item(
            "Sommerkleid Gelb",
            "49.90",
            "Leichtes Kleid mit Trägern, knielang.",
            "gg-sommerkleid",
            variants=_sizes(("36", "38", "40", "42"), (4, 6, 5, 3)),
            material="55 % Leinen, 45 % Viskose",
            now="24.90",
        ),
        item(
            "Ringelsocken",
            "11.90",
            "Dicke Wollsocken, handgestrickt, jedes Paar anders.",
            "gg-ringelsocken",
            stock=7,
            material="75 % Wolle, 25 % Polyamid",
            now="5.90",
        ),
        item(
            "Sonnenbrille Gelb",
            "15.90",
            "UV 400, mit Beutel.",
            "gg-sonnenbrille",
            stock=140,
            now="7.90",
        ),
    ]
    kueche = [
        item(
            "Handrührgerät",
            "34.90",
            "Fünf Stufen, mit Schneebesen und Knethaken.",
            "gg-handruehrer",
            stock=9,
            condition="neu_ohne_ovp",
            note=_KARTON,
            facts="Leistung | 300 Watt\nKabel | 1,2 m",
            now="17.90",
        ),
        item(
            "Becher, 2 Stück",
            "17.90",
            "Steingut, 350 ml, spülmaschinenfest.",
            "becher-faust-steinzeug",
            stock=51,
            now="8.90",
        ),
        item(
            "Toaster, 2 Scheiben",
            "34.90",
            "Das Modell vom letzten Jahr. Toastet genauso.",
            "gg-toaster",
            stock=33,
            facts="Leistung | 850 Watt\nStufen | 6, mit Auftauen",
            now="19.90",
        ),
        item(
            "Wasserkessel",
            "44.90",
            "Edelstahl, pfeift, für alle Herde.",
            "gg-wasserkessel",
            stock=21,
            now="24.90",
        ),
    ]
    sport = [
        item(
            "Yogamatte Türkis",
            "19.90",
            "183 × 61 cm, 6 mm dick, rutschfest.",
            "gg-yogamatte",
            stock=85,
            now="9.90",
        ),
        item(
            "Springseil",
            "9.90",
            "2,8 m, Länge einstellbar. Farbe nach Zufall.",
            "gg-springseil",
            stock=130,
            now="4.90",
        ),
        item(
            "Trinkflasche 0,7 l",
            "14.90",
            "Edelstahl oder blau, dicht im Rucksack.",
            "gg-trinkflasche",
            stock=40,
            now="7.90",
        ),
    ]
    haushalt = [
        item(
            "Dampfbügeleisen",
            "44.90",
            "2.400 Watt, Tropfstopp, Keramiksohle.",
            "gg-buegeleisen",
            stock=26,
            condition="ausstellung",
            note="Stand im Regal, nie benutzt",
            facts="Leistung | 2.400 Watt\nTank | 300 ml",
            now="22.90",
        ),
        item(
            "Regenschirm Bunt",
            "19.90",
            "Farbe nach Zufall, Sturm bis Windstärke 7.",
            "gg-regenschirm",
            stock=62,
            now="9.90",
        ),
    ]
    kleinkram = [
        item(
            "Haarspangen, 6 Stück",
            "7.90",
            "Sechs Farben auf einer Karte.",
            "gg-haarspangen",
            stock=210,
            now="3.90",
        ),
        item(
            "Collegeblock, 3 Stück",
            "8.90",
            "A4, liniert, mit Spirale.",
            "gg-collegeblock",
            stock=12,
            now="4.90",
        ),
    ]
    return [
        ("Schuhe", "schuhe", schuhe, [], "Von Größe 28 bis 42", "", "gg-blinkschuh"),
        ("Kleidung", "kleidung", kleidung, [], "Letzte Saison, gleich gut", "", "gg-sommerkleid"),
        ("Küche", "kueche", kueche, [], "Geräte und Geschirr", "", "gg-handruehrer"),
        ("Sport", "sport", sport, [], "Matte, Seil, Flasche", "", "gg-yogamatte"),
        ("Haushalt", "haushalt", haushalt, [], "Was jeder braucht", "", "gg-buegeleisen"),
        ("Kleinkram", "kleinkram", kleinkram, [], "Unter 5 € das Stück", "", "gg-haarspangen"),
    ]


def outlet_kit(kit_cls, product):
    """Кит «Glücksgriff»; класс и строитель товара — из `demo_kits` (импорт оттуда был бы круговым)."""
    categories = _categories(product)
    items = [item for category in categories for item in category[2]]
    names = [item["name"] for item in items]
    at = names.index
    promos = [
        {
            "title": item["name"],
            "product": i,
            "new_price": item["now"],
            "discount_style": "percent",
            "ends_in_days": 5 if item["name"] == "Blinkschuh Rot" else 21,
        }
        for i, item in enumerate(items)
        if item["now"]
    ]
    return kit_cls(
        key="bargain_shop",
        label="Glücksgriff",
        business_type="online_shop",
        accent="#d81b60",
        subdomain="gluecksgriff",
        look="outlet",
        bundle="outlet",
        card_style="katalog",
        variant_style="axes",
        hero_image_kw="gg-blinkschuh",
        hero_title="Schuhe, die blinken",
        hero_text="Bei jedem Schritt. In sechs Größen da.",
        heroes=[
            {
                "image_kw": "gg-blinkschuh",
                "title": "Schuhe, die blinken",
                "text": "Bei jedem Schritt. In sechs Größen da.",
            }
        ],
        nav_style="shop",
        categories=categories,
        featured=("Sonnenbrille Gelb", "Yogamatte Türkis", "Regenschirm Bunt"),
        promotions_spec=promos,
        address=_ADDRESS,
        city="Duisburg",
        opening_hours_text="Lagerverkauf: Sa 9:00–14:00",
        opening_hours={5: ("09:00", "14:00")},
        enable_modules=["orders", "promotions", "inbox"],
        shipping=[
            {
                "kind": "carrier",
                "carrier": "dhl",
                "service": "home",
                "fee_cents": 390,
                "free_from_cents": 5000,
                "delivery_time": "2–3 Werktage",
                "days_min": 1,
                "days_max": 2,
                "cutoff": "14:00",
                "ship_region": "NW",
            },
            {"kind": "pickup"},
        ],
        delivery={"enabled": True, "fee_cents": 390, "free_cents": 5000, "min_cents": 0},
        payments={
            "vorkasse": True,
            "bank_holder": "Glücksgriff GmbH",
            "bank_iban": "DE02 1203 0000 0000 2020 51",
            "bank_bic": "DUISDE33XXX",
            "invoice_b2b": True,
        },
        process=[
            ("Zu viel gemacht", "Hersteller räumen ihr Lager, wir nehmen alles auf einmal."),
            ("Letztes Jahr", "Das neue Modell ist da, das alte ist genauso gut."),
            ("Karton mit Delle", "Der Inhalt ist neu. Wir schreiben es immer dazu."),
        ],
        section_titles={"products": "Frisch eingetroffen", "process": "Warum so günstig?"},
        section_layouts={"products": {"cols": 5, "rows": 2}, "categories": {"preset": "cols3"}},
        home_blocks=[
            {
                "after": "process",
                "pin": True,
                "key": "newsletter",
                "data": {
                    "title": "Montags gibt’s Neues",
                    "body": "Eine Mail pro Woche mit allen neuen Funden. Jederzeit abbestellbar.",
                    "button_label": "Ja, gern",
                },
            },
        ],
        product_reviews=[
            (at("Blinkschuh Rot"), 5, "Merve A.", "merve@example.com", "Er zieht sie nicht aus."),
            (at("Yogamatte Türkis"), 4, "Paul S.", "paul@example.com", "Dick genug fürs Knie."),
        ],
        faq=[
            (
                "Kann ich reduzierte Ware zurückgeben?",
                "Ja, 30 Tage lang, auch Einzelstücke. Legen Sie den Lieferschein bei.",
            ),
            (
                "Was heißt „Karton mit Delle“?",
                "Nur die Verpackung hat gelitten. Den Inhalt haben wir geprüft.",
            ),
        ],
        config_patch={"catalog_title": "Alle Funde", "catalog_sort": "newest"},
        sections_off=["promotions", "reviews"],
        menus=_menus(),
        seed_records=True,
    )


def _menus() -> dict:
    from .demo_i18n import t

    def named(label, **node):
        """Пункт меню с подписью на языках сайта — из того же словаря, что и весь кит."""
        names = {loc: t(label, loc) for loc in ("en", "ru", "uk", "tr")}
        return {"label": label, "label_i18n": {k: v for k, v in names.items() if v}, **node}

    def category(label, slug):
        return named(label, type="category", auto=True, target=slug)

    def link(label, url):
        return named(label, type="url", target=url)

    top = [
        category("Schuhe", "schuhe"),
        category("Kleidung", "kleidung"),
        category("Küche", "kueche"),
        category("Sport", "sport"),
        category("Haushalt", "haushalt"),
        category("Kleinkram", "kleinkram"),
    ]
    return {
        "top": {"style": "shop", "sticky": True, "items": top},
        "footer": {
            "columns": [
                named(
                    "Funde",
                    items=[
                        *({k: v for k, v in i.items() if k != "auto"} for i in top[:4]),
                        named("Angebote", type="archetype", target="promotions"),
                    ],
                ),
                named(
                    "Hilfe", items=[link("Versand", "/versand/"), link("Rückgabe", "/widerruf/")]
                ),
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                named("Funde", type="archetype", target="catalog", icon="🏷️"),
                named("Angebote", type="archetype", target="promotions", icon="🔖"),
                named("Merkzettel", type="url", target="/merkzettel/", icon="❤️"),
                named("Korb", type="archetype", target="orders", icon="🧺"),
            ],
        },
    }
