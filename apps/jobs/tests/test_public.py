"""G6 / F3: публичная заявка /anfrage/ + публичное Angebot /angebot/<token>/
(онлайн-принятие/отклонение) + письмо клиенту со сметой."""

import re

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import Http404
from django.test import RequestFactory

from apps.jobs import public_views, services
from apps.jobs.models import Job
from apps.jobs.state_machine import JobSM
from apps.notifications.models import Notification
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant(**kwargs):
    kwargs.setdefault("disabled_modules", [])  # jobs активен
    return TenantFactory.build(**kwargs)


def _req(method="get", path="/anfrage/", data=None, tenant=None):
    import uuid

    data = dict(data or {})
    if method == "post" and path == "/anfrage/" and "email" not in data:
        # FB-33 M2i (ревью): заявке нужен способ связи — тесты без него шлют телефон
        data.setdefault("phone", "0170 1234567")
    request = getattr(RequestFactory(), method)(path, data)
    # Уникальный IP на запрос — иначе общий счётчик rate-limit «anfrage» (5/окно)
    # переполняется при нескольких POST-тестах в одном прогоне (кэш делится).
    request.META["REMOTE_ADDR"] = f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.9"
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant if tenant is not None else _tenant()
    return request


def _quoted_job(email="kunde@test.de"):
    job = services.create_job(title="Bad streichen", name="Kunde", email=email)
    services.set_lines(job, [{"text": "Arbeit", "qty": 4, "unit_price": "50.00"}])
    return JobSM().apply(job, "quoted")


# --- заявка -----------------------------------------------------------------------


def test_anfrage_gating_404():
    request = _req(tenant=_tenant(disabled_modules=["jobs"]))
    with pytest.raises(Http404):
        public_views.anfrage(request)


def test_anfrage_creates_job():
    request = _req("post", data={"title": "Zaun bauen", "name": "Herr Meyer", "email": "m@t.de"})
    resp = public_views.anfrage(request)
    assert resp.status_code == 302
    job = Job.objects.get(title="Zaun bauen")
    assert job.status == "new"


def test_anfrage_requires_title_and_name():
    request = _req("post", data={"title": "", "name": ""})
    public_views.anfrage(request)
    assert not Job.objects.exists()


def test_anfrage_form_renders():
    body = public_views.anfrage(_req()).content.decode()
    assert "Request a quote" in body or "Anfrage" in body


# --- A9: структурные данные авто (Kfz-Werkstatt) ----------------------------------
def test_anfrage_shows_vehicle_fields_and_autorepair_ld_when_workshop():
    tenant = _tenant(site_config={"jobs_vehicle": True}, name="Werkstatt Dreyer")
    body = public_views.anfrage(_req(tenant=tenant)).content.decode()
    assert 'name="vehicle_plate"' in body and 'name="vehicle_hsn"' in body
    assert '"@type":"AutoRepair"' in body  # JSON-LD


def test_anfrage_hides_vehicle_fields_by_default():
    body = public_views.anfrage(_req()).content.decode()  # jobs_vehicle off
    assert 'name="vehicle_hsn"' not in body
    assert "AutoRepair" not in body


# --- A7: Einzugsgebiet / зона обслуживания ----------------------------------------
def test_service_area_plz_list_parses_and_dedups():
    t = TenantFactory.build(service_area_plz="40724, 42697 40724;50667")
    assert t.service_area_plz_list == ["40724", "42697", "50667"]  # uniq, 5 цифр, порядок
    assert t.has_service_area


def test_serves_plz_logic():
    t = TenantFactory.build(service_area_plz="40724, 42697")
    assert t.serves_plz("40724") and not t.serves_plz("99999")
    assert TenantFactory.build(service_area_plz="").serves_plz("99999")  # без списка — везде


def test_anfrage_shows_service_area_banner_and_plz_field():
    tenant = _tenant(service_area_plz="40724, 42697", service_area_note="Hilden und Umgebung")
    body = public_views.anfrage(_req(tenant=tenant)).content.decode()
    assert "Hilden und Umgebung" in body and "40724" in body
    assert 'name="site_plz"' in body  # поле PLZ показано


