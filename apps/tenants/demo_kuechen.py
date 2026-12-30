"""FB-34.60.8: три демо на устройстве «Lieferung» — бургерная, суши и фалафель. Кухня меняет тему,
меню и тексты; разметка страниц — та же, что у «Nonna Pia» (`demo_pizzeria.py`).

Города и улицы настоящие, заведения выдуманы. Pfand не показан: шаг ждёт юриста. Выбор, который
меняет аллергены, в блюде только такой, чьи буквы уже стоят у самого блюда (полный список)."""

from __future__ import annotations

from .demo_pizzeria import dish, drink, menus, tables

CURED = "konservierungsstoff antioxidationsmittel"
WATER = ("Mineralwasser, 0,5 l", "2.90", 0.5, "water-bottle")
COLA = ("Cola, 0,33 l", "2.80", 0.33, "cola-glass", "farbstoff koffeinhaltig")
#: Столы — только в часы работы: (окна, дни недели)
ROOM_ALL_DAY = (("11:30", "13:30"), ("17:30", "21:30"))
_EVENINGS = (("17:30", "21:30"),), range(1, 7)
_FAQ = [
    (
        "Kann ich selbst abholen?",
        "Ja, ohne Mindestbestellwert. Wählen Sie bei der Bestellung „Selbst abholen“.",
    ),
    ("Ich habe eine starke Allergie. Was tun?", "Rufen Sie uns bitte vor der Bestellung an."),
]


def _delivery(area: str, rows, free_cents: int) -> dict:
    """Зоны (PLZ, доставка, минимум) → настройки доставки и два способа: курьер и самовывоз."""
    zones = [
        {"plz": plz, "fee_cents": fee, "free_cents": free_cents, "min_cents": least}
        for plz, fee, least in rows
    ]
    fee, least = max(z["fee_cents"] for z in zones), max(z["min_cents"] for z in zones)
    return {
        "delivery": {
            "enabled": True,
            "fee_cents": fee,
            "free_cents": free_cents,
            "min_cents": least,
            "pickup_min_cents": 0,
            "area": area,
            "zones": zones,
        },
        "shipping": [
            {
                "kind": "courier",
                "fee_cents": fee,
                "free_from_cents": free_cents,
                "delivery_time": "ca. 40 Minuten",
                "restrict_to_zones": True,
                "zones": zones,
            },
            {"kind": "pickup"},
        ],
    }


def _kitchen(kit_cls, *, look, title, text, photo, lead_url, combo, cta, story, dine, **own):
    """Общее трёх кухонь: заказ с доставкой и столами, один баннер-блюдо, набор и рассказ."""
    story_photo, story_title, story_body = story
    return kit_cls(
        business_type="restaurant",
        look=look,
        bundle=look,
        hero_image_kw=photo,
        hero_title=title,
        hero_text=text,
        heroes=[{"image_kw": photo, "title": title, "text": text, "button_url": lead_url}],
        nav_style="panel",
        promo_count=0,
        enable_modules=["orders", "booking"],
        combos=[combo],
        section_limits={"products": 4},
        cta={**cta, "button_url": "/kombi/"},
        home_blocks=[
            {
                "after": "products",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": f"/static/demo/photos/{story_photo}.webp",
                    "title": story_title,
                    "body": story_body,
                },
            }
        ],
        faq=_FAQ,
        config_patch={
            "menu_labels": True,
            "booking": {"tables": {"instant_max": 6, "online_max": 6}},
        },
        sections_off=["reviews", "promotions", "gallery", "team"],
        resources=tables(*dine),
        seed_records=True,
        **own,
    )


def _choice(name, *options) -> dict:
    """Обязательный выбор одного: первый вариант — «как есть», без доплаты."""
    from .demo_kits import _mg

    return _mg(name, list(options), min=1)


def _extras(name, *options) -> dict:
    from .demo_kits import _mg

    return _mg(name, list(options), max=len(options))


# --- «Zwei Hände»: бургерная -------------------------------------------------------------------


