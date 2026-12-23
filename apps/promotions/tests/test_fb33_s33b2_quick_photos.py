"""FB-33 33b2: фото и товар быстрой акции живут и умирают вместе с акцией.

Три пути одной публикации: веб («Schnell-Aktion»), ✅ в Telegram, первая акция после регистрации.
- акция не записана → нет ни товара, ни категории, ни файлов, черновик Telegram снова свободен;
- акция записана, а ошибка пришла после коммита → файлы целы, черновик «готов», второй акции нет;
- база не ответила, записана ли акция → файлы целы (сирота дешевле битой акции)."""

import io
import logging

import pytest
from celery import Celery
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, OperationalError, connection, connections, transaction
from django.db.models import QuerySet
from PIL import Image

from apps.catalog.models import Category, Product
from apps.core.tests.test_fb33_s30e_banner_slide_url import media
from apps.promotions import limits, quick
from apps.promotions import telegram_promo as tp
from apps.promotions.models import Promotion
from apps.promotions.tests.factories import PromotionFactory
from apps.promotions.tests.test_quick_assistant import _post, _tenant
from apps.promotions.tests.test_telegram_promo import OWNER, _cb, _draft, tg
from apps.telegram import services
from apps.tenants import tasks
from apps.tenants.models import Tenant

__all__ = ["media", "tg"]  # фикстуры: своё хранилище; бот с черновиком в своём кэше

pytestmark = pytest.mark.django_db

DATA = {"title": "Brot", "new_price": "2", "old_price": "3", "new_category": "Brote"}


class Boom(Exception):
    """Исходная ошибка: наружу обязана выйти она, а не ошибка уборки."""