def test_anfrage_hides_service_area_when_unset():
    body = public_views.anfrage(_req()).content.decode()  # зона не задана
    assert 'name="site_plz"' not in body


def test_anfrage_stores_site_plz_and_warns_when_outside_area():
    from django.contrib.messages import get_messages

    tenant = _tenant(service_area_plz="40724, 42697")
    request = _req(
        "post", data={"title": "Malern", "name": "X", "site_plz": "99999"}, tenant=tenant
    )
    public_views.anfrage(request)
    assert Job.objects.get(title="Malern").site_plz == "99999"
    texts = [m.message for m in get_messages(request)]
    assert any("außerhalb unseres üblichen Versorgun" in t for t in texts)


def test_anfrage_no_warning_when_plz_in_area():
    from django.contrib.messages import get_messages

    tenant = _tenant(service_area_plz="40724, 42697")
    request = _req(
        "post", data={"title": "Fliesen", "name": "X", "site_plz": "40724"}, tenant=tenant
    )
    public_views.anfrage(request)
    assert Job.objects.get(title="Fliesen").site_plz == "40724"
    texts = [m.message for m in get_messages(request)]
    assert not any("outside" in t for t in texts)


# --- AF-1: событийные поля (Catering/Partyservice) --------------------------------
_AF_CFG = {"fields": ["date", "guests", "event_type"], "event_types": ["Hochzeit", "Firmenfeier"]}


def test_anfrage_hides_event_fields_by_default():
    body = public_views.anfrage(_req()).content.decode()  # ключа "anfrage" нет
    assert 'name="event_date"' not in body
    assert 'name="guest_count"' not in body
    assert 'name="event_type"' not in body


def test_anfrage_shows_event_fields_when_configured():
    tenant = _tenant(site_config={"anfrage": _AF_CFG})
    body = public_views.anfrage(_req(tenant=tenant)).content.decode()
    assert 'name="event_date"' in body and 'name="guest_count"' in body
    assert 'name="event_type"' in body and "Firmenfeier" in body


def test_anfrage_event_type_select_hidden_without_options():
    tenant = _tenant(site_config={"anfrage": {"fields": ["date", "event_type"]}})
    body = public_views.anfrage(_req(tenant=tenant)).content.decode()
    assert 'name="event_date"' in body
    assert 'name="event_type"' not in body  # список пуст → селект не рисуем


def test_anfrage_stores_event_fields():
    tenant = _tenant(site_config={"anfrage": _AF_CFG})
    request = _req(
        "post",
        data={
            "title": "Catering Sommerfest",
            "name": "Frau Beck",
            "event_date": "2026-09-12",
            "guest_count": "40",
            "event_type": "Firmenfeier",
        },
        tenant=tenant,
    )
    public_views.anfrage(request)
    job = Job.objects.get(title="Catering Sommerfest")
    assert str(job.event_date) == "2026-09-12"
    assert job.guest_count == 40
    assert job.event_type == "Firmenfeier"


def test_anfrage_event_fields_fail_soft_on_junk():
    """Битая дата/гости не роняют заявку; тип вне списка владельца → пусто."""
    tenant = _tenant(site_config={"anfrage": _AF_CFG})
    request = _req(
        "post",
        data={
            "title": "Buffet",
            "name": "X",
            "event_date": "kein-datum",
            "guest_count": "-5",
            "event_type": "<script>alert(1)</script>",
        },
        tenant=tenant,
    )
    public_views.anfrage(request)
    job = Job.objects.get(title="Buffet")
    assert job.event_date is None and job.guest_count is None and job.event_type == ""


def test_anfrage_event_fields_ignored_without_config():
    """Fail-closed: без конфига POST-мусор в событийные поля не сохраняется."""
    request = _req(
        "post",
        data={"title": "Zaun", "name": "X", "event_date": "2026-09-12", "guest_count": "10"},
    )
    public_views.anfrage(request)
    job = Job.objects.get(title="Zaun")
    assert job.event_date is None and job.guest_count is None and job.event_type == ""


