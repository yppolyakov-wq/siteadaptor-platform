"""FB-34: демо «бутик» (макет D «Lookbook», утверждён 2026-12-23) — Marlene, Düsseldorf.

Каждый товар с настоящим фото из `static/demo/photos`; образы на главной — обычные подборки с фото
и точками, «Nach Farbe stöbern» — цвета вариантов, примерка — запись и резерв «In der Anprobe»."""

from __future__ import annotations

from .demo_klassik import _axes

_ADDRESS = "Ackerstraße 12, 40233 Düsseldorf"
_LETTERS = ("XS", "S", "M", "L", "XL")
_HOSEN = ("26", "28", "30", "32", "34")

_MANTEL = "Wollmantel „Rosa“"
_ZOPF = "Strickjacke „Zopf“"
_JEANS = "Jeans „Gerade“"
_FELD = "Kleid „Feld“"
_RANKE = "Abendkleid „Ranke“"
_TASCHE = "Tasche „Leinen“"
_SANDALE = "Sandale „Strand“"
_CREOLEN = "Creolen „Ebbe“"


def _categories(p) -> list:
    kleider = [
        p(
            _FELD,
            "109.00",
            "Fließender Stoff, gerader Fall, knielang. Bewegt sich mit dem Wind.",
            "mar-kleid-feld",
            variants=_axes("109.00", ("Gelb", "Salbei"), _LETTERS[:4]),
            material="100 % Viskose",
            care="30 °C, auf links",
        ),
        p(
            _RANKE,
            "249.00",
            "Bestickter Tüll über einem weichen Unterkleid. Bodenlang, Träger verstellbar.",
            "dress",
            variants=_axes("249.00", ("Creme",), ("34", "36", "38", "40", "42"), out=("34",)),
            material="Oberstoff Polyester, Futter Viskose",
            care="Reinigung",
        ),
    ]
    strick = [
        p(
            _ZOPF,
            "99.00",
            "Dicker Zopfstrick, runde Knöpfe, weite Ärmel.",
            "cardigan",
            variants=_axes("99.00", ("Creme",), ("S", "M", "L")),
            material="70 % Baumwolle, 30 % Wolle",
            care="Wollprogramm, liegend trocknen",
        ),
        p(
            "Pullover „Blüte“",
            "119.00",
            "Buntes Blütenmuster, von Hand gestrickt. Kein Stück gleicht dem anderen.",
            "knitwear",
            variants=_axes("119.00", ("Orange",), ("S", "M", "L", "XL")),
            material="100 % Schurwolle",
            care="Handwäsche",
        ),
        p(
            "Pullover „Morgen“",
            "79.00",
            "Weicher Baumwollpullover, gerade geschnitten.",
            "pullover-duenung-feinstrick",
            variants=_axes("79.00", ("Creme",), _LETTERS),
            material="100 % Baumwolle",
            care="30 °C",
        ),
        p(
            "T-Shirt „Leicht“",
            "29.00",
            "Bio-Baumwolle, blickdicht und trotzdem leicht.",
            "tshirt",
            variants=_axes("29.00", ("Weiß", "Creme", "Schwarz"), (*_LETTERS, "XXL")),
            material="100 % Bio-Baumwolle",
            care="40 °C",
        ),
    ]
    maentel = [
        p(
            _MANTEL,
            "189.00",
            "Gerader Schnitt, zwei tiefe Taschen, Wolle mit etwas Kaschmir. Leicht genug für den "
            "Frühling, warm genug für den Rest.",
            ["jacken-westen-garderobe", "mar-mantel-revers", "mar-mantel-knopf"],
            variants=_axes("189.00", ("Rosa", "Beige"), _LETTERS, out=("XL",)),
            material="90 % Wolle, 10 % Kaschmir, Futter aus Viskose",
            care="Lüften reicht meistens, sonst in die Reinigung",
            origin="Italien",
        ),
    ]
    hosen = [
        p(
            _JEANS,
            "79.00",
            "Gerades Bein, mittlere Leibhöhe, fester Stoff.",
            "jeans",
            variants=_axes("79.00", ("Hellblau",), _HOSEN),
            material="99 % Baumwolle, 1 % Elasthan",
            care="30 °C, auf links",
        ),
        p(
            "Shorts „Hell“",
            "59.00",
            "Helle Waschung, hoher Bund, offene Kanten.",
            "mar-shorts-hell",
            variants=_axes("59.00", ("Hellblau",), _HOSEN[:4]),
            material="100 % Baumwolle",
            care="30 °C, auf links",
        ),
    ]
    dazu = [
        p(
            _TASCHE,
            "45.00",
            "Festes Leinen, Innenfach, passt ein großer Einkauf hinein.",
            "canvas-bag",
            stock=14,
            material="100 % Leinen",
            care="30 °C, in Form ziehen",
        ),
        p(
            "Schal „Zeder“",
            "59.00",
            "180 cm lang, mit Fransen.",
            "schal-zeder",
            stock=9,
            material="80 % Wolle, 20 % Polyamid",
            care="Handwäsche",
        ),
        p(
            "Mütze „Birke“",
            "35.00",
            "Grob gestrickt, mit Bommel. Passt den meisten.",
            "muetze-birke",
            stock=18,
            material="50 % Wolle, 50 % Polyacryl",
            care="Handwäsche",
        ),
        p(
            _SANDALE,
            "69.00",
            "Flache Sandale mit weichem Riemen.",
            "bereich-sandalen",
            variants=_axes("69.00", ("Beige",), ("36", "37", "38", "39", "40", "41")),
            material="Obermaterial Textil, Sohle Gummi",
        ),
    ]
    schmuck = [
        p(
            _CREOLEN,
            "39.00",
            "Schlicht und leicht, 3 cm Durchmesser.",
            "creolen-ebbe",
            stock=20,
            material="Messing, vergoldet",
        ),
        p(
            "Ohrhänger „Farn“",
            "49.00",
            "Feine Blätter an einer kurzen Kette.",
            "ohrhaenger-farn",
            stock=8,
            material="Messing, vergoldet",
        ),
        p(
            "Armband „Mond“",
            "35.00",
            "Zarte Kette mit kleinem Mond, Länge verstellbar.",
            "armband-ufer",
            stock=12,
            material="Messing, vergoldet",
        ),
        p(
            "Armband „Perle“",
            "42.00",
            "Helle Perlen auf elastischem Band.",
            "armband-gischt",
            stock=10,
            material="Glasperlen",
        ),
        p(
            "Ring „Reihe“",
            "55.00",
            "Schmaler Ring mit einer Reihe klarer Steine.",
            "ring-firn",
            stock=6,
            material="Silber, vergoldet, Zirkonia",
        ),
    ]
    return [
        ("Kleider", "kleider", kleider, [], "Kurz, lang oder für den Abend", "", "mar-kleid-feld"),
        ("Strick & Shirts", "strick", strick, [], "Weich und farbig", "", "cardigan"),
        ("Mäntel", "maentel", maentel, [], "Wolle, gerade geschnitten", "", "mar-mantel-revers"),
        ("Hosen", "hosen", hosen, [], "Jeans und Shorts", "", "jeans"),
        (
            "Taschen & Tücher",
            "accessoires",
            dazu,
            [],
            "Kleine Dinge, viel Freude",
            "",
            "canvas-bag",
        ),
        ("Schmuck", "schmuck", schmuck, [], "Vergoldet und versilbert", "", "creolen-ebbe"),
    ]


