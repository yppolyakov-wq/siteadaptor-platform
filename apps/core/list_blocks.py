"""LB-1: блок «Liste» — выборка источника и действующий вид.

План — `docs/lb-list-blocks-plan-2026-10-02.md` §9 (решения владельца §8). Модуль без
разметки: тег `{% list_block %}` (siteui) зовёт `resolve`, строка редактора — `view_hint`.

Блок отвечает на два вопроса:

* **ЧТО** — источник (акции | товары) × фильтр × сортировка × лимит. Фильтры и
  сортировки берутся У ПРОВАЙДЕРА фасетов источника (`core.facets.provider_for`), а не
  заводятся заново: блок показывает ровно то, что показал бы основной список с тем же
  фильтром, и ссылка «Alle N →» ведёт туда же.
* **КАК** — сетка/лента, колонки, ряды, форма карточки. Пустая ось = «как у всех»:
  тип акции → вид страницы источника → дефолт секции главной. Своя форма у самого
  объекта (DL-19) и у его категории (STU-12j) по-прежнему сильнее блока — блок задаёт
  лишь «дефолт сайта» для своих карточек.
"""

from __future__ import annotations

import logging
from typing import NamedTuple
from urllib.parse import urlencode

from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.core import card_forms
from apps.tenants import siteconfig

logger = logging.getLogger(__name__)

# Вид без каких-либо настроек — как у одноимённой секции главной.
_DEFAULTS = {
    "promotions": siteconfig.GRID_SECTION_DEFAULTS["promotions"],
    "products": siteconfig.GRID_SECTION_DEFAULTS["products"],
    # блок рисует услуги ПЛИТКАМИ (форма из блока), а не строками секции — потолка
    # «одна колонка на телефоне» (LB-4d-3) у него нет
    "services": {"preset": "cols2"},
    "stays": siteconfig.GRID_SECTION_DEFAULTS["stay_rooms"],
    "events": siteconfig.GRID_SECTION_DEFAULTS["events"],
    "tours": siteconfig.GRID_SECTION_DEFAULTS["tours"],
    # у наборов секции главной нет — дефолт страницы `/kombi/` (2 в ряд, на lg 4)
    "combos": siteconfig.OPTIONAL_PAGE_LAYOUTS["combos_layout"],
    "categories": siteconfig.GRID_SECTION_DEFAULTS["categories"],
    "reviews": siteconfig.GRID_SECTION_DEFAULTS["reviews"],
    "blog": siteconfig.GRID_SECTION_DEFAULTS["blog"],
}
# LB-3d: раскладка страницы-листинга источника — слой «page» наследования вида, и
# его порядок по умолчанию (дефолт сортировки владельца, STU-15c).
_PAGE_LAYOUT_KEYS = {
    "services": "service_index_layout",
    "stays": "stay_index_layout",
    "events": "events_index_layout",
    "tours": "tours_layout",
    "combos": "combos_layout",
    "blog": "blog_index_layout",
}
_PAGE_SORT_KEYS = {"services": "services_sort", "stays": "stays_sort", "events": "events_sort"}
# Листинг источника — цель «Alle N →» (с теми же параметрами, что понимает его тулбар).
_LISTING_URLS = {
    "services": "storefront-termin",
    "stays": "storefront-unterkunft",
    "events": "storefront-events",
}


# Модуль, без которого источник не показывается: у выключенных акций нет ни страницы
# `/aktionen/`, ни карточек — блок с ними вёл бы в 404 (урок hero-плиток «Deals»).
SOURCE_MODULES = {key: spec["module"] for key, spec in siteconfig.LIST_SOURCES.items()}
# LB-4d: «Gilt für» — цель акции → источник блока, о котором она (модуль, подпись).
TARGET_SOURCES = {"product": "products", "service": "services", "stay": "stays", "combo": "combos"}
# подпись блока акций с целью и без своего заголовка («Angebote für Zimmer»): по
# фразе на цель — у подписи источника в ru/uk/tr был бы не тот падеж
_TARGET_LABELS = {
    "product": gettext_lazy("Angebote für Produkte"),
    "service": gettext_lazy("Angebote für Leistungen"),
    "stay": gettext_lazy("Angebote für Zimmer"),
    "combo": gettext_lazy("Angebote für Pakete"),
}


_PRICE_LIST_LIMIT = 40  # LB-4c: прайс-вид блока без «Höchstens» — как у секции главной
_DEAL_MAX_COLS = 2  # «Deal» шириной меньше ~28rem нечитаем (см. effective_view)


def _source(data) -> str:
    source = (data or {}).get("source")
    return source if source in siteconfig.LIST_SOURCES else siteconfig.LIST_SOURCE_DEFAULT


def source_active(tenant, data) -> bool:
    """Включён ли у тенанта модуль источника блока (fail-closed без тенанта)."""
    if tenant is None:
        return False
    return bool(tenant.is_module_active(SOURCE_MODULES[_source(data)]))


def page_layout_key(source: str) -> str:
    """FB-33 M3-3c: ключ раскладки страницы-листинга, которую наследует блок источника
    (как в `base_view`); пусто — страницы нет."""
    return {"products": "catalog_layout", "promotions": "promo_index_layout"}.get(
        source, _PAGE_LAYOUT_KEYS.get(source, "")
    )


def source_label(source: str, tenant=None) -> str:
    """Подпись источника. У наборов — по типу бизнеса: «Menü-Pakete» у гастро и
    «Sets & Pakete» прочим (`combo_labels` — одна подпись на все поверхности)."""
    if source == "combos" and tenant is not None:
        from apps.catalog.combos import combo_labels

        return str(combo_labels(getattr(tenant, "business_type", "") or "")["combos_title"])
    spec = (
        siteconfig.LIST_SOURCES.get(source)
        or siteconfig.LIST_SOURCES[siteconfig.LIST_SOURCE_DEFAULT]
    )
    return str(spec["label"])


def base_view(cfg: dict, data: dict) -> dict:
    """Вид, который блок получает, если своих осей не задал.

    Возвращает {layout, card, layout_from, card_from}; `*_from` — откуда пришло
    значение ("type" | "page" | "site" | "default"), его показывает строка редактора.
    """
    from apps.promotions import promo_types

    cfg = cfg or {}
    source = _source(data)
    site_defaults = cfg.get("site_defaults") or {}
    if source == "promotions":
        settings = {}
        if data.get("type"):
            settings = promo_types.settings_for(cfg.get("promo_groups"), data["type"])
        card, card_from = settings.get("card", ""), "type"
        if not card:
            card, card_from = site_defaults.get("promo_card", ""), "site"
        if settings.get("layout"):
            layout = siteconfig.normalize_layout(settings["layout"], _DEFAULTS[source])
            return {"layout": layout, "card": card, "layout_from": "type", "card_from": card_from}
        # Тот же путь, что у страницы акций (`_promo_output_ctx`): ось вывода страницы
        # + легаси-ключ `promo_layout`, который включает ленту (LAY-7c). Иначе блок
        # типа без своих настроек выглядел бы не так, как страница этого типа.
        page = siteconfig.optional_page_layout(cfg, "promo_index_layout")
        page = siteconfig.apply_legacy_promo_slider(page, cfg.get("promo_layout"))
        if page:
            layout = siteconfig.normalize_layout(page, _DEFAULTS[source])
            return {"layout": layout, "card": card, "layout_from": "page", "card_from": card_from}
        layout = siteconfig.normalize_layout(None, _DEFAULTS[source])
        return {"layout": layout, "card": card, "layout_from": "default", "card_from": card_from}
    # у источника без форм карточки (плитки категорий) формы нет и наследовать нечего
    card = site_defaults.get("card_style", "") if siteconfig.LIST_SOURCES[source]["card"] else ""
    if source in _PAGE_LAYOUT_KEYS:
        # LB-3d: вид страницы-листинга источника — только если владелец его менял.
        # Нетронутая страница событий — это список в одну колонку (пресет `list`),
        # а блок — витрина: без выбора владельца он берёт вид секции главной.
        # Прайс-виды услуг (`preisliste*`, MEN-18) — не сетка: их блок не наследует.
        key = _PAGE_LAYOUT_KEYS[source]
        page = cfg.get(key)
        if (
            isinstance(page, dict)
            and page.get("preset") in siteconfig.LAYOUT_PRESETS
            and not siteconfig.layout_is_untouched(page, key)
        ):
            layout = siteconfig.normalize_layout(page, _DEFAULTS[source])
            return {"layout": layout, "card": card, "layout_from": "page", "card_from": "site"}
        layout = siteconfig.normalize_layout(None, _DEFAULTS[source])
        return {"layout": layout, "card": card, "layout_from": "default", "card_from": "site"}
    catalog = cfg.get("catalog_layout") if source == "products" else None
    # Прайс-виды каталога (`preisliste*`) — не сетка: блок их не наследует. Сетка
    # каталога — сетка ТОВАРОВ: плиткам категорий она не указ (LB-3d-2).
    if isinstance(catalog, dict) and catalog.get("preset") in siteconfig.LAYOUT_PRESETS:
        layout = siteconfig.normalize_layout(catalog, _DEFAULTS[source])
        return {"layout": layout, "card": card, "layout_from": "page", "card_from": "site"}
    layout = siteconfig.normalize_layout(None, _DEFAULTS[source])
    card_from = "site" if siteconfig.LIST_SOURCES[source]["card"] else "default"
    return {"layout": layout, "card": card, "layout_from": "default", "card_from": card_from}


