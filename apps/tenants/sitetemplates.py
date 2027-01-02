"""Шаблоны витрины — ранний срез M20 (решение владельца 2026-06-15).

Шаблон = курируемый пресет `site_config` под тип бизнеса/архетип поверх
секционного движка Track C2 (`apps.tenants.siteconfig`): какие секции главной
включены и в каком порядке + готовые тексты hero/about. Это НЕ drag-drop
конструктор (тот — Stage 3): владелец выбирает готовую раскладку в один клик,
дальше тонко правит на той же странице «Site».

Применение (`apply_template`):
- переписывает раскладку секций (все известные секции выставляются явно —
  включённые из шаблона, прочие выключены; иначе `siteconfig.normalize` дописал
  бы недостающие со своим дефолтом и «вернул» бы их);
- тексты: НЕ затираем непустые значения владельца, пустые — заполняем дефолтом
  шаблона;
- состояние Onboarding-Wizard (тот же JSON) сохраняем.
"""

import copy

from django.utils.translation import gettext_lazy as _

from apps.core import page_presets

from . import siteconfig

# key · label · описание (DE) · recommended_for (типы бизнеса — рекомендация и
# сортировка; пусто = универсальный) · sections (включённые, в порядке показа) ·
# texts (дефолтные hero/about, подставляются только в пустые поля) · accent (hex
# → Tenant.primary_color) · hero_style (plain/accent — фон баннера).
TEMPLATES = [
    {
        "key": "laden",
        "label": _("Klassischer Laden"),
        "description_de": _(
            "Startbanner, aktuelle Angebote, Produkte, Über uns, Kontakt — der Allrounder für den Einzelhandel."
        ),
        "recommended_for": ("bakery", "butcher", "grocery", "retail", "clothing", "online_shop"),
        "sections": ["hero", "promotions", "products", "about", "contact"],
        "texts": {
            "hero_title": "Willkommen",
            "hero_text": "Schön, dass Sie da sind. Entdecken Sie unsere aktuellen Angebote.",
            "about_title": "Über uns",
            "about_text": "",
        },
        "accent": "#4f46e5",  # indigo
        "hero_style": "accent",
    },
    {
        "key": "gastro",
        "label": _("Café & Restaurant"),
        "description_de": _(
            "Speisen und Angebote im Fokus, Öffnungszeiten prominent — für die Gastronomie."
        ),
        "recommended_for": ("cafe", "restaurant"),
        "sections": ["hero", "products", "promotions", "contact"],
        "texts": {
            "hero_title": "Herzlich willkommen",
            "hero_text": "Unsere Karte und aktuelle Angebote — frisch für Sie.",
            "about_title": "",
            "about_text": "",
        },
        "accent": "#b45309",  # amber/warm
        "hero_style": "accent",
        # Батч A «гастро-сплит» (концепт 2026-07-27): 2-3 плитки-входа В баннере
        # (Reservieren / Speisekarte / Angebot des Tages) — первый экран сразу
        # ведёт гостя к его задаче (как date-search у отеля, услуги у friseur).
        # FB-33 M2c-4: `quick_links` — набор первого экрана (блок «Schnellzugriff» сразу
        # после баннера, `quick_links_migration.place`), а не ключ site_defaults.
        "quick_links": "gastro",
    },
    {
        "key": "dienstleister",
        "label": _("Dienstleister & Termine"),
        "description_de": _(
            "Vorstellung und Kontakt im Vordergrund — für Termin-Geschäfte (Friseur, Studio, Beratung)."
        ),
        # E2 «задача-первым»: tour_operator убран — его primary-задача (туры/
        # события с датами) обслуживает шаблон `veranstaltung` (events-first), а
        # не «about»-first dienstleister. Остаётся generic-фолбэком для «other».
        "recommended_for": ("other",),
        "sections": ["hero", "about", "promotions", "contact"],
        "texts": {
            "hero_title": "Ihr Termin bei uns",
            "hero_text": "Lernen Sie uns kennen und buchen Sie online Ihren Termin.",
            "about_title": "Über uns",
            "about_text": "",
        },
        "accent": "#0f766e",  # teal
        "hero_style": "accent",
    },
    {
        "key": "gastgeber",
        "label": _("Übernachtung & Gastgeber"),
        "description_de": _(
            "Verfügbarkeit, Zimmer, Lage und Kontakt — für Pension, Ferienwohnung oder kleines Hotel."
        ),
        "recommended_for": ("hotel",),
        # «Задача-первым» (E4): поиск дат на первом экране — первый экран сразу ведёт
        # гостя к его задаче «свободно ли на мои даты». FB-33 M2c-4: набор "stays" ставит
        # секцию stay_search сразу после баннера (`quick_links_migration.place`);
        # карточки номеров идут под ней. Гейт — модуль stays.
        "sections": ["hero", "stay_rooms", "about", "contact"],
        "quick_links": "stays",
        "texts": {
            "hero_title": "Willkommen bei uns",
            "hero_text": "Ihre Unterkunft für eine schöne Zeit — jetzt Verfügbarkeit prüfen.",
            "about_title": "Ihr Aufenthalt",
            "about_text": "",
        },
        "accent": "#0e7490",  # cyan/sea
        "hero_style": "accent",
    },
    {
        # S6: Friseur/Werkstatt — Termin + «Leistungen & Preise» (services) на главной.
        "key": "termine",
        "label": _("Termine & Leistungen"),
        "description_de": _(
            "Leistungen mit Preisen und Online-Termin im Fokus — für Friseur, Werkstatt und Studios."
        ),
        "recommended_for": ("friseur", "werkstatt"),
        "sections": ["hero", "services", "about", "promotions", "contact"],
        "texts": {
            "hero_title": "Ihr Termin bei uns",
            "hero_text": "Sehen Sie unsere Leistungen und buchen Sie online Ihren Wunschtermin.",
            "about_title": "Über uns",
            "about_text": "",
        },
        "accent": "#0f766e",  # teal
        "hero_style": "accent",
        # R2 «первый экран»: топ-услуги сразу под баннером (услуги-primary). FB-33
        # M2c-4: набор "services" поднимает секцию «Leistungen» сразу после баннера.
        "quick_links": "services",
    },
    {
        # S6: Handwerker — Anfrage/Angebot; Referenzen (before_after) + Ablauf (process).
        "key": "handwerk",
        "label": _("Handwerk & Angebote"),
        "description_de": _(
            "Referenzen, Ablauf und unverbindliches Angebot — für Meisterbetrieb, Sanierung und Montage."
        ),
        "recommended_for": ("handwerker",),
        # Audit 2026-11-01: the request form is the craftsman's sale (jobs); promotions
        # are off by default for this type, so without "anfrage" the home sold nothing.
        "sections": ["hero", "before_after", "process", "anfrage", "promotions", "contact"],
        "texts": {
            "hero_title": "Ihr Meisterbetrieb",
            "hero_text": "Schildern Sie Ihr Vorhaben — Sie erhalten ein unverbindliches Angebot.",
            "about_title": "Über den Betrieb",
            "about_text": "",
        },
        "accent": "#ea580c",  # Handwerk-Orange
        "hero_style": "accent",
    },
    {
        # GK-1: Catering/Partyservice — jobs-primary (Anfrage → Angebot); Speisekarte
        # browse-only (catalog core, orders выключен пресетом), доверие/процесс/FAQ.
        "key": "catering",
        "label": _("Catering & Partyservice"),
        "description_de": _(
            "Anfrage, Angebot und Event-Planung — für Catering, Partyservice und Foodtrucks."
        ),
        "recommended_for": ("catering",),
        "sections": ["hero", "usp_bar", "products", "process", "testimonials", "faq", "contact"],
        "texts": {
            "hero_title": "Catering für Ihr Event",
            "hero_text": "Sagen Sie uns Datum und Gästezahl — Sie erhalten ein unverbindliches Angebot.",
            "about_title": "Über uns",
            "about_text": "",
        },
        "accent": "#15803d",  # frisch/bio-грин
        "hero_style": "accent",
        "quick_links": "catering",  # FB-33 M2c-4: блок «Schnellzugriff» после баннера
    },
    {
        # S6: Veranstalter/Events — Tickets/Termine (events) im Fokus.
        "key": "veranstaltung",
        "label": _("Veranstaltungen & Tickets"),
        "description_de": _(
            "Kommende Termine und Tickets im Fokus — für Veranstalter, Guides und Studios."
        ),
        "recommended_for": ("events", "tour_operator"),
        "sections": ["hero", "events", "about", "contact"],
        "texts": {
            "hero_title": "Unsere Veranstaltungen",
            "hero_text": "Sichern Sie sich jetzt Ihre Tickets für die nächsten Termine.",
            "about_title": "Über uns",
            "about_text": "",
        },
        "accent": "#7c3aed",  # violet
        "hero_style": "accent",
    },
    {
        "key": "minimal",
        "label": _("Minimal / Visitenkarte"),
        "description_de": _(
            "Schlichte Eine-Seite-Visitenkarte: Banner und Kontakt. Für alle, die es einfach mögen."
        ),
        "recommended_for": (),  # универсальный
        "sections": ["hero", "contact"],
        "texts": {"hero_title": "", "hero_text": "", "about_title": "", "about_text": ""},
        "accent": "#111827",  # нейтральный графит
        "hero_style": "plain",  # минимал — белый баннер
    },
]

_BY_KEY = {t["key"]: t for t in TEMPLATES}

