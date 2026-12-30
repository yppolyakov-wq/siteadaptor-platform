"""FB-34.20.5: демо `restaurant` — гастхаус «Zur Linde», витрина дизайна «Speisekarte»
(решение владельца 2026-12-25, план `docs/fb34-restaurant-code-plan-2026-12-25.md` §8).

Прежний кит «Bella Vista» (`demo_kits.RESTAURANT`) не сеется, но остаётся основой: отсюда берутся
адрес и общие настройки, а его блюда ждут пиццерию (шаг .7). Имена и отзывы выдуманы."""

from __future__ import annotations

from dataclasses import replace

_FOOD, _DRINK = "7.00", "19.00"
_KOTELETT, _SCHNITZEL = "Kotelett vom Grill", "Schweineschnitzel, paniert"
_OFEN, _SCHOKO = "Ofengemüse", "Schokoladenkuchen mit Vanilleeis"
_PILZ, _BROT = "Champignoncremesuppe", "Geröstetes Brot mit Tomaten"
_DI, _MI, _DO, _FR, _SA, _SO = range(1, 7)  # Montag ist Ruhetag


def _glasses(small, large, first=0.2, second=0.75) -> list[dict]:
    def label(litres):
        return f"{litres:g} l".replace(".", ",")

    return [
        {"label": label(volume), "price": price, "content": volume}
        for volume, price in ((first, small), (second, large))
        if price
    ]


