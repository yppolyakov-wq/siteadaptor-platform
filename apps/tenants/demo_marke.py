"""FB-34: демо «мастерская» (макет B «Marke», утверждён 2026-12-23) — Nahtwerk, Düsseldorf.

Семь изделий из кожи с настоящими фото. Ремонт и вопросы — письмом бизнесу; монограмму и срок
изготовления добавит срез «Основа» (план §18)."""

from __future__ import annotations

_ADDRESS = "Ackerstraße 12, 40233 Düsseldorf"
_BELTS = ("85 cm", "90 cm", "95 cm", "100 cm", "105 cm", "110 cm")
_LEDER = "Rind, pflanzlich gegerbt, aus Schleswig"


def _colors(price, *names) -> list:
    return [{"color": n, "size": "", "price": price, "stock": 4} for n in names]


def _sizes(price, names) -> list:
    return [{"color": "", "size": n, "price": price, "stock": 5} for n in names]


def _categories(p) -> list:
    def item(*args, facts="", **kw):
        return {**p(*args, **kw), "facts": facts}

    taschen = [
        item(
            "Kontor",
            "289.00",
            "Aktentasche für Laptop, Ordner und Butterbrot. Wird mit jedem Jahr dunkler und schöner.",
            ["ol-sub-taschen", "ol-duffel"],
            variants=_colors("289.00", "Cognac", "Schwarz", "Oliv"),
            material=_LEDER,
            care="Zweimal im Jahr fetten, eine Dose liegt bei",
            origin="Düsseldorf",
            facts="Leder | 2,4 mm stark, mit der Zeit immer weicher\n"
            "Garn | Leinen, gewachst, 0,8 mm\n"
            "Beschläge | Messing massiv, ohne Beschichtung\n"
            "Maße | 40 × 30 × 11 cm, 1,6 kg, Laptop bis 15 Zoll\n"
            "Genäht von | Lena Brandt, sie signiert innen neben der Schnalle",
        ),
        item(
            "Wochenende",
            "389.00",
            "Reisetasche für zwei bis drei Tage. Passt ins Gepäckfach.",
            "ol-duffel",
            variants=_colors("389.00", "Cognac", "Schwarz"),
            material=_LEDER,
            care="Zweimal im Jahr fetten",
            origin="Düsseldorf",
            facts="Garn | Leinen, gewachst, 0,8 mm\nMaße | 52 × 28 × 24 cm, 2,1 kg",
        ),
    ]
    guertel = [
        item(
            "Tau",
            "79.00",
            "Gürtel, 4 cm breit. Einmal gefaltet, einmal genäht, ein Leben lang.",
            "guertel-tau",
            variants=_sizes("79.00", _BELTS),
            material=_LEDER,
            origin="Düsseldorf",
            facts="Breite | 4 cm\nSchließe | Zink, gebürstet",
        ),
        item(
            "Riegel",
            "95.00",
            "Gürtel mit Schließe aus massivem Messing.",
            "leather-belt",
            variants=_sizes("95.00", _BELTS),
            material=_LEDER,
            origin="Düsseldorf",
            facts="Breite | 3,5 cm\nSchließe | Messing massiv",
        ),
        item(
            "Bogen",
            "69.00",
            "Schmaler Gürtel, 3 cm, für Hose und Kleid.",
            "sub-guertel",
            variants=_sizes("69.00", _BELTS),
            material=_LEDER,
            origin="Düsseldorf",
            facts="Breite | 3 cm\nSchließe | Messing massiv",
        ),
    ]
    kleines = [
        item(
            "Falz",
            "69.00",
            "Geldbörse mit Münzfach und Platz für acht Karten.",
            "wallets-shelf",
            stock=12,
            material=_LEDER,
            origin="Düsseldorf",
            facts="Platz | 8 Karten, Scheine, Münzen\nMaße | 11 × 9 cm",
        ),
        item(
            "Zeit",
            "45.00",
            "Uhrenband mit gerader Naht, passt an die meisten Uhren.",
            "ol-watch-leather",
            variants=_sizes("45.00", ("18 mm", "20 mm")),
            material=_LEDER,
            origin="Düsseldorf",
            facts="Wechsel | ohne Werkzeug, mit Schnellverschluss",
        ),
    ]
    return [
        ("Taschen", "taschen", taschen, [], "Zum Arbeiten und Reisen", "", "ol-sub-taschen"),
        ("Gürtel", "guertel", guertel, [], "In Ihrer Länge", "", "guertel-tau"),
        ("Kleines", "kleines", kleines, [], "Geldbörse und Uhrenband", "", "wallets-shelf"),
    ]


