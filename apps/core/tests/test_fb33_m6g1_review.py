"""FB-33 стопка 19 M6g1 — правки ревью (круг 1), план `docs/fb33-stack19-plan-2026-12-02.md`
§4.8 (G1–G9). Перенос `seite:<slug>` (`apps/core/structure_migration.py`), писатель
`apps/core/object_structure.py`, команда `migrate_object_structures`.
"""

from __future__ import annotations

import logging

import pytest
from django.core.management import call_command
from django.db import connection

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    category,
    full_rights,
    legacy,
    product,
    promo,
    set_config,
    site_ctx,
    stored,
    text_block,
)

pytestmark = pytest.mark.django_db

OK = lambda r, obj, v, **kw: True  # noqa: E731 — сверка HTML «совпало»


@pytest.fixture
def site():
    yield from site_ctx()


@pytest.fixture
def sm():
    from apps.core import structure_migration

    return structure_migration


def _page(slug=None, **kw):
    import uuid

    from apps.core.models import ContentPage

    tag = uuid.uuid4().hex[:6]
    return ContentPage.objects.create(
        slug=slug or f"seite-{tag}",
        title=f"Seite {tag}",
        body="<p>Haupttext</p>",
        is_published=True,
        **kw,
    )


def _rows(value) -> list:
    return [r.get("id") for r in (value or {}).get("rows") or [] if r.get("id")]


def _reset(r, obj, user):
    """Сброс владельцем с экрана — пользовательский вход писателя."""
    return os_.write(r, None, user=user, base=os_.fingerprint(stored(obj)))


def _migrated_copy(site, sm):
    page = legacy(_page())
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
            f"seite:{page.slug}": [text_block("pb-own", "Eigener Block")],
        },
    )
    sm.migrate_schema(site, render_check=OK)
    assert _rows(stored(page)) == ["pb-own"] and stored(page)["src"] == "migrate"
    return page


# ───────── G1: сброс владельцем не отменяется переносом ─────────


def test_m6g1_g1_reset_survives_next_migrate(site, sm, monkeypatch, capsys):
    page = _migrated_copy(site, sm)
    user = full_rights(monkeypatch)
    r = os_.ref("text", page)
    _reset(r, page, user)
    value = stored(page)
    assert "rows" not in value and "src" not in value
    assert value.get("lh") == sm.legacy_hash(sm._fresh_config(site), r, page)

    report = sm.migrate_schema(site, render_check=OK)
    assert "rows" not in stored(page)
    assert not report.own and not report.skipped
    assert not sm.residue_schema(site).residue
    call_command("migrate_object_structures", schema=site.schema_name, verify_render="0")
    assert "Готово" in capsys.readouterr().out
    assert "rows" not in stored(page)


def test_m6g1_g1_reset_survives_rename(site, sm, monkeypatch):
    from apps.core import content_pages

    page = _migrated_copy(site, sm)
    user = full_rights(monkeypatch)
    _reset(os_.ref("text", page), page, user)
    page.refresh_from_db()
    content_pages.save_page(
        page, title=page.title, slug=f"{page.slug}-neu", body=page.body, is_published=True
    )
    assert f"seite:{page.slug}" in (sm._fresh_config(site).get("page_blocks") or {})
    report = sm.migrate_schema(site, render_check=OK)
    assert "rows" not in stored(page) and not report.own
    assert not sm.residue_schema(site).residue


def test_m6g1_g1_reset_survives_undo(site, sm, monkeypatch):
    page = _migrated_copy(site, sm)
    user = full_rights(monkeypatch)
    _reset(os_.ref("text", page), page, user)
    kept = stored(page)
    call_command("migrate_object_structures", schema=site.schema_name, undo=True)
    assert stored(page) == kept  # не помечено переносом — откат не трогает
    report = sm.migrate_schema(site, render_check=OK)
    assert "rows" not in stored(page) and not report.own
    assert not sm.residue_schema(site).residue


