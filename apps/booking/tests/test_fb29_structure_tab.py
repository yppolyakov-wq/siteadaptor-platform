"""FB-29.4b S2 → FB-33 M6c4: форма услуги без вкладки «Seitenaufbau» — структуру не пишет,
«Kartenform» сохраняет (строка «Seite im Shop»)."""

import pytest

from apps.booking.models import Service
from apps.booking.tests.test_video_service import _req, _services_view

M6_LEGACY_OBJECTS = True  # FB-33 M6 §4.1: объекты тестов — «не тронуто» (шов, стопка 20)

pytestmark = pytest.mark.django_db


def _base(service):
    return {"action": "update", "service": str(service.pk), "duration": "30", "price_eur": "10"}


def test_service_form_never_writes_the_structure_but_saves_the_card_style():
    """FB-33 M6c4 (§9.3): форма услуги структуру не пишет — поля снятой вкладки не читаются
    (замок 100 `test_m6_form_save_never_writes_structure[service]`); «Kartenform» — из строки
    «Seite im Shop»."""
    s = Service.objects.create(name="Schnitt")
    _services_view(_req("post", {
        **_base(s), "page_override_present": "1", "ps_team": "hide", "ps_layout": "tabs",
        "card_style": "overlay",
    }))  # fmt: skip
    s.refresh_from_db()
    assert s.page_override == {}
    assert s.card_style == "overlay"


def test_stale_reset_keeps_the_page_and_absent_card_field_keeps_the_style():
    s = Service.objects.create(
        name="Schnitt", page_override={"hidden": ["team"]}, card_style="overlay"
    )
    _services_view(_req("post", {**_base(s), "page_override_present": "1", "ps_reset": "1"}))
    s.refresh_from_db()
    assert s.page_override == {"hidden": ["team"]} and s.card_style == "overlay"


def test_service_card_style_takes_only_registry_keys():
    s = Service.objects.create(name="Schnitt", card_style="overlay")
    _services_view(_req("post", {**_base(s), "card_style": "<x>"}))
    s.refresh_from_db()
    assert s.card_style == ""
