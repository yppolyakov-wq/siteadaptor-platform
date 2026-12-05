"""FB-25: «Website › Seitenaufbau» — схема блоков страниц и точечная правка."""

from types import SimpleNamespace

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.core import site_schema
from apps.core.site_schema_views import site_schema_view
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant(cfg=None):
    return TenantFactory(slug="schema1", name="Schema", site_config=cfg or {})


def _ids(tenant, host):
    cfg = siteconfig.normalize(tenant.site_config)
    return [b.get("id") or b.get("key") for b in cfg["page_blocks"].get(host, [])]


def test_add_move_toggle_delete_on_a_page():
    t = _tenant()
    site_schema.apply(t, "catalog", "add", block_type="text")
    site_schema.apply(t, "catalog", "add", block_type="banner")
    blocks = site_schema.blocks_for(siteconfig.normalize(t.site_config), "catalog", tenant=None)
    # FB-30.16 R4/R5b (осознанно): строки каталога закреплены — шапка первой,
    # «Kategorien» прямо над ★; свои блоки — дальше (сеты — только когда наборы есть)
    assert [b["key"] for b in blocks[:2]] == ["page_head", "categories"] and blocks[2]["main"]
    own = [b for b in blocks[3:] if b["key"] != "combos"]
    text_ref, banner_ref = own[0]["ref"], own[1]["ref"]
    site_schema.apply(t, "catalog", "up", ref=banner_ref)
    assert _ids(t, "catalog")[-2:] == [banner_ref, text_ref]
    site_schema.apply(t, "catalog", "toggle", ref=text_ref)
    cfg = siteconfig.normalize(t.site_config)
    assert (
        next(b for b in cfg["page_blocks"]["catalog"] if b.get("id") == text_ref)["enabled"]
        is False
    )
    site_schema.apply(t, "catalog", "delete", ref=text_ref)
    assert text_ref not in _ids(t, "catalog")


def test_fixed_sections_and_main_list_are_not_deletable():
    t = _tenant()
    with pytest.raises(site_schema.SchemaError):
        site_schema.apply(t, "home", "delete", ref="hero")
    with pytest.raises(site_schema.SchemaError):
        site_schema.apply(t, "catalog", "delete", ref=siteconfig.MAIN_LIST_KEY)
    with pytest.raises(site_schema.SchemaError):
        site_schema.apply(t, "catalog", "add", block_type="evil")
    with pytest.raises(site_schema.SchemaError):
        site_schema.apply(t, "nope", "add", block_type="text")


def test_toggle_home_section():
    t = _tenant()
    before = next(s for s in siteconfig.normalize(t.site_config)["sections"] if s["key"] == "hero")
    site_schema.apply(t, "home", "toggle", ref="hero")
    after = next(s for s in siteconfig.normalize(t.site_config)["sections"] if s["key"] == "hero")
    assert after["enabled"] is not before["enabled"]


def test_translations_of_other_pages_survive_a_move():
    cfg = {
        "page_blocks": {
            "catalog": [
                {"key": "text", "id": "a1", "data": {"title": "A"}},
                {"key": "text", "id": "b2", "data": {"title": "B"}},
            ],
            "info": [{"key": "text", "id": "c3", "data": {"title": "C"}}],
        },
        "i18n": {
            "ru": {
                "page_blocks": {
                    "catalog": [{"data": {"title": "А"}}, {"data": {"title": "Б"}}],
                    "info": [{"data": {"title": "В"}}],
                }
            }
        },
    }
    t = _tenant(cfg)
    site_schema.apply(t, "catalog", "up", ref="b2")
    ru = siteconfig.normalize(t.site_config)["i18n"]["ru"]["page_blocks"]
    assert ru["info"] == [{"data": {"title": "В"}}], "переводы другой страницы не стёрты"
    titles = [row["data"]["title"] for row in ru["catalog"] if row]
    assert titles[-2:] == ["Б", "А"], "перевод едет за своим блоком"