def test_job_new_email_contains_event_fields():
    """AF-1: письмо владельцу «Neue Anfrage» несёт дату/гостей/тип мероприятия.
    Рендерим шаблон напрямую — enqueue_job_email резолвит тенанта по схеме
    соединения, недоступной в юнит-тесте."""
    from datetime import date

    from apps.promotions.notifications import _render

    job = services.create_job(
        title="Catering Jubiläum",
        name="Frau Beck",
        event_date=date(2026, 9, 12),
        guest_count=40,
        event_type="Firmenfeier",
    )
    _subject, body, _html = _render(
        "job_new",
        {"job": job, "customer": job.customer, "angebot_url": "", "status_url": ""},
        locale="de",
    )
    assert "12.09.2026" in body and "40" in body and "Firmenfeier" in body


# --- A7: Rückruf-Anfrage (обратный звонок) ----------------------------------------
def test_rueckruf_creates_lead_job():
    request = _req("post", path="/rueckruf/", data={"name": "Herr B", "phone": "0151 222"})
    resp = public_views.rueckruf(request)
    assert resp.status_code == 302
    job = Job.objects.get(title="Rückrufbitte")
    assert job.customer.phone == "0151 222" and "Rückruf" in job.description


def test_rueckruf_requires_name_and_phone():
    request = _req("post", path="/rueckruf/", data={"name": "Nur Name"})  # без телефона
    public_views.rueckruf(request)
    assert not Job.objects.exists()


def test_rueckruf_best_time_goes_to_description():
    request = _req(
        "post",
        path="/rueckruf/",
        data={"name": "X", "phone": "0151", "best_time": "nach 17 Uhr"},
    )
    public_views.rueckruf(request)
    assert "nach 17 Uhr" in Job.objects.get(title="Rückrufbitte").description


def test_rueckruf_gating_404():
    request = _req("post", path="/rueckruf/", tenant=_tenant(disabled_modules=["jobs"]))
    with pytest.raises(Http404):
        public_views.rueckruf(request)


def test_anfrage_page_shows_rueckruf_form():
    body = public_views.anfrage(_req()).content.decode()
    assert "storefront-rueckruf" in body or "/rueckruf/" in body  # форма обратного звонка


def test_anfrage_stores_structured_vehicle_data():
    tenant = _tenant(site_config={"jobs_vehicle": True})
    request = _req(
        "post",
        data={
            "title": "Inspektion",
            "name": "Vogel",
            "email": "v@t.de",
            "vehicle": "VW Golf",
            "vehicle_plate": "do-mv 1234",
            "vehicle_hsn": "0603",
            "vehicle_tsn": "bnv",
        },
        tenant=tenant,
    )
    public_views.anfrage(request)
    job = Job.objects.get(title="Inspektion")
    assert job.vehicle_plate == "DO-MV 1234"  # верхний регистр
    assert job.vehicle_hsn == "0603" and job.vehicle_tsn == "BNV"


# --- A9: Repair-Status (публичная страница статуса + письмо «fertig») --------------
def test_auftrag_status_shows_timeline():
    job = services.create_job(title="Bad sanieren", name="Kunde")
    body = public_views.auftrag_status(_req(), token=job.public_token).content.decode()
    assert job.reference_code in body
    assert "Anfrage" in body and "Erledigt" in body  # стадии тайм-лайна (DE-метки)


def test_auftrag_status_marks_current_stage():
    job = _quoted_job()  # статус = quoted
    body = public_views.auftrag_status(_req(), token=job.public_token).content.decode()
    assert "Angebot gesendet" in body and "current" in body  # текущая стадия отмечена


def test_auftrag_status_terminal_for_cancelled():
    job = services.create_job(title="X", name="K")
    JobSM().apply(job, "cancelled")
    body = public_views.auftrag_status(_req(), token=job.public_token).content.decode()
    assert "Storniert" in body  # терминальная пометка вместо тайм-лайна


def test_auftrag_status_gating_404():
    job = services.create_job(title="X", name="K")
    request = _req(tenant=_tenant(disabled_modules=["jobs"]))
    with pytest.raises(Http404):
        public_views.auftrag_status(request, token=job.public_token)


