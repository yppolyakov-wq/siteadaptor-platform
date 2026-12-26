"""FB-34.60.9: демо устройства «Mittagstisch» — индийская обеденная кухня «Rasoi».

Город и улица настоящие, заведение выдумано. Не показаны вещи без правил в системе: меню следующей
недели, один заказ на несколько дней и Pfand (план §6, шаги .14 и .16). Аллергены блюда — вместе с
рисом, райтой и салатом: гость получает полный поднос."""

from __future__ import annotations

from .demo_pizzeria import dish, drink, tables

LUNCH = ("11:30", "14:30")
WORKDAYS = range(5)
#: Без острого — как готовят для всех; острее — по желанию, цена и аллергены те же.
_SPICE = "Schärfer?"


def _spice() -> list[dict]:
    from .demo_kits import _mg

    return [_mg(_SPICE, [("mittel", "0.00"), ("scharf", "0.00")])]


def _of_the_day(day: int, name, price, desc, img, allergens="", *, lead=False, **kw):
    return dish(
        name,
        price,
        desc,
        img,
        allergens,
        weekdays=[day],
        badge="tagesgericht" if lead else "",
        modifiers=_spice(),
        **kw,
    )


def _rasoi_categories() -> list:
    today = dict(lead=True)
    return [
        (
            "Tagesgerichte",
            "tagesgerichte",
            [
                _of_the_day(
                    0,
                    "Palak Dal",
                    "8.90",
                    "Spinat und gelbe Linsen, cremig gekocht. Mit Reis, Raita und Salat.",
                    "spinach-sauce",
                    "milch",
                    diet="veg",
                    **today,
                ),
                _of_the_day(
                    0,
                    "Huhn Korma",
                    "10.90",
                    "Huhn mit Cashew und Joghurt. Mit Reis, Raita und Salat.",
                    "",
                    "milch schalenfruechte",
                ),
                _of_the_day(
                    1,
                    "Aloo Jeera",
                    "8.90",
                    "Kartoffeln mit Kreuzkümmel und Kurkuma. Mit Reis, Tomaten-Chutney und Salat.",
                    "spiced-potato",
                    "senf",
                    diet="vegan",
                    **today,
                ),
                _of_the_day(
                    1,
                    "Keema Matar",
                    "10.90",
                    "Rinderhack mit Erbsen. Mit Reis, Raita und Salat.",
                    "",
                    "milch",
                ),
                _of_the_day(
                    2,
                    "Dal Makhani",
                    "9.50",
                    "Schwarze Linsen, über Nacht gekocht. Mit Reis, Raita und Salat.",
                    "dal-soup",
                    "milch",
                    diet="veg",
                    **today,
                ),
                _of_the_day(
                    2,
                    "Butter Chicken",
                    "11.50",
                    "Huhn in Tomate und Butter. Mit Reis, Raita und Salat.",
                    "",
                    "milch schalenfruechte",
                ),
                _of_the_day(
                    3,
                    "Chana Masala",
                    "9.50",
                    "Kichererbsen mit Tomate, Ingwer und Koriander. Mit Reis, Tomaten-Chutney "
                    "und Salat.",
                    "chickpea-ragout",
                    "senf",
                    diet="vegan",
                    **today,
                ),
                _of_the_day(
                    3,
                    "Fischcurry Goa",
                    "11.90",
                    "Seelachs in Kokosmilch. Mit Reis, Raita und Salat.",
                    "",
                    "fisch senf milch",
                ),
                _of_the_day(
                    4,
                    "Jalfrezi mit Seitan",
                    "10.50",
                    "Seitan, Paprika und Zwiebel, kräftig gewürzt. Mit Reis, Tomaten-Chutney "
                    "und Salat.",
                    "seitan-sauce",
                    "gluten soja",
                    diet="vegan",
                    **today,
                ),
                _of_the_day(
                    4,
                    "Lamm Rogan Josh",
                    "12.50",
                    "Lamm, mit Joghurt geschmort. Mit Reis, Raita und Salat.",
                    "",
                    "milch",
                ),
            ],
            "dal-soup",
        ),
        (
            "Immer da",
            "immer-da",
            [
                dish(
                    "Tandoori-Hähnchen",
                    "11.90",
                    "In Joghurt mariniert, mit Zwiebel und Limette.",
                    "grill-plate",
                    "milch senf",
                ),
                dish(
                    "Gemüse-Pulao",
                    "8.90",
                    "Basmatireis mit Kurkuma und Erbsen.",
                    "plov-pilaf",
                    diet="vegan",
                ),
                dish(
                    "Zwiebel-Pakora",
                    "4.50",
                    "In Kichererbsenteig gebacken, mit Mango-Chutney.",
                    "pakora-fried",
                    "senf",
                    diet="vegan",
                    additives="konservierungsstoff",
                ),
                dish(
                    "Gemüse-Pakora",
                    "6.90",
                    "Kartoffel, Blumenkohl und Peperoni, zum Teilen.",
                    "vegetable-pakora",
                    "senf",
                    diet="vegan",
                    additives="konservierungsstoff",
                ),
                dish(
                    "Extra Raita",
                    "1.50",
                    "Joghurt, Gurke und Minze.",
                    "raita-soup",
                    "milch",
                    diet="veg",
                ),
            ],
            "vegetable-pakora",
        ),
        (
            "Getränke",
            "getraenke",
            [
                drink("Nimbu Pani, 0,3 l", "3.50", 0.3, "lemonade"),
                {**drink("Beeren-Lassi, 0,3 l", "4.20", 0.3, "smoothie"), "allergens": ["milch"]},
                drink("Gewürztee, 0,3 l", "2.80", 0.3, "herbal-tea"),
                drink("Mineralwasser, 0,25 l", "2.50", 0.25, "water-bottle"),
            ],
            "lemonade",
        ),
    ]