def test_m6g1_g1_user_copy_of_text_keeps_lh_other_kinds_unchanged(site, sm, monkeypatch):
    """Копия владельца у `text` тоже держит `lh` (её старые данные — не остаток); у прочих
    видов запись писателя прежняя (`{"v": 1}` без маркеров)."""
    page = legacy(_page())
    item = legacy(product())
    set_config(
        site,
        page_blocks={
            f"seite:{page.slug}": [text_block("pb-own", "Eigener Block")],
            f"product:{item.pk.hex}": [text_block("pb-p", "Nur hier")],
        },
    )
    user = full_rights(monkeypatch)
    r = os_.ref("text", page)
    body = os_.candidate(sm._fresh_config(site), r, page)
    os_.write(r, body, user=user, base=os_.fingerprint(stored(page)))
    value = stored(page)
    assert _rows(value) == ["pb-own"] and "src" not in value
    assert value["lh"] == sm.legacy_hash(sm._fresh_config(site), r, page)
    assert all(ident != str(page.pk) for _k, ident, _w in sm.residue_schema(site).residue)
    p = os_.ref("product", item)
    _reset(p, item, user)
    assert stored(item) == {"v": os_.VERSION}


def test_m6g1_g1_born_reset_without_old_data_stays_plain(site, sm, monkeypatch):
    """Старых данных нет — сброс как прежде `{"v": 1}` (позже записанные блоки — E1)."""
    page = _page()
    user = full_rights(monkeypatch)
    _reset(os_.ref("text", page), page, user)
    assert stored(page) == {"v": os_.VERSION}


# ───────── G2: переводы своих блоков — со старого хоста ─────────


@pytest.mark.parametrize("shared_tr", [False, True])
@pytest.mark.parametrize("born", [False, True])
def test_m6g1_g2_text_translations_from_old_host(site, sm, shared_tr, born):
    page = _page() if born else legacy(_page())
    host = f"seite:{page.slug}"
    en = {"page_blocks": {host: [{"data": {"title": "Own block"}}]}}
    if shared_tr:
        en["page_blocks"]["textseite"] = [{"data": {"title": "For all text pages"}}]
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
            host: [text_block("pb-own", "Eigener Block")],
        },
        i18n={"en": en},
    )
    report = sm.migrate_schema(site, render_check=OK)
    assert not report.skipped.get(sm.SKIP_SIGNATURE), report.lines()
    assert report.own["text"] == 1
    value = stored(page)
    assert _rows(value) == ["pb-own"]
    assert value["i18n"]["en"]["pb-own"]["data"]["title"] == "Own block"


def test_m6g1_g2_category_translations_from_old_host(site, sm):
    """Ветка `category`: витрина `{}` со своей схемой читает переводы `catalog:<slug>` —
    подпись «до» тем же путём."""
    cat = legacy(category())
    host = f"catalog:{cat.slug}"
    set_config(
        site,
        page_blocks={host: [text_block("pb-c", "Eigene Kategorie")]},
        i18n={"en": {"page_blocks": {host: [{"data": {"title": "Own category"}}]}}},
    )
    page = os_.page(os_._norm(sm._fresh_config(site)), "category", cat)
    assert page.i18n["en"]["pb-c"]["data"]["title"] == "Own category"
    report = sm.migrate_schema(site, render_check=OK)
    assert not report.skipped.get(sm.SKIP_SIGNATURE), report.lines()
    assert report.own["category"] == 1


def test_m6g1_g2_promo_group_translations_from_old_host(site, sm):
    """Ветка `promo_group`: витрина группы без строки читает свой хост и его переводы."""
    from apps.tenants import siteconfig

    promo(group="Sommer")
    host = siteconfig.promo_group_host("Sommer")
    set_config(
        site,
        page_blocks={host: [text_block("pb-g", "Gruppe")]},
        i18n={"en": {"page_blocks": {host: [{"data": {"title": "Group"}}]}}},
    )
    page = os_.page(os_._norm(sm._fresh_config(site)), "promo_group", "Sommer")
    assert page.i18n["en"]["pb-g"]["data"]["title"] == "Group"
    report = sm.migrate_schema(site, render_check=OK)
    assert not report.skipped.get(sm.SKIP_SIGNATURE), report.lines()
    assert report.own["promo_group"] == 1


# ───────── G3: рождённая без отличия и «claimed» — пометка с `lh` ─────────