# ST-1 «Каталог Look'ов» (план st1-looks-plan-2026-07-19): Look = целостный
# визуальный образ = СЕМЕЙСТВО (шрифт/типографика/карточки/шапка/hero/тема) ×
# архетипный акцент (ARCHETYPE_LOOK_ACCENTS) × набор секций рекомендованного
# шаблона архетипа. 10 семейств × 15 архетипов = 150 Look'ов из чистых данных
# (ST-1: klar/warm/nacht · DS-1: fein/natur · DL-2: prospekt/frisch/neon/
# blatt/smart — deal-looks-wave-plan-2026-09-01).
LOOK_FAMILIES = [
    {
        "key": "klar",
        "label": _("Klar"),
        "description_de": _("Hell und aufgeräumt — klare Flächen, ruhige Typografie."),
        "font": "system",
        "typography": {"weight_head": 0, "line_height": 0.0},  # дефолты витрины
        "site_defaults": {"card_radius": 0, "card_shadow": False, "card_bg": "", "card_padding": 0},
        "nav_style": "classic",
        "hero_style": "plain",
        "theme": "",
    },
    {
        "key": "warm",
        "label": _("Warm"),
        "description_de": _("Serif-Überschriften, weiche Karten — einladend und persönlich."),
        "font": "serif",
        "typography": {"weight_head": 600, "line_height": 1.6},
        "site_defaults": {
            "card_radius": 16,
            "card_shadow": True,
            "card_bg": "",
            "card_padding": 0,
        },
        "nav_style": "centered",
        "hero_style": "accent",
        "theme": "",
    },
    {
        "key": "nacht",
        "label": _("Nacht"),
        "description_de": _("Dunkler Auftritt mit kräftigen Überschriften — modern und markant."),
        "font": "system",
        "typography": {"weight_head": 800, "line_height": 0.0},
        "site_defaults": {
            "card_radius": 16,
            "card_shadow": True,
            "card_bg": "",
            "card_padding": 0,
        },
        "nav_style": "minimal",
        "hero_style": "accent",
        "theme": "dark",  # ST-1: site_config["theme"]="dark" (посетитель может переключить)
    },
    # DS-1 (2026-08-12): семейства с ХАРАКТЕРОМ — self-hosted шрифт заголовков
    # (FONTS editorial/organic) + тёплая подложка страницы (site_defaults.page_bg).
    {
        "key": "fein",
        "label": _("Fein"),
        "description_de": _("Elegante Serif-Überschriften auf Creme — edel und ruhig."),
        "font": "editorial",  # Playfair Display 600 (latin/latin-ext/cyrillic)
        "typography": {"weight_head": 600, "line_height": 1.65},
        "site_defaults": {
            "card_radius": 20,
            "card_shadow": True,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#faf7f2",  # крем
        },
        "nav_style": "centered",
        "hero_style": "plain",
        "theme": "",
    },
    {
        "key": "natur",
        "label": _("Natur"),
        "description_de": _("Runde Formen und warme Erdtöne — freundlich und bodenständig."),
        "font": "organic",  # Nunito 800 (latin/latin-ext/cyrillic)
        "typography": {"weight_head": 800, "line_height": 1.6},
        "site_defaults": {
            "card_radius": 24,
            "card_shadow": True,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#f6f2e7",  # тёплый песок
        },
        "nav_style": "classic",
        "hero_style": "accent",
        "theme": "",
    },
    # DL-2 (2026-09-01): пять «акционных» семейств по утверждённому канвасу
    # «Sparfuchs Aktionsmarkt Redesign». Новая ось site_defaults.card_chrome
    # (hard/hairline/line) — рамка/тень карточек, presence-minimal.
    {
        "key": "prospekt",
        "label": _("Prospekt"),
        "description_de": _(
            "Discounter-Energie: Preis-Sticker, kräftige Rahmen, plakative Schrift."
        ),
        "font": "condensed",  # Barlow Condensed 700 (latin/latin-ext)
        "typography": {"weight_head": 700, "line_height": 1.45},
        "site_defaults": {
            "card_radius": 0,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "card_chrome": "hard",
        },
        "nav_style": "classic",
        "hero_style": "split",
        "theme": "",
    },
    {
        "key": "frisch",
        "label": _("Frischmarkt"),
        "description_de": _("Warmer Markt von nebenan: Creme, weiche Karten, viel Luft."),
        "font": "bricolage",  # Bricolage Grotesque 700
        "typography": {"weight_head": 700, "line_height": 1.6},
        "site_defaults": {
            "card_radius": 20,
            "card_shadow": True,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#faf6ef",  # крем-подложка канваса V2
        },
        "nav_style": "classic",
        "hero_style": "split",
        "theme": "",
    },
    {
        "key": "neon",
        "label": _("Nachtmarkt"),
        "description_de": _("Dunkler Deal-Jäger: Neon-Preise, große Timer, maximaler Kontrast."),
        "font": "space",  # Space Grotesk 700
        "typography": {"weight_head": 700, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 14,
            "card_shadow": False,
            "card_bg": "",
            "card_padding": 0,
            "card_chrome": "line",
        },
        "nav_style": "classic",
        "hero_style": "split",
        "theme": "dark",
    },
    {
        "key": "blatt",
        "label": _("Markthalle"),
        "description_de": _("Wochenzeitung der guten Preise: Serifen, Papier, feine Linien."),
        "font": "editorial",  # Playfair Display 600 (реюз DS-1)
        "typography": {"weight_head": 600, "line_height": 1.65},
        "site_defaults": {
            "card_radius": 0,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#f7f5f0",  # бумага канваса V4
            "card_chrome": "hairline",
        },
        "nav_style": "centered",
        "hero_style": "split",
        "theme": "",
    },
    {
        "key": "smart",
        "label": _("Marktplatz"),
        "description_de": _("Nüchtern und dicht: Prozent zuerst, klare Listen, volle Übersicht."),
        "font": "schibsted",  # Schibsted Grotesk 700
        "typography": {"weight_head": 700, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 12,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#f4f6f9",  # холодный светлый фон канваса V5
            "card_chrome": "line",
        },
        "nav_style": "classic",
        "hero_style": "plain",
        "theme": "",
    },
    # DL-13 (2026-09-02): шесть направлений канваса «Neue Design-Richtungen»
    # (решение владельца) — кожа; композиции несут сборки deal_* (H3/H6/H2/H4/H5).
    {
        "key": "monochrom",
        "label": _("Monochrom"),
        "description_de": _("Schwarz-Weiß-Typografie, Farbe nur beim Preis: ehrlich und ruhig."),
        "font": "archivo",  # Archivo 700
        "typography": {"weight_head": 700, "line_height": 1.4},
        "site_defaults": {
            "card_radius": 0,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
            "card_chrome": "line",
        },
        "nav_style": "minimal",
        "hero_style": "plain",
        "theme": "",
    },
    {
        "key": "pastell",
        "label": _("Pastell"),
        "description_de": _("Weiche Kacheln und runde Ecken — freundlich, für Familien und Bio."),
        "font": "quicksand",  # Quicksand 700
        "typography": {"weight_head": 700, "line_height": 1.6},
        "site_defaults": {
            "card_radius": 22,
            "card_shadow": True,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#fbf6f8",
        },
        "nav_style": "classic",
        "hero_style": "split",
        "theme": "",
    },
    {
        "key": "retro",
        "label": _("Retro"),
        "description_de": _("Plakat der 70er: Ocker, Stempel-Badges, kräftige Slab-Schrift."),
        "font": "alfaslab",  # Alfa Slab One 400
        "typography": {"weight_head": 400, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 6,
            "card_shadow": True,
            "card_bg": "#fffdf7",
            "card_padding": 0,
            "page_bg": "#f6efe1",
            "card_chrome": "hard",
        },
        "nav_style": "classic",
        "hero_style": "accent",
        "theme": "",
    },
    {
        "key": "nobel",
        "label": _("Nobel"),
        "description_de": _("Dunkel, Gold-Haarlinie, Antiqua — Feinkost, Wein, Delikatessen."),
        "font": "cormorant",  # Cormorant Garamond 600
        "typography": {"weight_head": 600, "line_height": 1.7},
        "site_defaults": {
            "card_radius": 0,
            "card_shadow": False,
            "card_bg": "",
            "card_padding": 0,
            "card_chrome": "hairline",
        },
        "nav_style": "centered",
        "hero_style": "split",
        "theme": "dark",
    },
    {
        "key": "foto",
        "label": _("Foto"),
        "description_de": _("Bilder im Vollformat, Glas-Karten darüber — für starke eigene Fotos."),
        "font": "manrope",  # Manrope 800
        "typography": {"weight_head": 800, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 22,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "classic",
        "hero_style": "fullscreen",
        "theme": "",
    },
    {
        "key": "bauhaus",
        "label": _("Bauhaus"),
        "description_de": _("Schwarzes Raster, drei reine Farben, Geometrie — Concept-Store."),
        "font": "archivo_black",  # Archivo Black 400
        "typography": {"weight_head": 400, "line_height": 1.4},
        "site_defaults": {
            "card_radius": 0,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#f4f1ea",
            "card_chrome": "hard",
        },
        "nav_style": "classic",
        "hero_style": "bento",
        "theme": "",
    },
    {
        # 2026-09-03 (волна online_shop): «кожа» современного концепт-стора —
        # тёплый небелый фон, карточки без тени с волосяной рамкой, много воздуха.
        # Собственного шрифта не заводим: Manrope уже в наборе DL-13.
        "key": "atelier",
        "label": _("Atelier"),
        "description_de": _("Ruhiger Concept-Store: warmes Off-White, randlose Karten, viel Luft."),
        "font": "manrope",
        "typography": {"weight_head": 700, "line_height": 1.55},
        "site_defaults": {
            "card_radius": 4,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#f7f5f2",
            "card_chrome": "hairline",
        },
        "nav_style": "minimal",
        "hero_style": "split",
        "theme": "",
    },
    # O-5 (Outlet, 2026-09-03): «Lager» — язык дискаунт-ритейла 2025/26:
    # узкий гротеск в заголовках, нулевые радиусы, жёсткая рамка и сигнальный
    # акцент только на цене. Плотная сетка вместо воздуха — в аутлете на экран
    # должно помещаться много позиций, а решение принимается по цене и состоянию.
    {
        "key": "lager",
        "label": _("Lager"),
        "description_de": _(
            "Hallen-Optik: schmale Versalien, harte Kanten, Signalfarbe nur am Preis."
        ),
        "font": "condensed",  # Barlow Condensed 700
        "typography": {"weight_head": 700, "line_height": 1.45},
        "site_defaults": {
            "card_radius": 0,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#f4f4f5",  # холодный бетон — товар на нём читается
            "card_chrome": "hard",
        },
        "nav_style": "minimal",
        "hero_style": "split",
        "theme": "",
    },
    # FB-34 D1 (владелец, 2026-12-23): «Katalog» — магазин с большим выбором. Белая страница, фото
    # с крупным скруглением без рамки, один тёмный акцент, шапка с большим поиском.
    {
        "key": "katalog",
        "label": _("Katalog"),
        "description_de": _("Für viel Auswahl: große Suche, ruhige Karten, runde Formen."),
        "font": "manrope",
        "typography": {"weight_head": 800, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 20,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "shop",
        "hero_style": "mosaik",
        # второй цвет дизайна: кнопка и плитка акции мозаики
        "highlight": "#d9f36b",
        "theme": "",
    },
    # FB-34 F1 (владелец, 2026-12-23): «Klassik» — дом одежды: белый и кремовый, Playfair Display,
    # небольшие скругления, кнопка меню и разделы одной строкой.
    {
        "key": "klassik",
        "label": _("Klassik"),
        "description_de": _(
            "Für Mode und Fachgeschäft: Serifen auf Creme, Service im Mittelpunkt."
        ),
        "font": "editorial",
        "typography": {"weight_head": 600, "line_height": 1.6},
        "site_defaults": {
            "card_radius": 14,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "theme": "",
    },
    # FB-34, дизайн D (владелец, 2026-12-23): «Lookbook» — бутик: Cormorant Garamond, фото аркой,
    # розовый / шалфей / сирень, образы целиком.
    {
        "key": "lookbook",
        "label": _("Lookbook"),
        "description_de": _("Für Boutique und Mode: Fotos im Bogen, ganze Looks, zarte Farben."),
        "font": "cormorant",
        "typography": {"weight_head": 600, "line_height": 1.6},
        "site_defaults": {
            "card_radius": 22,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "mosaik",
        "theme": "",
    },
    # FB-34, дизайн B (владелец, 2026-12-23, «смягчить»): «Marke» — мастерская с немногими вещами:
    # Bricolage Grotesque, небесный голубой, скруглённые углы, рассказ важнее поиска.
    {
        "key": "marke",
        "label": _("Marke"),
        "description_de": _(
            "Für Werkstatt und kleine Marke: wenige Stücke, große Worte, viel Handwerk."
        ),
        "font": "bricolage",
        "typography": {"weight_head": 700, "line_height": 1.6},
        "site_defaults": {
            "card_radius": 16,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "theme": "",
    },
    # дизайн пекарни A «Theke» (утверждён 2026-12-23): сначала день и час, потом товар; белый,
    # сливочный, выбранное — цвета масла, кнопки тёмно-синие
    {
        "key": "theke",
        "label": _("Tüte"),
        "description_de": _("Erst Tag und Uhrzeit, dann die Tüte füllen: für Vorbestellungen."),
        "font": "archivo_black",
        "typography": {"weight_head": 400, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 22,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "highlight": "#ffdb7a",
        "theme": "",
    },
    # FB-34, дизайн C (владелец, 2026-12-23): «Outlet» — магазин находок: вход по цене, жёлтый и
    # малиновый, пастель, Nunito, скидка круглой наклейкой.
    {
        "key": "outlet",
        "label": _("Outlet"),
        "description_de": _(
            "Für Restposten und Schnäppchen: Einstieg nach Preis, runde Formen, Bonbonfarben."
        ),
        "font": "organic",
        "typography": {"weight_head": 800, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 26,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "shop",
        "hero_style": "split",
        "theme": "",
    },
    # FB-34.20 (владелец, 2026-12-25): ресторан «Speisekarte» — белый лист карты на светло-липовом.
    # `layout` — тема предлагается только под этим устройством страниц; `accent` — свой цвет темы
    # (строки в ARCHETYPE_LOOK_ACCENTS ей не нужны).
    {
        "key": "speisekarte",
        "label": _("Speisekarte"),
        "description_de": _(
            "Wie eine gedruckte Karte: weißes Blatt, Lindgrün, klassische Schrift."
        ),
        "font": "cormorant",
        "typography": {"weight_head": 600, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 16,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#eff4e2",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "speisekarte",
        "accent": "#2f6b3f",
        "highlight": "#f8e7b4",
        "theme": "",
    },
    # FB-34.60.6: доставка «Lieferung» — томатный на белом, светло-голубые поля, жёлтая корзина.
    {
        "key": "lieferung",
        "label": _("Lieferdienst"),
        "description_de": _(
            "Für Lieferdienste: Tomatenrot und Hellblau, kräftige Überschriften, runde Fotos."
        ),
        "font": "alfaslab",
        "typography": {"weight_head": 400, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 22,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "lieferung",
        "accent": "#c8291d",
        "highlight": "#ffd95a",
        "theme": "",
    },
    # FB-34.60.8: темы того же устройства — кухня меняет цвета, шрифт и форму фото, а не разметку.
    {
        "key": "burger",
        "label": _("Burger"),
        "description_de": _("Cheddargelb und Himbeere, große Schrift und freigestellte Fotos."),
        "font": "space",
        "typography": {"weight_head": 700, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 18,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "lieferung",
        "accent": "#c4175f",
        "highlight": "#ffc233",
        "theme": "",
    },
    {
        "key": "sushi",
        "label": _("Sushi"),
        "description_de": _("Helles Grau, Schwarz und Lachs; ruhig, mit runden Knöpfen."),
        "font": "manrope",
        "typography": {"weight_head": 800, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 18,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "lieferung",
        "accent": "#17211f",
        "highlight": "#ffe0d5",
        "theme": "",
    },
    {
        "key": "falafel",
        "label": _("Falafel und Kebab"),
        "description_de": _("Türkis und Aubergine, kräftige Schrift, runde Fotos."),
        "font": "schibsted",
        "typography": {"weight_head": 700, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 18,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "lieferung",
        "accent": "#6b1a52",
        "highlight": "#a9dfe4",
        "theme": "",
    },
    # FB-34.50 (владелец, 2026-12-25): салон «Preisliste» — белый лист цен, васильковый, абрикос.
    {
        "key": "salon_preise",
        "label": _("Preisliste"),
        "description_de": _("Weiß und Kornblau, Gewähltes in Aprikose, kräftige runde Schrift."),
        "font": "manrope",
        "typography": {"weight_head": 800, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 16,
            "card_shadow": False,
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "salon_preise",
        "accent": "#3450c6",
        "highlight": "#ffd6ad",
        "theme": "",
    },
    # FB-34.50 (владелец, 2026-12-25): салон «Heute frei» — белый, солнечно-жёлтый, томатный.
    {
        "key": "salon_heute",
        "label": _("Heute frei"),
        "description_de": _("Weiß, Sonnengelb und Tomatenrot, runde freundliche Schrift."),
        "font": "organic",
        "typography": {"weight_head": 800, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 28,
            "card_shadow": False,
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "salon_heute",
        "accent": "#c23414",
        "highlight": "#ffd63b",
        "theme": "",
    },
    # FB-34.50 (владелец, 2026-12-25): салон «Team» — белый, мята, у каждого человека свой цвет.
    {
        "key": "salon_team",
        "label": _("Team im Mittelpunkt"),
        "description_de": _("Weiß und Tannengrün, jede Person in ihrer eigenen Pastellfarbe."),
        "font": "bricolage",
        "typography": {"weight_head": 700, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 28,
            "card_shadow": False,
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "salon_team",
        "accent": "#14584a",
        "highlight": "#d3eadf",
        "theme": "",
    },
    # FB-34.50 (владелец, 2026-12-25): салон «Auszeit» — белый и аква, подарок — персиковый.
    {
        "key": "salon_auszeit",
        "label": _("Auszeit"),
        "description_de": _("Weiß und Aqua mit weichen Formen, Geschenke in Pfirsich."),
        "font": "quicksand",
        "typography": {"weight_head": 700, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 40,
            "card_shadow": False,
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "salon_auszeit",
        "accent": "#0a5670",
        "highlight": "#ade3e8",
        "theme": "",
    },
    # FB-34.50.12: тема «Massage» на том же устройстве — другие цвета и шрифт, разметка та же.
    {
        "key": "salon_massage",
        "label": _("Massage"),
        "description_de": _("Flieder und Violett, Geschenke in Lindgrün, kräftige Überschriften."),
        "font": "bricolage",
        "typography": {"weight_head": 700, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 40,
            "card_shadow": False,
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "salon_auszeit",
        "accent": "#4d3490",
        "highlight": "#d9cff6",
        "theme": "",
    },
    # FB-34.50.13 (владелец, 2026-12-25): салон «Arbeiten» — белый и бледно-сиреневый, кнопки ягодные.
    {
        "key": "salon_arbeiten",
        "label": _("Arbeiten"),
        "description_de": _("Große Bilder mit weichen Kanten, Beere auf Weiß und blassem Flieder."),
        "font": "schibsted",
        "typography": {"weight_head": 700, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 34,
            "card_shadow": False,
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "salon_arbeiten",
        "accent": "#9c1a52",
        "highlight": "#fbd9e4",
        "theme": "",
    },
    # FB-34.50.14: темы на устройстве «Arbeiten» — свои только цвета и шрифт.
    {
        "key": "salon_braut",
        "label": _("Brautfrisuren"),
        "description_de": _("Weiß und zarter Salbei, Knöpfe in Koralle."),
        "font": "space",
        "typography": {"weight_head": 700, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 34,
            "card_shadow": False,
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "salon_arbeiten",
        "accent": "#ad3520",
        "highlight": "#dbe4c8",
        "theme": "",
    },
    {
        "key": "salon_naegel",
        "label": _("Nägel"),
        "description_de": _("Weiß und helles Blau, Knöpfe in Kirsche."),
        "font": "archivo",
        "typography": {"weight_head": 700, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 34,
            "card_shadow": False,
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "salon_arbeiten",
        "accent": "#a3142e",
        "highlight": "#d3e5f5",
        "theme": "",
    },
    # FB-34.30, дизайн пекарни B «Backplan» (утверждён 2026-12-23): сетка «хлеб × день»; мучной белый,
    # маковый красный — сегодня и выбранное, ржаной серо-зелёный — остальное
    {
        "key": "backplan",
        "label": _("Backplan"),
        "description_de": _("Brot und Tag auf einen Blick: Mehlweiß, Mohnrot und Roggengrün."),
        "font": "condensed",
        "typography": {"weight_head": 700, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 32,
            "card_shadow": False,
            "card_bg": "",
            "card_padding": 0,
            "page_bg": "#fbfaf5",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "backplan",
        "accent": "#cb2c1b",
        "highlight": "#e6ecdd",
        "theme": "",
    },
    {
        # FB-34.40, дизайн кондитерской C «Tortenvitrine»: фисташка, розовый, малиновая кнопка.
        "key": "vitrine",
        "label": _("Tortenvitrine"),
        "description_de": _("Erst die Gäste, dann die Torte: Pistazie, Rosé und Himbeerrot."),
        "font": "editorial",
        "typography": {"weight_head": 600, "line_height": 1.55},
        "site_defaults": {
            "card_radius": 32,
            "card_shadow": False,
            "card_bg": "",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "vitrine",
        "accent": "#bf2458",
        "highlight": "#e3edd0",
        "theme": "",
    },
    {
        # FB-34.46.1, дизайн кафе D «Frühstück»: небесный и белый, апельсиновая кнопка с тёмным текстом.
        "key": "fruehstueck",
        "label": _("Frühstückstisch"),
        "description_de": _("Der Gast deckt den Tisch: Himmelblau, Weiß und Orange."),
        "font": "bricolage",
        "typography": {"weight_head": 700, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 32,
            "card_shadow": False,
            "card_bg": "",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "fruehstueck",
        "accent": "#ff8f2b",
        "highlight": "#d5ebfb",
        "theme": "",
    },
    {
        # FB-34.47.1, дизайн кафе E «Wohnzimmer»: лён и белый, оливковые кнопки, выбранное — светлая олива.
        "key": "wohnzimmer",
        "label": _("Wohnzimmer"),
        "description_de": _("Der Gast sucht sich eine Ecke aus: Leinen, Weiß und Olive."),
        "font": "cormorant",
        "typography": {"weight_head": 600, "line_height": 1.5},
        "site_defaults": {
            "card_radius": 44,
            "card_shadow": False,
            "card_bg": "",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "wohnzimmer",
        "accent": "#56662a",
        "highlight": "#dce4bb",
        "theme": "",
    },
    # FB-34, дизайн G (владелец, 2026-12-23): «Hofladen» — овощи, фрукты, своё производство: белый,
    # салатовый, сливочный и персиковый, томатные кнопки, количество прямо на карточке.
    {
        "key": "hofladen",
        "label": _("Hofladen"),
        "description_de": _(
            "Für Gemüse, Obst und Selbstgemachtes: helle Farben, Gewicht und Menge auf der Karte."
        ),
        "font": "schibsted",
        "typography": {"weight_head": 700, "line_height": 1.55},
        "site_defaults": {
            "card_radius": 22,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "accent": "#c8371f",
        "highlight": "#fff0bf",
        "theme": "",
    },
    # FB-34, дизайн E (владелец, 2026-12-23): «Berater» — кофе, чай и всё, что нужно объяснять: первый
    # экран — вопрос (Finder из самих товаров), товары строками, шкалы вкуса.
    {
        "key": "berater",
        "label": _("Berater"),
        "description_de": _(
            "Für Kaffee, Tee und alles, was man erklären muss: Fragen führen zum passenden Produkt."
        ),
        "font": "quicksand",
        "typography": {"weight_head": 700, "line_height": 1.55},
        "site_defaults": {
            "card_radius": 28,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "accent": "#1f6b4a",
        "highlight": "#ffe6cd",
        "theme": "",
    },
    # FB-34.80.3, дизайн B ремесла (владелец, 2026-12-24): «Foto genügt» — белый и светло-сиреневый,
    # кнопки тёмно-фиолетовые, пятна солнечно-жёлтые. Только под своим устройством.
    {
        "key": "werk_foto",
        "label": _("Foto genügt"),
        "description_de": _(
            "Für Handwerk: Der Kunde schickt ein Foto und beantwortet ein paar Fragen. "
            "Flieder, Violett, Sonnengelb."
        ),
        "font": "space",
        "typography": {"weight_head": 700, "line_height": 1.55},
        "site_defaults": {
            "card_radius": 28,
            "card_shadow": False,
            "card_bg": "#ffffff",
            "card_padding": 0,
            "page_bg": "#ffffff",
        },
        "nav_style": "panel",
        "hero_style": "split",
        "layout": "werk_foto",
        "accent": "#4a2fa3",
        "highlight": "#ffd94f",
        "theme": "",
    },
]

#: FB-34.80: устройства ремесла и мастерских — общие «заявка принята», смета и ход работы
#: (`templates/storefront/werk/`). Новый дизайн ремесла — сборка с `layout` на эту приставку.
WERK_PREFIX = "werk_"

#: FB-34: дизайны с магазинной страницей товара и корзины (`templates/storefront/katalog/`):
#: число кнопками, сумма на кнопке, правка корзины на месте. Новый дизайн магазина — строка здесь.
SHOP_PAGE_LOOKS = ("katalog", "klassik", "lookbook", "marke", "outlet", "hofladen", "berater")


def is_shop_page(cfg) -> bool:
    return (cfg.get("design") or {}).get("look") in SHOP_PAGE_LOOKS


_FAMILY_BY_KEY = {f["key"]: f for f in LOOK_FAMILIES}

# Акценты per-архетип: {business_type: (klar, warm, nacht, fein, natur,
# prospekt, frisch, neon, blatt, smart, monochrom, pastell, retro, nobel, foto,
# bauhaus)} — ПОЗИЦИОННО, порядок = LOOK_FAMILIES.
# Nacht/neon-тона светлее (контраст на тёмном); fein/blatt — глубокие
# благородные; natur/frisch — травяные/земляные; prospekt — «продажный»
# красно-оранжевый жанра проспекта; smart — функциональный синий (DL-2).
ARCHETYPE_LOOK_ACCENTS = {
    # fmt: off
    "bakery": (
        "#b45309",
        "#9a3412",
        "#f59e0b",
        "#7c2d12",
        "#a16207",
        "#dc2626",
        "#a16207",
        "#f59e0b",
        "#7c2d12",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#b45309",
        "#c08457",
        "#b45309",
        "#b8860b",
        "#3f2a14",
        "#d62828",
        # 2026-09-03: atelier
        "#78350f",
        # O-5: lager
        "#b45309",
        # FB-34: katalog
        "#7c2d12",
        # FB-34: klassik
        "#5b3a1e",
        # FB-34: lookbook
        "#8a4b2a",
        # FB-34: marke
        "#312721",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#c2410c",
    ),
    "butcher": (
        "#b91c1c",
        "#7f1d1d",
        "#f87171",
        "#7f1d1d",
        "#92400e",
        "#dc2626",
        "#92400e",
        "#f87171",
        "#7f1d1d",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#b91c1c",
        "#b5567a",
        "#9a3412",
        "#b08d57",
        "#3b0a0a",
        "#d62828",
        # 2026-09-03: atelier
        "#7f1d1d",
        # O-5: lager
        "#b91c1c",
        # FB-34: katalog
        "#7f1d1d",
        # FB-34: klassik
        "#6b1f24",
        # FB-34: lookbook
        "#8b2f3a",
        # FB-34: marke
        "#371e23",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#b91c1c",
    ),
    "grocery": (
        "#15803d",
        "#166534",
        "#4ade80",
        "#14532d",
        "#4d7c0f",
        "#dc2626",
        "#2e6b3c",
        "#c8f542",
        "#b3202c",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#dc2626",
        "#b5567a",
        "#c2410c",
        "#c6a15b",
        "#17181c",
        "#d62828",
        # 2026-09-03: atelier
        "#3f6212",
        # O-5: lager
        "#dc2626",
        # FB-34: katalog
        "#14532d",
        # FB-34: klassik
        "#1f4a36",
        # FB-34: lookbook
        "#3f6b45",
        # FB-34: marke
        "#1c2d29",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#15803d",
    ),
    "clothing": (
        "#111827",
        "#9d174d",
        "#e879f9",
        "#1c1917",
        "#78716c",
        "#b91c1c",
        "#78716c",
        "#e879f9",
        "#1c1917",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#be123c",
        "#7c6fb0",
        "#7c2d12",
        "#c9a96e",
        "#17181c",
        "#1d3f9e",
        # 2026-09-03: atelier
        "#1f2937",
        # O-5: lager
        "#111827",
        # FB-34: katalog
        "#1f2937",
        # FB-34: klassik
        "#2c4a7c",
        # FB-34: lookbook
        "#8b2f52",
        # FB-34: marke
        "#212d42",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#be185d",
    ),
    "restaurant": (
        "#b45309",
        "#7c2d12",
        "#fbbf24",
        "#7c2d12",
        "#4d7c0f",
        "#dc2626",
        "#4d7c0f",
        "#fbbf24",
        "#7c2d12",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#b91c1c",
        "#b5567a",
        "#9a3412",
        "#c6a15b",
        "#2a1a12",
        "#d62828",
        # 2026-09-03: atelier
        "#44403c",
        # O-5: lager
        "#c2410c",
        # FB-34: katalog
        "#44403c",
        # FB-34: klassik
        "#4a2f27",
        # FB-34: lookbook
        "#8a3b2f",
        # FB-34: marke
        "#2b2324",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#c2410c",
    ),
    "cafe": (
        "#92400e",
        "#78350f",
        "#fbbf24",
        "#713f12",
        "#a16207",
        "#dc2626",
        "#a16207",
        "#fbbf24",
        "#713f12",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#92400e",
        "#a0715e",
        "#92400e",
        "#b8860b",
        "#2b1d16",
        "#1d3f9e",
        # 2026-09-03: atelier
        "#6b4423",
        # O-5: lager
        "#a16207",
        # FB-34: katalog
        "#6b4423",
        # FB-34: klassik
        "#5a3d2b",
        # FB-34: lookbook
        "#7d4a3a",
        # FB-34: marke
        "#312825",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#b4232a",
    ),
    "retail": (
        "#4f46e5",
        "#1e40af",
        "#818cf8",
        "#312e81",
        "#0f766e",
        "#dc2626",
        "#0f766e",
        "#a3e635",
        "#312e81",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#1d4ed8",
        "#6f8fb5",
        "#a16207",
        "#c0a062",
        "#17181c",
        "#1d3f9e",
        # 2026-09-03: atelier
        "#334155",
        # O-5: lager
        "#e11d48",
        # FB-34: katalog
        "#334155",
        # FB-34: klassik
        "#2c4a7c",
        # FB-34: lookbook
        "#7a3b6b",
        # FB-34: marke
        "#1b1d22",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#d81b60",
    ),
    "online_shop": (
        "#4f46e5",
        "#0f766e",
        "#a78bfa",
        "#312e81",
        "#0f766e",
        "#dc2626",
        "#0f766e",
        "#a78bfa",
        "#312e81",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#1d4ed8",
        "#6f8fb5",
        "#a16207",
        "#c0a062",
        "#17181c",
        "#1d3f9e",
        # 2026-09-03: atelier
        "#26303f",
        # O-5: lager
        "#e11d48",
        # FB-34: katalog
        "#0d4f49",
        # FB-34: klassik
        "#2c4a7c",
        # FB-34: lookbook
        "#8b2f52",
        # FB-34: marke
        "#1b1d22",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#d81b60",
    ),
    "tour_operator": (
        "#0e7490",
        "#155e75",
        "#22d3ee",
        "#164e63",
        "#15803d",
        "#c2410c",
        "#15803d",
        "#22d3ee",
        "#164e63",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#0e7490",
        "#5b9aa0",
        "#7c5e10",
        "#b39a5c",
        "#0f2f3a",
        "#1d3f9e",
        # 2026-09-03: atelier
        "#155e75",
        # O-5: lager
        "#0f766e",
        # FB-34: katalog
        "#155e75",
        # FB-34: klassik
        "#1f4b5e",
        # FB-34: lookbook
        "#2f6470",
        # FB-34: marke
        "#1c2d37",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#0369a1",
    ),
    "hotel": (
        "#0e7490",
        "#1e3a8a",
        "#38bdf8",
        "#1e3a8a",
        "#166534",
        "#c2410c",
        "#166534",
        "#38bdf8",
        "#1e3a8a",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#1e40af",
        "#7a8fb5",
        "#854d0e",
        "#c6a15b",
        "#12233a",
        "#1d3f9e",
        # 2026-09-03: atelier
        "#1e3a5f",
        # O-5: lager
        "#1e3a5f",
        # FB-34: katalog
        "#1e3a5f",
        # FB-34: klassik
        "#22406b",
        # FB-34: lookbook
        "#44567f",
        # FB-34: marke
        "#1d293c",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#1d4ed8",
    ),
    "friseur": (
        "#0f766e",
        "#9d174d",
        "#f472b6",
        "#831843",
        "#0f766e",
        "#db2777",
        "#0f766e",
        "#f472b6",
        "#831843",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#9d174d",
        "#b57a9a",
        "#9f1239",
        "#cdb07a",
        "#2a1229",
        "#d62828",
        # 2026-09-03: atelier
        "#4c1d3d",
        # O-5: lager
        "#9d174d",
        # FB-34: katalog
        "#4c1d3d",
        # FB-34: klassik
        "#5a2f4a",
        # FB-34: lookbook
        "#8b2f52",
        # FB-34: marke
        "#312330",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#be185d",
    ),
    "handwerker": (
        "#ea580c",
        "#9a3412",
        "#fb923c",
        "#7c2d12",
        "#92400e",
        "#ea580c",
        "#92400e",
        "#fb923c",
        "#7c2d12",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#c2410c",
        "#8a9a6f",
        "#78350f",
        "#b39a5c",
        "#1f2937",
        "#f2c230",
        # 2026-09-03: atelier
        "#3f3f46",
        # O-5: lager
        "#c2410c",
        # FB-34: katalog
        "#3f3f46",
        # FB-34: klassik
        "#3d4654",
        # FB-34: lookbook
        "#7a4a30",
        # FB-34: marke
        "#272b34",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#1d4ed8",
    ),
    "werkstatt": (
        "#1e40af",
        "#374151",
        "#60a5fa",
        "#1e3a8a",
        "#374151",
        "#ea580c",
        "#374151",
        "#60a5fa",
        "#1e3a8a",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#1d4ed8",
        "#6f8fb5",
        "#7c2d12",
        "#a89060",
        "#17181c",
        "#1d3f9e",
        # 2026-09-03: atelier
        "#312e2b",
        # O-5: lager
        "#1d4ed8",
        # FB-34: katalog
        "#312e2b",
        # FB-34: klassik
        "#2f3f5a",
        # FB-34: lookbook
        "#4a5578",
        # FB-34: marke
        "#222936",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#b91c1c",
    ),
    "events": (
        "#7c3aed",
        "#6d28d9",
        "#c084fc",
        "#581c87",
        "#6d28d9",
        "#db2777",
        "#6d28d9",
        "#c084fc",
        "#581c87",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#6d28d9",
        "#9a7ab5",
        "#b45309",
        "#c6a15b",
        "#1e1b4b",
        "#d62828",
        # 2026-09-03: atelier
        "#4c1d95",
        # O-5: lager
        "#7c3aed",
        # FB-34: katalog
        "#4c1d95",
        # FB-34: klassik
        "#3f2f6b",
        # FB-34: lookbook
        "#6f3a86",
        # FB-34: marke
        "#28233c",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#7c3aed",
    ),
    # GK-1: frisch/bio-грин + тёплый warm
    "catering": (
        "#15803d",
        "#b45309",
        "#4ade80",
        "#166534",
        "#4d7c0f",
        "#dc2626",
        "#2e6b3c",
        "#c8f542",
        "#166534",
        "#1d4ed8",
        # DL-13: monochrom · pastell · retro · nobel · foto · bauhaus
        "#15803d",
        "#6fa08a",
        "#6b7a1e",
        "#b8a06a",
        "#14301f",
        "#1d3f9e",
        # 2026-09-03: atelier
        "#3f4a3a",
        # O-5: lager
        "#15803d",
        # FB-34: katalog
        "#3f4a3a",
        # FB-34: klassik
        "#2f4a3a",
        # FB-34: lookbook
        "#4f6b3f",
        # FB-34: marke
        "#222d2a",
        # FB-34: theke
        "#20307a",
        # FB-34: outlet
        "#be123c",
    ),
    # fmt: on
}
_DEFAULT_ACCENTS = ARCHETYPE_LOOK_ACCENTS["retail"]


def get_template(key):
    return _BY_KEY.get(key)


def get_look_family(key):
    return _FAMILY_BY_KEY.get(key)


def look_accent(business_type, family_key) -> str:
    """Акцент Look'а для архетипа (неизвестный тип → retail-палитра). Свой цвет темы (`accent`,
    FB-34.20) — один на все типы и раньше позиционной палитры."""
    family = get_look_family(family_key)
    if family and family.get("accent"):
        return family["accent"]
    accents = ARCHETYPE_LOOK_ACCENTS.get(business_type, _DEFAULT_ACCENTS)
    idx = next((i for i, f in enumerate(LOOK_FAMILIES) if f["key"] == family_key), 0)
    return accents[idx]


def layout_keys() -> frozenset:
    """FB-34.20: устройства страниц — ровно те, что объявили сборки (`BUNDLES[…]["layout"]`)."""
    return frozenset(b["layout"] for b in BUNDLES if b.get("layout"))


#: Устройства салона: страницы услуги, записи и подтверждения у них общие, отличается вид.
SALON_LAYOUTS = ("salon_preise", "salon_heute", "salon_team", "salon_auszeit", "salon_arbeiten")


def layout_of(config) -> str:
    """Устройство страниц сайта ("" — прежние страницы)."""
    design = (config or {}).get("design")
    key = design.get("layout") if isinstance(design, dict) else ""
    # сырой конфиг с устаревшим ключом — то же, что скажет normalize
    return key if isinstance(key, str) and key in layout_keys() else ""


def layout_config(request, cfg: dict) -> dict:
    """Конфиг, каким его показывает ЭТОТ рендер: выбранный в предпросмотре или в демо дизайн с
    устройством (или вместо устройства) — для вьюх, которым устройство меняет страницу."""
    from apps.core.demo_switch import overlay_bundle_key

    bundle = get_bundle(overlay_bundle_key(request))
    if bundle is not None and (bundle.get("layout") or layout_of(cfg)):
        return apply_preview_bundle(cfg, bundle["key"])
    return cfg


def layout_label(key: str) -> str:
    """Имя устройства для владельца — имя сборки, которая его объявила."""
    bundle = next((b for b in BUNDLES if key and b.get("layout") == key), None)
    return str(bundle["label"]) if bundle else ""


#: Темы, которые сами включают свои страницы (`storefront_look`): под чужим устройством страницы
#: двух дизайнов смешались бы. «Katalog» уйдёт отсюда, когда получит своё `layout`.
_LOOK_DRIVEN_PAGES = (*SHOP_PAGE_LOOKS, "theke")


def look_fits(family: dict | None, layout: str = "") -> bool:
    """FB-34.20: подходит ли тема устройству. Единственное правило — его спрашивают списки тем,
    применение и предпросмотр."""
    if family is None:
        return False
    if family.get("layout"):
        return family["layout"] == layout
    return not (layout and family["key"] in _LOOK_DRIVEN_PAGES)


def looks_for(business_type, layout: str = "") -> list[dict]:
    """ST-1: 3 Look-карточки архетипа для галереи (мастер/билдер).

    FB-34.20: `layout` — устройство сайта; его темы первыми, неподходящие не предлагаются.

    Приёмка ТЗ «пекарь видит 3 пекарских Look'а первыми» выполняется по
    построению: каждый Look уже собран ПОД архетип (акцент+секции его шаблона).
    """
    return [
        {
            "key": f["key"],
            "label": f["label"],
            "description": f["description_de"],
            "accent": look_accent(business_type, f["key"]),
            "font": f["font"],
            "nav_style": f["nav_style"],
            "hero_style": f["hero_style"],
            "theme": f["theme"],
            "site_defaults": dict(f["site_defaults"]),
            "typography": dict(f["typography"]),
        }
        for f in sorted(LOOK_FAMILIES, key=lambda f: not f.get("layout"))
        if look_fits(f, layout)
    ]


def templates_for(business_type):
    """Шаблоны: рекомендованные типу + универсальные (пустой recommended_for).

    DL-7a (фидбэк владельца): чужие отраслевые пресеты («посторонние шаблоны»
    в Studio и мастере) больше не показываются — их Apply менял раскладку
    секций под чужой архетип и выглядел как «тема не применилась»."""
    recommended = [t for t in TEMPLATES if business_type in t["recommended_for"]]
    universal = [t for t in TEMPLATES if not t["recommended_for"]]
    return recommended + universal


def template_cards(business_type):
    """M20/AB6.2b: шаблоны сайта как карточки с мини-превью раскладки — акцент +
    стек секций (для рисованного мокапа) + бейдж «рекомендовано». Единый источник
    для конструктора «Site» и слайда «Stil» мастера (рекомендованные — первыми)."""
    from . import siteconfig

    labels = {key: label for key, label, _default in siteconfig.SECTIONS}
    return [
        {
            "key": t["key"],
            "label": t["label"],
            "description": t["description_de"],
            "recommended": business_type in t["recommended_for"],
            "sections": [{"key": s, "label": labels.get(s, s)} for s in t["sections"]],
            "accent": t.get("accent", ""),
            "hero_style": t.get("hero_style", "plain"),
        }
        for t in templates_for(business_type)
    ]


def look_family_sd_keys() -> frozenset:
    """Ключи `site_defaults`, которые описывает ХОТЬ ОДНО семейство Look'ов.

    Всё остальное в `site_defaults` — выбор владельца, к коже отношения не имеющий;
    смена Look'а обязана его сохранить (STU-9). Считается по реестру, а не списком
    руками, — иначе новый ключ семейства пришлось бы помнить в двух местах.
    """
    keys: set = set()
    for fam in LOOK_FAMILIES:
        keys.update((fam.get("site_defaults") or {}).keys())
    return frozenset(keys)


# STU-10: ключи `site_defaults`, которые пишет `_apply_bundle_axes` (ось сборки).
# Замок `test_bundle_sd_axes_match_the_writer` держит список равным фактическим
# записям в `sd[...]`, чтобы новая ось не разъехалась с этим перечнем.
# FB-33 M2c-4: ось сборки `hero_widget` (набор первого экрана) в site_defaults не пишется —
# её ставит блоком `_bundle_tiles`.
_BUNDLE_SD_AXES = ("media_shape", "card_style", "promo_card")


def _bundle_sd_keys() -> frozenset:
    """Ключи `site_defaults`, которые описывает ХОТЬ ОДНА сборка.

    Ровно их сборка обязана СБРАСЫВАТЬ: иначе переключение сборок накапливало бы
    оси прежней (замок `test_bundles_carry_media_shape`). Всё остальное — выбор
    владельца, к композиции отношения не имеющий.
    """
    keys: set = set()
    for bundle in BUNDLES:
        over = bundle.get("config") or {}
        keys.update(k for k in _BUNDLE_SD_AXES if k in over)
    return frozenset(keys)


def _write(tenant, compute) -> None:
    """Единственная запись применения (FB-33 32b4): `compute(row) -> (конфиг, акцент)` считается от
    СВЕЖЕЙ строки под блокировкой (`config_write`) — правка соседней вкладки цела. Акцент → столбец
    `primary_color` (его читает витрина для hero); пустой — цвет бизнеса не трогается.
    `compute` вернул None — отказ, записи нет."""
    from apps.core.config_write import SKIP, update_config

    def mutate(row):
        result = compute(row)
        if result is None:
            return SKIP
        row.site_config, accent = result
        if accent:
            row.primary_color = accent

    update_config(tenant, mutate)


def _applied(raw, template, *, family=None, keep_owner_sd=True, skin_only=False) -> dict:
    """Конфиг `raw` после шаблона/Look'а — чистый расчёт, без записи.

    ST-1 (исправлен латентный баг класса W6): база = ПОЛНАЯ копия текущего
    конфига — применение шаблона больше не стирает чужие ключи (board/
    seo/presence/page_blocks/menus/…). Переписываются только раскладка секций,
    пустые тексты, hero_style и — при family — пачка ключей Look'а.

    STU-12g: `skin_only=True` (путь `apply_look`) — КОЖА, а не композиция: состав и
    порядок секций главной и пустые тексты не трогаются. Раньше выбор Look'а молча
    возвращал раскладку рекомендованного шаблона архетипа, то есть терял курированную
    композицию владельца. У `apply_bundle`/`apply_template` семантика обратная — они и
    есть композиция, там путь прежний.
    """
    current = siteconfig.normalize(raw)
    config = dict(current)
    if not skin_only:
        enabled = set(template["sections"])
        # Все известные секции явно: сначала включённые из шаблона (в его порядке),
        # затем прочие — выключенными.
        ordered = list(template["sections"])
        for sec_key, _label, _default in siteconfig.SECTIONS:
            if sec_key not in enabled:
                ordered.append(sec_key)
        config["sections"] = [{"key": k, "enabled": k in enabled} for k in ordered]
        for field in siteconfig.TEXT_FIELDS:
            # Непустой текст владельца не трогаем; пустой — заполняем дефолтом шаблона.
            config[field] = current.get(field) or template["texts"].get(field, "")
    config["hero_style"] = (family or template).get("hero_style", "plain")

    if family is not None:
        # ST-1: пачка ключей Look'а (все ключи уже существуют в normalize-схеме).
        config["font"] = family["font"]
        config["typography"] = dict(family["typography"])
        # Look = ВИЗУАЛЬНАЯ тема (card-стиль семейства). Набор первого экрана — блок в
        # раскладке (FB-33 M2c-4), кожа его не трогает.
        fam_sd = dict(family["site_defaults"])
        prev_sd = current.get("site_defaults") or {}
        # STU-9 (ревью, класс W6): Look ЗАМЕНЯЛ site_defaults целиком, поэтому смена
        # кожи молча стирала настройки владельца, к визуалу семейства не относящиеся
        # (ширина текстовой колонки, шаблон страницы категории/группы, форма карточки,
        # вид выбора вариантов). Правило вместо ручного списка: ключ, которого нет ни
        # в одном семействе, Look не описывает — значит он принадлежит владельцу.
        # Ключи семейства по-прежнему перетираются (контракт «Look = кожа»).
        #
        # keep_owner_sd=False — путь СБОРКИ. Она задаёт композицию целиком, и её замок
        # требует, чтобы ось, которой новая сборка не объявляет, сбрасывалась
        # (test_bundles_carry_media_shape). Но «целиком» относится к ОСЯМ СБОРОК, а не
        # ко всему словарю: STU-10 (доигровка скептиков) показала, что Startpaket молча
        # уносил и ключи, которых не объявляет НИ ОДНА сборка и НИ ОДНО семейство, —
        # например ширину текстовой колонки. Поэтому сбрасываем ровно объединение
        # «ключи семейств ∪ ключи сборок», остальное принадлежит владельцу (W6).
        owned_by_design = look_family_sd_keys() | _bundle_sd_keys()
        for key, value in prev_sd.items():
            if value in ("", None, [], {}):
                continue
            if keep_owner_sd:
                if key not in look_family_sd_keys():
                    fam_sd.setdefault(key, value)
            elif key not in owned_by_design:
                fam_sd.setdefault(key, value)
        config["site_defaults"] = fam_sd
        nav = dict(config.get("nav") or {})
        nav["style"] = family["nav_style"]
        config["nav"] = nav
        if family.get("theme") == "dark":
            config["theme"] = "dark"
        else:
            config.pop("theme", None)  # светлый Look снимает тёмный дефолт

    # E4 «задача-первым»: ПРИ ВЫБОРЕ ШАБЛОНА (не Look'а) переносим его витринные
    # дефолты. В пути Look'а НЕ трогаем (там site_defaults = card-стиль семейства) —
    # иначе смена Look ломала бы контракт «site_defaults == семейство».
    tpl_sd = template.get("site_defaults")
    if family is None and tpl_sd:
        config["site_defaults"] = {**(config.get("site_defaults") or {}), **tpl_sd}

    if not skin_only and template.get("quick_links"):  # кожа (Look) раскладку не трогает
        config = _place_tiles(config, template["quick_links"])
    return siteconfig.normalize(config)


def _place_tiles(config: dict, widget: str) -> dict:
    """FB-33 M2c-4: набор первого экрана шаблона/сборки — блоком «Schnellzugriff» (форма
    дат — секцией «Suche», топ услуг — «Leistungen») сразу после баннера. Писатель ставит
    блок сам, ключ `hero_widget` не пишется (его не читает ни витрина, ни normalize).
    Только для композиции (шаблон, сборка с перестройкой главной); кожа раскладку не
    трогает."""
    import logging

    from apps.core.quick_links_migration import place

    new, result = place(config, widget, replace=True)
    if result.action.startswith("skip:"):
        logging.getLogger(__name__).warning("sitetemplates: tiles not placed (%s)", result.action)
    return new


def _bundle_tiles(config: dict, over: dict) -> dict:
    """Ось сборки `hero_widget` (набор первого экрана) — блоком после баннера; «none» или
    нет оси — автоблоки прежней сборки снимаются (блоки владельца со своими id — нет)."""
    widget = over.get("hero_widget") or ""
    if widget and widget != "none":
        return _place_tiles(config, widget)
    from apps.core.quick_links_migration import drop_auto_blocks

    drop_auto_blocks(config)
    return config


def apply_template(tenant, key) -> bool:
    """Применить шаблон к Tenant.site_config. False — неизвестный ключ."""
    template = get_template(key)
    if template is None:
        return False

    def compute(row):
        config = _applied(row.site_config, template)
        if layout_of(config):  # шаблон — другая композиция: устройство снимается вместе со сборкой
            design = {k: v for k, v in config["design"].items() if k not in ("layout", "bundle")}
            if not look_fits(
                get_look_family(design.get("look")), ""
            ):  # тема была только под устройство
                design.pop("look", None)
            config = siteconfig.normalize({**config, "design": design})
        return config, template.get("accent")

    _write(tenant, compute)
    return True


# DS-3c (Fokus): СБОРКИ (Startpakete) — «Look + виды вывода одним кликом».
# Сборка = данные поверх осей: кожа (look) + композиция (hero_style/nav.cta) +
# виды вывода (стили секций, страничные пресеты) + включение секций. Владелец
# дальше меняет любую ось по отдельности — сборка лишь стартовая комбинация.
# Общая ДНК всех сборок «Fokus» (DS-3c → DS-8): одно главное действие на экран —
# сплит-баннер, CTA-кнопка в шапке, компакт-полоса доверия, чистая главная.
_FOKUS_BASE = {
    "hero_style": "split",
    "nav_cta": True,
    # DS-9: плитки задач в баннере снимаются ("none" = явное снятие; отель и
    # сервисные архетипы переопределяют своим ФУНКЦИОНАЛЬНЫМ виджетом —
    # поиск дат / топ-услуги с кнопкой записи).
    "hero_widget": "none",
    # DS-9: шапка Fokus — одной строкой «лого | меню | CTA».
    "nav_style": "classic",
    "section_styles": {"trust": "compact"},
    "sections_on": ("trust",),
    # Отключаем «шумные» секции — у Fokus главная ведёт к ОДНОМУ действию;
    # контент остаётся на своих страницах (галерея/команда/отзывы — ST-8).
    "sections_off": ("archetypes", "usp_bar", "team", "gallery", "reviews", "testimonials"),
}


def _fokus(extra: dict) -> dict:
    """Сборка Fokus: общая ДНК + архетипные отличия (виды вывода/виджет hero)."""
    cfg = {
        **_FOKUS_BASE,
        **{
            k: v
            for k, v in extra.items()
            if k not in ("section_styles", "sections_on", "sections_off")
        },
    }
    cfg["section_styles"] = {**_FOKUS_BASE["section_styles"], **extra.get("section_styles", {})}
    cfg["sections_on"] = tuple(_FOKUS_BASE["sections_on"]) + tuple(extra.get("sections_on", ()))
    cfg["sections_off"] = tuple(
        k for k in _FOKUS_BASE["sections_off"] if k not in cfg["sections_on"]
    ) + tuple(extra.get("sections_off", ()))
    return cfg


# DL-9b: ДНК ДИЛ-шаблонов (волна DL) — отдельная от Fokus: у акционного сайта
# главный контент не «одно действие», а сами акции, поэтому trust не форсится,
# а состав и ПОРЯДОК блоков каждая сборка задаёт сама (ось sections_order).
# Общий знаменатель: CTA в шапке, плитки задач сняты, «шумные» разделы (команда/
# галерея/портфолио/лендинги других модулей) выключены — их место занимает
# композиция конкретного шаблона.
_DEAL_BASE = {
    "nav_cta": True,
    "hero_widget": "none",
    # DL-16.4 (решение владельца): карточка акции «Preis zuerst» — дефолт всех дил-сборок.
    "promo_card": "preis",
    "sections_off": (
        "archetypes",
        "team",
        "gallery",
        "reviews",
        "before_after",
        "blog",
        "services",
        "events",
        "tours",
        "stay_search",
        "stay_rooms",
        "finder",
        "anfrage",
        "cta",
    ),
}


def _deal(extra: dict) -> dict:
    """Дил-сборка: общая ДНК + СВОЯ композиция (набор/порядок/виды блоков).

    Всё, что сборка не включила явно, гасится: иначе пять шаблонов снова
    сползлись бы в одну страницу с разными цветами (фидбэк 2026-09-01)."""
    cfg = {
        **_DEAL_BASE,
        **{
            k: v
            for k, v in extra.items()
            if k not in ("section_styles", "sections_on", "sections_off")
        },
    }
    cfg["section_styles"] = dict(extra.get("section_styles", {}))
    cfg["sections_on"] = tuple(extra.get("sections_on", ()))
    # Гасим всё остальное известное — кроме включённого этой сборкой и hero
    # (его судьбу сборка решает явно через sections_on/sections_off).
    known = {key for key, _label, _default in siteconfig.SECTIONS}
    always_keep = {"contact"}  # контакты/часы — на всех дил-шаблонах
    off = (
        set(_DEAL_BASE["sections_off"])
        | (known - set(cfg["sections_on"]) - always_keep)
        | set(extra.get("sections_off", ()))
    ) - set(cfg["sections_on"])
    cfg["sections_off"] = tuple(sorted(off))
    return cfg


# DL-13 (анализ DL-12 §4.1): семейства КОМПОЗИЦИЙ главной — подпись на карточке
# сборки в Design/мастере, чтобы шаблоны различались для владельца «по смыслу»,
# а не только по цвету. Ключ → человеческая метка; сборка несёт "composition".
COMPOSITIONS = {
    "fokus": _("Fokus: Kategorien → Sortiment → Vertrauen"),
    "prospekt": _("Prospekt: Aktionen zuerst"),
    "sortiment": _("Sortiment zuerst, ohne Banner"),
    "magazin": _("Magazin: Geschichte & Bilder"),
    "vollbild": _("Vollbild-Foto mit Angebot des Tages"),
    "bento": _("Bento: Kacheln-Mosaik als erster Bildschirm"),
    "boutique": _("Boutique: Kategorien → Neuheiten → Sale"),
    "katalog": _("Suche → Beliebt → Kategorien → Angebote"),
    "klassik": _("Banner → Bereiche → Klassiker → Service"),
    "lookbook": _("Bögen → Looks → Neuheiten → Farben"),
    "marke": _("Versprechen → wenige Stücke → Werkstatt → Stimme"),
    "theke": _("Tag und Uhrzeit → Theke → Tüte"),
    "outlet": _("Fund der Woche → nach Preis → Neues → letzte Stücke"),
    "speisekarte": _("Gericht des Tages → Karte → Tisch → Anfahrt"),
    "lieferung": _("Postleitzahl → Bereiche → Beliebt → Liefergebiet"),
    "salon_preise": _("Preise → Termin → Team → Anfahrt"),
    "salon_heute": _("Freie Zeiten → Leistung → Team → Anfahrt"),
    "salon_team": _("Team → Leistung → Termin → Anfahrt"),
    "salon_auszeit": _("Zeit → Behandlung → Team → Anfahrt"),
    "salon_arbeiten": _("Arbeiten → Art → Salon → Anfahrt"),
    "backplan": _("Brot des Tages → Woche → morgen → Laden"),
    "vitrine": _("Gäste und Tag → Torten → Kosten → Laden"),
    "fruehstueck": _("Tisch und Morgen → Teller → für die Mitte → Café"),
    "wohnzimmer": _("Ecke aussuchen → heute frei → Karte → Abende → Haus"),
    "hofladen": _("Frisch vom Feld → Selbst gemacht → Hofladen"),
    "berater": _("Erste Frage → Nach Geschmack → So gelingt es → Kontakt"),
    "werk_foto": _("Foto → Fragen → Preise → Wer kommt"),
}


def composition_label(bundle: dict) -> str:
    """Подпись композиции сборки ("" — у сборки нет ключа/неизвестный)."""
    return str(COMPOSITIONS.get(bundle.get("composition", ""), ""))


BUNDLES = [
    {
        # Сервисный «цена + заявка» — прайс и форма прямо на главной (catering).
        "key": "fokus",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: Split-Banner, Preisliste, "
            "Anfrage direkt auf der Startseite."
        ),
        "recommended_for": ("catering",),
        "look": "klar",
        "config": _fokus(
            {
                "catalog_layout": {"preset": "preisliste"},
                "section_styles": {"products": "preisliste"},
                "sections_on": ("products", "anfrage"),
            }
        ),
    },
    {
        # DS-8: отель — «свободно ли на мои даты»: поиск ВНУТРИ баннера.
        "key": "fokus_hotel",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: Split-Banner mit Datumssuche, "
            "Zimmer direkt darunter, kompaktes Vertrauensband."
        ),
        "recommended_for": ("hotel",),
        "look": "klar",
        "config": _fokus(
            {
                "hero_widget": "stays",
                "sections_on": ("stay_rooms",),
                "sections_off": ("stay_search",),
            }
        ),
    },
    {
        # DS-8: ресторан — печатная карта + бронь стола.
        "key": "fokus_gastro",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: Split-Banner, klassische Speisekarte, "
            "Tisch-Reservierung immer sichtbar."
        ),
        "recommended_for": ("restaurant",),
        "look": "klar",
        "config": _fokus(
            {
                "catalog_layout": {"preset": "preisliste_karte"},
                "section_styles": {"products": "preisliste_karte"},
                "sections_on": ("products",),
            }
        ),
    },
    {
        # DS-8: кафе — много позиций: компакт на главной, фото-прайс на странице.
        "key": "fokus_cafe",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: Split-Banner, kompakte Karte auf der "
            "Startseite, Speisekarte mit Fotos."
        ),
        "recommended_for": ("cafe",),
        "look": "klar",
        "config": _fokus(
            {
                "catalog_layout": {"preset": "preisliste_foto"},
                "section_styles": {"products": "preisliste_kompakt"},
                "sections_on": ("products",),
            }
        ),
    },
    {
        # DS-8: пекарня — направления плитками + прайс с фото («глазами выбирают»).
        "key": "fokus_bakery",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: Split-Banner, Sortiment-Kacheln und "
            "Preisliste mit Fotos."
        ),
        "recommended_for": ("bakery",),
        "look": "klar",
        "config": _fokus(
            {
                "catalog_layout": {"preset": "preisliste_foto"},
                "section_styles": {"products": "preisliste_foto", "categories": "compact"},
                "sections_on": ("categories", "products"),
            }
        ),
    },
    {
        # DS-9: мясная лавка — витрина «прилавок»: направления + прайс с фото +
        # Partyservice-заявка (jobs у Metzgerei активен) прямо на главной.
        "key": "fokus_theke",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: Theken-Sortiment mit Fotos und "
            "Partyservice-Anfrage direkt auf der Startseite."
        ),
        "recommended_for": ("butcher",),
        "look": "klar",
        "config": _fokus(
            {
                "catalog_layout": {"preset": "preisliste_foto"},
                "section_styles": {"products": "preisliste_foto", "categories": "compact"},
                "sections_on": ("categories", "products", "anfrage"),
            }
        ),
    },
    {
        # DS-9: Friseur — «Termin-Fokus»: топ-услуги В баннере, прайс услуг,
        # МАСТЕРА остаются (у салона доверие — это люди), затем доверие.
        "key": "fokus_termin",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: Leistungen mit Preisen im Banner, "
            "Team und Termin-Buchung immer sichtbar."
        ),
        "recommended_for": ("friseur",),
        "look": "klar",
        "config": _fokus(
            {
                "hero_widget": "services",
                "sections_on": ("services", "team"),
            }
        ),
    },
    {
        # DS-9: Werkstatt — «Ablauf-Fokus»: услуги с фикс-ценой + понятный
        # процесс (Termin → Diagnose → Abholung) + заявка на смету.
        "key": "fokus_werkstatt",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: Festpreis-Leistungen, klarer Ablauf "
            "und Kostenvoranschlag-Anfrage."
        ),
        "recommended_for": ("werkstatt",),
        "look": "klar",
        "config": _fokus(
            {
                "hero_widget": "services",
                "section_styles": {"process": "row"},
                "sections_on": ("services", "process", "anfrage"),
            }
        ),
    },
    {
        # DS-9: Handwerker — «Referenz-Fokus»: доверие через РАБОТЫ (до/после),
        # затем ход работы и заявка. Прайса нет — цена всегда индивидуальна.
        "key": "fokus_referenz",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: Referenzen vorher/nachher, klarer "
            "Ablauf und Angebots-Anfrage."
        ),
        "recommended_for": ("handwerker",),
        "look": "klar",
        "config": _fokus(
            {
                "section_styles": {"process": "timeline"},
                "sections_on": ("before_after", "process", "anfrage"),
            }
        ),
    },
    {
        # DS-9: продуктовый/акционный магазин — «Angebots-Fokus»: скидки ПЕРВЫМИ
        # (магазин у дома живёт предложениями), затем направления.
        "key": "fokus_angebote",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: aktuelle Angebote ganz oben, Sortiment-Kacheln darunter."
        ),
        "recommended_for": ("grocery",),
        "look": "klar",
        "config": _fokus(
            {
                "section_styles": {"categories": "compact"},
                "sections_on": ("promotions", "categories"),
            }
        ),
    },
    {
        # DS-9: розница/онлайн-магазин — «Sortiment-Fokus»: направления крупными
        # плитками + товары КАРТОЧКАМИ (фото+цена+кнопка) + полоса преимуществ
        # (доставка/оплата/возврат — конверсия онлайн-покупки).
        "key": "fokus_sortiment",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: Sortiment-Kacheln, Produkte als Karten "
            "und Versand-Vorteile auf einen Blick."
        ),
        "recommended_for": ("retail", "online_shop", "other"),
        "look": "klar",
        "config": _fokus(
            {
                "section_styles": {"categories": "square", "usp_bar": "compact"},
                "sections_on": ("categories", "products", "usp_bar"),
            }
        ),
    },
    {
        # DS-9: мода — «Lookbook-Fokus»: картинка правит. Вертикальные плитки
        # направлений, карточки-оверлеи, галерея образов остаётся.
        "key": "fokus_lookbook",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: große Bilder, Kollektionen als Kacheln "
            "und Lookbook-Galerie."
        ),
        "recommended_for": ("clothing",),
        "look": "klar",
        "config": _fokus(
            {
                "card_style": "lookbook",  # DL-19: у сборки «Lookbook» — своя форма карточки
                "section_styles": {"categories": "tall", "gallery": "large"},
                "sections_on": ("categories", "products", "gallery"),
            }
        ),
    },
    {
        # DS-9: события/ретриты — «Programm-Fokus»: ближайшие даты афишей,
        # затем «как проходит» и доверие.
        "key": "fokus_programm",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: kommende Termine als Programm, "
            "Ablauf und Stimmen der Gäste."
        ),
        "recommended_for": ("events",),
        "look": "klar",
        "config": _fokus(
            {
                "section_styles": {"process": "timeline"},
                "sections_on": ("events", "process"),
            }
        ),
    },
    {
        # DS-9: туры — «Touren-Fokus»: даты + ФОТО маршрутов (галерея продаёт
        # тур сильнее текста). MT-F2: главный товар тур-оператора — ПОЕЗДКА
        # (`tours`): даты видны прямо в её карточке («2 Termine · ab 1490 €»),
        # поэтому отдельную секцию заездов сборка НЕ включает — это был бы тот
        # же список дат второй раз, но без маршрута и фото. Заявка на приватный
        # выезд — сразу на главной (гейт модуля jobs внутри партиала).
        "key": "fokus_touren",
        "label": _("Fokus"),
        "description_de": _(
            "Ein Hauptziel pro Bildschirm: Reisen mit Bildern, Termine und "
            "Anfrage für die eigene Gruppe."
        ),
        "recommended_for": ("tour_operator",),
        "look": "klar",
        "config": _fokus(
            {
                "section_styles": {"gallery": "strip"},
                "sections_on": ("tours", "gallery", "anfrage"),
            }
        ),
    },
    # DL-3 (волна DL): пять «дил-шаблонов» по утверждённому канвасу «Sparfuchs
    # Aktionsmarkt Redesign» — в отличие от архетипных «Fokus» это УНИВЕРСАЛЬНЫЕ
    # полноценные шаблоны (пустой recommended_for → видны всем типам): кожу даёт
    # Look-семейство DL-2 (label/description реюзятся оттуда же — msgid одни),
    # композицию — оси Fokus-ДНК + акции первыми (spotlight/rows) + направления
    # компактно + страничные пресеты ST-2 («О нас»/корзина).
    {
        "key": "deal_prospekt",
        "composition": "prospekt",  # DL-13: семейство композиции (COMPOSITIONS)
        "label": _("Prospekt"),
        "description_de": _(
            "Discounter-Energie: Preis-Sticker, kräftige Rahmen, plakative Schrift."
        ),
        "recommended_for": (),
        "look": "prospekt",
        # V1: плакат-листовка — красная плита, ленты категорий, крупный дил,
        # «как это работает» строкой и полоса преимуществ. Без рассказов о себе.
        "config": _deal(
            {
                "section_layouts": {"categories": {"preset": "cols3"}},  # DL-11: 6 = 2×3
                "hero_style": "accent",
                "nav_style": "classic",
                "sections_on": ("hero", "categories", "promotions", "process", "usp_bar"),
                "sections_order": (
                    "hero",
                    "categories",
                    "promotions",
                    "process",
                    "usp_bar",
                    "contact",
                ),
                "section_styles": {
                    "categories": "compact",
                    "promotions": "spotlight",
                    "process": "row",
                    "usp_bar": "compact",
                    "contact": "compact",
                },
                "page_presets": {"info": "bild", "cart": "vertrauen"},
            }
        ),
    },
    {
        "key": "deal_frisch",
        "composition": "magazin",  # DL-13: семейство композиции (COMPOSITIONS)
        "label": _("Frischmarkt"),
        "description_de": _("Warmer Markt von nebenan: Creme, weiche Karten, viel Luft."),
        "recommended_for": (),
        "look": "frisch",
        # V2: рынок по соседству — фото-баннер, крупные плитки категорий, акции,
        # затем ИСТОРИЯ (панель «о нас») и голоса гостей. Тёплый и неспешный.
        "config": _deal(
            {
                "section_layouts": {"categories": {"preset": "cols3"}},  # DL-11: 6 = 2×3
                "hero_style": "split",
                "nav_style": "classic",
                "media_shape": "round",
                "sections_on": (
                    "hero",
                    "categories",
                    "promotions",
                    "about",
                    "testimonials",
                    "usp_bar",
                ),
                "sections_order": (
                    "hero",
                    "categories",
                    "promotions",
                    "about",
                    "testimonials",
                    "usp_bar",
                    "contact",
                ),
                "section_styles": {
                    "categories": "square",
                    "promotions": "spotlight",
                    "about": "accent",
                    "testimonials": "quotes",
                    "usp_bar": "plain",
                    "contact": "split",
                },
                "page_presets": {"info": "geschichte", "cart": "vertrauen"},
            }
        ),
    },
    {
        "key": "deal_neon",
        "composition": "prospekt",  # DL-13: семейство композиции (COMPOSITIONS)
        "label": _("Nachtmarkt"),
        "description_de": _("Dunkler Deal-Jäger: Neon-Preise, große Timer, maximaler Kontrast."),
        "recommended_for": (),
        "look": "neon",
        # V3: охотник за скидками — АКЦИИ СРАЗУ под баннером, фото во всю плитку,
        # затем короткие ответы и знаки доверия. Никаких рассказов и преимуществ.
        "config": _deal(
            {
                "section_layouts": {"categories": {"preset": "cols3"}},  # DL-11: 6 = 2×3
                "hero_style": "split",
                "nav_style": "classic",
                "card_style": "overlay",
                "sections_on": ("hero", "promotions", "categories", "faq", "trust"),
                "sections_order": (
                    "hero",
                    "promotions",
                    "categories",
                    "faq",
                    "trust",
                    "contact",
                ),
                "section_styles": {
                    "promotions": "spotlight",
                    "categories": "compact",
                    "faq": "list",
                    "trust": "compact",
                    "contact": "compact",
                },
                "page_presets": {"cart": "schlicht"},
            }
        ),
    },
    {
        "key": "deal_blatt",
        "composition": "magazin",  # DL-13: семейство композиции (COMPOSITIONS)
        "label": _("Markthalle"),
        "description_de": _("Wochenzeitung der guten Preise: Serifen, Papier, feine Linien."),
        "recommended_for": (),
        "look": "blatt",
        # V4: газета недели — шапка по центру, полоса-оглавление, акции, затем
        # ПРАЙС-ЛИСТ товаров, передовица «о нас» и пронумерованные вопросы.
        "config": _deal(
            {
                "section_layouts": {"categories": {"preset": "cols3"}},  # DL-11: 6 = 2×3
                "hero_style": "split",
                "nav_style": "centered",
                "media_shape": "wide",
                "catalog_layout": {"preset": "preisliste"},
                "sections_on": ("hero", "usp_bar", "promotions", "products", "about", "faq"),
                "sections_order": (
                    "hero",
                    "usp_bar",
                    "promotions",
                    "products",
                    "about",
                    "faq",
                    "contact",
                ),
                "section_styles": {
                    "usp_bar": "pillars",
                    "promotions": "spotlight",
                    "products": "preisliste",
                    "about": "plain",
                    "faq": "numbered",
                    "contact": "map_first",
                },
                "page_presets": {"info": "text", "cart": "schlicht"},
            }
        ),
    },
    {
        "key": "deal_smart",
        "composition": "sortiment",  # DL-13: семейство композиции (COMPOSITIONS)
        "label": _("Marktplatz"),
        "description_de": _("Nüchtern und dicht: Prozent zuerst, klare Listen, volle Übersicht."),
        "recommended_for": (),
        "look": "smart",
        # V5: утилитарный маркетплейс — БЕЗ баннера: сразу список акций
        # «процент-первым», плотные карточки, три шага и знаки доверия строкой.
        "config": _deal(
            {
                "section_layouts": {"categories": {"preset": "cols3"}},  # DL-11: 6 = 2×3
                "hero_style": "plain",
                "nav_style": "minimal",
                "card_style": "compact",
                "catalog_layout": {"preset": "preisliste_foto"},
                "sections_on": ("promotions", "categories", "process", "trust"),
                "sections_off": ("hero",),
                "sections_order": ("promotions", "categories", "process", "trust", "contact"),
                "section_styles": {
                    "promotions": "rows",
                    "categories": "compact",
                    "process": "minimal",
                    "trust": "plain",
                    "contact": "compact",
                },
                "page_presets": {"cart": "empfehlung"},
            }
        ),
    },
    # ── DL-13: шесть дизайнов канваса «Neue Design-Richtungen» — КАЖДЫЙ в
    # своей композиции (анализ DL-12 §4.1, утверждено владельцем 2026-09-02).
    {
        # O-5 (Outlet): дискаунтер техники и моды — на первом экране «что у нас
        # есть» (направления), сразу под ним «что горит» (акции), и только потом
        # доверие. Витрина на 200 позиций: плотная сетка 4 колонки, карточка
        # «Regal» (цена ведёт), хвост «Verteilen» — ряды без дыр.
        "key": "deal_lager",
        "label": _("Lager"),
        "composition": "sortiment",
        "description_de": _(
            "Outlet-Halle: Kategorien zuerst, Preis groß, dichtes Raster — "
            "für Sortimente mit vielen Einzelstücken."
        ),
        "recommended_for": ("online_shop", "retail"),
        "look": "lager",
        "config": _deal(
            {
                "hero_style": "split",
                "nav_style": "minimal",
                "promo_card": "preis",
                "catalog_layout": {"preset": "cols4"},
                "section_layouts": {
                    "categories": {"preset": "cols5"},
                    "products": {"preset": "cols4"},
                },
                "sections_on": ("hero", "categories", "promotions", "products", "usp_bar", "trust"),
                "sections_order": (
                    "hero",
                    "categories",
                    "promotions",
                    "products",
                    "usp_bar",
                    "trust",
                    "contact",
                ),
                "section_styles": {
                    "categories": "square",
                    "promotions": "rows",
                    "usp_bar": "compact",
                    "trust": "badges",
                    "contact": "compact",
                },
                "page_presets": {"cart": "empfehlung"},
            }
        ),
    },
    {
        "key": "deal_monochrom",
        "label": _("Monochrom"),
        "composition": "sortiment",
        "description_de": _("Schwarz-Weiß-Typografie, Farbe nur beim Preis: ehrlich und ruhig."),
        "recommended_for": (),
        "look": "monochrom",
        # V6 / H3 Sortiment-first: без баннера — плитки категорий первым экраном,
        # акции строками, преимущества и доверие компактно.
        "config": _deal(
            {
                "section_layouts": {"categories": {"preset": "cols3"}},
                "hero_style": "plain",
                "nav_style": "minimal",
                "catalog_layout": {"preset": "cols4"},
                "sections_on": ("categories", "promotions", "usp_bar", "trust"),
                "sections_off": ("hero",),
                "sections_order": ("categories", "promotions", "usp_bar", "trust", "contact"),
                "section_styles": {
                    "categories": "square",
                    "promotions": "rows",
                    "usp_bar": "compact",
                    "trust": "compact",
                    "contact": "compact",
                },
                "page_presets": {"cart": "empfehlung"},
            }
        ),
    },
    {
        "key": "deal_pastell",
        "label": _("Pastell"),
        "composition": "bento",
        "description_de": _("Weiche Kacheln und runde Ecken — freundlich, für Familien und Bio."),
        "recommended_for": (),
        "look": "pastell",
        # V7 / H6 Bento: мозаика первым экраном (бренд · акция дня · категория ·
        # часы · Newsletter · рейтинг), затем категории, spotlight-акции, голоса.
        "config": _deal(
            {
                "section_layouts": {"categories": {"preset": "cols3"}},
                "hero_style": "bento",
                "nav_style": "classic",
                "media_shape": "round",
                "sections_on": ("hero", "categories", "promotions", "testimonials"),
                "sections_order": ("hero", "categories", "promotions", "testimonials", "contact"),
                "section_styles": {
                    "categories": "wide",
                    "promotions": "spotlight",
                    "testimonials": "quotes",
                },
                "page_presets": {"info": "geschichte"},
            }
        ),
    },
    {
        "key": "deal_retro",
        "label": _("Retro"),
        "composition": "prospekt",
        "description_de": _("Plakat der 70er: Ocker, Stempel-Badges, kräftige Slab-Schrift."),
        "recommended_for": (),
        "look": "retro",
        # V8 / H2 Prospekt: акцент-плита, spotlight-акции сразу, категории компактно,
        # «как это работает» строкой, преимущества.
        "config": _deal(
            {
                "section_layouts": {"categories": {"preset": "cols3"}},
                "hero_style": "accent",
                "nav_style": "classic",
                "media_shape": "wide",
                "catalog_layout": {"preset": "preisliste_foto"},
                "sections_on": ("hero", "promotions", "categories", "process", "usp_bar"),
                "sections_order": (
                    "hero",
                    "promotions",
                    "categories",
                    "process",
                    "usp_bar",
                    "contact",
                ),
                "section_styles": {
                    "promotions": "spotlight",
                    "categories": "compact",
                    "process": "row",
                    "usp_bar": "compact",
                    "contact": "compact",
                },
                "page_presets": {"info": "bild"},
            }
        ),
    },
    {
        "key": "deal_nobel",
        "label": _("Nobel"),
        "composition": "magazin",
        "description_de": _("Dunkel, Gold-Haarlinie, Antiqua — Feinkost, Wein, Delikatessen."),
        "recommended_for": (),
        "look": "nobel",
        # V9 / H4 Magazin: split-hero с фото, «о нас» акцентом, акции широкой
        # картой (banner), галерея, отзывы цитатами, контакт сплитом.
        "config": _deal(
            {
                "section_layouts": {"categories": {"preset": "cols3"}},
                "hero_style": "split",
                "nav_style": "centered",
                "sections_on": ("hero", "about", "promotions", "gallery", "testimonials"),
                "sections_order": (
                    "hero",
                    "about",
                    "promotions",
                    "gallery",
                    "testimonials",
                    "contact",
                ),
                "section_styles": {
                    "about": "accent",
                    "promotions": "banner",
                    "gallery": "large",
                    "testimonials": "quotes",
                    "contact": "split",
                },
                "page_presets": {"info": "geschichte"},
            }
        ),
    },
    {
        "key": "deal_foto",
        "label": _("Foto"),
        "composition": "vollbild",
        "description_de": _("Bilder im Vollformat, Glas-Karten darüber — für starke eigene Fotos."),
        "recommended_for": (),
        "look": "foto",
        # V10 / H5 Vollbild: фото во весь экран + стеклянная карточка акции дня,
        # полоса преимуществ, акции overlay-карточками, CTA-баннер.
        "config": _deal(
            {
                "section_layouts": {"categories": {"preset": "cols3"}},
                "hero_style": "fullscreen",
                "nav_style": "classic",
                "card_style": "overlay",
                "sections_on": ("hero", "usp_bar", "promotions", "cta"),
                "sections_order": ("hero", "usp_bar", "promotions", "cta", "contact"),
                # promotions "" = СБРОС на стандартную сетку (у демо-кита сохранён
                # spotlight — без явного "" стиль кита протекал в превью Vollbild).
                "section_styles": {"usp_bar": "plain", "promotions": ""},
                "page_presets": {"info": "bild"},
            }
        ),
    },
    {
        "key": "deal_bauhaus",
        "label": _("Bauhaus"),
        "composition": "bento",
        "description_de": _("Schwarzes Raster, drei reine Farben, Geometrie — Concept-Store."),
        "recommended_for": (),
        "look": "bauhaus",
        # V11 / H6 Bento-geo: геометрическая мозаика, категории квадратами,
        # акции строками, «как это работает» строкой; каталог плотнее (4).
        "config": _deal(
            {
                "section_layouts": {"categories": {"preset": "cols3"}},
                "hero_style": "bento",
                "nav_style": "classic",
                "catalog_layout": {"preset": "cols4"},
                "sections_on": ("hero", "categories", "promotions", "process"),
                "sections_order": ("hero", "categories", "promotions", "process", "contact"),
                "section_styles": {
                    "categories": "square",
                    "promotions": "rows",
                    "process": "row",
                },
                "page_presets": {"cart": "empfehlung"},
            }
        ),
    },
    {
        # 2026-09-03 (волна online_shop): композиция магазина с большим
        # ассортиментом — сначала направления, потом новинки, потом сниженные
        # цены. Fokus здесь не годится: у магазина не «одно действие», а полка.
        "key": "boutique",
        "label": _("Boutique"),
        "description_de": _(
            "Concept-Store: Kategorien als Einstieg, Neuheiten darunter, "
            "reduzierte Artikel am Schluss."
        ),
        "recommended_for": ("online_shop", "clothing", "retail"),
        "look": "atelier",
        "composition": "boutique",
        "config": {
            "hero_style": "split",
            "nav_cta": True,
            "nav_style": "minimal",
            "hero_widget": "none",
            "media_shape": "wide",
            "catalog_layout": {"preset": "cols4"},
            "sections_on": (
                "hero",
                "usp_bar",
                "categories",
                "products",
                "promotions",
                "trust",
                "reviews",
                "about",
                "faq",
            ),
            # testimonials гасим: у магазина есть настоящие отзывы (reviews), и
            # две секции с заголовком «Das sagen unsere Kunden» подряд читаются
            # как ошибка вёрстки (стенд 2026-09-03).
            "sections_off": (
                "archetypes",
                "team",
                "gallery",
                "before_after",
                "process",
                "testimonials",
            ),
            "sections_order": (
                "hero",
                "usp_bar",
                "categories",
                "products",
                "promotions",
                "trust",
                "reviews",
                "about",
                "faq",
                "contact",
            ),
            "section_styles": {"trust": "compact", "categories": "square", "usp_bar": "pillars"},
            "section_layouts": {"categories": {"preset": "cols5"}, "products": {"preset": "cols4"}},
            "page_presets": {"cart": "vertrauen", "info": "geschichte"},
        },
    },
    {
        # FB-34, дизайн A «Katalog» (владелец, 2026-12-23): большой выбор — поиск и разделы в шапке,
        # мозаика, обещания, ходовые товары, потом рубрики. Форма карточки — ось сборки, не Look'а.
        "key": "katalog",
        "label": _("Katalog"),
        "description_de": _("Für viel Auswahl: große Suche, ruhige Karten, runde Formen."),
        "recommended_for": ("online_shop", "retail"),
        "look": "katalog",
        "composition": "katalog",
        "config": {
            "hero_style": "mosaik",
            "nav_style": "shop",
            "hero_widget": "none",
            "media_shape": "square",
            "card_style": "katalog",
            "catalog_layout": {"preset": "cols4"},
            "sections_on": ("hero", "usp_bar", "products", "categories", "promotions", "reviews"),
            "sections_off": (
                "archetypes",
                "team",
                "gallery",
                "before_after",
                "process",
                "testimonials",
                "trust",
            ),
            "sections_order": (
                "hero",
                "usp_bar",
                "products",
                "categories",
                "promotions",
                "reviews",
                "contact",
            ),
            "section_styles": {"usp_bar": "kacheln", "categories": "schild"},
            "section_layouts": {"products": {"preset": "cols4"}, "categories": {"preset": "cols4"}},
            "page_presets": {"cart": "vertrauen"},
        },
    },
    {
        # FB-34, дизайн F «Klassik» (владелец, 2026-12-23): меньше товаров, сервис и магазин на месте.
        "key": "klassik",
        "label": _("Klassik"),
        "description_de": _(
            "Für Mode und Fachgeschäft: Serifen auf Creme, Service im Mittelpunkt."
        ),
        "recommended_for": ("clothing", "retail"),
        "look": "klassik",
        "composition": "klassik",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "hero_widget": "none",
            "card_style": "katalog",
            "catalog_layout": {"preset": "cols3"},
            "sections_on": ("hero", "categories", "products", "services", "contact"),
            "sections_off": (
                "archetypes",
                "team",
                "gallery",
                "before_after",
                "process",
                "testimonials",
                "trust",
                "usp_bar",
            ),
            "sections_order": (
                "hero",
                "categories",
                "products",
                "services",
                "promotions",
                "reviews",
                "contact",
            ),
            "section_layouts": {"products": {"preset": "cols4"}, "categories": {"preset": "cols2"}},
            "page_presets": {"cart": "vertrauen"},
        },
    },
    {
        # FB-34, дизайн D «Lookbook» (владелец, 2026-12-23): продаёт образ, а не список.
        "key": "lookbook",
        "label": _("Lookbook"),
        "description_de": _("Für Boutique und Mode: Fotos im Bogen, ganze Looks, zarte Farben."),
        "recommended_for": ("clothing",),
        "look": "lookbook",
        "composition": "lookbook",
        "config": {
            "hero_style": "mosaik",
            "nav_style": "panel",
            "hero_widget": "none",
            "card_style": "katalog",
            "catalog_layout": {"preset": "cols3"},
            "sections_on": ("hero", "products", "reviews", "contact"),
            "sections_off": (
                "archetypes",
                "categories",
                "team",
                "gallery",
                "before_after",
                "process",
                "testimonials",
                "trust",
                "usp_bar",
            ),
            "sections_order": (
                "hero",
                "products",
                "promotions",
                "reviews",
                "contact",
            ),
            "section_layouts": {"products": {"preset": "cols4"}},
            "page_presets": {"cart": "vertrauen"},
        },
    },
    {
        # FB-34, дизайн B «Marke» (владелец, 2026-12-23): немного вещей и рассказ, как их делают.
        "key": "marke",
        "label": _("Marke"),
        "description_de": _(
            "Für Werkstatt und kleine Marke: wenige Stücke, große Worte, viel Handwerk."
        ),
        "recommended_for": ("online_shop", "handwerker"),
        "look": "marke",
        "composition": "marke",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "hero_widget": "none",
            "card_style": "katalog",
            "catalog_layout": {"preset": "cols3"},
            "sections_on": ("hero", "products", "process", "reviews", "contact"),
            "sections_off": (
                "archetypes",
                "categories",
                "team",
                "gallery",
                "before_after",
                "testimonials",
                "trust",
                "usp_bar",
            ),
            "sections_order": (
                "hero",
                "products",
                "promotions",
                "process",
                "reviews",
                "contact",
            ),
            "section_layouts": {"products": {"preset": "cols2"}},
            "page_presets": {"cart": "vertrauen"},
        },
    },
    {
        # FB-34.26, дизайн пекарни A «Theke» (владелец, 2026-12-23): сначала день и час, потом товар.
        "key": "theke",
        "label": _("Tüte"),
        "description_de": _("Erst Tag und Uhrzeit, dann die Tüte füllen: für Vorbestellungen."),
        "recommended_for": ("bakery",),
        "look": "theke",
        "composition": "theke",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "hero_widget": "none",
            # выбор дня и часа живёт в приветственном экране, список — в секции «Produkte»
            "sections_on": ("hero", "products", "contact"),
            "sections_off": (
                "archetypes",
                "categories",
                "team",
                "gallery",
                "before_after",
                "testimonials",
                "trust",
                "usp_bar",
            ),
            "sections_order": (
                "hero",
                "products",
                "promotions",
                "process",
                "reviews",
                "contact",
            ),
        },
    },
    {
        # FB-34, дизайн C «Outlet» (владелец, 2026-12-23): находки по цене, честный остаток.
        "key": "outlet",
        "label": _("Outlet"),
        "description_de": _(
            "Für Restposten und Schnäppchen: Einstieg nach Preis, runde Formen, Bonbonfarben."
        ),
        "recommended_for": ("online_shop", "retail"),
        "look": "outlet",
        "composition": "outlet",
        "config": {
            "hero_style": "split",
            "nav_style": "shop",
            "hero_widget": "none",
            "media_shape": "square",
            "card_style": "katalog",
            "catalog_layout": {"cols": 5},
            "sections_on": ("hero", "products", "process", "contact"),
            "sections_off": (
                "archetypes",
                "categories",
                "team",
                "gallery",
                "before_after",
                "testimonials",
                "trust",
                "usp_bar",
            ),
            "sections_order": ("hero", "products", "promotions", "process", "reviews", "contact"),
            "section_layouts": {"products": {"cols": 5, "rows": 2}},
            "page_presets": {"cart": "vertrauen"},
        },
    },
    {
        # FB-34.20, дизайн A «Speisekarte» (владелец, 2026-12-25): главное — стол и печатная карта.
        "key": "speisekarte",
        "label": _("Speisekarte"),
        "description_de": _(
            "Wie eine gedruckte Karte: weißes Blatt, Lindgrün, klassische Schrift."
        ),
        "recommended_for": ("restaurant",),
        "look": "speisekarte",
        "layout": "speisekarte",  # устройство страниц: своя разметка, от темы не зависит
        "composition": "speisekarte",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "nav_cta": True,
            "hero_widget": "none",
            "catalog_layout": {"preset": "preisliste_buch"},
            "sections_on": ("hero", "products", "gallery", "team", "about", "contact"),
            "sections_off": (
                "archetypes",
                "usp_bar",
                "categories",
                "promotions",
                "before_after",
                "process",
                "testimonials",
                "reviews",
                "trust",
            ),
            "sections_order": ("hero", "products", "gallery", "team", "about", "contact"),
            "section_styles": {"products": "preisliste_karte"},
        },
    },
    {
        # FB-34.60.6, дизайн B «Lieferung» (владелец, 2026-12-25): главное — адрес, цена доставки и заказ.
        "key": "lieferung",
        "label": _("Lieferdienst"),
        "description_de": _(
            "Für Lieferdienste: Tomatenrot und Hellblau, kräftige Überschriften, runde Fotos."
        ),
        "recommended_for": ("restaurant",),
        "look": "lieferung",
        "layout": "lieferung",
        "composition": "lieferung",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "hero_widget": "none",
            "catalog_layout": {"preset": "preisliste"},
            "sections_on": ("hero", "categories", "products", "contact", "about"),
            "sections_off": (
                "archetypes",
                "usp_bar",
                "promotions",
                "gallery",
                "team",
                "before_after",
                "process",
                "testimonials",
                "reviews",
                "trust",
            ),
            "sections_order": ("hero", "categories", "products", "contact", "about"),
            "section_styles": {"categories": "square", "products": ""},
            "section_layouts": {
                "categories": {"preset": "custom", "cols": 6, "mobile": 2},
                "products": {"preset": "custom", "cols": 4, "mobile": 1},
            },
        },
    },
    {
        # FB-34.50, дизайн A «Preisliste» салона: сначала цена, потом время.
        "key": "salon_preise",
        "label": _("Preisliste"),
        "description_de": _(
            "Die Preisliste ist die Startseite: Leistung antippen, Preis und Dauer sehen, Termin buchen."
        ),
        "recommended_for": ("friseur",),
        "look": "salon_preise",
        "layout": "salon_preise",
        "composition": "salon_preise",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "nav_cta": True,
            "hero_widget": "none",
            # прайс строками — и на странице услуг (FB-34.50.2)
            "service_index_layout": {"preset": "preisliste"},
            "sections_on": ("hero", "services", "team", "about", "contact"),
            "sections_off": (
                "archetypes",
                "finder",
                "stay_search",
                "stay_rooms",
                "events",
                "tours",
                "usp_bar",
                "categories",
                "products",
                "promotions",
                "before_after",
                "gallery",
                "process",
                "testimonials",
                "reviews",
                "trust",
            ),
            # заявка, блог, вопросы и призыв — как решил владелец, но до контактов
            "sections_order": (
                "hero",
                "services",
                "team",
                "about",
                "anfrage",
                "blog",
                "faq",
                "cta",
                "contact",
            ),
        },
    },
    {
        # FB-34.50, дизайн D «Heute frei» салона: сначала время, потом услуга.
        "key": "salon_heute",
        "label": _("Heute frei"),
        "description_de": _(
            "Die freien Zeiten sind die Startseite: Zeit antippen, Leistung wählen, Termin buchen."
        ),
        "recommended_for": ("friseur",),
        "look": "salon_heute",
        "layout": "salon_heute",
        "composition": "salon_heute",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "nav_cta": True,
            "hero_widget": "none",
            # прайс строками — и на странице услуг (FB-34.50.2)
            "service_index_layout": {"preset": "preisliste"},
            "sections_on": ("hero", "services", "team", "about", "contact"),
            "sections_off": (
                "archetypes",
                "finder",
                "stay_search",
                "stay_rooms",
                "events",
                "tours",
                "usp_bar",
                "categories",
                "products",
                "promotions",
                "before_after",
                "gallery",
                "process",
                "testimonials",
                "reviews",
                "trust",
            ),
            # заявка, блог, вопросы и призыв — как решил владелец, но до контактов
            "sections_order": (
                "hero",
                "services",
                "team",
                "about",
                "anfrage",
                "blog",
                "faq",
                "cta",
                "contact",
            ),
        },
    },
    {
        # FB-34.50, дизайн B «Team» салона: сначала человек. Люди стоят на первом экране —
        # второй раз блоком «Team» их не повторяем.
        "key": "salon_team",
        "label": _("Team im Mittelpunkt"),
        "description_de": _(
            "Das Team ist die Startseite: Person wählen, freie Zeit sehen, Termin buchen."
        ),
        "recommended_for": ("friseur",),
        "look": "salon_team",
        "layout": "salon_team",
        "composition": "salon_team",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "nav_cta": True,
            "hero_widget": "none",
            # прайс строками — и на странице услуг (FB-34.50.2)
            "service_index_layout": {"preset": "preisliste"},
            "sections_on": ("hero", "services", "about", "contact"),
            "sections_off": (
                "team",
                "archetypes",
                "finder",
                "stay_search",
                "stay_rooms",
                "events",
                "tours",
                "usp_bar",
                "categories",
                "products",
                "promotions",
                "before_after",
                "gallery",
                "process",
                "testimonials",
                "reviews",
                "trust",
            ),
            # заявка, блог, вопросы и призыв — как решил владелец, но до контактов
            "sections_order": (
                "hero",
                "services",
                "team",
                "about",
                "anfrage",
                "blog",
                "faq",
                "cta",
                "contact",
            ),
        },
    },
    {
        # FB-34.50, дизайн E «Auszeit» салона: сначала время, потом процедура.
        "key": "salon_auszeit",
        "label": _("Auszeit"),
        "description_de": _("Der Gast sagt, wie viel Zeit er hat, und sieht, was hineinpasst."),
        "recommended_for": ("friseur",),
        "look": "salon_auszeit",
        "layout": "salon_auszeit",
        "composition": "salon_auszeit",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "nav_cta": True,
            "hero_widget": "none",
            # прайс строками — и на странице услуг (FB-34.50.2)
            "service_index_layout": {"preset": "preisliste"},
            "sections_on": ("hero", "services", "about", "team", "contact"),
            "sections_off": (
                "archetypes",
                "finder",
                "stay_search",
                "stay_rooms",
                "events",
                "tours",
                "usp_bar",
                "categories",
                "products",
                "promotions",
                "before_after",
                "gallery",
                "process",
                "testimonials",
                "reviews",
                "trust",
            ),
            # заявка, блог, вопросы и призыв — как решил владелец, но до контактов
            "sections_order": (
                "hero",
                "services",
                "about",
                "team",
                "anfrage",
                "blog",
                "faq",
                "cta",
                "contact",
            ),
        },
    },
    {
        # FB-34, дизайн G «Hofladen» (владелец, 2026-12-23): вес и количество на карточке, своё — крупно.
        "key": "hofladen",
        "label": _("Hofladen"),
        "description_de": _(
            "Für Gemüse, Obst und Selbstgemachtes: helle Farben, Gewicht und Menge auf der Karte."
        ),
        "recommended_for": ("grocery", "online_shop", "retail"),
        "look": "hofladen",
        "composition": "hofladen",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "hero_widget": "none",
            "media_shape": "square",
            "card_style": "katalog",
            "catalog_layout": {"cols": 5},
            "sections_on": ("hero", "products", "contact"),
            "sections_off": (
                "archetypes",
                "categories",
                "team",
                "gallery",
                "before_after",
                "testimonials",
                "trust",
                "usp_bar",
                "process",
            ),
            "sections_order": ("hero", "products", "promotions", "reviews", "contact"),
            "section_layouts": {"products": {"cols": 5, "rows": 2}},
            "page_presets": {"cart": "vertrauen"},
        },
    },
    {
        # FB-34, дизайн E «Berater» (владелец, 2026-12-23): первый экран — вопрос, товары строками.
        "key": "berater",
        "label": _("Berater"),
        "description_de": _(
            "Für Kaffee, Tee und alles, was man erklären muss: Fragen führen zum passenden Produkt."
        ),
        "recommended_for": ("online_shop", "retail", "grocery"),
        "look": "berater",
        "composition": "berater",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "hero_widget": "none",
            "media_shape": "square",
            "card_style": "katalog",
            "catalog_layout": {"cols": 1},
            "sections_on": ("hero", "products", "process", "contact"),
            "sections_off": (
                "archetypes",
                "categories",
                "team",
                "gallery",
                "before_after",
                "testimonials",
                "trust",
                "usp_bar",
            ),
            "sections_order": ("hero", "products", "promotions", "process", "reviews", "contact"),
            "section_layouts": {"products": {"cols": 1, "rows": 4}},
            "page_presets": {"cart": "vertrauen"},
        },
    },
]


def _delivery_theme(key: str) -> dict:
    """FB-34.60.8: сборка темы на устройстве «Lieferung» — оси те же, своя только тема."""
    base = next(b for b in BUNDLES if b["key"] == "lieferung")
    fam = next(f for f in LOOK_FAMILIES if f["key"] == key)
    named = {name: fam[name] for name in ("label", "description_de")}
    return {**base, **named, "key": key, "look": key, "config": copy.deepcopy(base["config"])}


BUNDLES += [_delivery_theme(key) for key in ("burger", "sushi", "falafel")]


def _works_bundle() -> dict:
    """FB-34.50.13: дизайн C «Arbeiten» салона — оси «Auszeit», первым блоком стоят работы."""
    base = next(b for b in BUNDLES if b["key"] == "salon_auszeit")
    key = "salon_arbeiten"
    return {
        **base,
        "key": key,
        "label": _("Arbeiten"),
        "description_de": _("Der Gast zeigt auf ein Bild und sieht Leistung, Dauer und Preis."),
        "look": key,
        "layout": key,
        "composition": key,
        "config": copy.deepcopy(base["config"]),
    }


BUNDLES.append(_works_bundle())

BUNDLES += [
    {
        "key": "werk_foto",
        "label": _("Foto genügt"),
        "description_de": _(
            "Für Handwerk: Der Kunde schickt ein Foto und beantwortet ein paar Fragen. "
            "Flieder, Violett, Sonnengelb."
        ),
        "recommended_for": ("handwerker", "werkstatt"),
        "look": "werk_foto",
        "layout": "werk_foto",
        "composition": "werk_foto",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "hero_widget": "none",
            "sections_on": ("hero", "services", "process", "team", "contact"),
            "sections_off": (
                "archetypes",
                "usp_bar",
                "categories",
                "products",
                "gallery",
                "before_after",
                "trust",
            ),
            "sections_order": ("hero", "services", "process", "team", "reviews", "contact"),
        },
    },
]

BUNDLES += [
    {
        # FB-34.30, дизайн пекарни B «Backplan»: у каждого хлеба свои дни, главное — в какой прийти.
        "key": "backplan",
        "label": _("Backplan"),
        "description_de": _("Brot und Tag auf einen Blick: Mehlweiß, Mohnrot und Roggengrün."),
        "recommended_for": ("bakery",),
        "look": "backplan",
        "layout": "backplan",
        "composition": "backplan",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "hero_widget": "none",
            # «Morgen aus dem Ofen» — три плитки в ряд
            "section_layouts": {"products": {"preset": "cols3"}},
            # неделя живёт в приветственном экране, «Morgen aus dem Ofen» — в секции «Produkte»
            "sections_on": ("hero", "products", "contact"),
            "sections_off": (
                "archetypes",
                "categories",
                "team",
                "gallery",
                "before_after",
                "testimonials",
                "trust",
                "usp_bar",
            ),
            "sections_order": (
                "hero",
                "products",
                "promotions",
                "process",
                "reviews",
                "contact",
            ),
        },
    },
    {
        # FB-34.40, дизайн кондитерской C: размер выбирают числом гостей, до торта.
        "key": "vitrine",
        "label": _("Tortenvitrine"),
        "description_de": _("Erst die Gäste, dann die Torte: Pistazie, Rosé und Himbeerrot."),
        "recommended_for": ("bakery",),
        "look": "vitrine",
        "layout": "vitrine",
        "composition": "vitrine",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "hero_widget": "none",
            "section_layouts": {"products": {"preset": "cols4"}},
            "sections_on": ("hero", "products", "process", "contact"),
            "sections_off": (
                "archetypes",
                "categories",
                "team",
                "gallery",
                "before_after",
                "testimonials",
                "trust",
                "usp_bar",
            ),
            "sections_order": (
                "hero",
                "products",
                "promotions",
                "process",
                "reviews",
                "contact",
            ),
        },
    },
]

