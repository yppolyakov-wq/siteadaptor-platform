"""FB-34 D8: демо «магазин для дома» (решение владельца 2026-12-23) — витрина дизайна «Katalog».

Товары, фото и тексты — направления «для дома» из кита `online_shop` («Weitwerk»): второй список
тех же товаров разъехался бы с первым и с переводами. Здесь только своё: состав, цифры о товаре,
скидка от количества, срок доставки, подборка с точками на фото, меню и подвал."""

from __future__ import annotations

import copy
from dataclasses import replace
from pathlib import Path

_BECHER = "Becher „Faust“ 350 ml"
_KANNE = "Teekanne „Bauch“ 1,2 l"
_KISSEN = "Kissenhülle „Grasnarbe“"
_KORB = "Korb „Seegras“, groß"
_VASE = "Vase „Halm“ Glas"
_KERZE = "Duftkerze „Zeder & Salz“"
_DECKE = "Wolldecke „Fjord“"

_PHOTOS = Path(__file__).resolve().parents[2] / "static" / "demo" / "photos"
_CATEGORIES = ("wohnen-textil", "kueche-tafel", "kaffee-tee", "pflege-bad", "papeterie-buero")

#: Своё у товара поверх спеки «Weitwerk»: `facts`, `quantity_discounts`, `img`, …
_PRODUCTS = {
    _BECHER: {
        "price": "18.00",
        "badge": "Neu",
        "img": ["becher-glaeser-regal", "becher-faust-steinzeug", "becher-faust-detail"],
        "quantity_discounts": [{"n": 4, "pct": 10}],
        "variants": [
            {"color": "Salbei", "price": "18.00", "stock": 26},
            {"color": "Creme", "price": "18.00", "stock": 27},
            {"color": "Anthrazit", "price": "18.00", "stock": 25},
        ],
        "facts": "350 ml | genug für einen großen Kaffee\n1.250 °C | gebrannt, daher sehr hart\n"
        "410 g | liegt satt in der Hand\n2 Jahre | Ersatz, wenn er springt",
    },
    _KANNE: {
        "facts": "1,2 l | reicht für vier Becher\n40 min | bleibt der Tee heiß\n"
        "5 Jahre | gibt es den Deckel nach\n24 × 15 × 16 cm | Breite, Tiefe, Höhe",
    },
    _DECKE: {
        "facts": "100 % | Lambswool aus einer Weberei\n1,4 kg | schwer und warm\n"
        "150 × 200 | groß genug für zwei"
    },
    _KERZE: {
        "quantity_discounts": [{"n": 3, "pct": 10}],
        "facts": "45 h | Brenndauer\n220 g | Rapswachs, nachfüllbar",
    },
    "Handtuch „Frottee“ 50 × 100": {"quantity_discounts": [{"n": 4, "pct": 15}]},
    "Espressotasse „Klein“, 2er": {"quantity_discounts": [{"n": 2, "pct": 5}, {"n": 4, "pct": 10}]},
    "Trinkglas „Rille“, 6er-Set": {"quantity_discounts": [{"n": 2, "pct": 10}]},
}

_FEATURED = (
    _BECHER,
    _KANNE,
    _DECKE,
    _VASE,
    _KERZE,
    "Schale „Mulde“, 4er-Set",
    "Espressotasse „Klein“, 2er",
    "Handtuch „Frottee“ 50 × 100",
)


def _walk(category):
    yield from category[2]
    if len(category) > 3 and isinstance(category[3], list):
        for child in category[3]:
            yield from _walk(child)


def _with_photo(items) -> list:
    """Дизайн держится на фото: товар с картинкой-заглушкой сюда не берём."""
    have = {p.stem for p in _PHOTOS.glob("*.webp")}
    out = []
    for item in items:
        photos = item["img"] if isinstance(item["img"], list) else [item["img"]]
        item["img"] = [kw for kw in photos if kw in have]
        if item["img"]:
            out.append(item)
    return out


