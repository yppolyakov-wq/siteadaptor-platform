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


def _menus(table_label="Tisch am Mittag", office_label="Fürs Büro", icon="🍛") -> dict:
    from .demo_theke import _translated

    week = {"label": "Wochenkarte", "type": "archetype", "target": "catalog"}
    always = {"label": "Immer da", "type": "anchor", "target": "/#immer-da"}
    table = {"label": table_label, "type": "url", "target": "/termin/tisch/"}
    office = {"label": office_label, "type": "url", "target": "/anfrage/"}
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
                    {**week, "label": "Woche", "icon": icon},
                    {**table, "label": "Tisch", "icon": "📅"},
                    {"label": "Korb", "type": "archetype", "target": "orders", "icon": "🧺"},
                ],
            },
        }
    )


def _kitchen(kit_cls, *, look, title, text, photo, blocks, stamps, cta, **own):
    """Общее двух обеденных кухонь: часы, окна самовывоза, столы на час, карта штампов."""
    return kit_cls(
        business_type="restaurant",
        look=look,
        bundle=look,
        hero_image_kw=photo,
        hero_title=title,
        hero_text=text,
        heroes=[{"image_kw": photo, "title": title, "text": text}],
        nav_style="panel",
        promo_count=0,
        opening_hours_text="Samstag und Sonntag geschlossen.",
        opening_hours=dict.fromkeys(WORKDAYS, LUNCH),
        enable_modules=["orders", "booking", "loyalty", "jobs"],
        shipping=[{"kind": "pickup"}],
        loyalty={"label": stamps, "stamps": 10, "reward": "ein Tagesgericht"},
        section_titles={"products": "Immer da"},
        section_intros={"products": "Jeden Mittag, solange die Küche offen ist."},
        section_limits={"products": 4},
        cta={**cta, "button_url": "/anfrage/"},
        home_blocks=[
            {
                "after": after,
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": f"/static/demo/photos/{img}.webp",
                    "title": block_title,
                    "body": body,
                },
            }
            for after, img, block_title, body in blocks
        ],
        faq=_FAQ,
        config_patch={
            "menu_labels": True,
            "catalog_title": "Die Woche auf einen Blick",
            "catalog_intro": own.pop("week_intro"),
            "pickup_slots": {"on": True, "step": 15, "capacity": 6, "lead": 20, "days": 7},
            "booking": {"tables": {"instant_max": 6, "online_max": 6}},
        },
        sections_off=["reviews", "promotions", "gallery", "team"],
        resources=[{**table, "slot": 60} for table in tables((LUNCH,), WORKDAYS)],
        seed_records=True,
        **own,
    )


_FAQ = [
    (
        "Bis wann kann ich bestellen?",
        "Bis 20 Minuten vor der Abholung. Für später in der Woche jederzeit.",
    ),
    ("Ich habe eine starke Allergie. Was tun?", "Rufen Sie uns bitte vor der Bestellung an."),
]


def rasoi_kit(kit_cls):
    return _kitchen(
        kit_cls,
        key="lunch_kitchen",
        label="Rasoi",
        accent="#0b5d5f",
        subdomain="rasoi",
        look="mittagstisch",
        title="Jeden Mittag ein anderes Gericht",
        text="Reis, Salat und Raita oder Chutney sind immer dabei.",
        photo="dal-soup",
        menus=_menus(),
        categories=_rasoi_categories(),
        featured=("Tandoori-Hähnchen", "Gemüse-Pulao", "Zwiebel-Pakora", "Gemüse-Pakora"),
        address="Futterstraße 9, 99084 Erfurt",
        city="Erfurt",
        stamps="Zehnmal gegessen, einmal geschenkt",
        week_intro="Jeden Tag kochen wir zwei Gerichte frisch. Reis, Salat und Raita "
        "oder Chutney sind dabei.",
        cta={
            "title": "Mittag fürs Büro",
            "text": "Ab sechs Essen stellen wir alles beschriftet bereit: Name, Gericht, Schärfe.\n"
            "6 bis 15 Essen: bis 10 Uhr am selben Tag.\nAb 16 Essen: am Vortag.",
            "button_label": "Fürs Büro anfragen",
        },
        blocks=(
            (
                "hero",
                "cucumber-raita",
                "Ein Preis, ein voller Teller",
                "Zu jedem Tagesgericht gehören Reis, Raita und Salat. Vegane Gerichte kommen mit "
                "Tomaten-Chutney statt Raita. Nachschlag beim Reis kostet nichts.",
            ),
            (
                "cta",
                "ayurveda-spices",
                "Gewürze rösten wir jeden Morgen",
                "Rasoi heißt Küche. Kreuzkümmel, Koriander und Nelke kommen um acht in die Pfanne, "
                "um halb zwölf auf Ihren Teller. Scharf wird es nur, wenn Sie es sagen.",
            ),
        ),
        about_title="Rasoi in der Futterstraße",
        about_text="Eine kleine Mittagsküche mit 22 Plätzen. Gekocht wird, was auf der Wochenkarte "
        "steht, und wenn der Topf leer ist, ist er leer.",
    )


# --- «Erbsenzeit»: веганская обеденная кухня, тема «vegan» (FB-34.60.9a) -------------------------
#: Хлеб к блюду — не в порции: он вносил бы глютен в каждое блюдо недели.


def _vegan(name, price, desc, img, allergens="", *, day=None, **kw):
    if day is not None:
        kw |= {"weekdays": [day], "badge": "tagesgericht"}
    return dish(name, price, desc, img, allergens, diet="vegan", **kw)


