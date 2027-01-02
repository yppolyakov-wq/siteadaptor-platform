"""Кабинет событий (A6b): CRUD, ростер участников, действия FSM, CSV-экспорт."""

import csv
import logging
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from apps.core import object_structure, refunds
from apps.core import transactions as core_transactions
from apps.core.csv_safe import csv_safe
from apps.core.richtext import clean_input
from apps.core.roles import audit_export
from apps.core.view_perms import perm_required

from . import itinerary, registration, ticket_lines
from .forms import EventForm, TeacherForm, TourForm, unique_tour_slug
from .models import Event, Teacher, Ticket, Tour
from .services import book_ticket, has_started, is_over, notify_event_waitlist
from .state_machine import EventSM

logger = logging.getLogger(__name__)


def _add_event_photos(event, uploaded) -> None:
    """Сохранить загруженные фото места/мероприятия (до 12). Первое — обложка,
    если фото ещё нет. Переиспускаем catalog.images (Pillow + storage)."""
    from apps.catalog.images import append_photos, save_product_image

    refs = []
    for f in uploaded[:12]:
        try:
            refs.append(save_product_image(f, folder="events"))
        except Exception:
            continue
    append_photos(event, refs, limit=24)


def _delete_event_photo(event, ref_id) -> None:
    from apps.catalog.images import gallery_remove

    # Список — от строки под блокировкой: соседняя вкладка могла его изменить (33e2).
    with transaction.atomic():
        row = get_object_or_404(Event.objects.select_for_update(), pk=event.pk)
        row.images = gallery_remove(row.images, ref_id)
        row.save(update_fields=["images"])


@login_required
def event_list(request):
    from apps.core.pagination import paginate_queryset

    from .listing import attach_seat_counts

    # KA-12 E10: страницами (раньше — все события разом) и проданные места одним
    # запросом на страницу (раньше — агрегат на каждое событие).
    page = paginate_queryset(
        Event.objects.all().order_by("-starts_at"), page_raw=request.GET.get("seite")
    )
    attach_seat_counts(page.items)
    return render(
        request,
        "events/event_list.html",
        {"events": page.items, "page": page, "nav": "events", "genre_rows": _genre_rows(request)},
    )


def _known_words(word, langs) -> dict:
    """Готовая тема платформы: имя — на исходном языке, а не на языке кабинета; переводы — рядом."""
    from django.conf import settings as conf
    from django.utils import translation

    from . import taxonomy

    def name(lang):
        with translation.override(lang):
            return str(taxonomy.category_label(word))

    if not taxonomy.category_label(word):
        return {"label": word}
    return {
        "label": name(conf.LANGUAGE_CODE),
        "label_i18n": {lang: name(lang) for lang in langs},
    }


def _genre_rows(request) -> dict | None:
    """FB-34.70.1: карточка «Genres» — только у дизайна, который их показывает. Строки: свои жанры,
    затем записанные у событий слова без жанра, затем пустая."""
    from apps.core.i18n_input import extra_locales
    from apps.tenants import sitetemplates

    from . import genres

    tenant = getattr(request, "tenant", None)
    config = getattr(tenant, "site_config", None) or {}
    if sitetemplates.layout_of(config) not in genres.LAYOUTS:
        return None
    own = genres.normalize(config.get("event_genres"))
    langs = extra_locales(tenant)
    used = (
        Event.objects.exclude(category="").order_by("category").values_list("category", flat=True)
    )
    rows = [{**g, "saved": True} for g in own]
    for word in used.distinct():
        if not genres.find(rows, word):
            rows.append({"key": word, "color": "", **_known_words(word, langs)})
    rows = rows[: genres.MAX_GENRES]
    if len(rows) < genres.MAX_GENRES:
        rows.append({"key": "", "label": "", "color": ""})
    for row in rows:
        words = row.get("label_i18n", {})
        row["words"] = [(loc, words.get(loc, "")) for loc in langs]
    marked = any(row.get("home") for row in rows)
    return {
        "rows": rows,
        "colors": genres.COLORS,
        "max": genres.LABEL_MAX,
        "home": marked,
        "stamp": genres.stamp(config),
    }


@login_required
@require_POST
def genres_save(request):
    """Имя, цвет и перевод жанров; пустое имя убирает строку, события сохраняют своё слово."""
    from apps.core.i18n_input import extra_locales

    from . import genres

    saved = genres.normalize((request.tenant.site_config or {}).get("event_genres"))
    rows = []
    for n in range(genres.MAX_GENRES):
        key, color = request.POST.get(f"g{n}-key", ""), request.POST.get(f"g{n}-color", "")
        if key and not color and not genres.find(saved, key):
            continue  # слово из событий без выбранного цвета — не жанр владельца
        rows.append(
            {
                "key": request.POST.get(f"g{n}-key", ""),
                "label": request.POST.get(f"g{n}-label", ""),
                "color": request.POST.get(f"g{n}-color", ""),
                "home": request.POST.get("home") == str(n),
                "label_i18n": {
                    loc: request.POST.get(f"g{n}-label_{loc}", "")
                    for loc in extra_locales(request.tenant)
                },
            }
        )
    wanted = sum(1 for row in rows if row["label"].strip())
    try:
        clean = genres.save(request.tenant, rows, seen=request.POST.get("stamp", ""))
    except genres.GenresChanged:
        messages.error(
            request,
            _(
                "Die Genres wurden inzwischen geändert. Bitte prüfen Sie die Liste und speichern Sie noch einmal."
            ),
        )
        return redirect("events:list")
    if len(clean) < wanted:
        messages.warning(request, _("Gespeichert. Doppelte Genres haben wir zusammengefasst."))
    else:
        messages.success(request, _("Genres gespeichert."))
    return redirect("events:list")


@login_required
def event_create(request):
    from apps.core import setup_assistant

    # STU-19g: prefill from the setup helper's link (GET only)
    initial = setup_assistant.prefill(request, setup_assistant.ENTITY_EVENT)
    initial.pop("starts_at", None)  # a date is typed by the owner, never prefilled
    form = EventForm(request.POST or None, initial=initial or None)
    if request.method == "POST" and form.is_valid():
        event = form.save()
        _save_faq(request, event, "event")  # FB-33 M2b-2b: свои вопросы FAQ (пары полей)
        _add_event_photos(event, request.FILES.getlist("photos"))
        if event.status == Event.STATUS_PUBLISHED:
            # CM-3: создано сразу опубликованным → авто-черновик поста в каналы.
            from apps.publishing.services import event_share_draft

            event_share_draft(event)
        messages.success(request, _("Event created."))
        return redirect("events:detail", pk=event.pk)
    from . import taxonomy

    return render(
        request,
        "events/event_form.html",
        {
            "form": form,
            "nav": "events",
            "category_presets": taxonomy.CATEGORIES,
            **_faq_ctx(request, None, "event"),
        },
    )


