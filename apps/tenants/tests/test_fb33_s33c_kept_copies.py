"""FB-33 33c: бизнесу из быстрой регистрации уходят КОПИИ фото прошлой попытки (`kept`).

Подпись `photos_kept` живёт час, защита от повторной отправки — 10 минут (и своя у каждой CSRF-куки).
«Назад» после публикации приносит те же пути ещё раз: пока бизнес ссылался на сами `kept`, новое
фото стирало снимок живой акции, а без нового два бизнеса делили один файл."""

import io

import pytest
from celery import Celery
from django.conf import settings as dj_settings
from django.core import signing
from django.core.cache import cache
from django.core.cache.backends.locmem import LocMemCache
from django.core.files.storage import FileSystemStorage, default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from PIL import Image

from apps.core import ratelimit
from apps.core.tests.test_fb33_s30e_banner_slide_url import media
from apps.platform_bot import signup
from apps.promotions.models import Promotion
from apps.tenants import quickstart_views, tasks
from apps.tenants.models import Tenant
from apps.tenants.tests.test_quick_start import _clean_cache, _post, _post_data

__all__ = ["media", "_clean_cache"]  # фикстуры: своё хранилище; чистый кэш

pytestmark = pytest.mark.django_db

NAME = "Bäckerei Müller & Söhne"
UNREADABLE = "Das Foto konnte nicht gelesen werden."


class Boom(Exception):
    """Ошибка не про занятый адрес: записан ли бизнес — неизвестно."""


@pytest.fixture(autouse=True)
def _own_limits(monkeypatch, _clean_cache):  # noqa: F811
    monkeypatch.setattr(ratelimit, "cache", LocMemCache("rl-s33c", {}))
    ratelimit.cache.clear()


@pytest.fixture(autouse=True)
def queue(monkeypatch):
    """Аргументы `provision_quick`, ушедшие брокеру: (tenant_id, email, promo)."""
    sent = []

    def send(app, name, args=None, kwargs=None, **options):
        if name == tasks.provision_quick.name:
            sent.append(args)

    monkeypatch.setattr(Celery, "send_task", send)
    return sent


def _png(color="red"):
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), color).save(buf, "PNG")
    return SimpleUploadedFile("x.png", buf.getvalue(), content_type="image/png")


def _files(media):  # noqa: F811
    return sorted(str(p.relative_to(media)) for p in media.rglob("*") if p.is_file())


def _paths(refs):
    return [ref["path"] for ref in refs]


def _signed(response):
    html = response.content.decode()
    return html.split('name="photos_kept" value="', 1)[1].split('"', 1)[0]


def _start_fails(monkeypatch, error):
    """`start_quick_provisioning` бросает; → список фото, которые ему отдали."""
    given = []

    def start(**kwargs):
        given.append(kwargs["promo"].get("images"))
        raise error

    monkeypatch.setattr(quickstart_views, "start_quick_provisioning", start)
    return given


@pytest.fixture
def form(monkeypatch, media):  # noqa: F811
    """Форма после «адрес занят»: два фото уже на сервере, подпись — в скрытом поле."""
    with monkeypatch.context() as m:
        _start_fails(m, IntegrityError())
        data = {**_post_data(), "photo": [_png("red"), _png("blue")]}
        response = quickstart_views.quick_start(_post(data))
    assert len(_files(media)) == 2
    cache.clear()
    return {**_post_data(), "photos_kept": _signed(response)}


@pytest.fixture
def publish(queue, django_capture_on_commit_callbacks):
    """Отправить форму до конца → аргументы задачи нового бизнеса."""

    def run(data, csrf=""):
        request = _post(data)
        request.COOKIES[dj_settings.CSRF_COOKIE_NAME] = csrf
        before = len(queue)
        with django_capture_on_commit_callbacks(execute=True):
            response = quickstart_views.quick_start(request)
        assert response.status_code == 302, response.content.decode()[:500]
        [args] = queue[before:]
        return args

    return run


@pytest.fixture(params=["protection expired", "another csrf cookie"])
def back(request):
    """«Назад» и отправка той же формы, когда защита от повтора её уже не узнаёт."""

    def csrf():
        if request.param == "protection expired":
            cache.clear()
            return ""
        return "nach-der-anmeldung"

    return csrf


def _kept(form):
    return signing.loads(form["photos_kept"], salt=quickstart_views.KEPT_PHOTOS_SALT)


# --- «Назад» после публикации -------------------------------------------------------------


def test_new_photo_after_back_keeps_the_live_one(form, publish, back):
    live = publish(form)[2]["images"]
    assert len(live) == 2
    second = publish({**form, "photo": [_png("green")]}, back())[2]["images"]
    assert len(second) == 1
    assert all(default_storage.exists(p) for p in _paths(live + second))


