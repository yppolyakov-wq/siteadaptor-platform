"""FB-34.60.10.7: демо устройства «Abend» — стейкхаус «Abendrot» в Мюнстере (макет C).

Город и улица настоящие, заведение и имена выдуманы. Не показано то, для чего в системе нет правил:
выбор зала, срок отмены, время подачи блюд и еда вместе с бронью (план §6)."""

from __future__ import annotations

from .demo_pizzeria import dish, drink, tables

EVENING = ("17:00", "23:30")
DAYS = range(1, 6)  # Sonntag und Montag Ruhetag
#: Стол на два с половиной часа, начинать можно каждые полчаса: окна сдвинуты на полчаса.
SEATINGS = (
    ("17:00", "22:00"),
    ("17:30", "22:30"),
    ("18:00", "23:00"),
    ("18:30", "23:30"),
    ("19:00", "21:30"),
)
WEIGHTS = ("200 g", "300 g", "400 g")
#: Рисунок среза — `static/demo/photos/garstufe-*.webp`, наши.
DONENESS = (
    ("Rare, innen rot und kühl", "garstufe-rare"),
    ("Medium rare, innen rot und warm", "garstufe-medium-rare"),
    ("Medium, innen rosa", "garstufe-medium"),
    ("Medium well, ein Hauch rosa", "garstufe-medium-well"),
    ("Durch, ohne Rosa", "garstufe-durch"),
)
_VITELLO, _SPARGEL = "Vitello tonnato", "Spargel im Speckmantel"
_SALTIMBOCCA, _CRUMBLE = "Saltimbocca", "Warmer Beerencrumble"


def _choices() -> list[dict]:
    from .demo_kits import _mg

    return [
        _mg("Wie gebraten?", [(name, "0.00", photo) for name, photo in DONENESS], min=1),
        _mg(
            "Beilage, eine ist dabei",
            [
                ("Röstkartoffeln", "0.00"),
                ("Süßkartoffeln", "0.00"),
                ("Ofengemüse", "0.00"),
                ("Grüner Salat", "0.00"),
            ],
            min=1,
        ),
        _mg("Soße dazu", [("Pilzrahmsoße", "3.90")]),
    ]


def _steak(name, desc, prices, img=""):
    sizes = list(zip(WEIGHTS, prices, strict=True))
    return dish(name, prices[0], desc, img, "milch", variants=sizes, modifiers=_choices())


def _wine(name, desc, *prices):
    item = drink(name, prices[0], 0.1, "")
    item["desc"], item["allergens"] = desc, ["sulfit"]
    item["variants"] = [
        {"label": label, "price": price, "content": litres}
        for label, litres, price in zip(
            ("0,1 l", "0,2 l", "0,75 l"), (0.1, 0.2, 0.75), prices, strict=True
        )
    ]
    return item


