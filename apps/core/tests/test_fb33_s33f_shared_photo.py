"""FB-33 33f: файл фото удаляется, только если им больше никто не пользуется.

Одно фото живёт в нескольких местах: выбрано из «Medien» в баннер или блок, стоит в черновике сайта или
поста, скопировано датой серии, слиянием товаров, повтором акции. Удаление в одном месте не ломает
остальные; последнее удаление файл убирает. Не ответила база — файл остаётся."""

import uuid
from datetime import timedelta

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import DatabaseError, connections, transaction
from django.test import TestCase
from django.utils import timezone

from apps.catalog import images, merge
from apps.catalog.tests.factories import ProductFactory
from apps.core import banners, config_migration, media_registry
from apps.core.models import AssistantChange, ContentPage, MediaAsset
from apps.core.tests.test_fb33_s30e_banner_slide_url import media
from apps.events import services as event_services
from apps.events.models import Event
from apps.promotions import tasks as promo_tasks
from apps.promotions.tests.factories import PromotionFactory
from apps.publishing.models import SocialPost
from apps.tenants.models import SiteConfigSnapshot, Tenant
from apps.tenants.tests.factories import TenantFactory

__all__ = ["media"]  # фикстура: своё хранилище на тест
pytestmark = pytest.mark.django_db


def _ref(folder="products"):
    path = default_storage.save(f"{folder}/{uuid.uuid4().hex}.jpg", ContentFile(b"x"))
    MediaAsset.objects.create(path=path, url=f"/media/{path}", folder=folder)
    return {"id": "a", "url": f"/media/{path}", "path": path, "is_primary": True}


def _remove(obj):
    """Кнопка «удалить фото» любой галереи: блокировка, запись, файл — после коммита."""
    with TestCase.captureOnCommitCallbacks(execute=True), transaction.atomic():
        row = type(obj)._default_manager.select_for_update().get(pk=obj.pk)
        row.images = images.gallery_remove(row.images, "a")
        row.save(update_fields=["images"])


def _drop_banner(banner):
    with TestCase.captureOnCommitCallbacks(execute=True):
        banners.delete(TenantFactory(), banner)


def _alive(ref):
    file, row = (
        default_storage.exists(ref["path"]),
        MediaAsset.objects.filter(path=ref["path"]).exists(),
    )
    assert file == row, "файл и строка «Medien» — вместе"
    return file


def _banner(ref):
    return banners.create({"title": "B", "image": {"url": ref["url"]}})  # выбор из «Medien»: адрес


def _site(**config):
    return lambda ref: TenantFactory(site_config=_fill(config, ref["url"]))


def _fill(value, url):
    if isinstance(value, dict):
        return {k: _fill(v, url) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, url) for v in value]
    return url if value == "URL" else value


def _trash(ref):
    product = ProductFactory(images=[ref])
    product.delete()  # корзина: товар возвращают вместе с фото
    return product


USERS = {
    "banner": _banner,
    "slide": _site(heroes=[{"image": "URL"}]),
    "block": _site(sections=[{"key": "image", "data": {"url": "URL"}}]),
    "draft": _site(_draft={"sections": [{"key": "image", "data": {"url": "URL"}}]}),
    "logo": lambda ref: TenantFactory(logo_url=ref["url"]),
    "post": lambda ref: SocialPost.objects.create(text="x", image={"url": ref["url"]}),
    "page_text": lambda ref: ContentPage.objects.create(
        slug="v", title="V", body=f'<img src="https://s3.example/b/{ref["path"]}?X-Sig=1">'
    ),
    "product_text": lambda ref: ProductFactory(description={"de": f'<img src="{ref["url"]}">'}),
    "trash": _trash,
}


@pytest.mark.parametrize("name", USERS)
def test_shared_photo_survives_and_the_last_removal_deletes_it(media, name):
    ref = _ref()
    product = ProductFactory(images=[ref])
    other = USERS[name](ref)
    _remove(product)
    assert _alive(ref)
    type(other)._base_manager.filter(pk=other.pk).delete()
    images.delete_stored_image(ref)
    assert not _alive(ref)


def test_the_only_user_removes_the_file(media):
    ref = _ref()
    _remove(ProductFactory(images=[ref]))
    assert not _alive(ref)