def _faq_ctx(request, obj, kind: str, conflict: bool = False) -> dict:
    """FB-33 M2b-2b: общий редактор своих вопросов FAQ (пары полей, переводы, отпечаток).

    FB-33 стопка 14 E4: рядом — отпечаток `details_base` (`landing.fingerprint`).
    - Перерисовка после POST без отказа (невалидная форма): оба отпечатка — ИЗ POST (ревью
      диффа HIGH-1: свежие из базы молча узаконили бы чужую правку при следующем Save).
    - После отказа (`conflict`): оба отпечатка свежие, свои вопросы — как набраны в POST;
      если и вопросы изменены в другом месте — сообщение `object_faq.form_changed_note`."""
    from apps.core import object_faq
    from apps.core.i18n_input import extra_locales

    from . import landing

    tenant = getattr(request, "tenant", None)
    ctx = object_faq.form_ctx(obj, kind, tenant)
    ctx["details_base"] = landing.fingerprint(obj) if obj is not None else ""
    post = request.POST if request.method == "POST" else {}
    if not conflict:
        for key in ("details_base", "faq_base"):
            if key in post:
                ctx[key] = post[key]
        return ctx
    notes: list = []
    rows = object_faq.post_rows(obj, post, kind, extra_locales(tenant), notes)
    if rows is not None:
        ctx["faq_rows"] = rows
    if "faq_base" in post and post["faq_base"] != ctx["faq_base"]:
        notes.append(object_faq.form_changed_note())
    for note in notes:
        messages.warning(request, note)
    return ctx


def _save_faq(request, obj, kind: str) -> None:
    """FB-33 M2b-2b (ревью): свои вопросы — под блокировкой и со сверкой отпечатка формы."""
    from apps.core import object_faq

    notes: list = []
    object_faq.save_from_form(obj, kind, request.POST, getattr(request, "tenant", None), notes)
    for note in notes:
        messages.warning(request, note)


#: Ревью E2: столбцы вне формы и вне отпечатков, которые `form.save()` (пишет все столбцы) вернул бы
#: из устаревшего экземпляра — берутся у заблокированной строки (страница — окно «Seitenaufbau»,
#: фото — свои действия формы после записи, переводы маршрута — окно переводов).
_LOCKED_COLUMNS = {
    "event": ("page_override", "images"),
    "tour": ("page_override", "images", "itinerary_i18n"),
}


def _save_form_fresh(form, kind: str, post):
    """Запись формы события/тура: свои вопросы FAQ в экземпляре — свежие, под блокировкой
    строки (ревью M2b-2b: `save` пишет все столбцы — форма, открытая до чужой правки
    вопросов, вернула бы старые).

    FB-33 стопка 14 E4: `details` форма собирает целиком (`landing.apply`), поэтому отпечаток
    `details_base` формы сверяется под ТОЙ ЖЕ блокировкой (ревью M7: одна `select_for_update`,
    строка уходит в `object_faq._sync`). Разошёлся — None ДО записи: не пишется ничего.
    FB-33 стопка 20 E2: поля нет в POST — тоже отказ (S14-E4-compat: выкат был).

    Маршрут тура (S14-E4-route-fp) — своей сверкой `itinerary_base` под той же блокировкой и той
    же записью формы; без сентинела `it_present` маршрут — как у заблокированной строки."""
    from django.db import connection

    from apps.core import object_faq

    from . import landing

    obj = form.instance
    with transaction.atomic():
        locked = type(obj).objects.select_for_update().filter(pk=obj.pk).first()
        if locked is None:  # удалён параллельно — `save` воскресил бы объект (ревью диффа)
            raise Http404
        stale = None
        if post.get("details_base") != landing.fingerprint(locked):
            stale = "details"
        elif (
            kind == "tour"
            and post.get("it_present")
            and post.get("itinerary_base") != landing.route_fingerprint(locked)
        ):
            stale = "route"
        if stale:
            logger.warning(
                "events form refused: %s changed elsewhere (schema=%s kind=%s pk=%s)",
                stale,
                getattr(connection, "schema_name", ""),
                kind,
                obj.pk,
            )
            return None
        object_faq.lock_fresh(obj, kind, locked=locked)
        for name in _LOCKED_COLUMNS[kind]:
            setattr(obj, name, getattr(locked, name))
        if kind == "tour":
            obj.itinerary = (
                itinerary.from_post(post) if post.get("it_present") else locked.itinerary
            )
        return form.save()


def _details_conflict_note() -> str:
    return _(
        "Die Seite dieses Angebots wurde inzwischen an anderer Stelle geändert – nichts wurde "
        "gespeichert. Ihre Eingaben stehen unten, Fotos bitte erneut auswählen. Bitte prüfen und "
        "erneut speichern."
    )


@login_required
def event_edit(request, pk):
    event = get_object_or_404(Event, pk=pk)
    was_published = event.status == Event.STATUS_PUBLISHED
    form = EventForm(request.POST or None, instance=event)
    conflict = False
    if request.method == "POST" and form.is_valid():
        conflict = _save_form_fresh(form, "event", request.POST) is None
    if conflict:
        messages.error(request, _details_conflict_note())
        event = get_object_or_404(Event, pk=event.pk)  # свежая строка: отпечаток, фото
    elif request.method == "POST" and form.is_valid():
        _save_faq(request, event, "event")  # FB-33 M2b-2b: свои вопросы FAQ (пары полей)
        # FB-33 M6c4 (§9.3): структуру страницы форма не пишет — её правят в «Seitenaufbau»
        _add_event_photos(event, request.FILES.getlist("photos"))
        if event.status == Event.STATUS_PUBLISHED and not was_published:
            # CM-3: первая публикация → авто-черновик поста в каналы.
            from apps.publishing.services import event_share_draft

            event_share_draft(event)
        if request.POST.get("delete_image"):
            _delete_event_photo(event, request.POST["delete_image"])
        messages.success(request, _("Event saved."))
        return redirect("events:detail", pk=event.pk)
    from . import taxonomy

    return render(
        request,
        "events/event_form.html",
        {
            "form": form,
            "event": event,
            "nav": "events",
            "category_presets": taxonomy.CATEGORIES,
            "page_row": object_structure.page_row(request, "event", event),
            **_faq_ctx(request, event, "event", conflict),
        },
    )


@login_required
def event_detail(request, pk):
    event = get_object_or_404(Event, pk=pk)
    # 26b (ревью 26-A): доли рассрочки — одним запросом (paid_count, no_mandate в списке)
    tickets = event.tickets.select_related("customer").prefetch_related("installment_plan__charges")
    # 3b: допы для правки состава билета (scope events + адресные этого события).
    from apps.core import extras as extras_engine

    edit_extras = extras_engine.active_for("events", entity_kind="event", entity_id=str(event.pk))
    return render(
        request,
        "events/event_detail.html",
        {
            "event": event,
            "tickets": tickets,
            "edit_extras": edit_extras,
            "waitlist": event.waitlist.all(),
            "nav": "events",
            # KA-H8: отмена события — подтверждение с последствиями.
            "cancel_confirm_text": _(
                "Veranstaltung wirklich absagen? Alle aktiven Anmeldungen werden storniert, "
                "Kartenzahlungen erstattet und die Teilnehmer per E-Mail informiert."
            ),
        },
    )


@login_required
@require_POST
def waitlist_notify(request, pk):
    """Разослать письма «снова frei» листу ожидания (если есть места)."""
    event = get_object_or_404(Event, pk=pk)
    sent = notify_event_waitlist(event)
    if sent:
        messages.success(request, _("Notified %(n)s people from the waitlist.") % {"n": sent})
    elif is_over(event):  # FB-33 21i: прошедшему событию писем нет — причина другая, чем «нет мест»
        messages.info(request, _("Veranstaltung ist vorbei"))
    else:
        messages.info(request, _("No one to notify (no free spots or empty waitlist)."))
    return redirect("events:detail", pk=pk)


