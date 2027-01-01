"""FB-34.70.1: данные клиента не пропадают. Ход работы виден на своих статусах мастерской,
отказ заявки возвращает введённое, о непринятом фото сказано словами."""

import io
import re
import uuid

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from django.utils import translation
from PIL import Image

from apps.jobs import progress, public_views, services, status_presets
from apps.jobs.models import Job, JobPhoto
from apps.notifications.models import Notification
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

#: форма заявки: вопросы «выбор», «да/нет» и обязательный текст
FIELDS = {
    "anfrage": {
        "custom": [
            {"id": "q1", "type": "choice", "label": "Wo?", "options": ["Küche", "Bad"]},
            {"id": "q2", "type": "bool", "label": "Eilig?"},
            {"id": "q3", "type": "text", "label": "Etage?", "mode": "req"},
        ],
        "next_id": 3,
    }
}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant(config=None, **kwargs):
    kwargs.setdefault("business_type", "werkstatt")
    site, _ = status_presets.merge(config or {}, "werkstatt")
    return TenantFactory.build(
        disabled_modules=[], site_config=site, contact_email="o@example.com", **kwargs
    )


def _req(tenant, data=None, path="/anfrage/", method="post", ip=""):
    request = getattr(RequestFactory(), method)(path, data or {})
    request.META["REMOTE_ADDR"] = (
        ip or f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}"
    )
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant
    return request


def _jpg(name="ok.jpg", size=(40, 30)):
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, format="JPEG")
    return SimpleUploadedFile(name, out.getvalue(), content_type="image/jpeg")


def _big(name="gross.jpg"):
    """Настоящий JPEG больше предела: хвост после конца кадра, как у фото с телефона."""
    return SimpleUploadedFile(name, _jpg().read() + b"\0" * (6 * 1024 * 1024))


def _html(response):
    return response.content.decode()


def _tag(body, name, kind="input"):
    found = re.search(rf'<{kind}[^>]*name="{name}"[^>]*>', body)
    assert found, name
    return found.group(0)


# --- ход работы ---------------------------------------------------------------------


def _job(status, **kwargs):
    job = services.create_job(title="Bremse", name="Kunde", email="k@example.com", **kwargs)
    Job.objects.filter(pk=job.pk).update(status=status)
    job.refresh_from_db()
    return job


def _steps(job, tenant):
    return [(str(s["label"]), s["done"], s["current"]) for s in progress.steps(job, tenant)]


@pytest.mark.parametrize(
    "status,label",
    [
        ("in_arbeit", "In Arbeit"),
        ("teile_bestellt", "Teile bestellt"),
        ("abholbereit", "Abholbereit"),
    ],
)
def test_own_status_is_the_current_step(status, label):
    tenant = _tenant()
    steps = _steps(_job(status), tenant)
    assert [s[0] for s in steps if s[2]] == [label]
    at = [s[0] for s in steps].index(label)
    assert all(s[1] for s in steps[:at]) and not any(s[1] for s in steps[at:])
    assert steps[at - 1][0] == "Beauftragt" and steps[at + 1][0] == "Erledigt"


@pytest.mark.parametrize("status", ["in_arbeit", "teile_bestellt", "abholbereit"])
def test_client_pages_never_show_the_code(status):
    tenant, job = _tenant(), _job(status)
    for view in (public_views.auftrag_status, public_views.angebot):
        body = _html(view(_req(tenant, method="get", path="/x/"), token=job.public_token))
        assert status not in body
        assert dict(teile_bestellt="Teile bestellt", in_arbeit="In Arbeit").get(
            status, "Abholbereit"
        ) in re.sub(r"<[^>]+>", " ", body)


def test_accepted_quote_stays_accepted_while_working():
    """Смета принята, мастер работает: «принято» и отказ от договора не пропадают."""
    tenant, job = _tenant(), _job("in_arbeit")
    path = f"/angebot/{job.public_token}/"
    body = _html(public_views.angebot(_req(tenant, method="get", path=path), job.public_token))
    assert "Sie haben dieses Angebot angenommen" in body


def test_own_step_before_the_quote_does_not_claim_an_order():
    """Свой шаг сразу после заявки («Prüfung») не отмечает «Angebot» и «Beauftragt» сделанными."""
    from apps.core.status_registry import def_from_role

    tenant = _tenant(
        {
            "status_defs": {"job": [def_from_role("pruefung", "Prüfung", "active", kind="job")]},
            "status_edges": {"job": [{"src": "new", "dst": "pruefung"}]},
        }
    )
    job = _job("pruefung")
    steps = _steps(job, tenant)
    assert [s[0] for s in steps if s[1]] == ["Anfrage"]
    assert steps[1] == ("Prüfung", False, True)
    body = _html(
        public_views.angebot(_req(tenant, method="get", path="/angebot/x/"), job.public_token)
    )
    assert "Sie haben dieses Angebot angenommen" not in body


