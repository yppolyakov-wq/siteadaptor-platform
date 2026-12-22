"""FB-33 32h: «Status verwalten» не удаляет чужой свой статус.

Форма знает только статусы на момент открытия. Статус, добавленный соседней вкладкой, она
не показывала — молчание не удаление; удаляет только явный `del_<код>`. Иначе сделки в нём
перестают занимать место (`status_registry.active_statuses_for`) — двойная бронь.
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.core import status_registry
from apps.core.tests.test_fb33_s30d_photo_writers import _req
from apps.tenants import siteconfig
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _def(code, label=None, role="active"):
    """Как в базе: соседняя вкладка пишет через `normalize` (он дописывает флаги `False`)."""
    row = status_registry.def_from_role(code, label or code.title(), role, kind="booking")
    return siteconfig.normalize_status_defs({"booking": [row]})["booking"][0]


OWN, NEW = _def("wartet"), _def("anzahlung", "Anzahlung da")
OWN_EDGE = {"src": "confirmed", "dst": "wartet"}
NEW_EDGES = [{"src": "confirmed", "dst": "anzahlung"}, {"src": "anzahlung", "dst": "wartet"}]
FORM = {
    "custom_code": ["wartet"],
    "label_wartet": "Wartet",
    "role_wartet": "active",
    "edge": ["confirmed|wartet"],
}


def _save(data, defs=(OWN, NEW), edges=(OWN_EDGE, *NEW_EDGES)):
    """Запрос держит бизнес с одним статусом; в базе уже лежит второй — от соседней вкладки."""
    from apps.core import views

    tenant = TenantFactory(
        schema_name="public",
        slug="s32h",
        name="C",
        site_config={"status_defs": {"booking": [OWN]}, "status_edges": {"booking": [OWN_EDGE]}},
    )
    Tenant.objects.filter(pk=tenant.pk).update(
        site_config={
            "status_defs": {"booking": list(defs)},
            "status_edges": {"booking": list(edges)},
        }
    )
    resp = views.status_manager_save(_req("/x", data, tenant), kind="booking")
    assert resp.status_code == 302
    fresh = Tenant.objects.get(pk=tenant.pk)
    cfg = fresh.site_config
    return (
        fresh,
        {d["code"]: d for d in cfg.get("status_defs", {}).get("booking", [])},
        cfg.get("status_edges", {}).get("booking", []),
    )


def test_status_from_other_tab_survives_with_its_edges():
    _t, defs, edges = _save(FORM)
    assert defs["anzahlung"] == NEW
    assert defs["wartet"]["label"] == "Wartet"
    assert all(e in edges for e in (OWN_EDGE, *NEW_EDGES))
    assert len(edges) == 3


def test_explicit_delete_still_works_and_drops_only_its_edges():
    _t, defs, edges = _save({**FORM, "del_wartet": "on"})
    assert set(defs) == {"anzahlung"}
    assert edges == [NEW_EDGES[0]]  # ребро в удалённый статус ушло вместе с ним


def test_explicit_delete_of_a_code_not_in_the_form_list():
    _t, defs, edges = _save({**FORM, "del_anzahlung": "on"})
    assert set(defs) == {"wartet"}
    assert edges == [OWN_EDGE]


def test_unticked_edge_of_shown_status_is_still_removed():
    _t, defs, edges = _save({**FORM, "edge": []})
    assert set(defs) == {"wartet", "anzahlung"}
    assert OWN_EDGE not in edges


def test_blank_label_is_not_a_delete():
    _t, defs, _e = _save({**FORM, "label_wartet": ""})
    assert defs["wartet"]["label"] == OWN["label"]


def test_new_status_with_the_same_code_does_not_duplicate_the_neighbour():
    data = {**FORM, "new_label": "Anzahlung", "new_role": "cancelled"}
    _t, defs, _e = _save(data)
    assert defs["anzahlung"] == NEW


def test_deal_in_the_kept_status_still_blocks_the_slot():
    from apps.booking.models import Booking, Resource
    from apps.booking.services import overlapping
    from apps.promotions.models import Customer

    start = timezone.now() + timedelta(days=2)
    end = start + timedelta(hours=1)
    resource = Resource.objects.create(name="Tisch 1")
    Booking.objects.create(
        resource=resource,
        customer=Customer.objects.create(name="A", email="a@example.com"),
        start=start,
        end=end,
        status="anzahlung",
    )
    tenant, _defs, _edges = _save(FORM)
    assert "anzahlung" in status_registry.active_statuses_for("booking", tenant)
    from unittest import mock

    with mock.patch.object(status_registry, "_current_tenant", return_value=tenant):
        assert overlapping(resource, start, end).count() == 1
