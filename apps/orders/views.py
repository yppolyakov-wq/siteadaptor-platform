"""Кабинет заказов Click & Collect (Track D / D2b): /dashboard/orders/.

Список входящих с фильтром по статусу, карточка заказа, действия по FSM
(confirm/ready/picked_up/cancel — каждое шлёт письмо клиенту через OrderSM)
и ручная отметка оплаты (v1 — оплата в магазине). Гейтинг модуля «orders» —
ModuleGatingMiddleware по префиксу из реестра.
"""

import logging
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Min
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.core import deal_links
from apps.core.fsm import IllegalTransition, PaymentRequired
from apps.core.money import parse_amount, to_cents
from apps.promotions.services import OutOfStock as PromoSoldOut

from .models import Order
from .services import OutOfStock
from .state_machine import OrderSM

logger = logging.getLogger(__name__)


def auftragsbuch_context(request):
    """V3 (план unified-sales-page-plan-2026-08-03): Auftragsbuch — заказы по
    ДНЯМ выдачи (DACH-традиция книги заказов пекарни). Ось — `Order.pickup_slot`
    (флоу «заказ ко времени»); активные заказы без слота — блок «ohne Termin».
    Только представление, движок заказов не трогается."""
    from datetime import date, timedelta

    from django.utils import timezone

    from apps.core import status_registry

    try:
        start = date.fromisoformat(request.GET.get("von") or "")
    except ValueError:
        start = timezone.localdate()
    window = 14
    days = [start + timedelta(days=i) for i in range(window)]
    active = status_registry.counted_statuses("order") or ("new", "confirmed", "ready")
    qs = (
        Order.objects.filter(
            pickup_slot__date__gte=start,
            pickup_slot__date__lt=start + timedelta(days=window),
        )
        .select_related("customer")
        .order_by("pickup_slot")
    )
    ohne = Order.objects.filter(pickup_slot__isnull=True, status__in=active)
    # FB-34.12: торт заказывают и за месяцы — о заказах дальше окна книга говорит строкой
    later = Order.objects.filter(
        pickup_slot__date__gte=start + timedelta(days=window), status__in=active
    ).aggregate(n=Count("pk"), first=Min("pickup_slot"))
    by_day = {d: [] for d in days}
    for o in qs:
        by_day[timezone.localtime(o.pickup_slot).date()].append(o)
    return {
        "ab_days": [(d, by_day.get(d, [])) for d in days],
        "ab_start": start,
        "ab_prev": start - timedelta(days=window),
        "ab_next": start + timedelta(days=window),
        "ab_today": timezone.localdate(),
        "ab_ohne": list(ohne.select_related("customer").order_by("-created_at")[:50]),
        # KA-12 E10 (L-3): число — по БД, а не длина среза («50» при любом большем).
        "ab_ohne_total": ohne.count(),
        "ab_later": later["n"],
        "ab_later_first": later["first"],
    }


@login_required
def order_list(request):
    """W10-6: легаси-список заказов — 302 на order-Liste единой страницы
    (паритет достигнут W10-3a: фильтр статуса, поиск, KDS/QR; GET сохраняется)."""
    from apps.core.sales_page import legacy_redirect

    return legacy_redirect(request, tab="order", view="liste")


@login_required
def deliveries(request):
    """R7-3 «Lieferungen» (фидбэк владельца 2026-08-24: «доставку нужно вынести
    отдельно, там могут формироваться отгрузочные накладные»).

    Отдельная рабочая поверхность доставки: заказы с фулфилментом «Lieferung»,
    адрес, трек-номер, накладная (Lieferschein-PDF, приёмник прежний) и смена
    статуса ТЕМ ЖЕ путём, что везде (`board-action` → transactions.apply_action),
    поэтому письмо с Sendungsnummer уходит штатно (W10-5). Фильтр «offen» =
    ещё не отправленные/не закрытые.
    """
    from apps.core import status_registry, transactions

    state = request.GET.get("state", "offen")
    qs = (
        Order.objects.filter(fulfillment=Order.FULFILLMENT_DELIVERY)
        .select_related("customer")
        .prefetch_related("items")
    )
    done = (Order.STATUS_SHIPPED, Order.STATUS_PICKED_UP, Order.STATUS_RETURNED)
    cancelled = status_registry.cancelled_statuses_for("order", request.tenant)
    if state == "offen":
        qs = qs.exclude(status__in=list(done) + list(cancelled))
    elif state == "versendet":
        qs = qs.filter(status=Order.STATUS_SHIPPED)
    from apps.core.pagination import paginate_queryset

    # KA-P4a: раньше молча 200 последних доставок.
    page = paginate_queryset(qs.order_by("-created_at"), page_raw=request.GET.get("seite"))
    rows = []
    for order in page.items:
        tx = transactions.transaction_for("order", order)
        rows.append({"order": order, "tx": tx})
    return render(
        request,
        "orders/deliveries.html",
        {
            "nav": "deliveries",
            "rows": rows,
            "page": page,
            "state": state,
            "states": (
                ("offen", _("Offen")),
                ("versendet", _("Versendet")),
                ("", _("Alle")),
            ),
        },
    )


def _kds_unpaid_online_q():
    """FB-33 K: онлайн-заказ «new», Checkout которого не завершён (Stripe, не оплачен, нет
    `stripe_payment_intent`) — на доске в хвосте и не в «davon N neu». Оплата «в пути» — нет."""
    from django.db.models import Q

    from .payments import awaiting_online_payment_q

    return Q(status=Order.STATUS_NEW) & awaiting_online_payment_q()