def _categories() -> list:
    return [
        (
            "Vom Rost",
            "vom-rost",
            [
                _steak(
                    "Filet",
                    "Mager und sehr zart. Mit Kräuterbutter.",
                    ("34.50", "48.50", "62.00"),
                    "beef-filet",
                ),
                _steak(
                    "Entrecôte",
                    "Kräftig, mit Fettauge. Mit Kräuterbutter.",
                    ("28.50", "38.50", "48.50"),
                    "steak",
                ),
                _steak(
                    "Rumpsteak",
                    "Kernig, mit Fettrand. Mit Kräuterbutter.",
                    ("24.50", "33.50", "42.50"),
                ),
                _steak(
                    "Hüftsteak",
                    "Mager und herzhaft. Mit Kräuterbutter.",
                    ("21.50", "29.50", "37.50"),
                ),
                dish(
                    _SALTIMBOCCA,
                    "26.50",
                    "Kalb mit Schinken und Salbei, dazu Kartoffeln.",
                    "saltimbocca",
                    "milch sulfit",
                    additives="konservierungsstoff antioxidationsmittel",
                ),
                dish(
                    "Lachsfilet",
                    "25.50",
                    "Mit Sesam glasiert, scharf angebraten.",
                    "salmon-fish",
                    "fisch soja sesam",
                ),
                dish(
                    "Hähnchen mit Limette",
                    "19.50",
                    "In Kräutern mariniert, mit roten Zwiebeln.",
                    "grill-plate",
                    "senf",
                ),
            ],
            "grill-bbq",
        ),
        (
            "Vorweg",
            "vorweg",
            [
                dish(
                    _VITELLO,
                    "14.50",
                    "Kalb, dünn geschnitten, mit Thunfischcreme.",
                    "vitello",
                    "eier fisch milch senf",
                ),
                dish(
                    _SPARGEL,
                    "12.90",
                    "Grüner Spargel, direkt vom Rost.",
                    "bacon-skewer",
                    additives="konservierungsstoff antioxidationsmittel",
                ),
                dish(
                    "Bruschetta",
                    "8.90",
                    "Geröstetes Brot mit Tomate und Basilikum.",
                    "bruschetta",
                    "gluten",
                    diet="vegan",
                ),
            ],
            "vitello",
        ),
        (
            "Beilagen und Soßen",
            "beilagen",
            [
                dish("Röstkartoffeln", "4.90", "", "spiced-potato", diet="vegan"),
                dish("Süßkartoffeln", "5.50", "", "roasted-potato", diet="vegan"),
                dish(
                    "Grünkohl Caesar",
                    "6.90",
                    "",
                    "caesar-salad",
                    "gluten eier fisch milch senf",
                ),
                dish("Ofengemüse", "5.90", "", "roasted-veggies", diet="vegan"),
                dish("Pilzrahmsoße", "3.90", "", "mushroom-sauce", "milch sulfit", diet="veg"),
                dish("Kräuterbrot", "4.50", "", "garlic-bread", "gluten milch", diet="veg"),
            ],
            "spiced-potato",
        ),
        (
            "Zum Schluss",
            "zum-schluss",
            [
                dish(
                    _CRUMBLE,
                    "9.50",
                    "Mit Vanilleeis und Brombeeren.",
                    "ice-cream",
                    "gluten eier milch",
                    diet="veg",
                ),
                dish(
                    "Schokoladenkuchen",
                    "7.90",
                    "Mit Schokoladenguss.",
                    "chocolate-cake",
                    "gluten eier soja milch",
                    diet="veg",
                ),
            ],
            "chocolate-cake",
        ),
        (
            "Weine",
            "weine",
            [
                _wine(
                    "Weißburgunder trocken", "Pfalz, zu Vitello und Fisch", "4.90", "9.20", "32.00"
                ),
                _wine("Silvaner trocken", "Franken, zu Spargel", "4.70", "8.90", "31.00"),
                _wine("Spätburgunder", "Baden, zu Filet und Kalb", "5.90", "11.20", "39.00"),
                _wine("Lemberger", "Württemberg, zu Entrecôte", "5.60", "10.60", "37.00"),
            ],
            "red-wine",
        ),
        (
            "Ohne Alkohol",
            "ohne-alkohol",
            [
                drink("Mineralwasser, 0,75 l", "6.50", 0.75, ""),
                drink("Apfelsaft aus dem Münsterland, 0,3 l", "3.90", 0.3, ""),
            ],
            "apple-juice",
        ),
    ]


