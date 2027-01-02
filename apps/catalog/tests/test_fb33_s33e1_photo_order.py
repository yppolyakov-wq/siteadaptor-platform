"""FB-33 33e1: файл фото удаляется только после того, как строка без него записана.

Сбой записи или откат — файл цел и ссылка жива; успех — файл уходит после коммита; сбой хранилища
после коммита — в журнал, владельцу обычный ответ. «Прочитать → изменить → записать» — под блокировкой
строки. Сканер держит то же правило по всему коду. 33e2 добавил подборки, события, туры, номера и
услуги и выбор главного фото: в гонке с удалением он не возвращает ссылку на удалённый файл."""

import ast
import uuid
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.conf import settings as dj_settings
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import OperationalError, connection, transaction
from django.http import HttpResponse
from django.test import RequestFactory
from django.utils import timezone

from apps.booking import views as booking_views
from apps.booking.models import Service
from apps.catalog import images
from apps.catalog import views as catalog_views
from apps.catalog.models import Combo
from apps.catalog.tests.factories import CategoryFactory, ProductFactory
from apps.catalog.tests.test_images import _png
from apps.collections import pages as collection_pages
from apps.collections import views as collection_views
from apps.collections.models import Collection
from apps.core.models import MediaAsset
from apps.core.tests.test_fb33_s30e_banner_slide_url import media
from apps.events import views as event_views
from apps.events.models import Event, Tour
from apps.promotions import views as promo_views
from apps.promotions.tests.factories import PromotionFactory
from apps.stays import views as stay_views
from apps.stays.models import StayUnit
from apps.tenants.tests.factories import TenantFactory

__all__ = ["media"]  # фикстура: своё хранилище на тест


def _ref(image_id, primary=False):
    path = default_storage.save(f"products/{image_id}-{uuid.uuid4().hex}.jpg", ContentFile(b"x"))
    MediaAsset.objects.create(path=path, url=f"/media/{path}", folder="products")
    return {"id": image_id, "url": f"/media/{path}", "path": path, "is_primary": primary}


def _post(data=None):
    req = RequestFactory().post("/x/", data or {})
    req.user = SimpleNamespace(is_authenticated=True)
    req.tenant = None
    req.session = {}
    req._messages = FallbackStorage(req)
    return req


def _by_id(view):
    return lambda obj, image_id: view(_post(), pk=obj.pk, image_id=image_id)


def _by_op(view, op):
    def call(obj, image_id):
        data = {"pk": str(obj.pk), "op": op, "image_id": image_id}
        if op == "replace":
            data["image"] = _png()
        return view(_post(data))

    return call


def _combo(images):
    return Combo.objects.create(name="Menü", price="9.90", images=images)


def _collection(images):
    return Collection.objects.create(name="Herbst", slug="herbst", images=images)


def _event(images):
    return Event.objects.create(title="Lesung", starts_at=timezone.now(), images=images)


def _tour(images):
    return Tour.objects.create(title="Altstadt", slug="altstadt", images=images)


def _unit(images):
    return StayUnit.objects.create(name="Zimmer 1", price_cents=9000, images=images)


def _service(images):
    return Service.objects.create(name="Schnitt", duration_minutes=30, image=images)


def _shop_post(data):
    req = _post(data)
    req.tenant = TenantFactory.build(disabled_modules=[])
    return req


def _collection_page(col, image_id):
    data = {"action": "photo", "collection": str(col.pk), "remove": image_id}
    return collection_pages.collection_edit(_shop_post(data), pk=col.pk)


def _collection_list(col, image_id):
    data = {"action": "photo", "collection": str(col.pk), "remove": image_id}
    return collection_views.collections_view(_shop_post(data))


def _unit_form(unit, image_id):
    data = {"action": "photo_delete", "unit": str(unit.pk), "image": image_id}
    return stay_views.units(_shop_post(data), pk=unit.pk)


def _by_helper(name):
    """Помощник формы: зовётся после записи самой формы, объект прочитан раньше."""

    def call(obj, image_id):
        getattr(event_views, name)(obj, image_id)
        return HttpResponse(status=204)

    return call