def _active_kitchen_orders():
    """Заказы в работе для KDS: принятые/новые, старые сверху (FIFO кухни).

    FB-33 K (S13-§10.2-L6): новый онлайн-заказ, оплата которого не дошла (Stripe, не оплачен,
    Checkout не завершён — нет `stripe_payment_intent`), идёт после остальных: кухне его не
    готовить, пока гость не заплатил. Оплата «в пути» и принятый владельцем — на своём месте."""
    from django.db.models import BooleanField, Case, Value, When

    return (
        Order.objects.filter(status__in=(Order.STATUS_NEW, Order.STATUS_CONFIRMED))
        .select_related("customer")
        .prefetch_related("items")
        .annotate(
            kds_unpaid_online=Case(
                When(_kds_unpaid_online_q(), then=Value(True)),
                default=Value(False),
                output_field=BooleanField(),
            )
        )
        .order_by("kds_unpaid_online", "created_at", "pk")
    )


#: FB-33 D2: потолок доски KDS — 12 рядов × 4 колонки на `xl`. Старые сверху (зависшие видны
#: первыми), остальные — по ссылке в список заказов.
KDS_MAX_ORDERS = 48


def _kitchen_list_url(request) -> str:
    """FB-33 D2: адрес списка заказов для строки переполнения — экран «Verkäufe», вкладка
    заказов списком (тот же адрес, куда ведёт легаси `orders:order-list` 302-м; ревью §10.4).
    Только если он открыт этому пользователю здесь (запись KDS видна, пакет и право цели): одна
    проверка с меню (`nav_registry.screen_closed`), своей нет. Иначе "" — строка поясняет,
    что список не открыт для этой учётной записи."""
    from apps.core import nav_registry

    if getattr(request, "tenant", None) is None:
        return ""
    url = reverse("verkaeufe") + "?tab=order&view=liste"
    return "" if nav_registry.screen_closed(request, "orders:kitchen", target_url=url) else url


def _kitchen_context(request) -> dict:
    """FB-33 M2i-34: заказы доски со строками ответов на свои вопросы (`kds_answers`) — тот же
    снимок и те же строки, что у карточки; ответы в строке заказа — без запросов на заказ.

    FB-33 D2: не больше `KDS_MAX_ORDERS` (лишний +1 — только признак «есть ещё»), ответы
    расшифровываются только у показанных; при переполнении — число скрытых (`count` только
    тогда), из них новых (`kds_more_new`) и ссылка на список (`kds_more`, `kds_list_url`). Строка — обычный абзац без live
    region (ревью §10.4: доска пересоздаётся поллингом); фокус htmx возвращает по `id`."""
    from apps.core import form_answers

    orders = list(_active_kitchen_orders()[: KDS_MAX_ORDERS + 1])
    ctx = {"orders": orders[:KDS_MAX_ORDERS]}
    if len(orders) > KDS_MAX_ORDERS:
        # между выборкой и счётом заказ мог закрыться — скрытых всё равно не меньше одного
        hidden = max(_active_kitchen_orders().count() - KDS_MAX_ORDERS, 1)
        # ревью §10.4: новые (ещё не принятые) за потолком называются отдельно;
        # K-6 (владелец): брошенный Checkout (`kds_unpaid_online`) в них не считается
        shown_new = sum(
            o.status == Order.STATUS_NEW and not o.kds_unpaid_online for o in ctx["orders"]
        )
        all_new = (
            _active_kitchen_orders()
            .filter(status=Order.STATUS_NEW, kds_unpaid_online=False)
            .count()
        )
        ctx.update(
            kds_more=hidden,
            kds_more_new=max(min(all_new - shown_new, hidden), 0),
            kds_list_url=_kitchen_list_url(request),
        )
    for order in ctx["orders"]:
        order.kds_answers = form_answers.rows(order.custom_answers)
    return ctx


@login_required
def kitchen(request):
    """Küchen-Display (KDS, A4): экран очереди заказов с авто-обновлением.

    Полная страница; доска заказов перезагружается HTMX-поллингом (_kitchen_board).
    Гейтинг модуля «orders» — ModuleGatingMiddleware по префиксу из реестра.
    """
    return render(
        request,
        "orders/kitchen.html",
        {
            **_kitchen_context(request),
            "nav": "orders",
            # FB-33 26g: тексты live-строки «N neue Bestellung(en)» на 1…потолок доски
            "kds_new_range": range(1, KDS_MAX_ORDERS + 1),
        },
    )


@login_required
def production(request):
    """KA-12 WR-7 (E3.10): Produktionsliste — сколько чего произвести под выдачи дня."""
    import datetime

    from django.utils import timezone

    from . import production as prod

    today = timezone.localdate()
    try:
        day = datetime.date.fromisoformat(request.GET.get("tag") or "")
    except ValueError:
        day = today
    if abs((day - today).days) > 3660:  # ревью WR-7: 0001-01-01 ± 1 день → OverflowError
        day = today
    rows = prod.production_list(day)
    unscheduled_texts, unscheduled_more = prod.unscheduled_texts()
    return render(
        request,
        "orders/production.html",
        {
            "nav": "production",
            "day": day,
            "today": today,
            "prev_day": day - datetime.timedelta(days=1),
            "next_day": day + datetime.timedelta(days=1),
            "rows": rows,
            "todo_total": sum(r.todo for r in rows),
            "done_total": sum(r.done for r in rows),
            "unscheduled": prod.unscheduled_open_orders(),
            "unscheduled_texts": unscheduled_texts,
            "unscheduled_more": unscheduled_more,
        },
    )


