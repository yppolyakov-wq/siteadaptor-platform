"""FB-33 ст.23 23w: одна форма «Darstellung» на вкладке «Wie anordnen» и плитка «Standard».

План `docs/fb33-stack23-plan-2026-12-09.md` §5a 23w, §7 (замок 23w), ловушки Л6, Л7, Л8, Л14,
Л17; макет S23Wie. Решения владельца 2026-12-11 (сильнее текста плана):

1. «Standard» — базовая форма карточки платформы: хранится сентинел `standard`, на витрине —
   форма `""` реестра без наследования из Design и типа акции (обходит `site_defaults` /
   `storefront_card_style` и `list_blocks.base_view`); «Wie im Design (X)» — пустой ключ.
2. Выбор карточки — на «wie»: одна форма, две группы `fieldset/legend` («Ansicht», «Karte»),
   одна кнопка; вкладки «Karte» у списков нет, старые `?tab=karte` открывают «wie».
3. Подсказку `data-window-hint` на «Was zeigen» не трогаем; на «wie» её нет.
"""

from __future__ import annotations

import re

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.utils import translation

from apps.catalog.tests.factories import ProductFactory
from apps.core import block_window, card_forms, list_blocks, site_schema
from apps.core.tests.test_fb27_r2_draft import Browser, _tenant
from apps.core.tests.test_fb33_m3_1b_window_cancel import _home_item, _post
from apps.core.tests.test_fb33_m3_window_before import _panel
from apps.tenants import siteconfig

pytestmark = pytest.mark.django_db

STANDARD = "standard"
#: замки до кода (strict xfail) — снимаются кодом среза
XF = pytest.mark.xfail(strict=True, reason="23w: ещё не сделано")

CFG = {
    "sections": [
        {"key": "hero"},
        {"key": "products", "enabled": True},
        {"key": "list", "id": "l1", "enabled": True, "data": {"source": "products"}},
        {"key": "list", "id": "a1", "enabled": True, "data": {"source": "promotions"}},
    ],
}


def _browser(cfg=None):
    tenant = _tenant()
    tenant.site_config = cfg or CFG
    tenant.save()
    return Browser(tenant)


def _get(b, query, lang="de"):
    with translation.override(lang):
        return _panel(b.get(query))


def _tab(html, key):
    at = html.find(f'data-window-tab="{key}"')
    if at < 0:
        return ""
    return html[at : html.index("</section>", at)]


def _forms(html):
    return re.findall(r"<form\b.*?</form>", html, flags=re.S)


def _darstellung(html):
    m = re.search(r'<form[^>]*id="bw-form-listview".*?</form>', html, flags=re.S)
    return m.group(0) if m else ""


def _active(html):
    m = re.search(r'data-window-tab="([a-z]+)" tabindex="-1"', html)
    return m.group(1) if m else ""


# ─────────────────────────────── хранение сентинела (Л8) ───────────────────────────────


@XF
def test_standard_survives_normalize_of_a_list_block_and_a_builtin_list():
    assert card_forms.STANDARD == STANDARD
    assert (
        siteconfig._clean_list_block({"source": "products", "card": STANDARD})["card"] == STANDARD
    )
    assert (
        siteconfig._clean_list_block({"source": "promotions", "card": STANDARD})["card"] == STANDARD
    )
    assert siteconfig.clean_builtin_list_data("products", {"card": STANDARD})["card"] == STANDARD
    # вид без карточки (прайс-лист) — формы нет и у «Standard»
    data = {"source": "products", "style": "preisliste", "card": STANDARD}
    assert "card" not in siteconfig._clean_list_block(data)
    # у источника без карточки (категории) — тоже
    assert "card" not in siteconfig._clean_list_block({"source": "categories", "card": STANDARD})


@XF
def test_standard_is_no_form_of_the_registry():
    """Сентинел — не форма реестра: опции, `keys_for` и формы объекта его не знают."""
    for kind in (card_forms.PRODUCT, card_forms.PROMO):
        assert STANDARD not in card_forms.keys_for(kind)
        assert STANDARD not in {k for k, _l, _h in card_forms.forms_for(kind)}
    assert card_forms.normalize_for_view("", card_forms.PRODUCT, STANDARD) == STANDARD
    assert card_forms.normalize_for_view("preisliste", card_forms.PRODUCT, STANDARD) == ""


