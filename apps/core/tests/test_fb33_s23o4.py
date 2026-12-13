"""FB-33 стопка 23, срез 23o4 (18c-4, Y-8, §5a плана стопки 23): список потерь сброса — структурой.

`object_structure.losses` отдаёт у строк блоков начало, имена и хвост фразы (переводы ngettext те же);
`site_schema.reset_confirm` — `lang` имён сайта; `_schema_reset_text.html` рисует имя `<span lang>` внутри
`<li>` (не на `<li>`, пустого `lang` нет), перечень длиннее трёх — `<li>` на имя.
"""

from __future__ import annotations

import re

import pytest
from django.template.loader import render_to_string

from apps.core import object_structure as os_
from apps.core import site_schema
from apps.core.tests.test_fb33_m6a2_support import (
    body,
    full_rights,
    product,
    site_ctx,
    stored,
    text_block,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def site():
    yield from site_ctx()


def _own(site, user, obj, rows):
    r = os_.ref("product", obj)
    value = os_.candidate(site.site_config, r, obj)
    value["rows"] += rows
    os_.write(r, value, user=user, base=os_.fingerprint(stored(obj)))
    obj.refresh_from_db()
    return r


def _plate(r, obj, lang):
    return {"state": "b", "may_edit": True, "ref": r, "obj": obj, "lang": lang}


def _render(reset):
    ctx = {"name": "Roggenbrot", "own_plate": {"type_label": "Produktseite"}, "reset": reset}
    return render_to_string("tenant/_schema_reset_text.html", ctx)


def test_s23o4_losses_structured_names(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    unnamed = {"key": "faq_ref", "id": "pb-faq", "enabled": True, "data": {}}
    r = _own(site, user, p, [text_block("pb-a", "Ofen <frisch>"), unnamed])
    line = next(x for x in os_.losses(site.site_config, r, p, body(stored(p))) if x["n"])
    assert line["kind"] == "own_blocks"
    assert [n["text"] for n in line["names"]][0] == "Ofen <frisch>"
    assert [n["own"] for n in line["names"]] == [True, False], (
        "заголовок — текст бизнеса, вид — нет"
    )
    assert line["head"].startswith("2 Blöcke nur für diese Seite") and "Texten" in line["tail"]
    assert line["list"] is False and line["rest_text"] == ""
    assert "„Ofen <frisch>“" in line["text"], "готовая строка прежняя"


def test_s23o4_losses_long_list_and_rest(site, monkeypatch):
    user = full_rights(monkeypatch)
    q = product()
    many = [text_block(f"pb-{i}", f"B{i:02d}") for i in range(os_.OWN_NAMES_MAX + 2)]
    r = _own(site, user, q, many)
    line = os_.losses(site.site_config, r, q, body(stored(q)))[0]
    assert line["list"] is True and len(line["names"]) == os_.OWN_NAMES_MAX
    assert line["rest_text"] == "und 2 weitere"


def test_s23o4_reset_confirm_passes_lang(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    r = _own(site, user, p, [text_block("pb-a", "Bread")])
    copy = body(stored(p))
    assert (
        site_schema.reset_confirm(site.site_config, _plate(r, p, "en"), {"copy": copy})["lang"]
        == "en"
    )
    assert (
        site_schema.reset_confirm(site.site_config, _plate(r, p, ""), {"copy": copy})["lang"] == ""
    )


def _li_items(html):
    return re.findall(r"<li[^>]*>.*?</li>", html, re.S)


def test_s23o4_template_span_lang_inside_li(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    unnamed = {"key": "faq_ref", "id": "pb-faq", "enabled": True, "data": {}}
    r = _own(site, user, p, [text_block("pb-a", "Bread"), unnamed])
    reset = site_schema.reset_confirm(
        site.site_config, _plate(r, p, "en"), {"copy": body(stored(p))}
    )
    html = _render(reset)
    assert '„<span lang="en">Bread</span>“' in html
    assert "<li lang" not in html and 'lang=""' not in html
    assert html.count('lang="en"') == 1, "название вида (кабинетный текст) — без lang"
    # без известного языка — ни одного lang
    reset["lang"] = ""
    html = _render(reset)
    assert "lang=" not in html and "„Bread“" in html


def test_s23o4_template_li_per_name_when_long(site, monkeypatch):
    user = full_rights(monkeypatch)
    p = product()
    r = _own(site, user, p, [text_block(f"pb-{i}", f"N{i}") for i in range(4)])
    reset = site_schema.reset_confirm(site.site_config, _plate(r, p, ""), {"copy": body(stored(p))})
    html = _render(reset)
    inner = re.search(r"<ul[^>]*>\s*<li>.*?(<ul[^>]*>.*?</ul>)", html, re.S).group(1)
    assert [re.sub(r"<[^>]+>", "", li).strip() for li in _li_items(inner)] == [
        "„N0“",
        "„N1“",
        "„N2“",
        "„N3“",
    ]
    # три и меньше — одной строкой через запятую
    r3 = _own(site, user, (q := product()), [text_block(f"pb-{i}", f"M{i}") for i in range(3)])
    html = _render(
        site_schema.reset_confirm(site.site_config, _plate(r3, q, ""), {"copy": body(stored(q))})
    )
    assert "„M0“, „M1“, „M2“" in html and html.count("<ul") == 1


def test_s23o4_long_list_phrase_before_list_and_lang(site, monkeypatch):
    """Ревью a11y 23o4 (MEDIUM): при перечне вся фраза — до вложенного `<ul>`, после него только
    «und N weitere» вне пунктов (счёт пунктов = имена); `<span lang>` и во вложенных `<li>`."""
    user = full_rights(monkeypatch)
    p = product()
    many = [text_block(f"pb-{i}", f"N{i}") for i in range(os_.OWN_NAMES_MAX + 2)]
    r = _own(site, user, p, many)
    reset = site_schema.reset_confirm(
        site.site_config, _plate(r, p, "en"), {"copy": body(stored(p))}
    )
    html = _render(reset)
    outer = re.search(r"<ul[^>]*>\s*<li>(.*?)<ul[^>]*>(.*?)</ul>(.*?)</li>", html, re.S)
    lead, inner, after = outer.groups()
    assert "nur für diese Seite – mit Texten und Übersetzungen" in lead and ":" not in lead
    assert len(_li_items(inner)) == os_.OWN_NAMES_MAX and "weitere" not in inner
    assert after.strip() == "und 2 weitere"
    assert inner.count('<span lang="en">') == os_.OWN_NAMES_MAX


def test_s23o4_escaped_and_fallback_without_slot(site, monkeypatch):
    """Ревью django 23o4 (LOW-4): имя бизнеса экранируется; перевод без `%(names)s` — готовый `text`."""
    user = full_rights(monkeypatch)
    p = product()
    r = _own(site, user, p, [text_block("pb-a", "Ofen <frisch>")])
    reset = site_schema.reset_confirm(
        site.site_config, _plate(r, p, "en"), {"copy": body(stored(p))}
    )
    html = _render(reset)
    assert "Ofen &lt;frisch&gt;" in html and "<frisch>" not in html
    monkeypatch.setattr(
        "django.utils.translation.ngettext", lambda s, pl, n: "%(n)s Block weg" if n == 1 else pl
    )
    line = next(x for x in os_.losses(site.site_config, r, p, body(stored(p))) if x["n"])
    assert line["text"] == "1 Block weg" and "names" not in line
    assert "<li>1 Block weg</li>" in _render({"losses": [line], "lang": "en"})
