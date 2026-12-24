"""FB-33 33e3: новое фото дописывается к списку из строки под блокировкой, а не к прочитанному раньше.

Соседняя вкладка удалила фото, пока файл сохранялся → ссылка на удалённый файл не возвращается. Файл
сохранён ДО блокировки; запись не удалась → новый файл убран. Форма товара, категории и акции пишет
все столбцы — список фото и она берёт из свежей строки."""

import threading

import pytest
from django.core.files.storage import default_storage
from django.db import OperationalError, close_old_connections, connection, connections, transaction
from django.http import Http404

from apps.catalog import views as catalog_views
from apps.catalog import writers
from apps.catalog.forms import CategoryForm, ProductForm
from apps.catalog.images import append_photos, fresh_photos
from apps.catalog.models import Product
from apps.catalog.tests import test_fb33_s33e1_photo_order as s33e1
from apps.catalog.tests.factories import CategoryFactory, ProductFactory
from apps.catalog.tests.test_images import _png
from apps.core.models import MediaAsset
from apps.core.tests.test_fb33_s30e_banner_slide_url import media
from apps.events import views as event_views
from apps.orders.models import Order, OrderItem
from apps.promotions import views as promo_views
from apps.promotions.forms import PromotionForm
from apps.promotions.models import Customer
from apps.promotions.tests.factories import PromotionFactory
from apps.stays import photos as stay_photos

__all__ = ["media"]  # фикстура: своё хранилище на тест


def _upload(handler):
    def call(obj, n=1):
        handler(s33e1._post({"images": [_png() for _ in range(n)]}), obj)

    return call


def _files(handler):
    return lambda obj, n=1: handler(obj, [_png() for _ in range(n)])


PLACES = {
    "product": (ProductFactory, _upload(catalog_views._handle_uploads)),
    "category": (CategoryFactory, _upload(catalog_views._handle_uploads)),
    "combo": (s33e1._combo, _upload(catalog_views._handle_uploads)),
    "promotion": (PromotionFactory, _upload(promo_views._handle_promo_uploads)),
    "event": (s33e1._event, _files(event_views._add_event_photos)),
    "tour": (s33e1._tour, _files(event_views._add_tour_photos)),
    "unit": (s33e1._unit, _files(stay_photos.add_unit_photos)),
}


@pytest.fixture(params=PLACES)
def place(request, db, media):
    return PLACES[request.param]


def _stored(obj):
    return type(obj).objects.get(pk=obj.pk).images


def _new_paths(refs):
    old = {r["path"] for r in refs}
    return [p for p in MediaAsset.objects.values_list("path", flat=True) if p not in old]


def test_neighbour_removal_survives_the_upload(place):
    make, add = place
    refs = [s33e1._ref("a", primary=True), s33e1._ref("b"), s33e1._ref("c")]
    obj, done = make(images=refs), []
    with s33e1._neighbour(obj, refs[:2], done):
        add(obj)
    assert done, "строка читается без блокировки"
    rows = _stored(obj)
    assert [r["id"] for r in rows[:2]] == ["a", "b"] and len(rows) == 3
    assert rows[2]["path"] in _new_paths(refs)
    assert [r["id"] for r in rows if r["is_primary"]] == ["a"]
    assert rows[2]["sort_order"] == 2
    assert obj.images == rows, "дальше по форме объект — со свежим списком"


def test_file_is_stored_before_the_lock(place, monkeypatch):
    """Долгое хранилище не держит строку."""
    make, add = place
    obj, order = make(images=[]), []
    save = default_storage.save
    monkeypatch.setattr(
        default_storage, "save", lambda *a, **kw: order.append("file") or save(*a, **kw)
    )

    def wrapper(execute, sql, params, many, context):
        if s33e1._locks(sql, type(obj)):
            order.append("lock")
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrapper):
        add(obj, 2)
    assert order == ["file", "file", "lock"]


def test_failed_write_removes_only_the_new_file(place, monkeypatch):
    make, add = place
    refs = [s33e1._ref("a", primary=True)]
    obj = make(images=refs)
    stored = []
    save = default_storage.save
    monkeypatch.setattr(
        default_storage, "save", lambda *a, **kw: stored.append(save(*a, **kw)) or stored[-1]
    )

    def refuse(*args, **kwargs):
        raise OperationalError("no write")

    monkeypatch.setattr(type(obj), "save", refuse)
    with pytest.raises(OperationalError):
        add(obj)
    assert stored and not any(default_storage.exists(p) for p in stored)
    assert not _new_paths(refs)
    assert default_storage.exists(refs[0]["path"])
    assert _stored(obj) == refs


def test_row_deleted_meanwhile_leaves_no_file(place):
    make, add = place
    obj = make(images=[])
    type(obj).objects.filter(pk=obj.pk).delete()
    with pytest.raises(Http404):
        add(obj)
    assert not _new_paths([])


def test_neighbour_removed_everything_then_the_upload_is_the_cover(place):
    make, add = place
    refs = [s33e1._ref("a", primary=True)]
    obj, done = make(images=refs), []
    with s33e1._neighbour(obj, [], done):
        add(obj, 2)
    assert done and [r["is_primary"] for r in _stored(obj)] == [True, False]


