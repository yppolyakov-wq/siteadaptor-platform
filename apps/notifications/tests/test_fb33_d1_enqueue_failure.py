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


# --- правки ревью (круг 1) ---------------------------------------------------------


def _later(minutes=11):
    return timezone.now() + timedelta(minutes=minutes)


def test_retry_with_broker_still_down_keeps_row_retryable(
    broker, django_capture_on_commit_callbacks
):
    """Повтор при всё ещё лежащем брокере: проход не обрывается, строки снова FAILED."""
    broker.down = True
    with django_capture_on_commit_callbacks(execute=True):
        _notify("order:1:confirmed")
        _notify("order:2:confirmed")
    with django_capture_on_commit_callbacks(execute=True):
        assert ntasks.retry_failed(now=_later()) == 2  # без исключения, обе строки
    rows = list(Notification.objects.order_by("dedupe_key"))
    assert [(r.status, r.last_error) for r in rows] == [(FAILED, services.ENQUEUE_FAILED)] * 2
    broker.down = False
    with django_capture_on_commit_callbacks(execute=True):
        assert ntasks.retry_failed(now=_later(30)) == 2  # и следующий проход их берёт
    assert len(broker.sent) == 2
    assert all(":retry" in kw["dedupe_key"] for kw in broker.sent)


def test_requeue_after_beat_requeue_does_not_enqueue_twice(
    broker, django_capture_on_commit_callbacks
):
    broker.down = True
    with django_capture_on_commit_callbacks(execute=True):
        n = _notify()
    broker.down = False
    stale = Notification.objects.get(pk=n.pk)  # объект до прохода повтора: FAILED
    with django_capture_on_commit_callbacks(execute=True):
        assert ntasks.retry_failed(now=_later()) == 1
    with django_capture_on_commit_callbacks(execute=True):
        assert _notify() is None
        services._requeue_unsent(stale)  # устаревший объект: в БД строка уже PENDING
    assert len(broker.sent) == 1


def test_requeue_rechecks_the_row_under_lock(broker, django_capture_on_commit_callbacks):
    """В БД уже сбой ДОСТАВКИ с постоянной ошибкой, в памяти — старая пометка постановки."""
    broker.down = True
    with django_capture_on_commit_callbacks(execute=True):
        n = _notify()
    broker.down = False
    stale = Notification.objects.get(pk=n.pk)
    Notification.objects.filter(pk=n.pk).update(attempts=3, last_error="Telegram (403)")
    with django_capture_on_commit_callbacks(execute=True):
        services._requeue_unsent(stale)
    n.refresh_from_db()
    assert n.status == FAILED and broker.sent == []


def test_requeue_ignores_rows_older_than_retry_window(broker, django_capture_on_commit_callbacks):
    """Повторный notify через дни не отправляет старое тело (окно — как у `retry_failed`)."""
    broker.down = True
    with django_capture_on_commit_callbacks(execute=True):
        n = _notify()
    broker.down = False
    old = timezone.now() - ntasks.RETRY_WINDOW - timedelta(minutes=1)
    Notification.objects.filter(pk=n.pk).update(updated_at=old)
    with django_capture_on_commit_callbacks(execute=True):
        assert _notify() is None
    n.refresh_from_db()
    assert n.status == FAILED and broker.sent == []


def test_failed_mark_leaves_no_half_state(
    broker, monkeypatch, caplog, django_capture_on_commit_callbacks
):
    """Пометка — одно целое: не удалась смена статуса — не остаётся и `last_error`
    (сироты «pending + enqueue-failed» нет); в логе — схема."""
    from django.db import connection

    from apps.notifications.state_machine import NotificationSM

    def boom(self, *a, **k):
        raise RuntimeError("db gone")

    broker.down = True
    with monkeypatch.context() as m:
        m.setattr(NotificationSM, "apply", boom)
        with caplog.at_level(logging.ERROR), django_capture_on_commit_callbacks(execute=True):
            n = _notify()
    n.refresh_from_db()
    assert (n.status, n.last_error) == (PENDING, "")
    marked = [r for r in caplog.records if "not marked" in r.getMessage()]
    assert marked and connection.schema_name in marked[0].getMessage()


def test_stuck_pending_rows_are_reported_not_resent(
    broker, caplog, django_capture_on_commit_callbacks
):
    """Строка, зависшая в pending (старый сбой), видна в логе прохода; её не досылаем."""
    from django.db import connection

    with django_capture_on_commit_callbacks(execute=True):
        n = _notify()
        _notify("order:2:confirmed")  # свежая pending — не считается
    broker.sent.clear()
    Notification.objects.filter(pk=n.pk).update(updated_at=timezone.now() - timedelta(minutes=16))
    with caplog.at_level(logging.WARNING), django_capture_on_commit_callbacks(execute=True):
        assert ntasks.retry_failed() == 0
    stuck = [r for r in caplog.records if "stuck in pending" in r.getMessage()]
    assert len(stuck) == 1
    assert "1 notification" in stuck[0].getMessage()
    assert connection.schema_name in stuck[0].getMessage()
    n.refresh_from_db()
    assert n.status == PENDING and broker.sent == []


def test_no_stuck_warning_when_nothing_is_stuck(broker, caplog, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        _notify()
    with caplog.at_level(logging.WARNING):
        ntasks.retry_failed()
    assert "stuck in pending" not in caplog.text


# --- правки ревью (круг 1, B): проход повтора решает по строке в БД --------------------


@pytest.mark.parametrize("in_db", [PENDING, SENT])
def test_retry_pass_rechecks_the_row_under_lock(in_db, broker, django_capture_on_commit_callbacks):
    """Объект прохода устарел: строку уже вернул в очередь другой проход или повторный
    `notify` (или её уже отправили) — вторая задача не ставится, статус не трогается."""
    with django_capture_on_commit_callbacks(execute=True):
        n = _notify()
    broker.sent.clear()
    Notification.objects.filter(pk=n.pk).update(status=FAILED, attempts=1, last_error="timeout")
    stale = Notification.objects.get(pk=n.pk)
    Notification.objects.filter(pk=n.pk).update(status=in_db)
    with django_capture_on_commit_callbacks(execute=True):
        assert ntasks._requeue_row(stale) is False
    n.refresh_from_db()
    assert n.status == in_db and broker.sent == []


def test_retry_pass_requeues_a_failed_row_once(broker, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        n = _notify()
    broker.sent.clear()
    Notification.objects.filter(pk=n.pk).update(status=FAILED, attempts=1, last_error="timeout")
    stale = Notification.objects.get(pk=n.pk)
    with django_capture_on_commit_callbacks(execute=True):
        assert ntasks._requeue_row(stale) is True
        assert ntasks._requeue_row(stale) is False  # второй проход с тем же объектом
    assert [kw["dedupe_key"] for kw in broker.sent] == [f"send:{n.id}:retry1"]
