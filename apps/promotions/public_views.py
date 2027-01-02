"""Публичная витрина брони (без логина), на корне субдомена бизнеса.

Защита публичных форм: honeypot (website), rate-limit по IP (apps.core.ratelimit,
Hardening H8 — бронь/waitlist по IP+акции, QR-вьюхи по IP против перебора кодов)
и идемпотентность сабмита (form_token) против двойной отправки по F5.
"""

import io
import logging
import uuid
from urllib.parse import quote, urlencode

import segno
from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import F, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext as _
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.csrf import csrf_exempt

from apps.catalog import category_views as _cat_views
from apps.catalog.combos import combo_labels
from apps.catalog.views import FOOD_BUSINESS_TYPES as _FOOD_TYPES
from apps.core import (
    closures,
    design_samples,
    detail_parts,
    grid_filler,
    object_structure,
    page_settings,
    ratelimit,
    readiness,
)
from apps.core.models import resolve_overlay
from apps.core.page_axes_migration import read_old
from apps.core.pagecache import cache_storefront_page
from apps.core.pagination import paginate
from apps.core.seo import offer_ld
from apps.core.storefront_state import orders_active
from apps.loyalty.models import LoyaltyCard, LoyaltyProgram, Voucher
from apps.promotions import group_styles, promo_types, rules_text

from . import gifts
from .eligibility import NOT_ELIGIBLE_MSG, PromoNotEligible
from .forms import PublicReservationForm, WaitlistForm
from .models import (
    Customer,
    Promotion,
    Reservation,
    WaitlistEntry,
)
from .services import ContactHoldLimit, OutOfStock, ReservationLimitReached, reserve

RL_LIMIT = 5  # попыток (бронь/waitlist на IP+акцию)
# Прайс-лист каталога — всё меню одной страницей (свой пейджер колонок); потолок от абуза.
PRICE_LIST_LIMIT = 300
RL_WINDOW = 600  # за 10 минут
QR_RL_LIMIT = 60  # QR-вьюх на IP (страница подтверждения рендерит их легитимно)
TOKEN_TTL = 600

logger = logging.getLogger(__name__)


def _qr_limited(request) -> bool:
    """Общий лимит QR-вьюх по IP — против перебора кодов броней/ваучеров/карт."""
    return ratelimit.hit("qr", ratelimit.client_ip(request), limit=QR_RL_LIMIT, window=RL_WINDOW)


def _abs_promo_url(request, pk) -> str:
    return request.build_absolute_uri(reverse("storefront-promotion", args=[pk]))


def _promo_parcel(promo, qty: int = 1):
    """SHP-2: профиль посылки акции — вес товара цели; без товара содержимое неизвестно
    (способы с пределом веса/Sperrgut не предлагаются). Один для показа и покупки."""
    from apps.orders import shipping as _shipping

    target = getattr(promo, "product", None)
    if target is not None:
        return _shipping.parcel_for([(target, None, qty)])
    return _shipping.Parcel(unknown_qty=qty)


def _pickup_ctx(request, promo=None) -> dict:
    """KA-12 E2.7: окна самовывоза для buy-box акции (опция выключена → пусто)."""
    from apps.orders import pickup_slots, preorder

    tenant = getattr(request, "tenant", None)
    if tenant is None:
        return {}
    try:
        return pickup_slots.context(
            tenant,
            products=preorder.promo_products(promo),
            secret=getattr(promo, "discount_style", "") == "mystery",
        )
    except Exception:
        # Витрина не падает из-за окон, но и не молчит: «Zurzeit keine Abholzeiten», а не
        # форма без поля времени, которую сервер всё равно не примет
        logger.exception("pickup slots of promotion %s failed", getattr(promo, "pk", None))
        return {"pickup_slot_enabled": True, "pickup_slot_days": []}


def _detail_ctx(request, promo, form) -> dict:
    from apps.core import business_card

    img = promo.primary_image
    og_image = request.build_absolute_uri(img["url"]) if img and img.get("url") else ""
    if promo.discount_style == "mystery":
        # SF-1.4: превью ссылки (og:image) показывало НЕразмытое фото товара-
        # носителя — «секрет» раскрывался в мессенджере до клика.
        og_image = ""
    share_url = _abs_promo_url(request, promo.pk)
    # §11 PAngV (M1 Boutique): у зачёркнутой Sale-цены — низшая цена товара за
    # 30 дней (PriceLog). Нет привязанного товара/данных → None, строка молчит.
    # SF-7: тот же расчёт, что и цена сравнения (окно до СТАРТА акции + прошлые акции).
    lowest_30d = promo.lowest_30d_display
    # DL-16.3 (AD1): цель акции — карточкой «Gilt für» (mystery — нет: раскрыла бы товар).
    target_card = None
    if promo.target_kind and promo.discount_style != "mystery":
        try:
            from apps.core.sellable import sellable_for

            se = sellable_for(promo.target_kind, promo.target)
            target_card = {
                "kind": promo.target_kind,
                "name": se.name,
                "url": se.detail_url,
                "image_url": se.image_url,
            }
        except Exception:  # noqa: BLE001 — витрина не падает из-за адаптера
            target_card = None
    elif promo.scope_kind and promo.discount_style != "mystery":
        # KA-12 PR-1: акция на категорию/весь магазин — карточка ведёт к товарам.
        if promo.scope_kind == "category" and promo.category and promo.category.slug:
            target_card = {
                "kind": "category",
                "name": promo.category.get_i18n("name"),
                "url": reverse("storefront-category", args=[promo.category.slug]),
                "image_url": promo.category.image_url,
            }
        else:
            target_card = {
                "kind": "shop",
                "name": _("Alle Produkte"),
                "url": reverse("storefront-products"),
                "image_url": "",
            }
    # STU-15a / FB-32 S6f: конфиг тем же путём, что обзор акций (черновик в превью)
    _cfg_raw = _promo_page_config(request) if getattr(request, "tenant", None) else {}
    # FB-33 M6b1a: эффективная страница акции (своя копия — её строки и разделы)
    own_page = detail_parts.object_page(request, _cfg_raw, "promo", promo)
    _cfg_raw = detail_parts.request_page_config(request, _cfg_raw, own_page)
    # DL-16.3 (AD3): «Weitere Aktionen» — та же группа, иначе другие активные.
    # FB-32 S6f: скрыт строкой «Seitenaufbau» — без запросов
    show_related = (_cfg_raw or {}).get("promo_show_related") is not False
    # FB-33 M2g: «Teilen» и визитка скрываются на месте (флаги `promo_show_*`)
    promo_hidden = {
        key
        for key, flag in detail_parts.VISIBILITY_KEYS["promo"].items()
        if (_cfg_raw or {}).get(flag) is False
    }
    others = (
        Promotion.objects.filter(Promotion.on_sale_q()).exclude(pk=promo.pk).order_by("-created_at")
    )
    related = []
    if show_related:
        related = list(others.filter(group=promo.group)[:8]) if promo.group else []
        if len(related) < 2:
            related = list(others[:8])
    from apps.orders import delivery_choice, preorder

    # STU-15a: ШАБЛОН страницы этой акции — своё поле акции побеждает дефолт сайта.
    # Конфиг берём тем же путём, что обзор акций (_promo_page_config), чтобы выбор
    # в Studio был виден на канве ДО «Опубликовать» (?preview=1 → черновик). Читаем
    # СЫРОЙ site_defaults (без normalize — лишняя работа на каждый показ детали):
    # значение всё равно клампится реестром внутри резолвера.
    # `getattr` — как у соседних строк контекста: деталь акции рендерят и вьюхи,
    # собранные RequestFactory (замки), где тенанта на запросе нет.
    _sd = (_cfg_raw or {}).get("site_defaults")
    detail_style = _detail_style(
        _cfg_raw,
        promo,
        (_sd or {}).get("promo_detail_style", "") if isinstance(_sd, dict) else "",
        own_page,
    )

    # T-8.2: что делает кнопка акции (заказ / отложить / заявка / только показать).
    from . import response as promo_response

    tenant = getattr(request, "tenant", None)
    resp = promo_response.response_for(promo, tenant)

    from apps.core import attribution

    return {
        # В5 V5-5: канал/карточка каталога — скрытыми полями форм (страница не кэшируется)
        "attr": attribution.context(request),
        "promotion": promo,
        "own_page": own_page,
        "promo_response": resp,
        "promo_detail_style": detail_style,
        "form": form,
        "waitlist_form": WaitlistForm(),
        # SH-24: данные выбора «Abholung | Lieferung» для общего партиала.
        **delivery_choice.context(
            getattr(request, "tenant", None),
            parcel=_promo_parcel(promo),
            ready=preorder.ready_day(preorder.promo_products(promo)),
        ),
        **_pickup_ctx(request, promo),
        # SH-23d: пикер способа оплаты и блок «Privat/Firma».
        **_pm_picker(getattr(request, "tenant", None)),
        "share_url": share_url,
        "qr_url": reverse("storefront-promotion-qr", args=[promo.pk]),
        "og_image": og_image,
        "ld_offer": offer_ld(promo, url=share_url, image_url=og_image),
        "lowest_30d": lowest_30d,
        "target_card": target_card,
        # DL-16.3 AD2; T-8.2: условия резерва — и при отклике «отложить».
        "conditions": rules_text.conditions_for(promo, reserve=resp == promo_response.RESERVE),
        "related_promos": _attach_lowest_30d(related),
        # Фидбэк 2026-09-03: ссылка «Alle anzeigen» у ленты — только когда на
        # /aktionen/ есть что-то сверх показанного (лента режется на 8).
        "related_more": show_related and others.count() > len(related),
        # FB-32 S6f: свои блоки над «Angebot» и между ним и «Weitere Aktionen»
        "promo_slots": detail_parts.promo_slots(_cfg_raw),
        # T-8.1b: «So finden Sie uns» — адрес/Route/часы/телефон/WhatsApp.
        # FB-33 M2g: скрыта строкой «Seitenaufbau» — без карточки; при «Nur zeigen» видна
        # всегда (единственный путь к бизнесу, решение владельца)
        "business_card": business_card.card_context(
            getattr(request, "tenant", None), subject=promo.title_text
        )
        if "card" not in promo_hidden or resp == promo_response.SHOW
        else None,
        "promo_hide_share": "share" in promo_hidden,  # нет ключа — показан (прочие вьюхи)
    }


def _channel(request) -> str:
    """Канал посадки (?ch=, скрытое поле, Referer этого сайта, сессия корзины).

    В5 V5-5: раньше `_capture_channel` клал канал в сессию ПРИ ПОСАДКЕ — это создавало
    сессию и cookie каждому пришедшему по ссылке (TTDSG §25). Теперь — без записи."""
    from apps.core import attribution

    return attribution.resolve(request).channel


def _attach_lowest_30d(promos) -> list:
    """SF-3 (§11 PAngV): низшая цена 30 дней — и на КАРТОЧКАХ со скидкой.

    Батч по товарам-носителям (bulk, без N+1); вешает `p.lowest_30d` только
    там, где карточка реально анонсирует снижение (has_discount + товар).
    Материализует queryset — карточные поверхности не пагинируются."""
    from . import reference_price

    promos = reference_price.attach(list(promos))
    for p in promos:
        p.lowest_30d = p.lowest_30d_display
    return promos


def _home_category_view(categories, style, row=None) -> dict:
    """FB-32 S5b: данные вида «Regale» / «Index» / «Wegweiser» секции «Kategorien» главной
    (общий построитель с каталогом и блоком «Liste»); {} — прежняя сетка."""
    from apps.core import list_blocks

    if not categories or style not in _cat_views.STYLES:
        return {}  # прежняя сетка: строку не разбираем (у неё может не быть ключа)
    sub = bool(list_blocks.section_data(row or {"key": "categories"}).get("category"))
    return _cat_views.for_style(categories, style, path_mode=sub)


# Same-origin framing разрешён: кабинет владельца (тот же субдомен-origin)
# показывает витрину в iframe (live-preview конструктора + страница Preview).
# Прод ставит X-Frame-Options: DENY глобально — это бы блокировало iframe.
@xframe_options_sameorigin
@cache_storefront_page
def storefront_home(request):
    # Конструктор витрины v1 (Track C2): главная собирается из секций конфига.
    from apps.tenants import siteconfig

    # V1 live-preview: при ?preview=1 и черновике в сессии (из конструктора
    # главной) рендерим несохранённое состояние. Только для вошедшего владельца
    # (черновик в его сессии); standalone-редирект в превью пропускаем.
    preview = request.GET.get("preview") == "1"
    raw = page_settings.raw_config(request)
    site = siteconfig.normalize(raw)
    # S4: standalone-режим — корень `/` ведёт на лендинг выбранного архетипа
    # (если он активен и имеет публичную страницу), иначе обычная главная.
    root = site.get("storefront_root", "home")
    if root and root != "home" and not preview:
        from apps.core import modules

        spec = modules.get_module(root)
        if spec and spec.storefront_landing and modules.is_module_active(request.tenant, root):
            try:
                return redirect(reverse(spec.storefront_landing))
            except NoReverseMatch:
                pass
    # H2 (мультиархетип-дефолт главной): если владелец НЕ настраивал композицию (в сыром
    # конфиге нет "sections"), включаем «главный» блок КАЖДОГО активного архетипа в его
    # естественной позиции (магазин+ретриты+услуги → products+events+services …). Рендер
    # гейтится модулем+данными → пустых секций не появится. Если "sections" заданы — НЕ
    # трогаем (не переписываем интент владельца). Обобщает прежний M20U-2 (одна primary →
    # все): products/promotions включены по умолчанию (enable идемпотентен), events/
    # stay_rooms/services — добавляются для активных архетипов.
    if not (isinstance(raw, dict) and raw.get("sections")):
        from apps.core import archetypes

        want = {a["key"] for a in archetypes.aggregate_primary_sections(request.tenant)}
        for s in site["sections"]:
            if s["key"] in want:
                s["enabled"] = True
    # Двуязычная витрина (i18n): свернуть тексты site_config к текущей локали —
    # EN-оверлей поверх базовых DE-значений. Платформенный механизм; переводы
    # сидятся демо-китом. DE/без оверлея → базовые значения (без изменений).
    from django.utils.translation import get_language

    site = siteconfig.localize(site, get_language())
    # DL-3: stateless-превью сборки (?preview=1&bundle=) — кожу даёт context-
    # processor, но КОМПОЗИЦИЮ главной (стили/включение секций, hero_style)
    # рендерит эта вьюха из СВОЕГО site — без оверлея здесь превью сборки
    # показывало бы сохранённую раскладку. Read-only, на копии рядов.
    # DL-8e: тот же ключ приходит и из демо-сессии («Design testen» на витрине).
    from apps.core.demo_switch import overlay_bundle_key

    _ov_bundle = overlay_bundle_key(request)
    if _ov_bundle:
        from apps.tenants import sitetemplates

        site = sitetemplates.apply_preview_bundle(site, _ov_bundle)
    # T-8.1: «Nur Aktionen» — секции каталога/наборов на главной не рендерим (копия
    # рядов: конфиг владельца не трогаем, выключение обратимо снятием профиля).
    from apps.core import storefront_profile

    if storefront_profile.is_aktionen(request.tenant):
        site = {
            **site,
            "sections": [
                {**s, "enabled": False}
                if s.get("key") in storefront_profile.HIDDEN_HOME_SECTIONS
                else s
                for s in site["sections"]
            ],
        }
    sections = [s["key"] for s in site["sections"] if s["enabled"]]
    # D.2: полные записи включённых секций (фикс + C-блоки с данными) для рендера
    # через {% render_block %}; `sections` (ключи) остаётся для гейтинга запросов.
    # UC6-3a: последовательные узкие C-блоки → ряды (md:flex в home.html).
    section_blocks = siteconfig.group_block_rows([s for s in site["sections"] if s["enabled"]])

    # LB-4 (план docs/lb4-home-lists-archetypes-plan-2026-10-04.md §4): списочные
    # секции главной — блоки «Liste» с закреплённым источником. Выборку каждой делает
    # фетчер блока (`list_blocks.resolve_section`): фильтр/сортировка/форма карточки
    # строки, «View all» с тем же фильтром. Разметка — прежние шаблоны секций.
    from apps.core import list_blocks, modules

    builtin = {
        s["key"]: s
        for s in site["sections"]
        if s.get("enabled") and s.get("key") in siteconfig.BUILTIN_LIST_SOURCES
    }
    # Модуль-гейт прежний: секция чужого архетипа на витрине не появляется.
    gates = {
        "stay_rooms": "stays",
        "services": "booking",
        "events": "events",
        "tours": "events",
        "blog": "blog",
    }
    lists = {}
    for key, row in builtin.items():
        module = gates.get(key)
        if module and not modules.is_module_active(request.tenant, module):
            continue
        lists[key] = list_blocks.resolve_section(site, row)

    def _items(key):
        return lists[key]["items"] if key in lists else []

    promos = _items("promotions")
    # DL-3 (стиль spotlight секции акций): чипы «Endet bald» над гридом — акции,
    # заканчивающиеся в ближайшие 3 дня (как полоса /aktionen/, SF-2). DL-13 C4:
    # полоса — из ПОЛНОЙ выборки (того же фильтра строки), срез лимита её не режет.
    promo_ending_soon = []
    if promos:
        promo_ending_soon = list_blocks.promotions_ending_soon(lists["promotions"]["data"])
    # SF-4b: промо-цены на карточках — внутри фетчера (как в каталоге и корзине).
    products_preview = _items("products")
    # FB-29.8b: пустой магазин в предпросмотре дизайна — товары-примеры (в памяти).
    products_are_samples = False
    if "products" in lists and not products_preview:
        products_preview = design_samples.for_empty_shop(request)
        products_are_samples = bool(products_preview)
    categories = _items("categories")
    # FB-32 S5b: виды каталога у секции «Kategorien» — тот же построитель, что у каталога;
    # данные только при выбранном виде, пусто — прежняя сетка
    _cat_row = builtin.get("categories") or {}
    home_cat_view = _home_category_view(categories, _cat_row.get("style"), _cat_row)
    # S2: сетка тизеров активных архетипов («Наши разделы»).
    archetype_teasers = []
    if "archetypes" in sections:
        from apps.tenants import storefront

        archetype_teasers = storefront.archetype_teasers(request.tenant)
    stay_rooms = _items("stay_rooms")
    events_preview = _items("events")
    # FB-29: пустые секции услуг, номеров и событий в предпросмотре дизайна — примеры
    sample_sections = set()

    def _or_samples(key, items):
        if key in lists and not items:
            items = design_samples.for_empty_section(request, key)
            if items:
                sample_sections.add(key)
        return items

    # FB-30.10: содержательные секции, баннер и акции — тоже примерами (только пустые)
    site, sample_content = design_samples.site_with_samples(site, request)
    sample_sections |= sample_content
    sample_promotions = []
    if "promotions" in lists and not promos and design_samples.wanted_owner(request):
        sample_promotions = design_samples.promotions()
        sample_sections.add("promotions")
    stay_rooms = _or_samples("stay_rooms", stay_rooms)
    events_preview = _or_samples("events", events_preview)
    tours_preview = _items("tours")
    blog_preview = _items("blog")
    services_preview = _or_samples("services", _items("services"))
    # A9/A7: у ремесла/автосервиса (активен модуль jobs — Angebot/Kostenvoranschlag)
    # услуги с ценой подаём как Festpreis — сигнал доверия (прозрачные фикс-цены).
    services_festpreis = modules.is_module_active(request.tenant, "jobs")
    # M20U-5: «главный товар» архетипа — для CTA hero-баннера (ведёт на лендинг
    # primary item: магазин → товары, ретрит → события, отель → номера…).
    from apps.core import archetypes

    primary_item = archetypes.primary_item(request.tenant)
    # MT-F3: вторая кнопка первого экрана («Menu» → каталог) показывается только
    # при наполненном каталоге — иначе она вела на пустую страницу. Модель
    # импортируем здесь: выше она есть лишь внутри ветки секции products.
    from apps.catalog.models import Product as _Product

    has_products = bool(products_preview) or _Product.objects.filter(is_active=True).exists()
    from apps.booking import breakfast_page, corner_page
    from apps.catalog import backplan_page, theke_page, vitrine_page
    from apps.events.listing import next_event

    response = render(
        request,
        "storefront/home.html",
        {
            # FB-34.31: «Backplan» — неделя хлебов сеткой
            **backplan_page.home(request, site, products_preview),
            # FB-34.41: «Tortenvitrine» — повод, день и лента «Gäste»
            **vitrine_page.home(request, site, products_preview),
            # FB-34.46.2: «Frühstückstisch» — «Wie viele?», тарелки и общее
            **breakfast_page.home(request, site),
            # FB-34.47.4: «Wohnzimmer» — зоны, уголки, набор, ближайший вечер
            **corner_page.home(request, site, evening=next_event),
            # FB-34.22: дизайн «Theke» — день и час, строки с пакетом; чужому дизайну — пусто
            **theke_page.home(request, site, [] if products_are_samples else products_preview),
            "products_are_samples": products_are_samples,
            "sample_sections": sample_sections,
            "sample_promotions": sample_promotions,
            # секции, которые обёртка помечает примером (свои пометки у услуг и т. п.)
            "sample_wrapped": sample_content | ({"promotions"} if sample_promotions else set()),
            "sections": sections,
            "section_blocks": section_blocks,
            "site": site,
            "promotions": promos,
            "promo_ending_soon": promo_ending_soon,  # DL-3: чипы spotlight-стиля
            "products_preview": products_preview,
            "categories": categories,
            "home_cat_view": home_cat_view,
            "category_tile_aspect": siteconfig.CATEGORY_TILE_ASPECTS.get(
                siteconfig.section_style(site, "categories"), "aspect-[4/3]"
            ),
            "archetype_teasers": archetype_teasers,
            "stay_rooms": stay_rooms,
            "events_preview": events_preview,
            "tours_preview": tours_preview,
            "has_products": has_products,
            "blog_preview": blog_preview,  # HF-1: секция новостей
            "services_preview": services_preview,
            "services_festpreis": services_festpreis,
            "primary_item": primary_item,
        },
    )
    if design_samples.wanted(request):
        # FB-30.10 (ревью): предпросмотр дизайна не индексируется и не кэшируется
        response["X-Robots-Tag"] = "noindex, nofollow"
        response["Cache-Control"] = "private, no-store"
    return response


#: Сколько акций должно быть в группе, чтобы она получила СВОЮ секцию с
#: заголовком. Сетка страницы — 3 колонки, поэтому группа из одной карточки
#: оставляет две трети строки пустыми (фидбэк владельца 2026-08-07).
def _detail_style(cfg, promo, site_default: str, own_page=None) -> str:
    """FB-31 P3: вид строки «Angebot» детали акции — правило `promo_parts.detail_parts`.
    FB-33 M6b1a: свой хост и свой код шаблона — только у не тронутой акции (`own_page`)."""
    from apps.core import page_parts as pp

    from . import promo_parts

    parts = promo_parts.promo_detail_parts(cfg, promo, site_default, own_page)
    return pp.legacy_code(promo_parts.PROMO_DETAIL, parts)


MIN_GROUP_SECTION = 2


def _promo_output_ctx(cfg, promo_layout):
    """LAY-7c: контекст вывода списка акций — раскладка + режим «сетка/лента».

    До этого «лентой» управляли ДВА независимых переключателя: ось вывода
    (`promo_index_layout.scroll`) и отдельный `promo_layout` (DL-16.2 A3), и оба
    висели в панели Студии на одной странице. Решение владельца 2026-09-10 —
    оставить ось. Ключ `promo_layout` продолжаем ЧИТАТЬ (его пишут конфиги живых
    сайтов, демо-киты и композиция «Regale»), но он лишь включает тот же `scroll`,
    поэтому дальше существует один путь рендера и один источник чисел.
    """
    from apps.tenants import siteconfig  # локальный импорт: круговая зависимость

    ctx = siteconfig.page_layout_ctx(cfg, "promo_index_layout", "promo_index")
    layout = siteconfig.apply_legacy_promo_slider(ctx.get("promo_index_layout"), promo_layout)
    if layout is not ctx.get("promo_index_layout"):
        ctx["promo_index_layout"] = layout
        ctx["promo_index_grid"] = siteconfig.grid_class_string(layout)
    ctx["promo_output_mode"] = siteconfig.output_mode(layout)
    return ctx


