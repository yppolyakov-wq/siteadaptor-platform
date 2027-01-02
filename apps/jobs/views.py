"""Кабинет Aufträge/Angebote (G6 / F2): /dashboard/auftraege/.

Список заявок по статусу + ручная заявка; карточка — конструктор позиций сметы
(до 12 строк без JS), Angebot-PDF, действия по FSM (Angebot senden / beauftragt /
erledigt / Rechnung erstellen / ablehnen / stornieren). Гейтинг — модуль «jobs».
"""

from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_http_methods, require_POST

from apps.catalog.images import photo_note
from apps.catalog.picker import (  # SH-B: пикер позиций общий с заказом
    _catalog_parts,
    _combo_snapshot,
    _resolve_part,
    _service_snapshot,
)
from apps.core import deal_card, deal_links, vat
from apps.core.fsm import IllegalTransition
from apps.core.money import FORM_ERROR, parse_amount, parse_money
from apps.finance.models import RevenueEntry

from . import services
from .models import Job, JobPhoto, JobProtocol
from .pdf import build_quote_pdf
from .state_machine import JobSM

# `JobLine.cost_rate` — (8,2): EK сверх — ошибка формы, а не DataError (ревью 27-B).
_MAX_COST_RATE = Decimal("999999.99")

MAX_LINES = 12


def _parse_date(raw):
    try:
        return date.fromisoformat(raw or "")
    except (TypeError, ValueError):
        return None


# KA-12 A-2 (HW-2): откуда пришла ручная заявка — белый список (О-2). «manual» —
# прежнее значение (телефон), остальные — подвиды; зарезервированные каналы
# витрины/каталога города (V5) сюда не попадают.
MANUAL_SOURCES = (
    ("manual", gettext_lazy("Telefon")),
    ("manual-email", gettext_lazy("E-Mail")),
    ("manual-visit", gettext_lazy("Vor Ort")),
    ("manual-referral", gettext_lazy("Empfehlung")),
    ("manual-other", gettext_lazy("Sonstiges")),
)


def _vehicle_tenant(tenant) -> bool:
    """Структурные поля авто (Kennzeichen/HSN/TSN) — мастерской или при `jobs_vehicle`."""
    from apps.tenants import siteconfig

    if getattr(tenant, "business_type", "") == "werkstatt":
        return True
    return bool(siteconfig.normalize(getattr(tenant, "site_config", None)).get("jobs_vehicle"))


def _cabinet_event_fields(post, cfg) -> dict:
    """Событийные поля ручной заявки: те же правила, что у /anfrage/, но вид
    мероприятия владелец может вписать и свой (он говорит с клиентом сам)."""
    from .public_views import _parse_event_fields

    out = _parse_event_fields(post, cfg)
    if "event_type" in (cfg.get("fields") or []) and not out["event_type"]:
        out["event_type"] = (post.get("event_type") or "").strip()[:100]
    return out


def _request_form_context(tenant) -> dict:
    from .public_views import _anfrage_config

    return {
        "anfrage_cfg": _anfrage_config(tenant),
        "jobs_vehicle": _vehicle_tenant(tenant),
        "manual_sources": MANUAL_SOURCES,
        "max_photos": services.MAX_PHOTOS,
    }


@login_required
def job_new(request):
    """X2c: экран «＋ Neue Anfrage» (конвенция X6-1) + ПРИЁМНИК ручной заявки.

    POST переехал сюда со списка заявок: сам список схлопнулся в единую
    поверхность продаж (`/dashboard/verkaeufe/?tab=job`), а форма создания
    обязана жить на своём экране.

    KA-12 A-2 (HW-2/G-4): ручная заявка принимает то же, что /anfrage/ — PLZ,
    фото, событийные поля, структурные поля авто — и источник обращения."""
    from .public_views import _anfrage_config

    if request.method == "POST":  # ручная заявка (телефон/личный контакт)
        post = services.clean_post(request.POST)
        name = post.get("name", "").strip()
        title = post.get("title", "").strip()
        wrong = services.too_long(post, services.INPUT_LIMITS)
        cfg = _anfrage_config(request.tenant)
        events = _cabinet_event_fields(post, cfg)
        for key, legacy in (("event_date", "date"), ("guest_count", "guests")):
            asked = legacy in (cfg.get("fields") or [])
            if asked and (post.get(key) or "").strip() and events[key] is None:
                wrong[key] = _("Ungültiger Wert.")
        if not (name and title) or wrong:
            # FB-34.80.1: отказ возвращает введённое, а не чистую форму
            if not (name and title):
                messages.error(request, _("Please enter a name and a short title."))
            for text in dict.fromkeys(wrong.values()):
                messages.error(request, text)
            return _request_form(request, back=_request_back(request, post, wrong), status=422)
        source = request.POST.get("source", "manual")
        if source not in dict(MANUAL_SOURCES):
            source = "manual"
        vehicle = {}
        if _vehicle_tenant(request.tenant):
            vehicle = {
                k: post.get(k, "").strip() for k in ("vehicle_plate", "vehicle_hsn", "vehicle_tsn")
            }
        job = services.create_job(
            title=title,
            name=name,
            email=post.get("email", "").strip(),
            phone=post.get("phone", "").strip(),
            description=post.get("description", "").strip(),
            site_address=post.get("site_address", "").strip(),
            site_plz=post.get("site_plz", "").strip(),
            source_channel=source,
            vehicle=post.get("vehicle", "").strip(),
            **vehicle,
            **events,
        )
        photos, lost = request.FILES.getlist("photos"), []
        services.add_job_photos(job, photos, rejected=lost)
        messages.success(request, _("Request created."))
        if lost:  # FB-34.80.1: непринятое фото не пропадает молча
            messages.warning(request, photo_note(len(photos), lost))
        return redirect("jobs:detail", pk=job.pk)
    return _request_form(request)


