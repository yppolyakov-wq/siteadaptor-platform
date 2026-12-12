"""FB-33 стопка 23, срез 23a (5.1a–c): якоря `data-sf-section` у разделов детали товара,
корзины и подтверждения заказа (план `docs/fb33-stack23-plan-2026-12-09.md` §7, Л40).

Окно блока «Seitenaufbau» прокручивает «Vorschau» к `[data-sf-section="<ключ>"]`, ключ даёт
`window_links.canvas_key`; ⚙ Студии с ключом секции ведёт обратно в строку (`_block_of`). До
среза у детали товара один ключ `product_detail` стоял на трёх обёртках (buy-box, вкладки,
отзывы), у корзины и подтверждения якорей не было — окно любой их строки показывало начало
страницы. Замки: у каждой строки страницы — свой якорь в шаблонах; ключ страницы
`product_detail` — ровно одна обёртка (buy-box, строка «Kaufen»); ключи на странице не
повторяются; JS-хуки итога корзины на месте.
"""

import re
from decimal import Decimal
from pathlib import Path

import pytest
from django.utils import translation

from apps.core import detail_parts, window_links
from apps.core.tests import test_fb31p5_detail_golden as _p5
from apps.core.tests.test_fb33_m37_preview import _owner_browser, _req

pytestmark = pytest.mark.django_db
frozen_now = _p5.frozen_now

ROOT = Path(__file__).resolve().parents[3]
SF = ROOT / "templates" / "storefront"
#: код страницы «Seitenaufbau» → её хост и шаблоны, которые рисуют её строки
PAGES = {
    "product": ("product_detail", ("product_detail.html", "_product_reviews.html")),
    "cart": ("cart", ("cart.html", "_cart_upsell.html")),
    "confirmation": (
        "confirmation",
        ("order_confirmation.html", "confirmation_preview.html", "_confirmation_after.html"),
    ),
}
CASES = [
    (code, ref)
    for code, (host, _t) in PAGES.items()
    for ref in detail_parts.flow_section_keys(host)
]
KEY_RE = re.compile(r'data-sf-section="([^"{]+)"')


@pytest.fixture(autouse=True)
def _urlconf(settings, frozen_now):
    settings.ROOT_URLCONF = "config.urls_tenant"


#: комментарии шаблона: ключ в них якорем не считается (вопрос 14 чеклиста)
COMMENT_RE = re.compile(r"{% comment %}.*?{% endcomment %}|{#.*?#}", re.S)


def _templates(code: str) -> str:
    text = "".join((SF / name).read_text(encoding="utf-8") for name in PAGES[code][1])
    return COMMENT_RE.sub("", text)


def _keys(html: str) -> list[str]:
    return KEY_RE.findall(html)


def test_cases_cover_every_row_of_the_three_pages():
    assert len(CASES) == 11 + 4 + 3, CASES


@pytest.mark.parametrize("case", CASES, ids=["|".join(c) for c in CASES])
def test_every_row_has_its_canvas_key_in_the_page_templates(case):
    """Л40: ключ, который даёт `canvas_key`, есть в шаблонах страницы и ведёт обратно в строку."""
    code, ref = case
    b = _owner_browser()
    b.get(f"?seite={code}")
    req = _req(b)
    host = window_links._host(req.tenant, code)
    key = window_links.canvas_key(req, code, ref, host=host)
    assert key and key != detail_parts.shared_host(host), case
    assert f'data-sf-section="{key}"' in _templates(code), (case, key)
    assert window_links._block_of(req, code, host, key) == ref, (case, key)


def _product(layout=""):
    with translation.override("de"):
        return _p5._html("product", layout=layout)


@pytest.mark.parametrize("layout", ["", "tabs", "breit"])
def test_product_page_key_is_one_wrapper_and_keys_do_not_repeat(layout):
    html = _product(layout)
    keys = _keys(html)
    assert keys.count("product_detail") == 1, keys
    assert 'id="kaufen" class="scroll-mt-24" data-sf-section="product_detail"' in html
    assert len(keys) == len(set(keys)), keys
    assert {"product_description", "product_reviews"} <= set(keys), keys


def test_tabs_panels_carry_their_section_keys():
    html = _product("tabs")
    assert 'data-pd-panel="description" data-sf-section="product_description"' in html
    assert "data-pd-tabs data-sf-section" not in html


def _cart(cfg=None):
    from apps.core.tests.test_fb33_m2h_before import cart_html

    with translation.override("de"):
        return cart_html(cfg or {})


def test_cart_rows_have_anchors_and_summary_hooks_stay():
    html = _cart()
    keys = _keys(html)
    assert {"items", "form", "summary", "upsell"} <= set(keys), keys
    assert len(keys) == len(set(keys)), keys
    # Л12: JS итога и § 312j — хуки не тронуты
    for hook in (
        'id="order-summary"',
        "data-grand-total",
        'id="summary-delivery"',
        'id="checkout-form"',
    ):
        assert hook in html, hook


def _order_confirmation(site_config):
    from apps.catalog.tests.factories import ProductFactory
    from apps.orders import public_views, services
    from apps.orders.tests.test_orders import _req as order_req
    from apps.tenants.tests.factories import TenantFactory

    item = ProductFactory(base_price=Decimal("4.50"), name={"de": "Bauernbrot"})
    order = services.create_order(items=[(item, 2)], name="K", email="k@test.de", phone="+49 1")
    tenant = TenantFactory.build(
        name="Laden X",
        schema_name="laden_x",
        business_type="cafe",
        disabled_modules=[],
        site_config=site_config,
    )
    req = order_req(path=f"/bestellung/{order.reference_code}/", tenant=tenant)
    with translation.override("de"):
        return public_views.order_confirmation(req, code=order.reference_code).content.decode()


def test_order_confirmation_rows_have_anchors():
    html = _order_confirmation({"confirmation_next": "Wir melden uns morgen."})
    keys = _keys(html)
    assert {"summary", "next"} <= set(keys), keys
    assert len(keys) == len(set(keys)), keys


# ───────── правки ревью 23a ─────────


@pytest.mark.xfail(strict=True, reason="23a ревью: правка ниже")
def test_tab_panel_summaries_keep_the_strong_focus_ring():
    """a11y MEDIUM: ключ снят с обёртки вкладок — кольцо `[data-sf-section] summary` больше не
    достаёт «Customer reviews»; кольцо даёт сама панель вкладок."""
    src = (ROOT / "static" / "src" / "app.css").read_text(encoding="utf-8")
    built = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
    assert "[data-pd-panel] > summary:focus-visible" in src
    assert "[data-pd-panel]>summary:focus-visible" in built


@pytest.mark.xfail(strict=True, reason="23a ревью: правка ниже")
def test_studio_click_selects_the_innermost_section_only():
    """django MEDIUM: якоря разделов buy-box вложены в `product_detail` — клик Студии берёт
    самый внутренний `[data-sf-section]`, внешние обработчики того же клика молчат."""
    js = (ROOT / "templates" / "tenant" / "site_home.html").read_text(encoding="utf-8")
    start = js.index('doc.querySelectorAll("[data-sf-section]").forEach(function (sec) {')
    body = js[start : js.index("openMediaSlot(e)", start)]
    assert "if (e.sfSectionSeen) return;" in body and "e.sfSectionSeen = true;" in body