BUNDLES += [
    {
        # FB-34.46.1, дизайн кафе D: бронь стола, за которым у каждого уже своя тарелка.
        "key": "fruehstueck",
        "label": _("Frühstückstisch"),
        "description_de": _("Der Gast deckt den Tisch: Himmelblau, Weiß und Orange."),
        "recommended_for": ("cafe",),
        "look": "fruehstueck",
        "layout": "fruehstueck",
        "composition": "fruehstueck",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "hero_widget": "none",
            "section_layouts": {"products": {"preset": "cols4"}},
            "sections_on": ("hero", "products", "contact"),
            "sections_off": (
                "archetypes",
                "categories",
                "team",
                "gallery",
                "before_after",
                "testimonials",
                "trust",
                "usp_bar",
            ),
            "sections_order": (
                "hero",
                "products",
                "promotions",
                "process",
                "reviews",
                "contact",
            ),
        },
    },
]

BUNDLES += [
    {
        # FB-34.47.1, дизайн кафе E: гость выбирает место, а не товар.
        "key": "wohnzimmer",
        "label": _("Wohnzimmer"),
        "description_de": _("Der Gast sucht sich eine Ecke aus: Leinen, Weiß und Olive."),
        "recommended_for": ("cafe",),
        "look": "wohnzimmer",
        "layout": "wohnzimmer",
        "composition": "wohnzimmer",
        "config": {
            "hero_style": "split",
            "nav_style": "panel",
            "hero_widget": "none",
            "section_layouts": {"products": {"preset": "cols4"}},
            # карта — одним листом, как печатная: та же настройка, что у «Speisekarte»
            "catalog_layout": {"preset": "preisliste"},
            "sections_on": ("hero", "products", "about", "contact"),
            "sections_off": (
                "archetypes",
                "categories",
                "team",
                "gallery",
                "before_after",
                "testimonials",
                "trust",
                "usp_bar",
            ),
            "sections_order": (
                "hero",
                "products",
                "promotions",
                "about",
                "process",
                "reviews",
                "contact",
            ),
        },
    },
]

