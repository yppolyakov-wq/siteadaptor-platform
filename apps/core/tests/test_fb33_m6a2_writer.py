"""FB-33 M6a2: писатель своей структуры — права, проверка, блокировки, сверки, кэш.

План `docs/fb33-m6-plan-2026-11-27.md` §4.2–§4.4 (формат v1, потолки), §5.1–§5.4 (API, порядок
`write`, `patch_system`, `validate`), §7.1 (кандидат), §8.4 (кэш); замки §15 13–15, 17–27,
32, 33, 36, 107–111.
"""

from __future__ import annotations

import copy
import logging

import pytest
from django.db.models.signals import post_save

from apps.core import object_structure as os_
from apps.core.site_schema import SchemaError
from apps.core.tests.test_fb33_m6a2_support import (
    WEBSITE,
    body,
    event,
    full_rights,
    legacy,
    product,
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


def _copy_of(site, kind, obj, **config):
    if config:
        set_config(site, **config)
    r = os_.ref(kind, obj)
    return r, os_.candidate(site.site_config, r, obj)


def _write(r, obj, value, user, **kw):
    return os_.write(r, value, user=user, base=os_.fingerprint(stored(obj)), **kw)


# 13 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_write_without_user_is_refused(site, monkeypatch):
    full_rights(monkeypatch)
    p = product()
    r, value = _copy_of(site, "product", p)
    with pytest.raises(SchemaError, match="rights"):
        _write(r, p, value, None)
    with pytest.raises(SchemaError, match="rights"):
        os_.require(None, r)
    assert stored(p) == {"v": 1}


# 14 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("granted", [(WEBSITE,), ("catalog:product-edit",), ()])
def test_m6_write_requires_both_rights_even_when_diff_empty(site, monkeypatch, granted):
    """Копия, равная общей (отличий нет), всё равно требует обоих прав."""
    user = rights(monkeypatch, *granted)
    p = product()
    r, value = _copy_of(site, "product", p)
    with pytest.raises(SchemaError, match="rights"):
        _write(r, p, value, user)
    with pytest.raises(SchemaError, match="rights"):
        _write(r, p, None, user)  # сброс — тоже запись
    assert stored(p) == {"v": 1}
    user = rights(monkeypatch, WEBSITE, "catalog:product-edit")
    _write(r, p, value, user)
    assert "rows" in stored(p)


# 15 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_kind_without_edit_route_denies(site, monkeypatch):
    user = full_rights(monkeypatch)
    from apps.core import view_perms

    monkeypatch.setattr(view_perms, "allowed", lambda *_a: True)
    p = product()
    r, value = _copy_of(site, "product", p)
    import dataclasses

    monkeypatch.setitem(
        os_.KINDS, "product", dataclasses.replace(os_.KINDS["product"], edit_route="")
    )
    with pytest.raises(SchemaError, match="rights"):
        _write(r, p, value, user)
    with pytest.raises(SchemaError, match="kind"):
        os_.write(os_.Ref("ghost", p.pk), value, user=user, base="")
    with pytest.raises(SchemaError, match="rights"):
        os_.require(user, os_.Ref("ghost", p.pk))


# 17 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_write_validates_overlay_settings_top_keys(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    shared = [text_block("pb-a", "Zutaten")]
    r, value = _copy_of(site, "product", p, page_blocks={"product_detail": shared})
    cases = {
        "keys": {**value, "extra": 1},
        "settings": {**value, "settings": {}},
        "settings_value": {**value, "settings": {"product_related": {"preset": "nope"}}},
        "i18n_lang": {**value, "i18n": {"xx": {"pb-a": {"data": {"title": "A"}}}}},
        "i18n_id": {**value, "i18n": {"en": {"pb-zz": {"data": {"title": "A"}}}}},
        "i18n_field": {**value, "i18n": {"en": {"pb-a": {"data": {"url": "x"}}}}},
        "i18n_cap": {**value, "i18n": {"en": {"pb-a": {"data": {"title": "x" * 201}}}}},
        "sections": {**value, "sections": {**value["sections"], "extra": []}},
        "unknown_section": {
            **value,
            "sections": {**value["sections"], "hidden": ["nope"]},
        },
    }
    for name, bad in cases.items():
        with pytest.raises(SchemaError):
            _write(r, p, bad, user)
            pytest.fail(name)
        assert stored(p) == {"v": 1}, name
    ok = {**value, "i18n": {"en": {"pb-a": {"data": {"title": "Ingredients"}}}}}
    _write(r, p, ok, user)
    assert stored(p)["i18n"] == {"en": {"pb-a": {"data": {"title": "Ingredients"}}}}


# 18 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_write_refuses_truncation(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    r, value = _copy_of(site, "product", p)
    many = {**value, "rows": [text_block(f"pb-{i}", f"T{i}") for i in range(31)]}
    with pytest.raises(SchemaError, match="too_many"):
        _write(r, p, many, user)
    banned = {**value, "rows": [{"key": "site_search", "id": "pb-s", "enabled": True, "data": {}}]}
    with pytest.raises(SchemaError, match="rows"):
        _write(r, p, banned, user)
    no_id = {**value, "rows": [{"key": "text", "enabled": True, "data": {"title": "x"}}]}
    with pytest.raises(SchemaError, match="rows"):
        _write(r, p, no_id, user)
    assert stored(p) == {"v": 1}
    thirty = {**value, "rows": [text_block(f"pb-{i}", f"T{i}") for i in range(30)]}
    _write(r, p, thirty, user)
    assert len(stored(p)["rows"]) == 30


# 19 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["product", "event", "promo", "category", "promo_group"])
def test_m6_copy_materializes_every_key(site, monkeypatch, kind):
    """Каждый код настроек вида — в копии, в том числе со значением по умолчанию; разделы —
    все четыре ключа; поздняя общая правка в копию не протекает."""
    from apps.core.tests import test_fb33_m6a2_support as sup

    user = full_rights(monkeypatch)
    if kind == "promo_group":
        sup.promo(group="Sommer")
        obj, r = None, os_.Ref("promo_group", "Sommer")
    else:
        obj = {"product": sup.product, "event": sup.event, "promo": sup.promo}.get(
            kind, sup.category
        )()
        r = os_.ref(kind, obj)
    value = os_.candidate(site.site_config, r, obj)
    assert set(value["settings"]) == set(os_.stored_setting_codes(kind))
    assert set(value["sections"]) == {"hidden", "order", "seen", "layout"}
    base = os_.fingerprint(stored(obj) if obj is not None else {})
    os_.write(r, value, user=user, base=base)
    saved = (
        stored(obj) if obj is not None else os_.group_page("Sommer").structure
    )  # строку группы создал писатель
    assert set(saved["settings"]) == set(os_.stored_setting_codes(kind))
    if kind == "category":
        set_config(site, catalog_sort="price_asc", catalog_show_filters=False)
        if obj is not None:
            obj.refresh_from_db()
        own = os_.page(site.site_config, kind, obj)
        assert os_.setting(own, site.site_config, "catalog_sort") == "newest"
        assert os_.setting(own, site.site_config, "catalog_filters") is True
    assert sorted(os_.page_setting_codes("product")) == sorted(
        ["product_detail_layout", "product_related"]
    )


# 20 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_copy_translations_by_block_id_survive_reorder(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    shared = [text_block("pb-a", "Erste"), text_block("pb-b", "Zweite")]
    tr = {"en": {"page_blocks": {"product_detail": [{"data": {"title": "First"}}, {}]}}}
    r, value = _copy_of(site, "product", p, page_blocks={"product_detail": shared}, i18n=tr)
    assert value["i18n"] == {"en": {"pb-a": {"data": {"title": "First"}}}}
    value["rows"] = list(reversed(value["rows"]))
    _write(r, p, value, user)
    p.refresh_from_db()
    own = os_.page(site.site_config, "product", p)
    assert [x["id"] for x in own.rows] == ["pb-b", "pb-a"]
    assert own.overlay("en") == [{}, {"data": {"title": "First"}}]


# 21 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_copy_keeps_shared_ids_marks_only_own_nur_hier(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = legacy(product())
    host = f"product:{p.pk.hex}"
    shared = [text_block("pb-kit-1", "Gemeinsam")]
    own = [text_block("pb-kit-1", "Nur hier")]  # Л9: сидер дал тот же id
    set_config(site, page_blocks={"product_detail": shared, host: own})
    r = os_.ref("product", p)
    value = os_.candidate(site.site_config, r, p)
    ids = [x["id"] for x in value["rows"] if x.get("id")]
    assert ids[0] == "pb-kit-1" and len(set(ids)) == 2
    _write(r, p, value, user)
    p.refresh_from_db()
    page = os_.page(site.site_config, "product", p)
    assert page.own_ids == frozenset(ids[1:])
    assert [x["data"]["title"] for x in page.rows if x.get("id")] == ["Gemeinsam", "Nur hier"]
    # копия прежнего `adopt` категории: совпавший с общим блок получает id общего
    from apps.core.tests.test_fb33_m6a2_support import category

    cat = legacy(category(slug="brot"))
    set_config(
        site,
        page_blocks={
            "catalog": [text_block("pb-c", "Alle")],
            "catalog:brot": [text_block("adopt-1", "Alle"), text_block("adopt-2", "Nur Brot")],
        },
    )
    value = os_.candidate(site.site_config, os_.ref("category", cat), cat)
    assert [x["id"] for x in value["rows"] if x.get("id")] == ["pb-c", "adopt-2"]


# 22 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_copy_cannot_hide_mandatory_section(site, monkeypatch):
    from apps.core.tests import test_fb33_m6a2_support as sup

    user = full_rights(monkeypatch)
    pr = sup.promo()
    r = os_.ref("promo", pr)
    value = os_.candidate(site.site_config, r, pr)
    assert "offer" in os_.mandatory_sections("promo")
    bad = copy.deepcopy(value)
    bad["sections"]["hidden"].append("offer")
    with pytest.raises(SchemaError, match="locked"):
        _write(r, pr, bad, user)
    assert stored(pr) == {"v": 1}


def _registry_without(monkeypatch, module, key):
    """Реестр разделов модуля без раздела `key` (копия «до релиза» с новым разделом)."""
    from apps.core import detail_sections

    real_keys, real_flow = detail_sections.section_keys, detail_sections.flow_keys

    def keys(m):
        return tuple(k for k in real_keys(m) if not (m == module and k == key))

    def flow(m):
        return tuple(k for k in real_flow(m) if not (m == module and k == key))

    monkeypatch.setattr(detail_sections, "section_keys", keys)
    monkeypatch.setattr(detail_sections, "flow_keys", flow)
    return real_keys, real_flow


def test_m6_new_registry_section_rule(site, monkeypatch):
    """Читатель без записи: раздел реестра вне `seen` — скрыт; убранный из реестра — не 500."""
    user = full_rights(monkeypatch)
    ev = event()
    r = os_.ref("event", ev)
    real_keys, real_flow = _registry_without(monkeypatch, "events", "faq")
    value = os_.candidate(site.site_config, r, ev)
    assert "faq" not in value["sections"]["seen"]
    _write(r, ev, value, user)
    monkeypatch.setattr(os_.detail_sections, "section_keys", real_keys)
    monkeypatch.setattr(os_.detail_sections, "flow_keys", real_flow)
    ev.refresh_from_db()
    before = stored(ev)
    page = os_.page(site.site_config, "event", ev)
    assert "faq" in page.hidden and "faq" in page.order
    assert stored(ev) == before  # чтение не пишет
    # раздел, убранный релизом: копия его знает, реестр — нет
    gone = copy.deepcopy(before)
    gone["sections"]["seen"].append("old_section")
    gone["sections"]["hidden"].append("old_section")
    type(ev)._base_manager.filter(pk=ev.pk).update(structure=gone)
    ev.refresh_from_db()
    page = os_.page(site.site_config, "event", ev)
    assert page.state == "own" and "old_section" not in page.hidden


def test_m6_new_section_after_copy_hidden_mandatory_always(site, monkeypatch):
    from apps.core import detail_parts
    from apps.core.tests import test_fb33_m6a2_support as sup

    user = full_rights(monkeypatch)
    pr = sup.promo()
    r = os_.ref("promo", pr)
    real_keys, real_flow = _registry_without(monkeypatch, "promo", "related")
    value = os_.candidate(site.site_config, r, pr)
    # копия «потеряла» обязательный раздел (старый релиз): его нет ни в `seen`, ни в `order`
    value["sections"]["seen"] = [k for k in value["sections"]["seen"] if k != "offer"]
    value["sections"]["order"] = [k for k in value["sections"]["order"] if k != "offer"]
    monkeypatch.setattr(os_.detail_sections, "section_keys", real_keys)
    monkeypatch.setattr(os_.detail_sections, "flow_keys", real_flow)
    raw = {"v": 1, **value}
    type(pr)._base_manager.filter(pk=pr.pk).update(structure=raw)
    pr.refresh_from_db()
    page = os_.page(site.site_config, "promo", pr)
    assert "related" in page.hidden, "новый необязательный раздел — скрыт"
    assert "offer" in page.order and "offer" not in page.hidden, "обязательный — всегда"
    assert detail_parts.hideable("promo_detail", "offer") is False
    # «Speichern» материализует: оба раздела в `seen`, новый — в `hidden`
    _write(r, pr, body(stored(pr)), user)
    saved = stored(pr)["sections"]
    assert {"related", "offer"} <= set(saved["seen"])
    assert "related" in saved["hidden"] and "offer" not in saved["hidden"]


# 23 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_write_fixed_order_matches_registry(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    r, value = _copy_of(site, "product", p)
    moved = copy.deepcopy(value)
    moved["sections"]["order"] = list(reversed(moved["sections"]["order"]))
    with pytest.raises(SchemaError, match="fixed_order"):
        _write(r, p, moved, user)
    ev = event()
    r2, value2 = _copy_of(site, "event", ev)
    value2["sections"]["order"] = list(reversed(value2["sections"]["order"]))
    _write(r2, ev, value2, user)  # у события порядок свой
    assert stored(ev)["sections"]["order"] == value2["sections"]["order"]


# 25 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_write_rechecks_state_and_fingerprint_under_lock(site, monkeypatch):
    from apps.core.aufbau_draft import DraftConflict

    user = full_rights(monkeypatch)
    p = product()
    r, value = _copy_of(site, "product", p)
    base = os_.fingerprint(stored(p))
    os_.write(r, value, user=user, base=base)  # соседняя вкладка сохранила копию
    newer = stored(p)
    with pytest.raises(DraftConflict):
        os_.write(r, None, user=user, base=base)  # устаревший сброс не стирает свежую копию
    assert stored(p) == newer
    os_.write(r, None, user=user, base=base, force=True)
    assert stored(p) == {"v": 1}
    # `force` прав не снимает
    with pytest.raises(SchemaError, match="rights"):
        os_.write(r, value, user=None, base=base, force=True)


# 26 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_a2_conflicts_when_shared_changed(site, monkeypatch):
    from apps.core.aufbau_draft import DraftConflict

    user = full_rights(monkeypatch)
    p = product()
    r, value = _copy_of(site, "product", p, page_blocks={"product_detail": [text_block("a", "A")]})
    shared_base = os_.shared_fingerprint(site.site_config, "product")
    base = os_.fingerprint(stored(p))
    set_config(site, page_blocks={"product_detail": [text_block("a", "A2")]})
    with pytest.raises(DraftConflict):
        os_.write(r, value, user=user, base=base, shared_base=shared_base)
    assert stored(p) == {"v": 1}
    os_.write(r, value, user=user, base=base, shared_base=shared_base, force=True)
    assert "rows" in stored(p)


# 27 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_unknown_version_reads_inherit_logs_once_write_refuses(site, monkeypatch, caplog):
    user = full_rights(monkeypatch)
    p = product()
    type(p)._base_manager.filter(pk=p.pk).update(structure={"v": 2, "rows": []})
    p.refresh_from_db()
    os_._WARNED.clear()
    with caplog.at_level(logging.WARNING, logger="apps.core.object_structure"):
        assert os_.state_of(p) == "inherit"
        assert os_.state_of(p) == "inherit"
    assert sum("unknown structure version" in m for m in caplog.messages) == 1
    assert os_.page(site.site_config, "product", p).state == "inherit"
    r, value = _copy_of(site, "product", p)
    with pytest.raises(SchemaError, match="version"):
        os_.write(r, value, user=user, base=os_.fingerprint(stored(p)), force=True)
    assert stored(p) == {"v": 2, "rows": []}


# 32 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_write_bumps_storefront_cache_on_commit(
    site, monkeypatch, django_capture_on_commit_callbacks
):
    from apps.core import pagecache

    user = full_rights(monkeypatch)
    p = product()
    r, value = _copy_of(site, "product", p)
    calls = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda schema: calls.append(schema))
    with django_capture_on_commit_callbacks(execute=True) as hooks:
        _write(r, p, value, user)
        assert calls == []
    assert len(hooks) == 1 and calls == [site.schema_name]
    # перенос кэш не сбрасывает (раз на схему — команда)
    with django_capture_on_commit_callbacks(execute=True) as hooks:
        os_.write_system(
            r, body(value), caller="migrate", src="migrate", base=os_.fingerprint(stored(p))
        )
    assert hooks == []


