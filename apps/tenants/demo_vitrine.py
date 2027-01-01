"""FB-34.45: демо «кондитерская тортов на заказ» (макет C «Tortenvitrine», утверждён 2026-12-24) —
Konditorei Voss, Крефельд.

Семь тортов на 8–20 гостей, поводы — подборками, штучное — без срока. Из макета не показано то, чего
сайт пока не умеет или что обязан решить владелец: задаток, доплата за надпись, доставка к часу,
остаток тортов на день, бесплатная отмена (`docs/fb34-bakery-vitrine-code-plan-2027-01-01.md` §3)."""

from __future__ import annotations

from .demo_theke import _translated

_ADDRESS = "Ostwall 48, 47798 Krefeld"
_LEAD = "Sagen Sie uns, was gefeiert wird und wie viele kommen. Größe und Preis stehen sofort fest."
_SIZES = (("8 Gäste · 20 cm", "20 cm"), ("12 Gäste · 24 cm", "24 cm"))
_SIZES += (("16 Gäste · 28 cm", "28 cm"), ("20 Gäste · 32 cm", "32 cm"))
_KEEP = {
    "q": "Wie bleibt die Torte bis zum Fest frisch?",
    "a": "Im Kühlschrank bis zum nächsten Abend. Eine halbe Stunde vor dem Anschneiden herausnehmen.",
}
_BASE = ("gluten", "eier", "milch")


def _filling(*names) -> list:
    return [
        {
            "name": "Welche Füllung?",
            "min": 1,
            "max": 1,
            "options": [(name, "0") for name in names],
            "style": "",
        }
    ]


def _cake(p, name, desc, img, prices, lead, ingredients, allergens=_BASE, fillings=()):
    """Торт в четырёх размерах: цена за размер, срок в днях, надпись входит в цену."""
    cake = p(
        name,
        prices[0],
        desc,
        img,
        variants=[
            {"label": label, "size": size, "price": price}
            for (label, size), price in zip(_SIZES, prices, strict=True)
        ],
        modifiers=_filling(*fillings) if fillings else None,
        vat="7.00",
        ingredients=ingredients,
        allergens=list(allergens),
        faq=[dict(_KEEP)],
    )
    return {**cake, "lead_days": lead, "inscription": 30}


def _categories(p) -> list:
    base = "Weizenmehl, Ei, Zucker, Sahne, Butter"
    cakes = [
        _cake(
            p,
            "Prinzessin",
            "Marzipan, Himbeere, Vanille.",
            "torte-prinzessin",
            ("40.00", "54.00", "70.00", "86.00"),
            5,
            f"{base}, Mandel, Himbeere, Vanille",
            (*_BASE, "schalenfruechte"),
        ),
        _cake(
            p,
            "Erdbeer Sahne",
            "Getupfte Sahne, frische Beeren.",
            "torte-erdbeer",
            ("34.00", "46.00", "60.00", "74.00"),
            3,
            f"{base}, Erdbeere, Vanille",
        ),
        _cake(
            p,
            "Brombeere",
            "Walnussboden, Creme, Blüten.",
            "torte-brombeere",
            ("42.00", "56.00", "72.00", "90.00"),
            3,
            f"{base}, Walnuss, Brombeere, Heidelbeere",
            (*_BASE, "schalenfruechte"),
        ),
        _cake(
            p,
            "Rosenkleid",
            "Fondant, Vanille, Zuckerrosen.",
            "torte-rosen",
            ("58.00", "74.00", "92.00", "112.00"),
            10,
            f"{base}, Fondant, Vanille",
        ),
        _cake(
            p,
            "Bunte Schichten",
            "Vier Farben, außen Streusel.",
            "torte-streusel",
            ("36.00", "49.00", "64.00", "79.00"),
            4,
            f"{base}, Zuckerstreusel, Sojalecithin, Farbstoffe aus Gemüse",
            (*_BASE, "soja"),
        ),
        _cake(
            p,
            "Schokolade",
            "Zartbitter, saftig, ohne Sahne.",
            "chocolate-cake",
            ("35.00", "48.00", "62.00", "77.00"),
            3,
            "Weizenmehl, Ei, Zucker, Butter, Zartbitterschokolade, Sojalecithin",
            (*_BASE, "soja"),
        ),
        _cake(
            p,
            "Blutorange",
            "Zwei lockere Böden, Sahne und Mango, die über den Rand läuft.",
            "torte-blutorange",
            ("38.00", "52.00", "68.00", "84.00"),
            3,
            f"{base}, Mango, Blutorange, Erdbeere, Vanille",
            fillings=("Mango", "Himbeere", "Zitrone"),
        ),
    ]
    today = [
        _piece(p, "Törtchen Mango", "5.80", "Zum Kosten, bevor Sie bestellen.", "toertchen-papaya"),
        _piece(p, "Käsekuchen", "4.20", "Ein Stück, auf Mürbeteig.", "cheesecake"),
        _piece(
            p,
            "Bienenstich",
            "3.80",
            "Ein Stück, mit Vanillecreme.",
            "bee-sting-cake",
            (*_BASE, "schalenfruechte"),
        ),
        _piece(p, "Schwarzwälder Kirsch", "4.60", "Ein Stück, mit Kirschen.", "black-forest-cake"),
        _piece(p, "Erdbeerkuchen", "4.40", "Ein Stück, mit frischen Beeren.", "strawberry-cake"),
        p("Kerzen", "6.50", "Zehn Stück, mit Haltern.", "candles", vat="19.00"),
    ]
    return [
        ("Torten", "torten", cakes, [], "Sieben Sorten, für 8 bis 20 Gäste.", "", "cake"),
        (
            "Stück für heute",
            "heute",
            today,
            [],
            "Törtchen und Kuchen aus der Theke.",
            "",
            "cheesecake",
        ),
    ]