def effective_view(cfg: dict, data: dict) -> dict:
    """Действующий вид блока: база по наследованию + свои оси блока поверх."""
    base = base_view(cfg, data)
    source = _source(data)
    layout = dict(base["layout"])
    if data.get("out") == "slider":
        layout["scroll"] = True
    elif data.get("out") == "grid":
        layout.pop("scroll", None)
        layout.pop("balance", None)
    for axis in ("cols", "rows", "speed"):
        if data.get(axis):
            layout[axis] = data[axis]
    # FB-33 ст.23 23w: «Standard» блока — базовая форма платформы, мимо Design и типа (Л14)
    card = card_forms.resolve(data.get("card") or base["card"])
    # FB-33 M1: у вида без карточки (прайс-лист, строки акций) формы нет — и
    # унаследованная с сайта «Deal» не ужимает его колонки (вид побеждает)
    style = data.get("style", "") if data.get("style") in siteconfig.list_styles(source) else ""
    if not card_forms.view_has_card(style):
        card = ""
    # «Deal» — строка «фото · текст · кнопка» (DL-19 N3): уже трёх колонок она
    # схлопывается до буквы (стенд LB-1). Колонки, которые блок УНАСЛЕДОВАЛ, для неё
    # ужимаются до двух, на телефоне — до одной; явный выбор владельца не трогаем.
    if card == "deal" and not layout.get("scroll"):
        if not data.get("cols") and int(layout.get("cols") or 0) > _DEAL_MAX_COLS:
            layout["cols"] = _DEAL_MAX_COLS
            layout.pop("tablet", None)
        layout["mobile"] = 1
    layout = siteconfig.normalize_layout(layout, _DEFAULTS[source])
    mode = siteconfig.output_mode(layout)
    # Сколько показать: явный «Höchstens» → свои ряды блока × колонки (только сетка:
    # у ленты «ряды» — строки в слайде) → дефолт. Наследованные ряды выдачу не режут:
    # на странице типа они значат «строк в слайде», а не «сколько показывать».
    if data.get("limit"):
        limit = data["limit"]
    elif mode == "grid" and data.get("rows"):
        limit = layout["cols"] * data["rows"]
    else:
        limit = siteconfig.LIST_LIMIT_DEFAULT
    return {
        "layout": layout,
        "grid": siteconfig.grid_class_string(layout),
        "mode": mode,
        "card": card,
        "limit": max(1, min(int(limit), siteconfig.LIST_LIMIT_MAX)),
    }


def _upcoming(data: dict, limit: int):
    """LB-3: «Demnächst» — запланированные акции с будущим стартом, ближайшие первыми.

    Та же выборка, что у встроенной «Vorschau» страницы акций (DL-17.4): активные и
    будущие не смешиваются — у будущих нет ни счётчика, ни покупки, а фильтры «Endet
    …» и «−N %+» им чужие. Тип сужает выборку, как везде (`?gruppe=`).
    """
    from django.utils import timezone

    from apps.promotions import promo_types
    from apps.promotions.facets import apply_target
    from apps.promotions.models import Promotion
    from apps.promotions.public_views import _attach_lowest_30d

    items = (
        Promotion.objects.filter(status="scheduled", starts_at__gt=timezone.now())
        .select_related("product")
        .order_by("starts_at")
    )
    items = promo_types.apply_type(items, data.get("type", ""))
    items = apply_target(items, data.get("ziel", ""))  # LB-4d: «Gilt für»
    shown, total = _cut(items, limit)
    return _attach_lowest_30d(shown), total


def _promotions(data: dict, limit: int):
    """Акции: тот же фильтрующий слой, что у `/aktionen/` (PromoFacets, SF-2)."""
    from apps.promotions.facets import PromoFacets
    from apps.promotions.models import Promotion
    from apps.promotions.public_views import _attach_lowest_30d

    if data.get("phase") == "upcoming":
        return _upcoming(data, limit)
    provider = PromoFacets()
    items = (
        Promotion.objects.filter(Promotion.on_sale_q())
        .select_related("product")
        .order_by("-created_at")
    )
    items = provider.apply(
        items,
        {
            "gruppe": data.get("type", ""),
            "endet": data.get("endet", ""),
            "rabatt": data.get("rabatt") or 0,
            "ziel": data.get("ziel", ""),
        },
    )
    if data.get("sort"):
        # сортировки акций — in-memory (скидка живёт в свойствах, не в БД)
        items = provider.sort(items, data["sort"])
    shown, total = _cut(items, limit)
    # §11 PAngV: карточка со скидкой анонсирует снижение — низшая цена 30 дней рядом.
    # Блок PT-6 этого не делал, и строка на его карточках отсутствовала.
    return _attach_lowest_30d(shown), total


def products_queryset(data: dict):
    """Отфильтрованные и упорядоченные товары блока — без среза.

    LB-4: им же питается прайс-лист встроенной секции товаров — фильтр строки
    (категория, «только…») действует и на прайс-вид, а не только на сетку."""
    from apps.catalog.facets import CatalogFacets
    from apps.catalog.models import Product

    provider = CatalogFacets()
    params = {}
    if data.get("category"):
        params["kategorie"] = data["category"]
    if data.get("collection"):
        params["kollektion"] = data["collection"]
    only = data.get("only")
    if only == "sale":
        params["sale"] = "1"
    elif only == "available":
        params["nur_verfuegbar"] = "1"
    # KAT-3: category — для SEO-адреса карточки (как секция главной и каталог).
    items = provider.apply(
        Product.objects.filter(is_active=True).select_related("category"), params
    )
    if only == "featured":
        items = items.filter(is_featured=True)
    sort = data.get("sort") or provider.default_sort
    if sort == "featured":
        # порядок секции товаров главной: избранные вперёд, затем новые
        return items.order_by("-is_featured", "-created_at")
    return provider.sort(items, sort)


def _products(data: dict, limit):
    """Товары: тот же фильтрующий слой, что у каталога (CatalogFacets, UB2-1)."""
    from apps.promotions.price_layer import attach_promos

    shown, total = _cut(products_queryset(data), limit)
    if shown:
        # рейтинг ★ и промо-цена — по одному bulk-запросу, как в каталоге
        from apps.reviews import services as review_services

        rating = review_services.bulk_summary("product", [p.pk for p in shown])
        for p in shown:
            row = rating.get(p.pk)
            p.review_avg = row["avg"] if row else None
            p.review_count = row["count"] if row else 0
        attach_promos(shown)
    return shown, total


def _page_sort(cfg: dict, source: str) -> str:
    """Порядок страницы-листинга источника по умолчанию (дефолт владельца, STU-15c).

    Пустая сортировка блока = то, что покажет его «Alle N →» без `?sort=`.
    """
    key = _PAGE_SORT_KEYS.get(source)
    value = (cfg or {}).get(key) if key else ""
    return value if key and value in siteconfig.listing_sort_keys(key) else ""


def _services(data: dict, limit: int, cfg: dict):
    """LB-3d: услуги — тот же фильтрующий слой, что у `/termin/` (ServiceFacets)."""
    from apps.booking.facets import ServiceFacets
    from apps.booking.models import Service

    provider = ServiceFacets()
    params = {
        "kollektion": data.get("collection", ""),
        "video": "1" if data.get("only") == "video" else "",
    }
    items = provider.apply(Service.objects.filter(is_active=True), params)
    items = provider.sort(items, data.get("sort") or _page_sort(cfg, "services"))
    return _cut(items, limit)


def _stays(data: dict, limit: int, cfg: dict):
    """LB-3d: номера — обзорные карточки «ab X € / Nacht», как главная и `/unterkunft/`
    без дат. Поиск по датам (наличие, цена диапазона) — дело страницы номера: у
    движка он стоит несколько запросов на номер."""
    from apps.stays.facets import StayDateFacets
    from apps.stays.models import StayUnit

    provider = StayDateFacets()
    items = provider.apply(
        StayUnit.objects.filter(is_active=True), {"kollektion": data.get("collection", "")}
    )
    items = provider.sort(items, data.get("sort") or _page_sort(cfg, "stays"))
    return _cut(items, limit)


def _events(data: dict, limit: int, cfg: dict):
    """LB-3d: события — та же выдача, что у `/veranstaltung/` (`events/listing.py`):
    будущие опубликованные, фильтр провайдера, сортировка, серия одной карточкой."""
    from apps.events import listing
    from apps.events.facets import EventFacets

    provider = EventFacets()
    items = listing.upcoming_events()
    if data.get("event_category"):
        items = provider.apply(items, {"cat": data["event_category"]})
    if data.get("only") == "soon":
        items = [e for e in items if listing.starts_within(e)]
    items = provider.sort(items, data.get("sort") or _page_sort(cfg, "events"))
    shown, total = _cut(listing.group_dates(items), limit)
    listing.annotate_countdown(shown)
    listing.attach_seat_counts(shown)
    return shown, total


def _tours(data: dict, limit: int, cfg: dict):
    """LB-3d-2: туры — как `/touren/`: опубликованные в порядке владельца. Цена «ab» и
    число дат — из предзагрузки будущих заездов: без неё карточка спрашивала бы БД
    несколько раз на тур."""
    from apps.events.models import Tour

    items = Tour.objects.filter(is_published=True).prefetch_related(Tour.upcoming_prefetch())
    if data.get("country"):
        items = items.filter(country=data["country"])
    return _cut(items, limit)


