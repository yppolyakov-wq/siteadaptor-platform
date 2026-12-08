"""FB-33 стопка 21, срез 21d2 — ревью django M1: черновик «Aktionen», открытый до выката
полос, после выката чист (строки-умолчания `page_rows("promos")` в отпечаток не входят).

Образец — 21c2 «Rückruf» (`test_fb33_s21c2_rueckruf_block.py`, черновик «Anfrage»)."""

from __future__ import annotations

import pytest

from apps.core import site_schema
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

FEATURED, ENDING, UPCOMING = siteconfig.PROMO_STRIP_KEYS
_CODE = "promos"


def _browser(rows=None):
    from apps.core.tests.test_fb27_r2_draft import Browser

    cfg = {"page_blocks": {"promos": rows}} if rows is not None else {}
    return Browser(TenantFactory(disabled_modules=[], site_config=cfg))


def _saved_state(b):
    from apps.core import aufbau_draft

    _pt, host, home = site_schema.resolve(b.tenant, _CODE)
    assert host == "promos"
    config = siteconfig.normalize(b.tenant.site_config)
    return config, host, home, aufbau_draft._saved_state(config, home, host)


def _put(b, items, saved, host, home, base=None):
    from apps.core import aufbau_draft

    req = b._request("get")
    draft = {
        **saved,
        "items": items,
        "base": base or aufbau_draft._fingerprint({**saved, "items": items}),
        "home": home,
        "host": host,
    }
    aufbau_draft._put(req, _CODE, draft)
    return req


def _old_draft(rows=None):
    """Черновик «Aktionen», начатый до 21d2: строк полос нет ни в строках, ни в отпечатке."""
    b = _browser(rows)
    config, host, home, saved = _saved_state(b)
    old = [it for it in saved["items"] if it.get("key") not in siteconfig.PROMO_STRIP_KEYS]
    assert len(old) == len(saved["items"]) - 3
    req = _put(b, old, {**saved, "items": old}, host, home)
    return b, req, config


@pytest.mark.parametrize(
    "rows",
    [None, [{"key": siteconfig.MAIN_LIST_KEY}, {"key": "text", "id": "t1", "enabled": True}]],
    ids=["no-marker", "marker"],
)
@pytest.mark.xfail(strict=True, reason="21d2 M1: умолчания полос в отпечатке черновика")
def test_draft_opened_before_the_strip_defaults_is_clean(rows):
    from apps.core import aufbau_draft

    _b, req, config = _old_draft(rows)
    state = aufbau_draft.info(req, config, _CODE)
    assert state["conflict"] is False and state["count"] == 0


@pytest.mark.xfail(strict=True, reason="21d2 M1: умолчания полос в отпечатке черновика")
def test_draft_opened_before_the_strip_defaults_saves_without_conflict():
    b, _req, _config = _old_draft()
    b.post(seite=_CODE, op="add", type="text")
    _resp, msgs = b.post(seite=_CODE, op="save")
    assert any("Gespeichert" in m for m in msgs), msgs
    from apps.tenants.models import Tenant

    cfg = siteconfig.normalize(Tenant.objects.get(pk=b.tenant.pk).site_config)
    keys = [r["key"] for r in siteconfig.page_rows(cfg, "promos")]
    assert all(keys.count(k) == 1 for k in siteconfig.PROMO_STRIP_KEYS), keys
    assert "text" in keys


@pytest.mark.parametrize(
    "rows",
    [
        # полосу скрыли в другом месте
        [
            siteconfig.promo_strip_row(FEATURED),
            siteconfig.promo_strip_row(ENDING, enabled=False),
            siteconfig.promo_strip_row(UPCOMING),
            {"key": siteconfig.MAIN_LIST_KEY},
        ],
        # полосы перенесли под список
        [
            {"key": siteconfig.MAIN_LIST_KEY},
            *[siteconfig.promo_strip_row(k) for k in siteconfig.PROMO_STRIP_KEYS],
        ],
        # порядок полос поменяли
        [
            siteconfig.promo_strip_row(UPCOMING),
            siteconfig.promo_strip_row(FEATURED),
            siteconfig.promo_strip_row(ENDING),
            {"key": siteconfig.MAIN_LIST_KEY},
        ],
    ],
    ids=["hidden", "below", "reordered"],
)
def test_strips_changed_elsewhere_are_still_a_conflict_for_the_old_draft(rows):
    """Снимаются только неизменённые умолчания перед ★: правка в другом месте — конфликт."""
    from apps.core import aufbau_draft

    _b, req, config = _old_draft()
    config = siteconfig.normalize({**config, "page_blocks": {"promos": rows}})
    assert aufbau_draft.info(req, config, _CODE)["conflict"] is True


def test_strip_moved_in_the_draft_is_a_change():
    """Черновик со строками полос: перенос полосы — изменение (и не конфликт)."""
    from apps.core import aufbau_draft

    b = _browser()
    config, host, home, saved = _saved_state(b)
    base = aufbau_draft._fingerprint(saved)
    items = [dict(it) for it in saved["items"]]
    site_schema.mutate(items, "promos", "down", ref=FEATURED)
    assert [it.get("key") for it in items] != [it.get("key") for it in saved["items"]]
    req = _put(b, items, saved, host, home, base=base)
    state = aufbau_draft.info(req, config, _CODE)
    assert state["conflict"] is False and state["count"] >= 1


def test_strip_hidden_in_the_draft_is_a_change():
    from apps.core import aufbau_draft

    b = _browser()
    config, host, home, saved = _saved_state(b)
    base = aufbau_draft._fingerprint(saved)
    items = [
        {**it, "enabled": False} if it.get("key") == ENDING else dict(it) for it in saved["items"]
    ]
    req = _put(b, items, saved, host, home, base=base)
    state = aufbau_draft.info(req, config, _CODE)
    assert state["conflict"] is False and state["count"] == 1