# 33 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_user_write_sets_updated_at_no_post_save(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    r, value = _copy_of(site, "product", p)
    before = type(p)._base_manager.filter(pk=p.pk).values_list("updated_at", flat=True).get()
    seen = []

    def spy(sender, **kw):
        seen.append(sender)

    post_save.connect(spy)
    try:
        _write(r, p, value, user)
        sys_before = type(p)._base_manager.filter(pk=p.pk).values_list("updated_at", flat=True)
        stamp = sys_before.get()
        os_.write_system(r, body(value), caller="seed", src="seed", base=os_.fingerprint(stored(p)))
    finally:
        post_save.disconnect(spy)
    assert seen == []
    assert stamp > before
    after = type(p)._base_manager.filter(pk=p.pk).values_list("updated_at", flat=True).get()
    assert after == stamp, "системная запись `updated_at` не трогает"
    assert stored(p)["src"] == "seed"
    _write(r, p, body(stored(p)), user)
    assert "src" not in stored(p), "пользовательская запись снимает src"


# 36 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_write_gone_object_refused_no_partial(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    r, value = _copy_of(site, "product", p)
    base = os_.fingerprint(stored(p))
    type(p)._base_manager.filter(pk=p.pk).delete()
    with pytest.raises(SchemaError, match="gone"):
        os_.write(r, value, user=user, base=base)
    pr = __import__("apps.core.tests.test_fb33_m6a2_support", fromlist=["promo"]).promo()
    r2 = os_.ref("promo", pr)
    v2 = os_.candidate(site.site_config, r2, pr)
    pr.delete()  # мягкое удаление — объекта для писателя нет
    with pytest.raises(SchemaError, match="gone"):
        os_.write(r2, v2, user=user, base=os_.fingerprint({"v": 1}))
    assert stored(pr) == {"v": 1}