def _burger_categories() -> list:
    leave = _extras("Etwas weglassen?", ("ohne Zwiebeln", "0.00"), ("ohne Soße", "0.00"))
    # у каждого бургера в списке уже есть пшеница, яйцо и молоко — эти добавки букв не прибавляют
    more = _extras(
        "Was soll noch drauf?",
        ("Cheddar", "1.20"),
        ("Spiegelei", "1.50"),
        ("Röstzwiebeln", "0.80"),
        ("Jalapeños", "0.80"),
    )
    patty = _choice("Wie viel Fleisch?", ("180 g Rind", "0.00"), ("360 g Rind", "3.50"))

    def beef(name, price, desc, img, allergens="gluten eier milch senf", **kw):
        return dish(name, price, desc, img, allergens, modifiers=[patty, more, leave], **kw)

    return [
        (
            "Burger",
            "burger",
            [
                beef(
                    "Rosa Zwiebel",
                    "11.90",
                    "180 g Rind, selbst eingelegte rosa Zwiebeln, Kräuter und Salat in Brioche.",
                    "burger-rosa-zwiebel",
                ),
                beef(
                    "Cheeseburger",
                    "10.90",
                    "180 g Rind, Cheddar, Salat, Burgersauce.",
                    "burger-cheeseburger",
                ),
                beef(
                    "Cheddar und Speck",
                    "12.90",
                    "180 g Rind, Cheddar, krosser Speck, Salat, Burgersauce.",
                    "burger-cheddar-speck",
                    additives=CURED,
                ),
                dish(
                    "Knusperhähnchen",
                    "11.90",
                    "Paniertes Hähnchen, Rotkohl, Frühlingszwiebeln, scharfe Soße.",
                    "burger-knusperhuhn",
                    "gluten eier milch senf",
                    modifiers=[more, leave],
                ),
                dish(
                    "Rotkohl und Cheddar",
                    "11.50",
                    "Gemüsebratling, Cheddar, eingelegter Rotkohl.",
                    "burger-rotkohl",
                    "gluten eier milch sellerie",
                    diet="veg",
                    modifiers=[more, leave],
                ),
                beef(
                    "Spiegelei und Speck",
                    "13.50",
                    "180 g Rind, Spiegelei, Speck, Rucola.",
                    "burger-spiegelei",
                    additives=CURED,
                ),
            ],
            "burger-cheeseburger",
        ),
        (
            "Pommes und Ringe",
            "pommes",
            [
                dish(
                    "Pommes",
                    "4.50",
                    "Mit Mayonnaise oder Ketchup.",
                    "burger-pommes",
                    "eier senf",
                    diet="veg",
                    modifiers=[_choice("Was dazu?", ("Mayonnaise", "0.00"), ("Ketchup", "0.00"))],
                ),
                dish(
                    "Pommes, gewellt",
                    "4.90",
                    "Dick geschnitten, mit Meersalz.",
                    "burger-pommes-gewellt",
                    diet="vegan",
                ),
                dish(
                    "Zwiebelringe",
                    "5.20",
                    "Im Bierteig, acht Stück.",
                    "burger-zwiebelringe",
                    "gluten",
                    diet="veg",
                ),
            ],
            "burger-pommes",
        ),
        (
            "Salate",
            "salate",
            [
                dish(
                    "Bunter Salat",
                    "7.90",
                    "Tomaten, Paprika, Käsewürfel, Kräuter.",
                    "salad-bowl",
                    "milch senf",
                    diet="veg",
                ),
                dish(
                    "Tomate und Gurke",
                    "5.90",
                    "Fein gewürfelt, Zitrone, Olivenöl.",
                    "cucumber-tomato",
                    diet="vegan",
                ),
            ],
            "salad-bowl",
        ),
        (
            "Kuchen",
            "kuchen",
            [
                dish(
                    "Schokoladenkuchen",
                    "4.90",
                    "Saftig, mit Schokoguss.",
                    "chocolate-cake",
                    "gluten eier soja milch",
                    diet="veg",
                )
            ],
            "chocolate-cake",
        ),
        (
            "Getränke",
            "getraenke",
            [
                drink("Zitronenlimonade, 0,33 l", "3.50", 0.33, "burger-limonade"),
                drink(*COLA),
                drink(*WATER),
            ],
            "cola-glass",
        ),
    ]


