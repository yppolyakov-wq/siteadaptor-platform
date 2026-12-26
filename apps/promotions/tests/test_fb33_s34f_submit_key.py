"""FB-33 34f: повторная отправка быстрой акции — та же акция, а не вторая и не ошибка.

Без JS второй тап, обрыв связи и «Назад» шлют ту же форму ещё раз. Ключ страницы и отпечаток полей ведёт
механизм черновика Telegram (`telegram_promo.claim` / `note_attempt` / `settle`): те же данные — прежняя
акция, другие — новая. Redis лежит — обычная отправка."""

import re
import uuid
from unittest import mock

import pytest
from celery import Celery
from django.contrib.messages import get_messages
from django.core.cache.backends.locmem import LocMemCache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory

from apps.catalog.models import Product
from apps.promotions import quick, today, views
from apps.promotions import telegram_promo as tp
from apps.promotions.models import Promotion
from apps.promotions.tests.test_fb33_s33b2_quick_photos import (
    DATA,
    _files,
    _png,
    _shown,
    media,
    photo_draft,
    user,
)
from apps.promotions.tests.test_quick_assistant import _attach, _post, _tenant
from apps.promotions.tests.test_telegram_promo import tg
from apps.promotions.tests.test_today_wiring import _mhd_lot

__all__ = ["media", "photo_draft", "tg", "user"]  # фикстуры

pytestmark = pytest.mark.django_db

KEY = "AbCdEfGh_-123456"
FORM = {**DATA, "submit_key": KEY, "publish": "now"}


@pytest.fixture
def store(monkeypatch):
    cache = LocMemCache(f"s34f-{uuid.uuid4()}", {})
    monkeypatch.setattr(tp, "cache", cache)
    monkeypatch.setattr(today, "cache", cache)
    monkeypatch.setattr(tp, "SUBMIT_WAIT", 0.3, raising=False)
    monkeypatch.setattr(tp, "SUBMIT_STEP", 0.05, raising=False)
    return cache


@pytest.fixture
def send(store, user, media):  # noqa: F811
    tenant = _tenant(f"s34f-{uuid.uuid4().hex[:6]}")

    def run(files=None, **changed):
        return _post({**FORM, **changed}, user, tenant, files)

    run.tenant = tenant
    return run


def _goes_to(response, promo):
    assert response.status_code == 302, "акция есть — человек видит её, а не форму"
    assert str(promo.pk) in response.url and response.url.endswith("/fertig/")


# --- те же данные -------------------------------------------------------------------------


@pytest.mark.parametrize("publish", ["now", "draft"])
def test_same_form_twice_is_one_promotion(send, publish):
    first, second = send(publish=publish), send(publish=publish)
    promo = Promotion.objects.get()
    _goes_to(first, promo)
    _goes_to(second, promo)
    assert Product.objects.count() == 1
    assert promo.status == ("active" if publish == "now" else "draft")


def test_same_form_twice_with_a_ready_product(send):
    """Без ключа здесь получались две одинаковые акции (новый товар ловил повтор адресом)."""
    product = Product.objects.create(name={"de": "Brot"}, base_price=3)
    for _ in range(2):
        response = send(product=str(product.pk), new_category="")
    _goes_to(response, Promotion.objects.get())


def test_same_photos_twice_are_stored_once(send, media):  # noqa: F811
    for _ in range(2):
        response = send({"photo": [_png("a.png"), _png("b.png")]})
    promo = Promotion.objects.get()
    _goes_to(response, promo)
    assert len(_shown(promo)) == 2 and _files(media) == sorted(_shown(promo))


def test_new_csrf_token_is_still_the_same_form(send):
    """Токен меняется при входе заново, а данные те же."""
    send(csrfmiddlewaretoken="a" * 64)
    _goes_to(send(csrfmiddlewaretoken="b" * 64), Promotion.objects.get())


def test_used_suggestion_does_not_turn_the_repeat_into_an_error(send):
    """Первая отправка гасит подсказку дня: повтор получал «Vorschlag ist nicht mehr aktuell»."""
    send.tenant.site_config = {**send.tenant.site_config, "lots_enabled": True}
    send.tenant.save()
    _product, lot = _mhd_lot()
    form = {"vorschlag": f"mhd:{lot.pk}", "new_price": "", "old_price": "", "percent": "50"}
    send(**form)
    promo = Promotion.objects.get()
    today.dismiss(form["vorschlag"])
    with mock.patch.object(today, "resolve", return_value=None):  # лот уже распродан
        _goes_to(send(**form), promo)
    assert Promotion.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_repeat_after_a_killed_worker_finds_the_saved_promotion(send, monkeypatch):
    def stop(app, *args, **kwargs):
        raise SystemExit(1)

    with monkeypatch.context() as m:
        m.setattr(Celery, "send_task", stop)
        with pytest.raises(SystemExit):
            send()
    _goes_to(send(), Promotion.objects.get())