def _categories() -> list:
    from .demo_kits import _mg, _p

    def dish(name, price, desc, img, allergens="", *, diet="", additives="", **kw):
        item = _p(name, price, desc, img, allergens=allergens.split(), vat=_FOOD, **kw)
        item["diets"] = {"vegan": ["vegan", "vegetarisch"], "veg": ["vegetarisch"]}.get(diet, [])
        item["additives"] = additives.split()
        return item

    def drink(name, desc, img, glasses, allergens="", additives=""):
        price = glasses[0]["price"]
        item = _p(name, price, desc, img, glasses, allergens.split(), unit="l", vat=_DRINK)
        item["additives"] = additives.split()
        return item

    schnitzel = dish(
        _SCHNITZEL,
        "18.90",
        "Dünn geklopft, in Butterschmalz ausgebacken. Mit Salat und Beilage.",
        "schnitzel-zitrone",
        "gluten eier milch sellerie senf",
        variants=[("Normal", "18.90"), ("Klein", "14.50"), ("Kinder", "9.50")],
        modifiers=[
            _mg(
                "Beilage",
                [
                    ("Kartoffelsalat", "0.00"),
                    ("Bratkartoffeln", "0.00"),
                    ("Gurkensalat", "0.00"),
                    ("Ofengemüse", "2.00"),
                ],
                min=1,
                max=1,
            )
        ],
        origin="Bergisches Land",
    )
    schnitzel["facts"] = "180 g | Fleisch, klein 120 g\n20 min | braucht es, frisch aus der Pfanne"
    return [
        (
            "Vorspeisen",
            "vorspeisen",
            [
                dish(
                    "Schinken mit Meerrettich",
                    "12.50",
                    "Dünn geschnitten, mit Petersilie.",
                    "vitello",
                    "milch senf",
                    additives="konservierungsstoff antioxidationsmittel",
                ),
                dish(
                    _BROT,
                    "7.90",
                    "Mit Knoblauch und Olivenöl.",
                    "bruschetta",
                    "gluten",
                    diet="vegan",
                ),
                dish(
                    "Grünkohlsalat mit Croûtons",
                    "9.80",
                    "Mit Hartkäse und Zitrone.",
                    "caesar-salad",
                    "gluten milch senf",
                    weekdays=[_MI, _DO, _SA],
                ),
                dish(
                    "Käsebrett für zwei",
                    "16.50",
                    "Vier Sorten, Brot und Butter.",
                    "cheese",
                    "gluten milch",
                ),
            ],
            "bruschetta",
        ),
        (
            "Suppen",
            "suppen",
            [
                dish(
                    "Kürbissuppe",
                    "7.90",
                    "Mit Kürbiskernen und Schnittlauch.",
                    "pumpkin-soup",
                    "milch sellerie",
                    diet="veg",
                    weekdays=[_DI, _DO, _SA],
                ),
                dish(
                    _PILZ,
                    "7.50",
                    "Mit frischer Petersilie.",
                    "mushroom-soup",
                    "milch sellerie",
                    diet="veg",
                ),
                dish(
                    "Kartoffelsuppe mit Dill",
                    "6.90",
                    "Fein püriert, mit Sahne.",
                    "cheese-soup",
                    "milch sellerie",
                    diet="veg",
                    weekdays=[_MI, _FR, _SO],
                ),
            ],
            "mushroom-soup",
        ),
        (
            "Hauptgerichte",
            "hauptgerichte",
            [
                dish(
                    _KOTELETT,
                    "22.90",
                    "Mit Röstkartoffeln und grünem Gemüse.",
                    "steak",
                    "milch",
                    badge="tagesgericht",
                ),
                schnitzel,
                dish(
                    "Kalbsschnitzel mit Salbei",
                    "24.50",
                    "Mit Schinken, Weißweinsoße und Kartoffeln.",
                    "saltimbocca",
                    "gluten milch sulfit",
                    additives="konservierungsstoff antioxidationsmittel",
                    weekdays=[_MI, _SO],
                ),
                dish(
                    "Gebratenes Lachsfilet",
                    "23.50",
                    "Mit Sesam, Gurkensalat und Reis.",
                    "salmon-fish",
                    "fisch soja sesam",
                    weekdays=[_FR, _SA, _SO],
                ),
            ],
            "saltimbocca",
        ),
        (
            "Ohne Fleisch",
            "ohne-fleisch",
            [
                dish(
                    "Pfannenkartoffeln mit Pilzen",
                    "15.90",
                    "Mit Rahm, Salbei und Bröseln.",
                    "gnocchi",
                    "gluten milch",
                    diet="veg",
                    weekdays=[_DI, _DO],
                ),
                dish(
                    "Kartoffelpuffer",
                    "12.90",
                    "Mit Apfelmus oder Kräuterquark.",
                    "potato-pancakes",
                    "gluten eier milch",
                    diet="veg",
                    weekdays=[_DI, _FR],
                ),
                dish(
                    _OFEN,
                    "13.90",
                    "Rote Bete, Möhren und kleine Kartoffeln.",
                    "roasted-veggies",
                    diet="vegan",
                ),
            ],
            "roasted-veggies",
        ),
        (
            "Beilagen",
            "beilagen",
            [
                dish(
                    "Kartoffelsalat",
                    "4.90",
                    "Mit Brühe, ohne Mayonnaise.",
                    "potato-salad",
                    "sellerie senf",
                ),
                dish(
                    "Gurkensalat",
                    "4.50",
                    "Mit Dill und Essig.",
                    "cucumber-salad",
                    "senf",
                    diet="vegan",
                ),
                dish("Bratkartoffeln", "4.90", "Mit Zwiebeln.", "spiced-potato", diet="vegan"),
                dish("Brotkorb", "3.90", "Mit Butter.", "rye-bread", "gluten milch", diet="veg"),
            ],
            "potato-salad",
        ),
        (
            "Nachtisch",
            "nachtisch",
            [
                dish(
                    "Apfelkuchen, lauwarm",
                    "6.50",
                    "Mit Puderzucker.",
                    "apple-strudel",
                    "gluten eier milch",
                    diet="veg",
                    weekdays=[_DI, _MI, _DO, _FR],
                ),
                dish(
                    "Schwarzwälder Kirschtorte",
                    "6.90",
                    "Mit Sahne und Kirschwasser.",
                    "black-forest-cake",
                    "gluten eier soja milch",
                    weekdays=[_SA, _SO],
                ),
                dish(
                    _SCHOKO,
                    "8.50",
                    "Mit frischen Beeren.",
                    "ice-cream",
                    "gluten eier soja milch",
                    diet="veg",
                ),
            ],
            "apple-strudel",
        ),
        (
            "Wein",
            "wein",
            [
                drink(
                    "Riesling, trocken",
                    "Rheingau.",
                    "weinglas-stiel-paar",
                    _glasses("6.80", "22.50"),
                    "sulfit",
                ),
                drink(
                    "Silvaner, trocken",
                    "Franken.",
                    "weinglas-stiel-paar",
                    _glasses("6.50", "21.50"),
                    "sulfit",
                ),
                drink(
                    "Grauburgunder",
                    "Baden.",
                    "wine-cellar",
                    _glasses("6.90", "23.00"),
                    "sulfit",
                ),
                drink("Spätburgunder", "Ahr.", "red-wine", _glasses("7.90", "26.50"), "sulfit"),
            ],
            "wine-cellar",
        ),
        (
            "Bier und Alkoholfreies",
            "bier-alkoholfreies",
            [
                drink("Pils vom Fass", "", "beer", _glasses("3.60", "5.20", 0.3, 0.5), "gluten"),
                drink("Dunkles vom Fass", "", "beer", _glasses("3.80", "5.40", 0.3, 0.5), "gluten"),
                drink("Weizen, alkoholfrei", "", "beer", _glasses("", "5.20", 0.3, 0.5), "gluten"),
                drink("Apfelschorle", "", "apple-juice", _glasses("3.40", "4.90", 0.3, 0.5)),
                drink(
                    "Cola",
                    "",
                    "cola-glass",
                    _glasses("3.40", "4.90", 0.3, 0.5),
                    additives="farbstoff koffeinhaltig",
                ),
                drink("Mineralwasser", "", "water-bottle", _glasses("2.90", "4.20", 0.3, 0.5)),
            ],
            "beer",
        ),
    ]