@login_required
@require_POST
def event_action(request, pk):
    """Публикация/снятие/отмена события (EventSM)."""
    event = get_object_or_404(Event, pk=pk)
    target = request.POST.get("target", "")
    if target == Event.STATUS_CANCELLED:
        # KA-H8: отмена события = массовый возврат и письма всем участникам —
        # только владелец и только с подтверждением (не одним кликом/POST).
        from apps.core.permissions import has_perm

        if not has_perm(request.user, "veranstaltung.absagen"):
            messages.error(request, _("Nur der Inhaber kann eine Veranstaltung absagen."))
            return redirect("events:detail", pk=pk)
        if request.POST.get("confirm_cancel") != "1":
            messages.error(request, _("Bitte die Absage bestätigen."))
            return redirect("events:detail", pk=pk)
    try:
        EventSM().apply(event, target, actor=request.user)
        if target == Event.STATUS_CANCELLED:
            messages.success(
                request,
                _(
                    "Veranstaltung abgesagt. Die Anmeldungen werden jetzt storniert — die "
                    "Zusammenfassung erhalten Sie per E-Mail."
                ),
            )
        else:
            messages.success(request, _("Event updated."))
    except Exception:  # noqa: BLE001 — недопустимый переход
        messages.error(request, _("Action not allowed."))
    return redirect("events:detail", pk=pk)


@login_required
@require_POST
def ticket_add(request, pk):
    """Ручная запись участника (без оплаты) — сразу подтверждён."""
    event = get_object_or_404(Event, pk=pk)
    name = (request.POST.get("name") or "").strip()
    if not name:
        messages.error(request, _("Name is required."))
        return redirect("events:detail", pk=pk)
    try:
        qty = max(1, int(request.POST.get("quantity", "1")))
    except (TypeError, ValueError):
        qty = 1
    from .services import EventNotBookable, SoldOut, WaiverRequired

    try:
        book_ticket(
            event,
            name=name,
            email=(request.POST.get("email") or "").strip(),
            phone=(request.POST.get("phone") or "").strip(),
            quantity=qty,
            auto_confirm=True,
        )
        messages.success(request, _("Attendee added."))
    except SoldOut:
        messages.error(request, _("Not enough seats left."))
    except EventNotBookable:
        messages.error(request, _("Publish the event first."))
    except WaiverRequired:  # KA-H8: было необработанное исключение → 500
        messages.error(
            request,
            _(
                "Diese Veranstaltung verlangt eine unterschriebene Haftungsfreistellung. "
                "Teilnehmer melden sich dafür selbst über die Website an."
            ),
        )
    return redirect("events:detail", pk=pk)


def _finance_on(request) -> bool:
    tenant = getattr(request, "tenant", None)
    try:
        return bool(tenant and tenant.is_module_active("finance"))
    except Exception:  # noqa: BLE001 — гейт fail-closed
        return False


@login_required
def ticket_detail(request, pk):
    """DC-7 (ТЗ владельца 2026-08-25): карточка билета — экрана не было вовсе,
    доска и списки вели на страницу СОБЫТИЯ, где билет терялся среди прочих.

    Собирается общим скелетом карточки сделки (`core/deal_card_base.html`):
    голова, статус, клиент, скидка и связи — из одного источника; здесь —
    специфика билета: тир, места, доп-услуги, ответы анкеты, waiver.
    """
    from apps.core import contact_access, deal_card, deal_links
    from apps.core import extras as extras_engine

    from . import participants
    from .models import Ticket
    from .services import transfer_targets

    ticket = get_object_or_404(Ticket.objects.select_related("customer", "event"), pk=pk)
    edit_extras = extras_engine.active_for(
        "events", entity_kind="event", entity_id=str(ticket.event_id)
    )
    chosen = {
        str(e.get("id")) for e in (ticket.extras or []) if isinstance(e, dict) and e.get("id")
    }
    return render(
        request,
        "events/ticket_detail.html",
        {
            "t": ticket,
            "nav": "events",
            "edit_extras": edit_extras,
            "chosen_extra_ids": chosen,
            "waiver": getattr(ticket, "waiver", None),
            # KA-12 T-5: участники группы — по слоту на место.
            "participant_slots": participants.slots(
                ticket, hide_contacts=not contact_access.can_see(request.user)
            ),
            # KA-12 T-4b: даты для переноса (та же серия/тур, ещё не начались).
            "transfer_targets": (
                list(transfer_targets(ticket))
                if ticket.status in (Ticket.STATUS_PENDING, Ticket.STATUS_CONFIRMED)
                else []
            ),
            **deal_card.card_context(
                request,
                "ticket",
                ticket,
                # KA-12 T-6: «Документы» (счёт) — только при модуле Finanzen.
                sections=("items", "discount", "totals", "payment")
                + (("documents",) if _finance_on(request) else ())
                + ("thread",),
                links=deal_links.block_context("ticket", ticket.pk),
            ),
        },
    )


@login_required
@require_POST
def ticket_action(request, pk, tid):
    """Действия по билету: confirm / attended / cancel (FSM) + mark paid."""
    ticket = get_object_or_404(Ticket, pk=tid, event_id=pk)
    target = request.POST.get("target", "")
    if request.POST.get("action") == "transfer":
        return _ticket_transfer(request, ticket)
    if request.POST.get("action") == "participants":
        # KA-12 T-5: имена и анкета участников (смена имени = правка здесь).
        from . import participants as parts

        if ticket.status == Ticket.STATUS_CANCELLED:
            messages.error(request, _("This step is not possible in the current status."))
        else:
            from apps.core import contact_access

            try:
                parts.save(
                    ticket,
                    request.POST,
                    actor=request.user,
                    source="cabinet",
                    hide_contacts=not contact_access.can_see(request.user),
                )
            except parts.InvalidAnswers as exc:
                # FB-33 D6: вариант не из списка — ничего не сохранено (из формы кабинета
                # такое не приходит: только подделанный запрос)
                for pos, keys in sorted(exc.errors.items()):
                    person = _("Person %(n)s") % {"n": pos}
                    for key in keys:
                        messages.error(request, f"{person}: {registration.select_error(key)}")
            else:
                messages.success(request, _("Teilnehmerdaten gespeichert."))
        return redirect("events:ticket-detail", pk=ticket.pk)
    if request.POST.get("action") == "extras":
        # 3b (зеркало MX-3): правка состава допов билета; итог — свойство
        # Ticket.total_cents (пересчитывается сам). Enforcement трекеров — MX-2e.
        from apps.core import extras as extras_engine
        from apps.core import option_trackers

        if ticket.status not in (Ticket.STATUS_PENDING, Ticket.STATUS_CONFIRMED):
            messages.error(request, _("This step is not possible in the current status."))
            return redirect("events:detail", pk=pk)
        old_total = ticket.total_cents
        new_snap = extras_engine.snapshot(
            request.POST.getlist("extra"),
            "events",
            entity_kind="event",
            entity_id=str(ticket.event_id),
        )
        try:
            if not option_trackers.change_options(ticket, new_snap, kind="ticket"):
                messages.error(request, _("This step is not possible in the current status."))
                return redirect("events:detail", pk=pk)
        except option_trackers.PoolFull as exc:
            messages.error(
                request,
                _("„%(label)s“ ist im gewählten Zeitraum leider ausgebucht.")
                % {"label": exc.label},
            )
            return redirect("events:detail", pk=pk)
        except option_trackers.OptionOutOfStock as exc:
            messages.error(
                request,
                _("„%(label)s“ ist leider nicht mehr verfügbar.") % {"label": exc.label},
            )
            return redirect("events:detail", pk=pk)
        messages.success(request, _("Ticket updated."))
        if ticket.payment_state == Ticket.PAYMENT_PAID and ticket.total_cents != old_total:
            diff = (ticket.total_cents - old_total) / 100
            messages.warning(
                request,
                _(
                    "Der Betrag hat sich um %(diff)s € geändert — Nachzahlung oder "
                    "Erstattung mit dem Gast klären."
                )
                % {"diff": f"{diff:+.2f}"},
            )
        return redirect("events:detail", pk=pk)
    if target == "paid":
        if ticket.status == Ticket.STATUS_CANCELLED or (
            ticket.payment_state == Ticket.PAYMENT_REFUNDED
        ):
            messages.error(request, _("This step is not possible in the current status."))
            return redirect("events:detail", pk=pk)
        # KA-H8: ручное «bezahlt» закрывает рассрочку — иначе beat списывал бы
        # следующие доли с карты повторно.
        from .installments import settle_manually

        plan = getattr(ticket, "installment_plan", None) if _has_plan(ticket) else None
        if plan is not None and settle_manually(plan):  # ждёт блокировку доли beat'а
            messages.info(
                request,
                _("Ratenzahlung als bezahlt abgeschlossen — weitere Raten werden nicht abgebucht."),
            )
        from apps.core import money_contract

        money_contract.settle_payment("ticket", ticket)  # KA-MC: единый путь
        messages.success(request, _("Marked as paid."))
    else:
        try:
            refund = core_transactions.apply_action(
                "ticket",
                ticket,
                target,
                actor=request.user,
                tenant=getattr(request, "tenant", None),
            )
        except refunds.RefundNotAllowed:
            messages.error(request, str(refunds.NOT_ALLOWED_MSG))
            return redirect("events:detail", pk=pk)
        except Exception:  # noqa: BLE001
            messages.error(request, _("Action not allowed."))
            return redirect("events:detail", pk=pk)
        messages.success(request, _("Ticket updated."))
        # KA-H4: отмена оплаченного билета возвращает оплату — вне try: статус уже
        # сохранён, сбой после него не должен показать «Action not allowed.».
        refunds.flash(request, refund, "ticket")
        if target == Ticket.STATUS_CANCELLED:
            # R5/MX-0: номер освобождает TicketSM-хук (единый узел).
            # Отмена освободила место → уведомить лист ожидания (R1).
            notify_event_waitlist(ticket.event)
    return redirect("events:detail", pk=pk)