def _look(slug: str, text: str) -> dict:
    return {
        "after": "hero",
        "pin": True,
        "key": "list",
        "data": {"source": "products", "collection": slug, "out": "szene", "intro": text},
    }


def lookbook_kit(kit_cls, product):
    """Кит «Marlene»; класс и строитель товара — из `demo_kits` (импорт оттуда был бы круговым)."""
    categories = _categories(product)
    names = [item["name"] for category in categories for item in category[2]]
    at = names.index
    return kit_cls(
        key="lookbook_boutique",
        label="Marlene",
        business_type="clothing",
        accent="#8b2f52",
        subdomain="marlene",
        look="lookbook",
        bundle="lookbook",
        card_style="katalog",
        variant_style="axes",
        hero_image_kw="dress",
        hero_title="Kleider für helle Tage",
        hero_text="Die Frühlingskollektion ist da: Wolle, Baumwolle und viel Farbe.",
        heroes=[
            {
                "image_kw": "dress",
                "title": "Kleider für helle Tage",
                "text": "Die Frühlingskollektion ist da: Wolle, Baumwolle und viel Farbe.",
                "button_label": "Kollektion ansehen",
                "button_url": "/sortiment/",
            }
        ],
        nav_style="panel",
        categories=categories,
        # первые четыре — «Neu im Laden», ещё два — по бокам баннера
        featured=(
            "Shorts „Hell“",
            "Schal „Zeder“",
            "T-Shirt „Leicht“",
            _SANDALE,
            "Pullover „Blüte“",
            _ZOPF,
        ),
        promo_count=0,
        address=_ADDRESS,
        city="Düsseldorf",
        opening_hours_text="Mo–Sa 10:00–18:00",
        opening_hours={d: ("10:00", "18:00") for d in range(6)},
        services=[
            ("Anprobe mit Beratung", 45, "0.00", "Wir legen Ihnen bis zu fünf Stücke zurück."),
            ("Saum kürzen", 15, "16.00", "Fertig in drei Tagen."),
        ],
        resources=[
            {
                "name": "Anprobe",
                "type": "staff",
                "start": "10:00",
                "end": "18:00",
                "slot": 15,
                "weekdays": range(0, 6),
            }
        ],
        enable_modules=["orders", "booking", "inbox"],
        enable_anprobe=True,
        shipping=[
            {
                "kind": "carrier",
                "carrier": "dhl",
                "service": "home",
                "fee_cents": 490,
                "free_from_cents": 8000,
                "delivery_time": "2–3 Werktage",
                "days_min": 1,
                "days_max": 2,
                "cutoff": "14:00",
                "ship_region": "NW",
            },
            {"kind": "pickup"},
        ],
        delivery={"enabled": True, "fee_cents": 490, "free_cents": 8000, "min_cents": 0},
        payments={
            "vorkasse": True,
            "bank_holder": "Marlene Mode GmbH",
            "bank_iban": "DE02 1203 0000 0000 2020 51",
            "bank_bic": "DUSSDEDDXXX",
            "invoice_b2b": True,
        },
        section_titles={"products": "Neu im Laden"},
        section_layouts={"products": {"preset": "cols4", "rows": 1}, "categories": {"cols": 3}},
        section_styles={"reviews": "quotes"},
        collections=[
            (
                "Rosa für jeden Tag",
                {
                    "products": [at(_MANTEL), at(_ZOPF), at(_JEANS), at(_CREOLEN)],
                    "photos": ["mar-look-rosa"],
                    "points": {at(_MANTEL): [50, 45]},
                },
            ),
            (
                "Sonntag am Feld",
                {
                    "products": [at(_FELD), at(_TASCHE), at(_SANDALE)],
                    "photos": ["mar-look-feld"],
                    "points": {at(_FELD): [44, 42]},
                },
            ),
        ],
        home_blocks=[
            _look(
                "sonntag-am-feld",
                "Ein Kleid, das sich mit dem Wind bewegt. Dazu eine große Tasche und flache "
                "Sandalen.",
            ),
            _look(
                "rosa-fur-jeden-tag",
                "Ein Mantel, der gute Laune macht. Darunter Strick und eine schlichte Jeans.",
            ),
            {
                "after": "products",
                "pin": True,
                "key": "banner",
                "data": {
                    "url": "/static/demo/photos/clothing-rack.webp",
                    "title": "Erst anprobieren?",
                    "text": "Wir legen Ihnen bis zu fünf Stücke zurück. Sie kommen vorbei, wir "
                    "haben Kaffee und gutes Licht.",
                    "button_label": "Anprobe vereinbaren",
                    "button_url": "/termin/",
                    "align": "left",
                },
            },
        ],
        product_reviews=[
            (
                at(_MANTEL),
                5,
                "Katrin W.",
                "katrin@example.com",
                "Der Mantel ist so rosa wie auf dem Foto. Und so warm, wie ich gehofft habe.",
            ),
            (at(_FELD), 5, "Lena S.", "lena@example.com", "Fällt wunderbar leicht."),
            (at(_ZOPF), 4, "Aylin K.", "aylin@example.com", "Weich, aber etwas weit."),
        ],
        reviews_seed=[
            (
                5,
                "Der Mantel ist so rosa wie auf dem Foto. Und so warm, wie ich gehofft habe.",
                "katrin@example.com",
            ),
        ],
        faq=[
            (
                "Wie läuft die Anprobe?",
                "Sie suchen bis zu fünf Stücke aus, wir legen sie zurück. Kaufen müssen Sie nichts.",
            ),
            (
                "Welche Größe passt mir?",
                "Vergleichen Sie Ihre Maße mit der Größentabelle beim Artikel. Zwischen zwei "
                "Größen nehmen Sie bei Mänteln die größere.",
            ),
        ],
        size_tables={
            "maentel": "Größe | Brust (cm) | Länge (cm) | Ärmel (cm)\nXS | 98 | 100 | 59\n"
            "S | 102 | 102 | 60\nM | 106 | 104 | 61\nL | 112 | 106 | 62\nXL | 118 | 108 | 63",
        },
        config_patch={"catalog_title": "Kollektion", "gift_wrap": {"price_cents": 490}},
        sections_off=["promotions"],
        menus=_menus(),
        seed_records=True,
    )