def _type_output(cfg, key: str, page_ctx: dict) -> dict:
    """PT-2/PT-3: оси вывода ОДНОГО типа акции: своя раскладка и форма карточки
    побеждают общие настройки страницы, отсутствие ключа = как было.

    До волны PT сетка была ОДНА на обзор и на все страницы типов
    (`promo_index_layout`), поэтому «своя раскладка у типа» была невозможна по
    построению. Теперь тип может нести собственную раскладку (включая
    сетка/лента), а форма карточки типа встаёт слоем между акцией и сайтом:
    приоритет «своё у акции → тип → сайт» — тот же, что у товара с категорией
    (`card_forms.card_form`).
    """
    from apps.tenants import siteconfig

    settings = promo_types.settings_for(cfg.get("promo_groups"), key)
    # Форма карточки резолвится ЗДЕСЬ, а не в шаблоне: `{{ block.super }}` гасит
    # VariableDoesNotExist родительского блока в пустую строку, поэтому ссылка на
    # переменную context-processor'а внутри фильтра (`|default:storefront_promo_card`)
    # молча стирала бы ВЕСЬ контент страницы вместо понятной ошибки.
    card = settings.get("card") or (cfg.get("site_defaults") or {}).get("promo_card", "")
    # FB-33 ст.23 23w (ревью MEDIUM-2): «Standard» типа — базовая форма, мимо Design
    from apps.core import card_forms

    card = card_forms.resolve(card)
    layout = settings.get("layout")
    if layout:
        layout = siteconfig.normalize_layout(
            layout, siteconfig.PAGE_LAYOUT_DEFAULTS["promo_index_layout"]
        )
        return {
            "layout": layout,
            "grid": siteconfig.grid_class_string(layout),
            "mode": siteconfig.output_mode(layout),
            "card": card,
        }
    return {
        "layout": page_ctx.get("promo_index_layout"),
        "grid": page_ctx.get("promo_index_grid"),
        "mode": page_ctx.get("promo_output_mode", "grid"),
        "card": card,
    }


def _promo_page_config(request) -> dict:
    """DL-17.3: конфиг страницы акций — с учётом ЧЕРНОВИКА билдера при ?preview=1.
    Без этого правка «Aktionsseite: Aufbau/Gruppierung» в Studio не была видна на
    канве до «Опубликовать», хотя остальные витринные вьюхи черновик читают."""
    return page_settings.raw_config(request)


