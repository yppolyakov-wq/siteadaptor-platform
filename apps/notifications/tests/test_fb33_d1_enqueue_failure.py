"""FB-33 D1 (S13-notify-pending): сбой постановки доставки в очередь (брокер недоступен) не
роняет вызывающего и не теряет письмо: строка уходит в FAILED с пометкой, её подбирает обычный
повтор (`retry_failed`), а повторный `notify` того же события ставит её снова. Дедупликация
после успешной постановки прежняя."""

import logging
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.notifications import services
from apps.notifications import tasks as ntasks
from apps.notifications.models import Notification
from apps.notifications.state_machine import FAILED, PENDING, SENT

pytestmark = pytest.mark.django_db


def _notify(key="order:1:confirmed"):
    return services.notify(
        dedupe_key=key, type="order_confirmed", recipient="kunde@example.de", subject="Danke"
    )


@pytest.fixture
def broker(monkeypatch):
    """Очередь: `down=True` — брокер недоступен; `sent` — что поставлено."""

    class _Broker:
        down = False
        sent = []

        def delay(self, **kw):
            if self.down:
                raise ConnectionError("broker unreachable")
            self.sent.append(kw)

    b = _Broker()
    b.sent = []
    monkeypatch.setattr(ntasks.send_notification, "delay", b.delay)
    return b


def test_broker_down_does_not_crash_the_caller_and_is_logged(
    broker, caplog, django_capture_on_commit_callbacks
):
    broker.down = True
    with caplog.at_level(logging.ERROR), django_capture_on_commit_callbacks(execute=True):
        n = _notify()  # сделка, из которой зовут notify, не падает
    assert n is not None
    n.refresh_from_db()
    assert n.status == FAILED and n.last_error == services.ENQUEUE_FAILED
    assert n.attempts == 0  # попытки доставки не было
    assert "not enqueued" in caplog.text


def test_regular_retry_picks_the_row_up(broker, django_capture_on_commit_callbacks):
    broker.down = True
    with django_capture_on_commit_callbacks(execute=True):
        n = _notify()
    broker.down = False
    later = timezone.now() + timedelta(minutes=11)
    with django_capture_on_commit_callbacks(execute=True):
        assert ntasks.retry_failed(now=later) == 1
    n.refresh_from_db()
    assert n.status == PENDING and len(broker.sent) == 1
    assert broker.sent[0]["notification_id"] == str(n.id)


def test_repeated_notify_after_failure_enqueues_again(broker, django_capture_on_commit_callbacks):
    broker.down = True
    with django_capture_on_commit_callbacks(execute=True):
        n = _notify()
    broker.down = False
    with django_capture_on_commit_callbacks(execute=True):
        assert _notify() is None  # строка та же — второй не появилось
    assert Notification.objects.filter(dedupe_key="order:1:confirmed").count() == 1
    n.refresh_from_db()
    assert n.status == PENDING
    assert [kw["notification_id"] for kw in broker.sent] == [str(n.id)]


def test_repeated_notify_while_broker_still_down_stays_failed(
    broker, django_capture_on_commit_callbacks
):
    broker.down = True
    for _ in range(2):
        with django_capture_on_commit_callbacks(execute=True):
            _notify()
    n = Notification.objects.get(dedupe_key="order:1:confirmed")
    assert n.status == FAILED and n.last_error == services.ENQUEUE_FAILED
    assert broker.sent == []


def test_dedupe_after_success_is_unchanged(broker, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        n = _notify()
        assert _notify() is None  # в той же транзакции
    with django_capture_on_commit_callbacks(execute=True):
        assert _notify() is None  # и после постановки
    assert len(broker.sent) == 1
    Notification.objects.filter(pk=n.pk).update(status=SENT)
    with django_capture_on_commit_callbacks(execute=True):
        assert _notify() is None  # и после отправки
    assert len(broker.sent) == 1


def test_delivery_failure_is_not_requeued_by_repeat(broker, django_capture_on_commit_callbacks):
    """Сбой ДОСТАВКИ (адаптер) — не сбой постановки: повторный notify его не трогает."""
    with django_capture_on_commit_callbacks(execute=True):
        n = _notify()
    Notification.objects.filter(pk=n.pk).update(status=FAILED, attempts=1, last_error="timeout")
    with django_capture_on_commit_callbacks(execute=True):
        assert _notify() is None
    n.refresh_from_db()
    assert n.status == FAILED and len(broker.sent) == 1


def test_enqueue_marker_is_not_a_permanent_error():
    assert not any(m in services.ENQUEUE_FAILED for m in ntasks._PERMANENT_MARKERS)


def test_mark_failure_is_logged_not_raised(
    broker, monkeypatch, caplog, django_capture_on_commit_callbacks
):
    """И пометить не удалось (БД) — наружу всё равно ничего не уходит, в логе обе ошибки."""
    from apps.notifications.state_machine import NotificationSM

    def boom(self, *a, **k):
        raise RuntimeError("db gone")

    broker.down = True
    monkeypatch.setattr(NotificationSM, "apply", boom)
    with caplog.at_level(logging.ERROR), django_capture_on_commit_callbacks(execute=True):
        n = _notify()
    assert n is not None
    assert "not enqueued" in caplog.text and "not marked" in caplog.text


def test_enqueue_runs_in_the_schema_of_the_event(broker, django_capture_on_commit_callbacks):
    from django.db import connection

    with django_capture_on_commit_callbacks(execute=True):
        _notify()
    assert broker.sent[0]["tenant_schema"] == connection.schema_name