def test_two_first_uploads_leave_one_cover(place):
    make, add = place
    obj, refs, done = make(images=[]), [s33e1._ref("a", primary=True)], []
    with s33e1._neighbour(obj, refs, done):
        add(obj)
    rows = _stored(obj)
    assert done and [r["is_primary"] for r in rows] == [True, False]
    assert rows[0]["id"] == "a"


@pytest.mark.parametrize("name", ["event", "tour", "unit"])
def test_limit_counts_the_fresh_list_and_drops_the_extra_file(name, db, media):
    make, add = PLACES[name]
    refs = [s33e1._ref(f"r{i}", primary=not i) for i in range(23)]
    obj, done = make(images=refs[:20]), []
    with s33e1._neighbour(obj, refs, done):
        result = add(obj, 2)
    rows = _stored(obj)
    assert done and len(rows) == 24
    assert [rows[-1]["path"]] == _new_paths(refs), "лишний файл убран"
    if name == "unit":
        saved, failed = result
        assert saved == 1 and len(failed) == 1


@pytest.mark.django_db(transaction=True)
def test_answer_lost_at_commit_keeps_the_file(media, monkeypatch):
    """Связь оборвалась на самом COMMIT: записано или нет — неизвестно, файл остаётся."""
    obj = ProductFactory(images=[])
    db = connections["default"]  # не прокси `connection`: откат правки испортил бы соединение
    commit = db.commit
    inside = []

    def lost():
        commit()
        if inside:
            raise OperationalError("connection lost")

    def wrapper(execute, sql, params, many, context):
        if s33e1._locks(sql, type(obj)):
            inside.append(sql)
        return execute(sql, params, many, context)

    monkeypatch.setattr(db, "commit", lost)
    with connection.execute_wrapper(wrapper), pytest.raises(OperationalError):
        PLACES["product"][1](obj)
    inside.clear()
    (ref,) = _stored(obj)
    assert default_storage.exists(ref["path"])


# --- форма пишет все столбцы --------------------------------------------------------------

FORMS = {
    "product": (ProductFactory, ProductForm, catalog_views.product_edit),
    "category": (CategoryFactory, CategoryForm, catalog_views.category_edit),
    "promotion": (PromotionFactory, PromotionForm, promo_views.promotion_edit),
}


@pytest.mark.parametrize("name", FORMS)
def test_form_save_does_not_bring_the_removed_photo_back(name, db, media, monkeypatch):
    make, form, view = FORMS[name]
    refs = [s33e1._ref("a", primary=True), s33e1._ref("b")]
    obj, done = make(images=refs), []
    data = writers.blank_data(form(instance=obj, tenant=None))
    bound = form(data, instance=type(obj).objects.get(pk=obj.pk), tenant=None)
    assert bound.is_valid(), bound.errors
    with s33e1._neighbour(obj, refs[:1], done):
        response = view(s33e1._post(data), pk=obj.pk)
    assert response.status_code == 302
    assert done, "строка читается без блокировки"
    assert [r["id"] for r in _stored(obj)] == ["a"]


# --- блокировка строки не мешает заказам со ссылкой на неё (33-CR) ------------------------


@pytest.mark.parametrize(
    "lock", [fresh_photos, lambda obj: append_photos(obj, [s33e1._ref("n")])], ids=["form", "add"]
)
def test_photo_lock_lets_orders_reference_the_row(lock, db, media):
    obj, locks = PromotionFactory(images=[]), []

    def wrapper(execute, sql, params, many, context):
        if s33e1._locks(sql, type(obj)):
            locks.append("FOR NO KEY UPDATE" in sql)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrapper), transaction.atomic():
        lock(obj)
    assert locks == [True]


@pytest.mark.django_db(transaction=True)
def test_promotion_form_and_an_order_do_not_deadlock(media, monkeypatch):
    """Две настоящие связи. Форма держит акцию и на COMMIT проверяет новый товар; заказ держит товар
    и на COMMIT проверяет акцию — при полной блокировке акции база обрывала одного из них."""
    promo, product = PromotionFactory(images=[]), ProductFactory()
    order = Order.objects.create(reference_code="O-CR", customer=Customer.objects.create(name="K"))
    data = writers.blank_data(PromotionForm(instance=promo, tenant=None))
    data["product"] = str(product.pk)
    both, errors = threading.Barrier(2, timeout=20), []

    def lock_then_meet(obj):
        fresh_photos(obj)
        both.wait()

    def buy():
        try:
            with transaction.atomic():
                Product.objects.select_for_update().get(pk=product.pk)
                both.wait()
                OrderItem.objects.create(
                    order=order, product=product, promotion=promo, unit_price=1, title_snapshot="P"
                )
        except Exception as exc:  # noqa: BLE001 — ошибка потока — в проверку
            errors.append(exc)
        finally:
            connections.close_all()

    monkeypatch.setattr(promo_views, "fresh_photos", lock_then_meet)
    thread = threading.Thread(target=buy)
    thread.start()
    try:
        response = promo_views.promotion_edit(s33e1._post(data), pk=promo.pk)
    except OperationalError as exc:
        errors.append(exc)
    finally:
        both.abort()
        thread.join(20)
        close_old_connections()
    assert not errors, errors
    assert response.status_code == 302
    promo.refresh_from_db()
    assert promo.product_id == product.pk
    assert OrderItem.objects.filter(promotion=promo).exists()
