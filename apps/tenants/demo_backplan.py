"""FB-34.35: демо «хлебная мастерская на закваске» (макет B «Backplan», утверждён 2026-12-23) —
Brotwerkstatt Tiedemann, Мюнстер.

Восемь хлебов, у каждого свои дни выпечки; булочки и «Dazu» есть каждый день. Фото — из библиотеки
`static/demo/photos`. «Bio» и мельница из макета не показаны: это слова, которые владелец обязан
подтвердить сам."""

from __future__ import annotations

from .demo_theke import _piece, _translated

_ADDRESS = "Speicherweg 14, 48155 Münster"
_CUT = {
    "name": "Schneiden?",
    "min": 1,
    "max": 1,
    "options": [("Am Stück", "0"), ("In Scheiben", "0")],
    "style": "",
}
MO, DI, MI, DO, FR, SA = range(6)


def _loaf(p, name, desc, img, half, whole, grams, days, ingredients, allergens=("gluten",)):
    """Хлеб целиком и половиной, с нарезкой и своими днями; цена за кг у половины своя."""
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
        allergens=list(allergens),
        weekdays=list(days),
    )


def _categories(p) -> list:
    rye = [
        _loaf(
            p,
            "Roggenlaib",
            "Nur Roggenvollkorn, Wasser und Salz. Dunkle Kruste, feuchte Krume, hält gut eine Woche.",
            "markt-backtuete",
            "3.50",
            "6.80",
            1000,
            (DI, FR),
            "Roggenvollkornmehl, Wasser, Roggensauerteig, Salz",
        ),
        _loaf(
            p,
            "Saatenbrot",
            "Roggen mit Sonnenblumenkernen und Leinsamen. Kernig und saftig.",
            "rye-bread",
            "2.95",
            "5.70",
            750,
            (MO, MI, FR),
            "Roggenmehl, Wasser, Sonnenblumenkerne, Leinsamen, Roggensauerteig, Salz",
        ),
    ]
    wheat = [
        _loaf(
            p,
            "Bauernlaib",
            "Weizen und Roggen zu gleichen Teilen. Unser Brot für jeden Tag.",
            "markt-bauernbrot",
            "3.20",
            "6.20",
            1000,
            (MO, DI, MI, DO, FR, SA),
            "Weizenmehl, Roggenmehl, Wasser, Sauerteig, Salz",
        ),
        _loaf(
            p,
            "Walnussbrot",
            "Mit ganzen Walnüssen. Gut zu Käse.",
            "markt-backwaren",
            "3.40",
            "6.60",
            750,
            (MI, SA),
            "Weizenmehl, Roggenmehl, Wasser, Walnüsse, Sauerteig, Salz",
            ("gluten", "schalenfruechte"),
        ),
        _loaf(
            p,
            "Weizenkruste",
            "Kühl geführt, große Poren, kräftige Kruste.",
            "bread-loaf",
            "2.90",
            "5.60",
            800,
            (DO, SA),
            "Weizenmehl, Wasser, Weizensauerteig, Salz",
        ),
        _loaf(
            p,
            "Sesamlaib",
            "Rundum in Sesam gewälzt, mild im Geschmack.",
            "wholegrain-roll",
            "2.40",
            "4.60",
            500,
            (MO, DO, SA),
            "Weizenmehl, Wasser, Sesam, Weizensauerteig, Salz",
            ("gluten", "sesam"),
        ),
        _loaf(
            p,
            "Rosinenbrot",
            "Mit vielen Rosinen, locker und mild.",
            "bread",
            "2.70",
            "5.20",
            500,
            (FR,),
            "Weizenmehl, Roggenmehl, Rosinen, Wasser, Sauerteig, Salz",
        ),
    ]
    spelt = [
        _loaf(
            p,
            "Dinkelkasten",
            "Dinkelvollkorn aus der Kastenform. Mild und nussig.",
            "spelt-bread",
            "3.25",
            "6.30",
            750,
            (DI, DO),
            "Dinkelvollkornmehl, Wasser, Dinkelsauerteig, Salz",
        )
    ]
    rolls = [
        _piece(p, "Weizenbrötchen", "0.60", "Außen knusprig.", "markt-broetchen", 60, ["gluten"]),
        _piece(
            p,
            "Körnerbrötchen",
            "1.10",
            "Mit Kürbiskernen und Sesam.",
            "markt-galerie-backwaren",
            80,
            ["gluten", "sesam"],
        ),
        _piece(
            p, "Laugenbrötchen", "0.90", "Weich und glänzend.", "markt-hero-tueten", 70, ["gluten"]
        ),
        _piece(p, "Laugenbrezel", "1.30", "Mit grobem Salz.", "pretzel", 85, ["gluten"]),
    ]
    extras = [
        _piece(p, "Butter", "3.40", "Gesalzen, im Stück.", "butter", 250, ["milch"]),
        _piece(p, "Bergkäse", "5.90", "Acht Monate gereift.", "markt-bergkaese", 200, ["milch"]),
        _piece(p, "Honig", "7.20", "Vom Imker am Kanal.", "honey-jar", 500, []),
    ]
    return [
        (
            "Brote",
            "brote",
            [],
            [
                (
                    "Roggen",
                    "roggen",
                    rye,
                    [],
                    "Macht dunkel, feucht und lange satt.",
                    "",
                    "rye-bread",
                ),
                ("Weizen", "weizen", wheat, [], "Hell, macht die Kruste.", "", "bread-loaf"),
                ("Dinkel", "dinkel", spelt, [], "Mild und nussig.", "", "spelt-bread"),
            ],
            "Acht Sorten, alle mit Sauerteig.",
            "",
            "bread-bakery",
        ),
        (
            "Brötchen",
            "broetchen",
            rolls,
            [],
            "Montag bis Samstag ab 7 Uhr.",
            "",
            "markt-broetchen",
        ),
        ("Dazu", "dazu", extras, [], "Was aufs Brot gehört.", "", "butter"),
    ]


