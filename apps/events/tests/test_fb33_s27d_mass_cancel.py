"""FB-33 27d (roadmap `20-mass-cancel`, план стопки 27 §1.1; ответ владельца 4 — 25 возвратов
за проход).

Отмена события с сотнями билетов: проход отменяет не больше `REFUND_CALLS_MAX` билетов,
остаток — повторной задачей через `CANCEL_PASS_COUNTDOWN` с номером прохода, упавшими (их
следующие проходы не берут — иначе цикл на билете, который падает всегда) и накопленной
сводкой; потолок проходов `CANCEL_PASSES_MAX` → ERROR и сводка с остатком; сбой постановки →
ERROR и сводка с тем, что есть. Сводка владельцу — одна, в последнем проходе."""

import logging
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import pytest
from django.utils import timezone

from apps.events import services
from apps.events.models import Event, Ticket
from apps.events.services import book_ticket

pytestmark = pytest.mark.django_db

OWNER = SimpleNamespace(owner_email="o@t.de", stripe_connect_id="")


def _cancelled_event(n):
    event = Event.objects.create(
        title="Gala",
        starts_at=timezone.now() + timedelta(days=7),
        status=Event.STATUS_PUBLISHED,
        price_cents=0,
        capacity=n + 5,
    )
    tickets = [
        book_ticket(event, name="Gast", email=f"{uuid.uuid4().hex[:6]}@t.de") for _ in range(n)
    ]
    Event.objects.filter(pk=event.pk).update(status=Event.STATUS_CANCELLED)
    event.refresh_from_db()
    return event, tickets


def _run_chain(event, *, max_hops=50):
    """Гоняет цепочку проходов, как Celery: `schedule` кладёт аргументы следующего прохода."""
    queue = [{"pass_no": 1, "failed": [], "carry": None}]
    passes = []
    while queue and len(passes) < max_hops:
        kw = queue.pop()
        passes.append(kw)
        services.cancel_event_tickets_pass(event, tenant=OWNER, schedule=queue.append, **kw)
    return passes


def test_constants_by_owner_answer():
    assert services.REFUND_CALLS_MAX == 25
    assert services.CANCEL_PASSES_MAX >= 20
    assert services.CANCEL_PASS_COUNTDOWN == 60


def test_cap_per_pass_rest_in_next_passes_one_summary(monkeypatch):
    monkeypatch.setattr(services, "REFUND_CALLS_MAX", 2)
    event, _tickets = _cancelled_event(5)
    with mock.patch("apps.notifications.services.notify") as notify:
        passes = _run_chain(event)
    assert [p["pass_no"] for p in passes] == [1, 2, 3]
    assert not Ticket.objects.filter(event=event).exclude(status=Ticket.STATUS_CANCELLED).exists()
    owner = [c for c in notify.call_args_list if c.kwargs.get("recipient") == "o@t.de"]
    assert len(owner) == 1, "сводка владельцу — одна, в последнем проходе"
    assert "Storniert: 5" in owner[0].kwargs["body"]


def test_always_failing_ticket_excluded_no_loop(monkeypatch):
    monkeypatch.setattr(services, "REFUND_CALLS_MAX", 2)
    event, tickets = _cancelled_event(4)
    bad = min(tickets, key=lambda t: t.pk)  # первым в порядке pk — упадёт в проходе 1
    from apps.core import transactions

    real = transactions.apply_action

    def flaky(kind, ticket, *a, **k):
        if ticket.pk == bad.pk:
            raise RuntimeError("boom")
        return real(kind, ticket, *a, **k)

    monkeypatch.setattr(transactions, "apply_action", flaky)
    with mock.patch("apps.notifications.services.notify") as notify:
        passes = _run_chain(event)
    assert len(passes) == 2, passes
    assert str(bad.pk) in [str(p) for p in passes[-1]["failed"]]
    owner = [c for c in notify.call_args_list if c.kwargs.get("recipient") == "o@t.de"]
    assert len(owner) == 1 and services.code_prefix(bad.reference_code) in owner[0].kwargs["body"]
    bad.refresh_from_db()
    assert bad.status != Ticket.STATUS_CANCELLED


def test_pass_ceiling_error_and_summary_with_rest(monkeypatch, caplog):
    monkeypatch.setattr(services, "REFUND_CALLS_MAX", 1)
    monkeypatch.setattr(services, "CANCEL_PASSES_MAX", 2)
    event, tickets = _cancelled_event(4)
    with (
        mock.patch("apps.notifications.services.notify") as notify,
        caplog.at_level(logging.ERROR, logger="apps.events.services"),
    ):
        passes = _run_chain(event)
    assert len(passes) == 2
    assert any(r.levelno == logging.ERROR for r in caplog.records)
    owner = [c for c in notify.call_args_list if c.kwargs.get("recipient") == "o@t.de"]
    assert len(owner) == 1
    body = owner[0].kwargs["body"]
    left = [t for t in tickets if Ticket.objects.get(pk=t.pk).status != Ticket.STATUS_CANCELLED]
    assert len(left) == 2 and all(services.code_prefix(t.reference_code) in body for t in left)


