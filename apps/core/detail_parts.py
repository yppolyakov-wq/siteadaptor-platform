"""FB-31 P5: детальная страница — разделы и свои блоки одной схемой
(`docs/fb31-p5-detail-plan-2026-11-16.md`).

Порядок и видимость разделов остаются там, где были (`<module>_detail.order/hidden`, Студия и
«Seitenaufbau» пишут их одним писателем). Строки разделов в `page_blocks[<host>]` (`{"key":
"<раздел>"}` без id) — только ЯКОРЯ: свой блок, стоящий после строки раздела, рисуется сразу
после этого раздела. Блоки после последней строки раздела — хвост на прежнем месте (решение
владельца: «после последнего раздела — как сейчас»). Строк разделов нет — все блоки в хвосте,
страница байт-в-байт прежняя.

Модуль чистый (без БД); исключение — `own_draft` (право на превью черновика своей копии).
"""

from __future__ import annotations

import logging

from apps.core import detail_sections, object_structure

logger = logging.getLogger(__name__)

#: хост блоков детали → модуль реестра разделов (R3a: события и туры — цикл разделов;
#: услуга, товар, номер — следующими срезами)
SECTION_HOSTS = {
    "event_detail": "events",
    "service_detail": "booking",
    # товар и номер: разделы в двух полосах страницы — порядок постоянный (решение владельца)
    "product_detail": "catalog",
    "stay_detail": "stays",
    # FB-32 S4: корзина — один раздел «Passt gut dazu»
    "cart": "cart",
    # FB-33 M2h: один хост на все подтверждения
    "confirmation": "confirmation",
    # FB-32 S6a: «Über uns» (своя страница «Seite» — по префиксу хоста, `PAGE_PREFIX`)
    "info": "info",
    # FB-32 S6b
    "versand": "versand",
    # FB-32 S6c
    "message": "message",
    "anfrage": "anfrage",
    # FB-32 S6d
    "gift": "gift",
    "loyalty": "loyalty",
    # FB-32 S6e
    "blog_post": "blog_post",
    "finder": "finder",
    # FB-32 S6f
    "promo_detail": "promo",
    # FB-32 S6g-1
    "teachers": "teachers",
    "event_calendar": "event_calendar",
    "passes": "passes",
    # FB-32 S6g-2
    "booking_slots": "booking_slots",
    # FB-32 S6g-3
    "combo_detail": "combo",
    # FB-33 стопка 19 M6d1 (решение 5): общий тип «Textseite» своих страниц `seite:<slug>`
    "textseite": "page",
}
#: FB-32 S6a: хосты своих страниц «Seite» (`seite:<slug>`) — модуль разделов «page»
PAGE_PREFIX = "seite:"
#: FB-32 S6a: модули страниц без покупки и с постоянным порядком разделов
#: страницы, где своя «Buchung»-строка не нужна (покупка ваучера — сама строка «form»)
_FORM_PAGES = frozenset(
    {
        "message",
        "anfrage",
        "gift",
        "loyalty",
        "blog_post",
        "finder",
        "teachers",
        "event_calendar",
        "passes",
        "booking_slots",
    }
)
NO_KAUF_MODULES = (
    frozenset({"cart", "info", "page", "versand", "promo", "combo", "confirmation"}) | _FORM_PAGES
)
#: FB-33 стопка 19 M6d1 (решение 14): разделы Kombi и «Textseite» двигаются — и в общей, и в
#: копии; видимость Kombi — прежние ключи (`VISIBILITY_KEYS`), порядок — `<module>_detail.order`
UNPINNED_MODULES = frozenset({"combo", "page"})
FIXED_ORDER_MODULES = frozenset({"info", "versand", "promo", "confirmation"}) | _FORM_PAGES
#: FB-32 S6f: разделы, которые одновременно строки осей (P3): хранят свой вид (`style`), а
#: «поставлено» (`anchors.placed`) по ним не считается — старые `[offer(style), блоки]`
#: рисуются прежней разметкой (все блоки в хвосте)
AXIS_SECTIONS = {"promo_detail": frozenset({"offer"})}
#: FB-32 S6a: видимость раздела — прежний ключ конфига (False = скрыт), а не `<module>_detail`
VISIBILITY_KEYS = {
    "cart": {"upsell": "cart_show_upsell"},
    "info": {"contact": "about_contact"},
    "blog_post": {"more": "blog_show_more"},
    # FB-33 M2g: «Teilen» и визитка — внутри колонки «Angebot», скрываются на месте
    "promo": {
        "share": "promo_show_share",
        "card": "promo_show_card",
        "related": "promo_show_related",
    },
    "combo": {
        "reviews": "combo_show_reviews",
        "examples": "combo_show_examples",
        "cta": "combo_show_cta",
        "related": "combo_show_related",
    },
}
#: FB-33 M2h: видимость раздела, который по умолчанию ВЫКЛЮЧЕН — ключ хранится только как True
#: («Empfehlungen» на подтверждении, решение владельца K3)
VISIBILITY_ON = {"confirmation": {"recommend": "confirm_show_recommend"}}
#: разделы первого экрана (рядом с покупкой): скрыть можно, блоки рядом с ними — перед телом
FIRST_SCREEN = {
    "product_detail": (
        "description",
        "info",
        # FB-33 M2f: колонка рядом с покупкой
        "sizes",
        "trust",
        "anprobe",
        "waitlist",
        "instore",
        "question",
    ),
    "stay_detail": ("description", "amenities"),
}
#: хосты с постоянным порядком разделов: строки разделов только скрываются
FIXED_ORDER = frozenset(FIRST_SCREEN)
#: раздел тела, после которого стоят «средние» блоки (дальше — широкая полоса «Ähnliche»)
BODY_LAST = {"product_detail": "reviews", "stay_detail": "reviews"}
#: FB-33 M2f: блоки между «Ähnliche» и «Zuletzt angesehen» (широкая полоса)
WIDE_LAST = {"product_detail": "related"}
#: FB-33 M2f (LMIV, решение владельца): раздел, который у еды скрыть нельзя
FOOD_LOCKED = {"catalog": frozenset({"info"})}
KAUF_KEY = "kauf"
KAUF_REF = "__kauf"  # строка схемы «Buchung» (не хранится)
#: где страница рисует покупку: у услуги — в первом экране, над разделами; у события — после
KAUF_FIRST = frozenset({"service_detail", "product_detail", "stay_detail"})
#: FB-32 S4: страницы с разделами, но без покупки (строки «Buchung» в схеме нет)


