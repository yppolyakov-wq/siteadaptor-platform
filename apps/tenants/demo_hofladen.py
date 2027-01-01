"""FB-34: демо «ферма с лавкой» (макет G «Hofladen», утверждён 2026-12-23) — Hof Lindner, Idstein.

Восемнадцать позиций: вес и цена за килограмм на карточке, у помидоров — четыре веса, ящик овощей —
обычный товар в трёх размерах. «Bio» не пишем (нужен номер контроля); сок — в коробке, без Pfand."""

from __future__ import annotations

_ADDRESS = "Feldweg 3, 65510 Idstein"
_ORIGIN = "Idstein, Hessen"


def _weights(*rows) -> list:
    """[(подпись, цена, содержимое)] — вес у каждой строки свой, цену за кг считает система."""
    return [{"label": label, "price": price, "content": content} for label, price, content in rows]


def _categories(p) -> list:
    def item(name, price, desc, img, *, unit="", content=None, facts="", vat="7.00", **kw):
        made = p(name, price, desc, img, unit=unit, content=content, vat=vat, **kw)
        return {**made, "facts": facts}

    gemuese = [
        item(
            "Strauchtomaten",
            "3.90",
            "Reif gepflückt, deshalb weich und süß. Am besten in drei Tagen essen.",
            ["hof-tomaten", "hof-tomaten-nah", "hof-feld"],
            unit="kg",
            content=1,
            variants=_weights(
                ("500 g", "1.95", "0.5"),
                ("1 kg", "3.90", "1"),
                ("2 kg", "7.60", "2"),
                ("Kiste, 5 kg", "17.50", "5"),
            ),
            variant_style="list",
            origin=_ORIGIN,
            facts="Sorte | Philovita\nAngebaut | bei uns, Folientunnel ohne Heizung\n"
            "Aufbewahren | nicht im Kühlschrank",
        ),
        item(
            "Paprika, rot",
            "2.45",
            "Süß und knackig, für Salat und Ofen.",
            "hof-paprika",
            unit="g",
            content=500,
            origin=_ORIGIN,
        ),
        item(
            "Kartoffeln, festkochend",
            "1.90",
            "Für Salat, Gratin und Bratkartoffeln. Ungewaschen halten sie länger.",
            "hof-kartoffeln",
            unit="kg",
            content=1,
            origin=_ORIGIN,
        ),
        item(
            "Möhren",
            "1.80",
            "Vom Sandboden, süß und fest.",
            "hof-moehren",
            unit="kg",
            content=1,
            origin=_ORIGIN,
        ),
        item(
            "Zucchini",
            "2.20",
            "Klein geerntet, mit dünner Schale.",
            "hof-zucchini",
            unit="g",
            content=750,
            origin=_ORIGIN,
        ),
        item(
            "Chinakohl, 1 Stück",
            "1.95",
            "Mild, roh und gekocht gut.",
            "hof-chinakohl",
            origin=_ORIGIN,
        ),
        item(
            "Radieschen, 1 Bund",
            "1.40",
            "Scharf und knackig, mit Blättern für die Suppe.",
            "hof-radieschen",
            origin=_ORIGIN,
        ),
        item(
            "Champignons",
            "2.20",
            "Braune Köpfe, fest und frisch.",
            "hof-champignons",
            unit="g",
            content=250,
            origin="Idstein-Wörsdorf, Nachbarhof",
        ),
    ]
    obst = [
        item(
            "Äpfel, Elstar",
            "2.80",
            "Süß und säuerlich, von den Bäumen hinter dem Haus.",
            "hof-aepfel",
            unit="kg",
            content=1,
            badge="Neue Ernte",
            origin=_ORIGIN,
        ),
        item(
            "Apfelmix",
            "3.60",
            "Drei Sorten in einer Tüte, was gerade reif ist.",
            "hof-apfelmix",
            unit="g",
            content=1500,
            origin=_ORIGIN,
        ),
    ]
    eier = [
        item(
            "Eier, 6 Stück",
            "2.70",
            "Von 180 Hühnern, die draußen laufen.",
            "hof-eier",
            allergens=["eier"],
            origin=_ORIGIN,
        ),
        item(
            "Butter",
            "3.20",
            "Am Mittwoch gebuttert, leicht gesalzen.",
            "hof-butter",
            unit="g",
            content=250,
            allergens=["milch"],
            ingredients="Rahm (Milch), Salz",
        ),
        item(
            "Hofkäse, jung",
            "5.70",
            "Acht Wochen gereift, aus der Milch unserer elf Kühe.",
            "hof-kaese",
            unit="g",
            content=300,
            allergens=["milch"],
            ingredients="Rohmilch, Salz, Lab, Milchsäurekulturen",
        ),
    ]
    vorrat = [
        item(
            "Bauernbrot",
            "4.60",
            "Roggen und Weizen mit Sauerteig, 24 Stunden Ruhe. Gebacken am Morgen der Lieferung.",
            "hof-brot",
            unit="g",
            content=1000,
            allergens=["gluten"],
            ingredients="Roggenmehl, Weizenmehl, Wasser, Natursauerteig (Roggen), Salz",
        ),
        item(
            "Erdbeermarmelade",
            "4.90",
            "Erdbeeren, Zucker, Zitronensaft. Sonst nichts. Von Ruth gekocht.",
            "hof-marmelade",
            unit="g",
            content=250,
            ingredients="Erdbeeren, Zucker, Zitronensaft. 60 g Früchte je 100 g",
        ),
        item(
            "Sommerhonig",
            "7.50",
            "Linde und Klee, von den Bienen hinter der Scheune.",
            "hof-honig",
            unit="g",
            content=500,
            origin="Deutschland",
        ),
        item(
            "Tomatensoße",
            "4.20",
            "Im August eingekocht, wenn alle auf einmal reif sind.",
            "hof-tomatensosse",
            unit="ml",
            content=400,
            allergens=["sellerie"],
            ingredients="Tomaten (92 %), Zwiebeln, Rapsöl, Sellerie, Salz, Basilikum",
        ),
        item(
            "Apfelsaft, 3-Liter-Box",
            "8.40",
            "Aus Fallobst von der eigenen Wiese. Offen zwei Monate haltbar.",
            "hof-apfelsaft",
            unit="l",
            content=3,
            vat="19.00",  # сок в пониженную ставку не входит
            ingredients="Apfelsaft, naturtrüb",
        ),
    ]
    kisten = [
        item(
            "Die Gemüsekiste",
            "14.00",
            "Wir packen, was gerade reif ist. Was Sie nicht mögen, schreiben Sie in die Bestellung.",
            "hof-kiste",
            variants=_weights(
                ("Klein, 1–2 Personen", "14.00", None),
                ("Mittel, 3–4 Personen", "22.00", None),
                ("Groß, 5 und mehr", "29.00", None),
            ),
            variant_style="list",
            origin=_ORIGIN,
        ),
    ]
    # витрина ставит новое первым: засеваем с конца, чтобы раздел открывался помидорами
    for goods in (gemuese, obst, vorrat):
        goods.reverse()
    return [
        ("Gemüse", "gemuese", gemuese, [], "Frisch geerntet", "", "hof-moehren"),
        ("Obst", "obst", obst, [], "Äpfel aus dem Garten", "", "hof-apfelmix"),
        ("Eier & Milch", "eier-milch", eier, [], "Eier, Butter, Käse", "", "hof-eier"),
        (
            "Selbst gemacht",
            "selbst-gemacht",
            vorrat,
            [],
            "Küche und Backstube",
            "",
            "hof-marmelade",
        ),
        ("Kisten", "kisten", kisten, [], "Gepackt, was reif ist", "", "hof-kiste"),
    ]