_TRANSFER_ERRORS = {
    "status": gettext_lazy("This step is not possible in the current status."),
    "accommodation": gettext_lazy(
        "Das Ticket hat eine Unterkunft — bitte die Buchung des Zimmers getrennt umbuchen."
    ),
    "extras": gettext_lazy(
        "Bitte zuerst die Zusatzleistungen entfernen — sie gelten nur für diesen Termin."
    ),
    "target": gettext_lazy("Dieser Termin steht für eine Umbuchung nicht zur Verfügung."),
    "installment": gettext_lazy(
        "Das Ticket wird in Raten bezahlt — der Ratenplan gilt für den alten Termin."
    ),
    "waiver": gettext_lazy(
        "Der neue Termin verlangt eine Haftungserklärung, die der Gast nicht unterschrieben hat."
    ),
    "tier": gettext_lazy("Den Tarif dieses Tickets gibt es am neuen Termin nicht."),
}


def _ticket_transfer(request, ticket):
    """KA-12 T-4b: перенос билета на другую дату той же серии/тура."""
    from .services import TransferRefused, transfer_ticket

    try:
        result = transfer_ticket(
            ticket, _uuid_or_none(request.POST.get("target_event")), actor=request.user
        )
    except TransferRefused as exc:
        if exc.reason == "full":
            messages.error(
                request,
                _("Am neuen Termin: „%(label)s“ nur noch %(n)s frei.")
                % {"label": exc.label, "n": exc.available}
                if exc.label
                else _("Am neuen Termin sind nur noch %(n)s Plätze frei.") % {"n": exc.available},
            )
        else:
            messages.error(request, _TRANSFER_ERRORS[exc.reason])
        return redirect("events:ticket-detail", pk=ticket.pk)
    messages.success(
        request,
        _("Ticket auf %(date)s umgebucht.")
        % {"date": date_format(timezone.localtime(result["to"].starts_at), "D, d.m.Y H:i")},
    )
    if result["price_diff_cents"]:
        messages.warning(
            request,
            _(
                "Der neue Termin kostet %(diff)s € anders — Nachzahlung oder Erstattung "
                "mit dem Gast klären."
            )
            % {"diff": f"{result['price_diff_cents'] / 100:+.2f}"},
        )
    if result["questions_differ"]:
        messages.warning(
            request,
            _("Der neue Termin fragt andere Angaben ab — bitte beim Gast nachfragen."),
        )
    return redirect("events:ticket-detail", pk=ticket.pk)


@login_required
def tour_list(request):
    """MT-1: список тур-продуктов + быстрое создание (заголовок → slug)."""
    if request.method == "POST":
        title = (request.POST.get("title") or "").strip()
        if title:
            tour = Tour.objects.create(title=title[:200], slug=unique_tour_slug(title))
            messages.success(request, _("Tour created."))
            return redirect("events:tour-edit", pk=tour.pk)
        return redirect("events:tour-list")
    tours = Tour.objects.prefetch_related("departures")
    return render(request, "events/tour_list.html", {"tours": tours, "nav": "events"})


@login_required
def tour_edit(request, pk):
    """MT-1: правка тура — поля, блоки лендинга, маршрут, фото, удаление.

    Маршрут приходит отдельными строками (`it_*_<i>`), поэтому сохраняется
    только когда редактор реально был на странице: сентинел `it_present`
    защищает наполнение от затирания частичной формой (инвариант W0).
    """
    from . import landing

    tour = get_object_or_404(Tour, pk=pk)
    if request.method == "POST" and request.POST.get("action") == "delete":
        # T1: тур удаляется насовсем (корзины нет) — свои блоки уходят вместе с ним,
        # иначе их хост занимал бы место в общем потолке до следующей уборки.
        with transaction.atomic():  # блоки и тур уходят вместе либо остаются вместе
            object_structure.drop_blocks("tour", tour)
            tour.delete()
        messages.success(request, _("Tour deleted."))
        return redirect("events:tour-list")
    form = TourForm(request.POST or None, instance=tour)
    conflict = False
    if request.method == "POST" and form.is_valid():
        conflict = _save_form_fresh(form, "tour", request.POST) is None
    if conflict:
        messages.error(request, _details_conflict_note())
        tour = get_object_or_404(Tour, pk=tour.pk)  # свежая строка: отпечаток, фото
    elif request.method == "POST" and form.is_valid():
        _save_faq(request, tour, "tour")  # FB-33 M2b-2b: свои вопросы FAQ (пары полей)
        # маршрут (сентинел `it_present`) записан формой под блокировкой — `_save_form_fresh`
        # FB-33 M6c4 (§9.3): структуру страницы тура форма не пишет — разделы, записанные
        # в окне «Seitenaufbau», пока форма открыта, остаются как есть
        _add_tour_photos(tour, request.FILES.getlist("photos"))
        if request.POST.get("delete_image"):
            _delete_tour_photo(tour, request.POST["delete_image"])
        messages.success(request, _("Tour saved."))
        return redirect("events:tour-edit", pk=tour.pk)
    if request.method == "POST" and request.POST.get("it_present"):
        # отказ или невалидная форма (ревью E2): маршрут как набран (без записи)
        stops = itinerary.from_post(request.POST)
    else:
        stops = itinerary.normalize(tour.itinerary)
    # FB-33 стопка 20 E2: отпечаток маршрута — как `details_base` в `_faq_ctx`: после отказа
    # свежий, при перерисовке невалидной формы — из POST (свежий узаконил бы чужую правку)
    itinerary_base = landing.route_fingerprint(tour)
    if request.method == "POST" and not conflict and "itinerary_base" in request.POST:
        itinerary_base = request.POST["itinerary_base"]
    return render(
        request,
        "events/tour_form.html",
        {
            "form": form,
            "tour": tour,
            "nav": "events",
            # Запас пустых строк, чтобы маршрут дорастал без JS (паттерн FD-3).
            "stops": stops + [{}] * 3,
            "visibility_choices": itinerary.visibility_choices(),
            "departures": tour.departures.order_by("starts_at"),
            "page_row": object_structure.page_row(request, "tour", tour),
            "itinerary_base": itinerary_base,
            **_faq_ctx(request, tour, "tour", conflict),
        },
    )


