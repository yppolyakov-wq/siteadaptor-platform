"""FB-34.20.2 · «Speisekarte»: печатная карта каталога."""

import re
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.catalog import food, menu_card
from apps.catalog.models import Category, Product, ProductVariant
from apps.catalog.prefetch import prefetch_cards
from apps.promotions import public_views
from apps.tenants import siteconfig, sitetemplates
from apps.tenants.templatetags.siteui import price_groups_from
from apps.tenants.tests.factories import TenantFactory
from apps.tenants.tests.test_fb34_20_layout import _req

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant(**config):
    tenant = TenantFactory(business_type="restaurant")
    sitetemplates.apply_bundle(tenant, "speisekarte")
    tenant.refresh_from_db()
    tenant.site_config = siteconfig.normalize({**tenant.site_config, "menu_labels": True, **config})
    tenant.save(update_fields=["site_config"])
    return tenant


def _category(name, order=0, **kw):
    slug = name.lower()
    return Category.objects.create(name={"de": name}, slug=slug, sort_order=order, **kw)


def _dish(name, category, price="9.80", **kw):
    return Product.objects.create(
        name={"de": name}, category=category, base_price=Decimal(price), **kw
    )


def _wine(name, category, prices=(("0.2", "6.80"), ("0.75", "22.50")), **kw):
    wine = _dish(name, category, unit="l", **kw)
    for at, (amount, price) in enumerate(prices):
        ProductVariant.objects.create(
            product=wine,
            label=f"{amount} l {at}",
            content_amount=Decimal(amount),
            price=Decimal(price) if price else None,
            sort_order=at,
        )
    return wine


def _sheets(*products):
    return menu_card.sheets(price_groups_from(prefetch_cards(products)))


def _page(tenant, query="", **kwargs):
    request = _req(f"/sortiment/{query}", tenant)
    return public_views.product_list(request, **kwargs).content.decode()


def test_menu_page_is_a_printed_card():
    soups = _category("Suppen", 1, images=[{"url": "/media/suppe.webp"}])
    mains = _category("Hauptgerichte", 2)
    _dish("Kürbissuppe", soups, "7.90", allergens=["sellerie", "milch"], diets=["vegetarisch"])
    _dish("Schnitzel", mains, "18.90", additives=["konservierungsstoff", "antioxidationsmittel"])
    html = _page(_tenant())
    assert "data-speisekarte" in html and "data-price-book" not in html
    assert 'href="#karte-suppen"' in html and 'id="karte-suppen"' in html
    assert "/media/suppe.webp" in html
    letters = food.allergen_letter_str(["sellerie", "milch"])
    assert f'aria-hidden="true">{letters}<' in html and 'aria-hidden="true">2, 3<' in html
    assert "Allergene: Milch (Laktose), Sellerie." in html
    legend = html.split("data-allergen-legend")[1].split("</p>")[0]
    for letter in re.findall(r"[A-Za-z]", letters):
        assert f"<b>{letter}</b>" in legend
    assert "7,90 €" in html or "7.90 €" in html


def test_dishes_keep_the_order_of_the_card():
    """Карта — в порядке, как блюда завели а не «новые сверху»; другой вид и явный выбор
    посетителя — обычная сортировка."""
    soups = _category("Suppen")
    for name in ("Erste", "Zweite", "Dritte"):
        _dish(name, soups)
    html = _page(_tenant())
    assert html.index("Erste<") < html.index("Zweite<") < html.index("Dritte<")
    for query in ("?ansicht=cols3", "?ansicht=cols3&sort=newest", "?sort=newest"):
        other = _page(_tenant(), query)
        assert other.index("Dritte") < other.index("Zweite") < other.index("Erste"), query


