"""FB-33 стопка 23, срез 23k (3.14, ответ владельца №6: A) — тексты итога корзины.

План — `docs/fb33-stack23-plan-2026-12-09.md` §5a (23k), §7 (замки 23k), Л12, Л13.
* «Überschrift» и «Hinweis» итога — тексты бизнеса: ключи `site_config`
  `cart_summary_title`/`cart_summary_note`, потолок длины в `normalize` (константы
  `detail_parts.CART_SUMMARY_MAX`) и `maxlength` в форме окна, перевод на 5 языков через
  `block_i18n`; без своего текста витрина прежняя (ключа нет);
* правятся в окне закреплённой строки «Zusammenfassung», вкладка «Texte»; «inkl. MwSt.» и
  «Versandkosten» — строками с замком (PAngV), подпись кнопки по-прежнему не пишется;
* вёрстка итога: хуки JS `[data-grand-total]`, `#summary-delivery` на месте, итог — в постоянной
  живой области `aria-live="polite"`, эмодзи 🎁🚚🔒 — в `aria-hidden`, серого `text-gray-400`
  в карточке итога нет (контраст ≥ 4,5:1).
"""

import copy
import json
import re

import pytest
from django.utils import translation

from apps.core import detail_parts
from apps.core.tests.test_fb27_r2_draft import Browser, _tenant
from apps.core.tests.test_fb33_m3_window_before import CFG, _panel
from apps.tenants import siteconfig
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db

TITLE_KEY, NOTE_KEY = "cart_summary_title", "cart_summary_note"


def _shop(cfg=None, locales=("de", "ru")):
    tenant = _tenant()
    tenant.site_config = copy.deepcopy(cfg if cfg is not None else CFG)
    tenant.enabled_locales = list(locales)
    tenant.default_locale = "de"
    tenant.save()
    return tenant


def _saved(tenant):
    return siteconfig.normalize(Tenant.objects.get(pk=tenant.pk).site_config)


def _cart(site_config, settings, lang="de"):
    from apps.core.tests.test_fb33_m3_6c_pinned import _cart_body
    from apps.tenants.tests.factories import TenantFactory

    tenant = TenantFactory.build(site_config=site_config)
    with translation.override(lang):
        return _cart_body(tenant, settings)


def _aside(body):
    start = body.index('<aside class="mt-4 lg:mt-0 lg:sticky')
    return body[start : body.index("</aside>", start)]


def _summary(body):
    start = body.index('<div id="order-summary"')
    return body[start : body.index("</aside>", start)]


# ───────────── хранение: ключ, потолок, presence-minimal ─────────────


def test_normalize_keeps_trimmed_capped_texts_and_drops_empty():
    caps = detail_parts.CART_SUMMARY_MAX
    out = siteconfig.normalize(
        {TITLE_KEY: "  Ihre\nBestellung  ", NOTE_KEY: "A" * (caps["note"] + 50)}
    )
    assert out[TITLE_KEY] == "Ihre Bestellung", "заголовок — одной строкой"
    assert out[NOTE_KEY] == "A" * caps["note"]
    assert len(siteconfig.normalize({TITLE_KEY: "T" * 999})[TITLE_KEY]) == caps["title"]
    empty = siteconfig.normalize({TITLE_KEY: "  ", NOTE_KEY: ""})
    assert TITLE_KEY not in empty and NOTE_KEY not in empty, "без своего текста ключа нет"
    assert TITLE_KEY in siteconfig.TRANSLATABLE_KEYS and NOTE_KEY in siteconfig.TRANSLATABLE_KEYS


# ───────────── витрина ─────────────


def test_storefront_without_own_texts_has_no_heading_or_note(settings):
    summary = _summary(_cart({}, settings))
    assert "data-cart-summary-title" not in summary and "data-cart-summary-note" not in summary


def test_storefront_shows_own_heading_and_note_above_the_amounts(settings):
    body = _cart({TITLE_KEY: "Ihre Bestellung", NOTE_KEY: "Abholung ab 7 Uhr."}, settings)
    summary = _summary(body)
    head = re.search(r"<h2[^>]*data-cart-summary-title[^>]*>([^<]*)</h2>", summary)
    assert head and head.group(1) == "Ihre Bestellung"
    note = re.search(r"<p[^>]*data-cart-summary-note[^>]*>([^<]*)</p>", summary)
    assert note and note.group(1) == "Abholung ab 7 Uhr."
    assert "whitespace-pre-line" in note.group(0)
    at_total = summary.index("data-grand-total")
    assert summary.index("inkl. MwSt.") > at_total
    # 23v (S23k-legal-note, решение владельца 2026-12-12): «Hinweis» — над суммами, не у кнопки § 312j
    assert summary.index("data-cart-summary-note") < at_total


