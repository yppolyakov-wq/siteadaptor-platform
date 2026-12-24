"""FB-34.13 (O4): блок «Wochenplan» — сетка «товар × день недели»."""

import re
from datetime import timedelta

import pytest
from django.db import connections
from django.template import Context, Template
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone, translation

from apps.catalog import week_plan
from apps.catalog.tests.factories import CategoryFactory, ProductFactory
from apps.core import block_catalog, closures, site_schema
from apps.tenants import siteconfig
from apps.tenants.templatetags import siteui
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KEY = "week_plan"
HOURS = {str(d): ["07:00", "18:00"] for d in range(6)}  # воскресенье закрыто


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant(**kw):
    kw.setdefault("opening_hours_structured", HOURS)
    return TenantFactory.build(business_type="bakery", **kw)


def _bread(name="Roggenbrot", days=(0, 4), **kw):
    return ProductFactory(name={"de": name}, available_weekdays=list(days), **kw)


def _render(tenant, data=None, *, preview=False):
    request = RequestFactory().get("/")
    request.tenant = tenant
    block = {"key": KEY, "id": "w1", "data": data or {}}
    tpl = Template("{% load siteui %}{% render_block block %}")
    with translation.override("de"):
        return tpl.render(Context({"request": request, "block": block, "is_preview": preview}))


def _marks(html, name):
    """Дни строки товара: True — есть."""
    row = next(r for r in html.split("<tr")[1:] if name in r)
    return ["●" in cell for cell in row.split("<td")[1:]]


# --- реестры --------------------------------------------------------------------------


def test_every_registry_knows_the_block():
    blocks = set(siteconfig.REPEATABLE_BLOCKS)
    assert KEY in blocks and siteconfig.cblock_type(KEY) == KEY
    assert set(siteui.CBLOCK_TEMPLATES) == blocks
    assert set(siteconfig.CBLOCK_LABELS) == blocks | set(siteconfig.PAGE_REF_BLOCKS)
    assert block_catalog.family_of(KEY).key == KEY and block_catalog.library_entry(KEY)
    assert KEY in site_schema.PANEL_FIELDS


def test_offered_only_when_products_have_their_own_days():
    """Без товаров с днями сетке нечего показать — меню «+ Block» прежнее."""
    tenant = _tenant()
    ProductFactory()
    assert KEY not in dict(site_schema.add_options("text", tenant=tenant))
    hidden = _bread(is_active=False)
    assert KEY not in dict(site_schema.add_options("text", tenant=tenant))
    hidden.is_active = True
    hidden.save()
    assert KEY in dict(site_schema.add_options("text", tenant=tenant))
    assert KEY in dict(site_schema.add_options("home", tenant=tenant))
    off = _tenant(disabled_modules=["catalog"])
    assert KEY not in dict(site_schema.add_options("text", tenant=off))


def test_settings_survive_normalize_and_rubbish_does_not():
    def data(raw):
        row = {"key": KEY, "id": "w1", "enabled": True, "data": raw}
        cfg = siteconfig.normalize({"page_blocks": {"text": [row]}})
        return next(b for b in cfg["page_blocks"]["text"] if b.get("id") == "w1")["data"]

    assert data({"category": "brot", "daily": "all"}) == {"category": "brot", "daily": "all"}
    assert data({"category": ["x"], "daily": "ja", "title": "<b>"}) == {}


def test_panel_offers_categories_and_keeps_a_deleted_one():
    CategoryFactory(slug="brot", name={"de": "Brote"})
    block = {"key": KEY, "id": "w1", "data": {"category": "weg"}, "cblock": True}
    block["fields"] = site_schema.panel_fields(block)
    with translation.override("de"):
        site_schema.fill_options(block, "text")
    category = next(f for f in block["fields"] if f["name"] == "category")
    values = [o["value"] for o in category["options"]]
    assert "brot" in values and "weg" in values


def test_panel_saves_the_choice():
    items = [{"key": KEY, "id": "w1", "enabled": True, "data": {}}]
    fields = {"category": "brot", "daily": "all"}
    site_schema.mutate(items, "text", "update", ref="w1", fields=fields)
    assert items[0]["data"] == fields


# --- сетка ----------------------------------------------------------------------------


def test_grid_marks_the_days_of_each_product():
    _bread("Roggenbrot", (0, 4))
    _bread("Zopf", (5,))
    ProductFactory(name={"de": "Brezel"})
    html = _render(_tenant())
    assert _marks(html, "Roggenbrot") == [True, False, False, False, True, False, False]
    assert _marks(html, "Zopf") == [False] * 5 + [True, False]
    assert "Brezel" not in html  # каждый день — не для сетки, пока не попросили
    assert _marks(_render(_tenant(), {"daily": "all"}), "Brezel") == [True] * 6 + [False]


def test_today_and_closed_days():
    _bread("Sonntagsbrot", (6,))
    html = _render(_tenant())
    heads = html.split("<tbody")[0].split('<th scope="col"')[2:]
    today = timezone.localdate().weekday()
    assert [i for i, h in enumerate(heads) if "aria-current" in h] == [today]
    assert [i for i, h in enumerate(heads) if "geschlossen" in h] == [6]
    assert _marks(html, "Sonntagsbrot") == [False] * 7  # в закрытый день не обещаем
    # часы работы не указаны — закрытых дней не выдумываем
    assert _marks(_render(_tenant(opening_hours_structured={})), "Sonntagsbrot")[6]


def test_holidays_are_closed(monkeypatch):
    _bread("Brot", (0, 1, 2))
    monday = timezone.localdate() - timedelta(days=timezone.localdate().weekday())
    monkeypatch.setattr(closures, "closed_days", lambda *a, **k: {monday: ""})
    assert _marks(_render(_tenant()), "Brot")[:3] == [False, True, True]


def test_category_includes_its_branch_and_a_deleted_one_shows_nothing():
    parent = CategoryFactory(slug="brot")
    child = CategoryFactory(slug="roggen", parent=parent)
    _bread("Kind", category=child)
    _bread("Fremd")
    html = _render(_tenant(), {"category": "brot"})
    assert "Kind" in html and "Fremd" not in html
    assert _render(_tenant(), {"category": "weg"}).strip() == ""


def test_nothing_to_show_is_no_block_but_a_hint_in_the_editor():
    ProductFactory()
    assert _render(_tenant()).strip() == ""
    assert "Nur an diesen Tagen" in _render(_tenant(), preview=True)
    _bread()
    assert _render(_tenant(disabled_modules=["catalog"])).strip() == ""


def test_names_are_escaped_and_lead_to_the_product():
    product = _bread("<script>x</script>")
    html = _render(_tenant())
    assert "<script>x" not in html
    assert f'href="{product.get_absolute_url()}"' in html


def test_long_list_is_cut_and_says_so(monkeypatch):
    monkeypatch.setattr(week_plan, "MAX_ROWS", 2)
    for i in range(3):
        _bread(f"Brot {i}")
    html = _render(_tenant())
    assert len(re.findall(r'<th scope="row"', html)) == 2 and "Zum ganzen Sortiment" in html


def test_queries_do_not_grow_with_products():
    def count():
        with CaptureQueriesContext(connections["default"]) as ctx:
            _render(_tenant())
        return len(ctx)

    category = CategoryFactory()
    _bread("Eins", category=category)
    count()
    one = count()
    for i in range(9):
        _bread(f"B{i}", category=CategoryFactory())
    assert count() == one
