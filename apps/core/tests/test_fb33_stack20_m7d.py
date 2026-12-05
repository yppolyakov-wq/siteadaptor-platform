"""FB-33 стопка 20, срез M7d: дубли рядом с реестрами и остаток мёртвого после M7b.

Пункты: 20-m7b-dead (`site_schema.url_for_path`, ветка `rows is None` у `apply_type_scope`),
M7 «второй писатель `usp_bar`» (Студия: поле `usp_text`). Что не правилось (1.6a, `promo_grouping`,
«Feinschliff»/`use_page_preset`/`add_type_block`, подпись «Kartenform…») — в roadmap, с причиной.
"""

import re
from pathlib import Path

from apps.core import list_blocks, site_schema
from apps.tenants import siteconfig

ROOT = Path(__file__).resolve().parents[3]
TYPE = "Räumung"


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _block(bid, **data):
    return {"key": "list", "id": bid, "enabled": True, "data": data}


# ───────── 20-m7b-dead: url_for_path ─────────


def test_url_for_path_is_gone():
    """Адрес схемы страницы строят `code_for_path` + `window_links.page_url`; `url_for_path`
    звали только тесты (вызовов в коде, шаблонах и JS нет)."""
    assert not hasattr(site_schema, "url_for_path")
    for rel in ("apps/core/window_links.py", "apps/core/site_schema.py"):
        assert "url_for_path" not in _src(rel), rel


# ───────── 20-m7b-dead: apply_type_scope без строк страницы ─────────


def test_type_scope_without_rows_touches_nothing():
    """Блоки отдают вид типу только в строках страницы черновика (L1 M4c): страницы без строк
    (`_scope_rows` → None) нет — обходить весь конфиг и трогать блоки других страниц нечем."""
    cfg = {
        "sections": [_block("a1", source="promotions", type=TYPE, card="coupon")],
        "page_blocks": {"promos": [_block("a2", source="promotions", type=TYPE, card="ring")]},
    }
    list_blocks.apply_type_scope(cfg, ids={"a1": TYPE, "a2": TYPE}, rows=None)
    assert "promo_groups" not in cfg
    assert cfg["sections"][0]["data"]["card"] == "coupon"
    assert cfg["page_blocks"]["promos"][0]["data"]["card"] == "ring"


def test_list_blocks_has_no_whole_config_walk():
    assert "_list_blocks_of" not in _src("apps/core/list_blocks.py")


# ───────── M7: второй писатель usp_bar ─────────


def test_studio_form_does_not_write_usp_bar():
    """Пункты полосы доверия пишет «Seitenaufbau» (`site_schema`); разбор формы Студии
    (`parse_content_sections`) поле `usp_text` больше не читает."""
    frag = siteconfig.parse_content_sections({"usp_text": "secure | SSL"}.get)
    assert "usp_bar" not in frag
    assert "usp_text" not in siteconfig.CONTENT_FIELDS


def test_studio_has_no_usp_text_field():
    """Поля `usp_text` в форме Студии нет — ни в payload черновика, ни в контексте."""
    assert "usp_text" not in _src("templates/tenant/site_home.html")
    assert not re.search(r"\busp_text\b", _src("apps/core/views.py"))