#: FB-31 P5 R8: вид объекта → общий хост его детали (у тура — страница событий).
#: FB-33 M6b1a: вывод из единого реестра `object_structure.KINDS` (без акции, Р1-4)
OBJECT_SHARED = object_structure.object_shared()
#: FB-33 M6 §7.4: ключ сессии черновиков страниц объекта (своя копия); пишет черновик
#: (`aufbau_draft`, M6c2), витрина только читает — `own_draft`
OWN_DRAFT_KEY = "aufbau_own"


def module_of(host: str) -> str:
    """Модуль разделов ОБЩЕГО хоста детали (писатель порядка/видимости — только у него)."""
    from apps.tenants import siteconfig

    # тот же вид хоста, что принимает нормализация (один регэксп — стопка 16 E10): иначе
    # черновик со строками раздела у кривого хоста принимался бы, но не сохранялся (ревью S6a)
    if siteconfig.is_content_page_host(host):
        return "page"
    return SECTION_HOSTS.get(host, "")


def has_kauf(host: str) -> bool:
    """Есть ли у страницы с разделами строка покупки «Buchung»/«Kaufen»."""
    module = module_of(shared_host(host or ""))
    return bool(module) and module not in NO_KAUF_MODULES


def fixed_order(host: str) -> bool:
    """Порядок разделов постоянный — строки разделов только скрываются (не двигаются)."""
    return shared_host(host) in FIXED_ORDER or module_of(host) in FIXED_ORDER_MODULES


def locked_keys(host: str) -> tuple[str, ...]:
    """FB-33 стопка 19 M6d1 (решение 5): закреплённые 🔒 разделы страницы (порядок постоянный,
    копия получает их всегда — решение 25): «Kontakt» у «Über uns», «Versandkosten» у
    «Versand» (§ 6 PAngV; не скрываются — `hideable=False` в реестре)."""
    module = module_of(shared_host(host or ""))
    return tuple(s.key for s in detail_sections.sections_for(module) if s.locked)


def locked_in_place(order: list[str], host: str) -> list[str]:
    """FB-33 стопка 19 M6e1 (В6, `DetailSection.locked`): закреплённые 🔒 разделы страницы
    стоят на месте реестра; прочие — в сохранённом порядке на оставшихся местах."""
    locked = set(locked_keys(host))
    registry = list(flow_section_keys(host))
    if not locked or sorted(order) != sorted(registry):
        return list(order)
    free = iter(k for k in order if k not in locked)
    return [k if k in locked else next(free) for k in registry]


def hideable(host: str, key: str, business_type: str | None = None) -> bool:
    """Можно ли скрыть раздел (у текста своей страницы — нельзя; у еды «Zutaten/Allergene» —
    нельзя: LMIV, FB-33 M2f). `business_type` — по умолчанию тип текущего сайта."""
    module = module_of(shared_host(host or ""))
    if key in FOOD_LOCKED.get(module, ()) and is_food(business_type):
        return False
    return next((s.hideable for s in detail_sections.sections_for(module) if s.key == key), True)


def is_food(business_type: str | None = None) -> bool:
    from apps.core.archetypes import FOOD_BUSINESS_TYPES

    if business_type is None:
        from django.db import connection

        business_type = getattr(getattr(connection, "tenant", None), "business_type", "")
    return business_type in FOOD_BUSINESS_TYPES


def food_locked(module: str, business_type: str | None) -> frozenset:
    """Разделы, которые у этого сайта показываются всегда (LMIV у еды)."""
    return FOOD_LOCKED.get(module, frozenset()) if is_food(business_type) else frozenset()


def object_kind(host) -> str:
    """R8: вид объекта по хосту его своих блоков (`<kind>:<hex>`), иначе ""."""
    if not isinstance(host, str) or ":" not in host:
        return ""
    kind = host.split(":", 1)[0]
    return kind if kind in OBJECT_SHARED else ""


def shared_host(host: str) -> str:
    """Общий хост детали для хоста объекта (сам хост — если он общий)."""
    return OBJECT_SHARED.get(object_kind(host), host)


def section_keys(host: str) -> tuple[str, ...]:
    """Разделы страницы: общего хоста детали и (R8) хоста одного объекта."""
    module = module_of(shared_host(host))
    return detail_sections.section_keys(module) if module else ()


def flow_section_keys(host: str) -> tuple[str, ...]:
    """FB-33 M2g: разделы страницы, которые двигаются и служат якорями (без разделов «на
    месте» — те только скрываются, страница рисует их там, где они были)."""
    module = module_of(shared_host(host))
    return detail_sections.flow_keys(module) if module else ()


def in_place_keys(host: str) -> tuple[str, ...]:
    """FB-33 M2g: разделы «на месте» страницы — в порядке реестра; у хоста объекта — только
    разделы его вида (у события нет приватного выезда, у тура — групп и серии)."""
    module = module_of(shared_host(host or ""))
    if not module:
        return ()
    keys = detail_sections.in_place_keys(module)
    kind = object_kind(host or "")
    return tuple(
        s.key
        for s in detail_sections.sections_for(module)
        if s.key in keys and (not kind or not s.only or s.only == kind)
    )


#: FB-33 M2h: неподвижные строки страницы — всегда первыми и в порядке реестра (корзина:
#: позиции, форма, итог с кнопкой); не двигаются и не скрываются. Старые строки без них —
#: как будто они стоят первыми (страница прежняя).
PINNED = {"cart": ("items", "form", "summary")}
#: FB-33 M2h: между этими строками своих блоков нет — блок после первой рисуется после второй
#: (у корзины: под формой итог с кнопкой — § 312j BGB, блок встаёт под сетку)
SLIDE = {"cart": ("form", "summary")}


#: FB-33 ст.23 23k (3.14, ответ владельца №6: A): свои тексты итога корзины — «Überschrift» и
#: «Hinweis» закреплённой строки «summary» (окно, вкладка «Texte»). Поле окна → ключ `site_config`
#: (presence-minimal: без своего текста ключа нет, витрина прежняя); потолки длины — запись
#: (`clean_cart_summary` в `normalize` и черновике) и `maxlength` формы окна
CART_SUMMARY_REF = "summary"
CART_SUMMARY_KEYS = {"title": "cart_summary_title", "note": "cart_summary_note"}
CART_SUMMARY_MAX = {"title": 80, "note": 300}


def is_cart_summary(host: str, ref: str) -> bool:
    """Строка итога корзины, у которой правятся свои тексты (23k)."""
    return ref == CART_SUMMARY_REF and module_of(shared_host(host or "")) == "cart"


