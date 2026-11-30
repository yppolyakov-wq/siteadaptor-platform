"""FB-33 M6c2b: замки правок ревью ИП-A (данные, черновик, читатели, блокировки).

План `docs/fb33-m6-plan-2026-11-27.md` §6.2 (строка 16 — читатели схемы), §7.2a (части
черновика), §7.3 (сброс), §7.4 (черновик и «Speichern»), §8.5 (права). Каждый замок — находка
ревью среза M6c2b (django, db, security).
"""

from __future__ import annotations

import re
import threading
import time
from types import SimpleNamespace

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import OperationalError, connection, connections, transaction
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import translation

from apps.core import aufbau_draft, site_schema
from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    category,
    full_rights,
    make_tenant,
    product,
    service,
    set_config,
    stored,
    text_block,
)
from apps.core.tests.test_fb33_m6c2_draft import (  # noqa: F401 — фикстуры модуля
    Owner,
    _code,
    _faq_row,
    _german,
    _list_row,
    _raw_config,
    _shared,
    _side_edit,
    _tr,
    _urlconf,
)
from apps.tenants import siteconfig
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db

GROUP = "Sommer"


@pytest.fixture
def site():
    before = getattr(connection, "tenant", None)
    tenant = make_tenant("online_shop")
    Tenant.objects.filter(pk=tenant.pk).update(disabled_modules=[])
    tenant.disabled_modules = []
    yield tenant
    connection.tenant = before


def _page(site, kind):
    """Страница своей структуры вида `kind` с общей структурой из двух текстовых блоков."""
    rows = [text_block("pb-a", "Gemeinsam"), text_block("pb-b", "Zweiter")]
    if kind == "product":
        _shared(site, *rows)
        return _code("product", product())
    if kind == "category":
        set_config(site, page_blocks={"catalog": [*rows, {"key": siteconfig.MAIN_LIST_KEY}]})
        return _code("category", category(slug="obst"))
    from apps.promotions.tests.factories import PromotionFactory

    PromotionFactory(group=GROUP, status="active")
    set_config(site, page_blocks={"promo_group": rows})
    return f"promo_group@{siteconfig.promo_group_host(GROUP)}"


def _object_of(code):
    r = os_.ref_for_code(code)
    return aufbau_draft._own_object(r)


def _screen(site, user, query):
    from apps.core.site_schema_views import site_schema_view

    request = RequestFactory().get("/dashboard/site/aufbau/", query)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=True)  # права — подменённый `allowed`
    site.refresh_from_db()
    request.tenant = site
    connection.tenant = site
    return site_schema_view(request).content.decode()


# HIGH-1 (django-1): экран без черновика показывает сохранённую копию ────────────────────────


@pytest.mark.parametrize("kind", ["product", "category", "promo_group"])
def test_m6r_screen_without_draft_shows_saved_copy(site, monkeypatch, kind):
    user = full_rights(monkeypatch)
    code = _page(site, kind)
    o = Owner(site, user)
    o.op(code, "add", block_type="text")
    assert o.commit(code)[0]
    assert aufbau_draft.get(o.req(), code) is None
    obj = _object_of(code)
    ids = [r["id"] for r in stored(obj)["rows"] if r.get("id")]
    assert len(ids) == 3
    site.refresh_from_db()
    cfg = siteconfig.normalize(site.site_config)
    host = code.split("@", 1)[1]
    refs = [b["ref"] for b in site_schema.blocks_for(cfg, code, host=host, tenant=site)]
    assert set(ids) <= set(refs)
    assert not [r for r in refs if r.startswith("shared:")], "блоки копии — не пунктиром"
    loaded = [it.get("id") for it in site_schema.load_items(cfg, False, host) if it.get("id")]
    assert set(ids) <= set(loaded)
    html = _screen(site, user, {"seite": code})
    for bid in ids:
        assert f'data-schema-block="{bid}"' in html


