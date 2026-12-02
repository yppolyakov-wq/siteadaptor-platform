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


@pytest.mark.xfail(strict=True, reason="M6g2: общие строки учителя и своей страницы не видны")
@pytest.mark.parametrize("kind", ["teacher", "text"])
def test_m6g2_inherit_screen_shows_shared_rows(site, monkeypatch, kind):
    """Наследует, черновика нет: блок общего типа — строкой пунктиром на экране (как у Kombi)."""
    set_config(site, page_blocks={SHARED[kind]: [text_block("pb-a", "Gemeinsam")]})
    obj = make(kind)
    assert os_.state_of(obj) == os_.STATE_INHERIT
    code = _code(kind, obj)
    assert "shared:pb-a" in _refs(site, code)
    full_rights(monkeypatch)
    html = _get(site, SimpleNamespace(is_authenticated=True), {"seite": code}).content.decode()
    assert "Gemeinsam" in html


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


def test_m6g2_combo_inherit_rows_unchanged(site):
    """Прежние виды с разделами — без изменений: общий блок пунктиром после разделов."""
    set_config(site, page_blocks={"combo_detail": [text_block("pb-a", "Gemeinsam")]})
    refs = _refs(site, _code("combo", make("combo")))
    assert refs[-1] == "shared:pb-a" and refs.count("shared:pb-a") == 1, refs
