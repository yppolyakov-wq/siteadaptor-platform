"""FB-33 M6a2: страница группы акций — строка `PromoGroupPage` создаётся только писателем.

План `docs/fb33-m6-plan-2026-11-27.md` §4.1 (группа без строки — `legacy`), §5.2 №6
(`get_or_create` под блокировкой `Tenant`), §8.5 (точный ключ: NFC, без управляющих символов,
без обрезки; осиротевшая страница); замки §15 31, 113.
"""

from __future__ import annotations

import unicodedata

import pytest
from django.db import IntegrityError

from apps.core import object_structure as os_
from apps.core.site_schema import SchemaError
from apps.core.tests.test_fb33_m6a2_support import (
    full_rights,
    promo,
    set_config,
    site_ctx,
    text_block,
)
from apps.promotions.models import PromoGroupPage
from apps.tenants import siteconfig

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.xfail(strict=True, reason="M6a2: ядро своей структуры ещё не написано"),
]  # M6a2-RED


@pytest.fixture
def site():
    yield from site_ctx()


def _own_group(site, user, key):
    r = os_.Ref("promo_group", key)
    row = os_.group_page(key)
    value = os_.candidate(site.site_config, r, row)
    os_.write(r, value, user=user, base=os_.fingerprint(row.structure if row else {}))
    return r


def _code(key):
    return f"promo_group@{siteconfig.promo_group_host(key)}"


# 31 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_group_page_create_race(site, monkeypatch):
    """Соседний запрос успел создать строку — писатель берёт её, а не падает."""
    user = full_rights(monkeypatch)
    promo(group="Sommer")
    real = PromoGroupPage.objects.create
    real(key="Sommer", host=siteconfig.promo_group_host("Sommer"))  # «соседний» запрос
    real_lock = PromoGroupPage.objects.select_for_update
    calls = []

    def unseen_first(*a, **kw):
        calls.append(1)  # первая проверка строку ещё не видит
        qs = real_lock(*a, **kw)
        return qs.none() if len(calls) == 1 else qs

    monkeypatch.setattr(PromoGroupPage.objects, "select_for_update", unseen_first)
    _own_group(site, user, "Sommer")
    assert PromoGroupPage.objects.filter(key="Sommer").count() == 1
    assert "rows" in PromoGroupPage.objects.get(key="Sommer").structure
    with pytest.raises(IntegrityError):
        real(key="Sommer", host=siteconfig.promo_group_host("Sommer"))


def test_m6_public_group_never_creates_row(site):
    promo(group="Sommer")
    cfg = site.site_config
    page = os_.page(cfg, "promo_group", "Sommer")
    assert page.state == "legacy"
    assert os_.ref_for_code(_code("Sommer")) == os_.Ref("promo_group", "Sommer")
    assert os_.states("promo_group", ["Sommer"]) == {"Sommer": "legacy"}
    os_.counts(cfg, "promo_group", None)
    os_.candidate(cfg, os_.Ref("promo_group", "Sommer"), None)
    assert not PromoGroupPage.objects.exists()


def test_m6_group_key_exact_nfc_no_control(site, monkeypatch):
    user = full_rights(monkeypatch)
    for key in ("Sale", "Sale ", "sale"):
        promo(group=key)
        _own_group(site, user, key)
    assert sorted(PromoGroupPage.objects.values_list("key", flat=True)) == ["Sale", "Sale ", "sale"]
    nfd = unicodedata.normalize("NFD", "Rückkehr")
    for bad in (nfd, "Bell\x07"):
        promo(group=bad)
        with pytest.raises(SchemaError, match="gone"):
            _own_group(site, user, bad)
    with pytest.raises(SchemaError, match="gone"):
        _own_group(site, user, "Niemand")  # нет ни акций, ни строки — ключ не из запроса
    assert PromoGroupPage.objects.count() == 3


def test_m6_group_reset_keeps_row(site, monkeypatch):
    user = full_rights(monkeypatch)
    promo(group="Sommer")
    r = _own_group(site, user, "Sommer")
    row = PromoGroupPage.objects.get(key="Sommer")
    os_.write(r, None, user=user, base=os_.fingerprint(row.structure))
    row = PromoGroupPage.objects.get(key="Sommer")
    assert row.structure == {"v": 1}


def test_m6_orphan_group_page_resolvable_and_resettable(site, monkeypatch):
    """Решение 15: страница, пережившая последнюю акцию группы, открывается и сбрасывается."""
    user = full_rights(monkeypatch)
    pr = promo(group="Winter")
    r = _own_group(site, user, "Winter")
    pr.delete()
    assert os_.ref_for_code(_code("Winter")) == r
    row = PromoGroupPage.objects.get(key="Winter")
    os_.write(r, None, user=user, base=os_.fingerprint(row.structure))
    assert PromoGroupPage.objects.get(key="Winter").structure == {"v": 1}
    assert os_.ref_for_code(_code("Nirgends")) is None


# 113 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_group_without_row_reads_legacy_no_create(site):
    promo(group="Sommer")
    host = siteconfig.promo_group_host("Sommer")
    set_config(
        site,
        page_blocks={
            "promo_group": [text_block("pb-g", "Alle Gruppen")],
            host: [text_block("pb-own", "Nur Sommer")],
        },
    )
    page = os_.page(site.site_config, "promo_group", "Sommer")
    assert page.state == "legacy" and page.legacy_host == host
    assert [x["id"] for x in page.rows] == ["pb-own"]
    other = os_.page(site.site_config, "promo_group", "Herbst")
    assert [x["id"] for x in other.rows] == ["pb-g"]
    # строка с `{}` — тоже `legacy`; с `{"v": 1}` — наследует, старый хост не читается
    PromoGroupPage.objects.create(key="Sommer", host=host, structure={})
    assert os_.page(site.site_config, "promo_group", "Sommer").state == "legacy"
    PromoGroupPage.objects.filter(key="Sommer").update(structure={"v": 1})
    page = os_.page(site.site_config, "promo_group", "Sommer")
    assert page.state == "inherit" and [x["id"] for x in page.rows] == ["pb-g"]
    assert PromoGroupPage.objects.count() == 1
