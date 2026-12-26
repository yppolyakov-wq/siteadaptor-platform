"""Кабинет владельца: акции (CRUD + переходы статусов) и брони (управление).

Статусы акций двигаем только через PromotionSM; брони — через services
(confirm/fulfill/cancel) поверх ReservationSM. Все вьюхи требуют логина.
"""

import logging
import re

import stripe
from django.conf import settings as dj_settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import translation
from django.utils.formats import number_format
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from apps.catalog.images import (
    append_photos,
    fresh_photos,
    gallery_primary,
    gallery_remove,
    save_product_image,
)
from apps.core import owner_login
from apps.core.documents import document_language
from apps.core.fsm import IllegalTransition
from apps.core.permissions import has_perm
from apps.loyalty.models import LoyaltyCard, LoyaltyProgram, Voucher
from apps.promotions import channels as promo_channels

from . import limits, reference_price, services
from .forms import LoyaltyProgramForm, PromotionForm, VoucherCreateForm
from .models import Customer, Promotion, Reservation
from .poster import build_shop_poster_pdf
from .presets import preset_initial, presets_for
from .state_machine import PromotionSM

PROMO_STATUSES = ["draft", "scheduled", "active", "paused", "ended", "archived"]
RESERVATION_STATUSES = ["pending", "confirmed", "fulfilled", "cancelled", "expired"]
# T-8.4: «↻ Wiederholen» — у прошлых акций (то же предложение, новый срок).
REPEATABLE_STATUSES = ("ended", "archived", "paused")

logger = logging.getLogger(__name__)


def _bump_storefront(request):
    """Сброс кэша витрины тенанта — правка сразу видна на публичной."""
    schema = getattr(getattr(request, "tenant", None), "schema_name", None)
    if schema:
        from apps.core.pagecache import bump_storefront_cache

        bump_storefront_cache(schema)


@login_required
@require_POST
def promotion_inline_edit(request):
    """Инлайн-правка акции на канве — тонкий алиас единого диспетчера (UC2-4).

    Контракт/URL прежние: JSON {pk, field, value}; семантика — декларация
    INLINE_REGISTRY["promotion"]: title → i18n['de'] (пустым нельзя, БЕЗ bump —
    как раньше), price_override/compare_at_price (Decimal), discount_percent
    (0..100, 0 → очистить), ends_at (ISO → aware). Поля движка
    (status/available_quantity) в реестре НЕТ — анти-оверселл-гейт цел."""
    from apps.core.inline_edit import dispatch

    return dispatch(request, "promotion")


@login_required
@require_POST
def promotion_photo_edit(request):
    """UE3-2: править галерею АКЦИИ прямо на канве витрины (multipart).

    POST: pk, op ∈ {replace, add, remove}, image_id (replace/remove), image
    (файл для replace/add). Реюз catalog.images.apply_gallery_op (Pillow +
    storage + primary-логика; folder="promotions" — как _handle_promo_uploads).
    Фолбэк карточки на фото товара цел: primary_image решает сама (пустая
    галерея акции → фото товара; replace в пустую добавляет главное).
    Сброс кэша витрины. Только владелец. 204; ошибка — JSON {"error"} 400 (29b).
    """
    from django.db import transaction
    from django.http import HttpResponseBadRequest

    from apps.catalog.images import apply_gallery_op, photo_error

    pk = request.POST.get("pk")
    op = request.POST.get("op", "replace")
    image_id = request.POST.get("image_id", "")
    uploaded = request.FILES.get("image")
    if not pk:
        return HttpResponseBadRequest()
    try:
        # Блокируем строку на время read-modify-write JSON-поля images (lost update).
        with transaction.atomic():
            promo = Promotion.objects.select_for_update().get(pk=pk)
            promo.images = apply_gallery_op(
                promo.images, op=op, image_id=image_id, uploaded=uploaded, folder="promotions"
            )
            promo.save(update_fields=["images", "updated_at"])
    except Promotion.DoesNotExist:
        return HttpResponseBadRequest()
    except (ValidationError, ValueError) as exc:
        return photo_error(exc)  # FB-33 29b: причина владельцу JSON-ом
    _bump_storefront(request)
    return HttpResponse(status=204)


# подписи для кнопок переходов акции
# X6-3: подписи переходов были ГОЛЫМИ английскими литералами — на немецком
# экране кабинета печатались как есть (и не переводились на 5 локалей).
_PROMO_ACTION_LABELS = {
    "scheduled": gettext_lazy("Einplanen"),
    "active": gettext_lazy("Jetzt aktivieren"),
    "paused": gettext_lazy("Pausieren"),
    "ended": gettext_lazy("Beenden"),
    "archived": gettext_lazy("Archivieren"),
}

# X6-3 (ловушка черновика): статус показывали сырым кодом («draft»), и владелец
# не понимал, почему созданная акция не видна клиентам.
# Ревью 2026-08-19: единственный источник подписей — choices модели, иначе
# словарь-сателлит расходится с экранами (аналитика печатала сырой код).
PROMO_STATUS_LABELS = dict(Promotion.STATUSES)


def promo_status_label(status: str):
    return PROMO_STATUS_LABELS.get(status, status)


def _promo_actions(promo):
    """Доступные переходы акции как [(target, label)]."""
    return [
        (t, _PROMO_ACTION_LABELS.get(t, t)) for t in PromotionSM().allowed_targets(promo.status)
    ]


def _handle_promo_uploads(request, promo) -> None:
    """Сохраняет загруженные файлы в promo.images (FileRef-envelope)."""
    files = request.FILES.getlist("images")
    if not files:
        return
    has_primary = any(img.get("is_primary") for img in promo.images or [])
    refs = []
    for f in files:
        try:
            ref = save_product_image(f, is_primary=not has_primary, folder="promotions")
        except ValidationError as exc:
            messages.error(request, f"{f.name}: {'; '.join(exc.messages)}")
            continue
        has_primary = True
        refs.append(ref)
    append_photos(promo, refs)


@login_required
def promotion_list(request):
    # T-8.4: счётчики под акцией — отложили · выдано (одним annotate, без N+1).
    promos = (
        Promotion.objects.select_related("product")
        .annotate(
            n_held=Count(
                "reservations",
                filter=Q(reservations__status__in=["pending", "confirmed", "fulfilled"]),
                distinct=True,
            ),
            n_handed=Count(
                "reservations", filter=Q(reservations__status="fulfilled"), distinct=True
            ),
            # T-8.3: купоны акции — выдано / погашено (distinct: join с резервами)
            n_coupons=Count("coupons", distinct=True),
            n_coupons_used=Count("coupons", filter=Q(coupons__used_count__gt=0), distinct=True),
        )
        .all()
    )
    status = request.GET.get("status", "")
    if status:
        promos = promos.filter(status=status)

    # D2.2: вход в self-serve featured из списка — бейдж «beworben bis …» /
    # «Bewerben ★» на active-акциях (один public-запрос по листингам).
    from apps.billing import featured as billing_featured

    featured_enabled = billing_featured.is_enabled()
    from apps.core.pagination import paginate_queryset

    # KA-12 E10 (L-2): страницами — счётчики, §11-цены и бейджи featured считаются
    # только по видимой странице (раньше — по всем акциям разом, без предела).
    page = paginate_queryset(promos, page_raw=request.GET.get("seite"))
    promos = page.items
    # SF-7: цена сравнения (§11 PAngV) — батчем, список показывает «statt» и подсказку.
    from . import reference_price

    reference_price.attach(promos)
    if featured_enabled and promos:
        from django.db import connection
        from django.utils import timezone as tz

        from apps.aggregator.models import AggregatorListing

        until_by_uuid = dict(
            AggregatorListing.objects.filter(
                tenant_schema=connection.schema_name,
                promo_uuid__in=[p.id for p in promos],
            ).values_list("promo_uuid", "featured_until")
        )
        now = tz.now()
        for p in promos:
            until = until_by_uuid.get(p.id)
            p.featured_until_agg = until
            p.is_featured_agg = bool(until and until > now)

    # X6-3: человеческая подпись статуса на строке (сырой код «draft» ни о чём
    # не говорит владельцу — исследование 2026-08-18 §3, «ловушка черновика»).
    for p in promos:
        p.status_label = promo_status_label(p.status)
    return render(
        request,
        "promotions/promotion_list.html",
        {
            "promotions": promos,
            "page": page,
            # X6-3: фильтр показывал сырые коды статусов — даём подписи.
            "statuses": [(st, promo_status_label(st)) for st in PROMO_STATUSES],
            "status": status,
            # T-8.4: «3 von 5 aktiv» — только на бесплатной лёгкой ступени (Р-5).
            "limit_usage": limits.usage(getattr(request, "tenant", None)),
            "contact_email": limits.contact_email(),
            "repeatable": REPEATABLE_STATUSES,
            # Д1 (T-8.10c): «Was heute starten?» — в лёгком кабинете это и есть главная.
            "today_suggestions": _today_card(request),
            **owner_login.pending_context(request),  # T-8.5: «E-Mail bestätigen»
            "featured_enabled": featured_enabled,
            "nav": "promotions",
            # VF-20b: перекрёстный вход в Кампании (соседняя задача — «разослать
            # персональные коды»). Гейт по модулю кампаний (crm) — fail-closed,
            # иначе ссылка вела бы в 404 гейта путей.
            "campaigns_active": bool(
                getattr(request, "tenant", None) and request.tenant.is_module_active("crm")
            ),
            "promo_layout": _promo_layout(request),  # DL-16.2 A3
            # DL-20: шаблон страницы КАЖДОЙ группы (модели группы нет — ключ словаря
            # site_config["promo_groups"] совпадает с ключом фасета `?gruppe=`).
            "promo_group_rows": _promo_group_rows(request),
            # DL-21.2: шаблон обзорной страницы /aktionen/.
            # T-8.23c: лёгкий кабинет — карточки вместо таблицы, без настроек витрины.
            "lite": _lite(request),
            # T-8.23c: открытые резервы — продавец видит их прямо на экране акций.
            "open_reservations": (
                Reservation.objects.filter(status__in=open_reservation_statuses()).count()
                if _lite(request)
                else 0
            ),
        },
    )


def _public_url(request, path: str) -> str:
    """T-8.25: ссылка наружу (QR, флаер, плакат, «Fertig») — на ОСНОВНОЙ адрес витрины:
    свой домен, если подтверждён; иначе текущий хост (поддомен)."""
    from apps.tenants.hosts import primary_custom_domain, public_base_url

    tenant = getattr(request, "tenant", None)
    if tenant is not None and primary_custom_domain(tenant):
        return public_base_url(tenant) + path
    return request.build_absolute_uri(path)


def _lite(request) -> bool:
    from apps.core import lite_cabinet

    return lite_cabinet.is_lite_request(request)


def _promo_group_rows(request):
    """DL-20: живые группы владельца + выбранный шаблон страницы каждой.

    Список строится по САМИМ акциям, а не по словарю настроек: группа —
    свободный текст, и запись, осиротевшая после переименования, не должна
    показываться владельцу как существующая группа.
    """
    from apps.tenants import siteconfig

    raw = getattr(getattr(request, "tenant", None), "site_config", None)
    raw = raw if isinstance(raw, dict) else {}
    saved = siteconfig.normalize_promo_groups(raw.get("promo_groups"))
    names = sorted(
        {g for g in Promotion.objects.exclude(group="").values_list("group", flat=True) if g}
    )
    return [{"name": g, "style": saved.get(g, "")} for g in names]