_BUNDLE_BY_KEY = {b["key"]: b for b in BUNDLES}


def get_bundle(key):
    """DL-3: сборка по ключу (None — неизвестный) — для stateless-превью."""
    return _BUNDLE_BY_KEY.get(key)


def design_of(bundle: dict, look: str | None = None) -> dict:
    """FB-34.20: ключ `design` выбранной сборки — единственное место, где рождается `layout`:
    сборка без него прежнее устройство снимает. `look` — действующая тема, если она не из сборки
    (предпросмотр `?look=&bundle=`, демо-кит); "" — темы нет."""
    look = bundle["look"] if look is None else look
    design = {"look": look, "bundle": bundle["key"], "layout": bundle.get("layout", "")}
    return {k: v for k, v in design.items() if v}


def apply_preview_bundle(cfg, key):
    """DL-3: оси сборки НА КОПИИ конфига (stateless-превью ?preview=1&bundle=).

    Ряды секций делят ссылки с нормализованным конфигом — копируем ДО мутации
    (_apply_bundle_axes правит row'ы на месте). Неизвестный ключ → cfg как есть."""
    bundle = _BUNDLE_BY_KEY.get(key)
    if bundle is None:
        return cfg
    cfg = dict(cfg)
    cfg["sections"] = [dict(r) for r in cfg["sections"]]
    # ревью 26e (HIGH, проверочный MEDIUM): `realign_block_overlays` правит оверлей на месте — и при
    # сортировке секций, и в `apply_page_preset`; превью на GET отвязывает `i18n` целиком, иначе
    # переписались бы переводы тенанта/сессии
    if isinstance(cfg.get("i18n"), dict):
        cfg["i18n"] = copy.deepcopy(cfg["i18n"])
    _drop_layout_axis(cfg, cfg)
    _apply_bundle_axes(cfg, bundle["config"])
    cfg["design"] = design_of(bundle, look=(cfg.get("design") or {}).get("look", ""))
    # FB-33 M2c-3/M2c-4: превью = применение — плитки сборки блоком под баннером
    return siteconfig.normalize(_bundle_tiles(cfg, bundle["config"]))


