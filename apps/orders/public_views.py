"""Витрина Click & Collect (Track D / D2a): корзина-сессия + оформление самовывоза.

Корзина — dict {product_id: qty} в сессии (без аккаунта, как бронь акций).
Защита формы — как у брони: honeypot (website) + rate-limit по IP
(apps.core.ratelimit). Если модуль orders у бизнеса выключен — всех страниц
просто нет (404), кнопка на витрине тоже скрыта.
"""

import logging

import stripe
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.formats import number_format
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_GET, require_POST

from apps.catalog.bargains import savings
from apps.catalog.combos import combo_labels
from apps.core import closures, page_settings, ratelimit, readiness
from apps.core.storefront_state import orders_active

from . import (
    delivery_choice,
    delivery_date,
    gift_wrap,
    inscription,
    pickup_choice,
    pickup_slots,
    preorder,
    refusal,
    shipping,
)
from . import payments as order_payments
from .models import Offer, Order
from .services import EmptyOrder, OutOfStock, PriceChanged, create_order

CART_SESSION_KEY = "cart"
RL_LIMIT = 5  # оформлений на IP
RL_WINDOW = 600  # за 10 минут
logger = logging.getLogger(__name__)


def _log_checkout_error(kind, pk, exc):
    from apps.billing import connect  # лениво, как остальные импорты billing в модуле

    connect.log_checkout_error(kind, pk, exc)


# Поиск по короткому reference_code (подтверждение/повтор) — троттлим перебор:
# щедрый лимит (легитимный клиент открывает свою страницу пару раз), но энумерация
# 30-битного кода становится непрактичной. MEDIUM-6.
CONFIRM_RL_LIMIT = 60
MAX_QTY = 50  # на позицию — защита от мусора


def _require_orders_active(request):
    if not orders_active(getattr(request, "tenant", None)):
        raise Http404


def _quote_cart(tenant) -> bool:
    """MEN-9: корзина-смета (просчёт без оплаты) — в ней и «nur auf Anfrage» уместен."""
    from apps.tenants import siteconfig

    return bool(siteconfig.normalize(getattr(tenant, "site_config", None) or {}).get("quote_cart"))


def _cart(request) -> dict:
    cart = request.session.get(CART_SESSION_KEY)
    return cart if isinstance(cart, dict) else {}


def _split_key(key):
    """Ключ корзины «pid:vid:o1-o2» → (pid, vid, [option_ids]).

    Сегменты опциональны (обратная совместимость): «pid», «pid:vid», «pid:vid:».
    """
    parts = key.split(":")
    pid = parts[0]
    vid = parts[1] if len(parts) > 1 else ""
    # Разделитель опций — запятая (НЕ дефис: UUID содержит дефисы).
    opt_ids = parts[2].split(",") if len(parts) > 2 and parts[2] else []
    return pid, vid, opt_ids


def _stored_key(cart, key):
    """Ключ строки в сессии: старую корзину («pid») страница показывает в виде «pid:»."""
    old = key.rstrip(":")
    return old if key not in cart and key.count(":") == 1 and old in cart else key


def _cart_key(product, variant, options, text="") -> str:
    """«pid:vid» или «pid:vid:o1-o2» — разные наборы Extras = разные позиции; четвёртый
    сегмент — надпись (FB-34.14): торты с разным текстом — разные позиции.

    Без опций третий сегмент не добавляем (совместимость со старыми ключами).
    """
    base = f"{product.pk}:{variant.pk if variant else ''}"
    if options or text:
        base += ":" + ",".join(sorted(str(o.pk) for o in options))
    return f"{base}:{inscription.pack(text)}" if text else base


def _cart_items(request):
    """[(product, variant|None, [options], qty), …] — позиции корзины без надписей."""
    return [row[:4] for row in _cart_rows(request)]


def _cart_rows(request):
    """[(product, variant|None, [options], qty, надпись, ключ), …]; мёртвые позиции отбрасываем.

    Ключ корзины — «pid:vid:o1-o2» (vid пустой = без варианта; третий сегмент —
    выбранные опции модификаторов, A4b). Старые ключи «pid»/«pid:vid» читаются.
    """
    from apps.catalog.models import Product, ProductVariant
    from apps.catalog.modifiers import options_from_ids

    cart = _cart(request)
    parsed = [(*_split_key(key), qty, key) for key, qty in cart.items()]
    products = {
        str(p.pk): p
        for p in Product.objects.filter(
            pk__in={row[0] for row in parsed}, is_active=True
        ).prefetch_related("modifier_groups__options")
    }
    variant_ids = {row[1] for row in parsed if row[1]}
    variants = {
        str(v.pk): v for v in ProductVariant.objects.filter(pk__in=variant_ids, is_active=True)
    }
    items = []
    for pid, vid, opt_ids, qty, key in parsed:
        product = products.get(pid)
        if product is None:
            continue
        variant = variants.get(vid) if vid else None
        if vid and (variant is None or variant.product_id != product.pk):
            continue  # вариант исчез/чужой — позицию отбрасываем
        options = options_from_ids(product, opt_ids) if opt_ids else []
        packed = key.split(":", 3)[3:]
        text = inscription.unpack(packed[0]) if packed else ""
        items.append((product, variant, options, qty, text, key))
    return items


def _cart_lines(items, promo_map=None, deals=None) -> list:
    """FB-34 D6: цена каждой строки корзины (`LinePrice`) — той же функцией, что create_order."""
    from apps.promotions.line_price import line_price, product_units

    units = product_units((p, q) for p, _v, _o, q in items)
    return [
        line_price(
            product,
            variant,
            qty,
            units=units[product.pk],
            promo=(promo_map or {}).get(product.pk),
            deals=(deals or {}).get(product.pk),
        )
        for product, variant, _options, qty in items
    ]


def _goods_cents(items, lines) -> dict:
    """{pk товара: сумма его строк в центах} — «показано» корзины и «к списанию» оформления."""
    from apps.catalog.modifiers import options_delta

    out: dict = {}
    for (product, _variant, options, qty), ln in zip(items, lines, strict=True):
        cents = int((ln.total + options_delta(options) * qty) * 100)
        out[str(product.pk)] = out.get(str(product.pk), 0) + cents
    return out


#: Ключ «товары с наборами минус код» в поле `price_seen`; остальные ключи — pk товаров.
SEEN_TOTAL = "sum"


def _seen_cents(raw: str) -> dict:
    """Суммы, которые показала корзина (скрытое поле `price_seen`). Только для сверки: цену
    из них не берём, поэтому подмена ничего не даёт."""
    out = {}
    for part in (raw or "").split(",")[:500]:
        pk, _sep, cents = part.partition(":")
        if cents.isascii() and cents.isdigit() and len(cents) < 12:
            out[pk] = int(cents)
    return out


def _cart_deals(items):
    """KA-12 PR-3: условные акции по товарам корзины (один запрос)."""
    from apps.promotions.quantity_deals import deal_map

    return deal_map({p.pk for p, _v, _o, _q in items})


def _cart_promo_map(items):
    """SF-4b: батч акций по товарным строкам корзины (один запрос)."""
    from apps.promotions.price_layer import product_promo_map

    ids = {p.pk for p, _v, _o, _q in items}
    return product_promo_map(ids) if ids else {}


# --- Комбо-наборы (A4) в корзине -------------------------------------------------

COMBO_SESSION_KEY = "combo_cart"


def _combo_cart(request) -> dict:
    cc = request.session.get(COMBO_SESSION_KEY)
    return cc if isinstance(cc, dict) else {}


def _combo_key(combo, options) -> str:
    """«comboid» или «comboid|o1,o2» — разные наборы опций = разные позиции."""
    base = str(combo.pk)
    if not options:
        return base
    return base + "|" + ",".join(sorted(str(o.pk) for o in options))


def _split_combo_key(key):
    parts = key.split("|")
    opt_ids = parts[1].split(",") if len(parts) > 1 and parts[1] else []
    return parts[0], opt_ids


def _combo_items(request):
    """[(combo, [options], qty)] из сессии; мёртвые/невалидные ключи отбрасываем."""
    from apps.catalog.combos import get_active, options_from_ids

    out = []
    for key, qty in _combo_cart(request).items():
        cid, opt_ids = _split_combo_key(key)
        if opt_ids and opt_ids[0].startswith("d:"):
            continue  # MEN-4: свободная сборка — _pool_items (id опций — UUID, "d:" не коллидирует)
        try:
            combo = get_active(cid)
        except (ValueError, ValidationError):
            combo = None
        if combo is None:
            continue
        out.append((combo, options_from_ids(combo, opt_ids), qty))
    return out


def _pool_items(request):
    """MEN-4: [(combo, [product], qty, complete, key)] свободных сборок из сессии
    (ключи `cid|d:p1,p2`). complete=False — блюдо умерло после add: корзина
    покажет остаток, чекаут честно отправит пересобрать (цена молча не падает).
    key — ИСХОДНЫЙ ключ сессии (кнопка ✕ обязана попадать и по неполной строке)."""
    from apps.catalog.combos import get_active
    from apps.catalog.models import Product

    out = []
    for key, qty in _combo_cart(request).items():
        cid, opt_ids = _split_combo_key(key)
        if not (opt_ids and opt_ids[0].startswith("d:")):
            continue
        try:
            combo = get_active(cid)
        except (ValueError, ValidationError):
            combo = None
        if combo is None:
            continue
        ids = [opt_ids[0][2:], *opt_ids[1:]]
        try:
            dishes = list(Product.objects.filter(pk__in=ids, is_active=True))
        except (ValueError, ValidationError):
            dishes = []
        out.append((combo, dishes, qty, len(dishes) == len(ids), key))
    return out


def quick_add_form(request, pk):
    """T2c: фрагмент модалки быстрого заказа (размер+ингредиенты) для карточки.

    Загружается vanilla-fetch'ем по клику «+» на карточке; форма постит в
    cart_add (как со страницы товара). Гейтинг модуля orders — 404 иначе.
    """
    _require_orders_active(request)
    from apps.catalog.models import Product

    product = get_object_or_404(
        Product.objects.prefetch_related("modifier_groups__options", "variants"),
        pk=pk,
        is_active=True,
    )
    if product.primary_action == "request" and not _quote_cart(request.tenant):
        raise Http404  # W4-6b: у товара «nur auf Anfrage» быстрого «в корзину» нет
    from apps.promotions.price_layer import attach_promos

    attach_promos([product])
    return render(request, "storefront/_quick_add.html", {"product": product})


def _require_combos_visible(request):
    """MEN-3: наборы ВИДНЫ по видимости каталога — browse-only кейтеринг (orders
    выключен) показывает /kombi/ как Speisekarte. Каталог — core-модуль (всегда
    активен), поэтому страницы наборов доступны всем тенантам; ДЕЙСТВИЕ
    «в корзину» остаётся за orders (combo_add/_remove — прежний гейт)."""
    if getattr(request, "tenant", None) is None:
        raise Http404


def _page_layout(request, key: str, name: str) -> dict:
    """LAY-3a-2: контекст раскладки страницы (`<name>_grid` / `<name>_layout`).
    Пусто, если владелец сетку не задавал — шаблон рисует прежние классы."""
    from apps.tenants import siteconfig

    cfg = page_settings.raw_config(request)
    return siteconfig.page_layout_ctx(siteconfig.normalize(cfg), key, name)


def _cover_composition(request, surface: str) -> dict:
    """STU-18d: композиция листинга без под-сущностей — только «С обложкой»."""
    from apps.core import listing_composition

    tenant = request.tenant
    cfg = page_settings.raw_config(request)
    return listing_composition.context(
        cfg,
        surface,
        hero=lambda: listing_composition.hero_from_tenant(tenant, cfg),
    )


