"""Публичная заявка + Angebot на витрине (G6 / F3).

`/anfrage/` — форма заявки (honeypot + rate-limit) → Job(new) + письмо владельцу.
`/angebot/<token>/` — публичная страница сметы: клиент принимает/отклоняет (без
аккаунта), что двигает FSM и уведомляет владельца. Гейтинг модуля → 404.
"""

import logging
import re
import secrets
import time
import zlib
from decimal import Decimal

import stripe
from django import forms
from django.conf import settings
from django.contrib import messages
from django.core import signing, validators
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import connection
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.billing import connect
from apps.catalog.images import MAX_REQUEST_BYTES, MAX_UPLOAD_BYTES, photo_note
from apps.core import ratelimit

from . import payments, progress, services, withdrawal
from .models import Job, JobPhoto
from .notifications import enqueue_job_email, send_received
from .state_machine import JobSM
from .totals import quote_totals

logger = logging.getLogger(__name__)

RL_LIMIT = 5
RL_WINDOW = 600

#: FB-34.80.2: «заявка принята» — на том же адресе /anfrage/ по подписанной короткой куке: в
#: адресе личного нет, нового анонимного адреса нет. Чистый /anfrage/ — всегда форма.
DANKE_COOKIE = "sa_anfrage"
DANKE_COOKIE_AGE = 900  # сек
DANKE_SALT = "fb34.s80.danke"


def _layout(request) -> str:
    """Устройство страниц сайта — в том числе в предпросмотре дизайна."""
    from apps.tenants import sitetemplates

    config = getattr(request.tenant, "site_config", None) or {}
    return sitetemplates.layout_of(sitetemplates.layout_config(request, config))


def _werk_page(request) -> bool:
    """Сайт на дизайне ремесла (устройство `werk_*`): страницы заявки — в его виде."""
    from apps.tenants import sitetemplates

    return _layout(request).startswith(sitetemplates.WERK_PREFIX)


def _no_store(response):
    """Личная страница: ни браузер, ни прокси её не хранят."""
    response["Cache-Control"] = "private, no-store"
    return response


def _to_danke(request, job, *, mailed: bool):
    payload = {"schema": request.tenant.schema_name, "job": str(job.public_token), "mail": mailed}
    response = redirect(f"{reverse('storefront-anfrage')}?danke=1")
    response.set_cookie(
        DANKE_COOKIE,
        signing.dumps(payload, salt=DANKE_SALT),
        max_age=DANKE_COOKIE_AGE,
        path=reverse("storefront-anfrage"),
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )
    return response


def _danke_page(request):
    """Страница «заявка принята» или None (нет своей свежей куки — покажем форму). Данные — из
    самой заявки: карточка клиента могла найтись по чужому e-mail."""
    raw = request.COOKIES.get(DANKE_COOKIE, "")
    if not raw or "danke" not in request.GET or not _werk_page(request):
        return None
    try:
        payload = signing.loads(raw, salt=DANKE_SALT, max_age=DANKE_COOKIE_AGE)
    except signing.BadSignature as exc:
        logger.debug("anfrage: thanks cookie dropped (%s)", type(exc).__name__)
        return None
    if payload.get("schema") != request.tenant.schema_name:
        return None
    job = Job.objects.filter(public_token=payload.get("job")).first()
    if job is None:
        return None
    from apps.core import form_answers

    return _no_store(
        render(
            request,
            "storefront/werk/danke.html",
            {
                "archetype_cover": None,  # баннер раздела — только над формой
                "job": job,
                "answers": form_answers.rows(job.custom_answers, inside=False),
                "photos": job.photos.filter(kind=JobPhoto.KIND_CUSTOMER),
                "mailed": bool(payload.get("mail")),
            },
        )
    )


def _require_jobs_active(request):
    tenant = getattr(request, "tenant", None)
    if tenant is None or not tenant.is_module_active("jobs"):
        raise Http404


def _anfrage_config(tenant) -> dict:
    """AF-1: конфиг событийных полей формы (site_config["anfrage"], presence-minimal)."""
    from apps.tenants import siteconfig

    return siteconfig.normalize(tenant.site_config).get("anfrage") or {}


def _parse_event_fields(post, cfg) -> dict:
    """AF-1: разбор событийных полей POST — fail-soft (битое поле не роняет заявку),
    тип мероприятия — ТОЛЬКО из настроенного владельцем списка (fail-closed).
    Поля вне конфига игнорируются целиком (форма их не показывала)."""
    from datetime import date

    fields = cfg.get("fields") or []
    out = {"event_date": None, "guest_count": None, "event_type": ""}
    if "date" in fields:
        raw = (post.get("event_date") or "").strip()
        try:
            out["event_date"] = date.fromisoformat(raw) if raw else None
        except ValueError:
            pass
    if "guests" in fields:
        try:
            n = int((post.get("guest_count") or "").strip())
        except ValueError:
            n = 0
        if 1 <= n <= 100000:
            out["guest_count"] = n
    if "event_type" in fields:
        val = (post.get("event_type") or "").strip()
        if val in (cfg.get("event_types") or []):
            out["event_type"] = val
    return out


#: поле формы (FB-33 M2i) → ключ прежнего `anfrage.fields` (разбор AF-1 общий с кабинетом)
_EVENT_KEYS = (("event_date", "date"), ("guest_count", "guests"), ("event_type", "event_type"))


def _public_event_fields(post, shown, site) -> dict:
    """FB-33 M2i: событийные поля публичной формы — по режимам «Поля форм» (без настроек —
    прежний `anfrage.fields`); разбор и правила — прежние (`_parse_event_fields`)."""
    cfg = {
        "fields": [legacy for key, legacy in _EVENT_KEYS if shown[key].on],
        "event_types": (site.get("anfrage") or {}).get("event_types") or [],
    }
    return _parse_event_fields(post, cfg)


def _parse_fulfillment(post, tenant) -> str:
    """SH-24: «привезти или заберу сам» в заявке. Fail-closed: у бизнеса без
    доставки поле игнорируется целиком (форма его не показывала)."""
    if not getattr(tenant, "delivery_enabled", False):
        return ""
    val = (post.get("fulfillment") or "").strip()
    return val if val in ("pickup", "delivery") else ""


