"""FB-33 стопка 20, срез S2: замки `siteconfig` — дубли ключей в выравнивании переводов
(S16-realign-dup), «Suche» только на 404 (8.1), порядок потолка объектных хостов
(19-cap-order)."""

import copy

import pytest

from apps.tenants import siteconfig


# --- S16-realign-dup ---------------------------------------------------------------------
def test_realign_list_overlays_keeps_duplicate_keys_apart():
    """Два пункта с одинаковым ключом: k-й дубль ↔ k-й дубль, а не оба — на первый."""
    config = {
        "faq": [{"q": "Wie?", "a": "1"}, {"q": "Wie?", "a": "2"}],
        "i18n": {"en": {"faq": [{"q": "How 1?"}, {"q": "How 2?"}]}},
    }
    new = {"faq": [{"q": "Wie?", "a": "1"}, {"q": "Wie?", "a": "2"}]}
    out = siteconfig.realign_list_overlays(config, new)
    assert out["i18n"]["en"]["faq"] == [{"q": "How 1?"}, {"q": "How 2?"}]


def test_realign_list_overlays_moves_and_drops_still_follow_item():
    config = {
        "faq": [{"q": "A"}, {"q": "B"}, {"q": ""}],
        "i18n": {"en": {"faq": [{"q": "a"}, {"q": "b"}, {"q": "empty"}]}},
    }
    new = {"faq": [{"q": "B"}, {"q": "C"}, {"q": ""}, {"q": "A"}]}
    out = siteconfig.realign_list_overlays(config, new)
    assert out["i18n"]["en"]["faq"] == [{"q": "b"}, {}, {"q": "empty"}, {"q": "a"}]


def _dup_blocks():
    return [
        {"key": "text", "id": "dup", "data": {"title": "Eins"}},
        {"key": "text", "id": "dup", "data": {"title": "Zwei"}},
    ]


def test_realign_block_overlays_keeps_duplicate_ids_apart():
    """Два блока с одним id (старая копия): перевод второго не съезжает на первый."""
    old = siteconfig.normalize_page_blocks({"info": _dup_blocks()})
    assert [b.get("id") for b in old["info"]][-2:] == ["dup", "dup"]
    rows = [{} for _ in old["info"]]
    rows[-2], rows[-1] = {"data": {"title": "One"}}, {"data": {"title": "Two"}}
    config = {"page_blocks": copy.deepcopy(old), "i18n": {"en": {"page_blocks": {"info": rows}}}}
    siteconfig.realign_block_overlays(config, new_page_blocks=copy.deepcopy(old))
    got = config["i18n"]["en"]["page_blocks"]["info"]
    assert got[-2:] == [{"data": {"title": "One"}}, {"data": {"title": "Two"}}]


# --- 8.1 ---------------------------------------------------------------------------------
@pytest.mark.parametrize("host", ["info", "catalog", "catalog:tee", "seite:impressum-alt"])
def test_normalize_drops_site_search_outside_not_found(host):
    blk = {"key": "site_search", "id": "s1", "data": {}}
    cfg = siteconfig.normalize({"page_blocks": {host: [blk], "not_found": [dict(blk)]}})
    hosts = cfg.get("page_blocks") or {}
    assert all(b.get("key") != "site_search" for b in hosts.get(host) or [])
    assert any(b.get("key") == "site_search" for b in hosts.get("not_found") or [])


def test_normalize_drops_site_search_on_object_host_and_home():
    host = "product:" + "a" * 32
    blk = {"key": "site_search", "id": "s1", "data": {}}
    cfg = siteconfig.normalize({"page_blocks": {host: [blk]}, "sections": [dict(blk)]})
    assert all(
        b.get("key") != "site_search" for b in (cfg.get("page_blocks") or {}).get(host) or []
    )
    assert all(s.get("key") != "site_search" for s in cfg["sections"])


# --- 19-cap-order ------------------------------------------------------------------------
def test_object_host_cap_does_not_evict_products_for_new_kinds():
    """Потолок общий; при переполнении молча режутся хосты новых видов, а не `product:`."""
    cap = siteconfig._MAX_OBJECT_HOSTS
    blk = [{"key": "text", "id": "t", "data": {"title": "x"}}]
    raw = {f"product:{i:032x}": copy.deepcopy(blk) for i in range(cap)}
    raw["blog_post:" + "f" * 32] = copy.deepcopy(blk)
    raw["combo:" + "e" * 32] = copy.deepcopy(blk)
    out = siteconfig.normalize_page_blocks(raw)
    assert sum(1 for k in out if k.startswith("product:")) == cap
    assert not any(k.startswith(("blog_post:", "combo:")) for k in out)


def test_object_host_cap_overflow_logs_dropped(caplog):
    """Переполнение потолка объектных хостов не молча: предупреждение с числом и видами
    отрезанных хостов (без содержимого и без самих хостов)."""
    cap = siteconfig._MAX_OBJECT_HOSTS
    blk = [{"key": "text", "id": "t", "data": {"title": "Geheim"}}]
    raw = {f"product:{i:032x}": copy.deepcopy(blk) for i in range(cap)}
    raw["blog_post:" + "f" * 32] = copy.deepcopy(blk)
    raw["combo:" + "e" * 32] = copy.deepcopy(blk)
    with caplog.at_level("WARNING", logger="apps.tenants.siteconfig"):
        siteconfig.normalize_page_blocks(raw)
    msgs = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    hit = [m for m in msgs if "blog_post" in m and "combo" in m]
    assert hit, msgs
    assert " 2 " in hit[0]
    assert "Geheim" not in hit[0] and "f" * 32 not in hit[0]