def _promo_layout(request) -> str:
    from apps.tenants import siteconfig

    raw = getattr(getattr(request, "tenant", None), "site_config", None)
    raw = raw if isinstance(raw, dict) else {}
    return siteconfig.normalize_promo_layout(raw.get("promo_layout"))


def _promo_type_rows(request, card_items=None):
    """PT-5: строки экрана «Aktionstypen» — свои рубрики + встроенные механики.

    Обе половины оси в ОДНОМ списке (решение владельца Р-1). Свои строятся по
    живым акциям, а не по словарю настроек: рубрика — свободный текст, и запись,
    осиротевшая после переименования, не должна выглядеть существующим типом.
    Встроенные — только те, у которых есть акции (правило STU-9).
    """
    from django.db.models import Count

    from apps.tenants import siteconfig

    from . import promo_types

    raw = getattr(getattr(request, "tenant", None), "site_config", None)
    raw = raw if isinstance(raw, dict) else {}
    saved = siteconfig.normalize_promo_groups(raw.get("promo_groups"))
    active = Promotion.objects.filter(status="active")

    rows = []
    counts = {
        row["group"]: row["n"]
        for row in active.exclude(group="").order_by().values("group").annotate(n=Count("pk"))
    }
    for name in sorted(counts):
        rows.append({"key": name, "label": name, "count": counts[name], "builtin": False})
    for key in promo_types.live_builtin_keys(active):
        rows.append(
            {
                "key": key,
                "label": str(promo_types.builtin_label(key)),
                "hint": str(promo_types.builtin_hint(key)),
                "count": promo_types.apply_type(active, key).count(),
                "builtin": True,
            }
        )
    from .group_styles import GROUP_PAGE_STYLES

    style_labels = {key: label for key, label, _hint in GROUP_PAGE_STYLES}
    _norm = siteconfig.normalize(raw)
    if card_items is None:
        card_items, _card_inherit = _type_card_items(_norm)
    card_labels = {key: label for key, label, _hint in card_items}
    from apps.core import detail_parts, object_structure

    from .models import PromoGroupPage

    # FB-33 M6c2b (отложенное 18b2): строки страниц групп — одним запросом; вид группы со своей
    # копией читается из копии (`object_structure.page` → `detail_parts.page_config`)
    group_pages = {
        page.key: page for page in PromoGroupPage.objects.filter(key__in=[r["key"] for r in rows])
    }
    for row in rows:
        settings = promo_types.settings_for(saved, row["key"])
        layout = settings.get("layout") or {}
        row["style"] = settings.get("style", "")
        # FB-31.7 B1b-2: шаблон типа — в «Seitenaufbau» (своя схема группы)
        host = siteconfig.promo_group_host(row["key"])
        row["schema_url"] = (
            f"{reverse('site-schema')}?{urlencode({'seite': f'promo_group@{host}'})}"
            if host
            else ""
        )
        row["card"] = settings.get("card", "")
        row["mode"] = "slider" if layout.get("scroll") else "grid"
        row["cols"] = layout.get("cols") or ""
        row["rows"] = layout.get("rows") or ""
        row["has_layout"] = bool(layout)
        # SP-7: подписи текущего выбора — для строки-сводки свёрнутого типа.
        # ревью B3b: подпись — по тому, что видит посетитель (строки схемы группы), а не по
        # старому коду `promo_groups[*].style`, который витрина больше не читает
        from apps.core import page_parts as _pp

        from . import promo_parts as _promo_parts

        group_page = group_pages.get(row["key"])
        own_page = (
            object_structure.page(_norm, "promo_group", group_page)
            if group_page is not None
            else None
        )
        _view = _pp.legacy_code(
            _promo_parts.PROMO_GROUP,
            _promo_parts.group_parts(
                detail_parts.page_config(_norm, own_page), row["key"], own_page
            ),
        )
        row["style_label"] = style_labels.get(_view, "")
        row["card_label"] = str(card_labels.get(row["card"], ""))
    return rows


def _type_card_items(cfg: dict) -> tuple[list[tuple[str, str, str]], dict]:
    """PT-5.1 (вариант B, решение владельца 2026-12-13): плитки «Kartenform» экрана типов —
    словами окна блока (23w). Пустой ключ — наследование «Wie im Design (X)», X — действующая
    форма Design; `card_forms.STANDARD` — базовая форма платформы мимо Design; дальше реестр.
    Наследование (ключ, подпись, ссылка) — из `block_card.design_inherit`, одной точки с окном.
    Реестр и общий пикер не меняются: на экране Design пустой ключ и есть «Standard».
    `cfg` — нормализованный site_config; возвращает (плитки, {key, label, source, link})."""
    from apps.core import block_card, card_forms

    inherit = block_card.design_inherit(cfg, "promotions")
    registry = card_forms.forms_for(card_forms.PROMO)
    base_hint = next((str(h) for k, _l, h in registry if k == ""), "")
    items = [
        ("", f"{inherit['source']} ({inherit['label']})", ""),
        (card_forms.STANDARD, str(_("Standard")), base_hint),
        *((k, str(lab), str(h)) for k, lab, h in registry if k),
    ]
    return items, inherit


@login_required
def promo_type_list(request):
    """PT-5: «Aktionstypen» — управление ОСЬЮ типов акции в одном месте.

    До волны настройка типа была одна (шаблон страницы) и пряталась в ящике
    `<details>` на списке акций. Решение владельца Р-3 добавило к типу раскладку,
    режим «сетка/лента» и форму карточки — четыре оси уже не строка в ящике,
    поэтому у них свой экран.
    """
    from apps.tenants import siteconfig

    raw = getattr(getattr(request, "tenant", None), "site_config", None)
    card_items, card_inherit = _type_card_items(
        siteconfig.normalize(raw if isinstance(raw, dict) else {})
    )
    return render(
        request,
        "promotions/promo_type_list.html",
        {
            "nav": "promo-types",
            "rows": _promo_type_rows(request, card_items=card_items),
            "card_forms": card_items,
            "card_inherit": card_inherit,
        },
    )


# Оси раскладки типа, которыми управляет экран «Aktionstypen» (остальные — переносятся).
_TYPE_SCREEN_AXES = ("scroll", "preset", "cols", "rows")


@login_required
@require_POST
def promo_type_save(request):
    """PT-5: targeted-write настроек типов — остальной site_config цел (W9-3).

    Поля приходят с ключом типа в ИМЕНИ (`style:<ключ>`, `card:<ключ>`,
    `mode:<ключ>`, `cols:<ключ>`, `rows:<ключ>`) — модели типа нет, ключ это
    то же плоское значение, что у фасета `?gruppe=`. Пустая настройка = записи
    в словаре нет (presence-minimal, golden-эталоны целы).
    """
    from apps.core.config_write import put, update_config
    from apps.tenants import siteconfig

    from . import promo_types

    keys = {
        name.split(":", 1)[1].strip()
        for name in request.POST
        if name.split(":", 1)[0] in ("style", "card", "mode", "cols", "rows") and ":" in name
    }

    def mutate(row):
        types = dict(siteconfig.normalize_promo_groups(row.site_config.get("promo_groups")))
        for key in keys:
            if not key:
                continue
            # Прежнее значение: строка (легаси) или словарь — разбирает реестр типов.
            entry = dict(promo_types.settings_for(types, key))
            # Инвариант W0: ось правится ТОЛЬКО когда её поле реально пришло. Форма
            # экрана шлёт все пять на каждую строку, но безусловная запись значила бы,
            # что частичный POST (чужая форма, будущий инлайн-контрол) молча стирает
            # оси, которых в нём нет, — класс дефектов, на котором проект уже горел.
            # FB-31.7 B1b-2: шаблон страницы типа — строками его схемы в «Seitenaufbau»; поле
            # `style:` экран больше не шлёт, а пришедшее (старая вкладка, чужая форма) не пишется
            if f"card:{key}" in request.POST:
                entry["card"] = (request.POST.get(f"card:{key}") or "").strip()
            layout_fields = [f"{name}:{key}" for name in ("mode", "cols", "rows")]
            if any(name in request.POST for name in layout_fields):
                mode = (request.POST.get(f"mode:{key}") or "").strip()
                cols = (request.POST.get(f"cols:{key}") or "").strip()
                rows = (request.POST.get(f"rows:{key}") or "").strip()
                managed: dict = {}
                if mode == "slider":
                    managed["scroll"] = True
                if cols.isdigit():
                    managed["preset"] = f"cols{max(1, min(6, int(cols)))}"
                    managed["cols"] = max(1, min(6, int(cols)))
                if rows.isdigit() and int(rows):
                    managed["rows"] = max(1, min(6, int(rows)))
                if managed:
                    # LB-1b (W0): оси, которых у экрана нет (темп ленты, планшет, хвост),
                    # переносятся как были — их задаёт пилюля охвата блока «Liste», и
                    # пересборка раскладки из трёх полей экрана молча стирала бы их.
                    prev = entry.get("layout") if isinstance(entry.get("layout"), dict) else {}
                    layout = {k: v for k, v in prev.items() if k not in _TYPE_SCREEN_AXES}
                    layout.update(managed)
                    entry["layout"] = layout
                else:
                    entry.pop("layout", None)
            types[key] = entry
        put(row.site_config, siteconfig.normalize_promo_groups(types), "promo_groups")

    update_config(request.tenant, mutate)
    messages.success(request, _("Aktionstypen gespeichert."))
    return redirect("promotions:promo-type-list")


# C2: цели QR-печатки — (url-name, модуль-гейт, заголовок, подпись). Невалидная/
# неактивная цель падает на витрину (home). Канал атрибуции остаётся schaufenster.
_POSTER_TARGETS = {
    "home": ("storefront-home", "", None, None),
    "termin": (
        "storefront-termin",
        "booking",
        gettext_lazy("Scan & book an appointment"),
        gettext_lazy("Pick a free slot and book in 30 seconds — with your phone."),
    ),
    "sortiment": (
        "storefront-products",
        "catalog",
        gettext_lazy("Scan & order"),
        gettext_lazy("Browse our range and order right away — with your phone."),
    ),
    "unterkunft": (
        "storefront-unterkunft",
        "stays",
        gettext_lazy("Scan & book a room"),
        gettext_lazy("Check availability and book right away — with your phone."),
    ),
    "veranstaltung": (
        "storefront-events",
        "events",
        gettext_lazy("Scan & grab tickets"),
        gettext_lazy("See upcoming events and book tickets."),
    ),
}


