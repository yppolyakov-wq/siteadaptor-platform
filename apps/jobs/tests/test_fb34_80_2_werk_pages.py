"""FB-34.80.2 и .41: «заявка принята», смета и ход работы у дизайнов ремесла (`werk_*`) и письмо
клиенту «заявка принята». Действия и правовые тексты сметы — одни на старый и новый вид."""

import re
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.http import Http404
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.audit.models import AuditEvent
from apps.booking.models import Booking, Resource
from apps.jobs import notifications, progress, public_views, services, status_presets
from apps.jobs.models import Job, JobPhoto
from apps.jobs.state_machine import JobSM
from apps.notifications.models import Notification
from apps.tenants import sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

WERK = {"design": {"look": "werk_foto", "bundle": "werk_foto", "layout": "werk_foto"}}
QUESTIONS = {
    "anfrage": {
        "custom": [
            {"id": "q1", "type": "choice", "label": "Wo?", "options": ["Küche", "Bad"]},
            {"id": "q2", "type": "text", "label": "Etage?"},
        ],
        "next_id": 2,
    }
}


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    cache.clear()
    with translation.override("de"):
        yield


def _tenant(config=None, **kwargs):
    site, _ = status_presets.merge(dict(config or {}), "werkstatt")
    kwargs.setdefault("disabled_modules", [])
    kwargs.setdefault("contact_phone", "0761 555 01 37")
    return TenantFactory.build(
        name="Werk", business_type="werkstatt", schema_name="werk", site_config=site, **kwargs
    )


def _req(tenant, path, data=None, method="get", cookies=None):
    request = getattr(RequestFactory(), method)(path, data or {})
    request.META["REMOTE_ADDR"] = (
        f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}"
    )
    request.COOKIES.update(cookies or {})
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant
    return request


def _send(tenant, **data):
    data = {"title": "Lampe aufhängen", "name": "Hanna", "email": "hanna@example.com", **data}
    return public_views.anfrage(_req(tenant, "/anfrage/", data, "post"))


def _job(status="quoted", lines=True, **fields):
    job = services.create_job(title="Licht in der Küche", name="Hanna", email="h@example.com")
    if lines:
        services.set_lines(
            job,
            [
                {"text": "LED-Leiste", "qty": Decimal("1"), "unit_price": Decimal("118.00")},
                {"text": "Arbeit", "qty": Decimal("4"), "unit_price": Decimal("62.00")},
            ],
        )
    if status not in ("new", "cancelled"):
        fields.setdefault("quoted_at", timezone.now())
    Job.objects.filter(pk=job.pk).update(status=status, **fields)
    job.refresh_from_db()
    return job


def _quote(tenant, job):
    path = f"/angebot/{job.public_token}/"
    return public_views.angebot(_req(tenant, path), token=job.public_token)


def _stand(tenant, job):
    path = f"/auftrag/{job.public_token}/"
    return public_views.auftrag_status(_req(tenant, path), token=job.public_token)


def _main(response):
    html = response.content.decode()
    return html[html.index("<main") : html.index("</main>")]


# --- устройство ------------------------------------------------------------


def test_registered_at_the_end_and_only_for_trades():
    assert sitetemplates.LOOK_FAMILIES[-1]["key"] == "werk_foto"
    bundle = next(b for b in sitetemplates.BUNDLES if b["key"] == "werk_foto")
    assert bundle["key"] == bundle["look"] == bundle["layout"] == "werk_foto"
    assert set(bundle["recommended_for"]) == {"handwerker", "werkstatt"}
    assert "werk_foto" in sitetemplates.layout_keys()


# --- «заявка принята» ------------------------------------------------------


def _thanks(tenant, response, path="/anfrage/?danke=1", **cookies):
    jar = {k: m.value for k, m in response.cookies.items()}
    return public_views.anfrage(_req(tenant, path, cookies={**jar, **cookies}))


def test_thanks_page_shows_what_was_sent():
    tenant = _tenant({**WERK, **{"form_fields": QUESTIONS}})
    response = _send(tenant, q1="Bad", q2="dritter Stock", description="Bitte leise")
    assert response.status_code == 302 and response.url == "/anfrage/?danke=1"
    job = Job.objects.get()
    page = _thanks(tenant, response)
    html = _main(page)
    assert "data-werk-danke" in html and "<form" not in html
    for text in ("Lampe aufhängen", "Bitte leise", job.reference_code, "Wo?", "Bad"):
        assert text in html, text
    assert f"/auftrag/{job.public_token}/" in html
    assert page["Cache-Control"] == "private, no-store"