def test_other_views_keep_the_ordinary_page():
    _dish("Schnitzel", _category("Hauptgerichte"))
    plain = TenantFactory(business_type="restaurant")
    assert "data-price-book" in _page(plain, "?ansicht=preisliste_buch")
    cards = _page(_tenant(catalog_layout={"preset": "cols3"}))
    assert "data-speisekarte" not in cards and "data-listing-bar" in cards
    chosen = _page(_tenant(), "?ansicht=cols3")  # вид, выбранный посетителем
    assert "data-speisekarte" not in chosen and "data-listing-bar" in chosen


def test_drinks_stand_in_columns_by_volume_with_the_price_per_litre():
    wine = _category("Wein")
    riesling = _wine("Riesling", wine)
    glass = _dish("Hauswein", wine, "5.20", unit="ml", content_amount=Decimal("200"))
    [[section]] = _sheets(riesling, glass)
    assert section["volumes"] in (["0,2 l", "0,75 l"], ["0.2 l", "0.75 l"])
    first, second = section["rows"]
    assert first["cells"] == [
        {"price": Decimal("6.80"), "per_litre": Decimal("34.00"), "sold_out": False},
        {"price": Decimal("22.50"), "per_litre": Decimal("30.00"), "sold_out": False},
    ]
    assert second["cells"] == [
        {"price": Decimal("5.20"), "per_litre": Decimal("26.00"), "sold_out": False},
        None,
    ]
    html = _page(_tenant())
    assert "sk-drinks" in html and "34,00 €/l" in html.replace("34.00", "34,00")


@pytest.mark.parametrize("case", ["same_volume", "no_volume", "too_many", "one_size", "weight"])
def test_a_section_without_clear_volumes_stays_in_lines(case):
    wine = _category("Getränke")
    products = [_wine("Riesling", wine)]
    if case == "same_volume":
        products.append(_wine("Glühwein", wine, (("0.2", "4"), ("0.2", "5"))))
    elif case == "no_volume":
        products.append(_dish("Kaffee", wine))
    elif case == "too_many":
        products.append(_wine("Pils", wine, (("0.3", "4"), ("0.5", "5"))))
    elif case == "one_size":
        products = [_wine("Pils", wine, (("0.3", "4"),))]
    else:
        products.append(_dish("Tee", wine, unit="g", content_amount=Decimal("100")))
    [[section]] = _sheets(*products)
    assert section["volumes"] == []


def test_shown_price_is_the_charged_price_under_a_promotion():
    """Вариант без своей цены продаётся по акции, со своей — по полной (`promo_line_price`)."""
    from types import SimpleNamespace

    wine = _wine("Riesling", _category("Wein"), (("0.2", None), ("0.75", "22.50")))
    prefetch_cards([wine])
    wine.promo = SimpleNamespace(product_id=wine.pk, new_price=Decimal("5.00"))
    [[section]] = menu_card.sheets(price_groups_from([wine]))
    assert [c["price"] for c in section["rows"][0]["cells"]] == [Decimal("5.00"), Decimal("22.50")]


def test_drinks_and_long_menus_get_their_own_sheet():
    cats = [_category(f"Teil{n}", n) for n in range(3)]
    food_rows = [_dish(f"Gericht {n}-{i}", cats[n]) for n in range(2) for i in range(20)]
    sheets = _sheets(*food_rows, _wine("Riesling", cats[2]))
    assert [[s["name"] for s in sheet] for sheet in sheets] == [["Teil0"], ["Teil1"], ["Teil2"]]
    assert _sheets() == []


def test_menu_page_does_not_query_per_dish():
    tenant = _tenant()
    cat, wine = _category("Suppen"), _category("Wein", 1)

    def add(n):
        for _i in range(n):
            _dish(f"Suppe {Product.objects.count()}", cat, allergens=["milch"])
            _wine(f"Wein {Product.objects.count()}", wine)

    def count():
        with CaptureQueriesContext(
            connection,
        ) as ctx:
            assert "data-speisekarte" in _page(tenant)
        return len(ctx)

    add(3)
    count()
    small = count()
    add(6)
    assert count() == small


