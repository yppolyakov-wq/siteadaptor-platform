"""FB-33 M6c2b: черновик своей копии на экране «Seitenaufbau» — A2, части «не структуры»,
запись по ключам, сброс, отпечатки, потолки.

План `docs/fb33-m6-plan-2026-11-27.md` §7.2 (A2), §7.2a (части, решение 28), §7.3 (сброс),
§7.4 (черновик и конфликты), §4.4 (потолки), §15 замки 62–67, 70–79, 118–120, 123. Объекты
рождаются новым кодом (`{"v": 1}`); «не тронуто» — явно `legacy(obj)`.
"""

from __future__ import annotations

import copy
import json
import uuid
from types import SimpleNamespace

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory
from django.utils import translation

from apps.core import aufbau_draft, site_schema
from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    category,
    full_rights,
    legacy,
    make_tenant,
    product,
    set_config,
    stored,
    text_block,
)
from apps.tenants import siteconfig
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db

OWN = "aufbau_own"
OLD = "aufbau_draft"
A2 = "Diese Seite hat jetzt eine eigene Struktur. Mit „Speichern“ wird es wirksam."
SKIPPED = (
    "Diese Seite wurde nicht automatisch übernommen. Bitte prüfen Sie die Vorschau, "
    "bevor Sie speichern."
)
TYPE = "Räumung"


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def _german():
    with translation.override("de"):
        yield


@pytest.fixture
def site():
    before = getattr(connection, "tenant", None)
    tenant = make_tenant("online_shop")
    Tenant.objects.filter(pk=tenant.pk).update(disabled_modules=[])
    tenant.disabled_modules = []
    yield tenant
    connection.tenant = before


class Owner:
    """Владелец в одной вкладке: сессия живёт между запросами."""

    def __init__(self, tenant, user=None):
        self.tenant = tenant
        self.user = user
        self.session = None

    def req(self, post=None):
        factory = RequestFactory()
        if post is None:
            request = factory.get("/dashboard/site/aufbau/")
        else:
            request = factory.post("/dashboard/site/aufbau/", post)
        SessionMiddleware(lambda r: None).process_request(request)
        if self.session is not None:
            request.session = self.session
        self.session = request.session
        MessageMiddleware(lambda r: None).process_request(request)
        request.user = self.user
        self.tenant.refresh_from_db()
        connection.tenant = self.tenant
        request.tenant = self.tenant
        return request

    def op(self, code, op_name, ref="", post=None, **kw):
        notes: list = []
        aufbau_draft.op(
            self.req(post if post is not None else {}),
            self.tenant,
            code,
            op_name,
            ref=ref,
            notes=notes,
            **kw,
        )
        return [str(n) for n in notes]

    def commit(self, code, force=False):
        notes: list = []
        ok = aufbau_draft.commit(self.req({}), self.tenant, code, force=force, notes=notes)
        return ok, [str(n) for n in notes]

    def own(self, code):
        return ((self.session or {}).get(OWN) or {}).get(code)


def _code(kind, obj):
    return os_.code_of(os_.ref(kind, obj), obj)


def _promo_types(monkeypatch):
    """Право на типы акций сверх подменённых прав: охват «Den ganzen Typ» со страницы
    объекта пишет `promo_groups` только с ним (решение владельца 2026-11-30, проверка строгая
    — `aufbau_draft.promo_types_allowed`); хромовый `scope_allowed` — для показа."""
    from apps.core import list_panel, view_perms

    prior = view_perms.allowed
    monkeypatch.setattr(
        view_perms,
        "allowed",
        lambda user, name, method: (
            name == "promotions:promo-type-save" or prior(user, name, method)
        ),
    )
    monkeypatch.setattr(list_panel, "scope_allowed", lambda request: True)


def _shared(site, *rows, **extra):
    rows = rows or (text_block("pb-a", "Gemeinsam"), text_block("pb-b", "Zweiter"))
    set_config(site, page_blocks={"product_detail": list(rows)}, **extra)


def _raw_config(site):
    return Tenant.objects.filter(pk=site.pk).values_list("site_config", flat=True).get()


def _titles(value) -> list:
    return [r["data"].get("title") for r in (value or {}).get("rows") or [] if r.get("id")]


def _fresh(obj):
    return type(obj)._base_manager.get(pk=obj.pk)


# 62 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_first_edit_copies_a2(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    notes = o.op(code, "update", ref="pb-a", fields={"title": "Nur hier"})
    draft = o.own(code)
    assert draft and draft["copy"] and draft["reset"] is False
    assert draft["base"] == os_.fingerprint(stored(obj))
    assert draft["shared_base"] == os_.shared_fingerprint(_raw_config(site), "product")
    assert "Nur hier" in _titles(draft["copy"])
    assert A2 in notes
    assert stored(obj) == {"v": 1}, "до «Speichern» сайт не меняется"
    ok, _n = o.commit(code)
    assert ok
    value = stored(obj)
    assert value["v"] == 1 and _titles(value) == ["Nur hier", "Zweiter"]
    shared = siteconfig.normalize(_raw_config(site))["page_blocks"]["product_detail"]
    assert [b["data"]["title"] for b in shared] == ["Gemeinsam", "Zweiter"]