@login_required
def shop_poster_pdf(request):
    """A4-постер с QR для печати (Track B4 + C2). Кабинет — на субдомене
    бизнеса, поэтому адрес берём с того же хоста. ?ziel= выбирает цель QR
    (меню/бронь/номера/события; гейт по модулям), цвет — фирменный."""
    tenant = getattr(request, "tenant", None)
    business_name = getattr(tenant, "name", "") or "Unser Shop"
    ziel = request.GET.get("ziel", "home")
    if ziel not in _POSTER_TARGETS:  # мусор → витрина (и в имени файла тоже)
        ziel = "home"
    url_name, module, headline, subline = _POSTER_TARGETS[ziel]
    if module and (tenant is None or not tenant.is_module_active(module)):
        ziel, (url_name, module, headline, subline) = "home", _POSTER_TARGETS["home"]
    target_url = _public_url(request, reverse(url_name))  # T-8.25: основной адрес
    # I18N-7b: постер печатает владелец — язык кабинета или явный `?lang=`
    # (напр. турецкий постер для турецкого квартала).
    with translation.override(document_language(request)):
        pdf = build_shop_poster_pdf(
            business_name,
            target_url,
            headline=str(headline) if headline else None,
            subline=str(subline) if subline else None,
            accent_hex=getattr(tenant, "primary_color", "") or "",
        )
    resp = HttpResponse(pdf, content_type="application/pdf")
    slug = getattr(tenant, "slug", "") or "shop"
    resp["Content-Disposition"] = f'attachment; filename="schaufenster-poster-{slug}-{ziel}.pdf"'
    return resp


def _promo_i18n_groups(form, request):
    """Ф1: группы i18n-полей акции (title/description) для переключателя языка формы."""
    from apps.core.i18n_input import i18n_form_groups

    ctx = i18n_form_groups(form, getattr(request, "tenant", None), fields=("title", "description"))
    # Метка группы — flat+overlay, поэтому её переводы идут отдельным списком
    # (свёрнутый блок под полем `group`), а не во вкладках языка.
    ctx["group_i18n_fields"] = [
        form[f"group_{loc}"]
        for loc in getattr(form, "_group_locales", [])
        if f"group_{loc}" in form.fields
    ]
    return ctx


@login_required
def promotion_create(request):
    # request.tenant может отсутствовать (напр. в unit-тестах через RequestFactory),
    # поэтому достаём его защитно — пресеты просто схлопнутся к универсальным.
    tenant = getattr(request, "tenant", None)
    business_type = getattr(tenant, "business_type", "") or ""
    initial = {}
    if request.method == "GET" and request.GET.get("preset"):
        initial = preset_initial(business_type, request.GET["preset"])
    # W11-4: префилл цели из «Aktion erstellen» строки Angebote (?service=/…).
    if request.method == "GET":
        for key in ("product", "service", "stay_unit", "combo"):
            if request.GET.get(key):
                initial[key] = request.GET[key]
        # STU-19g: title/price from the setup helper's link
        from apps.core import setup_assistant

        initial.update(setup_assistant.prefill(request, setup_assistant.ENTITY_PROMO))
    form = PromotionForm(
        request.POST or None,
        request.FILES or None,
        initial=initial or None,
        tenant=getattr(request, "tenant", None),
    )
    if request.method == "POST" and form.is_valid():
        promo = form.save()
        _handle_promo_uploads(request, promo)
        # FB-33 21d1: как при правке — новая акция (в т. ч. с «Empfohlen») сразу на витрине.
        transaction.on_commit(lambda: _bump_storefront(request))
        return redirect("promotions:promotion-edit", pk=promo.pk)
    return render(
        request,
        "promotions/promotion_form.html",
        {
            "text_check_base": dj_settings.LANGUAGE_CODE,  # D2a-2: базовая локаль полей
            "text_check_ai": _ai_text_check_enabled(),  # D2a-3: кнопка «Text prüfen lassen»
            "form": form,
            "is_create": True,
            "nav": "promotions",
            "presets": presets_for(business_type),
            **_promo_i18n_groups(form, request),
        },
    )


@login_required
def promotion_flyer(request, pk):
    """T-8.9: флаер на одну акцию (A4 / A6 / 4×A6) с QR `?ch=flyer` — план
    docs/t8-9-flyer-plan-2026-10-10.md. Только для активной или запланированной
    акции: у черновика QR вёл бы на страницу, которой у клиента нет (404)."""
    from .flyer import FORMATS, build_promo_flyer_pdf

    promo = get_object_or_404(Promotion, pk=pk)
    if promo.status not in ("active", "scheduled"):
        messages.error(request, _("Den Aushang gibt es erst, wenn die Aktion aktiv ist."))
        return redirect("promotions:promotion-edit", pk=promo.pk)
    fmt = request.GET.get("format", "a4")
    fmt = fmt if fmt in FORMATS else "a4"
    tenant = getattr(request, "tenant", None)
    url = _public_url(request, reverse("storefront-promotion", args=[promo.pk]))
    with translation.override(document_language(request)):
        pdf = build_promo_flyer_pdf(promo, url, fmt=fmt, tenant=tenant)
    resp = HttpResponse(pdf, content_type="application/pdf")
    slug = getattr(tenant, "slug", "") or "aktion"
    resp["Content-Disposition"] = f'attachment; filename="aushang-{slug}-{fmt}.pdf"'
    return resp


@login_required
def promotion_quick(request):
    """T-8.4: «Schnell-Aktion» — акция с телефона за три шага (план
    docs/t8-4-assistant-plan-2026-10-10.md). ``?von=<pk>`` — «Wiederholen»."""
    from . import quick

    tenant = getattr(request, "tenant", None)
    source = None
    initial = {}
    src_pk = request.GET.get("von") if request.method == "GET" else request.POST.get("photo_from")
    if src_pk:
        try:
            source = Promotion.objects.filter(pk=src_pk).first()
        except (ValueError, ValidationError):
            source = None
    if request.method == "GET" and source is not None:
        initial = quick.initial_from(source)
    elif request.method == "GET" and request.GET.get("product"):
        from apps.catalog.models import Product

        try:
            product = Product.objects.filter(pk=request.GET["product"], is_active=True).first()
        except (ValueError, ValidationError):
            product = None
        if product is not None:
            initial = quick.initial_for_product(product)
    # Д1 (T-8.10c): «Was heute starten?» — подсказка пересчитывается из БД (ссылке не верим).
    from . import today

    key = (request.GET if request.method == "GET" else request.POST).get("vorschlag", "")
    suggestion = today.resolve(tenant, key) if key else None
    stale_suggestion = bool(key) and suggestion is None
    if request.method == "GET" and suggestion is not None:
        initial = {**suggestion.initial, "vorschlag": suggestion.key}
    if request.method == "GET" and stale_suggestion:
        messages.info(request, _("Dieser Vorschlag ist nicht mehr aktuell."))
    # T-8.10b: ✏️ из Telegram — черновик по токену (chat — текущая привязка владельца).
    from . import telegram_promo

    entwurf = (request.GET if request.method == "GET" else request.POST).get("entwurf", "")
    tg_draft = telegram_promo.load_for_web(tenant, entwurf) if entwurf else None
    if request.method == "GET" and entwurf:
        if tg_draft is None:
            messages.info(request, _("Dieser Entwurf ist nicht mehr verfügbar."))
        else:
            initial = {
                k: v
                for k, v in tg_draft.items()
                if k not in ("photo_ids", "warnings", "bot") and v not in (None, "")
            }
            initial["entwurf"] = entwurf
            if source is None and tg_draft.get("photo_from"):
                source = telegram_promo.source_promo(tg_draft["photo_from"])  # B-3: повтор
    if request.method == "GET" and "term" not in initial:
        initial["term"] = quick.default_term(tenant)  # Д1: срок — правило, а не ИИ
    form = quick.QuickPromotionForm(
        request.POST or None,
        request.FILES or None,
        initial=initial or None,
        tenant=tenant,
        suggestion=suggestion,
    )
    if request.method == "POST" and stale_suggestion:
        form.is_valid()
        form.add_error(None, _("Dieser Vorschlag ist nicht mehr aktuell."))
    schema = connection.schema_name
    submit = telegram_promo.submit_token(request.POST, request.FILES)
    if submit and (stale_suggestion or not form.is_valid()):
        # 34f: повтор уже опубликованной формы — показать акцию, а не ошибку
        sent = telegram_promo.sent_before(schema, submit)
        if sent:
            return redirect("promotions:promotion-quick-done", pk=sent)
    if request.method == "POST" and not stale_suggestion and form.is_valid():
        if entwurf and tg_draft is None:
            # 33-BR: черновик уже подтверждён ✅ в Telegram — захватывать нечего, вторую акцию не создаём
            confirmed = telegram_promo.confirmed_pk(schema, entwurf)
            if confirmed:
                messages.info(request, _("Dieser Entwurf ist nicht mehr verfügbar."))
                return redirect("promotions:promotion-quick-done", pk=confirmed)
        promo = form.build()
        uploads = form.cleaned_data.get("photo") or []
        images: list[dict] = []
        # 34f: замок один — черновика Telegram, а без него — самой отправки
        lock = entwurf if tg_draft is not None else submit
        claimed = False
        if tg_draft is None:
            sent = telegram_promo.claim_submit(schema, submit)
            if sent == "busy":
                # 34g: первая отправка могла и упасть — судить человеку по списку
                messages.info(
                    request,
                    _(
                        "Das Speichern dauert länger als sonst. Bitte prüfen Sie die Liste: "
                        "Fehlt Ihre Aktion, senden Sie sie bitte noch einmal ab."
                    ),
                )
                return redirect("promotions:promotion-list")
            if sent and sent != "mine":
                return redirect("promotions:promotion-quick-done", pk=sent)
            claimed = sent == "mine"
        if tg_draft is not None and not telegram_promo.claim(schema, entwurf):
            # Замок ДО скачивания фото: два Save подряд не качают их дважды.
            done = telegram_promo.done_value(schema, entwurf)
            if done and done != "pending":
                return redirect("promotions:promotion-quick-done", pk=done)
            form.add_error(None, _("Wird gerade gespeichert …"))
            tg_draft, uploads = None, []
        elif tg_draft is not None:
            claimed = True
        try:
            if form.errors:
                pass
            elif uploads:
                try:
                    images = quick.save_photos(uploads)
                except ValidationError as exc:
                    form.add_error("photo", "; ".join(exc.messages))
            elif source is not None:
                images = quick.copy_images(source)
            elif tg_draft is not None and tg_draft.get("photo_ids"):
                from apps.telegram import bots

                bot = bots.for_kind(tg_draft.get("bot"))  # file_id привязан к боту черновика
                uploads, failed = (
                    telegram_promo.photos_from_telegram(bot.token, tg_draft["photo_ids"])
                    if bot
                    else ([], True)
                )
                if uploads:
                    try:
                        images = quick.save_photos(uploads)
                    except ValidationError:
                        images = []
                # FB-18: раньше акция МОЛЧА уходила без фото, если Telegram его не отдал.
                if not images:
                    form.add_error(
                        "photo",
                        _(
                            "Die Fotos aus Telegram konnten nicht geladen werden. Bitte laden "
                            "Sie das Foto hier hoch."
                        ),
                    )
                elif failed:
                    messages.warning(
                        request, _("Nicht alle Fotos aus Telegram konnten übernommen werden.")
                    )
        except BaseException:
            if claimed:  # 34f: хранилище фото не ответило — повтор не ждёт 3 минуты «pending»
                telegram_promo.settle(schema, lock)
            raise
        if not form.errors:
            try:
                if claimed:
                    try:
                        telegram_promo.note_attempt(schema, lock, promo.pk)
                    except Exception as exc:  # noqa: BLE001 — Redis лёг после захвата
                        if tg_draft is not None:
                            raise
                        logger.warning("quick promo submit not noted: %s", type(exc).__name__)
                with transaction.atomic():
                    quick.publish_built(
                        form,
                        promo,
                        images,
                        tenant=tenant,
                        actor=request.user,
                        publish=request.POST.get("publish") != "draft",
                    )
            except BaseException as exc:
                saved = quick.drop_unpublished(promo, images)
                if claimed:
                    telegram_promo.settle(schema, lock, promo.pk if saved else None)
                if not saved:
                    raise
                # 33b2: акция записана, ошибка пришла после коммита — повтор создал бы вторую
                logger.exception("quick promotion %s: error after commit", promo.pk)
                if not isinstance(exc, Exception):
                    raise
            if claimed:
                telegram_promo.settle(schema, lock, promo.pk)
            # Использованная подсказка не висит на карточке до истечения кэша.
            if suggestion is not None:
                today.dismiss(suggestion.key)
            elif source is not None:
                today.dismiss(f"repeat:{source.pk}")
            return redirect("promotions:promotion-quick-done", pk=promo.pk)
        quick.drop_files(images)  # форма вернулась с ошибкой — файлы не сироты
        if claimed:
            telegram_promo.settle(schema, lock)
    return render(
        request,
        "promotions/promotion_quick.html",
        {
            "text_check_base": dj_settings.LANGUAGE_CODE,  # D2a-2: базовая локаль полей
            "text_check_ai": _ai_text_check_enabled(),  # D2a-3: кнопка «Text prüfen lassen»
            "form": form,
            # 34f: после отказа — прежний ключ: исправленные поля и так дают новую метку
            "submit_key": request.POST["submit_key"] if submit else telegram_promo.new_submit_key(),
            "source": source,
            "max_photos": quick.MAX_PHOTOS,
            "tg_photo_count": len((tg_draft or {}).get("photo_ids") or ()),
            # SF-8b + В6: только у бизнесов с продуктами питания.
            "perishable_enabled": reference_price.exemption_enabled()
            and reference_price.food_allowed(tenant),
            "title_suggestions": [
                str(p["initial"].get("title_de", ""))
                for p in presets_for(getattr(tenant, "business_type", "") or "")
                if p["initial"].get("title_de")
            ],
            "limit_usage": limits.usage(tenant),
            "contact_email": limits.contact_email(),
            "nav": "promotions",
            "ai_photo_enabled": _ai_photo_enabled(),
            "today_chips": [] if (source or suggestion) else today.card_context(request),
        },
    )


