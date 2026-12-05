"""FB-33 стопка 20, срез M7b: мёртвый код и лог вместо молчания.

Пункты: 4.10 (`aufbau_url`), 7.2 (`apply_type_scope` в Студии), 5.11 (мёртвый JS «Liste»),
2.7 (ветка `f.name == "card"`), 8.9 (`extra_locales` без лога), 10.6 (двойной `pseudo_row`),
S13-D6 (три копии CSV-помощника → `core.csv_safe`). Что не подтвердилось (5.12) — вопросом в отчёте.
"""

import copy
import logging
from pathlib import Path

import pytest
from django.db import connection

from apps.core import page_window, site_schema
from apps.core.modules import default_disabled_for
from apps.core.tests.test_fb27_r2_draft import Browser
from apps.tenants.tests.factories import TenantFactory

ROOT = Path(__file__).resolve().parents[3]


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ───────── 4.10 / 7.2: Студия (apps/core/views.py) ─────────


def test_studio_context_has_no_unread_aufbau_url():
    """4.10: ключ `aufbau_url` в контексте Студии шаблоном не читается — его не считаем."""
    assert "aufbau_url" not in _src("apps/core/views.py")
    for tpl in ROOT.glob("templates/**/*.html"):
        assert "aufbau_url" not in tpl.read_text(encoding="utf-8"), tpl


def test_studio_does_not_sweep_type_scope():
    """7.2: `_studio_type_scope` (Save и превью черновика) чистил ключ, который `normalize`
    и так не хранит (`test_scope_is_never_stored`) — вызовов `apply_type_scope` в Студии нет."""
    from apps.core import views

    assert not hasattr(views, "_studio_type_scope")
    assert "apply_type_scope(" not in _src("apps/core/views.py")


# ───────── 5.11 / 2.7: шаблоны ─────────


def test_site_home_has_no_dead_list_row_js():
    """5.11: обработчик `[data-lb-source]` — ни у одного поля строки «Liste» такого
    атрибута нет (осталась `data-lb-row` с «Tempo»)."""
    html = _src("templates/tenant/site_home.html")
    for hook in ("data-lb-source", "data-lb-out", "data-lb-style", "data-lb-cardless"):
        assert hook not in html, hook


def test_schema_list_field_has_no_card_branch():
    """2.7: «Kartenform» рисует вкладка «Karte» (`_bw_karte.html`), в полях списка ветка
    `f.name == "card"` недостижима."""
    assert 'f.name == "card"' not in _src("templates/tenant/_schema_list_field.html")


@pytest.mark.django_db
def test_list_fields_never_render_card_tiles(settings):
    """2.7, страховка: окно блока «Liste» не рисует плитки `data-schema-cards`
    (их рисовала только мёртвая ветка)."""
    settings.ROOT_URLCONF = "config.urls_tenant"
    tenant = TenantFactory(
        business_type="online_shop", disabled_modules=list(default_disabled_for("online_shop"))
    )
    b = Browser(tenant)
    ref = site_schema.apply(b.tenant, "text", "add", block_type="list")
    site_schema.apply(b.tenant, "text", "update", ref=ref, fields={"source": "products"})
    html = b.get(f"?seite=text&block={ref}")
    assert "data-schema-karte" in html and "data-schema-cards" not in html


# ───────── 8.9: extra_locales — лог вместо молчания ─────────


def test_extra_locales_logs_a_broken_tenant(caplog):
    from apps.core.i18n_input import extra_locales

    class Broken:
        @property
        def active_locales(self):
            raise RuntimeError("kaputt")

    with caplog.at_level(logging.WARNING, logger="apps.core.i18n_input"):
        assert extra_locales(Broken()) == []  # ввод переводов CRUD не ломает
    assert any("extra_locales" in r.getMessage() for r in caplog.records)


def test_extra_locales_without_tenant_stays_silent(caplog):
    from apps.core.i18n_input import extra_locales

    with caplog.at_level(logging.DEBUG, logger="apps.core.i18n_input"):
        assert extra_locales(None) == []
    assert not caplog.records


# ───────── 10.6: ★-строка считается один раз ─────────


@pytest.fixture
def _tenant_conn():
    before = getattr(connection, "tenant", None)
    yield
    connection.tenant = before


@pytest.mark.django_db
@pytest.mark.parametrize("query", ["?seite=services", "?seite=services&block=__page"])
def test_star_row_is_computed_once(_tenant_conn, monkeypatch, settings, query):
    settings.ROOT_URLCONF = "config.urls_tenant"
    tenant = TenantFactory(
        business_type="friseur",
        disabled_modules=list(default_disabled_for("friseur")),
        site_config=copy.deepcopy({}),
    )
    connection.tenant = tenant
    calls = []
    real = page_window.pseudo_row

    def spy(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(page_window, "pseudo_row", spy)
    html = Browser(tenant).get(query)
    assert "data-schema-block=" in html
    assert len(calls) == 1, calls


# ───────── S13-D6: одна копия CSV-помощника ─────────


def test_csv_safe_covers_pipe_and_percent():
    """Строже прежнего центрального: `|` (DDE) и `%` — как требовала копия портала."""
    from apps.core.csv_safe import csv_safe

    assert csv_safe("|cmd") == "'|cmd" and csv_safe("%x") == "'%x"
    assert csv_safe("ok") == "ok" and csv_safe("-1") == "'-1"


def test_no_private_csv_helper_copies():
    from apps.aggregator import admin as aggregator_admin
    from apps.catalog import views as catalog_views
    from apps.core import legacy_redirects

    assert not hasattr(aggregator_admin, "_csv_safe")
    assert not hasattr(catalog_views, "_csv_safe")
    assert not hasattr(legacy_redirects, "_safe_cell")
