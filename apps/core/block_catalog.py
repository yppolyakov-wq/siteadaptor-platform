"""FB-33 M2a: каталог блоков — какие блоки одна СЕМЬЯ и как они выглядят в библиотеке.

План — `docs/fb33-editor-model-2026-11-19.md` §«План M2» и вердикт architect. Каталог —
реестр ЧЛЕНСТВА, а не третий список блоков:

* семья → её члены (хранимые ключи) и где каждый живёт: фикс-секция главной
  (`siteconfig.SECTIONS`), повторяемый C-блок (`REPEATABLE_BLOCKS`) или ссылочный блок
  страниц (`PAGE_REF_BLOCKS`). Подписи членов — из тех же реестров (`CBLOCK_LABELS`,
  `SECTIONS`), у семьи своя только подпись семьи;
* библиотека C-/ссылочных блоков — иконка, подсказка, группа меню «+ Block» и показ в
  Студии. Раньше это были два литерала: `block_types` во вьюхе Студии и `_ADD_GROUPS`
  в `site_schema` (замок `test_fb33_m2a_block_catalog`).

Сведение семей — только в представлении: сохранение пишет прежний ключ выбранного вида,
рендер сайтов не меняется, данные не переносятся (решение владельца по K2).
Модуль не импортирует `siteconfig` на уровне модуля (тот импортирует `apps.core`).
"""

from __future__ import annotations

from typing import NamedTuple

from django.utils.translation import gettext_lazy as _

SECTION = "section"  # фикс-секция главной
CBLOCK = "cblock"  # повторяемый блок любой страницы
REF = "ref"  # ссылочный блок страниц (контент общий с главной)


# Подписи семей, `family_of`, `can_switch` и `VIEW_SWITCHES` — для библиотеки и окна блока
# (M2e/M3); в M2a их держат замки.


class Family(NamedTuple):
    key: str
    label: object
    members: tuple[tuple[str, str], ...]  # (хранимый ключ, где живёт)


FAMILIES: tuple[Family, ...] = (
    Family("banner", _("Banner"), (("hero", SECTION), ("banner", CBLOCK))),
    Family("quick_links", _("Schnellzugriff"), (("quick_links", CBLOCK),)),
    Family("site_search", _("Suche"), (("site_search", CBLOCK),)),  # FB-33 M5a
    Family("trust_bar", _("Trust bar"), (("usp_bar", SECTION),)),
    Family("finder", _("Finder"), (("finder", SECTION),)),
    Family("stay_search", _("Booking search (stays)"), (("stay_search", SECTION),)),
    Family(
        "list",
        _("Liste"),
        (
            ("list", CBLOCK),
            ("promotions", SECTION),
            ("products", SECTION),
            ("categories", SECTION),
            ("services", SECTION),
            ("stay_rooms", SECTION),
            ("events", SECTION),
            ("tours", SECTION),
            ("blog", SECTION),
        ),
    ),
    Family("promo", _("Promotion"), (("promo", CBLOCK),)),
    Family("archetypes", _("Our offerings"), (("archetypes", SECTION),)),
    Family(
        "text",
        _("Text"),
        (("text", CBLOCK), ("image_text", CBLOCK), ("textpage", CBLOCK), ("about", SECTION)),
    ),
    Family("image", _("Image"), (("image", CBLOCK),)),
    Family("cta", _("Call to action"), (("cta", SECTION), ("button", CBLOCK))),
    Family("process", _("How it works"), (("process", SECTION),)),
    Family("team", _("Team"), (("team", SECTION), ("team_ref", REF))),
    Family(
        "reviews",
        _("Customer reviews"),
        (("reviews", SECTION), ("testimonials", SECTION), ("testimonials_ref", REF)),
    ),
    Family("trust", _("Trust & credentials"), (("trust", SECTION),)),
    Family("faq", _("FAQ"), (("faq", SECTION), ("faq_ref", REF))),
    Family("gallery", _("Photo gallery"), (("gallery", SECTION), ("gallery_ref", REF))),
    Family("before_after", _("Before & after"), (("before_after", SECTION),)),
    Family("stats", _("Numbers"), (("stats", CBLOCK),)),
    Family("newsletter", _("Newsletter"), (("newsletter", CBLOCK),)),
    Family("spacer", _("Spacer"), (("spacer", CBLOCK),)),
    Family(
        "contact",
        _("Kontakt & Öffnungszeiten"),
        (("contact", SECTION), ("contact_card", CBLOCK), ("visitenkarte", CBLOCK)),
    ),
    Family("anfrage", _("Anfrage-Formular"), (("anfrage", SECTION), ("anfrage_ref", REF))),
    Family("message", _("Kontaktformular"), (("message_ref", REF),)),
    Family("week_plan", _("Wochenplan"), (("week_plan", CBLOCK),)),  # FB-34.13
    Family("rueckruf", _("Rückruf"), (("rueckruf", CBLOCK),)),  # FB-33 стопка 21 (21c2)
    # FB-33 стопка 21 (21d2): полосы страницы акций — у каждой своя семья из одного члена
    Family("promo_featured", _("Empfohlen"), (("promo_featured", CBLOCK),)),
    Family("promo_ending", _("Endet bald"), (("promo_ending", CBLOCK),)),
    Family("promo_upcoming", _("Demnächst"), (("promo_upcoming", CBLOCK),)),
)