def _today_card(request) -> list:
    from . import today

    return today.card_context(request)


@login_required
@require_POST
def today_dismiss(request):
    """Д1 (T-8.10c): «Nicht jetzt» — подсказка скрыта на 7 дней (только кэш)."""
    from django.utils.http import url_has_allowed_host_and_scheme

    from . import today

    today.dismiss((request.POST.get("key") or "").strip())
    nxt = request.POST.get("next") or ""
    if not (
        nxt.startswith("/")
        and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()})
    ):
        nxt = reverse("promotions:promotion-list")
    return redirect(nxt)


def _ai_schema(request) -> str:
    from django.db import connection

    return getattr(connection, "schema_name", "") or ""


def _ai_photo_enabled() -> bool:
    from apps.ai.api import is_enabled

    return is_enabled("promo_photo_draft")


def _ai_text_check_enabled() -> bool:
    """AI-1: проверка текста — своя задача (раньше висела на флаге фото)."""
    from apps.ai.api import is_enabled

    return is_enabled("promo_text_check")


@login_required
@require_POST
def promotion_quick_ai_start(request):
    """Д1 (T-8.10a): первое фото → копия без EXIF в кэш → фоновая задача ИИ.

    Ответ — JSON ``{"job": id}`` или ``{"code": …}`` (disabled · quota · config).
    Ничего не публикуется и в БД не пишется: черновик заполняет поля формы."""
    from django.http import JsonResponse

    from apps.ai.errors import AIConfigError
    from apps.ai.images import reencode
    from apps.core import ratelimit

    from . import ai_draft

    if not _ai_photo_enabled():
        return JsonResponse({"code": "disabled"})
    upload = request.FILES.get("photo")
    if upload is None or upload.size > ai_draft.RAW_MAX_BYTES:
        return JsonResponse({"code": "config"})
    schema = _ai_schema(request)
    try:
        photo = reencode(upload.read())
    except AIConfigError:
        return JsonResponse({"code": "config"})
    # Лимит — после проверки файла (битая загрузка не съедает лимит), по пользователю И
    # по бизнесу: сотрудник не выбирает весь лимит владельца, бизнес — бюджет платформы.
    per_user = f"{schema}:{request.user.pk}"
    if ratelimit.hit(
        "ai-photo-user", per_user, limit=ai_draft.RATE_LIMIT, window=ai_draft.RATE_WINDOW
    ) or ratelimit.hit(
        "ai-photo", schema, limit=ai_draft.RATE_LIMIT_TENANT, window=ai_draft.RATE_WINDOW
    ):
        return JsonResponse({"code": "quota"})
    try:
        job = ai_draft.start_job(
            schema=schema,
            user_pk=request.user.pk,
            photo=photo,
            hint=(request.POST.get("title") or "").strip(),
        )
    except Exception:  # noqa: BLE001 — очередь недоступна: спокойная ошибка, форма живёт
        return JsonResponse({"code": "unavailable"})
    return JsonResponse({"job": job})


@login_required
def promotion_quick_ai_result(request, job):
    """Д1: состояние задачи «Vorschlag aus dem Foto». Чужая задача — 404."""
    from django.http import JsonResponse

    from . import ai_draft

    state = ai_draft.job_state(schema=_ai_schema(request), user_pk=request.user.pk, job=job)
    if state is None:
        raise Http404
    return JsonResponse(state)


def _text_findings(promo, request) -> list:
    """D2a-2: подсказки «Text-Check» к сохранённой акции; сбой — без подсказок."""
    from . import text_check as ptc

    try:
        return ptc.for_promotion(promo, getattr(request, "tenant", None))
    except Exception:  # noqa: BLE001 — подсказки не стоят ошибки на странице
        logger.exception("text_check: findings for promotion %s failed", promo.pk)
        return []


@login_required
@require_POST
def promotion_text_check(request):
    """D2a-2 (T-8.10e): «Vor dem Veröffentlichen prüfen» — подсказки к тексту акции.

    Принимает поля ассистента или полной формы, собирает НЕСОХРАНЁННУЮ акцию и отдаёт
    HTML-фрагмент подсказок. Ничего не пишет и ничего не блокирует — только советы
    (docs/d2-ai-text-check-plan-2026-10-17.md §5)."""
    from django.conf import settings as dj_settings

    from apps.core import ratelimit

    from . import text_check as ptc

    limit = getattr(dj_settings, "TEXT_CHECK_RATE_LIMIT", 120)
    if ratelimit.hit(
        "text-check", f"{_ai_schema(request)}:{request.user.pk}", limit=limit, window=600
    ):
        return HttpResponse(status=429)
    tenant = getattr(request, "tenant", None)
    try:
        promo = ptc.promotion_from_payload(request.POST, tenant)
        findings = ptc.for_promotion(promo, tenant)
    except Exception:  # noqa: BLE001 — подсказки не стоят 500: клиент оставит прежние
        logger.exception("text_check: live check failed")
        return HttpResponse(status=503)
    # Фрагмент без контекст-процессоров кабинета (меню/членство — лишние запросы).
    html = render_to_string(
        "promotions/_text_check_results.html",
        {"text_findings": findings, "text_checked": True},
    )
    return HttpResponse(html)


def _text_check_html(findings) -> str:
    return render_to_string(
        "promotions/_text_check_results.html", {"text_findings": findings, "text_checked": True}
    )


@login_required
@require_POST
def promotion_text_check_ai_start(request):
    """D2a-3 (T-8.10e): «✨ Text prüfen lassen» — задача ИИ поверх правил.

    Ответ — JSON ``{"job": id}``, ``{"state": "done", "html": …}`` (тот же текст уже
    проверен — из кэша, без вызова модели и без лимита) или ``{"code": …}``
    (disabled · quota · unavailable). Ничего не пишет в акцию."""
    from django.http import JsonResponse

    from apps.ai.api import is_enabled
    from apps.core import ratelimit

    from . import ai_text_check as atc

    if not is_enabled(atc.TASK):
        return JsonResponse({"code": "disabled"})
    from django.conf import settings as conf

    from . import text_check as ptc

    schema = _ai_schema(request)
    tenant = getattr(request, "tenant", None)
    # Щедрый общий лимит — и на путь из кэша (CPU разбора/рендера), как у проверки правил.
    if ratelimit.hit(
        "text-check",
        f"{schema}:{request.user.pk}",
        limit=getattr(conf, "TEXT_CHECK_RATE_LIMIT", 120),
        window=600,
    ):
        return JsonResponse({"code": "quota"})
    payload = atc.payload_from(request.POST)
    digest = atc.payload_hash(payload, tenant=tenant, language=translation.get_language() or "")
    hit = atc.cached(schema, digest)
    if hit is not None:
        # Тот же текст уже проверен ИИ: правила — свежие (товар/срок могли измениться).
        rules = ptc.for_promotion(ptc.promotion_from_payload(payload, tenant), tenant)
        merged = atc.merge([f.as_dict() for f in rules], hit)
        return JsonResponse({"state": "done", "html": _text_check_html(merged)})
    if ratelimit.hit(
        "ai-text-user", f"{schema}:{request.user.pk}", limit=atc.RATE_LIMIT, window=atc.RATE_WINDOW
    ) or ratelimit.hit("ai-text", schema, limit=atc.RATE_LIMIT_TENANT, window=atc.RATE_WINDOW):
        return JsonResponse({"code": "quota"})
    try:
        job = atc.start_job(schema=schema, user_pk=request.user.pk, payload=payload, digest=digest)
    except Exception:  # noqa: BLE001 — очередь недоступна: спокойная ошибка, форма живёт
        return JsonResponse({"code": "unavailable"})
    return JsonResponse({"job": job})


@login_required
def promotion_text_check_ai_result(request, job):
    """D2a-3: состояние задачи «Text prüfen lassen». Чужая задача — 404."""
    import re

    from django.http import JsonResponse

    from . import ai_text_check as atc

    if not re.fullmatch(r"[0-9a-f]{32}", job or ""):
        raise Http404
    state = atc.job_state(schema=_ai_schema(request), user_pk=request.user.pk, job=job)
    if state is None:
        raise Http404
    if state.get("state") == "done":
        return JsonResponse(
            {"state": "done", "html": _text_check_html(state.get("findings") or [])}
        )
    return JsonResponse({k: v for k, v in state.items() if k in ("state", "code")})


def _translate_locales(tenant) -> list[tuple[str, str]]:
    """Языки витрины, кроме базового: куда переводить текст акции (T-8.5b)."""
    from django.conf import settings as dj_settings

    names = dict(dj_settings.LANGUAGES)
    try:
        locales = list(tenant.active_locales) if tenant is not None else []
    except Exception:  # noqa: BLE001 — стаб тенанта
        locales = []
    return [(c, names.get(c, c)) for c in locales if c != dj_settings.LANGUAGE_CODE]


