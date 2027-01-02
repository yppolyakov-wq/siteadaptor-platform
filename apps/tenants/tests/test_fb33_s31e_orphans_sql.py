"""FB-33 31e (`30-C-review-medium` (1), (3), `30-C-review-low` (2), (4)–(6)): уборка сирот
`media/cblock/` — отбор строк в SQL, частичная схема, код ошибки.

* C-M1: в Python идут только строки, где есть `cblock/`; отбор — по `::text` каждой колонки.
  Новый отбор находит ВСЁ, что находил прежний полный перебор (`_old_text_names` — его копия);
  `__contains` по `JSONField` (`@>`) отсеял бы ссылки, и живые файлы удалились бы;
* C-M3: сбой чтения — в самой `_text_names`, а не раньше неё;
* C-L4: сбой удаления одного файла — прочие удалены, задача и команда падают;
* C-L5: частично мигрированная схема — ноль удалений; «как без схемы» — только если таблиц нет;
* C-L6: строка реестра с путём `cblock/…` и чужим `folder` уходит вместе с файлом.
"""

import datetime
import uuid
from itertools import chain

import pytest
from django.core.management import CommandError, call_command
from django.db import connection, models, transaction
from django.db.utils import ProgrammingError
from django.test.utils import CaptureQueriesContext

from apps.core import media_registry
from apps.core.models import Banner, ContentPage, LegalDoc, MediaAsset
from apps.tenants.management.commands import cleanup_cblock_orphans as mod
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory
from apps.tenants.tests.test_fb33_s29d_cblock_orphans import CMD, _cleanup, _file, _live
from apps.tenants.tests.test_fb33_s30f_orphans_texts import media  # noqa: F401 — фикстура

pytestmark = pytest.mark.django_db


def _tenant(n: str, **kw):
    return TenantFactory(schema_name=f"cbo31_{n}", slug=f"cbo31-{n}", **kw)


# --- C-M1: старый отбор против нового -----------------------------------------------------


def _old_columns() -> list:
    """(модель, колонки) прежнего сбора (30f + 30-CR) — без отбора в SQL. Копия, не импорт:
    эталон сравнения не меняется вместе с кодом."""
    from apps.booking.models import Service

    out = [(ContentPage, ["body", "body_i18n"]), (LegalDoc, ["text"])]
    for model in media_registry._structure_models():
        names = {f.name for f in model._meta.get_fields()}
        fields = [f for f in ("description", "description_i18n", "structure") if f in names]
        if fields:
            out.append((model, fields))
    photos = chain(media_registry._iter_gallery_fields(), media_registry._iter_single_fields())
    out += [(qs.model, [field]) for qs, field in photos]
    out.append((Service, ["image"]))
    return out


def _old_text_names(into: set) -> None:
    for model, fields in _old_columns():
        manager = getattr(model, "all_objects", model.objects)
        for row in manager.order_by().values_list(*fields):
            mod._names_in(list(row), into)


def _make(model):
    """Строка модели с минимумом обязательных колонок (связи — рекурсивно)."""
    values = {}
    for f in model._meta.concrete_fields:
        if f.null or f.has_default() or f.primary_key or getattr(f, "auto_now", False):
            continue
        if getattr(f, "auto_now_add", False):
            continue
        if f.is_relation:
            values[f.name] = _make(f.related_model)
        elif isinstance(f, models.DateTimeField):
            values[f.name] = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
        elif isinstance(f, models.DateField):
            values[f.name] = datetime.date(2026, 1, 1)
        elif isinstance(f, models.UUIDField):
            values[f.name] = uuid.uuid4()
        elif getattr(f, "choices", None):  # FB-34.50.31: значение вне списка база может не принять
            values[f.name] = f.choices[-1][0]
        elif isinstance(f, models.CharField | models.TextField):
            values[f.name] = uuid.uuid4().hex[: f.max_length or 32]
        elif isinstance(f, models.IntegerField | models.DecimalField):
            values[f.name] = 1
    return model._base_manager.bulk_create([model(**values)])[0]


def _value(field, name: str):
    """Ссылка на файл в форме колонки: глубоко в JSON или посреди текста."""
    link = f"https://cdn.example.com/x/cblock/{name}?sig=a%2Fb&e=1#f"
    if isinstance(field, models.JSONField):
        return {"v": 1, "ü": [None, {"rows": [{"a": 'Grüße "q" \\ ' + link}]}]}
    if isinstance(field, models.TextField):
        return f'<p>Größe</p>\n<img src="{link}">'
    return link


def _fill(columns) -> dict:
    """Своя строка и свой файл на каждую колонку: имя файла → «Модель.колонка»."""
    names = {}
    for model, fields in columns:
        for field in fields:
            name = uuid.uuid4().hex + ".jpg"
            obj = _make(model)
            value = _value(model._meta.get_field(field), name)
            model._base_manager.filter(pk=obj.pk).update(**{field: value})
            names[f"cblock/{name}"] = f"{model.__name__}.{field}"
    return names