def _request_back(request, post, wrong) -> dict:
    """Введённое ручной заявки для формы (`form_back`, теги `back_attrs`/`back_error`)."""
    from apps.catalog.images import MAX_REQUEST_BYTES, MAX_UPLOAD_BYTES

    keys = ("title", "name", *(k for k in services.INPUT_LIMITS if k not in ("title", "name")))
    keys += ("event_date", "guest_count", "event_type", "source")
    values = {k: post.get(k) or "" for k in keys}
    errors = dict(wrong)
    for key in ("title", "name"):
        if not values[key].strip():
            errors[key] = _("Please enter a name and a short title.")
    return {
        "values": values,
        "errors": errors,
        "gone": [],
        "focus": next((k for k in keys if k in errors), ""),
        "photos_again": bool(request.FILES.getlist("photos")),
        "max_photos": services.MAX_PHOTOS,
        "max_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
        "max_sum_mb": MAX_REQUEST_BYTES // (1024 * 1024),
    }


def _request_form(request, *, back=None, status=200):
    context = {"nav": "jobs", "form_back": back, **_request_form_context(request.tenant)}
    return render(request, "jobs/new.html", context, status=status)


def _kept_date(request, key, old):
    """Дата из формы кабинета: пусто — убрать, нечитаемая — прежняя и сказать (FB-34.80.1).
    Нечитаемая — `_unread`: форма одного поля не говорит «сохранено»."""
    raw = (request.POST.get(key) or "").strip()
    new = _parse_date(raw)
    if raw and new is None:
        messages.warning(request, _("Ungültiger Wert — der bisherige wurde beibehalten."))
        return old
    return new


def _kept_deposit(request, job) -> int:
    """Anzahlung из формы (€ → центы): пусто — «без депозита», мусор — прежняя сумма и ошибка."""
    try:
        amount = parse_amount(request.POST.get("deposit_eur"))
    except ValueError:
        messages.error(request, FORM_ERROR)
        messages.warning(request, _("Ungültiger Wert — der bisherige wurde beibehalten."))
        return job.deposit_cents
    return int((amount or 0) * 100)


def _unread(request, key) -> bool:
    """Поле заполнено, но не читается — тогда `_kept_*` оставил прежнее и сказал об этом."""
    raw = (request.POST.get(key) or "").strip()
    if key != "deposit_eur":
        return bool(raw) and _parse_date(raw) is None
    try:
        parse_amount(raw)
    except ValueError:
        return True
    return False


@login_required
def job_list(request):
    """X2c: легаси-список заявок → 302 на вкладку «Aufträge» единой страницы
    продаж (GET-carry: ?status= живёт на цели — паритет закрыт фильтром
    статуса generic-Liste). Паритет ДО схлопывания — правило W10-6."""
    from apps.core import sales_page

    return sales_page.legacy_redirect(request, tab="job")


@login_required
@require_http_methods(["GET", "POST"])
def anfrage_form_settings(request):
    """AF-1: сохранить состав событийных полей формы /anfrage/ + список
    «Art der Veranstaltung» (site_config["anfrage"], presence-minimal).
    Targeted-write — прочие ключи site_config целы (паттерн board_settings).

    FB-33 M2i-5 (решение владельца 2026-11-20): поля формы правятся во вкладке «Felder»
    окна блока формы в «Seitenaufbau» (через черновик, право `website.edit`). Этот POST —
    осознанный второй путь для старых форм и закладок (право `ablaeufe.edit`, пишет сразу);
    GET (закладка, старая ссылка) — 302 на окно (фиксированный адрес, без `next`)."""
    from apps.core import site_schema
    from apps.tenants import siteconfig

    from .anfrage_presets import preset_for

    if request.method != "POST":
        return redirect(site_schema.form_window_url())
    tenant = request.tenant
    if request.POST.get("load_preset"):
        # KA-12 A-3: «Branchen-Vorlage laden» — явное действие владельца, поэтому
        # пресет типа ПЕРЕЗАПИСЫВАЕТ текущий состав (в отличие от дефолта при
        # создании). Нет пресета у типа → ничего не меняем.
        anfrage = preset_for(tenant.business_type)
        if not anfrage:
            messages.info(request, _("Für Ihre Branche gibt es keine Vorlage."))
            return redirect(_safe_next(request))
    else:
        fields = [f for f in ("date", "guests", "event_type") if request.POST.get(f"af_{f}")]
        types = [t.strip() for t in (request.POST.get("af_event_types") or "").splitlines()]
        anfrage = siteconfig.normalize_anfrage(
            {"fields": fields, "event_types": [t for t in types if t]}
        )
    import copy

    from django.db import transaction

    from apps.core import form_spec
    from apps.tenants.models import Tenant

    with transaction.atomic():
        # FB-33 M2i-5 (ревью): строка бизнеса под блокировкой и свежий конфиг — запись
        # черновика «Seitenaufbau» (`aufbau_draft.commit`) не перетирается и не перетирает
        locked = Tenant.objects.select_for_update().get(pk=tenant.pk)
        raw = locked.site_config
        cfg = copy.deepcopy(raw) if isinstance(raw, dict) else {}
        # FB-33 M2i-5b: старые позиционные переводы вариантов — ключом по тексту (по прежним
        # позициям, ДО записи нового списка); перевод удалённого варианта выпадет при чтении
        form_spec.absorb_legacy_event_i18n(cfg)
        # ревью M2i-5b: перевод переименованного/удалённого варианта выпадает — сказать
        lost = form_spec.lost_event_translations(cfg, (anfrage or {}).get("event_types") or [])
        if anfrage:
            cfg["anfrage"] = anfrage
        else:
            cfg.pop("anfrage", None)
        # FB-33 M2i (ревью): один писатель событийных полей — режимы «Поля форм» следуют панели
        form_spec.sync_legacy_panel(cfg, (anfrage or {}).get("fields") or ())
        locked.site_config = cfg
        locked.save(update_fields=["site_config", "updated_at"])
    tenant.site_config = cfg
    messages.success(request, _("Gespeichert."))
    if lost:
        messages.warning(request, form_spec.dropped_note(lost))
    # X2c: панель живёт на «Abläufe». Ревью 2026-08-19: возвращаемся ТУДА ЖЕ,
    # откуда сохраняли (kind + ?from=board) — как соседние панели экрана;
    # чужой хост в `next` не принимаем (protocol-relative `//` тоже).
    return redirect(_safe_next(request))


def _safe_next(request) -> str:
    """Локальный `next` формы или «Abläufe». Проверка — единая на проект
    (`owner_login.safe_next`: чужой хост, `//`, `/\\host`, управляющие символы — отказ)."""
    from apps.core.owner_login import safe_next

    return safe_next(request, request.POST.get("next", ""), reverse("ablaeufe"))