def test_schedule_failure_error_and_summary(monkeypatch, caplog):
    monkeypatch.setattr(services, "REFUND_CALLS_MAX", 1)
    event, _tickets = _cancelled_event(3)

    def broken(kw):
        raise OSError("broker down")

    with (
        mock.patch("apps.notifications.services.notify") as notify,
        caplog.at_level(logging.ERROR, logger="apps.events.services"),
    ):
        services.cancel_event_tickets_pass(event, tenant=OWNER, schedule=broken)
    assert any(r.levelno == logging.ERROR and r.exc_info for r in caplog.records)
    owner = [c for c in notify.call_args_list if c.kwargs.get("recipient") == "o@t.de"]
    assert len(owner) == 1 and "Storniert: 1" in owner[0].kwargs["body"]


def test_task_requeues_itself_with_countdown(monkeypatch):
    from contextlib import nullcontext

    from apps.events import tasks

    event, _tickets = _cancelled_event(1)
    seen = {}

    def fake_pass(ev, *, actor, tenant, pass_no, failed, carry, schedule):
        seen.update(pass_no=pass_no, failed=failed, carry=carry)
        schedule({"pass_no": pass_no + 1, "failed": [7], "carry": {"cancelled": 1}})
        return {}

    monkeypatch.setattr(services, "cancel_event_tickets_pass", fake_pass)
    monkeypatch.setattr("django_tenants.utils.tenant_context", lambda t: nullcontext())
    tenant = SimpleNamespace(schema_name="x")
    qs = mock.Mock()
    qs.filter.return_value.first.return_value = tenant
    monkeypatch.setattr(tasks, "get_tenant_model", lambda: mock.Mock(objects=qs))
    with mock.patch.object(tasks.cancel_event_tickets, "apply_async") as apply_async:
        tasks.cancel_event_tickets(tenant_schema="x", event_id=str(event.id), pass_no=3)
    assert seen["pass_no"] == 3
    kw = apply_async.call_args.kwargs
    assert kw["countdown"] == services.CANCEL_PASS_COUNTDOWN
    assert kw["kwargs"] == {
        "tenant_schema": "x",
        "event_id": str(event.id),
        "actor_id": None,
        "pass_no": 4,
        "failed": [7],
        "carry": {"cancelled": 1},
    }


def test_pass_crash_logged_and_requeued(monkeypatch, caplog):
    """Ревью 27d (MEDIUM): падение прохода вне цикла по билетам (обрыв БД) не обрывает цепочку
    молча — ERROR и повтор прохода через ту же самопостановку (номер прохода растёт — потолок)."""
    from contextlib import nullcontext

    from apps.events import tasks

    event, _tickets = _cancelled_event(1)

    def crash(ev, **kw):
        raise RuntimeError("db gone")

    monkeypatch.setattr(services, "cancel_event_tickets_pass", crash)
    monkeypatch.setattr("django_tenants.utils.tenant_context", lambda t: nullcontext())
    qs = mock.Mock()
    qs.filter.return_value.first.return_value = SimpleNamespace(schema_name="x")
    monkeypatch.setattr(tasks, "get_tenant_model", lambda: mock.Mock(objects=qs))
    with (
        mock.patch.object(tasks.cancel_event_tickets, "apply_async") as apply_async,
        caplog.at_level(logging.ERROR, logger="apps.events.tasks"),
    ):
        tasks.cancel_event_tickets(
            tenant_schema="x", event_id=str(event.id), pass_no=2, failed=[5], carry={"cancelled": 3}
        )
    assert any(r.levelno == logging.ERROR and r.exc_info for r in caplog.records)
    kw = apply_async.call_args.kwargs["kwargs"]
    assert kw["pass_no"] == 3 and kw["failed"] == [5] and kw["carry"] == {"cancelled": 3}


def test_pass_crash_at_ceiling_not_requeued(monkeypatch, caplog):
    from contextlib import nullcontext

    from apps.events import tasks

    event, _tickets = _cancelled_event(1)
    monkeypatch.setattr(
        services, "cancel_event_tickets_pass", mock.Mock(side_effect=RuntimeError("x"))
    )
    monkeypatch.setattr("django_tenants.utils.tenant_context", lambda t: nullcontext())
    qs = mock.Mock()
    qs.filter.return_value.first.return_value = SimpleNamespace(schema_name="x")
    monkeypatch.setattr(tasks, "get_tenant_model", lambda: mock.Mock(objects=qs))
    with mock.patch.object(tasks.cancel_event_tickets, "apply_async") as apply_async:
        tasks.cancel_event_tickets(
            tenant_schema="x", event_id=str(event.id), pass_no=services.CANCEL_PASSES_MAX
        )
    apply_async.assert_not_called()


def test_summary_lost_without_owner_email_is_error(caplog):
    """Ревью 27-A2 (silent-failure): сводка с «manuell prüfen» — единственный список ручных
    возвратов; адреса нет или `notify` упал — ERROR с числом, а не молча/WARNING."""
    event, _tickets = _cancelled_event(1)
    with caplog.at_level(logging.ERROR, logger="apps.events.services"):
        services._notify_owner_event_cancelled(
            event,
            {"cancelled": 1, "refunded": 0, "manual": ["E-1"]},
            SimpleNamespace(owner_email=""),
        )
        with mock.patch("apps.notifications.services.notify", side_effect=RuntimeError("x")):
            services._notify_owner_event_cancelled(
                event,
                {"cancelled": 1, "refunded": 0, "manual": ["E-1"]},
                SimpleNamespace(owner_email="o@t.de"),
            )
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 2