def _combos(data: dict, limit: int, cfg: dict):
    """LB-3d-2: наборы — как `/kombi/`: активные в порядке владельца; категория — живая
    и активная (как `?kategorie=`). Карточка — общая `_combo_card`, а не
    `sellable_card`: та печатала «0,00 €» у свободной сборки."""
    from apps.catalog.models import Category, Combo

    items = (
        Combo.objects.filter(is_active=True)
        .select_related("category")
        .order_by("sort_order", "created_at")
    )
    if data.get("category"):
        items = items.filter(
            category__in=Category.objects.filter(slug=data["category"], is_active=True)
        )
    return _cut(items, limit)


def _categories(data: dict, limit: int, cfg: dict):
    """LB-3d-2: категории — направления, как на `/sortiment/` (только с товарами в
    поддереве: плитка без товаров вела бы на пустую страницу), или активные
    подкатегории выбранной категории, как на её странице. Мягко удалённый или
    выключенный родитель — пустая выдача (блока нет)."""
    from django.db.models import Q

    from apps.catalog.models import Category

    slug = data.get("category")
    if slug:
        parent = Category.objects.filter(slug=slug, is_active=True).first()
        if parent is None:
            return [], 0
        items = (
            Category.objects.filter(parent=parent, is_active=True)
            .select_related("parent")
            .order_by("sort_order", "slug")
        )
        return _cut(items, limit)
    items = (
        Category.objects.filter(is_active=True, parent__isnull=True)
        .filter(Q(products__is_active=True) | Q(children__products__is_active=True))
        .distinct()
        .order_by("sort_order", "slug")
    )
    return _cut(items, limit)


def _reviews(data: dict, limit: int, cfg: dict):
    """LB-3d-3: проверенные отзывы о сущностях — опубликованные; фильтры вид · «ab N ★»
    · «только с текстом»; порядок — новые или лучшие (оценка, затем новизна)."""
    from apps.reviews.models import Review

    items = Review.objects.filter(is_published=True)
    if data.get("entity"):
        items = items.filter(entity_kind=data["entity"])
    if data.get("stars"):
        items = items.filter(rating__gte=data["stars"])
    if data.get("only") == "text":
        items = items.exclude(comment="")
    if data.get("sort") == "best":
        items = items.order_by("-rating", "-created_at")
    else:
        items = items.order_by("-created_at")
    return _cut(items, limit)


def _blog(data: dict, limit: int, cfg: dict):
    """LB-3d-3: статьи блога — опубликованные, новые первыми; без даты — в конце
    (Postgres ставит NULL первыми при DESC, а «без даты» — это не «самое новое»)."""
    from django.db.models import F

    from apps.events.models import BlogPost

    items = BlogPost.objects.filter(is_published=True).order_by(
        F("published_at").desc(nulls_last=True), "-created_at"
    )
    return _cut(items, limit)


# LB-3d-3: сущность отзыва → (модуль, загрузчик, «живая ли», адрес, имя). Один запрос
# на вид; ссылка — только у живой сущности включённого модуля.
def _review_targets():
    from apps.booking.models import Service
    from apps.booking.pricing import with_active_variants
    from apps.catalog.models import Combo, Product
    from apps.events.models import Event
    from apps.stays.models import StayUnit

    return {
        "product": (
            "catalog",
            lambda ids: Product.objects.filter(pk__in=ids).select_related("category"),
            lambda o: o.is_active,
            lambda o: o.get_absolute_url(),
            str,
        ),
        "service": (
            "booking",
            lambda ids: with_active_variants(Service.objects.filter(pk__in=ids)),
            lambda o: o.is_active,
            lambda o: reverse("storefront-service-detail", args=[o.pk]),
            lambda o: o.name_localized(),
        ),
        "stay": (
            "stays",
            lambda ids: StayUnit.objects.filter(pk__in=ids),
            lambda o: o.is_active,
            lambda o: reverse("storefront-unterkunft-unit", args=[o.pk]),
            lambda o: o.name_localized(),
        ),
        "event": (
            "events",
            lambda ids: Event.objects.filter(pk__in=ids),
            lambda o: o.status == Event.STATUS_PUBLISHED,
            lambda o: reverse("storefront-event", args=[o.pk]),
            lambda o: o.title_text,
        ),
        "combo": (
            "catalog",
            lambda ids: Combo.objects.filter(pk__in=ids),
            lambda o: o.is_active,
            lambda o: reverse("storefront-combo", args=[o.pk]),
            lambda o: o.name_localized(),
        ),
    }


def _attach_review_entities(reviews, tenant) -> None:
    """Имя и адрес отзываемой сущности на каждый отзыв: `entity_name`, `entity_url`
    ("" — без ссылки: сущность снята с витрины, модуль выключен или нет тенанта).
    Удалённая сущность — без имени; сам отзыв остаётся (он о бизнесе)."""
    by_kind: dict = {}
    for review in reviews:
        review.entity_name, review.entity_url = "", ""
        by_kind.setdefault(review.entity_kind, []).append(review)
    targets = _review_targets()
    for kind, rows in by_kind.items():
        spec = targets.get(kind)
        if spec is None:
            continue
        module, load, live, url, name = spec
        found = {o.pk: o for o in load([r.entity_id for r in rows])}
        linked = bool(tenant is not None and tenant.is_module_active(module))
        for review in rows:
            obj = found.get(review.entity_id)
            if obj is None:
                continue
            review.entity_name = name(obj)
            if linked and live(obj):
                review.entity_url = url(obj)


def _cut(items, limit):
    """Первые `limit` и сколько всего; COUNT — только когда показаны не все.

    LB-4: `limit=None` — все (встроенные услуги и номера главной лимита не знают)."""
    if limit is None:
        shown = list(items)
        return shown, len(shown)
    if isinstance(items, list):
        return items[:limit], len(items)
    shown = list(items[: limit + 1])
    if len(shown) <= limit:
        return shown, len(shown)
    return shown[:limit], items.count()


def _all_url(data: dict) -> str:
    """Где виден ВЕСЬ список с тем же фильтром (решение N-4: тип → страница типа)."""
    source = _source(data)
    params = {}
    if source == "promotions" and data.get("phase") == "upcoming":
        return ""  # LB-3: страницы «будущих акций» нет — и ссылке вести некуда
    if source == "promotions":
        for key, param in (
            ("type", "gruppe"),
            ("endet", "endet"),
            ("rabatt", "rabatt"),
            ("ziel", "ziel"),
        ):
            if data.get(key):
                params[param] = data[key]
        if data.get("sort"):
            params["sort"] = data["sort"]
        base = reverse("storefront-aktionen")
    elif source in _LISTING_URLS:
        # LB-3d: листинг источника с ТЕМИ ЖЕ параметрами, что понимает его тулбар.
        # Без явной сортировки страница сама применит дефолт владельца.
        base = reverse(_LISTING_URLS[source])
        if data.get("collection"):
            params["kollektion"] = data["collection"]
        if data.get("event_category"):
            params["cat"] = data["event_category"]
        if data.get("only") == "video":
            params["video"] = "1"
        if data.get("sort"):
            params["sort"] = data["sort"]
    elif source == "tours":
        # LB-3d-2: туры одной страны — её секция на `/touren/` (якорь той же формы,
        # что строит `group_tours_by_country`; без разбивки по странам — верх страницы)
        from django.utils.text import slugify

        base = reverse("storefront-tours")
        if data.get("country"):
            return f"{base}#land-{slugify(data['country']) or 'weitere'}"
    elif source == "combos":
        base = reverse("storefront-combos")
        if data.get("category"):
            params["kategorie"] = data["category"]
    elif source == "categories":
        base = (
            reverse("storefront-category", args=[data["category"]])
            if data.get("category")
            else reverse("storefront-products")
        )
    elif source == "reviews":
        return ""  # LB-3d-3: страницы проверенных отзывов нет — ссылке вести некуда
    elif source == "blog":
        base = reverse("storefront-blog")
    else:
        base = (
            reverse("storefront-category", args=[data["category"]])
            if data.get("category")
            else reverse("storefront-products")
        )
        if data.get("collection"):
            params["kollektion"] = data["collection"]
        only = data.get("only")
        if only == "sale":
            params["sale"] = "1"
        elif only == "available":
            params["nur_verfuegbar"] = "1"
        # «featured» у каталога своего параметра нет; «newest» — его порядок по умолчанию
        if data.get("sort") in ("price_asc", "price_desc"):
            params["sort"] = data["sort"]
    return base + ("?" + urlencode(params) if params else "")


def _collection_label(slug: str) -> str:
    """Имя подборки на языке витрины; пусто — подборки нет (или она выключена)."""
    from django.utils.translation import get_language

    from apps.collections.models import Collection

    found = Collection.objects.filter(slug=slug, is_active=True).first()
    return found.name_localized(get_language()) if found else ""