@login_required
def promotion_quick_done(request, pk):
    """T-8.4: экран «Fertig» — ссылка, QR и «поделиться»; у черновика — почему."""
    from apps.core.share_links import share_targets

    promo = get_object_or_404(Promotion, pk=pk)
    tenant = getattr(request, "tenant", None)
    url = _public_url(request, reverse("storefront-promotion", args=[promo.pk]))
    active = promo.status == "active"
    limit = limits.active_limit(tenant)
    return render(
        request,
        "promotions/promotion_quick_done.html",
        {
            "promotion": promo,
            "active": active,
            "promo_url": url,
            "share": share_targets(promo.title_text, url) if active else [],
            "limit_blocked": (not active)
            and limit is not None
            and not limits.can_activate(promo, tenant),
            "limit_text": limits.limit_message(limit) if limit else "",
            "contact_email": limits.contact_email(),
            "nav": "promotions",
            "translate_locales": _translate_locales(tenant),
            # T-8.23b: адрес/телефон спрошены при старте, часов работы ещё нет — подсказка.
            "missing_hours": tenant is not None
            and not (tenant.opening_hours_structured or (tenant.opening_hours or "").strip()),
            **owner_login.pending_context(request),  # T-8.5
            "ai_enabled": _ai_photo_enabled(),  # «Nächste Aktion mit KI»
            # В5 V5-3: «что принесла акция» — вход в статистику Stadtportal (только владельцу).
            "portal_stats_link": has_perm(request.user, "stadtportal.view"),
            # D2a-2: важные подсказки к тексту (high/medium) — исправить в форме.
            "text_findings": [
                f for f in _text_findings(promo, request) if f.severity in ("high", "medium")
            ],
        },
    )


@login_required
def promotion_edit(request, pk):
    promo = get_object_or_404(Promotion, pk=pk)
    tenant = getattr(request, "tenant", None)
    if request.method == "POST":
        with transaction.atomic():
            # 33e3, 33h: проверка и запись — по строке под блокировкой: фото, остаток и статус
            # свежие, продажа ждёт конца сохранения
            fresh_photos(promo)
            promo.refresh_from_db()
            form = PromotionForm(request.POST, request.FILES, instance=promo, tenant=tenant)
            saved = form.is_valid()
            if saved:
                promo = form.save()
        if saved:
            _handle_promo_uploads(request, promo)
            # FB-33 21d1: правка (в т. ч. отметка «Empfohlen») сразу видна на витрине —
            # сброс кэша после фиксации, не раньше записи.
            transaction.on_commit(lambda: _bump_storefront(request))
            return redirect("promotions:promotion-edit", pk=promo.pk)
        # FB-18b: акция уже есть — выбранные фото сохраняем и при ошибке в полях. Браузер
        # не может вернуть файл в форму, и раньше фото молча пропадало вместе с ошибкой.
        if request.FILES.getlist("images"):
            before = len(promo.images or [])
            _handle_promo_uploads(request, promo)
            if len(promo.images or []) > before:
                messages.info(
                    request,
                    _("Fotos gespeichert. Bitte die markierten Felder korrigieren."),
                )
    else:
        form = PromotionForm(instance=promo, tenant=tenant)
    # атрибуция: брони по каналам привлечения
    channel_stats = list(
        promo.reservations.values("source_channel").annotate(n=Count("id")).order_by("-n")
    )
    # предустановленные каналы для генерации QR
    preset_channels = ["instagram", "facebook", "flyer", "schaufenster", "website"]
    from apps.billing import featured as billing_featured
    from apps.core import object_structure

    return render(
        request,
        "promotions/promotion_form.html",
        {
            # FB-33 M6c4 (§9.3): строка «Seite im Shop» (структуру форма не пишет)
            "page_row": object_structure.page_row(request, "promo", promo),
            "text_check_base": dj_settings.LANGUAGE_CODE,  # D2a-2: базовая локаль полей
            "text_check_ai": _ai_text_check_enabled(),  # D2a-3: кнопка «Text prüfen lassen»
            "form": form,
            "is_create": False,
            "promotion": promo,
            "actions": _promo_actions(promo),
            "status_label": promo_status_label(promo.status),  # X6-3
            "channel_stats": channel_stats,
            "channel_funnel": promo_channels.funnel(promo),  # T-8.6
            "preset_channels": preset_channels,
            "waitlist_count": promo.waitlist.count(),
            "stats": _promo_stats(promo),
            # Платное продвижение в агрегаторе (P2.4b): карточка-ссылка на странице
            # акции. Листинг есть, только пока акция active.
            "featured_listing": _featured_listing(promo),
            "featured_enabled": billing_featured.is_enabled(),
            "nav": "promotions",
            # D2a-2: подсказки к сохранённому тексту — сразу, без JS.
            "text_findings": _text_findings(promo, request),
            "text_checked": True,
            **_promo_i18n_groups(form, request),
        },
    )


def _featured_listing(promo):
    """Листинг агрегатора этой акции (SHARED/public) или None.

    Листинг материализуется, только пока акция active (sync_listing);
    featured_until на нём — то, что продаёт P2.4b. Ключ — (схема тенанта,
    promo_uuid). В unit-тестах без tenant-миддлвари схемы листинга нет → None.
    """
    from django.db import connection

    from apps.aggregator.models import AggregatorListing

    return AggregatorListing.objects.filter(
        tenant_schema=connection.schema_name, promo_uuid=promo.id
    ).first()


@login_required
def promotion_share(request, pk):
    """ST-6b: экран «Teilen» акции — статус публикаций по каналам + идемпотентная
    кнопка «Jetzt überall veröffentlichen» (тот же веер, что при активации;
    дублей Publication нет) + входы «остальных каналов»: e-mail-кампания
    (ТОЛЬКО переход — UWG §7, ничего не рассылаем) и ★ Feature."""
    from apps.billing import featured as billing_featured

    promo = get_object_or_404(Promotion, pk=pk)
    publishing_on = request.tenant.is_module_active("publishing")
    if request.method == "POST":
        if not publishing_on or promo.status != "active":
            messages.error(request, _("Nur aktive Aktionen können geteilt werden."))
        else:
            from apps.publishing import services as publishing_services

            n = publishing_services.republish_promotion(promo)
            messages.success(
                request, _("In %(n)s Kanäle eingereiht — Veröffentlichung läuft.") % {"n": n}
            )
        return redirect("promotions:promotion-share", pk=promo.pk)

    publications, pending_channels = [], []
    if publishing_on:
        from apps.publishing.models import Channel, Publication

        publications = list(Publication.objects.filter(promotion=promo).select_related("channel"))
        have = {p.channel_id for p in publications}
        pending_channels = [c for c in Channel.objects.filter(is_enabled=True) if c.id not in have]
    return render(
        request,
        "promotions/promotion_share.html",
        {
            "nav": "promotions",
            "promo": promo,
            "publications": publications,
            "pending_channels": pending_channels,
            "publishing_on": publishing_on,
            "featured_enabled": billing_featured.is_enabled() and promo.status == "active",
        },
    )


@login_required
def promotion_feature(request, pk):
    """Страница продвижения акции в агрегаторе (P2.4b): планы, цена, статус."""
    from django.db import connection

    from apps.billing import featured as billing_featured
    from apps.billing import featured_terms

    promo = get_object_or_404(Promotion, pk=pk)
    listing = _featured_listing(promo)
    return render(
        request,
        "promotions/promotion_feature.html",
        {
            "promotion": promo,
            "listing": listing,
            "plans": billing_featured.get_plans(),
            "featured_enabled": billing_featured.is_enabled(),
            "is_listed": promo.status == "active" and listing is not None,
            "days_waiting": featured_terms.days_waiting(
                connection.schema_name, "promotion", str(promo.pk)
            ),
            "checkout_status": request.GET.get("status", ""),
            "nav": "promotions",
        },
    )


@login_required
@require_POST
def promotion_feature_checkout(request, pk):
    """Разовый Stripe-Checkout за продвижение акции → редирект на оплату (P2.4b)."""
    from apps.billing import featured as billing_featured
    from apps.billing import services as billing_services
    from apps.billing.views import stripe_failed

    promo = get_object_or_404(Promotion, pk=pk)
    days_raw = request.POST.get("days", "")
    plan = billing_featured.get_plan(int(days_raw)) if days_raw.isdecimal() else None
    if not billing_featured.is_enabled() or plan is None:
        messages.error(request, _("Empfehlung ist derzeit nicht verfügbar."))
        return redirect("promotions:promotion-feature", pk=pk)
    if promo.status != "active":
        messages.error(request, _("Nur aktive Aktionen können beworben werden."))
        return redirect("promotions:promotion-feature", pk=pk)

    # Гарантируем листинг к моменту оплаты (синк мог не успеть отработать);
    # featured_until при ресинке сохраняется (P2.4a).
    from django.db import connection

    from apps.aggregator.tasks import sync_listing

    sync_listing(connection.schema_name, str(promo.id))

    base = request.build_absolute_uri(reverse("promotions:promotion-feature", args=[promo.pk]))
    try:
        url = billing_services.create_featured_checkout_session(
            request.tenant,
            promo_uuid=str(promo.id),
            days=plan.days,
            title=promo.get_i18n("title") or "Aktion",
            success_url=f"{base}?status=success",
            cancel_url=f"{base}?status=cancel",
        )
    except stripe.error.StripeError as exc:
        return stripe_failed(request, exc, reverse("promotions:promotion-feature", args=[promo.pk]))
    return redirect(url)


def _conversion(n_res, views):
    return round(n_res / views * 100, 1) if views else None


def _promo_stats(promo) -> dict:
    """Аналитика акции: просмотры, сделки, конверсия.

    P7 «ценовой слой»: акция закрывается СТАНДАРТНЫМИ сделками (заказ/бронь) —
    считаем их через `price_layer.deal_counts`; легаси-резервы остаются в
    статистике, пока живы (история цела). Конверсия — по всем сделкам."""
    from .price_layer import deal_counts

    by_status = dict(promo.reservations.values_list("status").annotate(n=Count("id")).order_by())
    total = sum(by_status.values())
    deals = deal_counts(promo)
    return {
        "views": promo.views,
        "by_status": by_status,
        "total": total,
        "fulfilled": by_status.get("fulfilled", 0),
        "deals": deals,
        "conversion": _conversion(total + deals["total"], promo.views),
    }


@login_required
def analytics_overview(request):
    promos = Promotion.objects.annotate(
        n_res=Count("reservations"),
        n_fulfilled=Count("reservations", filter=Q(reservations__status="fulfilled")),
    ).order_by("-views")
    # P7 «ценовой слой»: сделки новых рельсов — bulk без N+1: брони услуг/номеров
    # двумя агрегатами по FK, заказы — один проход по строкам с promo-маркером.
    from apps.booking.models import Booking
    from apps.orders.models import OrderItem
    from apps.stays.models import StayBooking

    deal_map: dict = {}  # str(promo_pk) → сделок
    for pid, n in (
        Booking.objects.filter(promotion__isnull=False)
        .exclude(status=Booking.STATUS_CANCELLED)
        .values_list("promotion_id")
        .annotate(n=Count("id"))
    ):
        deal_map[str(pid)] = deal_map.get(str(pid), 0) + n
    for pid, n in (
        StayBooking.objects.filter(promotion__isnull=False)
        .exclude(status=StayBooking.STATUS_CANCELLED)
        .values_list("promotion_id")
        .annotate(n=Count("id"))
    ):
        deal_map[str(pid)] = deal_map.get(str(pid), 0) + n
    order_seen = set()  # (promo_id, order_id) — заказ считаем один раз
    for order_id, mods in (
        OrderItem.objects.filter(modifiers__icontains='"promo"')
        .exclude(order__status="cancelled")
        .values_list("order_id", "modifiers")
    ):
        for m in mods or ():
            pid = m.get("promo") if isinstance(m, dict) else None
            if pid and (pid, order_id) not in order_seen:
                order_seen.add((pid, order_id))
                deal_map[str(pid)] = deal_map.get(str(pid), 0) + 1
    rows = [
        {
            "promo": p,
            "views": p.views,
            "n_res": p.n_res,
            "n_fulfilled": p.n_fulfilled,
            "n_deals": deal_map.get(str(p.pk), 0),
            "conversion": _conversion(p.n_res + deal_map.get(str(p.pk), 0), p.views),
        }
        for p in promos
    ]
    return render(request, "promotions/analytics.html", {"rows": rows, "nav": "analytics"})


