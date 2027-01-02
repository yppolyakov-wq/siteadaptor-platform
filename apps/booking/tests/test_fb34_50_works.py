"""FB-34.50.31: «Arbeiten» — без согласия снимка нет ни в базе, ни на сайте; отозвали — файла нет."""

import datetime as dt
import io
import re

import pytest
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import RequestFactory
from django.utils import timezone
from PIL import Image

from apps.booking import views_works, works
from apps.booking.models import Resource, Service, ServiceVariant, Work
from apps.core.models import MediaAsset
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant():
    return TenantFactory(business_type="friseur")


@pytest.fixture
def service():
    return Service.objects.create(name="Balayage", duration_minutes=180, price_cents=14900)


def _owner():
    from django.contrib.auth import get_user_model

    from apps.core.models import Membership

    user = get_user_model().objects.create_user(username="chef", email="chef@t.de", password="x")
    Membership.objects.create(user=user, role=Membership.ROLE_OWNER)
    return user


def _png():
    out = io.BytesIO()
    Image.new("RGB", (40, 30), "#a33").save(out, "PNG")
    return SimpleUploadedFile("kupfer.png", out.getvalue(), content_type="image/png")


def _call(view, tenant, user, data=None, **kwargs):
    rf = RequestFactory()
    request = rf.get("/") if data is None else rf.post("/", data)
    request.user, request.tenant, request.session = user, tenant, {}
    request._messages = FallbackStorage(request)
    return view(request, **kwargs)


def _data(service, **extra):
    data = {"title": "Kupfer im Verlauf", "offer": str(service.pk), "is_active": "1"}
    return {**data, "consent": "written", "consent_on": "2026-12-01", **extra}


def _work(service, **extra):
    values = {"title": "Kupfer", "service": service, "photo": {"url": "/media/works/a.webp"}}
    return Work.objects.create(**{**values, "consent": Work.CONSENT_NO_PERSON, **extra})


def test_saved_with_consent_and_shown(tenant, service, admin_user):
    master = Resource.objects.create(name="Fenja", type=Resource.TYPE_STAFF)
    variant = ServiceVariant.objects.create(service=service, name="Lang")
    data = _data(service, offer=f"{service.pk}:{variant.pk}", resource=str(master.pk))
    answer = _call(views_works.work_new, tenant, admin_user, {**data, "photo": _png()})
    assert answer.status_code == 302
    work = works.visible().get()
    assert (work.variant, work.resource, work.with_variant) == (variant, master, True)
    assert work.consent_on == dt.date(2026, 12, 1)
    assert work.photo["path"].startswith("works/") or "/works/" in work.photo["path"]
    default_storage.delete(work.photo["path"])


@pytest.mark.parametrize(
    "extra, field",
    [
        ({"consent": ""}, "consent"),
        ({"consent": "ja"}, "consent"),
        ({"consent_on": ""}, "consent_on"),
        ({"consent_on": "2999-01-01"}, "consent_on"),
        ({"offer": ""}, "offer"),
        ({"offer": "x:y"}, "offer"),
        ({"resource": "x"}, "resource"),
        ({"title": "  "}, "title"),
        ({"title": "x" * 121}, "title"),
        ({"sort_order": "1000"}, "sort_order"),
        ({"sort_order": "²"}, "sort_order"),
        ({"sort_order": "1" * 5000}, "sort_order"),
        ({"consent_on": "0001-01-01"}, "consent_on"),
        ({"text": "x" * 501}, "text"),
        ({"title_en": "x" * 121}, "i18n"),
    ],
)
def test_without_consent_or_service_nothing_is_stored(tenant, service, admin_user, extra, field):
    data = {**_data(service), **extra}
    assert field in works.parse(data)[1]
    answer = _call(views_works.work_new, tenant, admin_user, {**data, "photo": _png()})
    assert answer.status_code == 422
    page = answer.content.decode()
    assert f'id="work-{field}-err" data-field-error' in page
    if field != "i18n":
        assert re.search(rf'aria-describedby="[^"]*\bwork-{field}-err"', page)
        assert page.count(" autofocus") == 1
    assert not Work.objects.exists() and not MediaAsset.objects.exists()


