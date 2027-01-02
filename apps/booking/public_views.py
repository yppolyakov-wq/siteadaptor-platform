"""Публичная запись по времени на витрине (Track D / D3b): /termin/.

Флоу: выбор ресурса → день (по умолчанию сегодня, навигация ±) → свободный
слот → форма контактов (как у брони акции: honeypot + rate-limit по IP) →
подтверждение /t/<code>/. Слот валидируется по сетке free_slots, гонку
закрывает services.book (anti-double-book). Модуль booking выключен → 404.
"""

import hashlib
import logging
import uuid
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import stripe
from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.billing import connect
from apps.core import (
    attribution,
    design_samples,
    listing_composition,
    option_trackers,
    page_settings,
    ratelimit,
    readiness,
    submit_once,
)
from apps.core.fsm import IllegalTransition
from apps.promotions.services import OutOfStock as PromoSoldOut

from . import availability, payments, pricing, services, table_plates, table_rules, table_wishes
from .models import Booking, Pass, Resource, Service
from .state_machine import BookingSM

logger = logging.getLogger(__name__)

RL_LIMIT = 5  # попыток записи на IP
RL_WINDOW = 600  # за 10 минут
MAX_DAYS_AHEAD = availability.DEFAULT_HORIZON_DAYS  # горизонт записи
MAX_UNITS = 8  # HF-7: максимум подряд идущих единиц услуги в одной брони


def _require_booking_active(request):
    from apps.core.storefront_state import booking_active

    if not booking_active(getattr(request, "tenant", None)):
        raise Http404


def _horizon_days(service=None) -> int:
    """KA-12 E4.4a: горизонт записи — свой у услуги (`max_days_ahead`) или общий."""
    own = getattr(service, "max_days_ahead", None)
    return int(own) if own else MAX_DAYS_AHEAD


def _parse_day(raw, horizon=MAX_DAYS_AHEAD) -> date:
    today = timezone.localdate()
    try:
        day = date.fromisoformat(raw or "")
    except ValueError:
        return today
    return min(max(day, today), today + timedelta(days=horizon))


def _parse_start(raw):
    """HF-6c: ISO-время из URL (?slot=…) или None. Мусор не должен ронять страницу.

    Ревью 2026-07-31: строка БЕЗ смещения («2026-08-08T10:00:00») парсится успешно и
    даёт naive datetime — при сортировке вперемешку с aware-стартами сетки это давало
    TypeError и 500. Наивное время — такой же мусор, как нечисло: отбрасываем.
    """
    try:
        parsed = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    return parsed if timezone.is_aware(parsed) else None


def _parse_units(raw) -> int:
    """HF-7: сколько подряд идущих единиц услуги берёт гость (?dauer=N).

    Фидбэк владельца: «не удаётся забронировать услугу на несколько единиц
    времени, к примеру с 8:30 до 12:30». Единица неделима (мойку 60 мин нельзя
    взять на 90), поэтому вводом служит количество единиц, а не произвольные
    границы; получившийся отрезок подписан на витрине. Мусор/вне капа → 1, то
    есть прежнее поведение байт-в-байт.
    """
    try:
        return max(1, min(MAX_UNITS, int(raw)))
    except (TypeError, ValueError):
        return 1


def _cal_first(request, day) -> date:
    """A3: 1-е число отображаемого месяца календаря — из ?cal=YYYY-MM или месяц `day`."""
    try:
        y, m = (request.GET.get("cal") or "").split("-")
        return date(int(y), int(m), 1)
    except (ValueError, AttributeError, OverflowError):  # огромный год → 500 (ревью GA-4)
        return day.replace(day=1)


