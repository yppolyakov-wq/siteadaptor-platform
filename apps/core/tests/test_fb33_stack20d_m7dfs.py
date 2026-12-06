"""FB-33 стопка 20d, срез M7d-fs: группа «Feinschliff» снята из Студии, сохранённое остаётся.

Решение владельца (2026-12-06, §7.2): сохранённые значения вида секций главной (раскладка, колонки
📱/▭, хвост ряда, стиль, шрифт, «скрыть на…», скругление/тень/фон/отступы, «Tempo» ленты)
продолжают действовать и при «Speichern» Студии не сбрасываются; править их в Студии больше негде.
Л1 плана: разбор формы не должен читать «поля нет» как «сбросить». Кнопки шаблонов страниц
(`use_page_preset:`) и «＋ <тип>» (`add_type_block:`) сняты вместе с их разметкой.
"""

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.core import views
from apps.core.modules import default_disabled_for
from apps.tenants import siteconfig
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]
FONT = list(siteconfig.FONTS)[1]
VISUAL = {"radius": 8, "shadow": True, "background": "#ff0000", "padding": 10}

#: Что Feinschliff писал у встроенных секций; значения «не по умолчанию» — стереть их нечем, кроме разбора.
STORED = {
    "products": {
        "layout": {"preset": "cols4", "cols": 4, "tail": "show", "balance": True, "mobile": 2},
        "hidden_on": ["mobile"],
        "font": FONT,
        "visual": VISUAL,
    },
    "categories": {
        "layout": {"preset": "cols3", "cols": 3, "tablet": 2, "rows": 1, "scroll": True},
        "style": None,
        "img_h": 200,
        "tile_info": ["price", "count"],
        "hidden_on": ["desktop"],
        "font": FONT,
        "visual": VISUAL,
    },
    "faq": {"style": "cards", "hidden_on": ["tablet"], "font": FONT, "visual": VISUAL},
    "team": {
        "style": "circles",
        "layout": {"preset": "cols3", "tail": "spread", "mobile": 1},
        "hidden_on": ["mobile", "desktop"],
        "visual": VISUAL,
    },
}
LISTE = {
    "key": "list",
    "id": "l1",
    "enabled": True,
    "data": {"source": "events", "out": "slider", "title": "Alt", "speed": 5},
}
BASE = {
    "order_products": "1",
    "enabled_products": "on",
    "order_categories": "2",
    "enabled_categories": "on",
    "order_faq": "3",
    "enabled_faq": "on",
    "order_team": "4",
    "enabled_team": "on",
    "cb_id": "l1",
    "cb_type_l1": "list",
    "order_cb_l1": "5",
    "enabled_cb_l1": "on",
}


def _cfg():
    sections = []
    for key, extra in STORED.items():
        row = {"key": key, "enabled": True, **{k: v for k, v in extra.items() if v is not None}}
        sections.append(row)
    return {"sections": copy.deepcopy(sections) + [copy.deepcopy(LISTE)]}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant():
    tenant = TenantFactory(
        business_type="online_shop", disabled_modules=list(default_disabled_for("online_shop"))
    )
    tenant.site_config = _cfg()
    tenant.save()
    return tenant


def _req(method, tenant, data=None, **kw):
    req = getattr(RequestFactory(), method)("/dashboard/site/home/", data or {}, **kw)
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.user = SimpleNamespace(is_authenticated=True)
    tenant.refresh_from_db()
    req.tenant = tenant
    return req


def _post(tenant, data):
    resp = views.home_builder_view(_req("post", tenant, data))
    assert resp.status_code == 302, resp.status_code
    return siteconfig.normalize(Tenant.objects.get(pk=tenant.pk).site_config)


def _row(cfg, key, ident="key"):
    return next(
        s for s in cfg["sections"] if s.get(ident) == key and (ident == "id" or "id" not in s)
    )


def _saved_before(tenant, key):
    cfg = siteconfig.normalize(tenant.site_config)
    return _row(cfg, key)


# ───────── Л1: «Speichern» без полей Feinschliff не меняет сохранённое ─────────


