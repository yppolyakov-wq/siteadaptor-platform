"""FB-34.47.6: демо «кафе-гостиная» (макет E «Wohnzimmer», утверждён 2026-12-23) — Café Emil, Бремен.

Гость выбирает уголок. Из макета не показано то, чего сайт не умеет без решения владельца: «холм»
обычной загрузки по часам, рисованный план кафе, «занятие → уголок», «сад открыт с 1 апреля»
(`docs/fb34-cafe-wohnzimmer-code-plan-2027-01-02.md`). Фото террасы, сада и большого стола — временные."""

from __future__ import annotations

from .demo_theke import _translated

_ADDRESS = "Am Kastanienhof 5, 28203 Bremen"
_PHONE = "0421 5550146"
_LEAD = "Suchen Sie sich eine Ecke aus. Bestellt wird am Tresen, wir bringen alles an den Platz."


def _categories(p) -> list:
    def item(name, price, desc, allergens="", img="", **kw):
        return p(name, price, desc, img, allergens=allergens.split(), **kw)

    drink = {"vat": "19.00"}
    vegan = {"diets": ["vegan"]}
    coffee = [
        item("Espresso", "2.60", "Einfach, 3 cl.", **drink, **vegan),
        item("Filterkaffee", "3.40", "0,3 l, einmal nachschenken gratis.", **drink, **vegan),
        item("Cappuccino", "3.60", "0,2 l.", "milch", "cappuccino", **drink),
        item("Milchkaffee", "4.20", "0,3 l.", "milch", **drink),
        item("Latte macchiato", "4.40", "0,3 l.", "milch", **drink),
        item("Heiße Schokolade", "4.50", "0,2 l, dunkel und dick.", "milch", **drink),
    ]
    cold = [
        item("Kräutertee", "4.80", "Kännchen 0,4 l, mit Rosmarin.", **drink, **vegan),
        item("Darjeeling", "4.80", "Kännchen 0,4 l.", **drink, **vegan),
        item("Rhabarberschorle", "3.90", "0,3 l.", **drink, **vegan),
        item("Orangensaft", "4.60", "0,2 l, frisch gepresst.", **drink, **vegan),
        item("Kalter Kaffee", "4.40", "0,25 l, über Nacht gezogen.", **drink, **vegan),
    ]
    cake = [
        item("Apfelkuchen mit Guss", "4.20", "", "gluten milch eier", "apple-strudel"),
        item("Schokoladenkuchen", "4.40", "", "gluten milch eier"),
        item("Bienenstich", "4.40", "", "gluten milch eier schalenfruechte", "bee-sting-cake"),
        item("Beerentorte", "4.90", "Ohne Backen.", "schalenfruechte", **vegan),
    ]
    hearty = [
        item("Avocadobrot mit Ei", "9.80", "Sauerteigbrot, Kürbiskerne.", "gluten eier"),
        item("Rührei mit Brot", "8.60", "Drei Eier, Tomate, Schnittlauch.", "gluten eier milch"),
        item("Kürbissuppe", "7.40", "Mit gerösteten Kernen.", "sellerie", "pumpkin-soup", **vegan),
        item(
            "Bunter Teller",
            "11.80",
            "Bratling, Linsen, Salat, grüner Dip.",
            "gluten sesam senf",
            "vegan-food",
            **vegan,
        ),
    ]
    late = [
        item("Weißwein, Riesling", "6.20", "0,15 l.", "sulfit", **drink),
        item("Rotwein, Spätburgunder", "6.40", "0,15 l.", "sulfit", **drink),
        item("Orangen-Spritz", "7.80", "0,2 l.", "sulfit", **drink),
        item("Dunkles Bier", "3.90", "0,33 l.", "gluten", **drink, **vegan),
        item("Tomatenbrote", "6.90", "Vier Stück.", "gluten", **vegan),
    ]
    return [
        ("Kaffee", "kaffee", coffee, [], "Haferdrink ohne Aufpreis.", "", "cappuccino"),
        ("Tee und Kaltes", "tee-und-kaltes", cold, [], "Leitungswasser geht aufs Haus.", "", ""),
        ("Kuchen", "kuchen", cake, [], "Heute, solange er reicht.", "", "bee-sting-cake"),
        ("Herzhaft", "herzhaft", hearty, [], "Von 10 bis 17 Uhr.", "", "vegan-food"),
        ("Ab fünf", "ab-fuenf", late, [], "Dienstag bis Samstag.", "", "wine-restaurant"),
    ]