def test_new_selection_finds_everything_the_old_one_did():
    names = _fill(_old_columns())
    old, new = set(), set()
    _old_text_names(old)
    mod._text_names(new)
    assert not [label for path, label in names.items() if path not in old]  # данные не пустые
    assert not [label for path, label in names.items() if path not in new]
    assert old <= new


def test_trashed_rows_are_selected():
    """Корзина: у моделей с `all_objects` строка удалённого тоже читается."""
    seen = 0
    for model, fields in _old_columns():
        if not hasattr(model, "all_objects"):
            continue
        seen += 1
        path, _label = next(iter(_fill([(model, fields[:1])]).items()))
        model.objects.all().delete()
        assert not model.objects.exists() and model.all_objects.exists()
        found: set = set()
        mod._text_names(found)
        assert path in found, model.__name__
    assert seen


@pytest.mark.parametrize(
    "label",
    [
        "events.Event.details",
        "events.Event.details_i18n",
        "events.Tour.details",
        "events.Tour.itinerary",
        "events.Teacher.photo_url",
        "events.BlogPost.body",
        "events.BlogPost.body_i18n",
        "collections.Collection.description",
        "booking.Resource.bio",
    ],
)
def test_photo_in_other_content_columns_keeps_file(media, label):  # noqa: F811
    """Фото ведущих, отзывов и «до/после» события берут из «Medien» (31h) — вхождение в любой
    текстовой колонке той же записи защищает файл, а не только описание и структура."""
    from django.apps import apps as django_apps

    app, model_name, field = label.split(".")
    _tenant("c1")
    names = _fill([(django_apps.get_model(app, model_name), [field])])
    path = next(iter(names))
    kept = _file(media, path.split("/")[1])
    result = _cleanup(apply=True)
    assert kept.exists() and result["failed"] is False


def test_rows_without_reference_are_not_fetched(monkeypatch):
    """В Python не идёт ни одна строка без `cblock/`; отбор — `::text … LIKE`, не `@>`."""
    page = ContentPage.objects.create(slug="a", title="A", body="cblock/" + "a" * 32 + ".jpg")
    ContentPage.objects.create(slug="b", title="B", body="Text", body_i18n={"ru": "block ohne"})
    LegalDoc.objects.create(kind="impressum", locale="de", text="Impressum /media/logo/x.png")
    Banner.objects.create(title="S", image={"url": "/media/products/y.jpg"})
    seen = []
    real = mod._names_in
    monkeypatch.setattr(mod, "_names_in", lambda v, into: (seen.append(v), real(v, into)))
    found: set = set()
    with CaptureQueriesContext(
        connection,
    ) as ctx:
        mod._text_names(found)
    assert found == {"cblock/" + "a" * 32 + ".jpg"}
    texts = " ".join(map(str, seen))  # колонки одной строки `page`, других строк нет
    assert page.body in texts
    assert not [t for t in ("block ohne", "Impressum", "products/y.jpg") if t in texts]
    selects = [q["sql"] for q in ctx if "SELECT" in q["sql"]]
    assert selects
    for sql in selects:
        assert "::text" in sql and "LIKE '%cblock%'" in sql and "@>" not in sql


# --- C-M3, C-L2: чтение текстов -----------------------------------------------------------


@pytest.mark.parametrize("model", [ContentPage, LegalDoc, Banner])
def test_read_failure_inside_text_names_deletes_nothing(media, monkeypatch, model):  # noqa: F811
    _tenant("f1")
    orphan = _file(media, "b1" * 16 + ".jpg")

    real = mod._rows_with_refs

    def broken(m):
        if m is model:
            raise RuntimeError("texts unreadable")
        return real(m)

    monkeypatch.setattr(media_registry, "used_paths", lambda tenant=None: set())
    monkeypatch.setattr(mod, "_rows_with_refs", broken)
    monkeypatch.setattr(f"{CMD}.schema_exists", lambda schema: True)
    with pytest.raises(RuntimeError, match="texts unreadable"):
        mod._text_names(set())
    result = _cleanup(apply=True)
    assert orphan.exists() and result["failed"] is True and result["deleted"] == 0


# --- C-L6: строки реестра -----------------------------------------------------------------


def test_asset_row_with_foreign_folder_goes_with_file(media):  # noqa: F811
    _tenant("a1")
    orphan = _file(media, "c1" * 16 + ".jpg")
    MediaAsset.objects.create(path="cblock/" + orphan.name, url="", folder="")
    other = MediaAsset.objects.create(path="products/x.jpg", url="", folder="products")
    result = _cleanup(apply=True)
    assert not orphan.exists() and result["deleted"] == 1
    assert list(MediaAsset.objects.values_list("pk", flat=True)) == [other.pk]