@XF
def test_scope_type_keeps_the_standard_choice():
    """«Den ganzen Typ» (`_scope_items`) не теряет «Standard» молча (Л8)."""
    cfg = {"sections": []}
    items = [{"key": "list", "id": "a1", "data": {"source": "promotions", "type": "woche", "card": STANDARD,
                                   "scope": "type"}}]  # fmt: skip
    types = list_blocks._scope_items(cfg, items, {}, None)
    kept = (
        items[0]["data"].get("card") == STANDARD
        or (types or {}).get("woche", {}).get("card") == STANDARD
    )
    assert kept


@XF
def test_structure_hash_sees_the_standard_choice():
    import copy

    cfg = copy.deepcopy(CFG)
    before = site_schema.structure_hash(cfg)
    cfg["sections"][2]["data"]["card"] = STANDARD
    assert site_schema.structure_hash(cfg) != before


# ─────────────────────────────── витрина (Л14) ───────────────────────────────


@XF
def test_effective_view_resolves_standard_to_the_platform_form():
    cfg = {"site_defaults": {"card_style": "overlay", "promo_card": "coupon"}}
    assert list_blocks.effective_view(cfg, {"source": "products", "card": STANDARD})["card"] == ""
    promo = {"source": "promotions", "card": STANDARD, "type": "woche"}
    cfg["promo_groups"] = {"woche": {"card": "ring"}}
    assert list_blocks.effective_view(cfg, promo)["card"] == ""
    # без сентинела — наследование, как было
    assert list_blocks.effective_view(cfg, {"source": "products"})["card"] == "overlay"


@XF
def test_builtin_row_card_resolves_standard():
    from apps.tenants.templatetags import siteui

    row = {"key": "products", "data": {"card": STANDARD}}
    ctx = {"storefront_card_style": "overlay", "storefront_promo_card": "coupon"}
    assert siteui.row_card(ctx, row) == ""
    assert siteui.row_card(ctx, row, card_forms.PROMO) == ""
    assert siteui.row_card(ctx, {"key": "products", "data": {}}) == "overlay"


def _home(tenant):
    from apps.promotions import public_views

    req = RequestFactory().get("/")
    SessionMiddleware(lambda r: None).process_request(req)
    req.session["s23w"] = 1  # непустая сессия — мимо кэша страниц
    req.tenant = tenant
    body = public_views.storefront_home(req).content.decode()
    return re.sub(r'(csrfmiddlewaretoken" value=|nonce=)"[^"]*"', r"\1", body)


@XF
@pytest.mark.parametrize("ref", ["l1", "products"])
def test_storefront_with_standard_equals_the_platform_form(settings, ref):
    """Решение 1: блок со «Standard» при Design «Text auf Foto» — байт-в-байт как блок с
    базовой формой (Design «Standard», своей нет)."""
    settings.ROOT_URLCONF = "config.urls_tenant"
    ProductFactory(name={"de": "Brot"}, price="3.50")
    tenant = _tenant()
    base = {"sections": [{"key": "hero", "enabled": False},
                         {"key": "products", "enabled": ref == "products"},
                         *([{"key": "list", "id": "l1", "enabled": True,
                             "data": {"source": "products"}}] if ref == "l1" else [])]}  # fmt: skip

    def render(card, design):
        cfg = {**base, "site_defaults": {"card_style": design} if design else {}}
        cfg["sections"] = [dict(s, data=dict(s.get("data") or {})) for s in base["sections"]]
        row = next(s for s in cfg["sections"] if (s.get("id") or s["key"]) == ref)
        if card:
            row["data"]["card"] = card
        tenant.site_config = cfg
        tenant.save()
        return _home(tenant)

    plain = render("", "")
    assert render(STANDARD, "overlay") == plain
    assert render("", "overlay") != plain  # наследование Design по-прежнему действует


# ─────────────────────────────── окно: одна форма (Л6, Л17) ───────────────────────────────


@XF
def test_wie_tab_has_one_form_with_both_axes_and_no_karte_tab():
    b = _browser()
    html = _get(b, "?seite=home&block=l1&tab=wie")
    assert 'data-window-tab="karte"' not in html
    assert 'data-window-tab-link="karte"' not in html
    wie = _tab(html, "wie")
    form = _darstellung(wie)
    assert form
    assert 'name="f_card"' in form and 'name="f_style"' in form
    assert len(re.findall(r'<button[^>]*value="update"', form)) == 1
    # ровно две legend: «Ansicht» и «Karte»
    legends = re.findall(r"<legend[^>]*>(.*?)</legend>", form, flags=re.S)
    assert [re.sub(r"<[^>]+>|\s+", " ", x).strip() for x in legends] == ["Ansicht", "Karte"]
    assert 'role="radiogroup"' in form
    # f_card — только в этой форме окна (и в её сбросе)
    owners = [f for f in _forms(html) if 'name="f_card"' in f]
    assert len(owners) <= 2 and all(
        f is form or f == form or "data-schema-card-reset-form" in f for f in owners
    )
    assert "data-window-hint" not in wie