#: FB-34.80.1: поля формы по порядку показа (фокус — на первом с ошибкой); свои вопросы стоят
#: между адресом и именем
_BEFORE_QUESTIONS = (
    "title",
    "description",
    "event_date",
    "guest_count",
    "event_type",
    "site_address",
)
_VEHICLE = ("site_plz", "vehicle", "vehicle_plate", "vehicle_hsn", "vehicle_tsn")
_AFTER_QUESTIONS = ("name", "email", "phone", "photos")
#: потолок одного возвращаемого значения (отказ отдаёт присланное обратно в HTML)
_BACK_MAX = {"description": 50_000}
_BACK_MAX_OTHER = 5_000


def _form_back(request, site, post, gaps=(), wrong=None) -> dict:
    """Введённое для формы после отказа (`form_back` шаблона): значения, тексты ошибок по полям,
    поле фокуса. `wrong` — {поле: текст} для непустого, но негодного.
    Ничего не хранится: страница — ответ на сам POST."""
    from apps.core import form_answers, form_spec

    questions = form_spec.questions(site, "anfrage")
    keys = [*_BEFORE_QUESTIONS, *_VEHICLE, *(q["id"] for q in questions), *_AFTER_QUESTIONS]
    values = {
        k: (post.get(k) or "")[: _BACK_MAX.get(k, _BACK_MAX_OTHER)] for k in (*keys, "fulfillment")
    }
    errors = dict(wrong or {})
    # выбор, которого больше нет в списке, показать нельзя — называем его словами (D1 хранит
    # такой ответ с пометкой, но только когда заявка уходит)
    for q in questions:
        raw = (post.get(q["id"]) or "").strip()
        if q["type"] == "choice" and raw and raw not in q["options"]:
            errors[q["id"]] = _wrong_value(raw)
    # дату и вид вне списка поле тоже не покажет: без слов они пропали бы при второй отправке
    for key, raw in _unread_events(post, form_spec.view(site, "anfrage"), site).items():
        errors.setdefault(key, _wrong_value(raw))
    for key in gaps:
        text = _("Please fill in: %(fields)s.") % {"fields": _gap_labels(site, [key])}
        for field in ("email", "phone") if key == form_spec.CONTACT_MISSING else (key,):
            errors.setdefault(field, text)
    gone = [k for k in form_answers.dropped(questions, post) if k not in values]
    return {
        "values": values,
        "errors": errors,
        # ответы на вопросы, удалённые владельцем: едут дальше скрытыми полями
        "gone": [(k, post.get(k, "")[:_BACK_MAX_OTHER]) for k in gone[: form_answers.STALE_MAX]],
        "focus": next((k for k in keys if k in errors), ""),
        # файлы браузер не возвращает — просим выбрать заново
        "photos_again": bool(request.FILES.getlist("photos")),
        "max_photos": services.MAX_PHOTOS,
        "max_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
        "max_sum_mb": MAX_REQUEST_BYTES // (1024 * 1024),
    }


def _wrong_value(raw) -> str:
    return _("„%(value)s“ können wir hier nicht übernehmen. Bitte geben Sie es noch einmal an.") % {
        "value": raw[:80]
    }


def _wrong_input(request, site, shown, questions, post) -> dict:
    """{поле: текст ошибки} — длиннее, чем хранит заявка, или непустое, но не читается (дата,
    число своего вопроса). Только показанные поля: о скрытом человек ничего не исправит."""
    from apps.core import form_answers

    asked = ["title", "name"]
    asked += [k for k in ("email", "phone", "description", "site_address") if shown[k].on]
    if request.tenant.has_service_area:
        asked.append("site_plz")
    if site.get("jobs_vehicle"):
        asked += ["vehicle", "vehicle_plate", "vehicle_hsn", "vehicle_tsn"]
    elif request.tenant.business_type == "werkstatt":
        asked.append("vehicle")
    wrong = services.too_long(post, asked)
    email = (post.get("email") or "").strip()
    if email and shown["email"].on and "email" not in wrong:
        try:
            validate_email(email)  # на этот адрес уходят письма: список и «Имя <…>» — не адрес
        except ValidationError:
            wrong["email"] = _wrong_value(email[:100])
    for q in questions:
        raw = post.get(q["id"]) or ""
        limit = form_answers.too_long(q, raw)
        if limit:
            wrong[q["id"]] = services.too_long_text(len(raw.strip()), limit)
        elif q["type"] in ("number", "date") and raw.strip():
            if not form_answers.collect([q], post):
                wrong[q["id"]] = _wrong_value(raw.strip())
    for key, raw in _unread_events(post, shown, site).items():
        if shown[key].req:  # необязательное негодное заявку не отклоняет (AF-1)
            wrong[key] = _wrong_value(raw)
    return wrong


def _unread_events(post, shown, site) -> dict[str, str]:
    """{событийное поле: присланное} — заполнено, но не читается или вида уже нет в списке."""
    found = _public_event_fields(post, shown, site)
    sent = {key: (post.get(key) or "").strip() for key, _legacy in _EVENT_KEYS}
    return {k: raw for k, raw in sent.items() if raw and shown[k].on and not found[k]}


def _spare_answers(post, shown, site) -> dict:
    """Присланное, которому нет столбца, — словами клиента в ответы заявки (FB-34.80.1):
    нечитаемая дата, число гостей, вид вне списка (AF-1: заявку они не отклоняют) и поле, которое
    владелец выключил, пока форма была открыта (`inside` — видит только бизнес)."""
    out = {
        key: {"label": shown[key].label, "value": raw[:100], "type": "text"}
        for key, raw in _unread_events(post, shown, site).items()
    }
    for key in ("email", "phone", "description", "site_address", "event_date", "guest_count"):
        raw = (post.get(key) or "").strip()[: services.INPUT_LIMITS.get(key, 100)]
        if raw and not shown[key].on:
            out[key] = {
                "label": str(shown[key].label),
                "value": raw,
                "type": "text",
                "inside": True,
            }
    return out


def _field_labels(site, keys) -> str:
    """Подписи любых полей формы, в том числе места и машины."""
    own = {
        "site_plz": _("Postal code"),
        "vehicle": _("Vehicle / licence plate (optional)"),
        "vehicle_plate": _("Licence plate"),
        "vehicle_hsn": "HSN",
        "vehicle_tsn": "TSN",
    }
    rest = _gap_labels(site, [k for k in keys if k not in own])
    return ", ".join([*([rest] if rest else []), *(own[k] for k in keys if k in own)])


def _gap_labels(site, gaps) -> str:
    """Подписи незаполненных полей, включая тему и имя (их `form_spec` не перечисляет)."""
    from apps.core import form_spec

    own = {"title": _("What do you need?"), "name": _("Name")}
    names = [own[k] for k in gaps if k in own]
    rest = form_spec.missing_labels(site, "anfrage", [k for k in gaps if k not in own])
    return ", ".join([*names, *([rest] if rest else [])])