# --- C-L5: частично мигрированная схема ---------------------------------------------------


def _broken_schema(monkeypatch, tenant, *tables: str) -> None:
    """Настоящая PG-схема бизнеса с этими таблицами; чтение ссылок в ней — `ProgrammingError`.
    (В тестах все приложения в public, поэтому сам запрос не упал бы.)"""
    with connection.cursor() as cursor:
        cursor.execute(f'CREATE SCHEMA "{tenant.schema_name}"')
        for table in tables:
            cursor.execute(f'CREATE TABLE "{tenant.schema_name}"."{table}" (id int)')
    real = mod._tenant_schema_refs

    def read(t):
        if t.schema_name == tenant.schema_name:
            raise ProgrammingError('relation "core_mediaasset" does not exist')
        return real(t)

    monkeypatch.setattr(mod, "_tenant_schema_refs", read)


@pytest.mark.parametrize("status", ["PROVISIONING_FAILED", "PROVISIONING_PENDING"])
def test_partially_migrated_schema_deletes_nothing(media, monkeypatch, caplog, status):  # noqa: F811
    tenant = _tenant("p1", provisioning_status=getattr(Tenant, status))
    _broken_schema(monkeypatch, tenant, "core_banner")
    orphan = _file(media, "d1" * 16 + ".jpg")
    with caplog.at_level("ERROR"):
        result = _cleanup(apply=True)
    assert orphan.exists() and result["failed"] is True and result["deleted"] == 0
    assert "cbo31_p1" in caplog.text


def test_schema_without_any_table_is_read_as_missing(media, monkeypatch):  # noqa: F811
    """Пустая схема — читается `site_config`; таблицы public в счёт не идут."""
    kept = _file(media, "d2" * 16 + ".jpg")
    tenant = _tenant(
        "p2",
        provisioning_status=Tenant.PROVISIONING_FAILED,
        site_config={"sections": [{"data": {"url": f"/media/cblock/{kept.name}"}}]},
    )
    _broken_schema(monkeypatch, tenant)
    orphan = _file(media, "d3" * 16 + ".jpg")
    result = _cleanup(apply=True)
    assert result["failed"] is False and kept.exists() and not orphan.exists()


def test_table_check_failure_deletes_nothing(media, monkeypatch):  # noqa: F811
    tenant = _tenant("p3", provisioning_status=Tenant.PROVISIONING_FAILED)
    _broken_schema(monkeypatch, tenant)

    def down(schema):
        raise OSError("pg down")

    monkeypatch.setattr(mod, "_schema_has_tables", down)
    orphan = _file(media, "d4" * 16 + ".jpg")
    result = _cleanup(apply=True)
    assert orphan.exists() and result["failed"] is True and result["deleted"] == 0


# --- C-L4: сбой удаления — громко, но после всего списка ----------------------------------


@pytest.fixture
def one_delete_fails(media, monkeypatch):  # noqa: F811
    from django.core.files.storage import default_storage

    _live(media)
    stuck, *rest = [_file(media, f"e{i}" * 16 + ".jpg") for i in range(3)]
    real = default_storage.delete

    def delete(name):
        if name.endswith(stuck.name):
            raise OSError("s3 delete failed")
        return real(name)

    monkeypatch.setattr(default_storage, "delete", delete)
    # сбойный файл — первым: обход не должен на нём закончиться
    monkeypatch.setattr(mod, "_orphans", _stuck_first(mod._orphans, stuck.name))
    return stuck, rest


def _stuck_first(real, stuck):
    def ordered(used):
        found, *rest = real(used)
        return sorted(found, key=lambda path: not path.endswith(stuck)), *rest

    return ordered


def test_task_fails_after_the_whole_list(one_delete_fails):
    from apps.tenants.tasks import cleanup_cblock_orphans_task

    stuck, rest = one_delete_fails
    with pytest.raises(mod.CleanupFailed, match="1"):
        cleanup_cblock_orphans_task()
    assert stuck.exists() and not any(path.exists() for path in rest)


def test_command_fails_after_the_whole_list(one_delete_fails, capsys):
    stuck, rest = one_delete_fails
    with pytest.raises(CommandError, match="1"):
        call_command("cleanup_cblock_orphans", "--apply")
    assert stuck.exists() and not any(path.exists() for path in rest)
    assert "удалено 2" in capsys.readouterr().out


def test_task_has_no_autoretry():
    """Падение задачи не должно запускать уборку повторно само — следующий прогон по расписанию."""
    from apps.tenants.tasks import cleanup_cblock_orphans_task

    assert not getattr(cleanup_cblock_orphans_task, "autoretry_for", ())


def test_failed_delete_rolls_nothing_else(one_delete_fails):
    with transaction.atomic():
        result = _cleanup(apply=True)
    assert result["deleted"] == 2 and result["delete_failed"] == 1 and result["failed"] is False