@login_required
def job_detail(request, pk):
    job = get_object_or_404(Job.objects.select_related("customer"), pk=pk)
    if request.method == "POST":
        request.POST = services.clean_post(request.POST)  # NUL база не хранит: был бы 500
        action = request.POST.get("action", "")
        if action == "save_lines":
            return _save_lines(request, job)
        if action == "invoice":
            return _make_invoice(request, job)
        if action in ("quoted", "accepted", "declined", "done", "cancelled"):
            return _transition(request, job, action)
        if action in ("link_booking", "unlink_booking"):
            return _link_booking(request, job, attach=action == "link_booking")
        if action == "create_booking":
            return _create_booking(request, job)
        if action == "mark_paid":
            # VF-15 (фидбэк 2026-08-25 «блок оплаты во всех архетипах»): у заявки
            # payment_state писал только Stripe-вебхук депозита — оплату «наличными
            # при выдаче» владельцу было не отметить вовсе. Идемпотентно.
            if job.payment_state != "paid":
                # KA-H10: ручная отметка = оплачено ПОЛНОСТЬЮ (не депозит). «paid» у
                # заявки иначе значит «Anzahlung пришла через Stripe» — без обнуления
                # счёт ждал бы остаток, который клиент уже отдал наличными.
                # KA-MC: единый путь контракта (обнуляет депозит сам).
                from apps.core import money_contract

                money_contract.settle_payment("job", job)
                messages.success(request, _("Als bezahlt markiert."))
            return redirect("jobs:detail", pk=job.pk)
        if action == "customer":
            # QF-4 (фидбэк владельца 2026-08-20): контакты правятся прямо со
            # страницы заявки. Правим ОБЩУЮ карточку клиента (та же запись видна
            # в CRM и в других его сделках) — это и ожидается: «исправить телефон».
            customer = job.customer
            customer.name = (request.POST.get("cust_name") or customer.name).strip()[:200]
            from apps.core import contact_access as contacts

            # E6.7g: без права на контакты поля не приходят — сохраняем прежние.
            customer.email = contacts.kept(
                request.user,
                customer,
                "email",
                (request.POST.get("cust_email") or "").strip()[:254],
            )
            customer.phone = contacts.kept(
                request.user, customer, "phone", (request.POST.get("cust_phone") or "").strip()[:40]
            )
            customer.save(update_fields=["name", "email", "phone", "updated_at"])
            job.site_address = (request.POST.get("site_address") or "").strip()[
                : services.INPUT_LIMITS["site_address"]
            ]
            job.save(update_fields=["site_address", "updated_at"])
            messages.success(request, _("Kundendaten gespeichert."))
            return redirect("jobs:detail", pk=job.pk)
        if action == "deposit":
            # Фидбэк владельца 2026-08-28: Anzahlung — свойство ОПЛАТЫ, а не
            # состава сметы; поле переехало в карточку «Zahlung» и приходит
            # своей формой (как valid_until из «Dokumente»).
            # KA-H10: оплаченную/принятую предоплату не меняем — счёт напишет
            # «Anzahlung erhalten» уже другой суммой.
            if job.payment_state == "paid" or job.lines_locked:
                messages.error(
                    request,
                    _("Die Anzahlung ist bereits bezahlt und kann nicht mehr geändert werden.")
                    if job.payment_state == "paid"
                    else LOCK_MSG,
                )
                return redirect("jobs:detail", pk=job.pk)
            from apps.finance.advance import live_advance

            if live_advance("job", job) is not None:
                # B2-8b: сумма уже выставлена Anzahlungsrechnung — менять через её сторно.
                messages.error(
                    request,
                    _(
                        "Für die Anzahlung gibt es eine Anzahlungsrechnung — "
                        "zuerst stornieren, dann ändern."
                    ),
                )
                return redirect("jobs:detail", pk=job.pk)
            job.deposit_cents = _kept_deposit(request, job)
            job.save(update_fields=["deposit_cents", "updated_at"])
            if not _unread(request, "deposit_eur"):
                messages.success(request, _("Saved."))
            return redirect("jobs:detail", pk=job.pk)
        if action == "valid_until":
            # CARD-1 (владелец 2026-08-26): срок действия сметы живёт в блоке
            # «Dokumente» рядом с PDF и отправкой — это свойство документа, а не
            # строки состава.
            if job.lines_locked:  # KA-H10: срок принятой сметы — часть договора
                messages.error(request, LOCK_MSG)
                return redirect("jobs:detail", pk=job.pk)
            job.valid_until = _kept_date(request, "valid_until", job.valid_until)
            job.save(update_fields=["valid_until", "updated_at"])
            if not _unread(request, "valid_until"):
                messages.success(request, _("Saved."))
            return redirect("jobs:detail", pk=job.pk)
        if action == "request":
            return _save_request(request, job)
        if action == "protocol":
            return _save_protocol(request, job)
        if action == "vehicle":
            return _save_vehicle(request, job)
        if action == "photos":
            from django.db import transaction

            # Счёт «сколько ещё можно» и запись — под блокировкой заявки: два
            # параллельных POST иначе вместе превысили бы лимит фото.
            # KA-12 A-5: вид фото из белого списка; фото мастера — свой лимит,
            # клиентский (публичная форма) ими не съедается.
            kind = request.POST.get("kind", "")
            if kind not in JobPhoto.MASTER_KINDS:
                kind = JobPhoto.KIND_CUSTOMER
            if kind in ("after", "handover") and services.handover_confirmed(job):
                messages.error(
                    request,
                    _("Die Abnahme ist bestätigt — Fotos dazu können nicht mehr ergänzt werden."),
                )
                return redirect("jobs:detail", pk=job.pk)
            limit = (
                services.MAX_PHOTOS
                if kind == JobPhoto.KIND_CUSTOMER
                else services.MAX_MASTER_PHOTOS
            )
            photos, lost = request.FILES.getlist("photos"), []
            with transaction.atomic():
                locked = Job.objects.select_for_update().get(pk=job.pk)
                if kind == JobPhoto.KIND_CUSTOMER:
                    taken = locked.photos.filter(kind=kind).count()
                else:
                    taken = locked.photos.exclude(kind=JobPhoto.KIND_CUSTOMER).count()
                room = max(0, limit - taken)
                added = (
                    services.add_job_photos(
                        locked,
                        photos,
                        rejected=lost,
                        max_count=room,
                        limit=limit,
                        kind=kind,
                        uploaded_by=request.user,
                    )
                    if room
                    else 0
                )
            if added:
                messages.success(request, _("Fotos hinzugefügt."))
                if lost:  # FB-34.80.1: часть фото не принята — назвать какие и почему
                    messages.warning(request, photo_note(len(photos), lost))
            elif lost:  # настоящая причина (формат, размер, хранилище), а не догадка
                messages.error(request, photo_note(len(photos), lost))
            elif not room:
                messages.error(request, _("Die maximale Anzahl Fotos ist erreicht."))
            else:
                messages.error(request, _("Keine Fotos gespeichert (JPG/PNG/WebP, max. 20 MB)."))
            return redirect("jobs:detail", pk=job.pk)
        if action == "language":
            # I18N-7b/2: язык сметы хранится на заявке — клиент повторно скачает
            # ТОТ ЖЕ документ, независимо от языка кабинета.
            from apps.core.documents import clean_language

            job.language = clean_language(request.POST.get("language"), request.tenant)
            job.save(update_fields=["language", "updated_at"])
            messages.success(request, _("Document language saved."))
            return redirect("jobs:detail", pk=job.pk)
        messages.error(request, _("Unknown action."))
        return redirect("jobs:detail", pk=job.pk)

    existing = list(job.lines.all())
    # Пред-заполненные строки конструктора (индекс + позиция или None) + текущая
    # привязка к расходнику (part_value) для пред-выбора в пикере (G11).
    rows = []
    # QF-1 (фидбэк владельца 2026-08-20): двенадцать пустых строк — стена полей.
    # Показываем заполненные + ОДНУ свободную, остальные остаются в DOM (индексы
    # и приёмник не меняются) и раскрываются кнопкой «＋ Position».
    visible_upto = len(existing) + 1
    for i in range(1, MAX_LINES + 1):
        line = existing[i - 1] if i <= len(existing) else None
        part_value = ""
        if line and line.variant_id:
            part_value = f"v:{line.variant_id}"
        elif line and line.product_id:
            part_value = f"p:{line.product_id}"
        rows.append({"i": i, "line": line, "part_value": part_value, "visible": i <= visible_upto})
    return render(
        request,
        "jobs/detail.html",
        {
            "nav": "jobs",
            "job": job,
            "rows": rows,
            # G11/QF-1/VF-9b: товары, варианты, комбо, услуги
            "parts": _catalog_parts(request.tenant, include_combos=True),
            "vat_rates": RevenueEntry.VAT_RATES,
            "allowed": JobSM().allowed_targets(job.status),
            "small_business": request.tenant.small_business,
            "deposit_eur": f"{job.deposit_cents / 100:.2f}",
            "payments_enabled": getattr(request.tenant, "payments_enabled", False),
            "customer_bookings": _customer_bookings(job),  # A7d: Termin-привязка
            **_termin_context(request.tenant, job),  # KA-12 A-4: Termin aus Anfrage
            **_protocol_context(job),  # KA-12 A-5: Fotos & Abnahmeprotokoll
            # KA-12 A-6: карточка машины + прошлые заявки этой машины.
            "vehicle": job.vehicle_ref,
            "vehicle_jobs": (
                list(job.vehicle_ref.jobs.exclude(pk=job.pk).order_by("-created_at")[:10])
                if job.vehicle_ref_id
                else []
            ),
            # QF-2: поля мастерской — нужным архетипам или если уже заполнены.
            "show_vehicle_fields": (
                request.tenant.business_type in ("werkstatt", "handwerker")
                or bool(job.vehicle or job.service_due_date)
            ),
            "doc_languages": _doc_languages(request),
            # KA-12 A-2: форма «Anfrage bearbeiten» — те же поля, что у новой заявки.
            **_request_form_context(request.tenant),
            # DC-1: общий скелет карточки сделки — голова, статус, клиент и связи
            # приходят из одного источника (core/deal_card_base.html).
            # У заявки своя форма контакта (адрес объекта) → общую отключаем;
            # «invoiced» не в generic-кнопках: он ещё и выставляет счёт.
            **deal_card.card_context(
                request,
                "job",
                job,
                sections=(
                    "request",
                    "items",
                    "discount",
                    "totals",
                    "payment",
                    "documents",
                    "thread",
                ),
                # VS-3: прикреплённые услуги к заявке (аренда посуды к мероприятию).
                links=deal_links.block_context("job", job.pk),
                hide_targets=("invoiced",),
            ),
            # CARD-4 (владелец 2026-08-26): контакты клиента правятся ОБЩИМ
            # попапом по карандашу у имени, как у остальных сделок. Своя форма
            # заявки схлопнута до адреса объекта — он про место работ, а не про
            # карточку клиента, и в CRM ему не место.
            "deal_customer_edit": True,
            # VF-15: публичная страница Angebot (клиент принимает и платит
            # депозит) — владельцу для ручной передачи ссылки.
            "angebot_path": reverse("storefront-angebot", args=[job.public_token]),
        },
    )