def burger_kit(kit_cls):
    return _kitchen(
        kit_cls,
        key="burger_delivery",
        label="Zwei Hände",
        accent="#c4175f",
        subdomain="zwei-haende",
        dine=_EVENINGS,
        look="burger",
        title="Burger für beide Hände",
        text="Wir grillen, sobald Sie bestellen, und fahren sofort los. Pommes kommen extra "
        "verpackt, damit sie knusprig bleiben.",
        photo="burger-rosa-zwiebel",
        lead_url="/sortiment/burger/rosa-zwiebel/",
        menus=menus("Menüs", "🍔"),
        categories=_burger_categories(),
        featured=(
            "Cheddar und Speck",
            "Knusperhähnchen",
            "Rotkohl und Cheddar",
            "Spiegelei und Speck",
        ),
        address="Arndtstraße 14, 33602 Bielefeld",
        city="Bielefeld",
        opening_hours_text="Montag Ruhetag. Der Grill geht 30 Minuten früher aus.",
        opening_hours={
            **{day: ("17:00", "22:00") for day in range(1, 4)},
            **{day: ("12:00", "23:00") for day in range(4, 7)},
        },
        **_delivery(
            "Mitte, Bielefelder Westen und Schildesche",
            (("33602", 150, 1200), ("33615", 200, 1500), ("33611", 300, 2000)),
            4000,
        ),
        combo={
            "name": "Burger, Pommes, Limo",
            "description": "Ein Cheeseburger, eine Portion Pommes und eine Zitronenlimonade.",
            "price": "16.90",
            "photos": ["burger-menue-teller"],
            "groups": [
                {
                    "label": "Das ist drin",
                    "included": True,
                    "products": ["Cheeseburger", "Pommes", "Zitronenlimonade, 0,33 l"],
                }
            ],
        },
        section_titles={"categories": "Unsere Karte", "products": "Gern bestellt"},
        cta={
            "title": "Burger, Pommes, Limo",
            "text": "Cheeseburger, eine Portion Pommes und eine Zitronenlimonade für 16,90 €. "
            "Einzeln 18,90 €.",
            "button_label": "Menü ansehen",
        },
        story=(
            "burger-rucola",
            "Am besten schmeckt es direkt vom Grill",
            "Im Gastraum haben wir 22 Plätze. Dort kommt der Burger ohne Umweg auf den Tisch, "
            "und die Servietten liegen schon bereit.",
        ),
        about_title="Zwei Hände in der Arndtstraße",
        about_text="Das Rindfleisch wolfen wir jeden Morgen selbst. Rind und Hähnchen grillen wir "
        "immer durch. Die Brioche kommt vom Bäcker nebenan.",
    )


# --- «Reiskorn»: суши --------------------------------------------------------------------------


