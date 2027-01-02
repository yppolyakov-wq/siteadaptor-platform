"""FB-34.70.4: демо дизайна «Spielplan» — «Kulturhaus Fährgasse» в Висмаре (макет A).

Дом, вечера и люди выдуманы. Вечера привязаны к дням недели (`weekday`, `week`): афиша не стареет.
Не показано то, для чего в системе нет правил: несколько видов билета в одном заказе (.70.21)."""

from __future__ import annotations

MUSIK, WORT, KINDER, FILM = "Musik", "Wort", "Kinder", "Film"
_HALL = {"location": "Fährgasse 9", "city": "Wismar", "capacity": 120, "free_cancel_days": 2}
_CHILD, _REDUCED, _ADULT = "Bis 12 Jahre", "Ermäßigt, Nachweis am Einlass", "Erwachsene"


def _evening(title, genre, when, text, prices, hours=2, program=(), hosts=(), **extra):
    """Вечер дома: `when` — (день недели, через сколько недель, час, минута)."""
    weekday, week, hour, minute = when
    labels = (_ADULT, _REDUCED, _CHILD)
    tiers = [{"label": n, "price": p} for n, p in zip(labels, prices, strict=False)]
    return {
        **_HALL,
        "title": title,
        "category": genre,
        "weekday": weekday,
        "week": week,
        "hour": hour,
        "minute": minute,
        "duration_hours": hours,
        "price": prices[0],
        "tiers": tiers if len(prices) > 1 else [],
        "program": list(program),
        "details": {"promise": text, "hosts": list(hosts)},
        **extra,
    }


def _events() -> list[dict]:
    concert = (
        "19:00 — Einlass: Kasse und Bar öffnen, freie Platzwahl",
        "20:00 — Erster Teil: 50 Minuten",
        "20:50 — Pause: 25 Minuten, Getränke im Hof",
        "21:15 — Zweiter Teil: 45 Minuten, meistens mit Zugabe",
        "22:24 — Letzter Bus: Linie 3 ab Lindenplatz, vier Minuten zu Fuß",
    )
    return [
        _evening(
            "Duo Fährmann",
            MUSIK,
            (4, 0, 20, 0),
            "Zwei Gitarren, eine Stimme, viel Nebel",
            ("18", "12", "6"),
            program=concert,
            hosts=[("Piet Lorenzen", "Gitarre und Stimme"), ("Jule Harms", "Bassgitarre")],
            photos=["stage-guitar"],
            description="Zwei Leute, die sich zuhören. Eigene Lieder, ein paar alte vom Hafen und am "
            "Ende etwas, das Sie auf dem Heimweg pfeifen.",
        ),
        _evening(
            "Hafenrunde",
            WORT,
            (2, 0, 19, 30),
            "Poetry-Slam mit acht Leuten und einer Stoppuhr",
            ("8", "5"),
        ),
        _evening(
            "Der Leuchtturm hat Schluckauf",
            KINDER,
            (5, 0, 15, 0),
            "Figurentheater ab 4 Jahren, 45 Minuten",
            ("6",),
            hours=1,
            capacity=40,
        ),
        _evening(
            "Kapelle Querbeet",
            MUSIK,
            (5, 0, 20, 0),
            "Tanzabend, die Stühle kommen raus",
            ("14", "9", "6"),
            hours=3,
            photos=["concert-hall"],
        ),
        _evening(
            "Seegeschichten",
            WORT,
            (6, 0, 11, 0),
            "Lesung mit Kaffee und Rosinenbrot",
            ("9",),
            capacity=30,
            sold=30,
        ),
        _evening(
            "Stummfilm mit Klavier",
            FILM,
            (3, 1, 19, 0),
            "Drei kurze Filme, live begleitet",
            ("9", "6"),
        ),
        _evening(
            "Chor am Kai",
            MUSIK,
            (4, 1, 20, 0),
            "Vierzig Stimmen, kein Mikrofon",
            ("12", "8", "6"),
            photos=["concert-hall"],
        ),
        _evening(
            "Papiertheater bauen",
            KINDER,
            (5, 1, 14, 0),
            "Werkstatt ab 7 Jahren",
            ("10",),
            capacity=16,
        ),
        _evening("Quartett zum Tee", MUSIK, (6, 1, 17, 0), "Haydn und Schubert", ("16", "11", "6")),
        _evening(
            "Platt für Anfänger", WORT, (2, 2, 19, 30), "Plattdeutsch zum Mitreden", ("7", "5")
        ),
        _evening(
            "Offene Bühne",
            MUSIK,
            (3, 2, 19, 0),
            "Zehn Minuten für jeden",
            ("0",),
            photos=["stage-guitar"],
        ),
        _evening(
            "Eier, Hase, Trommel",
            KINDER,
            (5, 2, 15, 0),
            "Mitmachkonzert ab 3 Jahren",
            ("6",),
            hours=1,
            capacity=40,
        ),
        _evening(
            "Kurzfilme aus dem Norden",
            FILM,
            (2, 3, 19, 0),
            "Mit den Filmemachern",
            ("9", "6"),
        ),
        _evening(
            "Nacht der Chöre",
            MUSIK,
            (5, 6, 18, 0),
            "Fünf Chöre, zwei Höfe, eine Karte",
            ("22", "15", "8"),
            hours=5,
            photos=["concert-hall"],
        ),
        _evening(
            "Drachen bauen",
            KINDER,
            (6, 7, 14, 0),
            "Mit dem Wind vom Hafen gleich ausprobieren",
            ("8",),
            capacity=20,
        ),
        _evening(
            "Kino im Hof",
            FILM,
            (4, 8, 20, 30),
            "Der erste Film draußen, Decken gibt es bei uns",
            ("9", "6"),
        ),
    ]


