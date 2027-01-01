"""FB-34.60.7c: демо «Nonna Pia» — пиццерия с доставкой, витрина дизайна «Lieferung» (макет B).

Город и улица настоящие, заведение и имена выдуманы. Pfand у напитков не показан: шаг ждёт
юриста (`docs/roadmap-next-sprints.md`). Фото — из библиотеки `static/demo/photos`."""

from __future__ import annotations

from .demo_gasthaus import _DRINK, _FOOD, _translations

_MARG, _SALAMI, _AVO, _PILZ = "Margherita", "Pizza Salami", "Avocado und Hackfleisch", "Pilze"
_BROT, _TIRA, _LASAGNE = "Knoblauchbrot", "Tiramisu", "Lasagne"
_DI_FR = range(1, 5)


def _extras() -> list[dict]:
    from .demo_kits import _mg

    return [
        _mg(
            "Was soll noch drauf?",
            [
                ("Oliven", "1.20"),
                ("Champignons", "1.00"),
                ("Salami", "1.50"),
                ("Peperoni, scharf", "0.80"),
                ("Rucola", "1.00"),
                ("Mehr Mozzarella", "1.50"),
            ],
            max=6,
        ),
        _mg(
            "Etwas weglassen?",
            [("ohne Basilikum", "0.00"), ("ohne Knoblauch", "0.00"), ("nicht schneiden", "0.00")],
            max=3,
        ),
    ]


def dish(name, price, desc, img, allergens="", *, diet="", additives="", **kw):
    """Блюдо кухни навынос: 7 % НДС, аллергены и добавки — через пробел; diet — коды через пробел (veg — вегетарианское)."""
    from .demo_kits import _p

    item = _p(name, price, desc, img, allergens=allergens.split(), vat=_FOOD, **kw)
    marks = {"vegan": ["vegan", "vegetarisch"], "veg": ["vegetarisch"]}
    item["diets"] = [mark for code in diet.split() for mark in marks.get(code, [code])]
    item["additives"] = additives.split()
    return item


def drink(name, price, litres, img, additives=""):
    from .demo_kits import _p

    item = _p(name, price, "", img, unit="l", content=litres, vat=_DRINK)
    item["additives"] = additives.split()
    return item


