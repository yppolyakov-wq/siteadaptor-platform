"""PT-5.1 — экран «Aktionstypen»: «Standard» и «Wie im Design» (план
`docs/pt-5.1-aktionstypen-plan-2026-12-13.md` §4, решения владельца §7 — вариант B).

Одно слово — один смысл, как в окне блока (23w): плитка с пустым ключом — наследование
«Wie im Design (X)», плитка `standard` — базовая форма платформы мимо Design.
"""

from __future__ import annotations

import itertools
import re

import pytest
from django.template.loader import render_to_string
from django.utils import translation

from apps.core import card_forms, page_settings
from apps.promotions.tests.test_promo_types import _cabinet_request, _promo, _tenant

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _screen(tenant) -> str:
    from apps.promotions import views

    with translation.override("de"):
        resp = views.promo_type_list(_cabinet_request("get", "/promotions/typen/", tenant=tenant))
    assert resp.status_code == 200
    return resp.content.decode()


def _card(body: str, key: str) -> str:
    return body.split(f'data-promo-type="{key}"', 1)[1].split("</details>", 1)[0]


def _tile(card: str, key: str) -> str:
    return card.split(f'data-cf-key="{key}"', 1)[1].split("</button>", 1)[0]


def _summary(card: str) -> str:
    return re.sub(r"\s+", " ", card.split("data-type-summary>", 1)[1].split("</span>", 1)[0])


_SLUGS = itertools.count()


def _types(**cfg):
    t = _tenant(f"pt51-{next(_SLUGS)}", **cfg)
    for g in ("A", "B", "C"):
        _promo(f"{g}1", promo_type="discount", discount_percent=10, group=g)
    return t


def test_standard_type_presses_the_standard_tile_and_says_so():
    """Замок 1: `card: "standard"` отмечает плитку «Standard», сводка — «Standard»."""
    t = _types(
        promo_groups={"A": {"card": card_forms.STANDARD}},
        site_defaults={"promo_card": "coupon"},
    )
    card = _card(_screen(t), "A")
    assert 'aria-pressed="true"' in _tile(card, card_forms.STANDARD)
    assert 'aria-pressed="false"' in _tile(card, "")
    assert "Kartenform: Standard" in _summary(card)


def test_inheriting_type_names_the_design_form():
    """Замок 2 + решение §7.2: тип без своей формы — плитка «Wie im Design (Coupon)»
    отмечена, сводка «Kartenform: Wie im Design (Coupon)»."""
    t = _types(site_defaults={"promo_card": "coupon"})
    card = _card(_screen(t), "B")
    tile = _tile(card, "")
    assert 'aria-pressed="true"' in tile and "Wie im Design (Coupon)" in tile
    assert "Kartenform: Wie im Design (Coupon)" in _summary(card)


def test_empty_design_inherits_the_standard_form_by_name():
    t = _types()
    card = _card(_screen(t), "C")
    assert "Wie im Design (Standard)" in _tile(card, "")
    assert "Kartenform: Wie im Design (Standard)" in _summary(card)


def test_bare_standard_word_belongs_only_to_the_standard_tile():
    """Замок 3: голое «Standard» на плитке пустого ключа — прежний двойной смысл."""
    t = _types(site_defaults={"promo_card": "coupon"})
    card = _card(_screen(t), "A")
    caption = _tile(card, "").split('class="cf-cap', 1)[1].split(">", 1)[1].split("<", 1)[0]
    assert caption.strip() != "Standard"
    assert ">Standard<" in _tile(card, card_forms.STANDARD).replace("\n", "")


def test_inherit_tile_shows_the_design_form_thumbnail():
    """Мини-макет «Wie im Design (Coupon)» — купон (как в окне блока), «Standard» — базовый."""
    t = _types(site_defaults={"promo_card": "coupon"})
    card = _card(_screen(t), "A")
    assert "border-dashed" in _tile(card, "")
    assert "border-dashed" not in _tile(card, card_forms.STANDARD)