def _combos_composition(request, combos) -> dict:
    """STU-18d: контекст композиции страницы наборов.

    Под-сущность — направление набора (`Combo.category`), тот же ключ, что у
    фасета `?kategorie=`. Считаем по ВСЕМ активным наборам, а не по текущей
    выдаче: иначе вкладка исчезала бы ровно тогда, когда по ней перешли.
    """
    from apps.catalog.combos import active_combos
    from apps.core import listing_composition

    cfg = page_settings.raw_config(request)
    base_url = reverse("storefront-combos")
    current = (request.GET.get("kategorie") or "").strip()

    def _cats():
        seen = {}
        for combo in active_combos().select_related("category"):
            if combo.category_id and combo.category.is_active:
                seen.setdefault(combo.category.slug, [combo.category, 0])
                seen[combo.category.slug][1] += 1
        return [
            {
                "label": cat,
                "slug": slug,
                "url": f"{base_url}?kategorie={slug}",
                "active": current == slug,
                "count": count,
            }
            for slug, (cat, count) in seen.items()
        ]

    def _shelves():
        out = []
        for entry in _cats():
            items = [c for c in active_combos() if getattr(c.category, "slug", "") == entry["slug"]]
            if not items:
                continue
            out.append({**entry, "items": items[:8], "total": len(items), "more": len(items) > 8})
        return out

    return listing_composition.context(
        cfg,
        "combos",
        entries=_cats,
        shelves=_shelves,
        hero=lambda: listing_composition.hero_from_tenant(request.tenant, cfg),
        # карточка набора ждёт `c`, а полки перебирают элементы как `p` — адаптер
        item_template="storefront/composition/_item_combo.html",
    )


def combo_list_public(request):
    """Витрина комбо-наборов (A4): /kombi/. MEN-3: гейт по видимости каталога.

    KAT-2: ?kategorie=<slug> — фильтр наборов направления («Alle Sets» со
    страницы категории); неизвестный/пустой слаг → все наборы (fail-open)."""
    _require_combos_visible(request)
    from apps.catalog.combos import active_combos

    combos = active_combos()
    kategorie = (request.GET.get("kategorie") or "").strip()
    current_category = None
    if kategorie:
        from apps.catalog.models import Category

        current_category = Category.objects.filter(slug=kategorie, is_active=True).first()
        if current_category is not None:
            combos = combos.filter(category=current_category)
    return render(
        request,
        "storefront/combos.html",
        {
            "combos": combos,
            "current_category": current_category,
            # Заголовок по архетипу — общий реестр подписей (гастро/прочие).
            "combos_title": combo_labels(request.tenant.business_type)["combos_title"],
            # LAY-3a-2: раскладка сетки наборов (пусто → прежние классы шаблона).
            **_page_layout(request, "combos_layout", "combos"),
            # STU-18d: композиция страницы. Под-сущность наборов — НАПРАВЛЕНИЕ
            # (`Combo.category`): тот же ключ, что у фасета ?kategorie=.
            **_combos_composition(request, combos),
        },
    )


def combo_detail_public(request, pk):
    """Конфигуратор набора (выбор напитка/гарнира) → POST в combo_add.

    MEN-3: видим по каталогу; при выключенном orders форма корзины заменяется
    CTA «Unverbindlich anfragen» (jobs) — префилл названия набора в /anfrage/.
    """
    _require_combos_visible(request)
    from apps.catalog.combos import combo_price_from, get_active

    combo = get_active(pk)
    if combo is None:
        raise Http404
    tenant = getattr(request, "tenant", None)
    orders_on = orders_active(tenant)
    # FB-32 S6g-3: тот же путь, что у блоков (черновик «Seitenaufbau» в превью)
    from apps.core import detail_parts, page_settings
    from apps.tenants import siteconfig

    raw = page_settings.raw_config(request)
    # FB-33 M6d2: эффективная страница Kombi (своя копия — её строки, разделы и порядок)
    own_page = detail_parts.object_page(request, raw, "combo", combo)
    raw = detail_parts.request_page_config(request, raw, own_page)
    site_cfg = siteconfig.normalize(raw)
    hide = {
        key
        for key in ("reviews", "examples", "cta", "related")
        if site_cfg.get(f"combo_show_{key}") is False
    }
    # MEN-4: свободная сборка — пул блюд категории, сгруппирован по Gang'ам
    # (порядок реестра COURSES; без Gang'а — в конец).
    pool_courses = []
    if combo.free_pool:
        from apps.catalog.combos import pool_products
        from apps.catalog.food import COURSES

        by_course: dict[str, list] = {}
        for p in pool_products(combo):
            by_course.setdefault(p.course or "", []).append(p)
        pool_courses = [(label, by_course[code]) for code, label in COURSES if code in by_course]
        # Ревью MEN-17: блюдо с НЕИЗВЕСТНЫМ Gang'ом (импорт/старые данные) молча
        # выпадало из конструктора — `pool_products` считает его блюдом, а этот
        # цикл ходит только по реестру. Остаток уезжает в «Weitere» вместе с
        # блюдами без Gang'а: конструктор обязан показывать ВЕСЬ пул.
        known = {code for code, _label in COURSES}
        rest = [p for code, items in by_course.items() if code not in known for p in items]
        if rest:
            pool_courses.append((_("Weitere"), rest))
    # MEN-21: блоки ПОД основным — отзывы (generic kind="combo"), примеры работ
    # (тизер галереи сайта), слайдер других наборов той же категории, CTA
    # «Планируете мероприятие» (попап заявки — гейт jobs).
    import uuid as _uuid

    from apps.reviews import services as review_services

    related_combos = []
    if combo.category_id and "related" not in hide:
        from apps.catalog.models import Combo

        related_combos = list(
            Combo.objects.filter(is_active=True, category_id=combo.category_id)
            .exclude(pk=combo.pk)
            .order_by("sort_order", "created_at")[:8]
        )
    return render(
        request,
        "storefront/combo_detail.html",
        {
            "combo": combo,
            "own_page": own_page,
            "combo_flow": _safe_combo_flow(site_cfg, own_page, combo.pk),
            "pool_courses": pool_courses,
            "from_price": combo_price_from(combo),
            "min_qty": combo.min_persons or 1,
            "combo_orders_active": orders_on,
            # DS-7 menu_show_prices: browse-only витрина может скрывать цены (PAngV —
            # где заказ есть, цена обязана быть видна → orders_on всегда True-ветка).
            "show_prices": orders_on or site_cfg.get("menu_show_prices") is not False,
            "combo_anfrage_active": (
                not orders_on and tenant is not None and tenant.is_module_active("jobs")
            ),
            # FB-32 S6g-3: скрытые строкой «Seitenaufbau» блоки — без запросов
            "combo_hide_reviews": "reviews" in hide,
            "reviews": []
            if "reviews" in hide
            else list(review_services.published_for("combo", combo.pk)),
            "review_summary": None
            if "reviews" in hide
            else review_services.summary("combo", combo.pk),
            "review_form_token": _uuid.uuid4().hex,
            "review_action": reverse("storefront-combo-review", args=[combo.pk]),
            "gallery_examples": [] if "examples" in hide else (site_cfg.get("gallery") or [])[:6],
            "related_combos": related_combos,
            "event_cta_active": "cta" not in hide
            and tenant is not None
            and tenant.is_module_active("jobs"),
        },
    )


def _safe_combo_flow(site_cfg, own_page, pk) -> dict:
    """Устойчивость прежнего тега `page_flow`: сбой построения потока — предупреждение в лог
    и пустой поток (прежняя разметка), а не 500 на витрине."""
    try:
        return _combo_flow(site_cfg, own_page)
    except Exception:  # noqa: BLE001 — витрина не падает из-за потока разделов
        logger.warning("combo %s: page flow failed", pk, exc_info=True)
        return {"page_flow": [], "tail_part": ""}


def _combo_flow(site_cfg, own_page) -> dict:
    """FB-33 M6d2: поток разделов Kombi в сохранённом порядке (решение 14: общий —
    `combo_detail.order`, у копии — её `sections.order`) со своими блоками между ними и `part`
    хвоста. Без строк разделов и в порядке реестра — пусто: прежняя разметка байт-в-байт."""
    from apps.core import detail_parts
    from apps.tenants import siteconfig

    host = own_page.shared_host
    rows = siteconfig.page_rows(site_cfg, host)
    full = list(own_page.order)
    order = [k for k in full if k not in own_page.hidden]
    items = detail_parts.flow(rows, host, order, all_order=full)
    if not items and full != list(detail_parts.flow_section_keys(host)):
        items = [{"section": k} for k in order]
    return {"page_flow": items, "tail_part": detail_parts.tail_part(rows, host, full)}


def combo_review_submit(request, pk):
    """MEN-21: приём отзыва на набор меню — generic-движок, kind="combo".

    Верификация fail-closed: только покупатель набора (FK OrderItem.combo);
    у browse-only витрин заказов нет → форма честно откажет."""
    _require_combos_visible(request)
    from apps.catalog.combos import get_active

    combo = get_active(pk)
    if combo is None:
        raise Http404
    from apps.reviews.submit import handle_review_submit

    return handle_review_submit(
        request,
        entity_kind="combo",
        obj=combo,
        detail_url=reverse("storefront-combo", args=[combo.pk]),
    )


def dish_info(request, pk):
    """MEN-3: попап блюда (мини-плитка состава набора → крупное фото + описание +
    аллергены/диеты). Read-only фрагмент для generic-модалки #quick-modal —
    БЕЗ orders-гейта (видимость как у наборов)."""
    _require_combos_visible(request)
    from apps.catalog.models import Product

    product = get_object_or_404(Product, pk=pk, is_active=True)
    return render(request, "storefront/_dish_info.html", {"product": product})


@require_POST
def combo_add(request):
    _require_orders_active(request)
    from apps.catalog.combos import get_active, validate_selection

    combo = get_active(request.POST.get("combo"))
    if combo is None:
        raise Http404
    # MEN-3: per-person набор (кейтеринг) — qty = персоны: кап выше (80 гостей >
    # MAX_QTY=50), минимум владельца валидируется на сервере.
    qty_cap = 1000 if combo.price_per_person else MAX_QTY
    try:
        qty = max(1, min(int(request.POST.get("qty", "1")), qty_cap))
    except (TypeError, ValueError):
        qty = 1
    if combo.min_persons and qty < combo.min_persons:
        messages.error(
            request,
            _("Minimum for this set: %(n)s persons.") % {"n": combo.min_persons},
        )
        return redirect("storefront-combo", pk=combo.pk)
    if combo.free_pool:
        # MEN-4: свободная сборка — блюда категории (name="dish"), строгая
        # валидация по пулу; ключ корзины с маркером "d:".
        from apps.catalog.combos import validate_pool

        dishes, error = validate_pool(combo, request.POST.getlist("dish"))
        if error:
            messages.error(request, error)
            return redirect("storefront-combo", pk=combo.pk)
        key = f"{combo.pk}|d:" + ",".join(sorted(str(d.pk) for d in dishes))
    else:
        # MEN-1: radio-группы конфигуратора скоуплены per-группа (`opt-<g.pk>`),
        # иначе браузер схлопывал ВСЕ radio набора в один выбор («закуска +
        # горячее» было несобираемо). Голый `opt` принимаем по-прежнему
        # (чекауты/старые формы); validate_selection чужие id игнорирует.
        opt_ids = list(request.POST.getlist("opt"))
        for field in request.POST:
            if field.startswith("opt-"):
                opt_ids.extend(request.POST.getlist(field))
        options, error = validate_selection(combo, opt_ids)
        if error:
            messages.error(request, error)
            return redirect("storefront-combo", pk=combo.pk)
        key = _combo_key(combo, options)
    cc = _combo_cart(request)
    cc[key] = min(cc.get(key, 0) + qty, qty_cap)
    request.session[COMBO_SESSION_KEY] = cc
    _remember_attribution(request)
    messages.success(request, _("Added to your order."))
    return redirect("storefront-cart")


@require_POST
def combo_remove(request):
    _require_orders_active(request)
    cc = _combo_cart(request)
    cc.pop(request.POST.get("item", ""), None)
    request.session[COMBO_SESSION_KEY] = cc
    return redirect("storefront-cart")


PROMO_SESSION_KEY = "promo_code"


