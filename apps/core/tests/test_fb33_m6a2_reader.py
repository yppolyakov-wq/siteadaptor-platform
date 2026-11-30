"""FB-33 M6a2: чтение своей структуры — `page()`, состояние, счёт, потери, мёртвые хосты.

План `docs/fb33-m6-plan-2026-11-27.md` §6.1 (`page()`, битая копия, «пусто» старых функций),
§6.4–§6.5 (запросы, счёт «Gilt für …»), §7.3 (список потерь), §5.1 (`dead_hosts`); замки §15
28–30, 34, 35, 112, 114. Вызовов из витрины ещё нет (M6b1a) — замки зовут ядро напрямую.
"""

from __future__ import annotations

import copy
import logging

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    body,
    category,
    event,
    full_rights,
    legacy,
    product,
    promo,
    rights,
    set_config,
    site_ctx,
    stored,
    text_block,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def site():
    yield from site_ctx()


def _own(site, user, kind, obj, mutate=None, **config):
    if config:
        set_config(site, **config)
    r = os_.ref(kind, obj)
    value = os_.candidate(site.site_config, r, obj)
    if mutate:
        mutate(value)
    os_.write(r, value, user=user, base=os_.fingerprint(stored(obj)))
    obj.refresh_from_db()
    return r


# 28 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "broken",
    [
        "not a dict",
        {"v": 1, "rows": "nope"},
        {"v": 1, "rows": [], "sections": {}, "settings": {}},
        {"v": 1, "rows": [], "src": "evil"},
    ],
)
def test_m6_broken_copy_renders_inherit_keeps_other_translations(site, monkeypatch, caplog, broken):
    shared = [text_block("pb-a", "Gemeinsam")]
    tr = {"en": {"page_blocks": {"product_detail": [{"data": {"title": "Shared"}}]}}}
    set_config(site, page_blocks={"product_detail": shared}, i18n=tr)
    good, bad = product(), product()
    type(bad)._base_manager.filter(pk=bad.pk).update(structure=broken)
    bad.refresh_from_db()
    os_._WARNED.clear()
    with caplog.at_level(logging.WARNING, logger="apps.core.object_structure"):
        page = os_.page(site.site_config, "product", bad)
        os_.page(site.site_config, "product", type(bad).objects.get(pk=bad.pk))
    assert page.state == "inherit"
    assert [x["id"] for x in page.rows] == ["pb-a"]
    assert sum("broken structure" in m for m in caplog.messages) <= 1
    # перевод общей страницы и соседних страниц не гаснет
    assert page.overlay("en") == [{"data": {"title": "Shared"}}]
    assert os_.page(site.site_config, "product", good).overlay("en") == [
        {"data": {"title": "Shared"}}
    ]
    assert site.site_config["i18n"] == tr, "оверлей копии в общий i18n не вливается"


# 29 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_marked_object_ignores_legacy_everywhere(site):
    p = product(page_override={"hidden": ["reviews"], "layout": "tabs", "blocks_first": True})
    host = f"product:{p.pk.hex}"
    set_config(
        site,
        page_blocks={"product_detail": [], host: [text_block("pb-own", "Alt")]},
        _object_override={p.pk.hex: {"hidden": ["description"]}},
    )
    cfg = site.site_config
    assert os_.state_of(p) == "inherit"
    assert os_._raw(p) == {}
    assert os_.own_blocks(cfg, "product", p) == []
    assert os_.blocks_first(p, "product") is False
    assert os_.deviations(p, "catalog") == 0
    assert "reviews" not in os_.effective_hidden(cfg, "catalog", p)
    assert "description" not in os_.effective_hidden(cfg, "catalog", p), "черновик не читается"
    assert os_.effective_layout(cfg, "product", p) == ""
    page = os_.page(cfg, "product", p)
    assert page.state == "inherit" and not page.own_ids and not page.legacy_host
    assert "reviews" not in page.hidden and page.layout == ""
    # тот же объект «не тронут» — старое хранилище как сегодня
    legacy(p)
    assert os_.own_blocks(cfg, "product", p) and os_.deviations(p, "catalog") == 2
    page = os_.page(cfg, "product", p)
    assert page.state == "legacy" and page.own_ids == {"pb-own"} and page.legacy_host == host
    # M6c2a (§19.11 M6b1a-7): черновик старой формы превью — тот же, что у `effective_*`
    assert page.hidden == os_.effective_hidden(cfg, "catalog", p) and "description" in page.hidden
    plain = {k: v for k, v in cfg.items() if k != "_object_override"}
    page = os_.page(plain, "product", p)
    assert "reviews" in page.hidden and page.layout == "tabs"