def test_thanks_page_has_no_stored_card_of_an_old_customer():
    """Чужой e-mail в форме не показывает, под каким именем и телефоном человек записан."""
    tenant = _tenant(WERK)
    services.create_job(title="x", name="Berta Alt", email="hanna@example.com", phone="0151 999")
    html = _main(_thanks(tenant, _send(tenant, name="Hanna Neu", phone="0170 1")))
    assert "Berta" not in html and "0151 999" not in html


@pytest.mark.parametrize("path", ["/anfrage/", "/anfrage/?danke=1"])
def test_form_without_a_valid_cookie(path):
    """Чистый адрес — всегда форма; без куки или с подделанной «danke» ничего не показывает."""
    tenant = _tenant(WERK)
    response = _send(tenant)
    if path == "/anfrage/":
        html = _main(_thanks(tenant, response, path))
    else:
        html = _main(public_views.anfrage(_req(tenant, path)))
        forged = {public_views.DANKE_COOKIE: str(Job.objects.get().public_token)}
        html += _main(public_views.anfrage(_req(tenant, path, cookies=forged)))
    assert 'name="title"' in html and "data-werk-danke" not in html


def test_thanks_cookie_of_another_business_is_not_read():
    response = _send(_tenant(WERK))
    other = _tenant(WERK)
    other.schema_name = "anderes"
    assert "data-werk-danke" not in _main(_thanks(other, response))


def test_other_designs_keep_the_old_answer():
    tenant = _tenant()
    response = _send(tenant)
    assert response.url == "/anfrage/"
    assert public_views.DANKE_COOKIE not in response.cookies


# --- смета -----------------------------------------------------------------


def _fields(html):
    """Действия и поля всех форм страницы, кроме токена."""
    found = []
    for form in re.findall(r"<form.*?</form>", html, re.S):
        names = re.findall(r'<(?:input|button|textarea|select)[^>]*name="([^"]+)"[^>]*', form)
        values = re.findall(r'name="action" value="([^"]+)"', form)
        found.append((values, [n for n in names if n != "csrfmiddlewaretoken"]))
    return found


STATES = {
    "offen": ("quoted", {}),
    "abgelaufen": ("quoted", {"valid_until": timezone.localdate() - timedelta(days=1)}),
    "angenommen": ("accepted", {"accepted_at": timezone.now()}),
    "abgelehnt": ("declined", {}),
    "anzahlung": ("quoted", {"deposit_cents": 5000}),
}


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("withdrawal_on", [False, True])
def test_quote_actions_are_the_same_in_both_views(state, withdrawal_on, settings):
    settings.QUOTE_WITHDRAWAL_ENABLED = withdrawal_on
    status, fields = STATES[state]
    if state == "angenommen" and withdrawal_on:
        fields = {**fields, "withdrawal_info_at": timezone.now()}
    job = _job(status, **fields)
    old, new = _main(_quote(_tenant(), job)), _main(_quote(_tenant(WERK), job))
    assert "data-werk-angebot" in new and "data-werk-angebot" not in old
    assert _fields(old) == _fields(new)
    if state == "offen":
        assert [v for v, _n in _fields(new)] == [["accept"], ["decline"]]
    legal = re.compile(r"data-withdrawal-info>.*?</details>", re.S)
    assert legal.findall(old) == legal.findall(new)
    assert bool(legal.findall(new)) is (withdrawal_on and state in ("offen", "anzahlung"))


def test_quote_page_sums_lines_and_photos():
    job = _job(valid_until=timezone.localdate() + timedelta(days=14))
    JobPhoto.objects.create(job=job, image="job_photos/kunde.jpg")
    JobPhoto.objects.create(job=job, image="job_photos/meister.jpg", kind="before")
    html = _main(_quote(_tenant(WERK), job))
    assert "366,00" in html and "435,54" in html  # нетто и брутто 19 %
    assert "LED-Leiste" in html and "4 × 62,00" in html
    assert "kunde.jpg" in html and "meister.jpg" not in html
    assert "tel:" in html


@pytest.mark.parametrize("config", [{}, WERK])
def test_unsent_quote_is_not_shown(config):
    """Письмо «заявка принята» даёт клиенту ссылку ещё до сметы: черновик цен не виден."""
    html = _main(_quote(_tenant(config), _job("new")))
    assert "LED-Leiste" not in html and "435,54" not in html