def _add_tour_photos(tour, uploaded) -> None:
    """Фото тура — тем же конвейером, что фото события (Pillow + storage)."""
    from apps.catalog.images import append_photos, save_product_image

    refs = []
    for f in uploaded[:12]:
        try:
            refs.append(save_product_image(f, folder="tours"))
        except Exception:
            continue
    append_photos(tour, refs, limit=24)


def _delete_tour_photo(tour, ref_id) -> None:
    from apps.catalog.images import gallery_remove

    # Список — от строки под блокировкой: соседняя вкладка могла его изменить (33e2).
    with transaction.atomic():
        row = get_object_or_404(Tour.objects.select_for_update(), pk=tour.pk)
        row.images = gallery_remove(row.images, ref_id)
        row.save(update_fields=["images"])


def _create_blog_post(request):
    """RT4/CM-2/CM-3: создать статью из POST (общий код списка и страницы «Neuer Beitrag»).

    Возвращает статью или None (пустой заголовок)."""
    from django.utils import timezone
    from django.utils.text import slugify

    from .models import BlogPost

    title = request.POST.get("title", "").strip()
    if title:
        base = slugify(title) or "post"
        slug, n = base, 1
        while BlogPost.objects.filter(slug=slug).exists():
            n += 1
            slug = f"{base}-{n}"
        published = bool(request.POST.get("publish"))
        # CM-2: «Veröffentlichen am» — будущая дата планирует публикацию
        # (черновик с датой; beat send_due_content включит по наступлении).
        publish_at = _parse_publish_at(request)
        if publish_at is not None:
            published = False
        post = BlogPost.objects.create(
            title=title[:200],
            slug=slug[:220],
            excerpt=request.POST.get("excerpt", "").strip()[:300],
            body=clean_input(request.POST.get("body", "").strip()),
            cover=_uploaded_cover(request),
            is_published=published,
            published_at=publish_at or (timezone.now() if published else None),
        )
        # E9.10: переводы заголовка/тизера/текста (выпадашка языка у заголовка).
        from apps.core.i18n_input import apply_i18n_overlay

        changed = apply_i18n_overlay(
            post, request.POST, getattr(request, "tenant", None), fields=_BLOG_I18N
        )
        if changed:
            post.save(update_fields=changed)
        if published:
            # CM-3: опубликован сразу → авто-черновик поста в каналы.
            from apps.publishing.services import blog_share_draft

            blog_share_draft(post)
        messages.success(request, _("Post created."))
        return post
    return None


@login_required
def blog_list(request):
    """RT4: кабинет блога — список записей. UX-D D7.4: создание — страница «Neuer
    Beitrag» (`blog-new`); POST сюда по-прежнему создаёт (старые открытые вкладки)."""
    from .models import BlogPost

    if request.method == "POST":
        # UX-D D7.4: создание — на своей странице; старый POST (открытые вкладки) работает.
        _create_blog_post(request)
        return redirect("blog-list")
    # Фидбэк владельца 2026-08-25 («кнопка поделиться и выбрать канал где»):
    # у каждой опубликованной статьи — меню каналов с прямыми share-ссылками;
    # «во все активные каналы» остаётся отдельным пунктом (модуль publishing).
    from urllib.parse import quote

    from django.urls import reverse

    from apps.core.share_links import share_targets

    posts = list(BlogPost.objects.all())
    base = f"{request.scheme}://{request.get_host()}"
    rows = []
    for post in posts:
        url = f"{base}{reverse('storefront-blog-post', args=[post.slug])}"
        rows.append(
            {
                "post": post,
                "share_url": url,
                "share_targets": share_targets(post.title, url),
                # «Во все активные каналы» — существующий контент-календарь с
                # префиллом текста и ссылки (модуль publishing).
                "share_all_url": (
                    f"{reverse('publishing-posts')}?text={quote(post.title)}&link={quote(url)}"
                ),
            }
        )
    return render(
        request,
        "events/blog_list.html",
        {
            "nav": "blog",  # W7b: своя вкладка в Marketing-хабе (была "events")
            "posts": posts,
            "rows": rows,
            # CM-3: пункт «во все каналы» виден только при активном модуле publishing.
            "can_share": getattr(request, "tenant", None) is not None
            and request.tenant.is_module_active("publishing"),
        },
    )


@login_required
def blog_new(request):
    """UX-D D7.4 (П2): «＋ Neuer Beitrag» — своя страница вместо формы, раскрытой под
    списком. GET ничего не пишет; POST — общий код создания, затем к статье."""
    from apps.core.i18n_input import extra_locales

    if request.method == "POST":
        post = _create_blog_post(request)
        if post is not None:
            return redirect("blog-edit", pk=post.pk)
        messages.error(request, _("Bitte einen Titel angeben."))
    return render(
        request,
        "events/blog_new.html",
        {
            "nav": "blog",
            # a11y-ревью D7: после ошибки фокус не уводим с сообщения в поле.
            "had_error": request.method == "POST",
            # ревью D7: введённое не теряется при ошибке (заголовок пустой).
            "form_data": request.POST if request.method == "POST" else {},
            "extra_locales": extra_locales(getattr(request, "tenant", None)),
        },
    )


#: E9.10: переводимые поля статьи блога (overlay: база — плоское поле).
_BLOG_I18N = ("title", "excerpt", "body")