def _anfrage_page(request, site, *, back=None, status=200):
    """Страница заявки: чистая (GET) или с возвращённым введённым (отказ POST)."""
    from apps.core import attribution

    jobs_vehicle = site.get("jobs_vehicle", False)
    autorepair_ld = ""
    if jobs_vehicle:
        from apps.core.seo import localbusiness_ld

        autorepair_ld = localbusiness_ld(
            request.tenant,
            url=request.build_absolute_uri(reverse("storefront-anfrage")),
            schema_type="AutoRepair",
        )
    response = render(
        request,
        # FB-34.80.3: «Foto genügt» — та же заявка вопросами
        "storefront/werk_foto/anfrage.html"
        if _layout(request) == "werk_foto"
        else "storefront/anfrage.html",
        {
            # R6: префилл темы из ?betreff (групповой/корп-запрос со страницы ретрита).
            "betreff": back["values"]["title"]
            if back
            else (request.GET.get("betreff") or "")[:200],
            # В5 V5-5: канал каталога города (ссылка/Referer) → скрытые поля заявки
            "attr": attribution.context(request),
            # DF-2: состав запроса (конфигуратор набора) — в описание, не в тему.
            "details": back["values"]["description"]
            if back
            else (request.GET.get("details") or "")[:2000],
            "form_back": back,  # FB-34.80.1: введённое и ошибки после отказа
            "anfrage_cfg": site.get("anfrage") or {},  # AF-1: событийные поля
            # SH-24: выбор «привезти / заберу сам» — только у бизнеса с доставкой.
            "delivery_enabled": getattr(request.tenant, "delivery_enabled", False),
            "jobs_vehicle": jobs_vehicle,  # A9: структурные поля авто
            "autorepair_ld": autorepair_ld,  # A9: schema.org AutoRepair (SEO)
            # A7: зона обслуживания — баннер + поле PLZ (показываем, если задана).
            "has_service_area": request.tenant.has_service_area,
            "service_area_note": request.tenant.service_area_note_localized(),
            "service_area_plz_list": request.tenant.service_area_plz_list,
        },
        status=status,
    )
    if back:
        _no_store(response)
    return response


def anfrage(request):
    _require_jobs_active(request)
    from apps.core import form_answers, form_spec
    from apps.tenants import siteconfig

    site = siteconfig.normalize(request.tenant.site_config)
    if request.method == "POST":
        if request.POST.get("website"):  # honeypot
            # автозаполнение браузера тоже попадает сюда — след без значений
            logger.info("anfrage: honeypot (schema %s)", connection.schema_name)
            return redirect("storefront-anfrage")
        post = services.clean_post(request.POST)
        if ratelimit.hit(
            "anfrage", ratelimit.client_net(request), limit=RL_LIMIT, window=RL_WINDOW
        ):
            messages.error(
                request, _("Zu viele Anfragen. Bitte versuchen Sie es später noch einmal.")
            )
            return _anfrage_page(request, site, back=_form_back(request, site, post), status=429)
        title = post.get("title", "").strip()
        name = post.get("name", "").strip()
        # FB-33 M2i: обязательные поля владельца — проверка сервера (полоса и модалка постят
        # сюда же); выключенные поля отбрасываются, даже если их прислали в обход формы
        shown = form_spec.view(site, "anfrage")
        questions = form_spec.questions(site, "anfrage")
        gaps = [k for k, value in (("title", title), ("name", name)) if not value]
        gaps += form_spec.missing(site, "anfrage", post, request.FILES)
        wrong = _wrong_input(request, site, shown, questions, post)
        gaps = [k for k in gaps if k not in wrong]  # негодное называем негодным, а не пустым
        if gaps or wrong:
            # FB-34.80.1: отказ — та же страница с введённым, а не переход на чистую форму
            if wrong:
                messages.error(
                    request,
                    _("Bitte prüfen Sie: %(fields)s.") % {"fields": _field_labels(site, wrong)},
                )
            if not gaps:
                pass
            elif not (title and name):
                messages.error(request, _("Please tell us your name and what you need."))
            else:
                messages.error(
                    request,
                    _("Please fill in: %(fields)s.") % {"fields": _gap_labels(site, gaps)},
                )
            return _anfrage_page(
                request, site, back=_form_back(request, site, post, gaps, wrong), status=422
            )
        # Фото проверяем ДО записи: обязательное и непринятое — отказ, а не заявка без фото
        sent = request.FILES.getlist("photos")
        if shown["photos"].on:
            photos, lost = services.prepare_photos(sent)
        else:  # владелец выключил фото, пока форма была открыта: не берём, но и не молчим
            photos = []
            off = _("Fotos nimmt dieses Formular gerade nicht an.")
            lost = [(f.name or "", off) for f in sent]
        if shown["photos"].req and not photos:
            note = photo_note(len(sent), lost)
            messages.error(request, f"{note} {_('Ihre Anfrage ist noch nicht gesendet.')}")
            back = _form_back(request, site, post, wrong={"photos": note})
            return _anfrage_page(request, site, back=back, status=422)

        def field(key):
            return post.get(key, "").strip() if shown[key].on else ""

        site_plz = post.get("site_plz", "").strip()
        from apps.aggregator import conversions
        from apps.core import attribution

        werk = _werk_page(request)  # до записи: сбой после неё дал бы повтор и дубль
        found = attribution.resolve(request)
        events = _public_event_fields(post, shown, site)
        job = services.create_job(
            title=title,
            name=name,
            email=field("email"),
            phone=field("phone"),
            description=field("description"),
            site_address=field("site_address"),
            site_plz=site_plz,  # A7: PLZ объекта (Einzugsgebiet)
            source_channel=found.channel[:50],  # В5 V5-5
            vehicle=post.get("vehicle", "").strip(),
            # A9: структурные данные авто (только если включён режим Kfz-Werkstatt).
            vehicle_plate=post.get("vehicle_plate", "").strip(),
            vehicle_hsn=post.get("vehicle_hsn", "").strip(),
            vehicle_tsn=post.get("vehicle_tsn", "").strip(),
            # AF-1: событийные поля (Wunschdatum/Personen/Art) — только из конфига.
            **events,
            # SH-24: «привезти» или «заберу сам» — только у бизнеса с доставкой.
            fulfillment=_parse_fulfillment(post, request.tenant),
            # FB-33 M2i-2: ответы на свои вопросы — снимок с подписью на момент ответа;
            # D1: ответ на удалённый вопрос и выбор вне вариантов — с пометкой `stale`
            custom_answers={
                **_spare_answers(post, shown, site),
                **form_answers.answers_for_deal(
                    questions, post, kind="job", next_id=form_spec.next_id(site, "anfrage")
                ),
            },
        )
        lost += services.save_photos(job, photos)  # A7b
        conversions.count(request, "deal", "job", job, attribution=found)  # В5 V5-5: заявка
        try:
            enqueue_job_email(job, "new")  # владельцу — новый лид
        except Exception:  # noqa: BLE001 — заявка уже записана: 500 дал бы повтор и дубль
            logger.exception("anfrage: owner notify failed for job %s", job.pk)
        try:
            mailed = send_received(job)  # FB-34.80.41: клиенту — со ссылкой на ход работы
        except Exception:  # noqa: BLE001 — то же: заявка важнее письма
            logger.exception("anfrage: customer notify failed for job %s", job.pk)
            mailed = False
        # A7: мягкий чек зоны — заявку принимаем всегда, но если PLZ вне списка зоны,
        # сообщаем клиенту (управление ожиданиями), не блокируя.
        if site_plz and not request.tenant.serves_plz(site_plz):
            messages.info(
                request,
                _(
                    "Your postal code is outside our usual service area — "
                    "we'll still review your request and get back to you."
                ),
            )
        if not werk:
            messages.success(
                request, _("Thank you! Your request has arrived — we'll get back to you soon.")
            )
        if lost:  # FB-34.80.1: непринятое фото не пропадает молча
            messages.info(
                request,
                photo_note(len(sent), lost)
                + " "
                + _("Die fehlenden Fotos können Sie uns nachreichen, wenn wir uns melden."),
            )
        return _to_danke(request, job, mailed=mailed) if werk else redirect("storefront-anfrage")
    page = _danke_page(request)
    if page is not None:
        return page
    if "danke" in request.GET and _werk_page(request):  # кука не дошла или вышел её срок
        messages.info(
            request,
            _(
                "Haben Sie gerade eine Anfrage gesendet? Dann ist sie angekommen. "
                "Hier können Sie eine neue stellen."
            ),
        )
    page = _anfrage_page(request, site)
    if DANKE_COOKIE in request.COOKIES and "danke" not in request.GET:
        # новая заявка — прошлую с этого устройства больше не показываем (общий компьютер)
        page.delete_cookie(DANKE_COOKIE, path=reverse("storefront-anfrage"))
    return page