@login_required
def promotion_image_delete(request, pk, image_id):
    promo = get_object_or_404(Promotion, pk=pk)
    if request.method == "POST":
        # Список — от строки под блокировкой: соседняя вкладка могла его изменить (33e1).
        with transaction.atomic():
            promo = get_object_or_404(Promotion.objects.select_for_update(), pk=pk)
            promo.images = gallery_remove(promo.images, image_id)
            promo.save(update_fields=["images", "updated_at"])
    return redirect("promotions:promotion-edit", pk=pk)


@login_required
def promotion_image_primary(request, pk, image_id):
    promo = get_object_or_404(Promotion, pk=pk)
    if request.method == "POST":
        # Список — от строки под блокировкой: соседняя вкладка могла удалить фото (33e2).
        with transaction.atomic():
            promo = get_object_or_404(Promotion.objects.select_for_update(), pk=pk)
            promo.images = gallery_primary(promo.images, image_id)
            promo.save(update_fields=["images", "updated_at"])
    return redirect("promotions:promotion-edit", pk=pk)


@login_required
def promotion_transition(request, pk):
    promo = get_object_or_404(Promotion, pk=pk)
    if request.method == "POST":
        target = request.POST.get("target", "")
        try:
            if target == "active":
                # T-8.4 (Р-5): бесплатная лёгкая ступень — не больше N активных.
                limits.activate(promo, getattr(request, "tenant", None), actor=request.user)
            else:
                PromotionSM().apply(promo, target, actor=request.user)
            messages.success(request, _("Status: %(target)s") % {"target": target})
        except limits.ActivationLimit as exc:
            messages.error(request, limits.limit_message(exc.limit))
        except IllegalTransition:
            messages.error(
                request, _("Transition to %(target)s is not allowed.") % {"target": target}
            )
        # T-8.31b: страница «So sehen Kunden die Aktion» возвращает на себя. Только
        # локальный путь (`//host`, схема — отказ); без `next` — как раньше, на правку.
        nxt = owner_login.local_next(request)
        if nxt:
            return redirect(nxt)
    return redirect("promotions:promotion-edit", pk=pk)


def open_reservation_statuses() -> tuple:
    """T-8.30e: статусы резерва, ждущие продавца (pending/confirmed + свои active)."""
    from apps.core import status_registry

    return status_registry.active_statuses_for("reservation")


LITE_RESERVATION_LIMIT = 100


@login_required
def reservation_list(request):
    qs = Reservation.objects.select_related("promotion", "customer").all()
    status = request.GET.get("status", "")
    promotion_id = request.GET.get("promotion", "")
    # FLT-4: мусорный статус не фильтрует молча в пустой список (пилюли у него нет)
    if status and status != "offen" and status not in RESERVATION_STATUSES:
        status = ""
    if status == "offen":
        # T-8.30e: «offen» = ждут продавца (как счётчик «N offen»: встроенные + свои
        # статусы, держащие товар), ближайший срок первым.
        qs = qs.filter(status__in=open_reservation_statuses()).order_by("expires_at", "created_at")
    elif status:
        qs = qs.filter(status=status)
    promotions = list(Promotion.objects.all())
    # FLT-4d: только акция из списка — мусор в адресе не роняет страницу
    if promotion_id not in {str(p.pk) for p in promotions}:
        promotion_id = ""
    if promotion_id:
        qs = qs.filter(promotion_id=promotion_id)
    # X1: фильтр печатал сырые коды («pending»/«confirmed»); отдаём пары
    # (код, подпись) — те же имена, что в колонке статуса (тег status_label):
    # собственное имя владельца (FB-4b) → встроенная подпись → код.
    from apps.core import transactions

    labels = transactions.builtin_status_labels("reservation")
    tenant = getattr(request, "tenant", None)  # fail-safe: тест-рендер без тенанта
    own = (
        ((getattr(tenant, "site_config", None) or {}).get("status_labels") or {}).get("reservation")
    ) or {}
    status_choices = [("offen", _("Offen (zu erledigen)"))] + [
        (code, own.get(code) or labels.get(code, code)) for code in RESERVATION_STATUSES
    ]
    lite = _lite(request)
    from apps.core.pagination import CABINET_PAGE_SIZE, paginate_queryset

    # KA-P4a: страницы вместо «ещё N» (T-8.30e) и молчаливых 200; на телефоне короче.
    page = paginate_queryset(
        qs,
        page_raw=request.GET.get("seite"),
        per_page=LITE_RESERVATION_LIMIT if lite else CABINET_PAGE_SIZE,
    )
    from apps.core import list_filters as lfm

    known = {code for code, _label in status_choices}
    reservation_lf = lfm.build(
        request,
        [
            lfm.Field(
                "status",
                _("Status"),
                options=tuple(status_choices),
                value=status if status in known else "",
                empty_label=_("Any status"),
            ),
            lfm.Field(
                "promotion",
                _("Promotion"),
                options=tuple((str(p.pk), str(p)) for p in promotions),
                value=promotion_id,
                empty_label=_("All promotions"),
            ),
        ],
        search_key=None,
        total=page.total,
        keep=(),
    )
    return render(
        request,
        "promotions/reservation_list.html",
        {
            "reservation_lf": reservation_lf,
            "reservations": page.items,
            "page": page,
            "statuses": status_choices,
            "status": status,
            "promotions": promotions,
            "selected_promotion": promotion_id,
            # T-8.30e: лёгкий кабинет — карточки для телефона, подсветка «Aktionen».
            "lite": lite,
            "lite_chips": [
                ("offen", _("Offen")),
                ("confirmed", own.get("confirmed") or labels.get("confirmed", "confirmed")),
                ("fulfilled", own.get("fulfilled") or labels.get("fulfilled", "fulfilled")),
                ("", _("Alle")),
            ],
            "nav": "promotions" if lite else "reservations",
        },
    )


def _reservation_status_label(status: str) -> str:
    """X1: подпись статуса резерва для сообщений (сырой код в тексте не показываем)."""
    from apps.core import transactions

    return str(transactions.builtin_status_labels("reservation").get(status, status))


def _reservation_failed(action: str, status: str) -> str:
    """X1: полные немецкие фразы на каждое действие — без склейки английских кодов
    (правило i18n проекта: не собирать предложение из кусков)."""
    label = _reservation_status_label(status)
    texts = {
        "confirm": _("Reservierung kann im Status „%(status)s“ nicht bestätigt werden."),
        "fulfill": _("Reservierung kann im Status „%(status)s“ nicht eingelöst werden."),
        "cancel": _("Reservierung kann im Status „%(status)s“ nicht storniert werden."),
    }
    template = texts.get(action, _("Aktion im Status „%(status)s“ nicht möglich."))
    return template % {"status": label}


@login_required
def reservation_action(request, pk):
    res = get_object_or_404(Reservation, pk=pk)
    if request.method == "POST":
        action = request.POST.get("action", "")
        handler = {
            "confirm": services.confirm,
            "fulfill": services.fulfill,
            "cancel": services.cancel,
        }.get(action)
        if handler is None:
            messages.error(request, _("Unknown action."))
        elif action == "fulfill" and res.status == "fulfilled":
            # T-8.30g: двойной тап / «назад» + повтор — уже выдано, не «eingelöst» ещё раз.
            messages.info(request, _("Already handed out."))
        else:
            try:
                handler(res, actor=request.user)
                # i18n: явные полные сообщения на действие (нельзя склеивать «{action}ed»)
                _res_done = {
                    "confirm": _("Reservation confirmed."),
                    "fulfill": _("Reservation fulfilled."),
                    "cancel": _("Reservation cancelled."),
                }
                messages.success(request, _res_done.get(action, _("Reservation updated.")))
            except IllegalTransition:
                # X1: было английское f-сообщение со СКЛЕЙКОЙ кода действия и сырого
                # статуса — единственная английская фраза среди переведённых соседей.
                messages.error(request, _reservation_failed(action, res.status))
    # T-8.30e: список с фильтром «offen» после выдачи остаётся тем же списком.
    return redirect(owner_login.local_next(request) or "promotions:reservation-list")


# ---------------------------------------------------------------------------
# Погашение брони (Einlösen): скан QR / ручной ввод кода → выдача
# ---------------------------------------------------------------------------


@login_required
def redeem_home(request):
    """Страница погашения: браузерный сканер + ручной ввод кода."""
    if request.method == "POST":
        code = (request.POST.get("code") or "").strip().upper()
        if _REDEEM_CODE_RE.fullmatch(code):
            voucher = request.POST.get("kind") == "voucher"
            if request.POST.get("scan") == "1" and _scan_redeems(request):
                # T-8.30g: «Sofort einlösen» — гасит сам POST встроенного сканера (CSRF);
                # страница кода после редиректа только показывает результат.
                if voucher:
                    _redeem_voucher_scan(request, code)
                elif code.startswith("C-") and _coupon_for(code) is not None:
                    _redeem_coupon(request, code)
                else:
                    _auto_fulfill(request, code)
            if voucher:
                return redirect(reverse("promotions:voucher-redeem") + f"?code={code}")
            return redirect("promotions:redeem-detail", code=code)
        if code:
            messages.error(request, _("Unbekannter QR-Code."))
        else:
            messages.error(request, _("Bitte einen Code eingeben."))
    lite = _lite(request)
    return render(
        request,
        "promotions/redeem.html",
        {"lite": lite, "nav": "promotions" if lite else "redeem"},
    )


_REDEEM_CODE_RE = re.compile(r"[A-Z0-9][A-Z0-9-]{2,31}")


def _scan_redeems(request) -> bool:
    """«Sofort einlösen» (настройка бизнеса): встроенный сканер гасит в своём POST.

    T-8.30g: GET не гасит НИКОГДА — ни ссылка, ни камера телефона, ни превью/prefetch,
    ни перезагрузка; там владелец подтверждает одной большой кнопкой (POST)."""
    return bool(getattr(getattr(request, "tenant", None), "auto_redeem_on_scan", False))


def _auto_fulfill(request, code: str) -> None:
    res = Reservation.objects.filter(reference_code=code).first()
    if res is None or res.status not in ("pending", "confirmed"):
        return
    try:
        # fulfill сам подтверждает pending (без письма «bestätigt» — клиент у прилавка)
        services.fulfill(res, actor=request.user)
        messages.success(request, _("%(code)s: ausgegeben ✓ (Auto)") % {"code": code})
    except IllegalTransition:
        pass