def clean_cart_summary(field: str, value, cut: list | None = None) -> str:
    """Свой текст итога: без пробелов по краям, заголовок — одной строкой, не длиннее потолка.
    `cut` — список, куда кладётся имя поля, если текст обрезан потолком (FB-33 24e: не молча)."""
    if not isinstance(value, str) or field not in CART_SUMMARY_MAX:
        return ""
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if field == "title":
        text = " ".join(text.split())
    if cut is not None and len(text) > CART_SUMMARY_MAX[field]:
        cut.append(field)
    return text[: CART_SUMMARY_MAX[field]].strip()


def cart_summary_texts(config) -> dict:
    """{поле окна: текст} — тексты итога корзины в `config` ("" — своего нет). Для витрины
    `config` — уже свёрнутый `siteconfig.localize` (единая точка оверлея `i18n`)."""
    config = config if isinstance(config, dict) else {}
    return {f: clean_cart_summary(f, config.get(k)) for f, k in CART_SUMMARY_KEYS.items()}


def cart_summary_shown(config, locale: str) -> dict:
    """Итог корзины на витрине: тексты на языке `locale` (`siteconfig.localize`) и `lang` у
    поля, где показан немецкий текст на витрине другого языка (WCAG 3.1.2; "" — язык страницы)."""
    from apps.tenants import siteconfig

    base = cart_summary_texts(config)
    shown = cart_summary_texts(siteconfig.localize(config, locale))
    foreign = bool(locale) and not locale.startswith("de")
    out = dict(shown)
    for field, text in shown.items():
        out[f"{field}_lang"] = "de" if foreign and text and text == base[field] else ""
    return out


def put_cart_summary(config: dict, texts) -> None:
    """Запись текстов итога в `config` (пусто — ключа нет); единственный писатель ключей."""
    texts = texts if isinstance(texts, dict) else {}
    for field, key in CART_SUMMARY_KEYS.items():
        value = clean_cart_summary(field, texts.get(field))
        if value:
            config[key] = value
        else:
            config.pop(key, None)


def pinned_keys(host: str) -> tuple[str, ...]:
    return PINNED.get(module_of(shared_host(host or "")), ())


def _with_pinned(rows: list, host: str) -> list:
    """FB-33 M2h: неподвижные строки — в порядке реестра (на местах, где они стоят), недостающие —
    рядом с соседней неподвижной строкой, а если нет ни одной — в начало."""
    keys = pinned_keys(host)
    if not keys:
        return rows
    rows = list(rows)
    at = [i for i, r in enumerate(rows) if not r.get("id") and r.get("key") in keys]
    present = [k for k in keys if k in {rows[i]["key"] for i in at}]
    for i, key in zip(at, present, strict=False):
        rows[i] = {"key": key}
    for i in at[len(present) :]:
        rows[i] = None  # дубль неподвижной строки — лишний
    rows = [r for r in rows if r is not None]
    for n, key in enumerate(keys):
        where = {r.get("key"): i for i, r in enumerate(rows) if not r.get("id")}
        if key in where:
            continue
        prev = [where[k] for k in keys[:n] if k in where]
        nxt = [where[k] for k in keys[n + 1 :] if k in where]
        rows.insert(prev[-1] + 1 if prev else (nxt[0] if nxt else 0), {"key": key})
    return rows


#: FB-33 M2g: строки «на месте» в схеме — сразу после этого раздела (иначе — после всех)
IN_PLACE_AFTER = {"promo_detail": "offer"}


def anchor_keys(host: str) -> frozenset:
    """Разделы, чьи голые строки — только якоря позиции (без строк осей, FB-32 S6f, и без
    разделов «на месте», FB-33 M2g)."""
    return frozenset(flow_section_keys(host)) - AXIS_SECTIONS.get(
        shared_host(host or ""), frozenset()
    )


# ───────── FB-33 стопка 21 (21a2): вид раздела «на месте» («Weitere Termine») ─────────

#: «Zeilen» явным значением: в строке черновика и в своей структуре события пусто значит «не
#: выбирали» (прежний вид / общий вид сайта), поэтому вид по умолчанию там назван
VIEW_ROWS = "zeilen"


def section_views() -> tuple[str, ...]:
    """Значения поля вида: «Zeilen» явно и виды `siteconfig.EVENT_DATES_VIEWS`."""
    from apps.tenants import siteconfig

    return (VIEW_ROWS, *siteconfig.EVENT_DATES_VIEWS)


def clean_view(value) -> str:
    """Значение поля вида либо "" (мусор, не строка, пусто — «не выбирали»)."""
    return value if isinstance(value, str) and value in section_views() else ""


def view_field(host: str, key) -> str:
    """Имя поля вида строки «на месте» `key` страницы `host` ("" — вида нет; у тура, который
    делит хост с событием, раздела «Weitere Termine» нет вовсе)."""
    if not isinstance(key, str) or key not in in_place_keys(host or ""):
        return ""
    return detail_sections.view_field_of(module_of(shared_host(host or "")), key)


#: 21a3: значение пункта «wie die Website» — пусто. Пункт есть только у объекта (своя
#: структура события): выбор снимает ключ вида его копии, объект снова следует общему виду
VIEW_SITE = ""


def follows_site(host: str) -> bool:
    """21a3: у строки вида этой страницы есть пункт «wie die Website» — только у объекта; на
    общей странице типа следовать нечему."""
    return bool(object_kind(host or ""))


def row_choice(row, host: str) -> str | None:
    """Что выбрано в строке раздела со своим видом: вид; `VIEW_SITE` — явно «wie die
    Website» (поле с пустой строкой); None — поля нет (не выбирали) или в нём мусор."""
    if not isinstance(row, dict):
        return None
    name = view_field(host, row.get("key"))
    if not name or name not in row:
        return None
    value = row[name]
    if isinstance(value, str) and value == VIEW_SITE and follows_site(host):
        return VIEW_SITE
    return clean_view(value) or None


def view_row(items, host: str) -> dict | None:
    """Строка раздела с полем вида среди строк правки (её нет — None)."""
    for row in items if isinstance(items, list) else []:
        if isinstance(row, dict) and not row.get("id") and view_field(host, row.get("key")):
            return row
    return None


def shared_view(config) -> str:
    """Общий вид «Weitere Termine» сайта значением поля («Zeilen» — явно)."""
    from apps.tenants import siteconfig

    node = config.get("event_detail") if isinstance(config, dict) else None
    value = node.get(siteconfig.EVENT_DATES_VIEW_KEY) if isinstance(node, dict) else None
    return value if value in siteconfig.EVENT_DATES_VIEWS else VIEW_ROWS