def _owner():
    """Настоящий член команды: членство в схеме бизнеса, права — через `view_perms` без подмены."""
    import uuid

    from django.contrib.auth import get_user_model

    from apps.core.models import Membership

    user = get_user_model().objects.create_user(
        username=f"fb25-{uuid.uuid4().hex[:8]}", password="pw12345678"
    )
    Membership.objects.create(user=user, role=Membership.ROLE_OWNER)
    return user


def _get(t, seite, user=None):
    req = RequestFactory().get("/dashboard/site/aufbau/", {"seite": seite})
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.user = user or SimpleNamespace(is_authenticated=True)
    req.tenant = t
    return site_schema_view(req).content.decode()


def test_screen_renders_schema_and_preview_link():
    """FB-27 R1: уменьшенной страницы на экране нет — превью открывается ссылкой, и
    показывает СОХРАНЁННОЕ (не черновик Студии)."""
    body = _get(_tenant(), "catalog")
    assert "data-schema-blocks" in body and "<iframe" not in body
    assert "/sortiment/?preview=1&amp;stand=saved" in body
    assert 'option value="catalog" selected' in body


def test_page_type_is_a_select_above_the_schema():
    """FB-27 R1 (решение владельца): тип страницы — выбор сверху, не строка пилюль
    (на телефоне пилюли занимали весь первый экран) и не колонка слева."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[3] / "templates/tenant/site_schema.html").read_text()
    assert src.index('name="seite"') < src.index("data-site-schema")
    assert "data-schema-pages" not in src and "data-schema-subpages" not in src


def test_text_type_offers_each_page_with_its_own_preview():
    """M21.11: у типа «Seite» выбор страницы — Über uns, Versand и свои страницы. Своя
    страница — объект: GET экрана под правом просмотра вида (M6d1 R10) — настоящий владелец
    проходит его сам (19-fb25-owner), право не подменяется."""
    from apps.core.models import ContentPage

    ContentPage.objects.create(slug="zahlung", title="Zahlung", is_published=True)
    body = _get(_tenant(), "text@seite:zahlung", user=_owner())
    assert "/zahlung/?preview=1&amp;stand=saved" in body
    assert 'option value="text@seite:zahlung" selected' in body


# --- 7.7: «Versand» без заказов нигде не предлагается ------------------------------------------


def _shop_tenant(orders: bool):
    return TenantFactory(
        slug="vsd-on" if orders else "vsd-off",
        business_type="online_shop",
        disabled_modules=[] if orders else ["orders"],
    )


def _member_request(tenant):
    req = RequestFactory().get("/dashboard/pages/system/versand/")
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.user = _owner()
    req.tenant = tenant
    return req


def _versand_surfaces(tenant) -> dict[str, bool]:
    """Где «Versand» предлагается: выбор страницы типа «Seite» (`site_schema`) и списки вне
    схемы — «Systemseiten» хаба «Seiten», адрес `/versand/` для ⚙ Студии, правка системной
    страницы. Каждое — True, если «Versand» показана."""
    from django.http import Http404

    from apps.core import content_page_views, content_pages

    saved = siteconfig.normalize(tenant.site_config)
    groups = site_schema.type_groups(tenant, saved)
    codes = {row.code for _label, items in groups for row in items}
    try:
        content_page_views.page_system(_member_request(tenant), "versand")
        edit_opens = True
    except Http404:
        edit_opens = False
    return {
        "type_groups": "text@versand" in codes,
        "text_pages": any(p.code == "text@versand" for p in site_schema.text_pages(tenant)),
        "system_rows": any(r.slug == "versand" for r in content_pages.system_rows(tenant)),
        "system_url": content_pages.system_url("versand", tenant) is not None,
        "gear_code": site_schema.code_for_path(tenant, "/versand/") == "text@versand",
        "edit_screen": edit_opens,
    }


def test_versand_is_offered_with_orders_and_hidden_without():
    """7.7 (проверка, не дефект): с модулем заказов «Versand» есть на всех поверхностях,
    без него — ни в одном списке и ни в одной ссылке (иначе строка вела бы в 404)."""
    on = _versand_surfaces(_shop_tenant(True))
    off = _versand_surfaces(_shop_tenant(False))
    assert all(on.values()), on
    assert not any(off.values()), off