def _redeem_voucher_scan(request, code: str) -> None:
    from apps.loyalty.models import Voucher

    # Многоразовый ваучер (абонемент, сертификат) скан сразу НЕ гасит: повторный скан
    # того же QR списал бы ещё одно использование — только кнопкой (ревью T-8.30g).
    if Voucher.objects.filter(code=code).values_list("max_uses", flat=True).first() != 1:
        return
    try:
        voucher = services.redeem_voucher(code)
        messages.success(request, f"{voucher.code}: {voucher.label} ✓ (Auto)")
    except services.VoucherError as exc:
        messages.error(request, _VOUCHER_ERRORS.get(exc.reason, exc.reason))


def _coupon_for(code):
    """T-8.3: купон акции по коду (`C-…`) — для экрана «Einlösen»."""
    from apps.loyalty.models import Voucher

    return (
        Voucher.objects.select_related("promotion")
        .filter(code=code, promotion__isnull=False)
        .first()
    )


def _redeem_coupon(request, code) -> None:
    try:
        services.redeem_voucher(code)
        messages.success(request, _("%(code)s: eingelöst ✓") % {"code": code})
    except services.VoucherError as exc:
        messages.error(request, _COUPON_ERRORS.get(exc.reason, _COUPON_ERRORS["not_found"]))


_COUPON_ERRORS = {
    "not_found": gettext_lazy("Coupon nicht gefunden."),
    "inactive": gettext_lazy("Dieser Coupon ist deaktiviert."),
    "expired": gettext_lazy("Dieser Coupon ist abgelaufen."),
    "used_up": gettext_lazy("Dieser Coupon wurde bereits eingelöst."),
    "promotion_ended": gettext_lazy(
        "Diese Aktion ist gerade nicht aktiv — der Coupon gilt derzeit nicht."
    ),
}


@login_required
def redeem_detail(request, code):
    code = code.strip().upper()
    lite = _lite(request)
    # T-8.3: купон акции гасится тем же экраном, что и резерв.
    coupon = _coupon_for(code) if code.startswith("C-") else None
    if coupon is not None:
        return render(
            request,
            "promotions/redeem_detail.html",
            {
                "coupon": coupon,
                "code": code,
                "lite": lite,
                "nav": "promotions" if lite else "redeem",
            },
        )
    res = (
        Reservation.objects.select_related("promotion", "customer")
        .filter(reference_code=code)
        .first()
    )
    return render(
        request,
        "promotions/redeem_detail.html",
        {
            "reservation": res,
            "code": code,
            "lite": lite,
            "nav": "promotions" if lite else "redeem",
        },
    )


@login_required
def redeem_action(request, code):
    code = code.strip().upper()
    if request.method == "POST" and request.POST.get("action") == "coupon":
        if _coupon_for(code) is None:
            raise Http404
        _redeem_coupon(request, code)
        return redirect("promotions:redeem-detail", code=code)
    res = get_object_or_404(Reservation, reference_code=code)
    if request.method == "POST":
        action = request.POST.get("action", "")
        handler = {
            "confirm": services.confirm,
            "fulfill": services.fulfill,
            "cancel": services.cancel,
        }.get(action)
        if handler is None:
            messages.error(request, _("Unknown action."))
        elif action == "fulfill" and res.status == "fulfilled":
            # T-8.30g: двойной тап / «назад» + повтор — уже выдано, не «eingelöst» ещё раз.
            messages.info(request, _("Already handed out."))
        else:
            try:
                handler(res, actor=request.user)
                # X1: было «CODE: confirm ✓» — английский код действия в немецком UI.
                _done = {
                    "confirm": _("%(code)s: bestätigt ✓"),
                    "fulfill": _("%(code)s: eingelöst ✓"),
                    "cancel": _("%(code)s: storniert ✓"),
                }
                messages.success(
                    request, _done.get(action, _("%(code)s: aktualisiert ✓")) % {"code": code}
                )
            except IllegalTransition:
                messages.error(request, _reservation_failed(action, res.status))
    return redirect("promotions:redeem-detail", code=code)


# ---------------------------------------------------------------------------
# Ваучеры / промокоды
# ---------------------------------------------------------------------------

# Модульный словарь → gettext_LAZY: обычный gettext вычислился бы один раз при
# импорте и заморозил язык первого запроса.
_VOUCHER_ERRORS = {
    "not_found": gettext_lazy("Code nicht gefunden."),
    "inactive": gettext_lazy("Voucher deaktiviert."),
    "expired": gettext_lazy("Voucher abgelaufen."),
    "used_up": gettext_lazy("Voucher bereits eingelöst."),
    "stale": gettext_lazy("Gerade schon eingelöst — bitte den aktuellen Stand prüfen."),
    # KA-H9: сертификат с остатком — только с суммой.
    "needs_amount": gettext_lazy("Bitte den einzulösenden Betrag angeben."),
    "invalid_amount": gettext_lazy("Bitte den einzulösenden Betrag angeben."),
    "insufficient": gettext_lazy("Das Guthaben reicht für diesen Betrag nicht aus."),
    "promotion_ended": gettext_lazy(
        "Diese Aktion ist gerade nicht aktiv — der Coupon gilt derzeit nicht."
    ),
}

_MAX_COUNTER_CENTS = 100_000_00


_EUR_RE = re.compile(r"^(\d{1,6})(?:[.,](\d{1,2}))?$")


def _parse_eur_cents(raw):
    """«12,50» / «12.50» / «12» → центы. Только «целые[.,]1–2 цифры»: «1.250» или
    «1,250.00» неоднозначны (тысячи?) — отказ лучше, чем списать 1,25 € вместо 1250 €.
    ≤ 0 или > 100 000 € → None."""
    text = (raw or "").strip().replace("€", "").replace(" ", "")
    match = _EUR_RE.match(text)
    if not match:
        return None
    cents = int(match.group(1)) * 100 + int((match.group(2) or "0").ljust(2, "0"))
    return cents if 0 < cents <= _MAX_COUNTER_CENTS else None


@login_required
def voucher_list(request):
    if request.method == "POST" and request.POST.get("action") == "toggle_active":
        # UX-D D6.0: код можно отключить (утёк, раздали по ошибке) и включить обратно.
        # `is_active` проверяют и касса (redeem), и чекауты (spend_voucher).
        import uuid as _uuid

        try:
            voucher_pk = _uuid.UUID(str(request.POST.get("voucher") or ""))
        except ValueError:
            raise Http404 from None
        voucher = get_object_or_404(Voucher, pk=voucher_pk)
        if voucher.balance_cents is not None:
            # Ревью D6.0: оплаченный сертификат с остатком — деньги клиента; одним кликом
            # его не блокируем (возврат/спор — через продажу сертификата).
            messages.error(request, _("Ein bezahlter Gutschein kann nicht deaktiviert werden."))
            return redirect("promotions:voucher-list")
        # Ревью D6.0: целевое состояние приходит явно — двойной клик или старая вкладка
        # не переключает обратно.
        target = request.POST.get("active") == "1"
        if voucher.is_active != target:
            voucher.is_active = target
            voucher.save(update_fields=["is_active", "updated_at"])
            from apps.core.audit import audit_event

            audit_event(
                action="voucher.activated" if target else "voucher.deactivated",
                resource_type="voucher",
                resource_id=str(voucher.pk),
                actor=request.user,
                changes={"is_active": target},
            )
        messages.success(request, _("Saved."))
        return redirect("promotions:voucher-list")
    form = VoucherCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        # Старая вкладка до UX-D D6.4 (сейчас генерация — шторкой voucher-new).
        from .list_pages import create_vouchers

        created = create_vouchers(form)
        messages.success(request, _("%(count)d Voucher erstellt.") % {"count": len(created)})
        return redirect("promotions:voucher-list")
    # B1.3: проданные Geschenkgutscheine (движок G1) — покупатель/номинал/
    # оплата/погашение; код выпускается webhook'ом после оплаты.
    from apps.core.pagination import paginate_queryset
    from apps.loyalty.models import GiftVoucher

    # KA-P4a: два независимых списка — две страницы (раньше молча 200 и 100).
    gift_page = paginate_queryset(
        GiftVoucher.objects.select_related("voucher").order_by("-created_at"),
        page_raw=request.GET.get("seite_gs"),
        param="seite_gs",
    )
    gift_sales = gift_page.items
    voucher_page = paginate_queryset(Voucher.objects.all(), page_raw=request.GET.get("seite"))
    return render(
        request,
        "promotions/vouchers.html",
        {
            "form": form,
            "vouchers": voucher_page.items,
            "page": voucher_page,
            "gift_page": gift_page,
            "gift_sales": gift_sales,
            "nav": "vouchers",
        },
    )


@login_required
def voucher_redeem(request):
    if request.method == "POST":
        expect = request.POST.get("expect", "")
        # T-8.30g: кнопка подтверждения несёт счётчик, который видел владелец —
        # двойной тап по многоразовому ваучеру не списывает дважды.
        expect_used = int(expect) if expect.isascii() and expect.isdigit() else None
        code = (request.POST.get("code") or "").strip().upper()
        back_to_card = f"{reverse('promotions:voucher-redeem')}?{urlencode({'code': code})}"
        from apps.core import ratelimit

        # SEC-A: перебор кодов ваучеров/сертификатов с прилавка (в т.ч. из Mini App).
        if ratelimit.hit("voucher-redeem", str(request.user.pk), limit=120, window=600):
            messages.error(request, _("Zu viele Versuche. Bitte gleich noch einmal."))
            return redirect("promotions:voucher-redeem")
        is_balance = (
            Voucher.objects.filter(code=code).exclude(balance_cents=None).exists()
            if code
            else False
        )
        try:
            if is_balance:
                # KA-H9: сертификат с остатком — списание СУММЫ с остатка.
                cents = _parse_eur_cents(request.POST.get("amount"))
                if cents is None:
                    messages.error(request, _VOUCHER_ERRORS["needs_amount"])
                    return redirect(back_to_card)
                voucher = services.redeem_balance(code, cents, expect_used=expect_used)
                from apps.core.audit import audit_event

                audit_event(  # KA-H9: кто и сколько списал с сертификата
                    action="voucher.balance_redeemed",
                    resource_type="voucher",
                    resource_id=str(voucher.pk),
                    actor=request.user,
                    changes={"amount_cents": cents, "balance_cents": voucher.balance_cents},
                )
                messages.success(
                    request,
                    _("%(code)s: %(amount)s abgebucht ✓ — Restguthaben %(rest)s")
                    % {
                        "code": voucher.code,
                        "amount": f"{number_format(cents / 100, 2)} €",
                        "rest": f"{number_format(voucher.balance_eur, 2)} €",
                    },
                )
            else:
                voucher = services.redeem_voucher(code, expect_used=expect_used)
                uses = f" ({voucher.used_count}/{voucher.max_uses})" if voucher.max_uses else ""
                messages.success(request, f"{voucher.code}: {voucher.label} ✓{uses}")
        except services.VoucherError as exc:
            messages.error(request, _VOUCHER_ERRORS.get(exc.reason, exc.reason))
            if exc.reason in ("needs_amount", "insufficient", "invalid_amount"):
                return redirect(back_to_card)
        return redirect("promotions:voucher-redeem")

    code = (request.GET.get("code") or "").strip().upper()
    # T-8.30g: GET только показывает ваучер и кнопку — гасит POST.
    voucher = Voucher.objects.filter(code=code).first() if code else None
    return render(
        request,
        "promotions/voucher_redeem.html",
        {"code": code, "voucher": voucher, "nav": "vouchers"},
    )