#: Sections that sell something, and the module that fills them. A bundle whose
#: selling sections all belong to switched-off modules builds an EMPTY home page.
_SELLING_SECTIONS = {
    "promotions": "promotions",
    "products": "catalog",
    "services": "booking",
    "stay_rooms": "stays",
    "stay_search": "stays",
    "events": "events",
    "tours": "events",
    "anfrage": "jobs",
}


def bundle_works_for(bundle: dict, tenant) -> bool:
    """Audit 2026-11-01: a bundle is offered only when at least one of its selling
    sections is live here. A fresh shop (promotions off) was offered the deal bundles
    first; the wizard applied «Prospekt» and the home showed no product at all."""
    selling = [s for s in bundle["config"].get("sections_on", ()) if s in _SELLING_SECTIONS]
    if not selling:
        return True
    try:
        return any(tenant.is_module_active(_SELLING_SECTIONS[s]) for s in selling)
    except Exception:  # noqa: BLE001 — a broken gate must not hide every template
        return True


def bundles_for(business_type, tenant=None) -> list[dict]:
    """Сборки для архетипа: рекомендованные + универсальные (пустой
    recommended_for = всем). DS-8: у каждого архетипа своя вариация «Fokus» —
    показывать ЧУЖИЕ было бы шумом (пять одинаковых карточек «Fokus»).
    С `tenant` — только сборки, чья главная у ЭТОГО бизнеса не выйдет пустой."""
    rec = [b for b in BUNDLES if business_type in b["recommended_for"]]
    universal = [b for b in BUNDLES if not b["recommended_for"]]
    out = rec + [b for b in universal if b not in rec]
    if tenant is not None:
        out = [b for b in out if bundle_works_for(b, tenant)]
    return out