@login_required
def blog_edit(request, pk):
    """RT4: правка записи блога + публикация/снятие/удаление."""
    from django.utils import timezone

    from .models import BlogPost

    post = get_object_or_404(BlogPost, pk=pk)
    if request.method == "POST":
        action = request.POST.get("action", "save")
        if action == "delete":
            post.delete()
            messages.success(request, _("Post deleted."))
            return redirect("blog-list")
        post.title = request.POST.get("title", post.title).strip()[:200]
        post.excerpt = request.POST.get("excerpt", "").strip()[:300]
        post.body = clean_input(request.POST.get("body", "").strip())
        # E9.10: переводы — presence-guard в apply_i18n_overlay (нет поля — не трогаем).
        from apps.core.i18n_input import apply_i18n_overlay

        apply_i18n_overlay(post, request.POST, getattr(request, "tenant", None), fields=_BLOG_I18N)
        cover = _uploaded_cover(request)
        if cover or request.POST.get("remove_cover"):
            post.cover = cover
        publish = bool(request.POST.get("publish"))
        publish_at = _parse_publish_at(request)
        was_published = post.is_published
        if publish_at is not None:
            # CM-2: будущая дата планирует (перекрывает чекбокс) — beat включит.
            post.is_published = False
            post.published_at = publish_at
        else:
            if publish and not post.is_published:
                post.published_at = timezone.now()
            post.is_published = publish
        post.save()
        if post.is_published and not was_published:
            # CM-3: первая публикация → авто-черновик поста в каналы.
            from apps.publishing.services import blog_share_draft

            blog_share_draft(post)
        messages.success(request, _("Post saved."))
        return redirect("blog-edit", pk=post.pk)
    from apps.core.i18n_input import i18n_inputs_for

    return render(
        request,
        "events/blog_edit.html",
        {
            "nav": "events",
            "post": post,
            # FB-33 M6f1: строка «Seite im Shop»
            "page_row": object_structure.page_row(request, "blog_post", post),
            "i18n_inputs": i18n_inputs_for(
                post, getattr(request, "tenant", None), fields=_BLOG_I18N
            ),
            "can_share": getattr(request, "tenant", None) is not None
            and request.tenant.is_module_active("publishing"),
        },
    )


def _parse_publish_at(request):
    """CM-2: «Veröffentlichen am» из формы блога — только БУДУЩАЯ aware-дата
    (прошлая/пустая → None: обычная логика publish-чекбокса)."""
    from django.utils import timezone
    from django.utils.dateparse import parse_datetime

    raw = (request.POST.get("publish_at") or "").strip()
    dt = parse_datetime(raw) if raw else None
    if dt is None:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    return dt if dt > timezone.now() else None


def _uploaded_cover(request) -> dict:
    """RT4: FileRef из загруженной обложки (поле «cover») или {}."""
    uploaded = request.FILES.get("cover")
    if not uploaded:
        return {}
    from apps.catalog.images import save_product_image

    try:
        return save_product_image(uploaded, is_primary=True, folder="blog")
    except Exception:  # noqa: BLE001 — кривой файл не валит CRUD
        return {}


@login_required
@require_POST
def event_series(request, pk):
    """RT3: создать recurring-серию — N повторов события с шагом интервала."""
    from . import services

    event = get_object_or_404(Event, pk=pk)
    interval = request.POST.get("interval", "weekly")
    try:
        count = int(request.POST.get("count", "0"))
    except (TypeError, ValueError):
        count = 0
    if count < 1:
        messages.error(request, _("Please choose how many occurrences to create."))
        return redirect("events:detail", pk=pk)
    created = services.create_series(event, interval=interval, count=count)
    messages.success(
        request,
        _("Created %(n)d more dates in this series.") % {"n": len(created)},
    )
    return redirect("events:detail", pk=pk)


def _has_plan(ticket) -> bool:
    from django.core.exceptions import ObjectDoesNotExist

    try:
        return ticket.installment_plan is not None
    except ObjectDoesNotExist:
        return False


@login_required
def checkin(request, code):
    """RT1: Check-in билета по QR (организатор в кабинете). GET — карточка гостя и
    кнопка «Einchecken»; POST — отметить пришедшим (status→attended + checked_in_at).
    Сканирует логин-сессия владельца; чужой без логина уходит на login (защита)."""
    from django.utils import timezone

    ticket = get_object_or_404(
        Ticket.objects.select_related("event", "customer"),
        reference_code=code.strip().upper(),
    )
    if request.method == "POST":
        if ticket.status == Ticket.STATUS_CANCELLED:
            messages.error(request, _("This ticket is cancelled."))
        elif ticket.event.status == ticket.event.STATUS_CANCELLED:
            messages.error(request, _("Die Veranstaltung wurde abgesagt."))
        elif ticket.checked_in_at:
            messages.info(request, _("Already checked in."))
        elif ticket.status == Ticket.STATUS_PENDING and not request.POST.get("confirm_first"):
            # KA-H8: неоплаченный билет не «приходит» мимо FSM — сначала подтвердить.
            messages.error(request, _("Das Ticket ist noch nicht bestätigt."))
        else:
            tenant = getattr(request, "tenant", None)
            try:
                if ticket.status == Ticket.STATUS_PENDING:
                    core_transactions.apply_action(
                        "ticket", ticket, Ticket.STATUS_CONFIRMED, actor=request.user, tenant=tenant
                    )
                if ticket.status != Ticket.STATUS_ATTENDED:
                    core_transactions.apply_action(
                        "ticket", ticket, Ticket.STATUS_ATTENDED, actor=request.user, tenant=tenant
                    )
            except Exception:  # noqa: BLE001 — запрещённый переход: ничего не пишем
                messages.error(request, _("Action not allowed."))
                return redirect("events:checkin", code=ticket.reference_code)
            ticket.checked_in_at = timezone.now()
            ticket.save(update_fields=["checked_in_at", "updated_at"])
            messages.success(request, _("Checked in — welcome!"))
        return redirect("events:checkin", code=ticket.reference_code)
    from . import participants as parts

    return render(
        request,
        "events/checkin.html",
        {"ticket": ticket, "event": ticket.event, "participant_names": parts.names(ticket)},
    )


@login_required
def teacher_list(request):
    teachers = Teacher.objects.all()
    return render(request, "events/teacher_list.html", {"teachers": teachers, "nav": "events"})


@login_required
def teacher_create(request):
    form = TeacherForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Teacher created."))
        return redirect("events:teacher-list")
    return render(request, "events/teacher_form.html", {"form": form, "nav": "events"})


@login_required
def teacher_edit(request, pk):
    teacher = get_object_or_404(Teacher, pk=pk)
    form = TeacherForm(request.POST or None, instance=teacher)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Teacher saved."))
        return redirect("events:teacher-list")
    return render(
        request,
        "events/teacher_form.html",
        {
            "form": form,
            "teacher": teacher,
            "nav": "events",
            # FB-33 M6f1: строка «Seite im Shop»
            "page_row": object_structure.page_row(request, "teacher", teacher),
        },
    )


@login_required
@require_POST
def teacher_delete(request, pk):
    teacher = get_object_or_404(Teacher, pk=pk)
    teacher.delete()
    messages.success(request, _("Teacher deleted."))
    return redirect("events:teacher-list")