PLACES = {
    "product": (ProductFactory, _by_id(catalog_views.product_image_delete)),
    "category": (CategoryFactory, _by_id(catalog_views.category_image_delete)),
    "combo": (_combo, _by_id(catalog_views.combo_image_delete)),
    "promotion": (PromotionFactory, _by_id(promo_views.promotion_image_delete)),
    "product-canvas-remove": (ProductFactory, _by_op(catalog_views.product_photo_edit, "remove")),
    "product-canvas-replace": (ProductFactory, _by_op(catalog_views.product_photo_edit, "replace")),
    "promotion-canvas-remove": (
        PromotionFactory,
        _by_op(promo_views.promotion_photo_edit, "remove"),
    ),
    "promotion-canvas-replace": (
        PromotionFactory,
        _by_op(promo_views.promotion_photo_edit, "replace"),
    ),
    # 33e2
    "collection-page": (_collection, _collection_page),
    "collection-list": (_collection, _collection_list),
    "event": (_event, _by_helper("_delete_event_photo")),
    "tour": (_tour, _by_helper("_delete_tour_photo")),
    "unit": (_unit, _unit_form),
    "event-canvas-remove": (_event, _by_op(event_views.event_photo_edit, "remove")),
    "event-canvas-replace": (_event, _by_op(event_views.event_photo_edit, "replace")),
    "unit-canvas-remove": (_unit, _by_op(stay_views.stay_photo_edit, "remove")),
    "unit-canvas-replace": (_unit, _by_op(stay_views.stay_photo_edit, "replace")),
    "service-canvas-remove": (_service, _by_op(booking_views.service_photo_edit, "remove")),
    "service-canvas-replace": (_service, _by_op(booking_views.service_photo_edit, "replace")),
}

PRIMARY = {
    "product": (ProductFactory, _by_id(catalog_views.product_image_primary)),
    "category": (CategoryFactory, _by_id(catalog_views.category_image_primary)),
    "combo": (_combo, _by_id(catalog_views.combo_image_primary)),
    "promotion": (PromotionFactory, _by_id(promo_views.promotion_image_primary)),
}


def _field(model):
    return "image" if model is Service else "images"


@pytest.fixture(params=PLACES)
def place(request, db, media):
    make, call = PLACES[request.param]
    refs = [_ref("a", primary=True), _ref("b"), _ref("c")]
    obj = make(images=refs)
    return SimpleNamespace(obj=obj, refs=refs, call=lambda image_id: call(obj, image_id))


def _paths(obj):
    obj.refresh_from_db()
    return [i["path"] for i in getattr(obj, _field(type(obj)))]


def test_failed_save_keeps_the_file(place, monkeypatch, django_capture_on_commit_callbacks):
    """Отказ базы на записи: строка прежняя — значит и файл, и строка реестра на месте."""

    def refuse(*args, **kwargs):
        raise OperationalError("no connection")

    monkeypatch.setattr(type(place.obj), "save", refuse)
    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(OperationalError, match="no connection"):
            place.call("b")
    path = place.refs[1]["path"]
    assert default_storage.exists(path)
    assert MediaAsset.objects.filter(path=path).exists()
    assert _paths(place.obj) == [r["path"] for r in place.refs]


def test_file_goes_only_after_commit(place, django_capture_on_commit_callbacks):
    path = place.refs[1]["path"]
    with django_capture_on_commit_callbacks(execute=True):
        assert place.call("b").status_code in (204, 302)
        assert path not in _paths(place.obj)
        assert default_storage.exists(path), "до коммита файл цел"
    assert not default_storage.exists(path)
    assert not MediaAsset.objects.filter(path=path).exists()
    assert all(default_storage.exists(p) for p in _paths(place.obj))