def _label(data: dict, items, tenant=None) -> str:
    """Заголовок: свой у блока, иначе по выборке (тип, фильтр, категория)."""
    if data.get("title"):
        return data["title"]
    source = _source(data)
    if source == "tours":
        # LB-3d-2: страна на языке витрины (группа /touren/ — по базовому значению)
        if data.get("country"):
            for tour in items:
                if tour.country == data["country"]:
                    return tour.country_text or data["country"]
            return data["country"]
        return source_label(source, tenant)
    if source in ("reviews", "blog"):
        return source_label(source, tenant)
    if source in ("combos", "categories"):
        # направление наборов / родитель подкатегорий — на языке витрины
        if data.get("category") and items:
            owner = items[0].category if source == "combos" else items[0].parent
            if owner is not None and owner.slug == data["category"]:
                return str(owner)
        return source_label(source, tenant)
    if source in _LISTING_URLS:
        # LB-3d: подборка или тема говорят больше общего названия источника
        if data.get("collection"):
            named = _collection_label(data["collection"])
            if named:
                return named
        if data.get("event_category"):
            from apps.events import taxonomy

            return taxonomy.category_label(data["event_category"]) or data["event_category"]
        if data.get("only") == "video":
            return _("Video-Beratung")
        if data.get("only") == "soon":
            return _("In den nächsten 14 Tagen")
        if source == "events" and getattr(tenant, "business_type", "") == "tour_operator":
            # LB-4d-3: у тур-оператора событие — заезд тура, а не «Veranstaltung»
            return _("Nächste Termine")
        return str(siteconfig.LIST_SOURCES[source]["label"])
    if source == "promotions":
        soon = _("Demnächst")
        if data.get("type"):
            from apps.promotions import promo_types

            own = {p.group: p.group_localized for p in items if p.group}
            label = promo_types.label_for(data["type"], own)
            # gettext — вне f-строки: xgettext выражения f-строк не извлекает (I18N-13)
            return f"{label} · {soon}" if data.get("phase") == "upcoming" else label
        if data.get("phase") == "upcoming":
            return soon
        if data.get("endet") == "heute":
            return _("Endet heute")
        if data.get("endet") == "woche":
            return _("Endet diese Woche")
        if data.get("ziel") in _TARGET_LABELS:
            return target_label(data["ziel"])
        return _("Aktionen")
    if data.get("category") and items:
        cat = getattr(items[0], "category", None)
        if cat is not None and getattr(cat, "slug", "") == data["category"]:
            return str(cat)
        parent = getattr(cat, "parent", None) if cat is not None else None
        if parent is not None and getattr(parent, "slug", "") == data["category"]:
            return str(parent)
    if data.get("collection"):
        named = _collection_label(data["collection"])
        if named:
            return named
    only = data.get("only")
    if only == "featured" or data.get("sort") == "featured":
        return _("Empfehlungen")
    if only == "sale":
        return _("Reduziert")
    if only == "available":
        return _("Sofort verfügbar")
    if data.get("sort") == "newest":
        return _("Neu im Sortiment")
    return _("Produkte")


# LB-3d: выборка источника — одно место на источник (раньше всё, что не «products»,
# молча уходило в ветку акций).
_FETCHERS = {
    "promotions": lambda data, limit, cfg: _promotions(data, limit),
    "products": lambda data, limit, cfg: _products(data, limit),
    "services": _services,
    "stays": _stays,
    "events": _events,
    "tours": _tours,
    "combos": _combos,
    "categories": _categories,
    "reviews": _reviews,
    "blog": _blog,
}


# ─────────────────── FB-27 R5: ручной состав «Einzeln» ───────────────────
# План docs/fb27-r5-einzeln-plan-2026-11-13.md. Выбранное берётся из той же «живой»
# выборки, что у правила: скрытая или удалённая запись на сайте не показывается.


def _pick_model(source: str):
    if source == "promotions":
        from apps.promotions.models import Promotion as model
    elif source == "products":
        from apps.catalog.models import Product as model
    elif source == "categories":
        from apps.catalog.models import Category as model
    elif source == "services":
        from apps.booking.models import Service as model
    elif source == "stays":
        from apps.stays.models import StayUnit as model
    elif source == "events":
        from apps.events.models import Event as model
    elif source == "tours":
        from apps.events.models import Tour as model
    else:
        raise KeyError(source)
    return model


def live_queryset(source: str):
    """Записи источника, которые сайт сейчас показывает (база ручного выбора и поиска)."""
    from django.utils import timezone

    model = _pick_model(source)
    if source == "promotions":
        return model.objects.filter(model.on_sale_q()).select_related("product")
    if source == "products":
        return model.objects.filter(is_active=True).select_related("category")
    if source == "categories":
        return model.objects.filter(is_active=True).select_related("parent")
    if source == "events":
        return model.objects.filter(
            status=model.STATUS_PUBLISHED, starts_at__gte=timezone.now()
        ).prefetch_related("teachers")
    if source == "tours":
        return model.objects.filter(is_published=True).prefetch_related(model.upcoming_prefetch())
    return model.objects.filter(is_active=True)  # services, stays


def _decorate(source: str, shown: list) -> list:
    """То же, что фетчер правила делает с показанным: рейтинг, промо-цена, §11 PAngV,
    счётчик и места событий — пакетно, без запроса на карточку."""
    if not shown:
        return shown
    if source == "products":
        from apps.promotions.price_layer import attach_promos
        from apps.reviews import services as review_services

        rating = review_services.bulk_summary("product", [p.pk for p in shown])
        for p in shown:
            row = rating.get(p.pk)
            p.review_avg = row["avg"] if row else None
            p.review_count = row["count"] if row else 0
        attach_promos(shown)
    elif source == "promotions":
        from apps.promotions.public_views import _attach_lowest_30d

        return _attach_lowest_30d(shown)
    elif source == "events":
        from apps.events import listing

        listing.annotate_countdown(shown)
        listing.attach_seat_counts(shown)
    return shown


def picked(source: str, pick) -> list:
    """Выбранные вручную записи в порядке владельца — одна выборка на блок."""
    keys = siteconfig.clean_pick(pick)
    if not keys:
        return []
    by_pk = {str(o.pk): o for o in live_queryset(source).filter(pk__in=keys)}
    return _decorate(source, [by_pk[k] for k in keys if k in by_pk])


def is_live(source: str, key: str) -> bool:
    keys = siteconfig.clean_pick([key])
    return bool(keys) and live_queryset(source).filter(pk=keys[0]).exists()


def pick_entries(source: str, pick) -> list[dict]:
    """Строки выбранного для панели: [{pk, label, live}] в порядке владельца. Запись,
    которую сайт не показывает (скрыта, удалена, истекла), помечена — не выброшена:
    владелец мог скрыть товар на время."""
    keys = siteconfig.clean_pick(pick)
    if not keys:
        return []
    live = set(
        str(pk) for pk in live_queryset(source).filter(pk__in=keys).values_list("pk", flat=True)
    )
    names = {str(o.pk): str(o) for o in _pick_model(source).objects.filter(pk__in=keys)}
    return [{"pk": k, "label": names.get(k, ""), "live": k in live} for k in keys]


PICK_OFFERS = 8  # сколько предложений показывает панель за раз
_PICK_SCAN = 300  # сколько записей просматривает поиск по названию


def pick_offers(source: str, query: str = "", exclude=()) -> list[dict]:
    """Что можно добавить: живые записи, которых ещё нет в составе. Без запроса —
    первые по порядку источника. У товаров ищет провайдер каталога (название, марка,
    артикул); у остальных — по названию среди первых `_PICK_SCAN` записей."""
    query = (query or "").strip()[:80]
    items = live_queryset(source).exclude(pk__in=siteconfig.clean_pick(list(exclude)))
    if not items.ordered:
        # срез без порядка недетерминирован: поиск по названию пропускал бы записи
        items = items.order_by("pk")
    if source == "products":
        from apps.catalog.facets import CatalogFacets

        items = CatalogFacets().search(items, query).order_by("-created_at")
        found = list(items[:PICK_OFFERS])
    elif query:
        needle = query.casefold()
        found = [o for o in items[:_PICK_SCAN] if needle in str(o).casefold()][:PICK_OFFERS]
    else:
        found = list(items[:PICK_OFFERS])
    return [{"pk": str(o.pk), "label": str(o)} for o in found]


def _tile_aspect(cfg: dict) -> str:
    """LB-3d-2: форма плитки категории — как у секции «Kategorien» главной."""
    return siteconfig.CATEGORY_TILE_ASPECTS.get(
        siteconfig.section_style(cfg, "categories"), "aspect-[4/3]"
    )