# --- A7 / FB-33 21c1: Rückruf-Anfrage (обратный звонок) ------------------------------
#: потолки ввода = max_length модели клиента (длиннее — ошибка формы, а не DataError)
_CUSTOMER = Job._meta.get_field("customer").related_model  # без импорта crm (взаимная связь)
RUECKRUF_NAME_MAX = _CUSTOMER._meta.get_field("name").max_length
RUECKRUF_PHONE_MAX = _CUSTOMER._meta.get_field("phone").max_length
RUECKRUF_TIME_MAX = 100
RUECKRUF_LIMITS = {
    "name": RUECKRUF_NAME_MAX,
    "phone": RUECKRUF_PHONE_MAX,
    "best_time": RUECKRUF_TIME_MAX,
}
#: кука возврата: итог отправки едет на страницу с блоком без записи в сессию анонима
RUECKRUF_COOKIE = "sa_rueckruf"
RUECKRUF_COOKIE_AGE = 120  # сек
RUECKRUF_SALT = "fb33.s21c1.rueckruf"
RUECKRUF_NEXT_MAX = 200
#: свой чистый путь: без хоста, схемы, `\`, query, якоря, пробелов и управляющих знаков
_RUECKRUF_NEXT_RE = re.compile(r"/(?!/)[\w\-./~]*")
_RUECKRUF_BID_RE = re.compile(r"[A-Za-z0-9_-]{1,40}")
_RUECKRUF_ANCHOR = "rueckruf"
_RUECKRUF_CODES = ("ok", "limited", "invalid", "failed")
#: FB-33 21c2 (ответ владельца 25): то же имя и телефон на том же бизнесе в этом окне —
#: один лид (двойной клик, повтор формы кнопкой «назад»); второй POST получает тот же «Danke»
RUECKRUF_REPEAT_WINDOW = 30  # сек
#: 21c2 (ревью): отметка повтора в два состояния — первый запрос ещё пишет лид / лид записан
_RUECKRUF_PENDING, _RUECKRUF_DONE = "pending", "done"
#: сколько повтор ждёт итога первого запроса, пока тот пишет лид (опрос кэша)
RUECKRUF_PENDING_WAIT = 2.0  # сек
_RUECKRUF_POLL = 0.1  # сек


class RueckrufForm(forms.Form):
    """Ввод «Rückruf»: потолки длины и NUL проверяет форма. E-mail нет: поля в партиале
    нет, а принятый из подделанного POST привязал бы лид к чужому клиенту CRM."""

    name = forms.CharField(
        max_length=RUECKRUF_NAME_MAX,
        error_messages={"required": gettext_lazy("Please leave your name and phone number.")},
    )
    phone = forms.CharField(
        max_length=RUECKRUF_PHONE_MAX,
        error_messages={"required": gettext_lazy("Bitte geben Sie Ihre Telefonnummer an.")},
    )
    best_time = forms.CharField(required=False, max_length=RUECKRUF_TIME_MAX)


def _rueckruf_bid(raw) -> str:
    """id блока из ввода или шаблона; всё, что не id, — пусто (блок страницы «Anfrage»).
    Строка «Anfrage» по умолчанию (`siteconfig.RUECKRUF_DEFAULT_ID`, 21c2) — тоже пусто:
    её якорь `#rueckruf` и id полей остаются прежними (на него ведут плитка главной и GET)."""
    from apps.tenants import siteconfig

    raw = raw if isinstance(raw, str) else ""
    if raw == siteconfig.RUECKRUF_DEFAULT_ID:
        return ""
    return raw if _RUECKRUF_BID_RE.fullmatch(raw) else ""


def _rueckruf_anchor(bid: str) -> str:
    return f"{_RUECKRUF_ANCHOR}-{bid}" if bid else _RUECKRUF_ANCHOR


def _rueckruf_target(tenant) -> tuple[str, str | None]:
    """Куда вести без своей страницы: «Anfrage» и id блока первой видимой строки «Rückruf»
    (`siteconfig.rueckruf_visible_row`); видимой строки нет — id `None`: без якоря."""
    from apps.tenants import siteconfig

    config = siteconfig.normalize(getattr(tenant, "site_config", None) or {})
    row = siteconfig.rueckruf_visible_row(config)
    path = reverse("storefront-anfrage")
    if row is None:
        return path, None
    return path, _rueckruf_bid(row.get("id"))