def test_outer_rollback_keeps_the_file(place, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            place.call("b")
            transaction.set_rollback(True)
    assert _paths(place.obj) == [r["path"] for r in place.refs]
    assert default_storage.exists(place.refs[1]["path"])


def _locks(sql, model) -> bool:
    """Запрос блокирует строки `model` — полной блокировкой или без ключа (33-CR)."""
    return model._meta.db_table in sql and ("FOR UPDATE" in sql or "FOR NO KEY UPDATE" in sql)


def _neighbour(obj, refs, done):
    """Соседняя вкладка пишет `refs` в миг запроса с блокировкой (ровно то, чего он ждёт у настоящей);
    без блокировки она не напишет вовсе, `done` пуст, и тест красный."""
    model, pk = type(obj), obj.pk

    def wrapper(execute, sql, params, many, context):
        if _locks(sql, model) and not done:
            done.append(sql)
            model.objects.filter(pk=pk).update(**{_field(model): refs})
        return execute(sql, params, many, context)

    return connection.execute_wrapper(wrapper)


def test_second_tab_change_survives(place, django_capture_on_commit_callbacks):
    """Вторая вкладка успела записать до того, как мы получили блокировку: её удаление «c» остаётся."""
    done = []
    with (
        django_capture_on_commit_callbacks(execute=True),
        _neighbour(place.obj, place.refs[:2], done),
    ):
        place.call("b")
    assert done, "строка читается без блокировки"
    paths = _paths(place.obj)
    assert place.refs[0]["path"] in paths
    assert place.refs[1]["path"] not in paths and place.refs[2]["path"] not in paths


@pytest.mark.parametrize(
    "left, primary",
    [
        (["a", "b"], "b"),  # сосед удалил «c»
        (["a", "c"], "a"),  # сосед удалил само «b»: главным остаётся прежнее
    ],
)
@pytest.mark.parametrize("name", PRIMARY)
def test_choosing_the_primary_keeps_the_neighbour_removal(name, left, primary, db, media):
    make, call = PRIMARY[name]
    refs = {i: _ref(i, primary=i == "a") for i in "abc"}
    obj, done = make(images=list(refs.values())), []
    with _neighbour(obj, [refs[i] for i in left], done):
        assert call(obj, "b").status_code == 302
    assert done, "строка читается без блокировки"
    obj.refresh_from_db()
    assert [i["id"] for i in obj.images] == left
    assert [i["id"] for i in obj.images if i["is_primary"]] == [primary]


def test_unit_photo_not_found_is_said_and_nothing_is_written(db, media):
    ref = _ref("a", primary=True)
    unit = _unit([ref])
    req = _shop_post({"action": "photo_delete", "unit": str(unit.pk), "image": "zz"})
    assert stay_views.units(req, pk=unit.pk).status_code == 302
    assert [m.level_tag for m in req._messages] == ["error"]
    assert _paths(unit) == [ref["path"]] and default_storage.exists(ref["path"])


@pytest.mark.parametrize("view", ["page", "list"])
def test_broken_collection_upload_is_a_message_and_writes_nothing(view, db, media):
    ref = _ref("a", primary=True)
    col = _collection([ref])
    req = _shop_post({"action": "photo", "collection": str(col.pk)})
    req.FILES["photo"] = ContentFile(b"kein bild", name="x.png")
    if view == "page":
        response = collection_pages.collection_edit(req, pk=col.pk)
    else:
        response = collection_views.collections_view(req)
    assert response.status_code == 302
    assert [m.level_tag for m in req._messages] == ["error"]
    assert _paths(col) == [ref["path"]]


def test_storage_failure_after_commit_is_logged_not_shown(
    place, monkeypatch, caplog, django_capture_on_commit_callbacks
):
    def broken(name):
        raise OSError("bucket down")

    monkeypatch.setattr(default_storage, "delete", broken)
    path = place.refs[1]["path"]
    with django_capture_on_commit_callbacks(execute=True):
        assert place.call("b").status_code in (204, 302)
    assert path not in _paths(place.obj)
    assert MediaAsset.objects.filter(path=path).exists(), (
        "файл виден в «Medien», удаление повторимо"
    )
    assert "bucket down" in caplog.text


def test_removing_the_primary_promotes_the_next(place, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        place.call("a")
    place.obj.refresh_from_db()
    assert [i["is_primary"] for i in place.obj.images].count(True) == 1
    assert place.obj.images[0]["is_primary"]


@pytest.mark.parametrize("name", ["product", "category", "combo", "promotion"])
def test_get_changes_nothing(name, db, media):
    make, _call = PLACES[name]
    refs = [_ref("a", primary=True)]
    obj = make(images=refs)
    module = promo_views if name == "promotion" else catalog_views
    req = RequestFactory().get("/x/")
    req.user = SimpleNamespace(is_authenticated=True)
    assert getattr(module, f"{name}_image_delete")(req, pk=obj.pk, image_id="a").status_code == 302
    assert _paths(obj) == [refs[0]["path"]] and default_storage.exists(refs[0]["path"])


@pytest.mark.django_db(transaction=True)
def test_without_a_transaction_the_file_goes_at_once(media):
    """Вне `atomic` удаление не теряется — файл уходит сразу (мест таких нет, держит сканер)."""
    ref = _ref("a")
    images.delete_after_commit(ref)
    assert not default_storage.exists(ref["path"])


# --- сканер ---------------------------------------------------------------------------

#: Меняют список фото и прячут удаление файла внутри — только под `atomic`, блокировкой и с записью.
GUARDED = {"apply_gallery_op", "gallery_add", "gallery_remove", "gallery_replace"}
GUARDED |= {"delete_after_commit", "gallery_primary"}
DIRECT = "delete_stored_image"
OWNER = "apps/catalog/images.py"  # сами помощники

#: Прямое удаление, где строки со ссылкой нет или она уже записана (план стопки 33, таблица волны C).
DIRECT_OK = Counter(
    {
        ("apps/booking/works.py", "delete"): 1,  # запись удалена раньше файла
        ("apps/core/banner_views.py", "_drop_refused_upload"): 1,  # компенсация
        ("apps/core/banners.py", "_drop_file"): 1,  # после коммита удаления баннера (33f)
        ("apps/core/media_registry.py", "delete_unused"): 1,  # «Medien»: ссылок нет — спросит точка
        ("apps/core/views.py", "_drop_photo_file"): 1,  # строка записана
        ("apps/core/views.py", "site_cblock_photo_edit"): 2,  # новый файл, ссылок нет
        ("apps/promotions/quick.py", "drop_files"): 1,  # компенсация
        ("apps/tenants/quickstart_views.py", "_drop_photos"): 1,  # `kept` без строки
    }
)


def _name(node):
    return node.id if isinstance(node, ast.Name) else getattr(node, "attr", None)


def _is_atomic(node):
    return _name(node.func if isinstance(node, ast.Call) else node) == "atomic"


def _names(body):
    return {_name(n) for item in body for n in ast.walk(item)}


def _violations(tree, rel):
    """→ Counter{(файл, функция)}: обращение к помощнику вне правила, прямое удаление, псевдоним."""
    bad = Counter()

    def visit(node, func, block):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            decorated = any(_is_atomic(d) for d in node.decorator_list)
            func, block = node.name, node.body if decorated else None
        elif isinstance(node, ast.Lambda):
            block = None  # выполнится не здесь
        elif isinstance(node, ast.With) and any(_is_atomic(i.context_expr) for i in node.items):
            block = node.body
        elif isinstance(node, ast.ImportFrom | ast.Import):
            if any(a.asname and a.name.split(".")[-1] in GUARDED | {DIRECT} for a in node.names):
                bad[rel, func] += 1
        name = _name(node) if isinstance(node, ast.Name | ast.Attribute) else None
        if name == DIRECT:
            bad[rel, func] += 1
        elif name in GUARDED:
            if block is None or not {"select_for_update", "save"} <= _names(block):
                bad[rel, func] += 1
        for child in ast.iter_child_nodes(node):
            visit(child, func, block)

    visit(tree, "<module>", None)
    return bad


def test_scanner_every_photo_removal_is_written_first():
    root = Path(dj_settings.BASE_DIR)
    found = Counter()
    for path in sorted((root / "apps").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if "/tests/" in rel or rel == OWNER:
            continue
        source = path.read_text(encoding="utf-8")
        if DIRECT in source or any(n in source for n in GUARDED):
            found += _violations(ast.parse(source), rel)
    assert found == DIRECT_OK


_GOOD = """
def f(pk):
    with transaction.atomic():
        obj = Model.objects.select_for_update().get(pk=pk)
        obj.images = gallery_remove(obj.images, "a")
        obj.save()
"""


@pytest.mark.parametrize(
    "source, hits",
    [
        (_GOOD, 0),
        (_GOOD.replace("transaction.atomic()", "nullcontext()"), 1),
        (_GOOD.replace(".select_for_update()", ""), 1),
        (_GOOD.replace("        obj.save()", "    obj.save()"), 1),
        (_GOOD.replace("gallery_remove(", "images.apply_gallery_op("), 0),
        ("def f(r):\n    images.delete_stored_image(r)\n", 1),
        ("def f(r):\n    on_commit(partial(delete_stored_image, r))\n", 1),
        ("from apps.catalog.images import delete_stored_image as d\n", 1),
        ("def f(r):\n    delete_after_commit(r)\n", 1),
    ],
)
def test_scanner_sees(source, hits):
    assert _violations(ast.parse(source), "x.py").total() == hits
