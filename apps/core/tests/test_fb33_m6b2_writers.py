"""FB-33 M6b2: прочие писатели и обходчики своей структуры.

План `docs/fb33-m6-plan-2026-11-27.md` §5.5 (клон серии, наследник акции, `materialize_page_axes`,
`_pin_own_categories`, слаг категории, обходчики), §5.2a (`patch_system`), §4.4 (потолок хостов —
два названных исключения), §7.6, §8.1 №9; замки §15 50–56, 117.
"""

from __future__ import annotations

import ast
import inspect
from datetime import timedelta
from pathlib import Path

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    body,
    category,
    event,
    legacy,
    promo,
    set_config,
    site_ctx,
    stored,
    text_block,
)
from apps.tenants import siteconfig

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def site():
    ctx = site_ctx()
    yield next(ctx)
    connection.set_schema_to_public()  # обходчики команд входят в `tenant_context`
    next(ctx, None)


def _hosts(tenant) -> set:
    from apps.tenants.models import Tenant

    cfg = Tenant.objects.filter(pk=tenant.pk).values_list("site_config", flat=True).get() or {}
    return {h for h in (cfg.get("page_blocks") or {}) if os_.is_structure_host(h)}


def _own(site, kind, obj, rows, **extra):
    """Своя копия объекта мимо писателя (как её оставил бы перенос): кандидат + `rows`."""
    r = os_.ref(kind, obj)
    value = os_.candidate(site.site_config, r, obj)
    value["rows"] = list(value["rows"]) + rows
    full = {"v": 1, **value, **extra}
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=full)
    obj.structure = full
    return full


def _mark(obj, value=None):
    """Объект «тронут» новым хранилищем (пометка сидера, `touched_q`)."""
    value = {"v": 1, "src": "seed"} if value is None else value
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=value)
    obj.structure = value
    return obj


def _titles(value) -> list:
    return [(r.get("data") or {}).get("title") for r in value.get("rows", []) if r.get("id")]


# 50 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_series_clone_gets_copy_without_src(site):
    """Решение 21: каждый повтор серии — со своей копией исходного; маркеры переноса не
    уезжают в клон (D-5, D-6)."""
    from apps.events.services import create_series

    ev = event()
    own = _own(site, "event", ev, [text_block("ev-own", "Programm")], src="migrate", lh="h1")
    clones = create_series(ev, interval="weekly", count=2)
    assert len(clones) == 2
    for clone in clones:
        value = stored(clone)
        assert "src" not in value and "lh" not in value
        assert body(value) == body(own)
    assert stored(ev) == own  # исходный — как был


def test_m6_clone_drops_migrate_marker(site):
    """Исходный «наследует от переноса» → клон «наследует» без маркера; исходный `{}` со
    старыми отличиями → клон получает кандидата (его блоки), хоста клону нет."""
    from apps.events.services import create_series

    ev = _mark(event(), {"v": 1, "src": "migrate", "lh": "h2"})
    (clone,) = create_series(ev, interval="weekly", count=1)
    assert stored(clone) == {"v": 1}

    old = legacy(event())
    host = f"event:{old.pk.hex}"
    set_config(site, page_blocks={host: [text_block("ev-alt", "Alter Block")]})
    before = _hosts(site)
    (clone,) = create_series(old, interval="weekly", count=1)
    value = stored(clone)
    assert "rows" in value and "src" not in value
    assert "Alter Block" in _titles(value)
    assert _hosts(site) == before  # хоста `event:<клон>` нет


# 51 ───────────────────────────────────────────────────────────────────────────────────────


def _ended(**kw):
    now = timezone.now()
    ends = now - timedelta(hours=1)
    return promo(
        status="ended", recurrence="daily", starts_at=ends - timedelta(hours=1), ends_at=ends, **kw
    )


def _heir_of(parent):
    from apps.promotions.models import Promotion
    from apps.promotions.tasks import roll_due_recurring

    assert roll_due_recurring(timezone.now()) == 1
    return Promotion.objects.exclude(pk=parent.pk).get()


def test_m6_heir_gets_structure_not_host(site):
    """Наследник повторяющейся акции — копия родителя в поле, а не хост (Л8)."""
    parent = _ended()
    own = _own(site, "promo", parent, [text_block("pr-own", "Mittagstisch")], src="seed")
    before = _hosts(site)
    heir = _heir_of(parent)
    value = stored(heir)
    assert "src" not in value
    ids = [r.get("id") or r.get("key") for r in own["rows"]]
    assert [r.get("id") or r.get("key") for r in value["rows"]] == ids
    assert _titles(value) == _titles(own)
    assert value["sections"] == own["sections"] and value["settings"] == own["settings"]
    assert _hosts(site) == before