# ---------------------------------------------------------------------------
# Лояльность (штампы)
# ---------------------------------------------------------------------------


@login_required
def loyalty_list(request):
    if request.method == "POST" and request.POST.get("action") == "i18n":
        # E9.10: переводы названия/подарка существующей программы — под строкой.
        from apps.core.i18n_input import save_row_translations

        program = get_object_or_404(LoyaltyProgram, pk=request.POST.get("program"))
        save_row_translations(
            program, request.POST, getattr(request, "tenant", None), ("label", "reward_label")
        )
        messages.success(request, _("Saved."))
        return redirect("promotions:loyalty-list")
    form = LoyaltyProgramForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Programm erstellt."))
        return redirect("promotions:loyalty-list")
    return render(
        request,
        "promotions/loyalty.html",
        {"form": form, "programs": LoyaltyProgram.objects.all(), "nav": "loyalty"},
    )


def _resolve_card(program, *, token="", email=""):
    if token:
        return (
            LoyaltyCard.objects.filter(program=program, token=token)
            .select_related("customer")
            .first()
        )
    if email:
        customer = Customer.objects.filter(email__iexact=email).order_by("created_at").first()
        if customer is None:
            customer = Customer.objects.create(email=email, name="")
        return services.get_or_create_card(program, customer)
    return None


@login_required
def loyalty_stamp(request, program_id):
    program = get_object_or_404(LoyaltyProgram, pk=program_id)

    if request.method == "POST":
        card = (
            LoyaltyCard.objects.filter(pk=request.POST.get("card_id"))
            .select_related("program")
            .first()
        )
        if card is not None:
            try:
                card, reward = services.add_stamp(card)
                msg = _("Stempel +1 (%(n)s/%(total)s)") % {
                    "n": card.stamps,
                    "total": program.stamps_required,
                }
                if reward is not None:
                    msg += _(" — Belohnung: %(label)s [%(code)s]") % {
                        "label": reward.label,
                        "code": reward.code,
                    }
                messages.success(request, msg)
            except services.LoyaltyError:
                messages.error(request, _("Zu schnell — bitte kurz warten."))
            return redirect(
                f"{reverse('promotions:loyalty-stamp', args=[program.pk])}?card={card.token}"
            )
        messages.error(request, _("Karte nicht gefunden."))
        return redirect("promotions:loyalty-stamp", program_id=program.pk)

    card = _resolve_card(
        program,
        token=(request.GET.get("card") or "").strip(),
        email=(request.GET.get("email") or "").strip().lower(),
    )
    return render(
        request,
        "promotions/loyalty_stamp.html",
        {"program": program, "card": card, "nav": "loyalty"},
    )


@login_required
def coupon_campaigns(request):
    """B4/CM-9: купон-кампании по сегментам — персональный код каждому клиенту
    сегмента + письмо. Только подтвердившим opt-in (UWG §7)."""
    from django.db.models import Count, Sum

    from .campaign_pages import create_campaign, save_birthday, save_winback
    from .forms import CouponCampaignForm
    from .models import CouponCampaign
    from .newsletter import consented_customers, segment_customers, send_coupon_campaign

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            form = CouponCampaignForm(request.POST)
            if form.is_valid():
                create_campaign(form)
                messages.success(request, _("Kampagne gespeichert."))
            else:
                messages.error(request, "; ".join(e for errs in form.errors.values() for e in errs))
        elif action == "send":
            campaign = get_object_or_404(
                CouponCampaign,
                pk=request.POST.get("campaign"),
                kind=CouponCampaign.KIND_MANUAL,
            )
            n = send_coupon_campaign(campaign, base_url=request.build_absolute_uri("/").rstrip("/"))
            messages.success(request, _("Kampagne an %(n)s Empfänger gesendet.") % {"n": n})
        elif action == "delete":
            CouponCampaign.objects.filter(
                pk=request.POST.get("campaign"), status=CouponCampaign.STATUS_DRAFT
            ).delete()
        elif action in ("winback", "birthday"):
            # UX-D D8.2: настройки автоматики живут в Einstellungen › «Automatische
            # Mailings»; старый POST этого экрана сохраняет то же самое.
            (save_winback if action == "winback" else save_birthday)(request)
            return redirect("promotions:campaign-automation")
        return redirect("promotions:coupon-campaigns")

    campaigns = list(
        CouponCampaign.objects.annotate(
            issued=Count("vouchers", distinct=True),
            redeemed=Sum("vouchers__used_count"),
        )[:100]
    )
    # Драфтам показываем живой размер сегмента (список капнут — приемлемо).
    for c in campaigns:
        if c.status == CouponCampaign.STATUS_DRAFT:
            c.segment_count = segment_customers(
                tag=c.tag, inactive_days=c.inactive_days, top_ltv=c.top_ltv, topic=c.topic
            ).count()

    # B4.3: prefill из CRM («Kampagne für diese Auswahl» передаёт ?tag=) — UX-D D8.2:
    # старая ссылка с ?tag= открывает форму новой кампании (шторка/страница).
    tag = (request.GET.get("tag") or "").strip()
    if tag:
        return redirect(f"{reverse('promotions:campaign-new')}?{urlencode({'tag': tag[:50]})}")
    from apps.core.templatetags.cabinet import can_open

    return render(
        request,
        "promotions/coupon_campaigns.html",
        {
            "nav": "campaigns",
            "campaigns": campaigns,
            "consented": consented_customers().count(),
            # UX-D D8.2: сводка автоматики; настройки — в Einstellungen.
            "winback": CouponCampaign.objects.filter(kind=CouponCampaign.KIND_AUTO_WINBACK).first(),
            "birthday": CouponCampaign.objects.filter(kind=CouponCampaign.KIND_BIRTHDAY).first(),
            "automation_open": can_open("promotions:campaign-automation", request),
            # VF-20b: обратный вход в Акции (экран кампаний был тупиком — ни одной
            # ссылки наружу). Гейт по модулю акций — fail-closed.
            "promotions_active": bool(
                getattr(request, "tenant", None) and request.tenant.is_module_active("promotions")
            ),
        },
    )


@login_required
def newsletter_campaigns(request):
    """G3: рассылки гостям — список кампаний + создание/отправка. Отправляем только
    подтвердившим opt-in (UWG §7)."""
    from .models import NewsletterCampaign, NewsletterTopic
    from .newsletter import consented_customers

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            subject = (request.POST.get("subject") or "").strip()[:200]
            body = (request.POST.get("body") or "").strip()
            # NT-B4: тема — только активная своя; мусор = «все темы» не подставляем молча.
            topic = None
            raw_topic = (request.POST.get("topic") or "").strip()
            if raw_topic:
                topic = NewsletterTopic.objects.filter(pk=_uuid_or_none(raw_topic)).first()
                if topic is None or not topic.is_active:
                    messages.error(request, _("Dieses Thema gibt es nicht mehr."))
                    return redirect("promotions:newsletter")
            if subject and body:
                NewsletterCampaign.objects.create(subject=subject, body=body, topic=topic)
                messages.success(request, _("Entwurf gespeichert."))
            else:
                messages.error(request, _("Bitte Betreff und Text eingeben."))
        elif action in ("topic_add", "topic_toggle", "topic_delete"):
            _newsletter_topic_action(request, action)
        elif action == "send":
            from .newsletter import send_campaign

            campaign = get_object_or_404(NewsletterCampaign, pk=request.POST.get("campaign"))
            n = send_campaign(campaign, base_url=request.build_absolute_uri("/").rstrip("/"))
            messages.success(request, _("Newsletter an %(n)s Empfänger gesendet.") % {"n": n})
        elif action == "delete":
            NewsletterCampaign.objects.filter(
                pk=request.POST.get("campaign"), status=NewsletterCampaign.STATUS_DRAFT
            ).delete()
        return redirect("promotions:newsletter")

    from django.db.models import Count, Exists, OuterRef

    from .models import CustomerNewsletterTopic

    # Ревью NT: адресаты тем — тремя агрегатами, а не COUNT на каждую тему/черновик.
    base = consented_customers()
    total = base.count()
    rows = CustomerNewsletterTopic.objects.filter(customer=OuterRef("pk"))
    everything = base.filter(~Exists(rows)).count()  # без выбора тем = получают всё
    per_topic = dict(
        CustomerNewsletterTopic.objects.filter(customer__in=base)
        .values("topic_id")
        .annotate(n=Count("customer_id"))
        .values_list("topic_id", "n")
    )

    def audience(topic_id):
        return total if topic_id is None else everything + per_topic.get(topic_id, 0)

    topics = list(NewsletterTopic.objects.all())
    for t in topics:
        t.audience = audience(t.pk)
    campaigns = list(NewsletterCampaign.objects.select_related("topic")[:100])
    for c in campaigns:
        if c.status == NewsletterCampaign.STATUS_DRAFT:
            c.audience = audience(c.topic_id)
    return render(
        request,
        "promotions/newsletter.html",
        {
            "nav": "newsletter",  # W7b: своя вкладка в Marketing-хабе
            "campaigns": campaigns,
            "consented": total,
            "topics": topics,
            "active_topics": [t for t in topics if t.is_active],
            "max_topics": MAX_NEWSLETTER_TOPICS,
        },
    )


MAX_NEWSLETTER_TOPICS = 20


def _uuid_or_none(raw):
    import uuid

    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError):
        return None


def _newsletter_topic_action(request, action):
    """NT-B4: темы рассылки владельцем. Удалить можно только тему без кампаний (PROTECT
    держит историю «кому что шло») — иначе её выключают: подписчики темы получат
    кампании «для всех», выбор темы в форме подписки пропадёт."""
    from django.db.models import ProtectedError

    from .models import NewsletterTopic

    if action == "topic_add":
        name = (request.POST.get("name") or "").strip()[:80]
        if not name:
            messages.error(request, _("Bitte einen Namen eingeben."))
        elif NewsletterTopic.objects.count() >= MAX_NEWSLETTER_TOPICS:
            messages.error(
                request,
                _("Höchstens %(n)s Themen. Bitte erst eines entfernen.")
                % {"n": MAX_NEWSLETTER_TOPICS},
            )
        elif NewsletterTopic.objects.filter(name__iexact=name).exists():
            messages.error(request, _("Dieses Thema gibt es schon."))
        else:
            NewsletterTopic.objects.create(name=name, position=NewsletterTopic.objects.count())
            messages.success(request, _("Thema angelegt."))
        return
    topic = NewsletterTopic.objects.filter(pk=_uuid_or_none(request.POST.get("topic"))).first()
    if topic is None:
        return
    if action == "topic_toggle":
        topic.is_active = not topic.is_active
        topic.save(update_fields=["is_active", "updated_at"])
        return
    try:
        topic.delete()
        messages.success(request, _("Thema gelöscht."))
    except ProtectedError:
        messages.error(
            request,
            _("Zu diesem Thema gibt es Kampagnen. Sie können es nur ausschalten."),
        )