@pytest.mark.parametrize("config", [{}, WERK])
def test_personal_pages_are_not_stored_and_strangers_get_404(config):
    tenant, job = _tenant(config), _job()
    for response in (_quote(tenant, job), _stand(tenant, job)):
        assert response["Cache-Control"] == "private, no-store"
    for view in (public_views.angebot, public_views.auftrag_status):
        with pytest.raises(Http404):
            view(_req(tenant, "/x/"), token=uuid.uuid4())


# --- термин ----------------------------------------------------------------


def _booking(job, *, days, status="confirmed"):
    start = timezone.now() + timedelta(days=days)
    booking = Booking.objects.create(
        resource=Resource.objects.create(name="Emre"),
        customer=job.customer,
        reference_code=f"T-{uuid.uuid4().hex[:6].upper()}",
        start=start,
        end=start + timedelta(hours=4),
        status=status,
    )
    Job.objects.filter(pk=job.pk).update(booking=booking)
    job.refresh_from_db()


@pytest.mark.parametrize(
    "days,status,visible",
    [(5, "confirmed", True), (-5, "confirmed", False), (5, "cancelled", False)],
)
def test_only_a_live_appointment_is_shown(days, status, visible):
    job = _job()
    _booking(job, days=days, status=status)
    tenant = _tenant(WERK)
    for response in (_quote(tenant, job), _stand(tenant, job)):
        assert ("data-werk-termin" in _main(response)) is visible


# --- ход работы ------------------------------------------------------------


def _log(job, src, dst, minutes):
    event = AuditEvent.objects.create(
        tenant_schema="",
        action="job.custom",
        resource_type="job",
        resource_id=str(job.pk),
        changes={"status": [src, dst]},
    )
    at = timezone.now() - timedelta(minutes=minutes)
    AuditEvent.objects.filter(pk=event.pk).update(created_at=at)


def _steps(job, tenant=None):
    rows = progress.timeline(job, tenant or _tenant(WERK))
    return [(r["label"], "jetzt" if r["current"] else "war" if r["done"] else "") for r in rows]


def test_only_steps_that_happened_are_ticked():
    job = _job("in_arbeit", accepted_at=timezone.now())
    _log(job, "new", "quoted", 90)
    _log(job, "quoted", "accepted", 60)
    _log(job, "accepted", "in_arbeit", 30)
    assert _steps(job) == [
        ("Anfrage", "war"),
        ("Angebot gesendet", "war"),
        ("Beauftragt", "war"),
        ("In Arbeit", "jetzt"),
        ("Erledigt", ""),
    ]


def test_a_step_entered_twice_stands_once_with_its_last_time():
    job = _job("in_arbeit", accepted_at=timezone.now())
    for src, dst, ago in (
        ("new", "quoted", 90),
        ("quoted", "accepted", 80),
        ("accepted", "in_arbeit", 70),
        ("in_arbeit", "teile_bestellt", 60),
        ("teile_bestellt", "in_arbeit", 10),
    ):
        _log(job, src, dst, ago)
    rows = progress.timeline(job, _tenant(WERK))
    names = [r["label"] for r in rows]
    assert names.count("In Arbeit") == 1
    now = next(r for r in rows if r["current"])
    assert now["label"] == "In Arbeit"
    assert timezone.now() - now["at"] < timedelta(minutes=15)


def test_without_a_journal_known_dates_are_used():
    job = _job("accepted", accepted_at=timezone.now())
    rows = progress.timeline(job, _tenant(WERK))
    assert [(r["label"], bool(r["at"])) for r in rows if r["done"] or r["current"]] == [
        ("Anfrage", True),
        ("Angebot gesendet", True),
        ("Beauftragt", True),
    ]


def test_journal_of_another_business_is_not_read():
    job = _job("new", lines=False)
    _log(job, "new", "quoted", 5)
    AuditEvent.objects.update(tenant_schema="fremd")
    assert ("Angebot gesendet", "war") not in _steps(job)


def test_status_page_in_the_new_look():
    job = _job("accepted", accepted_at=timezone.now())
    html = _main(_stand(_tenant(WERK), job))
    assert "data-werk-stand" in html and 'aria-current="step"' in html
    assert "435,54" in html and f"/angebot/{job.public_token}/" in html
    ended = _main(_stand(_tenant(WERK), _job("cancelled")))
    assert "data-werk-step" not in ended and "Storniert" in ended


# --- письмо клиенту (.41) --------------------------------------------------


def _letters():
    return list(Notification.objects.filter(type="job_received"))