def _menus() -> dict:
    from .demo_theke import _translated

    table = {"label": "Tisch reservieren", "type": "url", "target": "/termin/tisch/"}
    card = {"label": "Karte", "type": "archetype", "target": "catalog"}
    menu = {"label": "Vier Gänge", "type": "page", "target": "combos"}
    wine = {"label": "Weine", "type": "url", "target": "/sortiment/weine/"}
    feast = {"label": "Feiern", "type": "url", "target": "/anfrage/"}
    house = {"label": "Haus und Weg", "type": "anchor", "target": "/#kontakt"}
    team = {"label": "Unser Team", "type": "page", "target": "team"}
    places = {"label": "Galerie", "type": "page", "target": "gallery"}
    about = {"label": "Über uns", "type": "page", "target": "about"}
    return _translated(
        {
            "top": {
                "style": "panel",
                "sticky": True,
                "items": [
                    table,
                    card,
                    menu,
                    wine,
                    feast,
                    {**about, "children": [about, team, places, house]},
                ],
            },
            "footer": {
                "columns": [
                    {**table, "items": [table, card, menu, wine]},
                    {**about, "items": [about, team, places, feast, house]},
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


#: Подписи фото зала — на всех языках: у галереи нет своих переводов.
_PLACES = (
    (
        "cafe-interior",
        "Am Fenster: Tische für zwei bis vier",
        "By the window: tables for two to four",
        "У окна: столы на двоих и до четырёх",
        "Біля вікна: столи на двох і до чотирьох",
        "Pencere kenarı: iki ila dört kişilik masalar",
    ),
    (
        "terrace",
        "Terrasse: bei trockenem Wetter, Decken liegen bereit",
        "Terrace: in dry weather, blankets are ready",
        "Терраса: в сухую погоду, пледы уже ждут",
        "Тераса: у суху погоду, пледи вже чекають",
        "Teras: kuru havada, battaniyeler hazır",
    ),
    (
        "wine-restaurant",
        "Nah am Rost: die lange Tafel, auch für große Runden",
        "Near the grill: the long table, for big groups too",
        "Рядом с грилем: длинный стол, и для больших компаний",
        "Поруч із грилем: довгий стіл, і для великих компаній",
        "Izgaranın yanı: uzun masa, kalabalıklar için de",
    ),
)


def _places() -> list[dict]:
    codes = ("de", "en", "ru", "uk", "tr")
    return [
        {
            "url": f"/static/demo/photos/{photo}.webp",
            "alt": dict(zip(codes, words, strict=True)),
            "is_primary": n == 0,
            "sort_order": n,
        }
        for n, (photo, *words) in enumerate(_PLACES)
    ]


def abendrot_kit(kit_cls):
    hero = {
        "title": "Ihr Abend am Feuer. Wann passt es?",
        "text": "Steaks vom offenen Rost am Hafen von Münster. Sie wählen Stück und Gewicht, "
        "wir braten auf den Punkt.",
    }
    return kit_cls(
        key="steak_evening",
        label="Abendrot",
        business_type="restaurant",
        accent="#7b1d46",
        subdomain="abendrot",
        look="abend",
        bundle="abend",
        hero_image_kw="beef-filet",
        hero_title=hero["title"],
        hero_text=hero["text"],
        heroes=[{"image_kw": "beef-filet", **hero}],
        menus=_menus(),
        nav_style="panel",
        categories=_categories(),
        featured=("Filet", "Entrecôte", "Lachsfilet"),
        promo_count=0,
        combos=[
            {
                "name": "Ein Abend in vier Gängen",
                "description": "Das Menü kommt in Ihrem Tempo.",
                "price": "62.00",
                "per_person": True,
                "min_persons": 2,
                "photos": ["saltimbocca"],
                "groups": [
                    {"label": label, "included": True, "products": [name]}
                    for label, name in (
                        ("Vorspeise", _VITELLO),
                        ("Zwischengang", _SPARGEL),
                        ("Hauptgang", _SALTIMBOCCA),
                        ("Dessert", _CRUMBLE),
                    )
                ],
            }
        ],
        address="Hafenweg 31, 48155 Münster",
        city="Münster",
        opening_hours_text="Di–Sa 17:00–23:30, Sonntag und Montag Ruhetag",
        opening_hours=dict.fromkeys(DAYS, EVENING),
        enable_modules=["orders", "booking", "jobs"],
        shipping=[{"kind": "pickup"}],
        section_titles={"products": "Erst das Stück, dann das Gewicht"},
        section_intros={
            "products": "Zu jedem Steak gehören Kräuterbutter und eine Beilage nach Wahl. "
            "Gewogen wird roh, gebraten ist es etwa ein Viertel leichter."
        },
        about_title="Zwei Leute, ein offener Rost",
        about_text="Henrik steht am Feuer, Clara am Empfang. Allergie, Geburtstag oder ein ruhiger "
        "Tisch: Schreiben Sie es bei der Reservierung dazu. Clara liest jede Nachricht vor dem "
        "Abend.",
        team=[
            ("Henrik Voss", "steht am Rost", "butcher-man"),
            ("Clara Voss", "empfängt Sie und kennt die Weine", "receptionist-woman"),
        ],
        faq=[
            (
                "Kann ich ohne Reservierung kommen?",
                "Gern, wenn ein Tisch frei ist. Freitag und Samstag besser vorher reservieren.",
            ),
            (
                "Wie wird das Steak gewogen?",
                "Roh. Beim Braten verliert es etwa ein Viertel.",
            ),
            (
                "Gibt es etwas ohne Fleisch?",
                "Ja: Bruschetta, Ofengemüse und Kartoffeln sind vegan.",
            ),
        ],
        config_patch={
            "menu_labels": True,
            "primary_module": "booking",
            "catalog_title": "Die Karte am Abend",
            "gallery": _places(),
            "pickup_slots": {"on": True, "step": 30, "capacity": 4, "lead": 45, "days": 7},
            "booking": {"tables": {"instant_max": 6, "online_max": 6}},
        },
        section_layouts={"categories": {"preset": "cols3"}},
        sections_off=["reviews", "promotions"],
        resources=[{**table, "slot": 150} for table in tables(SEATINGS, DAYS)],
        seed_records=True,
    )