def test_hidden_prices_stay_hidden(monkeypatch):
    """«Ohne Preise» — только без продажи (PAngV): ни цены, ни цены за литр."""
    _wine("Riesling", _category("Wein"))
    _dish("Schnitzel", _category("Hauptgerichte", 1), "18.90")
    tenant = _tenant(menu_show_prices=False)
    assert "sk-price" in _page(tenant)
    from apps.core import modules

    real = modules.is_module_active
    monkeypatch.setattr(
        modules,
        "is_module_active",
        lambda t, key, *a, **kw: key != "orders" and real(t, key, *a, **kw),
    )
    html = _page(tenant)
    assert "sk-name" in html and "sk-price" not in html and "sk-per" not in html


def test_diet_filter_is_a_link_and_can_be_taken_off():
    cat = _category("Suppen")
    _dish("Kürbissuppe", cat, diets=["vegan"])
    _dish("Gulasch", cat)
    tenant = _tenant()
    html = _page(tenant)
    assert '?diet=vegan"' in html
    on = _page(tenant, "?diet=vegan")
    assert "Gulasch" not in on and 'href="/sortiment/" aria-current="true"' in on


def test_filters_keep_the_rest_of_the_selection():
    """Ревью a11y .2: «Nur zeigen» не роняет поиск и второй отбор, снимает только своё."""
    chips = [{"code": "vegan", "label": "Vegan"}]
    today, vegan = public_views._menu_filters({"heute": "1", "diet": "", "q": "Suppe"}, chips, 3)
    assert today["on"] and today["qs"] == "q=Suppe"
    assert not vegan["on"] and set(vegan["qs"].split("&")) == {"heute=1", "q=Suppe", "diet=vegan"}


def test_volume_without_price_is_still_shown(monkeypatch):
    """Цены скрыты — какие объёмы есть, всё равно видно; пропуск назван словом."""
    tenant = _tenant(menu_show_prices=False)
    monkeypatch.setattr("apps.core.modules.is_module_active", lambda _t, key: key != "orders")
    wein = _category("Wein")
    _wine("Riesling", wein)
    _wine("Silvaner", wein, prices=(("0.2", "6.50"),))
    html = public_views.product_list(_req("/sortiment/", tenant)).content.decode()
    table = html[html.index('class="sk-drinks"') : html.index("</table>")]
    assert table.count(">erhältlich<") == 3 and table.count(">nicht erhältlich<") == 1
    assert "€" not in table


def test_untranslated_dish_names_its_language():
    from django.utils import translation

    _dish("Kotelett", _category("Grill"))
    with translation.override("ru"):
        row = _sheets(*Product.objects.all())[0][0]["rows"][0]
    assert row["lang"] == "de"
    assert _sheets(*Product.objects.all())[0][0]["rows"][0]["lang"] == ""


def test_chip_rows_do_not_stretch_a_narrow_page():
    """Скрытый текст внутри прокручиваемой ленты держит сама лента — иначе страница шире экрана."""
    from pathlib import Path

    css = Path("static/src/app.css").read_text(encoding="utf-8")
    rule = next(ln for ln in css.splitlines() if ln.startswith(".sk-index, .sk-only { "))
    assert "position: relative" in rule and "overflow-x: auto" in rule


def test_offer_reaches_a_variant_without_its_own_price():
    from apps.promotions.tests.factories import PromotionFactory

    dish = _dish("Schnitzel", _category("Grill"), "20.00")
    ProductVariant.objects.create(product=dish, label="normal")
    ProductVariant.objects.create(product=dish, label="eigen", price="20.00")
    PromotionFactory(product=dish, discount_percent=50, status="active")
    from apps.promotions.price_layer import attach_promos

    products = [Product.objects.get(pk=dish.pk)]
    attach_promos(products)
    row = menu_card.sheets([{"name": "Grill", "items": products}])[0][0]["rows"][0]
    assert row["price"] == Decimal("10.00") and row["varies"]  # «ab»: свой вариант — 20 €