def test_m6r_screen_with_draft_has_no_dotted_duplicates(site, monkeypatch):
    """Черновик несёт общие блоки строками копии — пунктирных `shared:` двойников рядом нет."""
    user = full_rights(monkeypatch)
    code = _page(site, "product")
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-b")
    shown = aufbau_draft.overlay(
        siteconfig.normalize(site.site_config), aufbau_draft.get(o.req(), code)
    )
    refs = [b["ref"] for b in site_schema.blocks_for(shown, code, tenant=site)]
    assert "pb-a" in refs and "shared:pb-a" not in refs


def test_m6r_category_pages_own_first_by_state(site, monkeypatch):
    user = full_rights(monkeypatch)
    set_config(site, page_blocks={"catalog": [text_block("pb-a", "Katalog")]})
    category(slug="aaa", name="Aaa")
    cat = category(slug="zzz", name="Zzz")
    o = Owner(site, user)
    code = _code("category", cat)
    o.op(code, "add", block_type="text")
    assert o.commit(code)[0]
    site.refresh_from_db()
    pages = site_schema.category_pages(siteconfig.normalize(site.site_config))
    assert pages[0].code == code


# HIGH-2 (security-1): перевод строк «Zahlen» — та же форма, что у общего хоста ───────────────


STATS = {"key": "stats", "id": "pb-s", "enabled": True, "data": {"rows": []}}


def _stats_site(site, **extra):
    row = {**STATS, "data": {"rows": [{"value": "5", "label": "Jahre"}]}}
    _shared(site, text_block("pb-a", "Gemeinsam"), row, **extra)


def _stats_post(en):
    return {"panel_present": "1", "f_tr_rows_en": en}


def _render_en(site, obj):
    from apps.core.tests.test_fb33_m6b1_storefront import _render

    site.refresh_from_db()
    with translation.override("en"):
        html, _ctx = _render("product", obj, site)
    return html


def test_m6r_stats_rows_translation_on_copy(site, monkeypatch):
    user = full_rights(monkeypatch)
    _stats_site(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(
        code,
        "update",
        ref="pb-s",
        post=_stats_post("5 | Years"),
        fields={"tr_rows_en": "5 | Years"},
    )
    assert o.own(code)["copy"] is not None
    assert o.commit(code)[0]
    rows = stored(obj)["i18n"]["en"]["pb-s"]["data"]["rows"]
    assert rows == [{"value": "5", "label": "Years"}]
    assert "Years" in _render_en(site, obj)


def test_m6r_inherited_stats_translation_first_edit(site, monkeypatch):
    """Перевод `rows` списком у общего хоста + первая правка копии (A2) — правка проходит."""
    user = full_rights(monkeypatch)
    shared_tr = [{}, {"data": {"rows": [{"value": "5", "label": "Years"}]}}]
    _stats_site(site, i18n={"en": {"page_blocks": {"product_detail": shared_tr}}})
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "update", ref="pb-a", fields={"title": "Nur hier"})
    assert o.own(code)["copy"] is not None
    assert o.commit(code)[0]
    assert stored(obj)["i18n"]["en"]["pb-s"]["data"]["rows"][0]["label"] == "Years"
    assert "Years" in _render_en(site, obj)


# MEDIUM-1 (django-1): сброс снимает переводы черновика ───────────────────────────────────────