def _sushi_categories() -> list:
    from .demo_kits import _mg

    def nigiri(name, price, desc, allergens, mark, img="", **kw):
        return dish(name, price, desc, img, allergens, diet=mark, **kw)

    two = "Zwei Stück."
    return [
        (
            "Nigiri",
            "nigiri",
            [
                nigiri(
                    "Lachs, dreierlei",
                    "16.90",
                    "Sechs Stück: geflämmt, natur und vom Bauch.",
                    "fisch",
                    "roh",
                    "sushi-lachs-dreierlei",
                ),
                nigiri("Nigiri Lachs", "5.50", two, "fisch", "roh"),
                nigiri("Nigiri Thunfisch", "6.80", two, "fisch", "roh"),
                nigiri("Nigiri Garnele", "5.60", two, "krebstiere", "gegart"),
                nigiri("Nigiri Omelett", "4.40", two, "eier gluten soja", "gegart"),
            ],
            "sushi-lachs-dreierlei",
        ),
        (
            "Rollen",
            "rollen",
            [
                nigiri("Rolle Lachs", "5.20", "Sechs Stück.", "fisch", "roh", "sushi-rolle"),
                nigiri("Rolle Gurke und Sesam", "3.90", "Sechs Stück.", "sesam", "vegan"),
                nigiri("Rolle Avocado", "4.30", "Sechs Stück.", "", "vegan"),
                nigiri("Rolle Thunfisch, scharf", "6.20", "Sechs Stück.", "eier fisch", "roh"),
            ],
            "sushi-rolle",
        ),
        (
            "Boxen und Platten",
            "platten",
            [
                dish(
                    "Box mit 20 Stück",
                    "24.90",
                    "Rollen mit Lachs, Avocado und Röstzwiebeln, dazu vier Nigiri.",
                    "sushi-box-20",
                    "gluten krebstiere fisch soja sesam",
                    diet="roh",
                    modifiers=[
                        # одно из двух или ничего: роллы с сырым лососем остаются в любом случае
                        _mg(
                            "Nigiri tauschen?",
                            [
                                ("Nigiri nur mit Garnele, Rollen bleiben roh", "0.00"),
                                ("Nigiri nur mit Thunfisch, roh", "1.50"),
                            ],
                        ),
                        _extras("Was legen wir dazu?", ("Ingwer", "0.00"), ("Sojasauce", "0.00")),
                    ],
                ),
                dish(
                    "Lachs und Thunfisch",
                    "38.00",
                    "Platte mit neun Nigiri und Lachs in Scheiben.",
                    "sushi-platte",
                    "fisch",
                    diet="roh",
                ),
                dish(
                    "Sashimi gemischt",
                    "18.90",
                    "Thunfisch, Lachs und gekochte Garnelen, ohne Reis.",
                    "sushi-sashimi",
                    "krebstiere fisch",
                    diet="roh",
                ),
            ],
            "sushi-platte",
        ),
        (
            "Warmes",
            "warmes",
            [
                dish(
                    "Gyoza mit Schwein",
                    "9.50",
                    "Zehn Stück, in der Pfanne gebraten.",
                    "sushi-gyoza-schwein",
                    "gluten soja sesam",
                    diet="gegart",
                ),
                dish(
                    "Gyoza mit Garnele",
                    "10.50",
                    "Mit Frühlingszwiebeln und Sojaglasur.",
                    "sushi-gyoza-garnele",
                    "gluten krebstiere soja",
                    diet="gegart",
                ),
                dish(
                    "Misosuppe",
                    "4.20",
                    "Mit gebackenem Tofu und Zwiebeln.",
                    "sushi-miso-tofu",
                    "gluten fisch soja",
                    diet="gegart",
                ),
            ],
            "sushi-miso-kraeuter",
        ),
        (
            "Vorspeisen",
            "vorspeisen",
            [
                dish(
                    "Edamame",
                    "5.20",
                    "Warme Sojabohnen in der Schote, mit grobem Salz.",
                    "sushi-edamame",
                    "soja",
                    diet="vegan gegart",
                )
            ],
            "sushi-edamame",
        ),
        (
            "Getränke",
            "getraenke",
            [
                drink("Kalter Sencha, 0,33 l", "3.30", 0.33, "tee-nebel-sencha", "koffeinhaltig"),
                drink(*WATER),
            ],
            "tee-nebel-sencha",
        ),
    ]


def sushi_kit(kit_cls):
    return _kitchen(
        kit_cls,
        key="sushi_delivery",
        label="Reiskorn",
        accent="#17211f",
        subdomain="reiskorn",
        dine=_EVENINGS,
        look="sushi",
        title="Erst der Reis, dann der Fisch",
        text="Wir formen jedes Stück, wenn Ihre Bestellung da ist. Kaltes und Warmes fahren in "
        "getrennten Taschen.",
        photo="sushi-lachs-dreierlei",
        lead_url="/sortiment/nigiri/lachs-dreierlei/",
        menus=menus("Menüs", "🍣"),
        categories=_sushi_categories(),
        featured=("Sashimi gemischt", "Edamame", "Gyoza mit Schwein", "Misosuppe"),
        address="Doberaner Straße 21, 18057 Rostock",
        city="Rostock",
        opening_hours_text="Montag Ruhetag. Bestellungen bis 30 Minuten vor Schluss.",
        opening_hours={
            **{day: ("17:00", "21:30") for day in range(1, 4)},
            **{day: ("12:00", "22:00") for day in range(4, 7)},
        },
        **_delivery(
            "Kröpeliner-Tor-Vorstadt, Stadtmitte und Reutershagen",
            (("18057", 150, 1500), ("18055", 200, 1800), ("18069", 300, 2500)),
            4000,
        ),
        combo={
            "name": "Abend für zwei",
            "description": "Eine Box mit 20 Stück und zwei Misosuppen.",
            "price": "29.90",
            "photos": ["sushi-box-20"],
            "groups": [
                {"label": "Die Box", "included": True, "products": ["Box mit 20 Stück"]},
                {"label": "Erste Suppe", "included": True, "products": ["Misosuppe"]},
                {"label": "Zweite Suppe", "included": True, "products": ["Misosuppe"]},
            ],
        },
        section_titles={"categories": "Unsere Karte", "products": "Gern bestellt"},
        cta={
            "title": "Abend für zwei",
            "text": "Eine Box mit 20 Stück und zwei Misosuppen für 29,90 €. Einzeln 33,30 €. "
            "In der Box ist roher Fisch.",
            "button_label": "Menü ansehen",
        },
        story=(
            "rice-plain",
            "Der Reis kommt lauwarm auf den Tisch",
            "Wir kochen ihn mehrmals am Abend frisch und säuern ihn mit Reisessig. Im Gastraum "
            "haben wir 22 Plätze, dort essen Sie jedes Stück gleich nach dem Formen.",
        ),
        about_title="Reiskorn in der Doberaner Straße",
        about_text="„Roh“ steht an jedem Gericht mit rohem Fisch, „Gegart“ an allem Gekochten. "
        "Roher Fisch gehört in den Kühlschrank und noch am selben Abend auf den Tisch.",
    )