def apply_bundle_config(config: dict, key: str) -> bool:
    """DS-9: применить ОСИ сборки к готовому конфигу (без Look и без записи в БД).

    Выделено из `apply_bundle`, чтобы демо-киты собирали ту же композицию, что
    получает владелец кнопкой «Startpaket» — один источник правды вместо
    девяти копий полей в китах. Мутирует `config` на месте."""
    bundle = _BUNDLE_BY_KEY.get(key)
    if bundle is None:
        return False
    _apply_bundle_axes(config, bundle["config"])
    return True


# FB-27 «Design» (решение владельца 2026-11-13): без «Startseite neu aufbauen» готовый
# дизайн меняет только ВИД. Это оси сборки, которые красят, но не переставляют: состав,
# порядок и включённость секций, наборы блоков страниц, виджет первого экрана, шапка и
# группировка страницы акций остаются владельцу.
_BUNDLE_SKIN_AXES = frozenset(
    {
        "hero_style",
        "catalog_layout",
        "service_index_layout",
        "media_shape",
        "card_style",
        "promo_card",
        "section_styles",
        "section_layouts",
    }
)


def apply_bundle(tenant, key, *, rebuild_home: bool = True) -> bool:
    """DS-3c: применить сборку — кожа Look'а (полная копия конфига, W6-инвариант)
    + таргетные оси поверх. Идемпотентно (двойной normalize); False — неизвестный
    ключ. Секция anfrage включается, но её рендер остаётся за гейтом модуля jobs
    (fail-closed в партиале) — сборка безопасна любому архетипу."""
    bundle = _BUNDLE_BY_KEY.get(key)
    if bundle is None:
        return False
    _write(
        tenant,
        lambda row: _bundle_config(row.site_config, row, bundle, rebuild_home=rebuild_home),
    )
    return True