def test_m6_heir_of_legacy_parent_keeps_blocks(site):
    """Родитель `{}` со старым хостом → наследник получает кандидата (Р1-6), хост не растёт."""
    parent = legacy(_ended())
    host = f"promo:{parent.pk.hex}"
    set_config(site, page_blocks={host: [text_block("pr-alt", "Tagesangebot")]})
    before = _hosts(site)
    heir = _heir_of(parent)
    value = stored(heir)
    assert "rows" in value and "Tagesangebot" in _titles(value)
    assert _hosts(site) == before
    assert f"promo:{heir.pk.hex}" not in before


# 52 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_page_axes_index_only_legacy(site):
    """`materialize_page_axes` (первое названное исключение) видит только объекты `{}`."""
    from apps.core import page_axes_objects as pao
    from apps.promotions.models import PromoGroupPage

    legacy(category(slug="alt", page_style="tabs"))
    _mark(category(slug="neu", page_style="tabs"))
    legacy(category(slug="alt-aus", page_style="tabs", is_active=False))
    _mark(category(slug="neu-aus", page_style="tabs", is_active=False))
    p_old = legacy(promo(page_style="plakat", group="Alt"))
    _mark(promo(page_style="plakat", group="Neu"))
    PromoGroupPage.objects.create(
        key="Neu", host=siteconfig.promo_group_host("Neu"), structure={"v": 1, "src": "seed"}
    )
    idx = pao.build_index()
    assert [c.slug for c in idx.categories] == ["alt"]
    assert idx.inactive_coded == ["alt-aus"]
    assert [p.hex for p in idx.promos] == [p_old.pk.hex]
    assert idx.groups == ["Alt"]
    assert "Neu" in idx.marked_groups


# 53 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_pin_skips_marked_and_pins_legacy_in_config(site, settings):
    """`_pin_own_categories` — второе названное исключение: закрепляет в конфиге только
    категории `{}`; категории с `v` пропускает."""
    from apps.core import page_settings

    settings.PAGE_LEGACY_READ = True
    legacy(category(slug="alt", page_style="tabs"))
    _mark(category(slug="neu", page_style="tabs"))
    out = page_settings.apply_override({}, "category_page_style", "magazin")
    blocks = out.get("page_blocks") or {}
    assert siteconfig.category_host("alt") in blocks
    assert siteconfig.category_host("neu") not in blocks


def test_m6_apply_override_has_no_db_writes(site, settings):
    """Р3-A10: `apply_override` чистая — показ черновика на GET в базу не пишет (сторож)."""
    from apps.core import page_settings

    settings.PAGE_LEGACY_READ = True
    legacy(category(slug="alt", page_style="tabs"))
    _mark(category(slug="neu", page_style="tabs"))
    with CaptureQueriesContext(connection) as ctx:
        page_settings.apply_override({}, "category_page_style", "magazin")
    writes = [
        q["sql"]
        for q in ctx.captured_queries
        if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
    ]
    assert writes == []


# 54 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_reader_and_writer_normalize_agree_at_cap(site):
    """Р3-A9: потолок хостов один для писателя конфига и витрины — `_page_block_hosts` без
    параметров «кого не считать»; мёртвые хосты (объекты с `v`) считаются, как все: занимают
    место под потолком и вытесняют последний живой хост."""
    assert list(inspect.signature(siteconfig._page_block_hosts).parameters) == ["raw"]
    cap = siteconfig._MAX_CATEGORY_HOSTS
    dead = _mark(category(slug="aaa-tot"))  # по алфавиту — первым
    blocks = {siteconfig.category_host(dead.slug): [text_block("dead", "x")]}
    for i in range(cap):
        blocks[siteconfig.category_host(f"c{i:03d}")] = [text_block(f"c{i}", "x")]
    kept = set(siteconfig.normalize({"page_blocks": blocks})["page_blocks"])
    cats = [h for h in kept if h.startswith(siteconfig.CATEGORY_HOST_PREFIX)]
    assert len(cats) == cap
    assert siteconfig.category_host(dead.slug) in kept
    assert siteconfig.category_host(f"c{cap - 1:03d}") not in kept