RED = pytest.mark.xfail(strict=True, reason="M7d-fs: Л1 — «поля нет» читается как «сбросить»")
#: Сочетания, где красно ДО правки (прочие уже держатся: у секции нет такого ключа).
_RED_PAIRS = {
    ("categories", "layout"),
    ("products", "layout"),
    ("team", "layout"),
    *((k, f) for k in STORED for f in ("hidden_on", "visual")),
    *((k, "font") for k in ("categories", "faq", "products")),
}
_PAIRS = [
    pytest.param(k, f, marks=RED if (k, f) in _RED_PAIRS else ())
    for k in sorted(STORED)
    for f in ("layout", "hidden_on", "font", "visual", "style")
]


@pytest.mark.parametrize(("key", "field"), _PAIRS)
def test_save_without_feinschliff_fields_keeps_stored(key, field):
    tenant = _tenant()
    before = _saved_before(tenant, key)
    cfg = _post(tenant, {**BASE, "hero_title": "Neu"})
    after = _row(cfg, key)
    assert after.get(field) == before.get(field), (key, field)


@RED
@pytest.mark.parametrize("field", ["img_h", "tile_info"])
def test_save_without_feinschliff_fields_keeps_category_tile(field):
    tenant = _tenant()
    before = _saved_before(tenant, "categories")
    assert before.get(field)
    after = _row(_post(tenant, {**BASE, "hero_title": "Neu"}), "categories")
    assert after.get(field) == before.get(field)


@RED
def test_save_without_tempo_keeps_list_block_speed():
    tenant = _tenant()
    data = _row(_post(tenant, {**BASE, "cb_l1_title": "Neu"}), "l1", "id")["data"]
    assert data["title"] == "Neu" and data["speed"] == 5


def test_save_without_feinschliff_keeps_other_row_values():
    """`show_all` и `rows_products` вне группы — по-прежнему из формы (presence)."""
    tenant = _tenant()
    cfg = _post(tenant, {**BASE, "rows_products": "4", "show_all_products": "on"})
    row = _row(cfg, "products")
    assert row["rows"] == 4 and row["show_all"] is True


# ───────── неизвестные действия: конфиг не меняется ─────────


@RED
@pytest.mark.parametrize(
    "action", ["use_page_preset:promos:prospekt", "use_page_preset:info:geschichte"]
)
def test_page_preset_action_is_unknown(action):
    tenant = _tenant()
    seeded = copy.deepcopy(tenant.site_config)
    resp = views.home_builder_view(_req("post", tenant, {"action": action, "page_path": "/"}))
    assert resp.status_code == 302
    after = Tenant.objects.get(pk=tenant.pk).site_config
    assert after == seeded


@RED
def test_add_type_block_action_is_unknown():
    tenant = _tenant()
    seeded = copy.deepcopy(tenant.site_config)
    resp = views.home_builder_view(
        _req("post", tenant, {"action": "add_type_block:Räumung", "page_path": "/aktionen/"})
    )
    assert resp.status_code == 302
    assert Tenant.objects.get(pk=tenant.pk).site_config == seeded


# ───────── разметка Студии ─────────


@RED
def test_studio_markup_has_no_feinschliff_group():
    html = views.home_builder_view(_req("get", _tenant())).content.decode()
    assert 'data-grp="feinschliff"' not in html
    assert 'value="use_page_preset:' not in html
    assert 'value="add_type_block:' not in html
    for name in ("tail_products", "font_products", "visual_radius_px_products", "mobile_products"):
        assert f'name="{name}"' not in html, name


@RED
def test_studio_template_sources_have_no_feinschliff():
    for rel in ("templates/tenant/site_home.html", "templates/tenant/_cb_row.html"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert 'data-grp="feinschliff"' not in src, rel
    assert "use_page_preset" not in (ROOT / "templates/tenant/site_home.html").read_text()
    assert "_page_preset_ui" not in (ROOT / "apps/core/views.py").read_text()


@RED
def test_live_draft_keeps_stored_feinschliff():
    """Автосохранение (`site_preview_draft`) тоже не должно терять сохранённое."""
    tenant = _tenant()
    payload = {"sections": [{"key": "products", "enabled": True}]}
    req = _req("post", tenant, json.dumps(payload), content_type="application/json")
    assert views.site_preview_draft(req).status_code == 204
    row = _row(siteconfig.normalize(req.session["site_preview_draft"]), "products")
    assert row["font"] == FONT and row["visual"]["radius"] == 8