def marke_kit(kit_cls, product):
    """Кит «Nahtwerk»; класс и строитель товара — из `demo_kits` (импорт оттуда был бы круговым)."""
    categories = _categories(product)
    names = [item["name"] for category in categories for item in category[2]]
    at = names.index
    return kit_cls(
        key="leather_workshop",
        label="Nahtwerk",
        business_type="online_shop",
        accent="#1b1d22",
        subdomain="nahtwerk",
        look="marke",
        bundle="marke",
        card_style="katalog",
        variant_style="axes",
        hero_image_kw="ol-duffel",
        hero_title="Gemacht, um repariert zu werden.",
        hero_text="Taschen und Gürtel aus einem Leder, einer Werkstatt, sieben Paar Händen.",
        heroes=[
            {
                "image_kw": "ol-duffel",
                "title": "Gemacht, um repariert zu werden.",
                "text": "Taschen und Gürtel aus einem Leder, einer Werkstatt, sieben Paar Händen.",
                "button_label": "Die sieben Stücke ansehen",
                "button_url": "/sortiment/",
            }
        ],
        nav_style="panel",
        categories=categories,
        featured=("Kontor", "Tau", "Falz", "Riegel"),
        promo_count=0,
        address=_ADDRESS,
        city="Düsseldorf",
        opening_hours_text="Do–Sa 11:00–18:00",
        opening_hours={d: ("11:00", "18:00") for d in range(3, 6)},
        enable_modules=["orders", "inbox"],
        shipping=[
            {
                "kind": "carrier",
                "carrier": "dhl",
                "service": "home",
                "fee_cents": 0,
                "delivery_time": "2–3 Werktage",
                "days_min": 1,
                "days_max": 2,
                "cutoff": "14:00",
                "ship_region": "NW",
            },
            {"kind": "pickup"},
        ],
        delivery={"enabled": True, "fee_cents": 0, "free_cents": 0, "min_cents": 0},
        payments={
            "vorkasse": True,
            "bank_holder": "Nahtwerk GmbH",
            "bank_iban": "DE02 1203 0000 0000 2020 51",
            "bank_bic": "DUSSDEDDXXX",
            "invoice_b2b": True,
        },
        gallery_kw=["shop-atelier-werkstatt", "shop-atelier-versand", "ol-sub-taschen"],
        process=[
            ("Zuschneiden", "Aus einer Haut werden zwei Taschen. Reste werden Schlüsselbänder."),
            ("Nähen", "Sattlerstich mit zwei Nadeln. Reißt ein Faden, hält der andere."),
            ("Kanten schleifen", "Viermal, bis das Leder glänzt. Das dauert am längsten."),
        ],
        section_titles={"products": "Vier von sieben"},
        section_layouts={"products": {"preset": "cols2", "rows": 2}},
        section_data={"products": {"only": "featured", "sort": "price_desc"}},
        section_styles={"reviews": "quotes"},
        home_blocks=[
            {
                "after": "hero",
                "pin": True,
                "key": "text",
                "data": {
                    "title": "Wir machen sieben Dinge. Mehr brauchen wir nicht, und Sie "
                    "wahrscheinlich auch nicht.",
                    "body": "Jedes nähen wir in Düsseldorf, jedes nehmen wir zurück, wenn eine "
                    "Naht aufgeht.",
                },
            },
            {
                "after": "process",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/shop-atelier-versand.webp",
                    "title": "Naht auf? Schicken Sie sie uns.",
                    "body": "Wir reparieren jedes Stück, auch nach zwanzig Jahren. Nähte "
                    "kostenlos, Schnallen und Futter zum Materialpreis.",
                },
            },
        ],
        page_blocks={
            "product_detail": [
                (
                    "image_text",
                    {
                        "url": "/static/demo/photos/ol-duffel.webp",
                        "title": "So altert unser Leder",
                        "body": "Diese Reisetasche ist elf Jahre alt. Sonne, Regen und Hände haben "
                        "sie gefärbt. Kratzer verschwinden beim Fetten, der Rest bleibt als "
                        "Geschichte.",
                        "side": "right",
                    },
                )
            ]
        },
        product_reviews=[
            (
                at("Kontor"),
                5,
                "Friederike L.",
                "friederike@example.com",
                "Meine Kontor hat elf Jahre Zugfahren hinter sich und sieht besser aus als ich.",
            ),
            (at("Tau"), 5, "Jonas R.", "jonas@example.com", "Sitzt, hält und riecht nach Leder."),
        ],
        reviews_seed=[
            (
                5,
                "Meine Kontor hat elf Jahre Zugfahren hinter sich und sieht besser aus als ich.",
                "friederike@example.com",
            ),
        ],
        faq=[
            (
                "Welche Gürtellänge brauche ich?",
                "Messen Sie einen Gürtel, der passt: von der Schließe bis zum benutzten Loch.",
            ),
            (
                "Wie melde ich eine Reparatur an?",
                "Schreiben Sie uns mit einem Foto der Stelle. Wir nennen Ihnen Preis und Dauer, "
                "bevor Sie etwas schicken.",
            ),
        ],
        config_patch={
            "catalog_title": "Alle Stücke",
            "catalog_sort": "price_desc",
            "gift_wrap": {"price_cents": 0},
        },
        sections_off=["promotions"],
        menus=_menus(),
        seed_records=True,
    )


def _menus() -> dict:
    from .demo_i18n import t

    def named(label, **node):
        """Пункт меню с подписью на языках сайта — из того же словаря, что и весь кит."""
        names = {loc: t(label, loc) for loc in ("en", "ru", "uk", "tr")}
        return {"label": label, "label_i18n": {k: v for k, v in names.items() if v}, **node}

    def category(label, slug):
        return named(label, type="category", auto=True, target=slug)

    def link(label, url):
        return named(label, type="url", target=url)

    top = [
        category("Taschen", "taschen"),
        category("Gürtel", "guertel"),
        category("Kleines", "kleines"),
        named("Werkstatt", type="page", target="gallery"),
        named("Stimmen", type="page", target="reviews"),
    ]
    return {
        "top": {"style": "panel", "sticky": True, "items": top},
        "footer": {
            "columns": [
                {
                    "label": "Stücke",
                    "items": [{k: v for k, v in i.items() if k != "auto"} for i in top[:3]],
                },
                {
                    "label": "Service",
                    "items": [
                        link("Versand", "/versand/"),
                        link("Rückgabe", "/widerruf/"),
                        named("Werkstatt", type="page", target="gallery"),
                    ],
                },
            ]
        },
        "bottom": {
            "enabled": True,
            "items": [
                named("Stücke", type="archetype", target="catalog", icon="👜"),
                named("Werkstatt", type="page", target="gallery", icon="🧵"),
                named("Korb", type="archetype", target="orders", icon="🛍️"),
            ],
        },
    }