def _tables() -> list[dict]:
    """Столы держатся по два часа; половина зала начинает на полчаса позже — гость видит
    17:30, 18:00, 19:30 и 20:00."""
    early = [("11:30", "13:30"), ("17:30", "21:30")]
    late = [("12:00", "14:00"), ("18:00", "22:00")]
    room, cellar = "Gaststube", "Weinkeller"
    plan = [
        ("Tisch 1", 2, room, early, {}),
        ("Tisch 2", 2, room, late, {}),
        ("Tisch 3", 4, room, early, {}),
        ("Tisch 4", 4, room, early, {}),
        ("Tisch 5", 6, room, late, {}),
        ("Tisch 6", 4, cellar, late, {}),
        ("Tisch 7", 6, cellar, early, {}),
        ("Tisch 8", 4, "Terrasse", late, {"bookable_online": False}),
        ("Tisch 3+4", 8, room, early, {"parts": ["Tisch 3", "Tisch 4"], "min_seats": 5}),
    ]
    return [
        {
            "name": name,
            "type": "table",
            "seats": seats,
            "zone": zone,
            "windows": windows,
            "slot": 120,
            "weekdays": range(1, 7),
            **extra,
        }
        for name, seats, zone, windows, extra in plan
    ]


def _translations(label: str) -> dict:
    from .demo_i18n import t

    return {locale: text for locale in ("en", "ru", "uk", "tr") if (text := t(label, locale))}


def _menus() -> dict:
    card = {"label": "Speisekarte", "type": "archetype", "target": "catalog"}
    about = {"label": "Über uns", "type": "page", "target": "about"}
    feast = {"label": "Feiern", "type": "archetype", "target": "jobs"}
    table = {"label": "Tisch reservieren", "type": "url", "target": "/termin/tisch/"}
    sets = {"label": "Menüs", "type": "page", "target": "combos"}
    dates = {"label": "Veranstaltungen", "type": "archetype", "target": "events"}
    contact = {"label": "Anfahrt", "type": "anchor", "target": "/#kontakt"}
    offers = {"label": "Angebote", "type": "archetype", "target": "promotions"}
    gallery = {"label": "Galerie", "type": "page", "target": "gallery"}
    team = {"label": "Team", "type": "page", "target": "team"}
    reviews = {"label": "Bewertungen", "type": "page", "target": "reviews"}
    # подписи, которых нет в каталогах интерфейса, — с переводами в самом узле
    for node in (feast, sets):
        node["label_i18n"] = _translations(node["label"])
    return {
        "top": {
            "style": "panel",
            "sticky": True,
            "items": [
                card,
                {**sets, "children": [sets, offers]},
                feast,
                dates,
                {**about, "children": [about, team, gallery, reviews]},
                contact,
            ],
        },
        "footer": {
            "columns": [
                {
                    "label": "Gasthaus",
                    "label_i18n": _translations("Gasthaus"),
                    "items": [card, table, sets, offers],
                },
                {
                    "label": "Bei uns",
                    "label_i18n": _translations("Bei uns"),
                    "items": [feast, dates, about, team, gallery, reviews, contact],
                },
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                {**card, "icon": "🍽️"},
                {**table, "label": "Tisch", "icon": "📅"},
                {**feast, "icon": "🥂"},
                {"label": "Korb", "type": "archetype", "target": "orders", "icon": "🧺"},
            ],
        },
    }