@require_POST
def cart_apply_code(request):
    """A4: применить промокод (Voucher со скидкой) к корзине — в сессию."""
    _require_orders_active(request)
    from apps.loyalty.models import Voucher

    code = (request.POST.get("code") or "").strip().upper()[:12]
    # SEC-D7: перебор кодов сертификатов (GS-XXXXXX, баланс до 2000 €) — лимит на IP.
    if ratelimit.hit("cart_code", ratelimit.client_ip(request), limit=10, window=RL_WINDOW):
        messages.error(request, _("Zu viele Versuche. Bitte gleich noch einmal."))
        return redirect("storefront-cart")
    voucher = Voucher.objects.filter(code=code).first() if code else None
    if voucher is None or not voucher.has_order_discount or not voucher.is_redeemable:
        request.session.pop(PROMO_SESSION_KEY, None)
        messages.error(request, _("This code is invalid or expired."))
    else:
        request.session[PROMO_SESSION_KEY] = code
        messages.success(request, _("Code applied."))
    return redirect("storefront-cart")


@require_POST
def cart_remove_code(request):
    _require_orders_active(request)
    request.session.pop(PROMO_SESSION_KEY, None)
    return redirect("storefront-cart")


def _cart_discount(request, subtotal, discounted=0):
    """(voucher, скидка Decimal) для применённого промокода на subtotal (Decimal).
    `discounted` — часть subtotal по акции: её код без `combinable` не трогает."""
    from decimal import Decimal

    from apps.loyalty.models import Voucher

    code = request.session.get(PROMO_SESSION_KEY, "")
    if not code:
        return None, Decimal("0")
    voucher = Voucher.objects.filter(code=code).first()
    if voucher is None or not voucher.has_order_discount or not voucher.is_redeemable:
        # Ревью D6.0: код отключили после применения — корзина больше не обещает скидку.
        return None, Decimal("0")
    from apps.promotions.services import preview_discount

    # B1.7: превью с тем же потолком, что и списание (иначе итог «прыгнет»).
    return voucher, (
        Decimal(preview_discount(voucher, int(subtotal * 100), int(discounted * 100))) / 100
    )


@require_POST
def reorder(request, code):
    """CA4: «Nochmal bestellen» — товарные позиции заказа обратно в корзину.

    Восстанавливаем product+variant по снимку (модификаторы/комбо v1 не
    переносим — у снимка нет id опций; клиент донастроит). Заказ ищем по коду.
    """
    _require_orders_active(request)
    if ratelimit.hit(
        "reorder", ratelimit.client_ip(request), limit=CONFIRM_RL_LIMIT, window=RL_WINDOW
    ):
        return HttpResponse(status=429)
    order = get_object_or_404(Order.objects.prefetch_related("items"), reference_code=code)
    cart = _cart(request)
    added = 0
    for item in order.items.all():
        if item.product_id is None:  # комбо-позиция — пропускаем
            continue
        key = f"{item.product_id}:{item.variant_id or ''}"
        cart[key] = min(cart.get(key, 0) + item.qty, MAX_QTY)
        added += 1
    request.session[CART_SESSION_KEY] = cart
    if added:
        messages.success(request, _("Added to your order."))
    if any(item.inscription and item.product_id for item in order.items.all()):
        # FB-34.14: чужой или прошлогодний текст сам не переносим, но и не молчим
        messages.warning(request, _("Bitte geben Sie die Aufschrift neu ein."))
    return redirect("storefront-cart")


def _is_ajax(request) -> bool:
    return request.headers.get("X-Requested-With") == "fetch"


# --- M4-C Merkzettel (список отложенного, сессия) ---------------------------------


def wishlist_toggle(request, pk, kind="product"):
    """Переключить позицию (товар/акцию — SF-4a) в списке отложенного. AJAX →
    JSON (сердечко перекрашивается без перехода), обычный POST → назад."""
    from django.http import JsonResponse

    from apps.orders import wishlist

    if not wishlist.enabled(request.tenant):
        raise Http404
    if request.method != "POST":
        return redirect("storefront-wishlist")
    state = wishlist.toggle(request, pk, kind)
    if _is_ajax(request):
        return JsonResponse({"ok": True, "on": state, "count": wishlist.count(request)})
    from apps.core.owner_login import safe_next

    return redirect(
        safe_next(request, request.POST.get("next", ""), reverse("storefront-wishlist"))
    )


def _attach_wish_promos(products):
    """SF-4b: промо-атрибуты и на карточках Merkzettel (та же цена, что везде)."""
    from apps.promotions.price_layer import attach_promos

    return attach_promos(products)


def wishlist_view(request):
    """Страница «Merkzettel» — отложенные товары обычными карточками."""
    from apps.orders import wishlist

    if not wishlist.enabled(request.tenant):
        raise Http404
    from apps.core import modules

    return render(
        request,
        "storefront/wishlist.html",
        {
            "products": _attach_wish_promos(wishlist.products(request)),
            # SF-4a: акции — главный контент магазина акций; «Beendet»-позиции
            # остаются с пометкой и ссылкой на актуальные.
            "wish_promotions": wishlist.promotions(request),
            "promotions_active": modules.is_module_active(request.tenant, "promotions"),
            # LAY-3a-2: обе сетки страницы (акции и товары) — одна ось вывода.
            **_page_layout(request, "wishlist_layout", "wishlist"),
            # STU-18d: под-сущностей у страницы нет — из реестра доступна только
            # обложка (без фото сайта она проваливается в обычную сетку).
            **_cover_composition(request, "wishlist"),
        },
    )


def _cart_total_count(request) -> int:
    total = 0
    for key in (CART_SESSION_KEY, COMBO_SESSION_KEY):
        d = request.session.get(key)
        if isinstance(d, dict):
            total += sum(v for v in d.values() if isinstance(v, int))
    return total


def _added_response(request):
    """R1: AJAX → JSON со счётчиком (без перехода); иначе — редирект в корзину."""
    if _is_ajax(request):
        from django.http import JsonResponse

        return JsonResponse({"ok": True, "count": _cart_total_count(request)})
    messages.success(request, _("Added to your order."))
    return redirect("storefront-cart")


def _add_error(request, msg, *, product_pk=None, fallback="storefront-cart"):
    if _is_ajax(request):
        from django.http import JsonResponse

        return JsonResponse({"ok": False, "error": str(msg)}, status=400)
    messages.error(request, msg)
    if product_pk is not None:
        return redirect("storefront-product", pk=product_pk)
    return redirect(fallback)


def _keep_bake_day(request, product) -> bool:
    """FB-34.33: «Für Freitag zurücklegen» — запомнить день вместе с хлебом. False — в этот день его
    уже не отложить: время заняли или страница устарела. Окон у магазина нет или гость за
    столиком — дня не выбирают, хлеб кладём без него."""
    from apps.catalog.day_range import DayRange

    from . import pickup_slots

    if pickup_slots.config(request.tenant) is None or request.session.get("table"):
        return True
    day = pickup_choice.parse_day(request.POST["bake_day"])
    if day is None or not DayRange(request.tenant).has(product, day):
        return False
    return pickup_choice.remember_day(request, request.POST["bake_day"], [product])


@require_POST
def cart_add(request):
    _require_orders_active(request)

    from apps.catalog.models import Product, ProductVariant

    try:
        product = get_object_or_404(Product, pk=request.POST.get("product"), is_active=True)
    except (ValidationError, ValueError):  # не UUID — такого товара нет
        raise Http404 from None
    if product.primary_action == "request" and not _quote_cart(request.tenant):
        # W4-6b: «nur auf Anfrage» — корзины нет (кнопки нет; это ручной/протухший POST).
        return _add_error(
            request, _("Dieser Artikel ist nur auf Anfrage erhältlich."), product_pk=product.pk
        )
    variant = None
    if product.has_variants:
        vid = (request.POST.get("variant") or "").strip()
        try:
            variant = (
                ProductVariant.objects.filter(pk=vid, product=product, is_active=True).first()
                if vid
                else None
            )
        except (ValidationError, ValueError):
            variant = None
        if variant is None:
            return _add_error(request, _("Please choose an option."), product_pk=product.pk)
    # Модификаторы/Extras (A4b): валидируем выбор по правилам групп на сервере.
    options = []
    if product.has_modifiers:
        from apps.catalog.modifiers import posted_ids, validate_selection

        options, error = validate_selection(product, posted_ids(request.POST))
        if error:
            return _add_error(request, error, product_pk=product.pk)
    try:
        qty = max(1, min(int(request.POST.get("qty", "1")), MAX_QTY))
    except (TypeError, ValueError):
        qty = 1
    text = inscription.clean(request.POST.get("inscription"))
    if (limit := inscription.problem(product, text)) is not None:
        # и когда владелец только что выключил надпись: торт без текста молча не кладём
        said = _("Die Aufschrift ist zu lang: höchstens %(n)s Zeichen.") % {"n": limit}
        if not limit:
            said = _("„%(item)s“ gibt es nicht mehr mit Aufschrift.") % {"item": product}
        return _add_error(request, said, product_pk=product.pk)
    key = _cart_key(product, variant, options, text)
    cart = _cart(request)
    if inscription.too_many(cart, key):
        return _add_error(request, _("Zu viele verschiedene Aufschriften in einem Warenkorb."))
    if request.POST.get("bake_day") and not _keep_bake_day(request, product):
        # раньше корзины: иначе хлеб лёг бы, а день остался прежним — молча
        said = _("Für diesen Tag können wir es nicht mehr zurücklegen. Bitte neu wählen.")
        return _add_error(request, said, product_pk=product.pk)
    cart[key] = min(cart.get(key, 0) + qty, MAX_QTY)
    request.session[CART_SESSION_KEY] = cart
    _remember_attribution(request)
    if request.headers.get(
        "X-Tk-Bag"
    ):  # «Theke»: новый пакет — тем же ответом, без второго запроса
        return _bag_response(request)
    return _added_response(request)


#: FB-34 D5: столько товаров кладёт «alles zusammen» за раз.
ADD_MANY_MAX = 12


@require_POST
def cart_add_many(request):
    """FB-34 D5: «alles zusammen» у фото с точками — по одной штуке каждого товара, всё или
    ничего: половина образа в корзине хуже честного отказа."""
    _require_orders_active(request)
    from apps.catalog.models import Product
    from apps.catalog.modifiers import validate_selection
    from apps.catalog.prefetch import prefetch_cards

    ids = list(dict.fromkeys(request.POST.getlist("product")))
    if len(ids) > ADD_MANY_MAX:
        ids = []  # всё или ничего: молча урезать список нельзя
    try:
        rows = prefetch_cards(list(Product.objects.filter(pk__in=ids, is_active=True)))
        found = {str(p.pk): p for p in rows}
    except (ValidationError, ValueError):
        found = {}
    products = [found[pk] for pk in ids if pk in found]
    whole = bool(ids) and len(products) == len(ids)
    for product in products:
        whole = whole and product.in_stock and not product.has_variants
        whole = whole and product.primary_action != "request"
        whole = whole and not (product.has_modifiers and validate_selection(product, [])[1])
    if not whole:
        return _add_error(
            request, _("Nicht alle Artikel sind gerade erhältlich — bitte einzeln wählen.")
        )
    cart = _cart(request)
    for product in products:
        key = _cart_key(product, None, [])
        cart[key] = min(cart.get(key, 0) + 1, MAX_QTY)
    request.session[CART_SESSION_KEY] = cart
    _remember_attribution(request)
    if request.headers.get(
        "X-Tk-Bag"
    ):  # «Theke»: новый пакет — тем же ответом, без второго запроса
        return _bag_response(request)
    return _added_response(request)


def _remember_attribution(request) -> None:
    """В5 V5-5: канал каталога города переживает многошаговую корзину — в ТОЙ ЖЕ сессии,
    которую и так пишет добавление в корзину (новой cookie нет)."""
    from apps.core import attribution

    attribution.remember(request)


@require_POST
def cart_remove(request):
    _require_orders_active(request)
    cart = _cart(request)
    cart.pop(_stored_key(cart, request.POST.get("item", "")), None)
    request.session[CART_SESSION_KEY] = cart
    return redirect("storefront-cart")


@require_POST
def cart_qty(request):
    """FB-34 D8: «−»/«+» у строки корзины; 0 — убрать. Чужой или исчезнувший ключ — без ошибки."""
    _require_orders_active(request)
    cart = _cart(request)
    key = _stored_key(cart, request.POST.get("item", ""))
    try:
        qty = min(int(request.POST.get("qty", "")), MAX_QTY)
    except ValueError:
        return (
            _add_error(request, _("Diese Menge geht nicht."))
            if _is_ajax(request)
            else redirect("storefront-cart")
        )
    if key in cart:
        if qty > 0:
            cart[key] = qty
        else:
            cart.pop(key)
        request.session[CART_SESSION_KEY] = cart
    if _is_ajax(request):  # FB-34.21: «−» у строки витрины — новый пакет вместо перехода
        return _bag_response(request)
    return redirect("storefront-cart")