def _rueckruf_next(request) -> str | None:
    """Куда вернуть после отправки: путь страницы с блоком; не наш путь — None
    (вызывающий уходит на «Anfrage» и сбрасывает id блока)."""
    nxt = request.POST.get("next") or ""
    if len(nxt) > RUECKRUF_NEXT_MAX or not _RUECKRUF_NEXT_RE.fullmatch(nxt):
        return None
    if not url_has_allowed_host_and_scheme(
        nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return None
    return nxt


def _rueckruf_values(post) -> dict:
    """Введённое для возврата в форму — только поля формы, каждое в пределах потолка."""
    out = {}
    for field, limit in RUECKRUF_LIMITS.items():
        value = (post.get(field) or "").replace("\x00", "").strip()[:limit]
        if value:
            out[field] = value
    return out


def _rueckruf_field_label(field: str) -> str:
    return str(
        {"name": _("Name"), "phone": _("Phone"), "best_time": _("Best time (optional)")}[field]
    )


def _rueckruf_flash_message(request, code: str, errors=None) -> None:
    """Итог без блока на странице (нет видимой строки «Rückruf»): сообщение витрины —
    «Anfrage» их показывает. Тексты — существующие строки блока."""
    if code == "ok":
        messages.success(request, _("Thank you! We'll call you back shortly."))
    elif code == "limited":
        messages.error(request, _("Zu viele Anfragen. Bitte versuchen Sie es später noch einmal."))
    elif code == "invalid" and errors:
        for field, (kind, shown) in errors.items():
            text = _rueckruf_error_text(field, kind, shown)
            messages.error(request, f"{_rueckruf_field_label(field)}: {text}")
    else:
        messages.error(request, _("Something went wrong. Please try again."))


def _rueckruf_back(request, back: str, bid: str | None, code: str, *, values=None, errors=None):
    """Редирект на страницу с блоком + подписанная кука с итогом (код, поля, коды ошибок).
    `bid=None` — блока на странице нет: итог — сообщением витрины (кука его не покажет
    никто), без якоря; в лог — только бизнес и исход."""
    if bid is None:
        logger.info(
            "rueckruf: итог %s без видимой строки (бизнес %s)", code, request.tenant.schema_name
        )
        _rueckruf_flash_message(request, code, errors)
        return redirect(back)
    payload = {"bid": bid, "nonce": secrets.token_urlsafe(12), "code": code}
    if values:
        payload["values"] = values
    if errors:
        payload["errors"] = errors
    response = redirect(f"{back}#{_rueckruf_anchor(bid)}")
    response.set_cookie(
        RUECKRUF_COOKIE,
        signing.dumps(payload, salt=RUECKRUF_SALT, compress=True),
        max_age=RUECKRUF_COOKIE_AGE,
        path="/",
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )
    return response


def _rueckruf_error_text(field: str, code: str, shown: int) -> str:
    """Текст ошибки по коду из куки — на языке страницы, которая его показывает."""
    if code == "max_length":
        params = {"limit_value": RUECKRUF_LIMITS[field], "show_value": shown}
        return str(validators.MaxLengthValidator.message % params)
    if code == "null_characters_not_allowed":
        return str(validators.ProhibitNullCharactersValidator.message)
    required = RueckrufForm.base_fields[field].error_messages["required"]
    return str(required)


def _rueckruf_flash(request, bid: str) -> dict | None:
    """Прочитать куку возврата своего блока — один раз. Битая, просроченная, чужая
    подпись или чужой блок — молча ничего."""
    raw = request.COOKIES.get(RUECKRUF_COOKIE)
    if not raw:
        return None
    try:
        payload = signing.loads(raw, salt=RUECKRUF_SALT, max_age=RUECKRUF_COOKIE_AGE)
    except (signing.BadSignature, ValueError, TypeError, zlib.error) as exc:
        # не наша кука: подпись и срок (BadSignature), base64/JSON/кодировка (ValueError), сжатие
        logger.debug("rueckruf: кука возврата отброшена (%s)", type(exc).__name__)
        return None
    if not isinstance(payload, dict) or payload.get("bid") != bid:
        return None
    nonce = payload.get("nonce")
    if not isinstance(nonce, str) or not nonce or payload.get("code") not in _RUECKRUF_CODES:
        return None
    # Одноразовость: у тега шаблона нет ответа, чтобы снять куку, — отметка в кэше на срок
    # жизни куки. Пишется только по действительной куке своего блока.
    try:
        fresh = cache.add(f"rueckruf-used:{nonce}", 1, RUECKRUF_COOKIE_AGE)
    except Exception:  # noqa: BLE001 — кэш недоступен: покажем ещё раз, но не уроним страницу
        logger.warning("rueckruf: отметка одноразовой куки не записана", exc_info=True)
        fresh = True
    return payload if fresh else None


def _rueckruf_repeat_key(tenant, name: str, phone: str, best_time: str = "") -> str:
    """Ключ отметки повтора: бизнес + имя, телефон и «удобное время» без регистра, пробелов и
    знаков набора. Повтор = та же форма (ответ 25): поправленное время — другая отправка.
    В ключе — HMAC на секрете сайта, а не сами имя, телефон и время."""
    who = " ".join(name.casefold().split())
    number = re.sub(r"\D", "", phone) or " ".join(phone.casefold().split())
    when = " ".join(best_time.casefold().split())
    digest = salted_hmac(RUECKRUF_SALT, f"{who}\x00{number}\x00{when}").hexdigest()[:40]
    return f"rueckruf-repeat:{tenant.schema_name}:{digest}"


def _rueckruf_is_first(key: str) -> bool:
    """Поставить отметку повтора «пишется»; False — такая отправка уже идёт или была в окне.
    Кэш недоступен — считаем первой: лид важнее защиты от двойного клика."""
    try:
        return bool(cache.add(key, _RUECKRUF_PENDING, RUECKRUF_REPEAT_WINDOW))
    except Exception:  # noqa: BLE001 — сбой кэша не должен терять лид
        logger.warning("rueckruf: отметка повтора не записана", exc_info=True)
        return True


def _rueckruf_done(key: str) -> None:
    """Лид записан: повтор в окне получает «Danke» без второго лида."""
    try:
        cache.set(key, _RUECKRUF_DONE, RUECKRUF_REPEAT_WINDOW)
    except Exception:  # noqa: BLE001 — лид уже записан; повтор подождёт и покажет ошибку
        logger.warning("rueckruf: отметка «записан» не поставлена", exc_info=True)


def _rueckruf_repeat_done(key: str) -> bool:
    """Повтор той же отправки: дождаться итога первого запроса (не дольше
    `RUECKRUF_PENDING_WAIT`). True — лид записан («Danke»); False — первый упал (отметка снята)
    или итога нет: честная ошибка с введённым, а не «Danke» за потерянный лид."""
    deadline = time.monotonic() + RUECKRUF_PENDING_WAIT
    while True:
        try:
            mark = cache.get(key)
        except Exception:  # noqa: BLE001 — итог неизвестен: не обещать «Danke»
            logger.warning("rueckruf: отметка повтора не прочитана", exc_info=True)
            return False
        if mark is None:
            return False
        if mark != _RUECKRUF_PENDING:  # «done» (и прежняя отметка `1` до выката 21c2)
            return True
        if time.monotonic() >= deadline:
            logger.warning("rueckruf: первый запрос не завершил запись лида за ожидание")
            return False
        time.sleep(_RUECKRUF_POLL)


def _rueckruf_forget(key: str) -> None:
    """Снять отметку повтора: лид не записан — повторная отправка должна его создать."""
    try:
        cache.delete(key)
    except Exception:  # noqa: BLE001 — исходная ошибка записи лида важнее
        logger.warning("rueckruf: отметка повтора не снята", exc_info=True)


def rueckruf_state(request, block_id="", *, flash=True) -> dict:
    """Модель блока «Rückruf» для шаблона (`{% rueckruf_state block_id as rr %}`):
    якорь и префикс id от id блока, потолки длины и итог прошлой отправки — успех,
    лимит или ошибки с введённым. Сессию не читает и не пишет. `flash=False` (предпросмотр,
    21c2) — куку итога не читать и не тратить."""
    bid = _rueckruf_bid(block_id)
    anchor = _rueckruf_anchor(bid)
    state = {
        "bid": bid,
        "anchor": anchor,
        # точка в id: у якоря блока её не бывает (`_RUECKRUF_BID_RE`) — id заголовка и
        # сообщения не совпадут с якорем другого блока (блок с id `title` рядом; 21c2)
        "title_id": f"{anchor}.title",
        "msg_id": f"{anchor}.msg",
        "prefix": f"id_rc_{bid}" if bid else "id_rc",
        "limits": RUECKRUF_LIMITS,
        "ok": False,
        "limited": False,
        "failed": False,
        "errors": {},
        "values": {},
    }
    flash = _rueckruf_flash(request, bid) if flash else None
    if flash is None:
        return state
    code = flash["code"]
    state["ok"] = code == "ok"
    state["limited"] = code == "limited"
    state["failed"] = code == "failed"
    if code == "ok":
        return state
    values = flash.get("values")
    if isinstance(values, dict):
        state["values"] = {
            f: v[: RUECKRUF_LIMITS[f]]
            for f, v in values.items()
            if f in RUECKRUF_LIMITS and isinstance(v, str)
        }
    errors = flash.get("errors")
    if code == "invalid" and isinstance(errors, dict):
        for field, err in errors.items():
            if field not in RUECKRUF_LIMITS or not isinstance(err, list) or len(err) != 2:
                continue
            kind, shown = err
            if isinstance(kind, str) and isinstance(shown, int):
                state["errors"][field] = _rueckruf_error_text(field, kind, shown)
    return state


def rueckruf(request):
    """A7: быстрый запрос обратного звонка (Rückruf-Anfrage). POST-only — лёгкий лид
    (имя + телефон + опц. удобное время) через тот же jobs-пайплайн, что и Anfrage.

    Альтернатива полной заявке для тех, кто хочет «просто перезвоните мне» — низкий
    порог, типичная конверсия Handwerker. Honeypot + rate-limit как у Anfrage.

    FB-33 21c1: блок может стоять на любой странице — возврат на неё (`next`, только свой
    чистый путь) с якорем блока; ошибка, лимит и успех показываются в блоке (кука возврата,
    `rueckruf_state`), введённое при ошибке и лимите не теряется."""
    _require_jobs_active(request)
    if request.method != "POST":
        path, bid = _rueckruf_target(request.tenant)
        return redirect(path if bid is None else f"{path}#{_rueckruf_anchor(bid)}")
    back = _rueckruf_next(request)
    bid = _rueckruf_bid(request.POST.get("block"))
    if back is None:  # чужой/кривой next: «Anfrage» и её первая видимая строка «Rückruf»
        back, bid = _rueckruf_target(request.tenant)
    if request.POST.get("website"):  # honeypot
        return redirect(back)
    # ключ — бизнес + сеть (IPv6 по /64): счётчик не общий между бизнесами
    rl_key = f"{request.tenant.schema_name}:{ratelimit.client_net(request)}"
    if ratelimit.hit("rueckruf", rl_key, limit=RL_LIMIT, window=RL_WINDOW):
        return _rueckruf_back(request, back, bid, "limited", values=_rueckruf_values(request.POST))
    form = RueckrufForm(request.POST)
    if not form.is_valid():
        errors = {
            field: [errs[0].code or "invalid", len(request.POST.get(field) or "")]
            for field, errs in form.errors.as_data().items()
        }
        return _rueckruf_back(
            request, back, bid, "invalid", values=_rueckruf_values(request.POST), errors=errors
        )
    data = form.cleaned_data
    desc = _("Callback requested.")
    if data["best_time"]:
        desc += " " + _("Preferred time: %(t)s") % {"t": data["best_time"]}
    from apps.aggregator import conversions
    from apps.core import attribution

    found = attribution.resolve(request)  # до отметки повтора: её снимает только сбой записи
    # 21c2 (ответ 25): повтор той же формы в окне — тот же «Danke», второго лида нет; пока
    # первый запрос пишет лид, повтор ждёт его итога (ревью: не «Danke» за упавшую запись)
    repeat_key = _rueckruf_repeat_key(
        request.tenant, data["name"], data["phone"], data["best_time"]
    )
    if not _rueckruf_is_first(repeat_key):
        logger.info(
            "rueckruf: повтор той же отправки поглощён (бизнес %s)", request.tenant.schema_name
        )
        if _rueckruf_repeat_done(repeat_key):
            return _rueckruf_back(request, back, bid, "ok")
        return _rueckruf_back(request, back, bid, "failed", values=_rueckruf_values(request.POST))
    try:
        job = services.create_job(
            title=_("Rückrufbitte"),
            name=data["name"],
            phone=data["phone"],
            description=desc,
            source_channel=found.channel[:50],  # В5 V5-5
        )
    except Exception:
        _rueckruf_forget(repeat_key)  # лида нет — повторная отправка не должна стать «Danke»
        raise
    _rueckruf_done(repeat_key)
    # В5 V5-5: «перезвоните» — обращение, а не заявка (план §2.4)
    conversions.count(request, "contact", "job", job, attribution=found)
    try:
        enqueue_job_email(job, "new")  # владельцу — новый лид (как Anfrage)
    except Exception:  # noqa: BLE001 — лид уже записан: 500 дал бы повтор и дубль
        logger.exception("rueckruf: owner notify failed for job %s", job.pk)
    return _rueckruf_back(request, back, bid, "ok")


def auftrag_status(request, token):
    """A9: публичная страница статуса заявки (Repair-Status) по public_token.

    Read-only тайм-лайн стадий (Anfrage → Angebot → Beauftragt → Erledigt →
    Abgerechnet) с подсветкой текущей; declined/cancelled — терминальная пометка.
    Ссылка приходит клиенту в письме «Auftrag fertig». Гейт модулем jobs."""
    _require_jobs_active(request)
    job = get_object_or_404(Job.objects.select_related("customer", "booking"), public_token=token)
    terminal = progress.ended(job, request.tenant)  # и свой статус отмены (FB-34.80.1)
    if request.method == "POST" and request.POST.get("action") == "confirm_protocol":
        # KA-12 A-5: клиент подтверждает Abnahme — один раз, статус не меняется (О-3).
        if terminal:
            raise Http404
        if ratelimit.hit("abnahme", ratelimit.client_ip(request), limit=10, window=3600):
            messages.error(request, _("Zu viele Versuche. Bitte später erneut versuchen."))
        elif not request.POST.get("checked") or not request.POST.get("name", "").strip():
            messages.error(
                request, _("Bitte Namen eintragen und die Prüfung der Leistung bestätigen.")
            )
        elif services.confirm_protocol(job, request.POST.get("name", "")):
            messages.success(request, _("Danke! Die Abnahme ist bestätigt."))
        else:
            messages.info(request, _("Die Abnahme wurde bereits bestätigt."))
        return redirect("storefront-auftrag", token=job.public_token)
    werk = _werk_page(request)
    context = {} if not werk else _werk_deal(request, job)
    if werk and not terminal:
        context["timeline"] = progress.timeline(job, request.tenant)
    page = render(
        request,
        "storefront/werk/stand.html" if werk else "storefront/auftrag_status.html",
        {
            **context,
            "job": job,
            "steps": [] if terminal else progress.steps(job, request.tenant),
            "terminal": terminal,
            "status_label": progress.label(job, request.tenant),
            # KA-12 A-5: акт сдачи-приёмки и фото «Nachher» — клиенту.
            # Черновик акта клиенту не виден — только открытый владельцем («freigeben»).
            "protocol": None
            if terminal
            else job.protocols.filter(kind="handover", released_at__isnull=False).first(),
            "after_photos": [] if terminal else list(job.photos.filter(kind="after")),
        },
    )
    return _no_store(page)


def _vat_rows(job, lines, tenant) -> list:
    """НДС сметы по ставкам. Смета без налога (§ 19 UStG) хранит ставку формы, но налога в её
    итоге нет — строку с ним не показываем: бизнес не вправе его указывать, и сумма не сошлась бы. Ставка формы при этом бывает и 0 %."""
    totals = quote_totals(lines, job.vat_rate)
    untaxed = not job.vat_amount and (totals["vat"] or tenant.small_business)
    return [] if untaxed else totals["rows"]


def _werk_deal(request, job) -> dict:
    """Общее у сметы и хода работы в виде ремесла: строки (не черновик), суммы, термин."""
    lines = [] if progress.unsent(job, request.tenant) else list(job.lines.all())
    return {
        "lines": lines,
        "vat_rows": _vat_rows(job, lines, request.tenant),
        "appointment": progress.appointment(job, request.tenant),
        "photos": job.photos.filter(kind=JobPhoto.KIND_CUSTOMER),
    }


def angebot(request, token):
    _require_jobs_active(request)
    job = get_object_or_404(Job.objects.select_related("customer", "booking"), public_token=token)
    expired = bool(job.valid_until and job.valid_until < timezone.localdate())
    if request.method == "POST" and request.POST.get("action") == "withdraw":
        return _withdraw(request, job, token)
    if request.method == "POST" and job.status == Job.STATUS_QUOTED:
        action = request.POST.get("action", "")
        # KA-H10: просроченную смету принять нельзя (отклонить — можно).
        if action == "accept" and expired:
            messages.error(
                request,
                _("Dieses Angebot ist abgelaufen. Bitte fragen Sie ein neues Angebot an."),
            )
            return redirect(request.path)
        if action == "accept":
            # KA-12 A-7: снимок Belehrung (и просьбы начать раньше) — до ухода в
            # Stripe, чтобы показанное клиенту было зафиксировано в обоих путях.
            withdrawal.record_info(
                job,
                getattr(request, "tenant", None),
                early_start=bool(request.POST.get("early_start")),
            )
        # A7c: принятие сметы с Anzahlung — через Stripe Checkout (на счёт бизнеса).
        # Оплата = принятие (вебхук job_deposit → quoted→accepted). Без депозита/
        # оплаты — принимаем сразу, как раньше.
        tenant = getattr(request, "tenant", None)
        if (
            action == "accept"
            and job.deposit_cents > 0
            and getattr(tenant, "payments_enabled", False)
            and connect.is_connect_configured()
        ):
            if job.payment_state != Job.PAYMENT_PAID:
                job.payment_state = Job.PAYMENT_UNPAID
                job.save(update_fields=["payment_state", "updated_at"])
            ok_url = (
                request.build_absolute_uri(reverse("storefront-angebot", args=[token])) + "?paid=1"
            )
            cancel_url = request.build_absolute_uri(reverse("storefront-angebot", args=[token]))
            try:
                return redirect(
                    payments.deposit_checkout_url(
                        job, tenant, success_url=ok_url, cancel_url=cancel_url
                    )
                )
            except stripe.error.StripeError as exc:
                connect.log_checkout_error("job", job.pk, exc)
                messages.error(request, _("Payment could not be started — please try again."))
                return redirect("storefront-angebot", token=token)
        if action in ("accept", "decline"):
            from django.db import transaction

            from apps.promotions.services import VoucherError, spend_voucher

            # B1.6: Gutschein/промокод при принятии (только простой accept —
            # депозит-флоу вернулся редиректом выше). Wertgutschein =
            # Zahlungsmittel: gross не меняем, скидка уменьшает «zu zahlen».
            # KA-12 E1.9: решение — под блокировкой строки заявки: два одновременных
            # «Annehmen» не списывают сертификат дважды и не проходят FSM дважды.
            code = (request.POST.get("voucher_code") or "").strip()
            dst = Job.STATUS_ACCEPTED if action == "accept" else Job.STATUS_DECLINED
            with transaction.atomic():
                job = Job.objects.select_for_update().get(pk=job.pk)
                if job.status != Job.STATUS_QUOTED:
                    messages.info(request, _("Ihre Entscheidung wurde bereits gespeichert."))
                    return redirect("storefront-angebot", token=token)
                if action == "accept" and code:
                    from apps.core import ratelimit

                    # SEC-E4: неверный код оставляет смету в quoted → перебор без предела.
                    if ratelimit.hit(
                        "quote_voucher", ratelimit.client_ip(request), limit=10, window=600
                    ):
                        messages.error(request, _("Zu viele Versuche. Bitte gleich noch einmal."))
                        return redirect("storefront-angebot", token=token)
                    services.lock_lines(job)  # 34-CR: товары раньше промокода
                    try:
                        with transaction.atomic():
                            discount, voucher = spend_voucher(code, int(job.gross * 100))
                    except VoucherError:
                        messages.error(request, _("This voucher code is not valid."))
                        return redirect("storefront-angebot", token=token)
                    job.voucher_code = code.upper()[:40]
                    job.discount_cents = discount
                    # KA-H5: сертификат с балансом = оплата, промокод = Rabatt.
                    is_payment = getattr(voucher, "balance_cents", None) is not None
                    job.voucher_paid_cents = discount if is_payment else 0
                    job.save(
                        update_fields=[
                            "voucher_code",
                            "discount_cents",
                            "voucher_paid_cents",
                            "updated_at",
                        ]
                    )
                # KA-12 A-7: online=True — принятие самим клиентом (письмо-договор).
                JobSM().apply(job, dst, online=True)  # on_transition → письмо владельцу
                if dst == Job.STATUS_ACCEPTED:
                    job.accepted_at = timezone.now()
                    job.save(update_fields=["accepted_at", "updated_at"])
            messages.success(
                request,
                _("Thank you — your decision was recorded.")
                if dst == Job.STATUS_ACCEPTED
                else _("Thank you for letting us know."),
            )
        return redirect("storefront-angebot", token=token)
    # FB-34.80.41: ссылка на заявку у клиента есть уже до сметы — черновик цен не показываем
    werk = _werk_page(request)
    deal = _werk_deal(request, job)
    page = render(
        request,
        "storefront/werk/angebot.html" if werk else "storefront/angebot.html",
        {
            **deal,
            "job": job,
            "terminal": progress.ended(job, request.tenant),
            "status_label": progress.label(job, request.tenant),
            "accepted": progress.accepted(job, request.tenant),  # и свои шаги после «принято»
            "expired": expired,  # KA-H10: просрочено — кнопки «Annehmen» нет
            # KA-12 A-7: Belehrung до принятия и кнопка отказа после — за флагом.
            "withdrawal_applies": withdrawal.applies(job),
            "withdrawal_text": withdrawal.text_for(request.tenant)
            if withdrawal.applies(job)
            else "",
            "can_withdraw": withdrawal.can_withdraw(job),
            "withdrawal_deadline": withdrawal.deadline(job),
            "deposit_eur": Decimal(job.deposit_cents) / 100,
            # B1.6: инпут кода — только в простом accept-пути (без Anzahlung-Checkout).
            "voucher_allowed": job.gross > 0
            and not (
                job.deposit_cents > 0
                and getattr(getattr(request, "tenant", None), "payments_enabled", False)
                and connect.is_connect_configured()
            ),
        },
    )
    return _no_store(page)


def _withdraw(request, job, token):
    """KA-12 A-7: кнопка «Vertrag widerrufen» (§ 356a BGB) — подтверждение галочкой."""
    if ratelimit.hit("widerruf", ratelimit.client_ip(request), limit=5, window=600):
        messages.error(request, _("Zu viele Versuche. Bitte später erneut versuchen."))
        return redirect("storefront-angebot", token=token)
    if not request.POST.get("confirm"):
        messages.error(request, _("Bitte bestätigen Sie den Widerruf."))
        return redirect("storefront-angebot", token=token)
    try:
        done = withdrawal.withdraw(job, getattr(request, "tenant", None))
    except withdrawal.WithdrawalError as exc:
        messages.error(request, str(exc))
        return redirect("storefront-angebot", token=token)
    if done:
        messages.success(
            request,
            _("Ihr Widerruf ist eingegangen. Eine Bestätigung erhalten Sie per E-Mail."),
        )
    else:
        messages.info(request, _("Ihr Widerruf liegt uns bereits vor."))
    return redirect("storefront-angebot", token=token)


def anfrage_modal(request):
    """MEN-11 (запрос владельца «не уводить на страницу, заполнять в попапе»):
    фрагмент формы заявки для generic-модалки `#quick-modal`.

    Только GET: отдаёт ТУ ЖЕ форму (`_anfrage_form.html`), что и `/anfrage/`, —
    приёмник, honeypot и rate-limit остаются штатными (форма постит в
    `storefront-anfrage`, новых анонимных эндпоинтов не заводим).
    """
    _require_jobs_active(request)
    from apps.core import attribution
    from apps.tenants import siteconfig

    return render(
        request,
        "storefront/_anfrage_modal.html",
        {
            "betreff": (request.GET.get("betreff") or "")[:200],
            "attr": attribution.context(request),  # В5 V5-5: Referer страницы-источника
            # DF-2: состав запроса (конфигуратор набора) — в описание, не в тему.
            "details": (request.GET.get("details") or "")[:2000],
            "anfrage_cfg": _anfrage_config(request.tenant),
            "delivery_enabled": getattr(request.tenant, "delivery_enabled", False),
            "jobs_vehicle": siteconfig.normalize(request.tenant.site_config).get(
                "jobs_vehicle", False
            ),
            "has_service_area": request.tenant.has_service_area,
            "service_area_note": request.tenant.service_area_note_localized(),
            "service_area_plz_list": request.tenant.service_area_plz_list,
        },
    )