def _bundle_config(raw, tenant, bundle: dict, *, rebuild_home: bool) -> tuple[dict, str]:
    """(конфиг `raw` после сборки, акцент) — чистый расчёт, без записи."""
    # Сборка = композиция целиком: оси, которых она не объявляет, обязаны
    # сброситься к семейству (иначе переключение сборок «накапливало» бы прежние).
    was = siteconfig.normalize(raw)
    kept_nav = (was.get("nav") or {}).get("style")
    kept_top = ((was.get("menus") or {}).get("top") or {}).get("style")
    config, accent = _look_config(raw, tenant, get_look_family(bundle["look"]), keep_owner_sd=False)
    over = bundle["config"]
    if not rebuild_home:
        # набор первого экрана — блок раскладки (FB-33 M2c-4): кожа его не трогает
        over = {k: v for k, v in over.items() if k in _BUNDLE_SKIN_AXES}
        # шапка — тоже раскладка («Menü und Fußzeile bleiben»): кожа её не переставляет
        nav = dict(config.get("nav") or {})
        if kept_nav:
            nav["style"] = kept_nav
        else:
            nav.pop("style", None)
        config["nav"] = nav
        menus = config.get("menus")
        if isinstance(menus, dict) and isinstance(menus.get("top"), dict):
            top = dict(menus["top"])
            if kept_top:
                top["style"] = kept_top
            else:
                top.pop("style", None)
            config["menus"] = {**menus, "top": top}
    _drop_layout_axis(config, was)
    _apply_bundle_axes(config, over)
    # DL-8a: запомнить выбранную сборку (бейдж «Aktiv» страницы Design).
    config["design"] = design_of(bundle)
    if rebuild_home:  # без перестройки главной — только вид, блоки раскладки на месте
        # сборка = композиция целиком: её набор плиток — блоком после баннера; «none» или
        # без оси — автоблоки прежней сборки снимаются
        config = _bundle_tiles(config, bundle["config"])
    return siteconfig.normalize(config), accent


