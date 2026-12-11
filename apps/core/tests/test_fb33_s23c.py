"""FB-33 стопка 23, срез 23c (11.8, ответ владельца №10 — снести): у строк схемы «Seitenaufbau»
нет схематичной миниатюры — ни разметки `data-schema-thumb`, ни ключей `thumb`/`shape` в строке,
ни партиала `_schema_thumb.html` с его источниками в `site_schema` (Л11)."""

from pathlib import Path

import pytest

from apps.core import block_window, site_schema
from apps.core.modules import default_disabled_for
from apps.core.tests.test_fb27_r2_draft import Browser
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.xfail(strict=True, reason="23c: миниатюры ещё не сняты")

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _cfg():
    return siteconfig.normalize(
        {
            "sections": [
                {"key": "hero", "enabled": True},
                {"key": "text", "id": "t", "enabled": True, "data": {"title": "Tee"}},
                {"key": "list", "id": "l", "enabled": True, "data": {"source": "products"}},
            ],
        }
    )


def test_rows_carry_no_thumbnail_keys():
    rows = site_schema.blocks_for(_cfg(), "home", tenant=None)
    assert rows
    for b in rows:
        assert "thumb" not in b and "shape" not in b, b["ref"]


def test_row_keys_registry_forgets_thumbnail():
    assert "thumb" not in block_window.ROW_KEYS
    assert "shape" not in block_window.ROW_KEYS


def test_thumbnail_partial_and_sources_are_gone():
    assert not (ROOT / "templates/tenant/_schema_thumb.html").exists()
    text = (ROOT / "apps/core/site_schema.py").read_text(encoding="utf-8")
    for name in ("_row_thumb", "_thumb_shape", "_THUMB_BAR", "_THUMB_LINES"):
        assert name not in text, name
    row = (ROOT / "templates/tenant/_schema_row.html").read_text(encoding="utf-8")
    assert "thumb" not in row


@pytest.mark.django_db
def test_schema_page_renders_rows_without_thumbnail():
    tenant = TenantFactory(
        business_type="online_shop", disabled_modules=list(default_disabled_for("online_shop"))
    )
    html = Browser(tenant).get("?seite=home&block=products")
    assert 'data-schema-gear="products"' in html  # строка на месте, ⚙ — та же
    assert "data-schema-thumb" not in html and "data-thumb-" not in html