def test_storefront_translates_own_texts(settings):
    cfg = {
        TITLE_KEY: "Ihre Bestellung",
        NOTE_KEY: "Abholung ab 7 Uhr.",
        "i18n": {"ru": {TITLE_KEY: "Ваш заказ", NOTE_KEY: "Самовывоз с 7 утра."}},
    }
    summary = _summary(_cart(cfg, settings, lang="ru"))
    assert "Ваш заказ" in summary and "Самовывоз с 7 утра." in summary
    assert "Ihre Bestellung" not in summary


def test_js_hooks_and_vat_note_stay(settings):
    summary = _summary(_cart({}, settings))
    assert 'id="summary-delivery"' in summary and "data-grand-total" in summary
    assert "inkl. MwSt." in summary


def test_grand_total_sits_in_a_permanent_polite_live_region(settings):
    summary = _summary(_cart({}, settings))
    total = summary.index("data-grand-total")
    opener = summary.rindex("<div", 0, total)
    tag = summary[opener : summary.index(">", opener) + 1]
    assert 'aria-live="polite"' in tag, tag
    assert "hidden" not in tag.split('class="', 1)[-1].split('"', 1)[0].split()


def test_emoji_are_hidden_and_no_faint_grey_in_the_summary_card(settings):
    aside = _aside(_cart({}, settings))
    assert "text-gray-400" not in aside
    for emoji in ("🎁", "🚚", "🔒"):
        for m in re.finditer(emoji, aside):
            before = aside[: m.start()]
            assert before.rstrip().endswith('<span aria-hidden="true">'), (emoji, before[-80:])


# ───────────── окно «Zusammenfassung» ─────────────


def test_window_has_heading_and_note_fields_with_maxlength_and_locked_lines():
    html = _panel(Browser(_shop()).get("?seite=cart&block=summary&tab=texte"))
    caps = detail_parts.CART_SUMMARY_MAX
    title = re.search(r'<input[^>]*name="f_title"[^>]*>', html)
    assert title and f'maxlength="{caps["title"]}"' in title.group(0)
    note = re.search(r'<textarea[^>]*name="f_note"[^>]*>', html)
    assert note and f'maxlength="{caps["note"]}"' in note.group(0)
    assert "Überschrift" in html and "Hinweis" in html
    assert "keine Preis- oder Pflichtangaben" in html  # 23v
    locked = re.search(r"<div[^>]*data-schema-legal-fixed.*?</ul>\s*</div>", html, re.S)
    assert locked, "закрытые строки итога видны в окне"
    assert "Fest – nicht änderbar" in html
    assert "inkl. MwSt." in locked.group(0) and "Versandkosten (Link)" in locked.group(0)
    assert locked.group(0).count("Pflichtangabe (PAngV)") == 2
    assert 'id="schema-legal-label"' in html, "подпись кнопки — прежнее поле только для чтения"


def test_texts_go_to_the_draft_and_save_writes_site_config():
    tenant = _shop()
    b = Browser(tenant)
    _resp, msgs = b.post(
        seite="cart",
        ref="summary",
        op="update",
        panel_present="1",
        f_title="Ihre Bestellung",
        f_note="Abholung ab 7 Uhr.",
        f_tr_title_ru="Ваш заказ",
    )
    assert "Diese Änderung ist hier nicht möglich." not in msgs
    assert TITLE_KEY not in _saved(tenant), "до «Speichern» — только черновик"
    b.post(seite="cart", op="save")
    saved = _saved(tenant)
    assert saved[TITLE_KEY] == "Ihre Bestellung" and saved[NOTE_KEY] == "Abholung ab 7 Uhr."
    assert saved["i18n"]["ru"][TITLE_KEY] == "Ваш заказ"


def test_button_label_and_other_ops_stay_refused():
    tenant = _shop()
    b = Browser(tenant)
    for data in (
        {"op": "update", "panel_present": "1", "f_button_label": "Jetzt kaufen"},
        {"op": "update", "panel_present": "1", "f_title": "X", "f_label": "Jetzt kaufen"},
        {"op": "toggle"},
    ):
        _resp, msgs = b.post(seite="cart", ref="summary", **data)
        assert msgs == ["Diese Änderung ist hier nicht möglich."], data
    b.post(seite="cart", op="save")
    assert "Jetzt kaufen" not in json.dumps(Tenant.objects.get(pk=tenant.pk).site_config)