#: Смена вида внутри семьи без потерь данных (поля у членов общие). Фикс-секция ↔
#: C-блок сюда не входит: это копирование, а не смена вида (замок).
VIEW_SWITCHES: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"text", "image_text"}),
        # FB-33 M3-3d (решение владельца, п. 3 плана M3): «Von einer Seite ↔ Eigener Text» —
        # оба источника помнятся (`INACTIVE_FIELDS`), на сайте — только активный
        frozenset({"text", "textpage"}),
        frozenset({"image_text", "textpage"}),
        # FB-33 стопка 21 (21b, Л16): «Karte» ↔ «Visitenkarte» — общее поле только вид карточки
        # (`INACTIVE_FIELDS`: «Visitenkarte» его помнит, на сайте он ей не нужен)
        frozenset({"contact_card", "visitenkarte"}),
    }
)

#: Пары, где смена вида меняет ИСТОЧНИК текста (свой ↔ со страницы): окно показывает
#: плашку «Beide Fassungen bleiben gespeichert» (M0-9).
_SOURCE_SWITCHES: frozenset[frozenset[str]] = frozenset(
    {frozenset({"text", "textpage"}), frozenset({"image_text", "textpage"})}
)

#: FB-33 M3-3d: ОДИН список — поля другого вида пары, которые блок хранит неактивными
#: (как фото «Nur Text», M2e). Чистильщик (`siteconfig._clean_cblock_data` — значения
#: проверяет тот же код, что у своего вида), «Speichern» Студии (`merge_structure`) и
#: читатели (`active_data`: рендер, сводка строки) берут его отсюда.
INACTIVE_FIELDS: dict[str, tuple[str, ...]] = {
    # фото «Foto + Text» (M2e) и выбранная страница «Von einer Seite»
    "text": ("url", "side", "rounded", "page", "mode"),
    "image_text": ("page", "mode"),
    # свой текст «Eigener Text» / «Foto + Text»: тексты, стиль текста, фото
    "textpage": ("title", "body", "align", "size", "color", "url", "side", "rounded"),
    # FB-33 стопка 21 (21b): «Visitenkarte» не рисует вид «Karte» — помнит его для обратной смены
    "visitenkarte": ("style",),
}


class LibraryEntry(NamedTuple):
    key: str
    icon: str
    hint: object
    group: str  # группа меню «+ Block» (`ADD_GROUPS`)
    studio: bool = True  # есть в библиотеке Студии
    page_only: bool = False  # только на страницах (ссылочные блоки — не на главной)
    view: object = ""  # FB-33 M2e: подпись вида в семье («Foto + Text»); пусто — без вида


#: Группы меню «+ Block» (FB-27 R6, решение владельца): ключ → подпись.
ADD_GROUPS: tuple[tuple[str, object], ...] = (
    ("inhalt", _("Inhalt")),
    ("listen", _("Listen & Aktionen")),
    ("quellen", _("Von anderen Stellen")),
    ("formulare", _("Formulare")),
)

