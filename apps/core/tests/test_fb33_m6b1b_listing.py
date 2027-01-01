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


def test_m6_category_own_page_replaces_shared_and_old_host(site, monkeypatch):
    from apps.tenants import siteconfig

    old = siteconfig.category_host("brot")
    set_config(
        site,
        page_blocks={"category": [text_block("pb-a", "Gemeinsam")], old: [text_block("x", "Alt")]},
        catalog_show_filters=True,
    )
    cat = _category()
    legacy(cat)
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
    "apps/tenants/demo_marke.py": "данные кита, пишет сидер `demo_kits`",
    "apps/tenants/demo_hofladen.py": "данные кита, пишет сидер `demo_kits`",
    "apps/tenants/demo_outlet.py": "данные кита, пишет сидер `demo_kits`",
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

#: массовые читатели с `defer("structure")` по замеру §6.4: файл → функция, где строится
#: выборка. Первый замер M6b1b (синтетический повтор одной фразы: 4,8 КБ → 674 Б, разницы
#: нет) занижен. Перемер ревью БД (2026-11-30): 400 товаров, копии у 30 %, 12 блоков из
#: случайных немецких слов + `i18n` en/tr/ru/uk — текст копии 43,7 КБ, `pg_column_size`
#: 12,5 КБ (TOAST); лучшее из 7: список товаров 67–80 мс без `defer`, 25–26 мс с ним
#: (−61…68 %). `defer` — фидам товаров (поле не читают, `state_of`/`page()` не зовут);
#: листинг каталога рисует карточки общими путями витрины — там поле не откладывается.
BULK_DEFER = {
    "apps/catalog/google.py": "_active_products",
    "apps/promotions/public_views.py": "product_feed_xml",
}
BULK_READERS = ("apps/catalog/feed.py", "apps/aggregator/tasks.py", "apps/catalog/google.py")
_DEFER = re.compile(r"""defer\(\s*["']structure["']""")
_READS = re.compile(r"\b(state_of|object_structure\.page|\.structure)\b")


def _function_source(rel: str, name: str) -> str:
    import ast

    text = (ROOT / rel).read_text(encoding="utf-8")
    node = next(
        n for n in ast.walk(ast.parse(text)) if isinstance(n, ast.FunctionDef) and n.name == name
    )
    return ast.get_source_segment(text, node)


def test_m6_bulk_readers_defer_structure():
    """`defer("structure")` — только у поимённых читателей замера, и в их функции нет
    `state_of` / `page()` / чтения поля (отложенное поле там — ошибка, Р3-D10); прочие
    массовые читатели без `defer`."""
    for rel, name in BULK_DEFER.items():
        body = _function_source(rel, name)
        assert _DEFER.search(body), f"{rel}::{name}: нет defer"
        assert not _READS.search(body), f"{rel}::{name}: читает structure"
    for rel in BULK_READERS:
        if rel in BULK_DEFER:
            continue
        assert not _DEFER.search((ROOT / rel).read_text(encoding="utf-8")), rel


def test_m6_feeds_render_with_deferred_structure(site):
    """Фид товаров с отложенным полем строится без ошибки и без запроса поля на товар."""
    from apps.promotions import public_views

    for n in range(3):
        _category(f"feed-{n}")
    with CaptureQueriesContext(connection) as ctx:
        response = public_views.product_feed_xml(_req("/feed.xml", site))
    assert response.status_code == 200
    assert not any('"structure"' in q["sql"] for q in ctx.captured_queries)


# правки ревью M6b1b ───────────────────────────────────────────────────────────────────────


def _strip_host(html: str) -> str:
    html = re.sub(r'(name="csrfmiddlewaretoken" value=")[^"]*', r"\1", html)
    html = re.sub(r"\b[0-9a-f]{32}\b", "<hex>", html)  # одноразовые метки форм
    html = re.sub(r' data-pb-host="[^"]*"', "", html)
    return "\n".join(line.strip() for line in html.splitlines() if line.strip())


def _born(kind, obj, tenant):
    """Копия «не тронутого» объекта тем же путём, что перенос и сидер:
    `candidate(legacy=True)` → `write_system(caller="seed")`."""
    r = os_.ref(kind, obj)
    tenant.refresh_from_db()
    value = os_.candidate(tenant.site_config, r, obj, legacy=True)
    os_.write_system(r, value, caller="seed", src="seed", base=os_.fingerprint({}))
    obj.refresh_from_db()
    assert os_.state_of(obj) == "own"