@login_required
def table_qr(request):
    """T2a: печатный лист QR-кодов столов. Каждый QR ведёт на витрину с
    ?tisch=N&ch=qr — гость сканирует, заказывает, заказ привязан к столу.

    Кабинет на домене арендатора → build_absolute_uri даёт верный хост витрины.
    Гейтинг модуля «orders» — ModuleGatingMiddleware.
    """
    import segno

    try:
        count = int(request.GET.get("count", "12"))
    except (TypeError, ValueError):
        count = 12
    count = max(1, min(count, 60))
    tables = []
    for n in range(1, count + 1):
        url = request.build_absolute_uri(f"/?tisch={n}&ch=qr")
        data_uri = segno.make(url, error="m").svg_data_uri(scale=4, border=2)
        tables.append({"n": n, "data_uri": data_uri})
    return render(
        request,
        "orders/table_qr.html",
        {"tables": tables, "count": count, "nav": "orders"},
    )


@login_required
def kitchen_board(request):
    """HTMX-партиал доски KDS (поллинг каждые несколько секунд)."""
    return render(request, "orders/_kitchen_board.html", _kitchen_context(request))


@login_required
@require_POST
def kitchen_action(request, pk):
    """Действие с доски KDS (Annehmen new→confirmed / Fertig confirmed→ready).

    Возвращает обновлённый партиал доски для HTMX-swap (без перезагрузки экрана);
    FB-33 26g: без HTMX (форма без JS) — обратно на доску (PRG).
    """
    order = get_object_or_404(Order, pk=pk)
    action = request.POST.get("action", "")
    if action in ("confirmed", "ready"):
        try:
            OrderSM().apply(order, action, actor=request.user)
        except IllegalTransition:
            pass  # статус уже сменился (другой экран) — просто перерисуем доску
    if not request.headers.get("HX-Request"):
        return redirect("orders:kitchen")
    return render(request, "orders/_kitchen_board.html", _kitchen_context(request))


@login_required
def order_detail(request, pk):
    from apps.catalog import picker as catalog_picker
    from apps.core import deal_card, transition_rules

    from . import editing as order_editing
    from . import payments as order_payments
    from .totals import order_totals

    order = get_object_or_404(Order.objects.select_related("customer"), pk=pk)
    sm = OrderSM()
    # FB-3: правила переходов владельца скрывают не-danger переходы (FSM не трогаем).
    subset = transition_rules.subset_for(getattr(request, "tenant", None), "order")
    allowed = [
        t
        for t in sm.allowed_targets(order.status)
        if transition_rules.keep_target(order.status, t, subset)
    ]
    return render(
        request,
        "orders/order_detail.html",
        {
            "order": order,
            "items": order.items.select_related("product", "variant", "combo"),  # SH-21: фото строк
            # FB-33 M2i-7.1: отменён автоматически (брошенная онлайн-оплата) / возврат
            # поздней оплаты не прошёл — строки в блоке оплаты.
            "auto_cancelled": order_payments.was_auto_cancelled(order),
            "refund_open": order_payments.refund_open(order),
            "allowed_targets": allowed,
            "nav": "orders",
            # SH группа B: правка доступна, пока заказ не закрыт (решение владельца
            # «править всегда»); терминальный — read-only, его склад уже возвращён.
            "editable": order_editing.is_editable(order, getattr(request, "tenant", None)),
            "parts": catalog_picker._catalog_parts(getattr(request, "tenant", None)),
            "shipping_eur_input": f"{order.shipping_cents / 100:.2f}",
            # SH-3/4: разбивка итога (нетто/НДС по ставкам) — один хелпер на все
            # поверхности; §19 Kleinunternehmer обнуляет НДС.
            # SH-9: счёт из заказа — только при активном модуле «Finanzen»
            # (иначе кнопка вела бы в гейт путей → 404, класс сверки 2026-08-19).
            "finance_active": bool(
                getattr(request, "tenant", None) and request.tenant.is_module_active("finance")
            ),
            # VF-3: ссылка на оплату — те же гейты, что публичный /bezahlen/.
            "pay_link_ready": bool(
                order.payment_method == "stripe"
                and order.payment_state == "unpaid"
                and order.status == "new"
                and order.total > 0
                and getattr(request, "tenant", None)
                and request.tenant.payments_enabled
            ),
            "pay_path": reverse("storefront-order-pay", args=[order.reference_code]),
            "totals": order_totals(
                order,
                small_business=bool(
                    getattr(request, "tenant", None) and request.tenant.small_business
                ),
            ),
            "discount_eur_input": f"{order.discount_cents / 100:.2f}",
            # KA-12 WR-8: поштучный возврат выданного/отправленного заказа.
            **_return_context(request, order),
            # DC-1: общий скелет карточки сделки — голова, статус, клиент, связи
            # и календарь приходят из одного источника (core/deal_card_base.html);
            # crm_active/inbox_active/deal_links тоже оттуда.
            **deal_card.card_context(
                request,
                "order",
                order,
                sections=_order_sections(request, order),
                # VS-3: заказ может быть прикреплён к брони (предзаказ торта к столу).
                links=deal_links.block_context("order", order.pk),
            ),
        },
    )


