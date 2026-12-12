"""FB-33 стопка 19 M6g2 (стенд): экран «Seitenaufbau» наследующей страницы учителя и своей
текстовой страницы показывает блоки общего типа — как у всех видов (товар, Kombi, блог):
пунктиром «Auf allen Seiten dieser Art · dort bearbeiten» на своих местах.

Дефект стенда `scripts/fb33_m6_stack19_stand.py`: у учителя (`teacher@teacher:<hex>`) разделов
нет — общие строки терялись (`site_schema._with_shared_rows` клал их только между разделами);
у своей страницы (`text@seite:<slug>`) общие строки не искались вовсе (хост `seite:` — не
`<kind>:<hex>`). Правило одно для всех видов: вид страницы и её общий хост — по реестру
`object_structure.KINDS` (префикс хоста), без второго списка видов.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apps.core import object_structure as os_
from apps.core import site_schema
from apps.core.tests.test_fb33_m6a2_support import full_rights, set_config, text_block
from apps.core.tests.test_fb33_m6d1_kinds import _seed_copy, make
from apps.core.tests.test_fb33_m6e2_screen import _code, _get

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def _german():
    from django.utils import translation

    with translation.override("de"):
        yield


@pytest.fixture
def site():
    from apps.core.tests.test_fb33_m6a2_support import site_ctx

    for tenant in site_ctx():
        tenant.disabled_modules = []
        tenant.save(update_fields=["disabled_modules"])
        yield tenant


SHARED = {"teacher": "teacher_detail", "text": "textseite"}


def _refs(site, code):
    host = code.split("@", 1)[1]
    return [
        b["ref"] for b in site_schema.blocks_for(site.site_config, code, host=host, tenant=site)
    ]


@pytest.mark.parametrize("kind", ["teacher", "text"])
def test_m6g2_inherit_screen_shows_shared_rows(site, monkeypatch, kind):
    """Наследует, черновика нет: блок общего типа — на экране. 23o3 (решение 1А): обычной
    строкой кандидата своего id (без пунктира `shared:` и подписи «dort bearbeiten»)."""
    set_config(site, page_blocks={SHARED[kind]: [text_block("pb-a", "Gemeinsam")]})
    obj = make(kind)
    assert os_.state_of(obj) == os_.STATE_INHERIT
    code = _code(kind, obj)
    refs = _refs(site, code)
    assert "pb-a" in refs and "shared:pb-a" not in refs, refs
    full_rights(monkeypatch)
    html = _get(site, SimpleNamespace(is_authenticated=True), {"seite": code}).content.decode()
    assert "Gemeinsam" in html and 'data-schema-shared="shared:' not in html


@pytest.mark.parametrize("kind", ["teacher", "text"])
def test_m6g2_own_copy_screen_shows_own_rows(site, monkeypatch, kind):
    """Своя копия без черновика: строки копии — свои (не пунктиром), общих двойников нет."""
    set_config(site, page_blocks={SHARED[kind]: [text_block("pb-a", "Gemeinsam")]})
    obj = make(kind)
    _seed_copy(kind, obj, [text_block("pb-a", "Gemeinsam"), text_block("pb-own", "Nur hier")])
    assert os_.state_of(obj) == os_.STATE_OWN
    code = _code(kind, obj)
    refs = _refs(site, code)
    assert {"pb-a", "pb-own"} <= set(refs), refs
    assert not [r for r in refs if r.startswith("shared:")], refs
    full_rights(monkeypatch)
    html = _get(site, SimpleNamespace(is_authenticated=True), {"seite": code}).content.decode()
    assert 'data-schema-block="pb-own"' in html


def test_m6g2_combo_inherit_rows_are_candidate(site):
    """23o3 (решение владельца 2026-12-12): Kombi — вид своей структуры; в A общий блок —
    обычной строкой кандидата после разделов, один раз и без `shared:*`."""
    set_config(site, page_blocks={"combo_detail": [text_block("pb-a", "Gemeinsam")]})
    refs = _refs(site, _code("combo", make("combo")))
    assert refs[-1] == "pb-a" and refs.count("pb-a") == 1, refs
    assert not [r for r in refs if r.startswith("shared:")], refs


# ревью M6g2 (план §4.9 H1, H5) ─────────────────────────────────────────────────────────────


def _legacy_page_with_own_blocks(site):
    """«Не тронута» (`structure={}`) со своими блоками на старом хосте `seite:<slug>`."""
    from apps.core.models import ContentPage

    page = make("text")
    ContentPage.objects.filter(pk=page.pk).update(structure={})
    page.refresh_from_db()
    assert os_.state_of(page) == os_.STATE_LEGACY
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-a", "Gemeinsam")],
            f"seite:{page.slug}": [text_block("pb-old", "Eigener alter Block")],
        },
    )
    return page


def test_m6g2_legacy_own_blocks_screen_reads_old_host_like_storefront(site):
    """H1: «не тронута» со своими блоками — экран, как витрина и вкладка «Blöcke»
    (`object_structure.reads_old_host`), рисует только старый хост: без общих строк."""
    from apps.core import content_page_views
    from apps.core.tests.test_fb33_m6e1_textseite import _main, _render, _req

    page = _legacy_page_with_own_blocks(site)
    page.is_published = True
    page.save(update_fields=["is_published"])
    refs = _refs(site, _code("text", page))
    assert not [r for r in refs if r.startswith("shared:")], refs
    assert "pb-old" in refs and "pb-a" not in refs, refs
    own_page = os_.page(site.site_config, "text", page)
    flow = content_page_views._text_blocks(_req(site), site.site_config, page, own_page)
    assert flow["pb_host"] == f"seite:{page.slug}" and not flow["pb_shared"]
    html = _main(_render(site, page))
    assert "Eigener alter Block" in html and "Gemeinsam" not in html


def test_m6g2_reads_old_host_single_point():
    """H1: правило «страница читает старый хост» — одна точка ядра, без копий во вьюхах."""
    import inspect

    from apps.core import content_page_views

    assert callable(getattr(os_, "reads_old_host", None))
    views = inspect.getsource(content_page_views)
    assert "STATE_LEGACY" not in views and "def _reads_old_host" not in views
    # ревью 23o3 LOW-4: у своей страницы — через `text_reads_old_host` (то же правило с tenant)
    shared_rows = inspect.getsource(site_schema._with_shared_rows)
    assert "object_structure.text_reads_old_host(" in shared_rows
    assert "reads_old_host(" in inspect.getsource(os_.text_reads_old_host)


def _list_row(site, page):
    from apps.core import content_pages

    return next(r for r in content_pages.all_rows(site) if r.key == f"page:{page.slug}")


def test_m6g2_pages_list_counts_shared_rows_of_inheriting_page(site):
    """H5: колонка «Blöcke» списка «Seiten» у наследующей своей страницы считает общие блоки
    «Textseite» — честно, как на витрине."""
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-a", "Gemeinsam"), text_block("pb-b", "Auch gemeinsam")]
        },
    )
    page = make("text")
    assert os_.state_of(page) == os_.STATE_INHERIT
    assert _list_row(site, page).blocks == "Text + 1"


def test_m6g2_pages_list_legacy_own_blocks_counts_old_host_only(site):
    """H1/H5: «не тронута» со своими блоками — счёт только по старому хосту (как витрина)."""
    page = _legacy_page_with_own_blocks(site)
    assert _list_row(site, page).blocks == "Text"