def test_today_is_a_valid_day_of_consent(service):
    today = timezone.localdate().isoformat()
    assert not works.parse(_data(service, consent_on=today))[1]


def test_unreadable_picture_is_an_error(tenant, service, admin_user):
    bad = SimpleUploadedFile("x.png", b"not an image", content_type="image/png")
    answer = _call(views_works.work_new, tenant, admin_user, {**_data(service), "photo": bad})
    assert answer.status_code == 422 and not Work.objects.exists()


def test_database_refuses_written_consent_without_a_day(service):
    with pytest.raises(IntegrityError), transaction.atomic():
        _work(service, consent=Work.CONSENT_WRITTEN)
    with pytest.raises(IntegrityError), transaction.atomic():
        _work(service, consent="")


def test_variant_of_another_service_is_refused(service):
    other = Service.objects.create(name="Schnitt", duration_minutes=45)
    variant = ServiceVariant.objects.create(service=other, name="Lang")
    assert "offer" in works.parse(_data(service, offer=f"{service.pk}:{variant.pk}"))[1]


def test_lost_service_or_variant_hides_the_work(service):
    variant = ServiceVariant.objects.create(service=service, name="Lang")
    work = _work(service, variant=variant, with_variant=True)
    plain = _work(service)
    assert set(works.visible()) == {work, plain}
    variant.delete()
    work.refresh_from_db()
    assert list(works.visible()) == [plain] and works.hidden_reason(work)
    service.is_active = False
    service.save()
    assert not works.visible().exists()
    service.delete()
    plain.refresh_from_db()
    assert not works.visible().exists() and works.hidden_reason(plain)


@pytest.mark.parametrize("change", [{"is_active": False}, {"photo": {}}, {"photo": {"url": ""}}])
def test_list_and_site_agree_about_what_is_hidden(service, change):
    work = _work(service, **change)
    assert works.hidden_reason(work)
    assert not works.visible().exists()


def test_edit_keeps_the_picture(tenant, service, admin_user):
    work = _work(service, title_i18n={"en": "Copper"})
    data = {**_data(service, title="Neu"), "photo": _png(), "title_en": "New"}
    assert _call(views_works.work_edit, tenant, admin_user, data, pk=work.pk).status_code == 302
    work.refresh_from_db()
    assert work.title == "Neu" and work.photo == {"url": "/media/works/a.webp"}
    assert work.title_localized("en") == "New"


def test_failed_form_keeps_translations(tenant, service, admin_user):
    data = {**_data(service, title=""), "title_en": "Typed already"}
    page = _call(views_works.work_new, tenant, admin_user, data).content.decode()
    assert "Typed already" in page


def test_delete_removes_record_and_file(
    tenant, service, admin_user, django_capture_on_commit_callbacks
):
    _call(views_works.work_new, tenant, admin_user, {**_data(service), "photo": _png()})
    work = Work.objects.get()
    path = work.photo["path"]
    assert default_storage.exists(path)
    answer = _call(views_works.work_delete, tenant, admin_user, {}, pk=work.pk)
    assert answer.status_code == 302 and not Work.objects.exists()
    assert not default_storage.exists(path)


def test_delete_says_when_the_file_stays(tenant, service, admin_user, monkeypatch):
    def broken(ref):
        raise OSError("storage")

    monkeypatch.setattr("apps.catalog.images.delete_stored_image", broken)
    work = _work(service, photo={"url": "/media/works/a.webp", "path": "works/a.webp"})
    assert works.delete(work) is False
    assert not Work.objects.exists()


def test_library_knows_the_file_is_in_use(service):
    from apps.core import media_registry

    _work(service, photo={"url": "/media/works/abc123.webp", "path": "works/abc123.webp"})
    assert media_registry.is_path_used("works/abc123.webp")