def in_place_op(host: str, key, op: str, fields) -> bool:
    """Что можно строке «на месте» — ОДНО правило (`site_schema.mutate`): скрыть и показать;
    у раздела со своим видом — ещё `update` ровно его поля. Остальное — «fixed»."""
    if op == "toggle":
        return True
    name = view_field(host, key)
    return bool(name) and op == "update" and isinstance(fields, dict) and set(fields) == {name}


def put_row_view(rows: list, host: str, value: str) -> list:
    """Поле вида на строке раздела (на месте `rows`): выбранное значение либо без ключа
    (явный выбор «wie die Website» кладёт только окно — `site_schema._update_section_view`)."""
    row = view_row(rows, host)
    if row is not None:
        name = view_field(host, row["key"])
        if clean_view(value):
            row[name] = value
        else:
            row.pop(name, None)
    return rows


def _lift_view(detail: dict, host: str, items: list[dict]) -> bool:
    """Вид из строки черновика — в `<module>_detail` (на месте `detail`); True — ключ изменён.
    Строки или поля нет (черновик начат до 21a2), мусор — прежний вид."""
    row = view_row(items, host)
    if row is None:
        return False
    name = view_field(host, row["key"])
    value = clean_view(row.get(name))
    if not value:
        return False
    before = detail.get(name)
    if value == VIEW_ROWS:
        detail.pop(name, None)  # presence-minimal: «Zeilen» — без ключа
    else:
        detail[name] = value
    return detail.get(name) != before


def strip_in_place(host: str, rows) -> list:
    """FB-33 M2g: строки разделов «на месте» не хранятся в `page_blocks` (их место постоянно)."""
    keys = set(detail_sections.in_place_keys(module_of(shared_host(host or ""))))
    return [r for r in rows if not (r.get("key") in keys and not r.get("id"))]


def anchors(rows, host: str, order: list[str] | None = None) -> dict:
    """{"placed": bool, "lead": [id], "after": {раздел: [id]}, "tail": [id]} — где стоят свои
    блоки относительно разделов. Скрытые/мусорные строки не мешают: якорь — порядок строк.
    FB-33 M2g: строки разделов «на месте» — не якоря (блок после них — у соседнего раздела)."""
    keys = set(flow_section_keys(host))
    pure = anchor_keys(host)
    rows = [r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)]
    placed = any(r.get("key") in pure and not r.get("id") for r in rows)
    out = {"placed": placed, "lead": [], "after": {}, "tail": []}
    if not placed:
        out["tail"] = [r["id"] for r in rows if r.get("id")]
        return out
    rows = _with_pinned(rows, host)
    current, last = None, None
    for r in rows:
        if r.get("key") in keys and not r.get("id"):
            current = last = r["key"]
        elif r.get("id"):
            if current is None:
                out["lead"].append(r["id"])
            else:
                out["after"].setdefault(current, []).append(r["id"])
    # после последнего раздела (в ТЕКУЩЕМ порядке, ревью P5) — прежнее место, хвост страницы.
    # FB-33 M2f: у постоянного порядка — после последнего раздела, который ЕСТЬ в строках
    # (строки, сохранённые до нового раздела в конце, держат хвост там же)
    tail_key = (
        last if shared_host(host or "") in WIDE_LAST and last else (order[-1] if order else last)
    )
    out["tail"] = out["after"].pop(tail_key, []) if tail_key else []
    slide = SLIDE.get(module_of(shared_host(host or "")))
    if slide and slide[0] in out["after"]:
        first, second = slide
        out["after"][second] = out["after"].pop(first) + out["after"].get(second, [])
    return out


def flow(
    rows, host: str, order: list[str], all_order: list[str] | None = None, own: dict | None = None
) -> list[dict]:
    """Поток тела: [{"section": k} | {"part": "ids:…", "host"?: хост}] — видимые разделы в
    `order`, свои блоки между ними. `all_order` — полный порядок (со скрытыми): блоки скрытого
    раздела остаются на его месте. `own` (R8) — якоря своих блоков объекта (`own_anchors`):
    у раздела сначала общие блоки, потом свои. Пустой список — рисовать прежней разметкой."""
    seq = all_order or order
    a = anchors(rows, host, seq)
    if not a["placed"] and not own:
        return []
    shared = a if a["placed"] else {"lead": [], "after": {}}
    visible = set(order)
    items: list[dict] = []

    def put(ids, target=None):
        if ids:
            items.append({"part": ids_part(ids), **({"host": target} if target else {})})

    put(shared["lead"])
    put((own or {}).get("lead"), (own or {}).get("host"))
    for key in seq:
        if key in visible:
            items.append({"section": key})
        put(shared["after"].get(key))
        put(((own or {}).get("after") or {}).get(key), (own or {}).get("host"))
    return items


def own_anchors(config, kind: str, obj, order: list[str]) -> dict | None:
    """R8: якоря своих блоков объекта ({"host", "lead", "after", "tail"}) — None, если строк
    разделов у объекта нет (свои блоки одним куском, как раньше: `object_blocks`)."""
    from apps.tenants import siteconfig

    host = object_structure.object_host(kind, obj)
    if not host or kind not in OBJECT_SHARED:
        return None
    if object_structure.state_of(obj) != object_structure.STATE_LEGACY:
        return None  # FB-33 M6: свои блоки наследующей и своей страницы — не старый хост
    # ревью R8: всегда по НОРМАЛИЗОВАННОМУ конфигу — вьюха и тег хвоста видят одни якоря
    # (сырой черновик хранит якоря, которые нормализация уплотняет)
    raw = (siteconfig.normalize(config).get("page_blocks") or {}).get(host)
    rows = [r for r in (raw if isinstance(raw, list) else []) if isinstance(r, dict)]
    a = anchors(rows, host, order)
    return {"host": host, **a} if a["placed"] else None


def object_order(config, kind: str, obj) -> list[str]:
    """R8: полный порядок разделов страницы объекта (со скрытыми) — у товара и номера
    постоянный, у прочих — свой порядок объекта поверх общего (FB-33 M6: у объекта с `v` —
    порядок его эффективной страницы)."""
    host = OBJECT_SHARED.get(kind, "")
    if host in FIXED_ORDER:
        return list(flow_section_keys(host))
    if object_structure.state_of(obj) != object_structure.STATE_LEGACY:
        return list(object_structure.page(config, kind, obj).order)
    return object_structure.effective_full_order(config, module_of(host), obj)


def tail_part(rows, host: str, order: list[str] | None = None) -> str:
    """`part` для тега блоков на прежнем месте хвоста ("after" — как раньше, все блоки)."""
    a = anchors(rows, host, order)
    return ids_part(a["tail"]) if a["placed"] else "after"


def ids_part(ids) -> str:
    return "ids:" + ",".join(ids)


