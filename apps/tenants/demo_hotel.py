"""FB-34.90.5: демо городской гостиницы «Immergrün» — витрина дизайна «Direkt buchen» (утверждён 2027-01-02).

Онлайн-оплаты у демо нет, бронь ждёт хозяина — поэтому тексты не обещают ни оплаты картой на сайте, ни
мгновенного подтверждения."""

from __future__ import annotations

_ROOMS = [
    {
        "name": "Kompaktzimmer",
        "qty": 18,
        "price": "98",
        "weekend": "112",
        "guests": 2,
        "description": "Für eine Nacht oder drei, wenn Sie ohnehin den ganzen Tag unterwegs sind.",
        "photos": ["zimmer-gelber-stuhl", "handtuecher-stapel-frottee"],
        "area": 16,
        "bed": "Bett 140 cm",
        "amenities": ["wifi", "tv", "shower", "desk", "hairdryer", "nonsmoking"],
    },
    {
        "name": "Komfortzimmer",
        "qty": 20,
        "price": "115",
        "weekend": "132",
        "guests": 2,
        "description": "Großes Bett, Schreibtisch am Fenster und ein Sessel, in dem man wirklich sitzt.",
        "photos": ["zimmer-graublau", "decken-kissen-sofa", "modern-bathroom"],
        "area": 22,
        "bed": "Bett 180 cm",
        "amenities": ["wifi", "tv", "shower", "desk", "coffee", "hairdryer", "nonsmoking"],
    },
    {
        "name": "Eckzimmer",
        "qty": 4,
        "price": "137",
        "weekend": "158",
        "guests": 2,
        "description": "Zwei Fensterseiten, viel Licht und Platz für den Koffer, ohne darüber zu steigen.",
        "photos": ["zimmer-holz-lampen", "modern-bathroom"],
        "area": 28,
        "bed": "Bett 180 cm",
        "amenities": ["wifi", "tv", "bath", "desk", "coffee", "hairdryer", "nonsmoking"],
    },
    {
        "name": "Familienzimmer",
        "qty": 6,
        "price": "156",
        "weekend": "182",
        "guests": 4,
        "description": "Vier Schlafplätze in zwei Betten. Für zwei ist es großzügig.",
        "photos": ["zimmer-zwei-breite-betten", "zimmer-zwei-betten"],
        "area": 34,
        "bed": "Zwei breite Betten",
        "amenities": ["wifi", "tv", "bath", "coffee", "hairdryer", "nonsmoking"],
    },
]


def hotel_direkt_kit(kit_cls):
    """Кит «Hotel Immergrün»; класс — из `demo_kits` (импорт оттуда был бы круговым)."""
    return kit_cls(
        key="city_hotel",
        label="Hotel Immergrün",
        business_type="hotel",
        subdomain="immergruen",
        accent="#8c3b2e",
        look="hotel_direkt",
        bundle="hotel_direkt",
        nav_style="panel",
        hero_image_kw="zimmer-holz-lampen",
        hero_title="Mitten in Münster schlafen",
        hero_text="48 Zimmer, fünf Minuten zu Fuß zum Prinzipalmarkt",
        about_title="Hier buchen Sie direkt bei uns",
        about_text="Kein Portal dazwischen: Ihre Anfrage liegt sofort an der Rezeption, und wenn "
        "etwas ist, sprechen Sie mit uns. Die Summe, die Sie sehen, ist die Summe, die Sie zahlen.",
        address="Lindenstieg 4, 48143 Münster",
        city="Münster",
        phone="0171 3920091",
        opening_hours_text="Rezeption täglich 6:30–23:00",
        opening_hours={d: ("06:30", "23:00") for d in range(7)},
        enable_modules=["stays"],
        stay_units=_ROOMS,
        rate_plans=[
            {"name": "Flexibel", "free_cancel_days": 2, "sort": 1},
            {
                "name": "Mit Frühstück",
                "surcharge": "28",
                "meal": "breakfast",
                "free_cancel_days": 2,
                "sort": 2,
                "description": "Frühstück für alle im Zimmer",
            },
            {
                "name": "Sparpreis",
                "percent": -12,
                "cancellation": "non_refundable",
                "sort": 3,
            },
        ],
        kurtaxe="2.50",
        occupancy_pricing=[{"occupancy": 80, "percent": 10}],
        extras=[  # услуги к проживанию — 19 %
            ("Leihfahrrad", "15", "stays", True, "19.00"),
            (
                "Später abreisen, bis 14 Uhr (wenn das Zimmer frei ist)",
                "20",
                "stays",
                False,
                "19.00",
            ),
            ("Picknickkorb für zwei", "24", "stays", False, "19.00"),
            ("Bademantel", "6", "stays", False, "19.00"),
        ],
        house_rules="Check-in ab 15 Uhr, Check-out bis 11 Uhr.\n"
        "Geraucht wird nur im Hof.\nRuhe ab 22 Uhr.",
        faq=[
            (
                "Wann kann ich ins Zimmer?",
                "Ab 15 Uhr. Koffer nehmen wir schon ab 7 Uhr an, abgereist wird bis 11 Uhr.",
            ),
            (
                "Wann gibt es Frühstück?",
                "Ab halb sieben, am Wochenende bis elf. Brötchen kommen vom Bäcker nebenan.",
            ),
            (
                "Wo parke ich?",
                "Im Parkhaus 300 Meter weiter. Fahrräder stehen bei uns im Hof.",
            ),
        ],
        gallery_kw=["zimmer-graublau", "zimmer-holz-lampen", "modern-bathroom"],
        home_blocks=[
            {
                "after": "stay_rooms",
                "pin": True,
                "key": "image_text",
                "data": {
                    "url": "/static/demo/photos/croissant.webp",
                    "title": "Frühstück ab halb sieben",
                    "body": "Brötchen vom Bäcker nebenan, Eier, wie Sie sie mögen, und Kaffee, der "
                    "nicht aus der Warmhaltekanne kommt. Am Wochenende bis elf.",
                },
            },
            {
                "after": "about",
                "pin": True,
                "key": "stats",
                "data": {
                    "rows": [
                        {"value": "5 Min.", "label": "zu Fuß zum Prinzipalmarkt"},
                        {"value": "8 Min.", "label": "zu Fuß vom Hauptbahnhof"},
                        {"value": "6 Min.", "label": "mit dem Rad zum Aasee"},
                        {"value": "300 m", "label": "zum Parkhaus"},
                    ]
                },
            },
        ],
        sections_off=["promotions", "team", "gallery", "reviews", "testimonials"],
        section_titles={"stay_rooms": "Vier Zimmer, ein Haus"},
        menus=_menus(),
        seed_records=False,
    )


def _menus() -> dict:
    from .demo_i18n import t

    def named(label, **node):
        """Пункт меню с подписью на языках сайта — из того же словаря, что и весь кит."""
        names = {loc: t(label, loc) for loc in ("en", "ru", "uk", "tr")}
        return {"label": label, "label_i18n": {k: v for k, v in names.items() if v}, **node}

    top = [
        named("Zimmer", type="archetype", target="stays"),
        named("Hausordnung", type="url", target="/hausordnung/"),
        named("Fragen", type="url", target="/#faq"),
    ]
    return {
        "top": {"style": "panel", "sticky": True, "items": top},
        "bottom": {
            "enabled": True,
            "items": [
                named("Zimmer", type="archetype", target="stays", icon="🛏️"),
                named("Hausordnung", type="url", target="/hausordnung/", icon="📋"),
            ],
        },
    }
