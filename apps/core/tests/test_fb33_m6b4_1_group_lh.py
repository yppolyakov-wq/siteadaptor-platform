"""FB-33 M6b4.1 (план M6 §4.2, §7.2a №1, §8.1 №9, Р3-D8): вид группы в списке
`promo_groups[key]` (форма карточки `card`, раскладка `layout`) — текущие данные типа: их пишут
экран типов (`promotions/views.py:463`) и охват «Den ganzen Typ» (`list_blocks`). В `lh` группы
они не входят: смена вида типа после переноса — не остаток. Старые данные группы — свой хост,
его переводы и код шаблона `promo_groups[key].style` — по-прежнему дают `lh`."""

from __future__ import annotations

import pytest

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import promo, set_config, site_ctx, text_block

pytestmark = pytest.mark.django_db

RED = pytest.mark.xfail(strict=True, reason="M6b4.1: правка следующим коммитом")
KEY = "Sommer"


@pytest.fixture
def site():
    yield from site_ctx()


@pytest.fixture
def sm():
    from apps.core import structure_migration

    return structure_migration


def _migrated(site, sm):
    """Группа со своим хостом и видом типа — после переноса: копия с `lh`, остатка нет."""
    from apps.promotions.models import PromoGroupPage
    from apps.tenants import siteconfig

    promo(group=KEY)
    host = siteconfig.promo_group_host(KEY)
    set_config(
        site,
        page_blocks={host: [text_block("pb-g", "Gruppe")]},
        promo_groups={KEY: {"style": "countdown", "card": "ring", "layout": {"preset": "cols4"}}},
    )
    sm.migrate_schema(site)
    page = PromoGroupPage.objects.get(key=KEY)
    assert page.structure.get("src") == "migrate" and isinstance(page.structure.get("lh"), str)
    assert not sm.residue_schema(site).residue
    return host


def _set_entry(site, entry):
    cfg = dict(site.site_config)
    cfg["promo_groups"] = {KEY: entry}
    set_config(site, **cfg)


def _group_residue(sm, site) -> set:
    return {(k, why) for k, _ident, why in sm.residue_schema(site).residue if k == "promo_group"}


@RED
def test_m6_type_view_change_after_migrate_is_not_residue(site, sm):
    _migrated(site, sm)
    # охват «Den ganzen Typ» / экран типов: форма карточки и раскладка — новые
    _set_entry(site, {"style": "countdown", "card": "coupon", "layout": {"preset": "cols3"}})
    assert not sm.residue_schema(site).residue
    # вид типа снят целиком (остался только код шаблона) — тоже не остаток
    _set_entry(site, {"style": "countdown"})
    assert not sm.residue_schema(site).residue


def test_m6_group_host_edit_after_migrate_is_residue(site, sm):
    host = _migrated(site, sm)
    cfg = dict(site.site_config)
    cfg["page_blocks"] = {**cfg["page_blocks"], host: [text_block("pb-g", "Neu")]}
    set_config(site, **cfg)
    assert _group_residue(sm, site) == {("promo_group", "lh")}


def test_m6_group_template_code_edit_after_migrate_is_residue(site, sm):
    _migrated(site, sm)
    _set_entry(site, {"style": "schaufenster", "card": "ring", "layout": {"preset": "cols4"}})
    assert _group_residue(sm, site) == {("promo_group", "lh")}


@RED
def test_m6_group_lh_ignores_type_view(site, sm):
    """Формула: `lh` группы с одним видом типа (без хоста и кода) — «старых данных нет»."""
    promo(group=KEY)
    set_config(site, promo_groups={KEY: {"card": "ring", "layout": {"preset": "cols4"}}})
    r = os_.ref("promo_group", KEY)
    got = sm.legacy_hash(site.site_config, r, None)
    assert got == sm.EMPTY_LH, "вид типа вошёл в `lh`"