def _save_request(request, job):
    """KA-12 A-2 (HW-2/G-4): правка того, что прислал клиент — тема, текст, PLZ,
    событийные поля, структурные поля авто. Presence-guard на каждом поле (W0):
    чего нет в POST — не трогаем. Это данные ЗАЯВКИ, не цена договора, поэтому
    правятся и после принятия сметы (О-4); позиции запирает KA-H10."""
    from .public_views import _anfrage_config

    post = request.POST
    fields = []
    before = {f: getattr(job, f) for f in ("event_date", "guest_count", "event_type")}
    plate_before = job.vehicle_plate
    if "title" in post:
        title = post.get("title", "").strip()[:200]
        if title:
            job.title = title
            fields.append("title")
        else:
            messages.error(request, _("Please enter a name and a short title."))
    if "description" in post:
        job.description = post.get("description", "").strip()[:5000]
        fields.append("description")
    if "site_plz" in post:
        job.site_plz = post.get("site_plz", "").strip()[:10]
        fields.append("site_plz")
    if "event_present" in post:
        cfg = dict(_anfrage_config(request.tenant))
        cfg["fields"] = ["date", "guests", "event_type"]  # правим всё, что показали
        ev = _cabinet_event_fields(post, cfg)
        # Пустое поле = очистить; непустое, но нечитаемое — оставить прежнее
        # значение и сказать (ревью A-2: иначе «abc» молча стирало число гостей).
        bad = False
        for key, attr in (("event_date", "event_date"), ("guest_count", "guest_count")):
            raw = (post.get(key) or "").strip()
            if raw and ev[attr] is None:
                bad = True
                ev[attr] = getattr(job, attr)
        if bad:
            messages.warning(request, _("Ungültiger Wert — der bisherige wurde beibehalten."))
        job.event_date, job.guest_count, job.event_type = (
            ev["event_date"],
            ev["guest_count"],
            ev["event_type"],
        )
        fields += ["event_date", "guest_count", "event_type"]
    if _vehicle_tenant(request.tenant) or job.vehicle_plate:
        for key, size in (("vehicle_plate", 15), ("vehicle_hsn", 4), ("vehicle_tsn", 3)):
            if key in post:
                setattr(job, key, post.get(key, "").strip().upper()[:size])
                fields.append(key)
    if fields:
        job.save(update_fields=[*fields, "updated_at"])
        if "vehicle_plate" in fields and (
            job.vehicle_plate != plate_before or bool(job.vehicle_plate) != bool(job.vehicle_ref_id)
        ):
            from .vehicles import ensure_vehicle

            ensure_vehicle(job)  # KA-12 A-6: номер → карточка машины клиента
        changed = {f: str(getattr(job, f) or "") for f in before if getattr(job, f) != before[f]}
        if changed and job.lines_locked:
            # Смета уже принята: дату/гостей правим (О-4), но след остаётся.
            from apps.core.audit import audit_event

            audit_event(
                action="job.request_edit",
                resource_type="job",
                resource_id=str(job.pk),
                actor=request.user,
                changes=changed,
            )
        messages.success(request, _("Saved."))
        # KA-12 A-3: смета считала «pro Person» от прежнего числа гостей — без
        # автопересчёта (у строк нет флага «pro Person», угадывать нельзя),
        # но владельцу говорим, что количества стоит проверить.
        if "guest_count" in changed and job.lines.exists():
            messages.warning(
                request,
                _("Gästezahl geändert — bitte die Mengen im Angebot prüfen."),
            )
    return redirect("jobs:detail", pk=job.pk)


