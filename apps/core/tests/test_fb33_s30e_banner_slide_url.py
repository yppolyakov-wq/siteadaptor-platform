"""FB-33 30e (§7.1 пп. 3–4, ревью 30-ABR security HIGH-2): писатели адреса фото баннеров библиотеки
и слайдов `heroes[]` — под единым правилом `siteconfig.keep_photo_url`/`photo_url_ok`.

Новый внешний адрес — отказ «Ungültige URL.» (баннер не пишется); сохранённый раньше внешний адрес
без изменений — не трогаем (как 30d); перенос сохранённых слайдов/блоков в библиотеку
(`legacy_key`) — сохранённые данные, правило записи их не режет. Поле адреса слайда
`hero_s_image_url` шаблоном не выводится — ветка снята: подделанный POST адрес не пишет."""

import io
import logging
import re

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.core import banner_views, banners, views
from apps.core.models import Banner, MediaAsset
from apps.core.tests.test_fb30_banner_form import _owner, _tenant
from apps.core.tests.test_home_builder import _request
from apps.core.tests.test_m21_6_content_pages import _req
from apps.tenants import siteconfig
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db

_EVIL = "https://evil.test/pixel.gif"


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _post(view, tenant, data, **kw):
    req = _req("/x/", method="post", data=data, user=_owner(), tenant=tenant)
    return view(req, **kw)


def _form(**extra):
    return {"b_present": "1", "b_title": "Herbst", "b_text": "", **extra}


# --- писатель: banners.clean_fields / create / update --------------------------------------


def test_owner_write_refuses_a_foreign_https_address():
    with pytest.raises(ValueError, match="url"):
        banners.clean_fields({"title": "H", "image": {"url": _EVIL}}, stored_url="")


def test_owner_write_keeps_the_unchanged_saved_foreign_address():
    out = banners.clean_fields({"title": "H", "image": {"url": _EVIL}}, stored_url=_EVIL)
    assert out["image"]["url"] == _EVIL


def test_owner_write_accepts_an_own_media_path():
    out = banners.clean_fields({"title": "H", "image": {"url": "/media/hero/a.jpg"}}, stored_url="")
    assert out["image"]["url"] == "/media/hero/a.jpg"


def test_update_refuses_a_new_foreign_address_and_keeps_the_record():
    b = banners.create({"title": "H", "image": {"url": "/media/hero/a.jpg"}})
    with pytest.raises(ValueError, match="url"):
        banners.update(b, {"title": "H", "image": {"url": _EVIL}})
    assert Banner.objects.get(pk=b.pk).image["url"] == "/media/hero/a.jpg"


def test_transfer_of_saved_slides_keeps_a_saved_foreign_address():
    """Перенос `heroes[]`/C-блоков в библиотеку — сохранённые данные (решение §3 п.5 29c)."""
    b = banners.create({"title": "H", "image": {"url": _EVIL}}, legacy_key="heroes:0")
    assert b.image["url"] == _EVIL


# --- экран «Website › Banner» -------------------------------------------------------------


def test_banner_form_refuses_a_new_foreign_address_with_a_message():
    tenant = _tenant()
    b = banners.create({"title": "Herbst", "image": {"url": "/media/hero/a.jpg"}})
    resp = _post(banner_views.banner_edit, tenant, _form(b_image_url=_EVIL), pk=b.pk)
    assert resp.status_code == 200
    assert siteconfig.photo_url_note() in resp.content.decode()
    assert Banner.objects.get(pk=b.pk).image["url"] == "/media/hero/a.jpg"


def test_new_banner_with_a_foreign_address_is_not_created():
    tenant = _tenant()
    resp = _post(banner_views.banner_new, tenant, _form(b_image_url=_EVIL))
    assert resp.status_code == 200
    assert siteconfig.photo_url_note() in resp.content.decode()
    assert not Banner.objects.exists()


def test_banner_form_keeps_a_saved_foreign_address_when_not_changed():
    tenant = _tenant()
    b = banners.create({"title": "Herbst", "image": {"url": _EVIL}}, legacy_key="heroes:0")
    resp = _post(
        banner_views.banner_edit, tenant, _form(b_title="Winter", b_image_url=_EVIL), pk=b.pk
    )
    assert resp.status_code == 302
    b.refresh_from_db()
    assert (b.title, b.image["url"]) == ("Winter", _EVIL)


def test_banner_form_accepts_an_own_media_path():
    tenant = _tenant()
    b = banners.create({"title": "Herbst"})
    resp = _post(banner_views.banner_edit, tenant, _form(b_image_url="/media/hero/b.jpg"), pk=b.pk)
    assert resp.status_code == 302
    assert Banner.objects.get(pk=b.pk).image["url"] == "/media/hero/b.jpg"


