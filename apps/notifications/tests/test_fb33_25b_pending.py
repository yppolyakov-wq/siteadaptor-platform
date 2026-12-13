"""FB-33 25b (S13-notify-pending, остаток 20-d1-pending): проход повтора `retry_failed`
- сироты «pending + enqueue-failed» (пометка записана, статус — нет: строки до D1) переводит в
  FAILED — дальше их ведёт обычный повтор;
- окно повтора строки, чью доставку не удалось поставить, считается от `created_at`: давнее
  письмо, которое только что пометили, клиенту через дни не уходит;
- старые pending (за окном повтора) — WARNING-счётчиком на проход, не досылаются;
- счётчик `requeued` честный: брокер лежит — строка вернулась в FAILED и не считается."""

import logging
from datetime import timedelta

import pytest
from django.db import transaction
from django.utils import timezone

from apps.notifications import services
from apps.notifications import tasks as ntasks
from apps.notifications.models import Notification
from apps.notifications.state_machine import FAILED, PENDING

pytestmark = pytest.mark.django_db


@pytest.fixture
def broker(monkeypatch):
    class _Broker:
        down = False

        def __init__(self):
            self.sent = []

        def delay(self, **kw):
            if self.down:
                raise ConnectionError("broker unreachable")
            self.sent.append(kw)

    b = _Broker()
    monkeypatch.setattr(ntasks.send_notification, "delay", b.delay)
    return b


@pytest.fixture
def commit_now(monkeypatch):
    """Как в beat (автокоммит): колбэк после коммита выполняется сразу."""
    monkeypatch.setattr(transaction, "on_commit", lambda fn, using=None, robust=False: fn())


def _row(*, status=PENDING, last_error="", created_ago=timedelta(0), updated_ago=timedelta(0)):
    n = Notification.objects.create(
        dedupe_key=f"k:{timezone.now().timestamp()}:{status}:{last_error}:{created_ago}",
        type="order_confirmed",
        recipient="kunde@example.de",
        subject="Danke",
        status=status,
        last_error=last_error,
    )
    now = timezone.now()
    Notification.objects.filter(pk=n.pk).update(
        created_at=now - created_ago, updated_at=now - updated_ago
    )
    n.refresh_from_db()
    return n


def test_orphan_pending_enqueue_failed_goes_to_failed_and_is_retried(broker, commit_now):
    n = _row(last_error=services.ENQUEUE_FAILED, updated_ago=timedelta(minutes=30))  # > STUCK_AFTER
    ntasks.retry_failed()
    n.refresh_from_db()
    assert n.status == FAILED and broker.sent == []  # сирота — в FAILED, ставит обычный повтор
    assert ntasks.retry_failed(now=timezone.now() + timedelta(minutes=11)) == 1
    n.refresh_from_db()
    assert n.status == PENDING and [kw["notification_id"] for kw in broker.sent] == [str(n.id)]


def test_old_enqueue_failed_row_is_not_retried_by_fresh_mark(broker, commit_now):
    """Строку трёхдневной давности пометили только что (updated_at свежий) — не досылаем."""
    n = _row(
        status=FAILED,
        last_error=services.ENQUEUE_FAILED,
        created_ago=timedelta(days=3),
        updated_ago=timedelta(minutes=30),
    )
    assert ntasks.retry_failed() == 0
    n.refresh_from_db()
    assert n.status == FAILED and broker.sent == []


def test_old_pending_is_counted_in_warning(broker, caplog):
    _row(created_ago=timedelta(days=3), updated_ago=timedelta(days=3))
    with caplog.at_level(logging.WARNING):
        ntasks.retry_failed()
    assert "old pending" in caplog.text


def test_requeued_count_is_honest_when_broker_is_down(broker, commit_now):
    broker.down = True
    n = _row(status=FAILED, last_error="smtp 451", updated_ago=timedelta(minutes=30))
    assert ntasks.retry_failed() == 0
    n.refresh_from_db()
    assert n.status == FAILED and n.last_error == services.ENQUEUE_FAILED


def test_freshly_requeued_row_waiting_for_worker_is_not_an_orphan(broker, commit_now):
    """Ревью: строку вернули в очередь, воркер её ещё не взял — не сирота."""
    n = _row(status=FAILED, last_error=services.ENQUEUE_FAILED, updated_ago=timedelta(minutes=30))
    assert ntasks.retry_failed() == 1
    n.refresh_from_db()
    assert n.status == PENDING and n.last_error == ""  # поставлена — без пометки
    ntasks.retry_failed(now=timezone.now() + timedelta(minutes=11))
    n.refresh_from_db()
    assert n.status == PENDING


def test_repeat_notify_does_not_requeue_old_event_after_fresh_mark(broker, commit_now):
    """Ревью: окно `_requeue_unsent` — тоже от создания строки."""
    n = _row(
        status=FAILED,
        last_error=services.ENQUEUE_FAILED,
        created_ago=timedelta(days=3),
        updated_ago=timedelta(minutes=1),
    )
    services.notify(dedupe_key=n.dedupe_key, type=n.type, recipient=n.recipient, subject="x")
    n.refresh_from_db()
    assert n.status == FAILED and broker.sent == []