def _doc_languages(request):
    """I18N-7b/2: языки, на которых можно выставить смету (локали тенанта)."""
    from apps.core.documents import language_choices

    return language_choices(getattr(request, "tenant", None))


def _customer_bookings(job):
    """A7d: брони этого клиента для выпадающего списка привязки Termin (или []
    если модуль booking выключен)."""
    from apps.booking.models import Booking

    return list(
        Booking.objects.filter(customer=job.customer)
        .select_related("resource")
        .order_by("-start")[:20]
    )


def _protocol_context(job) -> dict:
    """KA-12 A-5: фото по видам и акты (intake/handover) для карточки заявки."""
    photos = list(job.photos.all())
    groups = []
    for kind, label in JobPhoto.KINDS:
        items = [p for p in photos if p.kind == kind]
        if items:
            groups.append({"kind": kind, "label": label, "photos": items})
    protocols = {p.kind: p for p in job.protocols.all()}
    forms = []
    for kind, label in JobProtocol.KINDS:
        proto = protocols.get(kind)
        items_text = ""
        if proto:
            items_text = "\n".join(
                i["label"] if i.get("ok", True) else f"✗ {i['label']}" for i in proto.items
            )
        forms.append({"kind": kind, "label": label, "protocol": proto, "items_text": items_text})
    return {
        "photo_groups": groups,
        "photo_kinds": JobPhoto.KINDS,
        "protocol_forms": forms,
        "customer_photo_count": sum(1 for p in photos if p.kind == JobPhoto.KIND_CUSTOMER),
    }


def _save_protocol(request, job):
    kind = request.POST.get("kind", "")
    if kind not in dict(JobProtocol.KINDS):
        messages.error(request, _("Unbekanntes Protokoll."))
        return redirect("jobs:detail", pk=job.pk)
    mileage = (request.POST.get("mileage_km") or "").strip()
    # FB-34.80.1: негодное значение не стирает остальное и не подменяется сегодняшней датой —
    # прежнее остаётся, об этом сказано, клиенту такой акт сам не открывается
    old = job.protocols.filter(kind=kind).first()
    day, kept = _parse_date(request.POST.get("date")), False
    if day is None and (request.POST.get("date") or "").strip():
        if old is None:
            messages.error(request, _("Ungültiger Wert."))
            return redirect("jobs:detail", pk=job.pk)
        day, kept = old.date, True
    try:
        mileage_km = int(mileage) if mileage else None
        if mileage_km is not None and not 0 <= mileage_km <= 9_999_999:
            raise ValueError
    except ValueError:
        messages.error(request, _("Kilometerstand ist keine gültige Zahl."))
        mileage_km, kept = old.mileage_km if old else None, True
    try:
        services.save_protocol(
            job,
            kind,
            date=day,
            notes=(request.POST.get("notes") or "")[:4000],
            items=services.parse_protocol_items(request.POST.get("items", "")),
            mileage_km=mileage_km,
            signed_name=request.POST.get("signed_name", ""),
            user=request.user,
            release=bool(request.POST.get("release")) and not kept,
        )
    except services.ProtocolLocked:
        messages.error(
            request,
            _(
                "Der Kunde hat das Protokoll bereits bestätigt — es kann nicht mehr geändert werden."
            ),
        )
        return redirect("jobs:detail", pk=job.pk)
    if kept:
        messages.warning(request, _("Ungültiger Wert — der bisherige wurde beibehalten."))
    if kind == JobProtocol.KIND_INTAKE and mileage_km is not None:
        from .vehicles import record_mileage

        # KA-12 A-6: пробег приёмки → заявка и машина (одометр не убывает).
        if not record_mileage(job, mileage_km):
            messages.warning(
                request,
                _("Der Kilometerstand ist kleiner als der zuletzt gespeicherte Wert."),
            )
    messages.success(request, _("Protokoll gespeichert."))
    return redirect("jobs:detail", pk=job.pk)