def test_m6r_reset_drops_btr(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    _tr(o, code, "pb-a", "Gemeinsam", "Shared EN")
    assert o.own(code)["copy"]["i18n"]["en"]["pb-a"]
    o.op(code, "reset")
    assert o.own(code)["copy"] is None
    assert "btr" not in o.own(code) and "btr_base" not in o.own(code)
    o.op(code, "toggle", ref="pb-b")
    d = o.own(code)
    assert not (d["copy"] or {}).get("i18n")


def test_m6r_reset_saved_i18n_is_inherited(site, monkeypatch):
    """После сброса «сохранённое» окна переводов — наследуемое, не старая копия."""
    from apps.core import block_i18n

    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    _tr(o, code, "pb-a", "Gemeinsam", "Copy EN")
    assert o.commit(code)[0]
    assert stored(obj)["i18n"]["en"]["pb-a"]["data"]["title"] == "Copy EN"
    o.op(code, "reset")
    site.refresh_from_db()
    cfg = siteconfig.normalize(site.site_config)
    saved = block_i18n.saved_for(cfg, o.own(code), "pb-a")
    assert "Copy EN" not in repr(saved)


# MEDIUM-2 (db-1): «Speichern» только частей сбрасывает кэш витрины один раз ─────────────────


@pytest.mark.parametrize("part", ["ofaq", "show_on"])
def test_m6r_part_only_commit_bumps_cache_once(
    site, monkeypatch, part, django_capture_on_commit_callbacks
):
    from apps.core import pagecache
    from apps.core.models import Banner

    user = full_rights(monkeypatch)
    banner = Banner.objects.create(title="B", show_on=["category:obst", "category:brot"])
    ofaq = {"key": "faq_ref", "id": "pb-ofaq", "enabled": True, "data": {"source": "object"}}
    ban = {"key": "banner", "id": "pb-ban", "enabled": True, "data": {"pick": [str(banner.pk)]}}
    _shared(site, text_block("pb-a", "Gemeinsam"), _faq_row(), ofaq, ban, _list_row())
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    _side_edit(o, site, code, obj, part, monkeypatch)
    assert o.own(code)["copy"] is None
    calls = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda schema: calls.append(schema))
    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            assert o.commit(code)[0]
            assert calls == [], "сброс кэша — после коммита"
    assert calls == [site.schema_name]


# MEDIUM-3 (db-2): переводы окна своей страницы — без N+1 ────────────────────────────────────


def _info_queries(site, user, n):
    rows = [text_block(f"pb-{i}", f"Block {i}") for i in range(5)]
    _shared(site, *rows)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    for i in range(n):
        _tr(o, code, f"pb-{i}", f"Block {i}", f"EN {i}")
    request = o.req()
    cfg = siteconfig.normalize(site.site_config)
    aufbau_draft.info(request, cfg, code)  # прогрев кэшей процесса
    cfg = siteconfig.normalize(site.site_config)
    with CaptureQueriesContext(connection) as ctx:
        aufbau_draft.info(request, cfg, code)
    return len(ctx.captured_queries)


def test_m6r_info_btr_queries_do_not_grow(site, monkeypatch):
    user = full_rights(monkeypatch)
    one = _info_queries(site, user, 1)
    five = _info_queries(site, user, 5)
    assert five == one


# MEDIUM-4 (db-3): превью общего типа — без сортировки по JSONB ─────────────────────────────


def test_m6r_inheriting_first_orders_by_pk_only(site):
    from apps.core import studio_pages

    product(name={"de": "Brot"})
    pt = next(p for p in studio_pages.PAGE_TYPES if p.code == "product")
    with CaptureQueriesContext(connection) as ctx:
        site_schema._preview_url(pt)
    sqls = [q["sql"] for q in ctx.captured_queries if "catalog_product" in q["sql"]]
    assert sqls
    for sql in sqls:
        tail = sql.split("ORDER BY", 1)[1] if "ORDER BY" in sql else ""
        # только индекс pk: ни выражения над `structure`, ни его псевдонима
        assert re.fullmatch(r'\s*"catalog_product"\."id" ASC(\s+LIMIT \d+)?\s*', tail), sql


# MEDIUM-5 (db-4): веб-писатель не ждёт блокировку бесконечно ───────────────────────────────