def _return_context(request, order):
    from apps.core.permissions import chrome_allows, has_perm

    from . import returns

    if order.status not in returns.RETURNABLE_STATUSES or not chrome_allows(
        request.user, "verkaeufe.edit"
    ):
        return {"return_items": []}
    items = returns.returnable_items(order)
    refundable = 0
    if items and has_perm(request.user, "geld.korrektur"):
        try:
            refundable = returns.refundable_cents(order)
        except Exception:  # noqa: BLE001 — форма денег не должна ронять карточку
            logger.exception("refundable_cents failed for order %s", order.pk)
    return {"return_items": items, "return_refundable_eur": Decimal(refundable) / 100}


@login_required
@require_POST
def order_return(request, pk):
    """KA-12 WR-8 (E1.5): поштучный возврат — товар фиксируется, деньги (по выбору и праву
    `geld.korrektur`) тем же путём, что «Preisminderung»."""
    from apps.core import refunds
    from apps.core.permissions import has_perm

    from . import returns

    order = get_object_or_404(Order, pk=pk)
    lines = []
    for item in order.items.all():
        raw = (request.POST.get(f"qty_{item.pk}") or "").strip()
        try:
            qty = int(raw) if raw else 0
            expected = int(request.POST.get(f"seen_{item.pk}") or 0)
        except ValueError:
            messages.error(request, _("Bitte eine ganze Zahl eingeben."))
            return redirect("orders:order-detail", pk=pk)
        if qty < 0:
            messages.error(request, _("Bitte eine ganze Zahl eingeben."))
            return redirect("orders:order-detail", pk=pk)
        if qty:
            lines.append(
                returns.Line(
                    item_pk=str(item.pk),
                    qty=qty,
                    restock=request.POST.get(f"restock_{item.pk}") == "1",
                    expected_returned=expected,
                )
            )
    method = request.POST.get("method", "none")
    if method not in returns.REFUND_METHODS:
        method = "none"
    if method != "none" and not has_perm(request.user, "geld.korrektur"):
        messages.warning(request, _("Geld erstatten darf nur, wer Erstattungen buchen darf."))
        method = "none"
    outcome = returns.return_items(
        order, lines, method=method, tenant=getattr(request, "tenant", None), user=request.user
    )
    if outcome.goods == returns.GoodsResult.NOTHING:
        messages.error(request, _("Bitte die zurückgegebene Menge eintragen."))
    elif outcome.goods == returns.GoodsResult.NOT_RETURNABLE:
        messages.error(request, _("Rücksendung nur für abgeholte oder versandte Bestellungen."))
    elif outcome.goods == returns.GoodsResult.STALE:
        messages.warning(
            request, _("Die Rücksendung wurde inzwischen geändert. Bitte erneut prüfen.")
        )
    else:
        eur = f"{Decimal(outcome.cents) / 100:.2f}".replace(".", ",")
        if outcome.refund is None:
            messages.success(
                request,
                _("Rücksendung gebucht (%(n)s Stück, Warenwert %(eur)s €). Kein Geld erstattet.")
                % {"n": outcome.pieces, "eur": eur},
            )
        elif outcome.refund == refunds.RefundResult.REFUNDED:
            messages.success(
                request,
                _("Rücksendung gebucht, %(eur)s € erstattet.") % {"eur": eur},
            )
        elif outcome.refund == refunds.RefundResult.UNCERTAIN:
            messages.warning(
                request,
                _(
                    "Rücksendung gebucht. Stripe hat nicht geantwortet — bitte die "
                    "Erstattung in Stripe prüfen."
                ),
            )
        elif outcome.refund == refunds.RefundResult.ALREADY:
            messages.warning(request, _("Die Erstattung wurde bereits ausgeführt."))
        elif outcome.refund == refunds.RefundResult.PRICE_UNCHANGED:
            messages.warning(
                request,
                _(
                    "Rücksendung gebucht und Geld erstattet, aber der Preis konnte nicht "
                    "angepasst werden. Bitte setzen Sie den Rabatt von Hand."
                ),
            )
        else:
            messages.warning(
                request,
                _(
                    "Rücksendung gebucht, aber das Geld wurde NICHT erstattet "
                    "(%(eur)s €). Bitte über „Betrag erstatten“ → „Preisminderung“ "
                    "von Hand erstatten."
                )
                % {"eur": eur},
            )
    return redirect("orders:order-detail", pk=pk)


