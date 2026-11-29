"""FB-33 M6a2: остальные входы чистого ядра — адрес страницы, строки редактора, кандидат
старого объекта, массовые входы переноса, клоны, обход, хосты Студии.

План `docs/fb33-m6-plan-2026-11-27.md` §4.2 (`from_editor_rows`), §5.1 (`ref_for_code`,
`mark_inherit_batch`, `walk`, клоны, `keep_structure_hosts`), §7.1, §7.6. Поведенческие
замки вызывающих (повтор серии, наследник акции, «Version wiederherstellen») — в срезах
M6b2 и M6c1; здесь — функции ядра.
"""

from __future__ import annotations

import pytest

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    category,
    event,
    full_rights,
    legacy,
    product,
    promo,
    set_config,
    site_ctx,
    stored,
    text_block,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def site():
    yield from site_ctx()


def test_m6a2_ref_for_code_exact_and_alive(site):
    p = product()
    code = f"product@product:{p.pk.hex}"
    assert os_.ref_for_code(code) == os_.Ref("product", p.pk)
    assert os_.ref_for_code(f"service@product:{p.pk.hex}") is None, "префикс — точно"
    assert os_.ref_for_code(f"product@product:{p.pk.hex.upper()}") is None
    assert os_.ref_for_code(f"product@product:{p.pk.hex}@x") is None
    assert os_.ref_for_code("ghost@ghost:1") is None and os_.ref_for_code(None) is None
    cat = category(slug="brot")
    assert os_.ref_for_code("category@catalog:brot") == os_.Ref("category", cat.pk)
    pr = promo()
    pr.delete()
    assert os_.ref_for_code(f"promo@promo:{pr.pk.hex}") is None, "мягко удалённый — нет"
    assert os_.code_of(os_.ref("product", p), p) == code
    assert os_.is_structure_host(f"product:{p.pk.hex}")
    assert os_.is_structure_host("catalog:brot") and not os_.is_structure_host("catalog")


def test_m6a2_from_editor_rows_order_and_canonical(site):
    from apps.core import detail_parts

    rows = detail_parts.edit_rows({}, "event_detail", [])
    rows = list(reversed(rows))
    rows.insert(1, text_block("pb-x", "Mitte"))
    canon, order = os_.from_editor_rows("event", rows)
    flow = os_._registry("event")[1]
    assert order == [r["key"] for r in rows if not r.get("id") and r.get("key") in flow]
    assert any(r.get("id") == "pb-x" for r in canon)
    assert all("enabled" not in r for r in canon if not r.get("id"))
    # у товара порядок закреплён — строки редактора его не меняют
    canon, order = os_.from_editor_rows(
        "product", list(reversed(detail_parts.edit_rows({}, "product_detail", [])))
    )
    assert order == list(os_._registry("product")[1])


def test_m6a2_candidate_of_legacy_object_merges_like_flow(site):
    ev = legacy(event(page_override={"hidden": ["faq"]}))
    host = f"event:{ev.pk.hex}"
    shared = [{"key": "for_whom"}, text_block("pb-s", "Gemeinsam"), {"key": "idea"}]
    own = [{"key": "for_whom"}, text_block("pb-o", "Nur hier"), {"key": "idea"}]
    tr = {
        "en": {
            "page_blocks": {
                "event_detail": [{}, {"data": {"title": "Shared"}}, {}],
                host: [{}, {"data": {"title": "Only"}}, {}],
            }
        }
    }
    set_config(site, page_blocks={"event_detail": shared, host: own}, i18n=tr)
    r = os_.ref("event", ev)
    value = os_.candidate(site.site_config, r, ev)
    ids = [x.get("id") or x["key"] for x in value["rows"]]
    assert ids.index("pb-s") < ids.index("pb-o") < ids.index("idea"), "у раздела: общие, потом свои"
    assert "faq" in value["sections"]["hidden"]
    assert value["i18n"]["en"] == {
        "pb-s": {"data": {"title": "Shared"}},
        "pb-o": {"data": {"title": "Only"}},
    }
    os_.validate(r, value)
    # тот же объект, рождённый новым кодом: `legacy=True` читает старые данные всё равно
    type(ev)._base_manager.filter(pk=ev.pk).update(structure={"v": 1})
    ev.refresh_from_db()
    assert os_.candidate(site.site_config, r, ev)["rows"] == os_.canonical_rows(
        "event_detail", shared
    )
    assert os_.candidate(site.site_config, r, ev, legacy=True)["rows"] == value["rows"]


