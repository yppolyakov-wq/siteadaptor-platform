"""FB-33 стопка 23, срез 23u (S15-usp-wie, ловушка Л47): окно полосы доверия `usp_bar` без JS.

Пункт roadmap: «„Wie anordnen“ по-прежнему ссылками, без JS набранное теряется». Стенд
`scripts/fb33_s23_usp_stand.py` (1440/390 × de/ru × без JS/с JS) дефект не повторил: вид полосы
(`f_style`) и пункты — одна форма `bw-form-usp` на «Texte», и с «Texte» вкладка «Wie anordnen» —
кнопка этой формы (`zu_tab`): набранное уходит в черновик, затем открывается «Wie». Ссылки только
на самой «Wie» (там одна «Platz» — своя форма с «Übernehmen», применять вкладкой нечего).
По плану (§5a 23u) — закрыть замком: это поведение и держим.
"""

from __future__ import annotations

import re

import pytest

from apps.core.tests.form_post import form_post
from apps.core.tests.test_fb27_r2_draft import Browser
from apps.core.tests.test_fb33_e3_wie_nojs import STYLE_CFG, _get, _shop

pytestmark = pytest.mark.django_db

FORM = "bw-form-usp"
TEXTE = "?seite=home&block=usp_bar&tab=texte"


def _tab(panel, key):
    return re.search(rf'<(a|button)\b[^>]*data-window-tab-link="{key}"[^>]*>', panel)


def test_texte_tab_switch_is_a_button_of_the_usp_form():
    panel = _get(Browser(_shop(STYLE_CFG)), TEXTE)
    tab = _tab(panel, "wie")
    assert tab and tab.group(1) == "button", "с «Texte» на «Wie» — кнопка формы, не ссылка"
    assert f'form="{FORM}"' in tab.group(0) and 'name="zu_tab" value="wie"' in tab.group(0)
    form = re.search(rf'<form[^>]*id="{FORM}".*?</form>', panel, re.S).group(0)
    assert 'name="f_style"' in form and 'name="f_usp_0_label"' in form
    assert panel.count('name="f_style"') == form.count('name="f_style"')  # вид — только в форме


def test_typed_point_survives_the_tab_button():
    b = Browser(_shop(STYLE_CFG))
    panel = _get(b, TEXTE)
    data, _parser = form_post(panel, FORM)
    tabs = re.search(rf'<input type="hidden" form="{FORM}" name="bw_tabs" value="([^"]*)">', panel)
    assert tabs, "bw_tabs формы окна"  # 24q (23u-low): без поля замок молча проверял меньше
    data["bw_tabs"] = [tabs.group(1)]
    data["f_usp_0_label"] = ["Stand 23u"]
    # 24q (23u-low): значение `zu_tab` — у самой кнопки вкладки «Wie»
    button = re.search(r'name="zu_tab" value="([^"]+)"', _tab(panel, "wie").group(0))
    data["zu_tab"] = [button.group(1)]
    resp, msgs = b.post(**data)
    assert msgs == [] and "tab=wie" in resp["Location"]
    again = _get(b, TEXTE)
    assert re.search(r'name="f_usp_0_label"[^>]*value="Stand 23u"', again), "набранное потеряно"


def test_wie_tab_has_no_usp_inputs():
    """На «Wie» вкладки — ссылки, но набирать там пункты или вид нечем (терять нечего)."""
    panel = _get(Browser(_shop(STYLE_CFG)), "?seite=home&block=usp_bar&tab=wie")
    wie = re.search(r'data-window-tab="wie".*?(?=data-window-tab="|\Z)', panel, re.S).group(0)
    assert "f_usp_" not in wie and 'name="f_style"' not in wie
