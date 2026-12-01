"""FB-33 M6c4 (B2c): замки двух находок ядра своей структуры от среза M6b3.

1. Корзина (план §8.1 №2): перенос (`caller="migrate"`) и его откат (`undo`) видят мягко
   удалённые товары и акции (`all_objects`); категории — только живые; прочие вызывающие
   корзину не трогают (§5.2 №3).
2. Кандидат `legacy=True` объекта со своим порядком разделов (`page_override.order`) при
   общих якорях в другом порядке: копия получает порядок объекта (свой порядок — и есть
   отличие), а не `SchemaError("order")` → «пропущен» в переносе.
"""

from __future__ import annotations

import pytest
from django.utils import timezone

from apps.core import object_structure as os_
from apps.core.site_schema import SchemaError
from apps.core.tests.test_fb33_m6a2_support import (
    category,
    event,
    legacy,
    product,
    promo,
    set_config,
    site_ctx,
    stored,
    text_block,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def site():
    yield from site_ctx()


def _trash(obj):
    type(obj)._base_manager.filter(pk=obj.pk).update(deleted_at=timezone.now())
    return obj


# 1 ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6c4/B2c: перенос не видит корзину")
@pytest.mark.parametrize("make,kind", [(product, "product"), (promo, "promo")])
def test_m6c4_migrate_marks_trashed_products_and_promos(site, make, kind):
    obj = _trash(legacy(make()))
    assert os_.mark_inherit_batch(kind, [obj.pk], config_hash="h1") == [obj.pk]
    assert stored(obj) == {"v": 1, "src": "migrate", "lh": "h1"}
    assert os_.unmark_batch(kind, [obj.pk]) == 1  # откат переноса — тоже по корзине
    assert stored(obj) == {}


def test_m6c4_migrate_skips_trashed_categories(site):
    cat = _trash(legacy(category()))
    assert os_.mark_inherit_batch("category", [cat.pk], config_hash="h1") == []
    assert stored(cat) == {}


@pytest.mark.xfail(strict=True, reason="M6c4/B2c: перенос не видит корзину")
@pytest.mark.parametrize("make,kind", [(product, "product"), (promo, "promo")])
def test_m6c4_write_system_migrate_reaches_trash_others_do_not(site, make, kind):
    obj = _trash(legacy(make()))
    r = os_.ref(kind, obj)
    value = os_.candidate(site.site_config, r, obj, legacy=True)
    base = os_.fingerprint(stored(obj))
    with pytest.raises(SchemaError, match="gone"):
        os_.write_system(r, value, caller="seed", base=base)  # не перенос — корзину не трогает
    assert stored(obj) == {}
    os_.write_system(r, value, caller="migrate", src="migrate", base=base)
    assert stored(obj)["src"] == "migrate"
    os_.write_system(r, value, caller="undo", base=os_.fingerprint(stored(obj)))
    assert "src" not in stored(obj)


def test_m6c4_write_system_migrate_skips_trashed_category(site):
    cat = _trash(legacy(category()))
    r = os_.ref("category", cat)
    value = os_.candidate(site.site_config, r, cat, legacy=True)
    with pytest.raises(SchemaError, match="gone"):
        os_.write_system(
            r, value, caller="migrate", src="migrate", base=os_.fingerprint(stored(cat))
        )


# 2 ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.xfail(strict=True, reason="M6c4/B2c: кандидат падает в SchemaError(order)")
def test_m6c4_legacy_candidate_takes_object_order_over_shared_anchors(site):
    ev = legacy(event(page_override={"order": ["idea", "for_whom"]}))
    shared = [{"key": "for_whom"}, text_block("pb-s", "Gemeinsam"), {"key": "idea"}]
    set_config(site, page_blocks={"event_detail": shared})
    r = os_.ref("event", ev)
    value = os_.candidate(site.site_config, r, ev, legacy=True)
    order = value["sections"]["order"]
    assert order[:2] == ["idea", "for_whom"]
    os_.validate(r, value)  # без SchemaError("order")
    keys = [x.get("id") or x["key"] for x in value["rows"]]
    assert keys.index("idea") < keys.index("for_whom") < keys.index("pb-s"), (
        "общий блок остаётся после своего раздела"
    )
    # без своего порядка — строки общие, как прежде
    plain = legacy(event())
    rp = os_.ref("event", plain)
    assert os_.candidate(site.site_config, rp, plain, legacy=True)["rows"] == (
        os_.canonical_rows("event_detail", shared)
    )