@pytest.mark.django_db(transaction=True)
def test_m6r_web_commit_lock_timeout(monkeypatch):
    before = getattr(connection, "tenant", None)
    site = make_tenant("online_shop")
    Tenant.objects.filter(pk=site.pk).update(disabled_modules=[])
    try:
        user = full_rights(monkeypatch)
        _shared(site)
        obj = product()
        code = _code("product", obj)
        o = Owner(site, user)
        o.op(code, "toggle", ref="pb-b")
        held, release = threading.Event(), threading.Event()

        def hold():
            try:
                with transaction.atomic():
                    type(obj).objects.select_for_update().filter(pk=obj.pk).first()
                    held.set()
                    release.wait(30)
            finally:
                connections.close_all()

        holder = threading.Thread(target=hold)
        holder.start()
        assert held.wait(10)
        started = time.monotonic()
        try:
            with pytest.raises(OperationalError):
                o.commit(code)
        finally:
            elapsed = time.monotonic() - started
            release.set()
            holder.join(10)
        limit = float(os_.WEB_LOCK_TIMEOUT.rstrip("s"))
        assert elapsed <= limit + 1
        assert stored(obj) == {"v": 1}
    finally:
        connection.tenant = before


def test_m6r_view_lock_timeout_message(site, monkeypatch):
    from django.contrib.messages import get_messages

    from apps.core import config_migration
    from apps.core.site_schema_views import site_schema_view

    full_rights(monkeypatch)
    _shared(site)
    code = _code("product", product())

    class Busy(Exception):
        sqlstate = config_migration.LOCK_NOT_AVAILABLE

    def busy(*a, **k):
        try:
            raise Busy()
        except Busy as cause:
            raise OperationalError("lock timeout") from cause

    monkeypatch.setattr(aufbau_draft, "commit", busy)
    request = RequestFactory().post("/dashboard/site/aufbau/", {"seite": code, "op": "save"})
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=True)
    request.tenant = site
    resp = site_schema_view(request)
    assert resp.status_code == 302
    said = [str(m) for m in get_messages(request)]
    assert "Bitte einen Moment warten und erneut versuchen." in said


# MEDIUM-6 (db-5): свои вопросы FAQ — объект `FOR NO KEY UPDATE` ─────────────────────────────


@pytest.mark.parametrize("parts", [("copy",), ("ofaq",), ("show_on",), ("copy", "ofaq", "show_on")])
def test_m6r_commit_locks_object_no_key(site, monkeypatch, parts):
    from apps.core.models import Banner

    user = full_rights(monkeypatch)
    banner = Banner.objects.create(title="B", show_on=["category:obst", "category:brot"])
    ofaq = {"key": "faq_ref", "id": "pb-ofaq", "enabled": True, "data": {"source": "object"}}
    ban = {"key": "banner", "id": "pb-ban", "enabled": True, "data": {"pick": [str(banner.pk)]}}
    _shared(site, text_block("pb-a", "Gemeinsam"), _faq_row(), ofaq, ban, _list_row())
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    for part in parts:
        if part == "copy":
            o.op(code, "toggle", ref="pb-a")
        else:
            _side_edit(o, site, code, obj, part, monkeypatch)
    with CaptureQueriesContext(connection) as ctx:
        assert o.commit(code)[0]
    sqls = [q["sql"] for q in ctx.captured_queries]
    locks = [(i, s) for i, s in enumerate(sqls) if " FOR " in s and "UPDATE" in s]
    objects = [i for i, s in locks if "catalog_product" in s]
    assert bool(objects) == bool({"copy", "ofaq"} & set(parts))
    for i in objects:
        assert "FOR NO KEY UPDATE" in sqls[i], sqls[i]
    later = [i for i, s in locks if ("catalog_product" in s or "core_banner" in s)]
    tenants = [i for i, s in locks if "tenants_tenant" in s]
    assert tenants and later and max(tenants) < min(later)


# MEDIUM-7 (sec-1): «eigene Struktur übernehmen» — только у категории ────────────────────────


