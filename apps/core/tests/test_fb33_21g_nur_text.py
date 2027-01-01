"""FB-33 стопка 21, срез 21g — форма карточки «Nur Text» и подписи без смены ключей.

План `docs/fb33-stack21-plan-2026-12-07.md` §5 21g, ответы владельца 17 и 18, замки Л27/Л28.
Артборд `S21NurText` (вариант A): карточка без фото в той же сетке — имя, текст, цена,
кнопка; фото у объектов не удаляются (форма его только не рисует). Ключ новой формы —
`nur_text` (≤ 16 знаков: `card_style` — `CharField(max_length=16)`). Подписи: форма
`compact` — «Zeile mit Foto», вид акций `rows` — «Rabatt-Zeilen»; ключи не меняются.

Доступность (T-42): контраст белого текста — на тоне не светлее `-700`; цель нажатия
≥ 44 px (`w-11 h-11`); у кнопки-иконки подпись с именем объекта и без дубля `title`;
состояние «распродано» — текстом, а не только цветом; без JS карточка — обычные форма и
ссылка.
"""

import ast
import re
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.template import Context, Template
from django.utils import translation

from apps.catalog.tests.factories import ProductFactory
from apps.core import card_forms
from apps.promotions.models import Promotion

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]
KEY = "nur_text"
PHOTO = "/media/demo-photo.jpg"


def _render(tpl, ctx):
    return Template(tpl).render(Context(ctx))


def _product(**kw):
    kw.setdefault("name", {"de": "Roggenbrot"})
    kw.setdefault("description", {"de": "Frisch aus dem Steinofen"})
    kw.setdefault("base_price", "4.20")
    kw.setdefault("images", [{"url": PHOTO}])
    return ProductFactory(**kw)


def _promo(**kw):
    return Promotion.objects.create(
        title={"de": "Brotwoche"}, status="active", discount_percent=20, **kw
    )


def _white_on_light(html: str) -> list[str]:
    """Элементы с `text-white` на фоне `bg-<цвет>-<оттенок>` светлее `-700`."""
    bad = []
    for tag in re.findall(r"<[a-z][^>]*>", html):
        if "text-white" not in tag or re.search(r"!bg-[a-z]+-(7|8|9)\d\d", tag):
            continue
        for color, shade in re.findall(r"(?<![:\w-])bg-([a-z]+)-(\d{2,3})(?![\d/])", tag):
            if color not in {"white", "black"} and int(shade) < 700:
                bad.append(tag[:120])
    return bad


# ── реестр: форма, геометрия, ключ ───────────────────────────────────────────


def test_form_is_registered_for_product_and_promo():
    assert KEY in card_forms.keys_for(card_forms.PRODUCT)
    assert KEY in card_forms.keys_for(card_forms.PROMO)
    assert len(KEY) <= 16


def test_key_fits_the_card_style_columns():
    from apps.catalog.models import Category, Product
    from apps.promotions.models import Promotion as Promo

    for model in (Product, Category, Promo):
        field = model._meta.get_field("card_style")
        assert len(KEY) <= field.max_length, model


def test_form_is_a_tile_not_a_row():
    assert KEY not in card_forms.ROW_FORMS
    assert card_forms.shape_of(KEY) == card_forms.SHAPE_TILE


@pytest.mark.parametrize("style", ["", "banner", "spotlight"])
def test_tile_views_keep_the_form(style):
    assert card_forms.normalize_for_view(style, card_forms.PRODUCT, KEY) == KEY
    assert KEY in {k for k, _l, _h in card_forms.forms_for_view(style, card_forms.PRODUCT)}


def test_rows_view_has_no_card_so_no_form():
    assert card_forms.normalize_for_view("rows", card_forms.PRODUCT, KEY) == ""
    assert not card_forms.forms_for_view("rows", card_forms.PRODUCT)


def test_labels_de_and_unique():
    with translation.override("de"):
        for kind in (card_forms.PRODUCT, card_forms.PROMO):
            assert str(card_forms.label_for(KEY, kind)) == "Nur Text"
            labels = [str(lab) for _k, lab, _h in card_forms.forms_for(kind)]
            assert len(labels) == len(set(labels)), labels


def test_every_label_and_hint_of_the_registry_is_translated():
    """Подпись и (если есть) подсказка каждой формы — msgid с переводом во всех пяти `.po`."""
    import polib

    pos = {
        lang: polib.pofile(str(ROOT / "locale" / lang / "LC_MESSAGES" / "django.po"))
        for lang in ("de", "en", "ru", "tr", "uk")
    }
    for key, label, hint, _kinds in card_forms.CARD_FORMS:
        for text in (label, hint):
            if not str(text):
                continue
            msgid = text._args[0]
            for lang, po in pos.items():
                entry = po.find(msgid)
                assert entry is not None, (lang, key, msgid)
                if lang != "de":
                    assert entry.msgstr, (lang, key, msgid)