@pytest.mark.xfail(strict=True, reason="M6g1 круг 2: G12 пометка рождённой без src")
def test_m6g1_g3_born_same_marked_with_lh(site, sm, capsys):
    page = _page()
    same = [text_block("pb-t", "Für alle Textseiten")]
    set_config(site, page_blocks={"textseite": same, f"seite:{page.slug}": same})
    lh = sm.legacy_hash(sm._fresh_config(site), os_.ref("text", page), page)
    call_command("migrate_object_structures", schema=site.schema_name, verify_render="all")
    out = capsys.readouterr().out
    assert "Готово" in out
    assert stored(page) == {"v": os_.VERSION, "lh": lh}  # G12: без `src`
    assert not sm.residue_schema(site).residue


@pytest.mark.xfail(strict=True, reason="M6g1 круг 2: G12 пометка рождённой без src")
def test_m6g1_g3_born_claimed_marked_with_lh(site, sm, capsys):
    from apps.core.models import ContentPage

    first = legacy(_page())
    old = first.slug
    set_config(site, page_blocks={f"seite:{old}": [text_block("pb-own", "Alter Block")]})
    sm.migrate_schema(site, render_check=OK)
    assert "rows" in stored(first)
    ContentPage.objects.filter(pk=first.pk).update(slug=f"{old}-neu")
    born = _page(slug=old)
    lh = sm.legacy_hash(sm._fresh_config(site), os_.ref("text", born), born)
    call_command("migrate_object_structures", schema=site.schema_name, verify_render="all")
    out = capsys.readouterr().out
    assert f"NOTE claimed text {born.pk}" in out and "Готово" in out
    assert stored(born) == {"v": os_.VERSION, "lh": lh}  # G12: без `src`


# ───────── G4: памятка и эталонный `lh` ─────────


def test_m6g1_g4_old_memo_version_rechecked(site, sm):
    """Пропуск, записанный памяткой прошлой версии сверки, сверяется заново; той же версии —
    «без изменений»."""
    from django.core.cache import cache

    from apps.core import config_migration

    page = legacy(_page())
    set_config(site, page_blocks={f"seite:{page.slug}": [text_block("pb-own", "Eigener Block")]})
    chash = config_migration.config_hash(sm._fresh_config(site))
    key = os_.SKIPPED_CACHE.format(schema=site.schema_name)
    stamp = sm._stamp(page, chash)
    cache.set(key, {f"text:{page.pk}": stamp}, 60)
    report = sm.migrate_schema(site, dry_run=True, render_check=OK)
    assert ("text", str(page.pk)) in report.skipped[sm.SKIP_UNCHANGED]
    cache.set(key, {f"text:{page.pk}": [2, *stamp[1:]]}, 60)
    report = sm.migrate_schema(site, render_check=OK)
    assert ("text", str(page.pk)) not in report.skipped[sm.SKIP_UNCHANGED]
    assert report.own["text"] == 1


def test_m6g1_g4_product_lh_formula_pinned(site, sm):
    """К17: формула `lh` прежних видов не менялась — эталон."""
    item = legacy(product())
    set_config(site, page_blocks={f"product:{item.pk.hex}": [text_block("pb-own", "Nur hier")]})
    lh = sm.legacy_hash(sm._fresh_config(site), os_.ref("product", item), item)
    assert lh == "bdc477c276c3e0a13581df09a52ebb64323c7976"


# ───────── G5: хосты `seite:` в сканере ─────────


def test_m6g1_g5_scan_reports_dead_and_overcap_seite_hosts(site, sm):
    pages = [_page(slug=f"s{n:02d}") for n in range(41)]
    blocks = {f"seite:{p.slug}": [text_block(f"pb-{n}", "B")] for n, p in enumerate(pages)}
    blocks["seite:nicht-da"] = [text_block("pb-x", "Weg")]
    blocks["seite:ueber-uns"] = [text_block("pb-u", "Über uns")]
    config = {"page_blocks": blocks}
    report = sm.Report(schema=site.schema_name)
    sm._scan_hosts(config, os_._norm(config), report)
    assert f"seite:{os_.fingerprint('nicht-da')[:12]}" in report.notes["ghost"]
    assert not any("ueber" in g for g in report.notes["ghost"])
    assert len(report.notes["ghost"]) == 1
    over = [x for x in report.notes["overcap"] if x[0] == "text"]
    kept = set(os_._norm(config).get("page_blocks") or {})
    expect = {("text", str(p.pk)) for p in pages if f"seite:{p.slug}" not in kept}
    assert expect and set(over) == expect