def _upcoming_buckets(promos, now):
    """DL-17.4 (A1 «Vorschau»): будущие акции — по НАЧАЛУ: «Ab dieser Woche» ·
    «Ab nächster Woche» · «Später». Prospekt-привычка DACH: покупатель видит,
    что будет дёшево со следующего понедельника, и планирует поход.

    Порог MIN_GROUP_SECTION тут не действует — одна будущая акция тоже новость.
    FB-33 21d2 (ревью плана №10): дальний бакет — «Später» («Demnächst» — имя самой полосы);
    конец дня и недели — по Europe/Berlin, а не по поясу переданного времени."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    now = now.astimezone(ZoneInfo("Europe/Berlin"))
    end_today = now.replace(hour=23, minute=59, second=59, microsecond=999999)
    end_week = end_today + timedelta(days=6 - now.weekday())
    end_next = end_week + timedelta(days=7)
    buckets = {"start_woche": [], "start_naechste": [], "start_spaeter": []}
    for promo in promos:
        if promo.starts_at is None or promo.starts_at <= end_week:
            buckets["start_woche"].append(promo)
        elif promo.starts_at <= end_next:
            buckets["start_naechste"].append(promo)
        else:
            buckets["start_spaeter"].append(promo)
    labels = {
        "start_woche": _("Ab dieser Woche"),
        "start_naechste": _("Ab nächster Woche"),
        "start_spaeter": _("Später"),
    }
    return [(key, labels[key], items) for key, items in buckets.items() if items]


def _group_more_url(key: str) -> str:
    """DL-16.2 (A3): ссылка «Alle anzeigen →» секции — тот же URL, что чип группы."""
    if not key:
        return ""
    from urllib.parse import urlencode

    return "?" + urlencode({"gruppe": key})


#: STU-18f: номер страницы обзора акций. Отдельным именем, а не `page`: `?page=`
#: занят редактором Студии (`?page=/aktionen/` открывает канву на этой странице).
PAGE_PARAM = "seite"


def _page_number(request) -> int:
    try:
        return max(1, int(request.GET.get(PAGE_PARAM) or 1))
    except (TypeError, ValueError):  # мусор в адресе — первая страница, не 500
        return 1


def _page_carry(request) -> str:
    """GET страницы БЕЗ номера — им ссылки «вперёд/назад» несут фасеты и сорт."""
    params = request.GET.copy()
    params.pop(PAGE_PARAM, None)
    encoded = params.urlencode()
    return f"{encoded}&" if encoded else ""


def _jump_chips(request, cfg, plan, strips, grouped, rest_count, strips_after):
    """LB-3 (план §12.5): чипы Sprungleiste — разделы страницы в порядке показа.

    Блоки над основным списком → полосы над ним («Empfohlen», «Ending soon», «Demnächst») в
    порядке строк страницы (21d2, Л19) → секции остатка (или весь остаток одним чипом, если
    секций нет) → полосы под списком (строки после ★) → блоки под списком. Блок, которому нечего показать, на странице не рисуется — и
    чипа у него нет. Счётчик — сколько карточек увидит посетитель, перейдя к разделу.
    """
    from apps.core import list_blocks

    chips = []

    def _blocks(rows):
        for block in rows:
            if not block.get("id"):
                continue
            lb = list_blocks.resolve_for(request, cfg, block["data"])
            if lb["items"]:
                chips.append(
                    {"anchor": f"lb-{block['id']}", "label": lb["label"], "count": len(lb["items"])}
                )

    def _strips(rows):
        for strip in rows:
            kind, items = strip["kind"], strip["items"]
            if kind == "featured":
                chips.append(
                    {"anchor": "aktionen-empfohlen", "label": _("Empfohlen"), "count": len(items)}
                )
            elif kind == "ending":
                chips.append(
                    {"anchor": "aktionen-bald", "label": _("Ending soon"), "count": len(items)}
                )
            else:
                chips.append(
                    {
                        "anchor": "aktionen-vorschau",
                        "label": _("Demnächst"),
                        "count": sum(len(group) for _key, _label, group in items),
                    }
                )

    _blocks(plan["above"])
    _strips(strips)
    if grouped:
        for i, (_key, label, items, _more, _out) in enumerate(grouped, start=1):
            chips.append(
                {"anchor": f"aktionen-{i}", "label": label or _("More offers"), "count": len(items)}
            )
    elif rest_count:
        chips.append({"anchor": "aktionen-rest", "label": _("More offers"), "count": rest_count})
    _strips(strips_after)
    _blocks(plan["below"])
    return chips


def promotion_list(request):
    """Публичный список акций /aktionen/ (S6 → SF-2: рельсы U-B).

    Дефолт без фильтров — Prospekt-секции по группам (фидбэк владельца
    2026-07-29/08-07, MIN_GROUP_SECTION); любой активный фильтр/поиск/
    сортировка → плоская сетка (прежнее поведение ?gruppe=). Системные
    фильтры (Endet heute/Diese Woche, −N %+, Reservierbar), ?q= и сорт —
    PromoFacets (SF-2), состояние живёт в URL (чипы = обычные ссылки)."""

    from django.utils import timezone
    from django.utils.translation import get_language

    from apps.core import facets as facets_registry
    from apps.core import list_blocks, modules
    from apps.tenants import siteconfig

    from .facets import DISCOUNT_PRESETS

    if not modules.is_module_active(request.tenant, "promotions"):
        raise Http404
    provider = facets_registry.provider_for("promotion")
    base = (
        Promotion.objects.filter(Promotion.on_sale_q())
        .select_related("product")
        .order_by("-created_at")
    )
    q = (request.GET.get("q") or "").strip()
    sort = request.GET.get("sort") or ""
    sel = provider.selected(request.GET)
    # DL-16.2 (A4): посетительский вид «Liste» — плоская таблица для сравнения; ключ
    # `ansicht` как у каталога (серверная ссылка, KAT-5 меняет без перезагрузки).
    list_view = (request.GET.get("ansicht") or "") == "liste"
    _base_qs = request.GET.copy()
    _base_qs.pop("ansicht", None)
    # STU-18f: смена вида («Karten» ↔ «Liste») тоже возвращает на первую страницу —
    # у видов разное число элементов на странице, и третья могла бы быть пустой.
    _base_qs.pop(PAGE_PARAM, None)
    ansicht_base_qs = _base_qs.urlencode()
    # DL-16.2 (A3): раскладка групп — сетка или ленты-слайдеры (Studio-панель)
    # DL-17.3: конфиг страницы с учётом черновика билдера (?preview=1) — один раз
    # на запрос: из него берутся и раскладка групп (A3), и шаблон страницы группы (DL-20).
    page_cfg = _promo_page_config(request)
    # FB-33 M6b1b (§6.1, §6.4): страница группы — её эффективная страница до первого чтения
    # конфига (`promo_index_layout` и строки копии); «+1» — строка `PromoGroupPage` по ключу
    own_page = None
    if _group_key_readable(sel["gruppe"]):  # длинный или с управляющими — без запроса
        own_page = detail_parts.object_page(request, page_cfg, "promo_group", sel["gruppe"])
        page_cfg = detail_parts.request_page_config(request, page_cfg, own_page)
    cfg = siteconfig.normalize(page_cfg)
    promo_layout = siteconfig.normalize_promo_layout(page_cfg.get("promo_layout"))
    # DL-21.2: шаблон ОБЗОРА (только без выбранной группы — у группы свой, DL-20).
    # «Preisliste» делает таблицу видом владельца; явный ?ansicht=karten сильнее.
    # FB-31 P3: шаблон — готовый набор осей блоков; строки схемы `/aktionen/` сильнее кода.
    # Ветки ниже читают оси; код (`data-promo-page`, CSS «Navigator») — ближайший к ним.
    from apps.core import page_parts as _pp

    from . import promo_parts as _promo_parts

    if sel["gruppe"]:
        pparts = _promo_parts.PROMOS.standard
    else:
        pparts = _pp.effective(
            _promo_parts.PROMOS,
            cfg,
            "promos",
            code=group_styles.promo_page_style(read_old(cfg.get("promo_page_style"))),
        )
    page_style = _pp.legacy_code(_promo_parts.PROMOS, pparts)
    flat_overview = pparts.grouping == _promo_parts.FLAT
    if pparts.view == "preisliste" and (request.GET.get("ansicht") or "") != "karten":
        list_view = True
    # поиск ДО apply: фильтр «−N %+» материализует список (см. PromoFacets)
    promotions = _attach_lowest_30d(
        provider.sort(provider.apply(provider.search(base, q), request.GET), sort)
    )

    # Ключ группы — плоское значение (по нему фильтр `?gruppe=`), метка — с
    # оверлеем локали. Карту строим по НЕотфильтрованной выдаче, иначе при
    # выбранной группе остальные чипы остались бы без перевода.
    group_labels = {
        g: resolve_overlay(g, ov) for g, ov in base.values_list("group", "group_i18n") if g
    }
    own_groups = sorted(group_labels)
    # PT-1: встроенные типы (Mystery / Überraschungstüte / Vorbestellung / Countdown /
    # Dauerangebot) — та же ось и тот же параметр `?gruppe=`, что у своих рубрик.
    # Предлагаем только те, у которых реально есть акции (правило STU-9: не обещать
    # пустую страницу). Секции по ним НЕ строим: встроенный тип пересекается с
    # рубрикой (mystery-акция лежит и в «Wochenangebote»), и вторая секция была бы
    # дублем тех же карточек — вход к ним даёт чип и своя страница.
    builtin_types = promo_types.live_builtin_keys(base)
    for _key in builtin_types:
        group_labels[_key] = str(promo_types.builtin_label(_key))
    groups = own_groups + builtin_types
    selected = sel["gruppe"]
    has_filters = bool(
        selected or sel["endet"] or sel["rabatt"] or sel["reservierbar"] or sel["ziel"] or q or sort
    )
    # LB-3 (план §12): режим блоков — обзор без фильтров, на странице есть включённый
    # блок «Liste» с акциями. Конфиг блоков — тот же, что у тега блоков страницы
    # (черновик при ?preview=1, та же локализация): иначе кэш выборки (`resolve_for`)
    # не совпал бы, и каждый блок считался бы дважды — для чипа и для рендера.
    # Локализованная копия конфига строится только в режиме блоков.
    lb_cfg, lb_plan = cfg, None
    if not has_filters and list_blocks.overview_blocks(cfg)["active"]:
        lb_cfg = siteconfig.localize(cfg, get_language())
        lb_plan = list_blocks.overview_blocks(lb_cfg)
    block_mode = lb_plan is not None
    promo_count_all = len(promotions)
    if block_mode and lb_plan["types"]:
        # N-3: основной список в обзоре = остаток. Рубрика со своим блоком из него
        # уходит; новая рубрика без блока появляется в остатке сама.
        promotions = [p for p in promotions if (p.group or "") not in lb_plan["types"]]

    # Фидбэк 2026-07-29: группы акций (Wochenangebote/Räumung/…) — СЕКЦИЯМИ с
    # заголовками, а не только чипами-фильтрами (иначе типы акций не считывались).
    # Порядок — по первому вхождению в выдачу (свежая группа первой); акции без
    # группы — в конец под «More offers». Выбран фильтр или групп нет →
    # прежняя плоская сетка.
    grouped = []
    if not has_filters and own_groups and not flat_overview:
        by_group: dict[str, list] = {}
        order: list[str] = []
        for promo in promotions:
            key = promo.group or ""
            if key not in by_group:
                by_group[key] = []
                order.append(key)
            by_group[key].append(promo)
        order.sort(key=lambda g: g == "")  # безгрупповые в конец
        # Фидбэк 2026-08-07 («страница выглядит незаполненной»): секцию получает
        # только группа, которой хватает на осмысленный блок; остальные — одним
        # блоком в конце. Чипы-фильтры сверху показывают ВСЕ группы.
        sections, rest = [], []
        for key in order:
            items = by_group[key]
            # DL-21.2 «Regale»: лента — у КАЖДОЙ группы, порог секции не действует
            if key and len(items) >= (1 if pparts.groups == "regale" else MIN_GROUP_SECTION):
                sections.append((key, group_labels.get(key, key), items))
            else:
                rest.extend(items)
        if not sections:
            grouped = []  # группировать нечего → плоская сетка (ветка шаблона)
        else:
            grouped = sections + ([("", "", rest)] if rest else [])
    # DL-16.2 (A3): «Alle anzeigen →» у секции = чип этой группы (у «More
    # offers»/länger/dauerhaft ссылки нет); 4-й элемент кортежа читает шаблон.
    if list_view:
        grouped = []  # A4: таблица — плоская, без секций и полосы «Endet bald»
    # Фидбэк 2026-09-03 («зачем кнопка "показать все", если их всего 3 или 4»):
    # ссылка у секции — ТОЛЬКО когда за ней больше, чем показано. Секции строятся
    # по НЕотфильтрованной выдаче, поэтому сегодня группа показана целиком и ссылка
    # гаснет; вход на страницу группы (свой шаблон DL-20) остаётся чипами сверху.
    # Правило читает данные, а не статус-кво: появится обрезка — ссылка вернётся.
    # ⚠️ order_by() снят: у `base` есть сортировка, а values().annotate() тащит её
    # в GROUP BY и ломает агрегат (урок VS-2c).
    _group_totals: dict[str, int] = {}
    if grouped:
        from django.db.models import Count as _Count

        _group_totals = {
            row["group"]: row["n"]
            for row in base.order_by().values("group").annotate(n=_Count("pk"))
        }
    # PT-2/PT-3: 5-й элемент секции — её собственные оси вывода. До волны PT сетка
    # была одна на всю страницу, поэтому «Anti-Food-Waste лентой, Wochenangebote
    # сеткой» было невозможно: у секций не было своего источника раскладки.
    # DL-21.2 «Regale» = группы лентами; решается ДО осей вывода, иначе секции
    # получили бы режим «сетка», а страница — «лента» (два ответа на один вопрос).
    if pparts.groups == "regale":
        promo_layout = "slider"
    _page_out = _promo_output_ctx(cfg, promo_layout)
    grouped = [
        (
            key,
            label,
            items,
            _group_more_url(key) if _group_totals.get(key, len(items)) > len(items) else "",
            _type_output(cfg, key, _page_out),
        )
        for key, label, items in grouped
    ]

    # DL-21.2: композиции обзора поверх секций.
    promo_hero = None
    if pparts.view == "schaufenster" and promotions and not has_filters and not list_view:
        promo_hero = promotions[0]
        # герой не дублируется в секциях/сетке
        promotions = [p for p in promotions if p.pk != promo_hero.pk]
        grouped = [
            (k, lbl, [p for p in items if p.pk != promo_hero.pk], more, out)
            for k, lbl, items, more, out in grouped
        ]
        grouped = [g for g in grouped if g[2]]
    promo_tabs = []
    if pparts.groups == "tabs" and groups:
        promo_tabs = [
            {"label": _("All"), "url": reverse("storefront-aktionen"), "active": True}
        ] + [{"label": group_labels[g], "url": _group_more_url(g), "active": False} for g in groups]
    if pparts.view == "magazin":
        for promo in promotions:
            promo.conditions = rules_text.conditions_for(promo)
    from apps.core import banners as _banners

    promo_head_photo = cfg.get("hero_image") or _banners.first_image(cfg)

    # FB-33 21d2: полосы «Empfohlen» · «Endet bald» · «Demnächst» — строки страницы (порядок и
    # скрытие — `promo_parts.strip_plan`); нет сохранённой строки — как раньше (умолчание
    # `siteconfig.page_rows`). Данные — одна функция `promo_parts.strip_data` (её же зовёт
    # C-блок). Только без фильтров и не в виде «Liste».
    strips_above, strips_below = _promo_parts.strip_sides(siteconfig.page_rows(cfg, "promos"))
    plan_strips = strips_above + strips_below
    show_strips = not has_filters and not list_view
    now = timezone.now()
    featured, ending_soon, upcoming_groups = [], [], []
    if show_strips and "featured" in plan_strips:
        # выбор владельца: подмножества-правила, как у «Endet bald», нет — акцию отметили сами
        # ревью 21d2 M2: герой «Schaufenster» главнее — в «Empfohlen» его не повторяем;
        # ревью БД M1: вычитается в SQL до LIMIT, чтобы полоса добирала 4 карточки
        featured = _promo_parts.strip_data(
            "featured", now, exclude=[promo_hero.pk] if promo_hero else ()
        )
    # ревью 21d2 M2 (решение координатора): одна акция — в одной полосе и не в сетке;
    # «Empfohlen» в приоритете. Дальше «Endet bald» и остаток читают список без неё.
    featured_pks = {p.pk for p in featured}
    # ревью 21d2 LOW-1: из списка вычитается только полоса НАД ним; полоса под списком
    # (после ★) — приложение к нему и ничего не вычитает (SP-15 — выделение на виду)
    above_pks = featured_pks if "featured" in strips_above else set()
    if above_pks:
        promotions_left = [p for p in promotions if p.pk not in above_pks]
    else:
        promotions_left = promotions
    # SF-2: компактная полоса «⏳ Endet bald» над секциями — только на чистом
    # виде и только если есть чем наполнить (пустые секции не показываем).
    # LB-3: «Ending soon» гасит блок «Endet …» без типа — но только когда ему есть
    # что показать. Иначе в день без сегодняшних концов страница теряла бы выделение
    # «скоро закончатся» целиком (у полосы окно шире — 3 дня).
    ending_replaced = block_mode and any(
        list_blocks.resolve_for(request, lb_cfg, b["data"])["items"] for b in lb_plan["ending"]
    )
    if show_strips and "ending" in plan_strips and not ending_replaced:
        # ревью БД M1: «Empfohlen» вычитается в SQL до LIMIT — полоса добирает 4 карточки
        ending_soon = _promo_parts.strip_data("ending", now, exclude=featured_pks)
        # Фидбэк 2026-10-10: полоса НЕ вычитается из списка ниже, поэтому у магазина
        # с 1–4 акциями она повторяла весь список — одна акция выглядела как две.
        # Полоса нужна, только когда под ней есть ЕЩЁ что-то.
        if (
            ending_soon
            and not block_mode
            and {p.pk for p in promotions_left} <= {p.pk for p in ending_soon}
        ):
            ending_soon = []
    # SP-15 (решение владельца 2026-11-03, Л20): полоса — выделение, а не отдельный
    # список. Акция, уже показанная в «Empfohlen»/«Endet bald», не повторяется в общем
    # остатке «Weitere Angebote» (безгрупповая секция). Тематические секции
    # не трогаем — там акция стоит по смыслу своей рубрики.
    if (ending_soon or featured) and grouped:
        _shown = set()
        if "ending" in strips_above:
            _shown |= {p.pk for p in ending_soon}
        if "featured" in strips_above:
            _shown |= featured_pks
        grouped = [
            (k, lbl, [p for p in items if p.pk not in _shown] if not k else items, more, out)
            for k, lbl, items, more, out in grouped
        ]
        grouped = [g for g in grouped if g[2]]
    # ревью 21d2 M2: плоская сетка (магазин без рубрик, «ohne») — без акций «Empfohlen»
    # (безгрупповой остаток вычтен выше); они же вернутся в счёт `promo_total`
    featured_in_grid = 0
    if above_pks and not grouped:
        featured_in_grid = len(promotions) - len(promotions_left)
        promotions = promotions_left
    # DL-17.4 (A1): «Vorschau» — акции в статусе `scheduled` с будущим стартом.
    # Отдельным запросом (не в `base`): активные и будущие нельзя мешать в одной
    # выдаче — у будущих нет ни countdown, ни покупки, а фасеты «Endet …» им чужие.
    # LB-3: «Vorschau» заменяет блок «Demnächst» без типа (та же выборка).
    if show_strips and "upcoming" in plan_strips and not (block_mode and lb_plan["upcoming"]):
        upcoming_groups = _promo_parts.strip_data("upcoming", now)
    # DL-23 (фидбэк «разделим блоками и сделаем их рядом»): бакетов ≥ 2 и в каждом ≤ 2
    # карточек → блоки колонками в одном ряду (иначе три почти пустых ряда по карточке).
    upcoming_columns = _promo_parts.upcoming_columns(upcoming_groups)
    by_kind = {"featured": featured, "ending": ending_soon, "upcoming": upcoming_groups}
    # ревью 21d2 H1/M4: строки полос до ★ — над списком, после ★ — под ним
    strips = [{"kind": k, "items": by_kind[k]} for k in strips_above if by_kind[k]]
    strips_after = [{"kind": k, "items": by_kind[k]} for k in strips_below if by_kind[k]]

    def _chip(label, param, value):
        """Чип-ссылка: тумблер своего параметра с carry остальных (состояние в URL)."""
        params = request.GET.copy()
        # STU-18f: смена фасета возвращает на первую страницу — иначе посетитель,
        # применивший фильтр на 3-й, попал бы в пустоту.
        params.pop(PAGE_PARAM, None)
        active = params.get(param) == str(value)
        if active:
            params.pop(param, None)
        else:
            params[param] = value
        encoded = params.urlencode()
        return {
            "label": label,
            "active": active,
            "url": f"{request.path}?{encoded}" if encoded else request.path,
        }

    # O-9: системный чип не предлагается, если по нему нечего показать. Фильтр,
    # уводящий на пустую страницу, читается как «в магазине пусто», хотя это лишь
    # нерелевантный срез (то же правило, что у `sale` каталога). Гейт
    # спрашивает САМ провайдер — дублировать условия фильтра нельзя, иначе они
    # разойдутся; срез берём с учётом ?q=, но без других чипов, чтобы предложение
    # не схлопывалось от собственного выбора посетителя.
    chip_base = provider.search(base, q)

    def _chip_if(label, param, value):
        chip = _chip(label, param, value)
        # активный остаётся всегда — иначе снять его можно только правкой адреса
        if chip["active"] or provider.apply(chip_base, {param: str(value)})[:1]:
            return chip
        return None

    def _target_chips():
        """LB-4d «Gilt für»: чип цели — только АКТИВНЫЙ. Фильтр приходит из «Alle N →»
        блока «Angebote für Zimmer», и снять его посетитель должен в один клик. Сами
        цели в ряд не выводим: страницу акций собирает владелец рубриками, и у отеля
        «Zimmer-Angebote» рядом с «Angebote für Zimmer» читались бы дублем (стенд
        LB-4d-1). Подпись — фраза цели целиком (у голой подписи источника в ru был бы
        не тот падеж и число)."""
        from apps.core import list_blocks

        if not sel["ziel"]:
            return []
        return [_chip(list_blocks.target_label(sel["ziel"]), "ziel", sel["ziel"])]

    system_chips = [
        chip
        for chip in (
            _chip_if(_("Ends today"), "endet", "heute"),
            _chip_if(_("This week"), "endet", "woche"),
            *[_chip_if(f"−{n} %+", "rabatt", n) for n in DISCOUNT_PRESETS],
            # PT-1: чип «Reservierbar» снят — он стал ТИПОМ `sys:reservation` и живёт
            # в общем ряду типов, где у него есть ещё и свой шаблон, раскладка и
            # форма карточки. Два контрола на один смысл — ровно то, что волна LAY
            # из панели вычищала (прецедент LAY-7c). Параметр `?reservierbar=1`
            # продолжает работать: старые ссылки и замки фильтра целы.
            *_target_chips(),
        )
        if chip
    ]
    # DL-20: страница ГРУППЫ акций. До этой волны её фактически не было — фильтр
    # `?gruppe=` отдавал плоскую сетку под общим заголовком, и посетитель, пришедший
    # по ссылке из меню, не видел даже названия открытой группы. Теперь у группы есть
    # заголовок (всегда) и шаблон страницы: свой у группы → дефолт сайта → Standard.
    group_label, group_style, group_ends_at, group_valid_until = "", "", None, None
    group_head_style = ""
    _selected_out: dict = {}
    if selected:
        _out = _type_output(cfg, selected, _page_out)
        _selected_out = {
            "promo_index_layout": _out["layout"],
            "promo_index_grid": _out["grid"],
            "promo_output_mode": _out["mode"],
            # `card` уже включает дефолт сайта, поэтому кладём безусловно:
            # пусто = ровно то, что положил бы context-processor.
            "storefront_promo_card": _out["card"],
        }
        group_label = group_labels.get(selected, selected)
        # FB-31 P3: шапка группы и вид её списка — отдельные оси; R6: строки «Alle
        # Angebotsgruppen» и своя схема группы (правило — `promo_parts.group_parts`)
        gparts = _promo_parts.group_parts(cfg, selected, own_page)
        group_style = _pp.legacy_code(_promo_parts.PROMO_GROUP, gparts)
        group_head_style = gparts.head
        ends = [p.ends_at for p in promotions if p.ends_at]
        group_ends_at = min(ends) if ends else None
        group_valid_until = max(ends) if ends else None
        if group_head_style == "countdown" and not sort:
            # «Countdown» — про срочность: первыми истекающие. Явный выбор сорта
            # посетителем сильнее (иначе его переключатель молча не работал бы).
            promotions = sorted(
                promotions, key=lambda p: (p.ends_at is None, p.ends_at or timezone.now())
            )
        if gparts.view == "magazin":
            # DL-16.3: условия акции человеческим языком — на карточке, а не только
            # на детальной (для группы услуг «Mo–Mi до 14:00» важнее размера скидки).
            for promo in promotions:
                promo.conditions = rules_text.conditions_for(promo)

    # STU-18f (решение владельца 2026-09-11 «пагинация нужна только на странице с
    # каталогами / акциями»): страницы у ПЛОСКОЙ выдачи. Вид секциями не режем —
    # это витрина-обзор, и у каждой секции свой вход «Alle anzeigen →» на страницу
    # группы, а она плоская и пагинируется. Размер — «Pro Seite» владельца; ключа
    # нет → показываем всё, как раньше (инвариант волны LAY).
    promo_page = None
    if not grouped:
        from apps.core.pagination import paginate_list

        _limit = (cfg.get("promo_index_layout") or {}).get("page_size")
        promo_page = paginate_list(promotions, limit=_limit, page=_page_number(request))
        if _limit:
            promotions = promo_page.items

    # LB-3 (N-1): Sprungleiste — чипы разделов страницы в их порядке. Нечего
    # показывать (ни блоков с акциями, ни остатка) → полосы нет, страница прежняя.
    rest_count = promo_page.total if promo_page else len(promotions)
    promo_jump = (
        _jump_chips(request, lb_cfg, lb_plan, strips, grouped, rest_count, strips_after)
        if block_mode
        else []
    ) or None
    toolbar_hidden = [
        (k, v)
        for k, v in (
            ("gruppe", selected),
            ("endet", sel["endet"]),
            ("rabatt", str(sel["rabatt"] or "")),
            ("reservierbar", "1" if sel["reservierbar"] else ""),
            ("ziel", sel["ziel"]),
        )
        if v
    ]
    return render(
        request,
        "storefront/promotions_list.html",
        {
            "promotions": promotions,
            "groups": [(g, group_labels[g]) for g in groups],
            "selected_group": selected,
            "grouped_promotions": grouped,
            "ending_soon": ending_soon,
            "upcoming_groups": upcoming_groups,
            "strips": strips,
            "strips_after": strips_after,
            "system_chips": system_chips,
            "has_filters": has_filters,
            # STU-18f: счётчик — про ВСЮ выдачу, а не про текущую страницу. Стенд
            # поймал: с «Pro Seite» = 6 и девятью акциями страница писала «6 offers»,
            # хотя на второй ждали ещё три.
            "result_count": (promo_page.total if promo_page else len(promotions))
            if has_filters
            else None,
            # LB-3c: в режиме блоков сортировка живёт в панели полосы прыжков (вход в
            # «Результаты» рядом с поиском и фильтрами), в строке инструментов — нет.
            "show_listing_toolbar": not block_mode,
            "q": q,
            "sort": sort,
            "sort_options": provider.sort_options(),
            "toolbar_hidden": toolbar_hidden,
            # LAY-3a-2: раскладка сетки акций (пусто → прежние классы шаблона).
            # LAY-7c: сетка это или лента — решает ОДНА ось вывода. Легаси-ключ
            # `promo_layout` (конфиги живых сайтов, демо-киты) и композиция «Regale»
            # включают ту же ленту, подставляя `scroll` в раскладку, — дальше всё
            # идёт единым путём движка, и второго переключателя в панели нет.
            **_page_out,
            # PT-2/PT-3: на странице ОДНОГО типа действуют его оси — своя сетка или
            # лента и своя форма карточки (`storefront_promo_card` затеняет дефолт
            # сайта из context-processor, поэтому приоритет прежний: своё у акции →
            # тип → сайт). Тип без своих настроек = страница как была.
            **_selected_out,
            # DL-21.2: обзорная страница — шаблон композиции + её данные.
            "promo_page_style": page_style,
            # FB-31 P3: оси блоков обзора (шаблон их не путает: новое сочетание тоже рисуется)
            "promo_head": pparts.head,
            "promo_groups_view": pparts.groups,
            "promo_view": pparts.view,
            "group_head_style": group_head_style,
            "promo_group_key": selected or "",  # R6: чьи блоки показывает страница группы
            "own_page": own_page,  # FB-33 M6b1b: теги блоков страницы группы
            "promo_hero": promo_hero,
            "promo_tabs": promo_tabs,
            "promo_head_photo": promo_head_photo,
            # LB-3: в режиме блоков основной список — лишь остаток; шапка страницы
            # («N Angebote») считает ВСЕ акции, а не только оставшиеся в нём.
            "promo_total": promo_count_all
            if block_mode
            else (promo_page.total if promo_page else len(promotions))
            + (1 if promo_hero else 0)
            + featured_in_grid,
            "promo_group_count": len(groups),
            "upcoming_columns": upcoming_columns,
            # DL-20: страница группы — заголовок и шаблон композиции.
            "group_label": group_label,
            "group_page_style": group_style,
            "group_ends_at": group_ends_at,
            "group_valid_until": group_valid_until,
            # «Vergleich»: средняя колонка помечается «Popular» — при нечётном числе
            # акций это середина, при чётном пометки нет (иначе выбор произволен).
            "promo_middle": (
                len(promotions) // 2 if group_style == "vergleich" and len(promotions) % 2 else None
            ),
            # STU-18f: страницы плоской выдачи (None — вид секциями).
            "promo_page": promo_page,
            "promo_page_qs": _page_carry(request),
            "list_view": list_view,  # DL-16.2 A4
            "ansicht_base_qs": ansicht_base_qs,
            # LB-3: полоса прыжков (None — обычная страница), остаток основного
            # списка и скрытие блоков «Liste» с акциями на странице типа/в результатах.
            "promo_jump": promo_jump,
            "promo_rest_count": rest_count,
            "pb_hide_promo_lists": has_filters,
        },
    )


def about_page(request):
    """Отдельная страница «О компании» /ueber-uns/ (S8): тексты about + контакты."""
    from django.utils.translation import get_language

    from apps.core import content_pages
    from apps.tenants import siteconfig

    site = siteconfig.localize(
        siteconfig.normalize(page_settings.raw_config(request)), get_language()
    )
    page = content_pages.published("ueber-uns")
    # DL-6: контакт-блок страницы уважает стиль секции contact (split/map_first/…).
    return render(
        request,
        "storefront/about.html",
        {
            "site": site,
            "sections": [],
            "section_row": _section_row(site, "contact"),
            # M21.6: своя страница slug=ueber-uns — текст с картинками вместо about_text.
            "page_body": content_pages.system_body("ueber-uns", page),
            # ревью 23b: место «Seite» — только у опубликованной страницы (как `place_labels`)
            "seite_page": page,
            # FB-32 S6a: свои блоки между текстом и контактами; пусто — прежняя разметка
            **detail_parts.flow_ctx(site, "info", normalized=True),
        },
    )


def _site_ctx(request):
    """ST-8: локализованный site_config для отдельных страниц витрины."""
    from django.utils.translation import get_language

    from apps.tenants import siteconfig

    return siteconfig.localize(
        siteconfig.normalize(page_settings.raw_config(request)), get_language()
    )


def _section_row(site, key):
    """DL-6: ряд секции из нормализованного конфига — тот же section_row, что
    получает партиал на главной (вид секции действует и на своей странице)."""
    return next((s for s in site["sections"] if s["key"] == key), None)


def _page_section_row(site, key):
    """FB-31 P4 R8: ряд секции для СВОЕЙ страницы «Team»/«Galerie» — вид ★ этой страницы
    («nur hier») сильнее вида секции главной; не задан — вид главной, как раньше. Копия:
    `site["sections"]` не трогаем."""
    from apps.core import listing_parts
    from apps.core import page_parts as pp

    row = _section_row(site, key)
    surface = listing_parts.BY_HOST.get(key)
    rows = ((site.get("page_blocks") or {}).get(key)) or []
    if surface is None or not pp.has_parts(surface, rows):
        return row
    view = pp.from_rows(surface, rows).view
    if not view:  # «Wie auf der Startseite» (`raster`) — вид секции главной (ревью R8)
        return row
    return {**(row or {"key": key, "enabled": True}), "style": view}


def _pdf_course_groups(cat_title, products):
    """MEN-6: внутри категории — подгруппы по Gang'ам («Bäckerei · Vorspeise»).

    Порядок реестра COURSES; товары без Gang'а идут ОДНОЙ группой с названием
    категории (пекарня/ретейл ничего не заполняли — их карта не меняется).
    """
    from apps.catalog.food import COURSES

    by_course: dict[str, list] = {}
    for p in products:
        by_course.setdefault(p.course or "", []).append(p)
    if set(by_course) <= {""}:  # Gang не заполнен — прежний вид (байт-в-байт)
        return [(cat_title, products)]
    out = [
        (f"{cat_title} · {label}", by_course[code]) for code, label in COURSES if code in by_course
    ]
    if "" in by_course:
        out.append((cat_title, by_course[""]))
    return out


def speisekarte_pdf(request):
    """GK-13: печатная Speisekarte из каталога (PDF, язык = ?lang=/язык витрины).

    catalog — core (модульного гейта нет); без активных товаров → 404 (пустой
    документ бесполезен, и кнопка на каталоге в этом случае не рендерится)."""
    from django.utils import translation

    from apps.catalog.models import Category, Product
    from apps.catalog.pdf import build_menu_pdf
    from apps.core.documents import document_language

    products = list(
        Product.objects.filter(is_active=True).select_related("category").order_by("created_at")
    )
    if not products:
        raise Http404
    lang = document_language(request, tenant=request.tenant)
    with translation.override(lang):
        groups: dict = {}
        for prod in products:
            key = prod.category_id
            groups.setdefault(key, []).append(prod)
        ordered = []
        for cat in Category.objects.order_by("sort_order", "id"):
            if cat.id in groups:
                ordered.extend(_pdf_course_groups(cat.get_i18n("name"), groups.pop(cat.id)))
        if groups:  # без категории — в конец
            rest = [p for items in groups.values() for p in items]
            ordered.extend(_pdf_course_groups(str(_("Other")), rest))
        pdf = build_menu_pdf(request.tenant, ordered)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="speisekarte.pdf"'
    return response


def gallery_page(request):
    """ST-8: отдельная страница «Галерея» /galerie/.

    Гейт — по НАЛИЧИЮ контента (пустая галерея → 404, пункт меню гаснет сам):
    так «нужный раздел для нужных китов» получается из данных, без whitelist
    архетипов, который врал бы владельцу, наполнившему раздел вручную.
    """
    site = _site_ctx(request)
    if not (site.get("gallery") or site.get("gallery_video")):
        raise Http404
    return render(
        request,
        "storefront/gallery.html",
        # as_page: партиал секции не рисует свою шапку и ссылку «Все фото»
        # (заголовок уже на странице, ссылка вела бы сюда же).
        # DL-6: section_row — вид секции владельца (strip/large/…) действует
        # и на отдельной странице, а не только на главной.
        # FB-33 21e (ревью HIGH): «Fotos zeigen» режет тизер главной, не саму страницу.
        {
            "site": site,
            "sections": [],
            "as_page": True,
            "section_row": {
                **(_page_section_row(site, "gallery") or {"key": "gallery"}),
                "photos": "",
            },
        },
    )


def team_page(request):
    """ST-8: отдельная страница «Команда/Мастера» /team/ (404 без команды)."""
    site = _site_ctx(request)
    if not site.get("team"):
        raise Http404
    return render(
        request,
        "storefront/team.html",
        {
            "site": site,
            "sections": [],
            "as_page": True,
            "section_row": _page_section_row(site, "team"),
        },
    )


def _cover_composition(request, surface: str) -> dict:
    """STU-18d: композиция листинга без под-сущностей — только «С обложкой».

    Под-сущностей (подборок, тем, направлений) у страницы нет, поэтому из реестра
    доступна одна композиция; без фото сайта она честно проваливается в обычную
    сетку (гейт `NEEDS_PHOTO`).
    """
    from apps.core import listing_composition

    tenant = request.tenant
    cfg = page_settings.raw_config(request)
    return listing_composition.context(
        cfg,
        surface,
        hero=lambda: listing_composition.hero_from_tenant(tenant, cfg),
    )


def reviews_page(request):
    """ST-8: отдельная страница «Отзывы» /bewertungen/.

    Показывает отзывы о бизнесе с портала (те же, что тизером на главной), но
    полным списком. 404, если отзывов нет.
    """
    from apps.core.templatetags.seo import business_rating, storefront_reviews
    from apps.tenants import siteconfig

    site = _site_ctx(request)
    # Два источника: отзывы с портала (BusinessReview) и кураторские отзывы
    # владельца из site_config (`testimonials` — секция главной). Страница
    # существует, если есть хоть что-то; иначе 404 (пустых страниц не плодим).
    # FB-31 P4 R6: порядок владельца (лучшие — сортировкой в базе до среза)
    reviews = storefront_reviews(50, "best" if site.get("reviews_sort") == "best" else "")
    testimonials = site.get("testimonials") or []
    if not reviews and not testimonials:
        raise Http404
    return render(
        request,
        "storefront/reviews.html",
        {
            "site": site,
            "sections": [],
            "page_reviews": reviews,
            "page_testimonials": testimonials,
            "business_rating_value": business_rating(),
            # LAY-3a-2: раскладка сетки отзывов (пусто → прежние классы шаблона).
            **siteconfig.page_layout_ctx(site, "reviews_page_layout", "reviews_page"),
            **_cover_composition(request, "reviews"),
        },
    )


def finder_page(request):
    """FD-1: Finder «вопросы → 3 предложения» (/finder/).

    Серверные шаги БЕЗ JS: чипы — ссылки, накапливающие ответы в `?a=q.chip,…`;
    все вопросы отвечены → 3 карточки (лучшая в середине, «Unser Vorschlag»).
    Finder — ОПЦИЯ (решение владельца 2026-07-18): 404 пока не включён."""
    from django.utils.translation import get_language

    from apps.catalog import advisor
    from apps.core import finder
    from apps.tenants import siteconfig

    if not finder.enabled(request.tenant):
        raise Http404
    # Ответы из ?a=: "anlass.geburtstag,budget.klein" (порядок не важен).
    answers = advisor.read_answers(request)
    raw = siteconfig.normalize(page_settings.raw_config(request))
    site = siteconfig.localize(raw, get_language())
    # FB-34 («Berater»): вопросы из самих товаров и предложения с причинами
    if (raw.get("design") or {}).get("look") == "berater" and advisor.active(request.tenant):
        state = advisor.resolve(request.tenant, answers)
        if state is not None:
            ctx = {"site": site, "sections": [], "storefront_personal_noindex": bool(answers)}
            return render(request, "storefront/berater/finder.html", {**ctx, **state})
    state = finder.resolve(request.tenant, answers, get_language())
    carry = ",".join(f"{k}.{v}" for k, v in sorted(answers.items()))
    ctx = {"site": site, "sections": [], "answers_carry": carry, **state}
    return render(request, "storefront/finder.html", ctx)


def loyalty_page(request):
    """Публичная страница программы лояльности /treue/ (S5).

    Описывает активные штамп-карты и приглашает завести аккаунт (если включён
    модуль customer_account) для сбора штампов. Гейтинг модуля loyalty → 404.
    """
    from apps.core import modules

    if not modules.is_module_active(request.tenant, "loyalty"):
        raise Http404
    programs = LoyaltyProgram.objects.filter(is_active=True).order_by("label")
    return render(
        request,
        "storefront/loyalty.html",
        {
            "programs": programs,
            "account_enabled": modules.is_module_active(request.tenant, "customer_account"),
        },
    )


# Сортировки каталога живут в CatalogFacets.sort_keys() (UB2-2): ключ → (поле БД,
# descending) для keyset-пагинации (paginate сам ставит order_by(field, pk)).


def _menu_filters(facets, diet_chips, heute_count) -> list[dict]:
    """FB-34.20.2: «Nur zeigen» печатной карты — [{label, on, qs}]; остальной отбор и поиск
    остаются, повторное нажатие снимает только своё."""
    from django.utils.translation import gettext

    options = [("heute", "1", gettext("Heute auf der Karte"))] if heute_count else []
    options += [("diet", chip["code"], chip["label"]) for chip in diet_chips]
    return [
        {
            "label": label,
            "on": facets.get(key) == value,
            "qs": _carry_qs({**facets, key: "" if facets.get(key) == value else value}),
        }
        for key, value, label in options
    ]


def _carry_qs(params: dict) -> str:
    """urlencode непустых параметров (для «Show more»/диет-чипов/скрытых полей).

    Значение-список = мультивыбор фасета (размер/цвет): `doseq` разворачивает его
    в повторяющийся параметр, иначе в ссылку уехало бы «groesse=%5B%27S%27%5D»."""
    from urllib.parse import urlencode

    clean = {}
    for k, v in params.items():
        if isinstance(v, (list, tuple)):
            if v:
                clean[k] = list(v)
        elif v not in (None, "", False):
            clean[k] = v
    return urlencode(clean, doseq=True)


def _quick_filters(facets: dict, sort: str, only_sale: bool) -> dict:
    """FLT-3b: скрытые поля каждого поповера = всё состояние БЕЗ своего фасета (и без
    курсора) — «Anwenden» в поповере не теряет остальные фильтры, поиск, вид и сорт."""

    def state_without(*keys):
        pairs = [
            (k, one)
            for k, v in facets.items()
            if v and k not in keys
            for one in (v if isinstance(v, (list, tuple)) else [v])
        ]
        if sort and sort != "newest":
            pairs.append(("sort", sort))
        return pairs

    sale_pairs = state_without("sale")
    if not only_sale:
        sale_pairs.append(("sale", "1"))
    return {
        "price": state_without("preis_von", "preis_bis"),
        "size": state_without("groesse"),
        "color": state_without("farbe"),
        "brand": state_without("marke"),
        "sale_qs": urlencode(sale_pairs),
    }


#: Дизайны, где подразделы каталога — фишки с фото, а не список в колонке.
_PHOTO_CHIP_LOOKS = ("katalog",)


def _facet_pills(facets: dict, chips: dict, badge_chips) -> list:
    """Пилюли активных фильтров: [{label, qs}], где `qs` — carry БЕЗ этого значения.

    Мультивыбор даёт по пилюле на значение (сняли «M», «L» остался). Подписи
    человеческие: код диеты/бейджа заменяется на его метку, «1» тумблера — на текст."""

    def drop(key, value=None):
        rest = dict(facets)
        if value is not None and isinstance(rest.get(key), (list, tuple)):
            rest[key] = [v for v in rest[key] if v != value]
        else:
            rest[key] = ""
        return _carry_qs(rest)

    labels = {
        "diet": {c["code"]: c["label"] for c in chips.get("diet_chips", [])},
        "badge": dict(badge_chips or []),
        "kollektion": {c["slug"]: c["label"] for c in chips.get("collection_chips", [])},
    }
    pills = []
    for key in ("groesse", "farbe"):
        for value in facets.get(key) or []:
            pills.append({"label": value, "qs": drop(key, value)})
    opt_labels = {
        row["code"]: {v["value"]: v.get("label") or v["value"] for v in row["values"]}
        for row in chips.get("option_chips", [])
    }
    for key in sorted(k for k in facets if k.startswith("opt_")):  # FB-24d
        names = opt_labels.get(key[4:], {})
        for value in facets.get(key) or []:
            pills.append({"label": names.get(value, value), "qs": drop(key, value)})
    for key in ("diet", "badge", "herkunft", "kollektion", "q"):
        value = facets.get(key)
        if value:
            pills.append({"label": labels.get(key, {}).get(value, value), "qs": drop(key)})
    if facets.get("zustand"):
        names = {c["value"]: c["label"] for c in chips.get("condition_chips", [])}
        value = facets["zustand"]
        pills.append({"label": names.get(value, value), "qs": drop("zustand")})
    if facets.get("marke"):
        pills.append({"label": facets["marke"], "qs": drop("marke")})
    if facets.get("nur_verfuegbar"):
        pills.append({"label": _("Only available"), "qs": drop("nur_verfuegbar")})
    if facets.get("sale"):
        pills.append({"label": _("Reduced only"), "qs": drop("sale")})
    if facets.get("heute"):
        pills.append({"label": _("Heute auf der Karte"), "qs": drop("heute")})
    if facets.get("bewertung"):
        from_label = _("from")
        pills.append({"label": f"{from_label} {facets['bewertung']} ★", "qs": drop("bewertung")})
    if facets.get("preis_von") or facets.get("preis_bis"):
        lo, hi = facets.get("preis_von"), facets.get("preis_bis")
        if lo and hi:
            label = f"{lo}–{hi} €"
        else:
            label = f"{_('from')} {lo} €" if lo else _("bis %(p)s €") % {"p": hi}
        rest = dict(facets, preis_von="", preis_bis="")
        pills.append({"label": label, "qs": _carry_qs(rest)})
    return pills


#: O-7: какие выбранные значения провайдера реально СУЖАЮТ выдачу. Категория
#: сюда не входит: в path-режиме она приходит из адреса страницы, а не от
#: покупателя, и не должна отменять витрину полок.
_NARROWING_FACETS = (
    "diet",
    "preis_von",
    "preis_bis",
    "nur_verfuegbar",
    "herkunft",
    "groesse",
    "farbe",
    "zustand",
    "marke",
    "kollektion",
    "bewertung",
    "optionen",  # FB-24d
    # Wegweiser (2026-11-08): «Nur reduzierte» и «Heute auf der Karte» тоже сужают
    # выдачу — без них «?sale=1» на странице-полках (Regale) молча ничего не менял.
    "sale",
    "heute",
)


def _facets_narrow(sel: dict, params) -> bool:
    """Покупатель что-то отфильтровал (или ищет)? — тогда обзорные раскладки
    (полки/табы) должны уступить место отфильтрованной сетке."""
    if (params.get("q") or "").strip():
        return True
    return any(sel.get(key) for key in _NARROWING_FACETS)


def _group_key_readable(key) -> bool:
    """FB-33 M6b1b: ключ `?gruppe=` может быть ключом строки `PromoGroupPage` — непустой,
    не длиннее `object_structure.GROUP_KEY_MAX`, без управляющих символов (Unicode C)."""
    import unicodedata

    if not isinstance(key, str) or not key or len(key) > object_structure.GROUP_KEY_MAX:
        return False
    return not any(unicodedata.category(ch)[0] == "C" for ch in key)


def _parent_parts(base_raw, cfg, own_page, parent):
    """FB-33 M6b1b (§6.1, А-30): части родительской категории — его отдельная эффективная
    страница по конфигу БЕЗ копии текущей (черновик принадлежит объекту вьюхи). Запросов
    нет: родитель загружен `select_related`, `structure` не откладывается."""
    from apps.catalog import catalog_parts
    from apps.tenants import siteconfig

    parent_page = object_structure.page(base_raw, "category", parent)
    own = object_structure.STATE_OWN
    if parent_page.state != own and (own_page is None or own_page.state != own):
        return catalog_parts.category_parts(cfg, parent, parent_page)
    parent_cfg = siteconfig.normalize(detail_parts.page_config(base_raw, parent_page))
    return catalog_parts.category_parts(parent_cfg, parent, parent_page)


def product_list(request, slug=None):
    """Публичный каталог витрины (Track C1): активные товары + фасет-фильтры + сортировка.

    Фасеты (категория, диета, цена, бейдж, наличие) — нативные поля БД, поэтому
    композируются с keyset-пагинацией. Гейтятся тумблером `catalog_show_filters` и
    наличием данных (есть разброс цен / есть бейджи / что-то распродано) — нерелевантные
    фильтры само-скрываются (анти-Битрикс простота).

    KAT-1: та же вьюха обслуживает СТРАНИЦУ КАТЕГОРИИ /sortiment/<slug>/ —
    категория из пути (неизвестный slug → 404, это посадочная страница), шапка
    по Category.page_style, `kategorie` в carry не попадает (ссылки/формы бьют
    в текущий путь). Легаси-форма ?kategorie= продолжает работать."""

    from apps.catalog.models import Category, Product
    from apps.core import facets as facets_registry

    provider = facets_registry.provider_for("product")
    # KAT-3: select_related — карточки листинга строят SEO-URL через category.slug.
    products = Product.objects.filter(is_active=True).select_related("category")
    category = None
    path_mode = slug is not None
    if path_mode:
        # FB-33 M6b1b (§6.1): родитель — вместе со страницей (его части читают табы, А-30)
        category = get_object_or_404(
            Category.objects.select_related("parent"), slug=slug, is_active=True
        )
    else:
        slug = facets_registry.text(request.GET.get("kategorie"))
        if slug:
            category = Category.objects.filter(slug=slug, is_active=True).first()
            if category is None:
                return redirect("storefront-products")
    # M20U-7 (per-page): конфиг витрины. SE-2a-2: при ?preview=1 — черновик из сессии
    # (раскладка/сортировка/фильтры/подкатегории видны на канве сразу).
    from apps.tenants import siteconfig, sitetemplates

    is_preview = request.GET.get("preview") == "1"
    # STU-19b: + `?tpl=` — cabinet preview of one page setting (nothing is stored)
    raw_cfg, _prev = page_settings.preview_raw(request)
    # FB-33 M6b1b (§6.1, §6.3): эффективная страница категории — до первого чтения конфига:
    # у своей копии её строки, настройки (`catalog_layout`, сортировка, фильтры,
    # подкатегории) и переводы — в конфиге страницы; у не тронутой — конфиг как есть
    own_page = None
    base_raw = raw_cfg
    if category is not None and path_mode:
        own_page = detail_parts.object_page(request, raw_cfg, "category", category)
        raw_cfg = detail_parts.request_page_config(request, raw_cfg, own_page)

    cfg = sitetemplates.layout_config(request, siteconfig.normalize(raw_cfg))
    from django.utils.translation import get_language

    from apps.core import page_title

    # FB-33 стопка 15 M5e-2b: H1 и вступление каталога — из окна ★-строки (и перевод);
    # ревью 1 (SEO): одно имя каталога для H1, <title>, корня крошек и BreadcrumbList
    from apps.core.seo_meta import DESC_MAX as _DESC_MAX
    from apps.core.seo_meta import TITLE_MAX as _TITLE_MAX
    from apps.core.seo_meta import clamp as _clamp
    from apps.tenants.templatetags.siteui import is_menu_business as _is_menu

    _catalog_head = page_title.catalog_shown(cfg, get_language())
    catalog_head_title = _catalog_head["title"] or (
        _("Speisekarte") if _is_menu(request.tenant) else _("Our products")
    )
    catalog_seo_title = _clamp(catalog_head_title, _TITLE_MAX)
    catalog_seo_desc = _clamp(" ".join(_catalog_head["intro"].split()), _DESC_MAX)
    # KAT-1/DL-20: шаблон СТРАНИЦЫ категории. Два слоя — своё значение категории
    # побеждает общий дефолт сайта `site_defaults["category_page_style"]`; мусор в
    # любом слое → Standard. Конфиг поднят выше по вьюхе именно ради этого дефолта
    # (раньше он читался только к раскладке, ниже по коду).
    from apps.catalog.category_styles import page_style as _category_page_style
    from apps.catalog.category_styles import root_page_style as _root_page_style

    _cat_style_default = cfg["site_defaults"].get("category_page_style", "")
    # FB-33 M6b1b (Р3-A11): свой код шаблона — только у не тронутой категории
    _style_of = category if own_page is None or own_page.state == "legacy" else None
    cat_style = _category_page_style(_style_of, _cat_style_default) if category is not None else ""
    # DL-21.1: у КОРНЯ /sortiment/ свой ключ `catalog_page_style` — дефолт категорий
    # сюда не наследуется (Р-2 плана); роль подкатегорий играют корневые направления.
    if not path_mode:
        cat_style = _root_page_style(cfg.get("catalog_page_style", ""))
    # FB-30.16 R2: блоки страницы (стратегия FB-31) — сохранённые строки «Kategorien» и вид ★
    # сильнее кода шаблона; рисуем тем же кодом (`legacy_code`), поэтому без строк витрина
    # байт-в-байт прежняя. Строки хоста `catalog` — у корня; у категории — только её своя
    # схема (`catalog:<slug>`), иначе прежний вывод из кода (до R5).
    from apps.catalog import catalog_parts as _catalog_parts

    if category is not None and path_mode:
        # своя схема категории сильнее «Alle Kategorien» (R5) — `catalog_parts.category_host`
        _parts_host = _catalog_parts.category_host(cfg, category, own_page)
    else:
        _parts_host = "" if path_mode else "catalog"
    _cat_parts = (
        _catalog_parts.effective(cfg, _parts_host, code=cat_style)
        if _parts_host
        else _catalog_parts.from_code(cat_style)
    )
    cat_style = _catalog_parts.legacy_code(_cat_parts)
    _head_explicit = any(
        isinstance(r, dict) and r.get("key") == "page_head" and r.get("style")
        for r in ((cfg.get("page_blocks") or {}).get(_parts_host) or [] if _parts_host else [])
    )
    # Снимок набора в рамках выбранной категории ДО фасет-фильтров — из него считаем
    # доступные значения фасетов (границы цены / присутствующие бейджи / есть ли
    # распроданное), чтобы показывать только релевантные фильтры и реальные диапазоны.
    facet_base = provider.apply(products, {"kategorie": slug})
    # KAT-1: при path-режиме категория приходит ИЗ ПУТИ — провайдер получает её
    # мерджем (request.GET её не содержит; явный ?kategorie= в GET подавляется).
    if path_mode:
        # `request.GET.dict()` схлопывает мультивыбор до последнего значения —
        # копия QueryDict сохраняет ?groesse=S&groesse=M на странице категории.
        _params = request.GET.copy()
        _params.setlist("kategorie", [slug])
    else:
        _params = request.GET
    sel = provider.selected(_params)
    diet = sel["diet"]
    # UB2-1/2-3: все фасеты провайдера одним вызовом — категория/диета/цена/наличие/
    # происхождение/рейтинг (рейтинг — bulk-summary отзывов, pk__in, keyset-safe).
    products = provider.apply(products, _params)
    # UB2-2: поиск ?q= — по name/description на всех локалях (keyset-safe WHERE);
    # снимок facet_base (границы цены/бейджи/наличие) поиск не сужает — как у диеты.
    q = (request.GET.get("q") or "").strip()
    products = provider.search(products, q)
    # DL-16.5 (K2 «Regale»): товары подкатегорий уже стоят на «полках» — сетка ниже показывает
    # только ПРЯМЫЕ товары направления (иначе всё дублировалось бы; семантика KAT-1 «контейнер
    # включает детей» остаётся у Standard/прочих шаблонов).
    # O-7 (аудит юзабилити): полки СЧИТАЮТСЯ ПО ВСЕМ товарам (см. ниже), поэтому
    # при активном фасете страница-«витрина полок» показывала прежний набор, хотя
    # панель фильтров стояла рядом и «Filter zurücksetzen» уже появлялась — фильтр
    # молча ничего не делал. Как только покупатель фильтрует, он хочет РЕЗУЛЬТАТ:
    # полки уступают место обычной отфильтрованной сетке (семантика KAT-1
    # «контейнер включает прямых детей» при этом возвращается).
    shelf_mode = cat_style == "regale" and not _facets_narrow(sel, request.GET)
    if path_mode and category is not None and shelf_mode:
        products = products.filter(category=category)
    # Доступные значения фасетов — из снимка категории (present провайдера).
    chips = provider.present(facet_base, request.GET)
    diet_chips = chips["diet_chips"]
    price_lo, price_hi = chips["price_lo"], chips["price_hi"]
    show_price_filter = chips["show_price_filter"]
    show_stock_filter = chips["show_stock_filter"]
    price_min, price_max = sel["preis_von"], sel["preis_bis"]
    price_min_val = request.GET.get("preis_von", "").strip() if price_min is not None else ""
    price_max_val = request.GET.get("preis_bis", "").strip() if price_max is not None else ""
    only_available = sel["nur_verfuegbar"]
    herkunft, bewertung = sel["herkunft"], sel["bewertung"]
    groesse = sel.get("groesse") or []  # M2 Boutique: размеры (мультивыбор)
    farbe = sel.get("farbe") or []  # 2026-09-03: цвета (мультивыбор)
    optionen = sel.get("optionen") or {}  # FB-24d: свои опции {код: [значения]}
    only_sale = sel.get("sale", False)  # 2026-09-03: только со скидкой
    only_heute = sel.get("heute", False)  # KA-12 GA-9: Tageskarte сегодня
    kollektion = sel.get("kollektion", "")  # M4-B Lookbook: подборка товаров
    # O-2 (Outlet): состояние (B-Ware) и марка. Цвет и «только со скидкой»
    # живут выше под именами `farbe` (мультивыбор) и `sale`.
    zustand = sel.get("zustand", "")
    marke = sel.get("marke", "")

    # --- Фасет-бейдж (Neu/Beliebt/Angebot/Tagesgericht…): только присутствующие;
    # остаётся во вьюхе (вне единого набора UB2-3). ---
    _present_badges = set(facet_base.exclude(badge="").values_list("badge", flat=True).distinct())
    badge_chips = [
        (code, label) for code, label in Product.BADGE_CHOICES if code and code in _present_badges
    ]
    badge = request.GET.get("badge", "")
    badge = badge if badge in {c for c, _ in badge_chips} else ""
    if badge:
        products = products.filter(badge=badge)

    # DL-18.2: направления каталога — КОРНЕВЫЕ категории с товарами в поддереве.
    # Раньше фильтр брал любую категорию с товарами, поэтому магазин с полками
    # («Frische» → Obst & Gemüse / Backwaren) показывал на /sortiment/ не четыре
    # направления, а шесть листьев — иерархия витрины пропадала. Плоский каталог
    # (товары лежат прямо в корневых) не меняется: те же категории, тот же порядок.
    categories = list(
        Category.objects.filter(is_active=True, parent__isnull=True)
        .filter(Q(products__is_active=True) | Q(children__products__is_active=True))
        .distinct()
    )
    # Фидбэк 2026-08-07: плитки с фото — только когда фото ЕСТЬ; иначе прежние
    # чипы (у большинства тенантов Category.images пуст, сетка серых
    # прямоугольников была бы хуже текста).
    categories_have_images = any(c.tile_image_url for c in categories)
    # Wegweiser (2026-11-08, макет S1): на корне направления идут ПЕРВЫМИ — плитками с
    # числами, выше блоков владельца (`listing_before`), где у демо стояли карусели
    # «Neu»/«Reduziert». Фильтр = результат (O-7): покупатель ищет или фильтрует —
    # витрина уступает место выдаче; на «Show more» шапку не повторяем.
    ww_overview = bool(
        not path_mode
        # легаси `?kategorie=` — это выдача категории, а не обзор магазина (ревью)
        and category is None
        and cat_style == "wegweiser"
        and not _facets_narrow(sel, request.GET)
        and not request.GET.get("badge")
    )
    wegweiser_mode = ww_overview and not request.GET.get("cursor")
    wegweiser_departments, wegweiser_summary, wegweiser_focus = [], None, []
    if ww_overview:
        from apps.catalog import wegweiser as _ww

        # «Im Fokus» считаем и на курсорных страницах: сетка исключает его товары на
        # КАЖДОЙ странице, иначе вторая страница повторила бы то, что стояло в полке.
        # Набор может смениться между запросами (новый товар) — тогда на стыке
        # страниц возможен единичный повтор или пропуск; это приемлемо.
        _ww_all = Product.objects.filter(is_active=True)
        # скидки — один проход резолвера акций; тот же набор, что за `?sale=1` и у чипа
        _ww_sale_ids = provider._discounted_ids(_ww_all)
        wegweiser_focus = _ww.focus_panels(
            _ww_all.select_related("category"),
            provider,
            sale_ids=_ww_sale_ids,
            ids_only=not wegweiser_mode,  # курсор: нужны только pk для исключения
        )
        products = products.exclude(pk__in=_ww.focus_ids(wegweiser_focus))
        if wegweiser_focus and wegweiser_mode:
            # карточка «Im Fokus» = карточка сетки: промо-цена (SF-4b) и рейтинг ★
            from apps.reviews import services as _ww_reviews

            from .price_layer import attach_promos as _attach_promos_focus

            _ww_items = [p for panel in wegweiser_focus for p in panel["items"]]
            _attach_promos_focus(_ww_items)
            _ww_rating = _ww_reviews.bulk_summary("product", [p.pk for p in _ww_items])
            for _p in _ww_items:
                _row = _ww_rating.get(_p.pk)
                _p.review_avg = _row["avg"] if _row else None
                _p.review_count = _row["count"] if _row else 0
    wegweiser_guides = []
    if wegweiser_mode:
        wegweiser_departments = _ww.departments(categories)
        from apps.catalog.combos import active_combos as _ww_combos

        wegweiser_guides = _ww.guides(
            Product.objects.filter(is_active=True),
            provider,
            chips,
            combos=_ww_combos() if orders_active(request.tenant) else None,
            combos_label=combo_labels(request.tenant.business_type)["combos_title"],
        )
        if wegweiser_departments:
            wegweiser_summary = _ww.summary(
                Product.objects.filter(is_active=True),
                len(wegweiser_departments),
                chips["sale_count"],
            )
    # M20U-3: подкатегории выбранной категории — выводим карточками первыми.
    subcategories = (
        list(category.children.filter(is_active=True).order_by("sort_order", "slug"))
        if category is not None
        else []
    )
    # Фидбэк 2026-08-26 («добавь в категории фото»): подкатегории рисовались
    # ТЕКСТОВЫМИ карточками при любом шаблоне, кроме «kopfbild» — у направления
    # с шестью Gängen (pranasy/catering) это шесть серых прямоугольников. Гейт
    # тот же, что у верхнего списка: есть фото — плитки, нет ни у одной —
    # прежняя текстовая сетка байт-в-байт (у большинства тенантов images пуст).
    subcategories_have_images = any(c.tile_image_url for c in subcategories)
    # DL-16.5 (K2 «Regale»): у направления с подкатегориями каждая подкатегория —
    # лента ≤ 8 товаров со слайдером (16.1) + «Alle anzeigen»; прямые товары — сеткой ниже.
    shelves = []
    # полки/табы считают по ВСЕМ активным товарам, не по отфильтрованной выдаче страницы
    _all_products = Product.objects.filter(is_active=True)
    _shelf_sources = subcategories if path_mode else categories  # DL-21.1: корень — направления
    if shelf_mode and _shelf_sources:
        # FB-32 S5b: тот же построитель, что у секции «Kategorien» главной
        from apps.catalog import category_views

        shelves = category_views.shelves(_shelf_sources, path_mode=path_mode)
    # DL-16.5 (K3 «Tabs»): подкатегории табами; на странице подкатегории — табы родителя.
    tabs_source = None
    if path_mode and category is not None:
        if cat_style == "tabs" and subcategories:
            tabs_source = category
        elif (
            category.parent_id
            # FB-31.7 B1b-2: табы родителя — по его строкам поверх кода, как сама страница
            and _catalog_parts.legacy_code(_parent_parts(base_raw, cfg, own_page, category.parent))
            == "tabs"
        ):
            tabs_source = category.parent
    category_tabs = []
    if tabs_source is not None:
        from django.db.models import Count as _Count

        _subs = list(tabs_source.children.filter(is_active=True).order_by("sort_order", "slug"))
        _counts = {
            r["category_id"]: r["n"]
            for r in _all_products.filter(category__in=_subs)
            .values("category_id")
            .annotate(n=_Count("id"))
        }
        category_tabs = [
            {
                "label": tabs_source,
                "url": reverse("storefront-category", args=[tabs_source.slug]),
                "active": category == tabs_source,
                "count": _all_products.filter(category__in=[tabs_source, *_subs]).count(),
            }
        ] + [
            {
                "label": sub,
                "url": reverse("storefront-category", args=[sub.slug]),
                "active": sub == category,
                "count": _counts.get(sub.pk, 0),
            }
            for sub in _subs
        ]
    if not path_mode and cat_style == "tabs" and categories:
        # DL-21.1: корень — «Alle» (актив) + корневые направления со счётчиком поддерева.
        from django.db.models import Count as _Count

        _child_ids = {
            c.pk: [c.pk, *c.children.filter(is_active=True).values_list("pk", flat=True)]
            for c in categories
        }
        _by_cat = {
            r["category_id"]: r["n"]
            for r in _all_products.filter(
                category_id__in=[i for ids in _child_ids.values() for i in ids]
            )
            .values("category_id")
            .annotate(n=_Count("id"))
        }
        category_tabs = [
            {
                "label": _("All"),
                "url": reverse("storefront-products"),
                "active": True,
                "count": _all_products.count(),
            }
        ] + [
            {
                "label": c,
                "url": reverse("storefront-category", args=[c.slug]),
                "active": False,
                "count": sum(_by_cat.get(i, 0) for i in _child_ids[c.pk]),
            }
            for c in categories
        ]
    # DL-16.5 (K1): хлебные крошки страницы категории (видимые + BreadcrumbList).
    catalog_breadcrumbs = []
    catalog_breadcrumb_ld = ""
    if path_mode and category is not None:
        from apps.core.seo import breadcrumb_ld as _breadcrumb_ld

        chain = []
        node = category
        while node is not None and len(chain) < 5:
            chain.append(node)
            node = node.parent
        chain.reverse()
        root_label = catalog_head_title
        catalog_breadcrumbs = [(root_label, reverse("storefront-products"))] + [
            (str(c), reverse("storefront-category", args=[c.slug]) if c != category else "")
            for c in chain
        ]
        if not q:  # FB-33 D7: выдача ?q= вне индекса — BreadcrumbList не нужен
            catalog_breadcrumb_ld = _breadcrumb_ld(
                [(n, request.build_absolute_uri(u) if u else "") for n, u in catalog_breadcrumbs]
            )
    # MEN-24d (фидбэк «переключатели видов рядом с сортировкой»): посетительский
    # вид каталога — серверный ?ansicht=<preset> (работает при ЛЮБОМ стиле
    # владельца, вкл. авторские karte/buch — class-swap их не умел). Мусор →
    # выбор владельца (normalize_layout, один источник правды с билдером).
    _owner_preset = cfg["catalog_layout"]["preset"]
    # KAT-1: шаблон категории «Preisliste» — прайс-вид как per-page ДЕФОЛТ этой
    # страницы (carry считает отличие от него → чистые URL без ?ansicht=).
    # DL-20: у трёх новых шаблонов плотность сетки — часть композиции (журнал по 2,
    # мозаика по 4, компакт по 6), поэтому они задают тот же per-page дефолт, что и
    # «Preisliste». Посетительский `?ansicht=` остаётся сильнее (carry ниже).
    _STYLE_PRESET = {
        "preisliste": "preisliste",
        "magazin": "cols2",
        "mosaik": "cols4",
        "kompakt": "cols6",
    }
    # LAY-5 (решение владельца Р-3): плотность, которую подразумевает композиция, —
    # РЕКОМЕНДАЦИЯ, а не приказ. Раньше выбор шаблона снимал явные колонки владельца
    # («выставил 5 в ряд, выбрал Magazin — стало 2»), а «Mosaik» вдобавок перебивал
    # его хвост. Теперь рекомендация действует только там, где владелец сетку НЕ
    # трогал: раскладка равна дефолту страницы. Прайс-вид — исключение: «Preisliste»
    # это не плотность, а другой способ показа, ради него шаблон и выбирают.
    if cat_style in _STYLE_PRESET:
        _owner_touched = not siteconfig.layout_is_untouched(cfg["catalog_layout"], "catalog_layout")
        if cat_style == "preisliste" or not _owner_touched:
            # Стенд DL-20: `cfg["catalog_layout"]` уже нормализован и несёт ЯВНЫЕ cols/
            # mobile/tablet — normalize_layout ставит их выше пресета, и «cols4» менял
            # только ярлык (сетка оставалась 3-колоночной). Шаблон задаёт плотность —
            # явные колонки снимаем, gap/width/tail владельца остаются.
            _keep = {
                k: v
                for k, v in cfg["catalog_layout"].items()
                if k not in ("cols", "mobile", "tablet")
            }
            if cat_style == "mosaik" and not _keep.get("tail"):
                # Бенто — настоящая grid-сетка со спанами; хвост «spread» (DL-14) сделал бы
                # контейнер flex, а DL-15 дорисовал бы широкую одиночную карточку поверх
                # спанов. «show» = всё показать, ничего не распределять. Но если владелец
                # хвост ВЫБРАЛ — уважаем его (LAY-5).
                _keep["tail"] = "show"
            cfg["catalog_layout"] = siteconfig.normalize_layout(
                {**_keep, "preset": _STYLE_PRESET[cat_style]},
                {"preset": _owner_preset},
                extra_presets=siteconfig.PAGE_EXTRA_PRESETS["catalog_layout"],
            )
            _owner_preset = cfg["catalog_layout"]["preset"]
    _ansicht_raw = (request.GET.get("ansicht") or "").strip()
    if _ansicht_raw:
        cfg["catalog_layout"] = siteconfig.normalize_layout(
            {**cfg["catalog_layout"], "preset": _ansicht_raw},
            {"preset": _owner_preset},
            extra_presets=siteconfig.PAGE_EXTRA_PRESETS["catalog_layout"],
        )
    # carry только при реальном отличии — дефолтные URL остаются чистыми
    ansicht = (
        cfg["catalog_layout"]["preset"] if cfg["catalog_layout"]["preset"] != _owner_preset else ""
    )
    catalog_grid = siteconfig.grid_class_string(cfg["catalog_layout"])
    # DL-11 → DL-14: листинг контент не прячет; неполный ряд по умолчанию
    # РАСПРЕДЕЛЯЕТСЯ по ширине (spread) + авто-колонки по числу элементов — атрибуты
    # ставит {% sf_grid_attrs catalog_layout count=… %} в шаблоне (число элементов
    # известно только там). Плитка-подсказка DL-11 — только при tail="fill" в
    # раскладке страницы.
    catalog_layout = cfg["catalog_layout"]
    catalog_filler = (
        grid_filler.filler_for("catalog", request.tenant, exclude=("catalog",))
        if catalog_layout.get("tail") == "fill"
        else None
    )
    # Фидбэк владельца 2026-08-27 («категории по 3 в ряд»): число колонок у плиток
    # категорий не подчинялось настройке. Верхний список звал {% grid_classes site
    # 'categories' %}, но `site` в контекст этой вьюхи НЕ кладётся — тег молча брал
    # дефолт секции; сетка подкатегорий была захардкожена (lg:grid-cols-4). Оба
    # берут раскладку секции «categories»; подкатегории оставляют свой плотный
    # отступ (gap "sm") — при дефолте cols4 строки классов прежние байт-в-байт.
    _categories_layout = siteconfig.section_layout(cfg, "categories")
    categories_grid = siteconfig.grid_class_string(_categories_layout)
    subcategory_grid = siteconfig.grid_class_string({**_categories_layout, "gap": "sm"})
    categories_filler = (
        grid_filler.filler_for("categories", request.tenant)
        if _categories_layout.get("tail") == "fill"
        else None
    )
    # Сортировка: из ?sort= (выбор покупателя) либо дефолт витрины; keyset по (поле, pk).
    _sort_keys = provider.sort_keys()
    sort = request.GET.get("sort") or cfg.get("catalog_sort", "newest")
    if sort not in _sort_keys:
        sort = "newest"
    _field, _desc = _sort_keys[sort]
    # FB-34.20.2: у устройства «Speisekarte» прайс-вид каталога — печатная карта. Другой вид
    # (выбор посетителя, своя композиция раздела) остаётся прежней страницей.
    # FB-34.60.6c: у «Lieferung» — «Bestellen»: разделы плитками и корзина рядом.
    is_menu_card = (
        sitetemplates.layout_of(cfg) in ("speisekarte", "lieferung", "wohnzimmer")
        and str(cfg["catalog_layout"]["preset"]).startswith("preisliste")
        and cat_style in ("", "preisliste")
    )
    if is_menu_card and sort == "newest" and not request.GET.get("sort"):
        _desc = False  # на карте блюда стоят, как их завели, а не «новые сверху»
    any_facet_active = bool(
        diet
        or badge
        or price_min is not None
        or price_max is not None
        or only_available
        or herkunft
        or groesse
        or farbe
        or optionen
        or only_sale
        or only_heute
        or kollektion
        or bewertung
        or zustand
        or marke
        or q
    )
    # FB-34 D3: плитка помощи занимает место товара — страница на один товар короче,
    # иначе последний ряд кончался бы обрывком.
    look = (cfg.get("design") or {}).get("look", "")
    help_tile = grid_filler.help_tile(
        look, request.tenant, plain=not any_facet_active and not request.GET.get("cursor")
    )
    if str(cfg["catalog_layout"]["preset"]).startswith("preisliste"):
        help_tile, page_limit = None, PRICE_LIST_LIMIT
    else:
        page_limit = cfg["catalog_layout"].get("page_size") or (
            20
            if cfg["catalog_layout"]["cols"] == 5
            # «Marke»: ряды по 2 и по 3 вещи — полная страница кратна пяти
            or (look == "marke" and cfg["catalog_layout"]["cols"] == 3)
            else 24
        )
    # DL-11: размер страницы кратен колонкам десктопа И планшета (24 делится на
    # 2/3/4/6; при 5 колонках — 20), иначе каждая страница кончалась бы обрывком.
    if page_limit - 1 < grid_filler.HELP_MIN_ITEMS:
        help_tile = None  # на короткой странице плитки не будет — место у товара не отнимаем
    page = paginate(
        products,
        order_field=_field,
        descending=_desc,
        # LAY-3c: сколько выводить на странице задаёт владелец («Pro Seite»).
        # Не задал — прежняя формула: кратно числу колонок, иначе каждая страница
        # кончалась бы обрывком ряда.
        # Фидбэк 2026-10-30 («Mehr anzeigen» в прайс-листе): прайс-лист листает себя
        # сам (колонки «Seite 1–2 von N»); серверная страница по 24 давала второй пейджер
        # поверх него, и первая страница меню показывала только последние добавленные
        # блюда одной категории. Прайс-вид получает всё меню целиком (с потолком).
        limit=page_limit - bool(help_tile),
        cursor=request.GET.get("cursor"),
    )
    if len(page.items) < grid_filler.HELP_MIN_ITEMS:
        help_tile = None
    # A1/A2: рейтинг ★ на карточке каталога — bulk-агрегат по видимой странице (без N+1
    # и без GROUP BY на keyset-запросе): один запрос на pk текущей страницы, навешиваем
    # review_avg/review_count атрибутами на инстансы (page.items — материализованный список).
    if page.items:
        from apps.reviews import services as review_services

        _rating = review_services.bulk_summary("product", [_p.pk for _p in page.items])
        for _p in page.items:
            _row = _rating.get(_p.pk)
            _p.review_avg = _row["avg"] if _row else None
            _p.review_count = _row["count"] if _row else 0
        # P6 «ценовой слой» → SF-4b (вариант A): карточка показывает ПРОМО-ЦЕНУ
        # (бейдж/зачёркнутая база/§11 PAngV-референс) — bulk одним хелпером.
        from .price_layer import attach_promos

        attach_promos(page.items)
    # A4: комбо-наборы (Menü-Sets/Tagesgericht), если есть и модуль orders активен.
    # M20U/A4: показываем тизер-карточками вверху меню (до 3) — не только текст-ссылкой,
    # — чтобы Kombo/Tagesgericht были на виду (сильный апселл гастро). Только на 1-й
    # странице каталога без выбранной категории (чтобы не дублировать при пагинации/фильтре).
    from apps.catalog.combos import active_combos

    has_combos = orders_active(request.tenant) and active_combos().exists()
    combos_teaser = (
        list(active_combos()[:3])
        if has_combos
        and category is None
        and not request.GET.get("cursor")
        and not any_facet_active
        else []
    )
    # KAT-1: контент шапки страницы категории (бывший лендинг /bereich/).
    cat_photos = (
        [img.get("url") for img in (category.images or []) if img.get("url")]
        if category is not None
        else []
    )
    # KAT-2: наборы ЭТОЙ категории — полоса карточек (видимость как у /kombi/:
    # каталог core, цены гейтит карточка); на «Show more»/фасетах не дублируем.
    category_combos = (
        list(
            active_combos()
            .filter(category=category)
            .prefetch_related("groups__options")
            .order_by("sort_order", "created_at")[:6]
        )
        if category is not None and not request.GET.get("cursor") and not any_facet_active
        else []
    )
    # Carry-over параметров между формами/ссылками (чтобы фильтры/сорт не терялись):
    #  • filter_hidden / filter_qs — все активные фасеты КРОМЕ sort (для формы сорта и
    #    ссылки «Show more», которая сама добавляет sort+cursor);
    #  • filter_form_hidden — нефасетные параметры (для формы цены/бейджа/наличия);
    _facets = {
        # KAT-1: path-режим — категория живёт В ПУТИ, в carry её не носим
        # (иначе каждая ссылка продублировала бы её GET-параметром поверх).
        "kategorie": "" if path_mode else (category.slug if category else ""),
        "diet": diet,
        "badge": badge,
        "preis_von": price_min_val,
        "preis_bis": price_max_val,
        "nur_verfuegbar": "1" if only_available else "",
        "herkunft": herkunft,  # UB2-3: Bio/Regional-происхождение
        "groesse": groesse,  # M2: размеры (список — мультивыбор)
        "farbe": farbe,  # 2026-09-03: цвета (список)
        # FB-24d: свои опции — по ключу на тип (opt_<код>), мультивыбор
        **{f"opt_{code}": values for code, values in optionen.items()},
        "sale": "1" if only_sale else "",  # 2026-09-03: только со скидкой
        "heute": "1" if only_heute else "",  # KA-12 GA-9
        "kollektion": kollektion,  # M4-B: подборка (лукбук)
        "zustand": zustand,  # O-2: состояние (B-Ware)
        "marke": marke,  # O-2: марка
        "bewertung": str(bewertung) if bewertung else "",  # UB2-3: минимум звёзд
        "q": q,  # UB2-2: поиск — полноправный фасет в carry
        "ansicht": ansicht,  # MEN-24d: посетительский вид (пусто = вид владельца)
        "preview": "1" if is_preview else "",
    }
    filter_hidden = [
        (k, one)
        for k, v in _facets.items()
        if v
        for one in (v if isinstance(v, (list, tuple)) else [v])
    ]
    filter_qs = _carry_qs(_facets)
    # MEN-24d: qs для ссылок самого переключателя — carry БЕЗ ansicht (иначе
    # параметр дублировался бы в href «?…&ansicht=X»).
    ansicht_base_qs = _carry_qs({k: v for k, v in _facets.items() if k != "ansicht"})
    # 2026-09-03: чипы подборок собирали ссылку с нуля и роняли активные фильтры
    # и поиск. Тот же приём, что у переключателя вида: carry БЕЗ своего параметра.
    kollektion_base_qs = _carry_qs(
        {k: v for k, v in _facets.items() if k not in ("kollektion", "cursor")}
    )
    # 2026-09-03: пилюли активных фильтров с ✕ — единственным способом снять
    # ОДИН фильтр был «Reset filters», сбрасывавший всё сразу.
    active_filter_pills = _facet_pills(_facets, chips, badge_chips)
    # Фидбэк 2026-08-07: диета переехала В панель фильтров (видимый селект), так
    # что скрытым полем её больше не носим — иначе в форме было бы два `diet`.
    filter_form_hidden = [
        (k, v)
        for k, v in (
            ("kategorie", _facets["kategorie"]),  # KAT-1: в path-режиме пусто
            ("q", q),
            # 2026-09-03: подборки в панели нет, а без скрытого поля «Anwenden»
            # молча сбрасывал активный чип ?kollektion= (разведка фасетов).
            ("kollektion", kollektion),
            ("sort", sort if sort != "newest" else ""),
            ("ansicht", ansicht),  # MEN-24d: «Anwenden» панели не сбрасывает вид
            ("preview", _facets["preview"]),
        )
        if v
    ]
    # FB-34 D3: у дизайна «Katalog» подразделы — фишками с фото под заголовком (в колонке
    # остаётся только фильтр), а в сетке — плитка помощи.
    chip_look = look in _PHOTO_CHIP_LOOKS and cat_style == "navigator"
    photo_chips = list(subcategories if path_mode else categories) if chip_look else []
    # FB-34 («Lookbook»): разделы — фишками под заголовком; у раздела без подразделов — соседи.
    look_chips = []
    if look in ("lookbook", "marke", "outlet", "hofladen", "berater") and cat_style in (
        "",
        "standard",
    ):
        look_chips = list(subcategories)
        if not look_chips and category is not None and category.parent_id:
            peers = Category.objects.filter(parent_id=category.parent_id, is_active=True)
            look_chips = list(peers.order_by("sort_order", "slug"))
        look_chips = look_chips or list(categories)
    from apps.core import banners as _banners

    _root_header_photo = cfg.get("hero_image") or _banners.first_image(cfg)
    template, menu_sheets = "storefront/products.html", []
    if is_menu_card:
        from apps.catalog import menu_card
        from apps.tenants.templatetags.siteui import price_groups_from

        if sitetemplates.layout_of(cfg) == "lieferung":
            template = "storefront/lieferung/bestellen.html"
            menu_sheets = [menu_card.tiles(price_groups_from(page.items))]
        else:
            template = "storefront/speisekarte/karte.html"
            if sitetemplates.layout_of(cfg) == "wohnzimmer":  # FB-34.47.5: всё одним листом
                template = "storefront/wohnzimmer/karte.html"
            menu_sheets = menu_card.sheets(price_groups_from(page.items))
    from apps.catalog import backplan_page, theke_page, vitrine_page

    narrowed = bool(
        any_facet_active or q or ansicht or any(k in request.GET for k in ("sort", "cursor"))
    )
    theke = theke_page.listing(request, cfg, category, narrowed=narrowed)
    if theke:
        template = "storefront/theke/listing.html"
    else:  # FB-34.32: «Backplan» — «Wann gibt es was?»
        theke = backplan_page.listing(request, cfg, category, narrowed=narrowed)
        if theke:
            template = "storefront/backplan/listing.html"
    if not theke:  # FB-34.42: «Tortenvitrine» — повод фильтрует и здесь, прочее — обычный листинг
        other = {
            k: v for k, v in _facets.items() if k not in ("kategorie", "kollektion", "preview")
        }
        other_filter = any(other.values()) or any(k in request.GET for k in ("sort", "cursor"))
        theke = vitrine_page.listing(request, cfg, category, narrowed=other_filter)
        if theke:
            template = "storefront/vitrine/listing.html"
    return render(
        request,
        template,
        {
            **theke,
            "page": page,
            # FB-29.8b: пустой каталог в предпросмотре дизайна — товары-примеры.
            "sample_products": (
                design_samples.for_empty_shop(request) if not page.items and not q else []
            ),
            "categories": categories,
            "categories_have_images": categories_have_images,
            "categories_grid": categories_grid,
            "categories_layout": _categories_layout,  # DL-14: {% sf_grid_attrs %} в шаблоне
            "categories_filler": categories_filler,
            "category_tile_aspect": siteconfig.CATEGORY_TILE_ASPECTS.get(
                siteconfig.section_style(cfg, "categories"), "aspect-[4/3]"
            ),
            "current_category": category,
            # «Категории с описанием»: i18n-описание выбранной категории (или "").
            "category_description": category.get_i18n("description") if category else "",
            # KAT-1/KAT-2: страница категории — шаблон, шапка, полоса наборов.
            "category_page_style": cat_style,
            "category_header_ready": bool(category is not None and category.landing_ready),
            # шапка — у шаблонов kopfbild/sets при наличии контента; Standard ""
            # остаётся байт-в-байт прежним видом фильтра (замки характеризации).
            "show_category_header": bool(
                path_mode
                and category is not None
                and category.landing_ready
                # DL-20: «Magazin» и «Schaufenster» тоже открываются шапкой — она у них
                # часть композиции (обложка / представление направления).
                # FB-30.16 R5b: шапка — свой блок («Banner · Fotos der Seite»); у прежних
                # кодов kopfbild/sets/magazin/schaufenster она включена (`catalog_parts`)
                and _cat_parts.head == "titelbild"
            ),
            # FB-30.16 R5b: сеты — свой блок («Sets & Menüs»): над товарами или под ними
            "sets_above": _cat_parts.sets == "above",
            "category_photos": cat_photos[:6],
            "category_photo": (cat_photos[:1] or [""])[0],
            "category_combos": category_combos,
            "is_category_page": path_mode,
            # H1.2: кастомные заголовок/интро страницы каталога (инлайн-правка на канве).
            # FB-33 стопка 15 M5e-2b (A4): в языке витрины — перевод шапки, иначе немецкий
            "catalog_title": _catalog_head["title"],
            "catalog_intro": _catalog_head["intro"],
            "catalog_head_title": catalog_head_title,
            "catalog_seo_title": catalog_seo_title,
            "catalog_seo_desc": catalog_seo_desc,
            "subcategories": subcategories,
            "subcategory_grid": subcategory_grid,
            "subcategories_have_images": subcategories_have_images,
            # DL-16.5: «полки»/табы/крошки; плитки подкатегорий в этих шаблонах не дублируем
            "shelves": shelves,
            "category_tabs": category_tabs,
            # DL-20: «Navigator» уводит подкатегории в боковую колонку, «Kompakt» —
            # в компактный указатель; плитки в общем потоке в обоих случаях лишние.
            "subcats_hidden": bool(look_chips)
            or cat_style in ("regale", "tabs", "navigator", "kompakt"),
            # DL-20: боковая колонка «Navigator» — фасеты и структура рядом с товарами.
            "category_side_nav": cat_style == "navigator",
            "photo_chips": photo_chips,
            "look_chips": look_chips,
            # заголовок — только имя раздела, и у раздела без подразделов тоже
            "name_only_head": category is not None
            and (cat_style == "navigator" or bool(look_chips))
            and look in sitetemplates.SHOP_PAGE_LOOKS,
            "clear_qs": _carry_qs({"ansicht": ansicht, "preview": request.GET.get("preview")}),
            "help_tile": help_tile,
            "catalog_cells": len(page.items) + bool(help_tile),
            "side_nav_entries": []
            if photo_chips
            else _cat_views.entries(subcategories if path_mode else categories),
            # DL-21.1: корень — те же композиции над корневыми направлениями.
            "root_list_hidden": bool(look_chips)
            or (not path_mode and cat_style in ("regale", "tabs", "navigator", "kompakt"))
            # Wegweiser: направления уже стоят плитками выше — второй список не рисуем
            or bool(wegweiser_departments),
            "wegweiser_departments": wegweiser_departments,
            "wegweiser_summary": wegweiser_summary,
            "wegweiser_cols": _ww.columns(len(wegweiser_departments))
            if wegweiser_departments
            else 5,
            "wegweiser_focus": wegweiser_focus if wegweiser_mode else [],
            "wegweiser_rest": bool(wegweiser_mode and wegweiser_focus),
            "wegweiser_guides": wegweiser_guides,
            "side_categories": subcategories if path_mode else categories,
            # STU-18d (d-pre): контракт под-сущностей для композиций «Kompakt» и
            # «Navigator» — метка и ССЫЛКА. Адрес знает только вьюха поверхности
            # (у каталога категория, у туров страна, у услуг подборка), поэтому
            # партиалы его больше не собирают.
            "side_entries": _cat_views.entries(subcategories if path_mode else categories),
            # хвост адреса, который переход между под-сущностями обязан сохранить
            "comp_carry": f"?ansicht={ansicht}" if ansicht else "",
            "show_root_header": bool(
                not path_mode
                # у корня «Sets» шапки не было (сетов на корне нет) — так и осталось; но
                # шапку, явно включённую блоком, показываем (ревью R5b)
                and _cat_parts.head == "titelbild"
                and (cat_style != "sets" or _head_explicit)
                and (cfg.get("catalog_intro") or _root_header_photo)
            ),
            "root_header_photo": _root_header_photo,
            # корень «Regale»: страница = полки; общая сетка всех товаров дублировала бы их
            "shelves_only": bool(not path_mode and shelf_mode and shelves),
            "catalog_breadcrumbs": catalog_breadcrumbs,
            "catalog_breadcrumb_ld": catalog_breadcrumb_ld,
            # KAT-1/фидбэк 2026-08-26: у страницы категории — свой хост C-блоков
            # («catalog:<slug>»), поэтому галерея/отзывы/команда добавляются на
            # ОДНУ категорию, а не на весь каталог. Пусто вне path-режима.
            "own_page": own_page,  # FB-33 M6b1b: теги блоков и баннеров страницы
            "category_block_host": (
                siteconfig.category_host(category.slug)
                if path_mode and category is not None
                else ""
            ),
            "has_combos": has_combos,
            "combos_teaser": combos_teaser,  # A4: тизер-карточки Kombo/Tagesgericht
            "diet_chips": diet_chips,  # A4: фасет-чипы диет (только встречающиеся)
            # GK-13: кнопка «Speisekarte (PDF)» — гастро-типам, при непустом каталоге
            # (по ВСЕМ товарам, не по текущему фильтру — карта всегда полная).
            # 2026-09-03: у непищевого магазина полоса комбо называлась
            # «Menü-Pakete» — гастро-слово на витрине с посудой и рюкзаками.
            # Гастро-подпись остаётся дословно (паритет), прочим — «Sets».
            # Подписи наборов — из одного источника (combos.combo_labels):
            # заголовок полосы, тизер над сеткой и иконка расходились по трём
            # местам, и «🍔 …und Menüs» жило на магазине с рюкзаками.
            **combo_labels(request.tenant.business_type),
            "menu_pdf_available": (
                request.tenant.business_type in _FOOD_TYPES
                and look not in ("hofladen", "berater")  # лавка — не кухня: «Speisekarte» у неё нет
                and Product.objects.filter(is_active=True).exists()
            ),
            "active_diet": diet,
            "catalog_grid": catalog_grid,
            "catalog_layout": catalog_layout,  # DL-14: {% sf_grid_attrs %} в шаблоне
            # DL-16.1 S4: нормализованный конфиг под именем `site` — гейты шаблонов
            # (`site.menu_show_prices`, `site.menu_labels`) раньше молча давали '' на /sortiment/.
            "site": cfg,
            "grid_filler": catalog_filler,
            # DS-3a (Fokus): вид «прайс-лист» — шаблон ветвится по пресету.
            "catalog_preset": cfg["catalog_layout"]["preset"],
            # KAT-4: стартовая плотность контрола «− N +» = колонки владельца.
            "catalog_cols": cfg["catalog_layout"]["cols"],
            # MEN-24d: серверный переключатель видов у сортировки.
            "ansicht": ansicht,
            "ansicht_base_qs": ansicht_base_qs,
            "kollektion_base_qs": kollektion_base_qs,
            "owner_preset": _owner_preset,
            # Билдер: показывать ли фильтры на странице каталога (group=catalog).
            "catalog_show_filters": cfg.get("catalog_show_filters", True),
            # Фасет цены (диапазон base_price) — показываем при разбросе цен.
            "show_price_filter": show_price_filter,
            "price_lo": price_lo,
            "price_hi": price_hi,
            "price_min_val": price_min_val,
            "price_max_val": price_max_val,
            # Фасет-бейдж (Neu/Beliebt/…) — чипы только присутствующих.
            "badge_chips": badge_chips,
            "active_badge": badge,
            # Тумблер «только в наличии» — показываем только если что-то распродано.
            "show_stock_filter": show_stock_filter,
            "only_available": only_available,
            # 2026-09-03: «Nur reduzierte» — тумблер и его счётчик.
            "only_sale": only_sale,
            "sale_count": chips["sale_count"],
            "only_heute": only_heute,
            "heute_count": chips["heute_count"],
            # 2026-09-03: цвет — свотчи мультивыбора.
            "color_chips": chips["color_chips"],
            "active_farbe": farbe,
            # FB-24d: ряды своих опций; выбранное — отметкой на значении (словарь по
            # коду в шаблоне не читается).
            "option_chips": [
                {
                    **row,
                    "values": [
                        {**v, "on": v["value"] in optionen.get(row["code"], [])}
                        for v in row["values"]
                    ],
                }
                for row in chips.get("option_chips", [])
            ],
            # UB2-3: происхождение (Bio/Regional) — чипы реально указанных значений.
            "origin_chips": chips["origin_chips"],
            "active_herkunft": herkunft,
            # M2 Boutique: фасет размера (чипы из вариантов, только доступные).
            "size_chips": chips["size_chips"],
            "active_groesse": groesse,
            # M4-B Lookbook: чипы подборок владельца (?kollektion=<slug>).
            "collection_chips": chips["collection_chips"],
            "active_kollektion": kollektion,
            # O-2 (Outlet): состояние (B-Ware) и марка — свои оси аутлета.
            "condition_chips": chips.get("condition_chips", []),
            "active_zustand": zustand,
            "brand_chips": chips.get("brand_chips", []),
            "active_marke": marke,
            # UB2-3: рейтинг-фасет (минимум звёзд) — только когда есть отзывы.
            "show_rating_filter": chips["show_rating_filter"],
            "rating_thresholds": chips["rating_thresholds"],
            "active_bewertung": bewertung,
            # Активен ли хоть один фасет (для кнопки сброса / подавления комбо-тизера).
            "any_facet_active": any_facet_active,
            "active_filter_pills": active_filter_pills,
            # 2026-09-03: число найденного — покупатель видит объём выдачи,
            # а не только первую страницу (пагинация каталога — курсорная).
            "result_count": products.count(),
            "menu_sheets": menu_sheets,
            "menu_filters": _menu_filters(_facets, chips["diet_chips"], chips.get("heute_count"))
            if menu_sheets
            else [],
            "menu_section_count": sum(len(sheet) for sheet in menu_sheets),
            # Carry-over для формы сорта и ссылки «Show more».
            "filter_hidden": filter_hidden,
            "filter_qs": filter_qs,
            "filter_form_hidden": filter_form_hidden,
            # UB2-2: тулбар каркаса (поиск + сортировка из провайдера); carry — все
            # активные фасеты, кроме q (у тулбара свой инпут) и sort (свой select).
            "show_listing_toolbar": bool(page.items or q),
            "q": q,
            # FLT-3b: мультивыбор (размер/цвет) — по полю на значение; раньше список
            # уходил ОДНИМ значением «['M', 'L']», и смена сортировки ломала фильтр.
            "toolbar_hidden": [(k, v) for k, v in filter_hidden if k != "q"],
            # FLT-3b: быстрые фильтры в строке каталога (поповеры рядом с «Filter»).
            "quick_filters": _quick_filters(_facets, sort, only_sale),
            "sort": sort,
            "sort_options": provider.sort_options(),
            # Билдер: показывать ли подкатегории карточками первыми (group=catalog).
            "catalog_subcats_first": cfg.get("catalog_subcats_first", True),
            # SE-2c-2: в режиме редактора (?preview=1) на чипах категорий — ссылка
            # «✎» на полную правку категории в кабинете (имя/slug/родитель/иконка).
            "is_preview": is_preview,
        },
    )


#: «Passt dazu» дизайна «Katalog»: столько карточек в ряду (макет 3).
_RELATED_ROW = 6


def _fill_related(product, related, limit=_RELATED_ROW, *, anywhere=False) -> list:
    """FB-34 D8: своей полки не хватает на ряд — добираем из соседних полок того же раздела.
    `anywhere` («Theke»): раздела выше нет — из всего прилавка (к хлебу — масло)."""
    from apps.catalog.facets import branch_ids
    from apps.catalog.models import Product

    row = min(_RELATED_ROW, limit)  # «Höchstens» владельца сильнее ширины ряда
    related = list(related)
    parent = product.category.parent
    if len(related) >= row or (parent is None and not anywhere):
        return related
    from .price_layer import attach_promos

    near = {"category__in": branch_ids(parent.slug)} if parent else {}
    more = (
        Product.objects.filter(is_active=True, **near)
        .select_related("category")
        .exclude(pk__in=[product.pk, *(p.pk for p in related)])
        .order_by("-is_featured", "-created_at")[: row - len(related)]
    )
    return related + list(attach_promos(more))


def product_detail(request, pk=None, pslug=None, cslug=None):
    from apps.catalog.models import Product

    # FB-30.10: товар-пример предпросмотра дизайна пустого магазина — без запросов по нему
    if pk is not None:
        sample = design_samples.sample_product(request, pk)
        if sample is not None:
            response = render(
                request,
                "storefront/product_detail_sample.html",
                {
                    "product": sample,
                    "sample_photo": (sample.images or [{}])[0].get("url", ""),
                    "related": [p for p in design_samples.products() if p.pk != sample.pk],
                },
            )
            response["X-Robots-Tag"] = "noindex, nofollow"
            response["Cache-Control"] = "private, no-store"
            return response
    # KAT-3: три адреса одной детали — uuid (легаси/письма/QR), /sortiment/p/<slug>/
    # (без категории) и /sortiment/<категория>/<slug>/. Слаговый резолв СТРОГИЙ:
    # чужая категория в пути → 404 (не дублируем контент по любым путям).
    if pk is not None:
        product = get_object_or_404(Product, pk=pk, is_active=True)
    elif cslug is not None:
        product = get_object_or_404(
            Product.objects.select_related("category"),
            slug=pslug,
            category__slug=cslug,
            is_active=True,
        )
    else:
        product = get_object_or_404(Product, slug=pslug, category__isnull=True, is_active=True)
    # При ?preview=1 — черновик из сессии (on-canvas правка видимости секций детальной).
    # STU-19b: draft or cabinet `?tpl=` override (see page_settings.preview_raw)
    from apps.tenants import siteconfig, sitetemplates

    from .price_layer import attach_promos

    _raw, _prev = page_settings.preview_raw(request)
    # FB-33 M6b1a: эффективная страница товара (своя копия — её строки, разделы, настройки)
    own_page = detail_parts.object_page(request, _raw, "product", product)
    _raw = detail_parts.request_page_config(request, _raw, own_page)
    _cfg = siteconfig.normalize(_raw)
    # DL-14: атрибуты «полных рядов» ставит шаблон (spread + авто-колонки по числу).
    # FB-33 M6 §6.3: «Ähnliche Produkte» — настройка копии (`product_related`)
    related_layout = object_structure.setting(own_page, _cfg, "product_related")
    related_mode = siteconfig.related_mode(related_layout)  # FB-31 P5 R7: вид «Wie»
    limit = related_layout.get("max", siteconfig.RELATED_MAX_DEFAULT)
    related = attach_promos(
        Product.objects.filter(is_active=True, category=product.category)
        .select_related("category")  # KAT-3: карточки → SEO-URL без N+1
        .exclude(pk=product.pk)
        .order_by("-is_featured", "-created_at")[:limit]  # DL-16.6: до 8 (R7: «Höchstens»)
        if product.category_id
        else []
    )
    look = (_cfg.get("design") or {}).get("look")
    theke = look == "theke"
    layout = sitetemplates.layout_of(sitetemplates.layout_config(request, _cfg))
    bakery = theke or layout in ("backplan", "vitrine")
    if (bakery or sitetemplates.is_shop_page(_cfg)) and product.category_id:
        anywhere = bakery or look == "lookbook"  # бутик без подразделов — тоже из всего магазина
        related = _fill_related(product, related, limit, anywhere=anywhere)
    if layout == "lieferung" and product.category_id:
        from apps.catalog import menu_card

        related = attach_promos(menu_card.goes_with(product, min(limit, 6))) or related
    related_grid = siteconfig.grid_class_string(related_layout)
    # DL-16.6 (D4): «Automatisch» — похожих больше, чем колонок ряда → лента
    # [data-sf-slider]; в пределах ряда — сетка. «Slider» (scroll) отдаёт ленту движок
    # раскладок сам (scroll → slider с DL-16.1); «Raster» — всегда сетка.
    related_strip = related_mode == "auto" and len(related) > int(related_layout.get("cols") or 4)
    if related_mode == "raster" and not related_layout.get("tail"):
        # R7: «Höchstens N» в сетке — показать все N, неполный ряд не обрезать (DL-11)
        related_layout = {**related_layout, "tail": "show"}
    from apps.booking import breakfast_page
    from apps.catalog import backplan_page, theke_page, vitrine_page
    from apps.catalog import reviews as product_reviews
    from apps.core.sellable import sellable_for

    from .price_layer import (
        mystery_promo_for_product,
        one_price,
        promo_for_product,
        promo_line_price,
    )

    target_promo = promo_for_product(product)
    # цена, которую возьмёт корзина: размеры и ступени «ab N Stück» сверяются с ней
    product.promo = target_promo
    product.promo_price = (
        promo_line_price(target_promo, product) if target_promo and one_price(product) else None
    )

    return render(
        request,
        "storefront/product_detail.html",
        {
            "product": product,
            "own_page": own_page,
            # FB-34.23: дизайн «Theke» — день, «Bestellen bis», плитки; чужому дизайну — пусто
            **theke_page.product(request, _cfg, product, related),
            # FB-34.33: «Backplan» — день первым выбором
            **backplan_page.product(request, _cfg, product, related),
            # FB-34.43: «Tortenvitrine» — лента меняет размер
            **vitrine_page.product(request, _cfg, product, related),
            # FB-34.46.4: «Frühstückstisch» — эта тарелка на стол
            **breakfast_page.product(request, _cfg, product),
            # P6 «ценовой слой»: активная акция на ЭТОТ товар — баннер с промо-ценой
            # и ссылкой на акцию (чекаут по промо-цене — там, /p/<uuid>/kaufen/).
            "target_promo": target_promo,
            # SF-3 (§11 PAngV): референс низшей цены — и под rose-тизером акции
            # (зачёркнутая цена в баннере тоже «Bekanntgabe» снижения).
            "target_promo_lowest": (
                target_promo.lowest_30d_display if target_promo is not None else None
            ),
            # SF-9: акция-сюрприз — нейтральный баннер без цены (только если цены
            # акции на товар нет: тогда баннер обычной акции важнее).
            "target_mystery": (
                mystery_promo_for_product(product) if target_promo is None else None
            ),
            # UA2-1 (U-A): единый контракт продаваемой сущности в контексте детали
            # (шов для buy-box UA3 / секций UA4 / JSON-LD UA4-4b).
            "sellable": sellable_for("product", product),
            # M2 Boutique: распроданные размеры → форма Warteliste на карточке.
            "waitlist_variants": list(product.variants.filter(is_active=True, stock_quantity=0)),
            # M3 Boutique: Click&Reserve — гейт опции + доступные размеры.
            "site_anprobe": bool(_cfg.get("anprobe")),
            "anprobe_variants": list(
                product.variants.filter(is_active=True).exclude(stock_quantity=0)
            ),
            "related": related,
            "related_grid": related_grid,
            "related_layout": related_layout,
            "related_strip": related_strip,
            "grid_filler": (
                grid_filler.filler_for("related", request.tenant)
                if related_layout.get("tail") == "fill"
                else None
            ),
            # Кнопка «Zur Abholung bestellen» (D2a) — только при активном модуле.
            "orders_enabled": orders_active(request.tenant),
            # GK-14: browse-only каталог (orders off) — buy-box падает в Anfrage-CTA.
            "jobs_active": request.tenant.is_module_active("jobs"),
            # W4-6b: «nur auf Anfrage» без модуля заявок — запасной вход «Nachricht».
            "inbox_active": request.tenant.is_module_active("inbox"),
            # A1/A2: отзывы о товаре (только верифицированные покупатели).
            "reviews": list(product_reviews.published_for(product)),
            "review_summary": product_reviews.summary(product),
            "review_form_token": uuid.uuid4().hex,
            "card_sort": _cfg.get("catalog_sort", ""),  # соседи блюда — в порядке карты
            # Скрытые опц. секции детальной товара (билдер: group=catalog_detail).
            # FB-33 M2f (LMIV): у еды «Zutaten/Allergene» не скрывается ничем
            "product_detail_hidden": object_structure.effective_hidden(_cfg, "catalog", product)
            - detail_parts.food_locked("catalog", request.tenant.business_type),
            # DL-16.6 (D2): "" — описание/Kennzeichnung в правой колонке, отзывы телом;
            # "tabs" — все три панелями тела (аккордеон <md, табы md+).
            "product_detail_layout": object_structure.effective_layout(_cfg, "product", product),
            # FB-31 P5: свои блоки по местам страницы товара (пусто — прежняя разметка)
            **detail_parts.page_ctx(_cfg, "product_detail", "product", product),
            # STU-15b: та же ось, что у услуги/номера/события — каркас детали читает её
            # для раскладки «breit» (кадр во всю ширину). "tabs" у товара своя разметка.
            "detail_layout": object_structure.effective_layout(_cfg, "product", product),
            # Гейт панели/блока Kennzeichnung — есть хоть одно поле (LMIV/Textil).
            "product_has_info": bool(
                product.origin
                or product.ingredients
                or product.allergen_labels
                or product.additive_labels
                or product.material
                or product.care
                # O-1: у B-Ware состояние — обязательная часть описания товара
                # (§ 476 BGB: известный недостаток должен быть назван).
                or product.condition
                or product.brand
            ),
        },
    )


RECENT_MAX = 8


def products_recent(request):
    """DL-16.6 (D4): фрагмент «Zuletzt angesehen» — карточки по pk из localStorage
    посетителя (`?ids=a,b,…`, порядок клиента, ≤8, только активные; мусор молча
    выпадает). Хранилище — браузер, а не сессия: cache-сессия писалась бы на КАЖДЫЙ
    анонимный просмотр товара (Redis-ключ на каждого бота) и ставила бы куку витрине
    без действия посетителя (UX-принцип владельца: без трекинг-кук)."""
    from apps.catalog.models import Product

    from .price_layer import attach_promos

    ids = []
    for raw in (request.GET.get("ids") or "").split(",")[:RECENT_MAX]:
        try:
            ids.append(uuid.UUID(raw.strip()))
        except ValueError:
            continue
    if not ids:
        return HttpResponse("")
    by_pk = {
        p.pk: p
        for p in Product.objects.filter(pk__in=ids, is_active=True).select_related("category")
    }
    products = attach_promos([by_pk[i] for i in ids if i in by_pk])
    if not products:
        return HttpResponse("")
    return render(request, "storefront/_recent_strip.html", {"products": products})


def product_review_submit(request, pk):
    """A1/A2: приём отзыва о товаре. Только верифицированный покупатель (есть заказ
    с этим товаром по email). Один отзыв на (товар, email) — повтор обновляет.

    UA4-4a: пишем в generic `reviews.Review` (`entity_kind='product'`); верификация —
    per-kind адаптер `reviews.services.is_verified_buyer` (fail-closed)."""
    from apps.catalog.models import Product
    from apps.reviews import links as review_links
    from apps.reviews import services as review_services
    from apps.reviews.models import Review
    from apps.reviews.submit import PROOF_MESSAGE

    product = get_object_or_404(Product, pk=pk, is_active=True)
    detail_url = product.get_absolute_url()  # KAT-3: SEO-URL
    if request.method != "POST":
        # SEC-E-M5: ссылка из письма «Danke» даёт право на проверенный отзыв.
        if review_links.grant_from_request(request, "product", product.pk):
            return redirect(detail_url + "#bewertungen")
        return redirect(detail_url)
    # Рейтлимит на отправку (анти-спам), как в публичных формах акций/заявок.
    if ratelimit.hit("product_review", ratelimit.client_ip(request), limit=10, window=3600):
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return redirect(detail_url)
    name = (request.POST.get("author_name") or "").strip()[:120]
    email = (request.POST.get("email") or "").strip()
    comment = (request.POST.get("comment") or "").strip()
    try:
        rating = int(request.POST.get("rating") or 0)
    except (TypeError, ValueError):
        rating = 0
    if not (name and email and 1 <= rating <= 5):
        messages.error(request, _("Bitte Name, E-Mail und Bewertung (1–5) angeben."))
        return redirect(detail_url)
    proven = review_links.proven_email(request, "product", product.pk)
    if not proven:
        messages.error(request, PROOF_MESSAGE)
        return redirect(detail_url)
    email = proven  # SEC-E-M5: адрес — из доказательства, не из поля формы
    if not review_services.is_verified_buyer("product", product, email):
        messages.error(
            request,
            _(
                "Nur verifizierte Käufer können bewerten — wir haben keine Bestellung mit dieser E-Mail gefunden."
            ),
        )
        return redirect(detail_url)
    Review.objects.update_or_create(
        entity_kind="product",
        entity_id=product.pk,
        email=email.lower(),
        defaults={
            "rating": rating,
            "author_name": name,
            "comment": comment,
            "verified": True,
            "is_published": True,
        },
    )
    messages.success(request, _("Danke für Ihre Bewertung!"))
    return redirect(detail_url + "#bewertungen")


def promotion_detail(request, pk):
    from django.utils import timezone

    promo = get_object_or_404(Promotion, pk=pk)
    # DL-17.4 (A1 «Vorschau»): у будущей акции деталь ОТКРЫТА, но без покупки —
    # состав и условия видны заранее (Prospekt), кнопка появится на старте.
    # Раньше scheduled отдавал голый 404, из-за чего карточку «Ab Mo.» показать
    # было нельзя (DL-13 C3 «по времени» снят в M7d-pg).
    if promo.status == "scheduled" and promo.starts_at and promo.starts_at > timezone.now():
        form = PublicReservationForm(initial={"form_token": uuid.uuid4().hex})
        ctx = _detail_ctx(request, promo, form)
        ctx["promo_preview"] = True
        return render(request, "storefront/promotion_detail.html", ctx)
    if promo.status != "active":
        # SF-3: QR с флаера/старая ссылка после конца акции вели в голый 404.
        # Публичной акция БЫЛА только в ended/paused/archived — им дружелюбная
        # страница (беендет — HTTP 410 Gone для краулеров, пауза — 200);
        # draft/scheduled наружу не светились → прежний 404 (не раскрываем).
        if promo.status not in ("ended", "archived", "paused"):
            raise Http404
        from apps.core import modules

        alternatives = []
        if modules.is_module_active(request.tenant, "promotions"):
            alternatives = _attach_lowest_30d(
                Promotion.objects.filter(Promotion.on_sale_q())
                .exclude(pk=promo.pk)
                .select_related("product")
                .order_by("-created_at")[:3]
            )
        response = render(
            request,
            "storefront/promotion_ended.html",
            {
                "promotion": promo,
                "paused": promo.status == "paused",
                "alternatives": alternatives,
            },
        )
        if promo.status != "paused":
            response.status_code = 410
        return response
    ch = _channel(request)
    # аналитика: атомарный счётчик просмотров (не блокирует рендер)
    Promotion.objects.filter(pk=promo.pk).update(views=F("views") + 1)
    from . import channels

    channels.count_view(promo, ch)  # T-8.6: и по каналу (portal/flyer/…/direkt)
    channels.count_day(promo)  # Г4-1: и по дням — для недельного дайджеста владельцу
    form = PublicReservationForm(initial={"form_token": uuid.uuid4().hex})
    return render(request, "storefront/promotion_detail.html", _detail_ctx(request, promo, form))


def set_language(request):
    """Переключатель языка витрины: ставит cookie, LocaleMiddleware подхватит.

    L1 (Волна L): валидируем против `tenant.active_locales` (включённые владельцем
    локали этого тенанта), а не всего реестра `settings.LANGUAGES` — нельзя
    переключиться на язык, который тенант не открыл. Неизвестная/выключенная локаль
    → `default_locale` тенанта.
    """
    tenant = getattr(request, "tenant", None)
    if tenant is not None:
        allowed, fallback = tenant.active_locales, tenant.default_locale
    else:
        # Вне тенант-контекста (напр. юнит-тест) — валидируем против всего реестра
        # `settings.LANGUAGES`, как до L1 (нет тенанта → нет per-tenant-ограничения).
        allowed, fallback = list(dict(settings.LANGUAGES)), settings.LANGUAGE_CODE
    lang = request.GET.get("lang", "")
    if lang not in allowed:
        lang = fallback
    from apps.core.owner_login import safe_next

    # SEC-E5: `next` — только локальный путь этого хоста (был открытый редирект с
    # доверенного HSTS-домена на любой сайт).
    resp = redirect(safe_next(request, request.GET.get("next", ""), reverse("storefront-home")))
    resp.set_cookie(settings.LANGUAGE_COOKIE_NAME, lang, max_age=60 * 60 * 24 * 365)
    return resp


def promotion_qr(request, pk):
    """SVG QR акции. С ?ch=<канал> кодирует ссылку с меткой источника
    (instagram/flyer/schaufenster…) — для печати на каждый канал свой QR."""
    promo = get_object_or_404(Promotion, pk=pk, status="active")
    url = _abs_promo_url(request, promo.pk)
    ch = (request.GET.get("ch") or "").strip()
    if ch:
        url += ("&" if "?" in url else "?") + "ch=" + quote(ch)
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=6, border=2)
    return HttpResponse(buf.getvalue(), content_type="image/svg+xml")


def reservation_qr(request, code):
    """Персональный QR брони. Кодирует ссылку погашения в кабинете —
    сотрудник сканирует штатной камерой и попадает на страницу выдачи."""
    if _qr_limited(request):
        return HttpResponse(status=429)
    code = code.strip().upper()
    get_object_or_404(Reservation, reference_code=code)
    redeem_url = request.build_absolute_uri(reverse("promotions:redeem-detail", args=[code]))
    buf = io.BytesIO()
    segno.make(redeem_url, error="m").save(buf, kind="svg", scale=6, border=2)
    return HttpResponse(buf.getvalue(), content_type="image/svg+xml")


def voucher_qr(request, code):
    """QR ваучера. Кодирует ссылку погашения в кабинете (сотрудник сканирует)."""
    if _qr_limited(request):
        return HttpResponse(status=429)
    code = code.strip().upper()
    get_object_or_404(Voucher, code=code)
    redeem_url = (
        request.build_absolute_uri(reverse("promotions:voucher-redeem")) + "?code=" + quote(code)
    )
    buf = io.BytesIO()
    segno.make(redeem_url, error="m").save(buf, kind="svg", scale=6, border=2)
    return HttpResponse(buf.getvalue(), content_type="image/svg+xml")


def reservation_create(request, pk):
    promo = get_object_or_404(Promotion, pk=pk, status="active")
    # T-8.2: услугу/номер не откладывают — у них своя воронка записи/брони.
    if (
        request.method != "POST"
        or promo.target_kind in ("service", "stay")
        or promo.scope_kind
        or gifts.is_gift(promo)
    ):
        return redirect("storefront-promotion", pk=pk)

    # honeypot — тихо игнорируем ботов (отдаём вид успеха)
    if request.POST.get("website"):
        return redirect("storefront-promotion", pk=pk)
    # KA-12 О-3: в Betriebsferien не продаём и не откладываем (выдать некому).
    closed = closures.closed_now_message(getattr(request, "tenant", None))
    if closed:
        messages.info(request, closed)
        return redirect("storefront-promotion", pk=pk)

    form = PublicReservationForm(request.POST)
    if form.is_valid() and not (
        form.cleaned_data.get("email") or (form.cleaned_data.get("phone") or "").strip()
    ):
        # T-8.2: без контакта лимит «N pro Kunde» не работает, а бизнесу некого
        # предупредить, если товар закончился.
        form.add_error(
            "email", _("Bitte E-Mail oder Telefon angeben, damit wir Sie erreichen können.")
        )
    ctx = _detail_ctx(request, promo, form)
    if not form.is_valid():
        return render(request, "storefront/promotion_detail.html", ctx)

    # rate-limit по IP+акции (атомарный, см. apps.core.ratelimit)
    rl_ident = f"{ratelimit.client_ip(request)}:{pk}"
    if ratelimit.hit("resv", rl_ident, limit=RL_LIMIT, window=RL_WINDOW):
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return render(request, "storefront/promotion_detail.html", ctx)

    # KA-12 E6.6 (Р-4): потолки против «выкупа витрины» выдуманными контактами —
    # резервы в сутки с одного IP по бизнесу; неподтверждённые на контакт — в reserve().
    day_ident = f"{connection.schema_name}:{ratelimit.client_ip(request)}"
    if ratelimit.hit(
        "resv-day",
        day_ident,
        limit=int(getattr(settings, "PROMO_RESERVATIONS_PER_IP_DAY", 10)),
        window=86400,
    ):
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return render(request, "storefront/promotion_detail.html", ctx)

    # идемпотентность: токен «занимаем» на время попытки, на успехе оставляем,
    # на ошибке освобождаем (чтобы клиент мог повторить с другими данными)
    token = form.cleaned_data.get("form_token")
    token_key = f"resv_token:{token}" if token else None
    if token_key and not cache.add(token_key, "1", TOKEN_TTL):
        return redirect("storefront-promotion", pk=pk)  # дубль сабмита

    from apps.aggregator import conversions
    from apps.core import attribution

    found = attribution.resolve(request)
    channel = found.channel
    try:
        res = reserve(
            promo,
            name=form.cleaned_data["name"],
            email=form.cleaned_data.get("email", ""),
            phone=form.cleaned_data.get("phone", ""),
            quantity=form.cleaned_data["quantity"],
            source_channel=channel,
            open_cap=int(getattr(settings, "PROMO_OPEN_RESERVATIONS_PER_CONTACT", 3)),
        )
    except ContactHoldLimit:
        if token_key:
            cache.delete(token_key)
        ratelimit.refund("resv-day", day_ident)
        # Общее сообщение: какой контакт сколько держит, витрина не раскрывает.
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return render(request, "storefront/promotion_detail.html", ctx)
    except OutOfStock:
        if token_key:
            cache.delete(token_key)
        ratelimit.refund("resv-day", day_ident)  # отказ без брони не расходует сутки
        messages.error(request, _("Leider ausverkauft."))
        return render(request, "storefront/promotion_detail.html", ctx)
    except ReservationLimitReached:
        if token_key:
            cache.delete(token_key)
        ratelimit.refund("resv-day", day_ident)
        messages.error(request, _("Limit pro Kunde erreicht."))
        return render(request, "storefront/promotion_detail.html", ctx)

    conversions.count(request, "deal", "reservation", res, attribution=found)  # В5 V5-5
    return redirect("storefront-confirmation", code=res.reference_code)


# --- T-8.3: «Coupon holen» (план docs/t8-3-coupon-plan-2026-10-10.md) -------------

COUPON_COOKIE = "sa_coupons"
COUPON_COOKIE_SALT = "t83-coupon"
COUPON_COOKIE_MAX = 30  # купонов в одной куке (старые вытесняются)


def _coupon_codes(request) -> dict:
    """{promo_id: code} купонов этого браузера — «1 на человека» без аккаунта.

    Подписанная кука хранит только коды уже выданных купонов (никакого трекинга);
    подделка/мусор → пусто."""
    import json

    try:
        raw = request.get_signed_cookie(COUPON_COOKIE, default="{}", salt=COUPON_COOKIE_SALT)
        data = json.loads(raw)
    except Exception:  # noqa: BLE001 — битая/подделанная кука: начинаем с чистого листа
        return {}
    return data if isinstance(data, dict) else {}


def _remember_coupon(response, request, promo, code):
    import json

    data = _coupon_codes(request)
    data.pop(str(promo.pk), None)
    data[str(promo.pk)] = code
    while len(data) > COUPON_COOKIE_MAX:
        data.pop(next(iter(data)))
    response.set_signed_cookie(
        COUPON_COOKIE,
        json.dumps(data),
        salt=COUPON_COOKIE_SALT,
        max_age=60 * 60 * 24 * 90,
        httponly=True,
        samesite="Lax",
    )
    return response


def coupon_create(request, pk):
    """T-8.3: выдать купон акции (POST со страницы акции) → страница купона."""
    from . import response as promo_response
    from .services import (
        CouponExists,
        CouponUnavailable,
        coupon_by_email_only,
        find_coupon,
        issue_coupon,
    )

    promo = get_object_or_404(Promotion, pk=pk, status="active")
    tenant = getattr(request, "tenant", None)
    if request.method != "POST" or promo_response.response_for(promo, tenant) != "coupon":
        return redirect("storefront-promotion", pk=pk)
    if request.POST.get("website"):  # honeypot — вид успеха без купона
        return redirect("storefront-promotion", pk=pk)

    existing = _coupon_codes(request).get(str(promo.pk), "")
    if existing:
        # повторный заход того же браузера — тот же купон, без лимита и rate-limit
        found = find_coupon(promo, existing)
        if found is not None:
            return redirect("storefront-coupon", code=found.code)

    if ratelimit.hit(
        "coupon", f"{ratelimit.client_ip(request)}:{pk}", limit=RL_LIMIT, window=RL_WINDOW
    ):
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return redirect("storefront-promotion", pk=pk)

    email = (request.POST.get("email") or "").strip()[:254]
    by_email = coupon_by_email_only(promo)
    if by_email and not email:
        # KA-12 E6.6 (Р-3): код приходит только письмом — адрес обязателен.
        messages.error(request, _("Bitte geben Sie Ihre E-Mail-Adresse an."))
        return redirect("storefront-promotion", pk=pk)
    if email:
        from django.core.validators import validate_email

        try:
            validate_email(email)
        except ValidationError:
            messages.error(request, _("Bitte eine gültige E-Mail-Adresse angeben."))
            return redirect("storefront-promotion", pk=pk)
    # KA-12 E6.6 (Р-4): ограниченный купон — не больше N в сутки с одного IP; новая кука
    # и новый адрес больше не выбирают весь лимит. Неограниченным купонам потолок не нужен.
    day_ident = f"{ratelimit.client_ip(request)}:{pk}"
    day_counted = promo.available_quantity is not None
    if day_counted and ratelimit.hit(
        "coupon-day",
        day_ident,
        limit=int(getattr(settings, "PROMO_COUPONS_PER_IP_DAY", 3)),
        window=86400,
    ):
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return redirect("storefront-promotion", pk=pk)
    from apps.aggregator import conversions
    from apps.core import attribution

    found = attribution.resolve(request)
    try:
        voucher, _created = issue_coupon(
            promo,
            name=(request.POST.get("name") or "")[:200],
            email=email,
            phone=(request.POST.get("phone") or "")[:40],
            source_channel=found.channel,
            reveal_existing=False,
        )
    except CouponUnavailable:
        if day_counted:
            ratelimit.refund("coupon-day", day_ident)
        messages.error(request, _("Alle Coupons sind leider vergeben."))
        return redirect("storefront-promotion", pk=pk)
    except CouponExists as exc:
        if day_counted:
            ratelimit.refund("coupon-day", day_ident)  # новый купон не выпущен
        # KA-H9: контакт в форме — не доказательство владения. Код уходит на адрес
        # ИЗ КАРТОЧКИ клиента (не из формы), не чаще раза в день; браузер его не видит.
        stored = getattr(exc.voucher.customer, "email", "") or ""
        # Лимит на адрес (не на IP): чужие повторы не заваливают ящик клиента.
        import hashlib

        if stored and ratelimit.hit(
            "coupon-resend",
            hashlib.sha256(stored.lower().encode()).hexdigest()[:24],
            limit=3,
            window=86400,
        ):
            stored = ""
        if stored:
            from django.utils import timezone

            from .notifications import send_coupon_email

            try:
                send_coupon_email(
                    exc.voucher, promo, stored, dedupe=f"resend:{timezone.localdate():%Y%m%d}"
                )
            except Exception:  # письмо не должно ронять витрину
                logger.exception("coupon resend failed for %s", exc.voucher.pk)
        if by_email:
            # KA-12 E6.6: тот же ответ, что новому адресу — витрина не раскрывает,
            # есть ли у адреса купон.
            messages.success(
                request,
                _("Ihr Coupon ist unterwegs: wir haben ihn an %(email)s geschickt.")
                % {"email": email},
            )
            return redirect("storefront-promotion", pk=pk)
        messages.info(
            request,
            _(
                "Für diese Kontaktdaten gibt es schon einen Coupon. Falls eine "
                "E-Mail-Adresse hinterlegt ist, haben wir ihn dorthin geschickt."
            ),
        )
        return redirect("storefront-promotion", pk=pk)
    if _created:  # В5 V5-5: купон — отклик акции = сделка; повторный заход не считаем
        conversions.count(request, "deal", "coupon", voucher, attribution=found)
    if by_email:
        # KA-12 E6.6 (Р-3): браузер код не видит и не запоминает — только письмо.
        from .notifications import send_coupon_email

        try:
            send_coupon_email(voucher, promo, email, dedupe="issue")
        except Exception:  # письмо не должно ронять витрину
            logger.exception("coupon email failed for %s", voucher.pk)
        messages.success(
            request,
            _("Ihr Coupon ist unterwegs: wir haben ihn an %(email)s geschickt.") % {"email": email},
        )
        return redirect("storefront-promotion", pk=pk)
    return _remember_coupon(
        redirect("storefront-coupon", code=voucher.code), request, promo, voucher.code
    )


def coupon_page(request, code):
    """T-8.3: купон клиента — код, QR для кассы, срок, статус."""
    if ratelimit.hit(
        "resv_confirm", ratelimit.client_ip(request), limit=QR_RL_LIMIT, window=RL_WINDOW
    ):
        return HttpResponse(status=429)
    from django.utils import timezone

    voucher = get_object_or_404(
        Voucher.objects.select_related("promotion"),
        code=(code or "").strip().upper(),
        promotion__isnull=False,
    )
    now = timezone.now()
    state = "valid"
    if voucher.max_uses and voucher.used_count >= voucher.max_uses:
        state = "used"
    elif (voucher.expires_at and voucher.expires_at < now) or not voucher.is_active:
        state = "expired"
    else:
        from .services import _promotion_ended

        if _promotion_ended(voucher):  # KA-H9: у кассы такой купон не пройдёт
            state = "expired"
    return render(
        request,
        "storefront/coupon.html",
        {"coupon": voucher, "promotion": voucher.promotion, "state": state},
    )


def coupon_qr(request, code):
    """QR купона: адрес экрана «Einlösen» кабинета — кассир сканирует штатной камерой."""
    if _qr_limited(request):
        return HttpResponse(status=429)
    code = (code or "").strip().upper()
    get_object_or_404(Voucher, code=code, promotion__isnull=False)
    url = request.build_absolute_uri(reverse("promotions:redeem-detail", args=[code]))
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=6, border=2)
    return HttpResponse(buf.getvalue(), content_type="image/svg+xml")


def promotion_purchase(request, pk):
    """P5 «ценовой слой»: покупка акции СТАНДАРТНЫМ заказом (цель product/combo
    или свободная акция). Гейты — как у reservation_create (honeypot, rate-limit,
    идемпотентный токен); успех → штатное подтверждение заказа. Цели service/
    stay сюда не ходят — их CTA ведёт в собственную воронку (промо-цена там
    применяется автоматически)."""
    promo = get_object_or_404(Promotion, pk=pk, status="active")
    if (
        request.method != "POST"
        or promo.target_kind in ("service", "stay")
        or promo.scope_kind
        or gifts.is_gift(promo)
    ):
        return redirect("storefront-promotion", pk=pk)
    if request.POST.get("website"):  # honeypot
        return redirect("storefront-promotion", pk=pk)
    from . import response as promo_response

    # KA-12 О-3: в Betriebsferien не продаём и не откладываем (выдать некому).
    closed = closures.closed_now_message(getattr(request, "tenant", None))
    if closed:
        messages.info(request, closed)
        return redirect("storefront-promotion", pk=pk)

    if promo.price_condition:
        # В2: условная акция онлайн не продаётся (подменённый POST тоже).
        messages.info(request, _("Diese Aktion können Sie zurücklegen lassen."))
        return redirect("storefront-promotion", pk=pk)
    if promo.product_id and promo.product.primary_action == "request":
        # W4-6b: «nur auf Anfrage» — без покупки (подменённый POST тоже).
        messages.info(request, _("Dieser Artikel ist nur auf Anfrage erhältlich."))
        return redirect("storefront-promotion", pk=pk)
    if not promo_response.can_buy(getattr(request, "tenant", None)):
        # T-8.2: без модуля заказов подтверждение заказа отдаёт 404 — заказ не
        # создаём, возвращаем на акцию (там кнопка «отложить» вместо покупки).
        messages.info(request, _("Diese Aktion können Sie zurücklegen lassen."))
        return redirect("storefront-promotion", pk=pk)

    form = PublicReservationForm(request.POST)
    ctx = _detail_ctx(request, promo, form)
    if not form.is_valid():
        return render(request, "storefront/promotion_detail.html", ctx)

    rl_ident = f"{ratelimit.client_ip(request)}:{pk}"
    if ratelimit.hit("resv", rl_ident, limit=RL_LIMIT, window=RL_WINDOW):
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return render(request, "storefront/promotion_detail.html", ctx)

    token = form.cleaned_data.get("form_token")
    token_key = f"resv_token:{token}" if token else None
    if token_key and not cache.add(token_key, "1", TOKEN_TTL):
        return redirect("storefront-promotion", pk=pk)  # дубль сабмита

    from apps.aggregator import conversions
    from apps.core import attribution
    from apps.orders import delivery_choice, preorder

    found = attribution.resolve(request)

    from . import services as promo_services

    # SH-24: способ получения — тот же разбор, что на чекауте корзины.
    qty = form.cleaned_data["quantity"]
    subtotal_cents = int((promo.new_price or 0) * 100) * qty
    # SHP-2: акция на товар — его вес/размеры решают, какие способы возможны.

    parcel = _promo_parcel(promo, qty)
    choice = delivery_choice.resolve(
        request.POST,
        getattr(request, "tenant", None),
        subtotal_cents,
        parcel=parcel,
        ready=preorder.ready_day(preorder.promo_products(promo)),
    )
    if not choice:
        if token_key:
            cache.delete(token_key)
        messages.error(request, choice.error)
        return render(request, "storefront/promotion_detail.html", ctx)
    # KA-12 E2.7: время самовывоза — тот же разбор, что в корзине.
    from apps.orders import pickup_slots, preorder, refusal
    from apps.orders.services import OutOfStock as OrderOutOfStock

    # выбранное время — обратно в форму при любом отказе ниже
    keys = ("pickup_slot", "pickup_day", "pickup_time")
    ctx["checkout_input"] = {k: request.POST.get(k, "")[:40] for k in keys}

    tenant = getattr(request, "tenant", None)
    slot, slot_capacity, slot_error = pickup_slots.resolve_from_post(
        tenant, request.POST, delivery=choice.delivery, products=preorder.promo_products(promo)
    )
    if slot_error:
        if token_key:
            cache.delete(token_key)
        messages.error(request, slot_error)
        return render(request, "storefront/promotion_detail.html", ctx)
    # FB-30.13: пара «оплата × доставка» несовместима — ошибка, заказ не создаётся.
    from apps.core import payment_methods as _pm

    refused = _pm.pair_refused(
        tenant, request.POST.get("payment", ""), "order", shipping=choice.method
    )
    # ревью: способ доставки, с которым нечем заплатить (скрыт витриной, но ключ можно
    # подставить), — тоже отказ, а не тихий откат к способу без правила
    ctype = _pm.customer_type_of(request.POST.get("customer_type"))
    if not _pm.available(tenant, "order", customer_type=ctype, shipping=choice.method):
        refused = str(_pm.PAIR_REFUSED)
    if refused:
        if token_key:
            cache.delete(token_key)
        messages.error(request, refused)
        return render(request, "storefront/promotion_detail.html", ctx)

    pay_kwargs = _promo_payment_kwargs(request, shipping=choice.method)
    try:
        order = promo_services.purchase(
            promo,
            quantity=qty,
            name=form.cleaned_data["name"],
            email=form.cleaned_data.get("email", ""),
            phone=form.cleaned_data.get("phone", ""),
            # В5 V5-5: заказ по акции всегда «promo» (бейдж 🏷 Aktion в кабинете) —
            # канал раньше перетирал его; канал теперь идёт в статистику каталога.
            source_channel="",
            fulfillment="delivery" if choice.delivery else "pickup",
            shipping_cents=choice.shipping_cents,
            shipping_address=choice.shipping_address,
            shipping_snapshot=delivery_choice.snapshot_for(
                choice, pay_kwargs["payment_method"], tenant
            ),
            # SH-23d: покупка по акции получила способ оплаты и тип покупателя —
            # раньше заказ по акции всегда шёл «payment_method=пусто» и ни Stripe,
            # ни Vorkasse, ни счёт юрлицу к ней не применялись.
            **pay_kwargs,
            pickup_slot=slot,
            pickup_capacity=slot_capacity,
            channel="storefront",  # AIS W4-5d: гейт готовности кассы
        )
    except readiness.SellBlocked:
        if token_key:
            cache.delete(token_key)
        messages.error(request, readiness.NEUTRAL_MESSAGE)
        return render(request, "storefront/promotion_detail.html", ctx)
    except PromoNotEligible:
        # KA-12 PR-5: правило клиента — нейтрально (не подтверждаем, что адрес — наш клиент).
        if token_key:
            cache.delete(token_key)
        messages.error(request, _(NOT_ELIGIBLE_MSG))
        return render(request, "storefront/promotion_detail.html", ctx)
    except OutOfStock:
        if token_key:
            cache.delete(token_key)
        messages.error(request, _("Leider ausverkauft."))
        return render(request, "storefront/promotion_detail.html", ctx)
    except OrderOutOfStock as exc:
        # отказ заказа, а не акции: кончился склад, день недели или срок заказа (FB-34.12)
        if token_key:
            cache.delete(token_key)
        messages.error(request, refusal.text(exc, secret=promo.discount_style == "mystery"))
        return render(request, "storefront/promotion_detail.html", ctx)
    except pickup_slots.SlotFull:
        # purchase атомарен: лимит кампании откатился вместе с заказом.
        if token_key:
            cache.delete(token_key)
        messages.error(
            request,
            _("Dieses Zeitfenster ist gerade voll geworden. Bitte wählen Sie ein anderes."),
        )
        return render(request, "storefront/promotion_detail.html", ctx)

    conversions.count(
        request, "deal", "promo_order", promo, attribution=found, once_key=f"order:{order.pk}"
    )
    return redirect("storefront-order", code=order.reference_code)


def waitlist_join(request, pk):
    """Записать в лист ожидания распроданной акции."""
    promo = get_object_or_404(Promotion, pk=pk, status="active")
    if request.method != "POST" or request.POST.get("website"):
        return redirect("storefront-promotion", pk=pk)
    rl_ident = f"{ratelimit.client_ip(request)}:{pk}"
    if ratelimit.hit("waitlist", rl_ident, limit=RL_LIMIT, window=RL_WINDOW):
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return redirect("storefront-promotion", pk=pk)
    form = WaitlistForm(request.POST)
    if form.is_valid():
        WaitlistEntry.objects.get_or_create(
            promotion=promo,
            email=form.cleaned_data["email"].lower(),
            defaults={"name": form.cleaned_data.get("name", "")},
        )
        messages.success(request, _("Wir benachrichtigen Sie, sobald wieder verfügbar."))
    else:
        messages.error(request, _("Bitte eine gültige E-Mail angeben."))
    return redirect("storefront-promotion", pk=pk)


def product_waitlist_join(request, pk):
    """M2 Boutique: подписка на возврат товара/размера (Warteliste). Гейты — как
    у промо-waitlist: honeypot + rate-limit по IP+товару; идемпотентно."""
    from apps.catalog import waitlist as product_waitlist
    from apps.catalog.models import Product, ProductVariant

    product = get_object_or_404(Product, pk=pk, is_active=True)
    if request.method != "POST" or request.POST.get("website"):
        return redirect(product.get_absolute_url())
    rl_ident = f"{ratelimit.client_ip(request)}:{pk}"
    if ratelimit.hit("waitlist", rl_ident, limit=RL_LIMIT, window=RL_WINDOW):
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return redirect(product.get_absolute_url())
    email = (request.POST.get("email") or "").strip().lower()
    if not email or "@" not in email:
        messages.error(request, _("Bitte eine gültige E-Mail angeben."))
        return redirect(product.get_absolute_url())
    variant = None
    variant_pk = (request.POST.get("variant") or "").strip()
    if variant_pk:
        variant = ProductVariant.objects.filter(pk=variant_pk, product=product).first()
    product_waitlist.join(product, email, variant=variant)
    messages.success(request, _("Wir benachrichtigen Sie, sobald wieder verfügbar."))
    return redirect(product.get_absolute_url())


def product_anprobe_reserve(request, pk):
    """M3 Boutique: Click&Reserve — зарезервировать вещь в примерочную (48 ч,
    без оплаты). Гейты: site_config.anprobe + модуль orders + наличие; honeypot +
    rate-limit как у Warteliste."""
    from django.utils import timezone

    from apps.catalog.models import Product, ProductVariant
    from apps.orders.anprobe import create_anprobe
    from apps.orders.services import OutOfStock as OrderOutOfStock
    from apps.tenants import siteconfig

    product = get_object_or_404(Product, pk=pk, is_active=True)
    if request.method != "POST" or request.POST.get("website"):
        return redirect(product.get_absolute_url())
    cfg = siteconfig.normalize(getattr(request.tenant, "site_config", {}) or {})
    if not cfg.get("anprobe") or not orders_active(request.tenant):
        return redirect(product.get_absolute_url())
    rl_ident = f"{ratelimit.client_ip(request)}:{pk}"
    if ratelimit.hit("anprobe", rl_ident, limit=RL_LIMIT, window=RL_WINDOW):
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return redirect(product.get_absolute_url())
    name = (request.POST.get("name") or "").strip()
    email = (request.POST.get("email") or "").strip().lower()
    if not name or not email or "@" not in email:
        messages.error(request, _("Bitte Name und eine gültige E-Mail angeben."))
        return redirect(product.get_absolute_url())
    variant = None
    variant_pk = (request.POST.get("variant") or "").strip()
    if variant_pk:
        variant = ProductVariant.objects.filter(pk=variant_pk, product=product).first()
    try:
        order = create_anprobe(product=product, variant=variant, name=name, email=email)
    except OrderOutOfStock:
        messages.error(request, _("Leider gerade nicht verfügbar."))
        return redirect(product.get_absolute_url())
    except PromoNotEligible:  # «только новым клиентам»: акция есть, но не для этого адреса
        messages.error(request, _(NOT_ELIGIBLE_MSG))
        return redirect(product.get_absolute_url())
    except OutOfStock:  # лимит АКЦИИ забрали в этот момент — другой класс с тем же именем
        messages.error(request, _("Diese Aktion ist leider ausverkauft."))
        return redirect(product.get_absolute_url())
    from django.utils import formats

    until = formats.date_format(timezone.localtime(order.reserve_expires_at), "d.m.Y H:i")
    messages.success(
        request,
        _("Zurückgelegt bis %(until)s — wir freuen uns auf Sie!") % {"until": until},
    )
    return redirect(product.get_absolute_url())


def reservation_confirmation(request, code):
    # MEDIUM-6: троттлим перебор короткого reference_code.
    if ratelimit.hit(
        "resv_confirm", ratelimit.client_ip(request), limit=QR_RL_LIMIT, window=RL_WINDOW
    ):
        return HttpResponse(status=429)
    res = get_object_or_404(Reservation.objects.select_related("promotion"), reference_code=code)
    return render(request, "storefront/confirmation.html", {"reservation": res})


@csrf_exempt
def unsubscribe(request, token):
    """Отписка от писем по токену.

    SEC-E-L1 (аудит 2026-11-01): GET только показывает кнопку — почтовые сканеры
    (Outlook Safe Links, антиспам) открывают каждую ссылку письма и отписывали людей
    сами. POST отписывает: кнопка на странице и RFC 8058 one-click из почтового клиента
    (`List-Unsubscribe-Post`) — поэтому без CSRF: доказательство — сам токен."""
    customer = Customer.objects.filter(unsubscribe_token=token).first()
    if request.method != "POST":
        from .models import NewsletterTopic

        prefs_url = (
            reverse("storefront-newsletter-preferences", args=[token])
            if customer is not None and NewsletterTopic.objects.filter(is_active=True).exists()
            else ""
        )
        return render(
            request,
            "storefront/unsubscribed.html",
            {"ok": customer is not None, "confirm": customer is not None, "prefs_url": prefs_url},
        )
    if customer is not None and not customer.unsubscribed:
        customer.unsubscribed = True
        customer.save(update_fields=["unsubscribed", "updated_at"])
    return render(request, "storefront/unsubscribed.html", {"ok": customer is not None})


def newsletter_preferences(request, token):
    """NT-B3: «Themen wählen» по ссылке из письма (токен = `unsubscribe_token`).

    GET показывает темы с текущими отметками (без выбора тем — отмечены все). POST сужает
    выбор или отписывает от всего; РАСШИРИТЬ выбор у отписавшегося нельзя без нового
    подтверждения по почте (UWG §7) — для него только «Erneut anmelden»."""
    from . import newsletter
    from .models import CustomerNewsletterTopic

    if ratelimit.hit("news-pref", ratelimit.client_ip(request), limit=60, window=600):
        return render(request, "storefront/newsletter.html", {"state": "error"}, status=429)
    customer = Customer.objects.filter(unsubscribe_token=token).first()
    if customer is None:
        raise Http404
    topics = _active_topics()
    selected = newsletter.selected_topic_ids(customer) or {str(t.pk) for t in topics}
    subscribed = customer.marketing_opt_in and not customer.unsubscribed
    saved = ""
    if request.method == "POST" and subscribed:
        action = request.POST.get("action", "")
        # Ревью NT-B: тем в магазине нет (все выключены) — «Speichern» ничего не делает,
        # отписка только явной кнопкой.
        if action == "all_off":
            customer.unsubscribed = True
            customer.save(update_fields=["unsubscribed", "updated_at"])
            subscribed, saved = False, "off"
        elif topics:
            # только СУЖЕНИЕ: темы, которых у клиента не было, отсюда не добавляются
            wanted = {str(v) for v in request.POST.getlist("thema")} & selected
            if not wanted:
                customer.unsubscribed = True
                customer.save(update_fields=["unsubscribed", "updated_at"])
                subscribed, saved = False, "off"
            else:
                newsletter.set_topics(
                    customer, wanted, source=CustomerNewsletterTopic.SOURCE_PREFERENCES
                )
                selected = newsletter.selected_topic_ids(customer) or {str(t.pk) for t in topics}
                saved = "ok"
    return render(
        request,
        "storefront/newsletter_preferences.html",
        {
            "customer": customer,
            "topics": topics,
            "selected": selected,
            "subscribed": subscribed,
            "saved": saved,
        },
    )


def newsletter_signup(request):
    """G3: подписка на рассылку с Double-Opt-In (UWG §7). POST — создаём/находим
    клиента по e-mail и шлём письмо подтверждения; согласие ставит только
    переход по ссылке из письма."""
    from . import newsletter

    state = "form"
    if request.method == "POST":
        # honeypot — тихо игнорируем ботов (нейтральный вид «отправлено»)
        if request.POST.get("website"):
            return render(request, "storefront/newsletter.html", {"state": "sent"})
        email = (request.POST.get("email") or "").strip().lower()
        name = (request.POST.get("name") or "").strip()
        if "@" not in email:
            return render(request, "storefront/newsletter.html", {"state": "error"})
        # rate-limit по IP: анти-спам (email-бомбинг чужих адресов + неогранич. рост Customer)
        if ratelimit.hit("news", ratelimit.client_ip(request), limit=RL_LIMIT, window=RL_WINDOW):
            return render(request, "storefront/newsletter.html", {"state": "error"})
        customer = Customer.objects.filter(email__iexact=email).order_by("created_at").first()
        if customer is None:
            customer = Customer.objects.create(
                name=name, email=email, created_source=Customer.SOURCE_MANUAL
            )
        # NT-B2: темы из формы (пусто = все); применяются только после клика в письме.
        topics = _topic_choice(request.POST.getlist("thema"))
        subscribed = customer.marketing_opt_in and not customer.unsubscribed
        # полный выбор = «все темы» (ревью NT-B: иначе каждый повтор формы слал DOI)
        active_ids = {str(t.pk) for t in _active_topics()}
        current = newsletter.selected_topic_ids(customer) or active_ids
        same = topics is None or (set(topics) or active_ids) == current
        # нейтральный ответ независимо от статуса (не раскрываем, подписан ли e-mail);
        # уже подтверждённому подписчику с тем же выбором письмо повторно НЕ шлём
        if not subscribed or not same:
            newsletter.send_doi_email(
                customer, base_url=request.build_absolute_uri("/").rstrip("/"), topics=topics
            )
        state = "sent"
    return render(
        request,
        "storefront/newsletter.html",
        {"state": state, "topics": _active_topics()},
    )


def _active_topics():
    from .models import NewsletterTopic

    return list(NewsletterTopic.objects.filter(is_active=True))


def _topic_choice(values):
    """Выбранные в форме темы (строки pk) или None, если в магазине тем нет."""
    active = {str(t.pk) for t in _active_topics()}
    if not active:
        return None
    return sorted({str(v) for v in values} & active)


def newsletter_confirm(request, token):
    """G3: подтверждение Double-Opt-In по подписанной ссылке из письма."""
    from . import newsletter

    customer, topics = newsletter.load_doi(token)
    if customer is None:
        return render(request, "storefront/newsletter.html", {"state": "error"})
    # SEC-E-L1 / UWG §7: согласие — действие человека. GET (сканер ссылок почты) только
    # показывает кнопку; подписку подтверждает POST.
    if request.method != "POST":
        return render(request, "storefront/newsletter.html", {"state": "confirm_ask"})
    from django.db import transaction

    from .models import CustomerNewsletterTopic

    with transaction.atomic():
        newsletter.confirm_opt_in(customer)
        if topics is not None:  # NT-B2: выбор тем из формы (пусто = все)
            newsletter.set_topics(customer, topics, source=CustomerNewsletterTopic.SOURCE_FORM)
    return render(request, "storefront/newsletter.html", {"state": "confirmed"})


def _legal_page(request, title, body):
    return render(request, "storefront/legal.html", {"legal_title": title, "legal_body": body})


def impressum(request):
    # L5: тексты через резолвер LegalDoc (per-locale) с фолбэком на Tenant-поля.
    from apps.core.legal import legal_text

    return _legal_page(request, "Impressum", legal_text(request.tenant, "impressum"))


def privacy(request):
    from apps.core.legal import legal_text

    return _legal_page(request, "Datenschutz", legal_text(request.tenant, "datenschutz"))


def withdrawal(request):
    from apps.core.legal import legal_text

    # C.1: для дистанционной продажи товаров показываем кнопку онлайн-Widerruf.
    return render(
        request,
        "storefront/legal.html",
        {
            "legal_title": "Widerruf",
            "legal_body": legal_text(request.tenant, "widerruf"),
            "show_widerruf_button": bool(getattr(request.tenant, "delivery_enabled", False)),
        },
    )


def shared_preview(request, token):
    """A4: анонимное read-only превью черновика по share-токену.

    Снапшот из cache (фиксирован при выпуске, TTL 7 дней) кладём в сессию
    посетителя под `site_preview_draft` и уводим на `/?preview=1` — штатный
    draft-путь витрины (главная + хром). Правок логики чтения не требуется;
    page-кэш обходится сам (непустая сессия/GET). Нет/истёк → 410.
    """
    draft = cache.get(f"share_preview:{token}")
    if not isinstance(draft, dict):
        return render(
            request,
            "storefront/legal.html",
            {
                "legal_title": _("Link abgelaufen"),
                "legal_body": _(
                    "Diese Vorschau-Ansicht ist abgelaufen oder wurde nicht gefunden. "
                    "Bitten Sie den Absender um einen neuen Link."
                ),
            },
            status=410,
        )
    request.session["site_preview_draft"] = draft
    return redirect("/?preview=1")


def agb(request):
    """E-2/L5: страница AGB — только при заданном тексте (фолбэка нет)."""
    from apps.core.legal import legal_text

    text = legal_text(request.tenant, "agb")
    if not text.strip():
        raise Http404
    return _legal_page(request, "AGB", text)


def withdrawal_form(request):
    """C.1: онлайн-форма Widerruf (§ 312k BGB) — заявление уходит продавцу.

    Доступна всегда (право на отзыв нельзя «спрятать»). honeypot + rate-limit.
    Заявление и копию показываем клиенту; продавцу — письмом (+ inbox-тред, если
    модуль активен), чтобы Widerruf был зафиксирован независимо от настроек.
    """
    tenant = request.tenant
    fields = ("name", "email", "address", "goods", "ordered_at", "order_code")
    if request.method == "POST":
        if request.POST.get("website"):  # honeypot
            return redirect("storefront-withdrawal-form")
        if ratelimit.hit("widerruf", ratelimit.client_ip(request), limit=5, window=600):
            return HttpResponse(status=429)
        data = {k: request.POST.get(k, "").strip()[:500] for k in fields}
        if not (data["name"] and data["goods"]):
            messages.error(request, _("Please enter your name and the goods."))
            return render(request, "storefront/withdrawal_form.html", {"data": data})
        if not _deliver_withdrawal(request, tenant, data):
            # SEC (аудит 2026-11-01): заявление §312k не дошло ни одним каналом — честно
            # говорим об этом, а не показываем «отправлено».
            messages.error(
                request,
                _(
                    "Die Erklärung konnte nicht übermittelt werden. Bitte versuchen Sie es "
                    "erneut oder schreiben Sie uns direkt."
                ),
            )
            return render(request, "storefront/withdrawal_form.html", {"data": data})
        return render(request, "storefront/withdrawal_form.html", {"sent": True, "data": data})
    return render(request, "storefront/withdrawal_form.html", {"data": {}})


def _deliver_withdrawal(request, tenant, data) -> bool:
    """Доставить заявление о Widerruf продавцу: inbox-тред (если активен) + email.
    → дошло ли хотя бы одним каналом (сбои логируются, не глотаются)."""
    delivered = False
    decl = (
        "Widerruf eines Kaufvertrags\n\n"
        f"Hiermit widerrufe ich den Vertrag über den Kauf folgender Waren:\n{data['goods']}\n\n"
        f"Bestellnummer: {data['order_code'] or '—'}\n"
        f"Bestellt/erhalten am: {data['ordered_at'] or '—'}\n"
        f"Name: {data['name']}\n"
        f"E-Mail: {data['email'] or '—'}\n"
        f"Anschrift: {data['address'] or '—'}\n"
    )
    # 1) inbox-тред (бизнес видит в кабинете), если модуль активен.
    if tenant.is_module_active("inbox"):
        try:
            from apps.inbox import services as inbox_services

            inbox_services.start_conversation(
                subject="Widerruf",
                body=decl[:5000],
                name=data["name"],
                email=data["email"],
                phone="",
            )
            delivered = True
        except Exception as exc:  # noqa: BLE001
            logger.warning("widerruf: inbox thread failed: %s", type(exc).__name__)
    # 2) письмо продавцу (фиксирует Widerruf независимо от inbox).
    to = tenant.public_email or tenant.contact_email
    if to:
        try:
            from django.core.mail import send_mail

            send_mail(
                f"Widerruf — {tenant.name}",
                decl,
                getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@example.com"),
                [to],
                fail_silently=False,
            )
            delivered = True
        except Exception as exc:  # noqa: BLE001
            logger.warning("widerruf: mail to merchant failed: %s", type(exc).__name__)
    return delivered


def loyalty_card_qr(request, token):
    """QR карты лояльности: кодирует ссылку начисления штампа в кабинете."""
    if _qr_limited(request):
        return HttpResponse(status=429)
    card = get_object_or_404(LoyaltyCard.objects.select_related("program"), token=token)
    stamp_url = (
        request.build_absolute_uri(reverse("promotions:loyalty-stamp", args=[card.program_id]))
        + "?card="
        + str(card.token)
    )
    buf = io.BytesIO()
    segno.make(stamp_url, error="m").save(buf, kind="svg", scale=6, border=2)
    return HttpResponse(buf.getvalue(), content_type="image/svg+xml")


def sitemap_xml(request):
    """Sitemap витрины (Track B5): главная + активные акции, абсолютные URL хоста.

    Без django.contrib.sitemaps (мульти-тенант: домен берём из request, не из
    Sites). Простой и тестируемый XML.
    """
    from xml.sax.saxutils import escape

    if getattr(getattr(request, "tenant", None), "is_demo", False):
        urls = []  # T-8.26: демо-витрина noindex → пустой sitemap
    else:
        urls = [request.build_absolute_uri(reverse("storefront-home"))]
    urls += [
        request.build_absolute_uri(reverse("storefront-promotion", args=[pk]))
        for pk in Promotion.objects.filter(status="active").values_list("pk", flat=True)
    ]
    # Каталог витрины (Track C1).
    from apps.catalog.models import Product

    # KAT-3: в sitemap — канонический SEO-URL товара (get_absolute_url; без
    # слага — uuid-фолбэк); select_related — slug категории без N+1.
    sm_products = list(Product.objects.filter(is_active=True).select_related("category"))
    if sm_products:
        urls.append(request.build_absolute_uri(reverse("storefront-products")))
        # KAT-1: страницы категорий — посадочные для non-brand запросов
        # («Käse Hilden»); только категории с активными товарами.
        from apps.catalog.models import Category

        urls += [
            request.build_absolute_uri(reverse("storefront-category", args=[cslug]))
            for cslug in Category.objects.filter(is_active=True, products__is_active=True)
            .distinct()
            .values_list("slug", flat=True)
        ]
        urls += [request.build_absolute_uri(p.get_absolute_url()) for p in sm_products]
    # CM-1: блог — свежий контент для локального SEO (только при активном модуле).
    tenant = getattr(request, "tenant", None)
    if tenant is not None and tenant.is_module_active("blog"):
        from apps.events.models import BlogPost

        blog_slugs = list(BlogPost.objects.filter(is_published=True).values_list("slug", flat=True))
        if blog_slugs:
            urls.append(request.build_absolute_uri(reverse("storefront-blog")))
            urls += [
                request.build_absolute_uri(reverse("storefront-blog-post", args=[slug]))
                for slug in blog_slugs
            ]
    # MT-1: тур-продукты — самостоятельные посадочные страницы (модуль events).
    if tenant is not None and tenant.is_module_active("events"):
        from apps.events.models import Tour

        tour_slugs = list(Tour.objects.filter(is_published=True).values_list("slug", flat=True))
        if tour_slugs:
            urls.append(request.build_absolute_uri(reverse("storefront-tours")))
            urls += [
                request.build_absolute_uri(reverse("storefront-tour", args=[slug]))
                for slug in tour_slugs
            ]
    body = "".join(f"<url><loc>{escape(u)}</loc></url>" for u in urls)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{body}</urlset>"
    )
    return HttpResponse(xml, content_type="application/xml")


def robots_txt(request):
    """robots.txt витрины: всё открыто + ссылка на sitemap (Track B5).

    SEO-3b: если владелец выключил ИИ-индексацию (site_config["seo"]["allow_ai"]
    == False) — добавляем Disallow для известных AI-краулеров (GEO-контроль)."""
    tenant = getattr(request, "tenant", None)
    if getattr(tenant, "is_demo", False):
        # T-8.26: витрина демо-бизнеса вне индекса через <meta noindex>; robots остаётся
        # Allow (Disallow спрятал бы от робота сам noindex), но без Sitemap.
        return HttpResponse("User-agent: *\nAllow: /\n", content_type="text/plain")
    sitemap = request.build_absolute_uri(reverse("storefront-sitemap"))
    body = f"User-agent: *\nAllow: /\nSitemap: {sitemap}\n"
    cfg = tenant.site_config if isinstance(getattr(tenant, "site_config", None), dict) else {}
    if (cfg.get("seo") or {}).get("allow_ai") is False:
        from apps.core.seo import AI_CRAWLERS

        body += "\n" + "".join(f"\nUser-agent: {bot}\nDisallow: /\n" for bot in AI_CRAWLERS)
    return HttpResponse(body, content_type="text/plain")


def llms_txt(request):
    """SEO-3c: llms.txt — краткое машиночитаемое описание бизнеса для AI-ассистентов
    (GEO). Имя, город, описание, разделы витрины + ключевые ссылки. Ошибки внутри
    гасим (страница-обвязка не должна ронять; всегда отдаём хотя бы имя)."""
    from django.urls import NoReverseMatch

    tenant = getattr(request, "tenant", None)
    if tenant is None:
        return HttpResponse("", content_type="text/plain; charset=utf-8")
    cfg = tenant.site_config if isinstance(getattr(tenant, "site_config", None), dict) else {}
    base = request.build_absolute_uri("/").rstrip("/")
    lines = [f"# {tenant.name}", ""]
    desc = (cfg.get("hero_text") or cfg.get("about_text") or "").strip()
    if desc:
        lines += ["> " + " ".join(desc.split()), ""]
    if (getattr(tenant, "city", "") or "").strip():
        lines += [f"Standort: {tenant.city}", ""]
    try:
        from apps.core import modules

        sections = []
        for spec in modules.active_modules(tenant):
            if not spec.storefront_landing:
                continue
            try:
                url = base + reverse(spec.storefront_landing)
            except NoReverseMatch:
                continue
            sections.append(f"- [{spec.storefront_label or spec.label_de}]({url})")
        if sections:
            lines += ["## Angebot", *sections, ""]
    except Exception:  # noqa: BLE001 — обвязка не должна ронять llms.txt
        pass
    lines += ["## Seiten", f"- [Startseite]({base}/)"]
    body = "\n".join(lines) + "\n"
    return HttpResponse(body, content_type="text/plain; charset=utf-8")


def product_feed_xml(request):
    """Product-feed (M23b): Google Merchant / Meta Commerce RSS по активным товарам.

    Публичный URL на субдомене бизнеса; площадки тянут по расписанию. Домен —
    из request (мульти-тенант). Без фото/идентификатора товар всё равно в фиде.
    """
    from apps.catalog.feed import build_google_feed
    from apps.catalog.models import Product

    products = (
        Product.objects.filter(is_active=True)
        .select_related("category")  # KAT-3: SEO-link в фиде без N+1
        .defer("structure", "category__structure")  # FB-33 M6b1b (§6.4): копии — в TOAST
        .prefetch_related("variants")
        .order_by("-created_at")
    )
    tenant = getattr(request, "tenant", None)
    name = getattr(tenant, "name", "") or "Shop"
    xml = build_google_feed(
        products=products,
        title=name,
        link=request.build_absolute_uri(reverse("storefront-home")),
        description=_("Products from %(name)s") % {"name": name},
        product_url=lambda p: request.build_absolute_uri(p.get_absolute_url()),
        absolutize=request.build_absolute_uri,
    )
    return HttpResponse(xml, content_type="application/xml")


MERCHANT_FEED_RATE_LIMIT = 30  # запросов в час с одного IP: Google тянет фид раз в сутки
MERCHANT_FEED_RATE_WINDOW = 3600
MERCHANT_FEED_MIN_TOKEN = 32  # короче — не принимаем даже совпадающий (ручная правка конфига)


def _merchant_feed_state() -> dict | None:
    """Состояние фида канала Google Business Profile (токен расшифрован строго) или None."""
    from apps.publishing import merchant
    from apps.publishing.models import Channel

    channel = Channel.objects.filter(type=Channel.GOOGLE_BUSINESS).first()
    return merchant.feed_state(channel) if channel else None


def _merchant_feed_guard(request, token):
    """Общая защита адресов Merchant Center: (состояние, None) или (None, ответ 429/404).

    Лимит ДО проверки токена и ОДИН счётчик на оба фида — перебор адреса не получает
    двойной бюджет. Сравнение — постоянное по времени."""
    import hmac

    tenant = getattr(request, "tenant", None)
    schema = getattr(tenant, "schema_name", "") or "-"
    if ratelimit.hit(
        "merchant-feed",
        f"{schema}:{ratelimit.client_ip(request)}",
        limit=MERCHANT_FEED_RATE_LIMIT,
        window=MERCHANT_FEED_RATE_WINDOW,
    ):
        return None, HttpResponse(status=429)
    state = _merchant_feed_state()
    stored = state["token"] if state else None
    if not (
        isinstance(stored, str)
        and len(stored) >= MERCHANT_FEED_MIN_TOKEN
        and isinstance(token, str)
        and hmac.compare_digest(stored.encode(), token.encode())
    ):
        return None, HttpResponse(status=404)  # без шаблона 404: адрес дёргают роботы
    return state, None


def _merchant_feed_response(request, xml: str):
    """ETag/304 + заголовки секретного адреса (ни в поиск, ни в общие кэши)."""
    import hashlib

    etag = '"' + hashlib.sha256(xml.encode()).hexdigest()[:32] + '"'
    sent = {
        t.strip().removeprefix("W/") for t in request.headers.get("If-None-Match", "").split(",")
    }
    response = (
        HttpResponse(status=304)
        if etag in sent
        else HttpResponse(xml, content_type="application/xml; charset=utf-8")
    )
    response["ETag"] = etag
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Cache-Control"] = "private, no-cache"
    response.no_store = True
    return response


def merchant_feed_xml(request, token):
    """M23b.1: фид товаров для Google Merchant Center по секретному адресу (план
    docs/m23b-merchant-feed-plan-2026-10-18.md, В-1).

    Неизвестный токен — 404; выключенный фид — пустой валидный фид (Google снимет товары
    быстрее, чем после 404). В фиде только товары, прошедшие `catalog.google.eligibility`."""
    from apps.catalog import google
    from apps.catalog.feed import build_google_feed, merchant_shipping

    state, denied = _merchant_feed_guard(request, token)
    if denied:
        return denied
    name = getattr(getattr(request, "tenant", None), "name", "") or "Shop"
    products = google.merchant_products() if state["enabled"] else []
    xml = build_google_feed(
        shipping=merchant_shipping(request.tenant) if products else [],  # SHP-6
        products=products,
        title=name,
        link=request.build_absolute_uri(reverse("storefront-home")),
        description=_("Products from %(name)s") % {"name": name},
        product_url=lambda p: request.build_absolute_uri(p.get_absolute_url()),
        absolutize=request.build_absolute_uri,
        merchant=True,
    )
    return _merchant_feed_response(request, xml)


def merchant_local_xml(request, token):
    """M23b.3: фид наличия в магазине для Merchant Center (те же id, что в фиде товаров).

    Пустой валидный фид, пока фид выключен или не задан код магазина (адрес уже может
    стоять в Merchant Center — пустой фид снимает наличие чище, чем 404)."""
    from apps.catalog import google
    from apps.catalog.feed import build_local_inventory_feed

    state, denied = _merchant_feed_guard(request, token)
    if denied:
        return denied
    store_code = state["store_code"] if state["enabled"] else ""
    # SHP-6: «в наличии в магазине рядом» — только когда покупатель может забрать сам
    from apps.orders import shipping as _shipping

    if store_code and not any(m.kind == "pickup" for m in _shipping.methods(request.tenant)):
        store_code = ""
    name = getattr(getattr(request, "tenant", None), "name", "") or "Shop"
    xml = build_local_inventory_feed(
        products=google.merchant_products() if store_code else [],
        store_code=store_code,
        title=name,
        link=request.build_absolute_uri(reverse("storefront-home")),
        description=_("Products from %(name)s") % {"name": name},
    )
    return _merchant_feed_response(request, xml)


def _promo_payment_kwargs(request, shipping=None):
    """SH-23d: платёжные поля покупки по акции из POST (общий реестр + Р-2/Р-4)."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.core import payment_methods as _pm

    tenant = getattr(request, "tenant", None)
    ctype = _pm.customer_type_of(request.POST.get("customer_type"))
    method = _pm.normalize(
        request.POST.get("payment"), tenant, "order", customer_type=ctype, shipping=shipping
    )
    days = _pm.hold_days(tenant, method)
    return {
        "payment_method": method,
        "customer_type": ctype,
        "billing_company": request.POST.get("billing_company", "").strip()[:200],
        "billing_vat_id": request.POST.get("billing_vat_id", "").strip()[:30],
        "payment_due_at": (timezone.now() + timedelta(days=days)) if days else None,
    }


def _pm_picker(tenant):
    """SH-23d: контекст пикера оплаты для детали акции (общий реестр)."""
    from apps.core import payment_methods as _pm

    return _pm.picker_context(tenant, "order")