def _genres() -> list[dict]:
    from .demo_i18n import t

    colors = ((MUSIK, "blau"), (WORT, "gelb"), (KINDER, "rot"), (FILM, "gruen"))
    rows = []
    for name, color in colors:
        words = {loc: t(name, loc) for loc in ("en", "tr", "ru", "uk")}
        rows.append(
            {
                "key": name,
                "label": name,
                "color": color,
                "label_i18n": {loc: word for loc, word in words.items() if word},
                **({"home": True} if name == KINDER else {}),
            }
        )
    return rows


def _menus() -> dict:
    from .demo_theke import _translated

    plan = {"label": "Spielplan", "type": "archetype", "target": "events"}
    genres = [
        {"label": name, "type": "url", "target": f"/veranstaltung/?cat={name}"}
        for name in (MUSIK, WORT, KINDER, FILM)
    ]
    gift = {"label": "Gutscheine", "type": "url", "target": "/gutschein/"}
    hall = {"label": "Saal mieten", "type": "url", "target": "/anfrage/"}
    visit = {"label": "Das Haus", "type": "anchor", "target": "/#kontakt"}
    gallery = {"label": "Galerie", "type": "page", "target": "gallery"}
    return _translated(
        {
            "top": {
                "style": "panel",
                "sticky": True,
                "items": [plan, *genres, gift, hall, gallery, visit],
            },
            "footer": {
                "columns": [
                    {**plan, "items": [plan, *genres]},
                    {**visit, "items": [gift, hall, gallery, visit]},
                ]
            },
            "bottom": {
                "enabled": True,
                "items": [
                    {**plan, "icon": "📅"},
                    {**gift, "icon": "🎁"},
                    {**visit, "label": "Anfahrt", "icon": "📍"},
                ],
            },
        }
    )


def faehrgasse_kit(kit_cls):
    hero = {"title": "Diese Woche im Saal"}
    return kit_cls(
        key="stage_house",
        label="Kulturhaus Fährgasse",
        business_type="events",
        accent="#231fb5",
        subdomain="faehrgasse",
        look="spielplan",
        bundle="spielplan",
        hero_image_kw="stage-guitar",
        hero_title=hero["title"],
        hero_text="",
        heroes=[{"image_kw": "stage-guitar", "text": "", **hero}],
        menus=_menus(),
        nav_style="panel",
        gallery_kw=["concert-hall"],
        events=_events(),
        promo_count=0,
        address="Fährgasse 9, 23966 Wismar",
        city="Wismar",
        opening_hours_text="Kasse Di–Sa 15–18 Uhr und eine Stunde vor Beginn",
        opening_hours=dict.fromkeys(range(1, 6), ("15:00", "18:00")),
        enable_modules=["events", "jobs", "gift"],
        about_title="Kommen Sie, wie Sie sind",
        about_text="Hundertzwanzig Stühle, freie Platzwahl. Eine Stunde vor Beginn öffnen Kasse und Bar.",
        process=[
            (
                "Ohne Stufen",
                "Vom Hof bis in den Saal. Zwei Plätze für Rollstühle, bitte kurz anrufen.",
            ),
            (
                "Ermäßigt",
                "Schule, Studium, Ausbildung, Bürgergeld. Ein Nachweis am Einlass genügt.",
            ),
            ("Kinder am Abend", "Bis zwölf Jahre kosten die meisten Abende sechs Euro."),
            ("Heimweg", "Der letzte Bus fährt um 22:24 Uhr ab Lindenplatz."),
        ],
        cta={
            "title": "Einen Abend verschenken",
            "text": "Gültig für jeden Abend im Spielplan. Sie wählen den Betrag, die Beschenkten das Datum.",
            "button_label": "Gutschein kaufen",
            "button_url": "/gutschein/",
        },
        faq=[
            (
                "Kann ich Karten zurückgeben?",
                "Ja, bis zwei Tage vor dem Abend auf Ihrer Kartenseite. Fällt der Abend aus, sowieso.",
            ),
            ("Gibt es noch Karten an der Abendkasse?", "Ja, solange Plätze frei sind."),
        ],
        section_titles={"events": "Samstags für Kinder"},
        section_intros={"events": "Jeden Samstagnachmittag. Danach gibt es im Hof Kakao."},
        config_patch={
            "menu_labels": True,
            "primary_module": "events",
            "event_genres": _genres(),
        },
        sections_off=["reviews", "promotions", "gallery"],
        seed_records=True,
    )
