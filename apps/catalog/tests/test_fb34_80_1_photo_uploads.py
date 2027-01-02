"""FB-34.80.1-rest: непринятое фото названо с причиной на всех формах — лента группы, событие и тур,
услуга, вариант товара. Один разбор (`images.take_photos`), до 20 МБ уменьшаем сами."""

import io
import re

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from PIL import Image

from apps.booking import views as booking_views
from apps.catalog import images
from apps.catalog import views as catalog_views
from apps.catalog.tests import test_fb33_s33e1_photo_order as s33e1
from apps.community import services as community
from apps.community import views as community_views
from apps.community.models import FeedPost
from apps.community.tests import test_community as feed
from apps.core.tests.test_fb33_s30e_banner_slide_url import media
from apps.events import views as event_views

__all__ = ["media"]  # фикстура: своё хранилище на тест
pytestmark = pytest.mark.django_db


def _jpg(name="ok.jpg", size=(20, 20), **save):
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, format="JPEG", **save)
    return SimpleUploadedFile(name, out.getvalue(), content_type="image/jpeg")


def _bad(name="kaputt.jpg"):
    return SimpleUploadedFile(name, b"kein bild", content_type="image/jpeg")


def _texts(request):
    return " ".join(str(m) for m in request._messages)


@pytest.fixture
def broken_storage(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise OSError("s3 geheim")

    monkeypatch.setattr(images.default_storage, "save", _boom)


# --- общий разбор ---------------------------------------------------------------------------


def test_batch_keeps_the_good_ones_and_names_the_rest(media):
    files = [_jpg(), _bad(), _jpg("zwei.jpg"), _jpg("drei.jpg")]
    refs, lost = images.save_photos(files, folder="events", max_count=3)
    assert len(refs) == 2
    assert [name for name, _why in lost] == ["kaputt.jpg", "drei.jpg"]
    assert "3" in lost[1][1] and all(why for _name, why in lost)


def test_storage_failure_is_told_and_logged(media, broken_storage, caplog):
    refs, lost = images.save_photos([_jpg()], folder="events", max_count=3)
    assert refs == [] and "gespeichert" in lost[0][1] and "geheim" not in lost[0][1]
    assert connection.schema_name in caplog.text and "s3 geheim" in caplog.text


def test_five_to_twenty_megabytes_are_still_shrunk(media):
    """Кабинет такие снимки уменьшал и раньше (FB-18b) — разбор этого не отнимает."""
    big = _jpg("gross.jpg")
    big = SimpleUploadedFile("gross.jpg", big.read() + b"\0" * (6 * 1024 * 1024))
    refs, lost = images.save_photos([big], folder="events", max_count=3)
    assert len(refs) == 1 and not lost


# --- лента группы ---------------------------------------------------------------------------


def _space():
    event, customer = feed._event(), feed._customer()
    feed._ticket(event, customer)
    return community.space_for_event(event), customer


def _publish(space, customer, **data):
    request = feed._request("post", data=data, customer=customer)
    community_views.space_post(request, pk=space.pk)
    return _texts(request)


def test_group_post_says_which_photo_is_missing(media):
    space, customer = _space()
    text = _publish(space, customer, body="Hallo", photos=[_jpg(), _bad()])
    post = FeedPost.objects.get()
    assert post.body == "Hallo" and len(post.images) == 1
    assert "1 von 2" in text and "kaputt.jpg" in text


def test_group_photo_without_text_does_not_vanish_silently(media):
    space, customer = _space()
    text = _publish(space, customer, body=" ", photos=[_bad()])
    assert not FeedPost.objects.exists()
    assert "kaputt.jpg" in text and "nicht veröffentlicht" in text


def test_group_photo_over_the_limit_is_named(media):
    space, customer = _space()
    files = [_jpg(f"{i}.jpg") for i in range(community.MAX_IMAGES + 1)]
    text = _publish(space, customer, body="x", photos=files)
    assert len(FeedPost.objects.get().images) == community.MAX_IMAGES
    assert f"{community.MAX_IMAGES}.jpg" in text


def test_group_photo_carries_no_location(media):
    """Фото участника видят все в группе: координаты съёмки из него убираем, как у заявки."""
    exif = Image.Exif()
    exif[0x010E] = "GEHEIM"
    space, customer = _space()
    _publish(space, customer, body="x", photos=[_jpg(exif=exif)])
    assert b"GEHEIM" in _jpg(exif=exif).read()
    stored = media / FeedPost.objects.get().images[0]["path"]
    assert b"GEHEIM" not in stored.read_bytes()


# --- событие и тур --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "make,add",
    [
        (s33e1._event, event_views._add_event_photos),
        (s33e1._tour, event_views._add_tour_photos),
    ],
)
def test_event_and_tour_name_the_missing_photo(media, make, add):
    obj = make(images=[])
    note = add(obj, [_jpg(), _bad()])
    obj.refresh_from_db()
    assert len(obj.images) == 1 and "1 von 2" in note and "kaputt.jpg" in note
    assert add(obj, [_jpg()]) == "" and add(obj, []) == ""