# --- слайды heroes[] (Studio «Startseite») ------------------------------------------------


def _slides(tenant):
    return siteconfig.normalize(Tenant.objects.get(pk=tenant.pk).site_config)["heroes"]


def test_forged_slide_address_is_not_written():
    tenant = _tenant()
    req = _request(
        "post",
        "/dashboard/site/home/",
        {
            "action": "save_hero_slide",
            "slide_index": "",
            "hero_s_title": "Sommer",
            "hero_s_image_url": _EVIL,
        },
        tenant,
    )
    assert views.home_builder_view(req).status_code == 302
    slides = _slides(tenant)
    assert slides and slides[0]["title"] == "Sommer"
    assert slides[0]["image"] == ""


def test_forged_slide_address_keeps_the_saved_photo_of_the_slide():
    tenant = _tenant(heroes=[{"title": "A", "image": "/media/hero/a.jpg"}])
    req = _request(
        "post",
        "/dashboard/site/home/",
        {
            "action": "save_hero_slide",
            "slide_index": "0",
            "hero_s_title": "B",
            "hero_s_image_url": _EVIL,
        },
        tenant,
    )
    assert views.home_builder_view(req).status_code == 302
    assert _slides(tenant)[0]["image"] == "/media/hero/a.jpg"


# --- 31f: превью после отказа (C-L1), файл отклонённой формы (C-L7, C-L8) ------------------


@pytest.fixture
def media(settings, tmp_path):
    """Своё файловое хранилище на тест (в `test.py` место задано в `STORAGES`)."""
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {"location": str(tmp_path)},
        },
    }
    settings.MEDIA_ROOT = str(tmp_path)
    return tmp_path


def _png(name="neu.png"):
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buf, "PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


def _files(media):
    return sorted(p.relative_to(media).as_posix() for p in media.rglob("*") if p.is_file())


def _saved_photo(media):
    """Фото, лежавшее в «Medien» до запроса: файл и строка реестра."""
    (media / "hero").mkdir(exist_ok=True)
    (media / "hero" / "alt.png").write_bytes(b"alt")
    MediaAsset.objects.create(path="hero/alt.png", url="/media/hero/alt.png", folder="hero")
    return "/media/hero/alt.png"


def _back_request(tenant, **extra):
    """Форма нового баннера, открытая из «Seitenaufbau»."""
    data = _form(schema_seite="home", schema_ref="hero", **extra)
    return _req("/x/", method="post", data=data, user=_owner(), tenant=tenant)


def _messages(req):
    return [str(m) for m in get_messages(req)]


def _assert_back(resp):
    assert resp.status_code == 302
    assert "/dashboard/site/aufbau/" in resp["Location"] and "block=hero" in resp["Location"]


def _html_without_address_field(resp):
    html = resp.content.decode()
    field = re.search(r'<input[^>]*name="b_image_url"[^>]*>', html).group(0)
    return html.replace(field, ""), field


def test_preview_after_refusal_does_not_load_the_typed_foreign_address():
    b = banners.create({"title": "Herbst", "image": {"url": "/media/hero/a.jpg"}})
    resp = _post(banner_views.banner_edit, _tenant(), _form(b_image_url=_EVIL), pk=b.pk)
    rest, field = _html_without_address_field(resp)
    assert _EVIL in field, "набранное остаётся в поле"
    assert "evil.test" not in rest, "ни плитка фото, ни предпросмотр чужой адрес не грузят"


def test_new_banner_preview_after_refusal_does_not_load_the_foreign_address():
    resp = _post(banner_views.banner_new, _tenant(), _form(b_image_url=_EVIL))
    rest, field = _html_without_address_field(resp)
    assert _EVIL in field and "evil.test" not in rest


def test_preview_keeps_the_saved_foreign_address_of_this_banner():
    b = banners.create({"title": "Herbst", "image": {"url": _EVIL}}, legacy_key="heroes:0")
    tenant = _tenant()
    opened = banner_views.banner_edit(_req("/x/", user=_owner(), tenant=tenant), pk=b.pk)
    refused = _post(
        banner_views.banner_edit, tenant, _form(b_image_url=_EVIL, b_starts="quatsch"), pk=b.pk
    )
    for resp in (opened, refused):
        assert resp.status_code == 200
        rest, _field = _html_without_address_field(resp)
        assert rest.count("evil.test") == 2, "плитка и предпросмотр показывают сохранённое фото"


def test_preview_shows_a_typed_own_media_address_after_another_error():
    resp = _post(
        banner_views.banner_new,
        _tenant(),
        _form(b_image_url="/media/hero/b.jpg", b_starts="quatsch"),
    )
    rest, _field = _html_without_address_field(resp)
    assert rest.count("/media/hero/b.jpg") == 2