def test_series_date_keeps_the_photo_of_the_other_dates(media):
    ref = _ref("events")
    source = Event.objects.create(title="Lesung", starts_at=timezone.now(), images=[ref])
    dates = [source, *event_services.create_series(source, interval="weekly", count=2)]
    for event in dates[:-1]:
        _remove(event)
        assert _alive(ref)
    _remove(dates[-1])
    assert not _alive(ref)


def test_merged_variant_keeps_the_photo_of_the_product(media):
    ref = _ref()
    other = ProductFactory(images=[ref])
    main = ProductFactory()
    assert merge.merge_products(main, [other])[0] == 1
    _remove(main.variants.get())
    assert _alive(ref)
    _remove(other)
    assert not _alive(ref)


def test_recurring_promotion_keeps_the_photo_of_the_heir(media):
    ref, now = _ref("promotions"), timezone.now()
    promo = PromotionFactory(
        status="ended",
        recurrence="weekly",
        images=[ref],
        starts_at=now - timedelta(days=2),
        ends_at=now - timedelta(days=1),
    )
    heir = promo_tasks._spawn_recurrence(promo, now)
    _remove(promo)
    assert _alive(ref)
    _remove(heir)
    assert not _alive(ref)


def test_unknown_answer_keeps_the_file(media, monkeypatch, caplog):
    ref = _ref()
    product = ProductFactory(images=[ref])

    def down(path):
        raise DatabaseError("gone")

    monkeypatch.setattr(media_registry, "is_path_used", down)
    _remove(product)
    assert _alive(ref) and ref["path"] in caplog.text


def test_schema_without_a_business_row_keeps_the_file(media, monkeypatch, caplog):
    """`site_config` не прочитать — занят ли файл, неизвестно (HIGH-5)."""
    ref = _ref()
    monkeypatch.setattr(connections["default"], "schema_name", "t_gone")
    images.delete_stored_image(ref)
    assert _alive(ref) and "t_gone" in caplog.text


def test_own_business_is_read_fresh_by_schema(media, monkeypatch):
    ref = _ref()
    tenant = TenantFactory()
    Tenant.objects.filter(pk=tenant.pk).update(site_config={"hero_image": ref["url"]})
    monkeypatch.setattr(connections["default"], "schema_name", tenant.schema_name)
    images.delete_stored_image(ref)
    assert _alive(ref)


def test_banner_and_library_ask_the_same_question(media):
    ref = _ref("hero")
    banner = banners.create({"title": "A", "image": ref})
    product = ProductFactory(images=[ref])
    _drop_banner(banner)
    asset = MediaAsset.objects.get(path=ref["path"])
    assert media_registry.delete_unused(asset) is False and _alive(ref)
    _remove(product)
    assert not _alive(ref)
    last = _ref("hero")
    _drop_banner(banners.create({"title": "A", "image": last}))
    assert not _alive(last), "MEDIUM-9: строка реестра уходит с файлом баннера"


def test_library_keeps_the_file_when_the_row_stays(media, monkeypatch):
    ref = _ref()
    asset = MediaAsset.objects.get(path=ref["path"])

    def down(*args, **kwargs):
        raise DatabaseError("gone")

    monkeypatch.setattr("django.db.models.query.QuerySet.delete", down)
    monkeypatch.setattr(MediaAsset, "delete", down)
    assert media_registry.delete_unused(asset) is False
    assert default_storage.exists(ref["path"])


def test_only_a_snapshot_that_can_be_restored_holds_the_file(media):
    ref = _ref()
    tenant = TenantFactory(site_config={"a": 1})
    tenant.refresh_from_db()
    snap = SiteConfigSnapshot.objects.create(
        tenant=tenant,
        reason="x",
        before={"hero_image": ref["url"]},
        after_hash=config_migration.config_hash(tenant.site_config),
    )
    images.delete_stored_image(ref)
    assert _alive(ref)
    SiteConfigSnapshot.objects.filter(pk=snap.pk).update(after_hash="other")  # откат невозможен
    images.delete_stored_image(ref)
    assert not _alive(ref)


def test_journals_do_not_hold_the_file():
    """Журнал помощника и писем фото не показывает — иначе файл не ушёл бы никогда."""
    skipped = set(media_registry.NOT_LIVE)
    assert MediaAsset._meta.label in skipped and AssistantChange._meta.label in skipped
    found = {m._meta.label for m, _columns in media_registry.live_columns(36)}
    assert not found & skipped
    # новая модель с фото входит сама
    for need in ("community.FeedPost", "booking.Service", "catalog.ProductVariant"):
        assert need in found