def test_full_gallery_is_told(media):
    refs = [s33e1._ref(str(i), primary=not i) for i in range(23)]
    event = s33e1._event(images=refs)
    note = event_views._add_event_photos(event, [_jpg(), _jpg("zuviel.jpg")])
    event.refresh_from_db()
    assert len(event.images) == 24 and "zuviel.jpg" in note and "24" in note


# --- одно фото: услуга, вариант -------------------------------------------------------------


@pytest.mark.parametrize(
    "load", [booking_views._uploaded_image_ref, catalog_views._uploaded_variant_image]
)
def test_single_photo_is_named(media, load):
    request = s33e1._post({"image": _bad()})
    assert load(request) is None and "kaputt.jpg" in _texts(request)
    request = s33e1._post({"image": _jpg()})
    assert load(request)["url"] and not _texts(request)
    assert load(s33e1._post({})) is None


@pytest.mark.parametrize(
    "load", [booking_views._uploaded_image_ref, catalog_views._uploaded_variant_image]
)
def test_single_photo_survives_a_storage_failure(media, broken_storage, load):
    request = s33e1._post({"image": _jpg()})
    assert load(request) is None and "ok.jpg" in _texts(request)


def test_blog_cover_is_named(media):
    request = s33e1._post({"cover": _bad()})
    assert event_views._uploaded_cover(request) == {} and "kaputt.jpg" in _texts(request)


# --- ревью: верная причина и предел работы сервера -------------------------------------------


def _huge(name="riesig.webp", side=(8000, 7000)):
    """Лёгкий файл, который раскрывается в десятки мегапикселей."""
    out = io.BytesIO()
    Image.new("L", side).save(out, format="PNG")
    return SimpleUploadedFile(name, out.getvalue(), content_type="image/png")


def test_pixels_of_one_request_are_limited(media, monkeypatch):
    """Чужие фото перекодируются: шесть лёгких файлов по 56 Мпикс заняли бы воркер на полминуты."""
    done = []

    def _count(uploaded, **_k):  # раскрывается здесь: после уменьшения кадр уже мелкий
        done.append(images._pixels(uploaded))
        return _jpg("x.jpg")

    monkeypatch.setattr(images, "shrink_large_photo", _count)
    monkeypatch.setattr(images, "save_product_image", lambda f, **_k: {"url": "/x"})
    files = [_huge(f"{i}.png") for i in range(6)]
    refs, lost = images.save_photos(files, folder="community", max_count=6, strip=True)
    assert 0 < sum(done) <= images.MAX_REQUEST_PIXELS and len(refs) + len(lost) == 6
    assert lost and "zusammen" in lost[0][1]
    phone = [_huge(f"{i}.png", side=(4000, 3000)) for i in range(6)]
    assert not images.save_photos(phone, folder="community", max_count=6, strip=True)[1]


def test_public_request_shares_the_pixel_limit(monkeypatch):
    from apps.jobs import services

    monkeypatch.setattr(images, "strip_metadata", lambda f, fmt: SimpleUploadedFile("x", b"x"))
    lost = services.prepare_photos([_huge(f"{i}.png") for i in range(5)])[1]
    assert lost and "zusammen" in lost[0][1]