def test_done_transition_sends_customer_status_email():
    job = _quoted_job(email="kunde@test.de")
    JobSM().apply(job, "accepted")
    JobSM().apply(job, "done")
    assert Notification.objects.filter(dedupe_key=f"job:{job.id}:done:customer").exists()


# --- A7: авто-запрос отзыва в письме «fertig» -------------------------------------
def test_review_url_points_to_portal_business_page():
    from apps.aggregator.models import AggregatorPortal
    from apps.jobs.notifications import _review_url

    TenantFactory(schema_name="biz_rev", slug="meinbetrieb", business_type="other", city="Köln")
    AggregatorPortal.objects.create(
        host="koeln.example.de",
        kind="city",
        city="Köln",
        title={"de": "Köln"},
        tagline={"de": "Lokal"},
        is_active=True,
    )
    assert _review_url("biz_rev") == "https://koeln.example.de/unternehmen/meinbetrieb/"


def test_review_url_empty_without_portal():
    from apps.jobs.notifications import _review_url

    TenantFactory(schema_name="biz_norev", slug="x", business_type="other", city="Nirgendwo")
    assert _review_url("biz_norev") == ""


def test_job_done_email_renders_review_request_line():
    from django.template.loader import render_to_string

    job = services.create_job(title="Bad", name="K")
    body = render_to_string(
        "emails/job_done.txt",
        {
            "job": job,
            "customer": job.customer,
            "status_url": "",
            "review_url": "https://p/unternehmen/b/",
        },
    )
    assert "https://p/unternehmen/b/" in body and "Bewertung" in body


# --- публичное Angebot ------------------------------------------------------------


def test_quoted_sends_customer_email():
    job = _quoted_job()
    assert Notification.objects.filter(dedupe_key=f"job:{job.id}:quoted:customer").exists()


def test_angebot_renders_with_lines():
    job = _quoted_job()
    body = public_views.angebot(_req(), token=job.public_token).content.decode()
    assert job.reference_code in body and "Arbeit" in body


def test_angebot_price_cells_stay_on_one_line():
    """FB-34.1: на телефоне «€» не отрывается от цены, количество не слипается с ней."""
    job = _quoted_job()
    path = f"/angebot/{job.public_token}/"
    body = public_views.angebot(_req(path=path), token=job.public_token).content.decode()
    cells = re.findall(r'<t[dh][^>]*class="([^"]*text-right[^"]*)"', body)
    assert len(cells) >= 4
    assert all("whitespace-nowrap" in c and "pl-3" in c for c in cells)


def test_angebot_accept():
    job = _quoted_job()
    request = _req("post", path=f"/angebot/{job.public_token}/", data={"action": "accept"})
    resp = public_views.angebot(request, token=job.public_token)
    assert resp.status_code == 302
    job.refresh_from_db()
    assert job.status == "accepted" and job.accepted_at is not None


def test_angebot_decline():
    job = _quoted_job()
    request = _req("post", path=f"/angebot/{job.public_token}/", data={"action": "decline"})
    public_views.angebot(request, token=job.public_token)
    job.refresh_from_db()
    assert job.status == "declined"


def test_angebot_accept_only_from_quoted():
    job = _quoted_job()
    JobSM().apply(job, "accepted")  # уже принято
    request = _req("post", path=f"/angebot/{job.public_token}/", data={"action": "decline"})
    public_views.angebot(request, token=job.public_token)
    job.refresh_from_db()
    assert job.status == "accepted"  # повторное решение игнорируется


# --- A7c: онлайн-Anzahlung за смету ----------------------------------------------


def _with_deposit(job, cents=5000):
    job.deposit_cents = cents
    job.save(update_fields=["deposit_cents", "updated_at"])
    return job