def hofladen_kit(kit_cls, product):
    """Кит «Hof Lindner»; класс и строитель товара — из `demo_kits` (импорт оттуда был бы круговым)."""
    categories = _categories(product)
    names = [item["name"] for category in categories for item in category[2]]
    at = names.index
    hero = {
        "image_kw": "hof-erntetisch",
        "title": "Donnerstag geerntet, Freitag bei Ihnen",
        "text": "Bis Donnerstag, 12 Uhr bestellen. Wir ernten erst danach.",
        "button_label": "Einkauf starten",
        "button_url": "/sortiment/",
    }
    return kit_cls(
        key="farm_shop",
        label="Hof Lindner",
        business_type="grocery",
        accent="#c8371f",
        subdomain="hof-lindner",
        look="hofladen",
        bundle="hofladen",
        card_style="katalog",
        hero_image_kw=hero["image_kw"],
        hero_title=hero["title"],
        hero_text=hero["text"],
        heroes=[hero],
        nav_style="panel",
        categories=categories,
        featured=(
            "Strauchtomaten",
            "Paprika, rot",
            "Äpfel, Elstar",
            "Kartoffeln, festkochend",
            "Möhren",
            "Zucchini",
            "Chinakohl, 1 Stück",
            "Radieschen, 1 Bund",
            "Champignons",
            "Apfelmix",
        ),
        promo_count=0,
        address=_ADDRESS,
        city="Idstein",
        opening_hours_text="Di–Sa 9:00–18:00",
        opening_hours={d: ("09:00", "18:00") for d in range(1, 6)},
        enable_modules=["orders", "inbox"],
        shipping=_shipping(),
        delivery={"enabled": True, "fee_cents": 350, "free_cents": 4000, "min_cents": 0},
        section_titles={"products": "Diese Woche vom Feld"},
        section_layouts={
            "products": {"cols": 5, "rows": 2},
            "categories": {"cols": 5, "rows": 1},
        },
        home_blocks=[
            # несколько блоков после одной секции встают в обратном порядке
            {
                "after": "products",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/hof-laden.webp",
                    "title": "Oder kommen Sie her",
                    "body": "Feldweg 3, Idstein. Dienstag bis Samstag, 9 bis 18 Uhr. "
                    "Samstags gibt es Kaffee und Ruths Apfelkuchen.",
                },
            },
            {
                "after": "products",
                "pin": True,
                "key": "list",
                "data": {
                    "source": "products",
                    "category": "kisten",
                    "title": "Jede Woche anders",
                    "limit": 1,
                    "cols": 1,
                    "out": "grid",
                },
            },
            {
                "after": "products",
                "pin": True,
                "key": "list",
                "data": {
                    "source": "products",
                    "category": "selbst-gemacht",
                    "title": "Selbst gemacht",
                    "intro": "In unserer Küche, Backstube und Käserei. Kleine Mengen, darum ist "
                    "manches schnell weg.",
                    "limit": 4,
                    "cols": 2,
                    "out": "grid",
                },
            },
        ],
        about_title="Hof Lindner",
        about_text="Ruth und Martin Lindner bauen Gemüse und Obst an, halten elf Kühe und "
        "180 Hühner. Opa Karl kümmert sich um die Bienen.",
        product_reviews=[
            (at("Strauchtomaten"), 5, "Nadine K.", "nadine@example.com", "Schmecken wie früher."),
            (at("Bauernbrot"), 5, "Jonas W.", "jonas@example.com", "Nach vier Tagen noch gut."),
        ],
        faq=[
            (
                "Wohin liefern Sie?",
                "Nach Idstein und in die Orte mit 655 am Anfang der Postleitzahl. "
                "Alle anderen holen auf dem Hof ab.",
            ),
            (
                "Was ist, wenn etwas nicht reif wird?",
                "Wir rufen an und finden zusammen einen Ersatz.",
            ),
        ],
        config_patch={"catalog_title": "Alles vom Hof"},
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
            "name": "Wir liefern",
            "fee_cents": 350,
            "free_from_cents": 4000,
            "delivery_time": "Freitag, 16–20 Uhr",
            "restrict_to_zones": True,
            "zones": [{"plz": "655", "fee_cents": 350, "free_cents": 4000}],
        },
        {
            "kind": "pickup",
            "name": "Abholen auf dem Hof",
            "delivery_time": "Di–Sa, 9–18 Uhr",
        },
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
        category("Gemüse", "gemuese"),
        category("Obst", "obst"),
        category("Eier & Milch", "eier-milch"),
        category("Selbst gemacht", "selbst-gemacht"),
        category("Kisten", "kisten"),
        named("Unser Hof", type="page", target="about"),
    ]
    return {
        "top": {"style": "panel", "sticky": True, "items": top},
        "footer": {
            "columns": [
                named(
                    "Vom Hof",
                    items=[{k: v for k, v in i.items() if k != "auto"} for i in top[:5]],
                ),
                named(
                    "Hilfe",
                    items=[
                        named("Liefergebiet", type="url", target="/versand/"),
                        named("Unser Hof", type="page", target="about"),
                        named("Kontakt", type="page", target="contact"),
                    ],
                ),
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                named("Vom Hof", type="archetype", target="catalog", icon="🥕"),
                named("Korb", type="archetype", target="orders", icon="🧺"),
            ],
        },
    }