@login_required
@require_POST
def order_edit(request, pk):
    """SH группа B (фидбэк владельца 2026-08-20): правка заказа из кабинета —
    состав/количество/скидка/доставка/клиент.

    Один приёмник с `action=` (паттерн карточки заявки): вся арифметика и все
    движения склада живут в `orders.editing`, вьюха только разбирает форму.
    Решение владельца: править можно любой НЕзакрытый заказ, склад и леджер
    пересчитываются тем же движком, что создание/отмена."""
    from apps.catalog.models import Product, ProductVariant
    from apps.catalog.picker import _resolve_part, _service_snapshot

    from . import editing

    order = get_object_or_404(Order.objects.select_related("customer"), pk=pk)
    tenant = getattr(request, "tenant", None)
    action = request.POST.get("action", "")
    try:
        if action == "items":
            # Количества всех позиций одной формой: qty_<pk> (0 = удалить).
            changed = set()
            for item in list(order.items.all()):
                raw = request.POST.get(f"qty_{item.pk}")
                if raw is None:
                    continue
                try:
                    qty = int(raw)
                except (TypeError, ValueError):
                    continue
                if qty != item.qty:
                    changed.add(item.product_id)
                    editing.set_item_qty(order, item.pk, qty, tenant=tenant)
            messages.success(request, _("Positionen aktualisiert."))
            for title in editing.tier_mismatch(order, changed):
                messages.warning(
                    request,
                    _(
                        "„%(item)s“: Der Mengenrabatt passt nicht mehr zur Stückzahl, der Preis "
                        "blieb gleich. Zum Neuberechnen Position entfernen und neu hinzufügen."
                    )
                    % {"item": title},
                )
        elif action == "add_item":
            raw = request.POST.get("part", "")
            title = (request.POST.get("title") or "").strip()
            qty = request.POST.get("qty") or 1
            # UX-D D6.0b: общий разбор («1.234,50», «12,50 €»); NaN/∞ → ошибка формы.
            price = parse_amount(request.POST.get("price"), allow_negative=True)
            products = {str(p.pk): p for p in Product.objects.all()} if raw else {}
            variants = {str(v.pk): v for v in ProductVariant.objects.all()} if raw else {}
            product, variant = _resolve_part(raw, products, variants)
            svc_vat = None
            if product is None and raw.startswith("s:"):
                # Услуга: FK нет, в заказ едет снимок названия/цены (как у сметы).
                svc_title, svc_price, svc_vat = _service_snapshot(raw)
                title = title or (svc_title or "")
                price = price if price is not None else svc_price
            if product is None and (not title or price is None):
                messages.error(request, _("Bitte Position wählen oder Text und Preis angeben."))
            else:
                editing.add_item(
                    order,
                    product=product,
                    variant=variant,
                    qty=qty,
                    title=title,
                    unit_price=price,
                    tenant=tenant,
                    vat_rate=svc_vat,
                )
                messages.success(request, _("Position hinzugefügt."))
        elif action == "discount":
            cents = to_cents(parse_amount(request.POST.get("discount")) or Decimal("0"))
            editing.set_discount(
                order, cents=cents, note=request.POST.get("discount_note", ""), tenant=tenant
            )
            messages.success(request, _("Rabatt gespeichert."))
        elif action == "delivery":
            shipping = parse_amount(request.POST.get("shipping"))
            editing.update_delivery(
                order,
                fulfillment=request.POST.get("fulfillment"),
                address=request.POST.get("shipping_address", ""),
                shipping_cents=to_cents(shipping) if shipping is not None else None,
                tenant=tenant,
            )
            messages.success(request, _("Lieferung gespeichert."))
        elif action == "numbers":
            # SH-8: внешний номер (касса/маркетплейс) — свободное поле рядом с
            # собственным кодом; сам reference_code не трогаем: на него ссылаются
            # письма, PDF, платежи и поиск.
            order.external_code = (request.POST.get("external_code") or "").strip()[:50]
            order.save(update_fields=["external_code", "updated_at"])
            messages.success(request, _("Nummern gespeichert."))
        elif action == "payment":
            # SH-9: плательщик и способ оплаты. `payment_state` меняет отдельная
            # кнопка «оплачено» (там же возврат Stripe) — здесь только реквизиты.
            method = request.POST.get("payment_method", "")
            if method in dict(Order.PAYMENT_METHODS) or method == "":
                order.payment_method = method
            order.billing_name = (request.POST.get("billing_name") or "").strip()[:200]
            order.billing_address = (request.POST.get("billing_address") or "").strip()[:1000]
            order.save(
                update_fields=["payment_method", "billing_name", "billing_address", "updated_at"]
            )
            messages.success(request, _("Zahlungsdaten gespeichert."))
        elif action == "invoice":
            from apps.finance.services import invoice_from_order

            invoice = invoice_from_order(order, getattr(request, "tenant", None))
            messages.success(request, _("Rechnungsentwurf erstellt."))
            return redirect("finance:invoice-detail", pk=invoice.pk)
        elif action == "invoice_pdf":
            # VF-3: «сохранение PDF счёта» одним действием — черновик по заказу
            # переиспользуется (иначе каждый клик плодил бы дубли в Finanzen);
            # номер НЕ присваивается (GoBD: только issue), PDF черновика легален.
            from apps.finance.models import Invoice
            from apps.finance.services import invoice_from_order

            note = f"Auftrag {order.reference_code}"
            invoice = (
                Invoice.objects.filter(status="draft", note=note).order_by("-created_at").first()
            )
            if invoice is None:
                invoice = invoice_from_order(order, getattr(request, "tenant", None))
            return redirect("finance:invoice-pdf", pk=invoice.pk)
        elif action == "payment_link":
            # VF-3: «отправка ссылки на оплату» — письмо с прямой /bezahlen/
            # (гейты зеркалят публичную страницу: Stripe + не оплачен + new).
            from django.utils import timezone as _tz

            from .notifications import enqueue_order_email

            payable = (
                order.payment_method == "stripe"
                and order.payment_state == "unpaid"
                and order.status == "new"
                and order.total > 0
                and getattr(request, "tenant", None)
                and request.tenant.payments_enabled
            )
            email = getattr(order.customer, "email", "")
            if not payable:
                messages.error(
                    request,
                    _(
                        "Zahlungslink nicht verfügbar: Zahlart Stripe, Status neu und offene Zahlung nötig."
                    ),
                )
            elif not email:
                messages.error(request, _("Der Kunde hat keine E-Mail-Adresse."))
            else:
                enqueue_order_email(
                    order,
                    "payment_link",
                    dedupe_suffix=f":{_tz.now():%Y%m%d%H%M%S}",
                )
                messages.success(
                    request,
                    _("Zahlungslink wurde an %(email)s gesendet.") % {"email": email},
                )
        elif action == "customer":
            editing.update_customer(
                order,
                name=request.POST.get("name", ""),
                email=request.POST.get("email", ""),
                phone=request.POST.get("phone", ""),
            )
            messages.success(request, _("Kundendaten gespeichert."))
        else:
            messages.error(request, _("Unknown action."))
    except editing.OrderLocked as exc:
        messages.error(request, str(exc))
    except OutOfStock as exc:
        messages.error(
            request,
            _("Nicht genug Bestand: %(title)s (verfügbar: %(n)s).")
            % {"title": exc.title, "n": exc.available},
        )
    except PromoSoldOut:  # у акции осталось меньше штук, чем поставил владелец
        messages.error(
            request,
            _(
                "The promotion limit has been reached. Please adjust the quantity or remove "
                "the item."
            ),
        )
    except (InvalidOperation, ValueError):
        messages.error(request, _("Bitte Zahlen im Format 12,50 eingeben."))
    return redirect("orders:order-detail", pk=order.pk)


