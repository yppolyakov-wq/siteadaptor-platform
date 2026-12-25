"""FB-34.26: демо «пекарня в районе» (макет A «Theke», утверждён 2026-12-23) — Bäckerei Wittkorn.

Шестнадцать позиций: у хлеба половина и целый и нарезка, Rosinenbrot пекут только по средам.
Фото — из библиотеки `static/demo/photos`."""

from __future__ import annotations

_ADDRESS = "Dieker Straße 8, 42781 Haan"
_CUT = {
    "name": "Schneiden? Kostet nichts.",
    "min": 1,
    "max": 1,
    "options": [("Am Stück", "0"), ("Normal, 11 mm", "0"), ("Dick, 15 mm", "0")],
    "style": "",
}


def _bread(p, name, desc, img, half, whole, grams, ingredients, **extra):
    """Хлеб целиком и половиной, с нарезкой; цена за кг у каждой половины своя."""
    return p(
        name,
        whole,
        desc,
        img,
        variants=[
            {"label": "Ganz", "price": whole, "content": grams},
            {"label": "Halb", "price": half, "content": grams // 2},
        ],
        modifiers=[_CUT],
        unit="g",
        content=grams,
        vat="7.00",
        ingredients=ingredients,
        **extra,
    )


def _piece(p, name, price, desc, img, grams, allergens, **extra):
    return p(
        name, price, desc, img, unit="g", content=grams, vat="7.00", allergens=allergens, **extra
    )


def _categories(p) -> list:
    rolls = [
        _piece(
            p,
            "Brötchen",
            "0.45",
            "Außen knusprig, innen weich.",
            "theke-broetchen",
            55,
            ["gluten"],
        ),
        _piece(
            p,
            "Körnerbrötchen",
            "0.95",
            "Mit Kürbiskern und Sesam.",
            "theke-koerner",
            80,
            ["gluten", "sesam"],
        ),
        _piece(p, "Mohnbrötchen", "0.75", "Dicht bestreut.", "wholegrain-roll", 65, ["gluten"]),
        _piece(
            p,
            "Milchbrötchen",
            "0.90",
            "Mit Butter und Vollmilch.",
            "bread-rolls",
            70,
            ["gluten", "milch", "eier"],
        ),
        _piece(p, "Laugenbrezel", "1.10", "Mit grobem Salz.", "pretzel", 85, ["gluten"]),
    ]
    breads = [
        _bread(
            p,
            "Bauernbrot",
            "Weizen und Roggen mit Sauerteig. Kräftige Kruste, innen locker.",
            "theke-bauernbrot",
            "2.80",
            "5.40",
            1000,
            "Weizenmehl, Roggenmehl, Wasser, Sauerteig, Salz, Hefe",
            allergens=["gluten"],
        ),
        _bread(
            p,
            "Roggenmischbrot",
            "Mit Sauerteig, saftige Krume.",
            "theke-mischbrot",
            "2.40",
            "4.50",
            750,
            "Roggenmehl, Weizenmehl, Wasser, Sauerteig, Salz",
            allergens=["gluten"],
        ),
        _bread(
            p,
            "Vollkornbrot",
            "Roggenschrot und Leinsamen, vier Tage frisch.",
            "rye-bread",
            "2.10",
            "3.90",
            500,
            "Roggenschrot, Wasser, Sauerteig, Leinsamen, Salz",
            allergens=["gluten"],
        ),
        _bread(
            p,
            "Rosinenbrot",
            "Aus Hefeteig, nur wenig süß.",
            "bread",
            "2.30",
            "4.20",
            500,
            "Weizenmehl, Milch, Rosinen, Butter, Hefe, Zucker, Salz",
            allergens=["gluten", "milch"],
            weekdays=[2],
        ),
    ]
    sweets = [
        _piece(
            p,
            "Croissant",
            "1.60",
            "Drei Tage geführt, mit Butter.",
            "theke-croissant",
            70,
            ["gluten", "milch", "eier"],
        ),
        _piece(
            p,
            "Zimtschnecke",
            "2.40",
            "In der Form gebacken.",
            "vegan-cinnamon-roll",
            110,
            ["gluten", "milch"],
        ),
        _piece(
            p,
            "Bienenstich",
            "3.20",
            "Vanillecreme, Mandeldecke.",
            "bee-sting-cake",
            140,
            ["gluten", "milch", "eier", "schalenfruechte"],
        ),
        _piece(
            p,
            "Erdbeerschnitte",
            "3.60",
            "Biskuit, Sahne, Erdbeeren.",
            "strawberry-cake",
            150,
            ["gluten", "milch", "eier"],
        ),
    ]
    extras = [
        _piece(p, "Butter", "3.20", "Aus dem Bergischen.", "butter", 250, ["milch"]),
        _piece(p, "Erdbeermarmelade", "4.90", "Selbst gekocht.", "jam-jar", 340, []),
        _piece(p, "Honig", "7.50", "Vom Imker aus Ohligs.", "honig-lindenbluete-glas", 500, []),
        p(
            "Rettertüte",
            "11.00",
            "Gemischt, was am Abend übrig ist. Abholen von 17 bis 18 Uhr.",
            "bakery-bag",
            vat="7.00",
            stock=5,
            allergens=["gluten", "eier", "milch", "schalenfruechte", "sesam"],
        ),
    ]
    return [
        (
            "Brötchen",
            "broetchen",
            rolls,
            [],
            "Ab 6 Uhr, bis zum Mittag mehrmals frisch.",
            "",
            "bread-rolls",
        ),
        (
            "Brote",
            "brote",
            breads,
            [],
            "Halb geht bei jedem Brot. Schneiden auch.",
            "",
            "bread-loaf",
        ),
        ("Süßes", "suesses", sweets, [], "Croissants am besten vor zehn.", "", "croissant"),
        ("Dazu", "dazu", extras, [], "Damit der Tisch voll wird.", "", "butter"),
    ]


def theke_kit(kit_cls, product):
    """Кит «Wittkorn»; класс и строитель товара — из `demo_kits` (импорт оттуда был бы круговым)."""
    categories = _categories(product)
    names = [item["name"] for category in categories for item in category[2]]
    at = names.index
    return kit_cls(
        key="bakery_counter",
        label="Wittkorn",
        business_type="bakery",
        accent="#20307a",
        subdomain="wittkorn",
        look="theke",
        bundle="theke",
        hero_image_kw="theke-korb",
        hero_title="Wittkorn",
        hero_text="Bäckerei in Haan.",
        heroes=[{"image_kw": "theke-korb", "title": "", "text": ""}],
        nav_style="panel",
        categories=categories,
        featured=(
            "Brötchen",
            "Körnerbrötchen",
            "Croissant",
            "Laugenbrezel",
            "Bauernbrot",
            "Roggenmischbrot",
            "Zimtschnecke",
            "Bienenstich",
        ),
        promo_count=0,
        promotions_spec=[
            {
                "title": "Rettertüte",
                "product": at("Rettertüte"),
                "surprise": True,
                "discount_style": "surprise",
                "new_price": "4.50",
                "compare_at": "11.00",
                "limit": 5,
                "ends_in_days": 7,
                "desc": "Was am Abend übrig ist, packen wir gemischt ein. Abholen von 17 bis 18 Uhr.",
            }
        ],
        address=_ADDRESS,
        city="Haan",
        opening_hours_text="Mo–Fr 6:00–18:00 · Sa 6:00–13:00 · So 8:00–11:00",
        opening_hours={
            **{d: ("06:00", "18:00") for d in range(5)},
            5: ("06:00", "13:00"),
            6: ("08:00", "11:00"),
        },
        enable_modules=["orders"],
        home_blocks=[
            {
                "after": "products",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/theke-bauernbrot.webp",
                    "title": "Halb, ganz oder geschnitten",
                    "body": "Unser Bauernbrot wiegt ein Kilo. Wer allein frühstückt, nimmt das "
                    "halbe. Schneiden kostet nichts.",
                },
            },
            {
                "after": "promotions",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/baker-man.webp",
                    "title": "Jens steht um zwei auf",
                    "body": "Halb drei: Der Sauerteig vom Vortag kommt in die Brote.\n"
                    "Vier Uhr: Croissants gehen in den Ofen.\n"
                    "Halb sechs: Die ersten Brötchen sind fertig.\n"
                    "Sechs Uhr: Wir schließen auf.",
                },
            },
        ],
        about_title="Bäckerei Wittkorn",
        about_text="Zwei Stellplätze vor der Tür, eine Stufe mit Rampe. In unserer Backstube "
        "verarbeiten wir auch Nüsse, Sesam, Soja und Lupine.",
        faq=[
            (
                "Bis wann kann ich bestellen?",
                "Eine Stunde vor der Abholung. Früh am Morgen am besten schon am Vorabend.",
            ),
            (
                "Wie lange bleibt das Brot frisch?",
                "Im Tuch oder Brotkasten, mit der Schnittfläche nach unten. "
                "Nicht in den Kühlschrank.",
            ),
        ],
        config_patch={
            "pickup_slots": {"on": True, "step": 30, "capacity": 12, "lead": 60, "days": 7}
        },
        sections_off=["reviews"],
        menus=_translated(_menus()),
        seed_records=True,
    )