def backplan_kit(kit_cls, product):
    """Кит «Tiedemann»; класс и строитель товара — из `demo_kits` (импорт оттуда был бы круговым)."""
    return kit_cls(
        key="bakery_plan",
        label="Brotwerkstatt Tiedemann",
        business_type="bakery",
        accent="#cb2c1b",
        subdomain="tiedemann",
        look="backplan",
        bundle="backplan",
        hero_image_kw="bread-bakery",
        # заголовок главной выводит план: у какого хлеба сегодня день
        hero_title="",
        hero_text="Acht Brote, jedes hat seine Tage. Suchen Sie Ihres, wir legen es zurück.",
        nav_style="panel",
        categories=_categories(product),
        featured=("Roggenlaib", "Bauernlaib", "Saatenbrot", "Weizenbrötchen", "Laugenbrezel"),
        promo_count=0,
        address=_ADDRESS,
        city="Münster",
        opening_hours_text="Mo–Fr 7:00–18:00 · Sa 7:00–14:00",
        opening_hours={**{d: ("07:00", "18:00") for d in range(5)}, 5: ("07:00", "14:00")},
        enable_modules=["orders"],
        home_blocks=[
            {
                "after": "products",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/chef-woman.webp",
                    "title": "Henrike füttert den Sauer seit 2011",
                    "body": "Er bekommt jeden Morgen um fünf Mehl und Wasser. Er treibt alle acht "
                    "Brote, Backhefe kommt keine hinein.",
                },
            },
            {
                "after": "products",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/markt-hero-tueten.webp",
                    "title": "Brötchen gibt es immer",
                    "body": "Montag bis Samstag ab 7 Uhr, vier Sorten. Dafür brauchen Sie keinen "
                    "Plan.",
                },
            },
        ],
        about_title="Brotwerkstatt Tiedemann",
        about_text="Von der Straße aus sehen Sie den Ofen. Der Eingang ist stufenlos, Räder stehen "
        "im Hof. In unserer Backstube verarbeiten wir auch Nüsse, Sesam und Milch.",
        faq=[
            (
                "Warum gibt es nicht jeden Tag alles?",
                "Sauerteig braucht Zeit. Ein Roggenlaib ruht fast einen ganzen Tag, bevor er in den "
                "Ofen kommt.",
            ),
            (
                "Wie lange hält sich das Brot?",
                "Im Tuch oder Brotkasten: Roggen etwa eine Woche, Weizen drei bis vier Tage.",
            ),
        ],
        config_patch={
            "pickup_slots": {"on": True, "step": 60, "capacity": 20, "lead": 60, "days": 7}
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

    plan = {
        "label": "Backplan",
        "type": "archetype",
        "target": "catalog",
        "desc": "Die Woche im Überblick",
    }
    goods = [
        category("Brote", "brote", "Acht Sorten, alle mit Sauerteig"),
        category("Brötchen", "broetchen", "Montag bis Samstag ab 7 Uhr"),
        category("Dazu", "dazu", "Butter, Käse, Honig"),
    ]
    shop = page("Werkstatt", "about", "Ofen, Weg und Zeiten")
    return {
        "top": {"style": "panel", "sticky": True, "items": [plan, *goods, shop]},
        "footer": {
            "columns": [
                {
                    "label": "Brot",
                    "items": [dict(plan), *(category(g["label"], g["target"]) for g in goods)],
                },
                {
                    "label": "Laden",
                    "items": [page("Werkstatt", "about"), page("Kontakt", "contact")],
                },
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                {"label": "Backplan", "type": "archetype", "target": "catalog", "icon": "🍞"},
                {"label": "Zurückgelegt", "type": "archetype", "target": "orders", "icon": "🗓️"},
            ],
        },
    }