def test_m6_discard_returns_inherit(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-b")
    assert o.own(code)["copy"] is not None
    aufbau_draft.discard(o.req({}), code)
    assert o.own(code) is None and aufbau_draft.get(o.req(), code) is None
    assert stored(obj) == {"v": 1}
    assert os_.state_of(_fresh(obj)) == os_.STATE_INHERIT


def test_m6_a_row_window_edit_copies_not_shared(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    token = aufbau_draft.new_token()
    o.op(code, "update", ref="pb-b", fields={"title": "Hier anders"}, token=token)
    assert o.own(code)["copy"] is not None
    assert o.commit(code)[0]
    raw = _raw_config(site)
    shared = siteconfig.normalize(raw)["page_blocks"]["product_detail"]
    assert [b["data"]["title"] for b in shared] == ["Gemeinsam", "Zweiter"]
    assert os_.legacy_host(os_.ref("product", obj), obj) not in (raw.get("page_blocks") or {})
    assert _titles(stored(obj)) == ["Gemeinsam", "Hier anders"]


# 63 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_no_a2_notice_on_refused_edit(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    with pytest.raises(site_schema.SchemaError):
        o.op(code, "update", ref="pb-gibt-es-nicht", fields={"title": "X"})
    assert o.own(code) is None
    # потолок черновика — тоже отказ: ни черновика, ни копии, ни текста A2
    monkeypatch.setattr(os_, "DRAFT_MAX_BYTES", 10)
    notes: list = []
    with pytest.raises(site_schema.SchemaError):
        aufbau_draft.op(
            o.req({}), site, code, "update", ref="pb-a", fields={"title": "Y"}, notes=notes
        )
    assert o.own(code) is None
    assert A2 not in [str(n) for n in notes]


# 64 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_new_drafts_use_new_session_key(site, monkeypatch):
    from apps.core import detail_parts

    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-a")
    assert detail_parts.OWN_DRAFT_KEY == OWN
    assert o.own(code)["sv"] == 1
    assert code not in (o.session.get(OLD) or {})
    # общая страница типа — прежний ключ
    o.op("product", "toggle", ref="pb-a")
    assert "product" in (o.session.get(OLD) or {})
    assert "product" not in (o.session.get(OWN) or {})


def test_m6_old_form_draft_dropped_with_conflict(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    host = os_.legacy_host(os_.ref("product", obj), obj)
    o = Owner(site, user)
    request = o.req({})
    request.session[OLD] = {
        code: {"items": [text_block("pb-x", "Alt")], "base": "0" * 16, "home": False, "host": host}
    }
    assert aufbau_draft.get(o.req(), code) is None, "черновик старой формы не применяется"
    with pytest.raises(aufbau_draft.DraftConflict):
        o.commit(code)
    assert code not in (o.session.get(OLD) or {})
    assert stored(obj) == {"v": 1}
    assert host not in (_raw_config(site).get("page_blocks") or {})


# 65 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_write_ref_from_code_not_draft(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    first, other = product(), product()
    code = _code("product", first)
    o = Owner(site, user)
    o.op(code, "update", ref="pb-a", fields={"title": "Nur hier"})
    request = o.req({})
    forged = request.session[OWN][code]
    forged["host"] = os_.legacy_host(os_.ref("product", other), other)
    forged["code"] = _code("product", other)
    forged["ref"] = ["product", other.pk.hex]
    request.session.modified = True
    assert o.commit(code)[0]
    assert "Nur hier" in _titles(stored(first))
    assert stored(other) == {"v": 1}


# 66 ───────────────────────────────────────────────────────────────────────────────────────


def _faq_row():
    return {"key": "faq_ref", "id": "pb-faq", "enabled": True, "data": {}}


def _list_row():
    data = {"source": "promotions", "type": TYPE, "out": "slider"}
    return {"key": "list", "id": "pb-l", "enabled": True, "data": data}


def _faq_post(site, **extra):
    from apps.core import faq_content

    items, src = faq_content.state(siteconfig.normalize(_raw_config(site)), {})
    return {"faq_present": "1", "faq_rev": faq_content.revision(items, src), **extra}


def _changed_keys(before: dict, after: dict) -> set:
    out = set()
    for key in set(before) | set(after):
        if key == "i18n":
            for lang in set(before.get("i18n") or {}) | set(after.get("i18n") or {}):
                b = (before.get("i18n") or {}).get(lang) or {}
                a = (after.get("i18n") or {}).get(lang) or {}
                out |= {f"i18n.{lang}.{k}" for k in set(a) | set(b) if a.get(k) != b.get(k)}
        elif before.get(key) != after.get(key):
            out.add(key)
    return out


NAMED = {
    "faq": {"faq", "i18n.en.faq"},
    "faq_title": {"section_titles", "i18n.en.section_titles"},
    "scope": {"promo_groups"},
}


@pytest.mark.parametrize(
    "part",
    [
        "faq",
        "faq_title",
        "scope",
        pytest.param(
            "seo",
            marks=pytest.mark.xfail(
                strict=True, reason="M6e2: SEO `seite:` — часть «не структура»"
            ),
        ),
    ],
)
def test_m6_object_commit_writes_only_named_config_keys(site, monkeypatch, part):
    if part == "seo":
        return _seo_commit_case(site, monkeypatch)
    user = full_rights(monkeypatch)
    _promo_types(monkeypatch)
    _shared(
        site,
        text_block("pb-a", "Gemeinsam"),
        _faq_row(),
        _list_row(),
        faq=[{"q": "Alt?", "a": "Ja."}],
        section_titles={"reviews": "Stimmen"},
        promo_groups={"Sommer": {"layout": "grid"}},
    )
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    # одна структура — конфиг сайта не меняется ни в одном байте
    before = copy.deepcopy(_raw_config(site))
    o.op(code, "toggle", ref="pb-a")
    assert o.commit(code)[0]
    assert _raw_config(site) == before
    assert os_.state_of(_fresh(obj)) == os_.STATE_OWN
    # часть — только её названные ключи
    before = copy.deepcopy(_raw_config(site))
    if part == "faq":
        o.op(code, "update", ref="pb-faq", post=_faq_post(site, faq_0_q="Neu?"))
    elif part == "faq_title":
        o.op(code, "update", ref="pb-faq", post=_faq_post(site, faq_title="Fragen hier"))
    else:
        o.op(code, "update", ref="pb-l", fields={"scope": "type"})
    assert o.own(code), "правка части держит черновик"
    o.op(code, "toggle", ref="pb-a")  # и структура в том же черновике
    assert o.commit(code)[0]
    changed = _changed_keys(before, _raw_config(site))
    assert changed, "часть записана"
    assert changed <= NAMED[part], changed


def _seo_commit_case(site, monkeypatch):
    """Стопка 19 M6e2 (К13): SEO своей страницы `seite:<slug>` — часть «не структура»;
    «Speichern» пишет только `seo.pages.<хост>` (и снятые переводы этого хоста), писатель —
    `content_pages.put_page_seo` через `page_window.commit`. Набор `NOT_YET_EDITABLE` — пустой
    (его снимает координатор после свода волны)."""
    from apps.core.models import ContentPage

    monkeypatch.setattr(aufbau_draft, "NOT_YET_EDITABLE", frozenset())
    user = full_rights(monkeypatch)
    page = ContentPage.objects.create(slug="ueber-mich", title="Über mich")
    host = "seite:ueber-mich"
    other = {"title": "Andere Seite"}
    set_config(
        site,
        page_blocks={"textseite": [text_block("pb-a", "Gemeinsam"), text_block("pb-b", "Zwei")]},
        seo={"pages": {host: {"title": "Alt", "noindex": True}, "seite:andere": other}},
        i18n={"en": {"seo": {"pages": {host: {"title": "Old"}}}}},
    )
    code = _code("text", page)
    assert code == f"text@{host}"
    o = Owner(site, user)
    before = copy.deepcopy(_raw_config(site))
    o.op(code, "toggle", ref="pb-a")
    assert o.commit(code)[0]
    assert _raw_config(site) == before, "одна структура — конфиг сайта не меняется"
    assert os_.state_of(_fresh(page)) == os_.STATE_OWN
    before = copy.deepcopy(_raw_config(site))
    o.op(code, "update", ref=site_schema.PAGE_REF, fields={"seo_title": "Neu"})
    assert o.own(code), "правка SEO держит черновик"
    o.op(code, "toggle", ref="pb-b")
    assert o.commit(code)[0]
    after = _raw_config(site)
    changed = _changed_keys(before, after)
    assert changed and changed <= {"seo", "i18n.en.seo"}, changed
    assert after["seo"]["pages"][host] == {"title": "Neu", "noindex": True}
    assert after["seo"]["pages"]["seite:andere"] == other
    assert host not in ((after.get("i18n") or {}).get("en", {}).get("seo") or {}).get("pages", {})


# 67 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_editor_survives_full_host_caps(site, monkeypatch):
    user = full_rights(monkeypatch)
    blocks = {"product_detail": [text_block("pb-a", "Gemeinsam")]}
    for i in range(120):
        blocks[f"product:{uuid.uuid4().hex}"] = [text_block(f"pbo{i}", f"O{i}")]
        blocks[siteconfig.category_host(f"kat-{i}")] = [text_block(f"pbc{i}", f"C{i}")]
    for i in range(40):
        blocks[siteconfig.promo_group_host(f"Gruppe {i}")] = [text_block(f"pbg{i}", f"G{i}")]
    set_config(site, page_blocks=blocks)
    hosts_before = set(_raw_config(site)["page_blocks"])
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "add", block_type="text")
    o.op(code, "update", ref="pb-a", fields={"title": "Nur hier"})
    assert o.commit(code)[0]
    value = stored(obj)
    assert os_.state_of(_fresh(obj)) == os_.STATE_OWN
    assert "Nur hier" in _titles(value) and len([r for r in value["rows"] if r.get("id")]) == 2
    assert set(_raw_config(site)["page_blocks"]) == hosts_before


# 70 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_orphan_group_page_resolvable_and_resettable(site, monkeypatch):
    from apps.promotions.models import PromoGroupPage

    user = full_rights(monkeypatch)
    set_config(site, page_blocks={"promo_group": [text_block("pb-g", "Gruppe")]})
    r = os_.Ref("promo_group", "Verwaist")
    body = os_.candidate(_raw_config(site), r, None)
    body["rows"] = [*body["rows"], text_block("pb-own", "Eigen")]
    row = PromoGroupPage.objects.create(
        key="Verwaist",
        host=siteconfig.promo_group_host("Verwaist"),
        structure={"v": 1, **body},
    )
    code = os_.code_of(r, row)
    assert os_.ref_for_code(code) == r
    site_schema.resolve(site, code)  # страница есть, хотя акций группы нет (решение 27)
    o = Owner(site, user)
    o.op(code, "reset")
    assert o.own(code)["reset"] is True
    assert o.commit(code)[0]
    row.refresh_from_db()
    assert row.structure == {"v": 1}
    assert PromoGroupPage.objects.filter(key="Verwaist").exists()


# 71 ───────────────────────────────────────────────────────────────────────────────────────


def _reset_legacy_category(site, user):
    host = siteconfig.category_host("alt")
    set_config(
        site,
        page_blocks={
            "catalog": [text_block("pb-c", "Katalog")],
            host: [{"key": siteconfig.MAIN_LIST_KEY}, text_block("pb-old", "Alter Block")],
        },
    )
    cat = legacy(category(slug="alt", page_style="tabs"))
    assert os_.has_legacy_data(_raw_config(site), os_.ref("category", cat), cat)
    code = _code("category", cat)
    o = Owner(site, user)
    o.op(code, "reset")
    assert o.commit(code)[0]
    assert stored(cat) == {"v": 1}
    return cat, host


def _path_migrate(site, cat, host, settings):
    assert os_.mark_inherit_batch("category", [cat.pk], config_hash="h") == []


def _path_page_axes(site, cat, host, settings):
    from apps.core import page_axes_objects as pao

    out, _result = pao.migrate_categories(_raw_config(site), pao.build_index())
    set_config(site, **out)  # шаг пишет старое хранилище — читатель его у `{"v": 1}` не видит


def _path_pin(site, cat, host, settings):
    from apps.core import page_settings

    settings.PAGE_LEGACY_READ = True
    out = page_settings.apply_override(_raw_config(site), "category_page_style", "magazin")
    set_config(site, **out)


def _builder(site, data):
    from types import SimpleNamespace

    from apps.core import views

    request = RequestFactory().post("/dashboard/site/home/", data)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=True)
    site.refresh_from_db()
    request.tenant = site
    views.home_builder_view(request)


def _path_restore(site, cat, host, settings):
    old = {"page_blocks": {host: [text_block("pb-old", "Alter Block")]}}
    raw = _raw_config(site)
    set_config(site, **raw, history=[{"ts": "2026-11-01T10:00:00+00:00", "config": old}])
    _builder(site, {"action": "restore_version:0"})


def _path_studio_save(site, cat, host, settings):
    _builder(site, {"pb_present": "1"})


RESET_PATHS = {
    "migrate": _path_migrate,
    "materialize_page_axes": _path_page_axes,
    "pin_own_categories": _path_pin,
    "restore_version": _path_restore,
    "studio_save": _path_studio_save,
}


@pytest.mark.parametrize("path", sorted(RESET_PATHS))
def test_m6_reset_never_resurrects_legacy(site, monkeypatch, settings, path):
    user = full_rights(monkeypatch)
    cat, host = _reset_legacy_category(site, user)
    RESET_PATHS[path](site, cat, host, settings)
    fresh = _fresh(cat)
    assert fresh.structure == {"v": 1}
    shown = os_.page(_raw_config(site), "category", fresh)
    assert shown.state == os_.STATE_INHERIT
    assert not any(r.get("id") == "pb-old" for r in shown.rows)


def test_m6_stale_reset_does_not_wipe_newer_copy(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    first, second = Owner(site, user), Owner(site, user)
    first.op(code, "reset")
    second.op(code, "update", ref="pb-a", fields={"title": "Neuer"})
    assert second.commit(code)[0]
    newer = stored(obj)
    with pytest.raises(aufbau_draft.DraftConflict):
        first.commit(code)
    assert stored(obj) == newer


def test_m6_reset_keeps_banner_places_faq_card_style(site, monkeypatch):
    from apps.core import object_faq
    from apps.core.models import Banner

    user = full_rights(monkeypatch)
    _shared(site)
    obj = product(card_style="kompakt")
    object_faq.put(obj, "product", [{"q": "Eigene?", "a": "Ja."}])
    type(obj)._base_manager.filter(pk=obj.pk).update(**_faq_fields(obj))
    host = os_.legacy_host(os_.ref("product", obj), obj)
    banner = Banner.objects.create(title="B", show_on=["category:obst"])
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-b")
    assert o.commit(code)[0]
    assert os_.state_of(_fresh(obj)) == os_.STATE_OWN
    faq_before = object_faq.items(_fresh(obj), "product")
    o.op(code, "reset")
    assert o.commit(code)[0]
    fresh = _fresh(obj)
    assert fresh.structure == {"v": 1}
    assert fresh.card_style == "kompakt"
    assert object_faq.items(fresh, "product") == faq_before == [{"q": "Eigene?", "a": "Ja."}]
    banner.refresh_from_db()
    assert banner.show_on == ["category:obst"]
    assert host not in (_raw_config(site).get("page_blocks") or {})


def _faq_fields(obj) -> dict:
    """Поля модели, которые `object_faq.put` правит на экземпляре (без `save`)."""
    names = ("details", "details_i18n", "faq", "faq_i18n")
    return {n: getattr(obj, n) for n in names if hasattr(obj, n)}


# 72 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_reset_unknown_code_404_no_draft_created(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    o = Owner(site, user)
    code = f"product@product:{uuid.uuid4().hex}"
    with pytest.raises(site_schema.SchemaError):
        o.op(code, "reset")
    assert o.own(code) is None
    assert code not in (o.session.get(OLD) or {})


def test_m6_reset_get_changes_nothing_post_needs_csrf(site, monkeypatch):
    from django.middleware.csrf import CsrfViewMiddleware

    from apps.core.site_schema_views import site_schema_view

    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-a")
    assert o.commit(code)[0]
    own = stored(obj)
    request = RequestFactory().get("/dashboard/site/aufbau/", {"seite": code, "op": "reset"})
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=True)  # права — подменённый `allowed`
    request.tenant = site
    connection.tenant = site
    assert site_schema_view(request).status_code == 200, "GET только показывает экран"
    assert stored(obj) == own
    assert not (request.session.get(OWN) or {}).get(code)
    post = RequestFactory().post("/dashboard/site/aufbau/", {"seite": code, "op": "reset"})
    post.user = user
    post.tenant = site
    refused = CsrfViewMiddleware(lambda r: None).process_view(post, site_schema_view, (), {})
    assert refused is not None and refused.status_code == 403
    assert stored(obj) == own


# 73 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_draft_size_capped(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-a")
    kept = copy.deepcopy(o.own(code))
    size = len(json.dumps(kept, ensure_ascii=False).encode())
    monkeypatch.setattr(os_, "DRAFT_MAX_BYTES", size + 200)
    with pytest.raises(site_schema.SchemaError) as err:
        o.op(code, "update", ref="pb-b", fields={"title": "x" * 600})
    assert err.value.args[0] == "too_big"
    assert o.own(code) == kept, "отказ черновик не меняет"


# 76 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_type_preview_uses_inheriting_sample(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    items = sorted([product(), product()], key=lambda p: p.pk)
    own, inheriting = items
    o = Owner(site, user)
    o.op(_code("product", own), "toggle", ref="pb-a")
    assert o.commit(_code("product", own))[0]
    assert os_.state_of(_fresh(own)) == os_.STATE_OWN
    pt = site_schema._page_type("product")
    assert site_schema._preview_url(pt) == inheriting.get_absolute_url()


# 77 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_a2_on_skipped_object_warns(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    skipped, plain = legacy(product()), legacy(product())
    cache.set(
        f"m6:skipped:{site.schema_name}",
        {f"product:{skipped.pk}": ["hash", skipped.updated_at.isoformat()]},
        60,
    )
    try:
        o = Owner(site, user)
        for obj in (skipped, plain):
            notes = o.op(_code("product", obj), "toggle", ref="pb-a")
            assert A2 in notes and SKIPPED not in notes, "в живой области — только A2"
        config = siteconfig.normalize(_raw_config(site))
        assert aufbau_draft.info(o.req(), config, _code("product", skipped))["skipped"]
        assert not aufbau_draft.info(o.req(), config, _code("product", plain))["skipped"]
        assert str(aufbau_draft.skipped_note()) == SKIPPED
    finally:
        cache.delete(f"m6:skipped:{site.schema_name}")


# 78 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_draft_opened_before_transfer_conflicts(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = legacy(product())
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-a")
    assert o.own(code)["base"] == os_.fingerprint({})
    assert os_.mark_inherit_batch("product", [obj.pk], config_hash="h") == [obj.pk]
    marked = stored(obj)
    with pytest.raises(aufbau_draft.DraftConflict):
        o.commit(code)
    assert stored(obj) == marked


# 79 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_category_adopt_reset_go_through_writer(site, monkeypatch):
    user = full_rights(monkeypatch)
    set_config(site, page_blocks={"catalog": [text_block("pb-c", "Katalog")]})
    cat = category(slug="obst")
    code = _code("category", cat)
    host = siteconfig.category_host("obst")
    o = Owner(site, user)
    notes = o.op(code, "adopt")
    assert o.own(code)["copy"] is not None and A2 in notes
    o.op(code, "update", ref="pb-c", fields={"title": "Nur Obst"})
    assert o.commit(code)[0]
    assert os_.state_of(_fresh(cat)) == os_.STATE_OWN
    assert "Nur Obst" in _titles(stored(cat))
    assert host not in (_raw_config(site).get("page_blocks") or {})
    shared = siteconfig.normalize(_raw_config(site))["page_blocks"]["catalog"]
    assert [b["data"]["title"] for b in shared if b.get("id")] == ["Katalog"]
    o.op(code, "reset")
    assert o.commit(code)[0]
    assert stored(cat) == {"v": 1}
    assert host not in (_raw_config(site).get("page_blocks") or {})


# 118 ──────────────────────────────────────────────────────────────────────────────────────


def _side_edit(o, site, code, obj, part, monkeypatch):
    from apps.core import window_banner
    from apps.core.models import Banner

    if part == "faq":
        o._notes = o.op(code, "update", ref="pb-faq", post=_faq_post(site, faq_0_q="Neu?"))
    elif part == "faq_title":
        o._notes = o.op(code, "update", ref="pb-faq", post=_faq_post(site, faq_title="Hier"))
    elif part == "ofaq":
        post = {
            "faq_present": "1",
            "faq_rev": __import__("apps.core.faq_content", fromlist=["x"]).revision([], []),
            "faq_new_q": "Eigene?",
            "faq_new_a": "Ja.",
            "faq_add": "1",
        }
        o._notes = o.op(code, "update", ref="pb-ofaq", post=post)
    elif part == "show_on":
        monkeypatch.setattr(window_banner, "_rights", lambda request, pk: None)
        banner = Banner.objects.get(title="B")
        o._notes = o.op(code, "places", ref="pb-ban", post={"value": "del:category:obst"})
        assert banner.pk
    else:
        _promo_types(monkeypatch)
        o._notes = o.op(code, "update", ref="pb-l", fields={"scope": "type"})


@pytest.mark.parametrize("part", ["ofaq", "show_on", "faq", "faq_title", "scope"])
def test_m6_side_part_edit_does_not_copy(site, monkeypatch, part):
    from apps.core.models import Banner

    user = full_rights(monkeypatch)
    banner = Banner.objects.create(title="B", show_on=["category:obst", "category:brot"])
    ofaq = {"key": "faq_ref", "id": "pb-ofaq", "enabled": True, "data": {"source": "object"}}
    ban = {"key": "banner", "id": "pb-ban", "enabled": True, "data": {"pick": [str(banner.pk)]}}
    _shared(
        site,
        text_block("pb-a", "Gemeinsam"),
        _faq_row(),
        ofaq,
        ban,
        _list_row(),
        faq=[{"q": "Alt?", "a": "Ja."}],
    )
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    _side_edit(o, site, code, obj, part, monkeypatch)
    draft = o.own(code)
    assert draft is not None, "правка части держит черновик"
    assert draft["copy"] is None and draft["reset"] is False
    assert A2 not in o._notes
    assert o.commit(code)[0]
    assert stored(obj) == {"v": 1}, "«Speichern» части писателя структуры не зовёт"


# 119 ──────────────────────────────────────────────────────────────────────────────────────

#: §7.2a: часть → (объект, категория, группа акций)
CLASSIFIED = {
    "ofaq": (True, False, False),
    "faq": (True, True, True),
    "faq_title": (True, True, True),
    "show_on": (True, True, False),
    "btr": (True, True, True),
    "scope": (True, True, True),
    "form": (False, False, False),
    "htx": (False, False, False),
    "seo": (False, False, False),  # стопка 19 M6e2: только своя страница `seite:`
}
PAGE_KINDS = ("product", "category", "promo_group")


@pytest.mark.xfail(strict=True, reason="M6e2: строка SEO `seite:` в `OWN_SIDE_PARTS`")
def test_m6_side_parts_table_is_complete():
    """Каждая часть черновика вне сохранённого состояния своей страницы (`SIDE_PARTS` и
    `OWN_ONLY_PARTS`, стопка 19 M6e2: SEO `seite:`) классифицирована в `OWN_SIDE_PARTS`."""
    parts = {part for part, _keys in aufbau_draft.SIDE_PARTS}
    parts |= {part for part, _keys in aufbau_draft.OWN_ONLY_PARTS}
    assert set(CLASSIFIED) == parts == set(aufbau_draft.OWN_SIDE_PARTS)
    # SEO — только у своей страницы `seite:` (вид `text`)
    assert aufbau_draft.side_part_allowed("seo", "text")
    assert not any(aufbau_draft.side_part_allowed("seo", k) for k in os_.KINDS if k != "text")


@pytest.mark.parametrize("part", sorted(CLASSIFIED))
@pytest.mark.parametrize("kind", PAGE_KINDS)
def test_m6_side_parts_on_object_page_classified(part, kind):
    expected = CLASSIFIED[part][PAGE_KINDS.index(kind)]
    assert aufbau_draft.side_part_allowed(part, kind) is expected


def test_m6_refused_part_denied_at_entry(site, monkeypatch):
    """Часть, которой у страницы нет (§7.2a №3), отказана на входе операции."""
    user = full_rights(monkeypatch)
    set_config(site, page_blocks={"catalog": [_faq_row()]}, faq=[{"q": "Alt?", "a": "Ja."}])
    cat = category(slug="obst")
    code = _code("category", cat)
    o = Owner(site, user)
    with pytest.raises(site_schema.SchemaError):
        o.op(code, "update", ref="pb-faq", post={"faq_present": "1", "faq_source": "object"})
    assert o.own(code) is None


def test_m6_object_commit_never_says_saved_when_part_dropped(site, monkeypatch):
    from apps.core import faq_content

    user = full_rights(monkeypatch)
    _shared(site, text_block("pb-a", "Gemeinsam"), _faq_row(), faq=[{"q": "Alt?", "a": "Ja."}])
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "update", ref="pb-faq", post=_faq_post(site, faq_0_q="Neu?"))
    o.op(code, "delete", ref="pb-faq")
    ok, notes = o.commit(code)
    assert ok
    assert str(faq_content.dropped_note()) in notes
    assert siteconfig.normalize(_raw_config(site))["faq"][0]["q"] == "Alt?"