@pytest.mark.parametrize("kind", ["product", "service", "promo_group"])
def test_m6r_adopt_refused_off_category(site, monkeypatch, kind):
    user = full_rights(monkeypatch)
    if kind == "service":
        _shared(site)
        code = _code("service", service())
    else:
        code = _page(site, kind)
    o = Owner(site, user)
    with pytest.raises(site_schema.SchemaError) as err:
        o.op(code, "adopt")
    assert err.value.args[0] == "op"
    assert o.own(code) is None


# MEDIUM-8 (sec-2): «auf alle Listen» на странице своей структуры — отказ ─────────────────────


def test_m6r_apply_all_refused_on_own_page(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    with pytest.raises(site_schema.SchemaError) as err:
        aufbau_draft.setting_op(o.req({}), site, code, "product_related", "cols2", apply_all=True)
    assert err.value.args[0] == "setting"
    assert o.own(code) is None


# LOW ─────────────────────────────────────────────────────────────────────────────────────


def test_m6r_write_rechecks_type_under_lock(site, monkeypatch):
    """(a) Тип страницы выключили между входом и блокировкой — запись отказана."""
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    r = os_.ref("product", obj)
    value = os_.candidate(site.site_config, r, obj)
    seen = []

    def flaky(type_code, tenant=None):
        seen.append(type_code)
        return False  # выключили после входа операции

    monkeypatch.setattr(os_, "_type_active", flaky)
    with pytest.raises(ValueError):
        os_.write(r, value, user=user, base=os_.fingerprint({"v": 1}), tenant=site)
    assert seen and stored(obj) == {"v": 1}


def test_m6r_group_host_batch_equals_single(site, monkeypatch):
    """(b) Страница группы без акций со своей структурой: пакетный и одиночный `host_for`."""
    from apps.promotions.models import PromoGroupPage

    host = siteconfig.promo_group_host("Verwaist")
    PromoGroupPage.objects.create(
        key="Verwaist", host=host, structure={"v": 1, "rows": [text_block("pb-x", "X")]}
    )
    code = f"promo_group@{host}"
    known = site_schema.known_slugs_for("promo_group")
    batch = site_schema.host_for(code, **site_schema.known_live_kwargs("promo_group", known))
    assert batch == site_schema.host_for(code) == host


def test_m6r_own_info_does_not_swallow_attribute_error(site, monkeypatch):
    """(c) `_own_info` ловит только `SchemaError`."""
    user = full_rights(monkeypatch)
    _shared(site)
    code = _code("product", product())
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-b")

    def boom(*a, **k):
        raise AttributeError("bug")

    monkeypatch.setattr(aufbau_draft, "_own_target", boom)
    with pytest.raises(AttributeError):
        aufbau_draft.info(o.req(), siteconfig.normalize(site.site_config), code)


def test_m6r_bump_failure_logged(caplog, monkeypatch):
    """(d) `bump_storefront_cache` вернул False — в журнале."""
    from apps.core import pagecache

    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda schema: False)
    with caplog.at_level("WARNING", logger="apps.core.object_structure"):
        os_._bump("s1")
    assert any("s1" in r.getMessage() for r in caplog.records)


def test_m6r_old_object_commit_path_removed():
    """(e) Старый путь записи объекта (`_commit_object`, `_commit_sections`) недостижим —
    удалён; страницы объектов пишет только `_own_commit`."""
    assert not hasattr(aufbau_draft, "_commit_object")
    assert not hasattr(aufbau_draft, "_commit_sections")
    assert all(aufbau_draft.is_own_code(f"{k}@{k}:x") for k in site_schema.OBJECT_KINDS)


def test_m6r_tour_has_no_show_on(site, monkeypatch):
    """(f) У тура «Wo zeigen» нет: часть не разрешена, правка отказана на входе."""
    from apps.events.models import Tour

    assert aufbau_draft.side_part_allowed("show_on", "tour") is False
    assert aufbau_draft.side_part_allowed("show_on", "event") is True
    user = full_rights(monkeypatch)
    set_config(site, page_blocks={"event_detail": [text_block("pb-a", "A")]})
    tour = Tour.objects.create(title="T", slug="t-ob", is_published=True)
    code = _code("tour", tour)
    o = Owner(site, user)
    with pytest.raises(site_schema.SchemaError):
        o.op(code, "places", ref="pb-a", post={"value": "add"})
    assert o.own(code) is None