@login_required
@perm_required("kunden.export")
def roster_csv(request, pk):
    """CSV-ростер участников события (utf-8-sig — Excel-friendly)."""
    event = get_object_or_404(Event, pk=pk)
    # utf-8 + один BOM в начале: с charset utf-8-sig BOM уходил в КАЖДУЮ строку
    # (каждая запись writer'а кодируется отдельно) — Excel показывал мусор в «Code».
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="roster-{event.pk}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response, delimiter=";")
    question_cols = list(event.questions or [])
    reg_cols = registration.labels(event.registration_fields)  # [(key, label)]
    show_unterkunft = event.offers_accommodation
    show_waiver = event.waiver_required  # R8
    writer.writerow(
        [
            "Code",
            "Name",
            "E-Mail",
            "Telefon",
            "Plätze",
            "Status",
            "Bezahlt",
            # KA-12 T-2: что гиду нужно в день старта — тариф, деньги, допы, вход.
            "Tarif",
            "Betrag",
            "Offen",
            "Extras",
            "Check-in",
            "Teilnehmende",
            *(["Unterkunft"] if show_unterkunft else []),
            *(["Waiver"] if show_waiver else []),
            # FB-33 D6: текст вопроса пишет владелец — шапка экранируется, как и ячейки
            *[csv_safe(q) for q in question_cols],
            *[label for _key, label in reg_cols],
        ]
    )
    from apps.core import folio, money_contract

    tickets = list(
        event.tickets.select_related("customer", "stay_booking__unit", "waiver").prefetch_related(
            "participants"
        )
    )
    from . import participants as parts

    folio.prefetch("ticket", tickets)  # ревью T-2: остаток без запроса на каждый билет
    rows = 0
    for t in tickets:
        rows += 1
        answers = t.answers or {}
        room = t.stay_booking.unit.name if t.stay_booking and t.stay_booking.unit else ""
        waiver = getattr(t, "waiver", None)
        waiver_cell = (
            f"{waiver.signed_name} ({waiver.signed_at:%d.%m.%Y})"
            if waiver and waiver.signed_at
            else ("✓" if waiver else "—")
        )
        writer.writerow(
            [
                t.reference_code,
                csv_safe(t.customer.name),
                csv_safe(t.customer.email),
                csv_safe(t.customer.phone),
                t.quantity,
                t.get_status_display(),
                t.get_payment_state_display(),
                csv_safe(ticket_lines.words(t.lines, None) if t.lines else t.tier_label),
                f"{t.payable_cents / 100:.2f}",
                f"{money_contract.due('ticket', t):.2f}",
                csv_safe(
                    ", ".join(
                        str(x.get("label", "")) for x in (t.extras or []) if isinstance(x, dict)
                    )
                ),
                f"{timezone.localtime(t.checked_in_at):%d.%m.%Y %H:%M}" if t.checked_in_at else "",
                csv_safe("; ".join(parts.names(t))),
                *([csv_safe(room)] if show_unterkunft else []),
                *([csv_safe(waiver_cell)] if show_waiver else []),
                *[csv_safe(answers.get(q, "")) for q in question_cols],
                *[csv_safe(answers.get(key, "")) for key, _label in reg_cols],
            ]
        )
        # KA-12 T-5: строка на каждого участника группы — его имя и анкета.
        blank = 12 + int(show_unterkunft) + int(show_waiver) + len(question_cols)
        if t.status == Ticket.STATUS_CANCELLED:
            continue  # отменённые места не считаем в составе группы
        for part in parts.rows(t):
            if not (part.name or part.answers):
                continue
            row = [f"{t.reference_code} #{part.position}", csv_safe(part.name)]
            row += [""] * (blank - 1)
            row += [csv_safe((part.answers or {}).get(key, "")) for key, _label in reg_cols]
            writer.writerow(row)
    audit_export(request, "roster", rows, resource_id=event.pk)
    return response


@login_required
@require_POST
def event_inline_edit(request):
    """Инлайн-правка события на канве — тонкий алиас единого диспетчера (UC2-4).

    Контракт/URL прежние: JSON {pk, field, value}; семантика — декларация
    INLINE_REGISTRY["event"]: title (плоско, кламп 200, пустым нельзя)/
    description; price_eur → центы, только без тиров; bump на всех ветках."""
    from apps.core.inline_edit import dispatch

    return dispatch(request, "event")


@login_required
@require_POST
def event_photo_edit(request):
    """Пер-слайд правка галереи события на канве (multipart: pk, op, image_id, image).
    op ∈ {replace, add, remove}. Зеркало catalog.product_photo_edit — Event.images тот
    же FileRef-список, общий диспетчер apply_gallery_op. 204; ошибка — JSON {"error"} 400 (29b)."""
    from django.core.exceptions import ValidationError
    from django.db import transaction
    from django.http import HttpResponse, HttpResponseBadRequest

    from apps.catalog.images import apply_gallery_op, photo_error

    pk = request.POST.get("pk")
    op = request.POST.get("op", "replace")
    image_id = request.POST.get("image_id", "")
    uploaded = request.FILES.get("image")
    if not pk:
        return HttpResponseBadRequest()
    try:
        # Лок строки на read-modify-write images (анти-lost-update при параллельных правках).
        with transaction.atomic():
            event = Event.objects.select_for_update().get(pk=pk)
            event.images = apply_gallery_op(
                event.images, op=op, image_id=image_id, uploaded=uploaded, folder="events"
            )
            event.save(update_fields=["images", "updated_at"])
    except Event.DoesNotExist:
        return HttpResponseBadRequest()
    except (ValidationError, ValueError) as exc:
        return photo_error(exc)  # FB-33 29b: причина владельцу JSON-ом
    schema = getattr(getattr(request, "tenant", None), "schema_name", None)
    if schema:
        from apps.core.pagecache import bump_storefront_cache

        bump_storefront_cache(schema)
    return HttpResponse(status=204)


@login_required
def event_feature(request, pk):
    """D2.4: продвижение события в агрегаторе (self-serve featured,
    generic-зеркало promotion_feature — apps.aggregator.featuring)."""
    from django.urls import reverse

    from apps.aggregator import featuring
    from apps.aggregator.models import AggregatorListing
    from apps.aggregator.tasks import _event_group_ref

    event = get_object_or_404(Event, pk=pk)
    listable = event.is_published and not has_started(event)  # FB-33 26c
    return featuring.render_feature_page(
        request,
        obj_title=event.title,
        kind=AggregatorListing.KIND_EVENT,
        source_ref=str(event.pk),
        listable=listable,
        not_listed_hint=_(
            "Nur veröffentlichte, kommende Veranstaltungen erscheinen im "
            "Verzeichnis und können beworben werden."
        ),
        back_url=reverse("events:detail", args=[event.pk]),
        checkout_url=reverse("events:feature-checkout", args=[event.pk]),
        nav="events",
        group_ref=_event_group_ref(event),
    )


@login_required
@require_POST
def event_feature_checkout(request, pk):
    """D2.4: разовый Stripe-Checkout за продвижение события → редирект на оплату."""
    from django.urls import reverse

    from apps.aggregator import featuring
    from apps.aggregator.models import AggregatorListing
    from apps.aggregator.tasks import sync_event_listing

    event = get_object_or_404(Event, pk=pk)
    return featuring.start_feature_checkout(
        request,
        kind=AggregatorListing.KIND_EVENT,
        source_ref=str(event.pk),
        title=event.title,
        listable=event.is_published and not has_started(event),  # FB-33 26c
        not_listable_msg=_("Nur veröffentlichte, kommende Veranstaltungen können beworben werden."),
        sync=sync_event_listing,
        feature_page_url=reverse("events:feature", args=[event.pk]),
    )


@login_required
def event_logistics(request, pk):
    """MT-4/5/6: логистика заезда, экономика и чек-лист подготовки в одном месте.

    Закупочные цены здесь показываются гиду и НИКОГДА не уезжают на витрину
    (участнику отдаётся `SupplierBooking.participant_view`).
    """

    from .logistics import SupplierBooking, TourTask
    from .tour_finance import event_margin, sync_expense

    event = get_object_or_404(Event, pk=pk)
    if request.method == "POST":
        from django.db import transaction

        # Ревью T-2: каждое действие — одна транзакция (правка записи и её расход
        # меняются вместе); строка записи блокируется от параллельной смены статуса.
        with transaction.atomic():
            error = _logistics_post(request, event, SupplierBooking, TourTask, sync_expense)
        if error:
            messages.error(request, error)
        else:
            messages.success(request, _("Saved."))
        return redirect("events:logistics", pk=event.pk)
    return render(
        request,
        "events/event_logistics.html",
        {
            "event": event,
            "bookings": event.supplier_bookings.select_related("supplier"),
            "tasks": event.prep_tasks.all(),
            "finance": event_margin(event),
            "kinds": SupplierBooking.KINDS,
            "statuses": SupplierBooking.STATUSES,
            "suppliers": _active_suppliers(),
            # KA-12 T-2: заезды с чек-листом — источник «Aus anderem Termin übernehmen».
            "task_sources": Event.objects.exclude(pk=event.pk)
            .filter(prep_tasks__isnull=False)
            .distinct()
            .order_by("-starts_at")[:20],
            "nav": "events",
        },
    )