def _categories(base) -> list:
    found = {c[1]: c for c in copy.deepcopy(base.categories)}
    out = []
    for slug in _CATEGORIES:
        entry = list(found[slug])
        entry[2] = _with_photo(entry[2])
        entry[3] = [(c[0], c[1], _with_photo(c[2]), *c[3:]) for c in entry[3]]
        entry[3] = [c for c in entry[3] if c[2]]
        out.append(tuple(entry))
    for category in out:
        for item in _walk(category):
            item["sku"] = ""  # артикулы — свои у кита
            item.update(_PRODUCTS.get(item["name"], {}))
            axes = [v for v in item["variants"] if isinstance(v, dict)]
            if axes and all(v.get("color") and not v.get("size") for v in axes):
                item["variant_style"] = "color"  # один цвет — кружками, как в макете
    return out


def home_kit(base):
    """Кит «Weitwerk Zuhause» из кита `online_shop`."""
    categories = _categories(base)
    names = [item["name"] for category in categories for item in _walk(category)]
    at = names.index
    combos = [
        {
            "name": "Mit Kanne „Bauch“",
            "description": "Becher und Kanne zusammen — in einem Karton.",
            "price": "72.00",
            "category": "kaffee-tee",
            "photos": ["teekanne-bauch-steinzeug"],
            "groups": [
                {"label": "Kanne", "included": True, "products": [_KANNE]},
                {"label": "Becher", "included": True, "products": [_BECHER]},
            ],
        },
        *[c for c in base.combos if c["name"] in ("Set „Sofaabend“", "Set „Schreibtisch“")],
    ]
    shipping = copy.deepcopy(base.shipping)
    for method in shipping:
        if method["kind"] == "carrier":
            method.update(days_min=1, days_max=2, cutoff="14:00", ship_region="NW")
        elif method["kind"] == "courier":
            method.update(days_min=0, days_max=1, cutoff="11:00", ship_region="NW")
    return replace(
        base,
        key="home_shop",
        label="Weitwerk Zuhause",
        subdomain="zuhause",
        accent="#0d4f49",
        look="katalog",
        bundle="katalog",
        phone="",
        categories=categories,
        featured=_FEATURED,
        hero_image_kw="wohnen-textil-uebersicht",
        hero_title="Weitwerk Zuhause",
        hero_text="Dinge fürs Zuhause, die lange bleiben.",
        heroes=[
            {
                "image_kw": "wohnen-textil-uebersicht",
                "title": "Dinge fürs Zuhause, die lange bleiben",
                "text": "Geschirr, Textilien, Licht und Papier. Versand in 1–2 Tagen oder heute "
                "im Laden abholen.",
                "button_label": "Zum Sortiment",
                "button_url": "/sortiment/",
            }
        ],
        usp=[
            ("shipping", "Versand in 1–2 Tagen"),
            ("returns", "30 Tage Rückgabe"),
            ("payment", "Rechnung und Vorkasse"),
            ("local", "Abholen in der Ackerstraße"),
        ],
        menus=_menus(),
        combos=combos,
        shipping=shipping,
        collections=[
            (
                "Ein ruhiges Wohnzimmer",
                {
                    "products": [at(_KISSEN), at(_KORB), at(_VASE)],
                    "photos": ["wohnen-textil-uebersicht"],
                    "points": {at(_KISSEN): [50, 63], at(_KORB): [4, 80], at(_VASE): [97, 51]},
                },
            ),
            (
                "Unter 30 €",
                {
                    "products": [
                        i
                        for i, n in enumerate(names)
                        if n in (_BECHER, "Geschirrtuch „Streifen“, 3er", "Seife „Salzluft“")
                    ]
                },
            ),
        ],
        home_blocks=[
            {
                "after": "categories",
                "pin": True,
                "key": "list",
                "data": {
                    "source": "products",
                    "collection": "ein-ruhiges-wohnzimmer",
                    "out": "szene",
                },
            }
        ],
        promotions_spec=[
            {
                "title": "Wolldecke „Fjord“ −20 %",
                "product": at(_DECKE),
                "percent": 20,
                "discount_style": "percent",
                "group": "Wochenangebote",
                "ends_in_days": 7,
                "desc": "Jede Woche ein Stück aus Wohnen & Textil reduziert.",
                "images": ["decke-fjord-lambswool"],
            },
            {
                "title": "Schneidebrett „Scheibe“ −15 %",
                "product": at("Schneidebrett „Scheibe“ Eiche"),
                "percent": 15,
                "discount_style": "percent",
                "group": "Wochenangebote",
                "ends_in_days": 14,
                "images": ["brett-scheibe-eiche"],
            },
            {
                "title": "Bräter „Sonntag“ −18 %",
                "product": at("Bräter „Sonntag“ 4,5 l"),
                "percent": 18,
                "discount_style": "percent",
                "group": "Wochenangebote",
                "ends_in_days": 10,
                "images": ["braeter-sonntag-emaille"],
            },
        ],
        reviews_seed=[r for r in base.reviews_seed if "Größentabellen" not in r[1]],
        product_reviews=[
            (at(_BECHER), 5, "Familie Becker", "os.becker@example.com", "Liegt gut in der Hand."),
            (at(_BECHER), 5, "Ines B.", "os.ines@example.com", "Der Kaffee bleibt lange warm."),
            (at(_BECHER), 4, "Tarek A.", "os.tarek@example.com", "Schwer, genau wie beschrieben."),
            (at(_KANNE), 5, "Nadine H.", "os.nadine@example.com", "Tropft nicht."),
            (at(_DECKE), 5, "Ines B.", "os.ines@example.com", "Schwer und warm."),
            (
                at(_KERZE),
                5,
                "Tarek A.",
                "os.tarek@example.com",
                "Duftet, ohne aufdringlich zu sein.",
            ),
        ],
        combo_reviews=[],
        blog_posts=[],
        cta={},
        about_text="",
        faq=[f for f in base.faq if "Größe" not in f[0]],
        gallery_kw=[],
        size_tables={"wohnen-textil": base.size_tables["wohnen-textil"]},
        section_layouts={"categories": {"cols": 5}},  # пять разделов — полный ряд
        team=[],
        section_data={},
        section_titles={"products": "Beliebt gerade", "categories": "Bereiche"},
        section_intros={},
        section_styles={},
        config_patch={"catalog_page_style": "navigator", "category_page_style": "navigator"},
        page_presets=[],
        page_layouts={},
        i18n={},
    )


