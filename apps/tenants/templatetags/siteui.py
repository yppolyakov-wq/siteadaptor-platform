"""Шаблонные фильтры витрины (site_config UI)."""

import logging
import re

from django import template
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from django.utils.translation import get_language
from django.utils.translation import gettext as _

from apps.core import block_catalog, card_forms
from apps.tenants import siteconfig, video

logger = logging.getLogger(__name__)
register = template.Library()

# D.1 (анти-Битрикс Phase 2): реестр секций главной — key → партиал. Заменяет
# хардкод if/elif в storefront/home.html (single source of truth, разблокиратор
# для C-блоков и on-canvas «+»). Якоря секций (для меню типа anchor) — отдельно.
BLOCK_TEMPLATES = {
    "hero": "storefront/sections/_hero.html",
    "usp_bar": "storefront/sections/_usp_bar.html",
    "finder": "storefront/sections/_finder.html",  # FD-2: CTA «вопросы → 3 предложения»
    "stay_search": "storefront/sections/_stay_search.html",
    "stay_rooms": "storefront/sections/_stay_rooms.html",
    "services": "storefront/sections/_services.html",
    "promotions": "storefront/sections/_promotions.html",
    "categories": "storefront/sections/_categories.html",
    "products": "storefront/sections/_products.html",
    "events": "storefront/sections/_events.html",
    "tours": "storefront/sections/_tours.html",  # MT-F1: поездки на главной
    "blog": "storefront/sections/_blog.html",  # HF-1: лента новостей
    "archetypes": "storefront/sections/_archetypes.html",
    "about": "storefront/sections/_about.html",
    "process": "storefront/sections/_process.html",
    "team": "storefront/sections/_team.html",
    "cta": "storefront/sections/_cta.html",
    "testimonials": "storefront/sections/_testimonials.html",
    "trust": "storefront/sections/_trust.html",
    "reviews": "storefront/sections/_reviews.html",
    "faq": "storefront/sections/_faq.html",
    "gallery": "storefront/sections/_gallery.html",
    "before_after": "storefront/sections/_before_after.html",
    "contact": "storefront/sections/_contact.html",
    # AF-2b: базы ТОЛЬКО для ref-блоков страниц (в SECTIONS главной их нет) —
    # anfrage_ref → форма заявки (гейт jobs), message_ref → контакт-форма (inbox).
    "anfrage": "storefront/sections/_anfrage.html",
    "message": "storefront/sections/_message.html",
}
# Якорь-id обёртки секции (scroll-mt-24) — пункты меню типа «anchor» ведут на #id.
_BLOCK_ANCHOR_ID = {
    "finder": "finder",
    "stay_search": "buchen",
    "stay_rooms": "zimmer",
    "services": "leistungen",
    "about": "ueber-uns",
    "testimonials": "stimmen",
    "reviews": "bewertungen",
    "faq": "faq",
    "gallery": "galerie",
    "blog": "neuigkeiten",  # HF-1: якорь для пункта меню типа anchor
    "tours": "reisen",  # MT-F1: пункт меню «Reisen» может вести на секцию главной
    "before_after": "referenzen",
    "contact": "kontakt",
}
# Секции с обёрткой scroll-mt-24 без id (плавная прокрутка, без якоря меню).
_BLOCK_WRAP_NOID = {"archetypes"}

# D.2: C-блоки (повторяемые «кубики») — key → партиал. Данные берутся из самого
# блока (`block.data`), а не из контекста вьюхи (в отличие от фикс-секций).
CBLOCK_TEMPLATES = {
    "text": "storefront/sections/_block_text.html",
    "image": "storefront/sections/_block_image.html",
    "image_text": "storefront/sections/_block_image_text.html",
    "button": "storefront/sections/_block_button.html",
    "spacer": "storefront/sections/_block_spacer.html",
    "promo": "storefront/sections/_block_promo.html",  # UE1: LIVE-промо по promo_pk
    # LB-1: блок «Liste» — акции или товары с фильтром и своим видом (легаси PT-6
    # «акции одного типа» читается как он: siteconfig.LEGACY_CBLOCK_ALIASES).
    "list": "storefront/sections/_block_list.html",
    "stats": "storefront/sections/_block_stats.html",
    "banner": "storefront/sections/_block_banner.html",  # FB-22b  # GK-4: полоса цифр
    "newsletter": "storefront/sections/_block_newsletter.html",  # GK-8: подписка (DOI)
    "textpage": "storefront/sections/_block_textpage.html",  # FB-27 R6
    "contact_card": "storefront/sections/_block_contact.html",  # FB-27 R6
    "visitenkarte": "storefront/sections/_block_visitenkarte.html",  # FB-33 стопка 21 (21b)
    "rueckruf": "storefront/sections/_block_rueckruf.html",  # FB-33 стопка 21 (21c2)
    "quick_links": "storefront/sections/_block_quick_links.html",  # FB-33 M2c
    "week_plan": "storefront/sections/_block_week_plan.html",  # FB-34.13
    "site_search": "storefront/sections/_block_site_search.html",  # FB-33 M5a
    # FB-33 стопка 21 (21d2): полосы страницы акций блоками
    "promo_featured": "storefront/sections/_block_promo_featured.html",
    "promo_ending": "storefront/sections/_block_promo_ending.html",
    "promo_upcoming": "storefront/sections/_block_promo_upcoming.html",
}


@register.filter(name="day_near")
def day_near(value, style="l"):
    """FB-34.35: «Freitag», а через неделю и дальше — «Freitag, 8.1.»: в пятницу одно имя дня
    читалось бы как сегодня. `style` — формат имени («l» или «D»)."""
    from datetime import datetime

    from django.utils import timezone
    from django.utils.formats import date_format

    if not value:
        return ""
    day = timezone.localdate(value) if isinstance(value, datetime) else value
    far = (day - timezone.localdate()).days >= 7
    return date_format(day, f"{style}, j.n." if far else style)