def test_own_cancelled_status_ends_the_path():
    from apps.core.status_registry import def_from_role

    tenant = _tenant(
        {
            "status_defs": {
                "job": [def_from_role("geplatzt", "Geplatzt", "cancelled", kind="job")]
            },
            "status_edges": {"job": [{"src": "accepted", "dst": "geplatzt"}]},
        }
    )
    job = _job("geplatzt")
    request = _req(tenant, method="get", path="/auftrag/x/")
    body = _html(public_views.auftrag_status(request, token=job.public_token))
    assert "Geplatzt" in body and "<ol" not in body


def test_removed_own_status_is_neutral():
    """Владелец удалил свой статус, заявка в нём осталась: нейтральные слова вместо кода."""
    tenant, job = TenantFactory.build(disabled_modules=[], site_config={}), _job("in_arbeit")
    steps = _steps(job, tenant)
    assert ("In Bearbeitung", False, True) in steps
    request = _req(tenant, method="get", path="/auftrag/x/")
    assert "in_arbeit" not in _html(public_views.auftrag_status(request, token=job.public_token))


@pytest.mark.parametrize("status", ["new", "quoted", "accepted", "done", "invoiced"])
def test_builtin_path_is_unchanged(status):
    labels = [str(label) for code, label in Job.STATUSES if code in progress.FLOW]
    at = progress.FLOW.index(status)
    assert _steps(_job(status), _tenant()) == [
        (label, i < at, i == at) for i, label in enumerate(labels)
    ]


def test_own_label_carries_its_language():
    tenant, job = _tenant(), _job("in_arbeit")
    with translation.override("ru"):
        request = _req(tenant, method="get", path="/auftrag/x/")
        body = _html(public_views.auftrag_status(request, token=job.public_token))
    assert re.search(r'<span lang="de"[^>]*>In Arbeit</span>', body)


# --- отказ возвращает введённое -----------------------------------------------------

FULL = {
    "title": "Bad sanieren",
    "name": "Frau <b>Kunde</b>",
    "email": "k@example.com",
    "phone": "0761 1",
    "description": "Zeile 1\nZeile 2 & mehr",
    "site_address": "Weg 3",
    "site_plz": "79100",
    "vehicle": "VW Golf",
    "vehicle_plate": "FR-A 1",
    "vehicle_hsn": "0603",
    "vehicle_tsn": "BNV",
    "q1": "Bad",
    "q2": "1",
}


def _full_tenant(**modes):
    fields = {"anfrage": {**FIELDS["anfrage"], "mode": modes}}
    return _tenant(
        {"form_fields": fields, "jobs_vehicle": True},
        service_area_plz="79100",
        delivery_enabled=True,
    )


def _assert_kept(body):
    for name in ("title", "email", "phone", "site_address", "vehicle", "vehicle_plate"):
        assert f'value="{FULL[name]}"' in _tag(body, name), name
    assert "Frau &lt;b&gt;Kunde" in _tag(body, "name") and "<b>Kunde" not in body
    for name in ("vehicle_hsn", "vehicle_tsn", "site_plz"):
        assert f'value="{FULL[name]}"' in _tag(body, name), name
    assert "Zeile 1\nZeile 2 &amp; mehr</textarea>" in body
    assert re.search(r'<option value="Bad"[^>]* selected>', body)
    assert " checked" in _tag(body, "q2")


def test_refused_form_keeps_everything_and_names_the_gap():
    response = public_views.anfrage(_req(_full_tenant(), {**FULL, "fulfillment": "pickup"}))
    body = _html(response)
    assert response.status_code == 422 and not Job.objects.exists()
    _assert_kept(body)
    assert " checked" in re.search(r'<input[^>]*value="pickup"[^>]*>', body).group(0)
    assert " checked" not in re.search(r'<input[^>]*value="delivery"[^>]*>', body).group(0)
    gap = _tag(body, "q3")
    assert 'aria-invalid="true"' in gap and " autofocus" in gap
    form = body[body.index('action="/anfrage/"') : body.index('name="photos"')]
    assert form.count(" autofocus") == 1
    assert 'role="alert"' in body
    assert response["Cache-Control"] == "private, no-store"


@pytest.mark.parametrize("empty", ["title", "name"])
def test_missing_name_or_subject_keeps_the_rest(empty):
    response = public_views.anfrage(_req(_full_tenant(), {**FULL, "q3": "2", empty: " "}))
    body = _html(response)
    assert response.status_code == 422 and not Job.objects.exists()
    assert "Zeile 2 &amp; mehr</textarea>" in body
    assert 'aria-invalid="true"' in _tag(body, empty) and " autofocus" in _tag(body, empty)