def _heavy(name="handy.jpg", mb=8, size=(4032, 3024)):
    """Снимок с телефона: 12 Мпикс, лежит боком (EXIF 6), с координатами, весит `mb` МБ."""
    exif = Image.Exif()
    exif[0x0112] = 6
    exif.get_ifd(0x8825).update({1: "N", 2: (51.0, 10.0, 0.0)})
    exif[0x010E] = "GEHEIM"
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, format="JPEG", exif=exif, comment=b"GEHEIM")
    raw = out.getvalue()
    return SimpleUploadedFile(name, raw + b"\0" * (mb * 1024 * 1024 - len(raw)))


def test_phone_photo_is_shrunk_upright_and_anonymous():
    """Решение владельца 2027-01-02: 5–20 МБ берём и уменьшаем сами."""
    clean = images.clean_photo(_heavy())
    assert clean.size < images.MAX_IMAGE_BYTES
    assert b"GEHEIM" not in clean.read()
    clean.seek(0)
    with Image.open(clean) as img:
        assert img.size == (1920, 2560) and not img.getexif()


def test_light_photo_with_long_side_is_shrunk_too():
    light = _jpg("lang.jpg", size=(5000, 1000))
    with Image.open(images.clean_photo(light)) as img:
        assert img.size == (2560, 512)
    with Image.open(images.clean_photo(_jpg("klein.jpg", size=(640, 480)))) as img:
        assert img.size == (640, 480)


def test_heavy_broken_file_is_not_called_too_large():
    broken = SimpleUploadedFile("kaputt.jpg", b"x" * (8 * 1024 * 1024))
    with pytest.raises(images.ValidationError) as caught:
        images.clean_photo(broken)
    assert "MB" not in caught.value.messages[0]


def test_photo_over_twenty_megabytes_names_the_limit():
    with pytest.raises(images.ValidationError) as caught:
        images.clean_photo(_heavy(mb=21, size=(40, 30)))
    assert "20 MB" in caught.value.messages[0]


def _scans(n):
    """Прогрессивный JPEG, у которого последний скан повторён `n` раз: по сотне байт на проход."""
    out = io.BytesIO()
    Image.new("L", (64, 64), 128).save(out, format="JPEG", progressive=True)
    raw = out.getvalue()
    last = raw.rindex(b"\xff\xda")
    return SimpleUploadedFile("scan.jpg", raw[:-2] + raw[last:-2] * n + b"\xff\xd9")


@pytest.mark.parametrize(
    "check", [images.validate_image, images.clean_photo, images.save_product_image]
)
def test_jpeg_with_thousands_of_scans_is_refused_before_decoding(media, monkeypatch, check):
    """Ревью HIGH: лёгкий файл с тысячей проходов занимал воркер на полминуты."""
    bomb = _scans(1000)
    assert images.validate_image(_scans(0)) == "JPEG"
    monkeypatch.setattr(Image.Image, "save", lambda *_a, **_k: pytest.fail("раскрыт"))
    with pytest.raises(images.ValidationError):
        check(bomb)


@pytest.mark.parametrize("heavy", [False, True])
def test_shrinking_keeps_the_colour_profile(heavy):
    from PIL import ImageCms

    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    raw = _jpg("farbe.jpg", size=(3000, 2000), icc_profile=icc).read()
    raw += b"\0" * (6 * 1024 * 1024) if heavy else b""
    with Image.open(images.clean_photo(SimpleUploadedFile("farbe.jpg", raw))) as img:
        assert img.size[0] == 2560 and img.info.get("icc_profile") == icc


def test_sixteen_bit_and_noisy_photos_are_shrunk(media):
    import os

    grey = Image.frombytes("I;16", (2700, 1100), os.urandom(2700 * 1100 * 2))
    noisy = Image.frombytes("RGBA", (1600, 1500), os.urandom(1600 * 1500 * 4))
    for n, img in enumerate((grey, noisy)):
        out = io.BytesIO()
        img.save(out, format="PNG")
        assert out.tell() > images.MAX_IMAGE_BYTES
        refs, lost = images.save_photos(
            [SimpleUploadedFile(f"{n}.png", out.getvalue())],
            folder="community",
            max_count=1,
            strip=True,
        )
        assert refs and not lost, lost