@login_required
@require_POST
def order_action(request, pk):
    order = get_object_or_404(Order, pk=pk)
    action = request.POST.get("action", "")
    if action == "mark_paid":
        from apps.core import money_contract

        if order.payment_state == Order.PAYMENT_REFUNDED:
            messages.error(request, _("This step is not possible in the current status."))
        else:
            money_contract.settle_payment("order", order)  # KA-MC: единый путь
            messages.success(request, _("Marked as paid."))
    elif action in ("confirmed", "ready", "picked_up", "shipped", "cancelled", "returned"):
        # W10-5: спец-поля (tracking_code при shipped) пишет единая точка
        # apply_action ДО apply — письмо включает номер; shipped_at ставит FSM (W7c).
        from apps.core import refunds as core_refunds
        from apps.core import transactions as core_transactions

        try:
            refund = core_transactions.apply_action(
                "order",
                order,
                action,
                actor=request.user,
                extra=request.POST,
                tenant=getattr(request, "tenant", None),
            )
        except PaymentRequired:
            messages.error(
                request, _("Erst nach Zahlungseingang: die Bestellung ist noch nicht bezahlt.")
            )
            return redirect("orders:order-detail", pk=order.pk)
        except IllegalTransition:
            messages.error(request, _("This step is not possible in the current status."))
            return redirect("orders:order-detail", pk=order.pk)
        except core_refunds.RefundNotAllowed:
            messages.error(request, str(core_refunds.NOT_ALLOWED_MSG))
            return redirect("orders:order-detail", pk=order.pk)
        messages.success(request, _("Order updated."))
        # KA-H4: возврат оплаты при отмене/возврате — в apply_action (одна точка).
        from apps.core import refunds

        refunds.flash(request, refund, "order")
    else:
        messages.error(request, _("Unknown action."))
    return redirect("orders:order-detail", pk=order.pk)


@login_required
def delivery_note_pdf(request, pk):
    """Lieferschein-PDF заказа (A2b) — накладная + адресная этикетка."""
    from .pdf import build_delivery_note_pdf

    order = get_object_or_404(
        Order.objects.select_related("customer").prefetch_related("items"), pk=pk
    )
    from django.utils import translation

    from apps.core.documents import document_language

    # I18N-7b: накладная едет с посылкой к клиенту — язык ссылкой `?lang=`.
    with translation.override(document_language(request)):
        pdf = build_delivery_note_pdf(order, request.tenant)
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="Lieferschein-{order.reference_code}.pdf"'
    return resp


@login_required
@require_POST
def delivery_notes_pdf(request):
    """KA-12 E2.1: Lieferscheine выбранных заказов одним PDF (до 50).

    POST — список id длинный; права — как у одиночной накладной."""
    from apps.core.bulk_actions import MAX_IDS, clean_ids

    from .pdf import build_delivery_notes_pdf

    if not request.tenant.is_module_active("orders"):
        from django.http import Http404

        raise Http404
    pks = clean_ids(request.POST.getlist("ids"))[:MAX_IDS]
    order_by_pk = {
        o.pk: o
        for o in Order.objects.select_related("customer")
        .prefetch_related("items")
        .filter(pk__in=pks)
    }
    orders = [order_by_pk[pk] for pk in pks if pk in order_by_pk]
    if not orders:
        messages.error(request, _("Bitte zuerst Einträge auswählen."))
        return redirect(reverse("verkaeufe") + "?tab=order&view=liste")
    from django.utils import translation

    from apps.core.documents import document_language

    with translation.override(document_language(request)):
        pdf = build_delivery_notes_pdf(orders, request.tenant)
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = 'inline; filename="Lieferscheine.pdf"'
    return resp


