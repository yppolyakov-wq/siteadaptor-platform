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


def test_settings_survive_normalize_and_rubbish_does_not():
    def data(raw):
        row = {"key": KEY, "id": "w1", "enabled": True, "data": raw}
        cfg = siteconfig.normalize({"page_blocks": {"info": [row]}})
        return next(b for b in cfg["page_blocks"]["info"] if b.get("id") == "w1")["data"]

    assert data({"category": "brot", "daily": "all"}) == {"category": "brot", "daily": "all"}
    assert data({"category": ["x"], "daily": "ja", "title": "<b>"}) == {}


def test_panel_offers_categories_and_keeps_a_deleted_one():
    CategoryFactory(slug="brot", name={"de": "Brote"})
    block = {"key": KEY, "id": "w1", "data": {"category": "weg"}, "cblock": True}
    block["fields"] = site_schema.panel_fields(block)
    with translation.override("de"):
        site_schema.fill_options(block, "text")
    category = next(f for f in block["fields"] if f["name"] == "category")
    values = [str(o[0]) for o in category["options"]]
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


def test_holidays_of_the_coming_week_are_closed(monkeypatch):
    """Столбец — ближайший такой день: вчерашний праздник не закрывает следующую неделю."""
    today = timezone.localdate()
    _bread("Brot", range(6))
    seen = []

    def closed(start, end, tenant):
        seen.append((start, end))
        return {today + timedelta(days=1): "", today - timedelta(days=1): ""}

    monkeypatch.setattr(closures, "closed_days", closed)
    marks = _marks(_render(_tenant(opening_hours_structured={})), "Brot")
    tomorrow, yesterday = (today + timedelta(days=1)).weekday(), (today.weekday() - 1) % 7
    assert not marks[tomorrow] and marks[yesterday] is (yesterday != 6)
    assert seen == [(today, today + timedelta(days=6))]


def test_sold_out_days_have_no_mark():
    today = timezone.localdate()
    _bread("Brot", range(6), sold_out_until=today + timedelta(days=30))
    assert _marks(_render(_tenant()), "Brot") == [False] * 7


def test_hidden_products_stay_hidden_with_the_daily_ones():
    ProductFactory(name={"de": "Geheim"}, is_active=False)
    ProductFactory(name={"de": "Brezel"})
    html = _render(_tenant(), {"daily": "all"})
    assert "Brezel" in html and "Geheim" not in html


def test_the_cut_follows_the_shown_order(monkeypatch):
    monkeypatch.setattr(week_plan, "MAX_ROWS", 4)
    x, y = CategoryFactory(slug="x", sort_order=0), CategoryFactory(slug="y", sort_order=0)
    for name, cat in (("D", y), ("C", x), ("B", y), ("A", x)):
        _bread(name, category=cat)
    _bread("Ohne", category=None)
    rows = week_plan.grid(_tenant(), {})["rows"]
    assert [str(r["product"]) for r in rows] == ["Ohne", "A", "C", "B"]


def test_not_offered_on_the_page_of_one_product():
    _bread()
    for code in ("product", "stay", "event"):
        assert KEY not in dict(site_schema.add_options(code, tenant=_tenant()))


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


def test_closed_day_is_seen_and_said_in_every_row():
    _bread(days=(0, 6))
    html = _render(_tenant())
    row = next(r for r in html.split("<tr")[1:] if "Roggenbrot" in r)
    sunday = row.split("<td")[7]
    assert "–</span>" in sunday and "geschlossen" in sunday and "●" not in sunday
    assert "geschlossen</p>" in html
    assert "geschlossen" not in _render(_tenant(opening_hours_structured={}))


def test_untranslated_name_carries_its_language():
    _bread("Zwiebelkuchen")
    ProductFactory(name={"de": "Brot", "ru": "Хлеб"}, available_weekdays=[1])
    with translation.override("ru"):
        rows = week_plan.grid(_tenant(), {})["rows"]
    assert {str(r["product"].name["de"]): r["lang"] for r in rows} == {
        "Zwiebelkuchen": "de",
        "Brot": "",
    }


def test_choice_is_not_a_text_to_translate():
    assert not siteconfig._is_translatable_field("daily")


def test_empty_category_has_its_own_hint():
    html = _render(_tenant(), {"category": "weg"}, preview=True)
    assert "andere wählen" in html


def test_today_is_readable_in_the_dark_theme():
    from pathlib import Path

    css = Path("static/css/app.css").read_text()
    assert ".dark .bg-amber-50.text-amber-900" in css


def test_offered_only_where_the_weekday_field_is_seen():
    """Дни недели в форме товара — у пищевых типов; прочим бизнесам блок не нужен и запроса нет."""
    _bread()
    assert KEY in dict(site_schema.add_options("home", tenant=_tenant()))
    shop = TenantFactory.build(business_type="online_shop")
    with CaptureQueriesContext(connections["default"]) as ctx:
        assert KEY not in dict(site_schema.add_options("home", tenant=shop))
    assert not [q for q in ctx.captured_queries if "available_weekdays" in q["sql"]]


def test_week_can_start_today_and_stays_monday_first_in_the_block():
    """FB-34.30: дизайну «Backplan» — те же семь дат, но с сегодняшней."""
    _bread(days=(0, 4))
    tenant = _tenant()
    block, design = week_plan.grid(tenant, {}), week_plan.grid(tenant, {}, start="today")
    assert [d["date"].weekday() for d in block["days"]] == list(range(7))
    assert design["days"][0]["today"] and design["days"] == sorted(
        block["days"], key=lambda d: d["date"]
    )
    on = [c["day"]["date"].weekday() for c in design["rows"][0]["cells"] if c["on"]]
    assert sorted(on) == [0, 4]
