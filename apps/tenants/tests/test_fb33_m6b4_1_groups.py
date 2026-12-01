"""FB-33 M6b4.1 (план M6 §7.6, §8.1 Р3-D8, §4.2, §7.2a №1): после посева кита с группами акций
`migrate_object_structures --residue` чист. Находка повторной репетиции выката: пересеянный
кит писал копии групп (`src="seed"`, без `lh`), а их вид в списке `promo_groups[key]` оставался —
вечный `no_lh`; группы с записью `promo_groups` без своего хоста оставались без строки
`PromoGroupPage` и читались старым путём (остаток `legacy`) до следующего переноса.

Сценарий «старый посев → перенос → пересев» в тесте не собрать: старый посев — прежний код
кита; конечное состояние пересева проверяет посев на чистом тенанте (пересев = удаление
схемы и посев заново)."""

import pytest

from apps.core import object_structure as os_
from apps.core import structure_migration as sm
from apps.promotions.models import PromoGroupPage
from apps.tenants import demo_kits
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KITS = [("aktionsmarkt", "grocery"), ("outlet", "retail")]
RED = pytest.mark.xfail(strict=True, reason="M6b4.1: правка следующим коммитом")


def _seed(key: str, btype: str):
    tenant = TenantFactory(
        schema_name="public", slug=f"m641{key[:4]}", name="K", business_type=btype
    )
    assert demo_kits.apply_kit(tenant, key) is True
    tenant.refresh_from_db()
    return tenant


@RED
@pytest.mark.parametrize(("key", "btype"), KITS)
def test_m6_seed_kit_groups_leave_no_residue(key, btype):
    tenant = _seed(key, btype)
    got = sm.residue_schema(tenant).residue
    assert not [x for x in got if x[0] == "promo_group"], got
    assert not got, got


@RED
def test_m6_seed_kit_groups_with_entry_not_read_legacy():
    """aktionsmarkt: «Wochenangebote» и `sys:mystery` — запись вида без своего хоста."""
    tenant = _seed("aktionsmarkt", "grocery")
    entries = tenant.site_config.get("promo_groups") or {}
    live = {k for k, _l in os_._live_groups()}
    keys = sorted(k for k in entries if k in live)
    assert keys, "у кита есть живые группы с записью вида"
    pages = {p.key: p for p in PromoGroupPage.objects.filter(key__in=keys)}
    legacy = [k for k in keys if k not in pages or os_.state_of(pages[k]) == os_.STATE_LEGACY]
    assert not legacy, legacy
