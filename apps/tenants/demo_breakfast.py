"""FB-34.46.6: демо «кафе для завтраков» (макет D «Frühstück», утверждён 2026-12-24) —
Café Sonntagskind, Мюнстер.

Стол бронируют на субботу и воскресенье на два часа, тарелки — пожеланием. Из макета не показано то,
чего сайт не обещает без решения владельца: еда «готова к приходу», срок отмены, плата за неявку
(`docs/fb34-cafe-fruehstueck-code-plan-2027-01-01.md` §3)."""

from __future__ import annotations

from .demo_theke import _translated

_ADDRESS = "Hörsterplatz 8, 48147 Münster"
_LEAD = "Tisch und Frühstück zusammen aussuchen. Bestellt und bezahlt wird im Café."


def _choice(name, *options) -> dict:
    return {
        "name": name,
        "min": 1,
        "max": 1,
        "options": [(o, "0") if isinstance(o, str) else o for o in options],
        "style": "",
    }


def _categories(p) -> list:
    def item(name, price, desc, img, allergens, **kw):
        return p(name, price, desc, img, allergens=allergens.split(), **kw)

    egg = _choice("Das Ei", "wachsweich", "durchgebraten")
    bread = _choice("Röstbrot", "Sauerteig, zwei Scheiben", ("glutenfreies Brot", "1.00"))
    plates = [
        item(
            "Eierpfanne",
            "11.90",
            "Ei in Tomate, dazu Röstbrot.",
            "fruehstueck-eierpfanne",
            "eier gluten sellerie",
            modifiers=[
                egg,
                _choice("Tomate und Paprika", "scharf", "mild, für Kinder"),
                bread,
            ],
        ),
        item(
            "Zwei Eier",
            "12.90",
            "Speck, Röstbrot, Kartoffeln, Obst.",
            "fruehstueck-eier",
            "eier gluten",
            modifiers=[egg, bread],
        ),
        item(
            "Avocadobrot",
            "10.50",
            "Mit wachsweichem Ei.",
            "avocado-toast",
            "gluten eier",
            modifiers=[bread],
        ),
        item(
            "Pfannkuchen",
            "9.80",
            "Mit Beeren und Puderzucker.",
            "fruehstueck-pfannkuchen",
            "gluten eier milch",
        ),
        item(
            "Waffel",
            "9.20",
            "Mit Heidelbeeren und Sahne.",
            "fruehstueck-waffel",
            "gluten eier milch",
        ),
        item("Rührei", "8.90", "Mit Frischkäse und Tomate.", "scrambled-eggs", "eier milch"),
    ]
    shared = [
        item("Brötchenkorb", "4.80", "Sechs Stück, Butter dazu.", "bread-rolls", "gluten milch"),
        item("Orangensaft", "9.60", "Im Krug, 1 l.", "orange-juice", "", vat="19.00"),
        item("Kakao", "3.90", "Große Tasse, 0,3 l.", "fruehstueck-kakao", "milch", vat="19.00"),
        item("Marmelade", "2.40", "Erdbeere, aus Münster.", "jam-jar", ""),
        item("Honig", "2.60", "Ein Glas zum Teilen.", "honey", ""),
        item("Schinken", "5.40", "Gekocht, 120 g.", "ham-sliced", ""),
    ]
    return [
        (
            "Teller",
            "teller",
            plates,
            [],
            "Sechs Teller, 8,90 bis 12,90 €.",
            "",
            "fruehstueck-eier",
        ),
        ("Für die Mitte", "mitte", shared, [], "Zum Teilen für den ganzen Tisch.", "", "honey"),
    ]


def _tables() -> list[dict]:
    """Двухчасовые столы со сдвинутым началом: гость видит время каждые полчаса."""
    plan = [
        ("Tisch 1", 2, "Fenster", ("09:00", "15:00"), {}),
        ("Tisch 2", 2, "Fenster", ("10:30", "14:30"), {}),
        ("Tisch 3", 4, "Saal", ("09:00", "15:00"), {}),
        ("Tisch 4", 4, "Saal", ("09:30", "13:30"), {}),
        ("Tisch 5", 4, "Saal", ("10:00", "14:00"), {}),
        ("Tisch 6", 4, "Saal", ("10:30", "14:30"), {}),
        ("Tisch 7", 6, "Saal", ("10:00", "14:00"), {}),
        ("Tisch 5+7", 8, "Saal", ("10:00", "14:00"), {"parts": ["Tisch 5", "Tisch 7"]}),
    ]
    return [
        {
            "name": name,
            "type": "table",
            "seats": seats,
            "min_seats": 5 if extra else 1,
            "zone": zone,
            "windows": [window],
            "slot": 120,
            "weekdays": (5, 6),
            **extra,
        }
        for name, seats, zone, window, extra in plan
    ]