def _drop_layout_axis(config: dict, was: dict) -> None:
    """Вид списка услуг, который принёс прежний дизайн с устройством, уходит вместе с ним: у
    остальных сборок этой оси нет, и сайт иначе остался бы с прайсом вместо карточек."""
    key = layout_of(was)
    brought = next((b["config"] for b in BUNDLES if key and b.get("layout") == key), {})
    axis = brought.get("service_index_layout")
    now = config.get("service_index_layout")
    if axis and isinstance(now, dict) and now.get("preset") == axis["preset"]:
        config.pop("service_index_layout")


def _apply_bundle_axes(config: dict, over: dict) -> None:
    """Оси сборки поверх конфига (общее тело apply_bundle/apply_bundle_config)."""
    if over.get("hero_style"):
        config["hero_style"] = over["hero_style"]
    if over.get("nav_cta"):
        nav = dict(config.get("nav") or {})
        nav["cta"] = True
        config["nav"] = nav
    if over.get("catalog_layout"):
        config["catalog_layout"] = dict(over["catalog_layout"])
    if over.get("service_index_layout"):
        config["service_index_layout"] = dict(over["service_index_layout"])
    # DL-10b: форма кадра (круглые/широкие фото) — часть композиции шаблона.
    if over.get("media_shape"):
        sd = dict(config.get("site_defaults") or {})
        sd["media_shape"] = over["media_shape"]
        config["site_defaults"] = sd
    # DS-9: форма карточек (мода — фото во всю плитку).
    if over.get("card_style"):
        sd = dict(config.get("site_defaults") or {})
        sd["card_style"] = over["card_style"]
        config["site_defaults"] = sd
    # DL-16.4: форма карточки акции ("preis" у дил-сборок; "" = снять).
    if "promo_card" in over:
        sd = dict(config.get("site_defaults") or {})
        sd["promo_card"] = over["promo_card"]
        config["site_defaults"] = sd
    # DS-8/9: виджет первого экрана — часть композиции. FB-33 M2c-4: в конфиг ось не
    # пишется — блок ставит `_bundle_tiles` (сборка, превью), у демо-кита —
    # `demo_kits._kit_quick_links` (старшинство патча кита над осью сборки).
    # DS-9: шапка одной строкой — и легаси-ключ nav, и дерево меню S7 (шапку
    # рисует menus.top.style; без него Fokus оставался бы двухэтажным).
    if over.get("nav_style"):
        nav = dict(config.get("nav") or {})
        nav["style"] = over["nav_style"]
        config["nav"] = nav
        menus = config.get("menus")
        if isinstance(menus, dict) and isinstance(menus.get("top"), dict):
            top = dict(menus["top"])
            top["style"] = over["nav_style"]
            config["menus"] = {**menus, "top": top}
    styles = over.get("section_styles", {})
    # DL-11: раскладка секции (колонки) — часть композиции: ряды плиток у сборки
    # полные по построению (6 категорий × 3 колонки), не только по CSS-обрезке.
    layouts = over.get("section_layouts", {})
    on = set(over.get("sections_on", ()))
    off = set(over.get("sections_off", ())) - on
    for row in config["sections"]:
        if row["key"] in styles:
            row["style"] = styles[row["key"]]
        if row["key"] in layouts:
            # Нормализованный ряд несёт материализованные cols/mobile/tablet — при
            # смене пресета они перебили бы его (стенд: превью frisch осталось 4-кол.).
            keep = {
                k: v
                for k, v in (row.get("layout") or {}).items()
                if k not in ("preset", "cols", "mobile", "tablet")
            }
            row["layout"] = {**keep, **layouts[row["key"]]}
        if row["key"] in on:
            row["enabled"] = True
        elif row["key"] in off:
            row["enabled"] = False
    # DL-9a: ПОРЯДОК блоков главной — часть шаблона (до этой оси порядок задавал
    # только шаблон архетипа, и сборки отличались лишь «кожей»). Сортировка
    # стабильная: ключи вне списка сохраняют относительный порядок и уходят в
    # конец, поэтому чужие секции конфига не теряются и не перемешиваются.
    order = over.get("sections_order")
    if order:
        rank = {key: i for i, key in enumerate(order)}
        # FB-33 26e (24B-2): сортировка КОПИЕЙ и выравнивание переводов C-блоков ДО замены
        # списка (контракт `realign_block_overlays`) — иначе оверлей, позиционный, садится на чужие
        ordered = sorted(config["sections"], key=lambda row: rank.get(row["key"], len(rank)))
        siteconfig.realign_block_overlays(config, new_sections=ordered)
        config["sections"] = ordered
    # DL-3: страничные пресеты ST-2 — сборка красит и «О нас»/корзину, не только
    # главную. apply_page_preset идемпотентен и хранит блоки владельца.
    for host, preset_id in (over.get("page_presets") or {}).items():
        page_presets.apply_page_preset(config, host, preset_id)


def apply_look(tenant, family_key) -> bool:
    """ST-1: применить Look (семейство × архетипный акцент × секции шаблона
    архетипа). False — неизвестное семейство или тема не под устройство сайта (`look_fits`).
    Идемпотентно (двойной normalize); чужие ключи конфига целы (_applied — полная копия)."""
    family = get_look_family(family_key)
    applied = False

    def compute(row):  # устройство — по свежей строке: соседняя вкладка могла его сменить
        nonlocal applied
        applied = look_fits(family, layout_of(siteconfig.normalize(row.site_config)))
        return _look_config(row.site_config, row, family) if applied else None

    if family is not None:
        _write(tenant, compute)
    return applied


def theme_free_axes(config: dict) -> dict:
    """Что тема не меняет, пока у сайта есть устройство страниц: шапка и баннер."""
    return {key: config[key] for key in ("nav", "hero_style")}


def _look_config(raw, tenant, family: dict, *, keep_owner_sd=True) -> tuple[dict, str]:
    """(конфиг `raw` после Look'а, акцент) — чистый расчёт; у `tenant` берётся только тип бизнеса."""
    business_type = getattr(tenant, "business_type", "") or "retail"
    template = templates_for(business_type)[0]  # рекомендованный архетипу первым
    config = _applied(
        raw,
        template,
        family=family,
        keep_owner_sd=keep_owner_sd,
        skin_only=True,  # STU-12g: Look — кожа; композицию главной не трогаем
    )
    # DL-8a: запомнить выбранную кожу (бейдж «Aktiv» страницы Design +
    # data-sf-look витрины). Прежний bundle-ключ сохраняется: Look меняет
    # только оптику, композиция сборки остаётся.
    if keep_owner_sd and layout_of(config):
        # FB-34.20: под устройством тема меняет цвет и шрифт; шапка и баннер — часть устройства
        config.update(theme_free_axes(siteconfig.normalize(raw)))
    config["design"] = {**(config.get("design") or {}), "look": family["key"]}
    return siteconfig.normalize(config), look_accent(business_type, family["key"])
