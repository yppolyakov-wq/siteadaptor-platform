"""FB-33 33b1: отказ брокера не ломает публикацию акции.

Нетерпимый к ошибке колбэк `on_commit` бросает — вьюха отвечает 500, а остальные постановки из очереди
теряются. Поэтому терпимы должны быть ВСЕ постановки пути: товар, правка акции, переход статуса,
каналы, цена номера.

Брокер подменён в `Celery.send_task`, ниже `.delay` и `.apply_async`: чужой `monkeypatch` задачи при откате
оставляет `apply_async` на её экземпляре, и подмена `Task.apply_async` туда уже не доходит."""

import logging
from types import SimpleNamespace

import pytest
from celery import Celery
from django.db import connection, connections

from apps.promotions import quick
from apps.promotions.models import Promotion
from apps.promotions.tests.factories import PromotionFactory
from apps.promotions.tests.test_quick_assistant import _post, _tenant
from apps.publishing.models import Channel
from apps.stays.models import StayUnit

pytestmark = pytest.mark.django_db(transaction=True)

#: постановка пути → (имя задачи, часть ключа дедупа)
PRODUCT = ("sync_aggregator_product", "agg-product:")
EDIT = ("sync_aggregator_listing", ":edit:")
TRANSITION = ("sync_aggregator_listing", ":active")
CHANNEL = ("publish_to_channel", ":publish:")
STAY = ("sync_aggregator_stay", "agg-stay-price:")

QUICK_PATH = [PRODUCT, EDIT, TRANSITION, CHANNEL]
STAY_PATH = [STAY, EDIT, TRANSITION, CHANNEL]


class Broker:
    """Записывает постановки; `down` — какие отказывают (`None` — никакие, `"all"` — все)."""

    def __init__(self):
        self.down = None
        self.sent = []

    def send(self, name, args=None, kwargs=None, **options):
        call = (name.rsplit(".", 1)[-1], str((kwargs or {}).get("dedupe_key")))
        self.sent.append(call)
        if self.down == "all" or (self.down and self.matches(call, self.down)):
            raise ConnectionError("broker down")

    @staticmethod
    def matches(call, spec):
        return call[0] == spec[0] and spec[1] in call[1]

    def missing(self, specs):
        return [s for s in specs if not any(self.matches(c, s) for c in self.sent)]


@pytest.fixture
def broker(monkeypatch):
    fake = Broker()
    monkeypatch.setattr(Celery, "send_task", lambda app, *a, **kw: fake.send(*a, **kw))
    return fake


@pytest.fixture
def shop(broker, settings, django_user_model):
    """Бизнес в соединении (цена номера в `public` не ставится) с одним включённым каналом."""
    settings.ROOT_URLCONF = "config.urls_tenant"
    tenant = _tenant("s33b1")
    user = django_user_model.objects.create_user(
        username="s33b1", email="s33b1@test.de", password="pw12345678"
    )
    Channel.objects.create(type=Channel.LOG, is_enabled=True)
    connection.set_tenant(tenant)
    yield SimpleNamespace(tenant=tenant, user=user)
    connection.set_schema_to_public()


@pytest.fixture
def hooks(monkeypatch):
    """Все колбэки `on_commit`, поставленные за тест: (функция, терпима ли к ошибке)."""
    seen = []
    db = connections["default"]  # не прокси: test_connection_patch_guard
    real = db.on_commit

    def on_commit(func, robust=False):
        seen.append((func.__qualname__, robust))
        return real(func, robust)

    monkeypatch.setattr(db, "on_commit", on_commit)
    return seen


def _publish_quick(shop):
    response = _post({"title": "Brot", "new_price": "2", "old_price": "3"}, shop.user, shop.tenant)
    assert response.status_code == 302
    promo = Promotion.objects.get()
    assert promo.status == "active" and promo.product_id
    return promo


def _publish_stay(shop, unit):
    """Подсказка «Was heute starten?» с номером — тот же общий хвост веба и Telegram."""
    form = SimpleNamespace(
        suggestion=SimpleNamespace(target=("stay_unit", unit.pk), target_rules={})
    )
    promo = PromotionFactory.build(status="draft")
    quick.publish_built(form, promo, [], tenant=shop.tenant, actor=shop.user)
    promo = Promotion.objects.get()
    assert promo.status == "active" and promo.stay_unit_id == unit.pk
    return promo


def _unit():
    return StayUnit.objects.create(name="Zimmer", price_cents=8000)


def _logged(caplog):
    return [
        r
        for r in caplog.records
        if r.name == "django.db.backends.base" and r.levelno == logging.ERROR and r.exc_info
    ]


def _check_each_outage(broker, caplog, path, publish):
    """Отказывает всё сразу, затем каждая постановка по отдельности. Одним тестом на путь: очистка
    базы после `transaction=True` стоит секунды на каждый."""
    for down in ["all", *path]:
        broker.sent.clear()
        caplog.clear()
        broker.down = down
        publish()
        assert broker.missing(path) == [], f"{down}: прочие постановки потеряны"
        assert _logged(caplog), f"{down}: отказ не виден в журнале"
        broker.down = None
        Promotion.objects.all().delete()


def test_quick_promotion_survives_a_dead_broker(shop, broker, caplog):
    _check_each_outage(broker, caplog, QUICK_PATH, lambda: _publish_quick(shop))


def test_stay_promotion_survives_a_dead_broker(shop, broker, caplog):
    # свой номер на каждый проход: окно пересчёта цены ставит одну задачу на номер
    units = [_unit() for _ in range(len(STAY_PATH) + 1)]
    _check_each_outage(broker, caplog, STAY_PATH, lambda: _publish_stay(shop, units.pop()))


def test_every_hook_on_the_way_is_robust(shop, broker, hooks):
    """Полнота списка: новая постановка на пути акции обязана быть терпимой."""
    unit = _unit()
    hooks.clear()
    _publish_quick(shop)
    Promotion.objects.all().delete()
    _publish_stay(shop, unit)
    assert len(hooks) >= len(QUICK_PATH) + len(STAY_PATH)
    assert [name for name, robust in hooks if not robust] == []