def _categories() -> list:
    def pizza(name, prices, desc, img, allergens="gluten milch", **kw):
        sizes = list(zip(("26 cm", "32 cm", "40 cm"), prices, strict=True))
        return dish(
            name, prices[0], desc, img, allergens, variants=sizes, modifiers=_extras(), **kw
        )

    cured = "konservierungsstoff antioxidationsmittel"
    return [
        (
            "Pizza",
            "pizza",
            [
                pizza(
                    _MARG,
                    ("8.50", "9.90", "13.90"),
                    "Tomaten, Mozzarella und frisches Basilikum.",
                    "pizza-margherita",
                    diet="veg",
                ),
                pizza(
                    _SALAMI,
                    ("9.90", "11.90", "15.90"),
                    "Tomaten, Mozzarella, Salami vom Rind.",
                    "pizza-salami",
                    additives=cured,
                ),
                pizza(
                    _AVO,
                    ("11.50", "13.50", "17.90"),
                    "Rinderhack, Mozzarella, Kräuteröl.",
                    "pizza",
                ),
                pizza(
                    _PILZ,
                    ("9.90", "11.90", "15.90"),
                    "Champignons, Zwiebeln, Mozzarella.",
                    "vegan-pizza",
                    diet="veg",
                ),
            ],
            "vegan-pizza",
        ),
        (
            "Pasta",
            "pasta",
            [
                dish(
                    "Spaghetti Bolognese",
                    "11.90",
                    "Rinderhack, Tomaten, Hartkäse.",
                    "pasta-bolognese",
                    "gluten milch sellerie",
                ),
                dish(
                    "Spaghetti Carbonara",
                    "12.50",
                    "Speck, Eigelb, Pfeffer, Pecorino.",
                    "carbonara",
                    "gluten eier milch",
                    additives=cured,
                ),
                dish(
                    _LASAGNE,
                    "12.90",
                    "Rinderhack, Béchamel, mit Käse überbacken.",
                    "lasagne",
                    "gluten eier milch sellerie",
                ),
            ],
            "pasta-bolognese",
        ),
        (
            "Burger und Snacks",
            "burger-snacks",
            [
                dish(
                    "Gemüseburger",
                    "9.90",
                    "Bratling, Krautsalat, Saatenbrötchen.",
                    "vegan-burger",
                    "gluten sellerie senf sesam",
                    diet="vegan",
                ),
                dish(
                    "Currywurst mit Pommes",
                    "8.90",
                    "Bratwurst, Currysoße, dicke Pommes.",
                    "vegan-currywurst",
                    "sellerie senf",
                    additives=cured,
                ),
                dish(
                    _BROT,
                    "5.50",
                    "Mit Kräuterbutter und Käse überbacken.",
                    "garlic-bread",
                    "gluten milch",
                    diet="veg",
                ),
            ],
            "vegan-burger",
        ),
        (
            "Salate",
            "salate",
            [
                dish(
                    "Bunter Salat",
                    "9.90",
                    "Tomaten, Paprika, Käsewürfel, Kräuter.",
                    "salad-bowl",
                    "milch senf",
                    diet="veg",
                ),
                dish(
                    "Caesar Salad",
                    "9.50",
                    "Romana, Hartkäse, cremiges Dressing.",
                    "vegan-caesar",
                    "eier fisch milch senf",
                ),
                dish(
                    "Tomatensalat",
                    "7.90",
                    "Mit Zwiebeln, Basilikum und Olivenöl.",
                    "caprese-salad",
                    "sulfit",
                    diet="vegan",
                ),
            ],
            "salad-bowl",
        ),
        (
            "Nachtisch",
            "nachtisch",
            [
                dish(
                    _TIRA,
                    "5.50",
                    "Mit Mascarpone und Espresso.",
                    "tiramisu",
                    "gluten eier milch",
                    diet="veg",
                    additives="koffeinhaltig",
                ),
                dish(
                    "Schokoladenkuchen",
                    "4.90",
                    "Saftig, mit Schokoguss.",
                    "chocolate-cake",
                    "gluten eier soja milch",
                    diet="veg",
                ),
            ],
            "chocolate-cake",
        ),
        (
            "Getränke",
            "getraenke",
            [
                drink("Cola, 0,33 l", "2.80", 0.33, "cola-glass", "farbstoff koffeinhaltig"),
                drink("Orangensaft, 0,33 l", "3.50", 0.33, "orange-juice"),
                drink("Mineralwasser, 0,5 l", "2.90", 0.5, "water-bottle"),
            ],
            "cola-glass",
        ),
    ]


_NOON, _EVENING = ("11:30", "13:30"), ("17:30", "21:30")


def tables(room=(_NOON, _EVENING), weekdays=range(1, 7)) -> list[dict]:
    return [
        {
            "name": f"Tisch {number}",
            "type": "table",
            "seats": seats,
            "zone": "Gastraum",
            "windows": list(room),
            "slot": 120,
            "weekdays": weekdays,
        }
        for number, seats in enumerate((2, 2, 4, 4, 4, 6), 1)
    ]


def menus(offers_label="Angebote", icon="🍕") -> dict:
    order = {"label": "Bestellen", "type": "archetype", "target": "catalog"}
    offers = {"label": offers_label, "type": "page", "target": "combos"}
    table = {"label": "Tisch reservieren", "type": "url", "target": "/termin/tisch/"}
    about = {"label": "Über uns", "type": "page", "target": "about"}
    contact = {"label": "Anfahrt", "type": "anchor", "target": "/#kontakt"}
    own = (order, table) if offers_label == "Angebote" else (order, offers, table)
    for node in own:
        node["label_i18n"] = _translations(node["label"])
    return {
        "top": {
            "style": "panel",
            "sticky": True,
            "items": [order, offers, table, about, contact],
        },
        "footer": {
            "columns": [
                {**order, "items": [order, offers]},
                {**about, "items": [table, about, contact]},
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                {**order, "icon": icon},
                {**table, "label": "Tisch", "icon": "📅"},
                {"label": "Korb", "type": "archetype", "target": "orders", "icon": "🧺"},
            ],
        },
    }


