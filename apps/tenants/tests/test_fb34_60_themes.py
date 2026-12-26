"""FB-34.60.8: бургерная, суши и фалафель — темы устройства «Lieferung», а не новые страницы.

Разметка страниц темы та же, что у «Lieferung»; метка «Roh» видна гостю до заказа."""

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.catalog import food
from apps.promotions import public_views
from apps.tenants import demo_i18n, demo_i18n_measure, demo_kits, sitetemplates
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

THEMES = ("burger", "sushi", "falafel")
KIT_OF = {theme: f"{theme}_delivery" for theme in THEMES}
#: Пишутся на этом языке так же, как по-немецки, — в словарях таких записей нет (замок словарей).
SAME = {
    "en": {"Burger", "Cheddar", "Jalapeños", "Cheeseburger", "Mayonnaise", "Ketchup"}
    | {"Nigiri", "Edamame", "Falafel"},
    "tr": {"Burger", "Cheeseburger", "Nigiri", "Edamame", "Falafel", "Döner"},
}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _page(tenant, view, path, **kwargs):
    request = RequestFactory().get(path)
    SessionMiddleware(lambda r: None).process_request(request)
    tenant.schema_name = "theme"  # у public витрины нет: контекст страниц для неё пуст
    request.tenant = tenant
    return view(request, **kwargs).content.decode()


@pytest.fixture
def seeded(request):
    tenant = TenantFactory(
        schema_name="public", slug=f"{request.param}-demo", business_type="restaurant"
    )
    assert demo_kits.apply_kit(tenant, KIT_OF[request.param]) is True
    return tenant


def _with_theme(tenant, theme):
    design = sitetemplates.design_of(sitetemplates.get_bundle(theme))
    tenant.site_config = {**tenant.site_config, "design": design}
    return tenant


def test_a_theme_is_only_colours_on_the_same_layout():
    base = sitetemplates.get_bundle("lieferung")
    for theme in THEMES:
        bundle, look = sitetemplates.get_bundle(theme), sitetemplates.get_look_family(theme)
        assert bundle["layout"] == look["layout"] == "lieferung"
        assert bundle["config"] == base["config"] and bundle["config"] is not base["config"]
        assert bundle["look"] == theme and bundle["composition"] == base["composition"]
    keys = [f["key"] for f in sitetemplates.LOOK_FAMILIES]
    first = keys.index("lieferung")
    after = [k for k in keys[first + 1 :] if k in THEMES]
    assert after == list(THEMES), "темы идут после своего дизайна, порядок не меняется"
    assert keys[: first + 1 + len(THEMES)][-len(THEMES) :] == list(THEMES)


def test_no_template_asks_for_a_theme_by_name():
    names = re.compile(r"""storefront_look\s*[!=]=\s*["'](?:burger|sushi|falafel)["']""")
    for path in (Path(settings.BASE_DIR) / "templates").rglob("*.html"):
        assert not names.search(path.read_text(encoding="utf-8")), path


@pytest.mark.parametrize("seeded", ["burger"], indirect=True)
def test_markup_of_a_theme_is_the_markup_of_lieferung(seeded):
    def body(view, path, theme):
        html = _page(_with_theme(seeded, theme), view, path)
        html = html[html.index("<main") : html.index("</main>")]
        return re.sub(r'csrfmiddlewaretoken" value="[^"]*"', "", html)

    for view, path in (
        (public_views.storefront_home, "/"),
        (public_views.product_list, "/sortiment/"),
    ):
        plain = body(view, path, "lieferung")
        assert "lf-" in plain
        for theme in THEMES:
            assert body(view, path, theme) == plain, (theme, path)


@pytest.mark.parametrize("seeded", ["sushi"], indirect=True)
def test_raw_fish_is_named_before_the_order(seeded):
    from apps.catalog.models import Product

    home = _page(seeded, public_views.storefront_home, "/")
    chip = home[home.index('class="lf-chip"') :][:1200]
    assert "Lachs, dreierlei" in chip and "sk-raw" in chip

    menu = _page(seeded, public_views.product_list, "/sortiment/")
    for dish in Product.objects.filter(is_active=True):
        tile = menu[menu.index(f'href="{dish.get_absolute_url()}"') :]
        tile = tile[: tile.index("</li>")]
        assert ("sk-raw" in tile) == ("roh" in dish.diets), dish

    box = Product.objects.get(name__de="Box mit 20 Stück")
    page = _page(seeded, public_views.product_detail, box.get_absolute_url(), pk=box.pk)
    title = page.index("</h1>")
    assert "sk-raw" in page[title : page.index("<form", title)]


@pytest.mark.parametrize("seeded", ["sushi"], indirect=True)
def test_raw_is_named_in_the_order_window_and_without_menu_labels(seeded):
    from django.template.loader import render_to_string

    from apps.catalog.models import Product

    box = Product.objects.get(name__de="Box mit 20 Stück")
    assert "sk-raw" in render_to_string("storefront/_quick_add.html", {"product": box})
    marks = render_to_string("storefront/speisekarte/_marks.html", {"p": box, "show_labels": False})
    assert "sk-raw" in marks and "Allergene" not in marks


@pytest.mark.parametrize("seeded", ["sushi"], indirect=True)
def test_the_portal_keeps_raw_of_a_set_with_one_raw_dish(seeded):
    from apps.aggregator import tasks
    from apps.catalog.models import Combo

    assert tasks._menu_snapshot(Combo.objects.get().pk)["diets"] == ["roh"]