def test_m6a2_mark_inherit_batch_and_undo(site, monkeypatch):
    monkeypatch.setattr(os_, "MIGRATE_BATCH", 2)
    objs = [legacy(product()) for _ in range(5)]
    born = product()
    marked = os_.mark_inherit_batch("product", [o.pk for o in objs] + [born.pk], config_hash="h1")
    assert set(marked) == {o.pk for o in objs}
    assert stored(objs[0]) == {"v": 1, "src": "migrate", "lh": "h1"}
    assert stored(born) == {"v": 1}, "только объекты `{}`"
    user = full_rights(monkeypatch)
    r = os_.ref("product", objs[0])
    os_.write(r, None, user=user, base=os_.fingerprint(stored(objs[0])))
    assert os_.unmark_batch("product", [o.pk for o in objs] + [born.pk]) == 4
    assert stored(objs[1]) == {} and stored(objs[0]) == {"v": 1} and stored(born) == {"v": 1}


def test_m6a2_clones_drop_markers_and_walk(site, monkeypatch):
    user = full_rights(monkeypatch)
    ev = event()
    r = os_.ref("event", ev)
    value = os_.candidate(site.site_config, r, ev)
    os_.write_system(r, value, caller="migrate", src="migrate", base=os_.fingerprint(stored(ev)))
    ev.refresh_from_db()
    from apps.events.models import Event

    twin = Event(title={"de": "Wiederholung"}, starts_at=ev.starts_at)
    os_.prepare_clone(site.site_config, "event", ev, twin)
    assert "rows" in twin.structure and "src" not in twin.structure
    twin.save()
    assert "src" not in stored(twin)
    # наследник повторяющейся акции: старый хост родителя → кандидат
    parent = legacy(promo())
    set_config(site, page_blocks={f"promo:{parent.pk.hex}": [text_block("pb-p", "Eigen")]})
    heir = promo()
    os_.clone(site.site_config, "promo", parent, heir)
    assert [x["id"] for x in stored(heir)["rows"] if x.get("id")] == ["pb-p"]
    assert os_.prepare_clone(site.site_config, "promo", promo(), heir) is None
    assert heir.structure == {"v": 1}
    found = {ref for ref, _v in os_.walk(("event", "promo"))}
    assert found == {r, os_.ref("event", twin), os_.ref("promo", heir)}
    assert user


def test_m6a2_keep_structure_hosts_from_current(site):
    p = product()
    host = f"product:{p.pk.hex}"
    current = {
        "page_blocks": {"home": [1], host: [text_block("cur", "Jetzt")], "catalog:a": []},
        "i18n": {"en": {"page_blocks": {host: [{"data": {"title": "Now"}}]}}},
    }
    target = {
        "page_blocks": {"home": [2], host: [text_block("old", "Alt")], "catalog:b": []},
        "i18n": {"en": {"page_blocks": {host: [{"data": {"title": "Old"}}], "home": [{}]}}},
    }
    out = os_.keep_structure_hosts(target, current)
    assert out["page_blocks"]["home"] == [2]
    assert out["page_blocks"][host] == current["page_blocks"][host]
    assert "catalog:b" not in out["page_blocks"] and out["page_blocks"]["catalog:a"] == []
    assert out["i18n"]["en"]["page_blocks"] == {"home": [{}], host: [{"data": {"title": "Now"}}]}
    assert target["page_blocks"][host][0]["id"] == "old", "вход не мутируется"


def test_m6a2_setting_template_code_from_copy_rows(site, monkeypatch):
    user = full_rights(monkeypatch)
    cat = category()
    r = os_.ref("category", cat)
    value = os_.candidate(site.site_config, r, cat)
    os_.write(r, value, user=user, base=os_.fingerprint(stored(cat)))
    cat.refresh_from_db()
    own = os_.page(site.site_config, "category", cat)
    shared = os_.page(site.site_config, "category", legacy(category()))
    assert os_.setting(own, site.site_config, "category_page_style") == os_.setting(
        shared, site.site_config, "category_page_style"
    )
    p = product()
    pg = os_.page(site.site_config, "product", p)
    assert os_.setting(pg, site.site_config, "product_detail_layout") == ""
    assert os_.shop_state(p, "product") == {
        "state": "inherit",
        "code": f"product@product:{p.pk.hex}",
    }


def test_m6a2_language_removed_later_keeps_copy(site, monkeypatch):
    """Чтение: перевод на язык, снятый с сайта после копии, страницу не «ломает» (запись — да)."""
    user = full_rights(monkeypatch)
    p = product()
    set_config(site, page_blocks={"product_detail": [text_block("pb-a", "A")]})
    r = os_.ref("product", p)
    value = os_.candidate(site.site_config, r, p)
    value["i18n"] = {"en": {"pb-a": {"data": {"title": "A-en"}}}}
    os_.write(r, value, user=user, base=os_.fingerprint(stored(p)))
    p.refresh_from_db()
    site.enabled_locales = ["de"]
    page = os_.page(site.site_config, "product", p)
    assert page.state == "own" and page.overlay("en") == [{}]
    with pytest.raises(os_._error("x").__class__, match="i18n"):
        os_.validate(r, value)