def _menus() -> dict:
    def category(label, slug):
        return {"label": label, "type": "category", "auto": True, "target": slug}

    def link(label, url):
        return {"label": label, "type": "url", "target": url}

    top = [
        category("Wohnen", "wohnen-textil"),
        category("Küche & Tafel", "kueche-tafel"),
        category("Kaffee & Tee", "kaffee-tee"),
        category("Pflege & Bad", "pflege-bad"),
        category("Papeterie", "papeterie-buero"),
        {"label": "Sets", "type": "page", "target": "combos"},
        {"label": "Sale", "type": "archetype", "target": "promotions"},
        {"label": "Bewertungen", "type": "page", "target": "reviews"},
    ]
    return {
        "top": {"style": "shop", "sticky": True, "items": top},
        "footer": {
            "columns": [
                {
                    "label": "Sortiment",
                    "items": [{k: v for k, v in item.items() if k != "auto"} for item in top[:5]],
                },
                {
                    "label": "Hilfe",
                    "items": [
                        link("Versand", "/versand/"),
                        link("Rückgabe", "/widerruf/"),
                        link("Merkzettel", "/merkzettel/"),
                        link("Warenkorb", "/warenkorb/"),
                    ],
                },
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                {"label": "Sortiment", "type": "archetype", "target": "catalog", "icon": "🛍️"},
                {"label": "Sale", "type": "archetype", "target": "promotions", "icon": "🏷️"},
                {"label": "Merkzettel", "type": "url", "target": "/merkzettel/", "icon": "❤️"},
                {"label": "Korb", "type": "archetype", "target": "orders", "icon": "🧺"},
            ],
        },
    }