@pytest.mark.parametrize("seeded", ["sushi"], indirect=True)
def test_a_required_choice_is_made_by_the_guest(seeded):
    """Соус с молоком не выбирается за гостя: обязательная группа без отметки."""
    from apps.catalog.models import ModifierGroup, ModifierOption, Product

    dish = Product.objects.get(name__de="Edamame")
    group = ModifierGroup.objects.create(product=dish, name="Soße", min_select=1, max_select=1)
    option = ModifierOption.objects.create(group=group, label="Joghurt", price_delta=0)
    page = _page(seeded, public_views.product_detail, dish.get_absolute_url(), pk=dish.pk)
    field = re.search(rf'<input[^>]*value="{option.pk}"[^>]*>', page)[0]
    assert "required" in field and "checked" not in field


@pytest.mark.parametrize("seeded", ["sushi"], indirect=True)
def test_a_dish_without_a_photo_is_a_row_and_not_a_coloured_square(seeded):
    from apps.catalog.models import Product

    assert Product.objects.get(name__de="Nigiri Lachs").images == []
    menu = _page(seeded, public_views.product_list, "/sortiment/")
    rolls = menu[menu.index("Rolle Lachs") - 3000 : menu.index("Rolle Lachs")]
    assert "lf-rows" in rolls


@pytest.mark.parametrize("seeded", ["sushi"], indirect=True)
def test_raw_fish_is_named_inside_a_set(seeded):
    from apps.catalog.models import Combo
    from apps.orders import public_views as orders

    combo = Combo.objects.get()
    html = _page(seeded, orders.combo_detail_public, f"/kombi/{combo.pk}/", pk=combo.pk)
    assert html.count("(Roh)") == 1


def test_raw_and_cooked_are_dish_marks():
    assert [b["label"] for b in food.diet_badges(["gegart", "roh"])] == ["Roh", "Gegart"]
    for item in _dishes("sushi"):
        marks = set(item["diets"])
        assert not {"roh", "gegart"} <= marks and not {"roh", "vegan"} <= marks, item["name"]
        if "fisch" in item["allergens"] and item["name"] != "Misosuppe":
            assert "roh" in marks, item["name"]


def _dishes(theme):
    return [item for row in demo_kits.KITS[KIT_OF[theme]].categories for item in row[2]]


#: Что вносит выбор, если его буква меняется: блюдо обязано нести её само (плана шаг .15 нет).
CHOICE_ALLERGENS = {
    "Joghurtsoße": "milch",
    "Sesamsoße": "sesam",
    "Cheddar": "milch",
    "Spiegelei": "eier",
    "Röstzwiebeln": "gluten",
    "Mayonnaise": "eier",
    "Nigiri nur mit Garnele, Rollen bleiben roh": "krebstiere",
    "Nigiri nur mit Thunfisch, roh": "fisch",
    "Sojasauce": "soja",
    "im Fladenbrot": "gluten",
}


@pytest.mark.parametrize("theme", THEMES)
def test_a_choice_never_adds_an_allergen_the_dish_does_not_name(theme):
    for item in _dishes(theme):
        for group in item["modifiers"]:
            for label, _price in group["options"]:
                need = CHOICE_ALLERGENS.get(label)
                assert not need or need in item["allergens"], (item["name"], label)
                if "vegan" in item["diets"]:
                    assert label not in ("Joghurtsoße", "Cheddar", "Spiegelei"), item["name"]


@pytest.mark.parametrize("seeded", THEMES, indirect=True)
def test_kit_is_complete(seeded):
    from apps.catalog.models import Category, Combo, Product

    assert sitetemplates.layout_of(seeded.site_config) == "lieferung"
    kit = next(demo_kits.KITS[key] for key in KIT_OF.values() if key == _kit_key(seeded))
    names = set(Product.objects.values_list("name__de", flat=True))
    assert set(kit.featured) <= names
    assert Product.objects.count() == sum(len(row[2]) for row in kit.categories)
    assert all(c.images for c in Category.objects.all())
    wanted = sum(len(g["products"]) for g in kit.combos[0]["groups"])
    assert sum(g.options.count() for g in Combo.objects.get().groups.all()) == wanted
    home = _page(seeded, public_views.storefront_home, "/")
    assert 'class="lf-chip"' in home, "баннер ведёт на блюдо с первого экрана"


def _kit_key(tenant):
    return KIT_OF[tenant.slug.removesuffix("-demo")]


@pytest.mark.parametrize("theme", THEMES)
def test_photos_exist_and_have_a_source(theme):
    folder = Path(settings.BASE_DIR) / "static/demo/photos"
    sources = (folder / "SOURCES.md").read_text(encoding="utf-8")
    kit = demo_kits.KITS[KIT_OF[theme]]
    used = {item["img"] for item in _dishes(theme)} | {row[3] for row in kit.categories}
    used |= {kit.hero_image_kw, *kit.combos[0]["photos"]}
    used.add(Path(kit.home_blocks[0]["data"]["url"]).stem)
    for name in used - {""}:
        assert (folder / f"{name}.webp").exists(), name
        if name.startswith(f"{theme}-"):
            assert f"`{name}.webp`" in sources, name


@pytest.mark.parametrize("theme", THEMES)
def test_demo_speaks_every_language(theme):
    key = KIT_OF[theme]
    _rows, routed, gap, _skip = demo_i18n_measure.measure(key)
    assert not gap
    for locale in ("en", "ru", "uk", "tr"):
        missing = {
            s for s in (routed[key] if key in routed else routed) if not demo_i18n.t(s, locale)
        }
        assert missing <= SAME.get(locale, set()), (locale, missing)


def test_nothing_is_called_halal():
    for theme in THEMES:
        kit = demo_kits.KITS[KIT_OF[theme]]
        assert "halal" not in repr(kit).lower(), theme