# ───────── G6: сверка HTML рождённой ─────────


def test_m6g1_g6_born_render_checked(site, sm):
    """Рождённая с копией — рендер «после» сверяется (сбой — `render_error`)."""
    born = _page()
    set_config(site, page_blocks={f"seite:{born.slug}": [text_block("pb-own", "Eigener Block")]})
    seen = []

    def check(r, obj, value, **kw):
        seen.append(kw)
        raise RuntimeError("render down")

    report = sm.migrate_schema(site, render_check=check)
    assert seen == [{"born": True}]
    assert ("text", str(born.pk)) in report.skipped[sm.SKIP_RENDER_ERROR]
    assert "rows" not in stored(born)


@pytest.mark.xfail(strict=True, reason="M6g1 круг 2: G11 неопубликованная рождённая — не сверено")
def test_m6g1_g6_command_render_check_born(site, sm):
    from apps.core.management.commands import migrate_object_structures as cmd

    born = _page()
    set_config(site, page_blocks={f"seite:{born.slug}": [text_block("pb-own", "Eigener Block")]})
    r = os_.ref("text", born)
    value, _lh = sm._prepare({"config": sm._fresh_config(site)}, r, born)
    shown = {"v": os_.VERSION, **value}
    try:
        check = cmd.render_check(site)
        assert check(r, born, shown, born=True) is True
        assert stored(born) == {"v": os_.VERSION}  # откатано
        # G11: неопубликованная — «после» 404 анониму: «не сверено» (None), не сбой
        type(born).objects.filter(pk=born.pk).update(is_published=False)
        assert check(r, born, shown, born=True) is None
        assert stored(born) == {"v": os_.VERSION}
    finally:
        connection.set_schema_to_public()
        connection.tenant = site


# ───────── G7: порядок, битый конфиг, журнал ─────────


def test_m6g1_g7_born_note_only_after_write(site, sm, monkeypatch):
    born = _page()
    set_config(site, page_blocks={f"seite:{born.slug}": [text_block("pb-own", "Eigener Block")]})
    real = sm._write_one

    def racing(*args, **kw):
        os_.write_system(
            os_.ref("text", born),
            None,
            caller="seed",
            src="seed",
            base=os_.fingerprint(stored(born)),
        )
        return real(*args, **kw)

    monkeypatch.setattr(sm, "_write_one", racing)
    report = sm.migrate_schema(site, render_check=OK)
    assert ("text", str(born.pk)) in report.skipped[sm.SKIP_CHANGED]
    assert ("text", str(born.pk)) not in report.notes["born"]


def test_m6g1_g7_born_selected_after_objects(site, sm, monkeypatch):
    calls = []
    real_objects, real_born = sm._objects, sm._born

    def objects(kind):
        yield from real_objects(kind)
        calls.append(("objects_done", kind))

    def born(kind, config):
        calls.append(("born", kind))
        return real_born(kind, config)

    monkeypatch.setattr(sm, "_objects", objects)
    monkeypatch.setattr(sm, "_born", born)
    sm.migrate_schema(site, render_check=OK)
    assert calls.index(("objects_done", "text")) < calls.index(("born", "text"))


def test_m6g1_g7_broken_born_config_does_not_stop_mass(site, sm, monkeypatch):
    plain = legacy(_page())

    def broken(kind, config):
        raise TypeError("config")

    monkeypatch.setattr(sm, "_born", broken)
    report = sm.migrate_schema(site, render_check=OK)
    assert ("text", "-") in report.skipped[sm.SKIP_INVALID]
    assert not [x for x in report.failed if x[0] == "text"]
    assert stored(plain) == {"v": os_.VERSION, "src": "migrate", "lh": sm.EMPTY_LH}
    with pytest.raises(sm._BAD_DATA):
        list(sm._born("text", {"page_blocks": ["seite:x"]}))
    with pytest.raises(sm._BAD_DATA):
        list(sm._born("text", {"i18n": ["en"]}))


def test_m6g1_g7_marked_lh_failure_logged(site, sm, monkeypatch, caplog):
    _migrated_copy(site, sm)

    def boom(*a, **kw):
        raise TypeError("x")

    monkeypatch.setattr(sm, "legacy_hash", boom)
    with caplog.at_level(logging.WARNING, logger=sm.logger.name):
        assert sm._marked_lh("text", sm._fresh_config(site)) == set()
    assert any("TypeError" in rec.getMessage() for rec in caplog.records)