def _corners() -> list[dict]:
    """Шесть уголков по часам кафе; «просто приходите» и закрытый сад — без брони онлайн."""
    rows = [
        (
            "Am Fenster",
            4,
            "Drinnen",
            "decken-kissen-sofa",
            "Vier Sessel, das meiste Licht im Haus und eine Fensterbank voller Bücher.",
            ("Lesen, allein sein, Leute gucken", "Laptop, die Sonne steht auf dem Bildschirm"),
            {"bookable_online": False},
        ),
        (
            "Die Nische",
            6,
            "Drinnen",
            "shop-atelier-tisch",
            "Drei Zweiertische an der Wand, weit weg von der Kaffeemaschine.",
            ("Zu zweit reden, erstes Treffen", "Kinderwagen, es ist eng"),
            {"min_seats": 2},
        ),
        (
            "Das Sofa",
            5,
            "Drinnen",
            "wohnen-textil-uebersicht",
            "Eine Spielkiste steht daneben, Kater Emil liegt meistens darauf.",
            ("Familien, Freundinnen, lange Nachmittage", "Katzenhaar-Allergie"),
            {"min_seats": 2},
        ),
        (
            "Der große Tisch",
            12,
            "Drinnen",
            "cafe-interior",
            "Zwölf Stühle, sechs Steckdosen. Wer allein kommt, setzt sich dazu.",
            ("Laptop, Lerngruppe, Geburtstag", "Vertrauliches"),
            {"min_seats": 6},
        ),
        (
            "Die Terrasse",
            14,
            "Terrasse",
            "restaurant-table",
            "Sonne von elf bis drei. Decken liegen in der Truhe neben der Tür.",
            ("Mittagspause, Hunde", "Regen, wir haben nur zwei Schirme"),
            {"min_seats": 2},
        ),
        (
            "Der Garten",
            20,
            "Garten",
            "garden-terrace",
            "Hinten durch den Flur. Kies, Kastanie, kein Verkehr.",
            ("Kinder, Sommerfeste", "Kalte Füße"),
            {"bookable_online": False},
        ),
    ]
    return [
        {
            "name": name,
            "type": "table",
            "seats": seats,
            "zone": zone,
            "photo_kw": photo,
            "bio": f"<p>{words}</p><ul><li><strong>Gut für:</strong> {good}</li>"
            f"<li><strong>Eher nicht:</strong> {bad}</li></ul>",
            "windows": [("10:00", "20:00")],
            "slot": 120,
            "weekdays": (1, 2, 3, 4, 5),
            **extra,
        }
        for name, seats, zone, photo, words, (good, bad), extra in rows
    ]


def _evenings() -> list[dict]:
    rows = [
        (
            "Plattenabend",
            4,
            19,
            0,
            "0",
            "Das ganze Haus",
            "Bringen Sie eine Platte mit und erzählen Sie, warum genau die.",
            ["ol-turntable"],
        ),
        (
            "Jule Petersen liest",
            8,
            19,
            20,
            "6",
            "Der große Tisch",
            "Drei neue Kurzgeschichten, danach Fragen und Wein.",
            [],
        ),
        (
            "Strickrunde",
            11,
            18,
            0,
            "0",
            "Der große Tisch",
            "Anfängerinnen und Anfänger willkommen, Nadeln sind da.",
            [],
        ),
        (
            "Spieleabend",
            15,
            19,
            0,
            "0",
            "Das ganze Haus",
            "Vierzig Spiele im Schrank. Wer allein kommt, wird verteilt.",
            [],
        ),
        (
            "Sprachcafé",
            18,
            17,
            0,
            "0",
            "Der große Tisch",
            "Deutsch üben bei Tee, ohne Lehrbuch.",
            [],
        ),
        (
            "Fünf Weine, ein Brot",
            22,
            19,
            12,
            "24",
            "Der große Tisch",
            "Käse vom Markt und wenig Fachsprache.",
            [],
        ),
    ]
    return [
        {
            "title": title,
            "in_days": days,
            "hour": hour,
            "duration_hours": 2,
            "capacity": capacity,
            "price": price,
            "location": place,
            "description": words,
            "photos": photos,
        }
        for title, days, hour, capacity, price, place, words, photos in rows
    ]