def full_order(config, module: str) -> list[str]:
    """Полный порядок разделов (со скрытыми): сохранённый + остальные по реестру. FB-33 M2g:
    без разделов «на месте» (они не двигаются)."""
    from apps.tenants import siteconfig

    keys = detail_sections.flow_keys(module)
    raw = (config or {}).get(siteconfig.detail_section_config_key(module))
    saved = siteconfig.normalize_detail_sections(raw, module).get("order", [])
    saved = [k for k in saved if k in keys]
    return saved + [k for k in keys if k not in saved]


# ───────── «Seitenaufbau»: строки разделов вперемешку со своими блоками ─────────


def edit_rows(config, host: str, rows, order=None, hidden=None) -> list[dict]:
    """Строки схемы детали для правки: свои блоки до разделов, каждый раздел (полный порядок,
    `enabled` — из скрытых) со своими блоками после него, хвост. Порядок разделов — из
    `<module>_detail.order`, видимость — из `hidden`: строки лишь показывают их на время правки.
    R8: `order`/`hidden` — порядок и скрытые одного объекта (`object_edit_rows`)."""
    from apps.tenants import siteconfig

    base = shared_host(host)
    module = module_of(base)
    full = order if order is not None else full_order(config, module)
    if hidden is None:
        hidden = siteconfig.detail_section_hidden(config, module)
    rows = [r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)]
    a = anchors(rows, host, full)
    by_id = {r["id"]: r for r in rows if r.get("id")}
    first = FIRST_SCREEN.get(base, ())
    # блоки до первого раздела — первыми (так их рисует и страница: `fixed_parts`, ревью P5)
    seq = [by_id[i] for i in a["lead"] if i in by_id]
    for key in first:  # первый экран — над блоками «до отзывов» (так рисует страница)
        seq.append({"key": key, "enabled": key not in hidden})
        seq += [by_id[i] for i in a["after"].get(key, []) if i in by_id]
    axis = AXIS_SECTIONS.get(base, frozenset())
    # FB-33 M2g: строки «на месте» — сразу после своего раздела или после всех разделов
    places = [{"key": k, "enabled": k not in hidden} for k in in_place_keys(host)]
    after = IN_PLACE_AFTER.get(base)
    for key in full:
        if key in first:
            continue
        if key in axis:
            # FB-32 S6f: строка оси (вид «Angebot») — со своими полями, всегда видна
            stored = next((r for r in rows if r.get("key") == key and not r.get("id")), {})
            seq.append({**stored, "key": key, "enabled": True})
        else:
            seq.append({"key": key, "enabled": key not in hidden})
        if key == after:
            seq += places
            places = []
        seq += [by_id[i] for i in a["after"].get(key, []) if i in by_id]
    seq += places
    seq += [by_id[i] for i in a["tail"] if i in by_id]
    if host == base:
        # 21a2: сохранённый общий вид едет в строке раздела (без ключа — «Zeilen», и строка
        # та же, что до среза); у объекта вид — из его копии (`aufbau_draft._body_items`)
        value = shared_view(config)
        put_row_view(seq, host, "" if value == VIEW_ROWS else value)
    return seq


# ───────── R8: своя схема одного объекта ─────────


def object_for_host(host: str):
    """Объект хоста своих блоков (`<kind>:<hex>`) либо None (нет такого, чужой вид)."""
    kind = object_kind(host)
    if not kind:
        return None
    from apps.core import site_schema

    return site_schema._object_for(f"{kind}@{host}")


#: «объект ещё не искали» (None — искали, нет): читатели экрана передают найденный объект
#: дальше, без второго запроса (FB-33 M6c2b, `site_schema._own_rows`)
MISSING = object()


def object_edit_rows(config, host: str, rows, obj=MISSING) -> list[dict]:
    """Строки схемы ОДНОГО объекта: его разделы (свой порядок и видимость «nur hier») и
    свои блоки между ними. Объекта нет — прежний плоский список своих блоков. `obj` — уже
    найденный объект хоста (по умолчанию — найти)."""
    if obj is MISSING:
        obj = object_for_host(host)
    if obj is None:
        return [r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)]
    kind = object_kind(host)
    module = module_of(OBJECT_SHARED[kind])
    order = object_order(config, kind, obj)
    if object_structure.state_of(obj) != object_structure.STATE_LEGACY:
        hidden = set(object_structure.page(config, kind, obj).hidden)
    else:
        hidden = object_structure.effective_hidden(config, module, obj)
    return edit_rows(config, host, rows, order, hidden)


def object_lift(
    config: dict, host: str, items: list[dict], obj=None
) -> tuple[list[dict], dict | None]:
    """Обратно из строк схемы объекта: (строки для `page_blocks[host]` — якоря и свои блоки,
    пусто, если своих блоков нет; состояние разделов {hidden, shown, order} для
    `page_override` объекта либо None — строк разделов нет, ничего не менять). FB-33 M6:
    у объекта с `v` старых отличий нет (`_raw` пуст) — черновик копии пишет M6c2."""
    from apps.tenants import siteconfig

    if obj is None:  # ревью R8: `commit` передаёт объект, заблокированный в транзакции
        obj = object_for_host(host)
    keys = set(section_keys(host))
    flow_keys = set(flow_section_keys(host))
    order = [r["key"] for r in items if r.get("key") in flow_keys and not r.get("id")]
    if obj is None or not order:
        return items, None  # старый черновик (до R8) — разделы объекта не трогаем
    module = module_of(OBJECT_SHARED[object_kind(host)])
    enabled = {
        r["key"]: r.get("enabled", True) is not False
        for r in items
        if r.get("key") in keys and not r.get("id")
    }
    prev = object_structure.clean(object_structure._raw(obj), module)
    shared_hidden = siteconfig.detail_section_hidden(config, module)
    was_hidden = (shared_hidden - set(prev.get("shown", []))) | set(prev.get("hidden", []))
    hidden, shown = [], []
    present = order + [k for k in in_place_keys(host) if k in enabled]
    for key in present:
        visible = enabled[key]
        if visible == (key not in was_hidden):
            # не трогали — прежний выбор объекта как был (явное «показать» не теряется)
            if key in prev.get("hidden", []):
                hidden.append(key)
            elif key in prev.get("shown", []):
                shown.append(key)
        elif visible and key in shared_hidden:
            shown.append(key)
        elif not visible and key not in shared_hidden:
            hidden.append(key)
    state: dict = {"hidden": hidden, "shown": shown}
    if module in object_structure.ORDERABLE_MODULES and order != full_order(config, module):
        state["order"] = order
    rows = [{"key": r["key"]} if r.get("key") in keys and not r.get("id") else r for r in items]
    rows = strip_in_place(host, rows)
    if not any(r.get("id") for r in rows):
        rows = []  # своих блоков нет — хост не пишется (лимит своих страниц не тратится)
    return rows, state