# ───────── G9: откат копии рождённой ─────────


def test_m6g1_g9_undo_born_copy_back_to_legacy(site, sm):
    """Осознанно: откат копии рождённой — `{}` (пометка «рождена» теряется), витрина
    показывает те же блоки старым путём, следующий перенос — снова копия."""
    born = _page()
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
            f"seite:{born.slug}": [text_block("pb-own", "Eigener Block")],
        },
    )
    sm.migrate_schema(site, render_check=OK)
    born.refresh_from_db()
    config = sm._fresh_config(site)
    shown = sm.signature(config, "text", born)
    call_command("migrate_object_structures", schema=site.schema_name, undo=True)
    assert stored(born) == {}
    born.refresh_from_db()
    assert sm.signature(config, "text", born) == shown
    report = sm.migrate_schema(site, render_check=OK)
    assert report.own["text"] == 1 and _rows(stored(born)) == ["pb-own"]


# ═════════ круг 2 (G11–G15) ═════════

R2 = "M6g1 круг 2: {}"


# ───────── G11: неопубликованная рождённая ─────────


def test_m6g1_g11_command_render_page_without_copy_blocks_fails(site, sm, monkeypatch):
    """Страница отдалась, но без блоков копии — сбой (ядро — `render_error`)."""
    from apps.core import page_axes_migration
    from apps.core.management.commands import migrate_object_structures as cmd

    born = _page()
    set_config(site, page_blocks={f"seite:{born.slug}": [text_block("pb-own", "Eigener Block")]})
    r = os_.ref("text", born)
    value, _lh = sm._prepare({"config": sm._fresh_config(site)}, r, born)

    class Bare:
        def at(self, config, path):
            return "<main><p>Haupttext</p></main>"

    monkeypatch.setattr(page_axes_migration, "renderer", lambda tenant: Bare())
    try:
        check = cmd.render_check(site)
        with pytest.raises(RuntimeError):
            check(r, born, {"v": os_.VERSION, **value}, born=True)
    finally:
        connection.set_schema_to_public()
        connection.tenant = site


@pytest.mark.xfail(strict=True, reason=R2.format("G11 неопубликованная рождённая — копия"))
def test_m6g1_g11_unpublished_born_copy_written(site, sm, capsys):
    born = _page()
    type(born).objects.filter(pk=born.pk).update(is_published=False)
    set_config(site, page_blocks={f"seite:{born.slug}": [text_block("pb-own", "Eigener Block")]})
    call_command("migrate_object_structures", schema=site.schema_name, verify_render="all")
    out = capsys.readouterr().out
    assert f"NOTE render_unverified text {born.pk}" in out, out
    assert "Готово" in out
    assert _rows(stored(born)) == ["pb-own"]


# ───────── G12: откат пометки рождённой ─────────


def _claimed_born(site, sm):
    from apps.core.models import ContentPage

    first = legacy(_page())
    old = first.slug
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
            f"seite:{old}": [text_block("pb-own", "Alter Block")],
        },
    )
    sm.migrate_schema(site, render_check=OK)
    ContentPage.objects.filter(pk=first.pk).update(slug=f"{old}-neu")
    return _page(slug=old)


def _same_born(site, sm):
    page = _page()
    same = [text_block("pb-t", "Für alle Textseiten")]
    set_config(site, page_blocks={"textseite": same, f"seite:{page.slug}": same})
    return page


@pytest.mark.xfail(strict=True, reason=R2.format("G12 откат пометки рождённой"))
@pytest.mark.parametrize("case", ["claimed", "born_same"])
def test_m6g1_g12_undo_keeps_born_mark(site, sm, case):
    born = (_claimed_born if case == "claimed" else _same_born)(site, sm)
    r = os_.ref("text", born)
    lh = sm.legacy_hash(sm._fresh_config(site), r, born)
    sm.migrate_schema(site, render_check=OK)
    mark = {"v": os_.VERSION, "lh": lh}
    assert stored(born) == mark
    sm.undo_schema(site)  # у «claimed» копия переименованной остаётся (`lh_mismatch`)
    assert stored(born) == mark
    born.refresh_from_db()
    config = sm._fresh_config(site)
    shown = sm.signature(config, "text", born)
    assert shown == sm.signature(config, "text", born, {"v": os_.VERSION})  # общая «Textseite»
    assert "Alter Block" not in repr(shown) and "Für alle Textseiten" in repr(shown)
    report = sm.migrate_schema(site, render_check=OK)
    assert not report.own and not report.inherit and not report.skipped, report.lines()
    assert stored(born) == mark
    assert not sm.residue_schema(site).residue