GIFT_WRAP_CHANGED = gettext_lazy(
    "Die Geschenkverpackung hat sich geändert – bitte prüfen Sie den Warenkorb."
)


@require_POST
def cart_gift_wrap(request):
    """FB-34.D3: «Als Geschenk einpacken» — включить или снять (`on` = 1 / 0)."""
    _require_orders_active(request)
    if not gift_wrap.choose(request, request.POST.get("on") == "1"):
        messages.error(request, GIFT_WRAP_CHANGED)
    return redirect("storefront-cart")


@require_GET
def cart_bag(request):
    """FB-34.21: пакет «Ihre Tüte» и числа у строк — после «+»/«−» без перезагрузки."""
    _require_orders_active(request)
    if ratelimit.hit("cart_bag", ratelimit.client_ip(request), limit=300, window=RL_WINDOW):
        return JsonResponse({}, status=429)
    return _bag_response(request)


@require_GET
def cart_menu(request, slug):
    """FB-34.26: товары раздела на выбранный день — в панель меню дизайна «Theke»."""
    from apps.catalog import backplan_page, theke_page, vitrine_page
    from apps.catalog.models import Category

    _require_orders_active(request)
    cfg = page_settings.raw_config(request)
    page, template = theke_page, "storefront/theke/_menu_rows.html"
    if backplan_page.is_on(cfg, request):  # FB-34.35: «Wann gibt es …?»
        page, template = backplan_page, "storefront/backplan/_menu_rows.html"
    elif vitrine_page.is_on(cfg, request):  # FB-34.44: «Welche Torte?»
        page, template = vitrine_page, "storefront/vitrine/_menu_rows.html"
    elif not theke_page.is_on(cfg, request):
        raise Http404
    if ratelimit.hit("cart_menu", ratelimit.client_ip(request), limit=300, window=RL_WINDOW):
        return HttpResponse(status=429)
    category = get_object_or_404(Category, slug=slug, is_active=True)
    response = render(request, template, page.menu(request, category))
    response["Cache-Control"] = "private, no-store"
    return response


def _bag_response(request):
    from django.template.loader import render_to_string

    from apps.catalog import bakery_day

    from . import bag

    summed = cart_sum(request)
    look = bag.look_of(request)
    slot = bakery_day.slot_for(request, summed) if bag.LOOKS[look]["slot"] else None
    ctx = bag.context(request, summed, slot=slot, look=look)
    data = {
        "ok": True,
        "bag": render_to_string(bag.LOOKS[look]["template"], ctx, request=request),
        "steps": ctx["bag_steps"],
        "count": ctx["bag_count"],
        "total": ctx["bag_total_text"],
        "say": ctx["bag_say"],
    }
    if look == "backplan":  # день в шапке и на кнопке меняется вместе с корзиной
        from apps.catalog import backplan_page

        data["day"] = backplan_page.day_words(request)
    elif look == "vitrine":
        from apps.catalog import vitrine_page

        data["day"] = vitrine_page.day_words(request)
    response = JsonResponse(data)
    response["Cache-Control"] = "private, no-store"
    return response


@require_POST
def pickup_choice_set(request):
    """FB-34.20: гость выбрал день и час до товара. Окна нет в сетке (заняли, прошло, подставлено) —
    прежний выбор остаётся, причина словами."""
    from apps.core.owner_login import safe_next

    _require_orders_active(request)
    raw = request.POST.get("pickup_slot")
    if ratelimit.hit("pickup_choice", ratelimit.client_ip(request), limit=300, window=RL_WINDOW):
        raw = None
    done = False
    if pickup_slots.parse(raw):  # мусор — без чтения корзины
        products = preorder.cart_products(
            _cart_items(request), _combo_items(request), _pool_items(request)
        )
        done = pickup_choice.remember(request, raw, products)
    if _is_ajax(request):  # отметка в форме заказа: «✕» и промокод перезагружают страницу
        return JsonResponse({"ok": done})
    if not done:
        messages.error(
            request,
            _("Diese Zeit ist nicht mehr frei. Bitte wählen Sie eine andere.")
            if pickup_slots.parse(raw)
            else _("Bitte wählen Sie eine Abholzeit."),
        )
    target = safe_next(request, request.POST.get("next"), default=reverse("storefront-cart"))
    # отказ виден вверху страницы: якорь увёл бы гостя мимо него
    return redirect(target if done else target.split("#")[0])


def _step_up(product, variant, qty) -> int:
    """«+» строки: не выше потолка позиции и остатка; дальше некуда — то же число."""
    left = (variant or product).stock_quantity
    return max(qty, min(qty + 1, MAX_QTY, MAX_QTY if left is None else left))


@require_GET
def cart_price(request):
    """FB-34 D8: сумма выбранного для кнопки «In den Warenkorb · 36,00 €». Считает та же функция,
    что корзина, но ТОЛЬКО выбранное: что уже лежит в корзине, не учтено (вместе цена бывает лишь
    ниже — скидка от количества). Неполный выбор или товар без цены — пустая строка."""
    _require_orders_active(request)
    if ratelimit.hit("cart_price", ratelimit.client_ip(request), limit=300, window=RL_WINDOW):
        return JsonResponse({"total": ""}, status=429)
    from apps.catalog.models import Product
    from apps.catalog.modifiers import options_delta, posted_ids, validate_selection
    from apps.tenants.templatetags.siteui import cursym

    empty = JsonResponse({"total": ""})
    try:
        product = Product.objects.filter(pk=request.GET.get("product"), is_active=True).first()
        qty = min(int(request.GET.get("qty", "1")), MAX_QTY)
        if product is None or qty < 1 or product.price_on_request:
            return empty
        variant = None
        if product.has_variants:
            vid = request.GET.get("variant") or None
            variant = product.variants.filter(pk=vid, is_active=True).first() if vid else None
            if variant is None:
                return empty
    except (ValidationError, ValueError):
        return empty
    options = []
    if product.has_modifiers:
        options, error = validate_selection(product, posted_ids(request.GET))
        if error:
            return empty
    items = [(product, variant, options, qty)]
    line = _cart_lines(items, _cart_promo_map(items), _cart_deals(items))[0]
    total = line.total + options_delta(options) * qty
    text = f"{number_format(total, 2)} {cursym(product.currency)}"
    response = JsonResponse({"total": text})
    response["Cache-Control"] = "private, no-store"
    return response


def cart_sum(request) -> dict:
    """Строки, наборы, скидка и итог корзины — один подсчёт для страницы корзины и пакета
    «Ihre Tüte» (FB-34.21): показанные суммы не могут разойтись."""
    from decimal import Decimal

    cart_rows = _cart_rows(request)
    items = [row[:4] for row in cart_rows]
    pmap = _cart_promo_map(items)
    deals = _cart_deals(items)  # KA-12 PR-3
    from apps.catalog import quantity_price
    from apps.catalog.modifiers import options_delta

    lines = _cart_lines(items, pmap, deals)
    from apps.promotions import reference_price

    # цена сравнения — одним запросом на корзину, а не по запросу на строку
    reference_price.attach([ln.promo for ln in lines if ln.promo and not ln.conditional])
    rows = []
    for (product, variant, options, qty, text, key), ln in zip(cart_rows, lines, strict=True):
        delta = options_delta(options)
        rows.append(
            {
                "product": product,
                "variant": variant,
                "options": options,
                "qty": qty,
                # старый ключ «pid» показываем в нынешнем виде, `cart_remove` понимает оба
                "key": key if ":" in key else f"{key}:",
                "inscription": text,
                "qty_less": qty - 1,
                "qty_more": _step_up(product, variant, qty),
                "unit_price": (ln.base if ln.conditional else ln.parts[0][1]) + delta,
                "line_total": ln.total + delta * qty,
                # SF-4b: строка по акции — зачёркнутая база + чип «Aktion» в шаблоне
                "base_unit_price": ln.base + delta,
                "is_promo": ln.promo is not None and not ln.conditional and ln.saved > 0,
                # § 11 PAngV: зачёркиваем цену сравнения (минимум 30 дней), а не обычную
                "old_unit_price": (
                    ln.promo.old_price + delta if ln.promo and ln.promo.has_discount else None
                ),
                "promo": ln.promo,
                # FB-34 D6: скидка товара от количества — подпись вместо «Aktion»
                "tier_label": quantity_price.label(ln.tier) if ln.tier else "",
                # KA-12 PR-3: количественная акция — подпись и выгода строки
                "deal_promo": ln.promo if ln.conditional else None,
                "deal_savings": ln.saved if ln.conditional else None,
                "discounted": ln.discounted(delta) if ln.saved > 0 else Decimal("0"),
            }
        )
    # Комбо-наборы (A4): отдельные строки корзины со снимком состава.
    from apps.catalog.combos import combo_price, pool_price

    combo_items, pool_items = _combo_items(request), _pool_items(request)
    combo_rows = [
        {
            "combo": combo,
            "labels": [str(o.product) for o in options if o.product_id],
            "qty": qty,
            "key": _combo_key(combo, options),
            "unit_price": combo_price(combo, options),
            "line_total": combo_price(combo, options) * qty,
        }
        for combo, options, qty in combo_items
    ]
    # MEN-4: свободные сборки — та же форма строки (labels = выбранные блюда).
    for combo, dishes, qty, _complete, key in pool_items:
        combo_rows.append(
            {
                "combo": combo,
                "labels": [str(d) for d in dishes],
                "qty": qty,
                "key": key,
                "unit_price": pool_price(combo, dishes),
                "line_total": pool_price(combo, dishes) * qty,
            }
        )
    total = sum((r["line_total"] for r in rows + combo_rows), start=Decimal("0"))
    # FB-34.D3: выбранная упаковка — строка заказа: входит в сумму, код и порог доставки
    wrap_ctx = gift_wrap.cart_context(request, has_goods=bool(rows or combo_rows))
    if wrap_ctx["gift_wrap"] and wrap_ctx["gift_wrap"]["on"]:
        total += wrap_ctx["gift_wrap"]["price"]
    currency = (
        items[0][0].currency
        if items
        else (combo_rows[0]["combo"].currency if combo_rows else "EUR")
    )
    # A4 промокод: скидка на subtotal (товары+комбо), итог к оплате.
    promo_part = sum((r["discounted"] for r in rows), start=Decimal("0"))
    voucher, discount = _cart_discount(request, total, promo_part)
    return {
        "items": items,
        "lines": lines,
        "rows": rows,
        "combo_items": combo_items,
        "pool_items": pool_items,
        "combo_rows": combo_rows,
        "total": total,
        "promo_part": promo_part,
        "voucher": voucher,
        "discount": discount,
        "currency": currency,
        "wrap": wrap_ctx,
    }