@register.filter(name="stars")
def stars_filter(n):
    """GK-6: 1..5 → «★★★★☆»; мусор/вне диапазона → '' (конфиг не раздуваем —
    строка считается на рендере, golden целы)."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return ""
    return "★" * n + "☆" * (5 - n) if 1 <= n <= 5 else ""


@register.filter(name="safe_href")
def safe_href(url):
    """Разрешить только `siteconfig.HREF_SCHEMES` и относительные ссылки; иначе '#'.

    C-блоки (напр. CTA-кнопка) хранят owner-задаваемый url; без проверки схемы
    владелец мог задать `javascript:...` → XSS на своей витрине при клике. Также
    режем protocol-relative `//host` (навигация на чужой сайт).

    FB-33 32g: браузер вырезает таб и перевод строки и читает `\\` как `/` — `/<TAB>/host`
    и `/\\host` тоже ведут на чужой сайт."""
    s = str(url or "").strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in s) or s[:2] in ("//", "/\\"):
        return "#"
    if s.lower().startswith(siteconfig.HREF_SCHEMES) or s.startswith(("/", "#", "?")):
        return s
    return "#"


_CSS_URL_UNSAFE = re.compile(r"[\x00-\x20\x7f'\"()\\<>]")


@register.filter(name="css_url")
def css_url(url):
    """FB-33 29g: адрес для `url('…')` в `style` — процент-кодирование символов выхода.

    Автоэкранирование даёт `&#x27;`, но браузер декодирует сущность в атрибуте ДО разбора
    CSS: `'`, `"`, `)`, `\\`, пробел и управляющие закрывали бы url() и дописывали свои
    свойства. Кодируем их в `%XX` (`%` не трогаем — уже кодированный адрес цел), обычный
    адрес — байт-в-байт; пусто/None → ""."""
    if not url:
        return ""
    return _CSS_URL_UNSAFE.sub(lambda m: f"%{ord(m.group(0)):02X}", str(url))


@register.filter(name="section_inks")
def section_inks(background):
    """FB-33 29-DR (M1 ревью a11y): секция со своим фоном `--sf-bg` на сайте с тёмными карточками — свои
    `--sf-muted`/`--sf-ok` (светлая секция — цвета слоя 28d, тёмная — `colors.muted_ink_on`/`ok_ink_on`),
    иначе действуют тёмные с `<body>` (#d1d5db на белом 1,5:1). Не `#rrggbb` → "" (как было)."""
    from apps.core import colors

    bg = background.strip() if isinstance(background, str) else ""
    if not colors._HEX.fullmatch(bg):
        return ""
    muted = colors.muted_ink_on(bg) or colors.MUTED_ON_LIGHT
    ok = colors.ok_ink_on(bg) or colors.OK_ON_LIGHT
    return f"--sf-muted:{muted};--sf-ok:{ok};"


@register.simple_tag
def default_date(days=1):
    """E5b «умные дефолты»: дата = сегодня + days (ISO YYYY-MM-DD) для предзаполнения
    date-search (Anreise = завтра, Abreise = +2 ночи) — «просто нажми Suchen».
    Поиск НЕ запускается: это лишь значение инпута, посетитель меняет свободно."""
    from datetime import timedelta

    from django.utils import timezone

    return (timezone.localdate() + timedelta(days=int(days))).isoformat()


@register.simple_tag
def deal_of_day():
    """Батч A (гастро-сплит, концепт 2026-07-27): «Angebot des Tages» для плитки
    hero — первая активная акция: recurrence=daily первой (это и есть «акция
    дня»), затем ближайшая по ends_at (NULL — в конец), затем свежайшая. None —
    плитки нет (fail-safe, hero остаётся 2-плиточным)."""
    from django.db.models import Case, F, IntegerField, Value, When

    from apps.promotions.models import Promotion

    return (
        Promotion.objects.filter(Promotion.on_sale_q())
        .annotate(
            daily_first=Case(
                When(recurrence=Promotion.DAILY, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
        )
        .order_by("daily_first", F("ends_at").asc(nulls_last=True), "-created_at")
        .first()
    )


@register.inclusion_tag("storefront/sections/_hero_tiles.html", takes_context=True)
def hero_tiles(context, widget):
    """Плитки-направления первого экрана из реестра `core.hero_tiles` (архетипы
    без кастомной ветки в `_hero_widget.html`). Неизвестный widget / нет
    активных модулей → пустой список → партиал ничего не рендерит."""
    from apps.core import hero_tiles as registry

    tenant = getattr(context.get("request"), "tenant", None) or context.get("tenant")
    if tenant is None:
        return {"tiles": []}
    if widget == registry.MENU_SET:
        # FB-33 M5a: плитки — верхний уровень меню витрины из контекста (второго разбора нет)
        return {"tiles": registry.menu_tiles(context.get("storefront_menu"))}
    deal = deal_of_day() if registry.needs_deal(widget) else None
    # FB-33 M3-5b: скрытые плашки и свои подписи блока «Schnellzugriff» (`quick_links_html`)
    hidden, labels = context.get("ql_hidden") or (), context.get("ql_labels") or {}
    return {"tiles": registry.tiles_for(widget, tenant, deal=deal, hidden=hidden, labels=labels)}


@register.inclusion_tag("storefront/sections/_hero_deal_card.html", takes_context=True)
def hero_deal_card(context):
    """DL-13 C1: «стеклянная» карточка первой активной акции в Vollbild-hero.
    Гейт: модуль promotions активен И есть живая акция — иначе пусто (партиал
    самогейтится, колонка грида схлопывается)."""
    from apps.core import modules

    tenant = getattr(context.get("request"), "tenant", None) or context.get("tenant")
    if tenant is None or not modules.is_module_active(tenant, "promotions"):
        return {"deal": None}
    return {"deal": deal_of_day()}


@register.simple_tag(takes_context=True)
def outlet_prices(context, section="") -> list:
    """FB-34 «Outlet»: ступени «Alles bis N €»; на странице спрашивают трижды — помним в запросе."""
    from apps.catalog.bargains import price_steps, quietly

    request = context.get("request")
    memo = getattr(request, "_outlet_prices", None)
    if memo is None:
        memo = {}
        if request is not None:
            request._outlet_prices = memo
    if section not in memo:
        memo[section] = quietly(price_steps, [], section)
    return memo[section]


@register.filter
def last_day(promo):
    """Последний день акции (конец «1.1. 00:00» — это «bis 31. Dezember»)."""
    from apps.catalog.bargains import last_day as day

    return day(promo)


@register.simple_tag
def outlet_find() -> dict | None:
    from apps.catalog.bargains import find_of_the_week, quietly

    return quietly(find_of_the_week, None)


@register.simple_tag
def outlet_few() -> list:
    from apps.catalog.bargains import few_left, quietly

    return quietly(few_left, [])


@register.inclusion_tag("storefront/sections/_hero_bento.html", takes_context=True)
def hero_bento(context):
    """DL-13 C2: плитки Bento-hero. Бренд-плитка (заголовок/текст/CTA) — всегда;
    остальные — по данным: акция дня (модуль promotions), первая категория с
    фото (модуль catalog), часы (структурные часы заданы), Newsletter (модуль
    promotions), рейтинг (внутренний или Google). Каждая выборка fail-safe —
    первый экран не должен падать из-за одной плитки."""
    from apps.core import modules

    request = context.get("request")
    tenant = getattr(request, "tenant", None) or context.get("tenant")
    out = {
        "request": request,  # inclusion_tag рендерит СВОЙ контекст — request не наследуется
        "site": context.get("site") or {},
        "primary_item": context.get("primary_item"),
        "lead": context.get("lead") or {},
        "deal": None,
        "category": None,
        "hours": None,
        "newsletter": False,
        "rating": None,
    }
    if tenant is None:
        return out
    if modules.is_module_active(tenant, "promotions"):
        try:
            out["deal"] = deal_of_day()
        except Exception:  # pragma: no cover — плитка не роняет главную
            out["deal"] = None
        out["newsletter"] = True
    if modules.is_module_active(tenant, "catalog"):
        try:
            from apps.catalog.models import Category

            out["category"] = next(
                (
                    c
                    for c in Category.objects.filter(is_active=True, parent__isnull=True).order_by(
                        "sort_order", "slug"
                    )[:12]
                    if c.image_url
                ),
                None,
            )
        except Exception:  # pragma: no cover
            out["category"] = None
    try:
        status = tenant.open_status()  # метод, не property (в шаблоне зовётся без скобок)
        if status is not None:
            out["hours"] = {"status": status, "today": tenant.todays_hours()}
    except Exception:  # pragma: no cover
        out["hours"] = None
    try:
        from apps.core.templatetags.seo import business_rating

        out["rating"] = business_rating()
    except Exception:  # pragma: no cover
        out["rating"] = None
    out["google_rating"] = getattr(tenant, "google_rating", None)
    out["google_rating_count"] = getattr(tenant, "google_rating_count", 0)
    # Стенд DL-13.4: 6 плиток в сетке 3×2 с бренд-плиткой на 2 ряда — шестая
    # (рейтинг) уезжала одна в третий ряд. Раскладка считается по числу
    # ДАТА-плиток: рейтинг живёт в бренд-плитке подписью, 4 плитки = 2×2 рядом
    # с брендом (2 ряда), 3 → последняя на 2 колонки, ≤2 → бренд в один ряд.
    n = sum(1 for k in ("deal", "category", "hours", "newsletter") if out.get(k))
    out["brand_rows"] = 2 if n >= 3 else 1
    out["brand_cols"] = 3 if n == 0 else (2 if n == 1 else 1)
    out["last_wide"] = n == 3
    return out


def _mosaik_product() -> dict | None:
    """Плитка товара: популярный с фото, иначе самый новый; цена — та же, что в карточке."""
    from apps.catalog.models import Product
    from apps.promotions.price_layer import attach_promos

    rows = Product.objects.filter(is_active=True).select_related("category")
    # фото — в JSON: берём небольшой запас свежих и выбираем первый с картинкой
    p = next(
        (
            x
            for x in rows.order_by("-is_featured", "-created_at")[:12]
            if (x.primary_image or {}).get("url") and not x.price_on_request and x.in_stock
        ),
        None,
    )
    if p is None:
        return None
    attach_promos([p], with_lowest=False)
    promo = p.promo_price is not None
    price = p.promo_price if promo else (p.price_from if p.has_variants else p.base_price)
    # базовая цена (PAngV) — от той цены, что показана
    base = None if p.has_variants else (p.promo.grundpreis if promo else p.grundpreis)
    return {
        "obj": p,
        "url": p.get_absolute_url(),
        "image": p.primary_image["url"],
        "price": price,
        "from": p.has_variants and p.price_varies,
        "base": base,
    }


def _mosaik_deal() -> dict | None:
    deal = deal_of_day()
    if deal is None:
        return None
    # процент объявляем только от законной цены сравнения (§ 11 PAngV) — как карточка акции
    # и вместе с ценой за 30 дней; скрытую скидку (mystery) не раскрываем
    shown = deal.has_discount and deal.discount_style != "mystery"
    pct = deal.discount_percent_display if shown else None
    return {
        "obj": deal,
        "title": deal.title_text,
        "lowest": deal.lowest_30d_display if pct else None,
        "url": reverse("storefront-promotion", args=[deal.pk]),
        "percent": f"−{pct} %" if pct else "",
    }


def _mosaik_category() -> dict | None:
    from apps.catalog.models import Category
    from apps.catalog.wegweiser import branch_counts

    tops = Category.objects.filter(is_active=True, parent__isnull=True).order_by(
        "sort_order", "slug"
    )
    cat = next((c for c in tops[:12] if c.tile_image_url), None)
    if cat is None:
        return None
    return {
        "obj": cat,
        "url": reverse("storefront-category", args=[cat.slug]),
        "image": cat.tile_image_url,
        "count": branch_counts().get(cat.slug, 0),
    }


def _mosaik_combo() -> dict | None:
    from apps.catalog.models import Combo

    rows = Combo.objects.filter(is_active=True, price__gt=0).order_by("sort_order", "name")
    combo = next((c for c in rows[:12] if c.primary_image_url), None)
    if combo is None:
        return None
    return {
        "obj": combo,
        "title": combo.name_localized(),
        "url": reverse("storefront-combo", args=[combo.pk]),
        "image": combo.primary_image_url,
        "price": combo.price,
        "per_person": combo.price_per_person,
    }


#: Плитки мозаики по порядку: вид → модуль, без которого её нет.
_MOSAIK_TILES = (
    ("product", "catalog"),
    ("deal", "promotions"),
    ("category", "catalog"),
    ("combo", "orders"),
)
#: Ширина плиток (из 5 колонок справа от заголовка) по их числу: 4 — два ряда 3+2 / 2+3.
_MOSAIK_SPANS = {
    1: ("col-span-2 lg:col-span-5 lg:row-span-2",),
    2: ("lg:col-span-5",) * 2,
    3: ("lg:col-span-3", "lg:col-span-2", "col-span-2 lg:col-span-5"),
    4: ("lg:col-span-3", "lg:col-span-2", "lg:col-span-2", "lg:col-span-3"),
}
#: Плитка акции там, где у Look нет своего выделения: белая слилась бы с белой страницей.
_MOSAIK_HIGHLIGHT = "#fde68a"


def _lookbook_sides(taken: str) -> list[dict]:
    """FB-34 («Lookbook»): два товара с фото по бокам арки. Первый ряд товаров стоит ниже на той же
    странице, поэтому берём следующих за ним; фото баннера не повторяем."""
    from apps.catalog.models import Product

    rows = Product.objects.filter(is_active=True).select_related("category")
    out = []
    for p in rows.order_by("-is_featured", "-created_at")[:12]:
        image = (p.primary_image or {}).get("url")
        if image and image != taken:
            out.append({"obj": p, "url": p.get_absolute_url(), "image": image})
    return out[4:6] if len(out) > 5 else out[:2]


@register.inclusion_tag("storefront/sections/_hero_mosaik.html", takes_context=True)
def hero_mosaik(context):
    """FB-34 D3: первый экран «Mosaik» — фото с заголовком и до четырёх плиток из данных.
    Сбой одной плитки не роняет главную: она выпадает, причина — в журнале."""
    from apps.core import colors, modules
    from apps.tenants import sitetemplates

    request = context.get("request")
    tenant = getattr(request, "tenant", None) or context.get("tenant")
    site, lead = context.get("site") or {}, context.get("lead") or {}
    look = (site.get("design") or {}).get("look", "")
    sides = []
    if look == "lookbook" and tenant:
        try:
            with transaction.atomic():
                sides = _lookbook_sides(lead.get("image") or "")
        except Exception:  # noqa: BLE001 — арки по бокам не роняют главную
            logger.exception("hero_mosaik: боковые фото не собрались")
    tiles = []
    # ссылка на функцию — при вызове: сборка плиток видна тестам и правится в одном месте
    makers = {
        "product": _mosaik_product,
        "deal": _mosaik_deal,
        "category": _mosaik_category,
        "combo": _mosaik_combo,
    }
    for kind, module in _MOSAIK_TILES:
        if look == "lookbook" or tenant is None or not modules.is_module_active(tenant, module):
            continue
        try:
            with transaction.atomic():
                tile = makers[kind]()
        except Exception:
            logger.warning("mosaik: плитка %s не собралась", kind, exc_info=True)
            continue
        if tile:
            tiles.append({"kind": kind, **tile})
    for tile, span in zip(tiles, _MOSAIK_SPANS.get(len(tiles), ()), strict=True):
        tile["span"] = span
    family = sitetemplates.get_look_family(look) or {}
    highlight = family.get("highlight") or _MOSAIK_HIGHLIGHT
    primary = context.get("primary_item")
    # ссылка баннера — только со своей подписью (правило `_hero_cta.html`)
    cta_url = (lead.get("href") or "") if lead.get("button_label") else ""
    landing = (
        primary.get("landing") if isinstance(primary, dict) else getattr(primary, "landing", "")
    )
    if not cta_url and landing:
        try:
            cta_url = reverse(landing)
        except NoReverseMatch:
            cta_url = ""
    label = primary.get("label") if isinstance(primary, dict) else getattr(primary, "label", "")
    cta_label = lead.get("button_label") or label
    return {
        "request": request,  # inclusion_tag рендерит свой контекст
        "shop_name": getattr(tenant, "name", ""),
        "lead": lead,
        "photo": lead.get("image"),
        "look": look,
        "sides": sides,
        "tiles": tiles,
        "cta_url": cta_url if cta_label else "",
        "cta_label": cta_label,
        "highlight": highlight,
        "highlight_ink": colors.ink_on(highlight),
    }


@register.inclusion_tag("storefront/_funnel_steps.html")
def funnel_steps(kind, current):
    """E5 «задача-первым»: прогресс-степпер воронки (Schritt N/M) — ведём клиента
    последовательно. kind = service|stay|event|order; current = 1-based шаг.
    Вне диапазона → пусто (партиал ничего не рендерит)."""
    from apps.core import funnels

    steps = funnels.funnel_steps(kind, current)
    return {"steps": steps, "total": len(steps), "current": current}


@register.simple_tag
def live_promo(pk):
    """UE1 (D2=LIVE): активная промо по pk или None — fail-safe к мусору/уда-
    лённой/неактивной (блок тогда пуст; цена/остаток всегда актуальны из БД)."""
    if not pk:
        return None
    from django.core.exceptions import ValidationError

    from apps.promotions.models import Promotion

    try:
        return Promotion.objects.filter(pk=pk, status="active").first()
    except (ValidationError, ValueError):
        return None


@register.simple_tag(takes_context=True)
def list_block(context, block):
    """LB-1: данные блока «Liste» — выборка источника + действующий вид.

    Конфиг берётся из контекста (`site`): на главной и в тегах блоков страниц он уже
    нормализован и учитывает черновик Студии (?preview=1), поэтому вид, унаследованный
    от типа или страницы, в превью совпадает с тем, что редактирует владелец. Без
    `site` (сторонний шаблон) — сохранённый конфиг тенанта.
    """
    from apps.core import list_blocks

    request = context.get("request")
    tenant = getattr(request, "tenant", None)
    data = block if isinstance(block, dict) else {}
    if not list_blocks.source_active(tenant, data):
        return {"items": []}
    site = context.get("site")
    cfg = site if isinstance(site, dict) and "sections" in site else None
    own_page = _own_page(context)
    if own_page is not None and own_page.state == "own":
        # FB-33 M6b1b (А-36): блок в копии наследует раскладку листинга из КОПИИ — конфиг
        # страницы объекта (тот же разбор, что у тега `page_blocks` этого запроса)
        cfg = _own_site(request, own_page)
    if cfg is None:
        cfg = siteconfig.normalize(tenant.site_config)
    # FB-29 R7: блок в узкой ширине (⅔, ½, ⅓) — столько колонок, сколько помещается
    row = context.get("b")
    width = row.get("width") if isinstance(row, dict) else ""
    if width in siteconfig._NARROW_COLS:
        layout = list_blocks.effective_view(cfg, data)["layout"]
        if not layout.get("scroll"):
            data = _narrow_list_data(data, width, int(layout.get("cols") or 0))
    # LB-3: та же выборка, что уже посчитала вьюха страницы акций (чипы Sprungleiste),
    # — из кэша запроса, а не вторым набором запросов.
    return list_blocks.resolve_for(request, cfg, data)


def _narrow_list_data(data: dict, width: str, cols: int) -> dict:
    """Данные блока «Liste» с числом колонок, которое помещается в его ширину."""
    cap = siteconfig._NARROW_COLS.get(width)
    if not cap or cols <= cap:
        return data
    return {**data, "cols": cap}


def _is_promo_list(block) -> bool:
    if siteconfig.cblock_type(block.get("key")) != "list":
        return False
    data = block.get("data") if isinstance(block.get("data"), dict) else {}
    return (data.get("source") or siteconfig.LIST_SOURCE_DEFAULT) == "promotions"


@register.simple_tag(takes_context=True)
def page_flow(context, host):
    """FB-32 S6c: поток строк страницы с постоянными разделами ({"page_flow", "tail_part"}) —
    тегом, а не во вьюхе: страницу «Kontakt» рендерят два пути (форма с ошибкой и GET).
    Пусто — прежняя разметка."""
    from apps.core import detail_parts, page_settings

    empty = {"page_flow": [], "tail_part": "after"}
    request = context.get("request")
    if getattr(request, "tenant", None) is None:
        return empty
    try:
        raw = _own_raw(request, page_settings.raw_config(request), _own_page(context))
        return detail_parts.flow_ctx(raw, host)
    except Exception:  # noqa: BLE001 — сбой превью не роняет страницу формы (как page_blocks)
        logger.warning("page_flow failed for %s", host, exc_info=True)
        return empty


@register.simple_tag(takes_context=True)
def page_blocks(context, page_key, part="after"):
    """UC6-7: C-блоки страницы (хост site_config.page_blocks[page_key]) —
    рендер как на главной (ряды узких блоков + _section_block: клик→лента,
    📷, инлайн работают). При ?preview=1 — черновик сессии (live-preview).

    LB-2: `part` — какая часть блоков листинга: "before" — над основным списком
    (до маркера `main`), "after" — под ним. Без маркера всё под списком, как раньше.
    Пунктирный якорь пустого хоста в превью рисует только "after" — иначе на пустой
    странице было бы два «＋»."""
    request = context.get("request")
    tenant = getattr(request, "tenant", None)
    if request is None or tenant is None:
        return ""
    # M21.11: один читатель «что показывать» с остальной витриной (черновик Студии,
    # превью шаблона кабинета, превью сохранённого `stand=saved`).
    from apps.core import page_settings

    try:
        raw = page_settings.raw_config(request)
    except Exception:  # noqa: BLE001 — превью не должно ронять витрину
        raw = tenant.site_config
    # FB-33 M6b1a: страница объекта со своей копией — общий хост вида из копии (страницу
    # кладёт в контекст вьюха; без неё — сохранённое/черновик, как прежде)
    own_page = _own_page(context)
    raw = _own_raw(request, raw, own_page)
    pb_own = bool(own_page) and own_page.state == "own" and page_key == own_page.shared_host
    # Аудит переводов 2026-08-13: блоки берём из ЛОКАЛИЗОВАННОГО конфига — раньше
    # тег читал их из голого normalize, и текст C-блоков страниц («Über uns»,
    # корзина) оставался немецким на любой локали даже при готовом оверлее.
    # ревью P5: один разбор конфига на запрос (деталь зовёт тег на каждый кусок блоков)
    cache_key = ("_pb_site", get_language())
    cached = getattr(request, "_page_blocks_site", None)
    if cached and cached[0] == cache_key and cached[1] is raw:
        site = cached[2]
    else:
        site = siteconfig.localize(siteconfig.normalize(raw), get_language())
        try:
            request._page_blocks_site = (cache_key, raw, site)
        except AttributeError:
            pass
    # FB-33 M5a: строки — через `page_rows` (умолчание страницы 404 считает она); у прочих
    # хостов тег получает уже выбранный хост, для них это прежнее чтение ключа
    stored = siteconfig.page_rows(site, page_key)
    above, below = siteconfig.split_at_main(stored)
    if isinstance(part, str) and part.startswith("ids:"):
        # FB-31 P5: кусок блоков детали между разделами (по id, в порядке хранения)
        wanted = set(part[4:].split(","))
        chunk = [b for b in stored if b.get("id") in wanted and b.get("enabled", True)]
        if not chunk and part != "ids:":
            return ""  # ревью P5: без пустого «＋» посреди страницы в превью
        above, below = [], chunk
        part = "after"
    before = part == "before"
    # FB-31 P0: встроенные строки-списки (блок «Kategorien» каталога) рисует сама страница
    # листинга в своих местах (шаг R2), не общий цикл блоков — иначе вид сайта сдвинулся бы.
    builtin = siteconfig.page_builtin_keys(page_key)
    blocks = [
        b
        for b in (above if before else below)
        if b.get("enabled", True) and b.get("key") not in builtin
    ]
    if context.get("pb_hide_promo_lists"):
        # LB-3 (план §12.4): на странице типа и в результатах поиска/фильтра блоки
        # «Liste» с акциями — композиция ОБЗОРА: там они дублировали бы выдачу.
        # Прочие блоки (текст, кнопка, товары) остаются, как раньше.
        blocks = [b for b in blocks if not _is_promo_list(b)]
    is_preview = bool(context.get("is_preview"))
    if not is_preview:
        blocks = _drop_empty_faq(blocks, page_key, context.get("site") or site, context, raw)
    # FB-33 M2h / M5a / стопка 14 E8: запреты блоков хоста — один вопрос с normalize и «+ Block»
    # (`banned_blocks`), для ВСЕХ хостов: «Suche» вне 404, блоки с формами на подтверждении.
    # Фильтр ДО проверки пустоты (ревью L2): у `FORMLESS_HOSTS` части `before` нет — 404 зовёт
    # тег без части, подтверждение кусками `ids:` (они идут как `after`), да и строк над
    # списком у них нет; плейсхолдер превью «＋» рисует только часть `after`, как прежде
    banned = siteconfig.banned_blocks(page_key)
    blocks = [b for b in blocks if b.get("key") not in banned]
    if not blocks and (before or not is_preview):
        return ""
    if page_key in siteconfig.FORMLESS_HOSTS:
        # FB-33 M2h (ПДн): на подтверждении блоки с полями ввода не рисуются, а остальные — с
        # ЧИСТЫМ контекстом: сделка и данные клиента вьюхи в блоки не попадают. FB-33 M5a: то
        # же на странице 404 (её отдают анониму на любом адресе — без форм и без cookie)
        if not blocks and not is_preview:
            return ""
        clean = {"pb_rows": siteconfig.group_block_rows(blocks), "pb_page_key": page_key}
        clean.update({"site": site, "is_preview": is_preview})
        return mark_safe(render_to_string("storefront/_page_blocks.html", clean, request=request))
    if pb_own and not blocks:
        return ""  # решение 19: на своей структуре нет пустого места «＋» Студии
    if pb_own and own_page.own_ids:
        # M6b1b: свои блоки («nur hier») и общие — отдельными кусками, как рисовал старый
        # путь (общий хост и хост объекта — два вызова тега): вид страницы после переноса
        # тот же (сторожа «born»)
        runs = _own_runs(blocks, own_page.own_ids)
        if len(runs) > 1:
            return mark_safe(
                "".join(
                    _pb_html(context, request, raw, site, page_key, run, own_page) for run in runs
                )
            )
    return mark_safe(
        _pb_html(context, request, raw, site, page_key, blocks, own_page if pb_own else None)
    )


def _own_runs(blocks, own_ids) -> list:
    """Подряд идущие куски: свои блоки копии отдельно от общих."""
    runs: list = []
    for block in blocks:
        mine = block.get("id") in own_ids
        if runs and runs[-1][0] == mine:
            runs[-1][1].append(block)
        else:
            runs.append((mine, [block]))
    return [run for _mine, run in runs]


def _pb_html(context, request, raw, site, page_key, blocks, own_page) -> str:
    """Один кусок блоков страницы — разметкой `_page_blocks.html`."""
    rows = siteconfig.group_block_rows(blocks)
    ctx = {**context.flatten(), "pb_rows": rows, "pb_page_key": page_key}
    if own_page is not None:
        ctx["pb_own"] = True
        ctx["pb_de"] = _untranslated_ids(own_page, blocks)
    # UC2-3(b): ссылочным секциям (faq_ref/…) нужен глобальный `site` — на
    # страницах его нет в контексте (в отличие от главной); отдаём тот же
    # локализованный конфиг, НЕ переопределяя, если вьюха уже положила свой.
    ctx.setdefault("site", site)
    ctx.setdefault("pb_raw", raw)  # FB-33 M2b-2b: черновик своих вопросов в превью
    return _render_part(context, "storefront/_page_blocks.html", ctx)


#: FB-33 M6b1b (долг M6b1a): контекст части уже несёт вывод контекст-процессоров страницы
_PROCESSED = "_sf_processed"


def _render_part(context, template_name: str, ctx: dict) -> str:
    """Кусок витрины (блок, ряд блоков, баннер, плитки) — контекстом страницы. Внутри
    `RequestContext` (или куска, нарисованного из него) процессоры уже отработали, и их
    значения — в `ctx` (`flatten`): кусок рисуется без `request`, чтобы процессоры
    (`Membership.count`, модули, портал…) не шли заново на каждый блок. Вне его (сторонний
    шаблон, тест с `Context`) — как прежде, `render_to_string(request=…)`."""
    from django.template import RequestContext
    from django.template.loader import get_template

    if isinstance(context, RequestContext) or ctx.get(_PROCESSED):
        return get_template(template_name).render({**ctx, _PROCESSED: True})
    return render_to_string(template_name, ctx, request=context.get("request"))


def _own_site(request, own_page):
    """Нормализованный и локализованный конфиг страницы объекта — памяткой тега
    `page_blocks` (`request._page_blocks_site`), без повторного разбора на каждый блок."""
    raw = _own_raw(request, _shown_raw(request), own_page)
    cache_key = ("_pb_site", get_language())
    cached = getattr(request, "_page_blocks_site", None)
    if cached and cached[0] == cache_key and cached[1] is raw:
        return cached[2]
    site = siteconfig.localize(siteconfig.normalize(raw), get_language())
    try:
        request._page_blocks_site = (cache_key, raw, site)
    except AttributeError:
        pass
    return site


def _structure_host(request, own_page) -> str:
    """FB-33 M6b1b: хост блоков страницы категории или группы с отметкой (`v`): у своей копии —
    общий хост вида (строки копии в нём — `detail_parts.page_config`); у наследующей — тот же
    общий хост, что у не тронутой без своей схемы («Alle Kategorien» / «Alle
    Angebotsgruppen», иначе каталог / обзор)."""
    from apps.core import object_structure

    if own_page.state == object_structure.STATE_OWN:
        return own_page.shared_host
    raw = _shown_raw(request) or {}
    if own_page.ref.kind == "category":
        return siteconfig.shared_category_host(raw)
    return siteconfig.shared_promo_group_host(raw)


def _own_page(context):
    """Эффективная страница объекта, которую вьюха положила в контекст (`own_page`), или None."""
    from apps.core import object_structure

    page = context.get("own_page") if hasattr(context, "get") else None
    return page if isinstance(page, object_structure.OwnPage) else None


def _own_raw(request, raw, own_page):
    """Конфиг страницы объекта — одной памяткой запроса с вьюхой
    (`detail_parts.request_page_config`)."""
    from apps.core import detail_parts

    return detail_parts.request_page_config(request, raw, own_page)


def _untranslated_ids(own_page, blocks) -> set:
    """FB-33 M6 (вопрос 36): блоки копии, чей текст на языке посетителя не переведён, —
    показаны по-немецки и помечаются `lang="de"` (WCAG 3.1.2)."""
    from django.conf import settings

    base = settings.LANGUAGE_CODE[:2]
    loc = (get_language() or base)[:2]
    if loc == base:
        return set()
    done = own_page.i18n.get(loc) if loc in siteconfig.overlay_locales() else None
    done = done if isinstance(done, dict) else {}
    out = set()
    for b in blocks:
        data = b.get("data") if isinstance(b.get("data"), dict) else {}
        if b.get("id") and _has_text(data) and not (done.get(b["id"]) or {}).get("data"):
            out.add(b["id"])
    return out


def _has_text(value, depth: int = 0) -> bool:
    """Есть ли в данных блока переводимый текст — и во вложенных списках (вопросы FAQ,
    пункты): то же правило поля, что у оверлея переводов (`siteconfig._split_node`)."""
    if depth > _TEXT_DEPTH:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(
            siteconfig._is_translatable_field(k) and _has_text(v, depth + 1)
            for k, v in value.items()
        )
    if isinstance(value, list):
        return any(_has_text(item, depth + 1) for item in value)
    return False


#: глубина обхода данных блока (`object_structure.MAX_DEPTH` — потолок формата копии)
_TEXT_DEPTH = 8


def _drop_empty_faq(blocks: list, page_key, site, context=None, raw=None) -> list:
    """FB-33 M2b-2a: на детальной блок FAQ без общих вопросов не рисуется совсем — ни обёртки,
    ни места в ряду узких блоков (фильтр ДО `group_block_rows`). В превью он остаётся.
    FB-33 M2b-2b: по каждому блоку и его источнику — блок своих вопросов объекта без вопросов
    (`object_faq.drop_empty`) тоже не рисуется."""
    from apps.core import faq_views, object_faq

    if context is not None:
        blocks = object_faq.drop_empty(blocks, context, page_key, raw)
    if not faq_views.is_detail_host(page_key):
        return blocks
    faq = site.get("faq") if isinstance(site, dict) else getattr(site, "faq", None)
    if any(isinstance(f, dict) and (f.get("q") or f.get("a")) for f in faq or ()):
        return blocks  # записи с пустыми вопросом и ответом — всё равно пустой FAQ
    return [
        b for b in blocks if b.get("key") != "faq_ref" or object_faq.is_object_source(b.get("data"))
    ]


def _salon_tail(request) -> str:
    """Метка портала для ссылок главной. Адрес без параметров лежит в кэше страниц: метка из
    Referer одного гостя ушла бы в ссылки всем."""
    from apps.booking.public_views import _flow_qs

    return _flow_qs(request, False) if request.GET else ""


def _salon_layout(context, *only) -> bool:
    from apps.tenants.sitetemplates import SALON_LAYOUTS

    layouts = only or SALON_LAYOUTS
    return context.get("storefront_layout") in layouts and context.get("request") is not None


@register.simple_tag(takes_context=True)
def salon_prices(context, site):
    """FB-34.50.3: прайс главной для первого экрана и блока услуг — один расчёт на страницу.
    None — другое устройство, записи или услуг нет: блоки рисуются как обычно."""
    from apps.booking import salon_start
    from apps.core.storefront_state import booking_active

    if not _salon_layout(context, "salon_preise"):
        return None
    request = context["request"]
    if not hasattr(request, "_salon_prices"):
        hero = any(s.get("key") == "hero" and s.get("enabled") for s in site.get("sections") or [])
        with_start = hero and site.get("hero_style") == "split"
        active = booking_active(request.tenant)
        data = None
        if active:
            data = salon_start.context(request, tail=_salon_tail(request), with_start=with_start)
        request._salon_prices = data
    return request._salon_prices


@register.simple_tag(takes_context=True)
def salon_menu(context, item):
    """FB-34.50.3: содержимое раздела меню, который ведёт на прайс; у других разделов — None."""
    from django.urls import reverse

    if not _salon_layout(context):
        return None
    if item.get("url") == reverse("storefront-team"):
        return _salon_menu_team(context, item)
    if item.get("url") == reverse("storefront-arbeiten"):
        return _salon_menu_works(context, item)
    if item.get("url") != reverse("storefront-termin"):
        return None
    # свои подпункты владельца важнее; второй такой же пункт — обычная ссылка
    if item.get("children") or getattr(context["request"], "_salon_menu_shown", False):
        return None
    from apps.booking import salon_start
    from apps.core.storefront_state import booking_active

    tenant = context["request"].tenant
    found = None
    if booking_active(tenant):
        if _salon_layout(context, "salon_auszeit"):
            from apps.booking import salon_time

            found = salon_time.menu(tenant)
        else:
            found = salon_start.menu(tenant)
    context["request"]._salon_menu_shown = found is not None
    return found


def _salon_menu_team(context, item):
    """FB-34.50.9: раздел «Team» в панели — люди и «кто что умеет»; только в устройстве «Team»."""
    request = context["request"]
    if not _salon_layout(context, "salon_team") or item.get("children"):
        return None
    if getattr(request, "_salon_menu_team_shown", False):
        return None
    from django.utils.translation import get_language

    from apps.booking import salon_team as engine
    from apps.core.storefront_state import booking_active
    from apps.tenants import siteconfig

    if not booking_active(request.tenant):
        return None
    site = siteconfig.localize(siteconfig.normalize(_shown_raw(request)), get_language())
    found = engine.menu(site.get("team"), request.tenant)
    request._salon_menu_team_shown = found is not None
    return found


def _salon_menu_works(context, item):
    """FB-34.50.13: раздел «Arbeiten» в панели — сами работы по видам."""
    from apps.booking import salon_works
    from apps.core.storefront_state import booking_active

    request = context["request"]
    shown = getattr(request, "_salon_menu_works_shown", False)
    if shown or item.get("children") or not _salon_layout(context, "salon_arbeiten"):
        return None
    found = salon_works.menu(request.tenant) if booking_active(request.tenant) else None
    request._salon_menu_works_shown = found is not None
    return found


def _salon_heute(context, site) -> list:
    """Услуги под доской — один расчёт на страницу; пусто — доски на этой главной нет."""
    from apps.booking import today_free
    from apps.core.storefront_state import booking_active

    if not _salon_layout(context, "salon_heute") or not today_free.on_home(site):
        return []
    request = context["request"]
    if not hasattr(request, "_salon_heute"):
        active = booking_active(request.tenant)
        request._salon_heute = today_free.features(request.tenant) if active else []
    return request._salon_heute


@register.simple_tag(takes_context=True)
def salon_heute(context, site):
    """FB-34.50.6: первый экран «Heute frei»: {"heute": доска или None, "tail": метка портала}.
    Доска — только для адреса с выбором: он обходит кэш. None — другое устройство или записывать
    не на что."""
    if not _salon_heute(context, site):
        return None
    from apps.booking import today_free

    request = context["request"]
    tail = _salon_tail(request)
    asked = any(request.GET.get(name) for name in ("tag", "slot", "zeiten"))
    return {"heute": today_free.page(request, tail=tail) if asked else None, "tail": tail}


@register.simple_tag(takes_context=True)
def salon_team(context, site):
    """FB-34.50.8: люди и «кто что умеет» для главной «Team» — без времени, один расчёт на
    страницу. None — другое устройство или записаться не к кому: блоки рисуются как обычно."""
    if not _salon_layout(context, "salon_team"):
        return None
    from apps.booking import salon_team as engine
    from apps.core.storefront_state import booking_active

    request = context["request"]
    if not hasattr(request, "_salon_team"):
        active = booking_active(request.tenant)
        request._salon_team = engine.home(site.get("team"), request.tenant) if active else None
    return request._salon_team


@register.simple_tag(takes_context=True)
def salon_auszeit(context, site):
    """FB-34.50.10: ступени времени и что в них помещается — без свободных часов, один расчёт на
    страницу. None — другое устройство или записаться не на что."""
    if not _salon_layout(context, "salon_auszeit"):
        return None
    from apps.booking import salon_time
    from apps.core.storefront_state import booking_active

    request = context["request"]
    if not hasattr(request, "_salon_auszeit"):
        asked, tail = request.GET.get("zeit", ""), _salon_tail(request)
        active = booking_active(request.tenant)
        data = salon_time.home(request.tenant, asked, tail=tail) if active else None
        if data:  # блока услуг в нашем виде нет — ступени ведут на страницу услуг
            data["inline"] = any(
                s.get("key") == "services" and s.get("enabled") and not s.get("style")
                for s in site.get("sections") or []
            )
        request._salon_auszeit = data
    return request._salon_auszeit


@register.simple_tag(takes_context=True)
def salon_arbeiten(context, site):
    """FB-34.50.13: работы для главной — без времени, один расчёт на страницу. None — другое
    устройство или показать нечего: блоки рисуются как обычно."""
    if not _salon_layout(context, "salon_arbeiten"):
        return None
    from apps.booking import salon_works
    from apps.core.storefront_state import booking_active

    request = context["request"]
    if not hasattr(request, "_salon_arbeiten"):
        tenant, data = request.tenant, None
        if booking_active(tenant):
            data = salon_works.home(tenant, tail=_salon_tail(request))
        if data:  # «прислать своё фото» — обычная заявка, если владелец принимает в ней снимки
            from apps.core import form_spec

            photos = form_spec.mode_of(site, "anfrage", "photos") != form_spec.OFF
            data["own_photo"] = photos and tenant.is_module_active("jobs")
        request._salon_arbeiten = data
    return request._salon_arbeiten


@register.simple_tag(takes_context=True)
def salon_team_page(context, site):
    """FB-34.50.8: страница команды «Team»; вид, который выбрал владелец, сильнее."""
    if not _salon_layout(context, "salon_team") or (context.get("section_row") or {}).get("style"):
        return None
    from apps.booking import salon_start
    from apps.booking import salon_team as engine
    from apps.core.storefront_state import booking_active

    request = context["request"]
    if not booking_active(request.tenant):
        return None
    known = salon_start.times_allowed(request, picked=True)
    data = engine.page(
        site.get("team"), request.tenant, request.GET.get("kann", ""), with_times=known
    )
    return {**data, "times_known": known} if data["bookable"] else None


@register.simple_tag
def lang_span(text, lang=""):
    """Имя внутри переведённой фразы с пометкой языка: в `blocktrans` разметку не вложить."""
    from django.utils.html import format_html

    return format_html('<span lang="{}">{}</span>', lang, text) if lang else text


@register.simple_tag
def salon_dial(times):
    """FB-34.50.7: циферблат рядом со временем — только рисунок: выбирают в списке."""
    from apps.booking import today_free

    return today_free.dial(times)


@register.simple_tag(takes_context=True)
def salon_features(context, site):
    """FB-34.50.6: услуги под доской; пусто — другое устройство."""
    return _salon_heute(context, site)


@register.simple_tag(takes_context=True)
def salon_people(context, team):
    """FB-34.50.3: люди команды с записью — без времён: страница уходит в кэш."""
    from apps.booking import salon_start

    if not _salon_layout(context):
        return None
    return salon_start.people(team, context["request"].tenant, with_free=False)


@register.simple_tag(takes_context=True)
def salon_cards(context):
    """FB-34.50.3: карточки «штампы» и «сертификат» — только то, что у бизнеса включено."""
    if not _salon_layout(context):
        return None
    from apps.core import modules
    from apps.loyalty import gift
    from apps.loyalty.models import LoyaltyProgram
    from apps.loyalty.public_views import gift_purchase_active

    tenant = context["request"].tenant
    program = None
    if modules.is_module_active(tenant, "loyalty"):
        program = LoyaltyProgram.objects.filter(is_active=True).order_by("label").first()
    gift_from = gift.MIN_CENTS // 100 if gift_purchase_active(tenant) else 0
    if program is None and not gift_from:
        return None
    from apps.booking.price_menu import lang_of

    return {
        "program": program,
        "label_lang": lang_of(program, "label") if program is not None else "",
        "reward_lang": lang_of(program, "reward_label") if program is not None else "",
        # больше дюжины клеток не рисуем — число стоит в тексте
        "cells": range(1, program.stamps_required + 1)
        if program is not None and program.stamps_required <= 12
        else [],
        "gift_from": gift_from,
    }


@register.simple_tag(takes_context=True)
def team_members(context, team):
    """FB-34.11: люди блока «Команда»; у связанного с мастером записи — `booking`
    (услуги и «frei ab», `apps/booking/team_link.py`). Связей нет — тот же список."""
    from apps.booking import team_link

    return team_link.members(team, getattr(context.get("request"), "tenant", None))


@register.simple_tag(takes_context=True)
def form_field_modes(context, form):
    """FB-33 M2i: какие поля формы `form` спрашивать, какие обязательны и их подписи
    (`apps.core.form_spec.view`). Без настроек — прежний состав формы (замки M2i-0)."""
    from apps.core import form_spec

    request = context.get("request")
    tenant = getattr(request, "tenant", None)
    if tenant is None:
        return form_spec.view({}, form)
    shown = form_spec.view(_form_site(request, tenant), form)
    back = context.get("form_back")
    if back and form == "anfrage":  # FB-34.80.1: ответы на свои вопросы после отказа
        for q in shown["custom"]:
            q["value"] = back["values"].get(q["id"], "")
            q["err"] = back["errors"].get(q["id"], "")
            q["focus"] = q["id"] == back["focus"]
    return shown


@register.simple_tag(takes_context=True)
def back_attrs(context, key, only="", described=""):
    """FB-34.80.1: поле заявки после отказа — введённое значение и пометка ошибки (`form_back`
    вьюхи `jobs.public_views.anfrage`). `only="error"` — значение рисует сам шаблон; `described` —
    id подсказки у поля (второй `aria-describedby` рядом с тегом браузер отбросит). Без отказа
    и подсказки — пусто: разметка чистой формы прежняя."""
    back = context.get("form_back")
    hint = format_html(' aria-describedby="{}"', described) if described else mark_safe("")
    if not back:
        return hint
    out = mark_safe("")
    value = back["values"].get(key)
    if value and only != "error":
        out = format_html(' value="{}"', value)
    if key in back["errors"]:
        ids = f"anfrage-{key}-err {described}".strip()
        out += format_html(' aria-invalid="true" aria-describedby="{}"', ids)
        if key == back["focus"]:
            out += mark_safe(" autofocus")
        return out
    return out + hint


@register.simple_tag(takes_context=True)
def back_hidden(context):
    """Ответы на вопросы, которые владелец удалил, пока форма была открыта."""
    back = context.get("form_back")
    if not back:
        return ""
    return format_html_join("", '<input type="hidden" name="{}" value="{}">', back["gone"])


@register.simple_tag(takes_context=True)
def back_error(context, key):
    """Текст ошибки под полем заявки; у фото — ещё и просьба выбрать файлы заново."""
    back = context.get("form_back")
    if not back:
        return ""
    out = mark_safe("")
    if key in back["errors"]:
        out = format_html(
            '<p id="anfrage-{}-err" class="mt-1 text-sm text-red-700">{}</p>',
            key,
            back["errors"][key],
        )
    if key == "photos" and back["photos_again"]:
        out += format_html(
            '<p class="mt-1 text-sm text-gray-700" data-photos-again>{}</p>',
            _(
                "Bitte wählen Sie Ihre Fotos noch einmal aus: höchstens %(n)s, je bis %(mb)s MB, "
                "zusammen bis %(sum)s MB."
            )
            % {"n": back["max_photos"], "mb": back["max_mb"], "sum": back["max_sum_mb"]},
        )
    return out


def _form_site(request, tenant) -> dict:
    """Нормализованный конфиг формы заявки — с учётом превью (FB-33 M2i-5: черновик вкладки
    «Felder» `?preview=1&aufbau=anfrage` — через `page_settings.raw_config`, единый читатель
    витрины). Одна нормализация на запрос: форма бывает и в блоке, и в модалке, и на странице."""
    site = getattr(request, "_form_fields_site", None)
    if site is None:
        from apps.core import page_settings

        raw = page_settings.raw_config(request) if hasattr(request, "GET") else None
        site = siteconfig.normalize(raw if raw is not None else tenant.site_config)
        try:
            request._form_fields_site = site
        except AttributeError:  # неизменяемая заглушка запроса — без кеша
            pass
    return site


@register.simple_tag(takes_context=True)
def anfrage_event_choices(context):
    """AF-1 + аудит переводов 2026-08-13: пары (value, подпись) для «Art der
    Veranstaltung».

    value ОСТАЁТСЯ немецким (базовый список): вьюха `/anfrage/` валидирует
    присланное значение по `site_config["anfrage"]["event_types"]` fail-closed и
    кладёт его в `Job.event_type` — запись бизнеса, как и снимок заказа в I18N-10,
    живёт на базовом языке. Переводится ТОЛЬКО показ — FB-33 M2i-5b: по тексту варианта
    (`form_spec.event_type_choices`), старый позиционный оверлей — запасной путь.
    """
    request = context.get("request")
    tenant = getattr(request, "tenant", None)
    if tenant is None:
        return []
    from apps.core import form_spec

    cfg = _form_site(request, tenant)  # FB-33 M2i-5: превью черновика — как и поля формы
    return form_spec.event_type_choices(cfg, get_language())


@register.simple_tag(takes_context=True)
def finder_home(context):
    """FD-2: данные секции Finder главной — {enabled, question(первый вопрос)}.

    Секция — ОПЦИЯ: рендер только при включённом Finder (apps.core.finder.enabled);
    выключен → партиал показывает подсказку ТОЛЬКО в превью билдера."""
    request = context.get("request")
    tenant = getattr(request, "tenant", None)
    if tenant is None:
        return {"enabled": False}
    from apps.core import finder as finder_mod

    if not finder_mod.enabled(tenant):
        return {"enabled": False}
    tree = finder_mod.tree_for(tenant)
    return {"enabled": True, "question": tree[0] if tree else None}


@register.simple_tag(takes_context=True)
def category_blocks(context, category_host="", part="after"):
    """FB-27 R7 (решение владельца Q2): своя схема категории ЗАМЕНЯЕТ блоки каталога на
    её странице. Своей схемы нет (хост пуст) — страница показывает блоки каталога."""
    host = "catalog"
    request = context.get("request")
    own_page = _own_page(context) if category_host else None
    if own_page is not None and own_page.ref.kind == "category" and own_page.state != "legacy":
        # FB-33 M6b1b (А-4): своя копия — общий хост вида, строки копии кладёт конфиг страницы;
        # наследующая — общие блоки, старый хост `catalog:<slug>` не читается
        return page_blocks(context, _structure_host(request, own_page), part)
    if category_host and request is not None:  # корень каталога — без лишней нормализации
        from apps.core import page_settings

        try:
            raw = page_settings.raw_config(request)
        except Exception:  # noqa: BLE001 — превью не должно ронять витрину
            raw = getattr(getattr(request, "tenant", None), "site_config", None)
        cfg = siteconfig.normalize(raw)
        if siteconfig.has_own_schema(cfg, category_host):
            host = category_host
        else:
            # FB-30.16 R5: общие блоки «Alle Kategorien», если сохранены; иначе каталог
            host = siteconfig.shared_category_host(cfg)
    return page_blocks(context, host, part)


@register.simple_tag(takes_context=True)
def promo_blocks(context, group_key="", part="after"):
    """FB-31 P3 R6: блоки страниц акций. Обзор — свои; страница группы — своя схема
    группы, иначе «Alle Angebotsgruppen», иначе блоки обзора (как до R6)."""
    host = "promos"
    request = context.get("request")
    own_page = _own_page(context) if group_key else None
    if own_page is not None and own_page.ref.kind == "promo_group" and own_page.state != "legacy":
        # FB-33 M6b1b (А-5): как у категории — хост `promo_group:<md5>` у группы с `v` мёртв
        return page_blocks(context, _structure_host(request, own_page), part)
    if group_key and request is not None:
        from apps.core import page_settings

        try:
            raw = page_settings.raw_config(request)
        except Exception:  # noqa: BLE001 — превью не должно ронять витрину
            raw = getattr(getattr(request, "tenant", None), "site_config", None)
        cfg = siteconfig.normalize(raw)
        own = siteconfig.promo_group_host(group_key)
        if own and own in (cfg.get("page_blocks") or {}):
            host = own
        else:
            host = siteconfig.shared_promo_group_host(cfg)
    return page_blocks(context, host, part)


def _place_rows(context, request, kind, obj) -> list:
    """Строки страницы, в которых ищется блок-место «Banner dieser Seite» (А-6). Страница с
    отметкой (`v`) — строки её эффективной страницы под общим хостом вида (у своей — копия);
    мёртвые хосты `<kind>:<hex>` / `catalog:<slug>` не читаются. Не тронутая — как прежде:
    своя схема категории либо каталог; у объекта — общий хост и его свои блоки (R5)."""
    from apps.core import object_structure

    own = {"promotion": "promo"}.get(kind, kind)
    own_page = _own_page(context)
    mine = (
        own_page is not None
        and own_page.ref.kind == own
        and str(own_page.ref.key) == str(getattr(obj, "pk", ""))  # страница этого объекта
        and own_page.state != object_structure.STATE_LEGACY
    )
    if mine and own_page.state == object_structure.STATE_OWN:
        return list(own_page.rows)  # своя копия — без чтения конфига
    raw = _shown_raw(request) or {}
    if mine:
        host = own_page.shared_host
        if kind == "category":
            host = siteconfig.shared_category_host(raw)
        return siteconfig.page_rows(siteconfig.normalize(raw), host)
    config = siteconfig.normalize(raw)
    if kind == "category":
        mine = siteconfig.category_host(getattr(obj, "slug", ""))
        hosts = [mine if siteconfig.has_own_schema(config, mine) else "catalog"]
    else:  # блок-место — в блоках типа страницы либо в своих блоках объекта (R5)
        hexed = getattr(getattr(obj, "pk", None), "hex", "")
        # вид объекта: акция — «promo»; тип страницы: тур делит его с событием
        from apps.core import site_schema

        shared = site_schema.OBJECT_PAGE_TYPES.get(own, own)
        hosts = [f"{shared}_detail", f"{own}:{hexed}"]
    blocks = config.get("page_blocks") or {}
    return [row for host in hosts for row in blocks.get(host) or []]


@register.simple_tag(takes_context=True)
def place_banners(context, kind, obj):
    """FB-29.2c: баннеры, которым эта страница задана в «Wo zeigen» (категория, товар,
    услуга, акция; 23b — листинг `"katalog" "<код>"` и своя страница `"seite" page|"<slug>"`).
    Рисует тот же блок, что «Banner» в схеме: один баннер — баннер,
    несколько — слайдер. Баннеров нет — пусто."""
    from apps.core import banners

    request = context.get("request")
    key = banners.place_key(kind, obj) if request else ""
    if not key:
        return ""
    picks = banners.picks_for_place(key)
    if not picks:
        return ""
    # S6: место баннеров задаёт структура — блок «Banner» с источником «баннеры этой
    # страницы». Стоит такой блок — это место по умолчанию молчит. Структуру читаем,
    # только когда баннеры для страницы есть (обычная страница — один запрос, без разбора).
    # 23b: у «Katalog»/«Seite» блока-места нет (`site_schema.place_capable` их хосты не
    # предлагает) — баннер стоит на месте по умолчанию
    if kind in banners.OBJECT_PLACE_TYPES:
        if banners.place_block_present(_place_rows(context, request, kind, obj)):
            return ""
    # `auto_place`: баннер стоит здесь сам, блока в схеме нет — без меток правки Студии
    block = {"pick": picks, "height": "sm", "arrows": len(picks) > 1, "auto_place": True}
    ctx = {**context.flatten(), "block": block, "is_preview": False}
    html = _render_part(context, "storefront/sections/_block_banner.html", ctx)
    return mark_safe(html)


@register.simple_tag(takes_context=True)
def object_blocks(context, kind, obj, part="after"):
    """FB-29.4b: СВОИ блоки объекта (товар, услуга) — только на его странице. Стоят под
    общими блоками страницы либо (R3, выбор на вкладке объекта) над ними: шаблон зовёт
    тег с обеих сторон, рисует та, что выбрана. Блоков нет — пусто."""
    from apps.core import detail_parts, object_structure, page_settings

    request = context.get("request")
    host = object_structure.object_host(kind, obj)
    if not host or request is None:
        return ""
    if object_structure.state_of(obj) != object_structure.STATE_LEGACY:
        return ""  # FB-33 M6: у наследующей и своей страницы старого хоста объекта нет
    try:
        raw = page_settings.raw_config(request)
    except Exception:  # noqa: BLE001 — превью не должно ронять витрину
        logger.warning("object_blocks: raw_config failed, using saved config", exc_info=True)
        raw = getattr(getattr(request, "tenant", None), "site_config", None)
    if not ((raw or {}).get("page_blocks") or {}).get(host):
        return ""
    # FB-31 P5 R8: свои блоки стоят между разделами (строки разделов в схеме объекта) —
    # здесь только хвост после последнего раздела; остальное рисует поток тела
    tail = detail_parts.own_tail(raw, kind, obj)
    if tail is not None:
        return page_blocks(context, host, tail) if tail and part != "before" else ""
    if (part == "before") != object_structure.blocks_first(obj, kind):
        return ""
    return page_blocks(context, host)


def _shown_raw(request):
    """Показываемый сырой конфиг: черновик в превью (`page_settings.raw_config`, «Vorschau»
    окна видит перевод до «Speichern»), иначе сохранённый."""
    from apps.core import page_settings

    tenant = getattr(request, "tenant", None)
    try:
        return page_settings.raw_config(request)
    except Exception:  # noqa: BLE001 — превью не должно ронять витрину
        logger.warning("siteui: raw_config failed, using saved config", exc_info=True)
        return getattr(tenant, "site_config", None) or {}


@register.simple_tag(takes_context=True)
def page_seo(context, host):
    """FB-27 «Seiten»: свои заголовок, описание и noindex текстовой страницы (`{}` — нет).
    Стопка 16 T1b: заголовок и описание — на языке посетителя (перевод окна по полю, без
    него — немецкое), `noindex` — из базы; в превью — из черновика."""
    from django.utils.translation import get_language

    from apps.core import content_pages

    request = context.get("request")
    if request is None:
        return {}
    # ревью D2: тег стоит в трёх блоках шаблона (title, description, robots) — одно чтение
    # (и одно предупреждение о битом оверлее) на запрос; копия — шаблон не правит запись
    key = (host or "", get_language() or "")
    memo = getattr(request, "_page_seo_memo", None)
    if memo is None:
        memo = {}
        request._page_seo_memo = memo
    if key not in memo:
        memo[key] = content_pages.page_seo(
            getattr(request, "tenant", None), key[0], locale=key[1], config=_shown_raw(request)
        )
    return dict(memo[key])


@register.simple_tag(takes_context=True)
def usp_lang(context, index, field="label"):
    """Стопка 16 T1b (долг T1a, a11y №14, WCAG 3.1.2): у пункта полосы доверия без перевода на
    язык посетителя — ` lang="de"` (показан немецкий), с переводом — пусто."""
    return item_lang(context, "usp_bar", index, field)


@register.simple_tag(takes_context=True)
def item_lang(context, section, index, field):
    """Стопка 16 T6 (a11y №14): у пункта списка `section` (шаги, команда, отзывы, полоса
    доверия) без перевода поля `field` на язык посетителя — ` lang="de"`, с переводом — пусто.
    Одно правило с `usp_lang`: позиционный оверлей `i18n.<язык>.<секция>` показываемого конфига."""
    from django.conf import settings
    from django.utils.html import format_html
    from django.utils.translation import get_language

    from apps.tenants import siteconfig

    base = settings.LANGUAGE_CODE[:2]
    loc = (get_language() or base)[:2]
    request = context.get("request")
    if loc == base or request is None:
        return ""
    raw = _shown_raw(request)
    root = raw.get("i18n") if isinstance(raw, dict) else None
    node = root.get(loc) if isinstance(root, dict) else None
    rows = node.get(str(section)) if isinstance(node, dict) else None
    try:
        entry = rows[int(index)] if isinstance(rows, list) else None
    except (IndexError, TypeError, ValueError):
        entry = None
    text = entry.get(field) if isinstance(entry, dict) else None
    if isinstance(text, str) and text.strip() and loc in siteconfig.overlay_locales():
        return ""
    return format_html(' lang="{}"', base)


@register.filter
def has_page_block(site, spec) -> bool:
    """FB-27 R6: стоит ли на странице включённый блок типа (`"хост:тип"`). «Über uns» не
    рисует свою фикс-карточку контактов, если владелец поставил блок «Kontakt» сам.
    `"хост:@семья"` — блок семьи в любом виде (`block_catalog.family_blocks`; ревью 21b:
    после смены «Karte» → «Visitenkarte» встроенная карточка не возвращается дублем)."""
    from apps.core import block_catalog

    host, _sep, key = str(spec).partition(":")
    keys = block_catalog.family_blocks(key[1:]) if key.startswith("@") else frozenset({key})
    blocks = (site.get("page_blocks") or {}).get(host, []) if isinstance(site, dict) else []
    return any(
        isinstance(b, dict) and b.get("key") in keys and b.get("enabled", True) for b in blocks
    )


@register.simple_tag(takes_context=True)
def page_title(context, host):
    """FB-33 M2d: свой заголовок и вступление страницы ({title, intro, center, custom});
    пусто — прежний текст шаблона. Читает контекст витрины (черновик в превью, язык
    посетителя — `storefront_page_titles`)."""
    from apps.core import page_title as _page_title

    titles = context.get("storefront_page_titles") or {}
    return _page_title.get({"page_titles": titles}, host)


@register.simple_tag(takes_context=True)
def quick_links_html(context, link_set, hidden=None, labels=None):
    """FB-33 M2c: плитки набора (та же разметка, что в баннере); пусто — когда у набора нет
    ни одной плитки (модули выключены или все скрыты, M3-5b) — блок тогда не рисует пустую
    область. `hidden`/`labels` — скрытые плашки и свои подписи блока (ключи набора)."""
    from apps.core import hero_tiles as registry

    if not link_set:
        return ""
    keys = registry.tile_keys(link_set)
    html = _render_part(
        context,
        "storefront/sections/_hero_widget.html",
        {
            **context.flatten(),
            "hero_widget": link_set,
            "ql_hidden": [k for k in hidden or () if k in keys] if isinstance(hidden, list) else [],
            "ql_labels": registry.shown_labels(link_set, labels),
        },
    )
    return mark_safe(html) if html.strip() and "<a " in html else ""


@register.simple_tag(takes_context=True)
def ql_visible(context, deal):
    """FB-33 M3-5b: сколько плашек рукописного набора видно (`hero_tiles.visible_count`) —
    пустая сетка не рисуется, одна плашка из скрытых — узкой колонкой."""
    from apps.core import hero_tiles as registry

    hidden = context.get("ql_hidden") or ()
    return registry.visible_count(context.get("hero_widget"), context, deal, hidden)


@register.simple_tag(takes_context=True)
def embedded_page(context, data):
    """FB-27 R6: текст своей страницы для блока «Textseite» ({title, body|teaser, url})
    либо None. Хост берём из контекста страницы — блок не выводит страницу на ней самой."""
    from apps.core import content_pages

    request = context.get("request")
    host = context.get("pb_host") or ""
    if not host:
        name = getattr(getattr(request, "resolver_match", None), "url_name", "") or ""
        host = {"storefront-about": "info", "storefront-shipping": "versand"}.get(name, "")
    # Одна и та же страница в нескольких блоках — одна выборка и одна чистка на запрос.
    data = data if isinstance(data, dict) else {}
    memo = getattr(request, "_embedded_pages", None)
    if memo is None:
        memo = {}
        if request is not None:
            request._embedded_pages = memo
    key = (data.get("page"), data.get("mode"), host)
    if key not in memo:
        memo[key] = content_pages.embedded(data, host, getattr(request, "tenant", None))
    return memo[key]


@register.simple_tag(takes_context=True)
def render_block(context, block):
    """D.1/D.2: отрисовать секцию главной — фикс-секция (по ключу) или C-блок (dict).

    Принимает строку-ключ (фикс-секция, данные из контекста) ИЛИ dict-блок
    ({key,id,data}). C-блоки рендерятся со своими данными.
    """
    key = block if isinstance(block, str) else block.get("key")
    request = context.get("request")
    # UC2-3(b): ссылочная секция-справочник (faq_ref/team_ref/…) на странице —
    # рендер готового партиала БАЗОВОЙ секции с глобальным site.<key> (контент
    # общий; оси width/pos/visual блока применяет обёртка _section_block).
    if key in siteconfig.PAGE_REF_BLOCKS:
        base = key[: -len("_ref")]
        tpl = BLOCK_TEMPLATES.get(base)
        if not tpl:
            return ""
        # FB-33 M2b: свой вид блока (FAQ, команда, галерея, отзывы) — как у секции главной
        data = block.get("data") if isinstance(block, dict) else None
        row = {"key": base}
        if isinstance(data, dict) and data.get("style"):
            row["style"] = data["style"]
        if base == "gallery" and isinstance(data, dict):
            # FB-33 стопка 21 (21e): «Fotos zeigen» и «Abstand» ссылочного блока галереи
            row.update(siteconfig.gallery_view_settings(data))
        if base == "faq" and isinstance(data, dict) and data.get("source"):
            # FB-33 M2b-2b: свои вопросы объекта страницы — свой партиал (без data-edit канвы)
            from apps.core import object_faq

            if object_faq.is_object_source(data):
                return mark_safe(object_faq.render_block(context, row, request))
        if base == "faq":
            # FB-33 M2b-2a: на детальной общий FAQ без FAQPage (вопросы не об объекте) и с
            # заглушкой в превью, когда вопросов нет
            from apps.core import faq_views

            host = context.get("pb_page_key") or ""
            if not faq_views.emits_ld(host):
                row["no_ld"] = True
            if faq_views.is_detail_host(host):
                row["detail"] = True
        html = _render_part(context, tpl, {**context.flatten(), "section_row": row})
        return mark_safe(html)
    # D.2: C-блок — рендерим партиал с данными самого блока.
    if key in CBLOCK_TEMPLATES:
        # FB-33 M3-3d: партиал видит только поля активного вида — запомненный текст
        # «Eigener Text» у «Von einer Seite» (и страница у своего текста) не на сайте
        data = block_catalog.active_data(
            siteconfig.cblock_type(key) or key,  # легаси-псевдоним → канонический вид
            block.get("data") if isinstance(block, dict) else {},
        )
        # UC6-4: id блока — для on-canvas фото-кнопки 📷 (data-edit-pk).
        block_id = block.get("id") if isinstance(block, dict) else ""
        html = _render_part(
            context,
            CBLOCK_TEMPLATES[key],
            {**context.flatten(), "block": data or {}, "block_id": block_id or ""},
        )
        return mark_safe(html)
    tpl = BLOCK_TEMPLATES.get(key)
    if not tpl:
        return ""
    # UC6-6d: строка секции — в контекст (вариант отображения section_row.style).
    html = _render_part(
        context,
        tpl,
        {**context.flatten(), "section_row": block if isinstance(block, dict) else {}},
    )
    anchor = _BLOCK_ANCHOR_ID.get(key)
    if anchor:
        return mark_safe(f'<div id="{anchor}" class="scroll-mt-24">{html}</div>')
    if key in _BLOCK_WRAP_NOID:
        return mark_safe(f'<div class="scroll-mt-24">{html}</div>')
    return mark_safe(html)


#: STU-8: ширина текстовой колонки. Классы ПЕРЕЧИСЛЕНЫ литералами — Tailwind
#: собирает CSS сканированием исходников, и составленная в рантайме строка в
#: сборку не попадёт (грабля класса «новый arbitrary-класс требует пересборки»).
_TEXT_WIDTHS = {
    # STU-11: «narrow» — ЯВНЫЙ выбор владельца, а не дефолт: на страницах без
    # исторического ограничителя (команда/галерея/отзывы/лента блога) только он и
    # даёт узкую колонку.
    "narrow": "max-w-2xl mx-auto",
    "wide": "max-w-4xl mx-auto",
    "full": "",
}

#: Ширина, если владелец ничего не выбрал: FB-34 (владелец, 2026-12-23) — в ширину
#: страницы, краями по шапке, на всех текстовых страницах.
_TEXT_WIDTH_DEFAULTS = {
    "narrow": "",
    "none": "",
}


@register.simple_tag(takes_context=True, name="text_width_class")
def text_width_class(context, default="narrow"):
    """Классы контейнера текстовых страниц («О нас», правовые, блог, команда…).

    Значение берём из контекст-процессора витрины: он уже учёл черновик
    `?preview=1`, поэтому выбор виден вживую, и работает на страницах, куда вьюха
    не кладёт `site` (правовые). Нет значения — ширина страницы
    (`_TEXT_WIDTH_DEFAULTS`).
    """
    value = context.get("storefront_text_width") or ""
    if value in _TEXT_WIDTHS:
        return _TEXT_WIDTHS[value]
    return _TEXT_WIDTH_DEFAULTS.get(default, _TEXT_WIDTH_DEFAULTS["narrow"])


@register.simple_tag(name="grid_classes")
def grid_classes(site, key, gap="", plain=False):
    """M20R-1: purge-safe Tailwind-грид секции `key` из site_config.

    Использование: <div class="{% grid_classes site 'products' %}">. Раскладка —
    из layout секции (пресет+override) или её дефолта (без визуальной регрессии).
    FB-33 стопка 21 (21e): `gap=` — свой «Abstand» ссылочного блока (ось `layout.gap`,
    только значение из `LAYOUT_GAPS`; пусто — отступ секции). Ревью 21e: `plain=True` —
    своя жёсткая сетка вида (Mosaik): scroll/balance секции игнорируются.
    """
    layout = siteconfig.section_layout(site, key)
    if plain:
        layout = {k: v for k, v in layout.items() if k not in ("scroll", "balance")}
    if gap in siteconfig.LAYOUT_GAPS:
        layout = {**layout, "gap": gap}
    return siteconfig.grid_class_string(layout)


@register.simple_tag(name="gap_class")
def gap_class(gap, default):
    """Ревью 21e: класс «Abstand» вида из `siteconfig` (тот же источник, что у сетки);
    нет/чужой ключ — прежний литерал вида `default`."""
    return siteconfig._GRID_GAP.get(gap, default) if gap in siteconfig.LAYOUT_GAPS else default


@register.simple_tag(name="mosaik_big")
def mosaik_big(site, key):
    """Ревью 21e: крупная плитка 2×2 «Mosaik» — только если на планшетном шаге ≥ 2 колонок
    (иначе `col-span-2` дал бы неявную колонку); пусто — плитка как все."""
    sm = siteconfig.grid_cols_triplet(siteconfig.section_layout(site, key))[1]
    return "sm:col-span-2 sm:row-span-2" if sm >= 2 else ""


@register.filter(name="photos_limit")
def photos_limit(items, n):
    """FB-33 стопка 21 (21e): «Fotos zeigen» — первые `n` фото; нет числа — все."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return items
    if n <= 0 or not isinstance(items, (list, tuple)):
        return items
    return items[:n]


@register.simple_tag(name="grid_attrs")
def grid_attrs(site, key, cols="", tail="", count=0, more=False):
    """DL-11: атрибуты «полных рядов» секции `key` (рядом с grid_classes):
    <div class="{% grid_classes site 'products' %}" {% grid_attrs site 'products' %}>.
    `cols="1/2/3"` — для стилей с хардкоженной сеткой; `tail="fill"` — принудительно.
    DL-14: `count=` — число элементов (авто-колонки), `more=True` — в сетке есть
    хвостовая кнопка «Alle anzeigen» (_grid_more.html)."""
    return mark_safe(
        siteconfig.grid_attr_string(
            siteconfig.section_layout(site, key),
            cols or None,
            tail or None,
            count=int(count or 0),
            more=bool(more),
        )
    )


@register.simple_tag(name="sf_grid_attrs")
def sf_grid_attrs(layout=None, cols="", tail="", count=0, default_tail="spread", more=False):
    """DL-14: атрибуты «полных рядов» для сеток БЕЗ секции главной (листинги,
    хардкоженные сетки): раскладка страницы (dict) и/или триплет `cols`; дефолт
    хвоста — spread (листинги контент не прячут, неполный ряд распределяется).

    LAY-7d: литеральный `cols` здесь описывает ПРЕЖНЮЮ жёсткую вёрстку шаблона,
    то есть это ФОЛБЭК на случай «владелец раскладку не задавал» (ключи страниц
    presence-minimal → приходит None). Раньше литерал побеждал всегда, и на 13
    колл-сайтах, где передаются ОБА аргумента, класс шёл от владельца (напр. 4
    колонки), а `data-sf-cols` — от литерала (3): CSS «полных рядов» считал ряды
    не для той сетки, и хвост обрезался/распределялся неверно. У секций главной
    (`grid_attrs`) семантика ДРУГАЯ — там раскладка есть всегда, а литерал метит
    стиль с жёсткой сеткой, поэтому правило живёт здесь, а не в `grid_attr_string`.
    """
    lay = layout if isinstance(layout, dict) and layout else None
    return mark_safe(
        siteconfig.grid_attr_string(
            lay,
            None if lay else (cols or None),
            tail or None,
            count=int(count or 0),
            more=bool(more),
            default_tail=default_tail,
        )
    )


#: Сколько подборок показывать фишками над товарами главной (дизайн «Katalog»).
HOME_CHIPS = 6


@register.simple_tag
def home_collection_chips() -> list:
    """FB-34 D3: подборки с активными товарами — ссылками в каталог (`?kollektion=`)."""
    from apps.catalog.models import Product
    from apps.core.facets import collection_chips

    return collection_chips("products", Product.objects.filter(is_active=True))[:HOME_CHIPS]


#: Сколько цветов показывать на главной (дизайн «Lookbook»).
HOME_COLORS = 8


@register.simple_tag
def home_colors() -> list:
    """FB-34 («Lookbook»): цвета активных товаров — те же, что в фильтре каталога (`?farbe=`)."""
    from apps.catalog.facets import CatalogFacets
    from apps.catalog.models import Product, ProductVariant
    from apps.core.models import resolve_overlay

    chips = CatalogFacets._color_chips(Product.objects.filter(is_active=True))
    chips = [c for c in chips if c["hex"]][:HOME_COLORS]
    names = dict(
        ProductVariant.objects.filter(color__in=[c["value"] for c in chips])
        .exclude(color_i18n={})
        .values_list("color", "color_i18n")
    )
    return [{**c, "label": resolve_overlay(c["value"], names.get(c["value"]))} for c in chips]


@register.simple_tag
def product_look(product):
    """FB-34 («Lookbook»): образ, в котором есть товар, — первая подборка с фото; иначе None."""
    from apps.collections import scene

    return scene.of_product(product)


@register.simple_tag(name="sf_slider_attrs")
def sf_slider_attrs(layout=None):
    """LAY-7b: параметры слайдера для ГОТОВОЙ flex-ленты (не сетки).

    Лента групп на /aktionen/ рисуется своей разметкой (`flex overflow-x-auto`,
    ширина карточки классом), поэтому общий `sf_grid_attrs` ей не подходит: он
    навесил бы `data-sf-cols`/`data-sf-tail`, которые на flex-полосе ничего не
    значат, и увёл бы разметку от паритета. Отдаём ровно два атрибута оси —
    «сколько строк» и «с какой паузой крутить». Ключей нет → пусто, лента
    прежняя.
    """
    lay = layout if isinstance(layout, dict) else {}
    out = ""
    if lay.get("rows"):
        out += f' data-sf-rows="{int(lay["rows"])}"'
    if lay.get("speed"):
        out += f' data-sf-speed="{int(lay["speed"])}"'
    return mark_safe(out.strip())


@register.simple_tag(name="layout_is_default")
def layout_is_default(site, key):
    """DL-11: раскладка секции не тронута (равна дефолту секции)? Стили с жёсткой
    сеткой (categories compact) держат прежние классы, пока владелец/кит не
    настроил колонки — тогда сетка берётся из движка."""
    default = siteconfig.normalize_layout(None, siteconfig.GRID_SECTION_DEFAULTS.get(key))
    current = siteconfig.section_layout(site, key)
    return {k: v for k, v in current.items() if k != "tail"} == default


@register.simple_tag(name="section_font_vars")
def section_font_vars(font_key):
    """H1.5: CSS-переменные шрифта секции (--font-body/--font-head) — оверрайд
    глобального для текстов этой секции. Пусто/неизвестный ключ → "" (наследует
    глобальные vars из _base.html). Каскадит даже через display:contents-обёртку."""
    if not font_key or font_key not in siteconfig.FONTS:
        return ""
    body, head = siteconfig.font_stacks(font_key)
    # Стеки содержат двойные кавычки ("Segoe UI"); это inline-style HTML-атрибут
    # (style="…") → двойные кавычки закрыли бы атрибут. В CSS '…' эквивалентны "…".
    body, head = body.replace('"', "'"), head.replace('"', "'")
    return mark_safe(f"--font-body:{body};--font-head:{head};")


@register.simple_tag(name="section_title")
def section_title(site, key):
    """M20U-7: кастомный заголовок секции главной (или "" → шаблон выводит дефолт)."""
    return siteconfig.section_title(site, key)


@register.simple_tag(name="section_intro")
def section_intro(site, key):
    """H1: описание секции главной под заголовком (или "" — нечего выводить)."""
    return siteconfig.section_intro(site, key)


@register.simple_tag(name="section_show_all")
def section_show_all(site, key):
    """M20U-7: показывать ли ссылку «View all» секции (по умолчанию True)."""
    return siteconfig.section_show_all(site, key)


@register.simple_tag(name="purchase_label")
def purchase_label(module):
    """M20U-5: подпись действия покупки архетипа (Jetzt buchen / In den Warenkorb …)."""
    from apps.core import archetypes

    return archetypes.purchase_label(module)


@register.simple_tag(name="usp_icon")
def usp_icon(token):
    """A.3: emoji-символ пункта полосы доверия (usp_bar) по токену."""
    return siteconfig.usp_icon(token)


@register.filter(name="video_embed")
def video_embed(url):
    """URL видео → {"kind","src"} (см. apps.tenants.video.embed_info) или None."""
    return video.embed_info(url)


_CURRENCY_SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£", "CHF": "CHF"}


@register.filter(name="cursym")
def cursym(code):
    """Код валюты → символ («EUR» → «€»); неизвестный — как есть."""
    return _CURRENCY_SYMBOLS.get((code or "").strip().upper(), code)


#: MEN-22: посетительский переключатель вида прайс-листа — стартовое состояние
#: по стилю владельца. Пустая строка = переключателя нет (kompakt/karte/buch —
#: особые «печатные» виды, посетительская смена ломала бы их идею).
_PL_TOGGLE_INITIAL = {
    "": "plain",
    "preisliste": "plain",
    # Ревью MEN-22: preisliste_2sp здесь НЕТ — колонки-без-фото не совпадают ни с
    # одним из трёх состояний переключателя (стартовое «plain» врало, а клик по
    # активной кнопке заменял md:columns-2 владельца на узкий список без пути
    # назад). 2sp — авторский вид, как kompakt/karte/buch.
    "preisliste_foto": "foto",
    "preisliste_foto_2sp": "cols",
    "preisliste_foto_3sp": "cols",
}


# DL-19: действующая ФОРМА карточки. Своя у товара/акции побеждает дефолт сайта
# (`site_defaults.card_style` / `promo_card`); мусор в любом слое → "" (прежняя
# форма). Партиалы карточек ЗАТЕНЯЮТ этими фильтрами одноимённые контекстные
# переменные — ветвление и замки разметки остаются прежними, меняется только
# источник значения.
@register.simple_tag(takes_context=True)
def card_form(context, entity, kind=card_forms.PRODUCT):
    site_default = context.get(
        "storefront_promo_card" if kind == card_forms.PROMO else "storefront_card_style", ""
    )
    return card_forms.card_form(entity, site_default, kind)


@register.simple_tag(takes_context=True, name="row_card")
def row_card(context, row, kind=card_forms.PRODUCT):
    """LB-4: форма карточки встроенного списка главной — своя у строки, иначе дефолт
    сайта из контекст-процессора.

    Тегом, а не `|default:storefront_card_style`: отсутствующая переменная в
    АРГУМЕНТЕ фильтра бросает VariableDoesNotExist (а не пустую строку), и главная
    без контекст-процессора витрины падала бы целиком."""
    own = ""
    if isinstance(row, dict) and isinstance(row.get("data"), dict):
        own = row["data"].get("card", "") or ""
    key = "storefront_promo_card" if kind == card_forms.PROMO else "storefront_card_style"
    # FB-33 ст.23 23w: «Standard» строки — базовая форма, мимо дефолта сайта (Л14)
    return card_forms.resolve(own or context.get(key, "") or "")


@register.filter(name="row_own_card")
def row_own_card(row):
    """FB-33 ст.23 23w (ревью MEDIUM-1): своя форма карточки строки без дефолта сайта —
    для встроенных списков со своей прежней карточкой (`_events.html`): «Standard» — ""
    (базовая форма = прежняя карточка, как без своей формы)."""
    own = ""
    if isinstance(row, dict) and isinstance(row.get("data"), dict):
        own = row["data"].get("card", "") or ""
    return card_forms.resolve(own) if isinstance(own, str) else ""


@register.simple_tag(name="builtin_all_url")
def builtin_all_url(row, fallback=""):
    """LB-4: адрес «View all» встроенного списка главной — листинг с ТЕМ ЖЕ фильтром
    строки (категория → её страница, тип акции → страница типа…). Не встроенная
    строка или сбой — `fallback` (прежний адрес шаблона)."""
    from apps.core import list_blocks

    try:
        return list_blocks.section_all_url(row) or fallback
    except Exception:  # noqa: BLE001 — витрина не падает из-за ссылки
        return fallback


@register.filter(name="has_more_rows")
def has_more_rows(groups):
    """MEN-24c: хотя бы одна группа прайса срезана капом строк (g["more"])."""
    try:
        return any(g.get("more") for g in groups or [])
    except (TypeError, AttributeError):
        return False


@register.filter(name="price_view_state")
def price_view_state(style, page_mode=None):
    """Стиль прайс-листа → стартовый вид переключателя ('' = без переключателя).
    MEN-24d: page_mode (pl_page каталога) глушит class-swap — там вид серверный."""
    if page_mode:
        return ""
    return _PL_TOGGLE_INITIAL.get(style or "preisliste", "")


@register.simple_tag(takes_context=True)
def business_card_data(context):
    """SP-9: данные карточки «So finden Sie uns» для колонки рядом с формой сообщения/
    заявки (`{% business_card_data as bc %}`); None — ни адреса, ни телефона."""
    from apps.core import business_card

    request = context.get("request")
    return business_card.card_context(getattr(request, "tenant", None))


@register.inclusion_tag("storefront/_presence_fab.html", takes_context=True)
def presence_fab(context):
    """LS-2: плавающий бейдж «Jetzt erreichbar — Video-Anruf» (wa.me, LS-1).

    Показывается только когда бизнес доступен (apps.core.presence: авто по
    часам или override) И задан Tenant.whatsapp_number — иначе пусто (фолбэк =
    чат-FAB inbox и обычные CTA брони)."""
    request = context.get("request")
    tenant = getattr(request, "tenant", None)
    wa_url = ""
    if tenant is not None:
        from apps.core import presence
        from apps.core.whatsapp import wa_link

        if presence.available_now(tenant):
            wa_url = wa_link(
                getattr(tenant, "whatsapp_number", ""),
                _("Ich bin gerade auf Ihrer Website — können Sie mir kurz per Video helfen?"),
            )
    return {"wa_url": wa_url}


@register.inclusion_tag("storefront/_holiday_banner.html", takes_context=True)
def holiday_banner(context):
    """KA-12 E4.1a: «Betriebsferien vom … bis …» — идёт сейчас или скоро начнётся."""
    request = context.get("request")
    tenant = getattr(request, "tenant", None)
    if tenant is None:
        return {"closure": None}
    from django.utils import timezone

    from apps.core import closures

    return {"closure": closures.current_or_next(timezone.localdate(), tenant)}


@register.inclusion_tag("storefront/_booking_info.html", takes_context=True)
def booking_info(context):
    """Фидбэк 2026-07-28: инфо-блок под листингом Termine для всех booking-
    архетипов («как проходит запись» + часы/адрес/контакт).

    В embed-режиме (iframe-виджет на чужом сайте) не рендерится — там нужна
    только воронка. wa.me строим хелпером LS-1 (номер с пробелами/скобками
    фильтрами не очищался)."""
    request = context.get("request")
    tenant = getattr(request, "tenant", None)
    if tenant is None or context.get("embed"):
        return {"tenant": None}
    from apps.core import modules
    from apps.core.whatsapp import wa_link

    return {
        "tenant": tenant,
        # Ревью 2026-07-28: контекст-процессоры в инклюжн-тег не попадают —
        # гейт модуля inbox тащим сами (иначе ссылка ведёт в 404).
        "inbox_on": modules.is_module_active(tenant, "inbox"),
        "wa_url": wa_link(getattr(tenant, "whatsapp_number", "")),
        "has_contact_card": bool(
            getattr(tenant, "public_phone", "") or getattr(tenant, "whatsapp_number", "")
        ),
    }


@register.inclusion_tag("storefront/_sold_badge.html")
def sold_badge(kind, pk):
    """LS-4 v2 «Verkauft N diese Woche» — честный порог (social_proof).
    n=None (мало/нет данных/ошибка) → партиал рендерит пусто."""
    from apps.core import social_proof

    return {"n": social_proof.sold_last_week(kind, pk), "kind": kind}


@register.filter(name="lang_badge")
def lang_badge(code):
    """Ярлык локали для пилюли переключателя (фидбэк 2026-07-31: украинский — UA).

    Внутренний код при этом остаётся `uk` — см. apps/core/langs.py."""
    from apps.core.langs import badge

    return badge(code)


# ── DS-3a (Fokus): «прайс-лист» — вид вывода товаров ────────────────────────


def _price_group_rows(products):
    """Сгруппировать товары по категории (порядок sort_order, безкатегорийные в
    конце). Продукты идут в исходном порядке внутри группы."""
    groups: dict = {}
    for p in products:
        cat = getattr(p, "category", None)
        key = cat.pk if cat is not None else None
        if key not in groups:
            name = cat.get_i18n("name") if cat is not None else _("Weitere")
            sort = getattr(cat, "sort_order", 10**6) if cat is not None else 10**6
            groups[key] = {"name": name, "sort": sort, "items": []}
        groups[key]["items"].append(p)
    return sorted(groups.values(), key=lambda g: g["sort"])


@register.simple_tag
def sample_price_groups(products):
    """FB-30.10: прайс-лист из товаров-примеров предпросмотра (без запросов к базе)."""
    return _price_group_rows(products or [])


@register.simple_tag
def price_list_groups(limit=40, rows=0, row=None):
    """Секция главной в стиле «preisliste»: активные товары группами по
    категориям (собственный запрос — выполняется ТОЛЬКО при выбранном стиле;
    лимит секции-превью намеренно шире карточного — прайс сканируется).

    MEN-24c: rows>0 — кап СТРОК на группу (настройка секции «Zeilen»); срез
    помечается g["more"] → под списком появляется «Mehr anzeigen». Запрос при
    капе расширяется: 40 товаров не хватает «по 3 в каждой из многих групп».

    LB-4: `row` — строка секции; её фильтр («ЧТО»: категория, подборка, «только…»)
    действует и на прайс-вид, иначе выбор владельца менял бы лишь сетку."""
    from apps.catalog.models import Product

    try:
        rows = max(0, int(rows or 0))
    except (TypeError, ValueError):
        rows = 0
    if rows:
        limit = max(limit, 200)
    if isinstance(row, dict) and row.get("data"):
        from apps.core import list_blocks

        base = list_blocks.price_list_products(row)
    else:
        base = Product.objects.filter(is_active=True).select_related("category")
    qs = base.order_by("category__sort_order", "-is_featured", "created_at")[:limit]
    groups = _price_group_rows(qs)
    if rows:
        for g in groups:
            g["more"] = len(g["items"]) > rows
            g["items"] = g["items"][:rows]
    return groups


@register.simple_tag(takes_context=True)
def menu_labels_active(context):
    """MEN-24a-гейт: показывать ли маркировку (диеты/аллергены) в прайс-строках.

    Тег, а не site.*: на /sortiment/ `site` в контекст не кладётся (вьюха
    разворачивает cfg плоско) — site.menu_labels там молча давал бы ''.
    Гейт FOOD-типов + явное включение владельцем; fail-closed."""
    try:
        from apps.catalog.views import FOOD_BUSINESS_TYPES

        request = context.get("request")
        tenant = getattr(request, "tenant", None)
        return (
            tenant is not None
            and getattr(tenant, "business_type", "") in FOOD_BUSINESS_TYPES
            and bool((tenant.site_config or {}).get("menu_labels"))
        )
    except Exception:  # noqa: BLE001 — витрина не должна падать
        return False


@register.simple_tag
def allergen_legend(groups):
    """MEN-24a: легенда буквенных сносок по ФАКТИЧЕСКИ встреченным аллергенам
    выдачи — [(буква, метка)], порядок реестра (та же схема, что PDF GK-13)."""
    try:
        from apps.catalog.food import ALLERGENS, allergen_letters

        seen: set = set()
        for g in groups or []:
            for p in g.get("items", []):
                seen.update(getattr(p, "allergens", None) or [])
        letters = allergen_letters()
        return [(letters[code], label) for code, label in ALLERGENS if code in seen]
    except Exception:  # noqa: BLE001
        return []


def _menu_part(read, empty=None):
    """Кусок карты или панели меню: сбой не роняет страницу, но виден в журнале. Внутри
    чужой транзакции — под точкой сохранения, иначе упал бы следующий запрос страницы."""
    from django.db import connection, transaction

    try:
        if connection.in_atomic_block:
            with transaction.atomic():
                return read()
        return read()
    except Exception:  # noqa: BLE001 — панель есть на каждой странице
        logger.exception("menu card part failed: %s", getattr(read, "__qualname__", read))
        return empty


@register.simple_tag(takes_context=True)
def menu_today(context):
    """FB-34.20.3: «Tageskarte» сегодня (`menu_card.today`); на запрос считается один раз —
    её показывают и главная, и панель меню. В выходной день карты дня нет."""
    request = context.get("request")
    memo = getattr(request, "_menu_today", None)
    if memo is None:
        from apps.catalog import menu_card

        memo = (None if _closed_today(request) else _menu_part(menu_card.today),)
        if request is not None:
            request._menu_today = memo
    return memo[0]


def _closed_today(request) -> bool:
    """Ruhetag по часам работы бизнеса; часы не заданы — не знаем, значит открыто."""
    from django.utils import timezone

    from apps.tenants import openinghours

    hours = getattr(getattr(request, "tenant", None), "opening_hours_structured", None)
    return openinghours.open_on(hours, timezone.localdate()) is False


@register.simple_tag(takes_context=True)
def delivery_start(context):
    """FB-34.60.6b: «liefern oder abholen» для первого экрана и зон (`orders/delivery_start.py`);
    None — заказов на сайте нет или нечем получить."""
    request = context.get("request")
    if request is None or not context.get("storefront_orders_enabled"):
        return None
    memo = getattr(request, "_delivery_start", None)
    if memo is None:
        from apps.orders import delivery_start as start

        memo = (_menu_part(lambda: start.for_home(request.tenant)),)
        request._delivery_start = memo
    return memo[0]


@register.simple_tag
def size_rings(product):
    """FB-34.60.7a: размеры «N cm» кольцами вокруг фото (`menu_card.rings`)."""
    from apps.catalog import menu_card

    return _menu_part(lambda: menu_card.rings(product), [])


@register.simple_tag
def dish_rows(products):
    """FB-34.60.7a: «Passt dazu» плитками меню (`menu_card.dishes`)."""
    from apps.catalog import menu_card

    return menu_card.dishes(products)


@register.simple_tag
def size_choices(product):
    """FB-34.60.7a: варианты блюда плитками (`menu_card.size_choices`)."""
    from apps.catalog import menu_card

    return menu_card.size_choices(product)


@register.simple_tag(takes_context=True)
def order_bag(context):
    """FB-34.60.6c: корзина рядом с меню «Lieferung» (`orders/bag.py`); None — заказов нет."""
    request = context.get("request")
    if request is None or not context.get("storefront_orders_enabled"):
        return None
    from apps.catalog import bakery_day
    from apps.orders import bag

    return bag.context(request, bakery_day.cart(request), look="lieferung")


@register.simple_tag
def lead_dish(lead, products):
    """FB-34.60.6b: блюдо у фото первого экрана (`menu_card.lead_dish`)."""
    from apps.catalog import menu_card

    return _menu_part(lambda: menu_card.lead_dish(lead, products))


@register.simple_tag
def menu_excerpt(groups):
    """FB-34.20.3: выдержка карты для главной (`menu_card.excerpt`)."""
    from apps.catalog import menu_card

    return _menu_part(lambda: menu_card.excerpt(groups), [])


@register.simple_tag(takes_context=True)
def card_prices_shown(context) -> bool:
    """FB-34.20.3: показывать ли цены карты вне её страницы (панель меню есть всюду, а `site` —
    нет). Правило прежнее (DS-7): при продаже цена обязательна, иначе — выбор владельца."""
    from apps.core import modules

    tenant = getattr(context.get("request"), "tenant", None)
    config = getattr(tenant, "site_config", None) or {}
    return tenant is not None and (
        modules.is_module_active(tenant, "orders") or config.get("menu_show_prices") is not False
    )


@register.simple_tag
def menu_index(children):
    """FB-34.20.3: разделы карты в панели меню — [{label, url, low, children}], «ab» — низшая
    цена раздела вместе с подразделами."""
    from apps.catalog import menu_card

    low = _menu_part(menu_card.lowest_prices, {})
    return [
        {
            "label": c["label"],
            "url": c["url"],
            "low": low.get(c.get("slug")),
            "children": c.get("children") or [],
        }
        for c in children or []
    ]


@register.simple_tag(takes_context=True)
def table_party_choices(context):
    """FB-34.20.3: числа гостей для «Tisch für heute»; [] — столов онлайн нет, полосы нет."""
    return online_party_choices(context.get("request"))


def online_party_choices(request) -> list:
    """Числа гостей онлайн-столов, один раз на запрос (шапка, панель меню, главная)."""
    from apps.booking import free_tables
    from apps.core import modules

    tenant = getattr(request, "tenant", None)
    if tenant is None or not modules.is_module_active(tenant, "booking"):
        return []
    memo = getattr(request, "_table_party_choices", None)
    if memo is None:
        memo = _menu_part(lambda: free_tables.party_choices(tenant), [])
        request._table_party_choices = memo
    return memo


@register.simple_tag(takes_context=True)
def menu_corners(context) -> list:
    """FB-34.47.6: уголки дизайна «Wohnzimmer» для панели меню; [] — столов онлайн нет."""
    from apps.booking import corner_page
    from apps.core import modules

    tenant = getattr(context.get("request"), "tenant", None)
    if tenant is None or not modules.is_module_active(tenant, "booking"):
        return []
    return _menu_part(lambda: corner_page.menu_corners(tenant), [])


@register.simple_tag
def corner_words(table) -> str:
    """FB-34.47.4: первая фраза описания уголка — «für wen» в строке главной."""
    from apps.core.richtext import to_plain

    plain = to_plain(table.bio_localized() or "").strip()
    first = plain.splitlines()[0] if plain else ""
    return first if len(first) <= 90 else first[:89].rsplit(" ", 1)[0] + "…"


@register.simple_tag
def text_lang_of(obj, field) -> str:
    """Язык поля с оверлеем `<field>_i18n`, если перевода на язык гостя нет."""
    from apps.catalog.week_plan import text_lang

    return text_lang({"de": getattr(obj, field), **(getattr(obj, f"{field}_i18n") or {})})


@register.simple_tag
def desc_lang(obj) -> str:
    """Язык описания с оверлеем `description_i18n`, если перевода на язык гостя нет."""
    from apps.catalog.week_plan import text_lang

    return text_lang({"de": obj.description, **(obj.description_i18n or {})})


@register.simple_tag
def lang_name(obj, field=""):
    """FB-34.20.4: имя объекта; не переведённое на язык гостя — с `lang` (читает верный голос).
    `field` — поле с переводами рядом (`label` + `label_i18n` у варианта и опции)."""
    from django.utils.html import format_html

    from apps.catalog.week_plan import text_lang

    if field:
        text, base = getattr(obj, f"{field}_localized"), getattr(obj, field)
        text = text() if callable(text) else text
        # собрано из переведённых осей — уже язык страницы
        names = {"de": base, **(getattr(obj, f"{field}_i18n") or {})} if text == base else {}
    elif hasattr(obj, "name_localized"):  # набор: база — поле, переводы — рядом
        text, names = obj.name_localized(), {"de": obj.name, **(obj.name_i18n or {})}
    else:
        text, names = str(obj), getattr(obj, "name", None)
    lang = text_lang(names) if isinstance(names, dict) else ""
    return format_html('<span lang="{}">{}</span>', lang, text) if lang else text


@register.simple_tag(takes_context=True)
def menu_neighbours(context, product):
    """FB-34.20.4: «Davor/Danach auf der Karte» (`menu_card.neighbours`)."""
    from apps.catalog import menu_card

    sort = context.get("card_sort") or ""  # порядок карты — от вьюхи товара
    before, after = _menu_part(lambda: menu_card.neighbours(product, sort), (None, None))
    return {"before": before, "after": after}


@register.simple_tag(takes_context=True)
def menu_set_of_the_day(context):
    """FB-34.20.3: первый набор («Mittags in drei Gängen») на лист дня; только при заказах."""
    from apps.catalog.combos import active_combos
    from apps.core import modules

    tenant = getattr(context.get("request"), "tenant", None)
    if tenant is None or not modules.is_module_active(tenant, "orders"):
        return None
    return _menu_part(lambda: active_combos().prefetch_related(None).first())


@register.simple_tag
def additive_legend(groups):
    """KA-12 WR-2 (E3.12): легенда номеров Zusatzstoffe по фактически встреченным
    добавкам выдачи — [(номер, метка)], тот же маппинг, что PDF-Speisekarte."""
    try:
        from apps.catalog.food import ADDITIVES, additive_numbers

        seen: set = set()
        for g in groups or []:
            for p in g.get("items", []):
                seen.update(getattr(p, "additives", None) or [])
        numbers = additive_numbers()
        return [(numbers[code], label) for code, label in ADDITIVES if code in seen]
    except Exception:  # noqa: BLE001
        return []


@register.simple_tag
def price_groups_from(items):
    """Страница каталога в пресете «preisliste»: группировка ТЕКУЩЕЙ выдачи
    листинга (фасеты/поиск/пагинация уже применены провайдером UB)."""
    return _price_group_rows(list(items))


@register.simple_tag
def book_pages(groups, per_page=8):
    """MEN-16: страницы «меню-книги» из групп прайса.

    Страница = группа, но длинная группа режется на несколько страниц: иначе
    разворот выходит кривым (слева два блюда, справа четырнадцать). Продолжение
    несёт то же название и флаг `cont` — заголовок помечается «Fortsetzung».
    Форма элемента та же ({name, items}), поэтому цикл рендера один на все виды.
    """
    out = []
    for group in groups or []:
        items = list(group.get("items") or [])
        for start in range(0, len(items), per_page):
            out.append(
                {
                    "name": group.get("name"),
                    "items": items[start : start + per_page],
                    "cont": start > 0,
                }
            )
    return out


@register.simple_tag(takes_context=True)
def speisekarte_pdf_available(context):
    """GK-13-гейт для мест вне вьюхи каталога (секция главной): FOOD-тип и есть
    активные товары — зеркало условия storefront-speisekarte-pdf (fail-closed)."""
    try:
        from apps.catalog.models import Product
        from apps.catalog.views import FOOD_BUSINESS_TYPES

        request = context.get("request")
        tenant = getattr(request, "tenant", None)
        return (
            tenant is not None
            and getattr(tenant, "business_type", "") in FOOD_BUSINESS_TYPES
            and Product.objects.filter(is_active=True).exists()
        )
    except Exception:  # noqa: BLE001 — витринная секция не должна падать
        return False


@register.simple_tag
def categories_with_min_price(categories):
    """DS-4b/DS-5: данные плитки направления — «ab X €» (Min base_price) и число
    активных товаров категории (ОДИН запрос агрегатом на все категории)."""
    from django.db.models import Count, Min

    from apps.catalog.models import Product

    pks = [c.pk for c in categories]
    agg = {
        row[0]: (row[1], row[2])
        for row in Product.objects.filter(is_active=True, category_id__in=pks)
        .values_list("category_id")
        .annotate(m=Min("base_price"), n=Count("id"))
        .values_list("category_id", "m", "n")
    }
    return [
        {"c": c, "min_price": agg.get(c.pk, (None, 0))[0], "count": agg.get(c.pk, (None, 0))[1]}
        for c in categories
    ]


@register.filter(name="is_food_business")
def is_food_business(tenant) -> bool:
    """O-7 (стенд аутлета): гастро-язык на витрине НЕ-гастро тенанта.

    Страница наборов называлась «Kombinationen & Menüs» и звала 🍔 «Menüs»
    даже в магазине техники: «Menü» — слово общепита, у аутлета набор это
    «Set». Реестр типов один — `core.archetypes.FOOD_BUSINESS_TYPES`.
    """
    from apps.core.archetypes import FOOD_BUSINESS_TYPES

    return getattr(tenant, "business_type", "") in FOOD_BUSINESS_TYPES


@register.filter(name="is_menu_business")
def is_menu_business(tenant) -> bool:
    """SF-11: «Speisekarte» как заголовок каталога — только у кухни с меню.

    У пекарни, мясной и продуктового каталог — ассортимент, а не меню; реестр
    кухонь один — `core.nav_registry.KITCHEN_TYPES` (кафе, ресторан, кейтеринг).
    """
    from apps.core.nav_registry import KITCHEN_TYPES

    return getattr(tenant, "business_type", "") in KITCHEN_TYPES


#: AIS W4-5d: вид продаваемой сущности → направление гейта готовности.
_SELL_KIND_DIRECTION = {"stay": "zimmer", "service": "termine", "event": "tickets"}


@register.simple_tag(takes_context=True)
def sell_closed(context, kind):
    """AIS W4-5d: касса этого направления закрыта гейтом готовности — показать фразу ВМЕСТО
    формы, чтобы клиент не вводил данные зря. `kind` — вид сущности или "goods"."""
    from apps.core import readiness

    request = context.get("request")
    tenant = getattr(request, "tenant", None)
    if tenant is None:
        return False
    direction = (
        readiness.goods_direction(tenant)
        if kind == "goods"
        else _SELL_KIND_DIRECTION.get(kind, kind)
    )
    return not readiness.sell_allowed(tenant, direction)


@register.simple_tag
def hero_lead(site, slides):
    """FB-30.1: чем наполнен приветственный баннер — один источник для всех его видов.

    Баннеры выбраны из библиотеки (`hero_banners.pick`) → заголовок, текст, кнопка, ссылка
    и фото первого показываемого сегодня; старые поля главной в этом случае не подмешиваются
    (иначе на сайте фото одного баннера и текст другого). Выбранные не показываются
    (выключены, вне срока) → старые поля главной БЕЗ фото прежних слайдов. Выбора нет —
    как раньше: старые поля, фото — своё либо первого прежнего слайда."""
    site = site if isinstance(site, dict) else {}
    slides = list(slides or [])
    old = {
        "title": site.get("hero_title") or "",
        "text": site.get("hero_text") or "",
        "image": site.get("hero_image") or "",
        # своё фото главной (без фото прежних слайдов): вид «фото-баннер» берёт только его
        "own_image": site.get("hero_image") or "",
        "button_label": "",
        "href": "",
        "from_banner": False,
    }
    picked = bool((site.get("hero_banners") or {}).get("pick"))
    if picked and slides:
        first = slides[0]
        return {
            "title": first.get("title") or "",
            "text": first.get("text") or "",
            "image": first.get("image") or "",
            "own_image": first.get("image") or "",
            "button_label": first.get("button_label") or "",
            "href": first.get("href") or "",
            "from_banner": True,
        }
    if not picked and not old["image"]:
        heroes = site.get("heroes") or []
        first = slides[0] if slides else (heroes[0] if heroes else {})
        old["image"] = (first.get("image") if isinstance(first, dict) else "") or ""
    return old


@register.simple_tag(takes_context=True)
def hero_slides(context, heroes, choice=None):
    """FB-22: слайды баннера, активные СЕГОДНЯ (`starts`/`ends`), со ссылкой `href`.

    Ссылка: выбранная из списка целей (`link` = «type:target» — тот же резолвер, что
    меню: скрытая запись/выключенный модуль → ссылки нет) → иначе своя `button_url`
    (только безопасные схемы). Слайд без активных дат выпадает — витрина покажет
    одиночный hero, как без слайдов."""
    from django.utils import timezone

    from apps.tenants import menu, siteconfig

    request = context.get("request")
    tenant = getattr(request, "tenant", None)
    today = timezone.localdate().isoformat()
    # FB-29.2: баннеры выбраны из библиотеки — показываем их (в порядке владельца,
    # активные сегодня); выбора нет — прежние слайды настроек.
    if isinstance(choice, dict) and choice.get("pick"):
        import logging

        from django.db import DatabaseError, transaction

        from apps.core import banners

        try:
            with transaction.atomic():
                heroes = banners.resolve(choice["pick"])
        except DatabaseError:
            # библиотека недоступна (например, миграция в этой схеме ещё не применена) —
            # главная показывает прежние слайды, а не ошибку
            logging.getLogger(__name__).exception("banners: library lookup failed")
    out = []
    for h in heroes or []:
        if h.get("starts") and h["starts"] > today:
            continue
        if h.get("ends") and h["ends"] < today:
            continue
        href = ""
        if h.get("link") and tenant is not None:
            ntype, target = h["link"].split(":", 1)
            node = {"label": "x", "type": ntype, "target": target, "enabled": True, "children": []}
            try:
                href = menu._node_url(tenant, node) or ""
            except Exception:  # noqa: BLE001 — битая цель не роняет главную
                href = ""
        if not href:
            href = siteconfig._menu_href(h.get("button_url"))
        out.append({**h, "href": href})
    if isinstance(choice, dict) and choice.get("single"):
        return out[:1]  # FB-32 S3: «Ein Banner» — первый активный из выбранных
    return out


@register.simple_tag(takes_context=True)
def banner_block_slides(context, block):
    """FB-29.2 S4: слайды блока «Banner», когда из библиотеки выбрано НЕСКОЛЬКО баннеров
    (слайдер). Один баннер или свой слайд блока рисует прежняя ветка (`banner_slide`)."""
    pick = _block_picks(context, block)
    if len(pick) < 2 or (isinstance(block, dict) and block.get("single")):
        return []  # FB-32 S3: «Ein Banner» — прежняя ветка одного баннера
    slides = hero_slides(context, [], {"pick": pick})
    return slides if len(slides) > 1 else []


def _block_picks(context, block) -> list:
    """Баннеры блока «Banner»: выбранные в нём либо (S6, источник «баннеры этой страницы»)
    те, которым текущая страница задана в «Wo zeigen»."""
    if not isinstance(block, dict):
        return []
    if block.get("from_page"):
        from apps.core import banners

        return banners.picks_for_place(banners.page_place_key(context))
    return list(block.get("pick") or [])


@register.simple_tag(takes_context=True)
def banner_slide(context, block):
    """FB-22b: C-блок «Banner» → слайд (как у главной) или None вне дат показа."""
    if not isinstance(block, dict):
        return None
    if block.get("pick") or block.get("from_page"):
        # FB-29.2: баннер выбран из библиотеки — он вместо своего слайда блока (вне срока
        # блок пуст; свой слайд его не подменяет: владелец выбрал именно этот баннер)
        pick = _block_picks(context, block)
        slides = hero_slides(context, [], {"pick": pick}) if pick else []
        if not slides:
            return None
        first = slides[0]
        return {**first, "url": first.get("image", ""), "height": block.get("height", "")}
    slides = hero_slides(context, [{**block, "image": block.get("url", "")}])
    return slides[0] if slides else None


def _confirmation_site(request):
    """Локализованный конфиг подтверждения либо None — у сайта ничего своего на этой странице
    (без нормализации: горячий путь, страница прежняя). Один разбор на запрос."""
    from apps.core import confirmation_page, page_settings

    cached = getattr(request, "_confirmation_site", False)
    if cached is not False:
        return cached
    try:
        raw = page_settings.raw_config(request)
    except Exception:  # noqa: BLE001 — превью не должно ронять подтверждение
        logger.warning("confirmation: draft config unreadable", exc_info=True)
        raw = getattr(getattr(request, "tenant", None), "site_config", None)
    raw = raw if isinstance(raw, dict) else {}
    blocks = raw.get("page_blocks") if isinstance(raw.get("page_blocks"), dict) else {}
    own = (
        bool(blocks.get(confirmation_page.HOST))
        or bool(raw.get(confirmation_page.NEXT_KEY))
        or raw.get(confirmation_page.RECOMMEND_FLAG) is True
    )
    site = siteconfig.localize(siteconfig.normalize(raw), get_language()) if own else None
    try:
        request._confirmation_site = site
    except AttributeError:
        pass
    return site


@register.simple_tag(takes_context=True)
def confirmation_lead(context):
    """FB-33 M2h: свои блоки над карточкой подтверждения (хост `confirmation`)."""
    from apps.core import confirmation_page

    request = context.get("request")
    if request is None or getattr(request, "tenant", None) is None:
        return ""
    site = _confirmation_site(request)
    part = confirmation_page.parts(site)["lead"] if site else ""
    return page_blocks(context, "confirmation", part) if part else ""


@register.simple_tag(takes_context=True)
def confirmation_after(context):
    """FB-33 M2h: под карточкой подтверждения — свои блоки, «Was passiert jetzt» (только свой
    текст), «Empfehlungen» (только включённые владельцем), хвост. Пусто — ничего (страница
    прежняя)."""
    from apps.core import confirmation_page

    request = context.get("request")
    if request is None or getattr(request, "tenant", None) is None:
        return ""
    site = _confirmation_site(request)
    if not site:
        return ""
    parts = confirmation_page.parts(site)
    nxt = confirmation_page.clean_next(site.get(confirmation_page.NEXT_KEY))
    rec = []
    order = context.get("order")
    if confirmation_page.recommend_on(site) and not getattr(order, "is_quote", False):
        # запрос на просчёт — не покупка: рекомендаций покупки на нём нет
        rec = confirmation_page.recommend_products(confirmation_page.deal_product_ids(context))
    if not (nxt or rec or any(parts[k] for k in ("after_summary", "after_next", "tail"))):
        return ""
    # чистый контекст: только места блоков, свой текст и товары (без сделки и клиента)
    ctx = {"cp_parts": parts, "cp_next": nxt, "cp_recommend": rec, "site": site}
    ctx["is_preview"] = bool(context.get("is_preview"))
    return mark_safe(render_to_string("storefront/_confirmation_after.html", ctx, request=request))


@register.simple_tag(takes_context=True)
def delivery_soonest(context, product=None) -> str:
    """FB-34 D7: ближайшая дата доставки для полосы у кнопки покупки ("" — дни не заданы)."""
    from apps.orders import delivery_date

    tenant = getattr(context.get("request"), "tenant", None)
    return delivery_date.soonest(tenant, product=product or None) if tenant else ""


#: FB-34 D8: фишки «Menge» дизайна «Katalog»; сюда же встают пороги скидки товара.
_QTY_CHIPS = (1, 2, 4, 6)


@register.simple_tag
def qty_chips(product) -> list[int]:
    from apps.catalog import quantity_price

    steps = set(_QTY_CHIPS) | {t["n"] for t in quantity_price.tiers(product)}
    left = None if product.has_variants else product.stock_quantity
    return [n for n in sorted(steps) if left is None or n <= left][:6]


@register.simple_tag(takes_context=True)
def buy_facts(context, product) -> list[dict]:
    """FB-34 D8: строки серого блока у кнопки — [{icon, strong, text}] только из данных бизнеса."""
    from django.utils.translation import gettext as _
    from django.utils.translation import ngettext

    from apps.orders import delivery_date, shipping
    from apps.orders.models import ShippingMethod

    tenant = getattr(context.get("request"), "tenant", None)
    if tenant is None or not context.get("storefront_orders_enabled"):
        return []
    out = []
    sells = product.in_stock and product.primary_action != "request"
    if tenant.delivery_enabled and sells:
        when = delivery_date.soonest(tenant, product=product)
        # дней не задавали — слова владельца о доставке (только «Hofladen»)
        farm = context.get("storefront_look") == "hofladen"
        said = delivery_date.owner_words(tenant, product) if farm and not when else ""
        strong = f"{_('Lieferung')} {when}".strip()
        out.append({"icon": "shipping", "strong": strong, "text": said})
    if sells and any(m.kind == ShippingMethod.KIND_PICKUP for m in shipping.methods(tenant)):
        left = None if product.has_variants else product.stock_quantity
        text = ngettext("%(n)s Stück im Laden", "%(n)s Stück im Laden", left or 0) % {"n": left}
        strong = _("Heute abholen") if _pickup_today(tenant, product) else _("Abholung im Laden")
        row = {"icon": "local", "strong": strong, "text": text if left else ""}
        if "instore" not in (context.get("product_detail_hidden") or ()):
            row["address"] = tenant.address
            row["hours"] = tenant.opening_hours_localized()
        out.append(row)
    for row in tenant.site_config.get("usp_bar") or []:
        if isinstance(row, dict) and row.get("icon") == "returns":
            out.append({"icon": "returns", "strong": _usp_text(tenant, row), "text": ""})
            break
    return out


def _pickup_today(tenant, product) -> bool:
    """«Heute abholen» — только если чекаут и правда даст забрать сегодня: блюдо в меню дня, у
    бизнеса с окнами самовывоза осталось окно на сегодня, без окон — сейчас открыто."""
    from django.utils import timezone

    from apps.orders import pickup_slots

    if not product.is_on_menu_today:
        return False
    if pickup_slots.config(tenant):
        return any(d == timezone.localdate() for d, _w in pickup_slots.slots_for(tenant))
    return bool((tenant.open_status() or {}).get("open"))


def _usp_text(tenant, row) -> str:
    """Подпись пункта «Rückgabe» полосы обещаний на языке посетителя."""
    from django.utils.translation import get_language

    from apps.tenants import siteconfig

    rows = tenant.site_config["usp_bar"]
    shown = siteconfig.localize(tenant.site_config, get_language()).get("usp_bar") or rows
    index = rows.index(row)
    return (shown[index] if index < len(shown) else row).get("label") or row.get("label", "")


def _sellable_now(product) -> bool:
    return product.deleted_at is None and product.in_stock and product.primary_action != "request"


@register.simple_tag
def combo_with(product):
    """FB-34 D8: первый набор с этим товаром — {combo, names, single} или None. `single` — цена
    тех же товаров по отдельности; считаем, только если состав твёрдый и так правда дешевле."""
    from apps.catalog.models import Combo
    from apps.promotions.price_layer import attach_promos

    combo = (
        Combo.objects.filter(
            is_active=True,
            free_pool=False,
            price_per_person=False,
            groups__is_active=True,
            groups__options__is_active=True,
            groups__options__product=product,
        )
        .prefetch_related("groups__options__product")
        .distinct()
        .order_by("sort_order", "pk")
        .first()
    )
    if combo is None:
        return None
    parts, fixed = [], True
    for group in combo.groups_active:
        wanted = [o for o in group.options.all() if o.is_active]
        options = [o for o in group.options_active if _sellable_now(o.product)]
        if not options or (group.included and len(options) < len(wanted)):
            return None  # набор в таком составе не купить — не обещаем его
        fixed = fixed and group.included and not any(o.product.price_varies for o in options)
        parts += [o.product for o in options]
    # «statt einzeln» — нынешняя цена штуки (идущая акция учтена), а не обычная
    shown = attach_promos(parts) if fixed else []
    single = sum((p.price_from if p.promo_price is None else p.promo_price) for p in shown)
    return {
        "combo": combo,
        "names": [str(p) for p in parts if p.pk != product.pk],
        "single": single if single and single > combo.price else None,
    }


@register.simple_tag
def product_story(product) -> str:
    """FB-34 D8: последнее фото товара для «Gut zu wissen», если их несколько. Поля «Länge/Breite/
    Höhe» сюда нельзя: это габариты посылки, а не товара."""
    images = [i.get("url") if isinstance(i, dict) else i for i in product.images or []]
    return images[-1] if len(images) > 1 else ""


@register.simple_tag
def wordmark_width(name) -> int:
    """FB-34 («Marke»): ширина имени при кегле 100 — по видам букв (замер Bricolage Grotesque).
    Точную ширину держит `textLength`, оценка нужна, чтобы буквы не сплющило."""
    narrow, wide = set("iIjlt.,'’ -|1"), set("MWmwШЩЖМЮшщжмю&@")
    total = sum(30 if c in narrow else 92 if c in wide else 68 if c.isupper() else 58 for c in name)
    return max(total - 5 * len(name), 1)


@register.filter
def any_priced(items) -> bool:
    """FB-34.70.0: § 312j BGB — есть ли платное среди того, что гость может выбрать."""
    from apps.core import legal_buttons

    return legal_buttons.any_priced(items)


@register.simple_tag
def farm_weight(product):
    """FB-34 («Hofladen»): содержимое и цена за кг/л у цены карточки (`farm_shop.weight`)."""
    from apps.catalog import farm_shop

    return farm_shop.weight(product)


@register.simple_tag
def farm_row_weight(row):
    """FB-34 («Hofladen»): вес и цена за кг/л строки корзины (`farm_shop.row_weight`)."""
    from apps.catalog import farm_shop

    return farm_shop.row_weight(row)


@register.simple_tag(takes_context=True)
def farm_step(context, product):
    """FB-34 («Hofladen»): сколько этого товара уже в корзине (`farm_shop.steps`); None — нет."""
    from apps.catalog import farm_shop

    request = context.get("request")
    return farm_shop.steps(request).get(str(product.pk)) if request is not None else None


@register.simple_tag
def advisor_parts(product) -> dict:
    """FB-34 («Berater»): шкалы, совет и обычные строки о товаре; строка без «|» первой — заголовок."""
    from apps.catalog import advisor

    got = advisor.of(product)
    plain = got["plain"]
    head = plain[0]["value"] if len(plain) > 1 and not plain[0]["text"] else ""
    return {**got, "head": head, "rows": plain[1:] if head else plain}


@register.filter
def advisor_rows(text) -> list[dict]:
    """FB-34 («Berater»): «Kaffee: 15 g · Wasser: 94 °C» карточки шага — [{value, text}] строками;
    обычный текст — одной строкой. Знак «·» — чтобы шаг правился и в поле «Titel | Text» кабинета."""
    rows = [r.strip() for r in re.split(r"\n| · ", str(text or "")) if r.strip()]
    if len(rows) < 2:
        return [{"value": r, "text": ""} for r in rows]
    parts = (r.partition(":") for r in rows)
    return [{"value": name.strip(), "text": rest.strip()} for name, _sep, rest in parts]


@register.simple_tag(takes_context=True)
def advisor_start(context):
    """FB-34 («Berater»): первый вопрос Finder — один раз на запрос; None — Finder выключен или
    спрашивать не о чем. Украшение страницы: сбой базы её не роняет."""
    from apps.catalog import advisor
    from apps.catalog.bargains import quietly

    request = context.get("request")
    tenant = getattr(request, "tenant", None)
    if tenant is None or not advisor.active(tenant):
        return None
    memo = getattr(request, "_be_start", None)
    if memo is None:
        memo = request._be_start = [quietly(advisor.start, None, tenant)]
    return memo[0]


@register.simple_tag(takes_context=True)
def advisor_fit(context, product) -> list[str]:
    from apps.catalog import advisor
    from apps.catalog.bargains import quietly

    return quietly(advisor.fit_line, [], context["request"], product)


@register.simple_tag(takes_context=True)
def fact_tiles(context, product) -> list[dict]:
    """Плитки с цифрами о товаре; у «Berater» шкалы и совет показаны отдельно — в плитки не идут."""
    if context.get("storefront_look") == "berater":
        from apps.catalog import advisor

        return advisor.of(product)["plain"]
    return product.fact_tiles


@register.simple_tag
def advisor_instead(product) -> list[dict]:
    from apps.catalog import advisor
    from apps.catalog.bargains import quietly

    return quietly(advisor.instead, [], product)