def lift(config: dict, host: str, items: list[dict]) -> list[dict]:
    """Обратно из строк правки: порядок и скрытые разделы — в `<module>_detail` (прежний
    писатель-ключ), в `page_blocks` — только якоря (позиция) и свои блоки. На месте `config`."""
    from apps.tenants import siteconfig

    module = module_of(host)
    keys = set(section_keys(host))
    flow_keys = set(flow_section_keys(host))
    order = [r["key"] for r in items if r.get("key") in flow_keys and not r.get("id")]
    if not [k for k in order if k in anchor_keys(host)]:
        # ревью P5: черновик без строк разделов (начат до P5) не трогает порядок и видимость;
        # ревью S6f: строка оси («Angebot») — ещё не строка раздела
        return items
    hidden = sorted(
        r["key"]
        for r in items
        if r.get("key") in keys
        and not r.get("id")
        and r.get("enabled") is False
        and hideable(host, r["key"])
    )
    # FB-33 M2g: раздел «на месте», которого нет в черновике (черновик начат до M2g), —
    # прежняя видимость (а не «показан»)
    present = {r.get("key") for r in items if not r.get("id")}
    before = siteconfig.detail_section_hidden(config, module)
    hidden = sorted(
        set(hidden)
        | {k for k in detail_sections.in_place_keys(module) if k not in present and k in before}
    )
    if module in VISIBILITY_KEYS or module in FIXED_ORDER_MODULES or module in UNPINNED_MODULES:
        if module in UNPINNED_MODULES and host in SECTION_HOSTS:
            # M6d1 R4: общий порядок — только с общего хоста (`textseite`, `combo_detail`),
            # строки одной страницы `seite:<slug>` его не трогают
            _lift_order(config, module, order)
        return strip_in_place(host, _lift_flags(config, host, module, items, keys, hidden))
    cfg_key = siteconfig.detail_section_config_key(module)
    detail = dict(config.get(cfg_key) or {}) if isinstance(config.get(cfg_key), dict) else {}
    if order and order != full_order(config, module):
        detail["order"] = order
    viewed = _lift_view(detail, host, items)  # 21a2: до `strip_in_place` — строка не хранится
    if hidden or detail.get("hidden") or cfg_key in config or "order" in detail or viewed:
        detail["hidden"] = hidden
        config[cfg_key] = detail
    rows = [{"key": r["key"]} if r.get("key") in keys and not r.get("id") else r for r in items]
    return strip_in_place(host, rows)


def _lift_order(config: dict, module: str, order: list[str]) -> None:
    """M6d1 (решение 14): порядок разделов раскреплённой страницы — в `<module>_detail.order`
    (presence-minimal: порядок реестра не хранится)."""
    from apps.tenants import siteconfig

    cfg_key = siteconfig.detail_section_config_key(module)
    detail = dict(config.get(cfg_key) or {}) if isinstance(config.get(cfg_key), dict) else {}
    flow = list(detail_sections.flow_keys(module))
    order = [k for k in order if k in flow]
    order += [k for k in flow if k not in order]
    if order != flow:
        detail["order"] = order
    else:
        detail.pop("order", None)
    if detail:
        config[cfg_key] = detail
    else:
        config.pop(cfg_key, None)


def _lift_flags(
    config: dict, host: str, module: str, items: list[dict], keys: set, hidden: list
) -> list[dict]:
    """FB-32 S4/S6a: видимость разделов — в прежние ключи (`cart_show_upsell`,
    `about_contact`: один ключ на Студию и схему). Якоря хранятся, только когда свой блок стоит
    выше последнего раздела, — иначе страница рисуется прежней разметкой байт-в-байт."""
    from apps.tenants import siteconfig

    present = {r.get("key") for r in items if r.get("key") in keys and not r.get("id")}
    for key, flag in VISIBILITY_KEYS.get(module, {}).items():
        if key not in present:
            continue  # ревью S6f: строки раздела нет — его видимость не трогаем
        if key in hidden:
            config[flag] = False
        else:
            config.pop(flag, None)
    for key, flag in VISIBILITY_ON.get(module, {}).items():
        if key not in present:
            continue
        if key in hidden:
            config.pop(flag, None)
        else:
            config[flag] = True  # FB-33 M2h: включён явно (по умолчанию выключен)
    axis = AXIS_SECTIONS.get(shared_host(host), frozenset())
    rows = []
    for r in items:
        if r.get("key") in axis and not r.get("id"):
            # строка оси хранит свой вид; «enabled» у неё не хранится (не скрывается)
            rows.append({k: v for k, v in r.items() if k != "enabled"})
        elif r.get("key") in keys and not r.get("id"):
            rows.append({"key": r["key"]})
        else:
            rows.append(r)
    return siteconfig.compact_section_rows(rows, set(flow_section_keys(host)) - axis, axis)


def page_flow(config, host: str, *, normalized: bool = False) -> list[dict]:
    """Поток страницы с постоянными разделами (корзина, «Über uns», своя страница):
    [{"section": k} | {"part": "ids:…"}]; пусто — прежняя разметка (разделы, затем все блоки).
    `normalized` — конфиг уже нормализован (горячий путь не нормализует его второй раз)."""
    from apps.tenants import siteconfig

    norm = config if normalized else siteconfig.normalize(config)
    rows = siteconfig.page_rows(norm, host)
    keys = list(flow_section_keys(host))
    hidden = siteconfig.detail_section_hidden(norm, module_of(host))
    order = [k for k in keys if k not in hidden]
    return flow(rows, host, order, all_order=keys)


def flow_ctx(config, host: str, *, normalized: bool = False) -> dict:
    """FB-32 S6a: контекст витрины текстовой страницы — `page_flow` (пусто — прежняя
    разметка) и `tail_part` (блоки после последнего раздела). Порядок разделов: у закреплённого
    (`fixed_order`) — реестра; иначе сохранённый `<module>_detail.order` с 🔒 на месте (своя
    страница, решение 14; у копии его кладёт `page_config`) — стопка 20 M7a, 19-text-flow."""
    from apps.tenants import siteconfig

    if not normalized and not ((config or {}).get("page_blocks") or {}).get(host):
        # ревью S6b: своих блоков нет — прежняя разметка без второй нормализации на запрос
        return {"page_flow": [], "tail_part": "after"}
    norm = config if normalized else siteconfig.normalize(config)
    rows = siteconfig.page_rows(norm, host)
    module = module_of(host)
    if fixed_order(host):
        keys = list(flow_section_keys(host))
    else:
        keys = locked_in_place(full_order(norm, module), host)
    hidden = siteconfig.detail_section_hidden(norm, module)
    items = flow(rows, host, [k for k in keys if k not in hidden], all_order=keys)
    return {"page_flow": items, "tail_part": tail_part(rows, host, keys)}