# 30 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_state_from_loaded_instance_no_query(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    _own(site, user, "product", p)
    loaded = type(p).objects.get(pk=p.pk)
    with CaptureQueriesContext(connection) as ctx:
        assert os_.state_of(loaded) == "own"
        page = os_.page(site.site_config, "product", loaded)
        os_.page(site.site_config, "product", loaded)  # памятка — один разбор на рендер
    assert page.state == "own"
    assert len(ctx.captured_queries) == 0, [q["sql"] for q in ctx.captured_queries]


def test_m6_states_batch_one_query(site, monkeypatch):
    user = full_rights(monkeypatch)
    a, b, c = product(), product(), legacy(product())
    _own(site, user, "product", a)
    with CaptureQueriesContext(connection) as ctx:
        got = os_.states("product", [a.pk, b.pk, c.pk])
    assert len(ctx.captured_queries) == 1
    assert got == {a.pk: "own", b.pk: "inherit", c.pk: "legacy"}
    type(b)._base_manager.filter(pk=b.pk).update(structure={"v": 7, "rows": []})
    assert os_.states("product", [b.pk]) == {b.pk: "inherit"}, "незнакомая версия — наследует"


def test_m6_states_does_not_select_structure(site):
    import re

    p = product()
    with CaptureQueriesContext(connection) as ctx:
        os_.states("product", [p.pk])
    sql = ctx.captured_queries[0]["sql"]
    select = sql.split(" FROM ", 1)[0]
    # колонка не выбирается сама по себе — только проверки ключей (`?`, `->`)
    bare = re.findall(r'"structure"\s*(?:,|$)', select)
    assert not bare, select
    assert "structure" in select  # аннотации есть


def test_m6_state_of_deferred_raises(site):
    p = product()
    deferred = type(p).objects.defer("structure").get(pk=p.pk)
    with pytest.raises(os_.StructureDeferred):
        os_.state_of(deferred)
    with CaptureQueriesContext(connection) as ctx:
        assert os_.own_blocks({}, "product", deferred) == []  # старые функции — без запроса
    assert len(ctx.captured_queries) == 0


# 34 ───────────────────────────────────────────────────────────────────────────────────────


def _tour(slug):
    from apps.events.models import Tour

    return Tour.objects.create(title={"de": f"Tour {slug}"}, slug=slug)


def test_m6_counts_per_shared_host_two_queries(site, monkeypatch):
    user = full_rights(monkeypatch)
    e1, e2, t1 = event(), event(), _tour("t1")
    _own(site, user, "event", e1)
    _own(site, user, "tour", t1)
    with CaptureQueriesContext(connection) as ctx:
        got = os_.counts(site.site_config, "event", None)
    assert len(ctx.captured_queries) == 4, "два запроса на модель, без имён без права"
    assert got["kinds"] == ("event", "tour") and got["shared_host"] == "event_detail"
    assert (got["total"], got["own"], got["inherit"]) == (3, 2, 1)
    assert str(got["objects"]) == "Veranstaltungen und Touren"
    assert os_.counts(site.site_config, "tour", None)["total"] == 3
    # поправка черновика: новая копия на этой странице — «gilt für» на одну меньше
    assert os_.counts(site.site_config, "event", None, delta=-1)["own"] == 3
    assert e2.pk


def test_m6_counts_include_legacy_differences(site, monkeypatch):
    user = full_rights(monkeypatch)
    own, overridden, hosted, plain = product(), product(), product(), product()
    _own(site, user, "product", own)
    legacy(overridden)
    type(overridden)._base_manager.filter(pk=overridden.pk).update(
        page_override={"hidden": ["reviews"]}
    )
    legacy(hosted)
    legacy(plain)
    set_config(site, page_blocks={f"product:{hosted.pk.hex}": [text_block("x", "X")]})
    got = os_.counts(site.site_config, "product", None)
    assert (got["total"], got["own"]) == (4, 3)
    cat_a, cat_b = legacy(category(slug="alt")), legacy(category(slug="neu"))
    set_config(site, page_blocks={"catalog:alt": [text_block("c", "C")]})
    assert os_.counts(site.site_config, "category", None)["own"] == 1
    assert cat_b.pk and cat_a.pk


def test_m6_counts_names_only_with_view_right(site, monkeypatch):
    user = full_rights(monkeypatch)
    items = [product(name={"de": f"Brot {i:02d}"}) for i in range(os_.OWN_NAMES_MAX + 3)]
    for p in items:
        _own(site, user, "product", p)
    with CaptureQueriesContext(connection) as ctx:
        got = os_.counts(site.site_config, "product", user)
    assert len(ctx.captured_queries) == 3
    assert got["names"] == [f"Brot {i:02d}" for i in range(os_.OWN_NAMES_MAX)]
    assert got["more"] == 3
    blind = rights(monkeypatch, "site-schema", "catalog:product-edit")
    got = os_.counts(site.site_config, "product", blind)
    assert got["names"] is None and got["more"] == 0 and got["own"] == len(items)
    assert os_.counts(site.site_config, "product", None)["names"] is None


