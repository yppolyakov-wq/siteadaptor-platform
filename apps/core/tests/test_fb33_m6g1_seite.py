"""FB-33 стопка 19 M6g1: перенос `seite:<slug>` → `ContentPage.structure` (ядро
`apps/core/structure_migration.py`, команда `migrate_object_structures`).

План `docs/fb33-stack19-plan-2026-12-02.md` §4.1 «M6g1», §4.5 E1, §3 (К15, К17, К18, ПБ-а),
§4.4 R11, §2а (CS-Cart не пишет структуру). Своя страница `{}` со своими блоками на
`seite:<slug>` — своя копия, пустая — «наследует»; страница, рождённая `{"v": 1}` после выката
стопки 18, с непустым `seite:<slug>` — тоже копия (E1); системные слаги («Über uns», «Versand»
при заказах) — не объекты вида `text` и перенос их не трогает (R11).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from django.core.management import call_command

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import legacy, set_config, site_ctx, stored, text_block

pytestmark = pytest.mark.django_db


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


def test_m6g_seite_with_blocks_transferred_empty_inherits(site, sm, capsys):
    """`{}` со своими блоками на `seite:<slug>` — своя копия (сверка HTML всех), пустая —
    «наследует» от переноса; повтор — 0 изменений; остаток 0; `--undo` — снова `{}`; мягкого
    удаления у страниц нет — корзина не переносится. Памятка прошлой версии и эталон `lh` —
    `test_fb33_m6g1_review.py` (G4)."""
    mine = legacy(_page())
    plain = legacy(_page())
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
            f"seite:{mine.slug}": [text_block("pb-own", "Eigener Block")],
        },
    )
    assert "text" not in sm.TRASH_KINDS and "text" in sm.CLAIM_KINDS

    dry = sm.migrate_schema(site, dry_run=True)
    assert dry.own["text"] == 1 and dry.inherit["text"] == 1
    assert stored(mine) == {} and stored(plain) == {}

    call_command("migrate_object_structures", schema=site.schema_name, verify_render="all")
    out = capsys.readouterr().out
    assert f"OWN text {mine.pk}" in out and "Готово" in out
    assert _rows(stored(mine)) == ["pb-own"] and stored(mine)["src"] == "migrate"
    assert stored(plain) == {"v": os_.VERSION, "src": "migrate", "lh": sm.EMPTY_LH}

    again = sm.migrate_schema(site)
    assert not again.own and not again.inherit and not again.skipped and not again.bumped
    assert not sm.residue_schema(site).residue

    call_command("migrate_object_structures", schema=site.schema_name, undo=True)
    assert stored(mine) == {} and stored(plain) == {}


def test_m6g_seite_claimed_host_not_copied(site, sm):
    """К18: хост `seite:<slug>`, отданный помеченной переносом странице (слаг сменился), —
    новичку со старым слагом его данные не копируются."""
    from apps.core.models import ContentPage

    first = legacy(_page())
    old = first.slug
    set_config(site, page_blocks={f"seite:{old}": [text_block("pb-own", "Alter Block")]})
    sm.migrate_schema(site, render_check=lambda r, obj, v, **kw: True)
    assert "rows" in stored(first)
    ContentPage.objects.filter(pk=first.pk).update(slug=f"{old}-neu")
    newcomer = legacy(_page(slug=old))
    report = sm.migrate_schema(site, render_check=lambda r, obj, v, **kw: True)
    assert ("text", str(newcomer.pk)) in report.notes["claimed"]
    assert "rows" not in stored(newcomer)


def test_m6g_born_text_page_with_legacy_blocks_transferred(site, sm):
    """E1: страница, рождённая `{"v": 1}` после выката стопки 18, с непустым `seite:<slug>`
    (вкладка формы до M6f1, импорт) — своя копия (`candidate(legacy=True)` →
    `write_system(caller="migrate")`); без блоков и помеченная сидером — не трогаются;
    идемпотентно; остаток — весь пуст (G4: посеянная страница со своим хостом — забота
    сидера M6g2)."""
    born = _page()
    empty = _page()
    seeded = _page()
    os_.write_system(
        os_.ref("text", seeded),
        None,
        caller="seed",
        src="seed",
        base=os_.fingerprint(stored(seeded)),
    )
    assert stored(born) == {"v": os_.VERSION}
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
            f"seite:{born.slug}": [text_block("pb-own", "Eigener Block")],
        },
    )
    sm.migrate_schema(site, dry_run=True)
    assert stored(born) == {"v": os_.VERSION}

    report = sm.migrate_schema(site, render_check=lambda r, obj, v, **kw: True)
    assert report.own["text"] == 1 and ("text", str(born.pk)) in report.owned
    value = stored(born)
    assert _rows(value) == ["pb-own"]
    assert value["src"] == "migrate" and value["lh"] != sm.EMPTY_LH
    assert stored(empty) == {"v": os_.VERSION}
    assert stored(seeded) == {"v": os_.VERSION, "src": "seed"}

    again = sm.migrate_schema(site, render_check=lambda r, obj, v, **kw: True)
    assert not again.own and not again.inherit and not again.skipped
    assert not sm.residue_schema(site).residue


def test_m6g_born_text_page_changed_under_lock_skipped(site, sm, monkeypatch):
    """E1: страница, которую владелец сохранил между кандидатом и записью, — «changed», копия
    не пишется поверх (base — отпечаток `{"v": 1}`, а не `{}`)."""
    born = _page()
    set_config(site, page_blocks={f"seite:{born.slug}": [text_block("pb-own", "Eigener Block")]})
    real = sm._write_one

    def racing(*args, **kw):
        r = os_.ref("text", born)
        os_.write_system(r, None, caller="seed", src="seed", base=os_.fingerprint(stored(born)))
        return real(*args, **kw)

    monkeypatch.setattr(sm, "_write_one", racing)
    report = sm.migrate_schema(site, render_check=lambda r, obj, v, **kw: True)
    assert ("text", str(born.pk)) in report.skipped[sm.SKIP_CHANGED]
    assert "rows" not in stored(born)


def test_m6g_system_text_pages_not_migrated(site, sm):
    """R11: системный слаг («Über uns») — хост типа `info`, не объект вида `text`: перенос его
    не выбирает (`_objects`), не метит, не зовёт незнакомой версией и не считает остатком."""
    from apps.core.models import ContentPage

    about = legacy(_page(slug="ueber-uns"))
    other = legacy(_page())
    set_config(site, page_blocks={"seite:ueber-uns": [text_block("pb-x", "Nicht hier")]})
    assert about.pk not in {r.key for r, _o in sm._objects("text")}
    report = sm.migrate_schema(site, render_check=lambda r, obj, v, **kw: True)
    assert stored(about) == {}
    assert report.inherit["text"] == 1 and stored(other)["src"] == "migrate"
    assert not any(ident == str(about.pk) for _k, ident, _w in sm.residue_schema(site).residue)

    ContentPage.objects.filter(pk=about.pk).update(structure={"v": 99})
    noted = sm.Report(schema=site.schema_name)
    sm._unknown_versions(noted)
    assert ("text", str(about.pk)) not in noted.notes["version"]
    assert not any(ident == str(about.pk) for _k, ident, _w in sm.residue_schema(site).residue)


#: имена хоста своей страницы и записи мимо писателя (G8: и префикс, и перенос блоков)
_CSCART_BANNED = frozenset({"text_host", "write_system", "PAGE_PREFIX", "move_page_blocks"})


def _cscart_tree():
    path = Path(__file__).resolve().parents[2] / "imports" / "cscart.py"
    return ast.parse(path.read_text(encoding="utf-8"))


def test_m6g_cscart_pages_via_writer(site):
    """ПБ-а (§2а): импорт CS-Cart создаёт страницу, которая наследует (`{"v": 1}`), и не пишет
    `structure` и хосты `seite:<slug>` мимо писателя — AST по `cscart.py` + поведение
    `apply_pages`."""
    from apps.core.models import ContentPage
    from apps.imports import cscart

    bad = []
    for node in ast.walk(_cscart_tree()):
        if isinstance(node, ast.keyword) and node.arg == "structure":
            bad.append(("keyword", node.lineno))
        elif isinstance(node, ast.Attribute) and node.attr == "structure":
            bad.append(("attr", node.lineno))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "seite:" in node.value:
                bad.append(("seite", node.lineno))
        elif isinstance(node, ast.Name) and node.id in _CSCART_BANNED:
            bad.append((node.id, node.lineno))
        elif isinstance(node, ast.Attribute) and node.attr in _CSCART_BANNED:
            bad.append((node.attr, node.lineno))
        elif isinstance(node, ast.alias) and node.name in _CSCART_BANNED:
            bad.append((node.name, getattr(node, "lineno", 0)))
    assert not bad, bad

    site_ = cscart.ScrapedSite(
        base="https://shop.example",
        pages={"zahlung": "<p>PayPal oder bar.</p>", "zahlung_title": "Zahlung"},
    )
    config = {"page_blocks": {"info": [text_block("pb-i", "Mein Text")]}}
    cscart.apply_pages(site_, config, fetch_image=lambda url: None)
    page = ContentPage.objects.get(slug="zahlung")
    assert stored(page) == {"v": os_.VERSION}
    assert os_.state_of(page) == os_.STATE_INHERIT
    assert not [h for h in (config.get("page_blocks") or {}) if h.startswith("seite:")]