def test_m6_only_named_exceptions_create_legacy_hosts(site, settings):
    """§4.4 №1: после переноса (все объекты с `v`) клон серии, наследник акции, смена слага
    категории и закрепление своих шаблонов категорий не добавляют старых хостов."""
    from apps.catalog.forms import move_category_blocks
    from apps.catalog.models import Category
    from apps.core import page_settings
    from apps.events.services import create_series

    ev = _mark(event())
    parent = _mark(_ended())
    cat = _mark(category(slug="alt", page_style="tabs"))
    cfg = {
        "page_blocks": {
            f"event:{ev.pk.hex}": [text_block("e1", "Tot")],
            f"promo:{parent.pk.hex}": [text_block("p1", "Tot")],
            siteconfig.category_host("alt"): [text_block("c1", "Tot")],
        }
    }
    set_config(site, **cfg)
    before = _hosts(site)
    create_series(ev, interval="weekly", count=1)
    _heir_of(parent)
    Category.objects.filter(pk=cat.pk).update(slug="neu")
    move_category_blocks("alt", "neu")
    assert _hosts(site) <= before
    settings.PAGE_LEGACY_READ = True
    site.refresh_from_db()
    out = page_settings.apply_override(site.site_config, "category_page_style", "magazin")
    new = {h for h in (out.get("page_blocks") or {}) if os_.is_structure_host(h)}
    assert new <= before


# 55 ───────────────────────────────────────────────────────────────────────────────────────


def _rename(cat, slug):
    from apps.catalog.forms import CategoryForm

    form = CategoryForm(
        data={
            "name_de": "Kategorie",
            "name_en": "",
            "slug": slug,
            "icon": "",
            "sort_order": "0",
            "parent": "",
        },
        instance=cat,
    )
    assert form.is_valid(), form.errors
    return form.save()


def test_m6_slug_reuse_ignores_dead_host(site):
    """Мёртвый хост помеченной категории не едет за слагом и не достаётся новой категории
    со старым слагом (A-12)."""
    from apps.catalog.models import Category

    cat = _mark(category(slug="alt"))
    host = siteconfig.category_host("alt")
    set_config(
        site,
        page_blocks={host: [text_block("c-tot", "Tot")]},
        seo={"pages": {host: {"title": "Alt"}}},
    )
    _rename(cat, "neu")
    site.refresh_from_db()
    blocks = site.site_config.get("page_blocks") or {}
    assert host not in blocks and siteconfig.category_host("neu") not in blocks
    # SEO страницы и места баннеров по-прежнему едут за адресом
    assert site.site_config["seo"]["pages"] == {siteconfig.category_host("neu"): {"title": "Alt"}}
    reuse = Category.objects.create(name={"de": "Wieder"}, slug="alt")
    assert os_.state_of(reuse) == os_.STATE_INHERIT
    assert "Tot" not in _titles(os_.candidate(site.site_config, os_.ref("category", reuse), reuse))


def test_m6_category_structure_survives_slug_change(site):
    """Своя структура едет со строкой категории; старого хоста новому слагу не создаётся."""
    cat = category(slug="alt")
    own = _own(site, "category", cat, [text_block("c-own", "Eigen")])
    set_config(site, page_blocks={siteconfig.category_host("alt"): [text_block("c-tot", "Tot")]})
    _rename(cat, "neu")
    assert stored(cat) == own
    assert _hosts(site) == set()
    page = os_.page(site.site_config, "category", type(cat).objects.get(pk=cat.pk))
    assert "Eigen" in [(r.get("data") or {}).get("title") for r in page.rows if r.get("id")]


# 56 ───────────────────────────────────────────────────────────────────────────────────────


def _dirty(obj, row):
    """Сырая порча копии мимо писателя (старые данные, которые обходчик снимает)."""
    value = stored(obj)
    value = {**value, "rows": [*value["rows"], row]}
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=value)
    obj.structure = value


@pytest.fixture
def spy(monkeypatch):
    calls: list = []
    real = os_.patch_system

    def wrapper(refs, transform, *, caller):
        refs = list(refs)
        calls.append((caller, refs))
        return real(refs, transform, caller=caller)

    monkeypatch.setattr(os_, "patch_system", wrapper)
    return calls