def test_letter_has_the_link_and_only_closed_answers(monkeypatch):
    monkeypatch.setattr("apps.promotions.notifications._base_url", lambda s: "https://w.test")
    tenant = _tenant({"form_fields": QUESTIONS})
    _send(
        tenant,
        title="Kauft https://boese.example",
        name="https://boese.example",
        q1="Bad",
        q2="https://boese.example",
        description="https://boese.example",
    )
    (letter,) = _letters()
    job = Job.objects.get()
    assert letter.recipient == "hanna@example.com"
    assert f"https://w.test/auftrag/{job.public_token}/" in letter.payload["body"]
    assert job.reference_code in letter.subject and "Wo?: Bad" in letter.payload["body"]
    # письмо уходит на любой вписанный адрес: чужой текст в нём — рассылка спама от имени бизнеса
    assert "boese" not in letter.payload["body"] + letter.subject


def test_letter_is_switched_off_in_the_cabinet(monkeypatch):
    tenant = _tenant({"notify": {"customer": {"job:received": {"email": False}}}})
    monkeypatch.setattr(notifications, "_tenant", lambda schema: tenant)
    _send(tenant)
    assert _letters() == []


def test_one_address_is_not_flooded():
    tenant = _tenant()
    for _i in range(notifications.RECEIVED_LIMIT + 3):
        _send(tenant)
    assert len(_letters()) == notifications.RECEIVED_LIMIT


def test_no_letter_without_an_address_and_a_failure_keeps_the_request(monkeypatch):
    tenant = _tenant(WERK)
    page = _main(_thanks(tenant, _send(tenant, email="", phone="0170 1234567")))
    assert _letters() == [] and "data-werk-mail" not in page

    def broken(*a, **kw):
        raise RuntimeError("mail")

    monkeypatch.setattr(notifications, "notify", broken)
    assert _send(tenant).status_code == 302
    assert Job.objects.count() == 2


def test_thanks_page_says_that_the_letter_is_on_its_way():
    tenant = _tenant(WERK)
    assert "data-werk-mail" in _main(_thanks(tenant, _send(tenant)))


def test_transitions_still_write_the_journal():
    """Ход работы читает журнал FSM — запись остаётся за `JobSM.apply`."""
    job = _job("new")
    JobSM().apply(job, "quoted")
    assert AuditEvent.objects.filter(
        resource_type="job", resource_id=str(job.pk), changes__status=["new", "quoted"]
    ).exists()


def test_notices_stand_once():
    """Непринятое фото и чужая зона — своей строкой на новой странице, не дважды."""
    from django.contrib import messages

    tenant, job = _tenant(WERK), _job()
    request = _req(tenant, f"/angebot/{job.public_token}/")
    messages.info(request, "Hinweis-xyz")
    html = public_views.angebot(request, token=job.public_token).content.decode()
    assert html.count("Hinweis-xyz") == 1


# --- находки ревью (2027-01-02) ------------------------------------------------------


@pytest.mark.parametrize("status", ["cancelled", "done", "invoiced", "ruf"])
def test_quote_page_says_where_the_job_is(status):
    """Отменённая и выполненная заявка: блок с ценой без кнопок и слов — ничего не объясняет."""
    config = {
        **WERK,
        "statuses": {"job": [{"key": "ruf", "label": "Rückruf X", "role": "cancelled"}]},
    }
    tenant, job = _tenant(config), _job(status, quoted_at=timezone.now())
    html = _main(_quote(tenant, job))
    assert "data-werk-status" in html
    assert str(progress.label(job, tenant)["text"]) in html


@pytest.mark.parametrize("config", [{}, WERK])
@pytest.mark.parametrize("status", ["cancelled", "eigen"])
def test_draft_stays_hidden_after_any_status(config, status):
    """Черновик и после отмены из «new», и в своём шаге до сметы; старая сделка — со строками."""
    tenant = _tenant(config)
    job = _job(status)
    Job.objects.filter(pk=job.pk).update(quoted_at=None)
    _log(job, "new", status, 9)
    job.refresh_from_db()
    for page in (_quote(tenant, job), _stand(tenant, job)):
        assert "LED-Leiste" not in _main(page)
    _log(job, "new", "quoted", 12)
    assert "LED-Leiste" in _main(_quote(tenant, job))


@pytest.mark.parametrize("rate", [19, 0])
@pytest.mark.parametrize("config", [{}, WERK])
def test_small_business_shows_no_vat(config, rate):
    """§ 19 UStG: ставка формы 19 или 0, налога в итоге нет — ни строки, ни «ohne Mehrwertsteuer»."""
    tenant, job = _tenant(config, small_business=True), _job()
    Job.objects.filter(pk=job.pk).update(vat_rate=rate, vat_amount=0, gross=Decimal("366.00"))
    job.refresh_from_db()
    pages = [_quote(tenant, job)] + ([_stand(tenant, job)] if config else [])
    for page in pages:
        html = _main(page)
        assert "366,00" in html and " %:" not in html and "69,54" not in html
        assert "§ 19 UStG" in html and "ohne Mehrwertsteuer" not in html