def resolve(cfg: dict, data: dict, tenant=None) -> dict:
    """Всё, что нужно разметке блока: карточки + вид + заголовок + «Alle N →».

    `tenant` нужен подписям по типу бизнеса («Menü-Pakete» у гастро); без него —
    подпись реестра."""
    data = data or {}
    source = _source(data)
    view = effective_view(cfg, data)
    # LB-4c: вид-композиция блока — тот же реестр, что у секции главной его источника.
    style = data.get("style", "") if data.get("style") in siteconfig.list_styles(source) else ""
    price_list = source == "products" and style.startswith("preisliste")
    limit = view["limit"]
    if price_list and not data.get("limit"):
        limit = _PRICE_LIST_LIMIT  # прайс сканируют, а не листают — как у секции главной
    pick = data.get("pick") if source in siteconfig.LIST_PICK_SOURCES else None
    if pick:
        # FB-27 R5: ручной состав — ровно выбранное, в порядке владельца
        items = picked(source, pick)
        total = len(items)
    else:
        items, total = _FETCHERS[source](data, limit, cfg)
    if source == "reviews":
        _attach_review_entities(items, tenant)
    # LB-3: «Demnächst» — карточки-превью («ab <дата>», без счётчика и покупки) и без
    # «Alle N →»: страницы будущих акций нет.
    # (при ручном составе правило не действует — и «Demnächst» тоже: выбраны идущие акции)
    preview = source == "promotions" and data.get("phase") == "upcoming" and not pick
    url = _all_url(data)
    aspect = ""
    if source == "categories":
        # свой вид блока сильнее секции «Kategorien»; без него — её форма плитки.
        # Не `.get(style) or …`: у реестра есть ключ "" (дефолт 4:3), и пустой вид
        # блока перебивал бы форму, выбранную владельцем у секции.
        aspect = (siteconfig.CATEGORY_TILE_ASPECTS.get(style) if style else "") or _tile_aspect(cfg)
    cat_view = {}
    if source == "categories" and style:
        # FB-32: виды каталога у блока «Liste» — тот же построитель, что у секции и каталога
        from apps.catalog import category_views

        # при ручном составе слаг категории не действует (выбраны свои категории, и
        # их полки — из товаров подкатегорий тоже, как без выбора)
        cat_view = category_views.for_style(
            items, style, path_mode=bool(data.get("category")) and not pick
        )
    scene = None
    if source == "products" and data.get("out") == "szene" and not price_list:
        from apps.collections import scene as scenes

        scene = scenes.build(data.get("collection", ""), items)
    return {
        "scene": scene,
        "scene_more": url if scene and total > len(scene["rows"]) and not preview else "",
        "cat_view": cat_view,
        "source": source,
        "items": items,
        "total": total,
        # «Alle N →» — только когда показаны не все и есть КУДА вести (у отзывов и
        # «Demnächst» страницы всего списка нет); у прайс-листа ссылка — в его карточке
        "more": total > len(items) and not preview and bool(url) and not price_list,
        "preview": preview,
        "url": url,
        "label": _label(data, items, tenant),
        "intro": data.get("intro", ""),
        "aspect": aspect,
        "style": style,
        "price_list": price_list,
        # чипы «Ending soon» композиций spotlight/banner — из выборки ЭТОГО блока
        "ending_soon": (
            promotions_ending_soon(data)
            if source == "promotions" and style in ("spotlight", "banner") and not preview
            else []
        ),
        "type": data.get("type", "") if source == "promotions" else "",
        # у блока ОДНОГО типа метка типа на карточке — шум (все одинаковые); у
        # смешанной выдачи она говорит, откуда акция (как в результатах, N-2)
        "in_group": bool(data.get("type")),
        **{k: view[k] for k in ("layout", "grid", "mode", "card")},
    }


def resolve_for(request, cfg: dict, data: dict) -> dict:
    """`resolve` с кэшем на запрос: одна выборка на блок, сколько бы раз её ни спросили.

    LB-3: чипам Sprungleiste страницы акций нужны подписи и счётчики блоков, а сами
    блоки потом рисует тег `list_block`. Конфиг у них один (черновик при `?preview=1`,
    та же локализация), поэтому ключом служат данные блока. Без `request` — без кэша.
    """
    import json

    data = data or {}
    try:
        memo = request._list_block_memo
    except AttributeError:
        memo = {}
        try:
            request._list_block_memo = memo
        except AttributeError:  # чужой объект без атрибутов — считаем без кэша
            return resolve(cfg, data, getattr(request, "tenant", None))
    key = json.dumps(data, sort_keys=True, default=str)
    if key not in memo:
        memo[key] = resolve(cfg, data, getattr(request, "tenant", None))
    return memo[key]


# ─────────────────── LB-4: встроенные списки главной ───────────────────
# План docs/lb4-home-lists-archetypes-plan-2026-10-04.md §3–§4. Списочная секция
# главной (`products`, `promotions`, …) — блок «Liste» с закреплённым источником:
# выборку делает тот же фетчер, что у блока, а её разметку — прежний шаблон секции.

# Легаси-поле `source` секции товаров (M20U-7) → оси блока (сортировка, «только…»).
_LEGACY_PRODUCT_SOURCES = {
    "featured_first": ("featured", ""),
    "newest": ("newest", ""),
    "featured_only": ("newest", "featured"),
}


def section_data(row: dict) -> dict:
    """Данные блока «Liste» для встроенной строки главной.

    Источник — по ключу строки; явные оси «ЧТО» строки (`row["data"]`) сильнее
    легаси-поля `source` товаров, которое лишь предзаполняет сортировку и «только…»."""
    source = siteconfig.BUILTIN_LIST_SOURCES[row["key"]]
    data = {"source": source, **(row.get("data") or {})}
    if source == "products":
        legacy = row.get("source") or siteconfig.PRODUCT_SOURCE_DEFAULT
        sort, only = _LEGACY_PRODUCT_SOURCES.get(legacy, _LEGACY_PRODUCT_SOURCES["featured_first"])
        data.setdefault("sort", sort)
        if only and not data.get("only"):
            data["only"] = only
    return data


def own_choice(row: dict) -> bool:
    """Владелец сам выбрал, ЧТО показывает секция товаров: категория, «только…» или порядок."""
    data = section_data(row)
    if data.get("only") or data.get("category") or data.get("collection"):
        return True
    return (data.get("sort") or "featured") != "featured"


def section_limit(cfg: dict, row: dict):
    """Сколько карточек у встроенной строки: лимит секции (и её «ряды», LAY-3c), а у
    услуг и номеров, где лимита нет, — все или «колонки × ряды», если ряды заданы
    (раньше «Reihen» у них ничего не меняли)."""
    key = row["key"]
    if key in siteconfig.GRID_SECTION_LIMITS:
        return siteconfig.section_limit(cfg, key)
    # FB-29: в узкой секции колонок меньше — «колонки × ряды» считаем по ним же
    layout = siteconfig._narrow_layout(row.get("layout") or {}, row.get("width"))
    return siteconfig.effective_limit(layout) or None


def resolve_section(cfg: dict, row: dict) -> dict:
    """Выборка встроенной строки главной: карточки, сколько всего, «View all» с тем же
    фильтром и форма карточки строки ("" — дефолт сайта)."""
    data = section_data(row)
    items, total = _FETCHERS[data["source"]](data, section_limit(cfg, row), cfg)
    return {
        "items": items,
        "total": total,
        "url": _all_url(data),
        # сентинел «Standard» — сырым (S23w-low, сверено в 24n): читатели формы карточки не знают
        # его ключа и рисуют базовую форму; "" здесь значило бы «как на сайте» — не то же самое
        "card": data.get("card", ""),
        "data": data,
    }


# LB-4b: поля «ЧТО» строки встроенного списка в Студии (`sl_<ключ>_<поле>`) — фильтры
# всех источников + сортировка + форма карточки; normalize хранит только поля
# источника строки.
BUILTIN_WHAT_FIELDS = (
    "type",
    "endet",
    "rabatt",
    "ziel",
    "category",
    "collection",
    "only",
    "event_category",
    "country",
    "sort",
    "card",
)


def fold_product_source(entry: dict) -> None:
    """Выбор «сортировка + только…» секции товаров, выразимый легаси-полем `source`,
    сохраняется им: данные строки не растут у тех, кто ничего не менял, а сборки,
    киты и прежние шаблоны видят привычное значение."""
    data = entry.get("data")
    if not isinstance(data, dict):
        return
    sort = data.get("sort") or "newest"  # пустой пункт = порядок каталога по умолчанию
    only = data.get("only") or ""
    for legacy, (legacy_sort, legacy_only) in _LEGACY_PRODUCT_SOURCES.items():
        if sort == legacy_sort and only == legacy_only:
            entry["source"] = legacy
            data.pop("sort", None)
            data.pop("only", None)
            return
    entry["source"] = siteconfig.PRODUCT_SOURCE_DEFAULT


def section_all_url(row) -> str:
    """«View all» встроенной строки — туда, где виден весь список с тем же фильтром
    (категория → её страница, тип акции → страница типа, подборка → `?kollektion=`).
    Без фильтра — прежний адрес листинга."""
    if not isinstance(row, dict) or row.get("key") not in siteconfig.BUILTIN_LIST_SOURCES:
        return ""
    return _all_url(section_data(row))


def price_list_products(row):
    """Товары прайс-вида встроенной секции: фильтры СТРОКИ («ЧТО» владельца) — без
    легаси-поля `source`, которое прайс-лист никогда не учитывал (паритет)."""
    data = {"source": "products", **((row or {}).get("data") or {})}
    data.pop("sort", None)  # у прайс-листа свой порядок — по группам
    return products_queryset(data)