def test_repeat_when_the_done_mark_was_lost(send, store, monkeypatch):
    real = LocMemCache.set

    def no_done(self, key, value, *args, **kwargs):
        if key.startswith("tgpromo:done:"):
            raise ConnectionError("redis down")
        return real(self, key, value, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(LocMemCache, "set", no_done)
        send()
    _goes_to(send(), Promotion.objects.get())


# --- другие данные ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changed",
    [
        {"title": "Brötchen"},
        {"new_price": "1"},
        {"quantity": "5"},
        {"publish": "draft"},
        {"submit_key": "ZZZZZZZZZZZZZZZZ"},  # форма открыта заново — вторая такая же нужна
        {"files": {"photo": [_png("a.png")]}},
    ],
    ids=["title", "price", "quantity", "button", "page", "photo"],
)
def test_changed_form_is_a_new_promotion(send, changed):
    send()
    files = changed.get("files")
    response = send(files, **{k: v for k, v in changed.items() if k != "files"})
    assert response.status_code == 302 and Promotion.objects.count() == 2


@pytest.mark.parametrize("what", ["name", "size"])
def test_other_photo_is_a_new_promotion(send, what):
    first, second = _png("a.png"), _png("a.png")
    if what == "name":
        second.name = "b.png"
    else:
        second = SimpleUploadedFile("a.png", first.read() + b"\0" * 9, content_type="image/png")
        first.seek(0)
    send({"photo": [first]})
    send({"photo": [second]})
    assert Promotion.objects.count() == 2


def test_other_photo_with_the_same_name_and_size_is_a_new_promotion(send):
    """34-CR: телефон называет каждое фото «image.jpg»."""
    body = _png("image.png").read()
    for tail in (b"\0", b"\1"):
        send({"photo": [SimpleUploadedFile("image.png", body + tail, content_type="image/png")]})
    assert Promotion.objects.count() == 2


def test_deleted_promotion_is_not_shown_again(send):
    """Удалённую акцию экран «Fertig» не откроет (404) — та же форма публикует заново."""
    send()
    Promotion.objects.get().delete()
    _goes_to(send(), Promotion.objects.get())


# --- первая отправка ещё идёт --------------------------------------------------------------


def _token(send, **changed):
    """Метка, под которой идёт эта же отправка."""
    data = {"term": "week", "customer_response": "reserve", **FORM, **changed}
    req = RequestFactory().post("/promotions/schnell/", data)
    return tp.submit_token(req.POST, req.FILES)


def test_second_request_waits_for_the_first_and_shows_its_promotion(send, monkeypatch):
    token = _token(send)
    assert tp.claim("public", token)
    promo = Promotion.objects.create(title={"de": "Brot"}, promo_type="discount")
    monkeypatch.setattr(tp.time, "sleep", lambda s: tp.mark_done("public", token, promo.pk))
    _goes_to(send(), promo)
    assert Promotion.objects.count() == 1


def test_second_request_publishes_when_the_first_failed(send, monkeypatch):
    token = _token(send)
    assert tp.claim("public", token)
    monkeypatch.setattr(tp.time, "sleep", lambda s: tp.release("public", token))
    _goes_to(send(), Promotion.objects.get())


def test_first_request_takes_too_long(send, user):  # noqa: F811
    """Второй акции нет, и форма с потерянными фото не возвращается: к списку акций."""
    assert tp.claim("public", _token(send))
    req = RequestFactory().post(
        "/promotions/schnell/", {"term": "week", "customer_response": "reserve", **FORM}
    )
    response = views.promotion_quick(_attach(req, user, send.tenant))
    assert response.status_code == 302 and response.url == "/promotions/"
    # 34g: первая отправка могла и упасть — «сейчас сохраняется» было бы неправдой
    assert [str(m) for m in get_messages(req)] == [
        "Das Speichern dauert länger als sonst. Bitte prüfen Sie die Liste: Fehlt Ihre Aktion, "
        "senden Sie sie bitte noch einmal ab."
    ]
    assert not Promotion.objects.exists()


def test_only_one_request_of_a_business_waits(send, monkeypatch):
    """34-CR: ожидание держит воркер, а их три на все бизнесы. Второй ждущий — сразу «busy»."""
    first, other = _token(send), _token(send, title="Andere")
    assert tp.claim("public", first) and tp.claim("public", other)
    seen, waits = [], []

    def sleep(_seconds):
        waits.append(1)
        if len(waits) == 1:
            seen.extend([tp.claim_submit("public", first), tp.claim_submit("public", other)])
            seen.append(len(waits))

    monkeypatch.setattr(tp.time, "sleep", sleep)
    assert tp.claim_submit("public", first) == "busy"
    assert seen == ["busy", "busy", 1], "вложенные запросы не ждали"
    # ждавший ушёл — место свободно
    monkeypatch.setattr(tp.time, "sleep", lambda s: tp.release("public", other))
    assert tp.claim_submit("public", other) == "mine"