def pizzeria_kit(kit_cls):
    """Кит «Nonna Pia»; класс — из `demo_kits` (импорт оттуда был бы круговым)."""
    zones = [
        {"plz": plz, "fee_cents": fee, "free_cents": 4000, "min_cents": least}
        for plz, fee, least in (("23552", 150, 1500), ("23558", 250, 2000), ("23564", 300, 2500))
    ]
    title, text = (
        "Pizza, heiß bis an Ihre Haustür",
        "Aus dem Steinofen in der Engelsgrube, geliefert von unseren eigenen Fahrern.",
    )
    return kit_cls(
        key="pizza_delivery",
        label="Nonna Pia",
        business_type="restaurant",
        accent="#c8291d",
        subdomain="nonna-pia",
        look="lieferung",
        bundle="lieferung",
        hero_image_kw="pizza-margherita",
        hero_title=title,
        hero_text=text,
        heroes=[
            {
                "image_kw": "pizza-margherita",
                "title": title,
                "text": text,
                "button_url": "/sortiment/pizza/margherita/",
            }
        ],
        nav_style="panel",
        menus=menus(),
        categories=_categories(),
        featured=(_SALAMI, _AVO, _LASAGNE, "Spaghetti Carbonara"),
        promo_count=0,
        address="Engelsgrube 22, 23552 Lübeck",
        city="Lübeck",
        opening_hours_text="Montag Ruhetag. Die Küche schließt 30 Minuten früher.",
        opening_hours={
            **{day: ("11:30", "22:30") for day in _DI_FR},
            5: ("12:00", "23:00"),
            6: ("12:00", "23:00"),
        },
        enable_modules=["orders", "booking"],
        delivery={
            "enabled": True,
            "fee_cents": 300,
            "free_cents": 4000,
            "min_cents": 2500,
            "pickup_min_cents": 0,
            "area": "Altstadt, St. Lorenz Süd und Marli",
            "zones": zones,
        },
        shipping=[
            {
                "kind": "courier",
                "fee_cents": 300,
                "free_from_cents": 4000,
                "delivery_time": "ca. 40 Minuten",
                "restrict_to_zones": True,
                "zones": zones,
            },
            {"kind": "pickup"},
        ],
        combos=[
            {
                "name": "Abend zu zweit",
                "description": "Zwei Pizzen nach Wahl, ein Knoblauchbrot und zwei Tiramisu.",
                "price": "31.90",
                "photos": ["garlic-bread"],
                "groups": [
                    {"label": "Erste Pizza", "products": [_MARG, _SALAMI, _PILZ]},
                    {"label": "Zweite Pizza", "products": [_MARG, _SALAMI, _PILZ]},
                    {"label": "Dazu", "included": True, "products": [_BROT, _TIRA]},
                ],
            }
        ],
        section_limits={"products": 4},
        section_titles={"categories": "Unsere Karte", "products": "Gern bestellt"},
        cta={
            "title": "Abend zu zweit",
            "text": "Zwei Pizzen nach Wahl, ein Knoblauchbrot und zwei Tiramisu für 31,90 €.",
            "button_label": "Pizzen aussuchen",
            "button_url": "/kombi/",
        },
        home_blocks=[
            {
                "after": "products",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/cook-man.webp",
                    "title": "Teig von gestern, Pizza von heute",
                    "body": "Marco und Luca setzen den Teig am Vortag an und lassen ihn "
                    "24 Stunden ruhen. Wer lieber bei uns isst: Im Gastraum gibt es "
                    "22 Plätze.",
                },
            }
        ],
        about_title="Nonna Pia in der Engelsgrube",
        about_text="Der Teig besteht aus Weizenmehl, Wasser, Hefe, Salz und Olivenöl. Der "
        "Mozzarella ist aus Kuhmilch. Der Karton gehört ohne Reste ins Altpapier.",
        faq=[
            (
                "Kann ich selbst abholen?",
                "Ja, ohne Mindestbestellwert. Wählen Sie bei der Bestellung „Selbst abholen“.",
            ),
            (
                "Ich habe eine starke Allergie. Was tun?",
                "Rufen Sie uns bitte vor der Bestellung an.",
            ),
        ],
        config_patch={
            "menu_labels": True,
            "booking": {"tables": {"instant_max": 6, "online_max": 6}},
        },
        sections_off=["reviews", "promotions", "gallery", "team"],
        resources=tables(),
        seed_records=True,
    )