def promotions_ending_soon(data: dict, days: int | None = None, limit: int | None = None) -> list:
    """Чипы «Ending soon» стилей spotlight/banner: акции ТОГО ЖЕ фильтра строки,
    заканчивающиеся в ближайшие `days` дней — из полной выборки, не из среза.
    FB-33 21d2: окно и потолок по умолчанию — те же, что у полосы «Endet bald» страницы акций
    (`promo_parts.ENDING_DAYS`/`ENDING_LIMIT`, ответ 10: чипы главной сводятся в тот же блок)."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.promotions import promo_parts
    from apps.promotions.facets import PromoFacets
    from apps.promotions.models import Promotion

    days = promo_parts.ENDING_DAYS if days is None else days
    limit = promo_parts.ENDING_LIMIT if limit is None else limit
    if data.get("phase") == "upcoming":
        return []  # у будущих акций срока «Endet …» нет
    items = PromoFacets().apply(
        Promotion.objects.filter(Promotion.on_sale_q()).order_by("-created_at"),
        {
            "gruppe": data.get("type", ""),
            "endet": data.get("endet", ""),
            "rabatt": data.get("rabatt") or 0,
            "ziel": data.get("ziel", ""),
        },
    )
    soon = timezone.now() + timedelta(days=days)
    if isinstance(items, list):
        return [p for p in items if p.ends_at and p.ends_at <= soon][:limit]
    return list(items.filter(ends_at__isnull=False, ends_at__lte=soon)[:limit])


def _is_list(block) -> bool:
    return (
        isinstance(block, dict)
        and block.get("enabled", True)
        and siteconfig.cblock_type(block.get("key")) == "list"
        and isinstance(block.get("data"), dict)
    )


def overview_blocks(cfg: dict) -> dict:
    """LB-3: блоки «Liste» страницы акций и что из встроенного обзора они заменяют.

    План §12.2/§12.8. Режим блоков включает ВКЛЮЧЁННЫЙ блок с акциями (над списком
    или под ним); блок товаров его не включает. Встроенное гасит только РАВНОЗНАЧНЫЙ
    блок — показывающий то же множество акций (лимит и сортировка не в счёт):

    * `types` — рубрики, чья секция уходит из основного списка: блок «тип X» без
      сужающих фильтров. Встроенные типы (`sys:*`) ничего не гасят — они пересекают
      рубрики, и секций по ним нет;
    * `ending` — блоки «Endet …» без типа и без «−N %»: кандидаты погасить полосу
      «Ending soon» (гасят, только если им есть что показать — решает вьюха по выдаче);
    * `upcoming` — есть блок «Demnächst» без типа: «Vorschau» не нужна.
    """
    from apps.promotions import promo_types

    cfg = cfg or {}
    rows = (cfg.get("page_blocks") or {}).get("promos") or []
    above, below = siteconfig.split_at_main(rows)
    above = [b for b in above if _is_list(b)]
    below = [b for b in below if _is_list(b)]
    types: set = set()
    ending: list = []
    upcoming = False
    for block in above + below:
        data = block["data"]
        if _source(data) != "promotions":
            continue
        kind = str(data.get("type") or "")
        # LB-4d: «Gilt für» сужает выборку, как скидка: «Wochen · für Zimmer» не
        # заменяет рубрику, «Endet heute · für Zimmer» — полосу «Ending soon»,
        # «Demnächst · für Zimmer» — «Vorschau» (иначе обзор терял бы акции других целей).
        target = data.get("ziel")
        if data.get("phase") == "upcoming":
            upcoming = upcoming or not (kind or target)
        elif kind:
            narrowed = data.get("endet") or data.get("rabatt") or target
            if not narrowed and not promo_types.is_builtin(kind):
                types.add(kind)
        elif data.get("endet") and not data.get("rabatt") and not target:
            # «Endet … · ab −50 %» — уже выборка, чем «Ending soon» и срок целиком:
            # такой блок — витрина поверх, а не замена (ревью LB-3)
            ending.append(block)
    active = any(_source(b["data"]) == "promotions" for b in above + below)
    return {
        "active": active,
        "above": above,
        "below": below,
        "types": types,
        "ending": ending,
        "upcoming": upcoming,
    }


_FROM_LABELS = {
    "type": gettext_lazy("wie der Typ"),
    "page": gettext_lazy("wie die Seite"),
    "site": gettext_lazy("wie die Website"),
    "default": gettext_lazy("Standard"),
}


def view_hint(cfg: dict, data: dict) -> dict:
    """Всё, что нужно строке редактора: подписи «пустых» пунктов вида (ОТКУДА придёт
    значение и какое) и наборы пунктов с отметкой источника.

    Без подписи «пусто» читалось бы как «ничего», хотя блок показывает вид своего
    типа или страницы — владелец не видел бы, что именно он наследует.
    """
    from apps.promotions.facets import DISCOUNT_PRESETS

    base = base_view(cfg, data)
    layout = base["layout"]
    source = _source(data)
    kind = siteconfig.LIST_SOURCES[source]["card"]
    mode_key = siteconfig.output_mode(layout)
    return {
        "layout_from": str(_FROM_LABELS[base["layout_from"]]),
        "card_from": str(_FROM_LABELS[base["card_from"]]),
        "mode_key": mode_key,
        "mode": _("Slider") if mode_key == "slider" else _("Raster"),
        "cols": layout["cols"],
        "rows": layout.get("rows") or "",
        "card": str(card_forms.label_for(base["card"], kind) or _("Standard")),
        "limit": siteconfig.LIST_LIMIT_DEFAULT,
        "discounts": DISCOUNT_PRESETS,
        "sorts": sort_options(cfg),
        "cards": card_options(),
        "source_label": str(siteconfig.LIST_SOURCES[source]["label"]),
        # LB-3d-2: строки, которым у источника нечего предложить, скрыты (STU-9):
        # сортировки нет у туров/наборов/категорий, формы карточки — у категорий
        "sort_sources": " ".join(
            s for s in siteconfig.LIST_SOURCES if siteconfig.list_sort_keys(s)
        ),
        "card_sources": " ".join(s for s, spec in siteconfig.LIST_SOURCES.items() if spec["card"]),
        # FB-33 M1: виды без карточки — у них строка «Kartenform» скрыта
        "cardless_styles": " ".join(k for k, v in card_forms.VIEW_SHAPES.items() if not v),
        # LB-4c: виды-композиции — по источнику (реестр видов секции главной)
        "styles": [
            (key, str(siteconfig.SECTION_STYLE_LABELS.get(key, key)), src)
            for src, keys in siteconfig.LIST_STYLES.items()
            for key in keys
        ],
        "style_sources": " ".join(siteconfig.LIST_STYLES),
    }


# LB-3d-3: источники без провайдера фасетов, но со своим порядком («пусто» — первый).
_OWN_SORTS = {
    "reviews": (("", gettext_lazy("Neueste zuerst")), ("best", gettext_lazy("Beste zuerst"))),
}


def sort_options(cfg: dict | None = None) -> list[tuple[str, str, str]]:
    """[(ключ, подпись, источники)] сортировок — подписи у провайдеров фасетов, те же,
    что видит посетитель на витрине. Сортировка провайдера по умолчанию = пустой ключ.

    LB-3d: строки сводятся по паре (ключ, подпись), а не по ключу: пустой пункт значит
    у каждого источника СВОЁ («новые» у акций, «по имени» у услуг, «по дате» у событий),
    и общая подпись соврала бы. Если у страницы источника есть порядок владельца,
    пустой пункт так и подписан — «wie die Seite: …», как пустые оси вида.
    """
    from apps.core.facets import provider_for

    merged: dict[tuple[str, str], list] = {}
    for source, spec in siteconfig.LIST_SOURCES.items():
        provider = provider_for(spec["facets"])
        options = list(_OWN_SORTS.get(source) or provider.sort_options())
        default = "" if source in _OWN_SORTS else provider.default_sort
        if source == "products":
            options.insert(1, ("featured", _("Empfohlene zuerst")))
        labels = {key: str(label) for key, label in options}
        page = _page_sort(cfg, source) if cfg else ""
        for key, label in options:
            key = "" if key == default else key
            label = str(label)
            if key == "" and page:
                label = f"{_FROM_LABELS['page']}: {labels.get(page, page)}"
            merged.setdefault((key, label), []).append(source)
    return [(key, label, " ".join(srcs)) for (key, label), srcs in merged.items()]


def card_options() -> list[tuple[str, str, str]]:
    """[(ключ, подпись, источники)] форм карточки — реестр `core.card_forms` (DL-19)."""
    out = []
    for key, label, _hint, kinds in card_forms.CARD_FORMS:
        if not key:
            continue
        srcs = [s for s, spec in siteconfig.LIST_SOURCES.items() if spec["card"] in kinds]
        if srcs:
            out.append((key, str(label), " ".join(srcs)))
    return out


# ─────────────────── LB-1b: пилюля охвата «Den ganzen Typ» ───────────────────
#
# План — `docs/lb-list-blocks-plan-2026-10-02.md` §10. Хранение не новое: тот же
# `promo_groups[тип].layout/card`, что пишут экран «Aktionstypen» и страница типа.

_VIEW_AXES = ("out", "cols", "rows", "speed", "card")
_LAYOUT_AXES = ("out", "cols", "rows", "speed")


def _list_rows(rows) -> list[dict]:
    return [
        item
        for item in rows or ()
        if isinstance(item, dict)
        and siteconfig.cblock_type(item.get("key")) == "list"
        and isinstance(item.get("data"), dict)
    ]


def _axis_int(raw, low: int, high: int) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 0
    return value if low <= value <= high else 0


def _type_layout(cfg: dict, data: dict, kind: str = "") -> dict:
    """Раскладка типа из осей блока; {} — у блока нет ни одной годной оси раскладки
    (настройку типа не трогаем, FB-33 ст.23 23x).

    Слой раскладки у типа «всё или ничего»: `base_view` берёт раскладку типа ЦЕЛИКОМ
    и страницу уже не читает. Поэтому основа — та раскладка, которую блок показывает
    наследованной (`base_view` с типом: своя раскладка типа, иначе СТРАНИЦЫ), а оси
    блока ложатся поверх: пустое «Spalten» с подписью «wie die Seite: 4» обязано дать
    4, а не дефолт нормализации, «Raster» поверх ленты страницы — сетку, а одна ось
    «Reihen» не сбрасывает колонки и ленту типа (23x, ревью HIGH).
    """
    out = data.get("out") if data.get("out") in siteconfig.LIST_OUTPUTS else ""
    cols = _axis_int(data.get("cols"), 1, 6)
    ints = {
        axis: _axis_int(data.get(axis), low, high)
        for axis, low, high in (("rows", 1, 6), ("speed", 3, 15))
    }
    if not (out or cols or any(ints.values())):
        return {}
    view = {"source": "promotions", "type": kind} if kind else {"source": "promotions"}
    layout = dict(base_view(cfg, view)["layout"])
    if out == "slider":
        layout["scroll"] = True
    elif out == "grid":
        layout.pop("scroll", None)
        layout.pop("balance", None)
    if cols:
        # как экран «Aktionstypen» (`promo_type_save`) — одно хранение, одна форма
        layout["preset"] = f"cols{cols}"
        layout["cols"] = cols
    for axis, value in ints.items():
        if value:
            layout[axis] = value
    return layout


def type_kind(item) -> str:
    """FB-33 M4c: тип акции блока «Liste» с источником «Aktionen»; пусто — не «Liste», не
    акции или тип не задан."""
    data = item.get("data") if isinstance(item, dict) else None
    if not isinstance(data, dict) or siteconfig.cblock_type(item.get("key")) != "list":
        return ""
    if _source(data) != "promotions":
        return ""
    return str(data.get("type") or "").strip()


def type_scope_kind(item) -> str:
    """FB-33 M4c: тип акции, которому блок «Liste» может отдать свой вид («Den ganzen
    Typ»); пусто — охват не предлагается: не «Liste» с типом акции (`type_kind`) или у блока
    нет ни одной своей оси вида — отдавать нечего, а пустой вид стёр бы настройки типа.
    Одно условие для поля окна блока, черновика и `apply_type_scope`."""
    kind = type_kind(item)
    if not kind:  # и None (ref не нашёлся), и блок без `data` — ревью 24n HIGH
        return ""
    data = item["data"]
    # ось раскладки — любая непустая: битую `_scope_items` снимает с блока (замок 23x)
    own = any(data.get(axis) for axis in _LAYOUT_AXES) or _good_card(data.get("card"))
    return kind if own else ""


def _good_card(card) -> bool:
    """Годная ось карточки блока акций: «Standard» или форма реестра акций; битая (неизвестный
    ключ) своей осью не считается — окно не предлагает «Den ganzen Typ», которому нечего
    отдать (24n, S23x-broken-card-scope)."""
    card = card.strip() if isinstance(card, str) else ""
    return card == card_forms.STANDARD or card in card_forms.keys_for(card_forms.PROMO)


def apply_type_scope(cfg: dict, ids, rows) -> None:
    """LB-1b: блоки в режиме «Den ganzen Typ» отдают свой вид ТИПУ акции.

    Для блока `list` с источником «Aktionen», типом и хотя бы одной своей осью вида
    (`type_scope_kind`): оси вида уходят в `promo_groups[тип]`, а у блока очищаются — он
    следует за типом, как все блоки этого типа. Блок без своих осей вид типа не трогает
    (ревью M4c: иначе повторный выбор охвата стирал бы настройки типа). Шаблон страницы
    типа (`style`) и чужие типы не трогаются.

    FB-33 M4c: охват выбирают в окне блока, черновик страницы держит выбор отдельно от
    данных блока (`aufbau_draft.SCOPE_KEY`): `ids` — {id блока: тип на момент выбора} (тип
    у блока уже другой — вид не уходит), `rows` — строки страницы черновика (блоки других
    страниц не обходятся); оба аргумента обязательны (M7d). Нет строк (`rows` пуст или None) —
    делать нечего, весь конфиг не обходится (служебный `scope` в конфиге не хранится).
    """
    if not isinstance(cfg, dict):
        return
    items = _list_rows(rows)
    types = _scope_items(cfg, items, ids if isinstance(ids, dict) else {}, None)
    if types is not None:
        cfg["promo_groups"] = types


def _scope_items(cfg: dict, items, ids: dict, types):
    """Ядро `apply_type_scope`: оси вида блоков в охвате «Den ganzen Typ» — типу акции
    (`types` — рабочая копия `promo_groups` либо None), у блока они снимаются; служебный
    `scope` снимается всегда. Мутирует `data` блоков; возвращает `types`."""
    from apps.promotions import promo_types

    for item in items:
        data = item["data"]
        scoped = data.pop("scope", None) == "type"
        kind = type_scope_kind(item)
        if not kind or not (scoped or ids.get(item.get("id")) == kind):
            continue
        if types is None:
            raw = cfg.get("promo_groups")
            types = dict(raw) if isinstance(raw, dict) else {}
        entry = dict(promo_types.settings_for(types, kind))
        card = data.get("card")
        card = card.strip() if isinstance(card, str) else ""
        # FB-33 ст.23 23x (7.1, решение владельца №3: A): ось, не заданная в блоке, тип не
        # трогает (Л8) — блок только с карточкой не стирает раскладку типа, блок только с
        # раскладкой — его карточку, одна ось раскладки — прочие оси раскладки типа; битая
        # ось блока своей не считается.
        layout = _type_layout(cfg, data, kind)
        if layout:
            entry["layout"] = layout
        # 23w: «Standard» уходит типу, как любая форма
        if _good_card(card):
            entry["card"] = card
        types[kind] = entry
        for axis in _VIEW_AXES:
            data.pop(axis, None)
    return types


def _stray_scope(value) -> bool:
    rows = value.get("rows") if isinstance(value, dict) else None
    return any("scope" in item["data"] for item in _list_rows(rows))


class ScopeCopies(NamedTuple):
    """Итог `apply_type_scope_copies`: записано, пропущено (битая копия или результат, не
    прошедший проверку, — по одной, M6c2a), отложено потолком
    (`remaining` — следующему Save) и `refused` — код отказа проверки ("" — отказа нет;
    при отказе ни одна копия не записана, `cfg` не менялся)."""

    done: int
    skipped: int
    remaining: list
    refused: str = ""


# jsonpath предпроверки: строка копии со служебным `scope` в данных (формат копии —
# `{"v": 1, "rows": [{"key", "id", "data": {…}}, …]}`, `object_structure`). Надмножество
# `_stray_scope` (тип строки не сверяется) — точный отбор делает обход
_SCOPE_JSONPATH = "$.rows[*].data.scope"


def _scope_copy_kinds() -> tuple:
    """Ревью БД M6b2 MEDIUM-3: виды, у которых есть копия со служебным `scope`, — один
    `EXISTS` на вид (`structure @? jsonpath`), без чтения JSON копий. Пусто — обход
    (`object_structure.walk`, JSON всех копий) на Save Студии не нужен."""
    from django.db.models import BooleanField
    from django.db.models.expressions import RawSQL

    from apps.core import object_structure

    found = []
    for kind in object_structure.KINDS:
        model = object_structure.model_of(kind)
        column = f'"{model._meta.db_table}"."{model._meta.get_field("structure").column}"'
        has_scope = RawSQL(f"{column} @? %s", (_SCOPE_JSONPATH,), output_field=BooleanField())
        if model.objects.filter(has_scope).exists():  # только живые (ревью M6c2a)
            found.append(kind)
    return tuple(found)


def apply_type_scope_copies(cfg: dict) -> ScopeCopies | None:
    """FB-33 M6b2 (§5.2a, §6.2 Б): страховка `apply_type_scope` для своих структур страниц
    (`object_structure.walk`) — служебный `scope` из старых данных снимается, охват «Den
    ganzen Typ» отдаёт вид типу в `cfg["promo_groups"]` (мутирует `cfg`, как
    `apply_type_scope`). Копии пишет только `object_structure.patch_system(caller="type_scope")`
    — только сужение, не больше `PATCH_WEB_MAX` копий за вызов.

    Звать на Save Студии В ОДНОЙ ТРАНЗАКЦИИ с записью конфига (копии и `promo_groups`
    пишутся вместе), не из превью и не из автосейва: функция пишет в базу. `remaining` —
    следующему Save (мёртвый `scope` в копии витрина безвредно игнорирует).
    → `ScopeCopies` | None (чистить нечего). Отказ проверки копии — `refused` с кодом и
    запись в журнал, `cfg` не меняется."""
    from apps.core import object_structure
    from apps.core.aufbau_draft import DraftConflict
    from apps.core.site_schema import SchemaError

    if not isinstance(cfg, dict):
        return None
    kinds = _scope_copy_kinds()
    if not kinds:
        return None
    refs = [r for r, value in object_structure.walk(kinds, live=True) if _stray_scope(value)]
    if not refs:
        return None
    seen: dict = {}

    def transform(copy: dict, r):
        if not _stray_scope(copy):
            return None
        seen[r] = _scoped_rows(cfg, r.kind, copy.get("rows"))
        _scope_items(cfg, _list_rows(copy.get("rows")), {}, {})  # у копии — снять, вид — ниже
        return copy

    try:
        done = object_structure.patch_system(refs, transform, caller="type_scope", with_ref=True)
    except (SchemaError, DraftConflict) as exc:
        logger.error("apply_type_scope_copies: refused (%s), %d copies left", exc, len(refs))
        return ScopeCopies(0, 0, refs, str(exc) or type(exc).__name__)
    if done.skipped:
        logger.warning("apply_type_scope_copies: %d broken copies skipped", done.skipped)
    # ревью M6c2a: вид типу отдают только записанные копии (пропущенная копия охват держит)
    types = None
    for r in done.written:
        types = _scope_items(cfg, _list_rows(seen.get(r)), {}, types)
    if types is not None:
        cfg["promo_groups"] = types
    return ScopeCopies(done.done, done.skipped, list(done.remaining))


def _scoped_rows(cfg: dict, kind: str, rows) -> list:
    """Строки копии для вида типа — в канонической форме читателя: тип, оси и карточка такие,
    какими их видит витрина (ревью M6c2a, SR LOW: ключ типа из сырых данных копии в
    `promo_groups` не идёт); служебный `scope` — из сырой строки (каноника его срезает)."""
    from apps.core import object_structure

    scopes = {x.get("id"): x["data"]["scope"] for x in _list_rows(rows) if "scope" in x["data"]}
    host = object_structure.shared_host(cfg, kind)
    out = object_structure.canonical_rows(host, rows)
    for item in _list_rows(out):
        if item.get("id") in scopes:
            item["data"]["scope"] = scopes[item["id"]]
    return out


def editor_options(
    data: dict,
    live_types=None,
    categories=None,
    sources=None,
    collections=None,
    themes=None,
    countries=None,
    review_kinds=None,
    targets=None,
) -> dict:
    """Пункты селекторов строки, которых нет в живых списках (класс W0).

    Селектор типа строится из ЖИВЫХ типов, категорий — из активных. Без своего пункта
    значение блока не было бы выбрано, браузер отправил бы первый пункт («Alle»), и
    Save молча превратил бы блок «Räumung» в блок «все акции». Плюс подпись типа для
    пилюли охвата.
    """
    from apps.promotions import promo_types

    data = data if isinstance(data, dict) else {}
    out: dict = {}
    kind = str(data.get("type") or "")
    if kind:
        label = dict(live_types or []).get(kind)
        if label is None:
            # gettext — вне f-строки: xgettext выражения f-строк не извлекает (I18N-13)
            empty = _("derzeit leer")
            label = f"{promo_types.label_for(kind)} ({empty})"
            out["orphan_type"] = (kind, label)
        out["type_label"] = label
    category = str(data.get("category") or "")
    if category and category not in {slug for slug, _label in (categories or [])}:
        gone = _("nicht verfügbar")
        out["orphan_category"] = (category, f"{category} ({gone})")
    # LB-3d: источник выключенного модуля, удалённая подборка, тема без событий —
    # значение блока остаётся в селекторе выбранным (иначе Save молча сменил бы его
    # на первый пункт: блок номеров стал бы блоком акций).
    source = _source(data)
    if sources is not None and source not in {key for key, _label in sources}:
        off = _("derzeit aus")
        label = siteconfig.LIST_SOURCES[source]["label"]
        out["orphan_source"] = (source, f"{label} ({off})")
    collection = str(data.get("collection") or "")
    if collection and collection not in {row[0] for row in (collections or [])}:
        gone = _("nicht verfügbar")
        out["orphan_collection"] = (collection, f"{collection} ({gone})", source)
    theme = str(data.get("event_category") or "")
    if theme and theme not in {key for key, _label in (themes or [])}:
        empty = _("derzeit leer")
        from apps.events import taxonomy

        named = taxonomy.category_label(theme) or theme
        out["orphan_theme"] = (theme, f"{named} ({empty})")
    # LB-3d-2: страна, по которой больше нет опубликованных туров
    country = str(data.get("country") or "")
    if country and country not in {key for key, _label in (countries or [])}:
        empty = _("derzeit leer")
        out["orphan_country"] = (country, f"{country} ({empty})")
    # LB-3d-3: отзывы о сущностях выключенного модуля
    entity = str(data.get("entity") or "")
    if entity and entity not in {key for key, _label in (review_kinds or [])}:
        off = _("derzeit aus")
        out["orphan_entity"] = (entity, f"{review_kind_label(entity)} ({off})")
    # LB-4d: цель акции выключенного модуля («Gilt für: Zimmer» без модуля номеров)
    target = str(data.get("ziel") or "")
    if target in TARGET_SOURCES and target not in {key for key, _label in (targets or [])}:
        off = _("derzeit aus")
        named = source_label(TARGET_SOURCES[target])
        out["orphan_target"] = (target, f"{named} ({off})")
    return out


# LB-3d-3: подписи видов отзываемых сущностей (как источники блока) и их модули.
_REVIEW_KIND_SOURCES = {
    "product": "products",
    "service": "services",
    "stay": "stays",
    "event": "events",
    "combo": "combos",
}


def review_kind_label(kind: str, tenant=None) -> str:
    """Подпись вида сущности отзыва — подпись одноимённого источника блока."""
    source = _REVIEW_KIND_SOURCES.get(kind)
    return source_label(source, tenant) if source else kind


def review_kinds(tenant) -> list[tuple[str, str]]:
    """[(вид, подпись)] видов сущностей отзыва с включённым модулем — пункты фильтра."""
    out = []
    for kind, source in _REVIEW_KIND_SOURCES.items():
        module = siteconfig.LIST_SOURCES[source]["module"]
        try:
            active = bool(tenant is not None and tenant.is_module_active(module))
        except Exception:  # noqa: BLE001
            active = False
        if active:
            out.append((kind, review_kind_label(kind, tenant)))
    return out


def target_label(target: str) -> str:
    """«Angebote für Zimmer» — подпись цели акции на языке витрины (чип /aktionen/,
    заголовок блока без своего). Фразой целиком: у подписи источника в ru/uk/tr был
    бы не тот падеж и число («Номер» рядом с «Услуги»)."""
    return str(_TARGET_LABELS[target]) if target in _TARGET_LABELS else ""


def promo_targets(tenant) -> list[tuple[str, str]]:
    """LB-4d: [(цель, подпись)] пунктов «Gilt für» — цели с включённым модулем."""
    out = []
    for target in siteconfig.LIST_PROMO_TARGETS:
        source = TARGET_SOURCES[target]
        if _module_on(tenant, SOURCE_MODULES[source]):
            out.append((target, source_label(source, tenant)))
    return out


# ───────────────────────── LB-4d: библиотека «＋» ─────────────────────────

# главный товар архетипа (секция главной) → источник блока
_PRIMARY_SECTION_SOURCES = {
    "products": "products",
    "stay_rooms": "stays",
    "services": "services",
    "events": "events",
    "promotions": "promotions",
}
# Чего проба наполненности не учитывает: вид и подпись ничего не меняют, а срок
# («Endet heute», «Demnächst», «в ближайшие 14 дней») и скидка меняются день ото дня —
# пресет «Endet heute» нужен и в день, когда сегодня ничего не заканчивается (блок
# сам прячется, пока ему нечего показать).
_PROBE_DROP = frozenset(
    {"endet", "phase", "rabatt", "sort", "limit", "out", "cols", "rows", "speed"}
    | {"card", "style", "title", "intro"}
)


def _module_on(tenant, module: str) -> bool:
    try:
        return bool(tenant is not None and tenant.is_module_active(module))
    except Exception:  # noqa: BLE001
        return False


def primary_source(tenant) -> str:
    """Источник «главного товара» архетипа: номера у отеля, услуги у салона, товары у
    магазина, туры у тур-оператора. Пусто — главного списка нет (заявки Handwerker)."""
    from apps.core import archetypes

    try:
        source = _PRIMARY_SECTION_SOURCES.get(archetypes.primary_section(tenant) or "", "")
        if source == "events" and archetypes.has_tours(tenant):
            return "tours"
    except Exception:  # noqa: BLE001
        return ""
    return source


def _about(data: dict) -> str:
    """О чём пресет: у «Angebote für Zimmer» — о номерах, иначе — его источник."""
    target = data.get("ziel")
    return TARGET_SOURCES[target] if target in TARGET_SOURCES else _source(data)


def _shows_something(cfg: dict, data: dict, seen: dict) -> bool:
    """Есть ли у выборки пресета что показать — тем же движком, что рисует блок."""
    probe = {k: v for k, v in data.items() if k not in _PROBE_DROP}
    if probe.get("only") == "soon":
        probe.pop("only")
    key = tuple(sorted(probe.items()))
    if key not in seen:
        try:
            if probe["source"] == "products":
                # каталогу хватает EXISTS: карточки (рейтинги, промо-цены) не нужны
                items = products_queryset(probe)
                seen[key] = items.exists() if hasattr(items, "exists") else bool(items)
            else:
                seen[key] = bool(_FETCHERS[probe["source"]](probe, 1, cfg)[0])
        except Exception:  # noqa: BLE001
            seen[key] = True  # проба упала — пресет предлагаем: пустой блок честно скажет
    return seen[key]


def library_presets(tenant, cfg: dict | None = None) -> list[dict]:
    """LB-4d: пресеты блока «Liste» в библиотеке «＋» — для ЭТОГО бизнеса.

    Пресет предлагается, если включён модуль его источника (у «Angebote für …» — ещё и
    модуль цели) и выборке есть что показать: пустой блок обещал бы витрину, которой
    нет (правило STU-9). Главный товар архетипа предлагается и пустым — его заводят
    первым. Пресеты про главный товар — впереди, дальше — порядок реестра.
    """
    presets = siteconfig.CBLOCK_VARIANTS.get("list", [])
    if tenant is None:
        return list(presets)
    if cfg is None:
        cfg = siteconfig.normalize(getattr(tenant, "site_config", None) or {})
    primary = primary_source(tenant)
    seen: dict = {}
    out = []
    for preset in presets:
        data = siteconfig._clean_list_block(preset.get("data") or {})
        modules = [SOURCE_MODULES[data["source"]]]
        if data.get("ziel"):
            modules.append(SOURCE_MODULES[TARGET_SOURCES[data["ziel"]]])
        if not all(_module_on(tenant, m) for m in modules):
            continue
        if data["source"] != primary and not _shows_something(cfg, data, seen):
            continue
        out.append((preset, _about(data) == primary))
    return [preset for preset, _first in sorted(out, key=lambda pair: not pair[1])]