def _piece(p, name, price, desc, img, allergens=_BASE):
    return p(name, price, desc, img, vat="7.00", allergens=list(allergens))


def vitrine_kit(kit_cls, product):
    """Кит «Voss»; класс и строитель товара — из `demo_kits` (импорт оттуда был бы круговым)."""
    return kit_cls(
        key="bakery_cakes",
        label="Konditorei Voss",
        business_type="bakery",
        accent="#bf2458",
        subdomain="voss",
        look="vitrine",
        bundle="vitrine",
        hero_image_kw="torte-blutorange",
        # заголовок главной называет число гостей: «Zwölf Gäste, eine Torte»
        hero_title="",
        heroes=[{"image_kw": "torte-blutorange", "title": "", "text": _LEAD}],
        hero_text=_LEAD,
        nav_style="panel",
        categories=_categories(product),
        featured=("Blutorange", "Prinzessin", "Erdbeer Sahne", "Brombeere", "Rosenkleid"),
        collections=[
            # номера — порядок тортов выше, «Blutorange» последний: новые на главной первыми
            ("Geburtstag", {"products": [1, 3, 4, 5, 6]}),
            ("Taufe", {"products": [0, 1, 3]}),
            ("Jubiläum", {"products": [2, 3, 5, 6]}),
            ("Einschulung", {"products": [1, 4, 5]}),
        ],
        promo_count=0,
        address=_ADDRESS,
        city="Krefeld",
        opening_hours_text="Di–Sa 9:00–18:00 · So 11:00–17:00",
        opening_hours={**{d: ("09:00", "18:00") for d in range(1, 6)}, 6: ("11:00", "17:00")},
        enable_modules=["orders", "jobs"],
        process=[
            (
                "Drei Tage vorher",
                "So viel Zeit brauchen Biskuit und Creme. Für Zuckerrosen sind es zehn Tage.",
            ),
            ("Ihr Schriftzug", "Was daraufstehen soll, sehen Sie gleich auf dem Foto."),
            ("Abholen", "Die Torte steht im Karton bereit. Zum Einladen halten Sie vor der Tür."),
        ],
        home_blocks=[
            {
                "after": "products",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/toertchen-papaya.webp",
                    "title": "Erst kosten, dann bestellen",
                    "body": "Ein kleines Törtchen kostet 5,80 €. Drei davon auf einem Teller, dazu "
                    "Kaffee, und die Entscheidung fällt von allein.",
                },
            },
        ],
        about_title="Konditorei Voss",
        about_text="Zum Einladen dürfen Sie direkt vor der Tür halten. In unserer Backstube "
        "verarbeiten wir auch Haselnuss, Erdnuss und Sesam.",
        faq=[
            (_KEEP["q"], _KEEP["a"]),
            (
                "Machen Sie Hochzeitstorten mit mehreren Etagen?",
                "Ja. Schicken Sie uns eine Anfrage, dann nehmen wir uns eine Stunde Zeit, mit "
                "Probieren am Tisch.",
            ),
        ],
        config_patch={
            "pickup_slots": {"on": True, "step": 60, "capacity": 6, "lead": 60, "days": 10}
        },
        sections_off=["reviews", "promotions"],
        menus=_translated(_menus()),
        seed_records=True,
    )


def _menus() -> dict:
    def category(label, slug, desc=""):
        node = {"label": label, "type": "category", "auto": False, "target": slug}
        return {**node, "desc": desc} if desc else node

    def page(label, target, desc=""):
        node = {"label": label, "type": "page", "target": target}
        return {**node, "desc": desc} if desc else node

    goods = [
        category("Torten", "torten", "Sieben Sorten, für 8 bis 20 Gäste"),
        category("Stück für heute", "heute", "Törtchen und Kuchen im Laden"),
    ]
    idea = {
        "label": "Ihre eigene Idee",
        "type": "archetype",
        "target": "jobs",
        "desc": "Hochzeit, Etagen, Skizze",
    }
    return {
        "top": {
            "style": "panel",
            "sticky": True,
            "items": [*goods, idea, page("Die Konditorei", "about", "Ostwall 48, Krefeld")],
        },
        "footer": {
            "columns": [
                {
                    "label": "Torten",
                    "items": [category(g["label"], g["target"]) for g in goods],
                },
                {
                    "label": "Laden",
                    "items": [page("Die Konditorei", "about"), page("Kontakt", "contact")],
                },
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                {"label": "Torten", "type": "archetype", "target": "catalog", "icon": "🎂"},
                {"label": "Ihre Auswahl", "type": "archetype", "target": "orders", "icon": "🗓️"},
            ],
        },
    }