@pytest.mark.xfail(
    strict=True, reason="M6c2: patch_system читает сырую копию для чисток (DR-HIGH M6b2)"
)
def test_m6_walkers_cover_structures(site, spy):
    """§6.2 Б: обходчики формата блоков идут и по своим структурам (`walk`) и пишут только
    через `patch_system` своей строкой `PATCH_CALLERS`; чистые копии не трогают. Каждый
    реально снимает строку из сохранённой копии; повторный проход находит 0."""
    from apps.core import list_blocks
    from apps.core.management.commands import detach_quick_links, drop_stray_site_search

    clean = category(slug="sauber")
    _own(site, "category", clean, [text_block("c-ok", "Ok")])
    scoped, search, hero = category(slug="a"), category(slug="b"), category(slug="c")
    for cat in (scoped, search, hero):
        _own(site, "category", cat, [text_block(f"c-{cat.slug}", "Eigen")])
    _dirty(
        scoped,
        {
            "key": "list",
            "id": "l1",
            "data": {"source": "promotions", "type": "T", "cols": 3, "scope": "type"},
        },
    )
    _dirty(search, {"key": "site_search", "id": "s1", "data": {}})
    _dirty(hero, {"key": "text", "id": "h1", "data": {"title": "x", "hero_widget": "stays"}})
    clean_before = stored(clean)

    def refs(caller):
        return {r for c, rs in spy if c == caller for r in rs}

    def rows(obj):
        return stored(obj)["rows"]

    cfg = dict(site.site_config or {})
    got = list_blocks.apply_type_scope_copies(cfg)
    assert refs("type_scope") == {os_.ref("category", scoped)}
    assert got.done == 1 and got.skipped == 0
    assert not [r for r in rows(scoped) if "scope" in (r.get("data") or {})]
    assert list_blocks.apply_type_scope_copies(dict(site.site_config or {})) is None

    found, got = drop_stray_site_search.patch_copies(site, dry_run=True)
    assert found == 1 and got is None
    found, got = drop_stray_site_search.patch_copies(site)
    assert found == 1 and refs("site_search") == {os_.ref("category", search)}
    assert got.done == 1 and got.skipped == 0
    assert not [r for r in rows(search) if r.get("key") == "site_search"]
    assert drop_stray_site_search.patch_copies(site) == (0, None)

    found, got = detach_quick_links.patch_copies(site)
    assert found == 1 and refs("quick_links") == {os_.ref("category", hero)}
    assert got.done == 1 and got.skipped == 0
    assert not [r for r in rows(hero) if "hero_widget" in (r.get("data") or {})]
    assert detach_quick_links.patch_copies(site) == (0, None)

    assert os_.ref("category", clean) not in {r for _c, rs in spy for r in rs}
    assert stored(clean) == clean_before


# 117 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_residue_skips_marked(site):
    """§8.1 №9 (Р3-A11): объект с `v` старые коды шаблонов игнорирует — остатком FB-31.7 не
    считается (категория, неактивная категория, акция, группа)."""
    from apps.core import page_axes_residue
    from apps.promotions.models import PromoGroupPage
    from apps.tenants.models import Tenant

    legacy(category(slug="alt", page_style="tabs"))
    _mark(category(slug="neu", page_style="tabs"))
    _mark(category(slug="neu-aus", page_style="tabs", is_active=False))
    p_new = _mark(promo(page_style="plakat", group="Neu"))
    PromoGroupPage.objects.create(
        key="Neu", host=siteconfig.promo_group_host("Neu"), structure={"v": 1, "src": "seed"}
    )
    set_config(site, promo_groups={"Neu": {"style": "plakat"}})
    Tenant.objects.filter(pk=site.pk).update(schema_name="public")
    site.refresh_from_db()
    reasons = page_axes_residue.tenant_residue(site)
    assert "view:category:alt" in reasons
    assert not [r for r in reasons if "neu" in r.lower() or p_new.pk.hex in r]


# сквозные строки среза ─────────────────────────────────────────────────────────────────────


def test_m6_object_host_kinds_derived_from_kinds():
    """§11 «Цепочки»: `siteconfig.OBJECT_HOST_KINDS` — вывод из `object_structure.KINDS`."""
    tree = ast.parse((ROOT / "apps/tenants/siteconfig.py").read_text())
    value = next(
        n.value
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(getattr(t, "id", "") == "OBJECT_HOST_KINDS" for t in n.targets)
    )
    assert "object_structure" in ast.unparse(value)
    assert siteconfig.OBJECT_HOST_KINDS == os_.object_host_kinds()