@pytest.mark.parametrize(("kind", "anchor"), [("service", "video"), ("event", "idea")])
def test_m6_candidate_own_anchors_do_not_move_shared_blocks(site, kind, anchor):
    """Ревью HIGH: голые якоря разделов своего хоста — места СВОИХ блоков; кандидат не
    переносит их в общие строки (иначе общий блок встаёт после чужого якоря). Порядок
    блоков страницы копии — тот же, что у не тронутой."""
    from apps.core.tests.test_fb33_m6b1_storefront import _make, _render

    obj = legacy(_make(kind))
    r = os_.ref(kind, obj)
    set_config(
        site,
        page_blocks={
            os_.KINDS[kind].shared: [text_block("pb-g", "Gemeinsamxx")],
            # своё — перед якорем `anchor` своего хоста (место своего блока)
            os_.legacy_host(r, obj): [
                text_block("pb-e", "Eigenxx"),
                {"key": anchor, "enabled": True},
            ],
        },
    )
    old, _c = _render(kind, obj, site)
    _born(kind, obj, site)
    new, _c = _render(kind, obj, site)
    assert "Gemeinsamxx" in old and "Eigenxx" in old
    assert _strip_host(new) == _strip_host(old)


def test_m6_category_inherit_candidate_without_root_axes(site, monkeypatch):
    """Ревью MEDIUM: наследующая категория → своя копия без правок (не-legacy кандидат) —
    та же страница; оси корня каталога (вид «Regale» строками) без «Alle Kategorien» на
    категорию не переходят и в копии."""
    set_config(
        site,
        page_blocks={
            "catalog": [
                {"key": "categories", "style": "regale"},
                {"key": "main"},
                text_block("pb-a", "Gemeinsam"),
            ]
        },
    )
    cat = _category()
    _category("brot-weizen", parent=cat)
    _inherit("category", cat)
    before, _c = _view("category", site, "brot", CATEGORY_TEMPLATE)
    _own(site, monkeypatch, "category", cat)
    after, ctx = _view("category", site, "brot", CATEGORY_TEMPLATE)
    assert ctx["own_page"].state == "own"
    assert _strip_host(after) == _strip_host(before)


def _pick_block(*keys, bid="bp9"):
    return {"key": "banner", "id": bid, "enabled": True, "data": {"pick": [str(k) for k in keys]}}


def _cats_with_pick(site, monkeypatch, n, *keys, prefix="cat"):
    """`n` категорий со своей копией, в которой блок «Banner» выбирает `keys` (одна копия
    писателем, остальные — тем же значением)."""
    cats = [_category(f"{prefix}-{i}") for i in range(n)]

    def mutate(value):
        value["rows"].append(_pick_block(*keys))

    _own(site, monkeypatch, "category", cats[0], mutate)
    value = cats[0].structure
    type(cats[0])._base_manager.filter(pk__in=[c.pk for c in cats[1:]]).update(structure=value)
    return cats


def test_m6_banner_delete_survives_refused_copy(site, monkeypatch):
    """Ревью MEDIUM: отказ проверки копии при записи (`SchemaError`) не откатывает удаление
    баннера (не 500); выбор в копии остаётся мёртвой ссылкой."""
    from apps.core import banners
    from apps.core.models import Banner

    b = banners.create({"title": "Weg", "image": {"url": "/media/hero/a.jpg"}})
    _cats_with_pick(site, monkeypatch, 1, b.pk)
    monkeypatch.setattr(os_, "_narrows", lambda old, new: False)
    banners.delete(site, b)
    assert not Banner.objects.filter(pk=b.pk).exists()


def test_m6_banner_places_query_count_flat(site, monkeypatch):
    """Ревью MEDIUM: `places()` отбирает копии в БД — число запросов не зависит от числа
    копий, JSON копий не выгружается (копии без баннера не грузятся)."""
    from apps.core import banners

    b = banners.create({"title": "Weg", "image": {"url": "/media/hero/a.jpg"}})
    other = banners.create({"title": "Anders", "image": {"url": "/media/hero/b.jpg"}})
    _cats_with_pick(site, monkeypatch, 3, other.pk, prefix="other")
    counts = {}
    for n, prefix in ((1, "one"), (6, "six")):
        _cats_with_pick(site, monkeypatch, n, b.pk, prefix=prefix)
        with CaptureQueriesContext(connection) as ctx:
            got = banners.places(site, b)
        counts[n] = len(ctx.captured_queries)
        assert sum(p.startswith("catalog:") for p in got) == (1 if n == 1 else 7), got
        assert not any("other-" in p for p in got), got
        for q in ctx.captured_queries:
            head = q["sql"].split(" FROM ", 1)[0]
            assert "structure" not in head, q["sql"]
    assert counts[1] == counts[6], counts


def test_m6_banner_delete_past_web_cap(site, monkeypatch):
    """Ревью MEDIUM: копий больше `PATCH_WEB_MAX` — удаление чистит все (крутит
    `patch_system` по `remaining`), а не оставляет `pick` из мёртвых ключей."""
    from apps.core import banners

    b = banners.create({"title": "Weg", "image": {"url": "/media/hero/a.jpg"}})
    cats = _cats_with_pick(site, monkeypatch, os_.PATCH_WEB_MAX + 1, b.pk)
    banners.delete(site, b)
    left = [
        c.slug
        for c in type(cats[0])._base_manager.filter(pk__in=[c.pk for c in cats])
        if str(b.pk) in str(c.structure)
    ]
    assert left == []


