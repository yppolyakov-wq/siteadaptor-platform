"""FB-33 33b3: окно пересчёта цены номера занимает поставленная задача, а не попытка правки.

Раньше окно занималось в `post_save`: откат публикации или отказ брокера съедал его, и повтор в те же
30 с пересчёт не ставил — до ночной сверки портал показывал прежнюю цену."""

import uuid

import pytest
from celery import Celery
from django.db import transaction

from apps.aggregator import stay_reprice

pytestmark = pytest.mark.django_db(transaction=True)

SCHEMA = "s33b3"


@pytest.fixture
def broker(monkeypatch):
    """Постановки; `down` — отказывает. Время стоит: все правки — в одном окне."""
    sent = []

    def send(app, name, args=None, kwargs=None, **options):
        if state["down"]:
            raise state["down"]
        sent.append((name.rsplit(".", 1)[-1], options.get("countdown")))

    state = {"down": None, "sent": sent}
    monkeypatch.setattr(Celery, "send_task", send)
    monkeypatch.setattr(stay_reprice.time, "time", lambda: 1_800_000_000.0)
    return state


@pytest.fixture(params=["unit", "schema"])
def change(request):
    """Правка одного номера или тарифа (все номера схемы)."""
    unit = uuid.uuid4() if request.param == "unit" else None
    schema = f"{SCHEMA}_{uuid.uuid4().hex[:8]}"  # свой ключ окна у каждого теста
    return lambda: stay_reprice.schedule(schema, unit)


def test_rollback_does_not_use_up_the_window(broker, change):
    with pytest.raises(RuntimeError), transaction.atomic():
        change()
        raise RuntimeError("publish failed")
    assert broker["sent"] == []
    change()
    assert len(broker["sent"]) == 1


@pytest.mark.parametrize("error", [ConnectionError, SystemExit])
def test_refused_send_does_not_use_up_the_window(broker, change, caplog, error):
    broker["down"] = error("broker down")
    if error is SystemExit:
        with pytest.raises(SystemExit):
            change()
    else:
        change()  # отказ терпим …
        assert "broker down" in caplog.text  # … и виден
    broker["down"] = None
    change()
    assert len(broker["sent"]) == 1


def test_edits_of_one_window_send_once(broker, change):
    with transaction.atomic():
        change()
        change()
    change()
    [(_name, countdown)] = broker["sent"]
    assert countdown == stay_reprice.WINDOW
