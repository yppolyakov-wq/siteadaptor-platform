"""FB-33 стопка 23, срез 23n (1.3b, ответ владельца №9: B): обязательный абзац (textarea) в
полосе заявки не рисуется полем — полоса уводит на `/anfrage/` ссылкой, как выбор и «да/нет»
(`band_full`). Ссылка полосы — цель нажатия ≥ 44 px (`min-h-[44px] inline-flex items-center`)
и видимый фокус. Состав: `apps/core/form_spec.py` (`view`), `storefront/sections/_anfrage.html`.
"""

import copy

import pytest
from django.template import Context, Template
from django.utils import translation

from apps.core import form_spec
from apps.core.tests import test_fb31p5_detail_golden as _p5

pytestmark = pytest.mark.django_db
frozen_now = _p5.frozen_now


@pytest.fixture(autouse=True)
def _urlconf(settings, frozen_now):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _cfg(*, custom=(), mode=None):
    return {
        "form_fields": {
            "anfrage": {
                "mode": dict(mode or {}),
                "custom": [copy.deepcopy(q) for q in custom],
                "next_id": 9,
            }
        }
    }


LONG_REQ = {"id": "q1", "type": "textarea", "label": "Wünsche", "mode": "req"}
LONG_OPT = {"id": "q2", "type": "textarea", "label": "Notiz"}
SHORT_REQ = {"id": "q3", "type": "text", "label": "Budget", "mode": "req"}


def _view(cfg):
    from apps.tenants import siteconfig

    return form_spec.view(siteconfig.normalize(cfg), "anfrage", "de")


def band_html(cfg):
    from apps.tenants import siteconfig

    tpl = Template('{% include "storefront/sections/_anfrage.html" %}')
    ctx = Context(
        {
            "request": _p5._req("/", cfg),
            "site": siteconfig.normalize(cfg),
            "storefront_jobs_enabled": True,
            "section_row": {"style": "band"},
        }
    )
    with translation.override("de"):
        return tpl.render(ctx)


def test_required_textarea_question_sends_band_to_full_form():
    out = _view(_cfg(custom=[LONG_REQ]))
    assert out["band_full"] is True
    assert out["band_custom"] == []


def test_required_details_field_sends_band_to_full_form():
    """«Details» — абзац полной формы: обязательный не сжимается в однострочное поле полосы."""
    out = _view(_cfg(mode={"description": "req"}))
    assert out["band_full"] is True
    assert out["band_extra"] == []


def test_optional_textarea_keeps_slim_band():
    out = _view(_cfg(custom=[LONG_OPT, SHORT_REQ]))
    assert out["band_full"] is False
    assert [q["id"] for q in out["band_custom"]] == ["q3"]


def test_band_with_required_textarea_renders_link_not_field():
    html = band_html(_cfg(custom=[LONG_REQ]))
    assert "<textarea" not in html
    assert "<form" not in html
    assert 'name="q1"' not in html
    assert 'href="/anfrage/"' in html


@pytest.mark.parametrize(
    "cfg",
    [_cfg(custom=[LONG_REQ]), _cfg(mode={"photos": "req"})],
    ids=["textarea", "photos"],
)
def test_band_link_is_44px_target_with_visible_focus(cfg):
    html = band_html(cfg)
    link = html[html.index('<a href="/anfrage/"') :]
    link = link[: link.index(">")]
    for cls in ("min-h-[44px]", "inline-flex", "items-center", "focus-visible:outline"):
        assert cls in link, cls


@pytest.mark.xfail(strict=True, reason="23n ревью a11y MEDIUM: фокус виден на светлом акценте")
def test_band_link_focus_is_double_ring():
    """Белый контур на светлом акценте (лайм, янтарь) не виден: тёмный контур поверх белого
    кольца — контраст на любом акценте (приём `app.css` .sf-slider-dot)."""
    html = band_html(_cfg(custom=[LONG_REQ]))
    link = html[html.index('<a href="/anfrage/"') :]
    link = link[: link.index(">")]
    for cls in (
        "focus-visible:ring-4",
        "focus-visible:ring-white",
        "focus-visible:outline-gray-900",
    ):
        assert cls in link, cls
    assert "focus-visible:outline-white" not in link
