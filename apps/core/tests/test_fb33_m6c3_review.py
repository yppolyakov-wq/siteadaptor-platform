"""FB-33 M6c3: замки ревью среза (django-reviewer UI, a11y-architect) — окно сброса, вопрос
«Gemeinsame Struktur bearbeiten», одна речь живой области, «nur hier» в описании строки, `lang`
имён объекта, мелочи окна сброса.

План `docs/fb33-m6-plan-2026-11-27.md` §9.2 (Y-1, Y-10, Y-16, Y-17), находки ревью сессии 18c.
JS-замки — подстроки `static/js/aufbau.js` (стенд поведения — следующая сессия).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.core import object_structure as os_
from apps.core import site_schema
from apps.core.tests.test_fb33_m6a2_support import event, full_rights, legacy, product, service
from apps.core.tests.test_fb33_m6c2_draft import (  # noqa: F401 — фикстуры
    Owner,
    _code,
    _german,
    _shared,
    _urlconf,
)
from apps.core.tests.test_fb33_m6c3_ui import (  # noqa: F401
    _mark_own,
    _own_product,
    _plate,
    _rowbox,
    _say_messages,
    _screen,
    _user,
    site,
)

AUFBAU_JS = Path("static/js/aufbau.js")
APP_SRC = Path("static/src/app.css")
APP_CSS = Path("static/css/app.css")
OWN_PARTIAL = Path("templates/tenant/_schema_own.html")
RESET_PAGE = Path("templates/tenant/schema_reset.html")
RESET_TEXT = Path("templates/tenant/_schema_reset_text.html")
SCHEMA_PAGE = Path("templates/tenant/site_schema.html")


def _js() -> str:
    return AUFBAU_JS.read_text()


def _fn(name: str) -> str:
    js = _js()
    at = js.index(f"function {name}(")
    end = js.find("\n  }\n", at)
    top = js.find("\n}\n", at)
    if end < 0 or (0 <= top < end):
        end = top
    return js[at:end]


def _rule(css: str, selector: str) -> str:
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    return m.group(1) if m else ""


# HIGH-1 ───────────────────────────────────────────────────────────────────────────────────


def test_reset_dialog_body_scrolls_and_footer_sticks():
    """Y-17: `.ui-bwin` — flex/overflow:hidden; тело окна сброса прокручивается само, подвал
    с кнопками липкий, у тела запас снизу (фокус не под подвалом), правило есть в сборке."""
    src = APP_SRC.read_text()
    body = _rule(src, ".ui-bwin [data-schema-reset-box]")
    for need in ("flex: 1 1 auto", "min-height: 0", "overflow-y: auto", "scroll-padding-bottom"):
        assert need in body, need
    foot = _rule(src, ".ui-bwin [data-schema-reset-confirm]")
    assert "position: sticky" in foot and "bottom: 0" in foot and "background" in foot
    built = APP_CSS.read_text()
    assert "[data-schema-reset-box]" in built and "[data-schema-reset-confirm]" in built


# MEDIUM-2 ─────────────────────────────────────────────────────────────────────────────────


def test_shared_edit_question_is_delegated_not_inline():
    """Инлайн-`<script>` плашки после подмены (DOMParser) не выполняется — вопрос задаёт
    `aufbau.js` делегированно в момент клика; формы объекта (`_object_structure.html`) — свои."""
    assert "<script" not in OWN_PARTIAL.read_text()
    js = _js()
    at = js.index("[data-schema-own] [data-ps-leave]")
    chunk = js[at - 400 : at + 600]
    assert 'document.addEventListener("click"' in chunk
    assert 'window.confirm(link.getAttribute("data-ps-leave"))' in chunk
    assert "<script" in Path("templates/tenant/_object_structure.html").read_text()


# MEDIUM-3, 4, 5 ───────────────────────────────────────────────────────────────────────────


def test_relay_copy_without_window_speaks_say_once():
    """Правка без окна (★, «Wie», шторка): A2 из ответа — в речь, `role` у плашки снят."""
    fn = _fn("relayCopy")
    at = fn.index("if (!box)")
    branch = fn[at : at + 700]
    assert "[data-schema-say]" in branch and 'removeAttribute("role")' in branch
    assert "msgText(" in branch


def test_settled_speaks_only_say_without_hidden_glyph():
    fn = _fn("settled")
    assert "> :last-child" not in fn
    assert "[data-schema-messages] [data-schema-say]" in fn
    assert "[aria-hidden]" in fn
    assert "aufbauSay(" in fn, "одна точка речи (LOW-6)"


def test_aufbau_say_joins_texts_of_one_load():
    fn = _fn("aufbauSay")
    assert "aufbauSay.queue" in fn
    # одна загрузка — один текст; тот же текст дважды не повторяется
    assert "indexOf(text)" in fn


# MEDIUM-6 ─────────────────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_only_here_badge_inside_row_description(site, monkeypatch):  # noqa: F811
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    code = _code("product", product(name="Roggenbrot"))
    o.op(code, "add", block_type="text")
    draft = o.own(code)
    own = [r["id"] for r in draft["copy"]["rows"] if r.get("id") not in ("pb-a", "pb-b", None)]
    html = _screen(o, {"seite": code})
    hit = None
    for ref in own:
        box = _rowbox(html, ref)
        if "data-schema-only" in box:
            hit = (ref, box)
            break
    assert hit, "строка «nur hier» есть"
    ref, box = hit
    desc = re.search(rf'<span id="schema-desc-{re.escape(ref)}">(.*?)\n</span>', box, re.S)
    assert desc and "nur hier" in desc.group(1), box


# MEDIUM-7 ─────────────────────────────────────────────────────────────────────────────────


def test_object_name_lang_in_title_scope_and_reset():
    """`lang` имени объекта — по `names_lang` (ключ `own_plate.lang`, A3b): заголовок схемы,
    шапка окна, крошки сброса; в `<title>` атрибута нет."""
    page = SCHEMA_PAGE.read_text()
    h2 = re.search(r'<h2 id="schema-title".*?</h2>', page, re.S).group(0)
    assert "own_plate.lang" in h2
    scope = re.search(r"data-schema-scope>.*?</p>", page, re.S).group(0)
    assert "own_plate.lang" in scope
    crumbs = re.search(r"<nav .*?</nav>", RESET_PAGE.read_text(), re.S).group(0)
    assert "own_plate.lang" in crumbs
    # первая фраза сброса и список потерь — имя внутри `blocktrans` / строки Python: A3b


# LOW-8 ────────────────────────────────────────────────────────────────────────────────────


def test_reset_dialog_low_findings():
    js = _js()
    at = js.index("FB-33 M6c3 (§9.2, Y-5")
    chunk = js[at : js.index("FB-33 M5c-5 (a11y A3)", at)]
    # (а) окно закрыли во время запроса — фокус всё равно на заголовок схемы
    settled = _fn("settled")
    assert "focusTitle()" in settled and "function focusTitle()" in chunk
    # (б) не-200 на GET окна — страница сброса без скриптов
    assert "err.status" in chunk and "location.assign(link.href)" in chunk
    # (в) POST прошёл, сбой отрисовки — не «nicht gespeichert», а перезагрузка
    assert "posted = true" in chunk and "if (posted || " in chunk
    # (г) таймаут POST — состояние неизвестно: перезагрузка показывает черновик
    assert '"AbortError"' in chunk
    # (е) кольцо фокуса у заголовка окна
    assert "focus-visible:ring-2" in chunk


def test_reset_link_haspopup_and_keep_fields():
    assert 'aria-haspopup="dialog"' in re.search(
        r"<a [^>]*data-schema-reset[^>]*>", OWN_PARTIAL.read_text()
    ).group(0)
    form = re.search(r"<form .*?</form>", RESET_PAGE.read_text(), re.S).group(0)
    assert '{% include "tenant/_schema_keep.html" with row_form=True %}' in form


def test_apply_speaks_relayed_on_refused_and_quiet():
    """Регрессия против прежнего `relay()`: заметки сервера звучат и при отказе и в тихом режиме."""
    js = _js()
    at = js.index("var relayed = relayCopy();")
    chunk = js[at : at + 6000]
    assert "if (relayed && (refused || quiet))" in chunk


# ───────── A3b: Python (ревью sec MEDIUM-1, django-py, a11y 5) ─────────

RESET_SAID = "Gemeinsame Struktur übernommen. Mit „Speichern“ wird es wirksam."
XF_A3B = "M6c3 ревью A3b: правка ещё не сделана"


def _legacy_with_diff(obj):
    """Объект «не тронут» (`{}`) со старыми отличиями — «свой» в счёте `counts`."""
    legacy(obj)
    type(obj)._base_manager.filter(pk=obj.pk).update(page_override={"hidden": ["x"]})
    obj.page_override = {"hidden": ["x"]}
    return obj


def _groups(*codes):
    rows = [site_schema.PageRow(code=c, label=c, host="", count=0, preview_url="") for c in codes]
    return [("Seiten", rows)]


def _own_groups(out) -> dict:
    return {label: [r.label for r in rows] for label, rows in out if "eigener Struktur" in label}


def _config(tenant):
    from apps.tenants import siteconfig

    tenant.refresh_from_db()
    return siteconfig.normalize(tenant.site_config)


def _tour(name):
    from apps.events.models import Tour

    return Tour.objects.create(title=name, slug=name.lower().replace(" ", "-"))


@pytest.mark.xfail(strict=True, reason=XF_A3B)
@pytest.mark.django_db
def test_own_lists_follow_counts_with_legacy(site, monkeypatch):  # noqa: F811
    """MEDIUM-1: «свои» в выборе и в именах «Gilt für» — тот же фильтр, что у счёта
    `object_structure.counts` (копии плюс `{}` со старыми отличиями)."""
    user = full_rights(monkeypatch)
    _shared(site)
    _mark_own(product(name="Eigen"))
    _legacy_with_diff(product(name="Alt"))
    product(name="Erbt")
    config = _config(site)
    assert os_.counts(config, "product", None)["own"] == 2
    gilt = site_schema.gilt(config, "product", user, site)
    assert [n["label"] for n in gilt["names"]] == ["Alt", "Eigen"]
    out = _own_groups(site_schema.own_picker_groups(_groups("product"), user, config))
    assert out == {
        "2 Produkte mit eigener Struktur": ["Alt — eigene Struktur", "Eigen — eigene Struktur"]
    }


@pytest.mark.xfail(strict=True, reason=XF_A3B)
@pytest.mark.django_db
def test_plate_legacy_counted_once(site, monkeypatch):  # noqa: F811
    """MEDIUM-1: объект `{}` со старыми отличиями уже «свой» в `counts`; плашка показывает его
    страницу в состоянии A — в «gilt für» она одна из наследующих (поправка `delta` по тому
    же фильтру), а черновая копия не считает его своим второй раз."""
    full_rights(monkeypatch)
    _shared(site)
    obj = _legacy_with_diff(product(name="Alt"))
    product(name="Eins")
    product(name="Zwei")
    o = Owner(site, _user())
    code = _code("product", obj)
    plate = _plate(_screen(o, {"seite": code}))
    assert 'data-schema-own="a"' in plate
    assert "gilt für 3 Produkte." in plate, plate
    config = _config(site)
    found = site_schema.own_plate(o.req(), config, code, {"copy": {}}, obj=obj)
    assert found["state"] == "b" and found["delta"] == 0


@pytest.mark.xfail(strict=True, reason=XF_A3B)
@pytest.mark.django_db
def test_picker_union_of_kinds_on_postgres(site, monkeypatch, caplog):  # noqa: F811
    """MEDIUM-2: UNION нескольких видов строится на Postgres (без молчаливого отказа):
    товар + услуга, событие + тур (один тип страницы «event»)."""
    user = full_rights(monkeypatch)
    _shared(site)
    _mark_own(product(name="Brot"), service(), event(), _tour("Alpen Tour"))
    config = _config(site)
    with caplog.at_level("WARNING", logger="apps.core.site_schema"):
        out = site_schema.own_picker_groups(_groups("product", "service", "event"), user, config)
    assert "own pages lookup failed" not in caplog.text
    assert [label for label, _rows in out][1:] == [
        "1 Produkt mit eigener Struktur",
        "1 Leistung mit eigener Struktur",
        "1 Veranstaltung mit eigener Struktur",
        "1 Tour mit eigener Struktur",
    ]


@pytest.mark.xfail(strict=True, reason=XF_A3B)
@pytest.mark.django_db
def test_picker_query_budget_absolute(site, monkeypatch):  # noqa: F811
    """MEDIUM-3: выбор — один UNION на все виды + запрос имён на вид со своими; больше
    `OWN_PICKER_MAX` — ещё COUNT. Пункты — первые по имени, не произвольные."""
    user = full_rights(monkeypatch)
    _shared(site)
    config = _config(site)
    groups = _groups("product", "service")
    _mark_own(product(name="Brot 99"))
    with CaptureQueriesContext(connection) as q:
        site_schema.own_picker_groups(groups, user, config)
    assert len(q) == 2
    _mark_own(service())
    with CaptureQueriesContext(connection) as q:
        site_schema.own_picker_groups(groups, user, config)
    assert len(q) == 3
    # больше потолка — COUNT; созданы в обратном порядке имён (порядок кучи ≠ порядок имён)
    top = site_schema.OWN_PICKER_MAX + 4
    _mark_own(*[product(name=f"Brot {i:02d}") for i in range(top, -1, -1)])
    with CaptureQueriesContext(connection) as q:
        out = site_schema.own_picker_groups(groups, user, config)
    assert len(q) == 4  # UNION, COUNT, имена товаров, имена услуг
    rows = dict(out)[f"{top + 2} Produkte mit eigener Struktur"]
    want = [f"Brot {i:02d} — eigene Struktur" for i in range(site_schema.OWN_PICKER_MAX)]
    assert [r.label for r in rows] == want


@pytest.mark.django_db
def test_shared_page_gilt_query_budget(site, monkeypatch):  # noqa: F811
    """MEDIUM-3: общая страница вида с «Gilt für» и именами — запросов не больше с числом
    своих структур (имена — одним запросом на вид, с потолком)."""
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    _mark_own(product(name="Eins"))
    product(name="Erbt")
    _screen(o, {"seite": "product"})
    with CaptureQueriesContext(connection) as one:
        assert "data-schema-gilt" in _screen(o, {"seite": "product"})
    _mark_own(*[product(name=f"Mehr {i}") for i in range(os_.OWN_NAMES_MAX + 3)])
    _legacy_with_diff(product(name="Alt"))
    with CaptureQueriesContext(connection) as many:
        _screen(o, {"seite": "product"})
    assert len(many) == len(one)


@pytest.mark.xfail(strict=True, reason=XF_A3B)
@pytest.mark.django_db
def test_reset_said_only_from_state_b(site, monkeypatch):  # noqa: F811
    """LOW: «Gemeinsame Struktur übernommen …» — только если страница была в состоянии B."""
    full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, _user())
    _obj, code = _own_product(o)
    _resp, said = _say_messages(o, None, {"seite": code, "op": "reset"})
    assert RESET_SAID in [t for t, _tag in said]
    _resp, said = _say_messages(o, None, {"seite": code, "op": "reset"})
    assert RESET_SAID not in [t for t, _tag in said]


@pytest.mark.xfail(strict=True, reason=XF_A3B)
@pytest.mark.django_db
def test_gilt_links_urlencoded_and_plate_lang(site, monkeypatch):  # noqa: F811
    """LOW: ссылки имён «Gilt für» — через urlencode; плашка несёт `lang` имён объекта."""
    user = full_rights(monkeypatch)
    _shared(site)
    _mark_own(product(name="Eigen"))
    url = site_schema.gilt(_config(site), "product", user, site)["names"][0]["url"]
    assert "%40" in url and "@" not in url.split("?", 1)[1]
    o = Owner(site, _user())
    obj = product(name="Roggen")
    plate = site_schema.own_plate(o.req(), _config(site), _code("product", obj), None, obj=obj)
    assert plate["lang"] == site_schema.names_lang(site)


@pytest.mark.xfail(strict=True, reason=XF_A3B)
@pytest.mark.django_db
def test_reset_page_keeps_view_and_name_lang(site, monkeypatch):  # noqa: F811
    """LOW 8ж / a11y 5: страница сброса без скриптов несёт `ansicht` в форме и ссылках; имя
    объекта в первой фразе — с `lang`, когда язык сайта известен и отличен от кабинета."""
    from apps.tenants.models import Tenant

    full_rights(monkeypatch)
    _shared(site)
    Tenant.objects.filter(pk=site.pk).update(enabled_locales=["en"])
    o = Owner(site, _user())
    _obj, code = _own_product(o)
    html = _screen(o, {"seite": code, "zuruecksetzen": "1", "ansicht": "telefon"})
    assert '<input type="hidden" name="ansicht" value="telefon">' in html
    assert "ansicht=telefon" in html.split('id="schema-reset-desc"')[0]
    desc = re.search(r'<p id="schema-reset-desc">(.*?)</p>', html, re.S).group(1)
    assert '<span lang="en">Roggenbrot</span>' in desc, desc