#: Библиотека C- и ссылочных блоков — в порядке карточек Студии.
LIBRARY: tuple[LibraryEntry, ...] = (
    LibraryEntry("text", "📝", _("Heading + paragraph"), "inhalt", view=_("Nur Text")),
    LibraryEntry("image", "🖼️", _("Photo with caption"), "inhalt"),
    LibraryEntry("image_text", "🏞️", _("Photo beside text"), "inhalt", view=_("Foto + Text")),
    LibraryEntry("button", "🔘", _("Link button"), "inhalt", view=_("Nur Button")),
    LibraryEntry("spacer", "↕️", _("Vertical spacing"), "inhalt"),
    LibraryEntry("promo", "🏷️", _("Live promotion"), "listen"),  # UE1
    # LB-1 (вырос из PT-6 «Aktionen eines Typs»)
    LibraryEntry(
        "list",
        "🗂️",
        _("Aktionen oder Produkte — Auswahl und Ansicht wählen Sie selbst"),
        "listen",
    ),
    LibraryEntry("stats", "🔢", _("2–4 key figures with captions"), "inhalt"),  # GK-4
    LibraryEntry(
        "banner", "🏞️", _("Bild mit Text und Link — auf jeder Seite, mit Zeitraum"), "inhalt"
    ),  # FB-22b
    LibraryEntry("newsletter", "📧", _("Signup form with double opt-in"), "listen"),  # GK-8
    # UC2-3(b): ссылочные секции-справочники — ТОЛЬКО на страницах (контент общий с главной)
    LibraryEntry(
        "faq_ref",
        "❓",
        _("Der FAQ-Block der Startseite — auch auf dieser Seite"),
        "quellen",
        page_only=True,
    ),
    LibraryEntry(
        "team_ref",
        "👥",
        _("Der Team-Block der Startseite — auch auf dieser Seite"),
        "quellen",
        page_only=True,
    ),
    LibraryEntry(
        "gallery_ref",
        "🖼️",
        _("Die Galerie der Startseite — auch auf dieser Seite"),
        "quellen",
        page_only=True,
    ),
    LibraryEntry(
        "testimonials_ref",
        "💬",
        _("Kundenstimmen der Startseite — auch auf dieser Seite"),
        "quellen",
        page_only=True,
        view=_("Von der Startseite"),
    ),
    # AF-2b: встраиваемые формы — на страницах; рендер гейтится модулем
    LibraryEntry(
        "anfrage_ref",
        "📝",
        _("Angebot-Anfrage direkt auf dieser Seite (Modul Aufträge)"),
        "formulare",
        page_only=True,
    ),
    LibraryEntry(
        "message_ref",
        "✉️",
        _("Frage-stellen-Formular direkt auf dieser Seite (Modul Nachrichten)"),
        "formulare",
        page_only=True,
    ),
    # FB-33 стопка 21 (21c2, P2-5): форма «перезвоните мне» — на страницах (не на главной:
    # `siteconfig.banned_blocks`); предлагается и рисуется только при модуле заявок
    LibraryEntry(
        "rueckruf",
        "☎",
        _("Rückruf-Formular direkt auf dieser Seite (Modul Aufträge)"),
        "formulare",
        studio=False,
        page_only=True,
    ),
    # FB-27 R6: только в «+ Block» Seitenaufbau (Студия правит лишь содержимое)
    LibraryEntry("textpage", "📄", "", "quellen", studio=False, view=_("Von einer Seite")),
    LibraryEntry("contact_card", "📍", "", "quellen", studio=False, view=_("Karte")),
    # FB-33 стопка 21 (21b, P2-5): та же карточка «So finden Sie uns», что рядом с формой заявки
    LibraryEntry("visitenkarte", "🪪", "", "quellen", studio=False, view=_("Visitenkarte")),
    # FB-33 M2c: ставится в «Seitenaufbau» (Студия правит только содержимое)
    LibraryEntry(
        "quick_links",
        "🧭",
        _("Kacheln mit den wichtigsten Wegen — Termin, Anruf, Anfahrt"),
        "inhalt",
        studio=False,
    ),
    # FB-33 стопка 21 (21d2): полосы страницы акций блоками на других страницах (на самой
    # странице акций они — её строки: `siteconfig.banned_blocks`); модуль акций выключен — пусто
    LibraryEntry("promo_featured", "⭐", "", "listen", studio=False),
    LibraryEntry("promo_ending", "⏳", "", "listen", studio=False),
    LibraryEntry("promo_upcoming", "🗓", "", "listen", studio=False),
    # FB-34.13: «что печём по дням»; предлагается, когда у товаров есть свои дни недели
    # (`site_schema._module_off_blocks`)
    LibraryEntry(
        "week_plan",
        "📅",
        _("Welches Produkt es an welchem Wochentag gibt"),
        "listen",
        studio=False,
    ),
    # FB-33 M5a: поле поиска — блок страницы 404 (где он есть — `siteconfig.banned_blocks`)
    LibraryEntry("site_search", "🔎", "", "inhalt", studio=False),
)