def breakfast_kit(kit_cls, product):
    """Кит «Sonntagskind»; класс и строитель товара — из `demo_kits` (импорт был бы круговым)."""
    return kit_cls(
        key="cafe_breakfast",
        label="Café Sonntagskind",
        business_type="cafe",
        accent="#ff8f2b",
        subdomain="sonntagskind",
        look="fruehstueck",
        bundle="fruehstueck",
        hero_image_kw="fruehstueck-tisch",
        # заголовок главной — вопрос дизайна: «Für wie viele decken wir?»
        hero_title="",
        heroes=[{"image_kw": "fruehstueck-tisch", "title": "", "text": _LEAD}],
        hero_text=_LEAD,
        nav_style="panel",
        categories=_categories(product),
        featured=("Pfannkuchen", "Zwei Eier", "Avocadobrot", "Eierpfanne", "Waffel", "Rührei"),
        product_courses={
            **dict.fromkeys(
                ("Pfannkuchen", "Zwei Eier", "Avocadobrot", "Eierpfanne", "Waffel", "Rührei"),
                "hauptgang",
            ),
            **dict.fromkeys(("Brötchenkorb", "Marmelade", "Honig", "Schinken"), "beilage"),
            **dict.fromkeys(("Orangensaft", "Kakao"), "getraenk"),
        },
        promo_count=0,
        address=_ADDRESS,
        city="Münster",
        opening_hours_text="Di–So 9:00–15:00 · Mo Ruhetag",
        opening_hours={d: ("09:00", "15:00") for d in range(1, 7)},
        enable_modules=["booking"],
        resources=_tables(),
        config_patch={
            "primary_module": "booking",
            "booking": {"tables": {"instant_max": 6, "online_max": 8}},
        },
        home_blocks=[
            {
                "after": "products",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/fruehstueck-muster.webp",
                    "title": "Dienstags einfach reinkommen",
                    "body": "Von Dienstag bis Freitag brauchen Sie keine Reservierung. Dieselben "
                    "Teller, dieselben Preise, und niemand braucht Ihren Platz um zwölf.",
                },
            },
        ],
        about_title="Café Sonntagskind",
        about_text="Zwei Kinderstühle, Rampe am Seiteneingang, Hunde willkommen.",
        faq=[
            (
                "Muss ich die Teller vorher aussuchen?",
                "Nein. Ein Tisch reicht, den Rest bestellen Sie im Café.",
            ),
            (
                "Wie lange gehört uns der Tisch?",
                "Am Wochenende zwei Stunden, von Dienstag bis Freitag so lange Sie mögen.",
            ),
        ],
        sections_off=["reviews", "promotions"],
        menus=_translated(_menus()),
        seed_records=True,
    )


def _menus() -> dict:
    def node(label, kind, target, desc=""):
        item = {"label": label, "type": kind, "target": target}
        if kind == "category":
            item["auto"] = False
        return {**item, "desc": desc} if desc else item

    plates = node("Frühstück", "category", "teller", "Sechs Teller, 8,90 bis 12,90 €")
    shared = node("Für die Mitte", "category", "mitte", "Brötchen, Saft und Honig")
    table = node("Tisch decken", "archetype", "booking", "Am Wochenende, zwei Stunden")
    about = node("Das Café", "page", "about", "Hörsterplatz 8, Münster")
    return {
        "top": {"style": "panel", "sticky": True, "items": [plates, shared, table, about]},
        "footer": {
            "columns": [
                {"label": "Frühstück", "items": [plates, shared]},
                {"label": "Café", "items": [table, about, node("Kontakt", "page", "contact")]},
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                {"label": "Teller", "type": "archetype", "target": "catalog", "icon": "🍳"},
                {"label": "Tisch", "type": "archetype", "target": "booking", "icon": "📅"},
            ],
        },
    }