def _logistics_post(request, event, SupplierBooking, TourTask, sync_expense):  # noqa: N803
    """POST-действия логистики. Возвращает текст ошибки или "" (успех)."""
    from django.utils import timezone

    action = request.POST.get("action", "")

    def _booking():
        # Ревью T-2: мусор вместо UUID — 404, а не ValidationError (500).
        return get_object_or_404(
            SupplierBooking.objects.select_for_update(),
            pk=_uuid_or_none(request.POST.get("id")),
            event=event,
        )

    if action == "add_booking":
        return _add_supplier_booking(request, event)
    elif action == "edit_booking":
        # KA-12 T-2: поставщика можно поправить (опечатка, новая цена/дата).
        booking = _booking()
        error = _add_supplier_booking(request, event, booking=booking)
        if error:
            return error
        sync_expense(booking)  # оплаченная запись: расход идёт за новой суммой
    elif action == "delete_booking":
        booking = _booking()
        if booking.status == SupplierBooking.STATUS_PAID:
            # Оплаченная — расход уже в журнале: только «Storniert», не удаление.
            return _(
                "Bezahlte Buchungen werden nicht gelöscht — setzen Sie den Status auf „Storniert“."
            )
        sync_expense(booking)
        booking.delete()
    elif action == "copy_tasks":
        # KA-12 T-2: чек-лист из другого заезда — те же задачи, срок с тем же
        # отступом от старта (шаблон = прошлый тур, без отдельного хранилища).
        source = get_object_or_404(Event, pk=_uuid_or_none(request.POST.get("source")))
        if not _copy_tasks(source, event):
            return _("Keine neuen Aufgaben zum Übernehmen.")
    elif action == "booking_status":
        booking = _booking()
        target = request.POST.get("status", "")
        if target in dict(SupplierBooking.STATUSES):
            booking.status = target
            booking.save(update_fields=["status", "updated_at"])
            # Расход появляется/исчезает вместе со статусом «Bezahlt».
            sync_expense(booking)
    elif action == "booking_visibility":
        booking = _booking()
        booking.visible_to_participants = not booking.visible_to_participants
        booking.save(update_fields=["visible_to_participants", "updated_at"])
    elif action == "add_task":
        title = (request.POST.get("title") or "").strip()
        if title:
            TourTask.objects.create(
                event=event,
                title=title[:200],
                due_date=_parse_date(request.POST.get("due_date")),
            )
    elif action == "toggle_task":
        task = get_object_or_404(
            TourTask.objects.select_for_update(),
            pk=_uuid_or_none(request.POST.get("id")),
            event=event,
        )
        task.done_at = None if task.done_at else timezone.now()
        task.save(update_fields=["done_at", "updated_at"])
    return ""


def _active_suppliers():
    from apps.inventory.models import Lieferant

    return Lieferant.objects.filter(is_active=True)


_MAX_SMALL = 32_767  # PositiveSmallIntegerField


def _cents(raw) -> int:
    """Евро из формы → центы. Пусто → 0; мусор, лишние знаки, минус, сверх
    `MAX_FORM_AMOUNT` → `ValueError` (FB-33 27e: ошибка формы, раньше — молча 0 €)."""
    from apps.core.money import parse_amount, to_cents

    value = parse_amount(raw)
    return 0 if value is None else to_cents(value)


def _parse_date(raw):
    """Дата из формы: мусор → None, а не ValidationError (500) при save()."""
    from datetime import date

    try:
        return date.fromisoformat(str(raw).strip()) if raw else None
    except ValueError:
        return None


def _uuid_or_none(raw):
    from apps.stays.rate_plans import parse_uuid

    return parse_uuid(raw)


def _copy_tasks(source, event) -> int:
    from .logistics import TourTask

    if source.pk == event.pk:
        return 0
    have = set(event.prep_tasks.values_list("title", flat=True))
    shift = None
    if source.starts_at and event.starts_at:
        shift = (
            timezone.localtime(event.starts_at).date() - timezone.localtime(source.starts_at).date()
        )
    created = 0
    for task in source.prep_tasks.all():
        if task.title in have:
            continue
        due = task.due_date + shift if (task.due_date and shift is not None) else None
        TourTask.objects.create(
            event=event, title=task.title, due_date=due, sort_order=task.sort_order
        )
        created += 1
    return created


_MAX_ORIGINAL = Decimal("9999999999.99")  # поле 12,2 суммы в валюте поставщика


def _add_supplier_booking(request, event, booking=None) -> str:
    """Новая строка книги логистики (цена — в евро, оригинал опционально).

    KA-12 T-2: с `booking` — правка существующей строки теми же полями. FB-33 27e: мусор или
    лишние знаки в цене/сумме в валюте — текст ошибки формы и запись не пишется ("" — успех)."""
    from apps.core.money import FORM_ERROR, parse_amount

    from .logistics import SupplierBooking

    try:
        cost_cents = _cents(request.POST.get("cost_eur"))
        amount_original = parse_amount(request.POST.get("amount_original"), max_value=_MAX_ORIGINAL)
    except ValueError:
        return str(FORM_ERROR)
    if booking is not None and booking.status == SupplierBooking.STATUS_PAID and not cost_cents:
        return _("Eine bezahlte Buchung braucht einen Betrag.")

    supplier_id = _uuid_or_none(request.POST.get("supplier"))  # Lieferant.pk — UUID
    keep = getattr(booking, "supplier_id", None)
    if (
        supplier_id
        and supplier_id != keep
        and not _active_suppliers().filter(pk=supplier_id).exists()
    ):
        supplier_id = None  # чужой/мусорный id — без поставщика, а не 500
    fields = dict(
        kind=request.POST.get("kind") or SupplierBooking.KIND_HOTEL,
        supplier_id=supplier_id,
        supplier_name=(request.POST.get("supplier_name") or "").strip()[:200],
        day=min(_int_or_zero(request.POST.get("day")), _MAX_SMALL),
        date=_parse_date(request.POST.get("date")),
        stop=(request.POST.get("stop") or "").strip()[:200],
        qty=min(max(1, _int_or_zero(request.POST.get("qty")) or 1), _MAX_SMALL),
        cost_cents=cost_cents,
        currency=(request.POST.get("currency") or "").strip()[:3].upper(),
        amount_original=amount_original,
        note=(request.POST.get("note") or "").strip()[:300],
    )
    if fields["kind"] not in dict(SupplierBooking.KINDS):
        fields["kind"] = SupplierBooking.KIND_OTHER
    if booking is None:
        SupplierBooking.objects.create(event=event, **fields)
        return ""
    for name, value in fields.items():
        setattr(booking, name, value)
    booking.save(update_fields=[*fields, "updated_at"])  # статус/видимость не трогаем
    return ""


def _int_or_zero(raw) -> int:
    try:
        return max(0, int(str(raw).strip()))
    except (TypeError, ValueError):
        return 0