# --- «Mit Scharf»: фалафель и кебаб ------------------------------------------------------------


def _falafel_categories() -> list:
    way = _choice(
        "Wie möchten Sie es?",
        ("im Fladenbrot", "0.00"),
        ("gerollt", "0.00"),
        ("auf dem Teller", "4.00"),
    )
    hot = _choice(
        "Wie scharf?",
        ("nicht scharf", "0.00"),
        ("ein wenig scharf", "0.00"),
        ("scharf", "0.00"),
        ("sehr scharf", "0.00"),
    )
    leave = _extras(
        "Etwas weglassen?",
        ("ohne Zwiebeln", "0.00"),
        ("ohne Tomate", "0.00"),
        ("ohne Gurke", "0.00"),
    )
    # соус меняет аллергены: у мяса в списке стоят все три, у веганского — только веганские соусы
    any_sauce = _choice(
        "Welche Soße?",
        ("Joghurtsoße", "0.00"),
        ("Sesamsoße", "0.00"),
        ("Petersiliensoße", "0.00"),
        ("ohne Soße", "0.00"),
    )
    plant_sauce = _choice(
        "Welche Soße?", ("Sesamsoße", "0.00"), ("Petersiliensoße", "0.00"), ("ohne Soße", "0.00")
    )

    def grill(name, price, desc, img, **kw):
        kw.setdefault("modifiers", [way, any_sauce, hot, leave])
        return dish(name, price, desc, img, "gluten milch sesam", **kw)

    return [
        (
            "Falafel",
            "falafel",
            [
                dish(
                    "Falafel-Teller",
                    "11.90",
                    "Falafel auf Rote-Bete-Hummus, mit Salat und Fladenbrot.",
                    "falafel-teller",
                    "gluten sesam",
                    diet="vegan",
                    modifiers=[plant_sauce, hot, leave],
                ),
                dish(
                    "Falafel im Brot",
                    "6.90",
                    "Drei Falafel, Tomate, Gurke, Paprika.",
                    "falafel-im-brot",
                    "gluten sesam",
                    diet="vegan",
                    modifiers=[way, plant_sauce, hot, leave],
                ),
                dish(
                    "Falafel zum Teilen",
                    "10.90",
                    "Zwölf Stück mit Sesamsoße, ohne Brot.",
                    "falafel-zwoelf",
                    "sesam",
                    diet="vegan",
                ),
            ],
            "vegan-pita",
        ),
        (
            "Vom Grill",
            "grill",
            [
                grill(
                    "Döner",
                    "7.90",
                    "Kalb vom Spieß, Salat und Rotkohl.",
                    "falafel-doener",
                    additives="konservierungsstoff",
                ),
                grill(
                    "Hähnchen vom Grill",
                    "8.50",
                    "In Kräutern eingelegt, mit Zwiebeln und Limette.",
                    "grill-plate",
                ),
                dish(
                    "Gemüse vom Grill",
                    "7.20",
                    "Zucchini, Paprika und Champignons.",
                    "vegan-skewers",
                    "gluten sesam",
                    diet="vegan",
                    modifiers=[way, plant_sauce, hot],
                ),
            ],
            "vegan-skewers",
        ),
        (
            "Salate und Beilagen",
            "beilagen",
            [
                dish(
                    "Hummus mit Fladenbrot",
                    "6.50",
                    "Kichererbsen, Sesam, Olivenöl.",
                    "falafel-hummus",
                    "gluten sesam",
                    diet="vegan",
                ),
                dish(
                    "Taboulé",
                    "5.50",
                    "Viel Petersilie, Bulgur, Zitrone.",
                    "spring-salad",
                    "gluten",
                    diet="vegan",
                ),
                dish(
                    "Tomate und Gurke",
                    "4.90",
                    "Fein gewürfelt, Zitrone, Olivenöl.",
                    "cucumber-tomato",
                    diet="vegan",
                ),
                dish(
                    "Gelber Reis",
                    "3.90",
                    "Mit Kurkuma und Zwiebeln.",
                    "plov-pilaf",
                    diet="vegan",
                ),
                dish(
                    "Kartoffeln aus dem Ofen",
                    "4.50",
                    "Mit Kreuzkümmel und Thymian.",
                    "spiced-potato",
                    diet="vegan",
                ),
                dish(
                    "Ofengemüse",
                    "4.90",
                    "Karotte, Rote Bete, Kartoffel.",
                    "roasted-veggies",
                    diet="vegan",
                ),
            ],
            "cucumber-tomato",
        ),
        (
            "Soßen",
            "sossen",
            [
                dish("Joghurtsoße extra", "0.80", "Mit Minze.", "", "milch", diet="veg"),
                dish("Sesamsoße extra", "0.80", "Mit Zitrone.", "", "sesam", diet="vegan"),
                dish("Scharfe Soße extra", "0.80", "Wirklich scharf.", "", diet="vegan"),
            ],
            "raita-soup",
        ),
        (
            "Getränke",
            "getraenke",
            [
                drink("Eistee mit Limette, 0,33 l", "3.20", 0.33, "lemonade"),
                drink(*COLA),
                drink(*WATER),
            ],
            "lemonade",
        ),
    ]


