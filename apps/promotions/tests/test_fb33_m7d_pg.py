"""FB-33 стопка 20d, срез M7d-pg: «Nach Zeit» у страницы акций снят (решение владельца §7.1).

Л2: сохранённое `promo_grouping: "time"` не выдаётся normalize, обзор `/aktionen/` с ним рисуется
как без ключа (вид групп), сиды Retro и кита «Aktionen» ключа не несут. Л3: маршрут
`promotion-page-mode`, запись прав и строка реестра настроек страницы сняты вместе.
Данные тенантов не трогаем: ключ в `site_config` остаётся, читать его никто не должен.
"""

from __future__ import annotations

import re
from importlib import import_module
from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.test import RequestFactory
from django.urls import NoReverseMatch, reverse

from apps.promotions import public_views
from apps.promotions.models import Promotion
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

ROOT = Path(__file__).resolve().parents[3]

# Снимается по мере коммитов среза (1 экран/права · 2 витрина · 3 Студия · 4 normalize/сиды).
_XF = pytest.mark.xfail(strict=True, reason="M7d-pg: «Nach Zeit» ещё не снят")


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _get(tenant) -> str:
    request = RequestFactory().get("/aktionen/")
    request.session = import_module(dj_settings.SESSION_ENGINE).SessionStore()
    request.tenant = tenant
    return public_views.promotion_list(request).content.decode()


# ───────── 1: экран акций, маршрут, права ─────────


@_XF
def test_page_mode_route_is_gone():
    with pytest.raises(NoReverseMatch):
        reverse("promotions:promotion-page-mode", urlconf="config.urls_tenant")


@_XF
def test_page_mode_view_and_permission_rule_are_gone():
    from apps.core import view_perms
    from apps.promotions import views

    assert not hasattr(views, "promotion_page_mode")
    assert "promotions:promotion-page-mode" not in view_perms.RULES


@_XF
def test_promotion_list_has_no_grouping_switch_but_keeps_look_link():
    src = _src("templates/promotions/promotion_list.html")
    assert "promotion-page-mode" not in src and "data-promo-page-mode" not in src
    assert "data-promo-page-look" in src  # ссылка «Aussehen der Aktionsseite ändern →» остаётся


# ───────── 2: витрина ─────────


@_XF
@pytest.mark.django_db
def test_time_grouping_renders_like_no_key():
    tenant = TenantFactory(schema_name="public", slug="m7dpg", name="P", disabled_modules=[])
    for i in range(3):
        Promotion.objects.create(title={"de": f"A{i}"}, status="active", group="Wochenangebote")
    Promotion.objects.create(title={"de": "D"}, status="active")
    plain = _get(tenant)
    tenant.site_config = {"promo_grouping": "time"}
    tenant.save()
    with_time = _get(tenant)
    assert with_time == plain
    assert "Endet heute" not in with_time and "Dauerhaft" not in with_time


@_XF
def test_time_branch_is_gone_from_public_views():
    assert not hasattr(public_views, "_time_groups")
    assert not hasattr(public_views, "_promo_grouping_for")
    assert not hasattr(public_views, "_TIME_MORE")
    assert "promo_grouping" not in _src("apps/promotions/public_views.py")


# ───────── 3: Студия и реестры настроек страницы ─────────


@_XF
def test_studio_registry_has_no_promo_grouping():
    from apps.core import page_settings, studio_pages

    assert "promo_grouping" not in studio_pages.SETTINGS
    assert all("promo_grouping" not in pt.settings for pt in studio_pages.PAGE_TYPES)
    assert not hasattr(page_settings, "PROMO_GROUPING_OPTIONS")
    assert "promo_grouping" not in _src("templates/tenant/site_home.html")


# ───────── 4: normalize и сиды ─────────


@_XF
def test_normalize_drops_time_grouping():
    assert "promo_grouping" not in siteconfig.normalize({"promo_grouping": "time"})
    assert not hasattr(siteconfig, "normalize_promo_grouping")


@_XF
def test_seeds_carry_no_promo_grouping():
    from apps.tenants import demo_kits, sitetemplates

    assert "promo_grouping" not in sitetemplates._DEAL_BASE
    for b in sitetemplates.BUNDLES if hasattr(sitetemplates, "BUNDLES") else ():
        assert "promo_grouping" not in b["config"], b.get("key")
    assert not re.search(r'"promo_grouping"', _src("apps/tenants/demo_kits.py"))
    assert demo_kits is not None