def _vegan_drink(*args):
    return {**drink(*args), "diets": ["vegan", "vegetarisch"]}


def _erbsen_categories() -> list:
    return [
        (
            "Tagesgerichte",
            "tagesgerichte",
            [
                _vegan(
                    "Ofengemüse mit Senfsoße",
                    "9.20",
                    "Rote Bete, Karotte und Kartoffel aus dem Ofen. Mit kleinem Salat.",
                    "roasted-veggies",
                    "senf",
                    day=0,
                ),
                _vegan(
                    "Grüne Kohlpfanne",
                    "9.20",
                    "Brokkoli und Kohl, in Sojasoße gebraten. Mit kleinem Salat.",
                    "broccoli-ragout",
                    "gluten soja",
                    day=1,
                ),
                _vegan(
                    "Linsenbratling",
                    "9.80",
                    "Knusprig gebraten, mit Kichererbsen, Rotkohlsalat und Kräuterdip aus Sojajoghurt.",
                    "vegan-food",
                    "gluten soja sesam",
                    day=2,
                ),
                _vegan(
                    "Kürbissuppe",
                    "8.40",
                    "Hokkaido mit Schale gekocht, Kürbiskerne obendrauf. Mit kleinem Salat.",
                    "pumpkin-soup",
                    "sellerie",
                    day=3,
                ),
                _vegan(
                    "Paprikapfanne",
                    "9.20",
                    "Paprika, Tomate und Kartoffel, langsam geschmort. Mit kleinem Salat.",
                    "ragout-red",
                    day=4,
                ),
            ],
            "vegan-food",
        ),
        (
            "Immer da",
            "immer-da",
            [
                _vegan(
                    "Süßkartoffel-Burger",
                    "8.90",
                    "Im Körnerbrötchen, mit Karottensalat.",
                    "vegan-burger",
                    "gluten sesam",
                ),
                _vegan(
                    "Falafel-Teller",
                    "9.40",
                    "Mit Petersiliensalat, Fladenbrot und Sesamsoße.",
                    "vegan-pita",
                    "gluten sesam",
                    additives="konservierungsstoff",
                ),
                _vegan(
                    "Pita mit Soja-Köfte",
                    "8.60",
                    "Zwei Taschen, Granatapfel und Knoblauchsoße aus Soja.",
                    "vegan-kofta",
                    "gluten soja",
                ),
                _vegan(
                    "Zimtschnecke",
                    "3.20",
                    "Aus Hefeteig mit Haferdrink, jeden Morgen gebacken.",
                    "vegan-cinnamon-roll",
                    "gluten",
                ),
                _vegan(
                    "Beerenkuchen",
                    "3.80",
                    "Aus Cashewcreme, ohne Backen.",
                    "vegan-cake",
                    "schalenfruechte",
                ),
                _vegan(
                    "Zwei Scheiben Roggenbrot",
                    "0.90",
                    "Von der Bäckerei um die Ecke.",
                    "rye-bread",
                    "gluten",
                ),
            ],
            "vegan-burger",
        ),
        (
            "Getränke",
            "getraenke",
            [
                _vegan_drink("Zitronenlimonade, 0,3 l", "3.20", 0.3, "lemonade"),
                _vegan_drink("Gewürztee, 0,3 l", "2.80", 0.3, "herbal-tea"),
                _vegan_drink("Mineralwasser, 0,25 l", "2.50", 0.25, "water-bottle"),
            ],
            "lemonade",
        ),
    ]


def erbsen_kit(kit_cls):
    return _kitchen(
        kit_cls,
        key="vegan_lunch",
        label="Erbsenzeit",
        accent="#ff8138",
        subdomain="erbsenzeit",
        look="vegan",
        title="Jeden Mittag ein anderes Gericht",
        text="Hier ist alles vegan. Ein kleiner Salat ist immer dabei.",
        photo="vegan-food",
        menus=_menus("Hier essen", "Für Teams", "🫛"),
        categories=_erbsen_categories(),
        featured=(
            "Süßkartoffel-Burger",
            "Falafel-Teller",
            "Pita mit Soja-Köfte",
            "Zimtschnecke",
        ),
        address="Burgstraße 21, 37073 Göttingen",
        city="Göttingen",
        stamps="Zehn Erbsen, ein Essen",
        week_intro="Jeden Tag ein Gericht, frisch gekocht. Ein kleiner Salat ist dabei.",
        cta={
            "title": "Mittag fürs Team",
            "text": "Ab sechs Essen beschriften wir jede Schale mit Name und Allergenen.\n"
            "6 bis 15 Essen: bis 10 Uhr am selben Tag.\nAb 16 Essen: am Vortag.",
            "button_label": "Für ein Team anfragen",
        },
        blocks=(
            (
                "hero",
                "cucumber-salad",
                "Der Salat gehört dazu",
                "Zu jedem Tagesgericht gibt es einen kleinen Salat. Wer Brot mag, nimmt "
                "Roggenbrot dazu, wer noch Platz hat, ein Stück Kuchen.",
            ),
            (
                "cta",
                "vegetable-box",
                "Erst kommt die Kiste, dann der Plan",
                "Am Freitag sagt uns der Markt, was gut ist. Danach schreiben wir die nächste "
                "Woche. Deshalb steht hier selten zweimal dasselbe.",
            ),
        ),
        about_title="Erbsenzeit in der Burgstraße",
        about_text="Eine kleine Mittagsküche mit 22 Plätzen. Fleisch, Fisch, Milch und Eier kaufen "
        "wir nicht ein.",
    )
