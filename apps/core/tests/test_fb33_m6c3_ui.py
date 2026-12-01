"""FB-33 M6c3: экран «Seitenaufbau» страницы своей структуры — плашка A/B, заголовок, строки,
«⋯», общий тип «Gilt für …», выбор страницы, ★ настройки объекта, ссылки и `lang`.

План `docs/fb33-m6-plan-2026-11-27.md` §9.1 (тексты артбордов), §9.2 (экран), §7.2 / §7.2a,
§15 замки 90–98. Замки окна блока, живой области и сброса (91–93) делает срез M6c3/A2.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import translation

from apps.core import object_structure as os_
from apps.core import site_schema
from apps.core.tests.test_fb33_m6a2_support import (
    WEBSITE,
    full_rights,
    make_tenant,
    product,
    rights,
    text_block,
)
from apps.core.tests.test_fb33_m6c2_draft import (  # noqa: F401 — фикстуры
    Owner,
    _code,
    _german,
    _shared,
    _urlconf,
)

pytestmark = pytest.mark.django_db

A2_HINT = "Sobald Sie hier etwas ändern, bekommt diese Seite eine eigene Struktur."
A2 = "Diese Seite hat jetzt eine eigene Struktur. Mit „Speichern“ wird es wirksam."
SKIPPED = (
    "Diese Seite wurde nicht automatisch übernommen. Bitte prüfen Sie die Vorschau, "
    "bevor Sie speichern."
)
OWN_PARTIAL = Path("templates/tenant/_schema_own.html")


@pytest.fixture
def site():
    from apps.tenants.models import Tenant

    before = getattr(connection, "tenant", None)
    tenant = make_tenant("online_shop")
    Tenant.objects.filter(pk=tenant.pk).update(disabled_modules=[])
    tenant.disabled_modules = []
    yield tenant
    connection.tenant = before


def _user():
    return SimpleNamespace(is_authenticated=True)  # права — подменённый `allowed`


def _screen(o, query) -> str:
    from apps.core.site_schema_views import site_schema_view

    request = o.req()
    request.GET = request.GET.copy()
    request.GET.update(query)
    return site_schema_view(request).content.decode()


def _plate(html: str) -> str:
    m = re.search(r"<section[^>]*data-schema-own=.*?</section>", html, re.S)
    return m.group(0) if m else ""


def _rowbox(html: str, ref: str) -> str:
    """Кусок строки схемы `ref`: от её `li` до следующего `li` схемы."""
    start = html.find(f'="{ref}"', html.find("data-schema-lines"))
    assert start > 0, ref
    end = html.find("<li", start + 1)
    return html[html.rfind("<li", 0, start) : end if end > 0 else len(html)]


def _own_product(o, name="Roggenbrot"):
    """Товар со своей структурой: правка + «Speichern»."""
    obj = product(name=name)
    code = _code("product", obj)
    o.op(code, "add", block_type="text")
    assert o.commit(code)[0]
    return obj, code


def _mark_own(*objs):
    for obj in objs:
        type(obj)._base_manager.filter(pk=obj.pk).update(structure={"v": os_.VERSION, "rows": []})


class _Ids(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids: list[str] = []
        self.described: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.append(a["id"])
        if a.get("aria-describedby"):
            self.described += a["aria-describedby"].split()


def _ids(html: str) -> _Ids:
    p = _Ids()
    p.feed(html)
    return p


# 90 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_plate_a_same_after_reset(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    obj = product(name="Roggenbrot")
    code = _code("product", obj)
    o = Owner(site, _user())
    plate_a = _plate(_screen(o, {"seite": code}))
    assert 'data-schema-own="a"' in plate_a and A2_HINT in plate_a
    o.op(code, "toggle", ref="pb-a")
    assert o.commit(code)[0]
    plate_b = _plate(_screen(o, {"seite": code}))
    assert 'data-schema-own="b"' in plate_b and "zuruecksetzen=1" in plate_b
    o.op(code, "reset")
    after = _plate(_screen(o, {"seite": code}))
    # отличие — только вопрос перед уходом (черновик сброса не сохранён)
    after = re.sub(r' data-ps-leave="[^"]*"', "", after)

    def bare(text):
        return re.sub(r"\s+", " ", re.sub(r"<script>.*?</script>", "", text, flags=re.S))

    assert bare(after) == bare(plate_a), "A после сброса — та же плашка A"


def test_m6_plate_readonly_without_object_right(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    _obj, code = _own_product(o)
    rights(monkeypatch, WEBSITE, "catalog:product-list")  # смотреть можно, править — нет
    plate = _plate(_screen(o, {"seite": code}))
    assert 'data-schema-own="b"' in plate
    assert "zuruecksetzen" not in plate and A2_HINT not in plate
    other = _code("product", product(name="Dinkel"))
    plate = _plate(_screen(o, {"seite": other}))
    assert 'data-schema-own="a"' in plate and A2_HINT not in plate


def test_m6_plate_one_name_no_landmark_sentence(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    code = _code("product", product(name="Roggenbrot"))
    plate = _plate(_screen(Owner(site, _user()), {"seite": code}))
    m = re.match(r'<section[^>]*aria-labelledby="([^"]+)"', plate)
    assert m, "плашка — section с aria-labelledby"
    assert "aria-label=" not in plate.split(">", 1)[0]
    title = re.search(rf'id="{m.group(1)}"[^>]*>(.*?)</', plate, re.S).group(1)
    assert title.strip() == "Gemeinsame Struktur „Produktseite“", "имя — короткий заголовок"
    assert '<span aria-hidden="true">·</span>' in plate
    assert "gilt für 1 Produkt." in plate and "Änderungen dort gelten auch hier." in plate


# 91 (A2) ──────────────────────────────────────────────────────────────────────────────────


def _panel(html: str) -> str:
    m = re.search(r'<aside[^>]*id="schema-panel".*?</aside>', html, re.S)
    return m.group(0) if m else ""


def _say_messages(o, query, post):
    """POST экрана → сообщения запроса (текст, метки)."""
    from django.contrib.messages import get_messages

    from apps.core.site_schema_views import site_schema_view

    request = o.req(post)
    resp = site_schema_view(request)
    return resp, [(str(m), m.extra_tags) for m in get_messages(request)]


def _screen_with(o, query, said):
    """Экран с сообщением прошлого запроса (`said` — [(текст, метка)])."""
    from django.contrib import messages as dj

    from apps.core.site_schema_views import site_schema_view

    request = o.req()
    request.GET = request.GET.copy()
    request.GET.update(query)
    for text, tag in said:
        dj.add_message(request, dj.WARNING, text, extra_tags=tag)
    return site_schema_view(request).content.decode()


def _js_fn(name: str) -> str:
    js = AUFBAU_JS.read_text()
    at = js.index(f"function {name}(")
    return js[at : js.index("\n  }\n", at)]


def test_m6_window_names_scope_in_state_a(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    code = _code("product", product(name="Roggenbrot"))
    panel = _panel(_screen(o, {"seite": code, "block": "description"}))
    scope = re.search(r"<p[^>]*data-schema-scope[^>]*>(.*?)</p>", panel, re.S)
    assert scope, "шапка окна называет страницу"
    assert "„Roggenbrot“" in scope.group(1) and A2_HINT in scope.group(1)
    assert '<span aria-hidden="true">·</span>' in scope.group(1), "«·» — без чтения"
    # B — своя копия: имя есть, подсказки A2 нет
    _obj, own = _own_product(o, name="Dinkel")
    scope = re.search(
        r"data-schema-scope[^>]*>(.*?)</p>",
        _screen(o, {"seite": own, "block": "description"}),
        re.S,
    )
    assert "„Dinkel“" in scope.group(1) and A2_HINT not in scope.group(1)
    # без права на объект — только имя (подсказка о записи не нужна)
    rights(monkeypatch, WEBSITE, "catalog:product-list")
    scope = re.search(
        r"data-schema-scope[^>]*>(.*?)</p>",
        _screen(o, {"seite": code, "block": "description"}),
        re.S,
    )
    assert "„Roggenbrot“" in scope.group(1) and A2_HINT not in scope.group(1)
    # общая страница вида — без строки страницы
    assert "data-schema-scope" not in _screen(o, {"seite": "product", "block": "description"})


def test_m6_a2_notice_spoken_inside_window(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    code = _code("product", product(name="Roggenbrot"))
    resp, said = _say_messages(o, {}, {"seite": code, "op": "add", "type": "text"})
    assert resp.status_code == 302
    assert (A2, "schema-say") in said, "A2 помечен для одной живой области"
    html = _screen_with(o, {"seite": code}, said)
    msgs = html[html.find("data-schema-messages") :]
    assert re.search(
        r'<div role="status"[^>]*data-schema-say>[^<]*<span aria-hidden="true">⚠ </span>'
        + re.escape(A2),
        msgs,
    )
    # со скриптами: окно копирует A2 в `data-bwin-msgs`, копия под `inert` теряет role; правка
    # окна говорит «Übernommen.» и A2 одним текстом; «Fertig» повторяет A2 в области схемы
    relay = _js_fn("relayCopy")
    assert (
        "data-bwin-msgs" in relay
        and "data-schema-say" in relay
        and 'removeAttribute("role")' in relay
    )
    assert "winSay = msgText(m)" in relay and 'return said.join(" ")' in relay
    js = AUFBAU_JS.read_text()
    assert "var relayed = relayCopy();" in js and 'said = (said + " " + relayed).trim()' in js
    assert "{ say: winSay }" in _js_fn("remember") and "aufbauSay(back.say)" in js


# 92 (A2) ──────────────────────────────────────────────────────────────────────────────────


def test_m6_single_live_region_single_text(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    code = _code("product", product(name="Roggenbrot"))
    html = _screen_with(o, {"seite": code}, [(A2, "schema-say")])
    # одна живая область, разметка прежняя (31 эталон `page_nojs`)
    assert html.count("data-schema-live") == 1
    assert '<p role="status" class="sr-only" data-schema-live data-done="Übernommen."></p>' in html
    # сброс и «Verwerfen» с возвратом к общей — та же метка
    _obj, own = _own_product(o, name="Dinkel")
    resp, said = _say_messages(o, {}, {"seite": own, "op": "reset"})
    assert resp.status_code == 302 and [t for _x, t in said] == ["schema-say"]
    # без метки — прежнее (не объявление живой областью)
    resp, said = _say_messages(o, {}, {"seite": own, "op": "discard"})
    assert said == [("Änderungen verworfen.", "")]
    js = AUFBAU_JS.read_text()
    # после перезагрузки — в `data-schema-live` (после фокуса), плашка без role
    at = js.index("FB-33 M6c3 (§9.2, Y-10, Y-16)")
    chunk = js[at : at + 1200]
    assert (
        "[data-schema-messages] [data-schema-say]" in chunk and 'removeAttribute("role")' in chunk
    )
    assert "aufbauSay(" in chunk and "aufbauWindowWanted()" in chunk
    # сброс окном: текст — в живую область, видимая плашка — без role (не два текста)
    at = js.index("function settled(doc)")
    chunk = js[at : at + 1500]
    assert (
        '[data-schema-messages] [data-schema-say]").forEach(function (n) { n.removeAttribute("role")'
        in chunk
    )
    # ревью M6c3 (MEDIUM-5): речь — одной точкой `aufbauSay` (живая область `data-schema-live`)
    assert "aufbauSay(text, 150)" in chunk


def test_m6_cancel_back_to_shared_is_announced(site, monkeypatch):
    """M6c2b-6: «Abbrechen» окна, вернувший страницу к общей структуре, — сказано одним текстом."""
    from apps.core import aufbau_draft
    from apps.core.site_schema_views import _cancel_text, _own_state

    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    code = _code("product", product(name="Roggenbrot"))
    assert _own_state(o.req(), site, code) == "a"
    o.op(code, "add", block_type="text")
    assert _own_state(o.req(), site, code) == "b"
    aufbau_draft.discard(o.req(), code)
    assert _own_state(o.req(), site, code) == "a"
    assert _own_state(o.req(), site, "product") == ""
    level, text = _cancel_text("done", True)
    assert text == (
        "Änderungen an diesem Block zurückgenommen. Diese Seite zeigt wieder die gemeinsame Struktur."
    )
    # после перезагрузки: `abbruch=done` + флаг `gemeinsam` — один текст у строки или вверху
    html = _screen(
        o, {"seite": code, "abbruch": "done", "gemeinsam": "1", "zuletzt": "description"}
    )
    assert text in html
    assert text not in _screen(o, {"seite": code, "abbruch": "done", "zuletzt": "description"})
    js = AUFBAU_JS.read_text()
    assert 'params.delete("gemeinsam")' in js, "F5 не повторяет"
    # «Verwerfen» копии черновика: объявление и фокус на заголовок
    o.op(code, "add", block_type="text")
    resp, said = _say_messages(o, {}, {"seite": code, "op": "discard"})
    assert resp["Location"].endswith("#schema-title")
    assert said == [
        ("Änderungen verworfen. Diese Seite zeigt wieder die gemeinsame Struktur.", "schema-say")
    ]


def test_m6_delete_focus_goes_to_neighbour_more():
    js = AUFBAU_JS.read_text()
    assert "stash(BACK, neighbour(ref.value), { more: true })" in _js_fn("remember")
    assert 'back.more && back.ref && document.getElementById("schema-more-" + back.ref)' in js


def test_m6_no_view_right_honest_page(site, monkeypatch):
    """M6c2b-5: без права просмотра вида — короткая страница 403 без имени объекта."""
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    code = _code("product", product(name="Roggenbrot"))
    rights(monkeypatch, WEBSITE)
    from apps.core.site_schema_views import site_schema_view

    request = o.req()
    request.GET = request.GET.copy()
    request.GET.update({"seite": code})
    resp = site_schema_view(request)
    html = resp.content.decode()
    assert resp.status_code == 403
    assert "data-schema-no-access" in html and "Roggenbrot" not in html
    assert "Dafür fehlt Ihnen die Berechtigung — bitte die Inhaberin fragen." in html
    assert re.search(r"<h1[^>]*>Seitenaufbau</h1>", html)


# 93 (A2) ──────────────────────────────────────────────────────────────────────────────────


RESET_PAGE = Path("templates/tenant/schema_reset.html")
RESET_TEXT = Path("templates/tenant/_schema_reset_text.html")
AUFBAU_JS = Path("static/js/aufbau.js")


def _reset_box(html: str) -> str:
    m = re.search(r"<div[^>]*data-schema-reset-box.*?</form>", html, re.S)
    return m.group(0) if m else ""


def test_m6_reset_without_js_page(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    _obj, code = _own_product(o)
    html = _screen(o, {"seite": code, "zuruecksetzen": "1"})
    assert "<title>Zurücksetzen – „Roggenbrot“ – Seitenaufbau" in html
    nav = re.search(r'<nav aria-label="Brotkrumen".*?</nav>', html, re.S).group(0)
    assert 'aria-current="page"' in nav and "Seitenaufbau" in nav and "Roggenbrot" in nav
    box = _reset_box(html)
    assert re.search(r'<h1[^>]*id="schema-reset-title"', box)
    assert "„Roggenbrot“ zeigt danach wieder die gemeinsame Struktur „Produktseite“." in box
    # список потерь — <ul>, блок «nur hier» поимённо
    assert "Dabei geht verloren:" in box and re.search(r"<ul[^>]*>\s*<li>[^<]*nur für diese", box)
    assert "Bis dahin können Sie mit „Verwerfen“ alles zurückholen." in box
    # порядок кнопок: «Abbrechen», затем «Eigene Struktur verwerfen» (op=reset)
    assert box.index("Abbrechen") < box.index("Eigene Struktur verwerfen")
    assert re.search(r'<button[^>]*name="op" value="reset"', box)
    assert "data-site-schema" not in html, "страница подтверждения, а не экран"
    # «Eigene Struktur verwerfen» → черновик сброса, назад на страницу с фокусом на заголовок
    from apps.core.site_schema_views import site_schema_view

    resp = site_schema_view(o.req({"seite": code, "op": "reset"}))
    assert resp.status_code == 302 and resp["Location"].endswith("#schema-title")
    assert (o.own(code) or {}).get("reset") is True
    assert 'data-schema-own="a"' in _plate(_screen(o, {"seite": code}))


def test_m6_reset_page_only_for_own_copy_with_right(site, monkeypatch):
    from apps.core.site_schema_views import site_schema_view

    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    inherit = _code("product", product(name="Dinkel"))
    request = o.req()
    request.GET = request.GET.copy()
    request.GET.update({"seite": inherit, "zuruecksetzen": "1"})
    resp = site_schema_view(request)
    assert resp.status_code == 302 and "zuruecksetzen" not in resp["Location"]
    _obj, code = _own_product(o)
    rights(monkeypatch, WEBSITE, "catalog:product-list")  # смотреть можно, править — нет
    request = o.req()
    request.GET = request.GET.copy()
    request.GET.update({"seite": code, "zuruecksetzen": "1"})
    resp = site_schema_view(request)
    assert resp.status_code == 302 and "zuruecksetzen" not in resp["Location"]


def test_m6_reset_page_nothing_lost_and_skipped(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    _obj, code = _own_product(o)
    nothing = {"kind": "nothing", "n": 0, "text": "Dabei geht nichts verloren."}
    monkeypatch.setattr(os_, "losses", lambda *a, **k: [nothing])
    monkeypatch.setattr(os_, "was_skipped", lambda r: True)
    box = _reset_box(_screen(o, {"seite": code, "zuruecksetzen": "1"}))
    assert "Dabei geht nichts verloren." in box and "Dabei geht verloren:" not in box
    assert "<ul" not in box.split("data-schema-reset-confirm")[0]
    assert re.search(r'role="note"[^>]*>Diese Seite wurde nicht automatisch übernommen', box)


def test_m6_reset_page_and_dialog_same_text():
    page = RESET_PAGE.read_text()
    text = RESET_TEXT.read_text()
    assert 'include "tenant/_schema_reset_text.html"' in page
    for phrase in ("Dabei geht verloren:", "Wirksam erst mit", 'id="schema-reset-desc"'):
        assert phrase in text and phrase not in page
    # окно со скриптами строится из той же страницы (её блока), а не из своей копии текста
    js = AUFBAU_JS.read_text()
    assert "data-schema-reset-box" in js and "Dabei geht" not in js


def test_m6_reset_dialog_description_short(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    _obj, code = _own_product(o)
    box = _reset_box(_screen(o, {"seite": code, "zuruecksetzen": "1"}))
    head = box.split(">", 1)[0]
    assert 'aria-labelledby="schema-reset-title"' in head
    # описание окна ставит `aufbau.js` (у страницы `aria-describedby` к id партиала не нужен)
    assert '"aria-describedby", "schema-reset-desc"' in AUFBAU_JS.read_text()
    desc = re.search(r'id="schema-reset-desc"[^>]*>(.*?)</p>', box, re.S).group(1)
    assert (
        desc.strip() == "„Roggenbrot“ zeigt danach wieder die gemeinsame Struktur „Produktseite“."
    )


def test_m6_reset_dialog_has_msgs_host(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    _obj, code = _own_product(o)
    box = _reset_box(_screen(o, {"seite": code, "zuruecksetzen": "1"}))
    assert "data-bwin-msgs" in box
    # `aufbauError` ищет `dialog.ui-bwin[open] [data-bwin-msgs]` — окно сброса того же класса;
    # кнопка на время запроса — aria-disabled, итог при любом исходе
    js = AUFBAU_JS.read_text()
    at = js.find("FB-33 M6c3 (§9.2, Y-5")
    assert at > 0
    chunk = js[at : at + 8000]
    assert '"ui-bwin' in chunk and "aria-disabled" in chunk and "aufbauError" in chunk


# 94 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("state", ["a", "b", "phone"])
def test_m6_every_movable_row_has_more_menu(site, monkeypatch, state):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    obj = product(name="Roggenbrot")
    code = _code("product", obj)
    if state == "b":
        o.op(code, "add", block_type="text")
    query = {"seite": code}
    if state == "phone":
        query["ansicht"] = "telefon"
    html = _screen(o, query)
    rows = re.findall(r'data-schema-gear="([^"]+)"', html)
    assert rows
    for ref in rows:
        box = _rowbox(html, ref)
        if "⠿" in box or "Ausblenden" in box:
            assert f'id="schema-more-{ref}"' in box, f"«⋯» у строки {ref}"
    # скрываемый раздел с закреплённым порядком — без ⠿, но с «⋯» («Ausblenden»)
    box = _rowbox(html, "reviews")
    assert "⠿" not in box and 'id="schema-more-reviews"' in box


# 95 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("where", ["object", "shared"])
def test_m6_lock_label_is_text_in_row_description(site, monkeypatch, where):
    full_rights(monkeypatch)
    _shared(site)
    code = _code("product", product(name="Roggenbrot")) if where == "object" else "product"
    html = _screen(Owner(site, _user()), {"seite": code})
    box = _rowbox(html, "reviews")
    desc = re.search(r'<span id="schema-desc-reviews">(.*?)</span>\s*<span class="block', box, re.S)
    assert desc, box
    assert "Reihenfolge fest" in desc.group(1)
    assert not re.search(r'class="sr-only">Reihenfolge fest', desc.group(1)), "видимой подписью"
    assert (
        '<span class="float-right ml-2 select-none" aria-hidden="true" data-schema-lock>🔒' in box
    )
    assert "⠿" not in box and "data-schema-drag" not in box
    kauf = _rowbox(html, "__kauf")
    assert "feste Position" in kauf and "Reihenfolge fest" not in kauf


def test_m6_own_row_not_styled_as_selected(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    code = _code("product", product(name="Roggenbrot"))
    o.op(code, "add", block_type="text")
    o.op(code, "toggle", ref="pb-b")
    html = _screen(o, {"seite": code})
    draft = o.own(code)
    own_ids = [r["id"] for r in draft["copy"]["rows"] if r.get("id", "").startswith("cb")] or [
        r["id"] for r in draft["copy"]["rows"] if r.get("id") not in ("pb-a", "pb-b", None)
    ]
    assert own_ids
    box = _rowbox(html, own_ids[0])
    assert "border-2 border-indigo-700" not in box, "своя строка не выглядит выбранной"
    assert re.search(r"<span[^>]*data-schema-only[^>]*>nur hier</span>", box)
    hidden = html[html.find("data-schema-hidden") :]
    assert re.search(r"<span[^>]*>ausgeblendet</span>", hidden)
    assert _rowbox(html, "pb-a").count("nur hier") == 0


# 96 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_own_list_truncation_and_no_names(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    owns = [product(name=f"Brot {i:02d}") for i in range(os_.OWN_NAMES_MAX + 2)]
    _mark_own(*owns)
    product(name="Erbt")
    o = Owner(site, _user())
    html = _screen(o, {"seite": "product"})
    box = re.search(r"<div[^>]*data-schema-gilt.*?</div>", html, re.S).group(0)
    assert "Gilt für 1 von 23 Produkten." in box
    details = re.search(r"<details(?![^>]*\bopen\b)[^>]*>.*?</details>", box, re.S)
    assert details, "имена — в закрытом <details>"
    assert "22 Produkte mit eigener Struktur" in details.group(0)
    assert details.group(0).count("<a ") == os_.OWN_NAMES_MAX
    assert "und 2 weitere" in details.group(0)
    assert "Änderungen hier gelten für diese 22 nicht." in box
    rights(monkeypatch, WEBSITE)  # без права просмотра вида — без имён
    box = re.search(r"<div[^>]*data-schema-gilt.*?</div>", _screen(o, {"seite": "product"}), re.S)
    assert box and "<details" not in box.group(0) and "Brot 00" not in box.group(0)
    assert "Gilt für 1 von 23 Produkten." in box.group(0)


def test_m6_gilt_absent_without_objects(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    assert "data-schema-gilt" not in _screen(Owner(site, _user()), {"seite": "product"})


def test_m6_page_picker_marks_own_in_text(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    obj = product(name="Roggenbrot")
    _mark_own(obj)
    product(name="Dinkel")
    o = Owner(site, _user())
    html = _screen(o, {"seite": "home"})
    start = html.find('<select name="seite"')
    select = html[start : html.find("</select>", start)]
    assert '<option value="product">Produktseite</option>' in select, "текст общего пункта тот же"
    group = re.search(
        r'<optgroup label="1 Produkt mit eigener Struktur">(.*?)</optgroup>', select, re.S
    )
    assert group, select
    assert f'value="{_code("product", obj)}">Roggenbrot — eigene Struktur</option>' in group.group(
        1
    )
    rights(monkeypatch, WEBSITE)
    html = _screen(o, {"seite": "home"})
    assert "mit eigener Struktur" not in html and "Roggenbrot" not in html


def test_m6_page_picker_query_budget(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    _mark_own(product(name="Eins"))
    _screen(o, {"seite": "home"})
    with CaptureQueriesContext(connection) as one:
        _screen(o, {"seite": "home"})
    _mark_own(*[product(name=f"Mehr {i}") for i in range(6)])
    with CaptureQueriesContext(connection) as many:
        _screen(o, {"seite": "home"})
    assert len(many) == len(one), "пункты своих структур — без запроса на объект"


# 97 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("state", ["a", "b"])
def test_m6_describedby_targets_unique(site, monkeypatch, state):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    code = _code("product", product(name="Roggenbrot"))
    if state == "b":
        o.op(code, "add", block_type="text")
    parsed = _ids(_screen(o, {"seite": code}))
    dupes = {i for i in parsed.ids if parsed.ids.count(i) > 1}
    assert not dupes, dupes
    missing = set(parsed.described) - set(parsed.ids)
    assert not missing, missing


@pytest.mark.parametrize("state", ["a", "b"])
def test_m6_focus_heading_present_in_both_states(site, monkeypatch, state):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    code = _code("product", product(name="Roggenbrot"))
    if state == "b":
        o.op(code, "add", block_type="text")
    html = _screen(o, {"seite": code})
    heads = re.findall(r'<h2 id="schema-title"[^>]*>.*?</h2>', html, re.S)
    assert len(heads) == 1
    assert 'tabindex="-1"' in heads[0] and "Roggenbrot" in heads[0]


# 98 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_shared_edit_link_guards_unsaved_draft(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    code = _code("product", product(name="Roggenbrot"))
    plate = _plate(_screen(o, {"seite": code}))
    link = re.search(r"<a [^>]*data-schema-shared-edit[^>]*>.*?</a>", plate, re.S)
    assert link and 'href="/dashboard/site/aufbau/?seite=product"' in link.group(0)
    assert "Gemeinsame Struktur bearbeiten" in link.group(0)
    assert '<span aria-hidden="true">→</span>' in link.group(0)
    assert "data-ps-leave" not in link.group(0), "без черновика — без вопроса"
    o.op(code, "add", block_type="text")
    plate = _plate(_screen(o, {"seite": code}))
    link = re.search(r"<a [^>]*data-schema-shared-edit[^>]*>", plate).group(0)
    assert "data-ps-leave=" in link
    # ревью M6c3 (MEDIUM-2): вопрос задаёт `aufbau.js` делегированно (замок —
    # `test_fb33_m6c3_review.py::test_shared_edit_question_is_delegated_not_inline`)
    assert "<script" not in plate


def test_m6_pick_other_object_works_without_js(site, monkeypatch):
    from django.urls import reverse

    full_rights(monkeypatch)
    _shared(site)
    code = _code("product", product(name="Roggenbrot"))
    html = _screen(Owner(site, _user()), {"seite": code})
    link = re.search(r"<a [^>]*data-schema-other[^>]*>(.*?)</a>", html, re.S)
    assert link, "ссылка «Anderes Produkt öffnen →»"
    assert f'href="{reverse("catalog:product-list")}"' in link.group(0)
    assert "Anderes Produkt öffnen" in link.group(1)
    assert '<span aria-hidden="true">→</span>' in link.group(1)


def test_m6_no_middot_in_msgids_labels_separate_span():
    src = OWN_PARTIAL.read_text()
    tags = re.findall(r"{%\s*trans\s[^%]*%}", src)
    tags += re.findall(r"{%\s*blocktrans[^%]*%}.*?{%\s*endblocktrans\s*%}", src, re.S)
    assert tags
    for tag in tags:
        assert "·" not in tag, tag
    assert re.findall(r"·", src) and all(
        m == '<span aria-hidden="true">·</span>' for m in re.findall(r"<span[^>]*>·</span>", src)
    )
    row = Path("templates/tenant/_schema_row.html").read_text()
    assert '{% trans "nur hier" %}</span>' in row
    assert '{% trans "Reihenfolge fest" %}' in row


def test_m6_object_names_lang_only_when_known(site, monkeypatch):
    from apps.tenants.models import Tenant

    full_rights(monkeypatch)
    _shared(site)
    obj = product(name="Roggenbrot")
    _mark_own(obj)
    o = Owner(site, _user())
    with translation.override("en"):
        html = _screen(o, {"seite": "product"})
    assert not re.search(r'lang="[^"]*"[^>]*>Roggenbrot', html), "два языка — язык имени неизвестен"
    Tenant.objects.filter(pk=site.pk).update(enabled_locales=["de"])
    with translation.override("en"):
        html = _screen(o, {"seite": "product"})
    assert re.search(r'lang="de"[^>]*>Roggenbrot', html)
    with translation.override("de"):
        html = _screen(o, {"seite": "product"})
    assert not re.search(r'lang="[^"]*"[^>]*>Roggenbrot', html), "язык кабинета — без lang"


# §9.2 без номера: ★ настройки, пропущенная страница, правка «не структуры», копия ──────────


def test_m6_object_related_row_has_own_settings(site, monkeypatch):
    """M6c2b-1: «Ähnliche Produkte · Wie» на странице товара — настройка, которую хранит копия
    (писатель `_own_setting_op`); ★ без своих настроек не рисуется (шаблон страницы — §3 №6)."""
    full_rights(monkeypatch)
    _shared(site)
    code = _code("product", product(name="Roggenbrot"))
    assert site_schema.row_settings(code, "related") == ("product_related",)
    assert site_schema.setting_codes(site, code) == []
    html = _screen(Owner(site, _user()), {"seite": code, "block": "related"})
    panel = html[html.find('id="schema-panel"') :]
    assert "product_related" in panel


def test_m6_skipped_page_note_role_note(site, monkeypatch):
    from django.core.cache import cache

    from apps.core.tests.test_fb33_m6a2_support import legacy

    full_rights(monkeypatch)
    _shared(site)
    obj = legacy(product(name="Roggenbrot"))
    code = _code("product", obj)
    key = f"m6:skipped:{site.schema_name}"
    cache.set(key, {f"product:{obj.pk}": ["hash", obj.updated_at.isoformat()]}, 60)
    try:
        o = Owner(site, _user())
        assert SKIPPED not in _screen(o, {"seite": code})
        o.op(code, "toggle", ref="pb-a")
        html = _screen(o, {"seite": code})
        note = re.search(r'<p[^>]*role="note"[^>]*>(.*?)</p>', html, re.S)
        assert note and SKIPPED in note.group(1)
        live = re.search(r"<p role=\"status\"[^>]*data-schema-live[^>]*>(.*?)</p>", html, re.S)
        assert SKIPPED not in live.group(1)
    finally:
        cache.delete(key)


def test_m6_side_part_edit_keeps_plate_a(site, monkeypatch):
    from apps.core import faq_content

    full_rights(monkeypatch)
    ofaq = {"key": "faq_ref", "id": "pb-ofaq", "enabled": True, "data": {"source": "object"}}
    _shared(site, text_block("pb-a", "Gemeinsam"), ofaq)
    o = Owner(site, _user())
    code = _code("product", product(name="Roggenbrot"))
    post = {
        "faq_present": "1",
        "faq_rev": faq_content.revision([], []),
        "faq_new_q": "Eigene?",
        "faq_new_a": "Ja.",
        "faq_add": "1",
    }
    notes = o.op(code, "update", ref="pb-ofaq", post=post)
    assert o.own(code)["copy"] is None and A2 not in notes
    html = _screen(o, {"seite": code})
    assert 'data-schema-own="a"' in _plate(html), "правка части — плашка остаётся A"
    assert 'value="save"' in html, "«Speichern» — как у любого черновика"


def test_m6_new_section_after_copy_in_hidden(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    obj = product(name="Roggenbrot")
    code = _code("product", obj)
    o.op(code, "toggle", ref="pb-a")
    assert o.commit(code)[0]
    value = type(obj)._base_manager.filter(pk=obj.pk).values_list("structure", flat=True).get()
    sections = value.get("sections") or {}
    seen = [k for k in sections.get("seen") or [] if k != "reviews"]
    value["sections"] = {**sections, "seen": seen}
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=value)
    html = _screen(o, {"seite": code})
    hidden = html[html.find("data-schema-hidden") :]
    assert 'data-schema-block="reviews"' in hidden and "Einblenden" in hidden


def test_m6_kopf_fuss_note_only_on_object_pages(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site, text_block("pb-a", "Gemeinsam"))
    o = Owner(site, _user())
    note = "Kopf und Fuß der Website sind hier nicht änderbar."
    assert note in _screen(o, {"seite": _code("product", product(name="Roggenbrot"))})
    assert note not in _screen(o, {"seite": "product"})


def test_m6_plate_counts_follow_draft(site, monkeypatch):
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    product(name="Andere")
    code = _code("product", product(name="Roggenbrot"))
    assert "gilt für 2 Produkte." in _plate(_screen(o, {"seite": code}))
    o.op(code, "toggle", ref="pb-a")
    plate = _plate(_screen(o, {"seite": code}))
    assert "Eigene Struktur" in plate and "„Produktseite“ gelten hier nicht." in plate