def cart_view(request):
    _require_orders_active(request)

    summed = request._tk_cart = cart_sum(request)  # шапка корзину заново не считает
    items, lines, rows = summed["items"], summed["lines"], summed["rows"]
    combo_items, pool_items = summed["combo_items"], summed["pool_items"]
    combo_rows, currency = summed["combo_rows"], summed["currency"]
    total, promo_part = summed["total"], summed["promo_part"]
    voucher, discount = summed["voucher"], summed["discount"]
    # SF-10: акции, по которым корзина показала цену, — чекаут сверит, что они ещё
    # в продаже (лимит мог кончиться между корзиной и «Kaufen»).
    # Пары «товар:акция» — чтобы удалённый в другой вкладке товар не давал ложного «vergriffen».
    promo_seen = ",".join(
        sorted(
            {f"{r['product'].pk}:{r['promo'].pk}" for r in rows if r["is_promo"]}
            # KA-12 PR-3: и количественные акции, которые корзина применила
            | {f"{r['product'].pk}:{r['deal_promo'].pk}" for r in rows if r["deal_promo"]}
        )
    )
    tenant = getattr(request, "tenant", None)
    # FB-34 «Outlet»: «Sie sparen» — сумма снижений против цены сравнения (§ 11 PAngV)
    cart_savings = savings(rows)
    # KA-12 PR-4: подарок от суммы — та же функция, что create_order.
    from apps.promotions import gifts

    gift, gift_next, gift_missing = gifts.pick(total) if rows or combo_rows else (None, None, None)
    ctx = {
        **summed["wrap"],
        "gift": gift,
        "gift_next": gift_next,
        "gift_missing": gift_missing,
        "rows": rows,
        "promo_seen": promo_seen,
        "cart_savings": cart_savings,
        # FB-34 D6: показанные суммы — «Kaufen» не продаст дороже (ушла акция или скидка);
        # или код); корзине без скидок сверять нечего
        "price_seen": ",".join(
            [f"{pk}:{c}" for pk, c in _goods_cents(items, lines).items()]
            + [f"{SEEN_TOTAL}:{int((total - discount) * 100)}"]
        )
        if discount or any(ln.tier or ln.promo for ln in lines)
        else "",
        "combo_rows": combo_rows,
        # Бургер у строки набора — из общего источника: на магазине с рюкзаками
        # он выглядел ошибкой (фидбэк 2026-09-04).
        "combos_teaser_icon": combo_labels(request.tenant.business_type)["combos_teaser_icon"],
        "total": total,
        "discount": discount,
        "grand_total": total - discount,
        "promo_code": request.session.get(PROMO_SESSION_KEY, ""),
        "promo_min_not_met": bool(voucher and discount == 0 and voucher.min_order_cents),
        # Скидки не суммируются: код есть, но все позиции уже по акции.
        "promo_not_combinable": bool(
            voucher
            and discount == 0
            and promo_part > 0
            and not voucher.combinable
            and voucher.balance_cents is None
            and promo_part >= total
        ),
        "currency": currency,
        # R5: центы для JS-реактивности доставки (итог меняется при выборе).
        "grand_cents": int((total - discount) * 100),
        # Точки самовывоза (селектор в корзине при наличии нескольких) — у способа
        # самовывоза (SHP-2); без сохранённых способов это прежние точки бизнеса.
        "pickup_points": [],
    }
    # Заголовок/примечание корзины + кросс-селл — правятся на канве. При ?preview=1
    # читаем черновик (тумблер кросс-селла виден в превью вживую).
    from apps.tenants import siteconfig, sitetemplates

    _raw = page_settings.raw_config(request)
    _cfg = siteconfig.normalize(_raw)
    # FB-32 S4b: вид «Passt dazu» — как «Ähnliche» (без выбора — прежние 4 сеткой)
    _up_lay = _cfg.get("cart_upsell_layout")  # нет ключа — прежние 4 карточки сеткой
    # T1 upsell «Passt dazu»: товары не из корзины, рекомендованные вперёд.
    if rows:
        from apps.catalog.upsell import upsell_products

        in_cart_ids = {r["product"].pk for r in rows}
        limit = _up_lay.get("max", siteconfig.RELATED_MAX_DEFAULT) if _up_lay else 4
        if not _up_lay and sitetemplates.is_shop_page(_cfg):
            limit = 5  # FB-34 D8: ряд мелких карточек, макет 4
        # FB-33 M2h: одна точка истины; у корзины-сметы и «nur auf Anfrage» уместен (MEN-9)
        ctx["upsell"] = upsell_products(
            in_cart_ids, limit, with_requests=_quote_cart(request.tenant)
        )
        if _up_lay:
            mode = siteconfig.related_mode(_up_lay)
            ctx["upsell_strip"] = mode == "auto" and len(ctx["upsell"]) > int(
                _up_lay.get("cols") or 4
            )
            if mode == "raster" and not _up_lay.get("tail"):
                _up_lay = {**_up_lay, "tail": "show"}  # «Höchstens N» — все N, как у «Ähnliche»
            ctx["upsell_layout"] = _up_lay
            ctx["upsell_grid"] = siteconfig.grid_class_string(_up_lay)
    # SHP-2: способы получения — общий партиал и тот же разбор, что на чекауте; вес и
    # размеры корзины скрывают способы, которые её не повезут.
    _parcel = shipping.parcel_for((p, v, q) for p, v, _o, q in items)
    lead_products = preorder.cart_products(items, combo_items, pool_items)
    ctx.update(
        delivery_choice.context(
            tenant,
            int(total * 100),  # минимум и «бесплатно от» — как в заказе: сумма до кода
            parcel=_parcel,
            ready=preorder.ready_day(lead_products),
        )
    )
    ctx["pickup_points"] = next(
        (o["locations"] for o in ctx["shipping_options"] if o["kind"] == "pickup"), []
    )
    if ctx.get("delivery_enabled"):
        ctx["delivery_area"] = next(
            (o["area"] for o in ctx["shipping_options"] if o["kind"] != "pickup"), ""
        )
        # M4-D (план m4-boutique-plan-2026-07-30): «Noch X € bis kostenlosem
        # Versand» — остаток до бесплатной доставки (0 = порог достигнут/не задан).
        _free = ctx.get("delivery_free_cents") or 0
        _grand = int(total * 100)
        _gap = max(0, _free - _grand) if _free else 0
        ctx["delivery_free_gap_cents"] = _gap
        ctx["delivery_free_gap_eur"] = f"{_gap / 100:.2f}" if _gap else ""
        ctx["delivery_free_progress"] = min(100, int((_grand * 100) / _free)) if _free else 0
    is_preview = request.GET.get("preview") == "1"
    ctx["cart_title"] = _cfg.get("cart_title", "")
    ctx["cart_note"] = _cfg.get("cart_note", "")
    ctx["cart_upsell_title"] = _cfg.get("cart_upsell_title", "")
    ctx["cart_show_upsell"] = _cfg.get("cart_show_upsell", True)
    # FB-32 S4: свои блоки выше/ниже «Passt gut dazu» (пусто — прежняя разметка)
    from django.utils.translation import get_language

    from apps.core import detail_parts

    # FB-33 ст.23 23k: свои «Überschrift»/«Hinweis» итога — на языке витрины (`localize`)
    ctx["cart_summary"] = detail_parts.cart_summary_shown(_cfg, get_language() or "")
    # FB-33 M2h: и над корзиной, и «Hinweise» над формой (у итога и кнопки — нет, § 312j)
    ctx["cart_parts"] = detail_parts.cart_parts(_cfg, normalized=True)
    ctx["is_preview"] = is_preview
    # E7-2: пикер способа оплаты — ТОЛЬКО при >1 доступного (один способ =
    # форма байт-в-байт прежняя, замок test_checkout_form_parity_single_method).
    # SH-23: список считаем ДЛЯ ФИРМЫ — счёт юрлицу должен быть в разметке, чтобы
    # переключатель «Privat/Firma» мог его включить без перезагрузки; при отправке
    # сервер пересчитывает способы по фактическому типу покупателя (fail-closed).
    from apps.core import payment_methods as _pm

    _methods = order_payments.available_methods(tenant, customer_type=_pm.COMPANY)
    # Блок «кто покупает» имеет смысл только когда бизнес предлагает счёт фирмам.
    ctx["billing_party_enabled"] = _pm.invoice_enabled(tenant)
    # MEN-9: в режиме «корзина = запрос на просчёт» оплаты нет вовсе — пикер
    # способов не рендерим (выбирать нечего), кнопка не §312j (см. cart.html).
    ctx["quote_cart"] = _cfg.get("quote_cart", False)
    ctx["payment_methods"] = (
        []
        if ctx["quote_cart"]
        else (_pm.picker_rows(tenant, _methods) if len(_methods) > 1 else [])
    )
    # FB-30.13: один способ — строкой (корзина-запрос MEN-9 оплаты не показывает вовсе)
    ctx["payment_single"] = (
        _pm.picker_rows(tenant, _methods)[0]
        if len(_methods) == 1 and not ctx["quote_cart"]
        else None
    )
    from apps.core import attribution

    ctx["attr"] = attribution.context(request)  # В5 V5-5: канал корзины → поля чекаута
    # KA-W1: окна самовывоза (опция выключена или заказ за столиком → пусто).
    ctx.update(
        pickup_slots.context(
            tenant,
            table=bool(request.session.get("table")),
            products=lead_products,
        )
    )
    # FB-33 M2i (ревью): введённое до ошибки оформления — один раз в поля формы
    kept = request.session.pop(CHECKOUT_INPUT_KEY, None)
    if isinstance(kept, dict):
        ctx["checkout_input"] = kept
    card = gift_wrap.keep_card(
        request, ctx.get("gift_wrap"), kept if isinstance(kept, dict) else None
    )
    if card:
        ctx["checkout_input"] = {**(ctx.get("checkout_input") or {}), gift_wrap.CARD_FIELD: card}
    # FB-33 M2i-34: поля оформления по настройке «Felder» (без настройки — прежняя форма)
    ctx["checkout_ff"] = _checkout_fields(_cfg, table=bool(request.session.get("table")), kept=kept)
    if isinstance(kept, dict):
        # 28e: поля с ошибкой (в шаблоне имя с «_» недоступно — отдельным ключом); 29f: и свои вопросы
        # текущей формы (`q<N>`; ошибку и фокус вопроса ставит `_checkout_fields`)
        allowed = {
            *CHECKOUT_ERR_FIELDS,
            *(q["id"] for q in (ctx["checkout_ff"] or {}).get("custom", ())),
        }
        ctx["checkout_err"] = [k for k in kept.get("_err") or () if k in allowed]
    # FB-33 ст.22 22f1: сколько полей формы помечено «*» — легенда «Mit * markierte Felder…» при > 1
    ctx["checkout_req_count"] = _checkout_req_count(
        ctx["checkout_ff"],
        table=bool(request.session.get("table")),
        # FB-34.12: день и время двумя полями — два обязательных поля
        abholzeit=(2 if ctx.get("pickup_dates") else 1)
        if ctx.get("pickup_slot_days") and not ctx["quote_cart"]
        else 0,
    )
    # FB-34.24: дизайн «Theke» — плитки дня и часа, состав в пакете; чужому дизайну — пусто
    # FB-34.34: «Backplan» — сетка корзины и только те дни, когда есть всё
    from apps.catalog import backplan_page, theke_page, vitrine_page

    for page in (theke_page, backplan_page, vitrine_page):
        ctx.update(
            page.checkout(
                request,
                _cfg,
                summed,
                two_fields=bool(ctx.get("pickup_dates")),
                table=bool(request.session.get("table")),
                kept=kept if isinstance(kept, dict) else None,
            )
        )
    return render(request, "storefront/cart.html", ctx)


def _checkout_fields(site, *, table: bool, kept=None):
    """FB-33 M2i-34: что спрашивает форма оформления (`form_spec.view`) — только у бизнеса с
    настройкой `form_fields.checkout`; иначе None, и корзина рисует прежнюю форму байт-в-байт.
    Ответы, введённые до ошибки оформления, возвращаются в свои вопросы (`value`)."""
    from apps.core import form_spec

    if "checkout" not in (site.get("form_fields") or {}):
        return None
    shown = form_spec.view(site, "checkout", table=table)
    kept = kept if isinstance(kept, dict) else {}
    answers = kept.get("answers")
    answers = answers if isinstance(answers, dict) else {}
    # 29f: вопрос с ошибкой (`_err`) — `err` (aria-invalid, текст, рамка); фокус — первому полю с ошибкой
    ids = {q["id"] for q in shown["custom"]}
    err = [k for k in kept.get("_err") or () if k in CHECKOUT_ERR_FIELDS or k in ids]
    shown["custom"] = [
        {
            **q,
            "value": answers.get(q["id"], ""),
            "err": q["id"] in err,
            "focus": bool(err) and err[0] == q["id"],
        }
        for q in shown["custom"]
    ]
    return shown


def _checkout_req_count(ff, *, table: bool, abholzeit: int) -> int:
    """Число полей корзины с «*»: имя (не за столиком) + встроенные поля с `req` + свои вопросы
    с `req` + «Abholzeit» (`_pickup_slot_choice.html`, сервер проверяет сам). Одно значение для
    легенды `_required_legend.html` в обеих ветках формы."""
    count = 0 if table else 1
    for key in ("email", "phone", "note"):
        field = (ff or {}).get(key)
        if field is not None and field.on and field.req and not (table and key != "note"):
            count += 1
    count += sum(1 for q in (ff or {}).get("custom", ()) if q.get("req"))
    return count + int(abholzeit)