def _save_vehicle(request, job):
    """KA-12 A-6: карточка машины из заявки — FIN, Erstzulassung, HU, заметки.
    Presence-guard на каждом поле (W0); машина — только машина ЭТОЙ заявки."""
    from .vehicles import ensure_vehicle, normalize_vin

    vehicle = job.vehicle_ref if job.vehicle_ref_id else ensure_vehicle(job)
    if vehicle is None:
        messages.error(request, _("Bitte zuerst das Kennzeichen eintragen."))
        return redirect("jobs:detail", pk=job.pk)
    post = request.POST
    fields = []
    if "vin" in post:
        vin = normalize_vin(post.get("vin"))
        if vin is None:
            messages.error(request, _("Die FIN muss 17 Zeichen haben (ohne I, O und Q)."))
            return redirect("jobs:detail", pk=job.pk)
        vehicle.vin = vin
        fields.append("vin")
    for key in ("first_registration", "hu_due"):
        if key in post:
            raw = (post.get(key) or "").strip()
            value = _parse_date(raw)
            if raw and value is None:
                messages.error(request, _("Ungültiges Datum."))
                return redirect("jobs:detail", pk=job.pk)
            if key == "hu_due" and value != vehicle.hu_due:
                vehicle.hu_reminder_sent_for = None  # A-6b: новая дата → новое письмо
                fields.append("hu_reminder_sent_for")
            setattr(vehicle, key, value)
            fields.append(key)
    if "make_model" in post:
        vehicle.make_model = post.get("make_model", "").strip()[:120]
        fields.append("make_model")
    if "notes" in post:
        vehicle.notes = post.get("notes", "").strip()[:4000]
        fields.append("notes")
    if fields:
        vehicle.save(update_fields=[*fields, "updated_at"])
    messages.success(request, _("Fahrzeug gespeichert."))
    return redirect("jobs:detail", pk=job.pk)


def _termin_context(tenant, job) -> dict:
    """KA-12 A-4: форма «📅 Termin anlegen» — только при модуле записи и ресурсе."""
    if job.booking_id or not tenant.is_module_active("booking"):
        return {}
    from django.db.models import Prefetch

    from apps.booking.models import Resource, Service, ServiceVariant

    resources = list(Resource.objects.filter(is_active=True).order_by("name"))
    if not resources:
        return {"termin_needs_resource": True}
    # Тот же состав, что у «Add booking» в Tagesplan (варианты строками).
    services_qs = (
        Service.objects.filter(is_active=True)
        .order_by("name")
        .prefetch_related(
            Prefetch(
                "variants",
                queryset=ServiceVariant.objects.filter(is_active=True).order_by("sort_order", "id"),
                to_attr="active_variants",
            )
        )
    )
    return {"termin_resources": resources, "termin_services": list(services_qs)}


def _create_booking(request, job):
    """KA-12 A-4 (HW-2): выезд/приёмка прямо из заявки — тем же ядром, что ручная
    запись в Tagesplan (часы, каникулы, места, навыки, буфер), на клиента заявки;
    созданная запись сразу привязывается (`job.booking`)."""
    from datetime import datetime

    from django.core.exceptions import ValidationError

    from apps.booking import pricing
    from apps.booking import services as booking_services
    from apps.booking.models import Resource, Service

    if job.booking_id or not request.tenant.is_module_active("booking"):
        return redirect("jobs:detail", pk=job.pk)
    post = request.POST
    try:
        resource = Resource.objects.filter(pk=post.get("resource") or None, is_active=True).first()
    except (ValueError, ValidationError):
        resource = None
    start = None
    try:
        start = datetime.fromisoformat(post.get("start", ""))
        if timezone.is_naive(start):
            start = start.replace(tzinfo=timezone.get_current_timezone())
        raw_minutes = (post.get("minutes") or "").strip()
        minutes = int(raw_minutes) if raw_minutes else None
    except (TypeError, ValueError):
        start = None
    if resource is None or start is None:
        messages.error(request, _("Bitte Ressource und Beginn angeben."))
        return redirect("jobs:detail", pk=job.pk)
    service = variant = None
    raw_service, _sep, raw_variant = (post.get("service") or "").strip().partition(":")
    if raw_service:
        try:
            service = Service.objects.filter(pk=raw_service, is_active=True).first()
        except (ValueError, ValidationError):
            service = None
        if service is not None and raw_variant:
            variant, ok = pricing.resolve_variant(service, raw_variant)
            if not ok:
                variant = None
    from django.db import transaction

    try:
        with transaction.atomic():
            # Двойной клик: вторая отправка ждёт первую и видит уже привязанную
            # запись — иначе осталась бы вторая подтверждённая запись-сирота
            # (держит слот, клиенту ушло письмо).
            locked = Job.objects.select_for_update().select_related("customer").get(pk=job.pk)
            if locked.booking_id:
                return redirect("jobs:detail", pk=job.pk)
            booking, warnings = _book_for_job(
                locked, booking_services, resource, start, minutes, service, variant, post
            )
            locked.booking = booking
            locked.save(update_fields=["booking", "updated_at"])
    except booking_services.ManualBookingRefused as exc:
        for text in exc.warnings:
            messages.warning(request, text)
        messages.error(request, str(exc))
        return redirect("jobs:detail", pk=job.pk)
    for text in warnings:
        messages.warning(request, text)
    messages.success(request, _("Termin angelegt."))
    return redirect("jobs:detail", pk=job.pk)


def _book_for_job(job, booking_services, resource, start, minutes, service, variant, post):
    """Запись на клиента заявки: гости = места, заметка = номер и тема заявки."""
    customer = job.customer
    return booking_services.create_manual(
        resource,
        start=start,
        minutes=minutes,
        service=service,
        variant=variant,
        party_size=job.guest_count or 1,
        name=customer.name or job.title,
        email=customer.email or "",
        phone=customer.phone or "",
        note=(post.get("note") or "").strip() or f"{job.reference_code} · {job.title}",
        override_hours=bool(post.get("override_hours")),
        override_seats=bool(post.get("override_hours")),  # KA-12 GA-3
        customer=customer,
    )


