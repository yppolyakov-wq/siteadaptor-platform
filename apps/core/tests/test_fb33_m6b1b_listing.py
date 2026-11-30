"""FB-33 M6b1b: страницы категории и группы акций, баннеры и блок «Liste» читают свою
структуру через `page()`.

План `docs/fb33-m6-plan-2026-11-27.md` §6.1 (чужой объект — родительская категория), §6.2
строки А-4, А-5, А-6, А-9, А-10, А-12, А-30, А-36, А-37, §6.3 (ключи настроек — по реальным
ключам конфига), §6.4 (бюджет запросов, замер `defer`); §15 замки 38, 40, 47, 116 и долги
M6b1a (бюджет листингов, контекст-процессоры на каждый блок). Объекты рождаются новым кодом
(`{"v": 1}`), «не тронуто» — явно `legacy(obj)`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.test import RequestFactory
from django.test.signals import template_rendered
from django.test.utils import CaptureQueriesContext

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    full_rights,
    legacy,
    make_tenant,
    set_config,
    text_block,
)

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]
PLACE = {"key": "banner", "id": "bp1", "enabled": True, "data": {"from_page": True}}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture
def site():
    before = getattr(connection, "tenant", None)
    tenant = make_tenant("online_shop")
    from apps.tenants.models import Tenant

    Tenant.objects.filter(pk=tenant.pk).update(disabled_modules=[])
    tenant.disabled_modules = []
    yield tenant
    connection.tenant = before


def _req(path, tenant, get=None):
    request = RequestFactory().get(path, get or {})
    request.META["REMOTE_ADDR"] = "10.1.2.3"
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant
    return request


def _category(slug="brot", parent=None):
    from apps.catalog.tests.factories import CategoryFactory, ProductFactory

    cat = CategoryFactory(slug=slug, name={"de": slug.title()}, parent=parent)
    ProductFactory(name={"de": f"{slug} 1"}, category=cat)
    return cat


def _promo_group(key="Sommer"):
    from apps.promotions.tests.factories import PromotionFactory

    PromotionFactory(group=key)
    PromotionFactory(group=key)


def _view(kind, tenant, target, template, get=None):
    """(HTML, контекст шаблона страницы)."""
    from apps.promotions import public_views

    seen = {}

    def grab(sender, template, context, **_kw):
        if template.name == want and not seen:
            seen.update(context.flatten())

    want = template
    template_rendered.connect(grab)
    try:
        if kind == "category":
            response = public_views.product_list(_req(f"/sortiment/{target}/", tenant), slug=target)
        else:
            response = public_views.promotion_list(
                _req("/aktionen/", tenant, {"gruppe": target, **(get or {})})
            )
    finally:
        template_rendered.disconnect(grab)
    return response.content.decode(), seen


CATEGORY_TEMPLATE = "storefront/products.html"
GROUP_TEMPLATE = "storefront/promotions_list.html"


def _own(tenant, monkeypatch, kind, obj, mutate=None):
    """Своя копия через писателя (как правка на странице объекта)."""
    r = os_.ref(kind, obj)
    if kind == "promo_group":
        row = os_.group_page(obj)
        stored = row.structure if row else {}
        value = os_.candidate(tenant.site_config, r, row)
    else:
        stored = obj.structure
        value = os_.candidate(tenant.site_config, r, obj)
    if mutate:
        mutate(value)
    os_.write(r, value, user=full_rights(monkeypatch), base=os_.fingerprint(stored))
    if kind != "promo_group":
        obj.refresh_from_db()
        assert os_.state_of(obj) == "own"
    return value


def _inherit(kind, obj):
    if kind == "promo_group":
        from apps.promotions.models import PromoGroupPage
        from apps.tenants import siteconfig

        host = siteconfig.promo_group_host(obj)
        row, _new = PromoGroupPage.objects.get_or_create(key=obj, defaults={"host": host})
        PromoGroupPage._base_manager.filter(pk=row.pk).update(structure={"v": 1})
        return
    type(obj)._base_manager.filter(pk=obj.pk).update(structure={"v": 1})
    obj.refresh_from_db()


def _retitle(title):
    def mutate(value):
        for row in value["rows"]:
            if row.get("id") == "pb-a":
                row["data"]["title"] = title

    return mutate


# долг M6b1a: бюджет листингов ────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b1b: категория читает копию через page()")
def test_m6_listing_query_budget_category(site, monkeypatch):
    """Страница категории: «+0» — копия, наследующая и не тронутая рисуются одним числом
    запросов (блоков столько же)."""
    rows = [text_block("pb-a", "Gemeinsam")] + [text_block(f"pb-{n}", f"B{n}") for n in range(5)]
    set_config(site, page_blocks={"category": rows})
    cat = _category()
    counts = {}
    for state in ("legacy", "inherit", "own"):
        if state == "legacy":
            legacy(cat)
        elif state == "inherit":
            _inherit("category", cat)
        else:
            _own(site, monkeypatch, "category", cat, _retitle("Nur hier"))
        _view("category", site, cat.slug, CATEGORY_TEMPLATE)
        with CaptureQueriesContext(connection) as ctx:
            html, _c = _view("category", site, cat.slug, CATEGORY_TEMPLATE)
        counts[state] = len(ctx.captured_queries)
    assert "Nur hier" in html and "Gemeinsam" not in html, "копия рисуется"
    assert counts["own"] == counts["legacy"] == counts["inherit"], counts


@pytest.mark.xfail(strict=True, reason="M6b1b: группа читает копию через page()")
def test_m6_listing_query_budget_promo_group(site, monkeypatch):
    """Страница группы акций: «+1» — один запрос строки `PromoGroupPage` по ключу, в любом
    состоянии; копия рисуется тем же числом запросов."""
    rows = [text_block("pb-a", "Gemeinsam")] + [text_block(f"pb-{n}", f"B{n}") for n in range(5)]
    set_config(site, page_blocks={"promo_group": rows})
    _promo_group("Sommer")
    counts, lookups = {}, {}
    for state in ("legacy", "inherit", "own"):
        if state == "inherit":
            _inherit("promo_group", "Sommer")
        elif state == "own":
            _own(site, monkeypatch, "promo_group", "Sommer", _retitle("Nur hier"))
        _view("promo_group", site, "Sommer", GROUP_TEMPLATE)
        with CaptureQueriesContext(connection) as ctx:
            html, _c = _view("promo_group", site, "Sommer", GROUP_TEMPLATE)
        counts[state] = len(ctx.captured_queries)
        lookups[state] = sum(
            '"promotions_promogrouppage"' in q["sql"] for q in ctx.captured_queries
        )
    assert "Nur hier" in html and "Gemeinsam" not in html, "копия рисуется"
    assert counts["own"] == counts["legacy"] == counts["inherit"], counts
    assert set(lookups.values()) == {1}, lookups


# поведение: своя страница вместо общей, наследующая — без старого хоста ─────────────────


@pytest.mark.xfail(strict=True, reason="M6b1b: категория читает копию через page()")
def test_m6_category_own_page_replaces_shared_and_old_host(site, monkeypatch):
    from apps.tenants import siteconfig

    old = siteconfig.category_host("brot")
    set_config(
        site,
        page_blocks={"category": [text_block("pb-a", "Gemeinsam")], old: [text_block("x", "Alt")]},
        catalog_show_filters=True,
    )
    cat = _category()
    html, _ctx = _view("category", site, "brot", CATEGORY_TEMPLATE)
    assert "Alt" in html, "не тронутая — свой старый хост, как прежде"
    _inherit("category", cat)
    html, ctx = _view("category", site, "brot", CATEGORY_TEMPLATE)
    assert "Gemeinsam" in html and "Alt" not in html, "наследует общую, старый хост не читается"
    assert ctx["own_page"].state == "inherit"

    def mutate(value):
        _retitle("Nur hier")(value)
        value["settings"]["catalog_filters"] = False

    _own(site, monkeypatch, "category", cat, mutate)
    html, ctx = _view("category", site, "brot", CATEGORY_TEMPLATE)
    assert "Nur hier" in html and "Gemeinsam" not in html and "Alt" not in html
    assert ctx["catalog_show_filters"] is False, "настройка копии — до первого чтения"


@pytest.mark.xfail(strict=True, reason="M6b1b: группа читает копию через page()")
def test_m6_group_own_page_replaces_shared_and_old_host(site, monkeypatch):
    from apps.tenants import siteconfig

    old = siteconfig.promo_group_host("Sommer")
    set_config(
        site,
        page_blocks={
            "promo_group": [text_block("pb-a", "Gemeinsam")],
            old: [text_block("x", "Alt")],
        },
    )
    _promo_group("Sommer")
    html, _ctx = _view("promo_group", site, "Sommer", GROUP_TEMPLATE)
    assert "Alt" in html, "не тронутая — свой старый хост, как прежде"
    _inherit("promo_group", "Sommer")
    html, ctx = _view("promo_group", site, "Sommer", GROUP_TEMPLATE)
    assert "Gemeinsam" in html and "Alt" not in html
    assert ctx["own_page"].state == "inherit"
    _own(site, monkeypatch, "promo_group", "Sommer", _retitle("Nur hier"))
    html, _ctx = _view("promo_group", site, "Sommer", GROUP_TEMPLATE)
    assert "Nur hier" in html and "Gemeinsam" not in html and "Alt" not in html


# 116 ──────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b1b: части родителя — page() родителя")
def test_m6_foreign_object_parts_no_extra_query(site, monkeypatch):
    """Подкатегория показывает табы родителя по его СВОЕЙ структуре (вид «Tabs» строкой
    «Kategorien» копии), запросов — столько же, сколько при табах родителя по старому
    хосту; поле `structure` родителя не откладывается."""
    from apps.tenants import siteconfig

    tabs = {"key": "categories", "enabled": True, "style": "tabs"}
    brot = _category("brot")
    child = _category("brot-weizen", parent=brot)
    _category("brot-roggen", parent=brot)
    set_config(site, page_blocks={siteconfig.category_host("brot"): [tabs]})
    legacy(brot)
    legacy(child)
    _view("category", site, child.slug, CATEGORY_TEMPLATE)
    with CaptureQueriesContext(connection) as ctx:
        _html, c = _view("category", site, child.slug, CATEGORY_TEMPLATE)
    before = len(ctx.captured_queries)
    assert c["category_tabs"], "старый путь: табы родителя"

    set_config(site, page_blocks={})

    def mutate(value):
        value["rows"] = [r for r in value["rows"] if r.get("key") != "categories"] + [tabs]

    _own(site, monkeypatch, "category", brot, mutate)
    _view("category", site, child.slug, CATEGORY_TEMPLATE)
    with CaptureQueriesContext(connection) as ctx:
        _html, c = _view("category", site, child.slug, CATEGORY_TEMPLATE)
    assert c["category_tabs"], "табы родителя по его копии"
    assert len(ctx.captured_queries) == before


# 47 ───────────────────────────────────────────────────────────────────────────────────────


def _banner_on(kind, obj, title="Nur hier"):
    from apps.core import banners

    b = banners.create({"title": title, "image": {"url": "/media/hero/a.jpg"}})
    key = banners.place_key(kind, obj)
    banners.set_show_on(b, keep=[], add=[key], allowed={key})
    return b


@pytest.mark.xfail(strict=True, reason="M6b1b: место баннеров — по строкам страницы")
def test_m6_place_banners_from_page_rows(site, monkeypatch):
    """Блок «Banner dieser Seite» в копии категории глушит место по умолчанию; в мёртвом
    старом хосте наследующей — нет (там место по умолчанию рисует баннер)."""
    from apps.tenants import siteconfig

    cat = _category()
    _banner_on("category", cat)
    set_config(site, page_blocks={siteconfig.category_host("brot"): [PLACE]})
    _inherit("category", cat)
    html, _c = _view("category", site, "brot", CATEGORY_TEMPLATE)
    assert html.count("Nur hier") >= 1, "мёртвый хост не глушит место по умолчанию"

    def mutate(value):
        value["rows"].append(dict(PLACE, id="bp2"))

    set_config(site, page_blocks={})
    _own(site, monkeypatch, "category", cat, mutate)
    from apps.core import banners

    seen = []
    real = banners.place_block_present
    monkeypatch.setattr(
        banners, "place_block_present", lambda rows: seen.append(list(rows)) or real(rows)
    )
    html, _c = _view("category", site, "brot", CATEGORY_TEMPLATE)
    assert seen and any(r.get("id") == "bp2" for r in seen[0]), "строки копии"
    assert html.count("Nur hier") == 1, "баннер — один раз, на месте блока копии"


@pytest.mark.xfail(strict=True, reason="M6b1b: удаление баннера чистит выбор в копиях")
def test_m6_banner_delete_cleans_picks_in_structures(site, monkeypatch):
    from apps.core import banners
    from apps.core.models import Banner

    cat = _category()
    b = banners.create({"title": "Weg", "image": {"url": "/media/hero/a.jpg"}})
    keep = banners.create({"title": "Bleibt", "image": {"url": "/media/hero/b.jpg"}})
    pick = {
        "key": "banner",
        "id": "bp9",
        "enabled": True,
        "data": {"pick": [str(b.pk), str(keep.pk)]},
    }

    def mutate(value):
        value["rows"].append(pick)

    _own(site, monkeypatch, "category", cat, mutate)
    assert os_.code_of(os_.ref("category", cat), cat).split("@", 1)[1] in banners.places(site, b)
    banners.delete(site, b)
    assert not Banner.objects.filter(pk=b.pk).exists()
    cat.refresh_from_db()
    row = next(r for r in cat.structure["rows"] if r.get("id") == "bp9")
    assert row["data"]["pick"] == [str(keep.pk)]
    assert banners.places(site, b) == []


# 36: блок «Liste» в копии наследует раскладку копии ───────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b1b: «Liste» берёт конфиг страницы объекта")
def test_m6_list_block_in_copy_inherits_copy_layout(site, monkeypatch):
    from django.template import Context

    from apps.core import detail_parts
    from apps.tenants import siteconfig
    from apps.tenants.templatetags import siteui

    set_config(site, catalog_layout={"preset": "cols3"})
    cat = _category()

    def mutate(value):
        value["settings"]["catalog_layout"] = siteconfig.normalize(
            {"catalog_layout": {"preset": "cols5"}}
        )["catalog_layout"]

    _own(site, monkeypatch, "category", cat, mutate)
    request = _req("/sortiment/brot/", site)
    own_page = detail_parts.object_page(request, site.site_config, "category", cat)
    shared = siteconfig.normalize(site.site_config)
    lb = siteui.list_block(
        Context({"request": request, "site": shared, "own_page": own_page}),
        {"source": "products"},
    )
    assert lb["layout"]["preset"] == "cols5", lb.get("layout")


# долг M6b1a: блоки не зовут контекст-процессоры на каждый кусок ───────────────────────────


@pytest.mark.xfail(strict=True, reason="M6b1b: блоки рисуются контекстом страницы")
def test_m6_blocks_do_not_rerun_context_processors(site):
    """Шесть блоков страницы — столько же запросов, сколько один: тег `page_blocks` не
    прогоняет контекст-процессоры (`Membership.count` и др.) на каждый блок."""
    cat = _category()
    legacy(cat)
    counts = {}
    for n in (1, 6):
        rows = [text_block(f"pb-{i}", f"B{i}") for i in range(n)]
        set_config(site, page_blocks={"category": rows})
        _view("category", site, cat.slug, CATEGORY_TEMPLATE)
        with CaptureQueriesContext(connection) as ctx:
            _view("category", site, cat.slug, CATEGORY_TEMPLATE)
        counts[n] = len(ctx.captured_queries)
    assert counts[1] == counts[6], counts


# 38 ───────────────────────────────────────────────────────────────────────────────────────

#: файл → как он читает ключ конфига настройки, входящей в копию (§6.3). «page» — страница
#: объекта: значение берётся из конфига страницы (`detail_parts.page_config` / `setting()`)
#: до первого чтения; иначе — причина, почему это не страница объекта.
SETTING_READERS = {
    "apps/promotions/public_views.py": "page",
    "apps/core/list_blocks.py": "page: конфиг страницы приходит тегом `list_block`",
    "apps/tenants/siteconfig.py": "реестр и `normalize` ключей",
    "apps/core/page_settings.py": "реестр настроек типа и их писатель",
    "apps/core/studio_pages.py": "реестр настроек Студии",
    "apps/core/views.py": "кабинет: Студия правит настройки типа",
    "apps/core/site_schema.py": "экран «Seitenaufbau»: строки настроек типа",
    "apps/core/setup_steps.py": "мастер: готовность каталога",
    "apps/tenants/demo_kits.py": "сидер китов (M6b4)",
    "apps/tenants/sitetemplates.py": "готовые дизайны пишут настройки типа",
    "templates/tenant/site_home.html": "главная сайта в кабинете",
}


def _copy_setting_keys() -> set:
    keys = {"catalog_sort"}
    for kind in os_.KINDS:
        keys |= {os_.config_key(c) for c in os_.stored_setting_codes(kind)}
    return keys


def test_m6_copy_setting_readers_listed():
    """Каждый файл, где встречается ключ конфига настройки из копии (по реальным ключам —
    `page_settings._LAYOUT_KEYS`, `siteconfig._PAGE_BOOL_KEYS`, + `catalog_sort`), стоит в
    `SETTING_READERS`: «page» либо «не страница объекта» с причиной (Р3-A6)."""
    keys = _copy_setting_keys()
    assert {"catalog_layout", "catalog_show_filters", "catalog_subcats_first"} <= keys
    assert {"promo_index_layout", "detail_related_layout"} <= keys
    alts = "|".join(sorted(map(re.escape, keys)))
    pattern = re.compile(rf"""["']({alts})["']""")
    found = set()
    for base, glob in (("apps", "**/*.py"), ("templates", "**/*.html")):
        for path in (ROOT / base).glob(glob):
            rel = path.relative_to(ROOT).as_posix()
            if "/tests/" in rel or "/migrations/" in rel:
                continue
            if pattern.search(path.read_text(encoding="utf-8")):
                found.add(rel)
    assert found - set(SETTING_READERS) == set(), "новый читатель ключа настройки копии"
    assert set(SETTING_READERS) - found == set(), "строка без вхождений — снять"


# 40 ───────────────────────────────────────────────────────────────────────────────────────

#: массовые читатели, которым замер §6.4 дал основание для `defer("structure")`. Замер
#: M6b1b (2026-11-30): 400 товаров, копии у 30 %, копия 8 крупных блоков — 4,8 КБ текста,
#: в строке 674 Б (сжата, ниже порога TOAST); список товаров 24,1 мс без `defer` и
#: 24,4 мс с ним — основания нет, список пуст.
BULK_DEFER: dict = {}
BULK_READERS = ("apps/catalog/feed.py", "apps/aggregator/tasks.py", "apps/catalog/google.py")


def test_m6_bulk_readers_defer_structure():
    """`defer("structure")` — только у поимённого читателя, и он не зовёт `state_of` /
    `page()` (отложенное поле там — ошибка, а не скрытый запрос, Р3-D10)."""
    for rel in BULK_READERS:
        text = (ROOT / rel).read_text(encoding="utf-8")
        defers = re.search(r"""defer\([^)]*["']structure["']""", text)
        if rel not in BULK_DEFER:
            assert not defers, f"{rel}: defer без записи замера"
            continue
        assert defers, rel
        assert not re.search(r"\b(state_of|object_structure\.page)\(", text), rel