# 120 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_op_refuses_block_loss_not_canonicalization(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-a")
    real = site_schema.mutate

    def anchors(items, *a, **kw):
        out = real(items, *a, **kw)
        # лишний якорь раздела: `normalize` его сожмёт — блоки целы, это не потеря
        items.append({"key": "reviews"})
        items.append({"key": "reviews"})
        return out

    monkeypatch.setattr(site_schema, "mutate", anchors)
    o.op(code, "update", ref="pb-a", fields={"title": "Anders"})
    assert _titles(o.own(code)["copy"]) == ["Anders", "Zweiter"]
    kept = copy.deepcopy(o.own(code))

    def loses(items, *a, **kw):
        out = real(items, *a, **kw)
        items[:] = [it for it in items if it.get("id") != "pb-b"]
        return out

    monkeypatch.setattr(site_schema, "mutate", loses)
    with pytest.raises(site_schema.SchemaError):
        o.op(code, "toggle", ref="pb-a")
    assert o.own(code) == kept


# 123 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_draft_total_size_capped(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    first, second = product(), product()
    o = Owner(site, user)
    o.op(_code("product", first), "toggle", ref="pb-a")
    total = len(json.dumps(o.session[OWN], ensure_ascii=False).encode())
    monkeypatch.setattr(os_, "DRAFTS_TOTAL_MAX_BYTES", total + 100)
    with pytest.raises(site_schema.SchemaError) as err:
        o.op(_code("product", second), "toggle", ref="pb-a")
    assert err.value.args[0] == "too_big"
    assert o.own(_code("product", second)) is None
    assert o.own(_code("product", first)) is not None