def test_m6r_orphan_group_names_need_view_right(site, monkeypatch):
    """(g) Имена осиротевших групп — только с правом просмотра групп."""
    from apps.core.tests.test_fb33_m6a2_support import rights
    from apps.promotions.models import PromoGroupPage

    host = siteconfig.promo_group_host("Geheim")
    PromoGroupPage.objects.create(
        key="Geheim", host=host, structure={"v": 1, "rows": [text_block("pb-x", "X")]}
    )
    cfg = siteconfig.normalize(site.site_config)
    weak = rights(monkeypatch, "site-schema")
    assert not [p for p in site_schema.promo_group_pages(cfg, user=weak) if "Geheim" in p.label]
    strong = full_rights(monkeypatch)
    assert [p for p in site_schema.promo_group_pages(cfg, user=strong) if "Geheim" in p.label]


def test_m6r_code_for_path_skips_inactive_without_view(site, monkeypatch):
    """(h) Неактивный объект без права просмотра вида — общая строка типа."""
    from django.urls import reverse

    from apps.core.tests.test_fb33_m6a2_support import rights
    from apps.events.models import Tour

    set_config(site, page_blocks={"event_detail": [text_block("pb-a", "A")]})
    obj = Tour.objects.create(title="Still", slug="still-ob", is_published=False)
    r = os_.ref("tour", obj)
    os_.write(
        r,
        os_.candidate(site.site_config, r, obj),
        user=full_rights(monkeypatch),
        base=os_.fingerprint({"v": 1}),
        tenant=site,
    )
    path = reverse("storefront-tour", args=[obj.slug])
    weak = rights(monkeypatch, "site-schema")
    assert "@" not in site_schema.code_for_path(site, path, user=weak)
    strong = full_rights(monkeypatch)
    assert site_schema.code_for_path(site, path, user=strong) == _code("tour", obj)


def test_m6r_prune_keeps_draft_of_inactive_category(site, monkeypatch):
    """(i) Черновик неактивной категории (вне выбора страниц) экран не стирает."""
    user = full_rights(monkeypatch)
    set_config(site, page_blocks={"catalog": [text_block("pb-a", "Katalog")]})
    cat = category(slug="ruhe", is_active=False)
    code = _code("category", cat)
    o = Owner(site, user)
    o.op(code, "add", block_type="text")
    assert o.own(code) is not None
    _screen_with_session(site, user, o, {"seite": "home"})
    assert o.own(code) is not None


def _screen_with_session(site, user, owner, query):
    from apps.core.site_schema_views import site_schema_view

    request = RequestFactory().get("/dashboard/site/aufbau/", query)
    SessionMiddleware(lambda r: None).process_request(request)
    request.session = owner.session
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=True)
    site.refresh_from_db()
    request.tenant = site
    connection.tenant = site
    return site_schema_view(request)


def test_m6r_inherit_category_rows_empty(site, monkeypatch):
    """(j) Наследующая категория: строк своего хоста у окна ★ нет (старый хост не читается)."""
    from apps.core import page_window

    host = siteconfig.category_host("alt")
    set_config(
        site,
        page_blocks={
            "catalog": [text_block("pb-c", "Katalog")],
            host: [
                {"key": siteconfig.MAIN_LIST_KEY, "style": "tabs"},
                text_block("pb-old", "Alt"),
            ],
        },
    )
    cat = category(slug="alt")
    assert os_.state_of(cat) == os_.STATE_INHERIT
    cfg = siteconfig.normalize(site.site_config)
    assert page_window._category_rows(cfg, host, cat) == []