def promo_slots(config) -> dict:
    """FB-32 S6f: места своих блоков детали акции — {"lead": над «Angebot», "mid": между ним и
    «Weitere Aktionen», "tail": хвост}; {} — прежняя разметка (все блоки на прежнем месте).
    Без своих блоков — без нормализации (горячий путь детали)."""
    from apps.tenants import siteconfig

    host = "promo_detail"
    raw = (config.get("page_blocks") or {}).get(host) if isinstance(config, dict) else None
    pure = anchor_keys(host)
    # ревью S6f: без якорей разделов (частый случай P3 — только `[offer(style)]`) — без
    # нормализации на каждый показ детали
    if not isinstance(raw, list) or not any(
        isinstance(r, dict) and r.get("key") in pure and not r.get("id") for r in raw
    ):
        return {}
    try:
        rows = siteconfig.page_rows(siteconfig.normalize(config), host)
    except Exception:  # noqa: BLE001 — ревью S6f: страница акции (деньги) не падает из-за блоков
        logger.warning("promo_slots: normalize failed", exc_info=True)
        return {}
    a = anchors(rows, host, list(flow_section_keys(host)))
    if not a["placed"]:
        return {}
    return {
        "lead": ids_part(a["lead"]) if a["lead"] else "",
        "mid": ids_part(a["after"].get("offer", [])) if a["after"].get("offer") else "",
        "tail": ids_part(a["tail"]),
    }


def cart_parts(config, *, normalized: bool = False) -> dict:
    """FB-33 M2h: места своих блоков корзины — {"top": над корзиной, "hint": «Hinweise» над
    формой, "flow": под сеткой [{"part"} | {"section": "upsell"}]}; {} — прежняя разметка
    (полоса «Passt dazu», затем все блоки). Внутри итога и у кнопки мест нет (§ 312j BGB).
    Блоки после «Passt dazu» рисуются после неё (FB-32 S4 их терял)."""
    from apps.tenants import siteconfig

    raw = (config.get("page_blocks") or {}).get("cart") if isinstance(config, dict) else None
    if not raw:
        return {}  # своих блоков нет — без нормализации (горячий путь корзины)
    norm = config if normalized else siteconfig.normalize(config)
    rows = siteconfig.page_rows(norm, "cart")
    a = anchors(rows, "cart", list(flow_section_keys("cart")))
    if not a["placed"]:
        return {}
    hidden = siteconfig.detail_section_hidden(norm, "cart")
    flow_items: list[dict] = []
    if a["after"].get("summary"):
        flow_items.append({"part": ids_part(a["after"]["summary"])})
    if "upsell" not in hidden:
        flow_items.append({"section": "upsell"})
    rest = a["after"].get("upsell", []) + a["tail"]
    if rest:
        flow_items.append({"part": ids_part(rest)})
    # пустая корзина (ревью M2h): блоки над корзиной — над «Ihre Bestellung ist leer», прочие — под
    below = a["after"].get("items", []) + a["after"].get("summary", []) + rest
    return {
        "top": ids_part(a["lead"]) if a["lead"] else "",
        "hint": ids_part(a["after"]["items"]) if a["after"].get("items") else "",
        "flow": flow_items,
        "below": ids_part(below) if below else "",
    }


def cart_flow(config, *, normalized: bool = False) -> list[dict]:
    """Поток страницы корзины под сеткой (FB-32 S4) — `cart_parts()["flow"]`."""
    return cart_parts(config, normalized=normalized).get("flow", [])


def _fixed(a: dict, host: str) -> tuple[list, list]:
    lead = list(a["lead"])
    for key in FIRST_SCREEN.get(host, ()):
        lead += a["after"].get(key, [])
    return lead, list(a["after"].get(BODY_LAST.get(host, ""), []))


def _wide(a: dict, host: str) -> list:
    return list(a["after"].get(WIDE_LAST.get(host, ""), []))


def fixed_parts(rows, host: str, own: dict | None = None) -> dict:
    """FB-31 P5: свои блоки товара/номера по местам постоянной страницы — {"lead": part перед
    телом (до отзывов), "mid": part после отзывов (до «Ähnliche»)}; пусто — прежняя разметка.
    R8: `own` — якоря своих блоков объекта → "lead_own"/"mid_own" (после общих)."""
    a = anchors(rows, host, list(flow_section_keys(host)))
    out = {"lead": "", "mid": "", "wide": ""}
    if a["placed"]:
        lead, mid = _fixed(a, host)
        wide = _wide(a, host)
        out = {
            "lead": ids_part(lead) if lead else "",
            "mid": ids_part(mid) if mid else "",
            "wide": ids_part(wide) if wide else "",
        }
    if own:
        lead, mid = _fixed(own, host)
        out["lead_own"] = ids_part(lead) if lead else ""
        out["mid_own"] = ids_part(mid) if mid else ""
        wide = _wide(own, host)  # FB-33 M2f (ревью): свои блоки объекта после «Ähnliche»
        out["wide_own"] = ids_part(wide) if wide else ""
        out["own_host"] = own["host"]
    return out


def page_ctx(cfg, host: str, kind: str = "", obj=None) -> dict:
    """Контекст витрины постоянной детали (товар, номер): места своих блоков и `part` хвоста;
    R8 — и своих блоков объекта `obj`, если они стоят между разделами."""
    from apps.tenants import siteconfig

    norm = siteconfig.normalize(cfg)
    rows = (norm.get("page_blocks") or {}).get(host) or []
    order = list(flow_section_keys(host))
    own = own_anchors(norm, kind, obj, order) if obj is not None else None
    return {
        "detail_block_parts": fixed_parts(rows, host, own),
        "detail_tail_part": tail_part(rows, host, order),
    }


def own_tail(config, kind: str, obj) -> str | None:
    """R8: `part` своих блоков объекта для хвоста страницы; None — якорей нет (рисовать
    одним куском, как раньше)."""
    if kind not in OBJECT_SHARED:  # акция и прочее — свои блоки одним куском, как раньше
        return None
    own = own_anchors(config, kind, obj, object_order(config, kind, obj))
    if own is None:
        return None
    return ids_part(own["tail"]) if own["tail"] else ""


# ───────── FB-33 M6b1a: эффективная страница объекта на витрине ─────────