# 107 ──────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "kind", ["product", "service", "stay", "event", "tour", "promo", "category"]
)
def test_m6_format_roundtrips_normalize_page_blocks(site, monkeypatch, kind):
    from apps.core.tests import test_fb33_m6a2_support as sup
    from apps.tenants import siteconfig

    make = {
        "product": sup.product,
        "service": sup.service,
        "event": sup.event,
        "promo": sup.promo,
        "category": sup.category,
    }
    if kind == "stay":
        from apps.stays.models import StayUnit

        obj = StayUnit.objects.create(name={"de": "Zimmer 1"})
    elif kind == "tour":
        from apps.events.models import Tour

        obj = Tour.objects.create(title={"de": "Tour"}, slug="tour-rt")
    else:
        obj = make[kind]()
    host = os_.shared_host(site.site_config, kind)
    set_config(site, page_blocks={host: [text_block("pb-1", "Eins"), text_block("pb-2", "Zwei")]})
    value = os_.candidate(site.site_config, os_.ref(kind, obj), obj)
    again = siteconfig.normalize_page_blocks({host: copy.deepcopy(value["rows"])}).get(host, [])
    assert again == value["rows"]
    assert os_.validate(os_.ref(kind, obj), value)["rows"] == value["rows"]


# 108 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_validate_accepts_canonical_forms(site):
    p = product()
    r = os_.ref("product", p)
    value = os_.candidate(site.site_config, r, p)
    # якоря без блоков между разделами — сжимаются, это не потеря
    anchored = copy.deepcopy(value)
    anchored["rows"] = [{"key": "description"}, {"key": "reviews"}, text_block("pb-1", "Ende")]
    out = os_.validate(r, anchored)
    assert [x.get("id") for x in out["rows"]] == ["pb-1"]
    # блок между разделами — якоря остаются
    placed = copy.deepcopy(value)
    placed["rows"] = [{"key": "description"}, text_block("pb-1", "Mitte"), {"key": "reviews"}]
    assert os_.validate(r, placed)["rows"][0] == {"key": "description"}
    # копия категории без голых строк осей и с маркером списка
    from apps.core.tests.test_fb33_m6a2_support import category

    cat = category()
    rc = os_.ref("category", cat)
    cv = os_.candidate(site.site_config, rc, cat)
    cv["rows"] = [text_block("pb-k", "Oben"), {"key": "__main__"}, {"key": "categories"}]
    os_.validate(rc, cv)