def test_card_forms_does_not_import_siteconfig():
    tree = ast.parse((ROOT / "apps/core/card_forms.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert "siteconfig" not in (node.module or "") + ",".join(a.name for a in node.names)
        elif isinstance(node, ast.Import):
            assert all("siteconfig" not in a.name for a in node.names)


# ── подписи без смены ключей (Л28, ответ 18) ──────────────────────────────────


def test_compact_label_renamed_key_kept():
    assert "compact" in card_forms.ROW_FORMS
    with translation.override("de"):
        assert str(card_forms.label_for("compact", card_forms.PRODUCT)) == "Zeile mit Foto"
    with translation.override("ru"):
        assert str(card_forms.label_for("compact", card_forms.PRODUCT)) == "Строка с фото"
    with translation.override("de"):
        assert "Kompakt mit Foto" not in {
            str(lab) for _k, lab, _h in card_forms.forms_for(card_forms.PRODUCT)
        }


def test_rows_view_label_renamed_key_kept():
    from apps.tenants import siteconfig

    assert "rows" in card_forms.VIEW_SHAPES
    assert "rows" in siteconfig.SECTION_STYLES["promotions"]
    with translation.override("de"):
        assert str(siteconfig.SECTION_STYLE_LABELS["rows"]) == "Rabatt-Zeilen"
    with translation.override("ru"):
        assert str(siteconfig.SECTION_STYLE_LABELS["rows"]) == "Строки со скидкой"


def test_saved_keys_still_valid():
    from apps.tenants import siteconfig

    cfg = siteconfig.normalize({"site_defaults": {"card_style": "compact"}})
    assert cfg["site_defaults"]["card_style"] == "compact"
    cfg = siteconfig.normalize({"site_defaults": {"card_style": KEY}})
    assert cfg["site_defaults"]["card_style"] == KEY


# ── витрина: карточка товара ──────────────────────────────────────────────────

PRODUCT_TPL = '{% include "storefront/_product_card.html" %}'


def _product_html(prod, **ctx):
    base = {"p": prod, "storefront_card_style": KEY, "storefront_quick_add": True}
    base.update(ctx)
    return _render(PRODUCT_TPL, base)


def test_product_card_has_no_photo_but_keeps_the_photo_data():
    prod = _product()
    html = _product_html(prod)
    assert "<img" not in html and "data-sf-media-box" not in html and "aspect-square" not in html
    assert "Roggenbrot" in html and "Frisch aus dem Steinofen" in html
    assert "4,20" in html or "4.20" in html
    prod.refresh_from_db()
    assert prod.images == [{"url": PHOTO}]  # фото не удалены — форма его только не рисует


def test_product_card_default_unchanged_by_the_new_form():
    prod = _product()
    html = _render(PRODUCT_TPL, {"p": prod, "storefront_card_style": ""})
    assert "<img" in html and "data-sf-media-box" in html


def test_product_card_button_is_44px_named_and_without_title_duplicate():
    prod = _product()
    html = _product_html(prod)
    button = re.search(r"<button[^>]*js-add-btn[^>]*>", html)
    assert button, html
    tag = button.group(0)
    assert "w-11" in tag and "h-11" in tag
    assert re.search(r'aria-label="[^"]*Roggenbrot', tag), tag
    assert " title=" not in tag


def test_product_card_sold_out_is_text_not_only_colour():
    prod = _product(stock_quantity=0)
    assert not prod.in_stock
    with translation.override("en"):
        html = _product_html(prod)
    assert "sold out" in html
    assert "js-add-btn" not in html  # нет кнопки заказа у распроданного
    assert _white_on_light(html) == []


def test_product_card_no_white_text_on_light_tone():
    prod = _product(badge="neu", is_featured=True)
    assert _white_on_light(_product_html(prod)) == []


def test_product_card_without_js_is_a_plain_form_and_link():
    html = _product_html(_product())
    assert "<a " in html and 'href="' in html
    assert re.search(r'<form method="post" action="[^"]+"', html)


# ── витрина: карточка акции ───────────────────────────────────────────────────

PROMO_TPL = '{% include "storefront/_promo_card.html" %}'


def test_promo_card_has_no_photo_but_keeps_name_and_badge():
    promo = _promo()
    html = _render(PROMO_TPL, {"p": promo, "storefront_promo_card": KEY})
    assert "<img" not in html and "data-sf-media-box" not in html and "aspect-square" not in html
    assert "Brotwoche" in html and "20" in html
    assert _white_on_light(html) == []


def test_promo_card_wide_keeps_the_standard_form():
    html = _render(PROMO_TPL, {"p": _promo(), "storefront_promo_card": KEY, "wide": True})
    assert "sf-wide" in html


# ── витрина: услуги/номера, наборы, туры ─────────────────────────────────────


def test_sellable_card_without_photo_keeps_label_inside():
    prod = _product(badge="neu")
    html = _render(
        "{% load sellable_ui %}{% sellable_card 'product' obj edit=False %}",
        {"obj": prod, "storefront_card_style": KEY},
    )
    assert "<img" not in html and "data-sf-media-box" not in html
    assert "Roggenbrot" in html and "absolute top-3 left-3" not in html


def _combo(**kw):
    base = {
        "pk": "0b9ab43e-1c2a-4d5e-8f60-1234567890ab",
        "name_localized": "Frühstücksset",
        "description_localized": "Brot, Butter, Marmelade",
        "primary_image_url": PHOTO,
        "price": "12.90",
        "currency": "EUR",
        "free_pool": False,
        "min_persons": 0,
        "price_per_person": False,
    }
    base.update(kw)
    return SimpleNamespace(**base)


def test_combo_card_without_photo():
    html = _render(
        '{% include "storefront/_combo_card.html" %}',
        {"c": _combo(), "storefront_card_style": KEY, "storefront_orders_active": True},
    )
    assert "<img" not in html and "data-combo-img" not in html
    assert "Frühstücksset" in html and "Brot, Butter" in html


def _tour(**kw):
    base = {
        "slug": "rhein",
        "title_text": "Rheinwanderung",
        "image_url": PHOTO,
        "region_text": "Solingen",
        "summary_text": "Zwei Tage am Fluss",
        "duration_days": 2,
        "distance_km": 30,
        "difficulty": "",
        "difficulty_label": "",
        "from_price_cents": 12000,
        "from_price_eur": 120,
        "upcoming_departures": [],
    }
    base.update(kw)
    return SimpleNamespace(**base)


def test_tour_card_without_photo():
    html = _render(
        '{% include "storefront/_tour_card.html" %}',
        {"tour": _tour(), "storefront_card_style": KEY},
    )
    assert "<img" not in html and "data-sf-media-box" not in html
    assert "Rheinwanderung" in html and "Zwei Tage am Fluss" in html


# ── кабинет: мини-макет плитки выбора ────────────────────────────────────────


def test_thumb_has_its_own_minilayout_and_is_decorative():
    plain = _render('{% include "tenant/_cardform_thumb.html" with key="" %}', {})
    nur = _render(f'{{% include "tenant/_cardform_thumb.html" with key="{KEY}" %}}', {})
    assert nur.strip() and nur.strip() != plain.strip()
    assert 'aria-hidden="true"' in nur
    assert "<img" not in nur


def test_wish_heart_is_44px_in_nur_text_and_unchanged_elsewhere():
    prod = _product()
    for style, size in ((KEY, "w-11 h-11"), ("", "w-8 h-8")):
        html = _product_html(
            prod,
            storefront_card_style=style,
            storefront_wishlist_enabled=True,
            storefront_wishlist_ids=[],
        )
        assert re.search(rf'<button[^>]*data-wish-btn[^>]*class="{size} ', html), (style, size)


def test_promo_wish_heart_is_44px_in_nur_text():
    html = _render(
        PROMO_TPL,
        {
            "p": _promo(),
            "storefront_promo_card": KEY,
            "storefront_wishlist_enabled": True,
            "storefront_wishlist_promo_ids": [],
        },
    )
    assert re.search(r'<button[^>]*data-wish-btn[^>]*class="w-11 h-11 ', html)


# ── замок HIGH ревью 21g: не-nur_text разметка байт-в-байт как до среза ─────────
# Образцы `golden_fb33_21g_base/` сняты рендером ШАБЛОНОВ базы среза (7a41988) на тех
# же объектах; пересъёмка запрещена — отличие от них и есть регресс формы «Nur Text»
# (литерал `{{ muted }}` в классе обычной карточки — находка ревью 21g).
# Исключение (слово владельца 2026-12-30, FB-34.C): в пяти `product_*_rich` заменена одна строка —
# Grundpreis считается от цены акции (6,72 € / kg вместо 8,40), § 4 PAngV.

BASE_GOLDEN = Path(__file__).resolve().parent / "golden_fb33_21g_base"
OTHER_PRODUCT_FORMS = ("", "etikett", "overlay", "regal", "compact", "deal", "lookbook")
OTHER_PROMO_FORMS = ("", "preis", "regal", "deal", "ring", "lookbook", "coupon")
_PK_PRODUCT = "5f0c8c2e-0000-4000-8000-000000021001"
_PK_VARIANTS = "5f0c8c2e-0000-4000-8000-000000021002"
_PK_PROMO = "5f0c8c2e-0000-4000-8000-000000021003"


def _rich_product():
    """Товар со всем «приглушённым»: категория, промо-цены, Grundpreis, отзывы,
    аллергены и PAngV-референс."""
    from apps.catalog.tests.factories import CategoryFactory

    cat = CategoryFactory(name={"de": "Brote"}, slug="brote-21g")
    prod = _product(
        id=_PK_PRODUCT,
        sku="ROG-21G",
        category=cat,
        allergens=["gluten", "eier"],
        unit="kg",
        content_amount=Decimal("0.500"),
    )
    prod.__dict__["_pf_active_variants"] = []
    prod.promo_price = Decimal("3.36")
    prod.promo_old = Decimal("4.20")
    prod.promo_badge = "−20 %"
    prod.promo_lowest = "3,90"
    prod.promo_savings = Decimal("0.84")
    prod.review_avg = 4.5
    prod.review_count = 12
    return prod


def _variant_product():
    prod = _product(id=_PK_VARIANTS, sku="ROG-21G-V", name={"de": "Brötchen"})
    prod.__dict__["_pf_active_variants"] = [
        SimpleNamespace(price_value=Decimal("0.60")),
        SimpleNamespace(price_value=Decimal("0.80")),
    ]
    return prod


def _base_scenarios():
    """(имя, шаблон, контекст) — все не-nur_text формы пяти карточек."""
    rich, variants, promo = _rich_product(), _variant_product(), _promo(id=_PK_PROMO)
    wish = {
        "storefront_wishlist_enabled": True,
        "storefront_wishlist_ids": [],
        "storefront_wishlist_promo_ids": [],
    }
    for style in OTHER_PRODUCT_FORMS:
        tag = style or "default"
        for pname, prod in (("rich", rich), ("variants", variants)):
            ctx = {"p": prod, "storefront_card_style": style, "storefront_quick_add": True}
            yield f"product_{tag}_{pname}", PRODUCT_TPL, {**ctx, **wish}
        yield (
            f"sellable_{tag}",
            "{% load sellable_ui %}{% sellable_card 'product' obj edit=False %}",
            {"obj": rich, "storefront_card_style": style},
        )
        yield (
            f"combo_{tag}",
            '{% include "storefront/_combo_card.html" %}',
            {"c": _combo(), "storefront_card_style": style, "storefront_orders_active": True},
        )
        yield (
            f"tour_{tag}",
            '{% include "storefront/_tour_card.html" %}',
            {"tour": _tour(), "storefront_card_style": style},
        )
    for style in OTHER_PROMO_FORMS:
        yield (
            f"promo_{style or 'default'}",
            PROMO_TPL,
            {"p": promo, "storefront_promo_card": style, **wish},
        )
    yield (
        "promo_nur_text_wide",
        PROMO_TPL,
        {"p": promo, "storefront_promo_card": KEY, "wide": True, **wish},
    )


def _render_base_scenarios() -> dict[str, str]:
    with translation.override("de"):
        return {name: _render(tpl, ctx) for name, tpl, ctx in _base_scenarios()}


def test_other_forms_render_byte_for_byte_as_before_the_slice():
    out = _render_base_scenarios()
    assert len(out) == 5 * len(OTHER_PRODUCT_FORMS) + len(OTHER_PROMO_FORMS) + 1
    drift = [n for n, html in out.items() if html != (BASE_GOLDEN / f"{n}.html").read_text()]
    assert drift == [], drift


def test_other_forms_have_no_template_literal():
    for name, html in _render_base_scenarios().items():
        assert "{{" not in html and "{%" not in html, name
        assert "{{" not in (BASE_GOLDEN / f"{name}.html").read_text(), name


# ── MEDIUM ревью 21g: описание, перенос имени, порядок и подпись сердечка, контраст ──


def _heart_ctx(**kw):
    kw.update(storefront_wishlist_enabled=True, storefront_wishlist_ids=[])
    return kw


def test_nur_text_description_is_plain_text_even_when_rich():
    prod = _product(description={"de": "<p>Frisch <b>aus</b> dem Steinofen</p>"})
    html = _product_html(prod)
    assert "&lt;" not in html and "<b>" not in html
    assert "Frisch aus dem Steinofen" in html


def test_nur_text_name_wraps_by_words_and_padding_is_only_on_the_top_lines():
    prod = _product()
    html = _product_html(prod, **_heart_ctx())
    h3 = re.search(r"<h3[^>]*>", html).group(0)
    assert "break-words" in h3 and "hyphens-auto" in h3 and "pr-11" in h3, h3
    block = re.search(r'<div class="(px-3 pt-3 md:px-4[^"]*)"', html).group(1)
    assert "pr-" not in block, block  # отступ под сердечко не на всей колонке
    desc = re.search(r'<p class="[^"]*line-clamp-3[^"]*"', html).group(0)
    assert "pr-" not in desc


def test_nur_text_heart_follows_the_link_in_dom_and_names_the_product():
    prod = _product()
    html = _product_html(prod, **_heart_ctx())
    assert html.index("<a href=") < html.index("data-wish-form")
    assert re.search(r'data-wish-btn[^>]*aria-label="[^"]*Roggenbrot', html)
    assert html.count("data-wish-form") == 1


def test_nur_text_heart_idle_colour_is_dark_enough():
    html = _product_html(_product(), **_heart_ctx())
    btn = re.search(r"<button[^>]*data-wish-btn[^>]*>", html).group(0)
    assert "text-gray-600" in btn and "text-gray-400" not in btn
    assert 'data-idle="text-gray-600"' in btn  # скрипт сердечка вернёт тот же цвет


def test_promo_nur_text_heart_follows_link_names_promo_and_is_dark_enough():
    html = _render(
        PROMO_TPL,
        {
            "p": _promo(),
            "storefront_promo_card": KEY,
            "storefront_wishlist_enabled": True,
            "storefront_wishlist_promo_ids": [],
        },
    )
    assert html.index("<a href=") < html.index("data-wish-form")
    btn = re.search(r"<button[^>]*data-wish-btn[^>]*>", html).group(0)
    assert "Brotwoche" in btn and "text-gray-600" in btn and "text-gray-400" not in btn


def test_wish_script_restores_the_idle_colour_of_the_button():
    base = (ROOT / "templates/storefront/_base.html").read_text()
    assert "dataset.idle" in base


def test_promo_nur_text_old_price_and_notes_use_the_dark_tone():
    """Стенд 21g: зачёркнутая «старая» цена акции (`_price.html`) была gray-400 (2,5:1)."""
    prod = _product(base_price="4.20")
    promo = Promotion.objects.create(
        title={"de": "Brotwoche"}, status="active", discount_percent=20, product=prod
    )
    html = _render(PROMO_TPL, {"p": promo, "storefront_promo_card": KEY})
    assert "line-through" in html, html  # без старой цены замок ничего бы не проверял
    assert "text-gray-400" not in html, re.findall(r"<[^>]*text-gray-400[^>]*>", html)


def test_nur_text_description_decodes_entities_and_separates_paragraphs():
    """Круг 2 (MEDIUM-1): `&amp;` — один раз, абзацы — через пробел, не слитно."""
    prod = _product(description={"de": "<p>Kaffee &amp; Kuchen</p><p>Aus dem Ofen</p>"})
    html = _product_html(prod)
    assert "Kaffee &amp; Kuchen Aus dem Ofen" in html, html
    assert "&amp;amp;" not in html and "KuchenAus" not in html


def test_promo_nur_text_long_title_wraps_and_padding_is_only_on_the_top_row():
    """Круг 2 (MEDIUM-2): как у товара — отступ под сердечко не на всей колонке."""
    promo = Promotion.objects.create(
        title={"de": "Sommerschlussverkaufswochenende Spezialangebot"},
        status="active",
        discount_percent=20,
    )
    html = _render(
        PROMO_TPL,
        {
            "p": promo,
            "storefront_promo_card": KEY,
            "storefront_wishlist_enabled": True,
            "storefront_wishlist_promo_ids": [],
        },
    )
    h3 = re.search(r"<h3[^>]*>", html).group(0)
    assert "break-words" in h3 and "hyphens-auto" in h3, h3
    col = re.search(r'<div class="(p-3 md:p-4[^"]*)"', html).group(1)
    assert "pr-14" not in col, col


def test_heart_idle_is_a_single_class_token():
    """Круг 2 (LOW-2): `classList.toggle(dataset.idle)` бросает на значении с пробелом."""
    found = 0
    for name in ("_product_card.html", "_promo_card.html"):
        text = (ROOT / "templates/storefront" / name).read_text()
        for idle in re.findall(r'heart_idle="([^"]*)"', text):
            found += 1
            assert idle and not re.search(r"\s", idle), idle
    assert found == 2