def test_mark_deposit_paid_accepts_quote():
    from django.db import connection

    from apps.jobs import payments

    job = _with_deposit(_quoted_job())
    ok = payments.mark_deposit_paid(
        tenant_schema=connection.schema_name, job_id=str(job.id), payment_intent="pi_1"
    )
    assert ok
    job.refresh_from_db()
    assert job.payment_state == "paid"
    assert job.status == "accepted" and job.accepted_at is not None
    assert job.stripe_payment_intent == "pi_1"
    # идемпотентно (повтор вебхука)
    assert payments.mark_deposit_paid(tenant_schema=connection.schema_name, job_id=str(job.id))


def test_angebot_accept_with_deposit_redirects_to_checkout(monkeypatch):
    from apps.billing import connect
    from apps.jobs import payments

    job = _with_deposit(_quoted_job())
    monkeypatch.setattr(connect, "is_connect_configured", lambda: True)
    monkeypatch.setattr(payments, "deposit_checkout_url", lambda *a, **k: "https://stripe.test/pay")
    tenant = _tenant(payments_enabled=True, stripe_connect_id="acct_1")
    request = _req(
        "post", path=f"/angebot/{job.public_token}/", data={"action": "accept"}, tenant=tenant
    )
    resp = public_views.angebot(request, token=job.public_token)
    assert resp.status_code == 302 and resp.url == "https://stripe.test/pay"
    job.refresh_from_db()
    assert job.status == "quoted"  # принятие — только после оплаты (вебхук)


def test_angebot_accept_deposit_but_payments_off_is_direct():
    job = _with_deposit(_quoted_job())
    tenant = _tenant(payments_enabled=False)  # оплата не подключена → прямой accept
    request = _req(
        "post", path=f"/angebot/{job.public_token}/", data={"action": "accept"}, tenant=tenant
    )
    public_views.angebot(request, token=job.public_token)
    job.refresh_from_db()
    assert job.status == "accepted"


# --- A7b: фото к заявке ----------------------------------------------------------


def _png_upload(name="damage.png"):
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "blue").save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