def test_second_business_gets_its_own_files(form, publish, back):
    first, second = publish(form), publish(form, back())
    assert first[0] != second[0]
    one, two, kept = _paths(first[2]["images"]), _paths(second[2]["images"]), _paths(_kept(form))
    assert len(one) == len(two) == 2
    assert len({*one, *two, *kept}) == 6
    for original, copy in zip(kept, one, strict=True):  # порядок и содержимое прежние
        with default_storage.open(original) as a, default_storage.open(copy) as b:
            assert a.read() == b.read()
    assert [ref["is_primary"] for ref in second[2]["images"]] == [True, False]


def test_failed_first_promotion_of_the_second_business_spares_the_first(
    form, publish, back, monkeypatch
):
    """HIGH ревью 33-AR: `drop_unpublished` спрашивает только схему СВОЕГО бизнеса."""
    monkeypatch.setattr(tasks, "provision", lambda *a, **kw: "ok")

    def provision(args):
        Tenant.objects.filter(pk=args[0]).update(provisioning_status=Tenant.PROVISIONING_READY)
        return tasks.provision_quick_logic(*args)

    provision(publish(form))
    promo = Promotion.objects.get()
    shown = _paths(promo.images or promo.product.images)
    assert len(shown) == 2
    # Схемы в тестах общие — прячем строку: в схеме второго бизнеса акции первого нет.
    Promotion.all_objects.filter(pk=promo.pk).delete()

    second = publish(form, back())

    def boom(*args, **kwargs):
        raise Boom

    monkeypatch.setattr(Promotion, "save", boom)
    with pytest.raises(Boom):
        provision(second)
    assert all(default_storage.exists(p) for p in shown)
    assert not any(default_storage.exists(p) for p in _paths(second[2]["images"]))


# --- бизнес не создан ---------------------------------------------------------------------


def test_address_taken_removes_the_copies_and_returns_the_photos(form, media, monkeypatch):  # noqa: F811
    given = _start_fails(monkeypatch, IntegrityError())
    response = quickstart_views.quick_start(_post(form))
    kept = _paths(_kept(form))
    assert len(given[0]) == 2 and not set(_paths(given[0])) & set(kept)
    assert _files(media) == sorted(kept)
    # Прежняя подпись, а не новая: час хранения считается от первой попытки.
    assert _signed(response) == form["photos_kept"]


def test_unknown_error_keeps_the_copies(form, media, monkeypatch):  # noqa: F811
    given = _start_fails(monkeypatch, Boom())
    with pytest.raises(Boom):
        quickstart_views.quick_start(_post(form))
    assert _files(media) == sorted(_paths(_kept(form)) + _paths(given[0]))
    assert len(_files(media)) == 4


@pytest.mark.parametrize("broken", ["file is gone", "storage is full"])
def test_failed_copy_creates_no_business(form, media, monkeypatch, broken):  # noqa: F811
    refunded, given = [], _start_fails(monkeypatch, Boom())
    telegram = {"uid": 335, "lang": "de", "hits": [("tgplat-signup", "335")]}
    monkeypatch.setattr(quickstart_views, "_telegram_gate", lambda *a: telegram)
    monkeypatch.setattr(quickstart_views, "_refund", refunded.extend)
    if broken == "file is gone":
        default_storage.delete(_paths(_kept(form))[1])
    else:
        real, saves = FileSystemStorage._save, []

        def save(self, name, content):
            saves.append(name)
            if len(saves) == 2:
                raise OSError("no space")
            return real(self, name, content)

        monkeypatch.setattr(FileSystemStorage, "_save", save)
    left = _files(media)

    response = quickstart_views.quick_start(_post(form))

    assert given == [] and not Tenant.objects.filter(name=NAME).exists()
    html = response.content.decode()
    assert response.status_code == 200 and UNREADABLE in html
    assert 'name="photos_kept"' not in html  # иначе повтор упирался бы в тот же файл вечно
    assert _files(media) == left  # первая копия убрана
    assert {scope for scope, _ident in refunded} == {
        "quick-start",
        "quick-start-email",
        "quick-start-global",
        "tgplat-signup",
    }
    assert signup.cache.get(signup._pending_key(335)) is None


def test_telegram_refusal_leaves_no_file(form, media, monkeypatch):  # noqa: F811
    """Копии — только после ворот Telegram: до них отказ оставил бы лишние файлы."""
    monkeypatch.setattr(quickstart_views, "_telegram_gate", lambda *a: False)
    assert quickstart_views.quick_start(_post(form)).status_code == 200
    assert _files(media) == []


def test_signature_of_the_previous_code_is_not_read(form):
    """Подпись, выданная до 33c, указывает на файлы, которые бизнес уже мог получить."""
    old = signing.dumps(_kept(form), salt="quick-start-kept-photos", compress=True)
    assert quickstart_views._kept_photos(_post({**form, "photos_kept": old})) == []
    assert len(quickstart_views._kept_photos(_post(form))) == 2