# --- отказ формы не запирает ---------------------------------------------------------------


def test_refused_form_keeps_the_key_and_can_be_sent_again(send):
    page = send(title="")
    assert page.status_code == 200 and f'name="submit_key" value="{KEY}"' in page.content.decode()
    _goes_to(send(), Promotion.objects.get())


def test_broken_photo_frees_the_same_form(send, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(quick, "save_photos", mock.Mock(side_effect=ValidationError("kaputt")))
        assert send({"photo": [_png()]}).status_code == 200
    _goes_to(send({"photo": [_png()]}), Promotion.objects.get())


@pytest.mark.parametrize("step", ["save_photos", "publish_built"])
def test_failed_save_frees_the_same_form(send, monkeypatch, step):
    """Хранилище фото или база: повтор публикует, а не отвечает «Wird gerade gespeichert …»."""
    with monkeypatch.context() as m:
        m.setattr(quick, step, mock.Mock(side_effect=RuntimeError("boom")))
        with pytest.raises(RuntimeError):
            send({"photo": [_png()]})
    _goes_to(send({"photo": [_png()]}), Promotion.objects.get())


# --- Redis, старая страница, сроки ----------------------------------------------------------


@pytest.mark.parametrize("dead", ["all", "set"])
def test_dead_cache_is_an_ordinary_submit(send, monkeypatch, dead):
    def down(*args, **kwargs):
        raise ConnectionError("redis down")

    for name in ("add", "get", "set", "delete") if dead == "all" else ("set",):
        monkeypatch.setattr(tp.cache, name, down)
    _goes_to(send(), Promotion.objects.get())


def test_dead_cache_still_shows_the_form_error(send, monkeypatch):
    for name in ("add", "get", "set", "delete"):
        monkeypatch.setattr(tp.cache, name, mock.Mock(side_effect=ConnectionError("redis down")))
    monkeypatch.setattr(quick, "save_photos", mock.Mock(side_effect=ValidationError("kaputt")))
    assert send({"photo": [_png()]}).status_code == 200


@pytest.mark.parametrize("key", ["", "kurz", "x" * 5000, "AbCdEfGh_-12345\n"])
def test_page_without_a_valid_key_works_as_before(send, key):
    product = Product.objects.create(name={"de": "Brot"}, base_price=3)
    for _ in range(2):
        assert send(submit_key=key, product=str(product.pk)).status_code == 302
    assert Promotion.objects.count() == 2


def test_the_submit_is_remembered_for_ten_minutes_the_draft_for_a_week(send, monkeypatch):
    kept = {}
    real = LocMemCache.set

    def spy(self, key, value, timeout=None, **kwargs):
        kept[key.split(":")[1]] = timeout
        return real(self, key, value, timeout, **kwargs)

    monkeypatch.setattr(LocMemCache, "set", spy)
    send()
    assert kept["attempt"] == kept["done"] == 10 * 60
    tp.note_attempt("public", KEY, "x")
    tp.mark_done("public", KEY, "x")
    assert kept["attempt"] == kept["done"] == 7 * 24 * 3600


def test_every_opened_page_has_its_own_key(send, user):  # noqa: F811
    def key():
        req = _attach(RequestFactory().get("/promotions/schnell/"), user, send.tenant)
        html = views.promotion_quick(req).content.decode()
        return re.search(r'name="submit_key" value="([^"]+)"', html).group(1)

    first, second = key(), key()
    assert first != second and tp.TOKEN_RE.match(first)


def test_back_button_brings_the_key_back(send):
    """«Назад» запрашивает страницу заново с новым ключом. Вживую — `scripts/s33_forms_stand.py` (8)."""
    script = send(title="").content.decode().split("<script>")[-1]
    assert "if (kept.submitKey) key.value = kept.submitKey;" in script
    assert "submitKey: key.value" in script


def test_telegram_draft_keeps_its_own_lock(tg, photo_draft, user):  # noqa: F811
    """Черновик Telegram — одна акция при любых правках в форме, как и до ключа."""
    form = {**FORM, "entwurf": photo_draft}
    _post(form, user, tg["tenant"])
    promo = Promotion.objects.get()
    _goes_to(_post({**form, "title": "Anders"}, user, tg["tenant"]), promo)
    assert Promotion.objects.count() == 1


# --- ✨ ------------------------------------------------------------------------------------


def test_step_buttons_leave_room_for_the_assistant_button(send):
    """Телефон: «Weiter» и кнопки шага 3 не под ✨. Вживую — `scripts/s33_forms_stand.py` (8)."""
    html = send(title="").content.decode()
    rows = re.findall(r'<div class="([^"]*)" data-quick-(?:nav|submit)', html)
    assert len(rows) == 2
    for classes in rows:
        assert {"pr-[4.5rem]", "md:pr-0"} <= set(classes.split())