def test_foreign_address_from_the_page_editor_goes_back_with_the_message():
    """C-L7: ветка `ValueError("url")` при возврате в «Seitenaufbau»."""
    req = _back_request(_tenant(), b_image_url=_EVIL)
    _assert_back(banner_views.banner_new(req))
    assert _messages(req) == [siteconfig.photo_url_note()]
    assert not Banner.objects.exists()


def test_upload_of_a_refused_banner_is_removed_when_the_form_does_not_return(media):
    saved = _saved_photo(media)
    req = _back_request(_tenant(), b_image=_png(), b_image_url=saved, b_starts="quatsch")
    _assert_back(banner_views.banner_new(req))
    assert len(_messages(req)) == 1 and not Banner.objects.exists()
    assert _files(media) == ["hero/alt.png"], "ушёл только файл этого запроса"
    assert list(MediaAsset.objects.values_list("path", flat=True)) == ["hero/alt.png"]


def test_photo_picked_from_the_library_survives_the_refusal(media):
    saved = _saved_photo(media)
    req = _back_request(_tenant(), b_image_url=saved, b_starts="quatsch")
    _assert_back(banner_views.banner_new(req))
    assert _files(media) == ["hero/alt.png"]
    assert MediaAsset.objects.filter(path="hero/alt.png").exists()


def test_refusal_without_an_upload_never_calls_the_file_removal(media, monkeypatch):
    calls = []
    monkeypatch.setattr("apps.catalog.images.delete_stored_image", calls.append)
    for url in (_EVIL, _saved_photo(media), ""):
        banner_views.banner_new(_back_request(_tenant(), b_image_url=url, b_starts="quatsch"))
    assert calls == []


def test_failed_file_removal_is_logged_and_the_answer_stays(media, monkeypatch, caplog):
    def broken(ref):
        raise OSError("storage down")

    monkeypatch.setattr("apps.catalog.images.delete_stored_image", broken)
    req = _back_request(_tenant(), b_image=_png(), b_starts="quatsch")
    with caplog.at_level(logging.ERROR, logger="apps.core.banner_views"):
        _assert_back(banner_views.banner_new(req))
    assert len(_messages(req)) == 1
    assert [r for r in caplog.records if "refused upload" in r.getMessage() and r.exc_info]


def _typed_address(resp):
    _rest, field = _html_without_address_field(resp)
    return re.search(r'value="([^"]*)"', field).group(1)


@pytest.mark.parametrize("from_editor", [False, True])
def test_form_shown_again_keeps_the_upload_and_the_resend_saves_it(media, monkeypatch, from_editor):
    """31-0R H3: адрес файла уже в поле формы — удаление дало бы баннер с битым фото."""
    tenant = _tenant()
    back = {"schema_seite": "home", "schema_ref": "hero"} if from_editor else {}
    if from_editor:  # главная занята — форма показывается и при входе из «Seitenaufbau»
        monkeypatch.setattr(banners, "home_full", lambda *a: True)
        bad = {"b_home_present": "1", "b_home": "1"}
    else:
        bad = {"b_starts": "quatsch"}
    resp = _post(banner_views.banner_new, tenant, _form(b_image=_png(), **bad, **back))
    assert resp.status_code == 200 and not Banner.objects.exists()
    [name] = _files(media)
    address = _typed_address(resp)
    assert address.endswith(name)
    assert _post(banner_views.banner_new, tenant, _form(b_image_url=address)).status_code == 302
    assert Banner.objects.get().image["url"] == address
    assert _files(media) == [name]


def test_refused_edit_keeps_the_saved_photo_and_the_upload(media):
    saved = _saved_photo(media)
    b = banners.create({"title": "H", "image": {"url": saved, "path": "hero/alt.png"}})
    # признак «Seitenaufbau» у правки не действует: форма возвращается
    data = _form(b_image=_png(), b_starts="quatsch", schema_seite="home", schema_ref="hero")
    resp = _post(banner_views.banner_edit, _tenant(), data, pk=b.pk)
    assert resp.status_code == 200
    assert "hero/alt.png" in _files(media) and len(_files(media)) == 2
    assert Banner.objects.get(pk=b.pk).image["path"] == "hero/alt.png"


@pytest.mark.parametrize("reason", ["full", "date"])
def test_error_after_the_banner_is_written_keeps_its_photo(media, monkeypatch, reason):
    """Гонка `full` (и любой отказ ПОСЛЕ записи): файл уже принадлежит баннеру."""

    def refused(*args):
        raise ValueError(reason)

    monkeypatch.setattr(banners, "set_home", refused)
    req = _back_request(_tenant(), b_image=_png(), b_home_present="1", b_home="1")
    assert banner_views.banner_new(req).status_code == 302
    path = Banner.objects.get().image["path"]
    assert _files(media) == [path]
    assert MediaAsset.objects.filter(path=path).exists()
