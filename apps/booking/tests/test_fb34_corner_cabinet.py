"""FB-34.47.2 · вкладка «Tisch»: фото и описание уголка — в готовой форме страницы ресурса."""

import io

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.booking import views_resources as vr
from apps.booking.models import Resource
from apps.booking.tests.test_d3_resource_page import _req, _staff
from apps.core.tests.form_post import form_post

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _setup(settings, tmp_path):
    settings.ROOT_URLCONF = "config.urls_tenant"
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def sofa():
    return Resource.objects.create(
        name="Das Sofa",
        type=Resource.TYPE_TABLE,
        seats=5,
        zone="Drinnen",
        bio="<p>Gut für Kinder.</p>",
        bio_i18n={"en": "<p>Good for kids.</p>"},
        photo={"url": "/media/alt.jpg"},
    )


def _send(table, **data):
    data = {"action": "resource_update", "resource": str(table.pk), "tab": "tisch", **data}
    req = _req("post", data)
    response = vr.resource_edit.__wrapped__(req, pk=table.pk)
    assert response.status_code == 302
    table.refresh_from_db()
    return [str(m) for m in get_messages(req)]


def _picture():
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (40, 30), "olive").save(out, "JPEG")
    return SimpleUploadedFile("ecke.jpg", out.getvalue(), "image/jpeg")


def test_page_round_trip_changes_nothing(sofa):
    html = vr.resource_edit.__wrapped__(_req(), pk=sofa.pk).content.decode()
    data, _parser = form_post(html, "resource-form")
    assert data["bio"] == [sofa.bio] and data["bio_en"] == ["<p>Good for kids.</p>"]
    _send(sofa, **{k: v for k, v in data.items() if k not in ("action", "resource", "tab")})
    assert sofa.bio == "<p>Gut für Kinder.</p>" and sofa.photo == {"url": "/media/alt.jpg"}
    assert sofa.bio_i18n == {"en": "<p>Good for kids.</p>"} and sofa.seats == 5


def test_tab_opened_before_the_release_wipes_nothing(sofa):
    _send(sofa, tisch_present="1", seats="6", zone="Drinnen")
    assert sofa.seats == 6 and sofa.bio and sofa.photo and sofa.bio_i18n


def test_description_is_cleaned_in_every_language(sofa):
    _send(
        sofa,
        ecke_present="1",
        bio="<p>Ruhig</p><script>alert(1)</script>",
        bio_en='<p onclick="x()">Quiet</p>',
    )
    assert "script" not in sofa.bio and "Ruhig" in sofa.bio
    assert sofa.bio_i18n["en"] == "<p>Quiet</p>"


def test_endless_text_is_refused_not_cut(sofa):
    said = _send(sofa, ecke_present="1", bio="x" * 10001)
    assert "höchstens" in said[0] and sofa.bio == "<p>Gut für Kinder.</p>"


def test_broken_picture_keeps_the_rest(sofa):
    bad = SimpleUploadedFile("ecke.jpg", b"kein Bild", "image/jpeg")
    said = _send(
        sofa,
        tisch_present="1",
        ecke_present="1",
        seats="7",
        zone="Hof",
        bio="<p>Neu</p>",
        photo=bad,
    )
    assert sofa.bio == "<p>Neu</p>" and sofa.seats == 7
    assert sofa.photo == {"url": "/media/alt.jpg"}
    assert any("Foto" in s for s in said)


def test_new_picture_lands_and_can_be_removed(sofa):
    _send(sofa, ecke_present="1", bio=sofa.bio, photo=_picture())
    assert sofa.photo["url"] != "/media/alt.jpg" and "tables" in sofa.photo["path"]
    _send(sofa, ecke_present="1", bio=sofa.bio, remove_photo="1")
    assert sofa.photo == {}


def test_staff_page_does_not_know_the_corner():
    staff = _staff(bio="Meisterin")
    _send(staff, ecke_present="1", bio="fremd")
    assert staff.bio == "Meisterin"


def test_saving_a_table_refreshes_the_cached_site(
    sofa, monkeypatch, django_capture_on_commit_callbacks
):
    seen = []
    monkeypatch.setattr("apps.core.pagecache.bump_storefront_cache", seen.append)
    with django_capture_on_commit_callbacks(execute=True):
        _send(sofa, ecke_present="1", bio="<p>Neu</p>")
    assert len(seen) == 1


def test_switching_a_table_off_refreshes_the_cached_site(
    sofa, monkeypatch, django_capture_on_commit_callbacks
):
    """Выключенный уголок уходит с главной сразу — не только мастер (`test_fb34_50_team.py`)."""
    seen = []
    monkeypatch.setattr("apps.booking.views._bump_storefront", lambda request: seen.append(1))
    with django_capture_on_commit_callbacks(execute=True):
        vr.dispatch(_req("post", {"resource": str(sofa.pk)}), "toggle")
    sofa.refresh_from_db()
    assert not sofa.is_active and seen