# 109 ──────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "extra", [{"v": 1}, {"src": "migrate"}, {"lh": "0" * 40}, {"src": "seed", "lh": "x"}]
)
def test_m6_user_write_cannot_set_src_lh(site, monkeypatch, extra):
    user = full_rights(monkeypatch)
    p = product()
    r, value = _copy_of(site, "product", p)
    with pytest.raises(SchemaError, match="keys"):
        _write(r, p, {**value, **extra}, user)
    assert stored(p) == {"v": 1}


def test_m6_validate_rejects_deep_and_wrong_types(site):
    p = product()
    r = os_.ref("product", p)
    value = os_.candidate(site.site_config, r, p)
    deep: dict = {}
    node = deep
    for _ in range(10):
        node["x"] = {}
        node = node["x"]
    huge: list = []
    cur = huge
    for _ in range(5000):  # глубже предела рекурсии — не 500
        nxt: list = []
        cur.append(nxt)
        cur = nxt
    bads = [
        [],
        "x",
        {**value, "rows": [{"key": "text", "id": "a", "data": deep}]},
        {**value, "rows": [{"key": "text", "id": "a", "data": {"title": object()}}]},
        {**value, "rows": huge},
        {**value, "settings": {"product_related": {1: 2}}},
    ]
    for bad in bads:
        with pytest.raises(SchemaError, match="shape"):
            os_.validate(r, bad)
    big = {**value, "rows": [text_block(f"b{i}", "t", "x" * 19_000) for i in range(15)]}
    with pytest.raises(SchemaError, match="too_big"):
        os_.validate(r, big)