def _png(name="x.png"):
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(buf, "PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


def _files(media):
    return sorted(str(p.relative_to(media)) for p in media.rglob("*") if p.is_file())


def _shown(promo):
    """Файлы, на которые смотрит акция (свои или товара)."""
    refs = list(promo.images or []) + list(promo.product.images if promo.product_id else [])
    return [ref["path"] for ref in refs]


@pytest.fixture
def user(django_user_model, settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    return django_user_model.objects.create_user(
        username="s33b2", email="s33b2@test.de", password="pw12345678"
    )


@pytest.fixture
def photo_draft(tg, monkeypatch, media):
    """Черновик Telegram с двумя фото; скачивание — без сети."""
    monkeypatch.setattr(services, "download_file", lambda token, file_id: _png().read())
    token, _preview = _draft(tg)
    draft = tp.load_draft("public", str(OWNER), token)
    draft["photo_ids"] = ["P1", "P2"]
    tg["cache"].set(tp._draft_key("public", str(OWNER), token), draft, 600)
    return token


@pytest.fixture
def signup(monkeypatch, media):
    """Бизнес после `provision`: схема не создаётся, таблицы приложений в тестах лежат в `public`."""
    monkeypatch.setattr(tasks, "provision", lambda *a, **kw: "ok")
    tenant = _tenant("s33b2-neu")
    Tenant.objects.filter(pk=tenant.pk).update(provisioning_status=Tenant.PROVISIONING_READY)
    images = quick.save_photos([_png(), _png()])
    promo = {**DATA, "term": "week", "customer_response": "reserve", "images": images}
    return lambda: tasks.provision_quick_logic(tenant.pk, "neu@test.de", promo)


@pytest.fixture
def failing_hook(monkeypatch):
    """Ошибка ПОСЛЕ коммита: брокер мёртв, а колбэки к ошибке нетерпимы (как до 33b1)."""
    db = connections["default"]  # не прокси: test_connection_patch_guard
    real = db.on_commit

    def dead(app, *args, **kwargs):
        raise ConnectionError("broker down")

    monkeypatch.setattr(db, "on_commit", lambda func, robust=False: real(func))
    monkeypatch.setattr(Celery, "send_task", dead)


def _break(monkeypatch, step):
    """Сбой записи акции — на самом `save()` или на активации, когда строка уже вставлена."""

    def boom(*args, **kwargs):
        raise Boom(step)

    if step == "save":
        monkeypatch.setattr(Promotion, "save", boom)
    else:
        monkeypatch.setattr(limits, "activate", boom)


def _assert_nothing_left(media):
    assert not Promotion.objects.exists()
    assert not Product.objects.exists()
    assert not Category.objects.exists()
    assert _files(media) == []


# --- акция не записана: не остаётся ничего -----------------------------------------------


@pytest.mark.parametrize("step", ["save", "activate"])
def test_web_failure_leaves_nothing(user, media, monkeypatch, step):
    _break(monkeypatch, step)
    with pytest.raises(Boom):
        _post(DATA, user, _tenant("s33b2"), {"photo": [_png(), _png()]})
    _assert_nothing_left(media)


@pytest.mark.parametrize("step", ["save", "activate"])
def test_signup_failure_leaves_nothing(signup, media, monkeypatch, step):
    assert len(_files(media)) == 2
    _break(monkeypatch, step)
    with pytest.raises(Boom):
        signup()
    _assert_nothing_left(media)


def test_telegram_failure_leaves_nothing(tg, photo_draft, media, monkeypatch):  # noqa: F811
    _break(monkeypatch, "save")
    assert _cb(tg, f"tp:ok:{photo_draft}") == "error"
    _assert_nothing_left(media)
    assert tp.done_value("public", photo_draft) is None  # можно повторить


# --- сбой уборки не мешает остальному ----------------------------------------------------


@pytest.fixture
def first_file_stuck(monkeypatch):
    """Хранилище не отдаёт на удаление первый файл."""
    real, stuck = FileSystemStorage.delete, []

    def delete(self, name):
        if not stuck:
            stuck.append(name)
        if name == stuck[0]:
            raise OSError("storage")
        real(self, name)

    monkeypatch.setattr(FileSystemStorage, "delete", delete)
    return stuck


def _logged_stuck(caplog, stuck):
    return [
        r
        for r in caplog.records
        if r.levelno == logging.ERROR and r.exc_info and stuck[0] in r.getMessage()
    ]


def test_web_cleanup_failure_keeps_the_error_and_frees_the_draft(
    tg,  # noqa: F811
    photo_draft,
    user,
    media,
    monkeypatch,
    first_file_stuck,
    caplog,
):
    _break(monkeypatch, "save")
    with pytest.raises(Boom):
        _post({**DATA, "entwurf": photo_draft}, user, tg["tenant"])
    assert _files(media) == first_file_stuck  # второй файл убран
    assert tp.done_value("public", photo_draft) is None
    assert _logged_stuck(caplog, first_file_stuck)


def test_telegram_cleanup_failure_keeps_the_error_and_frees_the_draft(
    tg,  # noqa: F811
    photo_draft,
    media,
    monkeypatch,
    first_file_stuck,
    caplog,
):
    _break(monkeypatch, "save")
    assert _cb(tg, f"tp:ok:{photo_draft}") == "error"
    assert _files(media) == first_file_stuck
    assert tp.done_value("public", photo_draft) is None
    assert _logged_stuck(caplog, first_file_stuck)
    assert "confirm failed: Boom" in caplog.text


def test_refused_upload_reports_its_own_error(media, first_file_stuck, caplog):
    """Третий файл — не картинка: владелец видит отказ, а не сбой хранилища при уборке первых двух."""
    broken = SimpleUploadedFile("x.png", b"kein Bild", content_type="image/png")
    with pytest.raises(ValidationError):
        quick.save_photos([_png(), _png(), broken])
    assert _files(media) == first_file_stuck
    assert _logged_stuck(caplog, first_file_stuck)


# --- вопрос к базе ----------------------------------------------------------------------


@pytest.fixture
def stored(media):
    return {"path": default_storage.save("promotions/s33b2.jpg", ContentFile(b"x"))}


def test_database_without_an_answer_keeps_the_files(stored, caplog):
    promo = PromotionFactory.build()
    with pytest.raises(DatabaseError, match="gibt_es_nicht"), transaction.atomic():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 FROM gibt_es_nicht")
        except DatabaseError:
            caplog.clear()
            assert quick.drop_unpublished(promo, [stored]) is False
            raise
    assert default_storage.exists(stored["path"])
    [record] = [r for r in caplog.records if r.name == "apps.promotions.quick"]
    assert record.levelno == logging.ERROR and stored["path"] in record.getMessage()


def test_only_this_question_unanswered_keeps_the_files(stored, monkeypatch):
    """Соединение ожило к моменту уборки: удаление сработало бы, поэтому решает сам вопрос."""

    def lost(*args, **kwargs):
        raise OperationalError("server closed the connection")

    with monkeypatch.context() as m:
        m.setattr(QuerySet, "exists", lost)
        assert quick.drop_unpublished(PromotionFactory.build(), [stored]) is False
    assert default_storage.exists(stored["path"])


def test_answer_decides_about_the_files(stored):
    saved = PromotionFactory()
    assert quick.drop_unpublished(saved, [stored]) is True
    assert default_storage.exists(stored["path"])
    assert quick.drop_unpublished(PromotionFactory.build(), [stored]) is False
    assert not default_storage.exists(stored["path"])


# --- ошибка после коммита: акция есть -----------------------------------------------------


def _assert_published_once(media):
    promo = Promotion.objects.get()
    assert promo.status == "active"
    assert len(_shown(promo)) == 2 and _files(media) == sorted(_shown(promo))
    return promo


@pytest.mark.django_db(transaction=True)
def test_web_error_after_commit(tg, photo_draft, user, media, failing_hook, caplog):  # noqa: F811
    response = _post({**DATA, "entwurf": photo_draft}, user, tg["tenant"])
    promo = _assert_published_once(media)
    assert response.status_code == 302 and str(promo.pk) in response.url
    assert "ConnectionError" in caplog.text
    assert tp.done_value("public", photo_draft) == str(promo.pk)
    assert _cb(tg, f"tp:ok:{photo_draft}") == "already"
    assert Promotion.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_telegram_error_after_commit(tg, photo_draft, media, failing_hook, caplog):  # noqa: F811
    assert _cb(tg, f"tp:ok:{photo_draft}") == "published"
    _assert_published_once(media)
    assert "✅ Live" in tg["sent"][-1]["text"]
    assert "ConnectionError" in caplog.text
    assert _cb(tg, f"tp:ok:{photo_draft}") == "already"
    assert Promotion.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_signup_error_after_commit(signup, media, failing_hook, caplog):
    """Акция есть → страница ожидания ведёт к ней, а не в ассистент за второй такой же."""
    pk = signup()
    assert _assert_published_once(media).pk == pk
    assert "ConnectionError" in caplog.text