def living_kit(kit_cls, product):
    """Кит «Café Emil»; класс и строитель товара — из `demo_kits` (импорт был бы круговым)."""
    return kit_cls(
        key="cafe_living",
        label="Café Emil",
        business_type="cafe",
        accent="#56662a",
        subdomain="cafe-emil",
        look="wohnzimmer",
        bundle="wohnzimmer",
        hero_image_kw="wohnen-textil-uebersicht",
        # заголовок главной — вопрос дизайна: «Wo möchten Sie sitzen?»
        hero_title="",
        heroes=[{"image_kw": "wohnen-textil-uebersicht", "title": "", "text": _LEAD}],
        hero_text=_LEAD,
        nav_style="panel",
        phone=_PHONE,
        categories=_categories(product),
        featured=(
            "Apfelkuchen mit Guss",
            "Bienenstich",
            "Cappuccino",
            "Filterkaffee",
            "Kürbissuppe",
            "Bunter Teller",
        ),
        combos=[
            {
                "name": "Die ruhige Stunde",
                "description": "Filterkaffee und ein Stück Kuchen nach Wahl.",
                "price": "6.50",
                "photos": ["bee-sting-cake"],
                "groups": [
                    {"label": "Kaffee", "included": True, "products": ["Filterkaffee"]},
                    {
                        "label": "Kuchen",
                        "products": [
                            "Apfelkuchen mit Guss",
                            "Schokoladenkuchen",
                            "Bienenstich",
                            "Beerentorte",
                        ],
                    },
                ],
            }
        ],
        promo_count=0,
        address=_ADDRESS,
        city="Bremen",
        opening_hours_text="Di–Do 9–20 Uhr · Fr und Sa 9–22 Uhr · So 10–18 Uhr · Mo geschlossen",
        opening_hours={
            **{d: ("09:00", "20:00") for d in (1, 2, 3)},
            **{d: ("09:00", "22:00") for d in (4, 5)},
            6: ("10:00", "18:00"),
        },
        enable_modules=["booking", "orders", "events"],
        resources=_corners(),
        events=_evenings(),
        config_patch={
            "primary_module": "booking",
            "booking": {"tables": {"instant_max": 8, "online_max": 12}},
        },
        about_title="Bleiben Sie ruhig sitzen",
        about_text="Bei uns muss niemand nachbestellen, um den Platz zu behalten. Wenn es voll "
        "wird, frage ich freundlich, ob noch jemand dazupasst. Frauke Tietjen, Gastgeberin",
        faq=[
            ("Darf mein Hund mit?", "Ja, auf die Terrasse und an den großen Tisch."),
            (
                "Komme ich mit dem Kinderwagen hinein?",
                "Ja. Zwei Stufen am Eingang, die Rampe legen wir an. Klingel links.",
            ),
            (
                "Ich habe eine Katzenallergie.",
                "Kater Emil wohnt hier. Dann sitzt es sich am Fenster besser.",
            ),
            (
                "Gibt es WLAN?",
                "Ja, frei und ohne Anmeldung. Telefonate bitte draußen.",
            ),
        ],
        section_layouts={"categories": {"cols": 5}},
        sections_off=["reviews", "promotions", "events", "categories"],
        menus=_translated(_menus()),
        seed_records=True,
    )


def _menus() -> dict:
    def node(label, kind, target, desc=""):
        item = {"label": label, "type": kind, "target": target}
        return {**item, "desc": desc} if desc else item

    corners = node("Ecken", "archetype", "booking", "Sechs Plätze zum Bleiben")
    menu = node("Karte", "archetype", "catalog", "Kaffee, Kuchen, Herzhaftes")
    evenings = node("Abende", "archetype", "events", "Platten, Lesung, Spiele")
    quiet = node("Die ruhige Stunde", "page", "combos", "Filterkaffee und Kuchen")
    about = node("Über uns", "page", "about", "Frauke, Emil und das Haus")
    contact = node("Anfahrt", "page", "contact", "Am Kastanienhof 5")
    return {
        "top": {"style": "panel", "sticky": True, "items": [corners, menu, quiet, evenings, about]},
        "footer": {
            "columns": [
                {"label": "Café", "items": [corners, menu, evenings]},
                {"label": "Haus", "items": [about, contact]},
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                {"label": "Karte", "type": "archetype", "target": "catalog", "icon": "☕"},
                {"label": "Ecken", "type": "archetype", "target": "booking", "icon": "🛋️"},
            ],
        },
    }
