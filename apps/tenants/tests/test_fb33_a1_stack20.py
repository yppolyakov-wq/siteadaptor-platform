"""FB-33 стопка 20, срез A1: замки шаблонов витрины — роль сообщения об ошибке (S13-base-role),
«Pflichtfeld» у «Name *» в корзине (5.6), плавная прокрутка слайдера и prefers-reduced-motion
(8.12), подпись точки фото категории (9.3)."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3] / "templates"


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


@pytest.mark.xfail(strict=True, reason="A1 S13-base-role: пока всегда role=status")
def test_base_error_message_has_alert_role():
    src = _src("storefront/_base.html")
    block = re.search(r"\{% for m in messages %\}(.*?)\{% endfor %\}", src, re.S).group(1)
    assert "alert" in block and "m.tags == 'error'" in block.split("alert")[0]


@pytest.mark.xfail(strict=True, reason="A1 5.6: «Name *» без sr-only «(Pflichtfeld)»")
def test_cart_name_label_announces_required():
    src = _src("storefront/cart.html")
    label = re.search(r'<label[^>]*for="id_name"[^>]*>(.*?)</label>', src, re.S).group(1)
    assert 'aria-hidden="true"' in label
    assert 'class="sr-only"' in label and "Pflichtfeld" in label


@pytest.mark.xfail(strict=True, reason="A1 8.12: smooth без prefers-reduced-motion")
def test_slider_smooth_scroll_respects_reduced_motion():
    src = _src("storefront/_slider_script.html")
    assert "prefers-reduced-motion" in src
    # «smooth» литералом в scrollBy/scrollTo больше нет — только через общий выбор
    assert not re.search(r'behavior:\s*"smooth"', src)


@pytest.mark.xfail(strict=True, reason="A1 9.3: у фото категории точка подписана «Slide»")
def test_category_header_dot_label_is_photo_not_banner_slide():
    src = _src("storefront/_category_header.html")
    assert "trans 'Slide'" not in src
    assert "trans 'Foto'" in src