def test_m6_prune_covers_own_key(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-a")
    o.op("product", "toggle", ref="pb-a")
    assert set(aufbau_draft.dirty_codes(o.req())) == {code, "product"}
    aufbau_draft.prune(o.req(), ["product"])
    assert o.own(code) is None
    assert aufbau_draft.dirty_codes(o.req()) == ["product"]


# 74 (И3: переводы) ────────────────────────────────────────────────────────────────────────


def _tr(o, code, ref, title, en):
    post = {"panel_present": "1", "f_title": title, "f_tr_title_en": en}
    return o.op(code, "update", ref=ref, post=post, fields={"title": title, "tr_title_en": en})


def _i18n_hosts(site, lang="en") -> dict:
    return ((_raw_config(site).get("i18n") or {}).get(lang) or {}).get("page_blocks") or {}


def test_m6_btr_on_object_writes_into_copy(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    _tr(o, code, "pb-a", "Gemeinsam", "Shared EN")
    assert o.commit(code)[0]
    assert stored(obj)["i18n"]["en"]["pb-a"]["data"]["title"] == "Shared EN"
    host = os_.legacy_host(os_.ref("product", obj), obj)
    assert host not in _i18n_hosts(site) and "product_detail" not in _i18n_hosts(site)


def test_m6_edit_source_drops_copy_translation(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    _tr(o, code, "pb-a", "Gemeinsam", "Shared EN")
    assert o.commit(code)[0]
    assert "pb-a" in (stored(obj).get("i18n") or {}).get("en", {})
    o.op(code, "update", ref="pb-a", fields={"title": "Ganz neu"})
    assert o.commit(code)[0]
    assert "pb-a" not in (stored(obj).get("i18n") or {}).get("en", {})


def test_m6_save_on_translation_language_keeps_german_base(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    shared_before = copy.deepcopy(_raw_config(site)["page_blocks"]["product_detail"])
    with translation.override("en"):
        # ревью L-1: немецкое поле изменено в окне на языке перевода — оно немецкое и пишется
        # в немецкую базу копии; перевод — только в `i18n.en`; общая страница не тронута
        _tr(o, code, "pb-a", "Gemeinsam neu", "Shared EN")
        assert o.commit(code)[0]
    value = stored(obj)
    assert _titles(value)[0] == "Gemeinsam neu"
    assert value["i18n"]["en"]["pb-a"]["data"]["title"] == "Shared EN"
    assert "Shared EN" not in json.dumps(value["rows"]), "перевод не ушёл в немецкую базу"
    assert _raw_config(site)["page_blocks"]["product_detail"] == shared_before
    assert "i18n" not in _raw_config(site), "перевод копии — не в конфиг сайта"


# 75 (И2: экран) ───────────────────────────────────────────────────────────────────────────


def _object_setting():
    """Настройка типа, которую копия товара хранит («Ähnliche Produkte»), и не-умолчание."""
    assert "product_related" in os_.stored_setting_codes("product")
    # не-умолчание: по умолчанию у «Ähnliche Produkte» — `cols4` (`detail_related_layout`)
    return "product_related", "cols2"


def test_m6_object_settings_write_copy_not_type(site, monkeypatch):
    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    setting, value = _object_setting()
    before = copy.deepcopy(_raw_config(site))
    o = Owner(site, user)
    aufbau_draft.setting_op(o.req({}), site, code, setting, value)
    assert o.own(code)["copy"] is not None
    assert o.commit(code)[0]
    assert stored(obj)["settings"][setting]["preset"] == value
    assert _raw_config(site) == before, "настройка типа не меняется"


def test_m6_no_apply_all_on_object_page(site, monkeypatch):
    from apps.core import page_settings

    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    setting, value = _object_setting()
    assert setting not in page_settings.APPLY_ALL_LAYOUTS
    before = copy.deepcopy(_raw_config(site))
    o = Owner(site, user)
    # «auf alle Listen» на странице объекта нет (§8.5): отказ, копия не создана, сайт как был
    with pytest.raises(site_schema.SchemaError) as err:
        aufbau_draft.setting_op(o.req({}), site, code, setting, value, apply_all=True)
    assert err.value.args[0] == "setting"
    assert o.own(code) is None
    assert stored(obj) == {"v": 1}
    assert _raw_config(site) == before


# отложенное 18b2 ───────────────────────────────────────────────────────────────────────────


def test_m6_scope_preview_of_copy_strips_block_axes(site, monkeypatch):
    """Превью копии (состояние B) с охватом «Den ganzen Typ»: у блока копии оси сняты (вид — у
    типа, как после «Speichern»); без права на типы — блок как есть."""
    from apps.core import detail_parts, list_panel, page_settings

    user = full_rights(monkeypatch)
    _promo_types(monkeypatch)
    monkeypatch.setattr(page_settings, "_may_preview", lambda request: True)
    _shared(site, text_block("pb-a", "Gemeinsam"), _list_row())
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-a")  # копия есть (B)
    o.op(code, "update", ref="pb-l", fields={"scope": "type"})
    assert o.own(code)["copy"] is not None and o.own(code)["scope"]
    request = RequestFactory().get("/x/", {"preview": "1", "aufbau": code})
    request.session = o.session
    request.user = user
    shown = detail_parts.own_draft(request)
    row = next(r for r in shown["copy"]["rows"] if r.get("id") == "pb-l")
    assert "out" not in row["data"]
    kept = next(r for r in o.own(code)["copy"]["rows"] if r.get("id") == "pb-l")
    assert kept["data"]["out"] == "slider", "черновик в сессии не меняется"
    monkeypatch.setattr(list_panel, "scope_allowed", lambda request: False)
    row = next(r for r in detail_parts.own_draft(request)["copy"]["rows"] if r.get("id") == "pb-l")
    assert row["data"]["out"] == "slider"


def test_m6_cache_bump_failure_after_commit_does_not_fail_write(
    site, monkeypatch, django_capture_on_commit_callbacks, caplog
):
    """Сброс кэша витрины — после коммита копии; его сбой запись не превращает в ошибку
    запроса, а пишется в журнал."""
    from apps.core import pagecache

    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-a")

    def broken(schema):
        raise RuntimeError("cache down")

    monkeypatch.setattr(pagecache, "bump_storefront_cache", broken)
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        assert o.commit(code)[0]
    assert callbacks, "сброс кэша — в on_commit"
    assert os_.state_of(_fresh(obj)) == os_.STATE_OWN
    assert "storefront cache not bumped" in caplog.text


def _own_field(obj, kind="product"):
    """Своя копия прямо в поле (как после «Speichern»), старых хостов нет."""
    r = os_.ref(kind, obj)
    body = os_.candidate(connection.tenant.site_config, r, obj)
    type(obj)._base_manager.filter(pk=obj.pk).update(structure={"v": 1, **body})


@pytest.mark.parametrize("seo", [False, True])
def test_m6_code_for_path_finds_own_field_and_seo_slug(site, monkeypatch, seo):
    """⚙ Студии с детали товара открывает его своё «Seitenaufbau» и тогда, когда своя
    структура — в поле объекта (не в `page_blocks`), и по SEO-адресу `/sortiment/p/<slug>/`."""
    from django.urls import reverse

    _shared(site)
    connection.tenant = site
    obj = product(slug="apfel", category=None, is_active=True)
    path = (
        reverse("storefront-product-slug", args=["apfel"])
        if seo
        else reverse("storefront-product", args=[obj.pk])
    )
    assert site_schema.code_for_path(site, path) != _code("product", obj), "без копии — общая"
    _own_field(obj)
    site.refresh_from_db()
    assert not (site.site_config.get("page_blocks") or {}).get(f"product:{obj.pk.hex}")
    assert site_schema.code_for_path(site, path) == _code("product", obj)


def test_m6_studio_save_reports_skipped_and_remaining_copies(site, monkeypatch):
    """Save Студии: копии, которые обходчик пропустил или отложил потолком, — сообщением
    владельцу с числом (не только в журнале)."""
    from django.contrib.messages import get_messages

    from apps.core import list_blocks, views
    from apps.core.tests.test_fb33_m6c1_studio import _req

    monkeypatch.setattr(
        list_blocks,
        "apply_type_scope_copies",
        lambda cfg: list_blocks.ScopeCopies(1, 2, ["r1", "r2", "r3"]),
    )
    connection.tenant = site
    request = _req("post", "/dashboard/site/home/", site, {"hero_title": "Neu"})
    views.home_builder_view(request)
    texts = [str(m) for m in get_messages(request)]
    assert (
        "Die Ansicht wurde auf 5 Seiten mit eigener Struktur nicht übernommen. "
        "Bitte diese Seiten im Seitenaufbau anpassen."
    ) in texts
    assert "Gespeichert." not in texts


def test_m6_promo_type_label_reads_own_group_copy(site, monkeypatch):
    """«Aktionstypen»: подпись вида группы со своей копией — из копии (как видит посетитель),
    а не из общих строк «Alle Angebotsgruppen»."""
    from apps.promotions import views as promo_views
    from apps.promotions.models import PromoGroupPage
    from apps.promotions.tests.factories import PromotionFactory

    PromotionFactory(group="Sommer", status="active")

    def head(style):
        return [{"key": "page_head", "style": style}]

    def label():
        request = Owner(site, object()).req()
        rows = promo_views._promo_type_rows(request)
        return next(r["style_label"] for r in rows if r["key"] == "Sommer")

    set_config(site, page_blocks={"promo_group": head("countdown")})
    target = label()
    set_config(site, page_blocks={"promo_group": head("prospekt")})
    shared = label()
    assert target != shared
    r = os_.Ref("promo_group", "Sommer")
    body = os_.candidate(site.site_config, r, None)
    for row in body["rows"]:
        if row.get("key") == "page_head":
            row["style"] = "countdown"
    PromoGroupPage.objects.create(
        key="Sommer", host=siteconfig.promo_group_host("Sommer"), structure={"v": 1, **body}
    )
    assert label() == target


def test_m6_web_commit_locks_tenant_before_object(site, monkeypatch):
    """DB-П5: веб-вход «Speichern» страницы своей структуры берёт блокировки в порядке
    писателя — строка `Tenant`, затем строка объекта (копия и свои вопросы FAQ)."""
    from django.test.utils import CaptureQueriesContext

    user = full_rights(monkeypatch)
    _shared(site)
    obj = product()
    code = _code("product", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-a")
    with CaptureQueriesContext(connection) as ctx:
        assert o.commit(code)[0]
    sqls = [q["sql"] for q in ctx.captured_queries]
    locks = [i for i, s in enumerate(sqls) if " FOR " in s and "UPDATE" in s]
    tenant = [i for i in locks if "tenants_tenant" in sqls[i]]
    objects = [i for i in locks if "catalog_product" in sqls[i]]
    assert tenant and objects
    assert min(tenant) < min(objects)