def test_missing_contact_marks_both_ways():
    data = {**FULL, "q3": "2", "email": "", "phone": ""}
    body = _html(public_views.anfrage(_req(_full_tenant(), data)))
    for name in ("email", "phone"):
        tag = _tag(body, name)
        error_id = re.search(r'aria-describedby="([^"]+)"', tag).group(1)
        assert 'aria-invalid="true"' in tag and f'id="{error_id}"' in body


def test_too_many_requests_keep_the_text():
    tenant, ip = _full_tenant(), "10.9.8.7"
    for _ in range(public_views.RL_LIMIT):
        public_views.anfrage(_req(tenant, {**FULL}, ip=ip))
    response = public_views.anfrage(_req(tenant, {**FULL, "q3": "2"}, ip=ip))
    assert response.status_code == 429 and not Job.objects.exists()
    _assert_kept(_html(response))


def test_portal_channel_survives_the_refusal():
    body = _html(public_views.anfrage(_req(_full_tenant(), {**FULL, "ch": "instagram"})))
    assert 'value="instagram"' in _tag(body, "ch")


def test_clean_form_has_no_error_marks():
    body = _html(public_views.anfrage(_req(_full_tenant(), method="get")))
    form = body[body.index('action="/anfrage/"') : body.index('name="photos"')]
    assert "aria-invalid" not in form and " autofocus" not in form


# --- фото ---------------------------------------------------------------------------


def _send(tenant, photos, **extra):
    data = {**FULL, "q3": "2", "photos": photos, **extra}
    request = _req(tenant, data)
    return request, public_views.anfrage(request)


def _messages(request):
    return " | ".join(str(m) for m in request._messages)


def test_lost_photos_are_named_after_sending():
    bad = SimpleUploadedFile("notiz.txt", b"kein Bild")
    request, response = _send(_full_tenant(), [_jpg(), _big(), bad])
    assert response.status_code == 302
    job = Job.objects.get()
    assert job.photos.count() == 1
    text = _messages(request)
    assert "1 von 3" in text and "gross.jpg" in text and "notiz.txt" in text and "5 MB" in text


def test_sixth_photo_is_named():
    request, _response = _send(_full_tenant(), [_jpg(f"f{i}.jpg") for i in range(1, 7)])
    assert Job.objects.get().photos.count() == services.MAX_PHOTOS
    assert "5 von 6" in _messages(request) and "f6.jpg" in _messages(request)


def test_all_photos_fine_says_nothing_about_photos():
    request, _response = _send(_full_tenant(), [_jpg(), _jpg("b.jpg")])
    assert "Fotos" not in _messages(request)


def test_required_photo_that_cannot_be_kept_refuses_before_the_record():
    _request, response = _send(_full_tenant(photos="req"), [_big()])
    body = _html(response)
    assert response.status_code == 422 and not Job.objects.exists()
    assert not Notification.objects.exists()
    _assert_kept(body)
    assert "gross.jpg" in body and "5 MB" in body
    assert 'aria-invalid="true"' in _tag(body, "photos")


def test_refusal_asks_to_pick_the_photos_again():
    """Браузер файлы не возвращает: человек не должен думать, что фото уже приложены."""
    tenant = _full_tenant()
    body = _html(public_views.anfrage(_req(tenant, {**FULL, "photos": [_jpg()]})))
    assert "data-photos-again" in body
    assert "data-photos-again" not in _html(public_views.anfrage(_req(tenant, {**FULL})))


def test_photo_name_is_escaped_and_short():
    name = "<img src=x>" + "a" * 300 + ".jpg"
    request, _response = _send(_full_tenant(photos="req"), [_big(name)])
    body = _html(_response)
    assert "<img src=x>" not in body and "a" * 200 not in body


def test_storage_failure_keeps_the_request_and_tells(monkeypatch):
    """Хранилище не ответило: заявка и письмо владельцу есть, о фото сказано, в журнале — след."""

    def _boom(**_kwargs):
        raise OSError("storage down")

    mails = []
    monkeypatch.setattr(JobPhoto.objects, "create", _boom)
    monkeypatch.setattr(public_views, "enqueue_job_email", lambda job, event: mails.append(event))
    request, response = _send(_full_tenant(), [_jpg()])
    assert response.status_code == 302 and Job.objects.count() == 1
    assert mails == ["new"]
    assert "0 von 1" in _messages(request)


def test_cabinet_new_request_names_lost_photos(django_user_model):
    from apps.jobs import views

    request = _req(_full_tenant(), {"title": "T", "name": "N", "photos": [_jpg(), _big()]})
    request.user = django_user_model(username="o", is_active=True)
    views.job_new.__wrapped__(request)
    assert Job.objects.get().photos.count() == 1
    assert "1 von 2" in _messages(request) and "gross.jpg" in _messages(request)