def _link_booking(request, job, *, attach):
    from apps.booking.models import Booking

    if attach:
        job.booking = Booking.objects.filter(
            pk=request.POST.get("booking") or None, customer=job.customer
        ).first()
    else:
        job.booking = None
    job.save(update_fields=["booking", "updated_at"])
    messages.success(request, _("Saved."))
    return redirect("jobs:detail", pk=job.pk)


LOCK_MSG = gettext_lazy(
    "Positionen sind nach der Beauftragung gesperrt. Für Änderungen den Auftrag "
    "stornieren und ein neues Angebot erstellen."
)


def _save_locked(request, job):
    """KA-H10: после принятия форма сметы сохраняет только данные авто/сервиса."""
    if any(k.startswith(("line_text_", "line_price_")) for k in request.POST):
        messages.warning(request, LOCK_MSG)
    job.vehicle = request.POST.get("vehicle", job.vehicle).strip()[:120]
    fields = ["vehicle", "updated_at"]
    if "service_due_date" in request.POST:
        new_due = _kept_date(request, "service_due_date", job.service_due_date)
        if new_due != job.service_due_date:
            job.service_due_date = new_due
            job.service_reminder_sent_at = None
            fields += ["service_due_date", "service_reminder_sent_at"]
    job.save(update_fields=fields)
    return redirect("jobs:detail", pk=job.pk)


def _save_lines(request, job):
    from apps.catalog.models import Product, ProductVariant

    if job.lines_locked:
        return _save_locked(request, job)

    # Резолв привязок одним проходом (≤12 строк): str(pk) → инстанс (UUID-PK).
    products = {str(p.pk): p for p in Product.objects.filter(is_active=True)}
    variants = {
        str(v.pk): v
        for v in ProductVariant.objects.filter(is_active=True).select_related("product")
    }

    lines = []
    dropped = []  # строки с ценой, но без описания (см. ниже)
    for index in range(1, MAX_LINES + 1):
        product, variant = _resolve_part(
            request.POST.get(f"line_part_{index}", ""), products, variants
        )
        raw_part = request.POST.get(f"line_part_{index}", "")
        svc_text, svc_price, svc_vat = _service_snapshot(raw_part)
        if svc_text is None:  # VF-9b: комбо — тот же снимок имени/цены без FK
            svc_text, svc_price, svc_vat = _combo_snapshot(raw_part)
        text = request.POST.get(f"line_text_{index}", "").strip()
        # G11: расходник из каталога без текста → снимок названия товара/варианта.
        if product and not text:
            text = f"{product.name_text} · {variant.label}" if variant else product.name_text
        if svc_text and not text:  # QF-1: то же для услуги
            text = svc_text
        price_raw = str(request.POST.get(f"line_price_{index}", "")).strip()
        if not text:
            # Фидбэк владельца 2026-08-20 (п.9): строка без описания молча
            # отбрасывалась — введённые цена/количество «пропадали» без следа.
            # Придумать описание за владельца нельзя, но промолчать — нельзя тоже.
            if price_raw:
                dropped.append(index)
            continue
        # FB-33 27e: суммы — `money.parse_amount` («1.234,50» — тысячи); мусор и лишние знаки
        # — ошибка формы, смета не пишется (раньше «12,345» округлялось, мусор EK — молча None).
        cost_raw = str(request.POST.get(f"line_cost_{index}", "")).strip()
        try:
            # A7a: дробное кол-во (часы/единицы). Ограничиваем 0,01..9999.
            qty = parse_money(request.POST.get(f"line_qty_{index}", ""))
            if qty is None:  # пусто — 1 шт.; «0» — нижний кламп 0,01, как было (ревью 27-B)
                qty = Decimal("1")
            qty = min(max(qty, Decimal("0.01")), Decimal("9999")).quantize(Decimal("0.01"))
            # Цена пуста + выбран расходник/услуга → снимок цены из каталога.
            if product and not price_raw:
                unit_price = variant.price_value if variant else product.base_price
            elif svc_price is not None and not price_raw:
                unit_price = svc_price
            else:
                # строка «Rabatt −50» законна, как в счёте (ревью 27-B)
                unit_price = parse_amount(price_raw, allow_negative=True) or Decimal("0")
            # ERP-6: плановый EK/ставка строки. Пусто + выбран расходник → снимок EK
            # детали (философия снимков ERP-1: смета помнит EK на момент составления);
            # пусто без расходника → None (ставка неизвестна, в калькуляцию не входит).
            cost_rate = parse_amount(cost_raw, max_value=_MAX_COST_RATE)
        except ValueError:
            messages.error(request, FORM_ERROR)
            return redirect("jobs:detail", pk=job.pk)
        if cost_rate is None and product is not None:
            cost_rate = variant.cost_value if variant else product.cost_price
        # VAT-1: ставка позиции. Пусто → подтянется из товара (в set_lines) или
        # останется ставкой документа; у услуги/набора берём снимок из карточки.
        vat_raw_line = str(request.POST.get(f"line_vat_{index}", "")).strip()
        line_vat = vat.parse_rate_optional(vat_raw_line)
        if line_vat is None and svc_vat is not None:
            line_vat = svc_vat
        lines.append(
            {
                "text": text,
                "qty": qty,
                "unit_price": str(unit_price),
                "cost_rate": cost_rate,
                "product": product,
                "variant": variant,
                "vat_rate": line_vat,
            }
        )

    if dropped:
        messages.warning(
            request,
            _("Positionen ohne Beschreibung wurden nicht gespeichert (Zeile %(rows)s).")
            % {"rows": ", ".join(str(i) for i in dropped)},
        )

    # Баг, найденный на стенде 2026-08-26: в немецкой локали Decimal рендерится
    # в атрибут как «19,00», а сравнение шло со строкой «19.00» — совпадения не
    # было НИКОГДА, и выбор 7 % молча сбрасывался в 19 %. `vat.parse_rate`
    # нормализует запятую и отбивает чужие значения.
    vat_rate = vat.parse_rate(request.POST.get("vat_rate"), job.vat_rate or Decimal("19.00"))
    services.set_lines(job, lines, vat_rate=vat_rate, small_business=request.tenant.small_business)
    # CARD-1: срок действия переехал в блок «Dokumente» и приходит СВОЕЙ формой.
    # Без presence-guard сохранение сметы стирало бы его при каждом Save — ровно
    # класс дефекта W0 («форма настроек теряла поля, которых нет в шаблоне»).
    if "valid_until" in request.POST:
        job.valid_until = _kept_date(request, "valid_until", job.valid_until)
    job.vehicle = request.POST.get("vehicle", job.vehicle).strip()[:120]  # A9 Werkstatt
    # A9: следующий TÜV/Service. Смена даты «перезаряжает» напоминание (sent_at → null).
    # QF-2: поле есть в форме не у всех архетипов — БЕЗ presence-guard сохранение
    # сметы у кейтеринга стирало бы дату мастерской (класс W0).
    if "service_due_date" in request.POST:
        new_due = _kept_date(request, "service_due_date", job.service_due_date)
        if new_due != job.service_due_date:
            job.service_due_date = new_due
            job.service_reminder_sent_at = None
    # A7c: Anzahlung (€ → cents). Фидбэк 2026-08-28: поле переехало в карточку
    # «Zahlung» и приходит СВОЕЙ формой, поэтому здесь обязателен presence-guard —
    # без него каждое сохранение сметы обнуляло бы депозит (класс дефекта W0).
    # KA-12 E1.9: оплаченную Anzahlung меняет только сам владелец формой «Zahlung»
    # с явным отказом — сохранение состава её не трогает.
    if "deposit_eur" in request.POST and job.payment_state != "paid":
        job.deposit_cents = _kept_deposit(request, job)
    job.save(
        update_fields=[
            "valid_until",
            "deposit_cents",
            "vehicle",
            "service_due_date",
            "service_reminder_sent_at",
            "updated_at",
        ]
    )
    messages.success(request, _("Quote saved."))
    return redirect("jobs:detail", pk=job.pk)