def _eur_to_cents(raw) -> int:
    from apps.core.money import lenient_cents

    return lenient_cents(raw)  # UX-D D6.0b: «1.234,50» больше не 0


def _parse_pickup_locations(request) -> list[dict]:
    """Текст «Name | Adresse» построчно → [{name,address}] (только с name, до 10)."""
    out = []
    for line in (request.POST.get("pickup_locations", "") or "").splitlines():
        if not line.strip():
            continue
        name, _, address = line.partition("|")
        if name.strip():
            out.append({"name": name.strip()[:120], "address": address.strip()[:200]})
        if len(out) >= 10:
            break
    return out


ZONE_ROWS = 6  # A2a: число строк-зон в форме доставки


def _parse_delivery_zones(request) -> list[dict]:
    """Собрать delivery_zones из строк формы (только непустые PLZ)."""
    zones = []
    for i in range(ZONE_ROWS):
        plz = request.POST.get(f"zone_plz_{i}", "").strip()[:120]
        if not plz:
            continue
        zones.append(
            {
                "plz": plz,
                "fee_cents": _eur_to_cents(request.POST.get(f"zone_fee_{i}")),
                "free_cents": _eur_to_cents(request.POST.get(f"zone_free_{i}")),
                "min_cents": _eur_to_cents(request.POST.get(f"zone_min_{i}")),
            }
        )
    return zones


def _zone_rows(tenant) -> list[dict]:
    """ZONE_ROWS строк для формы: существующие зоны (в €) + пустые добивки."""
    zones = list(getattr(tenant, "delivery_zones", None) or [])
    rows = []
    for i in range(ZONE_ROWS):
        z = zones[i] if i < len(zones) else None
        rows.append(
            {
                "i": i,
                "plz": z.get("plz", "") if z else "",
                "fee_eur": f"{(z.get('fee_cents') or 0) / 100:.2f}" if z else "",
                "free_eur": f"{(z.get('free_cents') or 0) / 100:.2f}" if z else "",
                "min_eur": f"{(z.get('min_cents') or 0) / 100:.2f}" if z else "",
            }
        )
    return rows


def save_delivery(tenant, request) -> None:
    """W4-3: сохранить настройки доставки/Abholung (Versand + зоны + pickup). Извлечено
    из order_settings без изменения семантики — переиспользуется единым экраном
    «Zahlung & Versand» (core.payment_settings).

    SHP-3: как только у бизнеса есть способы доставки (строки), эти поля больше не
    правда — пишет только `orders.shipping_admin`; устаревшая форма ничего не меняет."""
    from . import shipping

    if shipping.has_stored():
        return
    tenant.delivery_enabled = bool(request.POST.get("delivery_enabled"))
    tenant.delivery_fee_cents = _eur_to_cents(request.POST.get("delivery_fee_eur"))
    tenant.delivery_free_cents = _eur_to_cents(request.POST.get("delivery_free_eur"))
    tenant.delivery_min_cents = _eur_to_cents(request.POST.get("delivery_min_eur"))
    tenant.delivery_area = request.POST.get("delivery_area", "").strip()[:2000]
    tenant.pickup_min_cents = _eur_to_cents(request.POST.get("pickup_min_eur"))
    tenant.delivery_restrict_to_zones = bool(request.POST.get("delivery_restrict_to_zones"))
    tenant.delivery_zones = _parse_delivery_zones(request)
    tenant.pickup_locations = _parse_pickup_locations(request)
    tenant.save(
        update_fields=[
            "delivery_enabled",
            "delivery_fee_cents",
            "delivery_free_cents",
            "delivery_min_cents",
            "delivery_area",
            "pickup_min_cents",
            "delivery_restrict_to_zones",
            "delivery_zones",
            "pickup_locations",
            "updated_at",
        ]
    )


def set_delivery_enabled(tenant, on: bool) -> None:
    """AIS W4-5a: УЗКИЙ писатель — только тумблер доставки. Зоны, сборы, точки самовывоза
    и ограничение по зонам не трогаются (их правит экран «Zahlung & Lieferung»).

    SHP-3: при сохранённых способах — через единственный писатель (тип «курьер»)."""
    from . import shipping, shipping_admin

    if shipping.has_stored():
        shipping_admin.set_kind(tenant, "courier", bool(on))
        return
    tenant.delivery_enabled = bool(on)
    tenant.save(update_fields=["delivery_enabled", "updated_at"])


def set_vorkasse_enabled(tenant, on: bool) -> None:
    """AIS W4-5a: УЗКИЙ писатель — только тумблер Vorkasse. Банковские реквизиты не
    трогаются (их меняет только владелец на экране оплаты, KA-H2)."""
    tenant.vorkasse_enabled = bool(on)
    tenant.save(update_fields=["vorkasse_enabled", "updated_at"])


def save_pickup_slots(tenant, request) -> None:
    """KA-W1: опция «Kunden wählen eine Abholzeit». Точечная запись одного ключа
    site_config (W6: остальные ключи конфига не трогаем); выключено → ключ снят."""
    from apps.core.config_write import put, update_config
    from apps.tenants import siteconfig

    cfg = None
    if request.POST.get("pickup_slots_on"):
        cfg = siteconfig.normalize_pickup_slots(
            {
                "step": request.POST.get("pickup_slots_step"),
                "capacity": request.POST.get("pickup_slots_capacity"),
                "lead": request.POST.get("pickup_slots_lead"),
                "days": request.POST.get("pickup_slots_days"),
            }
        )
    update_config(tenant, lambda row: put(row.site_config, cfg, "pickup_slots"))