_BY_KEY = {entry.key: entry for entry in LIBRARY}
_FAMILY_OF = {key: fam for fam in FAMILIES for key, _where in fam.members}


def family_of(key: str) -> Family | None:
    """Семья хранимого ключа блока (None — ключ не из каталога)."""
    return _FAMILY_OF.get(key)


def family_blocks(family_key: str) -> frozenset:
    """Ключи повторяемых блоков семьи (`CBLOCK`-участники) — «стоит ли на странице блок этой
    семьи» в любом её виде (ревью 21b: «Über uns» и смена «Karte» → «Visitenkarte»)."""
    return frozenset(
        k
        for fam in FAMILIES
        if fam.key == family_key
        for k, where in fam.members
        if where == CBLOCK
    )


def library_entry(key: str) -> LibraryEntry | None:
    return _BY_KEY.get(key)


def can_switch(old: str, new: str) -> bool:
    """Можно ли сменить вид блока `old` на `new` без потери данных."""
    return old == new or frozenset({old, new}) in VIEW_SWITCHES


def switch_keeps_both(from_key: str, to_key: str) -> bool:
    """FB-33 M3-3d: смена вида меняет источник текста, а прежний помнится — для плашки
    «Beide Fassungen bleiben gespeichert — umschalten verliert nichts.» (M0-9)."""
    return frozenset({from_key, to_key}) in _SOURCE_SWITCHES


def inactive_fields(key: str) -> tuple[str, ...]:
    """Поля, которые блок `key` хранит за другой вид своей пары (`INACTIVE_FIELDS`)."""
    return INACTIVE_FIELDS.get(key, ())


def active_data(key: str, data) -> dict:
    """Данные блока без запомненных полей другого вида: что видят сайт, сводка строки и
    любой будущий читатель текста (поиск, SEO, факты ИИ)."""
    if not isinstance(data, dict):
        return {}
    hidden = INACTIVE_FIELDS.get(key)
    if not hidden:
        return data
    return {k: v for k, v in data.items() if k not in hidden}


def studio_block_types() -> list[dict]:
    """Карточки библиотеки блоков Студии (вставка даёт демо-данные `CBLOCK_DEMO_DATA`)."""
    from apps.tenants import siteconfig

    out = []
    for entry in LIBRARY:
        if not entry.studio:
            continue
        card = {
            "value": entry.key,
            "label": siteconfig.CBLOCK_LABELS[entry.key],
            "icon": entry.icon,
            "hint": entry.hint,
        }
        if entry.page_only:
            card["page_only"] = True
        out.append(card)
    return out


def menu_label(key: str) -> str:
    """FB-33 M2e: подпись пункта «+ Block» — «<семья> · <вид>» у семьи из нескольких блоков
    (видно, что «Foto + Text» и «Nur Text» — один блок «Text»), иначе подпись блока."""
    from apps.tenants import siteconfig

    entry = _BY_KEY.get(key)
    fam = family_of(key)
    if entry is not None and entry.view and fam is not None and len(fam.members) > 1:
        return f"{fam.label} · {entry.view}"
    return str(siteconfig.CBLOCK_LABELS.get(key, key))


def bar_labels() -> dict[str, str]:
    """FB-33 24g (решение владельца 4): подписи плашки действий Студии — те же, что в «+ Block»
    (`menu_label`); блок без подписи плашка зовёт «Block», а не техключом (`product_reviews`)."""
    from apps.tenants import siteconfig

    return {key: menu_label(key) for key in siteconfig.CBLOCK_LABELS}


def switch_options(key: str, host: str | None = None) -> list[tuple[str, str]]:
    """Виды, на которые блок можно сменить без потери данных (включая текущий). С `host` —
    без видов, запрещённых на хосте (`siteconfig.banned_blocks`: смена на такой вид молча
    удалила бы блок в normalize, ревью 21b)."""
    fam = family_of(key)
    if fam is None:
        return []
    banned: frozenset = frozenset()
    if host is not None:
        from apps.tenants import siteconfig

        banned = siteconfig.banned_blocks(host)
    out = [
        (k, str(_BY_KEY[k].view or k))
        for k, _where in fam.members
        if k in _BY_KEY and can_switch(key, k) and (k == key or k not in banned)
    ]
    return out if len(out) > 1 else []
