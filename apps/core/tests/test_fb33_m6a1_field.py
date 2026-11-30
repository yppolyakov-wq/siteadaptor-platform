"""FB-33 M6a1: поле `structure`, миграции по одной таблице, охрана полного `save()`.

План `docs/fb33-m6-plan-2026-11-27.md` §4.1 (три состояния, шов тестов), §4.5 (миграции),
§5.3 (охрана `_do_update`), §15 замки 1–10, 105, 106. Поле в M6a1 ещё нигде не читается:
замки держат хранение и то, что ни одна запись через `save()` его не трогает.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import logging
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from django.db import IntegrityError, connection, models, transaction
from django.db.models.signals import post_save
from django.utils import timezone

ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.django_db

# Двенадцать моделей с миксином (§4.1, решение 20): метка → (как создать, поле для правки).
MODELS = [
    "catalog.Product",
    "catalog.Category",
    "catalog.Combo",
    "booking.Service",
    "stays.StayUnit",
    "events.Event",
    "events.Tour",
    "events.BlogPost",
    "events.Teacher",
    "promotions.Promotion",
    "core.ContentPage",
    "promotions.PromoGroupPage",
]

# Миграции M6 (§4.5): файл → (приложение, модель, операция).
MIGRATIONS = {
    "apps/catalog/migrations/0047_fb33_m6_product_structure.py": ("product", "AddField"),
    "apps/catalog/migrations/0048_fb33_m6_category_structure.py": ("category", "AddField"),
    "apps/catalog/migrations/0049_fb33_m6_combo_structure.py": ("combo", "AddField"),
    "apps/booking/migrations/0046_fb33_m6_service_structure.py": ("service", "AddField"),
    "apps/stays/migrations/0050_fb33_m6_unit_structure.py": ("stayunit", "AddField"),
    "apps/events/migrations/0040_fb33_m6_event_structure.py": ("event", "AddField"),
    "apps/events/migrations/0041_fb33_m6_tour_structure.py": ("tour", "AddField"),
    "apps/events/migrations/0042_fb33_m6_blogpost_structure.py": ("blogpost", "AddField"),
    "apps/events/migrations/0043_fb33_m6_teacher_structure.py": ("teacher", "AddField"),
    "apps/promotions/migrations/0038_fb33_m6_promotion_structure.py": ("promotion", "AddField"),
    "apps/promotions/migrations/0039_fb33_m6_promo_group_page.py": (
        "promogrouppage",
        "CreateModel",
    ),
    "apps/core/migrations/0022_fb33_m6_contentpage_structure.py": ("contentpage", "AddField"),
}


def _model(label):
    from django.apps import apps

    return apps.get_model(label)


def _make(label):
    """Минимальный объект модели (вставка — новым кодом, рождение `{"v": 1}`)."""
    tag = uuid.uuid4().hex[:8]
    M = _model(label)
    if label == "catalog.Product":
        from apps.catalog.tests.factories import ProductFactory

        return ProductFactory(sku=f"sku-{tag}"), "sku"
    if label == "catalog.Category":
        from apps.catalog.tests.factories import CategoryFactory

        return CategoryFactory(), "icon"
    if label == "promotions.Promotion":
        from apps.promotions.tests.factories import PromotionFactory

        return PromotionFactory(), "group"
    kwargs, field = {
        "catalog.Combo": ({"name": f"Kombi {tag}", "price": "9.90"}, "name"),
        "booking.Service": ({"name": f"Dienst {tag}"}, "name"),
        "stays.StayUnit": ({"name": f"Zimmer {tag}"}, "name"),
        "events.Event": ({"title": f"Abend {tag}", "starts_at": timezone.now()}, "title"),
        "events.Tour": ({"title": f"Tour {tag}", "slug": f"tour-{tag}"}, "title"),
        "events.BlogPost": ({"title": f"Post {tag}", "slug": f"post-{tag}"}, "title"),
        "events.Teacher": ({"name": f"Lehrer {tag}"}, "name"),
        "core.ContentPage": ({"slug": f"seite-{tag}", "title": f"Seite {tag}"}, "title"),
        "promotions.PromoGroupPage": ({"key": f"Gruppe {tag}"}, "key"),
    }[label]
    return M.objects.create(**kwargs), field


def _db_structure(obj):
    return type(obj)._base_manager.filter(pk=obj.pk).values_list("structure", flat=True).get()


def _own(obj, value):
    """Записать поле мимо `save()` — так пишет будущий писатель (`QuerySet.update`)."""
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=value)


OWN = {"v": 1, "rows": [{"key": "faq"}]}


# 1 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_migrations_one_table_each():
    """Каждая миграция M6 — ровно одна таблица, без `RunSQL` (таймаут — `PGOPTIONS`)."""
    for rel, (model_name, op_name) in MIGRATIONS.items():
        path = ROOT / rel
        assert path.exists(), rel
        module = importlib.import_module(rel[:-3].replace("/", "."))
        ops = module.Migration.operations
        assert len(ops) == 1, (rel, ops)
        op = ops[0]
        assert type(op).__name__ == op_name, (rel, op)
        name = op.name if op_name == "CreateModel" else op.model_name
        assert name.lower() == model_name, (rel, name)
        if op_name == "AddField":
            assert op.name == "structure", rel
            assert op.field.db_default == {}, rel
            assert op.field.editable is False, rel
        assert "RunSQL" not in path.read_text(), rel
        assert "lock_timeout" not in path.read_text(), rel
    # других миграций M6 нет
    found = {str(p.relative_to(ROOT)) for p in ROOT.glob("apps/*/migrations/*_fb33_m6_*.py")}
    assert found == set(MIGRATIONS)


# 2 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("label", MODELS)
def test_m6_new_object_born_inherit_db_default_legacy(label):
    """Вставка новым кодом → `{"v": 1}`; вставка без колонки (старый web) → `{}`."""
    from apps.core.models import OwnStructureMixin, structure_born

    M = _model(label)
    assert issubclass(M, OwnStructureMixin)
    obj, _f = _make(label)
    assert obj.structure == {"v": 1}
    assert _db_structure(obj) == {"v": 1}
    assert structure_born() == {"v": 1} and structure_born() is not structure_born()
    # У каждой таблицы — DEFAULT '{}' на уровне БД (старый web вставляет без колонки).
    with connection.cursor() as cur:
        cur.execute(
            "SELECT column_default, is_nullable FROM information_schema.columns "
            "WHERE table_name = %s AND column_name = 'structure' "
            "AND table_schema = current_schema()",
            [M._meta.db_table],
        )
        default, nullable = cur.fetchone()
    assert default.startswith("'{}'::jsonb"), default
    assert nullable == "NO"


def test_m6_raw_insert_without_column_reads_legacy():
    """Сырой `INSERT` без колонки `structure` (как у старого web) даёт `{}`."""
    from apps.promotions.models import PromoGroupPage

    pk = uuid.uuid4()
    now = timezone.now()
    with connection.cursor() as cur:
        cur.execute(
            f"INSERT INTO {PromoGroupPage._meta.db_table} "  # noqa: S608 — имя таблицы из модели
            "(id, key, host, created_at, updated_at) VALUES (%s, %s, %s, %s, %s)",
            [pk, "Alt", "promo_group:alt", now, now],
        )
    assert PromoGroupPage.objects.get(pk=pk).structure == {}


# 3 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("label", MODELS)
def test_m6_full_save_keeps_structure(label):
    """Устаревший экземпляр (форма, импорт, клон серии) + полный `save()` поле не меняет."""
    obj, field = _make(label)
    stale = type(obj)._base_manager.get(pk=obj.pk)
    _own(obj, OWN)
    setattr(stale, field, f"neu-{uuid.uuid4().hex[:6]}")
    stale.save()
    assert _db_structure(obj) == OWN
    fresh = type(obj)._base_manager.get(pk=obj.pk)
    assert getattr(fresh, field) == getattr(stale, field)  # остальное записано
    # save(update_fields=[…]) без поля — как раньше
    setattr(stale, field, f"upd-{uuid.uuid4().hex[:6]}")
    stale.save(update_fields=[field])
    fresh = type(obj)._base_manager.get(pk=obj.pk)
    assert getattr(fresh, field) == getattr(stale, field)
    assert fresh.structure == OWN


def test_m6_save_update_fields_with_structure_warns_and_skips(caplog):
    """`save(update_fields=[…, "structure"])` поле не пишет; предупреждение (в тестах — ошибка)."""
    obj, field = _make("catalog.Category")
    obj.structure = OWN
    with pytest.raises(AssertionError, match="structure"), transaction.atomic():
        obj.save(update_fields=["structure", field])
    # без строгого обработчика тестов — предупреждение в логе и запись прочих полей
    from conftest import StructureSaveIsError

    log = logging.getLogger("apps.core.models")
    strict = [h for h in log.handlers if isinstance(h, StructureSaveIsError)]
    for h in strict:
        log.removeHandler(h)
    try:
        obj.icon = "🍞"
        with caplog.at_level(logging.WARNING, logger="apps.core.models"):
            obj.save(update_fields=["structure", "icon"])
            obj.save(update_fields=["structure"])
    finally:
        for h in strict:
            log.addHandler(h)
    assert sum("structure" in r.getMessage() for r in caplog.records) == 2
    fresh = type(obj)._base_manager.get(pk=obj.pk)
    assert fresh.icon == "🍞" and fresh.structure == {"v": 1}


# 4 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_save_of_deleted_row_inside_atomic_keeps_transaction_usable():
    """Полный `save()` жёстко удалённой строки — родной путь «UPDATE 0 → INSERT»."""
    from apps.events.models import Teacher

    obj, _f = _make("events.Teacher")
    _own(obj, OWN)
    obj.refresh_from_db()
    with transaction.atomic():
        Teacher.objects.filter(pk=obj.pk).delete()
        obj.name = "Wieder da"
        obj.save()
        # транзакция цела: следующий запрос в ней проходит
        assert Teacher.objects.filter(pk=obj.pk).count() == 1
    again = Teacher.objects.get(pk=obj.pk)
    assert again.name == "Wieder da" and again.structure == OWN


def test_m6_do_update_signature_matches_django():
    """`_do_update` — закрытое API Django: смена сигнатуры видна первым же прогоном."""
    from apps.core.models import OwnStructureMixin

    expected = ["self", "base_qs", "using", "pk_val", "values", "update_fields", "forced_update"]
    assert list(inspect.signature(models.Model._do_update).parameters) == expected
    assert list(inspect.signature(OwnStructureMixin._do_update).parameters) == expected
    assert "_do_update" in OwnStructureMixin.__dict__
    for label in MODELS:
        M = _model(label)
        owner = next(k for k in M.__mro__ if "_do_update" in k.__dict__)
        assert owner is OwnStructureMixin, label


# 5 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_clone_without_adding_flag_still_inserts():
    """Клон `pk = None` у загруженного экземпляра (`_state.adding` = False) — вставка с полем."""
    from apps.events.models import Event

    src, _f = _make("events.Event")
    _own(src, OWN)
    clone = Event.objects.get(pk=src.pk)
    assert clone._state.adding is False
    clone.pk = None
    clone.starts_at = src.starts_at + timedelta(days=7)
    clone.save()
    assert clone.pk != src.pk
    assert _db_structure(clone) == OWN  # поле уехало как есть; срезает `prepare_clone` (M6b2)
    assert Event.objects.count() == 2


# 6 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("how", ["defer", "only"])
def test_m6_save_with_deferred_fields_does_not_query_or_overwrite(how):
    """Экземпляр из `.defer()/.only()` — родной путь Django: отложенное поле не догружается
    и в `UPDATE` не попадает; копия в БД цела."""
    from django.test.utils import CaptureQueriesContext

    from apps.catalog.models import Product

    obj, _f = _make("catalog.Product")
    _own(obj, OWN)
    qs = Product.objects.filter(pk=obj.pk)
    inst = (qs.defer("structure") if how == "defer" else qs.only("id", "sku")).get()
    assert "structure" in inst.get_deferred_fields()
    inst.sku = f"neu-{uuid.uuid4().hex[:6]}"
    with CaptureQueriesContext(connection) as ctx:
        inst.save()
    product_sql = [q["sql"] for q in ctx.captured_queries if Product._meta.db_table in q["sql"]]
    assert any(sql.startswith("UPDATE") for sql in product_sql), product_sql
    assert not any('"structure"' in sql for sql in product_sql), product_sql
    assert "structure" in inst.get_deferred_fields()
    assert _db_structure(obj) == OWN
    assert Product.objects.get(pk=obj.pk).sku == inst.sku


# 7 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_full_save_signals_same_as_before():
    """Приёмники `post_save` портала видят `update_fields` таким, каким его передали."""
    from apps.catalog.models import Product

    seen = []

    def spy(sender, instance, created, update_fields, **kw):
        seen.append((created, update_fields))

    post_save.connect(spy, sender=Product, weak=False)
    try:
        obj, _f = _make("catalog.Product")
        obj.save()
        obj.save(update_fields=["sku"])
    finally:
        post_save.disconnect(spy, sender=Product)
    assert seen == [(True, None), (False, None), (False, frozenset({"sku"}))]


# 9 ───────────────────────────────────────────────────────────────────────────────────────

# Модули старого хранилища со швом (§4.1, §12.5). Список МОЖЕТ ТОЛЬКО СОКРАЩАТЬСЯ: срез,
# переписавший модуль на структуру, снимает флаг и строку здесь; новый файл с флагом — красный.
LEGACY_MODULES = frozenset(
    {
        # M6b1b (решение владельца 2026-11-30): характеризация своих кодов категории (FB-31.7,
        # `LEGACY_CODES`) — осознанное исключение из «только сокращается»; снимают B4 / стопка 20
        "apps/catalog/tests/test_dl20_category_layouts.py",
        "apps/catalog/tests/test_dl16_category.py",
        "apps/core/tests/test_lay5_grid_ownership.py",
        "apps/catalog/tests/test_composition_parity.py",
        "apps/tenants/tests/test_category_landing.py",
        "apps/orders/tests/test_menu_storefront.py",
        "apps/promotions/tests/test_sf5_more_links.py",
        "apps/booking/tests/test_fb29_structure_tab.py",
        "apps/catalog/tests/test_category_page_2026_08_26.py",
        "apps/catalog/tests/test_fb29_structure_tab.py",
        "apps/catalog/tests/test_fb3016_catalog_golden.py",
        "apps/catalog/tests/test_m21_5_bulk_delete.py",
        "apps/catalog/tests/test_storefront.py",
        "apps/catalog/tests/test_variant_photo.py",
        "apps/catalog/tests/test_wr6_bulk_csv.py",
        "apps/core/tests/test_a4_actions.py",
        "apps/core/tests/test_ais5_translate.py",
        "apps/core/tests/test_diagnoses_a0.py",
        "apps/core/tests/test_empty_states.py",
        "apps/core/tests/test_fb27_r3_width.py",
        "apps/core/tests/test_fb27_r7_category.py",
        "apps/core/tests/test_fb29_leftovers.py",
        "apps/core/tests/test_fb29_object_blocks.py",
        "apps/core/tests/test_fb29_object_kinds.py",
        "apps/core/tests/test_fb29_object_structure.py",
        "apps/core/tests/test_fb29_tour_blocks.py",
        "apps/core/tests/test_fb3016_r5_all_categories.py",
        "apps/core/tests/test_fb317_b1b2_migrate.py",
        "apps/core/tests/test_fb31p3_panels.py",
        "apps/core/tests/test_fb31p5_detail_golden.py",
        "apps/core/tests/test_fb31p5_object_golden.py",
        "apps/core/tests/test_fb31p5_object_schema.py",
        "apps/core/tests/test_fb31p6_studio_writers.py",
        "apps/core/tests/test_fb32_s4_cart_rows.py",
        "apps/core/tests/test_fb32_s6a_text_pages.py",
        "apps/core/tests/test_fb33_e2_studio_links.py",
        "apps/core/tests/test_fb33_e7_woher_list.py",
        "apps/core/tests/test_fb33_m2b2b_render.py",
        "apps/core/tests/test_fb33_m2b2b_review.py",
        "apps/core/tests/test_fb33_m2b2b_window.py",
        "apps/core/tests/test_fb33_m2g_events.py",
        "apps/core/tests/test_fb33_m3_6_review.py",
        "apps/core/tests/test_fb33_m3_6a_seite.py",
        "apps/core/tests/test_fb33_m4_window_links.py",
        "apps/core/tests/test_fb33_m5b2_review.py",
        "apps/core/tests/test_fb33_m5b2_review2.py",
        "apps/core/tests/test_fb33_m5b2_window.py",
        "apps/core/tests/test_fb33_m5d2_core.py",
        "apps/core/tests/test_fb33_m5d2_review.py",
        "apps/core/tests/test_fb33_m5d4a_product.py",
        "apps/core/tests/test_fb33_m5d4b_service.py",
        "apps/core/tests/test_fb33_m5d4c_stay.py",
        "apps/core/tests/test_fb33_m5d4e_promo_combo_blog.py",
        "apps/core/tests/test_fb33_stack3_joints.py",
        "apps/core/tests/test_frame_escape_links.py",
        "apps/core/tests/test_ka_w2_nav_locks.py",
        "apps/core/tests/test_m21_11_page_type.py",
        "apps/core/tests/test_main_list_marker.py",
        "apps/core/tests/test_package_gate.py",
        "apps/core/tests/test_s15_e8c_cleanup.py",
        "apps/core/tests/test_s15_k0_cabinet_roots.py",
        "apps/core/tests/test_s15_m5e2a_inhalt_page.py",
        "apps/core/tests/test_s15_m5e2b_seitenkopf.py",
        "apps/core/tests/test_s15_m5e3_own_category.py",
        "apps/core/tests/test_sidebar_st4b.py",
        "apps/core/tests/test_stu19i_miniapp.py",
        "apps/core/tests/test_studio_pages.py",
        "apps/core/tests/test_t830_tg_session.py",
        "apps/core/tests/test_text_from_facts.py",
        "apps/core/tests/test_view_perms.py",
        "apps/core/tests/test_w8_nav_registry.py",
        "apps/core/tests/test_x0_x7_locks.py",
        "apps/core/tests/test_x4_navigation.py",
        "apps/events/tests/test_fb33_e4_details_base.py",
        "apps/promotions/tests/test_fb31p3_groups.py",
        "apps/promotions/tests/test_fb31p3_promo_golden.py",
        "apps/publishing/tests/test_merchant_feed_screen.py",
        "apps/tenants/tests/test_fb31_p0_page_rows.py",
        "apps/tenants/tests/test_fb33_e8_site_search.py",
    }
)


def _flagged():
    found = set()
    for path in ROOT.glob("apps/*/tests/**/test_*.py"):
        tree = ast.parse(path.read_text())
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and any(getattr(t, "id", None) == "M6_LEGACY_OBJECTS" for t in node.targets)
                and getattr(node.value, "value", None) is True
            ):
                found.add(str(path.relative_to(ROOT)))
    return found


def test_m6_legacy_flag_modules_only_shrink():
    found = _flagged()
    assert LEGACY_MODULES, "список модулей старого хранилища пуст"
    new = found - LEGACY_MODULES
    assert not new, f"новый модуль со швом старого хранилища (список только сокращается): {new}"
    gone = LEGACY_MODULES - found
    assert not gone, f"флаг снят — уберите строку из LEGACY_MODULES: {gone}"


def test_m6_seam_patches_test_creation_only(request):
    """Шов — только тестовый: имя флага читает лишь `conftest.py`, прод-код его не знает,
    `structure_born()` в модуле со швом та же, а `{}` получает уже вставленная строка."""
    for path in ROOT.glob("apps/**/*.py"):
        rel = path.relative_to(ROOT)
        if "tests" in rel.parts:
            continue
        assert "M6_LEGACY_OBJECTS" not in path.read_text(), rel
    conf = (ROOT / "conftest.py").read_text()
    assert 'getattr(request.module, "M6_LEGACY_OBJECTS", False)' in conf
    import conftest
    from apps.core.models import structure_born
    from apps.events.models import Teacher

    field = Teacher._meta.get_field("structure")
    with conftest.legacy_objects_seam():
        assert structure_born() == {"v": 1}
        assert field.default is structure_born
        obj = Teacher.objects.create(name="Alt")
        assert obj.structure == {} and _db_structure(obj) == {}
    after = Teacher.objects.create(name="Neu")
    assert after.structure == {"v": 1} and _db_structure(after) == {"v": 1}


# 10 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_promo_group_page_unique_key_and_host():
    from apps.promotions.models import PromoGroupPage
    from apps.tenants import siteconfig

    page = PromoGroupPage.objects.create(key="Wochenangebote")
    assert page.host == siteconfig.promo_group_host("Wochenangebote")
    assert page.structure == {"v": 1}
    sys_page = PromoGroupPage.objects.create(key="sys:new")
    assert sys_page.host == siteconfig.promo_group_host("sys:new")
    with pytest.raises(IntegrityError), transaction.atomic():
        PromoGroupPage.objects.create(key="Wochenangebote")
    with pytest.raises(IntegrityError), transaction.atomic():
        PromoGroupPage.objects.create(key="Andere", host=page.host)
    assert PromoGroupPage._meta.get_field("key").max_length == 64
    assert PromoGroupPage._meta.get_field("host").max_length == 48


# 105 ─────────────────────────────────────────────────────────────────────────────────────


def test_m6_structure_not_in_any_modelform():
    """`editable=False`: поле не попадает ни в одну `ModelForm` (и `"__all__"`, и admin)."""
    from django import forms
    from django.contrib import admin
    from django.forms import modelform_factory

    for label in MODELS:
        M = _model(label)
        assert M._meta.get_field("structure").editable is False, label
        assert "structure" not in modelform_factory(M, fields="__all__").base_fields, label
    import pkgutil

    import apps as apps_pkg

    for info in pkgutil.walk_packages(apps_pkg.__path__, "apps."):
        if info.name.rsplit(".", 1)[-1].startswith("forms") and ".tests" not in info.name:
            importlib.import_module(info.name)

    def walk(cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from walk(sub)

    for form in walk(forms.ModelForm):
        meta = getattr(form, "_meta", None)
        if meta is None or meta.model is None:
            continue
        assert "structure" not in form.base_fields, form
    for model, model_admin in admin.site._registry.items():
        if any(model is _model(label) for label in MODELS):
            assert "structure" not in model_admin.get_form(None).base_fields, model


# 106 ─────────────────────────────────────────────────────────────────────────────────────

# Сторожа «до» (§12.1): их тест-модули идут в режиме «legacy» с M6a1 (флаг шва).
GOLDEN_MODULES = (
    "apps/core/tests/test_fb31p5_detail_golden.py",
    "apps/core/tests/test_fb31p5_object_golden.py",
    "apps/catalog/tests/test_fb3016_catalog_golden.py",
    "apps/promotions/tests/test_fb31p3_promo_golden.py",
)


@pytest.mark.parametrize("mode", ["legacy", "born"])
def test_m6_goldens_equal_in_both_born_modes(mode, monkeypatch, settings):
    """«legacy» — модули эталонов несут шов (объекты фикстур `{}`), сами эталоны сверяют
    HTML; «born» (M6b1b) — каждый тест модуля идёт ещё раз: объект, который витрина читает
    через `page()`, рождается копией `candidate(legacy=True)` → проверка писателя → `src=seed`
    (`conftest._born_page`) и обязан дать тот же эталон."""
    flagged = _flagged()
    for rel in GOLDEN_MODULES:
        assert rel in flagged, rel
    if mode == "born":
        import conftest

        for rel in GOLDEN_MODULES:
            text = (ROOT / rel).read_text(encoding="utf-8")
            assert "M6_BORN_GOLDEN = True" in text, rel
            assert 'usefixtures("m6_golden_mode")' in text, rel
        source = inspect.getsource(conftest._born_page)
        assert "candidate(" in source and "legacy=True" in source and '"seed"' in source
        _born_product_shows_own_block(conftest, monkeypatch, settings)


def _born_product_shows_own_block(conftest, monkeypatch, settings):
    """Ревью M6b1b: «born» поведенчески — товар `{}` со своим блоком в старом хосте после
    `page()` обёртки `conftest._born_page` несёт копию `src="seed"`, страница рисует свой блок."""
    from apps.core import object_structure as ost
    from apps.core.tests.test_fb33_m6a2_support import legacy, make_tenant, set_config, text_block
    from apps.core.tests.test_fb33_m6b1_storefront import _make, _render

    settings.ROOT_URLCONF = "config.urls_tenant"
    before = getattr(connection, "tenant", None)
    try:
        tenant = make_tenant("online_shop")
        obj = legacy(_make("product"))
        host = ost.legacy_host(ost.ref("product", obj), obj)
        set_config(tenant, page_blocks={host: [text_block("pb-own", "Eigenblockxx")]})
        monkeypatch.setattr(ost, "page", conftest._born_page(ost.page))
        html, _ctx = _render("product", obj, tenant)
        obj.refresh_from_db()
        assert obj.structure.get("src") == "seed", obj.structure
        assert ost.state_of(obj) == ost.STATE_OWN
        assert "Eigenblockxx" in html
    finally:
        connection.tenant = before
