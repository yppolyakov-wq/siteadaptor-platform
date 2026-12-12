"""FB-33 стопка 23, срез 23o3: экран «Seitenaufbau» страницы своей структуры БЕЗ копии
(состояние A — наследует или «не тронута») показывает строки кандидата — те же, с которых
начнётся черновик (`aufbau_draft._own_working`), а не путь R8 (`object_edit_rows` + общие
строки пунктиром `shared:<id>`). Экран A и первая правка не расходятся (18c-3, M6-план §7.2).

Решения владельца (2026-12-12): 1А — строки кандидата без подписи, пунктира «Auf allen Seiten
dieser Art · dort bearbeiten» в A нет, новых строк интерфейса нет; 2А — все виды своей
структуры, кроме своей страницы `seite:<slug>`, которая читает старый хост (`reads_old_host`,
M6g2 H1); Kombi — тоже вид своей структуры (2026-12-12, «По рекомендации»); №7 B — ★ layout не предлагается (`stored_setting_codes` прежний).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import translation

from apps.core import aufbau_draft, site_schema
from apps.core import object_structure as os_
from apps.core.tests import test_fb33_m6a2_support as sup
from apps.core.tests.test_fb33_m6d1_kinds import _seed_copy, make
from apps.core.tests.test_fb33_m6e2_screen import _code, _get

pytestmark = pytest.mark.django_db

NOTE = "Auf allen Seiten dieser Art"
#: запросов на категорию в `type_groups` до среза (eb54aa9) — замер ревью 23o3
PER_CATEGORY_BEFORE = 1
#: запросов экрана A «не тронутого» товара/события (замер ревью 23o3)
LEGACY_BUDGET = 2  # замер: 1 (объект по хосту)
#: запросов экрана A Kombi (замер до снятия исключения Kombi, c13c8ca)
COMBO_BUDGET = 1  # объект по хосту
#: запросов на набор в `type_groups` до снятия исключения Kombi (c13c8ca)
PER_COMBO_BEFORE = 0


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def _german():
    with translation.override("de"):
        yield


@pytest.fixture
def site():
    for tenant in sup.site_ctx():
        tenant.disabled_modules = []
        tenant.save(update_fields=["disabled_modules"])
        yield tenant


@pytest.fixture
def can_edit(monkeypatch):
    from apps.core import view_perms

    monkeypatch.setattr(view_perms, "allowed", lambda user, name, method: True)


def _group():
    from apps.promotions.models import PromoGroupPage

    return PromoGroupPage.objects.create(key="Wochenangebote")


def _tour():
    import uuid

    from apps.events.models import Tour

    tag = uuid.uuid4().hex[:6]
    return Tour.objects.create(title=f"Tour {tag}", slug=f"tour-{tag}", is_published=True)


MAKERS = {
    "tour": _tour,
    "product": sup.product,
    "service": sup.service,
    "event": sup.event,
    "category": sup.category,
    "promo_group": _group,
    "blog_post": lambda: make("blog_post"),
    "teacher": lambda: make("teacher"),
    "text": lambda: make("text"),
}


def _with_shared(site, kind, *extra_hosts):
    """Общий блок `pb-a` на общем хосте вида (у категории и группы — их общий хост)."""
    host = os_.shared_host(site.site_config or {}, kind)
    sup.set_config(site, page_blocks={host: [sup.text_block("pb-a", "Gemeinsam")]})
    return host


def _host(code):
    return code.split("@", 1)[1]


def _screen(site, code):
    return site_schema.blocks_for(site.site_config, code, host=_host(code), tenant=site)


def _refs(site, code):
    """Ref строк экрана без строки «Buchung» (`KAUF_REF` — экранная, не хранится)."""
    from apps.core.detail_parts import KAUF_REF

    return [b["ref"] for b in _screen(site, code) if b["ref"] != KAUF_REF]


def _first_draft_refs(site, kind, obj):
    """Строки, с которых начнётся черновик (`_own_working`: `_body_items` по `_base_body`)."""
    from apps.tenants import siteconfig

    cfg = siteconfig.normalize(site.site_config)
    r = os_.ref(kind, obj)
    code = _code(kind, obj)
    items = aufbau_draft._body_items(
        cfg, r, _host(code), aufbau_draft._base_body(cfg, r, obj, None)
    )
    # «Sets & Menüs» — строка экрана только при наборах (M3-9a), у сайта замков наборов нет
    return [b.get("id") or b.get("key") for b in items if b.get("key") != "combos"]


A_KINDS = ["product", "service", "event", "tour", "blog_post", "teacher", "text"]


# ───────── строки A = строки кандидата ─────────


@pytest.mark.parametrize("kind", A_KINDS)
def test_inherit_screen_rows_are_candidate(site, kind):
    """Наследует, черновика нет: строки экрана — строки кандидата, общий блок — обычной
    строкой своего id (без `shared:` и без подписи «Auf allen Seiten dieser Art»)."""
    _with_shared(site, kind)
    obj = MAKERS[kind]()
    assert os_.state_of(obj) == os_.STATE_INHERIT
    code = _code(kind, obj)
    rows = _screen(site, code)
    refs = _refs(site, code)
    assert not [r for r in refs if str(r).startswith("shared:")], refs
    assert "pb-a" in refs, refs
    assert refs == _first_draft_refs(site, kind, obj)
    assert not [b for b in rows if NOTE in str(b.get("summary", ""))]


@pytest.mark.parametrize("kind", ["category", "promo_group"])
def test_inherit_listing_kinds_screen_is_candidate(site, kind):
    """Категория и группа акций (пунктира у них не было): строки экрана = кандидат."""
    _with_shared(site, kind)
    obj = MAKERS[kind]()
    code = _code(kind, obj)
    assert _refs(site, code) == _first_draft_refs(site, kind, obj)


@pytest.mark.parametrize("kind", ["product", "event", "service"])
def test_legacy_screen_rows_are_candidate(site, kind):
    """«Не тронута» (`{}`) со своим блоком на старом хосте: строки экрана — кандидат (свой
    блок старого хоста и общий блок — обычными строками)."""
    _with_shared(site, kind)
    obj = sup.legacy(MAKERS[kind]())
    assert os_.state_of(obj) == os_.STATE_LEGACY
    code = _code(kind, obj)
    refs = _refs(site, code)
    assert not [r for r in refs if str(r).startswith("shared:")], refs
    assert refs == _first_draft_refs(site, kind, obj)


def test_screen_equals_rows_after_first_edit(site, can_edit):
    """Первая правка (выключить блок) не переставляет строки: порядок экрана до и после —
    тот же, меняется только выключенный блок."""
    from apps.core.tests.test_fb27_r2_draft import Browser

    _with_shared(site, "teacher")
    obj = make("teacher")
    code = _code("teacher", obj)
    before = _refs(site, code)
    b = Browser(site)
    b.post(seite=code, op="toggle", ref="pb-a")
    html = b.get(f"?seite={code}")
    assert "data-schema-draft" in html
    pending = b.session[aufbau_draft.OWN_KEY]
    items = next(iter(pending.values()))["items"]
    assert [i.get("id") or i.get("key") for i in items] == before


# ───────── повторное открытие, отмена, сброс ─────────


def test_reopen_writes_no_draft_and_no_copy(site, can_edit):
    """Открыть экран A дважды — ни черновика в сессии, ни копии в базе."""
    from apps.core.tests.test_fb27_r2_draft import Browser

    _with_shared(site, "teacher")
    obj = make("teacher")
    before = sup.stored(obj)
    code = _code("teacher", obj)
    b = Browser(site)
    b.get(f"?seite={code}")
    b.get(f"?seite={code}")
    assert not (b.session.get(aufbau_draft.OWN_KEY) or {})
    assert sup.stored(obj) == before
    assert os_.state_of(type(obj).objects.get(pk=obj.pk)) == os_.STATE_INHERIT


def test_discard_returns_to_candidate_rows(site, can_edit):
    """«Verwerfen» после правки: черновика нет, экран — снова строки кандидата."""
    from apps.core.tests.test_fb27_r2_draft import Browser

    _with_shared(site, "teacher")
    obj = make("teacher")
    code = _code("teacher", obj)
    want = _first_draft_refs(site, "teacher", obj)
    b = Browser(site)
    b.post(seite=code, op="toggle", ref="pb-a")
    b.post(seite=code, op="discard")
    assert not (b.session.get(aufbau_draft.OWN_KEY) or {})
    assert _refs(site, code) == want
    assert 'data-schema-shared="shared:' not in b.get(f"?seite={code}")


def test_reset_own_to_a_shows_candidate(site, can_edit):
    """Своя копия → «сброс» владельцем и сохранение: состояние A, экран — кандидат."""
    from apps.core.tests.test_fb27_r2_draft import Browser

    _with_shared(site, "teacher")
    obj = make("teacher")
    _seed_copy("teacher", obj, [sup.text_block("pb-a", "Gemeinsam"), sup.text_block("o", "Hier")])
    code = _code("teacher", obj)
    b = Browser(site)
    b.post(seite=code, op="reset", confirm="1")
    b.post(seite=code, op="save")
    obj.refresh_from_db()
    assert os_.state_of(obj) != os_.STATE_OWN
    refs = _refs(site, code)
    assert refs == _first_draft_refs(site, "teacher", obj)
    assert "pb-a" in refs and not [r for r in refs if str(r).startswith("shared:")]


# ───────── ★ layout, битые данные, края ─────────


def test_no_layout_star_in_stored_settings():
    """№7 B: шаблон страницы (`sections.layout`) в настройки копии не попадает — ★ layout
    экран A не предлагает; `stored_setting_codes` прежний."""
    for kind in os_.KINDS:
        codes = os_.stored_setting_codes(kind)
        assert os_._layout_code(kind) not in codes, kind
        assert not (set(codes) & os_._TEMPLATE_CODES), kind


def _flaky_candidate(monkeypatch, bad, exc=ValueError):
    real = os_.candidate

    def flaky(config, r, obj, **kw):
        if obj.pk == bad.pk:
            raise exc("broken")
        return real(config, r, obj, **kw)

    monkeypatch.setattr(os_, "candidate", flaky)


def test_broken_candidate_of_one_object_falls_back(site, monkeypatch, caplog):
    """Кандидат одного объекта падает — экран не падает: прежний путь R8 (общий блок
    пунктиром `shared:`), ошибка в журнал уровнем ERROR (видна Sentry) один раз на объект;
    соседний — кандидат (ревью 23o3 MEDIUM-2, LOW-1)."""
    import logging

    _with_shared(site, "teacher")
    bad, good = make("teacher"), make("teacher")
    _flaky_candidate(monkeypatch, bad)
    with caplog.at_level(logging.WARNING):
        refs = _refs(site, _code("teacher", bad))
        assert _refs(site, _code("teacher", bad)) == refs
    assert refs == ["shared:pb-a"], refs
    said = [r for r in caplog.records if "candidate" in r.getMessage()]
    assert len(said) == 1, [r.getMessage() for r in caplog.records]
    assert said[0].levelno == logging.ERROR and str(bad.pk) in said[0].getMessage()
    good_refs = _refs(site, _code("teacher", good))
    assert good_refs == ["pb-a"]


def test_broken_candidate_first_edit_is_refused_not_500(site, monkeypatch, can_edit):
    """Ревью 23o3 MEDIUM-2: первая правка у объекта с битым кандидатом — отказ «Diese
    Änderung ist hier nicht möglich.» (SchemaError), а не 500; черновика нет."""
    from apps.core.tests.test_fb27_r2_draft import Browser

    _with_shared(site, "teacher")
    bad = make("teacher")
    _flaky_candidate(monkeypatch, bad)
    b = Browser(site)
    _resp, said = b.post(seite=_code("teacher", bad), op="toggle", ref="pb-a")
    assert said == ["Diese Änderung ist hier nicht möglich."], said
    assert not (b.session.get(aufbau_draft.OWN_KEY) or {})


def test_programming_error_in_candidate_is_not_hidden(site, monkeypatch):
    """Ревью 23o3 LOW-1: AttributeError/TypeError — ошибка кода, не битые данные: не прячется
    откатом на R8."""
    _with_shared(site, "teacher")
    bad = make("teacher")
    _flaky_candidate(monkeypatch, bad, exc=AttributeError)
    with pytest.raises(AttributeError):
        _screen(site, _code("teacher", bad))


def test_own_copy_screen_is_not_caught(site, monkeypatch):
    """Ревью 23o3 MEDIUM-2: у своей копии кандидат сам мягко читает битую запись — отката
    на R8 для неё нет (ловля только для A)."""
    _with_shared(site, "teacher")
    own = make("teacher")
    _seed_copy("teacher", own, [sup.text_block("o", "Hier")])
    _flaky_candidate(monkeypatch, own)
    with pytest.raises(ValueError):
        _screen(site, _code("teacher", own))


def test_broken_stored_structure_screen_does_not_fail(site):
    """Битая копия (`rows` не список) — экран строится: кандидат из общего (ревью 23o3
    LOW-5 — строки, а не только «не упало»)."""
    _with_shared(site, "teacher")
    bad, good = make("teacher"), make("teacher")
    type(bad)._base_manager.filter(pk=bad.pk).update(structure={"v": 1, "rows": "x"})
    bad.refresh_from_db()
    assert _refs(site, _code("teacher", bad)) == ["pb-a"]
    assert _refs(site, _code("teacher", good)) == ["pb-a"]


def test_unpublished_object_is_candidate_too(site):
    """Неопубликованная своя страница и выключенный товар — те же строки кандидата."""
    _with_shared(site, "text")
    page = make("text")
    page.is_published = False
    page.save(update_fields=["is_published"])
    assert _refs(site, _code("text", page)) == _first_draft_refs(site, "text", page)
    _with_shared(site, "product")
    off = sup.product(is_active=False)
    assert _refs(site, _code("product", off)) == _first_draft_refs(site, "product", off)


def test_renamed_text_page_is_candidate(site):
    """Своя страница переименована (новый слаг — новый хост): экран — кандидат нового хоста."""
    _with_shared(site, "text")
    page = make("text")
    page.slug = f"{page.slug}-neu"
    page.title = "Neu"
    page.save(update_fields=["slug", "title"])
    refs = _refs(site, _code("text", page))
    assert refs == _first_draft_refs(site, "text", page)
    assert "pb-a" in refs


def test_missing_object_or_unknown_kind_gives_no_rows(site):
    """Объекта нет / хост не своей структуры — строк нет (прежний путь)."""
    assert aufbau_draft.own_saved({}, "teacher:" + "0" * 32)[0] is None
    assert aufbau_draft.own_saved({}, "seite:gibt-es-nicht")[0] is None
    assert aufbau_draft.own_saved({}, "nope:abc")[0] is None


def test_legacy_text_page_with_old_blocks_keeps_old_host(site):
    """H1 M6g2: «не тронута» со своими блоками на `seite:<slug>` — прежний путь (None)."""
    from apps.core.models import ContentPage

    page = make("text")
    ContentPage.objects.filter(pk=page.pk).update(structure={})
    page.refresh_from_db()
    sup.set_config(
        site,
        page_blocks={
            "textseite": [sup.text_block("pb-a", "Gemeinsam")],
            f"seite:{page.slug}": [sup.text_block("pb-old", "Alt")],
        },
    )
    assert aufbau_draft.own_saved(site.site_config, f"seite:{page.slug}")[0] is None
    refs = _refs(site, _code("text", page))
    assert "pb-old" in refs and "pb-a" not in refs


@pytest.mark.parametrize("state", ["inherit", "legacy"])
def test_combo_screen_is_candidate(site, state):
    """Kombi — вид своей структуры (решение владельца 2026-12-12, «По рекомендации»): в A
    экран — строки кандидата, как первый черновик (`_own_working`), без `shared:*`."""
    _with_shared(site, "combo")
    obj = make("combo")
    if state == "legacy":
        obj = sup.legacy(obj)
    assert os_.state_of(obj) != os_.STATE_OWN
    code = _code("combo", obj)
    refs = _refs(site, code)
    assert not [r for r in refs if str(r).startswith("shared:")], refs
    assert "pb-a" in refs, refs
    assert refs == _first_draft_refs(site, "combo", obj)


def test_combo_broken_candidate_falls_back_to_sections(site, monkeypatch):
    """Kombi с битым кандидатом — откат на прежний путь R8 (разделы `object_edit_rows` и общий
    блок пунктиром) работает: экран не падает."""
    _with_shared(site, "combo")
    bad = make("combo")
    _flaky_candidate(monkeypatch, bad)
    refs = _refs(site, _code("combo", bad))
    assert refs[-1] == "shared:pb-a" and "config" in refs, refs


def test_combo_screen_equals_rows_after_first_edit(site, can_edit):
    """Kombi: экран A == строки черновика после первой операции (18c-3 закрыт и у Kombi)."""
    from apps.core.tests.test_fb27_r2_draft import Browser

    _with_shared(site, "combo")
    obj = make("combo")
    code = _code("combo", obj)
    before = _refs(site, code)
    assert not [r for r in before if str(r).startswith("shared:")], before
    b = Browser(site)
    b.post(seite=code, op="toggle", ref="pb-a")
    pending = b.session[aufbau_draft.OWN_KEY]
    items = next(iter(pending.values()))["items"]
    assert [i.get("id") or i.get("key") for i in items] == before


def test_combo_screen_query_budget(site):
    """Kombi в A — без запроса на блок: десять общих блоков стоят как один."""
    obj = make("combo")
    code = _code("combo", obj)

    def count(n):
        sup.set_config(
            site, page_blocks={"combo_detail": [sup.text_block(f"pb-{i}", "x") for i in range(n)]}
        )
        _screen(site, code)
        with CaptureQueriesContext(connection) as ctx:
            _screen(site, code)
        return ctx

    small, big = count(1), count(10)
    assert len(big) == len(small), [q["sql"] for q in big.captured_queries]
    assert len(big) <= COMBO_BUDGET, [q["sql"] for q in big.captured_queries]


def test_type_groups_no_query_per_combo(site):
    """Kombi в A: список типов страниц с N и 2N наборами — прирост на набор не больше, чем
    до снятия исключения Kombi (c13c8ca)."""
    from apps.tenants import siteconfig

    _with_shared(site, "combo")

    def count():
        cfg = siteconfig.normalize(site.site_config)
        site_schema.type_groups(site, cfg)
        with CaptureQueriesContext(connection) as ctx:
            site_schema.type_groups(site, cfg)
        return len(ctx)

    for _ in range(3):
        make("combo")
    n = count()
    for _ in range(3):
        make("combo")
    n2 = count()
    assert n2 - n <= 3 * PER_COMBO_BEFORE, (n, n2)


# ───────── переводы ─────────


@pytest.mark.parametrize("lang", ["de", "en", "tr", "ru", "uk"])
def test_screen_rows_in_every_language(site, lang):
    """Пять языков кабинета: строки A — кандидат, подписи — как у тех же блоков своей копии."""
    _with_shared(site, "teacher")
    obj, own = make("teacher"), make("teacher")
    _seed_copy("teacher", own, [sup.text_block("pb-a", "Gemeinsam")])
    with translation.override(lang):
        rows = _screen(site, _code("teacher", obj))
        own_rows = _screen(site, _code("teacher", own))
    assert [b["ref"] for b in rows] == ["pb-a"]
    assert [b["label"] for b in rows] == [b["label"] for b in own_rows]


def test_first_copy_keeps_shared_overlay_by_id(site, can_edit):
    """Оверлей переводов общего блока (по позиции общего хоста) переходит в копию по id —
    строки A и копия первой правки говорят об одном блоке."""
    from apps.core.tests.test_fb27_r2_draft import Browser

    sup.set_config(
        site,
        page_blocks={"teacher_detail": [sup.text_block("pb-a", "Gemeinsam")]},
        i18n={"en": {"page_blocks": {"teacher_detail": [{"data": {"title": "Shared"}}]}}},
    )
    obj = make("teacher")
    code = _code("teacher", obj)
    b = Browser(site)
    b.post(seite=code, op="toggle", ref="pb-a")
    b.post(seite=code, op="save")
    obj.refresh_from_db()
    assert os_.state_of(obj) == os_.STATE_OWN
    assert obj.structure["i18n"]["en"]["pb-a"]["data"]["title"] == "Shared"


# ───────── бюджет запросов ─────────


def test_screen_rows_query_budget(site):
    """Строки экрана A — без запроса на блок: десять общих блоков стоят как один."""
    one = make("teacher")
    sup.set_config(site, page_blocks={"teacher_detail": [sup.text_block("pb-0", "x")]})
    with CaptureQueriesContext(connection) as small:
        _screen(site, _code("teacher", one))
    sup.set_config(
        site,
        page_blocks={"teacher_detail": [sup.text_block(f"pb-{i}", "x") for i in range(10)]},
    )
    with CaptureQueriesContext(connection) as big:
        _screen(site, _code("teacher", one))
    assert len(big) == len(small), [q["sql"] for q in big.captured_queries]
    assert len(big) <= 4, [q["sql"] for q in big.captured_queries]


@pytest.mark.parametrize("kind", ["product", "event"])
def test_legacy_screen_rows_query_budget(site, kind):
    """Ревью 23o3 LOW-5: «не тронута» товар/событие со своим блоком на старом хосте — строки
    экрана A без запроса на блок (десять общих и свой стоят как один и свой)."""
    obj = sup.legacy(MAKERS[kind]())
    shared = os_.shared_host(site.site_config or {}, kind)
    old = os_.legacy_host(os_.ref(kind, obj), obj)
    code = _code(kind, obj)

    def count(n):
        sup.set_config(
            site,
            page_blocks={
                shared: [sup.text_block(f"pb-{i}", "x") for i in range(n)],
                old: [sup.text_block("own-1", "Eigen")],
            },
        )
        _screen(site, code)
        with CaptureQueriesContext(connection) as ctx:
            rows = _screen(site, code)
        assert "own-1" in [b["ref"] for b in rows]
        return ctx

    small, big = count(1), count(10)
    assert len(big) == len(small), [q["sql"] for q in big.captured_queries]
    assert len(big) <= LEGACY_BUDGET, [q["sql"] for q in big.captured_queries]


def test_screen_view_renders_for_a(site, monkeypatch):
    """Экран A открывается: общий блок виден строкой, без пунктира-подписи."""
    _with_shared(site, "teacher")
    obj = make("teacher")
    sup.full_rights(monkeypatch)
    resp = _get(site, SimpleNamespace(is_authenticated=True), {"seite": _code("teacher", obj)})
    assert resp.status_code == 200
    assert "Gemeinsam" in resp.content.decode()


# ───────── ревью 23o3 ─────────


def test_category_screen_in_a_two_queries(site):
    """Ревью 23o3 HIGH (database): экран категории в A — объект `own_saved` идёт и в части
    каталога (`catalog_seen_parts(category=found)`), без второго чтения Category: 2 запроса."""
    _with_shared(site, "category")
    cat = sup.category()
    code = _code("category", cat)
    _screen(site, code)  # прогрев кэшей процесса
    with CaptureQueriesContext(connection) as ctx:
        _screen(site, code)
    assert len(ctx) == 2, [q["sql"] for q in ctx.captured_queries]


def test_type_groups_no_query_per_category(site):
    """Ревью 23o3 HIGH (database): список типов страниц с N и 2N категориями — экран A
    категории не добавляет запроса на категорию (давний N+1 `category_pages` — отдельно,
    roadmap): прирост на категорию не больше, чем до среза (eb54aa9)."""
    from apps.tenants import siteconfig

    _with_shared(site, "category")

    def count():
        cfg = siteconfig.normalize(site.site_config)
        site_schema.type_groups(site, cfg)
        with CaptureQueriesContext(connection) as ctx:
            site_schema.type_groups(site, cfg)
        return len(ctx)

    for _ in range(3):
        sup.category()
    n = count()
    for _ in range(3):
        sup.category()
    n2 = count()
    assert n2 - n <= 3 * PER_CATEGORY_BEFORE, (n, n2)


def test_colliding_own_id_is_stable_between_screen_and_draft(site, can_edit):
    """Ревью 23o3 MEDIUM (database): «не тронута» со своим блоком того же id, что общий (Л9),
    — новый id своего блока стабилен: строки экрана A == строки черновика после первой
    правки, и первая операция по этому ref проходит."""
    from apps.core.tests.test_fb27_r2_draft import Browser

    obj = sup.legacy(sup.product())
    shared = os_.shared_host(site.site_config or {}, "product")
    old = os_.legacy_host(os_.ref("product", obj), obj)
    sup.set_config(
        site,
        page_blocks={
            shared: [sup.text_block("pb-a", "Gemeinsam")],
            old: [sup.text_block("pb-a", "Eigen")],
        },
    )
    code = _code("product", obj)
    refs = _refs(site, code)
    assert refs == _refs(site, code)  # повторное чтение — те же id
    mine = [r for r in refs if str(r).startswith("own-")]
    assert len(mine) == 1 and "pb-a" in refs, refs
    b = Browser(site)
    b.post(seite=code, op="toggle", ref=mine[0])
    items = next(iter(b.session[aufbau_draft.OWN_KEY].values()))["items"]
    assert [i.get("id") or i.get("key") for i in items] == refs
    off = next(i for i in items if i.get("id") == mine[0])
    assert off.get("enabled") is False


def test_text_old_host_rule_is_one_helper_with_tenant(site, monkeypatch):
    """Ревью 23o3 LOW-4: правило «своя страница читает старый хост `seite:<slug>`» — один
    помощник `object_structure.text_reads_old_host` с явным `tenant`; его зовут и экран без
    черновика (`own_saved`), и общие строки R8 (`_with_shared_rows`)."""
    page = make("text")
    host = f"seite:{page.slug}"
    seen = []
    real = os_.text_reads_old_host

    def spy(config, host_, obj, tenant):
        seen.append((host_, tenant))
        return real(config, host_, obj, tenant)

    monkeypatch.setattr(os_, "text_reads_old_host", spy)
    aufbau_draft.own_saved(site.site_config, host, tenant=site)
    site_schema._with_shared_rows(site.site_config, host, [], obj=page, tenant=site)
    assert seen == [(host, site), (host, site)], seen


def test_new_page_with_stray_old_host_blocks_screen_matches_storefront(site):
    """Ревью 23o3 LOW-2: новая своя страница (`structure_born` — наследует) не читает старый
    хост `seite:<slug>`. Блоки там у новой страницы бывают только «осиротевшими» (удаление
    страницы их снимает — `move_page_blocks(slug, None)`; смена адреса переносит): их не
    рисует и витрина (`_text_blocks` — общий хост), так что экран A ничего не теряет против
    витрины — строки кандидата (общие «Textseite»)."""
    from django.contrib.auth.models import AnonymousUser
    from django.test import RequestFactory

    from apps.core import content_page_views, content_pages, detail_parts
    from apps.core.models import ContentPage

    page = ContentPage.objects.create(slug="neu-x", title="Neu", is_published=True)
    assert os_.state_of(page) == os_.STATE_INHERIT
    host = f"seite:{page.slug}"
    sup.set_config(
        site,
        page_blocks={
            "textseite": [sup.text_block("pb-a", "Gemeinsam")],
            host: [sup.text_block("pb-old", "Alt")],
        },
    )
    req = RequestFactory().get(f"/{page.slug}/")
    req.tenant, req.user, req.session = site, AnonymousUser(), {}
    own_page = detail_parts.object_page(req, site.site_config, "text", page)
    shown = content_page_views._text_blocks(req, site.site_config, page, own_page)
    assert shown["pb_shared"] is True and shown["pb_host"] != host
    refs = _refs(site, _code("text", page))
    assert "pb-a" in refs and "pb-old" not in refs, refs
    assert refs == _first_draft_refs(site, "text", page)
    # удаление страницы снимает её старый хост — новая с тем же слагом начинает чисто
    assert content_pages.move_page_blocks(page.slug, None)
    assert host not in (site.site_config.get("page_blocks") or {})


@pytest.mark.xfail(strict=True, reason="ревью 23o3 круг 2 LOW: одинаковый own-id у двух своих")
def test_two_colliding_own_blocks_get_distinct_stable_ids(site):
    """Ревью 23o3 круг 2 LOW: два своих блока с одним id, совпадающим с общим (Л9), получают
    разные own-id (раньше uuid4 — разные, но нестабильные), и они стабильны между чтениями —
    экран A и черновик первой правки видят одни и те же id."""
    obj = sup.legacy(sup.product())
    shared = os_.shared_host(site.site_config or {}, "product")
    old = os_.legacy_host(os_.ref("product", obj), obj)
    sup.set_config(
        site,
        page_blocks={
            shared: [sup.text_block("pb-a", "Gemeinsam")],
            old: [sup.text_block("pb-a", "Eigen 1"), sup.text_block("pb-a", "Eigen 2")],
        },
    )
    code = _code("product", obj)
    refs = _refs(site, code)
    assert refs == _refs(site, code)  # повторное чтение — те же id
    mine = [r for r in refs if str(r).startswith("own-")]
    assert len(mine) == 2 and len(set(mine)) == 2, refs
    assert "pb-a" in refs