def falafel_kit(kit_cls):
    return _kitchen(
        kit_cls,
        key="falafel_delivery",
        label="Mit Scharf",
        accent="#6b1a52",
        subdomain="mit-scharf",
        dine=(ROOM_ALL_DAY, range(6)),
        look="falafel",
        title="Einmal mit allem",
        text="Falafel, Kebab und warmes Brot. Sie sagen, was hinein soll und wie scharf es wird, "
        "wir bringen es vorbei.",
        photo="falafel-teller",
        lead_url="/sortiment/falafel/falafel-teller/",
        menus=menus("Für Gruppen", "🧆"),
        categories=_falafel_categories(),
        featured=("Falafel im Brot", "Döner", "Hummus mit Fladenbrot", "Taboulé"),
        address="Lotter Straße 62, 49078 Osnabrück",
        city="Osnabrück",
        opening_hours_text="Sonntag Ruhetag.",
        opening_hours={
            **{day: ("11:00", "22:00") for day in range(4)},
            4: ("11:00", "23:00"),
            5: ("11:00", "23:00"),
        },
        **_delivery(
            "Innenstadt, Weststadt, Wüste und Westerberg",
            (("49078", 150, 1200), ("49080", 200, 1500), ("49076", 300, 2000)),
            3500,
        ),
        combo={
            "name": "Eine Platte für alle",
            "description": "Falafel, Gemüse vom Grill, Hummus mit Fladenbrot und Taboulé für die "
            "ganze Runde.",
            "price": "10.50",
            "per_person": True,
            "min_persons": 4,
            "photos": ["falafel-gemuese"],
            "groups": [
                {
                    "label": "Das liegt auf der Platte",
                    "included": True,
                    "products": [
                        "Falafel zum Teilen",
                        "Gemüse vom Grill",
                        "Hummus mit Fladenbrot",
                        "Taboulé",
                    ],
                }
            ],
        },
        section_titles={"categories": "Unsere Karte", "products": "Gern bestellt"},
        cta={
            "title": "Eine Platte für alle",
            "text": "Falafel, Gemüse vom Grill, Hummus und Taboulé. Ab vier Personen, "
            "10,50 € pro Person.",
            "button_label": "Platte ansehen",
        },
        story=(
            "falafel-hummus-tonschale",
            "Das Brot kommt warm auf den Tisch",
            "Die Kichererbsen weichen über Nacht, das Brot backen wir erst, wenn Sie bestellt "
            "haben. In der Lotter Straße haben wir 22 Plätze.",
        ),
        about_title="Mit Scharf in der Lotter Straße",
        about_text="Wir schreiben auf jedes Päckchen, was drin ist und wie scharf es ist. Fleisch "
        "vom Grill liegt immer auf einem eigenen Rost.",
    )