# ───────── G13: `lh` без `src` — только `BORN_KINDS`, `lh=` — только перенос ─────────


@pytest.mark.xfail(strict=True, reason=R2.format("G13 lh без src у product"))
def test_m6g1_g13_product_lh_without_src_refused(site):
    from apps.core.site_schema import SchemaError

    item = product()
    r = os_.ref("product", item)
    body = {**os_.inherit_body(site.site_config or {}, r), "lh": "x"}
    with pytest.raises(SchemaError):
        os_._check(r, os_.materialize("product", body), system=True)
    assert os_._markers({"v": os_.VERSION, "lh": "x"}, "product") == {}


def test_m6g1_g13_text_lh_without_src_allowed(site):
    page = _page()
    r = os_.ref("text", page)
    body = {**os_.inherit_body(site.site_config or {}, r), "lh": "x"}
    assert os_._check(r, os_.materialize("text", body), system=True)["lh"] == "x"


@pytest.mark.xfail(strict=True, reason=R2.format("G13 write_system(lh=) только переносу"))
def test_m6g1_g13_write_system_lh_only_migrate(site):
    from apps.core.site_schema import SchemaError

    page = _page()
    item = product()
    r = os_.ref("text", page)
    base = os_.fingerprint(stored(page))
    with pytest.raises(SchemaError):
        os_.write_system(r, None, caller="seed", src="migrate", base=base, lh="x")
    with pytest.raises(SchemaError):
        os_.write_system(r, None, caller="seed", base=base, lh="x")
    p = os_.ref("product", item)
    with pytest.raises(SchemaError):
        os_.write_system(p, None, caller="migrate", base=os_.fingerprint(stored(item)), lh="x")
    assert stored(page) == {"v": os_.VERSION}


# ───────── G14: системные слаги сканера — по модулям ─────────


@pytest.mark.xfail(strict=True, reason=R2.format("G14 versand без заказов"))
def test_m6g1_g14_scan_versand_without_orders(site, sm):
    from apps.tenants.models import Tenant

    disabled = [*(site.disabled_modules or []), "orders"]
    Tenant.objects.filter(pk=site.pk).update(disabled_modules=disabled)
    site.disabled_modules = disabled
    connection.tenant = site
    assert "versand" not in os_.text_system_slugs()
    config = {"page_blocks": {"seite:versand": [text_block("pb-v", "Versand")]}}
    report = sm.Report(schema=site.schema_name)
    sm._scan_hosts(config, os_._norm(config), report)
    assert f"seite:{os_.fingerprint('versand')[:12]}" in report.notes["ghost"]


# ───────── G15: запись владельца держит хост от новичка ─────────


@pytest.mark.xfail(strict=True, reason=R2.format("G15 запись владельца держит хост"))
@pytest.mark.parametrize("how", ["reset", "copy"])
def test_m6g1_g15_owner_record_claims_host(site, sm, monkeypatch, how):
    from apps.core.models import ContentPage

    first = legacy(_page())
    old = first.slug
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
            f"seite:{old}": [text_block("pb-own", "Alter Block")],
        },
    )
    user = full_rights(monkeypatch)
    r = os_.ref("text", first)
    if how == "reset":
        _reset(r, first, user)
    else:
        body = os_.candidate(sm._fresh_config(site), r, first)
        os_.write(r, body, user=user, base=os_.fingerprint(stored(first)))
    assert "src" not in stored(first) and stored(first).get("lh")
    # смена слага мимо `save_page` (старый хост остаётся, как у G3 «claimed»)
    ContentPage.objects.filter(pk=first.pk).update(slug=f"{old}-neu")
    newcomer = _page(slug=old)
    report = sm.migrate_schema(site, render_check=OK)
    assert ("text", str(newcomer.pk)) in report.notes["claimed"], report.lines()
    assert "rows" not in stored(newcomer)