_WARM = "Warme Küche mittags bis 14 Uhr und abends bis 21 Uhr. Montag ist Ruhetag."


def gasthaus_kit(base):
    """Кит гастхауса поверх `demo_kits.RESTAURANT` (тот же ключ и поддомен)."""
    from .demo_kits import demo_image

    return replace(
        base,
        label="Gasthaus Zur Linde",
        accent="#2f6b3f",
        look="speisekarte",
        bundle="speisekarte",
        menus=_menus(),
        categories=_categories(),
        featured=(_KOTELETT, _SCHNITZEL, _OFEN),
        product_courses={
            _BROT: "vorspeise",
            _PILZ: "suppe",
            _KOTELETT: "hauptgang",
            _SCHNITZEL: "hauptgang",
            _OFEN: "hauptgang",
            _SCHOKO: "dessert",
        },
        hero_image_kw="restaurant-interior",
        hero_title="Gasthaus Zur Linde",
        hero_text=_WARM,
        # выходной без блюда дня: первый экран — этот баннер с кнопкой брони
        heroes=[
            {
                "image_kw": "restaurant-interior",
                "title": "Gasthaus Zur Linde",
                "text": _WARM,
                "button_label": "Tisch reservieren",
                "button_url": "/termin/tisch/",
            }
        ],
        nav_style="panel",
        about_title="Seit 1962 in der Familie",
        about_text="Unsere Großeltern haben das Gasthaus mit sechs Tischen eröffnet. Heute kochen "
        "wir mit dem, was die Höfe rundum gerade haben: im Herbst Kürbis und Grünkohl, im Frühjahr "
        "Spargel. Die Brösel fürs Schnitzel sind von unserem Weißbrot vom Vortag.",
        opening_hours_text="Di–Sa 11:30–22:00, So 11:30–21:00, Montag Ruhetag",
        opening_hours={**{d: ("11:30", "22:00") for d in range(1, 6)}, 6: ("11:30", "21:00")},
        gallery_kw=["restaurant-interior", "wine-cellar", "restaurant-table"],
        gallery_video="",
        section_titles={},
        section_layouts={"gallery": {"preset": "cols3"}},
        section_styles={},
        section_intros={},
        sections_off=[],
        home_blocks=[
            {
                "after": "products",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": demo_image("pumpkin-soup", w=1200, h=900, lock=871),
                    "title": "Kürbis, solange er reicht",
                    "body": "Der Hokkaido kommt von einem Hof zwölf Kilometer entfernt. Wir kochen "
                    "ihn mit Schale und nehmen nur etwas Sahne.",
                },
            }
        ],
        config_patch={
            "menu_labels": True,
            "form_fields": {"anfrage": {"mode": {"site_address": "off"}}},
            "primary_module": "booking",
            "booking": {"tables": {"instant_max": 8, "online_max": 8}},
        },
        combos=[
            {
                "name": "Mittags in drei Gängen",
                "description": "Suppe oder Brot, Hauptgericht und Schokoladenkuchen.",
                "price": "27.50",
                "photos": ["saltimbocca"],
                "groups": [
                    {"label": "Vorweg", "products": [_PILZ, _BROT]},
                    {"label": "Hauptgericht", "products": [_SCHNITZEL, (_KOTELETT, "4.00"), _OFEN]},
                    {"label": "Nachtisch", "included": True, "products": [_SCHOKO]},
                ],
            },
            {
                "name": "Festmenü im Saal",
                "description": "Für Hochzeit, Taufe und Firmenessen: drei Gänge für die ganze "
                "Runde.",
                "price": "39.00",
                "per_person": True,
                "min_persons": 12,
                "event_types": ["Hochzeit", "Geburtstag", "Firmenfeier"],
                "photos": ["set-tafel-gedeckt"],
                "groups": [
                    {"label": "Vorweg", "included": True, "products": [_PILZ]},
                    {"label": "Hauptgericht", "products": [_KOTELETT, _SCHNITZEL, _OFEN]},
                    {"label": "Nachtisch", "included": True, "products": [_SCHOKO]},
                ],
            },
        ],
        promotions_spec=[
            {
                "title": "Gemüse der Woche: Ofengemüse −15 %",
                "desc": "Rote Bete, Möhren und Kartoffeln vom Hof, frisch aus dem Ofen.",
                "product": _OFEN,
                "percent": 15,
                "discount_style": "percent",
                "recurrence": "weekly",
                "ends_in_days": 7,
                "group": "Diese Woche",
                "images": ["roasted-veggies"],
            },
            {
                "title": "Zwei Schnitzel für zu Hause",
                "desc": "Zwei panierte Schnitzel mit Kartoffelsalat zum Abholen.",
                "type": "reservation",
                "new_price": "24.00",
                "available_quantity": 12,
                "discount_style": "festpreis",
                "ends_in_days": 5,
                "group": "Zum Mitnehmen",
                "images": ["schnitzel-zitrone"],
            },
        ],
        faq=[
            (
                "Kann ich einen Tisch reservieren?",
                "Ja, online ohne Konto. Bis 8 Personen bekommen Sie die Zusage sofort.",
            ),
            (
                "Gibt es Gerichte ohne Fleisch?",
                "Ja, jeden Tag. Auf der Karte filtern Sie nach „Vegetarisch“ und „Vegan“.",
            ),
            ("Darf der Hund mit?", "Gern. Sagen Sie es uns bei der Reservierung."),
        ],
        testimonials=[
            ("Familie Schmidt", "Das Schnitzel hing über den Tellerrand."),
            ("Laura K.", "Ruhiger Tisch, warme Suppe, sehr herzliche Bedienung."),
        ],
        reviews_seed=[
            (5, "Das Schnitzel hing über den Tellerrand.", "rs.schmidt@example.com"),
            (5, "Ruhiger Tisch und sehr herzliche Bedienung.", "rs.laura@example.com"),
            (4, "Gute Küche, am Samstag besser reservieren.", "rs.mehmet@example.com"),
        ],
        process=[],
        team=[
            ("Anna Brandt", "Küche", "chef-woman"),
            ("Jonas Brandt", "Gäste und Wein", "waiter-man"),
        ],
        trust={},
        usp=[],
        cta={},
        events=[
            {
                "title": title,
                "in_days": in_days,
                "hour": hour,
                "duration_hours": 3,
                "capacity": capacity,
                "price": price,
                "photos": [photo],
            }
            for title, in_days, hour, capacity, price, photo in (
                ("Weinprobe im Keller", 12, 19, 20, "35", "weinglas-stiel-paar"),
                ("Skatabend in der Gaststube", 5, 19, 24, "0", "restaurant-interior"),
                ("Kochkurs: Klöße und Rotkohl", 20, 17, 12, "49", "roasted-potato"),
            )
        ],
        delivery={},
        loyalty={"label": "Stempelkarte", "stamps": 10, "reward": "1 Nachtisch gratis"},
        resources=_tables(),
        table_bookings=[
            (0, "11:30", "Tisch 3", "Familie Klein", 4, False),
            (0, "12:00", "Tisch 2", "Sara Hoff", 2, False),
            (0, "17:30", "Tisch 7", "Jonas Weber", 5, False),
            (0, "19:30", "Tisch 3+4", "Geburtstag Becker", 7, False),
            (0, "20:00", "Tisch 5", "Lena Brandt", 5, False),
            (1, "18:00", "Tisch 6", "Mia Schulz", 3, False),
            (1, "19:30", "Tisch 3+4", "Firmenfeier Nord", 10, True),
        ],
    )