def test_refused_files_do_not_use_up_the_limit():
    from apps.jobs import services

    broken = [SimpleUploadedFile(f"b{i}.jpg", b"x" * (19 * 1024 * 1024)) for i in range(2)]
    heavy = _heavy("zu-gross.jpg", mb=21)
    ready, lost = services.prepare_photos([*broken, heavy, _heavy("gut.jpg", mb=15)])
    assert [name for name, _f in ready] == ["gut.jpg"]
    assert "20 MB" in dict(lost)["zu-gross.jpg"]


def test_decompression_bomb_is_called_too_many_pixels():
    with pytest.raises(images.ValidationError) as caught:
        images.clean_photo(_huge(side=(15000, 13000)))
    assert "Bildpunkte" in caught.value.messages[0]


def test_weight_of_one_request_is_limited(monkeypatch):
    """Сумма меньше предела тела в Caddy — отказ говорим мы, а не пустая страница 413."""
    from apps.jobs import services

    files = [_heavy(f"{i}.jpg", mb=15, size=(40, 30)) for i in range(3)] + [_jpg("klein.jpg")]
    ready, lost = services.prepare_photos(files)
    assert [name for name, _f in ready] == ["0.jpg", "1.jpg", "klein.jpg"]
    assert lost[0][0] == "2.jpg" and "zusammen" in lost[0][1]
    caddy = (settings.BASE_DIR / "caddy/Caddyfile").read_text(encoding="utf-8")
    limits = [int(mb) for mb in re.findall(r"max_size (\d+)MB", caddy)]
    assert limits and images.MAX_REQUEST_BYTES < min(limits) * 1_000_000 - 2_000_000


def test_too_many_pixels_are_named_without_a_trace(media, caplog):
    with pytest.raises(images.ValidationError) as caught:
        images.clean_photo(_huge(side=(9000, 9000)))
    assert "Bildpunkte" in caught.value.messages[0] and not caplog.records


def test_reason_names_the_real_size_limit(media):
    big = SimpleUploadedFile("gross.jpg", _jpg().read() + b"\0" * (21 * 1024 * 1024))
    request = s33e1._post({"image": big})
    assert booking_views._uploaded_image_ref(request) is None
    assert "20 MB" in _texts(request) and "5 MB" not in _texts(request)


def test_batch_limit_is_not_called_the_gallery_limit(media):
    event = s33e1._event(images=[])
    note = event_views._add_event_photos(event, [_jpg(f"{i}.jpg") for i in range(13)])
    assert "12 Fotos auf einmal" in note and len(event.images) == 12


def test_group_photos_keep_their_order(media):
    refs = images.save_photos([_jpg(), _jpg()], folder="community", max_count=6, strip=True)[0]
    assert [ref["sort_order"] for ref in refs] == [0, 1]


def test_chat_takes_no_photos(media):
    space, customer = _space()
    _publish(space, customer, kind="message", body="Hallo", photos=[_jpg()])
    assert FeedPost.objects.get().images == []


def test_many_photo_posts_keep_the_text(media, monkeypatch):
    monkeypatch.setattr(community_views, "RL_PHOTO_LIMIT", 0)
    space, customer = _space()
    text = _publish(space, customer, body="Hallo", photos=[_jpg()])
    assert FeedPost.objects.get().body == "Hallo" and "ok.jpg" in text


@pytest.mark.parametrize("place", ["product", "promotion"])
def test_storage_failure_keeps_the_other_photos(media, monkeypatch, place):
    from apps.catalog.tests.factories import ProductFactory
    from apps.promotions import views as promo_views
    from apps.promotions.tests.factories import PromotionFactory

    make, handle = {
        "product": (ProductFactory, catalog_views._handle_uploads),
        "promotion": (PromotionFactory, promo_views._handle_promo_uploads),
    }[place]
    real, calls = images.default_storage.save, []

    def _second_fails(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("s3")
        return real(*args, **kwargs)

    monkeypatch.setattr(images.default_storage, "save", _second_fails)
    obj, request = make(images=[]), s33e1._post({"images": [_jpg(), _jpg("zwei.jpg")]})
    handle(request, obj)
    obj.refresh_from_db()
    assert [i["is_primary"] for i in obj.images] == [True] and "zwei.jpg" in _texts(request)