def _payment_due(tenant, method):
    """SH-23 (Р-2/Р-4): дедлайн оплаты по способу — счёт до Zahlungsziel бизнеса
    (по умолчанию 14 дней), Vorkasse 3 дня, прочие способы без дедлайна."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.core import payment_methods as _pm

    days = _pm.hold_days(tenant, method)
    return timezone.now() + timedelta(days=days) if days else None


CHECKOUT_INPUT_KEY = "checkout_input"


def _valid_email(raw) -> bool:
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email

    try:
        validate_email((raw or "").strip())
    except ValidationError:
        return False
    return True


#: FB-33 28e: поля корзины, у которых шаблон показывает свою ошибку (`aria-invalid`, текст рядом).
CHECKOUT_ERR_FIELDS = ("name", "email", "phone", "note", "pickup_slot")


def _keep_checkout_input(request, questions=(), err_fields=()) -> None:
    """Ошибка оформления не стирает введённое: имя, контакты и заметка ждут гостя в корзине
    (один раз — `cart_view` забирает их из сессии). FB-33 M2i-34: и ответы на свои вопросы —
    только на текущие вопросы формы, каждый не длиннее 500 знаков. FB-33 28e: `err_fields` —
    поля с ошибкой (`_err`, по порядку формы): шаблон связывает поле и текст ошибки."""
    kept = {
        k: (request.POST.get(k) or "").strip()[:500] for k in ("name", "email", "phone", "note")
    }
    answers = {
        q["id"]: (request.POST.get(q["id"]) or "").strip()[:500]
        for q in questions
        if (request.POST.get(q["id"]) or "").strip()
    }
    if answers:
        kept["answers"] = answers
    card = gift_wrap.card_text(request.POST.get(gift_wrap.CARD_FIELD))
    if card:
        kept[gift_wrap.CARD_FIELD] = card
    for key in ("pickup_slot", "pickup_day", "pickup_time"):  # FB-34.12: выбранное время
        if request.POST.get(key):
            kept[key] = request.POST[key][:40]
    # 29f: порядок формы — встроенные поля, затем свои вопросы (только текущие вопросы формы)
    err = [k for k in CHECKOUT_ERR_FIELDS if k in set(err_fields)]
    err += [q["id"] for q in questions if q["id"] in set(err_fields)]
    if err:
        kept["_err"] = err
    request.session[CHECKOUT_INPUT_KEY] = kept


def _refused(request, questions=(), err_fields=()):
    """FB-33 M2i-34 (ревью): отказ оформления уже после разбора формы (склад, слот, акция,
    готовность…) — введённое и ответы ждут гостя в корзине, как и при отказе до расчёта."""
    _keep_checkout_input(request, questions, err_fields)
    return redirect("storefront-cart")


@require_POST
def checkout(request):
    _require_orders_active(request)
    if request.POST.get("website"):  # honeypot
        return redirect("storefront-cart")
    # hit() == True → лимит превышен (см. apps.core.ratelimit)
    if ratelimit.hit("order", ratelimit.client_ip(request), limit=RL_LIMIT, window=RL_WINDOW):
        return HttpResponse(status=429)

    name = request.POST.get("name", "").strip()
    table = request.session.get("table", "")
    if not name and table:
        name = f"Tisch {table}"  # dine-in: стол идентифицирует, имя не спрашиваем

    # G4/A2a: способ получения. delivery только если бизнес включил доставку.
    tenant = getattr(request, "tenant", None)
    # FB-33 M2i-34: обязательные поля и вопросы «Felder» — проверка сервера ДО любого расчёта,
    # записи и брони склада (POST в обход формы); без настройки — прежние правила
    from apps.core import form_answers, form_spec
    from apps.tenants import siteconfig as _sc

    form_site = _sc.normalize(getattr(tenant, "site_config", None) or {})
    form_on = "checkout" in (form_site.get("form_fields") or {})
    form_questions = form_spec.questions(form_site, "checkout") if form_on else []
    if not name:
        messages.error(request, _("Please tell us your name."))
        # 28e: поле имени — с ошибкой; 29f: ответы своих вопросов тоже ждут гостя (вопросы известны выше)
        _keep_checkout_input(request, form_questions, ("name",))
        return redirect("storefront-cart")
    # FB-33 D1: номер последнего выданного вопроса (писатель `form_spec`) — снимок ответов
    form_next_id = form_spec.next_id(form_site, "checkout") if form_on else 0
    if form_on:
        gaps = form_spec.missing(form_site, "checkout", request.POST, table=bool(table))
        if gaps:
            messages.error(
                request,
                _("Please fill in: %(fields)s.")
                % {
                    "fields": form_spec.missing_labels(
                        form_site, "checkout", gaps, table=bool(table)
                    )
                },
            )
            _keep_checkout_input(request, form_questions, gaps)
            return redirect("storefront-cart")
    from decimal import Decimal

    items = _cart_items(request)
    from apps.catalog.combos import combo_price, pool_price, validate_selection

    combo_items = _combo_items(request)
    pool_items = _pool_items(request)
    # MEN-4: свободные сборки — умершее блюдо/пустой выбор → честный редирект
    # пересобрать (цена НЕ падает молча); минимум персон — как у обычных наборов.
    for combo, dishes, qty, complete, _key in pool_items:
        if not complete or not dishes:
            messages.error(
                request, _("Please review your selection — some dishes are unavailable.")
            )
            _keep_checkout_input(request, form_questions)
            return redirect("storefront-combo", pk=combo.pk)
        if combo.min_persons and qty < combo.min_persons:
            messages.error(
                request,
                _("Minimum for this set: %(n)s persons.") % {"n": combo.min_persons},
            )
            _keep_checkout_input(request, form_questions)
            return redirect("storefront-combo", pk=combo.pk)
    # MEN-3 (предохранитель плана §2): ревалидация состава на чекауте — между
    # add и checkout опция могла умереть/группа измениться; options_from_ids
    # молча выкинула бы её, и заказ ушёл бы ДЕШЕВЛЕ и без позиции. Честно
    # отправляем гостя пересобрать набор. Минимум персон — тем же путём.
    for combo, options, qty in combo_items:
        _sel, sel_error = validate_selection(combo, [str(o.pk) for o in options])
        if sel_error:
            messages.error(request, sel_error)
            _keep_checkout_input(request, form_questions)
            return redirect("storefront-combo", pk=combo.pk)
        if combo.min_persons and qty < combo.min_persons:
            messages.error(
                request,
                _("Minimum for this set: %(n)s persons.") % {"n": combo.min_persons},
            )
            _keep_checkout_input(request, form_questions)
            return redirect("storefront-combo", pk=combo.pk)
    # SF-4b: минимумы доставки/итог считаем по тем же промо-ценам, что спишет заказ
    pmap = _cart_promo_map(items)
    # SF-10: цена акции была в корзине, а лимит кончился до «Kaufen» — не списываем
    # молча полную цену (обещание SF-4b), а возвращаем в корзину с обычной ценой.
    current = {str(p.pk): "" for p, _v, _o, _q in items}
    current.update({str(pid): str(promo.pk) for pid, promo in pmap.items()})
    # KA-12 PR-3: количественная акция, которую показала корзина, тоже сверяется —
    # исчезла/лимит кончился → назад в корзину, а не молча полная цена.
    deals = _cart_deals(items)
    from apps.catalog.modifiers import options_delta

    lines = _cart_lines(items, pmap, deals)
    for (p, _v, _o, _q), ln in zip(items, lines, strict=True):
        if ln.conditional and p.pk not in pmap:
            current[str(p.pk)] = str(ln.promo.pk)
    # FB-34 D6: сверяем деньги — дороже показанного не продаём, что бы ни изменилось (ушла акция,
    # владелец снял скидку от количества или поднял цену). Сверка акций ниже — для товаров,
    # чьей суммы форма не прислала (открыта до обновления сайта).
    now_cents = _goods_cents(items, lines)
    shown = _seen_cents(request.POST.get("price_seen"))
    shown_total = shown.pop(SEEN_TOTAL, None)
    if any(cents > shown[pk] for pk, cents in now_cents.items() if pk in shown):
        messages.error(request, _("Der Preis hat sich geändert – bitte prüfen Sie den Warenkorb."))
        return _refused(request, form_questions)
    if gift_wrap.changed(request):  # FB-34.D3: ни тихой доплаты, ни подарка без упаковки
        messages.error(request, GIFT_WRAP_CHANGED)
        return _refused(request, form_questions)
    current = {pk: promo for pk, promo in current.items() if pk not in shown}
    seen = (x.partition(":") for x in (request.POST.get("promo_seen") or "").split(",")[:200])
    if any(pid in current and current[pid] != promo_pk for pid, _sep, promo_pk in seen):
        messages.error(
            request,
            _("A promotional price has just sold out. Please check your cart."),
        )
        return _refused(request, form_questions)
    subtotal = sum(
        (ln.total + options_delta(o) * q for (_p, _v, o, q), ln in zip(items, lines, strict=True)),
        Decimal("0"),
    )
    subtotal += sum((combo_price(c, o) * q for c, o, q in combo_items), Decimal("0"))
    subtotal += sum((pool_price(c, d) * q for c, d, q, _ok, _k in pool_items), Decimal("0"))
    # FB-34.D3: заказа из одной упаковки не бывает
    wrap_cents = gift_wrap.chosen_cents(request) if items or combo_items or pool_items else None
    if wrap_cents is not None:
        subtotal += Decimal(wrap_cents) / 100
    subtotal_cents = int(subtotal * 100)
    # SH-24: разбор «Abholung | Lieferung» — общий с покупкой по акции и
    # принятием предложения (тексты ошибок и правила прежние, замки доставки целы).
    # SHP-2: способ — из списка способов бизнеса; вес/размеры корзины решают, какие
    # способы вообще возможны (минимум для самовывоза проверяет тот же разбор).
    parcel = shipping.parcel_for((p, v, q) for p, v, _o, q in items)
    lead_products = preorder.cart_products(items, combo_items, pool_items)
    choice = delivery_choice.resolve(
        request.POST,
        tenant,
        subtotal_cents,
        parcel=parcel,
        ready=preorder.ready_day(lead_products),
    )
    if not choice:
        messages.error(request, choice.error)
        return _refused(request, form_questions)
    delivery = choice.delivery
    shipping_cents = choice.shipping_cents
    shipping_address = choice.shipping_address
    pickup_location = ""
    if not delivery:
        # Точка самовывоза (если у способа их несколько): валидируем по списку способа.
        points = [
            pt
            for pt in (choice.method.locations or [])
            if isinstance(pt, dict) and (pt.get("name") or "").strip()
        ]
        if len(points) > 1:
            chosen = (request.POST.get("pickup_location") or "").strip()
            valid = {p["name"] for p in points}
            if chosen not in valid:
                messages.error(request, _("Please choose where to pick up."))
                return _refused(request, form_questions)
            pickup_location = chosen
        elif len(points) == 1:
            pickup_location = points[0]["name"]

    # KA-W1: время самовывоза — только при включённой опции, не у доставки и не у
    # заказа за столиком (QR). Выбор обязателен (кроме просчёта MEN-9): заказ без
    # времени нарушил бы обещание «zur Wunschzeit»; значение — строго из сетки.
    pickup_slot, pickup_capacity, slot_error = pickup_slots.resolve_from_post(
        tenant,
        request.POST,
        delivery=delivery,
        optional=bool((tenant.site_config or {}).get("quote_cart")),
        table=bool(request.session.get("table")),
        products=lead_products,
    )
    if slot_error:
        messages.error(request, slot_error)
        return _refused(request, form_questions, ("pickup_slot",))
    if pickup_slot is None and not (tenant.site_config or {}).get("quote_cart"):
        # KA-12 О-3 (корзина-запрос MEN-9 — это Anfrage, она в каникулы работает): в Betriebsferien заказ «как можно скорее» некому выдать; время
        # из сетки — можно (сетка дни закрытия уже исключает).
        closed = closures.closed_now_message(tenant)
        if closed:
            messages.error(request, closed)
            return _refused(request, form_questions)

    # E7-2: способ оплаты — из пикера (radio `payment`); без/с невалидным POST —
    # первый доступный (= прежнее поведение: stripe при сконфигурированной
    # предоплате, иначе оплата при получении).
    # SH-23: тип покупателя решает, доступен ли счёт юрлицу (решение Р-3) —
    # поэтому способы считаем ПОСЛЕ разбора «Privat/Firma» (fail-closed: мусор в
    # поле = частное лицо, и счёт из списка исчезает).
    from apps.core import payment_methods as _pm

    customer_type = _pm.customer_type_of(request.POST.get("customer_type"))
    # FB-30.13: способы оплаты — в пределах выбранного способа доставки (его правило).
    ship_method = choice.method
    methods = order_payments.available_methods(
        tenant, customer_type=customer_type, shipping=ship_method
    )
    # MEN-9: режим просчёта — платить нечего и нечем (пикера нет); фиксируем
    # on_site и метим заказ каналом «quote» (по прецеденту anprobe: тот же
    # Order, но другие тексты/письма и никакой платёжной обязанности).
    from apps.tenants import siteconfig as _siteconfig

    quote_mode = bool(
        _siteconfig.normalize(getattr(tenant, "site_config", None) or {}).get("quote_cart")
    )
    chosen_method = request.POST.get("payment") or (methods[0] if methods else "")
    # FB-30.13: несовместимая пара «оплата × доставка» (или способ доставки без доступной
    # оплаты) — ошибка, а не тихая подмена способа.
    refused = _pm.pair_refused(tenant, chosen_method, "order", shipping=ship_method)
    if not methods:
        refused = str(_pm.PAIR_REFUSED)
    # Корзина-запрос (MEN-9) ничего не оплачивает — правило пары к ней не относится.
    if refused and not quote_mode:
        messages.error(request, refused)
        return _refused(request, form_questions)
    if chosen_method not in methods:
        chosen_method = methods[0] if methods else Order.METHOD_ON_SITE
    if quote_mode:
        chosen_method = Order.METHOD_ON_SITE
    # FB-33 M2i-34: выключенные поля отбрасываются, даже если их прислали в обход формы
    contact = {k: request.POST.get(k, "").strip() for k in ("email", "phone", "note")}
    if form_on:
        shown = form_spec.view(form_site, "checkout", table=bool(table))
        contact = {k: (v if shown[k].on else "") for k, v in contact.items()}
    # FB-33 M2i-7 (решение владельца 2026-11-21, снято M2i-3a): онлайн-оплата и без e-mail —
    # адрес придёт из оплаты (вебхук Stripe, `payments.mark_order_paid`). Введённый, но
    # невалидный адрес — ошибка: письма на него не дошли бы, а адрес из оплаты его не заменит.
    if (
        chosen_method == Order.METHOD_STRIPE
        and contact["email"]
        and not _valid_email(contact["email"])
    ):
        messages.error(request, _("Bitte geben Sie eine gültige E-Mail-Adresse an."))
        return _refused(request, form_questions, ("email",))

    # _cart_items даёт (product, variant, options, qty); create_order ждёт
    # (product, variant, qty, options) — переставляем.
    order_items = [(p, v, q, o, text) for p, v, o, q, text, _key in _cart_rows(request)]
    # SF-4b: класс промо-исключения нужен в except ниже — импорт ДО try (лениво
    # в теле вьюхи против модульных циклов orders ↔ promotions).
    from apps.promotions.eligibility import NOT_ELIGIBLE_MSG, PromoNotEligible
    from apps.promotions.services import OutOfStock as PromoLimitSoldOut

    order_combos = [(c, o, q) for c, o, q in combo_items]
    try:
        # MEN-4: свободная сборка → custom_lines (цена заморожена сервером ЗДЕСЬ,
        # состав — снимком в modifiers; OrderItem.combo не ставим — строка кастомная).
        pool_lines = [
            (
                str(combo.name)[:200],
                pool_price(combo, dishes),
                qty,
                None,
                None,
                [{"label": str(d), "delta": str(d.base_price)} for d in dishes],
                # VAT-2: свободная сборка — это блюда из набора, поэтому ставка
                # берётся у набора (7 % у гастро), а не дефолт 19 %.
                combo.vat_rate,
            )
            for combo, dishes, qty, _ok, _k in pool_items
        ]
        if wrap_cents is not None:
            rates = [row[0].vat_rate for row in order_items]
            rates += [c.vat_rate for c, *_rest in combo_items + pool_items]
            pool_lines.append(gift_wrap.order_line(wrap_cents, rates))
        from apps.aggregator import conversions
        from apps.core import attribution

        found = attribution.resolve(request)
        order = create_order(
            items=order_items,
            combos=order_combos,
            custom_lines=pool_lines,
            name=name,
            email=contact["email"],
            phone=contact["phone"],
            note=contact["note"][:2000],
            table_number="" if delivery else request.session.get("table", ""),
            pickup_location=pickup_location,
            pickup_slot=pickup_slot,
            pickup_capacity=pickup_capacity,
            # В5 V5-5: раньше канал читался из GET POST-а чекаута — всегда пусто.
            source_channel=("quote" if quote_mode else found.channel[:50]),
            with_gift=not quote_mode,  # KA-12 PR-4: подарок — только корзина витрины
            fulfillment=Order.FULFILLMENT_DELIVERY if delivery else Order.FULFILLMENT_PICKUP,
            shipping_address=shipping_address,
            shipping_cents=shipping_cents,
            shipping_snapshot=delivery_choice.snapshot_for(choice, chosen_method, tenant),
            voucher_code=request.session.get(PROMO_SESSION_KEY, ""),
            payment_method=chosen_method,
            # SH-23: кто покупает + реквизиты фирмы (§14 UStG на счёте).
            customer_type=customer_type,
            billing_company=request.POST.get("billing_company", "").strip()[:200],
            billing_vat_id=_pm.clean_vat_id(request.POST.get("billing_vat_id", "")),
            billing_address=(
                request.POST.get("billing_address", "").strip()[:1000]
                if customer_type == _pm.COMPANY
                else ""
            ),
            # SH-23 (Р-2/Р-4): срок оплаты считаем ДО создания — письмо `created`
            # рендерится внутри create_order и должно его назвать.
            payment_due_at=_payment_due(tenant, chosen_method),
            # SF-10: цены акций, которые увидел покупатель, — create_order не
            # подменит их молча полной ценой, если акция ушла с витрины.
            expected_promos=pmap,
            # FB-34 D6: и ни одна строка не станет дороже только что посчитанного
            max_goods_cents=now_cents,
            max_total_cents=shown_total,
            # AIS W4-5d: гейт готовности — только для продажи (корзина-смета — запрос).
            channel="" if quote_mode else "storefront",
            # FB-33 M2i-34: ответы на свои вопросы — снимок с подписью на момент заказа
            # (основной язык); суммы ответы не трогают; D1 — с пометкой `stale`
            custom_answers={
                **form_answers.answers_for_deal(
                    form_questions, request.POST, kind="order", next_id=form_next_id
                ),
                **(gift_wrap.card_answer(request.POST) if wrap_cents is not None else {}),
            },
            composed_of=preorder.cart_products(pools=pool_items),
        )
    except readiness.SellBlocked:
        messages.error(request, readiness.NEUTRAL_MESSAGE)  # корзина остаётся в сессии
        return _refused(request, form_questions)
    except EmptyOrder:
        messages.error(request, _("Your order is empty."))
        return _refused(request, form_questions)
    except pickup_slots.SlotFull:
        messages.error(
            request,
            _("Dieses Zeitfenster ist gerade voll geworden. Bitte wählen Sie ein anderes."),
        )
        return _refused(request, form_questions, ("pickup_slot",))
    except PriceChanged as exc:
        if exc.voucher:  # иначе повтор упёрся бы в тот же код
            request.session.pop(PROMO_SESSION_KEY, None)
            messages.error(
                request,
                _("Der Gutschein gilt nicht mehr – bitte prüfen Sie die neue Summe."),
            )
        else:
            messages.error(
                request, _("Der Preis hat sich geändert – bitte prüfen Sie den Warenkorb.")
            )
        return _refused(request, form_questions)
    except PromoNotEligible:
        # KA-12 PR-5: правило клиента у акции — объяснить, а не «лимит исчерпан».
        # Нейтрально (ревью): разные тексты выдавали бы, есть ли у адреса заказы.
        messages.error(request, _(NOT_ELIGIBLE_MSG))
        return _refused(request, form_questions)
    except PromoLimitSoldOut:
        # SF-4b: лимит кампании исчерпан на чекауте (гонка двух корзин) —
        # честное сообщение вместо тихой продажи по полной цене.
        messages.error(
            request,
            _(
                "The promotion limit has been reached. Please adjust the quantity or remove the item."
            ),
        )
        return _refused(request, form_questions)
    except OutOfStock as exc:
        if getattr(exc, "on_request", False):  # W4-6b: протухшая корзина с «nur auf Anfrage»
            # Позицию убираем из корзины, иначе каждый повтор упирается в ту же ошибку.
            cart = _cart(request)
            request.session[CART_SESSION_KEY] = {
                k: v for k, v in cart.items() if _split_key(k)[0] != str(exc.pk)
            }
            messages.error(
                request,
                _("„%(item)s“ ist nur auf Anfrage erhältlich — bitte fragen Sie bei uns an.")
                % {"item": exc.title},
            )
            return _refused(request, form_questions)
        messages.error(request, refusal.text(exc))
        return _refused(request, form_questions)
    request.session[CART_SESSION_KEY] = {}
    request.session[COMBO_SESSION_KEY] = {}
    pickup_choice.forget(request)  # следующий заказ — новое время
    request.session.pop(PROMO_SESSION_KEY, None)
    gift_wrap.forget(request)
    # В5 V5-5: смета без цены — запрос, а не продажа → обращение
    action = "contact" if quote_mode else "deal"
    conversions.count(request, action, "order", order, attribution=found)
    attribution.forget(request)  # окно «тот же визит» закрыто покупкой

    # SH-23b (Р-1): счёт юрлицу выпускается АВТОМАТИЧЕСКИ — с письмом и PDF.
    # Сбой счёта не отменяет заказ: клиент уже оформил покупку, а владелец видит
    # заказ в кабинете и может выставить счёт кнопкой.
    if chosen_method == Order.METHOD_INVOICE:
        try:
            from apps.finance.services import issue_invoice_for_deal

            issue_invoice_for_deal("order", order, tenant)
        except Exception as exc:  # noqa: BLE001 — заказ уже создан; владелец выставит счёт кнопкой
            logger.warning("order %s: B2B invoice failed: %s", order.pk, type(exc).__name__)

    # E7-2: маршрутизация по выбранному способу. vorkasse → подтверждение с
    # реквизитами (без Stripe); stripe (P2.5c) → Stripe Checkout на счёт бизнеса;
    # on_site → оплата при получении (как раньше).
    if chosen_method == Order.METHOD_STRIPE and order.total > 0:
        order_url = request.build_absolute_uri(
            reverse("storefront-order", args=[order.reference_code])
        )
        try:
            return redirect(
                order_payments.order_checkout_url(
                    order, tenant, success_url=order_url + "?paid=1", cancel_url=order_url
                )
            )
        except stripe.error.StripeError as exc:
            # SEC (аудит 2026-11-01): Stripe временно недоступен — заказ остаётся ОНЛАЙН-
            # оплатой (кнопка «Jetzt bezahlen» на подтверждении), а не молча «на месте».
            _log_checkout_error("order", order.pk, exc)
            messages.error(request, _("Payment could not be started — please try again."))
    elif chosen_method == Order.METHOD_STRIPE:  # total == 0 — платить нечего
        order.payment_method = Order.METHOD_ON_SITE
        order.save(update_fields=["payment_method", "updated_at"])
    return redirect("storefront-order", code=order.reference_code)


def order_pay(request, code):
    """B2.1: «Jetzt bezahlen» — перегенерация Stripe Checkout для неоплаченного
    заказа (URL сессии не хранится, создаётся на лету). Не stripe/уже оплачен/
    не new → назад на подтверждение (без 500)."""
    _require_orders_active(request)
    # SEC-E1: подбор кода (404 ↔ 302 — оракул) и Stripe-сессия на каждый GET — лимит на IP.
    if ratelimit.hit("order_pay", ratelimit.client_ip(request), limit=20, window=RL_WINDOW):
        return HttpResponse(status=429)
    order = get_object_or_404(Order, reference_code=code)
    tenant = request.tenant
    # FB-33 D4a: «можно ли платить» — одно условие с подтверждением и предложением.
    state = order_payments.pay_state(order, tenant)
    if state == order_payments.PAY_PROCESSING:
        # FB-33 M2i-7.1: оплата «в пути» (SEPA) — вторую сессию не открываем.
        messages.info(request, _("Ihre Zahlung wird bereits verarbeitet."))
    elif state == order_payments.PAY_CLOSED:
        # FB-33 M2i-7.1: до автоотмены брошенного заказа — минуты; платить уже поздно.
        messages.info(
            request,
            _("Diese Bestellung kann nicht mehr online bezahlt werden. Bitte bestellen Sie neu."),
        )
    elif state == order_payments.PAY_UNAVAILABLE:
        messages.error(request, _("Payment is temporarily unavailable. Please try again later."))
    elif state == order_payments.PAY_OPEN:
        order_url = request.build_absolute_uri(
            reverse("storefront-order", args=[order.reference_code])
        )
        try:
            return redirect(
                order_payments.order_checkout_url(
                    order, tenant, success_url=order_url + "?paid=1", cancel_url=order_url
                )
            )
        except stripe.error.StripeError as exc:
            _log_checkout_error("order", order.pk, exc)
            messages.error(
                request, _("Payment is temporarily unavailable. Please try again later.")
            )
    return redirect("storefront-order", code=order.reference_code)


def order_confirmation(request, code):
    _require_orders_active(request)
    if ratelimit.hit(
        "order_confirm", ratelimit.client_ip(request), limit=CONFIRM_RL_LIMIT, window=RL_WINDOW
    ):
        return HttpResponse(status=429)
    order = get_object_or_404(Order, reference_code=code)
    from apps.catalog import backplan_page, theke_page, vitrine_page
    from apps.telegram.notify import deep_link_for_page
    from apps.tenants import siteconfig

    cfg = siteconfig.normalize(page_settings.raw_config(request))
    return render(
        request,
        "storefront/order_confirmation.html",
        {
            "order": order,
            **theke_page.confirmation(request, order, cfg),
            **backplan_page.confirmation(request, order, cfg),
            **vitrine_page.confirmation(request, order, cfg),
            "just_paid": request.GET.get("paid") == "1",
            # FB-33 D4a: кнопка «Jetzt bezahlen» и тексты вместо неё — одно условие.
            "pay_state": order_payments.pay_state(order, getattr(request, "tenant", None)),
            # TG3: кнопка привязки к Telegram-боту (пусто, если бот не настроен).
            "telegram_link": deep_link_for_page(request, order.customer),
        },
    )


def offer_page(request, token):
    """LS-3: публичная страница персонального предложения /o/<token>/.

    БЕЗ модульного гейта (Sofort-Angebot работает у любого архетипа) — поэтому
    страница сама служит подтверждением после принятия: success/cancel Stripe и
    Vorkasse-реквизиты живут здесь, ссылка на /bestellung/ — только при активном
    модуле orders. Принятие создаёт обычный Order (offers.accept_offer) и уходит
    в существующую маршрутизацию оплаты (E7-2).
    """
    from . import offers as offer_service

    offer = get_object_or_404(
        Offer.objects.select_related("order").prefetch_related("lines"), token=token
    )
    tenant = getattr(request, "tenant", None)
    methods = order_payments.available_methods(tenant)

    if request.method == "POST":
        if ratelimit.hit("offer", ratelimit.client_ip(request), limit=20, window=RL_WINDOW):
            return HttpResponse(status=429)
        action = request.POST.get("action", "")
        if action == "decline" and offer.is_open:
            offer_service.decline_offer(offer)
            return redirect("storefront-offer", token=token)
        if action == "accept" and offer.is_open:
            # SH-24: способ получения — тот же разбор, что на чекауте корзины
            # (раньше принятие предложения всегда создавало заказ на самовывоз).
            choice = delivery_choice.resolve(
                request.POST,
                tenant,
                int(offer.total * 100),
                parcel=offer_service.parcel_for_offer(offer),  # SHP-2: пределы способов
                ready=offer_service.ready_day_of(offer),
            )
            if not choice:
                messages.error(request, choice.error)
                return redirect("storefront-offer", token=token)
            # KA-12 E2.7: время самовывоза — тот же разбор, что в корзине.
            slot, slot_capacity, slot_error = pickup_slots.resolve_from_post(
                tenant, request.POST, delivery=choice.delivery
            )
            if slot_error:
                messages.error(request, slot_error)
                return redirect("storefront-offer", token=token)
            # FB-30.13: пара «оплата × доставка» несовместима — ошибка, заказ не создаётся.
            from apps.core import payment_methods as _pm

            # FB-30.13: способ оплаты — в пределах выбранного способа доставки (ревью: раньше
            # дефолт брался без него, и покупатель получал отказ за чужой выбор).
            ship_methods = order_payments.available_methods(tenant, shipping=choice.method)
            chosen = request.POST.get("payment") or (ship_methods[0] if ship_methods else "")
            refused = _pm.pair_refused(tenant, chosen, "order", shipping=choice.method)
            if not ship_methods:
                refused = str(_pm.PAIR_REFUSED)
            if refused:
                messages.error(request, refused)
                return redirect("storefront-offer", token=token)
            if chosen not in ship_methods:
                chosen = ship_methods[0]
            # FB-33 M2i-7: без e-mail — адрес из оплаты; введённый невалидный — ошибка
            offer_email = request.POST.get("email", "").strip()
            if chosen == Order.METHOD_STRIPE and offer_email and not _valid_email(offer_email):
                messages.error(request, _("Bitte geben Sie eine gültige E-Mail-Adresse an."))
                return redirect("storefront-offer", token=token)
            try:
                order = offer_service.accept_offer(
                    offer,
                    name=request.POST.get("name", "").strip()[:200],
                    email=request.POST.get("email", "").strip(),
                    phone=request.POST.get("phone", "").strip()[:50],
                    payment_method=chosen,
                    fulfillment="delivery" if choice.delivery else "pickup",
                    shipping_cents=choice.shipping_cents,
                    shipping_address=choice.shipping_address,
                    shipping_snapshot=delivery_choice.snapshot_for(choice, chosen, tenant),
                    pickup_slot=slot,
                    pickup_capacity=slot_capacity,
                )
            except offer_service.OfferUnavailable:
                return redirect("storefront-offer", token=token)
            except pickup_slots.SlotFull:
                messages.error(
                    request,
                    _("Dieses Zeitfenster ist gerade voll geworden. Bitte wählen Sie ein anderes."),
                )
                return redirect("storefront-offer", token=token)
            except OutOfStock as exc:
                messages.error(
                    request,
                    _("Sorry, “%(item)s” is no longer available in this quantity.")
                    % {"item": exc.title},
                )
                return redirect("storefront-offer", token=token)
            if chosen == Order.METHOD_STRIPE and order.total > 0:
                return _offer_stripe_redirect(request, offer, order, tenant)
            if chosen == Order.METHOD_STRIPE:  # total == 0 — платить нечего
                order.payment_method = Order.METHOD_ON_SITE
                order.save(update_fields=["payment_method", "updated_at"])
            return redirect("storefront-offer", token=token)
        if action == "pay" and offer.order is not None:
            # Повторная онлайн-оплата (клиент отменил Checkout) — зеркало
            # order_pay без orders-гейта (страница предложения без модуля жива).
            order = offer.order
            # FB-33 D4a: то же условие, что у `order_pay` (оплата «в пути», минуты до
            # автоотмены, онлайн-оплата выключена — без новой сессии).
            if order_payments.pay_state(order, tenant) == order_payments.PAY_OPEN:
                return _offer_stripe_redirect(request, offer, order, tenant)
        return redirect("storefront-offer", token=token)

    orders_on = orders_active(tenant)
    return render(
        request,
        "storefront/offer.html",
        {
            "offer": offer,
            "lines": list(offer.lines.all()),
            "just_paid": request.GET.get("paid") == "1",
            "pay_state": order_payments.pay_state(offer.order, tenant) if offer.order else "",
            "order_link": offer.order is not None and orders_on,
            # Пикер способа — только при >1 (паритет-семантика E7-2 checkout).
            "payment_methods": order_payments.picker_rows(methods, tenant)
            if len(methods) > 1
            else [],
            "payment_single": (
                order_payments.picker_rows(methods, tenant)[0] if len(methods) == 1 else None
            ),
            # SH-24: данные выбора «Abholung | Lieferung» для общего партиала.
            **delivery_choice.context(
                tenant,
                int(offer.total * 100),
                parcel=offer_service.parcel_for_offer(offer),
                ready=offer_service.ready_day_of(offer),
            ),
            **pickup_slots.context(tenant),
        },
    )


def _offer_stripe_redirect(request, offer, order, tenant):
    """Stripe Checkout для заказа-из-предложения; success/cancel — сама страница
    /o/<token>/. Сбой Stripe → заказ остаётся, оплата при получении (как E7-2)."""
    self_url = request.build_absolute_uri(reverse("storefront-offer", args=[offer.token]))
    try:
        return redirect(
            order_payments.order_checkout_url(
                order, tenant, success_url=self_url + "?paid=1", cancel_url=self_url
            )
        )
    except stripe.error.StripeError as exc:
        _log_checkout_error("order", order.pk, exc)
        order.payment_method = Order.METHOD_ON_SITE
        order.save(update_fields=["payment_method", "updated_at"])
        return redirect("storefront-offer", token=offer.token)


def _versand_flow(request) -> dict:
    from apps.core import detail_parts, page_settings

    return detail_parts.flow_ctx(page_settings.raw_config(request), "versand")


def shipping_info(request):
    """SHP-5: «Versand & Lieferung» — все включённые способы получения с ценами, сроками,
    порогом «kostenlos ab» и минимумом (§ 6 PAngV: приписка «zzgl. Versandkosten» ведёт
    сюда). Страница есть, пока магазин принимает заказы."""
    _require_orders_active(request)
    from . import shipping_views
    from .models import ShippingMethod

    rows = []
    for method in shipping.methods(request.tenant):
        tiers = []
        if method.kind == ShippingMethod.KIND_CARRIER and method.pricing == "weight":
            tiers = [
                {
                    "kg": shipping_views._kg(t["max_g"]),
                    "eur": shipping_views._eur(t["fee_cents"]) or "0,00",
                }
                for t in method.weight_tiers or []
                if isinstance(t, dict) and t.get("max_g")
            ]
        prices = shipping.zone_prices(method)
        zones = delivery_choice.zone_rows(prices) if prices else []
        rows.append(
            {
                "m": method,
                "icon": shipping_views.KIND_ICONS.get(method.kind, "📦"),
                "label": shipping.label(method),
                "time": delivery_date.general_text(method),
                "fee": shipping_views._eur(method.fee_cents),
                "free": shipping_views._eur(method.free_from_cents),
                "min": shipping_views._eur(method.min_order_cents),
                "tiers": tiers,
                "zones": zones,
                "locations": [
                    p for p in (method.locations or []) if isinstance(p, dict) and p.get("name")
                ]
                if method.kind == ShippingMethod.KIND_PICKUP
                else [],
            }
        )
    from apps.core import content_pages

    page = content_pages.published("versand")
    # M21.6: свой текст владельца «Versand» (страница slug=versand) — над способами.
    return render(
        request,
        "storefront/shipping_info.html",
        {
            "shipping_rows": rows,
            "page_body": content_pages.system_body("versand", page),
            "page_title": content_pages.system_title("versand", page),
            "show_methods": content_pages.system_shows_shipping_methods("versand", page),
            # ревью 23b: место «Seite» — только у опубликованной страницы (как `place_labels`)
            "seite_page": page,
            # FB-32 S6b: свои блоки между текстом и Versandkosten; пусто — прежняя разметка
            **_versand_flow(request),
        },
    )