def test_list_page(tenant, service, admin_user):
    _work(service)
    _work(service, title="Weg", is_active=False)
    page = _call(views_works.work_list, tenant, admin_user).content.decode()
    assert "Kupfer" in page and "ausgeblendet" in page


def test_picture_loses_place_and_phone(tenant, service, admin_user):
    exif = Image.Exif()
    exif[0x010F] = "Phone"
    exif.get_ifd(0x8825)[1] = "N"
    out = io.BytesIO()
    Image.new("RGB", (40, 30), "#a33").save(out, "JPEG", exif=exif)
    assert b"Exif" in out.getvalue()
    photo = SimpleUploadedFile("braut.jpg", out.getvalue(), content_type="image/jpeg")
    _call(views_works.work_new, tenant, admin_user, {**_data(service), "photo": photo})
    path = Work.objects.get().photo["path"]
    with default_storage.open(path) as saved:
        assert not dict(Image.open(saved).getexif())
    default_storage.delete(path)


def test_picture_is_not_offered_for_other_pages(tenant, service, admin_user):
    """Копия на другой странице пережила бы отзыв согласия."""
    import json

    from apps.core import page_images
    from apps.core.content_page_views import page_media_list

    for folder in ("works", "pages"):
        MediaAsset.objects.create(
            path=f"{folder}/a.webp",
            url=f"/media/{folder}/a.webp",
            folder=folder,
            mime_type="image/webp",
        )
    answer = _call(page_media_list, tenant, _owner())
    assert [i["url"] for i in json.loads(answer.content)["items"]] == ["/media/pages/a.webp"]
    with pytest.raises(page_images.CropError):
        page_images.crop_page_image("/media/works/a.webp", (0, 0, 1, 1))


def test_deleting_needs_the_right_to_delete():
    from apps.core import view_perms

    assert "sortiment.delete" in str(view_perms.RULES["booking:work-delete"])


def test_failed_record_leaves_no_picture(tenant, service, admin_user, monkeypatch):
    from django.db import DatabaseError

    saved = []
    store = works.store_photo
    monkeypatch.setattr(works, "store_photo", lambda f: saved.append(store(f)) or saved[0])

    def broken(self, *args, **kwargs):
        raise DatabaseError

    monkeypatch.setattr(Work, "save", broken)
    with pytest.raises(DatabaseError):
        _call(views_works.work_new, tenant, admin_user, {**_data(service), "photo": _png()})
    assert not default_storage.exists(saved[0]["path"]) and not MediaAsset.objects.exists()


def test_broken_storage_is_not_blamed_on_the_picture(tenant, service, admin_user, monkeypatch):
    def broken(uploaded):
        raise OSError("storage")

    monkeypatch.setattr(works, "store_photo", broken)
    answer = _call(views_works.work_new, tenant, admin_user, {**_data(service), "photo": _png()})
    assert answer.status_code == 422 and "nicht speichern" in answer.content.decode()


def test_gone_master_is_not_named(service):
    fenja = Resource.objects.create(name="Fenja", type=Resource.TYPE_STAFF)
    work = _work(service, resource=fenja)
    assert works.master(work) == fenja
    fenja.is_active = False
    assert works.master(work) is None and works.visible().get() == work


def test_edit_keeps_master_whose_kind_changed(service):
    room = Resource.objects.create(name="Fenja", type=Resource.TYPE_STAFF)
    work = _work(service, resource=room)
    Resource.objects.filter(pk=room.pk).update(type=Resource.TYPE_TABLE)
    values, errors = works.parse(_data(service, resource=str(room.pk)), work)
    assert not errors and values["resource"] == room


def test_typed_date_survives_a_missing_answer(service):
    values, errors = works.parse(_data(service, consent=""))
    assert "consent" in errors and values["consent_on"] == dt.date(2026, 12, 1)