def _transition(request, job, dst):
    from apps.core import refunds
    from apps.core import transactions as core_transactions

    try:
        refund = core_transactions.apply_action(
            "job", job, dst, actor=request.user, tenant=getattr(request, "tenant", None)
        )
    except IllegalTransition:
        messages.error(request, _("This step is not possible in the current status."))
        return redirect("jobs:detail", pk=job.pk)
    except refunds.RefundNotAllowed:
        messages.error(request, str(refunds.NOT_ALLOWED_MSG))
        return redirect("jobs:detail", pk=job.pk)
    # KA-H4: отмена/отказ после оплаченного депозита возвращает его.
    refunds.flash(request, refund, "job")
    now = timezone.now()
    if dst == "quoted" and job.quoted_at is None:
        job.quoted_at = now
        job.save(update_fields=["quoted_at", "updated_at"])
    elif dst == "accepted" and job.accepted_at is None:
        job.accepted_at = now
        job.save(update_fields=["accepted_at", "updated_at"])
    messages.success(request, _("Status updated."))
    return redirect("jobs:detail", pk=job.pk)


def _make_invoice(request, job):
    if job.status != Job.STATUS_DONE:
        messages.error(request, _("Finish the job before invoicing."))
        return redirect("jobs:detail", pk=job.pk)
    from django.db import transaction

    with transaction.atomic():
        # KA-H5: счёт и переход — одной транзакцией (раньше при ошибке перехода
        # оставался висящий черновик).
        invoice = services.quote_to_invoice(job, small_business=request.tenant.small_business)
        JobSM().apply(job, Job.STATUS_INVOICED, actor=request.user)
    messages.success(request, _("Invoice draft created from the quote."))
    # KA-H5: без модуля «Finanzen» экран счёта закрыт (404) — остаёмся на заявке,
    # счёт доступен PDF-ссылкой с карточки.
    if request.tenant.is_module_active("finance"):
        return redirect(f"{reverse('finance:invoice-detail', args=[invoice.pk])}")
    return redirect("jobs:detail", pk=job.pk)


@login_required
def job_invoice_pdf(request, pk):
    """KA-H5: PDF счёта заявки без модуля «Finanzen» (экран счёта закрыт модулем)."""
    from django.http import Http404

    from apps.finance import views as finance_views

    job = get_object_or_404(Job, pk=pk)
    if not job.invoice_id:
        raise Http404
    return finance_views.invoice_pdf(request, pk=job.invoice_id)


@login_required
@require_POST
def job_delete(request, pk):
    """Удалить заявку (только пока new/declined/cancelled — без сметы в работе)."""
    job = get_object_or_404(Job, pk=pk)
    if job.status in (Job.STATUS_NEW, Job.STATUS_DECLINED, Job.STATUS_CANCELLED):
        job.delete()
        messages.success(request, _("Request deleted."))
        # X2c: списка заявок больше нет — возвращаем на вкладку продаж (лёгкий пакет —
        # на Start: страницы продаж в нём нет, T-8.32b).
        from apps.core import packages

        if not packages.view_allowed(request.tenant, "verkaeufe"):
            return redirect("dashboard")
        return redirect(reverse("verkaeufe") + "?tab=job")
    messages.error(request, _("This request can no longer be deleted."))
    return redirect("jobs:detail", pk=job.pk)


@login_required
def job_protocol_pdf(request, pk, kind):
    """KA-12 A-5: PDF «Abnahmeprotokoll» / «Annahmeprotokoll» (язык заявки)."""
    from django.utils import translation

    from apps.core.documents import document_language

    from .pdf import build_protocol_pdf

    job = get_object_or_404(Job.objects.select_related("customer"), pk=pk)
    protocol = get_object_or_404(JobProtocol, job=job, kind=kind)
    with translation.override(document_language(request, explicit=job.language)):
        pdf = build_protocol_pdf(job, protocol, request.tenant)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = (
        f'inline; filename="protokoll_{kind}_{job.reference_code}.pdf"'
    )
    return response


@login_required
def job_pdf(request, pk):
    from django.utils import translation

    from apps.core.documents import document_language

    job = get_object_or_404(Job.objects.select_related("customer"), pk=pk)
    # I18N-7b/2: язык сметы задан на заявке (`?lang=` — разовый предпросмотр).
    with translation.override(document_language(request, explicit=job.language)):
        pdf = build_quote_pdf(job, request.tenant)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="angebot_{job.reference_code}.pdf"'
    return response