@pytest.mark.parametrize("status", ["declined", "cancelled"])
def test_no_visit_is_promised_after_the_end(status):
    job = _job(status, quoted_at=timezone.now())
    _booking(job, days=3)
    job.refresh_from_db()
    assert progress.appointment(job, _tenant()) is None


def test_own_step_keeps_the_quote_that_was_sent():
    job = _job("eigen", quoted_at=timezone.now())
    _log(job, "quoted", "eigen", 1)
    done = [r["label"] for r in progress.timeline(job, _tenant()) if r["done"]]
    assert str(dict(Job.STATUSES)["quoted"]) in [str(x) for x in done]


@pytest.mark.parametrize(
    "email", ["a@x.de, b@y.de", "Gratis <v@x.de>", "a@x.de\nBcc: c@z.de", "<script>@x", "ohne-at"]
)
def test_only_one_plain_address_is_taken(email):
    response = _send(_tenant(), email=email)
    assert response.status_code == 422
    assert Job.objects.count() == 0 and Notification.objects.count() == 0


def test_old_bad_address_gets_no_letter():
    job = _job("new")
    type(job.customer).objects.filter(pk=job.customer_id).update(email="a@x.de, b@y.de")
    job.refresh_from_db()
    assert notifications.send_received(job) is False


def test_plus_tag_does_not_multiply_letters():
    sent = []
    for i in range(6):
        job = services.create_job(title="T", name="H", email=f"v+{i}@x.de")
        sent.append(notifications.send_received(job))
    assert sent == [True] * 3 + [False] * 3


@pytest.mark.parametrize(
    "spellings",
    [
        ["opfer@gmail.com", "o.pfer@gmail.com", "op.fer@googlemail.com", "opfer@\uff47mail.com"],
        [
            "opfer@müller.de",
            "opfer@xn--mller-kva.de",
            "opfer@M\u00dcLLER.de",
            "opfer@mü\u00adller.de",
        ],
    ],
)
def test_one_mailbox_is_one_counter(spellings):
    """Предел считает ящик, куда письмо придёт, а не написание адреса."""
    sent = [
        notifications.send_received(services.create_job(title="T", name="H", email=email))
        for email in spellings
    ]
    assert sent == [True] * 3 + [False]


def test_quoted_name_gets_no_letter():
    job = services.create_job(title="T", name="H", email='"opfer"@x.de')
    assert notifications.send_received(job) is False


def test_quote_left_for_an_own_step_stays_visible():
    """В журнале есть только выход из «Angebot»: смету клиенту отправляли."""
    job = _job("eigen")
    _log(job, "quoted", "eigen", 1)
    assert progress.unsent(job, _tenant()) is False


def test_platform_limit_counts_all_sites(monkeypatch):
    monkeypatch.setattr(notifications, "RECEIVED_LIMIT", 100)
    sent = []
    for _i in range(8):
        sent.append(
            notifications.send_received(services.create_job(title="T", name="H", email="v@x.de"))
        )
    assert sent.count(True) == notifications.RECEIVED_LIMIT_PLATFORM


def test_letter_that_failed_is_not_promised():
    job = _job("new")
    notifications.send_received(job)
    Notification.objects.update(status="failed")
    assert notifications.send_received(job) is False


def test_letter_answers_are_in_the_language_of_the_letter():
    job = services.create_job(
        title="T",
        name="H",
        email="v@x.de",
        custom_answers={"q1": {"label": "Notfall?", "value": "1", "type": "bool"}},
    )
    with translation.override("tr"):
        assert notifications.send_received(job)
    body = Notification.objects.get(type__contains="received").payload["body"]
    assert "Evet" not in body and "Notfall?" in body


def test_late_reload_says_the_request_has_arrived():
    """Кука вышла или запрещена: пустая форма без слов дала бы вторую такую же заявку."""
    html = public_views.anfrage(_req(_tenant(WERK), "/anfrage/?danke=1")).content.decode()
    assert "Dann ist sie angekommen" in html


def test_new_request_forgets_the_previous_one():
    response = public_views.anfrage(_req(_tenant(WERK), "/anfrage/", cookies={"sa_anfrage": "x"}))
    assert response.cookies["sa_anfrage"]["max-age"] == 0