# 111 ──────────────────────────────────────────────────────────────────────────────────────


def _own_product(site, user, rows):
    p = product()
    r = os_.ref("product", p)
    value = os_.candidate(site.site_config, r, p)
    value["rows"] = rows
    value["i18n"] = {"en": {rows[0]["id"]: {"data": {"title": "One"}}}}
    _write(r, p, value, user)
    return p, r


#: §5.2a — поимённо (новый обходчик без строки — красный `test_m6_system_callers_cover_walkers`)
PATCH_CALLERS = ("banner_delete", "demo_i18n", "quick_links", "site_search", "type_scope")


@pytest.mark.parametrize("caller", PATCH_CALLERS)
def test_m6_web_reachable_system_write_only_narrows(site, monkeypatch, caller):
    assert tuple(sorted(os_.PATCH_CALLERS)) == PATCH_CALLERS
    user = full_rights(monkeypatch)
    p, r = _own_product(site, user, [text_block("a", "Eins"), text_block("b", "Zwei")])
    before = stored(p)

    def add_block(c):
        c["rows"].append(text_block("c", "Drei"))
        return c

    def add_text(c):
        c["rows"][0]["data"]["title"] = "Neu"
        return c

    def add_tr(c):
        c["i18n"]["en"]["b"] = {"data": {"title": "Two"}}
        return c

    def hide(c):
        c["sections"]["hidden"].append("reviews")
        return c

    for transform in (add_block, add_text, add_tr, hide):
        with pytest.raises(SchemaError, match="widen"):
            os_.patch_system(r, transform, caller=caller)
        assert stored(p) == before, transform.__name__

    def drop_b(c):
        c["rows"] = [x for x in c["rows"] if x.get("id") != "b"]
        return c

    assert os_.patch_system(r, drop_b, caller=caller).done == 1
    assert [x["id"] for x in stored(p)["rows"]] == ["a"]
    with pytest.raises(SchemaError, match="caller"):
        os_.patch_system(r, drop_b, caller="studio")
    with pytest.raises(SchemaError, match="caller"):
        os_.write_system(r, None, caller="studio")