GIFT_WRAP_INPUT_KEY = "gift_wrap_input"


def save_gift_wrap(tenant, request) -> list[str]:
    """FB-34.D3: «Geschenkverpackung» — ключ `gift_wrap`; выключено → ключ снят.
    Пустая или негодная цена — ошибка (бесплатно — только явный «0»): прежняя настройка цела,
    введённое один раз ждёт владельца в форме (`GIFT_WRAP_INPUT_KEY`)."""
    from apps.core.config_write import put, update_config
    from apps.tenants import siteconfig

    cfg = None
    if request.POST.get("gift_wrap_on"):
        limit = Decimal(siteconfig.GIFT_WRAP_MAX_CENTS) / 100
        raw = request.POST.get("gift_wrap_price", "")
        try:
            price = parse_amount(raw, max_value=limit)
        except ValueError:
            price = None
        if price is None:
            request.session[GIFT_WRAP_INPUT_KEY] = raw.strip()[:20]
            return [
                _(
                    "Geschenkverpackung: Bitte einen Preis von 0 bis %(max)s € eintragen, z. B. 4,90."
                )
                % {"max": int(limit)}
            ]
        cfg = {"price_cents": to_cents(price)}
    update_config(tenant, lambda row: put(row.site_config, cfg, "gift_wrap"))
    return []


def save_vorkasse(tenant, request) -> list[str]:
    """W4-3: сохранить Vorkasse/Überweisung + банковские реквизиты. IBAN нормализуем
    (без пробелов, верхний регистр); включение без IBAN не активирует способ на витрине
    (guard в orders.payments.available_methods). Извлечено из order_settings 1:1.

    KA-H2: реквизиты, на которые клиенты переводят деньги, меняет ТОЛЬКО владелец
    (сотрудник — лишь тумблер способа оплаты); IBAN проверяется по mod-97; при смене
    владельцу уходит письмо. Возвращает тексты ошибок для показа."""
    from django.db import transaction

    from apps.core import iban
    from apps.core.roles import is_owner

    errors: list[str] = []
    fields = ["vorkasse_enabled", "updated_at"]
    tenant.vorkasse_enabled = bool(request.POST.get("vorkasse_enabled"))
    old = (tenant.bank_holder, tenant.bank_iban, tenant.bank_bic)
    new = old
    if is_owner(request.user):
        new_iban = iban.normalize_iban(request.POST.get("bank_iban", ""))
        if new_iban and not iban.is_valid_iban(new_iban):
            errors.append(_("The IBAN is not valid — the bank details were not saved."))
        else:
            new = (
                request.POST.get("bank_holder", "").strip()[:120],
                new_iban,
                request.POST.get("bank_bic", "").replace(" ", "").upper()[:11],
            )
            tenant.bank_holder, tenant.bank_iban, tenant.bank_bic = new
            fields += ["bank_holder", "bank_iban", "bank_bic"]
    elif any(key in request.POST for key in ("bank_holder", "bank_iban", "bank_bic")):
        errors.append(_("Only the owner can change the bank details."))
    tenant.save(update_fields=fields)
    if new != old:
        from apps.core.bank_notify import notify_bank_change

        actor = getattr(request.user, "email", "") or getattr(request.user, "username", "")
        transaction.on_commit(lambda: notify_bank_change(tenant, old, new, actor), robust=True)
    return errors


def save_invoice_b2b(tenant, request) -> None:
    """SH-23: счёт юрлицу как способ оплаты (решения владельца Р-1..Р-4).

    Тумблер + Zahlungsziel (дни) + сколько держать место без оплаты по Vorkasse.
    Сентинел `sec_invoice` (как у остальных секций W4-3): скрытая секция свои
    поля не затирает."""

    def _days(name, default, cap):
        try:
            value = int((request.POST.get(name) or "").strip())
        except ValueError:
            return default
        return max(1, min(value, cap))

    tenant.invoice_b2b_enabled = bool(request.POST.get("invoice_b2b_enabled"))
    tenant.invoice_terms_days = _days("invoice_terms_days", 14, 90)
    tenant.vorkasse_hold_days = _days("vorkasse_hold_days", 3, 30)
    tenant.save(
        update_fields=[
            "invoice_b2b_enabled",
            "invoice_terms_days",
            "vorkasse_hold_days",
            "updated_at",
        ]
    )


def save_prepay(tenant, request) -> None:
    """W4-3: сохранить онлайн-предоплату Click&Collect (P2.5c). Извлечено 1:1."""
    tenant.orders_prepay = bool(request.POST.get("orders_prepay"))
    tenant.save(update_fields=["orders_prepay", "updated_at"])


def _order_sections(request, order):
    """DF-1c: «Документы» — при активном Finanzen (счёт) или доставке
    (Lieferschein). Иначе секция была бы пустой рамкой (найдено стендом)."""
    tenant = getattr(request, "tenant", None)
    try:
        finance = bool(tenant and tenant.is_module_active("finance"))
    except Exception:  # noqa: BLE001 — гейт fail-closed
        finance = False
    has_docs = finance or bool(getattr(order, "is_delivery", False))
    return (
        ("items", "discount", "totals", "payment")
        + (("documents",) if has_docs else ())
        + ("thread",)
    )
