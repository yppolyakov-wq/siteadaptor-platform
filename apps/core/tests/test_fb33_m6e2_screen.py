"""FB-33 стопка 19 M6e2: экран «Seitenaufbau» и черновик — `von` только существующей видимой
страницы (S15-von), «только чтение» страницы объекта без права на объект (решение 30, 18c-1),
учитель в типах страниц (R6), SEO своей страницы `seite:` — часть «не структура» (К13).

План `docs/fb33-stack19-plan-2026-12-02.md` §1 (18c-1, S15-von), §2ж, §3 (К13, К19), §4.1
«M6e2», §4.3 R6; рамка — `docs/fb33-m6-plan-2026-11-27.md` §1 (решения 19, 28, 29, 30).
Виды из `aufbau_draft.NOT_YET_EDITABLE` проверяются с набором, подменённым пустым (его снимает
координатор после свода волны).
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.test import RequestFactory
from django.utils import translation

from apps.core import aufbau_draft, site_schema
from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    WEBSITE,
    full_rights,
    product,
    rights,
    set_config,
    site_ctx,
    stored,
    text_block,
)

pytestmark = pytest.mark.django_db

READONLY_TITLE = "Nur ansehen"
READONLY_TEXT = (
    "Sie können diese Seite ansehen, aber nicht ändern. Dafür brauchen Sie das Recht, "
    "dieses Objekt zu bearbeiten."
)


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def _german():
    with translation.override("de"):
        yield


@pytest.fixture
def site():
    for tenant in site_ctx():
        tenant.disabled_modules = []
        tenant.save(update_fields=["disabled_modules"])
        yield tenant


def _get(site, user, query):
    from apps.core.site_schema_views import site_schema_view

    request = RequestFactory().get("/dashboard/site/aufbau/", query)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = user
    site.refresh_from_db()
    connection.tenant = site
    request.tenant = site
    return site_schema_view(request)


def _code(kind, obj):
    return os_.code_of(os_.ref(kind, obj), obj)


# ───────────── S15-von ─────────────


def test_m6e_von_unknown_text_page_rejected(site):
    """`von` принимается только у существующей видимой страницы: несуществующий
    `seite:<slug>`, неопубликованная своя страница, выключенный или несуществующий объект — ""."""
    from apps.core.models import ContentPage
    from apps.core.site_schema_views import _page_path

    ContentPage.objects.create(slug="da", title="Da", is_published=True)
    ContentPage.objects.create(slug="entwurf", title="Entwurf", is_published=False)
    assert _page_path(site, "/seite/da/", "text@seite:da") == "/seite/da/"
    assert _page_path(site, "/seite/nope/", "text@seite:nope") == ""
    assert _page_path(site, "/seite/entwurf/", "text@seite:entwurf") == ""
    on, off = product(), product(is_active=False)
    assert _page_path(site, on.get_absolute_url(), "product") == on.get_absolute_url()
    assert _page_path(site, off.get_absolute_url(), "product") == ""
    ghost = f"/sortiment/{uuid.uuid4()}/"
    assert _page_path(site, ghost, "product") == ""


def test_m6e2_blog_preview_and_von_by_slug(site):
    """Адрес превью записи блога — по слагу (`_OBJECT_PREVIEW_ROUTES`): строка объекта, образец
    общего типа, `von` со страницы записи; черновик записи — без `von`."""
    from apps.core.site_schema_views import _page_path
    from apps.events.models import BlogPost

    post = BlogPost.objects.create(title="Neu", slug="neu", is_published=True)
    BlogPost.objects.create(title="Entwurf", slug="entwurf", is_published=False)
    row = site_schema.object_row({}, _code("blog_post", post))
    assert row is not None and row.preview_url == "/blog/neu/"
    pt = next(p for p in site_schema.studio_pages.PAGE_TYPES if p.code == "blog_post")
    assert site_schema._preview_url(pt) == "/blog/neu/"
    assert _page_path(site, "/blog/neu/", "blog_post") == "/blog/neu/"
    assert _page_path(site, "/blog/entwurf/", "blog_post") == ""


# ───────────── «только чтение» (решение 30) ─────────────


def _viewer(monkeypatch, kind):
    """Сотрудник с `website.edit` и правом списка вида, без права формы объекта."""
    rights(monkeypatch, WEBSITE, os_.KINDS[kind].list_route)
    return SimpleNamespace(is_authenticated=True)


def test_m6e2_readonly_screen_has_no_edit_controls(site, monkeypatch):
    """Без права на объект: нет «⋯», «＋ Block», «Speichern», перетаскивания; плашка «Nur
    ansehen» текстом; окно блока — без правки (поля выключены, «Fertig» — ссылка). Сервер
    отказывает в операции и в «Speichern». С правом — экран как прежде."""
    set_config(site, page_blocks={"product_detail": [text_block("pb-a", "Gemeinsam")]})
    obj = product()
    code = _code("product", obj)
    user = _viewer(monkeypatch, "product")
    html = _get(site, user, {"seite": code}).content.decode()
    assert "data-schema-readonly" in html
    assert READONLY_TITLE in html and READONLY_TEXT in html
    for marker in (r"<details[^>]*data-schema-add", r"<details[^>]*data-schema-more"):
        assert not re.search(marker, html), marker
    for marker in ('value="save"', 'data-schema-drag="', 'value="toggle"'):
        assert marker not in html, marker
    html = _get(site, user, {"seite": code, "block": "description"}).content.decode()
    window = html.index("<fieldset disabled")
    assert html.index("data-window-part") > window, "части окна — внутри выключенного"
    assert 'value="window_done"' not in html, "футера окна нет (ревью F3)"
    assert 'name="op" value="window_done" class="inline-flex' not in html, "«Fertig» — ссылка"
    assert "data-schema-done>" in html
    # сервер: отказ на операцию и на «Speichern» остаётся
    request = RequestFactory().post("/dashboard/site/aufbau/", {})
    SessionMiddleware(lambda r: None).process_request(request)
    request.user, request.tenant = user, site
    with pytest.raises(site_schema.SchemaError, match="rights"):
        aufbau_draft.op(request, site, code, "toggle", ref="pb-a", notes=[])
    with pytest.raises(site_schema.SchemaError, match="rights"):
        aufbau_draft.commit(request, site, code, notes=[])
    assert stored(obj) == {"v": 1}
    # вид прежнего пути (`NOT_YET_EDITABLE`, плашки своей структуры нет) — та же плашка
    from apps.catalog.models import Combo

    combo = Combo.objects.create(name="Menü", price="19.00")
    user = _viewer(monkeypatch, "combo")
    html = _get(site, user, {"seite": _code("combo", combo)}).content.decode()
    assert "data-schema-readonly" in html
    assert not re.search(r"<details[^>]*data-schema-add", html)
    # с правом на объект — правка на месте
    full_rights(monkeypatch)
    owner = SimpleNamespace(is_authenticated=True)
    html = _get(site, owner, {"seite": code}).content.decode()
    assert "data-schema-readonly" not in html
    assert re.search(r"<details[^>]*data-schema-add", html)


# ───────────── R6: учитель в типах страниц ─────────────


def test_m6e2_teacher_ref_for_code(site):
    """R6: у учителя есть тип «Lehrerseite» (Студия и экран), у своих страниц — «Textseite»;
    оба типа — в `page_settings.TYPE_MODULES`; «Lehrerseite» — только при активном учителе."""
    from apps.core import page_settings, studio_pages
    from apps.events.models import Teacher

    teacher = Teacher.objects.create(name="Anna")
    assert os_.ref_for_code(_code("teacher", teacher), site) is not None
    assert site_schema._page_type(_code("teacher", teacher)).code == "teacher"
    labels = {p.code: str(p.label) for p in studio_pages.PAGE_TYPES}
    assert labels["teacher"] == "Lehrerseite" and labels["textseite"] == "Textseite"
    assert site_schema.host_for("teacher") == "teacher_detail"
    assert site_schema.host_for("textseite") == "textseite"
    assert page_settings.type_active(site, "teacher")
    assert page_settings.type_active(site, "textseite")
    Teacher.objects.update(is_active=False)
    assert not page_settings.type_active(site, "teacher")


# ───────────── E6 (ревью M6e1): системный слаг под кодом своей страницы ─────────────


def test_m6e2_system_slug_text_code_refused(site, monkeypatch):
    """Код `text@seite:<слаг системной страницы>` («Über uns») — не своя страница и не хост:
    с одним `website.edit` — отказ прав (как у своей страницы, `content-page-edit`); с правом
    страниц — отказ записи (хоста нет, блоки в мёртвый хост не пишутся); экран его не открывает."""
    from apps.core.models import ContentPage

    ContentPage.objects.create(slug="ueber-uns", title="Über uns")
    code = "text@seite:ueber-uns"
    with pytest.raises(site_schema.SchemaError, match="page"):
        site_schema.resolve(site, code)
    request = RequestFactory().post("/dashboard/site/aufbau/", {})
    SessionMiddleware(lambda r: None).process_request(request)
    request.tenant = site
    request.user = rights(monkeypatch, WEBSITE)
    with pytest.raises(site_schema.SchemaError, match="rights"):
        aufbau_draft.op(request, site, code, "add", block_type="text", notes=[])
    request.user = rights(monkeypatch, WEBSITE, os_.KINDS["text"].edit_route)
    with pytest.raises(site_schema.SchemaError):
        aufbau_draft.op(request, site, code, "add", block_type="text", notes=[])
    site.refresh_from_db()
    assert "seite:ueber-uns" not in ((site.site_config or {}).get("page_blocks") or {})
    html = _get(site, SimpleNamespace(is_authenticated=True), {"seite": code}).content.decode()
    assert f'value="{code}" selected' not in html


# ───────────── счёт, «Gilt für» и слова вида: Kombi, блог, учитель, своя страница ─────────────

#: общий тип вида → (вид, «N …» для 1 и 2, «Gilt für 2 von 2 …»)
KIND_TEXTS = {
    "combo": ("combo", "1 Kombi", "2 Kombis", "Gilt für 2 von 2 Kombis."),
    "blog_post": (
        "blog_post",
        "1 Blogbeitrag",
        "2 Blogbeiträge",
        "Gilt für 2 von 2 Blogbeiträgen.",
    ),
    "teacher": ("teacher", "1 Lehrer", "2 Lehrer", "Gilt für 2 von 2 Lehrern."),
    "textseite": ("text", "1 Textseite", "2 Textseiten", "Gilt für 2 von 2 Textseiten."),
}
EVENT_TOUR = "Veranstaltungen und Touren"


@pytest.mark.parametrize("code", sorted(KIND_TEXTS))
def test_m6e2_kind_counts_and_gilt_own_words(site, monkeypatch, code):
    """Счёт и «Gilt für» общей страницы Kombi, блога, учителя и «Textseite» — словами своего
    вида, не «Veranstaltungen und Touren» (на экране и в фразе выбора страниц)."""
    from apps.core.tests.test_fb33_m6d1_kinds import make

    monkeypatch.setattr(aufbau_draft, "NOT_YET_EDITABLE", frozenset())
    kind, one, two, gilt = KIND_TEXTS[code]
    assert site_schema.own_objects_text((kind,), 1) == one
    assert site_schema.own_objects_text((kind,), 2) == two
    assert site_schema._gilt_text((kind,), 2, 2) == gilt
    assert site_schema._gilt_text((kind,), 1, 1) == f"Gilt für 1 von {one}."
    for _i in range(2):
        obj = make(kind)
        if kind == "blog_post":
            obj.is_published = True
            obj.save(update_fields=["is_published"])
    full_rights(monkeypatch)
    html = _get(site, SimpleNamespace(is_authenticated=True), {"seite": code}).content.decode()
    assert "data-schema-gilt" in html, code
    assert gilt in html, code
    assert EVENT_TOUR not in html, code


def test_m6e2_kind_words():
    """Слова вида в окне «Inhalt»: общий хост и страница одного объекта — свой род и число;
    корзина, «Über uns» и «Versand» — без слов (у этих страниц объектов нет)."""
    hexed = uuid.uuid4().hex
    expect = {
        "combo_detail": ("bei jedem Kombi-Angebot", "bei allen Kombi-Angeboten"),
        f"combo:{hexed}": ("bei jedem Kombi-Angebot", "dieses Kombi-Angebots"),
        "blog_post": ("bei jedem Beitrag", "bei allen Beiträgen"),
        f"blog_post:{hexed}": ("bei jedem Beitrag", "dieses Beitrags"),
        "teacher_detail": ("bei jedem Lehrer", "bei allen Lehrern"),
        f"teacher:{hexed}": ("bei jedem Lehrer", "dieses Lehrers"),
        "textseite": ("bei jeder Textseite", "bei allen Textseiten"),
        "seite:unsere-geschichte": ("bei jeder Textseite", "dieser Textseite"),
    }
    for host, (every, other) in expect.items():
        words = {k: str(v) for k, v in site_schema.object_words(host).items()}
        assert words.get("every") == every, host
        assert other in words.values(), host
    for host in ("cart", "info", "versand", "home", ""):
        assert site_schema.word_kind(host) == "", host
        assert site_schema.object_words(host) == {}, host


# ───────────── R9: строку можно только переместить ─────────────


def test_m6e2_move_only_row_says_move():
    """R9: строка, которую скрыть нельзя (🔒, конфигуратор Kombi), но можно переместить, —
    «Verschieben über „⋯“.», без «Ausblenden»; со скрытием — прежняя фраза; ни того ни другого —
    пусто."""
    from apps.core import window_parts

    src = SimpleNamespace(kind="block")

    def act(**flags):
        selected = {"enabled": True, **flags}
        return window_parts._content_visibility(selected, src, "", "x", False, {}, None)[1]

    assert act(can_hide=False, can_up=True) == "Verschieben über „⋯“."
    assert act(can_hide=False, can_down=True) == "Verschieben über „⋯“."
    assert "Ausblenden" not in act(can_hide=False, can_up=True, can_down=True)
    assert act(can_hide=True, can_up=True) == "Ausblenden und Verschieben über „⋯“."
    assert act(can_hide=True) == "Ausblenden über „⋯“."
    assert act(can_hide=False) == ""


# ───────────── правки ревью круга 1 (план §4.6: F1–F9, F11) ─────────────


def test_m6e2_f1_resolve_own_slug_no_system_lookup(site, monkeypatch):
    """F1: `resolve` своей страницы `seite:<не системный слаг>` не спрашивает `schema_ref`
    системных страниц (у «Versand» — запрос к заказам); системный слаг — по-прежнему отказ."""
    from django.test.utils import CaptureQueriesContext

    from apps.core import content_pages
    from apps.core.models import ContentPage

    ContentPage.objects.create(slug="unsere-geschichte", title="Unsere Geschichte")
    ContentPage.objects.create(slug="ueber-uns", title="Über uns")
    calls = []
    real = content_pages.schema_ref

    def spy(slug, tenant=None):
        calls.append(slug)
        return real(slug, tenant)

    monkeypatch.setattr(content_pages, "schema_ref", spy)
    with CaptureQueriesContext(connection) as ctx:
        site_schema.resolve(site, "text@seite:unsere-geschichte")
    assert calls == [], calls
    assert not [q["sql"] for q in ctx.captured_queries if "orders_" in q["sql"]]
    with pytest.raises(site_schema.SchemaError, match="page"):
        site_schema.resolve(site, "text@seite:ueber-uns")
    assert "ueber-uns" in calls, calls


def _readonly_block_html(site, monkeypatch, **query):
    set_config(site, page_blocks={"product_detail": [text_block("pb-a", "Gemeinsam")]})
    obj = product()
    user = _viewer(monkeypatch, "product")
    return _get(site, user, {"seite": _code("product", obj), **query}).content.decode()


def test_m6e2_f2_readonly_window_has_no_dots_hint(site, monkeypatch):
    """F2 (a11y E-1): в «Nur ansehen» окно блока не подсказывает «… über „⋯“» — «⋯» нет."""
    for block in ("description", "info", "sizes"):
        html = _readonly_block_html(site, monkeypatch, block=block)
        assert "data-schema-readonly-window" in html, block
        assert "data-inhalt-visibility" in html, block
        assert "über „⋯“" not in html, block
    full_rights(monkeypatch)  # с правом подсказка на месте (замок не пустой)
    set_config(site, page_blocks={})
    obj = product()
    owner = SimpleNamespace(is_authenticated=True)
    html = _get(site, owner, {"seite": _code("product", obj), "block": "description"})
    assert "über „⋯“" in html.content.decode()


def test_m6e2_f3_readonly_window_footer_and_described(site, monkeypatch):
    """F3 (a11y E-2, E-5): футера окна («Abbrechen»/«Fertig») в режиме чтения нет — «Fertig»
    остаётся ссылкой; выключенное окно связано с плашкой (`aria-describedby`); вкладки окна —
    ссылки (кнопки вкладок формы в выключенном fieldset мертвы), без подсказки «Übernehmen»."""
    from apps.core import block_window
    from apps.core.templatetags import block_window_ui

    html = _readonly_block_html(site, monkeypatch, block="description")
    assert re.search(
        r'<fieldset disabled[^>]*aria-describedby="schema-ro-title"[^>]*data-schema-readonly-window',
        html,
    )
    assert 'id="schema-ro-title"' in html
    assert 'value="revert"' not in html and 'value="window_done"' not in html
    assert re.search(r"<a [^>]*data-schema-done>", html), "«Fertig» — ссылка"
    form = {"part": "fields", "form": "f", "name": "op", "value": "update"}
    monkeypatch.setattr(block_window, "apply_form", lambda window: form)
    monkeypatch.setattr(block_window, "link_hint", lambda window: True)
    assert block_window_ui.bw_apply_form([]) == form
    assert block_window_ui.bw_apply_form([], True) is None
    assert block_window_ui.bw_link_hint([]) is True
    assert block_window_ui.bw_link_hint([], True) is False
    src = (Path(__file__).resolve().parents[3] / "templates/tenant/_block_window.html").read_text()
    assert "window|bw_apply_form:read_only" in src and "window|bw_link_hint:read_only" in src


def test_m6e2_f4_readonly_pick_hint(site, monkeypatch):
    """F4 (a11y E-4): без выбранного блока в режиме чтения — «… um seine Einstellungen
    anzusehen.», не «verschieben, ausblenden oder entfernen»."""
    html = _readonly_block_html(site, monkeypatch)
    assert "Tippen Sie links auf einen Block, um seine Einstellungen anzusehen." in html
    assert "um ihn zu verschieben" not in html


def test_m6e2_f5_seo_back_to_base_drops_part(site):
    """F5: SEO сменили в другом месте, пользователь вернул своё к базе правки — части нет
    (счётчик «Änderungen» не растёт)."""
    from apps.core import page_window

    host = "seite:ueber-mich"
    config = {"seo": {"pages": {host: {"title": "Alt"}}}}
    draft: dict = {}
    aufbau_draft._own_seo_op(config, draft, host, {"seo_title": "Mein"})
    assert draft[page_window.SEO_KEY] == {"title": "Mein"}
    assert draft[page_window.SEO_BASE_KEY] == {"title": "Alt"}
    elsewhere = {"seo": {"pages": {host: {"title": "Fremd"}}}}
    aufbau_draft._own_seo_op(elsewhere, draft, host, {"seo_title": "Alt"})
    assert page_window.SEO_KEY not in draft
    assert page_window.SEO_BASE_KEY not in draft


@pytest.mark.parametrize("kind", ["teacher", "combo"])
def test_m6e2_f6_off_object_no_von(site, kind):
    """F6: выключенный учитель и выключенный Kombi — страницы нет (`path_page_visible`
    False), `von` пуст; включённый — виден."""
    from apps.core.site_schema_views import _page_path
    from apps.core.tests.test_fb33_m6d1_kinds import make

    obj = make(kind)
    code = _code(kind, obj)
    assert site_schema.path_page_visible("", code)
    type(obj).objects.filter(pk=obj.pk).update(is_active=False)
    assert not site_schema.path_page_visible("", code)
    url = obj.get_absolute_url() if hasattr(obj, "get_absolute_url") else ""
    if url:
        assert _page_path(site, url, code) == ""


def test_m6e2_f8_textseite_no_broken_preview_link(site, monkeypatch):
    """F8: у общего типа «Textseite» без своих страниц — пустой `preview_url` и нет битой
    ссылки (`href=""`, `href="None"`, `href="?preview…"`)."""
    full_rights(monkeypatch)
    html = _get(site, SimpleNamespace(is_authenticated=True), {"seite": "textseite"})
    html = html.content.decode()
    assert 'href=""' not in html and 'href="None' not in html and 'href="?preview' not in html


def test_m6e2_f8_textseite_sample_when_selected(site, monkeypatch):
    """F8: образец «Textseite» — первая опубликованная своя страница (наследующая общий
    тип, не системная), строится только при выбранном типе; «Vorschau» ведёт на неё."""
    from apps.core import content_pages
    from apps.core.models import ContentPage

    ContentPage.objects.create(slug="ueber-uns", title="Über uns")
    ContentPage.objects.create(slug="entwurf", title="Entwurf", is_published=False)
    ContentPage.objects.create(slug="geschichte", title="Geschichte")
    full_rights(monkeypatch)
    html = _get(site, SimpleNamespace(is_authenticated=True), {"seite": "textseite"})
    html = html.content.decode()
    assert f'href="{content_pages.content_url("geschichte")}?' in html


def test_m6e2_f9_system_slug_commit_refused_without_page_right(site, monkeypatch):
    """F9 (sec): «Speichern» на `text@seite:<системный слаг>` без `content-page-edit` —
    отказ `rights`, как и операция."""
    from apps.core.models import ContentPage

    ContentPage.objects.create(slug="ueber-uns", title="Über uns")
    code = "text@seite:ueber-uns"
    request = RequestFactory().post("/dashboard/site/aufbau/", {})
    SessionMiddleware(lambda r: None).process_request(request)
    request.tenant = site
    request.user = rights(monkeypatch, WEBSITE)
    with pytest.raises(site_schema.SchemaError, match="rights"):
        aufbau_draft.op(request, site, code, "toggle", ref="pb-a", notes=[])
    with pytest.raises(site_schema.SchemaError, match="rights"):
        aufbau_draft.commit(request, site, code, notes=[])


def test_m6e2_f11_text_page_own_copy_rows_on_screen(site, monkeypatch):
    """F11: экран своей страницы `text@seite:<slug>` с сохранённой своей копией (черновика
    нет) показывает строки копии, а не старого хоста `seite:<slug>` — как витрина
    (`detail_parts.request_page_config`)."""
    from apps.core import detail_parts
    from apps.core.tests.test_fb33_m6d1_kinds import _seed_copy, make

    monkeypatch.setattr(aufbau_draft, "NOT_YET_EDITABLE", frozenset())
    page = make("text")
    host = f"seite:{page.slug}"
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-a", "Gemeinsam")],
            host: [text_block("pb-old", "Altblock")],
        },
    )
    _seed_copy("text", page, [text_block("pb-a", "Gemeinsam"), text_block("pb-own", "Nur hier")])
    assert os_.state_of(page) == os_.STATE_OWN
    own_page = os_.page(site.site_config, "text", page)
    shown = detail_parts.request_page_config(SimpleNamespace(), site.site_config, own_page)
    shop = [
        r.get("id") for r in (shown.get("page_blocks") or {}).get("textseite", []) if r.get("id")
    ]
    assert shop == ["pb-a", "pb-own"], shop
    rows = site_schema.load_items(site.site_config, False, host)
    assert [r.get("id") for r in rows if r.get("id")] == shop
    full_rights(monkeypatch)
    html = _get(site, SimpleNamespace(is_authenticated=True), {"seite": f"text@{host}"})
    html = html.content.decode()
    assert "Nur hier" in html and "Altblock" not in html