def test_anfrage_with_photo_creates_jobphoto(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    from apps.jobs.models import JobPhoto

    request = _req(
        "post", path="/anfrage/", data={"title": "Wand", "name": "Kunde", "photos": _png_upload()}
    )
    public_views.anfrage(request)
    job = Job.objects.get()
    assert JobPhoto.objects.filter(job=job).count() == 1


def test_anfrage_skips_non_image(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.jobs.models import JobPhoto

    bad = SimpleUploadedFile("note.txt", b"hello", content_type="text/plain")
    request = _req("post", path="/anfrage/", data={"title": "Wand", "name": "Kunde", "photos": bad})
    public_views.anfrage(request)
    assert JobPhoto.objects.count() == 0  # не-изображение отброшено


def test_anfrage_rejects_spoofed_image_content_type(settings, tmp_path):
    # HIGH-3: HTML-содержимое с поддельным content_type=image/png — НЕ сохраняется
    # (валидация Pillow, заголовку не доверяем). Иначе stored-XSS на домене бизнеса.
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.jobs.models import JobPhoto

    evil = SimpleUploadedFile(
        "evil.html", b"<script>alert(document.cookie)</script>", content_type="image/png"
    )
    request = _req(
        "post", path="/anfrage/", data={"title": "Wand", "name": "Kunde", "photos": evil}
    )
    public_views.anfrage(request)
    assert JobPhoto.objects.count() == 0


def test_anfrage_photo_stored_with_sanitized_name(settings, tmp_path):
    # Имя файла перезаписывается на uuid.<ext> — расширение атакующего не сохраняется.
    settings.MEDIA_ROOT = str(tmp_path)
    from apps.jobs.models import JobPhoto

    request = _req(
        "post",
        path="/anfrage/",
        data={"title": "Wand", "name": "Kunde", "photos": _png_upload("evil.html.png")},
    )
    public_views.anfrage(request)
    photo = JobPhoto.objects.get()
    assert photo.image.name.endswith(".png")
    assert "evil" not in photo.image.name


# --- B1.6: Gutschein/промокод при принятии Angebot ---------------------------------


def test_angebot_accept_with_gift_voucher():
    """Код при accept: списание с остатка, снимок на Job, «zu zahlen» = gross − скидка;
    gross/счёт не меняются (Wertgutschein = Zahlungsmittel)."""
    from decimal import Decimal

    from apps.loyalty.models import Voucher

    Voucher.objects.create(
        code="GS-JOB", label="Gutschein", discount_cents=5000, balance_cents=5000, max_uses=0
    )
    job = _quoted_job()  # 4 × 50 € netto → gross 238.00 (19 %)
    gross_before = job.gross
    request = _req(
        "post",
        path=f"/angebot/{job.public_token}/",
        data={"action": "accept", "voucher_code": "gs-job"},
    )
    public_views.angebot(request, token=job.public_token)
    job.refresh_from_db()
    assert job.status == "accepted"
    assert job.voucher_code == "GS-JOB" and job.discount_cents == 5000
    assert job.gross == gross_before  # счёт полный
    assert job.payable_gross == gross_before - Decimal("50.00")
    assert Voucher.objects.get(code="GS-JOB").balance_cents == 0
    body = public_views.angebot(_req(), token=job.public_token).content.decode()
    assert "GS-JOB" in body  # строка скидки видна на странице


def test_angebot_invalid_voucher_keeps_quoted():
    job = _quoted_job()
    request = _req(
        "post",
        path=f"/angebot/{job.public_token}/",
        data={"action": "accept", "voucher_code": "GIBTSNICHT"},
    )
    resp = public_views.angebot(request, token=job.public_token)
    assert resp.status_code == 302
    job.refresh_from_db()
    assert job.status == "quoted" and job.voucher_code == ""


def test_job_cancel_returns_voucher_balance():
    from apps.loyalty.models import Voucher

    Voucher.objects.create(
        code="GS-JC", label="G", discount_cents=5000, balance_cents=5000, max_uses=0
    )
    job = _quoted_job()
    request = _req(
        "post",
        path=f"/angebot/{job.public_token}/",
        data={"action": "accept", "voucher_code": "GS-JC"},
    )
    public_views.angebot(request, token=job.public_token)
    job.refresh_from_db()
    JobSM().apply(job, "cancelled")
    v = Voucher.objects.get(code="GS-JC")
    assert v.balance_cents == 5000 and v.used_count == 0  # остаток вернулся


def test_anfrage_form_structural_markers():
    """AF-2a: характеризационный замок разметки формы ДО извлечения партиала
    (_anfrage_form.html) — структурные маркеры обязаны пережить извлечение."""
    body = public_views.anfrage(_req()).content.decode()
    for marker in (
        'method="post"',
        'enctype="multipart/form-data"',
        'name="website"',
        'name="title"',
        'name="description"',
        'name="site_address"',
        'name="photos"',
        "csrfmiddlewaretoken",
    ):
        assert marker in body, marker


def test_sp9_anfrage_form_left_contacts_and_callback_right():
    """SP-9 (аудит пространства 2026-11-02): форма заявки слева, справа колонка
    «So finden Sie uns» + обратный звонок (было две карточки подряд по центру)."""
    tenant = _tenant()
    tenant.address = "Hauptstraße 1, 40721 Hilden"
    body = public_views.anfrage(_req(tenant=tenant)).content.decode()
    layout = body.split("data-anfrage-layout")[0].rsplit("<div", 1)[-1]
    assert "lg:grid-cols-[minmax(0,1fr)_20rem]" in layout
    aside = body.split("data-anfrage-aside")[1]
    assert aside.index("data-business-card") < aside.index("data-callback")
    assert body.index('name="title"') < body.index("data-anfrage-aside")  # форма — слева


def test_sp9_anfrage_without_contacts_keeps_centered_layout():
    """Ревью SP-9: без адреса и телефона колонки справа нет — прежняя раскладка."""
    body = public_views.anfrage(_req(tenant=_tenant())).content.decode()
    layout = body.split("data-anfrage-layout")[0].rsplit("<div", 1)[-1]
    assert "lg:grid-cols" not in layout and "data-business-card" not in body
    assert "lg:col-span-1" not in body.split("data-callback")[1].split("</form>")[0]
