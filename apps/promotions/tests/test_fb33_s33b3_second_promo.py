"""FB-33 33b3: повтор после сбоя не создаёт вторую акцию (доделка 33b2 по ревью 33-AR).

Акция уже в базе, а процесс до отметки «готово» не дошёл: `SystemExit` по таймауту, отказ кэша, молчащая
база. Известный `promo.pk` хранится рядом с «pending» и переживает его: следующий захват черновика
спрашивает базу. Незаписанная акция по-прежнему освобождает черновик."""

import pytest
from celery import Celery
from django.core.cache.backends.locmem import LocMemCache
from django.db import OperationalError
from django.db.models import QuerySet

from apps.promotions import quick
from apps.promotions import telegram_promo as tp
from apps.promotions.models import Promotion
from apps.promotions.tests.factories import PromotionFactory
from apps.promotions.tests.test_fb33_s33b2_quick_photos import (
    DATA,
    OWNER,
    _files,
    _shown,
    failing_hook,
    media,
    photo_draft,
    user,
)
from apps.promotions.tests.test_quick_assistant import _post
from apps.promotions.tests.test_telegram_promo import _cb, tg

__all__ = ["failing_hook", "media", "photo_draft", "tg", "user"]  # фикстуры

after_commit = pytest.mark.django_db(transaction=True)
pytestmark = pytest.mark.django_db

WAYS = pytest.mark.parametrize("way", ["web", "telegram"])


@pytest.fixture
def publish(tg, photo_draft, user):  # noqa: F811
    """Публикация одного и того же черновика: Save в вебе или ✅ в Telegram."""

    def run(way):
        if way == "telegram":
            return _cb(tg, f"tp:ok:{photo_draft}")
        return _post({**DATA, "entwurf": photo_draft}, user, tg["tenant"])

    return run


@pytest.fixture
def expire(tg, photo_draft):  # noqa: F811
    """180 с прошли: «pending» истёк. Готовое значение живёт неделю и не трогается."""

    def run():
        if tp.done_value("public", photo_draft) == "pending":
            tg["cache"].delete(tp._done_key("public", photo_draft))

    return run


@pytest.fixture
def timeout_after_commit(monkeypatch):
    """Брокер завис, воркер снят по таймауту: `SystemExit` `robust` не ловит."""

    def stop(app, *args, **kwargs):
        raise SystemExit(1)

    monkeypatch.setattr(Celery, "send_task", stop)


def _silent_base(m):
    """База не отвечает на вопрос об акции; остальные запросы публикации идут."""
    real = QuerySet.exists

    def lost(self):
        if self.model is Promotion:
            raise OperationalError("server closed the connection")
        return real(self)

    m.setattr(QuerySet, "exists", lost)


def _no_done_mark(m):
    """Кэш отказывает ровно на отметке «готово»."""
    real = LocMemCache.set

    def set_(self, key, value, *args, **kwargs):
        if key.startswith("tgpromo:done:"):
            raise ConnectionError("redis down")
        return real(self, key, value, *args, **kwargs)

    m.setattr(LocMemCache, "set", set_)


def _assert_only_one(publish, media):  # noqa: F811
    """Повтор обоими путями ведёт к записанной акции, а не создаёт вторую."""
    promo = Promotion.objects.get()
    assert publish("telegram") == "already"
    response = publish("web")
    assert response.status_code == 302 and str(promo.pk) in response.url
    assert Promotion.objects.count() == 1
    assert _files(media) == sorted(_shown(promo))


# --- акция записана -----------------------------------------------------------------------


@after_commit
@WAYS
def test_timeout_after_commit_marks_the_draft_done(
    publish,
    photo_draft,  # noqa: F811
    media,  # noqa: F811
    timeout_after_commit,
    way,
):
    with pytest.raises(SystemExit):
        publish(way)
    promo = Promotion.objects.get()
    assert tp.done_value("public", photo_draft) == str(promo.pk)
    _assert_only_one(publish, media)


@after_commit
@WAYS
@pytest.mark.parametrize("broker", ["alive", "dead"])
def test_done_mark_refused_by_the_cache(
    publish,
    photo_draft,  # noqa: F811
    media,  # noqa: F811
    expire,
    monkeypatch,
    request,
    caplog,
    way,
    broker,
):
    if broker == "dead":
        request.getfixturevalue("failing_hook")
    with monkeypatch.context() as m:
        _no_done_mark(m)
        answer = publish(way)
    # акция есть — владельцу обычный ответ, черновик не освобождён
    assert answer == "published" if way == "telegram" else answer.status_code == 302
    assert tp.done_value("public", photo_draft) == "pending"
    assert "draft not settled: ConnectionError" in caplog.text
    expire()
    _assert_only_one(publish, media)