def _menus() -> dict:
    def category(label, slug):
        return {"label": label, "type": "category", "auto": True, "target": slug}

    def link(label, url):
        return {"label": label, "type": "url", "target": url}

    top = [
        category("Kleider", "kleider"),
        category("Strick & Shirts", "strick"),
        category("Mäntel", "maentel"),
        category("Hosen", "hosen"),
        category("Taschen & Tücher", "accessoires"),
        category("Schmuck", "schmuck"),
        {"label": "Anprobe", "type": "archetype", "target": "booking"},
        {"label": "Stimmen", "type": "page", "target": "reviews"},
    ]
    return {
        "top": {"style": "panel", "sticky": True, "items": top},
        "footer": {
            "columns": [
                {
                    "label": "Kollektion",
                    "items": [{k: v for k, v in i.items() if k != "auto"} for i in top[:6]],
                },
                {
                    "label": "Service",
                    "items": [
                        link("Anprobe", "/termin/"),
                        link("Versand", "/versand/"),
                        link("Rückgabe", "/widerruf/"),
                    ],
                },
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                {"label": "Kollektion", "type": "archetype", "target": "catalog", "icon": "👗"},
                {"label": "Anprobe", "type": "archetype", "target": "booking", "icon": "🪞"},
                {"label": "Korb", "type": "archetype", "target": "orders", "icon": "👜"},
            ],
        },
    }
