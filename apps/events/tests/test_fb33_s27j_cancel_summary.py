"""FB-33 27j (`S13-D5-event-cancel`, ответ владельца 7 — A): сводка владельцу об отмене
события несёт только префиксы кодов билетов; полный код — в карточке (поиск по коду в
«Verkäufe» находит по префиксу). Сводка по Art. 17 не стирается (`OWNER_MAIL_EXEMPT`)."""

from types import SimpleNamespace

import pytest

from apps.crm import dsgvo
from apps.events import services

pytestmark = pytest.mark.django_db


def test_owner_summary_carries_code_prefixes_only(monkeypatch):
    sent = {}
    monkeypatch.setattr("apps.notifications.services.notify", lambda **kw: sent.update(kw) or None)
    event = SimpleNamespace(pk=7, id=7, title="Konzert")
    summary = {"cancelled": 2, "refunded": 0, "manual": ["E-ABCDEF", "E-XYZ987"]}
    services._notify_owner_event_cancelled(
        event, summary, SimpleNamespace(owner_email="owner@example.com")
    )
    body = sent["body"]
    assert "E-ABCDEF" not in body and "E-XYZ987" not in body
    assert f"E-ABC{services.CODE_ELLIPSIS}" in body and f"E-XYZ{services.CODE_ELLIPSIS}" in body
    assert summary["manual"] == ["E-ABCDEF", "E-XYZ987"]  # полный список — у вызывающего


def test_exempt_reason_names_prefixes():
    assert "префикс" in dsgvo.OWNER_MAIL_EXEMPT["event-cancel"]