def test_geraete_is_a_neighbour_not_inside_darstellung():
    b = _browser()
    wie = _tab(_get(b, "?seite=home&block=l1&tab=wie"), "wie")
    form = _darstellung(wie)
    assert 'data-window-part="geraete"' in wie
    assert 'value="hidden_on"' not in form and "Zeigen auf" not in form


@XF
def test_standard_and_wie_im_design_are_two_tiles():
    tenant = _tenant()
    tenant.site_config = {**CFG, "site_defaults": {"card_style": "overlay"}}
    tenant.save()
    form = _darstellung(_tab(_get(Browser(tenant), "?seite=home&block=l1"), "wie"))
    radios = re.findall(r'<input type="radio" name="f_card" value="([^"]*)"', form)
    assert radios[:2] == ["", STANDARD]
    assert len(radios) == len(set(radios))
    assert "Wie im Design (Text on photo)" in form or "Wie im Design (Text auf Foto)" in form
    assert re.search(r'value=""[^>]*checked', form)


@XF
def test_old_karte_link_opens_wie():
    b = _browser()
    html = _get(b, "?seite=home&block=l1&tab=karte")
    assert _active(html) == "wie"
    assert block_window.explicit_tab(block_window.tabs({"groups": [], "card_pick": {"x": 1},
                                                        "ref": "l1"}, {}), "karte") == "wie"  # fmt: skip


@XF
def test_one_post_saves_both_axes_and_repeat_is_idempotent():
    b = _browser()
    b.get("?seite=home&block=l1&tab=wie")
    sent = {"f_style": "", "f_out": "slider", "f_card": STANDARD}
    _post(b, seite="home", ref="l1", op="update", panel_present="1", tab="wie", **sent)
    data = _home_item(b, "l1")["data"]
    assert data["card"] == STANDARD and data.get("out") == "slider"
    _post(b, seite="home", ref="l1", op="update", panel_present="1", tab="wie", **sent)
    assert _home_item(b, "l1")["data"] == data
    form = _darstellung(_tab(_get(b, "?seite=home&block=l1&tab=wie"), "wie"))
    assert re.search(rf'value="{STANDARD}"[^>]*checked', form)
    # сброс на «Wie im Design» — ключ уходит
    _post(b, seite="home", ref="l1", op="update", panel_present="1", f_card="")
    assert "card" not in _home_item(b, "l1")["data"]


def test_zu_tab_from_wie_applies_the_darstellung_form():
    b = _browser()
    html = _get(b, "?seite=home&block=l1&tab=wie")
    nav = block_window.apply_form(
        [
            {"key": "was", "active": False, "parts": ["list"]},
            {"key": "wie", "active": True, "parts": ["listview", "platz", "geraete"]},
        ]  # fmt: skip
    )
    assert nav and nav["form"] == "bw-form-listview"
    assert 'data-window-tab-link="was"' in html and 'form="bw-form-listview"' in html


@XF
@pytest.mark.parametrize("bad", [["x"], {"a": 1}, 7, "unbekannt"])
def test_broken_card_value_shows_as_wie_im_design(bad):
    cfg = {"sections": [{"key": "hero"},
                        {"key": "list", "id": "l1", "enabled": True,
                         "data": {"source": "products", "card": bad}}]}  # fmt: skip
    form = _darstellung(_tab(_get(_browser(cfg), "?seite=home&block=l1"), "wie"))
    assert form
    assert re.search(r'name="f_card" value=""[^>]*checked', form)


@XF
@pytest.mark.parametrize(
    "lang, words",
    [
        ("ru", ("Вид", "Карточка")),
        ("uk", ("Вигляд", "Картка")),
        ("en", ("View", "Card")),
        ("tr", ("Görünüm", "Kart")),
    ],  # fmt: skip
)
def test_translations_of_the_two_legends(lang, words):
    form = _darstellung(_tab(_get(_browser(), "?seite=home&block=l1", lang=lang), "wie"))
    legends = re.findall(r"<legend[^>]*>(.*?)</legend>", form, flags=re.S)
    assert [x.strip() for x in legends] == list(words)