def _menus() -> dict:
    from .demo_theke import _translated

    week = {"label": "Wochenkarte", "type": "archetype", "target": "catalog"}
    always = {"label": "Immer da", "type": "anchor", "target": "/#immer-da"}
    table = {"label": "Tisch am Mittag", "type": "url", "target": "/termin/tisch/"}
    office = {"label": "Fürs Büro", "type": "url", "target": "/anfrage/"}
    contact = {"label": "Anfahrt", "type": "anchor", "target": "/#kontakt"}
    about = {"label": "Über uns", "type": "page", "target": "about"}
    return _translated(
        {
            "top": {
                "style": "panel",
                "sticky": True,
                "items": [week, always, table, office, contact],
            },
            "footer": {
                "columns": [
                    {**week, "items": [week, always]},
                    {**about, "items": [table, office, contact]},
                ]
            },
            "bottom": {
                "enabled": True,
                "items": [
                    {**week, "label": "Woche", "icon": "🍛"},
                    {**table, "label": "Tisch", "icon": "📅"},
                    {"label": "Korb", "type": "archetype", "target": "orders", "icon": "🧺"},
                ],
            },
        }
    )


def rasoi_kit(kit_cls):
    title = "Jeden Mittag ein anderes Gericht"
    text = "Reis, Salat und Raita oder Chutney sind immer dabei."
    rooms = [{**table, "slot": 60} for table in tables((LUNCH,), WORKDAYS)]
    return kit_cls(
        key="lunch_kitchen",
        label="Rasoi",
        business_type="restaurant",
        accent="#0b5d5f",
        subdomain="rasoi",
        look="mittagstisch",
        bundle="mittagstisch",
        hero_image_kw="dal-soup",
        hero_title=title,
        hero_text=text,
        heroes=[{"image_kw": "dal-soup", "title": title, "text": text}],
        nav_style="panel",
        menus=_menus(),
        categories=_rasoi_categories(),
        featured=("Tandoori-Hähnchen", "Gemüse-Pulao", "Zwiebel-Pakora", "Gemüse-Pakora"),
        promo_count=0,
        address="Futterstraße 9, 99084 Erfurt",
        city="Erfurt",
        opening_hours_text="Samstag und Sonntag geschlossen.",
        opening_hours=dict.fromkeys(WORKDAYS, LUNCH),
        enable_modules=["orders", "booking", "loyalty", "jobs"],
        shipping=[{"kind": "pickup"}],
        loyalty={
            "label": "Zehnmal gegessen, einmal geschenkt",
            "stamps": 10,
            "reward": "ein Tagesgericht",
        },
        section_titles={"products": "Immer da"},
        section_intros={"products": "Jeden Mittag, solange die Küche offen ist."},
        section_limits={"products": 4},
        cta={
            "title": "Mittag fürs Büro",
            "text": "Ab sechs Essen stellen wir alles beschriftet bereit: Name, Gericht, Schärfe.\n"
            "6 bis 15 Essen: bis 10 Uhr am selben Tag.\nAb 16 Essen: am Vortag.",
            "button_label": "Fürs Büro anfragen",
            "button_url": "/anfrage/",
        },
        home_blocks=[
            {
                "after": "hero",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/cucumber-raita.webp",
                    "title": "Ein Preis, ein voller Teller",
                    "body": "Zu jedem Tagesgericht gehören Reis, Raita und Salat. Vegane Gerichte "
                    "kommen mit Tomaten-Chutney statt Raita. Nachschlag beim Reis kostet nichts.",
                },
            },
            {
                "after": "cta",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/ayurveda-spices.webp",
                    "title": "Gewürze rösten wir jeden Morgen",
                    "body": "Rasoi heißt Küche. Kreuzkümmel, Koriander und Nelke kommen um acht in "
                    "die Pfanne, um halb zwölf auf Ihren Teller. Scharf wird es nur, wenn Sie es "
                    "sagen.",
                },
            },
        ],
        about_title="Rasoi in der Futterstraße",
        about_text="Eine kleine Mittagsküche mit 22 Plätzen. Gekocht wird, was auf der Wochenkarte "
        "steht, und wenn der Topf leer ist, ist er leer.",
        faq=[
            (
                "Bis wann kann ich bestellen?",
                "Bis 20 Minuten vor der Abholung. Für später in der Woche jederzeit.",
            ),
            (
                "Ich habe eine starke Allergie. Was tun?",
                "Rufen Sie uns bitte vor der Bestellung an.",
            ),
        ],
        config_patch={
            "menu_labels": True,
            "catalog_title": "Die Woche auf einen Blick",
            "catalog_intro": "Jeden Tag kochen wir zwei Gerichte frisch. Reis, Salat und Raita "
            "oder Chutney sind dabei.",
            "pickup_slots": {"on": True, "step": 15, "capacity": 6, "lead": 20, "days": 7},
            "booking": {"tables": {"instant_max": 6, "online_max": 6}},
        },
        sections_off=["reviews", "promotions", "gallery", "team"],
        resources=rooms,
        seed_records=True,
    )