def test_m6_banner_picks_tolerate_raw_json(monkeypatch):
    """Ревью MEDIUM: сырой JSON копии — `rows` не список, в `pick` словари и списки: обход
    берёт только строки, без `TypeError`."""
    from apps.core import banners

    assert list(banners._row_picks({"rows": {"a": 1}})) == []
    assert list(banners._row_picks({"rows": "x"})) == []
    seen = {}

    def fake(refs, transform, *, caller):
        seen["t"] = transform
        return os_.Patched(0, 0, [])

    monkeypatch.setattr(os_, "patch_system", fake)
    banners._drop_picks_in_structures({"k1"}, refs=[os_.Ref("category", "x")])
    value = {"rows": [{"key": "banner", "data": {"pick": [{"x": 1}, "k1", ["y"], "k2"]}}]}
    out = seen["t"](value)
    assert out["rows"][0]["data"]["pick"] == [{"x": 1}, ["y"], "k2"]
    assert seen["t"]({"rows": [{"data": {"pick": {"k1": 1}}}]}) is None
    assert seen["t"]({"rows": "x"}) is None


def test_m6_banner_place_of_deleted_category_skipped(site):
    """Ревью LOW: категория без слага (удалена) места «Wo zeigen» не даёт."""
    import uuid

    from apps.core import banners

    assert banners._structure_places([os_.Ref("category", uuid.uuid4())]) == []


def test_m6_place_rows_own_copy_of_this_object_only(site, monkeypatch):
    """Ревью LOW: строки своей копии — без чтения конфига и только для страницы ЭТОГО
    объекта (страница другой категории того же вида их не получает)."""
    from apps.core import detail_parts, page_settings
    from apps.tenants.templatetags import siteui

    cat = _category()
    other = _category("kuchen")
    legacy(other)

    def mutate(value):
        value["rows"].append(dict(PLACE, id="bp2"))

    _own(site, monkeypatch, "category", cat, mutate)
    request = _req("/sortiment/brot/", site)
    own_page = detail_parts.object_page(request, site.site_config, "category", cat)
    calls = []
    real = page_settings.raw_config
    monkeypatch.setattr(page_settings, "raw_config", lambda req: calls.append(1) or real(req))
    rows = siteui._place_rows({"own_page": own_page}, request, "category", cat)
    assert any(r.get("id") == "bp2" for r in rows) and calls == []
    rows = siteui._place_rows({"own_page": own_page}, request, "category", other)
    assert not any(r.get("id") == "bp2" for r in rows)


@pytest.mark.parametrize("bad", ["x" * (os_.GROUP_KEY_MAX + 1), "Som\x07mer"])
def test_m6_group_key_unreadable_no_query(site, bad):
    """Ревью LOW: `?gruppe=` длиннее `GROUP_KEY_MAX` или с управляющими символами —
    страница группы без запроса строки `PromoGroupPage`."""
    _promo_group("Sommer")
    with CaptureQueriesContext(connection) as ctx:
        _html, ctx_ = _view("promo_group", site, bad, GROUP_TEMPLATE)
    assert not any('"promotions_promogrouppage"' in q["sql"] for q in ctx.captured_queries)
    assert ctx_.get("own_page") is None


def test_m6_block_csrf_token_without_request(site, monkeypatch):
    """Ревью LOW: блок рисуется без `request` (`siteui._render_part`) — форма блока
    рассылки на странице категории получает непустой CSRF-токен."""
    cat = _category()

    def mutate(value):
        value["rows"].append({"key": "newsletter", "id": "nl1", "enabled": True, "data": {}})

    _own(site, monkeypatch, "category", cat, mutate)
    html, _c = _view("category", site, "brot", CATEGORY_TEMPLATE)
    tokens = re.findall(r'name="csrfmiddlewaretoken" value="([^"]*)"', html)
    assert tokens and all(tokens), tokens


def test_m6_copy_block_without_translation_marked_german(site, monkeypatch):
    """Ревью LOW: копия категории, язык `en` — `<div class="contents" lang="de">` ровно у
    блока без перевода."""
    from django.utils import translation

    set_config(site, page_blocks={"category": [text_block("pb-a", "Gemeinsam")]})
    cat = _category()

    def mutate(value):
        value["rows"].append(text_block("pb-b", "Nurdeutsch"))
        value.setdefault("i18n", {}).setdefault("en", {})["pb-a"] = {"data": {"title": "Shared EN"}}

    _own(site, monkeypatch, "category", cat, mutate)
    with translation.override("en"):
        html, _c = _view("category", site, "brot", CATEGORY_TEMPLATE)
    marked = re.findall(r'<div class="contents" lang="de">(.*?)</div>', html, re.S)
    assert "Shared EN" in html
    assert html.count('<div class="contents" lang="de">') == 1
    assert "Nurdeutsch" in html[html.index('<div class="contents" lang="de">') :]
    assert marked