def own_draft(request) -> dict | None:
    """Черновик своей копии в превью (`?preview=1&aufbau=<код>`) — `{"code", "copy",
    "reset"}` для `object_structure.page(draft=…)` либо None. Только члену команды с правом
    сайта (`page_settings._may_preview`); применит его `page()` и только у объекта этого
    кода (S-3)."""
    get = getattr(request, "GET", None)
    if get is None or get.get("preview") != "1" or get.get("stand") == "saved":
        return None
    code = (get.get("aufbau") or "")[:120]
    session = getattr(request, "session", None)
    if not code or session is None:
        return None
    drafts = session.get(OWN_DRAFT_KEY)
    entry = drafts.get(code) if isinstance(drafts, dict) else None
    if not isinstance(entry, dict):
        return None
    from apps.core import page_settings

    if not page_settings._may_preview(request):
        return None
    value = entry.get("copy")
    scope = entry.get("scope")
    if isinstance(value, dict) and isinstance(scope, dict) and scope:
        # FB-33 M6c2b (§7.2a «scope», состояние B): «Den ganzen Typ» — превью показывает то,
        # что запишет «Speichern»: оси блока копии уходят типу (вид типа — в конфиге превью,
        # `aufbau_draft.overlay`), у блока копии они сняты. Без права на типы — как есть.
        from apps.core import list_blocks, list_panel

        if list_panel.scope_allowed(request):
            import copy

            value = copy.deepcopy(value)
            list_blocks.apply_type_scope({}, scope, value.get("rows"))
    return {"code": code, "copy": value, "reset": bool(entry.get("reset"))}


def object_page(request, config, kind: str, obj):
    """Эффективная страница объекта детальной вьюхи (§6.1): `object_structure.page` с
    черновиком превью этого объекта. Вьюха зовёт после всех проверок 404 и кладёт результат
    в контекст (`own_page`) — привязки к запросу нет. Черновик — только при праве видеть
    объекты вида (§8.5, решение 11: `object_structure.may_view`), иначе сохранённое."""
    draft = own_draft(request)
    if draft is not None and not _may_view(request, kind):
        draft = None
    return object_structure.page(config, kind, obj, draft=draft)


def draft_applies(request, kind: str, obj) -> bool:
    """FB-33 стопка 19 M6e1 (E7): к странице этого объекта применится черновик превью (те же
    условия, что у `object_page` и `object_structure.page`) — ответ не кэшировать."""
    draft = own_draft(request)
    if draft is None or not _may_view(request, kind):
        return False
    return object_structure.applies_draft(draft, object_structure.ref(kind, obj), obj)


def _may_view(request, kind: str) -> bool:
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", True):
        return False
    try:
        return object_structure.may_view(user, kind)
    except Exception:  # noqa: BLE001 — fail closed (как `page_settings._may_preview`)
        logger.warning("own draft: rights check failed for %s", kind, exc_info=True)
        return False


def request_page_config(request, config, own_page):
    """`page_config` один раз на запрос: вьюха и теги блоков (их зовут на каждый кусок
    страницы) с той же парой (конфиг, страница) получают тот же словарь — и кэш
    локализованного конфига тега не промахивается."""
    if own_page is None or own_page.state != object_structure.STATE_OWN:
        return config
    memo = getattr(request, "_own_page_raw", None)
    if memo and memo[0] is config and memo[1] is own_page:
        return memo[2]
    out = page_config(config, own_page)
    try:
        request._own_page_raw = (config, own_page, out)
    except AttributeError:
        pass
    return out


def page_config(config, own_page):
    """Конфиг, которым рисуется страница объекта: у своей копии (`own`) — общий хост вида,
    его разделы, шаблон, настройки и переводы строк — из копии (поверх копии `config`); у
    не тронутой и наследующей — `config` как есть (тот же объект: старый путь байт-в-байт)."""
    if own_page is None or own_page.state != object_structure.STATE_OWN:
        return config
    import copy

    from apps.tenants import siteconfig

    out = dict(config) if isinstance(config, dict) else {}
    host = own_page.shared_host
    blocks = out.get("page_blocks")
    blocks = dict(blocks) if isinstance(blocks, dict) else {}
    blocks[host] = [copy.deepcopy(r) for r in own_page.rows]
    out["page_blocks"] = blocks
    module = module_of(host)
    if module:
        key = siteconfig.detail_section_config_key(module)
        node = dict(out[key]) if isinstance(out.get(key), dict) else {}
        node["hidden"] = sorted(own_page.hidden)
        node["order"] = list(own_page.order)
        out[key] = node
        for section, flag in VISIBILITY_KEYS.get(module, {}).items():
            out[flag] = section not in own_page.hidden
        for section, flag in VISIBILITY_ON.get(module, {}).items():
            out[flag] = section not in own_page.hidden
    kind = own_page.ref.kind
    if object_structure.KINDS[kind].has_layout:
        key = siteconfig._DETAIL_LAYOUT_KEYS[kind]
        node = dict(out[key]) if isinstance(out.get(key), dict) else {}
        if own_page.layout:
            node["layout"] = own_page.layout
        else:
            node.pop("layout", None)
        out[key] = node
    if own_page.dates_view is not None and module:
        # 21a2: явный выбор копии события («Zeilen» — без ключа); None — общий вид сайта
        key = siteconfig.detail_section_config_key(module)
        node = dict(out[key]) if isinstance(out.get(key), dict) else {}
        if own_page.dates_view:
            node[siteconfig.EVENT_DATES_VIEW_KEY] = own_page.dates_view
        else:
            node.pop(siteconfig.EVENT_DATES_VIEW_KEY, None)
        out[key] = node
    for code, value in own_page.settings.items():
        name = object_structure.config_key(code)
        if value is None:
            out.pop(name, None)
        else:
            out[name] = copy.deepcopy(value)
    i18n = out.get("i18n")
    i18n = dict(i18n) if isinstance(i18n, dict) else {}
    for lang in set(i18n) | set(own_page.i18n):
        layer = dict(i18n[lang]) if isinstance(i18n.get(lang), dict) else {}
        pages = layer.get("page_blocks")
        pages = dict(pages) if isinstance(pages, dict) else {}
        overlay = own_page.overlay(lang)
        if any(overlay):
            pages[host] = overlay
        else:
            pages.pop(host, None)
        if pages:
            layer["page_blocks"] = pages
        else:
            layer.pop("page_blocks", None)
        if layer:
            i18n[lang] = layer
        else:
            i18n.pop(lang, None)  # язык без переводов — без пустого слоя
    if i18n:
        out["i18n"] = i18n
    else:
        out.pop("i18n", None)
    return out