@after_commit
@WAYS
@pytest.mark.parametrize("expired", [False, True])
def test_silent_base_after_commit(
    publish,
    photo_draft,  # noqa: F811
    media,  # noqa: F811
    expire,
    failing_hook,  # noqa: F811
    monkeypatch,
    way,
    expired,
):
    with monkeypatch.context() as m:
        _silent_base(m)
        if way == "web":
            with pytest.raises(ConnectionError):
                publish(way)
        else:
            assert publish(way) == "error"
    # «неизвестно» — не «нет»: черновик сразу не освобождается
    assert tp.done_value("public", photo_draft) == "pending"
    if expired:
        expire()
    _assert_only_one(publish, media)


@WAYS
def test_claim_with_a_silent_base_publishes_nothing(publish, photo_draft, monkeypatch, way):  # noqa: F811
    """Прошлая попытка известна, база не отвечает: публиковать нельзя, но и запирать нечего."""
    tp.note_attempt("public", photo_draft, PromotionFactory.build().pk)
    with monkeypatch.context() as m:
        _silent_base(m)
        assert tp.claim("public", photo_draft) is False
    assert not Promotion.objects.exists()
    assert tp.done_value("public", photo_draft) is None
    publish(way)
    assert Promotion.objects.count() == 1


# --- акция не записана --------------------------------------------------------------------


@WAYS
@pytest.mark.parametrize("error", [RuntimeError, SystemExit])
def test_unsaved_promotion_frees_the_draft(
    publish,
    photo_draft,  # noqa: F811
    media,  # noqa: F811
    monkeypatch,
    way,
    error,
):
    def boom(*args, **kwargs):
        raise error("save")

    with monkeypatch.context() as m:
        m.setattr(Promotion, "save", boom)
        if way == "telegram" and error is RuntimeError:
            assert publish(way) == "error"
        else:
            with pytest.raises(error):
                publish(way)
    assert _files(media) == [] and not Promotion.objects.exists()
    assert tp.done_value("public", photo_draft) is None
    publish(way)  # тот же черновик публикуется сразу
    assert Promotion.objects.count() == 1


def test_three_outcomes(monkeypatch):
    saved, unsaved = PromotionFactory(), PromotionFactory.build()
    assert quick.drop_unpublished(saved, []) is True
    assert quick.drop_unpublished(unsaved, []) is False
    _silent_base(monkeypatch)
    assert quick.drop_unpublished(saved, []) is None
    assert quick.drop_unpublished(unsaved, []) is None


# --- значения, записанные прежним кодом ---------------------------------------------------


def test_old_pending_without_pk_is_busy_then_free(publish, photo_draft, expire):  # noqa: F811
    tp.cache.set(tp._done_key("public", photo_draft), "pending", tp.CLAIM_TTL)
    assert publish("telegram") == "busy"
    assert publish("web").status_code == 200
    assert not Promotion.objects.exists()
    expire()
    assert publish("telegram") == "published"


def test_old_ready_pk_is_read(publish, photo_draft):  # noqa: F811
    promo = PromotionFactory(status="active")
    tp.cache.set(tp._done_key("public", photo_draft), str(promo.pk), tp.DONE_TTL)
    assert publish("telegram") == "already"
    assert str(promo.pk) in publish("web").url


def test_attempt_outlives_the_draft():
    """Черновик, который ещё можно подтвердить, обязан помнить прошлую попытку."""
    assert tp.DONE_TTL >= tp.DRAFT_TTL > tp.CLAIM_TTL


# --- 33-BR: черновик подтверждён в Telegram, а веб-форма уже открыта -----------------------


def test_open_web_form_after_confirm_creates_no_second_promo(publish, photo_draft, media):  # noqa: F811
    """После ✅ черновика в кэше нет, но Save открытой формы несёт тот же `entwurf`."""
    assert publish("telegram") == "published"
    assert tp.load_draft("public", str(OWNER), photo_draft) is None
    _assert_only_one(publish, media)


def test_open_web_form_after_the_promo_was_deleted_still_saves(publish, photo_draft):  # noqa: F811
    """Подтверждённую акцию удалили — вести некуда, Save создаёт новую."""
    assert publish("telegram") == "published"
    Promotion.all_objects.all().delete()
    assert publish("web").status_code == 302
    assert Promotion.objects.count() == 1