def _slot_month(check_has_slots, first, today, max_day) -> dict:
    """A3: контекст месяц-сетки `_booking_calendar.html`. `check_has_slots(day)->bool`
    зовём только для дней в окне [today, max_day] (прошлое/за горизонтом — не считаем)."""
    cur_first = today.replace(day=1)
    max_first = max_day.replace(day=1)
    first = min(max(first, cur_first), max_first)

    def _shift(d, delta):
        m = d.month - 1 + delta
        return date(d.year + m // 12, m % 12 + 1, 1)

    days, d = [], first
    while d.month == first.month:
        in_window = today <= d <= max_day
        days.append(
            {"day": d, "has_slots": bool(in_window and check_has_slots(d)), "is_past": d < today}
        )
        d += timedelta(days=1)
    next_first = _shift(first, 1)
    return {
        "cal_first": first,
        "cal_days": days,
        "cal_lead_blanks": range(first.weekday()),  # пустые ячейки до 1-го (Mo-первый)
        "cal_prev": _shift(first, -1),
        "cal_next": next_first,
        "cal_show_prev": first > cur_first,
        "cal_show_next": next_first <= max_first,
    }


def _is_embed(request) -> bool:
    """A4: iframe-режим витрины записи (для встраивания на чужой сайт)."""
    return request.GET.get("embed") == "1" or request.POST.get("embed") == "1"


def _flow_qs(request, embed) -> str:
    """Хвост ссылок многошагового выбора: `embed` (A4) + `ch/cl` каталога города (В5 V5-5b),
    иначе выбор дня/времени терял бы, откуда пришёл гость."""
    from urllib.parse import urlencode

    pairs = attribution.query_tail(request)
    return ("&embed=1" if embed else "") + ("&" + urlencode(pairs) if pairs else "")


def _render_embed(request, template, ctx, embed):
    """A4: render витрины записи с минимальным шаблоном и разрешением кадрирования
    при ?embed=1 (iframe-виджет, зеркало stays G10). Иначе — обычная витрина."""
    ctx = {
        **ctx,
        "embed": embed,
        "embed_qs": _flow_qs(request, embed),
        "attr": attribution.context(request),
        "base_template": "storefront/_embed_base.html" if embed else "storefront/_base.html",
    }
    resp = render(request, template, ctx)
    if embed:
        resp.xframe_options_exempt = True  # XFrameOptionsMiddleware пропустит этот ответ
    return resp


def _redeem_pass_if_code(request, bookings) -> bool:
    """G9: если предъявлен Mehrfachkarte-Code — гасим по визиту НА КАЖДЫЙ период.

    Возвращает True, когда код был предъявлен (тогда депозит/оплату пропускаем —
    карта вместо денег). Невалидный/исчерпанный код: брони остаются, на оплату НЕ
    уводим (не списываем деньги при ошибке карты), показываем сообщение — владелец
    разберётся.

    Ревью 2026-07-31 (HF-6c): раньше сюда приходила ОДНА бронь, и запись на N времён
    стоила гостю один визит с карты (до MAX_GROUP_SLOTS=6), а подтверждалась только
    первая. Гасим ровно столько визитов, сколько периодов забронировано; если визитов
    не хватило — честно говорим, сколько удалось погасить.
    """
    code = request.POST.get("pass_code", "").strip()
    if not code:
        return False
    card = Pass.objects.filter(code__iexact=code, is_active=True).first()
    if card is None:
        messages.error(request, _("This pass code is not valid."))
        return True
    done = 0
    for booking in bookings:
        try:
            services.redeem_pass(card, booking=booking)
        except services.PassInvalid:
            break
        done += 1
        # Карта = оплачено → авто-подтверждаем бронь (если ресурс не требует
        # ручного подтверждения), как при оплаченном депозите.
        if not table_rules.needs_manual_confirm(booking):  # KA-12 GA-1
            try:
                BookingSM().apply(booking, "confirmed")
            except IllegalTransition:
                pass
    if done == 1:
        messages.success(request, _("Pass applied — one visit redeemed."))
    elif done:
        # Отдельная строка, а не ngettext: тот же msgid уже живёт в .po как
        # ОДИНОЧНЫЙ — makemessages падает на строке, которая одновременно
        # singular и plural (урок 2026-07-31).
        messages.success(request, _("Pass applied — %(n)d visits redeemed.") % {"n": done})
    if done < len(bookings):
        messages.error(request, _("This pass has no visits left or has expired."))
    return True


def _passes_enabled() -> bool:
    return Pass.objects.filter(is_active=True).exists()


def _no_show_terms(request) -> bool:
    from . import no_show_rule

    return bool(no_show_rule.rule(getattr(request, "tenant", None)))


def _uncarded(bookings) -> list:
    """Брони, которые Mehrfachkarte НЕ погасила (card не привязан)."""
    ids = set(
        Booking.objects.filter(pk__in=[b.pk for b in bookings], card__isnull=True).values_list(
            "pk", flat=True
        )
    )
    return [b for b in bookings if b.pk in ids]


def no_show_rule_decision_deposit():
    from . import no_show_rule

    return no_show_rule.Decision(no_show_rule.DEPOSIT)


def _termin_ok_url(request, booking, embed) -> str:
    return (
        request.build_absolute_uri(reverse("storefront-termin-ok", args=[booking.reference_code]))
        + "?paid=1"
        + ("&embed=1" if embed else "")
    )


def _no_show_gate(request, tenant, *, base_deposit, estimate, slots, offline, service=None):
    """KA-12 E6.4c: правило «Anzahlung nach Nichterscheinen» ДО создания брони.

    Возвращает (decision, email, early): `early` — ответ, который нужно отдать сразу
    (брони нет). Правило выключено → (none, сырой e-mail, None): прежний путь
    байт-в-байт. Включено → e-mail обязателен всем (иначе правило обходится пустым
    полем), лимит по ящику, один запрос подсчёта для любого адреса."""
    from . import no_show_rule

    raw_email = request.POST.get("email", "").strip()
    if not no_show_rule.rule(tenant):
        return no_show_rule.Decision(), raw_email, None
    email = no_show_rule.clean_email(raw_email)
    if not email:
        request.booking_error = ("email", _("Bitte geben Sie eine gültige E-Mail-Adresse an."))
        messages.error(request, request.booking_error[1])
        return no_show_rule.Decision(), "", "back"
    from django.db import connection

    if ratelimit.hit(
        "termin_mailbox",
        no_show_rule.email_rate_key(
            email, ip=ratelimit.client_ip(request), schema=connection.schema_name
        ),
        limit=no_show_rule.RL_EMAIL_LIMIT,
        window=no_show_rule.RL_EMAIL_WINDOW,
    ):
        # Не пустая страница (в iframe embed — белый экран): тот же нейтральный текст.
        messages.error(request, no_show_rule.call_message(tenant))
        return no_show_rule.Decision(no_show_rule.CALL), email, "back"
    is_flagged = no_show_rule.flagged(tenant, email)
    # Ревью C1: Mehrfachkarte пропускает правило, только если ТОЧНО покроет все
    # периоды; мусорный/исчерпанный код правило не обходит.
    code = request.POST.get("pass_code", "")
    if is_flagged and no_show_rule.pass_covers(code, service=service, slots=slots):
        return no_show_rule.Decision(no_show_rule.PASS), email, None
    decision = no_show_rule.decide_before(
        tenant,
        is_flagged=is_flagged,
        slots=slots,
        offline=offline,
        estimate_cents=no_show_rule.amount_cents(tenant, base_deposit, estimate),
    )
    if decision.kind == no_show_rule.CALL:
        messages.error(request, no_show_rule.call_message(tenant))
        return decision, email, "back"
    return decision, email, None


def _rule_cancel(bookings) -> None:
    """E6.4c: снять брони, которые правило не дало оплатить, — через FSM, без писем.
    Поля «ждём депозит» сбрасываем: отменённая бронь не должна висеть в списках
    ожидающих оплаты. Сбой одной брони не прячем — logger.error со ссылкой."""
    from apps.notifications.prefs import muted

    for b in bookings:
        Booking.objects.filter(pk=b.pk).update(
            payment_state=Booking.PAYMENT_NONE, deposit_cents=0, payment_due_at=None
        )
        b.refresh_from_db()
        try:
            with muted(customer=True, owner=True):
                BookingSM().apply(b, "cancelled", actor="system:no-show-rule")
        except Exception:  # noqa: BLE001 — бронь осталась активной: владельцу в лог
            logger.error(
                "no-show rule: booking %s could not be cancelled and still holds its slot",
                b.reference_code,
                exc_info=True,
            )


def _forced_deposit(request, tenant, bookings, *, base_deposit, payable, ok_url, cancel_url):
    """E6.4c: депозит по правилу для созданной брони. Сумма — по ФАКТИЧЕСКОЙ брони
    (скидка/сертификат известны только после `book`). None — депозит не нужен
    (сертификат закрыл цену): вызывающий идёт обычным путём.

    Ревью H3: любая ошибка оплаты — не «бронь без оплаты», а отмена брони через FSM
    без писем и та же нейтральная просьба позвонить."""
    from . import no_show_rule
    from .notifications import enqueue_booking_email

    if len(bookings) > 1:  # группа периодов: депозит одной брони не держит N слотов
        _rule_cancel(bookings)
        messages.error(request, no_show_rule.call_message(tenant))
        return "back"
    booking = bookings[0]
    cents = no_show_rule.amount_cents(tenant, base_deposit, payable(booking))
    if cents <= 0:
        enqueue_booking_email(booking, "created")
        return None
    booking.deposit_cents = cents
    booking.payment_state = Booking.PAYMENT_PENDING
    booking.save(update_fields=["deposit_cents", "payment_state", "updated_at"])
    try:
        url = payments.deposit_checkout_url(
            booking, tenant, success_url=ok_url, cancel_url=cancel_url
        )
    except (stripe.error.StripeError, ValueError, OSError) as exc:
        # Сеть/Stripe/пустой connect_id. Ошибки БД сюда не ловим — они не «нет оплаты».
        connect.log_checkout_error("booking-no-show", booking.pk, exc)
        _rule_cancel(bookings)
        messages.error(request, no_show_rule.call_message(tenant))
        return "back"
    enqueue_booking_email(booking, "created")
    return redirect(url)


def _embed_redirect(name, embed, *, request=None, extra=(), **kwargs):
    """A4: redirect на именованный URL c сохранением ?embed=1 (флоу не выходит из iframe).
    С `request` несёт и `ch/cl` каталога города (В5 V5-5b: после ошибки брони гость
    возвращается на выбор, и канал не должен теряться). `extra` — пары выбора, которые
    гость не должен терять после ошибки (вариант/мастер/длительность — E4.4b)."""
    from urllib.parse import urlencode

    url = reverse(name, kwargs=kwargs) if kwargs else reverse(name)
    pairs = (
        ([("embed", "1")] if embed else [])
        + list(extra)
        + (attribution.query_tail(request) if request is not None else [])
    )
    return redirect(f"{url}?{urlencode(pairs)}" if pairs else url)


def termin_index(request):
    _require_booking_active(request)
    from .models import PassPlan

    embed = _is_embed(request)
    has_pass_plans = PassPlan.objects.filter(is_active=True).exists()  # A3: ссылка на абонементы
    # UB2-1/2-2/3-2: единая точка фасетов/поиска/сортировки листинга (FacetProvider).
    # Ветку «бизнес услуг» решаем ДО фасета/поиска — пустая выдача ?q=/?kollektion=
    # не должна переключать на листинг ресурсов.
    from apps.core import facets as facets_registry

    provider = facets_registry.provider_for("service")
    services_base = Service.objects.filter(is_active=True)
    if services_base.exists():  # G10: бизнес услуг — выбираем услугу, не ресурс
        q = (request.GET.get("q") or "").strip()
        # STU-15c: посетитель сильнее владельца — его `?sort=` побеждает дефолт из
        # настроек страницы (тот действует, пока выбора нет). Читаем СЫРОЙ конфиг:
        # значение клампится реестром сортировок провайдера.
        from apps.tenants import siteconfig as _sc

        _lcfg = page_settings.raw_config(request)
        sort = request.GET.get("sort") or (
            _lcfg.get("services_sort")
            if _lcfg.get("services_sort") in _sc.listing_sort_keys("services_sort")
            else ""
        )
        selected = provider.selected(request.GET)
        kollektion = selected["kollektion"]
        services_qs = provider.sort(
            provider.search(provider.apply(services_base, request.GET), q), sort
        )
        # Чипы подборок — из снимка ДО фасета (present-values).
        presented = provider.present(services_base, request.GET)
        collection_chips = presented["collection_chips"]
        # UB1-1: раскладка листинга из site_config (+черновик канвы при ?preview=1).
        # Ключ не задан → services_grid=None → шаблон держит легаси-грид (max-w-3xl).
        from apps.tenants import siteconfig

        raw_cfg = page_settings.raw_config(request)
        services_grid = None
        service_preset = ""
        # LAY-3a: раскладка уезжает в шаблон ЦЕЛИКОМ, а не только классами — иначе
        # `data-sf-*` не эмитятся и хвост неполного ряда с авто-колонками
        # (DL-11/DL-14/DL-15) на этом листинге мертвы, хотя контрол в Studio есть.
        # Ключ presence-minimal: без явного выбора владельца остаётся легаси-грид
        # шаблона, и атрибутов не будет — иначе они описали бы ДРУГУЮ сетку.
        services_layout = None
        if isinstance((raw_cfg or {}).get("service_index_layout"), dict):
            cfg = siteconfig.normalize(raw_cfg)
            services_layout = cfg["service_index_layout"]
            services_grid = siteconfig.grid_class_string(cfg["service_index_layout"])
            # MEN-18: прайс-вид услуг — шаблон ветвится по префиксу "preisliste"
            # (как каталог по catalog_preset); сеточные пресеты идут через grid.
            service_preset = cfg["service_index_layout"]["preset"]
        # STU-18d: композиция страницы (вкладки/полки/указатель/боковая колонка/
        # обложка). Под-сущность листинга услуг — ПОДБОРКА владельца: та же, что
        # даёт чипы фасета, поэтому второй таксономии не заводим.
        _base_url = reverse("storefront-termin")
        _embed_q = "&embed=1" if embed else ""

        def _entries():
            return [
                {
                    "label": c["label"],
                    "url": f"{_base_url}?kollektion={c['slug']}{_embed_q}",
                    "active": kollektion == c["slug"],
                    "count": services_base.filter(collections__slug=c["slug"]).count(),
                }
                for c in collection_chips
            ]

        def _shelves():
            out = []
            for c in collection_chips:
                qs = services_base.filter(collections__slug=c["slug"])
                items = list(qs[:8])
                if not items:
                    continue
                total = qs.count()
                out.append(
                    {
                        "label": c["label"],
                        "slug": c["slug"],
                        "url": f"{_base_url}?kollektion={c['slug']}{_embed_q}",
                        "items": items,
                        "total": total,
                        "more": total > len(items),
                    }
                )
            return out

        # FB-34.50.2: у устройства «Preisliste» услуги — прайс с «Ihr Besuch». Другой вид списка,
        # выбранный владельцем в Студии, остаётся прежней страницей. Подборки у прайса — разделы:
        # вкладки, полки и указатель их бы повторили, остаётся только обложка.
        from apps.tenants import sitetemplates

        shown_cfg = sitetemplates.layout_config(request, siteconfig.normalize(raw_cfg))
        view = (shown_cfg.get("service_index_layout") or {}).get("preset", "preisliste")
        layout = sitetemplates.layout_of(shown_cfg) if view.startswith("preisliste") else ""
        as_price_list = layout in sitetemplates.SALON_LAYOUTS

        comp = listing_composition.context(
            raw_cfg,
            "services",
            entries=None if as_price_list else _entries,
            shelves=None if as_price_list else _shelves,
            hero=lambda: listing_composition.hero_from_tenant(request.tenant, raw_cfg),
            kind="service",
        )
        if as_price_list:
            from . import price_menu, salon_start

            # FB-34.50.7, .10: услуги по минутам — выбора на месте нет
            by_time = layout in ("salon_heute", "salon_auszeit")
            part = request.GET.get("box") == "1" and not by_time
            if part and request.GET.get("start") == "1":  # кусок главной (FB-34.50.3)
                data = salon_start.context(request, tail=_flow_qs(request, embed))
                if data is None:
                    raise Http404
                return _render_embed(
                    request, "storefront/salon_preise/_start_teile.html", {"sp": data}, embed
                )
            name = "_teil" if part else "preise"
            tail = _flow_qs(request, embed)
            # касса записи закрыта — времени не обещаем
            with_times = salon_start.times_allowed(request, picked=by_time or None)
            params = request.GET
            if by_time:  # выбора на месте нет: у карточки обычная длина, поиск и хвост остаются
                params = request.GET.copy()
                for name_ in ("leistung", "variante", "laenge", "tag", "slot"):
                    params.pop(name_, None)
            prices = price_menu.context(
                services_qs,
                services_base,
                request.tenant,
                params,
                tail=tail,
                only=kollektion,
                default_order=not sort,
                with_times=with_times,
            )
            page_name = f"storefront/salon_preise/{name}.html"
            if layout == "salon_auszeit":
                from . import salon_time

                page_name = "storefront/salon_auszeit/leistungen.html"
                prices["zeit"] = salon_time.page(
                    prices["price_sections"],
                    request.tenant,
                    params,
                    tail=tail,
                    with_times=with_times,
                )
            elif by_time:
                from . import today_free

                page_name = "storefront/salon_heute/leistungen.html"

                prices["minuten"] = today_free.by_minutes(
                    prices["price_sections"], request.tenant, tail=tail, with_times=with_times
                )
            return _render_embed(
                request,
                page_name,
                {
                    **prices,
                    "has_pass_plans": has_pass_plans,
                    "q": q,
                    "collection_chips": collection_chips,
                    "active_kollektion": kollektion,
                    "video_available": presented["video_available"],
                    "active_video": selected["video"],
                    **comp,
                },
                embed,
            )
        return _render_embed(
            request,
            "storefront/service_index.html",
            {
                "services": services_qs,
                "has_pass_plans": has_pass_plans,
                "services_grid": services_grid,
                "services_layout": services_layout,
                "service_preset": service_preset,
                # UB2-2: тулбар каркаса (поиск + сортировка); embed/подборку несём в carry.
                "show_listing_toolbar": True,
                "q": q,
                "sort": sort,
                "sort_options": provider.sort_options(),
                "toolbar_hidden": ([("embed", "1")] if embed else [])
                + ([("kollektion", kollektion)] if kollektion else [])
                + ([("video", "1")] if selected["video"] else []),
                # UB3-2: чипы подборок (фасет ?kollektion=<slug>).
                "collection_chips": collection_chips,
                "active_kollektion": kollektion,
                # LS-1: чип «📹 Video-Beratung» (?video=1) — авто при ≥1 видео-услуге.
                "video_available": presented["video_available"],
                "active_video": selected["video"],
                **comp,
            },
            embed,
        )
    # KA-12 GA-4: столы с местами — одной карточкой «Tisch reservieren» (стол
    # подбирается сам); отдельно их не показываем. «Nur vor Ort» — не показываем вовсе.
    tables = table_rules.online_tables()
    has_tables = tables.exists()
    resources = Resource.objects.filter(is_active=True, bookable_online=True)
    if has_tables:
        resources = resources.exclude(pk__in=tables.values("pk"))
    if has_tables and not resources.exists() and not has_pass_plans:
        return _embed_redirect("storefront-tisch", embed)
    if not has_tables and resources.count() == 1 and not has_pass_plans:
        return _embed_redirect("storefront-termin-slots", embed, pk=resources.first().pk)
    return _render_embed(
        request,
        "storefront/booking_index.html",
        {
            "resources": resources,
            "has_pass_plans": has_pass_plans,
            "table_booking": has_tables,
            # T4: ни услуг, ни ресурсов — в предпросмотре дизайна показываем примеры
            **({} if resources.exists() else design_samples.listing_context(request, "services")),
        },
        embed,
    )


def karten(request):
    """A3: публичная покупка Mehrfachkarte — список тарифов (PassPlan)."""
    _require_booking_active(request)
    from .models import PassPlan

    tenant = getattr(request, "tenant", None)
    can_buy = getattr(tenant, "payments_enabled", False) and connect.is_connect_configured()
    plans = PassPlan.objects.filter(is_active=True).select_related("service")
    return render(request, "storefront/passes.html", {"plans": plans, "can_buy": can_buy})


def karte_kaufen(request, pk):
    """A3: купить тариф абонемента → Stripe Checkout на счёт бизнеса."""
    _require_booking_active(request)
    from . import pass_payments
    from .models import PassPlan

    if request.method != "POST":
        return redirect("storefront-karten")
    if request.POST.get("website"):  # honeypot
        return redirect("storefront-karten")
    if not readiness.sell_allowed(request.tenant, "termine"):  # AIS W4-5d: гейт кассы
        messages.error(request, readiness.NEUTRAL_MESSAGE)
        return redirect("storefront-karten")
    if ratelimit.hit("karte", ratelimit.client_ip(request), limit=RL_LIMIT, window=RL_WINDOW):
        return HttpResponse(status=429)
    plan = get_object_or_404(PassPlan, pk=pk, is_active=True)
    tenant = getattr(request, "tenant", None)
    name = request.POST.get("name", "").strip()
    email = request.POST.get("email", "").strip()
    if not (name and email):
        messages.error(request, _("Please enter your name and email."))
        return redirect("storefront-karten")
    if not (getattr(tenant, "payments_enabled", False) and connect.is_connect_configured()):
        messages.error(request, _("Online purchase isn't available — please buy on site."))
        return redirect("storefront-karten")
    ok_url = request.build_absolute_uri(reverse("storefront-karten")) + "?bought=1"
    cancel_url = request.build_absolute_uri(reverse("storefront-karten"))
    try:
        return redirect(
            pass_payments.pass_checkout_url(
                plan, tenant, name=name, email=email, success_url=ok_url, cancel_url=cancel_url
            )
        )
    except stripe.error.StripeError as exc:
        connect.log_checkout_error("pass", plan.pk, exc)
        messages.error(request, _("Payment could not be started — please try again."))
        return redirect("storefront-karten")


def service_detail(request, pk):
    """Страница услуги: описание + ВЫБОР ВРЕМЕНИ на одном экране.

    Фидбэк владельца 2026-07-31: раньше деталь была SEO-страницей с кнопкой,
    которая ПЕРЕЗАГРУЖАЛА витрину на отдельный слот-пикер — гость жал «забронировать»
    и только после перезагрузки видел календарь. Теперь календарь и времена видны
    сразу, а кнопка брони появляется по выбору времени (двухшаговый buy-box).
    Старый адрес `/termin/leistung/<pk>/` остаётся (письма, QR, внешние ссылки) и
    показывает ту же страницу.

    Исключение — услуги, у которых первичное действие «запрос сметы» (A7/A9
    Handwerker, override `primary_service_cta='request'`): там бизнес СПЕЦИАЛЬНО
    хочет сначала заявку, а не бронь, поэтому деталь остаётся страницей с парой
    CTA (замки test_service_detail_primary_action_request_override и др.).
    """
    _require_booking_active(request)
    service = get_object_or_404(Service, pk=pk, is_active=True)
    tenant = getattr(request, "tenant", None)
    from apps.core import archetypes

    if archetypes.primary_service_action(service, tenant) == "request":
        return render(
            request,
            "storefront/service_detail.html",
            _service_rich_context(request, service, tenant),
        )
    return service_slots(request, pk, detail=True)


def service_slots(request, pk, detail=False):
    """G10: свободные старты под услугу (по всем ресурсам), форма брони."""
    _require_booking_active(request)
    service = get_object_or_404(Service, pk=pk, is_active=True)
    day = _parse_day(request.GET.get("tag"), _horizon_days(service))
    today = timezone.localdate()
    # #4: опциональный выбор конкретного мастера/ресурса (если их несколько).
    # KA-12 E4.2a: только мастера, которые оказывают эту услугу (навыки).
    resources = availability.service_pool(service)
    chosen = None
    rid = request.GET.get("resource", "")
    if rid:
        chosen = next((r for r in resources if str(r.pk) == rid), None)
    # HF-7: длина брони = N единиц услуги подряд (?dauer=N). Сетка считается на
    # суммарную длительность — старт годится, только если свободен ВЕСЬ отрезок.
    units = _parse_units(request.GET.get("dauer"))
    # KA-12 E4.4b: вариант услуги (длина/цена — дельты к услуге). Ссылки строит
    # сервер: чужой/выключенный/мусорный вариант = подделка → 404.
    variants = pricing.active_variants(service)
    raw_variant = request.GET.get("variante")
    variant, variant_ok = pricing.resolve_variant(service, raw_variant)
    salon = _salon_pages(request, _is_embed(request))
    if salon and not variant_ok and pricing.is_stale_variant(service, raw_variant):
        # остальной выбор гостя остаётся, вариант — основной, и об этом сказано
        messages.info(request, _("This option is no longer available. Please pick another."))
        variant, variant_ok = None, True
    if not variant_ok:
        if pricing.is_stale_variant(service, raw_variant):
            messages.info(request, _("This option is no longer available. Please pick another."))
            return _embed_redirect(
                "storefront-service-slots", _is_embed(request), request=request, pk=service.pk
            )
        raise Http404
    if salon:
        return _salon_service(
            request, service, variant=variant, resources=resources, chosen=chosen, detail=detail
        )
    variant_pairs = [("variante", str(variant.pk))] if variant is not None else []
    variant_qs = "".join(f"&{k}={v}" for k, v in variant_pairs)
    tail = attribution.query_tail(request) + variant_pairs
    unit_minutes = pricing.effective_minutes(service, variant)
    total_minutes = units * unit_minutes
    starts = availability.service_slots(
        service, day, resource=chosen, duration_minutes=total_minutes, base_pool=resources
    )
    # R3 empty-state: день без слотов → ближайший свободный старт (перехват
    # уходящего клиента). Скан от завтра выбранного дня; вычисляем лишь при пустом.
    next_free = None
    if not starts:
        next_free = availability.next_free_slot(
            service,
            day + timedelta(days=1),
            max_days=_horizon_days(service),
            resource=chosen,
            duration_minutes=total_minutes,
        )
    # HF-6c (фидбэк владельца: «нельзя выбрать услугу сразу на 2-3 времени»):
    # выбор — СПИСОК стартов (?slot=A&slot=B). Валидируем каждый по живой сетке,
    # порядок — как в сетке, кап — тот же, что у services.book_many.
    raw_slots = request.GET.getlist("slot")
    picked = {r for r in raw_slots if r}
    # Сетка стартов идёт с шагом расписания, а услуга может длиться дольше шага
    # (демо-прокат — 8 часов при шаге 30 мин): соседние времена ПЕРЕСЕКАЮТСЯ и
    # вместе не бронируются. Пересечения выкидываем здесь и гасим в сетке ниже —
    # иначе гость набирал заведомо невозможный набор и получал отказ на отправке.
    duration = timedelta(minutes=total_minutes)
    selected_list = []
    for one in starts:
        if one.isoformat() not in picked:
            continue
        if any(one < k + duration and k < one + duration for k in selected_list):
            continue
        selected_list.append(one)
        if len(selected_list) >= services.MAX_GROUP_SLOTS:
            break
    # Выбор с ДРУГИХ дней несём через URL, чтобы навигация по дням его не теряла.
    # Мусор и «протухшие» времена ТЕКУЩЕГО дня (их уже нет в сетке — заняли)
    # отбрасываем: иначе POST падал бы целиком из-за слота, которого гость не видит.
    other_day_dts = []
    for raw in sorted(picked - {s.isoformat() for s in starts}):
        one = _parse_start(raw)
        if one is None or one.date() == day:
            continue
        other_day_dts.append(one)
    other_day_dts = other_day_dts[: max(0, services.MAX_GROUP_SLOTS - len(selected_list))]
    other_days = [s.isoformat() for s in other_day_dts]
    selected = selected_list[0] if selected_list else None
    # Чистый набор: только то, что реально уйдёт в POST (он же — состояние ссылок).
    picked = {s.isoformat() for s in selected_list} | set(other_days)
    # Времена всей брони в хронологии — hidden-поля формы и её заголовок.
    booking_slots = sorted(selected_list + other_day_dts)
    tenant = getattr(request, "tenant", None)
    from apps.core import extras as extras_engine

    # A3: месяц-сетка наличия — день кликабелен, если у услуги есть свободный старт
    # (на выбранном мастере или любом). resource-параметр несём в ссылки дня.
    max_day = today + timedelta(days=_horizon_days(service))
    cal = _slot_month(
        lambda d: bool(
            availability.service_slots(
                service,
                d,
                resource=chosen,
                duration_minutes=total_minutes,
                base_pool=resources,
            )
        ),
        _cal_first(request, day),
        today,
        max_day,
    )
    from apps.core.sellable import sellable_for

    ctx = {
        "service": service,
        # UA3-2: контракт для _buybox; buybox_ready = валидный выбранный слот
        # (сервер всё равно ре-валидирует в service_book).
        # HF-6c: форма нужна при ЛЮБОМ выбранном времени — в том числе когда гость
        # ушёл на соседний день добирать периоды (иначе набор есть, а оформить нечем).
        "sellable": sellable_for("service", service, buybox_ready=bool(booking_slots)),
        "day": day,
        "starts": starts,
        # FB-34.50.40: услугу оказывают, но записаться можно только у нас
        "nobody_online": not resources and bool(availability.providers(service)),
        "next_free": next_free,  # R3: ближайший свободный старт (empty-state)
        "selected": selected,
        # HF-6c: мультивыбор — список выбранных стартов этого дня + с других дней.
        "selected_list": selected_list,
        "booking_slots": booking_slots,
        "selected_isos": [s.isoformat() for s in booking_slots],
        "cross_day": bool(other_day_dts),
        "other_day_slots": other_days,
        "selected_count": len(booking_slots),
        # Навигация по дням несёт уже выбранные времена (иначе набор терялся).
        "slot_qs_prev": _slot_carry_qs(
            day - timedelta(days=1),
            chosen,
            selected_list,
            other_days,
            embed=_is_embed(request),
            units=units,
            tail=tail,
        ),
        "slot_qs_next": _slot_carry_qs(
            day + timedelta(days=1),
            chosen,
            selected_list,
            other_days,
            embed=_is_embed(request),
            units=units,
            tail=tail,
        ),
        "slot_toggles": _slot_toggles(
            day,
            chosen,
            starts,
            picked,
            selected_list,
            duration,
            embed=_is_embed(request),
            units=units,
            tail=tail,
        ),
        # HF-7: выбор длительности — чипы «1× / 2× / …» над сеткой; отрезки
        # (начало-конец) для честного заголовка формы «09:00–12:00».
        "selected_spans": [{"start": x, "end": x + duration} for x in selected_list],
        "booking_spans": [{"start": x, "end": x + duration} for x in booking_slots],
        "units": units,
        "unit_minutes": unit_minutes,
        "total_minutes": total_minutes,
        "unit_options": _unit_options(
            day,
            chosen,
            service,
            units,
            embed=_is_embed(request),
            tail=tail,
            unit_minutes=unit_minutes,
        ),
        "max_group_slots": services.MAX_GROUP_SLOTS,
        # Пикер «Choose your specialist» — только при >1 ресурсе И когда ресурсы
        # — ЛЮДИ с профилем (фото/должность/био, A3). Технические ресурсы отеля/
        # мастерской (Wellnessbereich, Bühne) гость не выбирает — назначение
        # автоматическое (фидбэк владельца 2026-08-04).
        "resources": (
            resources
            if len(resources) > 1 and any(r.photo_url or r.title or r.bio for r in resources)
            else []
        ),
        "chosen_resource": chosen,
        # #7 доп-услуги; MX-2 — scope-wide + адресные ЭТОЙ услуги.
        "extras": extras_engine.active_for(
            "booking", entity_kind="service", entity_id=str(service.pk)
        ),
        # KA-12 E6.4c: общая строка политики для ВСЕХ (не вывод о человеке) +
        # e-mail обязателен, пока правило включено.
        "no_show_terms": _no_show_terms(request),
        "deposit_required": service.deposit_cents > 0
        and getattr(tenant, "payments_enabled", False),
        # SH-23c: способ оплаты и «кто покупает» — общий реестр.
        **_payment_ctx(tenant, "booking"),
        "deposit_eur": f"{service.deposit_cents / 100:.2f}".replace(".", ","),
        "passes_enabled": _passes_enabled(),  # G9: поле Mehrfachkarte-Code
        "prev_day": day - timedelta(days=1) if day > today else None,
        "next_day": day + timedelta(days=1) if day < max_day else None,
        "cal_qs": (f"&resource={chosen.pk}" if chosen else "") + variant_qs,  # A3: параметр дня
        # KA-12 E4.4b: чипы вариантов (смена варианта сбрасывает выбранные времена —
        # длина другая) + параметр для ссылок/формы.
        "variant": variant,
        "variant_qs": variant_qs,
        "variant_param": variant_pairs[0][1] if variant_pairs else "",
        "variant_options": _variant_options(
            service,
            variants,
            variant,
            day,
            chosen,
            units,
            embed=_is_embed(request),
            tail=attribution.query_tail(request),
        ),
        # HF-5: цена на ВЫБРАННЫЙ день. Показываем ровно то, что спишем при брони
        # (тот же резолвер) — иначе гость видел базовую цену, а платил сезонную.
        "day_price_eur": pricing.variant_price_cents(service, day, variant) * units / 100,
        "day_price_label": pricing.season_label_for(service, day),
        "day_price_differs": pricing.price_cents_for(service, day) != service.price_cents,
        **cal,
    }
    # P6 «ценовой слой»: промо-метки на сетке — показываем ровно то, что спишет
    # service_book (тот же матчер, промо только у одиночной брони). Выбранный
    # мастер = его pk; «Anyone» = None → правила с resource_id честно НЕ
    # подсвечиваются (fail-closed: сервер может дать сюрприз в плюс, не в минус).
    from apps.promotions.price_layer import promo_for_service, service_promos

    _promos = service_promos(service)
    if _promos:
        _rid = chosen.pk if chosen else None
        _day_cents = pricing.variant_price_cents(service, day, variant)
        promo_banner = None
        for row in ctx["slot_toggles"]:
            hit = promo_for_service(service, row["start"], _rid, promos=_promos)
            hp = pricing.promo_with_variant(hit, variant)
            if hp is not None and hp < _day_cents:
                row["promo_eur"] = hp * units / 100
                if promo_banner is None:
                    promo_banner = {"title": hit[0].title_text, "eur": hp * units / 100}
        ctx["promo_banner"] = promo_banner
        # Промо-цена ВЫБРАННОГО времени в форме брони (зеркало service_book:
        # промо применяется только когда выбран ровно один период).
        if len(selected_list) == 1 and not other_days:
            hit = promo_for_service(service, selected_list[0], _rid, promos=_promos)
            hp = pricing.promo_with_variant(hit, variant)
            if hp is not None and hp < _day_cents:
                ctx["promo_price_eur"] = hp * units / 100
                ctx["promo_old_eur"] = _day_cents * units / 100
    embed = _is_embed(request)
    if request.GET.get("box") == "1":
        # Багфикс 2026-07-27: фрагмент #svc-box для fetch-свопа селектора
        # (выбор даты/времени без перезагрузки страницы; фолбэк — обычный GET).
        return render(
            request,
            "storefront/_service_slots_box.html",
            {
                **ctx,
                "embed": embed,
                "embed_qs": _flow_qs(request, embed),
                "attr": attribution.context(request),
            },
        )
    # HF-3 (фидбэк владельца #11): страница услуги — как карточка товара (галерея
    # слева, блок цены/выбора справа, описание и прочие секции ниже). Богатый
    # контент берём тем же билдером, что деталь, — двух разных «страниц услуги»
    # с расходящимся содержимым больше нет.
    rich = _service_rich_context(request, service, tenant)
    # Контракт sellable у слот-страницы СВОЙ: он несёт buybox_ready (выбран слот) —
    # без него двухшаговый buy-box никогда не показал бы POST-форму.
    rich.pop("sellable", None)
    ctx.update(rich)
    return _render_embed(request, "storefront/service_slots.html", ctx, embed)


def _salon_pages(request, embed) -> str:
    """Устройство салона, видом которого показать страницы услуги; "" — обычные страницы.
    Встройка на чужой сайт — прежняя форма."""
    from apps.tenants import siteconfig, sitetemplates

    if embed:
        return ""
    cfg = siteconfig.normalize(page_settings.raw_config(request))
    layout = sitetemplates.layout_of(sitetemplates.layout_config(request, cfg))
    return layout if layout in sitetemplates.SALON_LAYOUTS else ""


def _salon_service(
    request, service, *, variant, resources, chosen, detail, params=None, typed=None
):
    """FB-34.50.4: страница услуги и страница записи устройства «Preisliste»; `?box=1` — только
    куски, которые меняет выбор. `typed` — форма после отказа: контакты возвращаются гостю."""
    from . import salon_start, salon_termin, salon_time

    tenant = request.tenant
    till_open = readiness.sell_allowed(tenant, "termine")
    # сверх предела страница остаётся — без времён и с честным объяснением
    busy = till_open and not salon_start.times_allowed(request, picked=True)
    layout = _salon_pages(request, False)
    by_time = layout == "salon_auszeit"
    data = salon_termin.context(
        service,
        tenant,
        request.GET if params is None else params,
        variant=variant,
        resources=resources,
        chosen=chosen,
        detail=detail,
        with_times=till_open and not busy,
        **({"days": salon_time.AXIS_DAYS} if by_time else {}),
    )
    data["busy"] = busy
    if by_time and detail:  # FB-34.50.11: процедура — «для себя» и «в подарок» рядом
        data["fuer_mich"] = salon_time.for_me(data)
        # длины 30 / 60 / 90 стоят в «Für mich»; имена вариантов — прежним списком ниже
        same = {d["variant"]: d for d in salon_time.durations(service, data["visit"]["day"])}
        data["dauer"] = [{**o, **same[o["variant"]]} for o in data["lengths"] if same]
        # сертификат — на целые евро в своих границах; иначе сумму выбирает гость
        from apps.loyalty.public_views import GIFT_MAX_EUR, GIFT_MIN_EUR

        euros, rest = divmod(data["visit"]["cents"], 100)
        data["gift_eur"] = euros if not rest and GIFT_MIN_EUR <= euros <= GIFT_MAX_EUR else 0
    elif by_time:
        data["zeit"] = salon_time.booking(data, tenant, tail=_flow_qs(request, False))
    data["visit"]["nobody_online"] = not resources
    if not detail and layout == "salon_heute":  # FB-34.50.7: запись фразой
        from . import today_free

        data["satz"] = today_free.sentence(
            data["visit"],
            tenant,
            people=bool(data["people"]),
            chosen=chosen,
            tail=_flow_qs(request, False),
            with_times=till_open and not busy,
        )
    if not detail and layout == "salon_team":  # FB-34.50.9: мастер выбран
        from . import salon_team

        data["bei"] = salon_team.visit(data, _shown_team(request), tenant, chosen)
    if not detail and layout == "salon_arbeiten":  # FB-34.50.13: работа приехала с гостем
        from . import salon_works

        data["arbeit"] = salon_works.booking(data["choice"].get("arbeit"), data, tenant)
    name = ("leistung" if detail else "termin") + (
        "_teile" if request.GET.get("box") == "1" and typed is None else ""
    )
    if detail and not name.endswith("_teile"):
        data = {**_service_rich_context(request, service, tenant), **data}
    data.update(
        {
            "typed": typed,
            "till_open": till_open,
            "passes_enabled": _passes_enabled(),
            "no_show_terms": _no_show_terms(request),
            "deposit_required": data["deposit"] > 0 and getattr(tenant, "payments_enabled", False),
            **_payment_ctx(tenant, "booking"),
        }
    )
    design = "salon_auszeit" if by_time and name == "leistung" else "salon_preise"
    response = _render_embed(request, f"storefront/{design}/{name}.html", data, False)
    if typed is not None:  # на странице — личные данные гостя
        response["Cache-Control"] = "no-store"
    return response


def _service_rich_context(request, service, tenant) -> dict:
    """Богатый контент услуги: галерея-контракт, секции тела, отзывы, апселл.

    Общий для детали (`service_detail`) и страницы слотов (HF-3): обе показывают
    одну и ту же услугу, и расхождение содержимого между ними было бы багом по
    построению. Выбор слота сюда НЕ входит — он остаётся частью слот-страницы.
    """
    # KA-12 E4.2a: «Team» услуги — её мастера (навыки), иначе все; и те, к кому только в салоне.
    resources = availability.providers(service)
    from apps.core import archetypes, detail_parts, detail_sections
    from apps.core.sellable import sellable_for
    from apps.reviews import services as review_services
    from apps.tenants import siteconfig

    # UA4-1 slice C: скрытые секции детали услуги (билдер) — под ?preview=1 из черновика.
    _raw = page_settings.raw_config(request)
    from apps.core import object_structure

    # FB-33 M6b1a: эффективная страница услуги (своя копия — её строки, разделы, шаблон)
    own_page = detail_parts.object_page(request, _raw, "service", service)
    _raw = detail_parts.request_page_config(request, _raw, own_page)
    # FB-29.4b: общие настройки + отличия этой услуги (свои показ/скрытие, шаблон).
    _hidden = object_structure.effective_hidden(_raw, "booking", service)
    # Фидбэк 2026-08-04: пикер «выбор специалиста» и секция «Team» — только когда
    # ресурсы — ЛЮДИ с профилем (фото/должность/био, A3). Технические ресурсы
    # отеля/мастерской (Wellnessbereich, Rezeption, Bühne) гость не выбирает —
    # назначение автоматическое. Тот же гейт — во фрагменте ?box=1 (основной ctx).
    _team = (
        resources
        if len(resources) > 1 and any(r.photo_url or r.title or r.bio for r in resources)
        else []
    )
    # UA4-2: data-driven секции тела детали — порядок из реестра (booking), видимость =
    # (контент присутствует) И (не скрыта в билдере). Шаблон рендерит их циклом
    # (вместо per-template if/elif); замок — снапшот-паритет тест порядка секций.
    # B3: кросс-селл товаров на детали услуги — featured-first (реюз корзиночного
    # приёма), только при активном модуле catalog и наличии товаров.
    _upsell = []
    if tenant is not None and tenant.is_module_active("catalog"):
        from apps.catalog.models import Product
        from apps.promotions.price_layer import attach_promos

        # цена акции и предзагрузка вариантов — как у карточек каталога (ревью FB-34.D2)
        _upsell = attach_promos(
            Product.objects.filter(is_active=True).order_by("-is_featured", "-created_at")[:4]
        )
    # LS-1: wa.me-CTA видео-консультации — только у видео-услуги при заданном
    # номере WhatsApp бизнеса (ссылка генерится на лету, ничего не храним).
    from apps.core.whatsapp import wa_link

    _video_wa_url = (
        wa_link(getattr(tenant, "whatsapp_number", ""), f"Video-Beratung: {service.name}")
        if service.is_video and tenant is not None
        else ""
    )
    _present = {
        "description": bool(service.description),
        "video": bool(_video_wa_url),
        "attributes": bool(service.attributes_list),
        "faq": bool(service.faq_list),
        "team": bool(_team),
        "reviews": True,  # секция всегда есть (пустое состояние «ещё нет отзывов»)
        "upsell": bool(_upsell),
    }
    _section_template = {
        "description": "storefront/sections/detail/_service_description.html",
        "video": "storefront/sections/detail/_service_video.html",
        "attributes": "storefront/sections/detail/_service_attributes.html",
        "faq": "storefront/sections/detail/_service_faq.html",
        "team": "storefront/sections/detail/_service_team.html",
        "reviews": "storefront/_entity_reviews.html",
        "upsell": "storefront/sections/detail/_service_upsell.html",
    }
    # STU-15b: подпись секции — из ЕДИНОГО реестра (UA4-1). Нужна раскладке «Tabs»:
    # заголовок вкладки обязан звучать так же, как пункт в инспекторе Studio.
    _labels = detail_sections.section_labels("booking")
    body_sections = [
        {
            "key": k,
            "label": _labels.get(k, k),
            "template": _section_template[k],
            "visible": _present.get(k, False) and k not in _hidden,
        }
        # FB-31 P5: порядок — из «Seitenaufbau» (`service_detail.order`, без ключа — реестр)
        # R8: у услуги может быть свой порядок «nur hier»
        for k in object_structure.effective_full_order(_raw, "booking", service)
        if k in _section_template
    ]
    _rows = (siteconfig.normalize(_raw).get("page_blocks") or {}).get("service_detail") or []
    _full = object_structure.effective_full_order(_raw, "booking", service)
    _own = detail_parts.own_anchors(_raw, "service", service, _full)  # R8: свои блоки

    return {
        "service": service,
        "own_page": own_page,
        # LS-1: wa.me-ссылка видео-консультации (пусто = секция не видна).
        "video_wa_url": _video_wa_url,
        # UA2-1 (U-A): единый контракт продаваемой сущности (шов UA3/UA4).
        "sellable": sellable_for("service", service),
        # UA3-1 (реш.2): основное действие детали — booking | request (override).
        "primary_action": archetypes.primary_service_action(service, tenant),
        "resources": _team,
        "upsell": _upsell,
        "jobs_active": bool(tenant and tenant.is_module_active("jobs")),
        # KA-12 E6.4c: общая строка политики для ВСЕХ (не вывод о человеке) +
        # e-mail обязателен, пока правило включено.
        "no_show_terms": _no_show_terms(request),
        "deposit_required": service.deposit_cents > 0
        and getattr(tenant, "payments_enabled", False),
        # SH-23c: способ оплаты и «кто покупает» — общий реестр.
        **_payment_ctx(tenant, "booking"),
        "deposit_eur": f"{service.deposit_cents / 100:.2f}".replace(".", ","),
        # UA4-4b: отзывы об услуге (generic reviews.Review, только верифиц. клиенты).
        "reviews": list(review_services.published_for("service", service.pk)),
        "review_summary": review_services.summary("service", service.pk),
        "review_form_token": uuid.uuid4().hex,
        "review_action": reverse("storefront-service-review", args=[service.pk]),
        # UA4-1 slice C: скрытые секции (для совместимости/отладки); рендер — через body_sections.
        "detail_hidden": _hidden,
        # UA4-2: упорядоченные секции тела детали (data-driven рендер).
        "body_sections": body_sections,
        # FB-31 P5: свои блоки между разделами (пусто — прежняя разметка)
        "detail_flow": detail_parts.flow(
            _rows,
            "service_detail",
            [x["key"] for x in body_sections if x["visible"]],
            _full,
            own=_own,
        ),
        "detail_tail_part": detail_parts.tail_part(_rows, "service_detail", _full),
        # STU-15b: раскладка страницы детали услуги ("" | tabs | breit).
        "detail_layout": object_structure.effective_layout(_raw, "service", service),
    }


def service_review_submit(request, pk):
    """UA4-4b: приём отзыва об услуге (только верифицированный клиент — есть бронь
    этой услуги по e-mail). Один отзыв на (услуга, email) — повтор обновляет."""
    _require_booking_active(request)
    service = get_object_or_404(Service, pk=pk, is_active=True)
    from apps.reviews.submit import handle_review_submit

    return handle_review_submit(
        request,
        entity_kind="service",
        obj=service,
        detail_url=reverse("storefront-service-detail", args=[service.pk]),
    )


def _variant_options(service, variants, current, day, resource, units, *, embed, tail):
    """KA-12 E4.4b: чипы «Standard» (базовая услуга, без параметра) + вариантов услуги
    («Lang · 90 Min · 42 €»). Смена варианта сбрасывает выбранные времена и длительность
    (длина другая — прежние «N×» могли бы не влезть)."""
    from urllib.parse import urlencode

    if not variants:
        return []
    rows = []
    for v in [None, *variants]:
        pairs = [("tag", day.isoformat())]
        if resource is not None:
            pairs.append(("resource", str(resource.pk)))
        if v is not None:
            pairs.append(("variante", str(v.pk)))
        if embed:
            pairs.append(("embed", "1"))
        pairs += list(tail)
        rows.append(
            {
                "name": v.name_localized() if v is not None else _("Standard"),
                "minutes": pricing.effective_minutes(service, v),
                "eur": pricing.variant_price_cents(service, day, v) / 100,
                "selected": (current is None)
                if v is None
                else (current is not None and v.pk == current.pk),
                "url": "?" + urlencode(pairs),
            }
        )
    return rows


def _unit_options(
    day, resource, service, units, *, embed=False, tail=(), unit_minutes=None
) -> list[dict]:
    """HF-7: чипы длительности («1× 90 Min · 09:00–10:30» … ) — сколько единиц
    услуги подряд. Показываем только те N, для которых в этот день ЕСТЬ старт:
    предлагать заведомо невозможную длину нечестно."""
    from urllib.parse import urlencode

    rows = []
    base = availability.service_pool(service)
    unit_minutes = unit_minutes or service.duration_minutes
    for n in range(1, MAX_UNITS + 1):
        total = n * unit_minutes
        if n > 1 and not availability.service_slots(
            service, day, resource=resource, duration_minutes=total, base_pool=base
        ):
            continue
        pairs = [("tag", day.isoformat())]
        if resource is not None:
            pairs.append(("resource", str(resource.pk)))
        if n > 1:
            pairs.append(("dauer", str(n)))
        if embed:
            pairs.append(("embed", "1"))
        pairs += list(tail)  # В5 V5-5b: ch/cl каталога города
        rows.append(
            {
                "n": n,
                "minutes": total,
                "selected": n == units,
                "url": "?" + urlencode(pairs),
            }
        )
    return rows if len(rows) > 1 else []


def _slot_carry_qs(
    day, resource, selected_list, other_days, *, embed=False, units=1, tail=()
) -> str:
    """HF-6c: query-хвост, СОХРАНЯЮЩИЙ выбранные времена при навигации по дням.

    Без него переход на соседний день терял уже отмеченные слоты — а гость
    как раз и хочет набрать два-три времени, возможно на разных днях.
    """
    from urllib.parse import urlencode

    pairs = [("tag", day.isoformat())]
    if resource is not None:
        pairs.append(("resource", str(resource.pk)))
    if units > 1:
        pairs.append(("dauer", str(units)))
    for iso in [s.isoformat() for s in selected_list] + list(other_days):
        pairs.append(("slot", iso))
    if embed:
        pairs.append(("embed", "1"))
    pairs += list(tail)  # В5 V5-5b: ch/cl каталога города
    return "?" + urlencode(pairs)


def _slot_toggles(
    day, resource, starts, picked, selected_list, duration, *, embed=False, units=1, tail=()
) -> list:
    """HF-6c: для каждого старта — ссылка, которая ДОБАВЛЯЕТ или СНИМАЕТ его.

    Мультивыбор без JS: состояние живёт в URL (?slot=A&slot=B), клик по времени
    переключает его. `picked` уже очищен вьюхой и включает выбор с других дней —
    его ссылки несут как есть. Старт, ПЕРЕСЕКАЮЩИЙСЯ с уже выбранным (услуга
    длиннее шага сетки), помечаем `blocked`: кликать его нечестно — бронь всё
    равно не состоится.
    """
    from urllib.parse import urlencode

    rows = []
    for start in starts:
        iso = start.isoformat()
        chosen_now = iso in picked
        blocked = not chosen_now and any(
            start < k + duration and k < start + duration for k in selected_list
        )
        keep = [x for x in picked if x != iso] if chosen_now else list(picked) + [iso]
        pairs = [("tag", day.isoformat())]
        if resource is not None:
            pairs.append(("resource", str(resource.pk)))
        if units > 1:
            pairs.append(("dauer", str(units)))
        pairs += [("slot", x) for x in sorted(keep)]
        if embed:
            pairs.append(("embed", "1"))
        pairs += list(tail)  # В5 V5-5b: ch/cl каталога города
        rows.append(
            {
                "start": start,
                "selected": chosen_now,
                "blocked": blocked,
                "url": "?" + urlencode(pairs),
            }
        )
    return rows


def service_book(request, pk):
    _require_booking_active(request)
    embed = _is_embed(request)  # A4: сохраняем iframe-режим во всём флоу
    if request.method != "POST":
        return _embed_redirect("storefront-service-slots", embed, request=request, pk=pk)
    service = get_object_or_404(Service, pk=pk, is_active=True)
    if request.POST.get("website"):  # honeypot
        return _embed_redirect("storefront-service-slots", embed, request=request, pk=pk)
    chosen = variant = None
    back = []
    salon = _salon_pages(request, embed)

    def refuse(without=""):
        """Отказ: на прежней странице — возврат к выбору; у «Preisliste» — та же страница с
        набранным (FB-34.50.4). `without` — доплата, которой больше нет: снимаем её с выбора."""
        if not salon:
            return _embed_redirect(
                "storefront-service-slots", embed, request=request, extra=back, pk=pk
            )
        from . import salon_termin

        params = salon_termin.params_from_post(request)
        if without:
            from apps.core import extras as extras_engine

            gone = {
                str(e.pk)
                for e in extras_engine.active_for(
                    "booking", entity_kind="service", entity_id=str(service.pk)
                )
                if e.label == without
            }
            params.setlist("extra", [x for x in params.getlist("extra") if x not in gone])
        return _salon_service(
            request,
            service,
            variant=variant,
            resources=availability.service_pool(service),
            chosen=chosen,
            detail=False,
            params=params,
            typed=request.POST,
        )

    if ratelimit.hit("termin", ratelimit.client_ip(request), limit=RL_LIMIT, window=RL_WINDOW):
        if salon:
            messages.error(
                request,
                _("Zu viele Versuche. Bitte warten Sie einige Minuten oder rufen Sie uns an."),
            )
            response = refuse()
            response.status_code = 429
            return response
        return HttpResponse(status=429)
    # HF-6c: гость мог отметить НЕСКОЛЬКО времён — приходит список `start`.
    # Разбираем все, порядок сохраняем; кривой формат = 404 (как было).
    try:
        picked_starts = [
            datetime.fromisoformat(raw) for raw in request.POST.getlist("start") if raw
        ]
    except ValueError:
        raise Http404 from None
    if not picked_starts:
        raise Http404
    picked_starts = picked_starts[: services.MAX_GROUP_SLOTS]
    # #4: выбранный мастер/ресурс (если был) — бронируем именно его.
    rid = request.POST.get("resource", "")
    try:
        chosen = Resource.objects.filter(pk=rid, is_active=True).first() if rid else None
    except (ValidationError, ValueError):
        raise Http404 from None
    if salon and rid and (chosen is None or not chosen.bookable_online):
        # мастера выключили, пока форма была открыта: к другому молча не записываем
        chosen = None
        messages.error(request, _("Hier ist online nichts mehr frei. Bitte wählen Sie neu."))
        return refuse()
    # KA-12 E4.2a: подмена формы чужим мастером (не оказывает услугу) — не принимаем.
    if chosen is not None and not availability.has_skill(service, chosen):
        raise Http404
    # HF-7: гость мог взять услугу на НЕСКОЛЬКО единиц подряд («с 8:30 до 12:30»)
    # — длина брони и цена умножаются на число единиц, сетка проверяется на весь
    # отрезок. dauer вне капа/мусор → 1 (прежнее поведение).
    units = _parse_units(request.POST.get("dauer") or request.GET.get("dauer"))
    # KA-12 E4.4b: вариант из формы — только активный вариант ЭТОЙ услуги.
    raw_variant = request.POST.get("variante")
    variant, variant_ok = pricing.resolve_variant(service, raw_variant)
    if not variant_ok:
        if pricing.is_stale_variant(service, raw_variant):
            messages.error(request, _("This option is no longer available. Please pick another."))
            return refuse()
        raise Http404
    total_minutes = units * pricing.effective_minutes(service, variant)
    # Ревью S2: после ошибки гость возвращается к СВОЕМУ выбору (вариант/мастер/
    # длительность), а не к услуге по умолчанию — иначе следующая попытка молча
    # бронировала бы другую длину и цену.
    back = (
        ([("resource", str(chosen.pk))] if chosen is not None else [])
        + ([("dauer", str(units))] if units > 1 else [])
        + ([("variante", str(variant.pk))] if variant is not None else [])
    )
    seasons = list(service.season_rates.all())
    # MX-5 (Tripster): per_person — цена × человек; party_size несёт число людей.
    persons = 1
    if service.pricing_mode == "per_person":
        try:
            persons = max(1, min(int(request.POST.get("personen", "1")), 50))
        except (TypeError, ValueError):
            persons = 1
    # Каждое время ре-валидируем по живой сетке и назначаем ему свой ресурс:
    # разные периоды может обслуживать разный мастер.
    from apps.core import extras as extras_engine

    # MX-2: тот же фильтр адресности, что в GET — чужую опцию не подсунуть формой.
    extras_snap = extras_engine.snapshot(
        request.POST.getlist("extra"), "booking", entity_kind="service", entity_id=str(service.pk)
    )
    too_short = _(
        "Mit der Zusatzleistung dauert der Termin länger — dafür reicht diese Uhrzeit nicht. "
        "Bitte wählen Sie eine andere."
    )
    slot_plan = []
    for one in picked_starts:
        # доплаты набора несёт первая запись — ей и их минуты (FB-34.50.33)
        added = 0 if slot_plan else extras_engine.total_minutes(extras_snap)
        length = total_minutes + added
        if one not in availability.service_slots(
            service, one.date(), resource=chosen, duration_minutes=length
        ):
            fits_without = added and one in availability.service_slots(
                service, one.date(), resource=chosen, duration_minutes=total_minutes
            )
            messages.error(
                request,
                too_short
                if fits_without
                else _("This time is no longer available. Please pick another."),
            )
            return refuse()
        one_resource = availability.assign_resource(
            service, one, resource=chosen, duration_minutes=length
        )
        if one_resource is None:
            messages.error(request, _("This time is no longer available. Please pick another."))
            return refuse()
        slot_plan.append(
            (
                one_resource,
                one,
                one + timedelta(minutes=length),
                pricing.variant_price_cents(service, one.date(), variant, seasons)
                * units
                * persons,
            )
        )
    resource = slot_plan[0][0]
    name = request.POST.get("name", "").strip()
    if resource is None or not name:
        messages.error(
            request,
            _("This time is no longer available. Please pick another.")
            if resource is None
            else _("Please tell us your name."),
        )
        return refuse()
    tenant = getattr(request, "tenant", None)
    no_show, email, early = _no_show_gate(
        request,
        tenant,
        base_deposit=service.deposit_cents,
        estimate=sum(p[3] for p in slot_plan),
        slots=len(slot_plan),
        offline=False,
        service=service,
    )
    if early == "back":
        return refuse()
    if early is not None:
        return early
    # P5 «ценовой слой»: акция услуги применяется АВТОМАТИЧЕСКИ в штатной записи
    # (как авто-скидки stays) — одиночная бронь; для группы (HF-6c) v1 без промо.
    promo = None
    if len(slot_plan) == 1:
        from apps.promotions.price_layer import promo_for_service

        r0, s0, e0, price0 = slot_plan[0]
        hit = promo_for_service(service, s0, getattr(r0, "pk", None))
        hp = pricing.promo_with_variant(hit, variant)
        if hp is not None and hp * units * persons < price0:
            promo = hit[0]
            slot_plan[0] = (r0, s0, e0, hp * units * persons)
    from apps.aggregator import conversions

    found = attribution.resolve(request)  # В5 V5-5b: ch/cl скрытыми полями слотов
    try:
        # HF-6c: один период = обычная бронь (байт-в-байт как раньше), несколько —
        # группа в одной транзакции: занятый период откатывает весь набор.
        # Цена каждого периода — на его дату (HF-5), Extras/промокод — на первую
        # бронь (набор оформляется как один заказ).
        created = services.book_many(
            slot_plan,
            channel="storefront",  # AIS W4-5d: гейт готовности кассы
            party_size=persons,
            name=name,
            email=email,
            # E6.4c: при правиле «created» — только по окончательному исходу
            # (иначе гонка карты → депозит слала бы письмо дважды).
            notify=no_show.kind == "none",
            phone=request.POST.get("phone", "").strip(),
            note=request.POST.get("note", "").strip()[:2000],
            source_channel=found.channel[:50],
            service=service,
            extras=extras_snap,
            voucher_code=request.POST.get("voucher_code", ""),
            promotion=promo,
            variant=variant,
            variant_label=variant.name[:100] if variant is not None else "",
        )
        booking = created[0]
    except readiness.SellBlocked:
        messages.error(request, readiness.NEUTRAL_MESSAGE)
        return refuse()
    except services.PromoInvalid:
        # B1.2: невалидный промокод/Gutschein — бронь не создаём, слот не занят.
        messages.error(request, _("This voucher code is not valid."))
        return refuse()
    except (services.SlotTaken, services.ResourceClosed):
        # времена подряд: доплата удлинила первую запись, и вторая на неё наехала
        packed = len(slot_plan) > 1 and extras_engine.total_minutes(extras_snap)
        messages.error(
            request,
            too_short if packed else _("This time is no longer available. Please pick another."),
        )
        return refuse()
    except option_trackers.PoolFull as exc:
        messages.error(
            request,
            _("„%(label)s“ ist im gewählten Zeitraum leider ausgebucht.") % {"label": exc.label},
        )
        return refuse(without=exc.label)
    except option_trackers.OptionOutOfStock as exc:
        messages.error(
            request,
            _("„%(label)s“ ist leider nicht mehr verfügbar.") % {"label": exc.label},
        )
        return refuse(without=exc.label)
    except PromoSoldOut:
        # P5: лимит акции исчерпан между показом и отправкой — бронь откатилась.
        messages.error(request, _("Diese Aktion ist leider ausverkauft."))
        return refuse()

    def after_deal():
        # В5 V5-5b: группа периодов = одна сделка
        conversions.count(
            request,
            "deal",
            "booking",
            booking,
            attribution=found,
            once_key=f"booking:{booking.group_code or booking.pk}",
        )
        # PMS-B1 (UWG §7): галка согласия в воронке → Double-Opt-In письмо
        # (прямой opt-in не ставим; подписанным/отписанным — тишина).
        if request.POST.get("marketing") == "on":
            from apps.promotions.newsletter import maybe_send_doi

            maybe_send_doi(booking.customer, base_url=request.build_absolute_uri("/").rstrip("/"))

    # E6.4c: при правиле сделка/DOI — только когда бронь точно осталась (откат по
    # правилу не должен оставлять «сделку» в аналитике и письмо гостю).
    deferred = no_show.kind != "none"
    if not deferred:
        after_deal()

    # G9: Mehrfachkarte вместо оплаты — если код предъявлен, депозит пропускаем.
    # HF-6c: гасим визит на КАЖДЫЙ период группы (created), а не только на первый.
    # E6.4c: при депозите по правилу карта уже проверена гейтом и не покрывает визит.
    if not no_show.forced and _redeem_pass_if_code(request, created):
        unpaid = _uncarded(created) if no_show.kind == "pass" else []
        if not unpaid:
            if deferred:
                after_deal()
                from .notifications import enqueue_booking_email

                enqueue_booking_email(booking, "created")
            return _embed_redirect(
                "storefront-termin-ok", embed, request=request, code=booking.reference_code
            )
        # Гонка: карта исчерпалась между проверкой и погашением — правило в силе
        # для непогашенных визитов (погашенные оплачены картой и остаются).
        created, no_show = unpaid, no_show_rule_decision_deposit()
    if no_show.forced:
        forced = _forced_deposit(
            request,
            tenant,
            created,
            base_deposit=service.deposit_cents,
            payable=lambda b: b.total_cents - b.voucher_paid_cents,
            ok_url=_termin_ok_url(request, booking, embed),
            cancel_url=request.build_absolute_uri(
                reverse("storefront-service-slots", args=[service.pk])
            )
            + ("?embed=1" if embed else ""),
        )
        if forced == "back":
            return refuse()
        after_deal()
        if forced is not None:
            return forced
        return _embed_redirect(
            "storefront-termin-ok", embed, request=request, code=booking.reference_code
        )

    # Депозит услуги (P2.5b): на Stripe Checkout, иначе обычная запись.
    if (
        min(service.deposit_cents, booking.price_cents) > 0
        and getattr(tenant, "payments_enabled", False)
        and connect.is_connect_configured()
    ):
        # Ревью S2: депозит не больше цены брони (вариант со скидкой мог сделать
        # запись дешевле фиксированного депозита — гость платил бы больше цены).
        booking.deposit_cents = min(service.deposit_cents, booking.price_cents)
        booking.payment_state = Booking.PAYMENT_PENDING
        booking.save(update_fields=["deposit_cents", "payment_state", "updated_at"])
        ok_url = (
            request.build_absolute_uri(
                reverse("storefront-termin-ok", args=[booking.reference_code])
            )
            + "?paid=1"
            + ("&embed=1" if embed else "")
        )
        cancel_url = request.build_absolute_uri(
            reverse("storefront-service-slots", args=[service.pk])
        ) + ("?embed=1" if embed else "")
        if salon:  # запись уже есть и ждёт оплаты — назад к ней, а не к новому выбору времени
            cancel_url = request.build_absolute_uri(
                reverse("storefront-termin-ok", args=[booking.reference_code])
            )
        try:
            return redirect(
                payments.deposit_checkout_url(
                    booking, tenant, success_url=ok_url, cancel_url=cancel_url
                )
            )
        except stripe.error.StripeError as exc:
            # оплата временно недоступна — бронь остаётся (pending), не теряем её
            connect.log_checkout_error("booking", booking.pk, exc)
    return _embed_redirect(
        "storefront-termin-ok", embed, request=request, code=booking.reference_code
    )


def termin_slots(request, pk):
    _require_booking_active(request)
    resource = get_object_or_404(Resource, pk=pk, is_active=True, bookable_online=True)
    day = _parse_day(request.GET.get("tag"))
    today = timezone.localdate()
    # G9: слоты с остатком мест; для групповых курсов (capacity>1) → «N frei».
    slots = availability.free_slots_with_spots(resource, day)
    # Выбранный слот (?slot=<start iso>) раскрывает форму контактов — без JS.
    selected = None
    raw_slot = request.GET.get("slot", "")
    if raw_slot:
        for start, end, _spots in slots:
            if start.isoformat() == raw_slot:
                selected = (start, end)
                break
    from apps.core import extras as extras_engine

    # A3: месяц-сетка наличия — день кликабелен, если у ресурса есть свободный слот.
    max_day = today + timedelta(days=MAX_DAYS_AHEAD)
    cal = _slot_month(
        lambda d: bool(availability.free_slots_with_spots(resource, d)),
        _cal_first(request, day),
        today,
        max_day,
    )
    ctx = {
        "resource": resource,
        "day": day,
        "slots": slots,
        "group": resource.capacity > 1,
        "selected": selected,
        # #7 доп-услуги; бронь РЕСУРСА (стол) — без сущности-услуги: scope-wide.
        "extras": extras_engine.active_for("booking"),
        # SH-23c: способ оплаты и «кто покупает» — общий реестр.
        **_payment_ctx(getattr(request, "tenant", None), "booking"),
        # KA-12 E6.4c: общая строка политики для ВСЕХ (не вывод о человеке) +
        # e-mail обязателен, пока правило включено.
        "no_show_terms": _no_show_terms(request),
        "deposit_required": resource.deposit_cents > 0
        and getattr(getattr(request, "tenant", None), "payments_enabled", False),
        "deposit_eur": f"{resource.deposit_cents / 100:.2f}".replace(".", ","),
        "passes_enabled": _passes_enabled(),  # G9: поле Mehrfachkarte-Code
        # KA-12 GA-1: предел поля «Gäste» и подсказка правила столов.
        "party_max": table_rules.online_max(getattr(request, "tenant", None), resource),
        "table_rule": table_rules.rules(getattr(request, "tenant", None))
        if resource.type == Resource.TYPE_TABLE
        else {},
        "prev_day": day - timedelta(days=1) if day > today else None,
        "next_day": day + timedelta(days=1) if day < max_day else None,
        "cal_qs": "",  # A3: ресурс уже в пути URL — доп. параметров дня нет
        **cal,
    }
    embed = _is_embed(request)
    if request.GET.get("box") == "1":
        # Багфикс 2026-07-27: фрагмент #svc-box для fetch-свопа селектора
        # (выбор даты/времени столика без перезагрузки; фолбэк — обычный GET).
        return render(
            request,
            "storefront/_booking_slots_box.html",
            {
                **ctx,
                "embed": embed,
                "embed_qs": _flow_qs(request, embed),
                "attr": attribution.context(request),
            },
        )
    return _render_embed(
        request,
        "storefront/booking_slots.html",
        ctx,
        _is_embed(request),
    )


def _party_from(raw, default=2) -> int:
    try:
        return max(1, min(int(raw), 50))
    except (TypeError, ValueError):
        return default


def wer_frei(request):
    """FB-34.50.3: кусок «кто свободен» для главной и панели меню — мимо кэша страниц."""
    from django.utils.translation import get_language

    from apps.core import page_settings
    from apps.tenants import siteconfig, sitetemplates

    from . import salon_start, salon_team, salon_time, today_free

    _require_booking_active(request)
    if ratelimit.hit("wer_frei", ratelimit.client_net(request), limit=60, window=60):
        return HttpResponse(status=429)
    site = siteconfig.localize(
        siteconfig.normalize(page_settings.raw_config(request)), get_language()
    )
    # касса записи закрыта — людей показываем, времени не обещаем
    allowed = readiness.sell_allowed(request.tenant, "termine")
    people = salon_start.people(site.get("team"), request.tenant, with_free=allowed)
    menu_board = None
    shown = sitetemplates.layout_config(request, site)
    board = None
    if sitetemplates.layout_of(shown) == "salon_team":
        board = salon_team.fresh(site.get("team"), request.tenant, with_times=allowed)
    cards = []
    if sitetemplates.layout_of(shown) == "salon_auszeit":
        cards = salon_time.fresh(request.tenant, with_times=allowed, tail=_flow_qs(request, False))
    free_works = []
    if allowed and sitetemplates.layout_of(shown) == "salon_arbeiten":
        from . import salon_works

        free_works = salon_works.fresh(request.tenant)
    if allowed and sitetemplates.layout_of(shown) == "salon_heute" and today_free.on_home(shown):
        menu_board = today_free.board(request.tenant, QueryDict())
    today = timezone.localdate()
    response = render(
        request,
        "storefront/salon_preise/_wer_frei.html",
        {
            "people": people,
            "menu_board": menu_board,
            "st": board,
            "zeit_cards": cards,
            "free_works": free_works,
            "zeit_next": salon_time.earliest(cards),
            "fresh": allowed,
            "today": today,
            "tomorrow": today + timedelta(days=1),
            "today_people": [
                m
                for m in people
                if m["booking"]["free"] and timezone.localtime(m["booking"]["free"]).date() == today
            ],
        },
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Robots-Tag"] = "noindex"
    return response


def _shown_team(request) -> list:
    """Команда сайта на языке показа — те же места (и цвета людей), что на главной и в меню."""
    from django.utils.translation import get_language

    from apps.tenants import siteconfig

    config = siteconfig.normalize(page_settings.raw_config(request))
    return siteconfig.localize(config, get_language()).get("team")


def team_member(request, pk):
    """FB-34.50.8: страница мастера. 404 — сразу, как только человек снят с команды, выключен,
    «только в салоне» или это не человек: страница не кэшируется, запасного показа нет."""
    from urllib.parse import urlencode

    from . import salon_start, salon_team

    _require_booking_active(request)
    if _salon_pages(request, False) != "salon_team":
        raise Http404
    tenant = request.tenant
    shown = salon_team.people(_shown_team(request), tenant)
    person = next((p for p in shown if p["resource"].pk == pk), None)
    if person is None:
        raise Http404
    till_open = readiness.sell_allowed(tenant, "termine")
    busy = till_open and not salon_start.times_allowed(request, picked=True)
    data = salon_team.member(person, shown, tenant, request.GET, with_times=till_open and not busy)
    tail = _flow_qs(request, False)

    def query(day, start=None):
        own = {"resource": str(pk), "tag": day.isoformat()}
        if start is not None:
            own["slot"] = start.isoformat()
        return "?" + urlencode(own) + tail

    for d in (data["calendar"] or {}).get("days", ()):
        d["query"] = query(d["day"])
        d["times"] = [{"start": s, "query": query(d["day"], s)} for s in d["times"]]
    if data["slot"]:
        data["slot"]["query"] = query(data["slot"]["date"], data["slot"]["start"])
    if data["picked"]:
        data["book_url"] = reverse("storefront-service-slots", args=[data["picked"]["service"].pk])
    return render(
        request,
        "storefront/salon_team/person.html",
        {**data, "busy": busy, "till_open": till_open, "tail": tail},
    )


def _works_page(request):
    """Работы показывает только своё устройство; у других сайтов страницы нет (кабинет так и говорит)."""
    from . import salon_start

    _require_booking_active(request)
    if _salon_pages(request, False) != "salon_arbeiten":
        raise Http404
    return _flow_qs(request, False), salon_start.times_allowed(request, picked=True)


def arbeiten(request):
    """FB-34.50.13: все работы по видам. Не кэшируется: снятая работа уходит с сайта сразу."""
    from . import salon_works

    tail, with_times = _works_page(request)
    asked = request.GET.get("art", "")
    data = salon_works.page(request.tenant, asked, tail=tail, with_times=with_times)
    if data is None:
        raise Http404
    return render(request, "storefront/salon_arbeiten/arbeiten.html", {"sw": data})


def arbeit(request, pk):
    """FB-34.50.13: страница одной работы; 404 — сразу, как только работа снята или скрыта."""
    from . import salon_works

    tail, with_times = _works_page(request)
    data = salon_works.detail(request.tenant, pk, tail=tail, with_times=with_times)
    if data is None:
        raise Http404
    data["jobs_active"] = request.tenant.is_module_active("jobs")
    return render(request, "storefront/salon_arbeiten/arbeit.html", data)


def heute_frei(request):
    """FB-34.50.6: доска «Heute frei» для главной — мимо кэша страниц."""
    from . import today_free

    _require_booking_active(request)
    response = render(
        request,
        "storefront/salon_heute/_heute.html",
        {"heute": today_free.page(request, tail=_flow_qs(request, False))},
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Robots-Tag"] = "noindex"
    return response


def tisch_slots(request):
    """KA-12 GA-4: «Tisch reservieren» без выбора стола — гость задаёт день и число
    гостей, видит объединённые свободные времена; стол подбирается при брони."""
    from . import breakfast_page, corner_page

    # FB-34.46.3: «Frühstückstisch» — стол накрывают одной формой; во встроенном окне — общая страница
    # Дизайн сменили, пока гость накрывал, — его форма и его тарелки остаются на своей странице
    laid = not _is_embed(request) and (
        breakfast_page.is_on(request) or breakfast_page.has_form(request)
    )
    page = _breakfast_table if laid else _tisch_page
    # FB-34.47.3: «Wohnzimmer» — уголок; его форма узнаётся по себе, а не по дизайну
    corner = corner_page.has_form(request) or not laid and corner_page.is_on(request)
    if corner and not _is_embed(request):
        laid, page = True, _corner_table
    if request.method == "POST" and "setze" not in request.POST:
        # FB-34.20.4: форма «Speisekarte» шлёт сюда же — после отказа та же страница с набранным.
        # Дизайн сменили, пока гость писал, — бронь всё равно принимаем, а не теряем молча.
        here = laid or _is_menu_layout(request) and not _is_embed(request)
        return tisch_book(request, here=page if here else None)
    return page(request)  # кнопка `setze` меняет стол и ничего не бронирует


#: Отправок формы стола в минуту: разбор тарелок дороже отказа
LAID_LIMIT = 30
#: Страница «накрытого стола» меняется каждой кнопкой: лимит выше общего, фраза вместо белого экрана.
BREAKFAST_LIMIT = 240


def _corner_table(request, status=200):
    from . import corner_page

    _require_booking_active(request)
    tables = list(table_rules.online_tables())
    if not tables and not corner_page.has_form(
        request
    ):  # сняли, пока гость писал, — набранное держим
        raise Http404
    if ratelimit.hit(
        "tisch_teller", ratelimit.client_ip(request), limit=BREAKFAST_LIMIT, window=60
    ):
        return HttpResponse(
            _("Einen Moment bitte: Warten Sie eine Minute und laden Sie die Seite neu."),
            status=429,
            content_type="text/plain; charset=utf-8",
        )
    ctx = {
        **corner_page.context(request, tables),
        "no_show_terms": _no_show_terms(request),
        "passes_enabled": _passes_enabled(),
        "attr": attribution.context(request),
    }
    booked = _laid_code(request) if corner_page.has_form(request) else ""
    if booked:  # «Назад» после брони: стол занят им самим
        ctx["wz_says"], ctx["wz_others"] = [], []
        ctx["wz_booked"] = reverse("storefront-termin-ok", args=[booked])
    part = request.POST.get("box") == "1"
    name = "_wahl.html" if part else "tisch.html"
    response = render(request, f"{corner_page.FOLDER}/{name}", ctx, status=status)
    response["Cache-Control"] = "private, no-store"
    if request.GET or request.method == "POST":  # сама страница — в поиске, варианты выбора — нет
        response["X-Robots-Tag"] = "noindex"
    return response


def _breakfast_table(request, status=200):
    from . import breakfast_page

    _require_booking_active(request)
    tables = list(table_rules.online_tables())
    if not tables:
        raise Http404
    if ratelimit.hit(
        "tisch_teller", ratelimit.client_ip(request), limit=BREAKFAST_LIMIT, window=60
    ):
        return HttpResponse(
            _("Einen Moment bitte: Warten Sie eine Minute und laden Sie die Seite neu."),
            status=429,
            content_type="text/plain; charset=utf-8",
        )
    tenant = request.tenant
    ctx = {
        **breakfast_page.context(request, tables),
        "no_show_terms": _no_show_terms(request),
        "passes_enabled": _passes_enabled(),
        "table_rule": table_rules.rules(tenant),
        "attr": attribution.context(request),
    }
    booked = _laid_code(request) if breakfast_page.has_form(request) else ""
    if booked:  # «Назад» после брони: его же стол не «занят», а уже за ним
        ctx["fr_says"] = []
        ctx["fr_booked"] = reverse("storefront-termin-ok", args=[booked])
    ctx["deposit_required"] = ctx["fr_deposit"] > 0 and getattr(tenant, "payments_enabled", False)
    ctx["deposit_eur"] = f"{ctx['fr_deposit'] / 100:.2f}".replace(".", ",")
    part = request.POST.get("box") == "1"
    name = "_tisch_box.html" if part else "tisch.html"
    response = render(request, f"{breakfast_page.FOLDER}/{name}", ctx, status=status)
    response["Cache-Control"] = "private, no-store"
    response["X-Robots-Tag"] = "noindex"
    return response


#: что гость набрал и отметил сам (вместе с галкой рассылки) — вернуть после отказа
_SENT_TEXT = ("name", "phone", "email", "note", "pass_code")
_SENT_CHOICE = ("wunsch", "extra", "marketing")


def _sent_fields(post) -> dict:
    """Набранное в форме стола: для полей и для скрипта (`_tisch_box_script.html`)."""
    kept = {f"{key}|": post.get(key, "")[:2000] for key in _SENT_TEXT}
    kept |= {f"{key}|{value}": True for key in _SENT_CHOICE for value in post.getlist(key)[:50]}
    return {
        "sent": {key: post.get(key, "")[:2000] for key in _SENT_TEXT},
        "sent_wishes": post.getlist("wunsch"),
        "sent_kept": kept,
        "event_input": {"extras": post.getlist("extra")},  # `_extras.html`: услуги и без скриптов
    }


def _tisch_page(request, status=200):
    """Страница «Tisch reservieren»; POST — она же после отказа (набранное на месте)."""
    _require_booking_active(request)
    sent = request.POST if request.method == "POST" else None
    asked = request.GET
    if sent is not None:
        start = sent.get("start", "")
        asked = {"tag": start[:10], "slot": start, "gaeste": sent.get("party_size")}
    tenant = getattr(request, "tenant", None)
    tables = list(table_rules.online_tables())
    if not tables:
        raise Http404
    # Ревью GA-4: страница дорогая (месяц × столы) и без логина — свой лимит на GET.
    # FB-32 S6g-2 (ревью): превью «Seitenaufbau» участника с правом на сайт лимит не тратит —
    # иначе частые перезагрузки кадра (и офис за одним NAT) давали пустой 429.
    from apps.core import page_settings

    preview = request.GET.get("preview") == "1" and page_settings._may_preview(request)
    if not preview and ratelimit.hit(
        "tisch_slots", ratelimit.client_ip(request), limit=120, window=60
    ):
        return HttpResponse(status=429)
    day = _parse_day(asked.get("tag"))
    # Пилюли «Gäste»: до самого большого онлайн-стола (и не дальше правила GA-1).
    biggest = max(t.seats for t in tables)
    rule_max = table_rules.rules(tenant).get("online_max", biggest)
    top = max(1, min(biggest, rule_max, 12))
    party = min(_party_from(asked.get("gaeste")), top)
    today = timezone.localdate()
    fitting = table_rules.fitting_tables(party, tables)
    slots = [(s, e, len(t)) for s, e, t in table_rules.table_slots(day, party, fitting)]
    selected = None
    raw_slot = asked.get("slot", "")
    if raw_slot:
        selected = next(((s, e) for s, e, _n in slots if s.isoformat() == raw_slot), None)
    from apps.core import extras as extras_engine

    max_day = today + timedelta(days=MAX_DAYS_AHEAD)
    embed = _is_embed(request)
    sheet = not embed and _is_menu_layout(request)

    def has_slots(d):
        return table_rules.has_table_slot(d, party, fitting)

    # FB-34.20.4: у «Speisekarte» дни идут полосой — месяц не считаем
    cal = (
        _day_strip(fitting, day, today, max_day)
        if sheet
        else _slot_month(has_slots, _cal_first(request, day), today, max_day)
    )
    # Депозит — первого стола подбора (его и пробуем первым).
    deposit = fitting[0].deposit_cents if fitting else 0
    choices = list(range(1, top + 1))
    ctx = {
        "resource": None,
        "table_mode": True,
        "party": party,
        "party_choices": choices,
        "party_max": top,
        "book_url": reverse("storefront-tisch-book"),
        "day": day,
        "slots": slots,
        "group": False,
        "selected": selected,
        "extras": extras_engine.active_for("booking"),
        **_payment_ctx(tenant, "booking"),
        "no_show_terms": _no_show_terms(request),
        "deposit_required": deposit > 0 and getattr(tenant, "payments_enabled", False),
        "deposit_eur": f"{deposit / 100:.2f}".replace(".", ","),
        "passes_enabled": _passes_enabled(),
        "table_rule": table_rules.rules(tenant),
        "prev_day": day - timedelta(days=1) if day > today else None,
        "next_day": day + timedelta(days=1) if day < max_day else None,
        "cal_qs": f"&gaeste={party}",
        **cal,
    }
    box, page = "storefront/_booking_slots_box.html", "storefront/booking_slots.html"
    if sheet:
        box, page = "storefront/speisekarte/_tisch_box.html", "storefront/speisekarte/tisch.html"
        wrong = getattr(request, "booking_error", ("", ""))
        ctx.update(
            wishes=table_wishes.WISHES,
            book_url=reverse("storefront-tisch"),
            form_token=uuid.uuid4().hex,  # повторная отправка — та же бронь (`_once`)
            # время из ссылки уже заняли — сказать, а не молча снять выбор
            slot_gone=bool(raw_slot) and selected is None and sent is None,
            error_field=wrong[0],
            error_text=wrong[1],
            **(_sent_fields(sent) if sent is not None else {}),
            slot_groups=[
                (_("Mittags"), [s for s in slots if timezone.localtime(s[0]).hour < EVENING_HOUR]),
                (_("Abends"), [s for s in slots if timezone.localtime(s[0]).hour >= EVENING_HOUR]),
            ],
        )
    if request.GET.get("box") == "1":
        return render(
            request,
            box,
            {
                **ctx,
                "embed": embed,
                "embed_qs": _flow_qs(request, embed),
                "attr": attribution.context(request),
            },
        )
    response = _render_embed(request, page, ctx, embed)
    response.status_code = status
    return response


#: Полоса дней «Speisekarte»: сколько дней видно сразу; с какого часа время — вечернее.
STRIP_DAYS = 10
EVENING_HOUR = 15


def _is_menu_layout(request) -> bool:
    from apps.tenants import siteconfig, sitetemplates

    cfg = siteconfig.normalize(getattr(request.tenant, "site_config", None))
    return sitetemplates.layout_of(sitetemplates.layout_config(request, cfg)) == "speisekarte"


def _day_strip(fitting, day, today, max_day) -> dict:
    """Десять дней подряд, в которых лежит выбранный; полоса стоит на месте, пока гость
    выбирает внутри неё."""
    first = today + timedelta(days=(day - today).days // STRIP_DAYS * STRIP_DAYS)
    after = first + timedelta(days=STRIP_DAYS)
    last = min(after - timedelta(days=1), max_day)
    free = table_rules.free_days(first, last, fitting)
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    return {
        "strip": [{"day": d, "has_slots": d in free} for d in days],
        "strip_prev": first - timedelta(days=STRIP_DAYS) if first > today else None,
        "strip_next": after if after <= max_day else None,
        "today": today,
        "max_day": max_day,
    }


def tisch_heute(request):
    """FB-34.20.3: кусок «свободно сегодня» для главной и панели меню — мимо кэша страниц."""
    from . import free_tables

    _require_booking_active(request)
    tables = list(table_rules.online_tables())
    if not tables:
        raise Http404
    # Дороже обычной страницы (слоты каждого стола) и без логина — свой лимит, мягче не нужен.
    if ratelimit.hit("tisch_heute", ratelimit.client_ip(request), limit=60, window=60):
        return HttpResponse(status=429)
    from . import breakfast_page, corner_page

    if corner_page.is_on(request):  # FB-34.47.4: «Heute» — открыто ли и сколько уголков по часам
        part = corner_page.today(request, tables)
        response = render(request, f"{corner_page.FOLDER}/_heute.html", part)
        response["Cache-Control"] = "private, no-store"
        response["X-Robots-Tag"] = "noindex"
        return response
    if breakfast_page.is_on(request):  # FB-34.46.2: ближайшие утра вместо сегодняшнего вечера
        short = request.GET.get("kurz") == "1"
        part = breakfast_page.next_mornings if short else breakfast_page.times
        name = "_morgen.html" if short else "_zeiten.html"
        response = render(request, f"{breakfast_page.FOLDER}/{name}", part(request, tables))
        response["Cache-Control"] = "private, no-store"
        response["X-Robots-Tag"] = "noindex"
        return response
    choices = free_tables.party_choices(request.tenant)
    if not choices:  # последний стол сняли между двумя запросами
        raise Http404
    party = min(_party_from(request.GET.get("gaeste"), free_tables.DEFAULT_PARTY), choices[-1])
    response = render(
        request,
        "storefront/speisekarte/_freie_zeiten.html",
        {
            "times": free_tables.today_times(party, tables),
            "party": party,
            "today": timezone.localdate(),
        },
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Robots-Tag"] = "noindex"
    return response


def tisch_book(request, here=None):
    """KA-12 GA-4: бронь автоподбором — годные столы (наименьший первым) по очереди.
    `here` — страница, которая отвечает на отказ с набранным (FB-34.20.4), а не переход."""
    from . import breakfast_page, corner_page

    _require_booking_active(request)
    embed = _is_embed(request)
    cornered = corner_page.has_form(request)
    if cornered:
        corner_page.prepare(request)
    party = _party_from(request.POST.get("party_size"), default=1)
    suffix = f"?gaeste={party}" + ("&embed=1" if embed else "")
    back_url = reverse("storefront-tisch") + suffix

    def back():
        if here:
            return here(request)
        return _embed_redirect(
            "storefront-tisch", embed, request=request, extra=[("gaeste", str(party))]
        )

    if request.method != "POST":
        return back()
    tenant = getattr(request, "tenant", None)
    if table_rules.decide(tenant, Resource(type=Resource.TYPE_TABLE), party) == table_rules.CALL:
        messages.error(
            request,
            _(
                "Für Gruppen ab %(n)s Personen reservieren wir gern persönlich — "
                "bitte rufen Sie uns an oder schreiben Sie uns."
            )
            % {"n": table_rules.rules(tenant).get("online_max", 50) + 1},
        )
        return back()
    candidates = table_rules.fitting_tables(party)
    if cornered:  # FB-34.47.3: названный уголок — только он; сверка раньше лимита и брони
        known = _already_booked(request, embed)
        if known is not None:
            return known
        narrowed, why = corner_page.refusal(request, candidates)
        if why:
            messages.error(request, why)
            return back()
        candidates = narrowed
    if not candidates:
        messages.error(
            request,
            _(
                "Für %(n)s Personen haben wir online keinen passenden Tisch — bitte rufen Sie uns an."
            )
            % {"n": party},
        )
        return back()
    cancel_url, note = request.build_absolute_uri(back_url), None
    laid = cornered or breakfast_page.has_form(request) or table_plates.sent(request.POST)
    plates = None
    if laid:
        if ratelimit.hit(
            "tisch_abgeschickt", ratelimit.client_ip(request), limit=LAID_LIMIT, window=60
        ):
            messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
            return here(request, status=429) if here else back()
        plates = breakfast_page.plates_of(request)
        known = _already_booked(request, embed)
        if known is not None:
            return known
        why = breakfast_page.refusal(request, plates)
        if why:  # до лимита и до брони: тарелка ушла или подорожала — говорим, а не режем молча
            messages.error(request, why)
            return back()
        if plates is not None and not plates.empty:
            note = breakfast_page.note_of(request, plates)
    if "kaution" in request.POST:
        # предоплату гость видел: другой стол с другой суммой молча не берём
        seen = request.POST["kaution"]
        same = [t for t in candidates if str(t.deposit_cents) == seen]
        free = breakfast_page.free_at(request.POST.get("start"), candidates)
        if not same or free and str(free[0].deposit_cents) != seen:
            messages.error(
                request,
                _(
                    "Die Anzahlung für diese Zeit hat sich geändert. Bitte prüfen Sie sie noch einmal."
                ),
            )
            return back()
        candidates = same

        def cancel_url(booking):  # отмена оплаты ведёт к брони: стол уже занят ею
            return request.build_absolute_uri(
                reverse("storefront-termin-ok", args=[booking.reference_code])
            )

    def attempt():
        return _termin_book_core(
            request, candidates, back=back, cancel_url=cancel_url, embed=embed, note=note
        )

    response = _once(
        request,
        embed,
        back,
        (lambda: _one_form_at_a_time(request, embed, back, attempt)) if laid else attempt,
        laid=laid,
    )
    if here and response.status_code == 429:  # пустая белая страница стёрла бы набранное
        messages.error(request, _("Zu viele Versuche. Bitte später erneut."))
        return here(request, status=429)
    return response


def _has_token(request) -> bool:
    return submit_once.valid(request.POST.get(submit_once.FIELD, ""))


def _keep_laid(request, code) -> None:
    if not _has_token(request):
        return
    try:
        cache.set(_laid_key(request), (code, _laid_print(request)), submit_once.TTL)
    except Exception:  # бронь уже в базе: сбой кэша не должен оборвать Stripe, письма и ответ гостю
        logger.exception("tisch: метка брони %s не записана", code)


#: Сколько держать форму занятой, если воркер упал посреди отправки.
BUSY_TTL = 60


def _one_form_at_a_time(request, embed, back, attempt):
    """Та же форма с другим телефоном, пока первая отправка ещё идёт: `_once` их не сведёт (данные
    разные), а стол нужен один."""
    if not _has_token(request):
        return attempt()
    key = f"{_laid_key(request)}:busy"
    mine = uuid.uuid4().hex
    try:
        free = cache.add(key, mine, BUSY_TTL)
    except Exception:  # кэш недоступен: занятость держит база
        logger.exception("tisch: метка «форма занята» не поставлена")
        free = True
    if not free:
        messages.info(request, _("Ihre Reservierung wird gerade gespeichert. Einen Moment."))
        return back()
    try:
        return _already_booked(request, embed) or attempt()
    finally:
        try:
            if cache.get(key) == mine:  # шли дольше минуты — метка уже чужая
                cache.delete(key)
        except Exception:  # сама снимется через BUSY_TTL
            logger.exception("tisch: метка «форма занята» не снята")


def _laid_key(request) -> str:
    return f"tisch_laid:{request.tenant.schema_name}:{request.POST.get('form_token', '')}"


def _laid_print(request) -> str:
    """Отпечаток всего, что гость отправил, — тарелки, имена, пожелания, контакт."""
    # что ставит сервер, а не гость (предоплата, конец, показанный выбор), правкой не считаем
    skip = (
        "csrfmiddlewaretoken",
        "box",
        "gesehen",
        "platz",
        "schritt",
        "kaution",
        "end",
        "zeit",
        "vorher",
    )
    rows = sorted((k, v) for k in request.POST if k not in skip for v in request.POST.getlist(k))
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def _laid_mark(request) -> tuple:
    """(код брони, отпечаток формы); кэш недоступен — без этой защиты, как в `submit_once`."""
    try:
        return cache.get(_laid_key(request)) or ("", "")
    except Exception:
        logger.exception("tisch: метка брони не прочитана")
        return ("", "")


def _laid_code(request, mark=None) -> str:
    """Код брони, которой уже стала эта форма; отменённая не в счёт."""
    if not _has_token(request):
        return ""
    code = (mark or _laid_mark(request))[0]
    live = Booking.objects.filter(reference_code=code).exclude(status="cancelled")
    return code if code and live.exists() else ""


def _already_booked(request, embed):
    """FB-34.46.5: эта форма уже стала бронью («Назад», правка, отправка) — второй стол не берём, а
    говорим, дошла ли правка. Бронь с тех пор отменили — форму принимаем снова."""
    if not _has_token(request):
        return None
    mark = _laid_mark(request)
    code = _laid_code(request, mark)
    if not code:
        return None
    if mark[1] != _laid_print(request):
        messages.warning(
            request,
            _(
                "Ihre Reservierung ist schon abgeschickt, die Änderung ist nicht angekommen. "
                "Bitte rufen Sie uns an."
            ),
        )
    return _embed_redirect("storefront-termin-ok", embed, request=request, code=code)


def _once(request, embed, back, attempt, laid=False):
    """Одна форма — одна бронь: автоподбор на двойное нажатие отдал бы второй стол. Ключ —
    токен показа и сами данные: поправленная форма (другое время, имя, уголок) — новая бронь.
    Отменённая бронь форму не держит. `laid` — накрытый стол или уголок: метка брони ставится сразу
    после записи, до ответа Stripe."""

    def first(settle):
        request.on_booked = settle
        if laid:
            request.on_created = lambda code: _keep_laid(request, code)
        try:
            return attempt()
        finally:
            if getattr(request, "booked_code", ""):
                settle(request.booked_code)

    def repeat(code):
        # накрытый стол: в ключе нет тарелок и пожеланий — скажем, если их правка не дошла
        if laid and (booked := _already_booked(request, embed)):
            return booked
        live = Booking.objects.filter(reference_code=code).exclude(status="cancelled")
        if not live.exists():  # отменена или снята: «Vielen Dank» было бы ложью
            return None
        return _embed_redirect("storefront-termin-ok", embed, request=request, code=code)

    def busy():
        messages.info(request, _("Ihre Reservierung wird gerade gespeichert. Einen Moment."))
        return back()

    fields = ("start", "party_size", "name", "phone", "email", "ecke")
    return submit_once.run(
        "tisch_once",
        request.POST.get(submit_once.FIELD, ""),
        [request.POST.get(key, "") for key in fields],
        attempt=first,
        repeat=repeat,
        busy=busy,
    )


def _guest_error(request) -> tuple[str, str]:
    """(поле, фраза) — контакт, который не ляжет в базу или на который не дойдёт письмо;
    иначе запись падала 500 (имя 200, телефон 40 знаков) либо подтверждение терялось."""
    from apps.crm.models import Customer

    for key in ("name", "phone"):
        value = request.POST.get(key, "").strip()
        limit = Customer._meta.get_field(key).max_length
        if limit and len(value) > limit:
            return key, _("Bitte kürzen: höchstens %(n)s Zeichen.") % {"n": limit}
    from . import no_show_rule

    email = request.POST.get("email", "").strip()
    if email and not no_show_rule.clean_email(email):
        return "email", _("Bitte geben Sie eine gültige E-Mail-Adresse an.")
    return "", ""


def termin_book(request, pk):
    _require_booking_active(request)
    embed = _is_embed(request)  # A4: сохраняем iframe-режим во всём флоу
    if request.method != "POST":
        return _embed_redirect("storefront-termin-slots", embed, request=request, pk=pk)
    # KA-12 GA-4: стол «nur vor Ort» (bookable_online=False) онлайн не бронируется.
    resource = get_object_or_404(Resource, pk=pk, is_active=True, bookable_online=True)
    cancel_url = request.build_absolute_uri(
        reverse("storefront-termin-slots", args=[resource.pk])
    ) + ("?embed=1" if embed else "")
    return _termin_book_core(
        request,
        [resource],
        back=lambda: _embed_redirect("storefront-termin-slots", embed, request=request, pk=pk),
        cancel_url=cancel_url,
        embed=embed,
    )


def _termin_book_core(request, candidates, *, back, cancel_url, embed, note=None):
    """Общее ядро онлайн-брони ресурса. candidates — ресурсы в порядке подбора: один
    (гость выбрал стол/курс) или годные столы автоподбора (KA-12 GA-4). Бронь
    пробуется по очереди: стол, занятый между показом и POST, уступает следующему.
    `note` — готовое примечание (FB-34.46.5: тарелки), `cancel_url` — адрес или функция от брони."""
    if request.POST.get("website"):  # honeypot
        return back()
    if any("\x00" in value for value in request.POST.values()):
        raise Http404  # NUL Postgres не хранит: это не набор с клавиатуры
    if ratelimit.hit("termin", ratelimit.client_ip(request), limit=RL_LIMIT, window=RL_WINDOW):
        return HttpResponse(status=429)

    try:
        start = datetime.fromisoformat(request.POST.get("start", ""))
        end = datetime.fromisoformat(request.POST.get("end", ""))
    except ValueError:
        raise Http404 from None
    # Слот должен существовать в сетке расписания — иначе произвольный интервал.
    # KA-12 E4.4a: прямой POST не обходит горизонт записи витрины.
    too_far = start.date() > timezone.localdate() + timedelta(days=MAX_DAYS_AHEAD)
    if not too_far:
        candidates = [
            r for r in candidates if (start, end) in availability.free_slots(r, start.date())
        ]
    if too_far or not candidates:
        messages.error(request, _("This slot is no longer available. Please pick another."))
        return back()
    resource = candidates[0]

    name = request.POST.get("name", "").strip()
    if not name:
        request.booking_error = ("name", _("Please tell us your name."))
        messages.error(request, request.booking_error[1])
        return back()
    request.booking_error = _guest_error(request)
    if request.booking_error[0]:
        messages.error(request, request.booking_error[1])
        return back()
    try:
        party_size = max(1, min(int(request.POST.get("party_size", "1")), 50))
    except (TypeError, ValueError):
        party_size = 1
    from apps.core import payment_methods

    tenant = getattr(request, "tenant", None)
    # KA-12 GA-1: правило столов — сразу / Gruppenanfrage / «bitte anrufen».
    decision = table_rules.decide(tenant, resource, party_size)
    if decision == table_rules.CALL:
        messages.error(
            request,
            _(
                "Für Gruppen ab %(n)s Personen reservieren wir gern persönlich — "
                "bitte rufen Sie uns an oder schreiben Sie uns."
            )
            % {"n": table_rules.online_max(tenant, resource) + 1},
        )
        return back()
    # KA-12 GA-3: стол с местами не берёт компанию больше себя (онлайн — отказ).
    seats = table_rules.seats_exceeded(resource, party_size)
    if seats:
        messages.error(
            request,
            _("An diesem Tisch ist Platz für höchstens %(n)s Personen.") % {"n": seats},
        )
        return back()
    pay_kwargs = _payment_kwargs(request, "booking")
    no_show, email, early = _no_show_gate(
        request,
        tenant,
        base_deposit=candidates[0].deposit_cents,  # первый стол подбора (ревью GA-4)
        estimate=None,
        slots=1,
        offline=payment_methods.offline_payment(SimpleNamespace(**pay_kwargs)),
    )
    if early == "back":
        return back()
    if early is not None:
        return early
    from apps.core import extras as extras_engine

    extras_snap = extras_engine.snapshot(request.POST.getlist("extra"), "booking")
    from apps.aggregator import conversions

    found = attribution.resolve(request)  # В5 V5-5b
    try:
        booking = None
        for candidate in candidates:
            try:
                booking = services.book(
                    candidate,
                    channel="storefront",  # AIS W4-5d: гейт готовности кассы
                    start=start,
                    end=end,
                    name=name,
                    email=email,
                    phone=request.POST.get("phone", "").strip(),
                    party_size=party_size,
                    # E6.4c: при правиле «created» — только по окончательному исходу
                    # (иначе гонка карты → депозит слала бы письмо дважды).
                    notify=no_show.kind == "none",
                    note=table_wishes.note_with_wishes(
                        request.POST.getlist("wunsch"), request.POST.get("note", "")
                    )
                    if note is None
                    else note,
                    source_channel=found.channel[:50],
                    extras=extras_snap,
                    # KA-12 GA-1: «Sofort bestätigen» — только без депозита и без правила
                    # неявок (их путь подтверждает оплатой, как раньше).
                    auto_confirm=decision == table_rules.INSTANT
                    and no_show.kind == "none"
                    and candidate.deposit_cents <= 0
                    and not table_rules.resource_requires_confirm(candidate),
                    is_large_party=decision == table_rules.REQUEST,
                    # SH-23c: способ оплаты и «кто покупает» — общий разбор (счёт юрлицу
                    # доступен только фирме, Р-3; срок оплаты по Р-2/Р-4).
                    **pay_kwargs,
                )
                break
            # GA-4: стол заняли (или закрыли) между показом и POST — следующий.
            except (services.SlotTaken, services.ResourceClosed, Resource.DoesNotExist):
                if candidate is candidates[-1]:
                    raise
    except readiness.SellBlocked:
        messages.error(request, readiness.NEUTRAL_MESSAGE)
        return back()
    except (services.SlotTaken, services.ResourceClosed, Resource.DoesNotExist):
        # DoesNotExist — стол выключили в ту же секунду (FB-34.47.3)
        messages.error(request, _("This slot is no longer available. Please pick another."))
        return back()
    except option_trackers.PoolFull as exc:
        messages.error(
            request,
            _("„%(label)s“ ist im gewählten Zeitraum leider ausgebucht.") % {"label": exc.label},
        )
        return back()
    except option_trackers.OptionOutOfStock as exc:
        messages.error(
            request,
            _("„%(label)s“ ist leider nicht mehr verfügbar.") % {"label": exc.label},
        )
        return back()

    request.booked_code = booking.reference_code  # `_once`: повтор ведёт к этой брони
    getattr(request, "on_created", str)(booking.reference_code)
    if not no_show.forced:  # обязательный депозит ещё может снять бронь — код позже, с исходом
        getattr(request, "on_booked", str)(booking.reference_code)
    if callable(cancel_url):
        cancel_url = cancel_url(booking)
    resource = booking.resource  # GA-4: депозит/возврат — по назначенному столу

    def after_deal():
        conversions.count(request, "deal", "booking", booking, attribution=found)  # В5 V5-5b
        # PMS-B1 (UWG §7): галка согласия в воронке → Double-Opt-In письмо
        # (прямой opt-in не ставим; подписанным/отписанным — тишина).
        if request.POST.get("marketing") == "on":
            from apps.promotions.newsletter import maybe_send_doi

            maybe_send_doi(booking.customer, base_url=request.build_absolute_uri("/").rstrip("/"))

    deferred = no_show.kind != "none"  # E6.4c: см. service_book
    if not deferred:
        after_deal()

    # G9: Mehrfachkarte вместо оплаты — если код предъявлен, депозит пропускаем.
    # Ревью GA-1: Gruppenanfrage карту не гасит — визит списался бы на заявку,
    # которую владелец ещё может отклонить.
    if (
        not no_show.forced
        and not booking.is_large_party
        and _redeem_pass_if_code(request, [booking])
    ):
        if no_show.kind != "pass" or not _uncarded([booking]):
            if deferred:
                after_deal()
                from .notifications import enqueue_booking_email

                enqueue_booking_email(booking, "created")
            return _embed_redirect(
                "storefront-termin-ok", embed, request=request, code=booking.reference_code
            )
        no_show = no_show_rule_decision_deposit()  # гонка: карта не погасила визит
    if no_show.forced:
        # В-A3: у ресурсной записи цены обычно нет — кап только при цене.
        forced = _forced_deposit(
            request,
            tenant,
            [booking],
            base_deposit=resource.deposit_cents,
            payable=lambda b: (b.total_cents - b.voucher_paid_cents) if b.price_cents else None,
            ok_url=_termin_ok_url(request, booking, embed),
            cancel_url=cancel_url,
        )
        if forced == "back":
            booking.refresh_from_db()
            if booking.status == "cancelled":  # повтор формы — новая попытка, а не она
                request.booked_code = ""
            return back()
        after_deal()
        if forced is not None:
            return forced
        return _embed_redirect(
            "storefront-termin-ok", embed, request=request, code=booking.reference_code
        )

    # Депозит (P2.5b): если у ресурса задан и бизнес принимает оплату — ведём на
    # Stripe Checkout (на счёт бизнеса). Без депозита/оплаты — обычная бронь.
    if (
        resource.deposit_cents > 0
        and not payment_methods.offline_payment(booking)  # CO-2d: «Rechnung» — без Stripe
        and getattr(tenant, "payments_enabled", False)
        and connect.is_connect_configured()
    ):
        booking.deposit_cents = resource.deposit_cents
        booking.payment_state = Booking.PAYMENT_PENDING
        booking.save(update_fields=["deposit_cents", "payment_state", "updated_at"])
        ok_url = (
            request.build_absolute_uri(
                reverse("storefront-termin-ok", args=[booking.reference_code])
            )
            + "?paid=1"
            + ("&embed=1" if embed else "")
        )
        try:
            return redirect(
                payments.deposit_checkout_url(
                    booking, tenant, success_url=ok_url, cancel_url=cancel_url
                )
            )
        except stripe.error.StripeError as exc:
            # оплата временно недоступна — бронь остаётся (pending), не теряем её
            connect.log_checkout_error("booking", booking.pk, exc)
    return _embed_redirect(
        "storefront-termin-ok", embed, request=request, code=booking.reference_code
    )


def termin_pay(request, code):
    """B2.2: «Jetzt bezahlen» — перегенерация Stripe Checkout для неоплаченного
    депозита (URL сессии не хранится). Не pending/прошла → назад на подтверждение."""
    _require_booking_active(request)
    # SEC-E1: подбор кода + Stripe-сессия на каждый GET — лимит на IP.
    if ratelimit.hit("termin_pay", ratelimit.client_ip(request), limit=20, window=RL_WINDOW):
        return HttpResponse(status=429)
    booking = get_object_or_404(Booking, reference_code=code)
    tenant = getattr(request, "tenant", None)
    from apps.core import balance_pay, payment_holds

    rest = balance_pay.redirect_to_checkout(request, "booking", booking)  # KA-12 E1.11
    if rest is not None:
        return rest
    payable = (
        booking.payment_state == Booking.PAYMENT_PENDING
        and booking.deposit_cents > 0
        and booking.start > timezone.now()
        # SEC-D3/D6 (ревью волны 1): не отменена и SEPA-оплата не в пути.
        and payment_holds.payable("booking", booking, tenant)
        and getattr(tenant, "payments_enabled", False)
        and connect.is_connect_configured()
    )
    if payable:
        ok_url = (
            request.build_absolute_uri(
                reverse("storefront-termin-ok", args=[booking.reference_code])
            )
            + "?paid=1"
        )
        cancel_url = request.build_absolute_uri(
            reverse("storefront-termin-ok", args=[booking.reference_code])
        )
        try:
            return redirect(
                payments.deposit_checkout_url(
                    booking, tenant, success_url=ok_url, cancel_url=cancel_url
                )
            )
        except stripe.error.StripeError as exc:
            connect.log_checkout_error("booking", booking.pk, exc)
            messages.error(
                request, _("Payment is temporarily unavailable. Please try again later.")
            )
    return redirect("storefront-termin-ok", code=booking.reference_code)


def termin_confirmation(request, code):
    from . import breakfast_page

    _require_booking_active(request)
    # MEDIUM-6: троттлим перебор короткого reference_code (щедро — легитимный клиент
    # открывает свою страницу пару раз).
    if ratelimit.hit("termin_confirm", ratelimit.client_ip(request), limit=60, window=RL_WINDOW):
        return HttpResponse(status=429)
    booking = get_object_or_404(Booking.objects.select_related("resource"), reference_code=code)
    from apps.telegram.notify import deep_link_for_page

    # HF-6d: бронь на несколько периодов — показываем ВСЕ времена группы. Иначе
    # гость выбрал два времени, а подтверждение называет одно (и он думает, что
    # второе не записалось).
    group, group_total_eur = [], None
    if booking.group_code:
        group = list(
            Booking.objects.filter(group_code=booking.group_code)
            .exclude(status="cancelled")
            .order_by("start")
        )
        # Ревью 2026-07-31: страница перечисляла N времён, но цену показывала за
        # ОДИН период. Считаем итог по всей группе (Extras/скидка — на первой брони).
        if group:
            group_total_eur = sum(b.total_cents for b in group) / 100
    from . import salon_termin

    salon = _salon_pages(request, _is_embed(request))
    return _render_embed(
        request,
        "storefront/salon_preise/bestaetigung.html"
        if salon
        else "storefront/booking_confirmation.html",
        {
            "booking": booking,
            "group_bookings": group,
            "group_total_eur": group_total_eur,
            "telegram_link": deep_link_for_page(request, booking.customer),
            # FB-34.46.5: список тарелок ушёл владельцу; сами тарелки и имена здесь не показываем
            "fr_told": table_plates.told(booking.note),
            # черновик стола во вкладке больше не нужен — с тарелками или без
            "fr_done": booking.resource.type == Resource.TYPE_TABLE
            and breakfast_page.is_on(request),
            "visit": salon_termin.confirmation(booking) if salon else None,
        },
        _is_embed(request),
    )


def termin_ics(request, code):
    """FB-34.50.4: «In den Kalender» — время, услуга и адрес, без имени и контактов гостя."""
    _require_booking_active(request)
    if ratelimit.hit("termin_confirm", ratelimit.client_ip(request), limit=60, window=RL_WINDOW):
        return HttpResponse(status=429)
    booking = get_object_or_404(
        Booking.objects.select_related("resource", "service").exclude(status="cancelled"),
        reference_code=code,
    )
    from . import salon_termin

    body = salon_termin.ics(booking, request.tenant, host=request.get_host().split(":")[0])
    response = HttpResponse(body, content_type="text/calendar; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="termin.ics"'
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex"
    return response


def _payment_ctx(tenant, kind):
    """SH-23c: контекст пикера оплаты и блока «Privat/Firma» для buy-box.

    Показ решает общий реестр (`apps.core.payment_methods`): пикер появляется
    только при выборе, счёт юрлицу — только когда бизнес его включил.
    """
    from apps.core import payment_methods as _pm

    return _pm.picker_context(tenant, kind)


def _payment_kwargs(request, kind):
    """SH-23c: платёжные поля сделки из POST — способ, тип покупателя, реквизиты
    фирмы и срок оплаты (Р-2/Р-4). Мусор и недоступный способ → первый доступный
    (fail-closed, как на чекауте корзины)."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.core import payment_methods as _pm

    tenant = getattr(request, "tenant", None)
    ctype = _pm.customer_type_of(request.POST.get("customer_type"))
    method = _pm.normalize(request.POST.get("payment"), tenant, kind, customer_type=ctype)
    days = _pm.hold_days(tenant, method)
    return {
        "payment_method": method,
        "customer_type": ctype,
        "billing_company": request.POST.get("billing_company", "").strip()[:200],
        "billing_vat_id": _pm.clean_vat_id(request.POST.get("billing_vat_id", "")),
        "billing_address": (
            request.POST.get("billing_address", "").strip()[:1000] if ctype == _pm.COMPANY else ""
        ),
        "payment_due_at": (timezone.now() + timedelta(days=days)) if days else None,
    }


# --- KA-12 E4.4b (B6): «Termin verwalten» — отмена и самоперенос гостем ------------


def _manage_response(response):
    # Токен в адресе не уходит наружу через Referer и не индексируется; «same-origin», а не
    # «no-referrer» — иначе формы страницы шлют `Origin: null` и CSRF их отклоняет
    response["Referrer-Policy"] = "same-origin"
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Cache-Control"] = "no-store"
    return response


def termin_manage(request, token):
    """GET — условия, выбор нового времени (`?tag=`), кнопки; без побочных эффектов.
    POST `action=cancel|move` — отмена или перенос по правилам снимка (cancel_policy)."""
    _require_booking_active(request)
    from . import cancel_policy

    booking = cancel_policy.booking_from_token(token)
    if booking is None:
        raise Http404
    here = reverse("storefront-termin-manage", args=[token])
    if request.method == "POST":
        if request.POST.get("website"):  # honeypot
            return redirect(here)
        if ratelimit.hit(
            "termin_manage", ratelimit.client_ip(request), limit=RL_LIMIT, window=RL_WINDOW
        ):
            return HttpResponse(status=429)
        action = request.POST.get("action", "")
        tenant = getattr(request, "tenant", None)
        if action == "cancel":
            from apps.core.fsm import IllegalTransition

            try:
                result, kept = cancel_policy.guest_cancel(booking, tenant=tenant)
            except cancel_policy.NotCancellable as exc:
                messages.error(
                    request,
                    _("Bitte kontaktieren Sie uns.")
                    if exc.reason in ("contact", "invoice")
                    else _("This booking can no longer be cancelled."),
                )
                return redirect(here)
            except IllegalTransition:
                messages.error(request, _("This booking can no longer be cancelled."))
                return redirect(here)
            messages.success(request, _("Your booking was cancelled."))
            if result in cancel_policy.CHECK_RESULTS:
                messages.warning(request, _("Erstattung wird geprüft."))
            elif kept:
                messages.info(request, _("Ihre Anzahlung wurde einbehalten."))
            return redirect(here)
        if action == "move":
            try:
                start = datetime.fromisoformat(request.POST.get("start", ""))
            except ValueError:
                raise Http404 from None
            if timezone.is_naive(start):
                try:
                    start = timezone.make_aware(start)
                except Exception:  # несуществующее/двусмысленное время перевода часов
                    raise Http404 from None
            back = f"{here}?tag={timezone.localtime(start).date().isoformat()}"
            try:
                cancel_policy.guest_reschedule(booking, start=start, tenant=tenant)
            except cancel_policy.RescheduleRefused as exc:
                messages.error(request, _RESCHEDULE_REASONS.get(exc.reason, _RESCHEDULE_DEFAULT))
                return redirect(back)
            except (services.SlotTaken, services.ResourceClosed, services.OutsideHours):
                messages.error(request, _("This time is no longer available. Please pick another."))
                return redirect(back)
            messages.success(request, _("Booking moved."))
            return redirect(here)
        raise Http404
    if ratelimit.hit("termin_manage_get", ratelimit.client_ip(request), limit=60, window=RL_WINDOW):
        return HttpResponse(status=429)
    st = cancel_policy.state(booking, tenant=getattr(request, "tenant", None))
    day = None
    slots = []
    if st.can_reschedule:
        raw = request.GET.get("tag")
        own_day = timezone.localtime(booking.start).date()
        try:
            day = date.fromisoformat(raw) if raw else own_day
        except ValueError:
            day = own_day
        # Ревью B6: без границ `9999-12-31 + 1 день` ронял страницу (OverflowError);
        # раньше сегодня и дальше года вперёд выбирать нечего.
        today = timezone.localdate()
        day = min(max(day, today), today + timedelta(days=366))
        minutes = int((booking.end - booking.start).total_seconds() // 60)
        slots = [
            s
            for s in availability.service_slots(
                booking.service,
                day,
                duration_minutes=minutes,
                base_pool=availability.service_pool(booking.service, own=booking.resource),
                exclude=booking.pk,
            )
            if s != booking.start
        ]
    return _manage_response(
        render(
            request,
            "storefront/termin_manage.html",
            {
                "booking": booking,
                "state": st,
                "token": token,
                "day": day,
                "prev_day": day - timedelta(days=1) if day else None,
                "next_day": day + timedelta(days=1) if day else None,
                "slots": slots,
            },
        )
    )


_RESCHEDULE_DEFAULT = gettext_lazy("Eine Umbuchung ist nicht mehr möglich.")
_RESCHEDULE_REASONS = {
    "limit": gettext_lazy("Keine Umbuchung mehr möglich."),
    "price": gettext_lazy("Aktionstermin oder anderer Preis — bitte neu buchen."),
    "promo": gettext_lazy("Aktionstermin oder anderer Preis — bitte neu buchen."),
    "extras": gettext_lazy("Bitte kontaktieren Sie uns."),
    "same": gettext_lazy("Das ist bereits Ihr Termin."),
}