def _translated(node):
    """Подписи меню на языках демо: меню читает `label_i18n`, словари демо — нет."""
    from .demo_i18n import t

    if isinstance(node, list):
        return [_translated(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {key: _translated(value) for key, value in node.items()}
    for key in ("label", "desc"):
        if node.get(key):
            words = {loc: t(node[key], loc) for loc in ("en", "tr", "ru", "uk")}
            out[f"{key}_i18n"] = {loc: word for loc, word in words.items() if word}
    return out


def _menus() -> dict:
    def category(label, slug, desc=""):
        node = {"label": label, "type": "category", "auto": True, "target": slug}
        return {**node, "desc": desc} if desc else node

    counter = {"label": "Theke", "type": "archetype", "target": "catalog"}
    top = [
        category("Brote", "brote", "Halb, ganz, geschnitten"),
        category("Brötchen", "broetchen", "Ab 6 Uhr"),
        category("Süßes", "suesses", "Croissants und Kuchen"),
        category("Dazu", "dazu", "Butter, Honig, Marmelade"),
        {
            "label": "Angebote",
            "type": "archetype",
            "target": "promotions",
            "desc": "Rettertüte ab 17 Uhr",
        },
        {"label": "Unser Laden", "type": "page", "target": "about", "desc": "Weg und Zeiten"},
    ]
    return {
        "top": {"style": "panel", "sticky": True, "items": [counter, *top]},
        "footer": {
            "columns": [
                {
                    "label": "Theke",
                    "items": [category(i["label"], i["target"]) for i in top[:4]],
                },
                {
                    "label": "Laden",
                    "items": [
                        {"label": "Unser Laden", "type": "page", "target": "about"},
                        {"label": "Kontakt", "type": "page", "target": "contact"},
                    ],
                },
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                {"label": "Theke", "type": "archetype", "target": "catalog", "icon": "🥨"},
                {"label": "Tüte", "type": "archetype", "target": "orders", "icon": "🛍️"},
            ],
        },
    }