def test_inherit_line_links_to_the_design_setting():
    """Замок 6 (вариант B): строка «Wie im Design: X · im Design ändern →» под пикером."""
    t = _types(site_defaults={"promo_card": "coupon"})
    card = _card(_screen(t), "A")
    line = card.split("data-type-card-inherit>", 1)[1].split("</p>", 1)[0]
    assert "Wie im Design: Coupon" in re.sub(r"\s+", " ", line)
    assert f'href="{page_settings.design_url("promo_card_form")}"' in line
    assert "im Design ändern" in line


def test_save_hint_explains_both_meanings_of_empty():
    """Решение §7.3: подсказка под «Save» — про форму и про раскладку."""
    body = _screen(_types())
    assert (
        "Leer = wie im Design (Kartenform) bzw. wie auf der Aktionsseite (Raster)."
        in body.replace("&nbsp;", " ")
    )
    assert "Leer = wie auf der Aktionsseite insgesamt." not in body


def test_design_screen_picker_keeps_its_standard_tile():
    """Замок 5: общий пикер с реестром (экран Design) — плитка "" там «Standard»;
    экран типов в общий пикер и реестр не протекает."""
    assert str(card_forms.forms_for(card_forms.PROMO)[0][1]) == "Standard"
    assert card_forms.STANDARD not in card_forms.keys_for(card_forms.PROMO)
    with translation.override("de"):
        html = render_to_string(
            "tenant/_cardform_picker.html",
            {
                "name": "sd_promo_card",
                "value": "",
                "items": card_forms.forms_for(card_forms.PROMO),
                "title": "Kartenform",
            },
        )
    tile = html.split('data-cf-key=""', 1)[1].split("</button>", 1)[0]
    assert ">Standard<" in tile and "Wie im Design" not in html


def test_inherit_comes_from_the_block_window_source():
    """Ревью django MEDIUM-1: наследование экрана типов — та же точка, что окно блока
    (`block_card.design_inherit`), а не вторая копия правил ключа/подписи/ссылки."""
    from apps.core import block_card
    from apps.promotions import views

    cfg = {"site_defaults": {"promo_card": "coupon"}}
    inherit = block_card.design_inherit(cfg, "promotions")
    with translation.override("de"):
        items, mine = views._type_card_items(cfg)
    assert mine["link"] == inherit["link"] and mine["label"] == inherit["label"] == "Coupon"
    assert items[0] == ("", f"{inherit['source']} ({inherit['label']})", "")


def test_inherit_line_describes_the_card_group():
    """Ревью a11y MEDIUM-1: плитки — группа «Kartenform: <тип>», строка наследования — её
    описание (id уникален по типу), ссылка не голая для списка ссылок."""
    t = _types(site_defaults={"promo_card": "coupon"})
    body = _screen(t)
    ids = []
    for key in ("A", "B"):
        card = _card(body, key)
        group = card.split('role="group"', 1)[1].split(">", 1)[0]
        assert f'aria-label="Kartenform: {key}"' in group
        ref = re.search(r'aria-describedby="([^"]+)"', group).group(1)
        assert (
            f'id="{ref}"' in card and "data-type-card-inherit" in card.split(f'id="{ref}"')[1][:80]
        )
        ids.append(ref)
        link = card.split("data-type-card-inherit", 1)[1].split("</a>", 1)[0]
        assert 'class="sr-only"' in link
    assert len(set(ids)) == 2


def test_muted_texts_are_readable():
    """Ревью a11y MEDIUM-2: подсказка под Save и счётчик акций — не `text-gray-400`."""
    body = _screen(_types())
    hint = body.split("Leer = wie im Design", 1)[0].rsplit("<span", 1)[1]
    assert "text-gray-400" not in hint
    assert "text-gray-400" not in _card(body, "A").split("data-type-summary", 1)[0]
