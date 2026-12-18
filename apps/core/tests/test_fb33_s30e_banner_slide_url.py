"""FB-33 30e (§7.1 пп. 3–4, ревью 30-ABR security HIGH-2): писатели адреса фото баннеров библиотеки
и слайдов `heroes[]` — под единым правилом `siteconfig.keep_photo_url`/`photo_url_ok`.

Новый внешний адрес — отказ «Ungültige URL.» (баннер не пишется); сохранённый раньше внешний адрес
без изменений — не трогаем (как 30d); перенос сохранённых слайдов/блоков в библиотеку
(`legacy_key`) — сохранённые данные, правило записи их не режет. Поле адреса слайда
`hero_s_image_url` шаблоном не выводится — ветка снята: подделанный POST адрес не пишет."""

import pytest

from apps.core import banner_views, banners, views
from apps.core.models import Banner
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