def test_m6_system_patch_rereads_under_lock(site, monkeypatch):
    user = full_rights(monkeypatch)
    p, r = _own_product(site, user, [text_block("a", "Eins"), text_block("b", "Zwei")])
    stale = stored(p)  # обходчик видел это значение при обходе
    value = body(stale)
    value["rows"].append(text_block("c", "Drei"))  # соседняя запись добавила блок
    _write(r, p, value, user)
    got = []

    def drop_b(c):
        got.append([x["id"] for x in c["rows"]])
        c["rows"] = [x for x in c["rows"] if x.get("id") != "b"]
        return c

    os_.patch_system(r, drop_b, caller="banner_delete")
    assert got == [["a", "b", "c"]], "transform получил свежую копию"
    assert [x["id"] for x in stored(p)["rows"]] == ["a", "c"]
    # потолок вызывающего из веба
    refs = [r] * (os_.PATCH_WEB_MAX + 5)
    calls = []
    os_.patch_system(refs, lambda c: calls.append(1), caller="type_scope")
    assert len(calls) == os_.PATCH_WEB_MAX


def test_m6_write_system_callers_and_markers(site):
    p = legacy(product())
    r = os_.ref("product", p)
    value = os_.candidate(site.site_config, r, p, legacy=True)
    os_.write_system(
        r, {**value, "lh": "a" * 40}, caller="migrate", src="migrate", base=os_.fingerprint({})
    )
    assert stored(p)["src"] == "migrate" and stored(p)["lh"] == "a" * 40
    os_.write_system(r, None, caller="undo", base=os_.fingerprint(stored(p)))
    assert stored(p) == {"v": 1}