def test_editing_only_the_heading_keeps_the_saved_note_and_counts_one_change():
    tenant = _shop({**CFG, NOTE_KEY: "Abholung ab 7 Uhr."})
    b = Browser(tenant)
    b.post(seite="cart", ref="summary", op="update", panel_present="1", f_title="Ihre Bestellung")
    from apps.core import aufbau_draft

    draft = (b.session.get(aufbau_draft.SESSION_KEY) or {})["cart"]
    assert draft["csum"] == {"title": "Ihre Bestellung", "note": "Abholung ab 7 Uhr."}
    saved = aufbau_draft._saved_state(_saved(tenant), False, "cart")
    assert aufbau_draft.changes(saved, draft) == 1
    b.post(seite="cart", op="save")
    out = _saved(tenant)
    assert out[TITLE_KEY] == "Ihre Bestellung" and out[NOTE_KEY] == "Abholung ab 7 Uhr."


# ───────────── ревью 23k (сессия 23-14) ─────────────


def test_language_button_does_not_refuse_the_texts():
    """Ревью HIGH-1: кнопка языка окна (`f_sprache`) — служебное поле, не чужая правка."""
    tenant = _shop(locales=("de", "ru", "en"))
    b = Browser(tenant)
    _resp, msgs = b.post(
        seite="cart",
        ref="summary",
        op="update",
        panel_present="1",
        f_title="Ihre Bestellung",
        f_note="",
        f_tr_title_ru="",
        f_sprache="en",
    )
    assert "Diese Änderung ist hier nicht möglich." not in msgs
    from apps.core import aufbau_draft

    draft = (b.session.get(aufbau_draft.SESSION_KEY) or {})["cart"]
    assert draft["csum"]["title"] == "Ihre Bestellung"


def test_old_draft_keeps_the_translation_of_an_unchanged_heading():
    """Ревью MEDIUM-2: черновик без `csum` (открыт до 23k) — перевод неизменённого
    заголовка не снимается правкой подсказки."""
    cfg = {**CFG, TITLE_KEY: "Ihre Bestellung", "i18n": {"ru": {TITLE_KEY: "Ваш заказ"}}}
    tenant = _shop(cfg)
    b = Browser(tenant)
    b.post(seite="cart", ref="summary", op="update", panel_present="1", f_note="x")
    from apps.core import aufbau_draft

    session = b.session
    draft = session[aufbau_draft.SESSION_KEY]["cart"]
    for key in ("csum", "btr", "btr_base"):
        draft.pop(key, None)
    # отпечаток основы — как у настоящего черновика до 23k (без `csum`; перепроверка M-1)
    config = _saved(tenant)
    draft["base"] = aufbau_draft._base_fingerprint(
        aufbau_draft._saved_state(config, False, draft["host"]), config, draft
    )
    session.save()
    b.post(seite="cart", ref="summary", op="update", panel_present="1", f_note="y")
    _resp, msgs = b.post(seite="cart", op="save")
    assert not any("inzwischen an anderer Stelle" in m for m in msgs), msgs
    saved = _saved(tenant)
    assert saved[NOTE_KEY] == "y", "старый черновик сохраняется без ложного конфликта"
    assert saved["i18n"]["ru"][TITLE_KEY] == "Ваш заказ"


def test_storefront_reads_the_overlay_through_localize(settings):
    """Ревью MEDIUM-1: перевод — одной точкой `siteconfig.localize` (без второго разбора
    `i18n`): перевод без немецкого текста показывается, как у прочих ключей."""
    cfg = {"i18n": {"ru": {NOTE_KEY: "Самовывоз с 7 утра."}}}
    summary = _summary(_cart(cfg, settings, lang="ru"))
    assert "Самовывоз с 7 утра." in summary
    assert "locale" not in detail_parts.cart_summary_texts.__code__.co_varnames


def test_german_fallback_on_another_language_is_marked(settings):
    """Ревью a11y MEDIUM (3.1.2): немецкий текст на витрине другого языка — с `lang="de"`."""
    cfg = {TITLE_KEY: "Ihre Bestellung", NOTE_KEY: "Abholung ab 7 Uhr."}
    summary = _summary(_cart(cfg, settings, lang="ru"))
    head = re.search(r"<h2[^>]*data-cart-summary-title[^>]*>", summary).group(0)
    note = re.search(r"<p[^>]*data-cart-summary-note[^>]*>", summary).group(0)
    assert 'lang="de"' in head and 'lang="de"' in note
    de = _summary(_cart(cfg, settings))
    assert 'lang="de"' not in re.search(r"<h2[^>]*data-cart-summary-title[^>]*>", de).group(0)