# 35 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_losses_cover_edited_copied_blocks(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    shared = [text_block("pb-z", "Unsere Zutaten"), text_block("pb-q", "Qualität")]
    tr = {"en": {"page_blocks": {"product_detail": [{}, {"data": {"title": "Quality"}}]}}}

    def edit(value):
        value["rows"][0]["data"]["title"] = "Unsere Zutaten heute"
        value["rows"].append(text_block("pb-own", "Nur hier"))
        value["rows"].append(
            {"key": "banner", "id": "pb-ban", "enabled": True, "data": {"from_page": True}}
        )
        value["i18n"]["en"]["pb-q"] = {"data": {"title": "Our quality"}}
        value["sections"]["hidden"].append("reviews")

    _own(site, user, "product", p, edit, page_blocks={"product_detail": shared}, i18n=tr)
    lines = os_.losses(site.site_config, os_.ref("product", p), p, body(stored(p)))
    kinds = [x["kind"] for x in lines]
    assert kinds[:3] == ["own_blocks", "edited_blocks", "settings"]
    own_line = next(x for x in lines if x["kind"] == "own_blocks")
    assert "„Nur hier“" in own_line["text"]
    edited = next(x for x in lines if x["kind"] == "edited_blocks")
    assert edited["n"] == 2 and "„Unsere Zutaten heute“" in edited["text"]
    assert "„Qualität“" in edited["text"], "правленый только перевод — тоже потеря"
    assert "ausgeblendet" in next(x for x in lines if x["kind"] == "settings")["text"]


def test_m6_losses_empty_long_unnamed(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    r = _own(site, user, "product", p)
    assert [x["text"] for x in os_.losses(site.site_config, r, p, body(stored(p)))] == [
        "Dabei geht nichts verloren."
    ]

    def many(value):
        value["rows"] = [text_block(f"pb-{i}", f"B{i:02d}") for i in range(os_.OWN_NAMES_MAX + 4)]
        value["rows"].append({"key": "faq_ref", "id": "pb-faq", "enabled": True, "data": {}})

    q = product()
    r = _own(site, user, "product", q, many)
    line = os_.losses(site.site_config, r, q, body(stored(q)))[0]
    assert line["n"] == os_.OWN_NAMES_MAX + 5
    assert line["text"].count("„") == os_.OWN_NAMES_MAX
    assert "und 5 weitere" in line["text"]
    unnamed = copy.deepcopy(body(stored(q)))
    unnamed["rows"] = [{"key": "faq_ref", "id": "pb-faq", "enabled": True, "data": {}}]
    text = os_.losses(site.site_config, r, q, unnamed)[0]["text"]
    assert "„“" not in text and "„" in text, "блок без заголовка — название вида (Y-8)"


# 112 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_dead_hosts_queries_only_config_hosts(site):
    marked, old = product(), legacy(product())
    for _ in range(5):
        product()  # таблица больше хостов конфига — целиком не читается
    cat = category(slug="tot")
    pr = promo()
    set_config(
        site,
        page_blocks={
            f"product:{marked.pk.hex}": [text_block("a", "A")],
            f"product:{old.pk.hex}": [text_block("b", "B")],
            "catalog:tot": [text_block("c", "C")],
            f"promo:{pr.pk.hex}": [text_block("d", "D")],
            "product_detail": [],
        },
    )
    with CaptureQueriesContext(connection) as ctx:
        dead = os_.dead_hosts(site.site_config)
    assert dead == sorted([f"product:{marked.pk.hex}", "catalog:tot", f"promo:{pr.pk.hex}"])
    assert len(ctx.captured_queries) == 3, "один запрос на вид"
    for q in ctx.captured_queries:
        assert " IN (" in q["sql"], q["sql"]
    assert cat.pk


# 114 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_marked_object_ignores_page_style_under_legacy_read(site, monkeypatch):
    monkeypatch.setenv("PAGE_LEGACY_READ", "1")
    cat = category(slug="stil")
    type(cat)._base_manager.filter(pk=cat.pk).update(page_style="grid")
    cat.refresh_from_db()
    assert os_.page_style(cat) == ""
    legacy(cat)
    assert os_.page_style(cat) == "grid"
    pr = promo()
    type(pr)._base_manager.filter(pk=pr.pk).update(page_style="hero")
    pr.refresh_from_db()
    assert os_.page_style(pr) == ""
    assert os_.page_style(legacy(pr)) == "hero"
