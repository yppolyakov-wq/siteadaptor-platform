"""FB-33 M6c2b: права черновика своей копии — каждая точка входа, оба права (§8.5), просмотр
страницы, свои вопросы FAQ без пользователя, осиротевшая страница группы в выборе.

План `docs/fb33-m6-plan-2026-11-27.md` §7.4 (права в точках входа черновика, Р3-S3), §8.5
(матрица операций, разбор кода), §5.5 (`object_faq` без пользователя), решение 27; §15 замки
68, 69, 121, 122, 124. Красные до среза И2 (экран и права).
"""

from __future__ import annotations

import ast
import inspect
import textwrap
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
    category,
    make_tenant,
    rights,
    set_config,
    stored,
    text_block,
)
from apps.tenants import siteconfig
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db

OWN = "aufbau_own"
KINDS = tuple(os_.KINDS)
SHARED = {
    "product": "product_detail",
    "service": "service_detail",
    "stay": "stay_detail",
    "event": "event_detail",
    "tour": "event_detail",
    "promo": "promo_detail",
    "category": "catalog",
    "promo_group": "promo_group",
    # стопка 19 M6d1
    "combo": "combo_detail",
    "blog_post": "blog_post",
    "teacher": "teacher_detail",
    "text": "textseite",
}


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


def _obj(kind):
    """Объект вида (у группы акций — строка `PromoGroupPage` живой группы)."""
    from apps.core.tests.test_fb33_m6b1_storefront import _make
    from apps.promotions.models import PromoGroupPage
    from apps.promotions.tests.factories import PromotionFactory

    if kind == "category":
        return category(slug="obst")
    if kind in ("combo", "blog_post", "teacher", "text"):
        from apps.core.tests.test_fb33_m6d1_kinds import make

        return make(kind)
    if kind == "promo_group":
        PromotionFactory(group="Sommer")
        return PromoGroupPage.objects.create(
            key="Sommer", host=siteconfig.promo_group_host("Sommer"), structure={"v": 1}
        )
    return _make(kind)


def _req(site, user, post=None, session=None):
    factory = RequestFactory()
    request = factory.post("/x/", post or {}) if post is not None else factory.get("/x/")
    SessionMiddleware(lambda r: None).process_request(request)
    if session is not None:
        request.session = session
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = user
    site.refresh_from_db()
    connection.tenant = site
    request.tenant = site
    return request


def _page(site, kind):
    set_config(site, page_blocks={SHARED[kind]: [text_block("pb-a", "Gemeinsam")]})
    obj = _obj(kind)
    return obj, os_.code_of(os_.ref(kind, obj), obj)


def _mutate_ops() -> list[str]:
    """Операции структуры — AST-ом из `site_schema.mutate` (сравнения `op == "…"` и
    `op in (…)`) и операции категории черновика."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(site_schema.mutate)))
    found: set = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Compare) and isinstance(node.left, ast.Name)):
            continue
        if node.left.id != "op":
            continue
        for comp in node.comparators:
            if isinstance(comp, ast.Constant) and isinstance(comp.value, str):
                found.add(comp.value)
            elif isinstance(comp, (ast.Tuple, ast.List, ast.Set)):
                found |= {e.value for e in comp.elts if isinstance(e, ast.Constant)}
    return sorted(found | {"adopt", "reset"})


# 68 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", KINDS)
def test_m6_every_op_requires_object_right(site, monkeypatch, kind):
    ops = _mutate_ops()
    assert {"add", "toggle", "delete", "update", "move"} <= set(ops)
    obj, code = _page(site, kind)
    user = rights(monkeypatch, WEBSITE, os_.KINDS[kind].list_route)  # без права формы
    session = _req(site, user).session
    for op_name in ops:
        with pytest.raises(site_schema.SchemaError) as err:
            aufbau_draft.op(_req(site, user, {}, session), site, code, op_name, ref="pb-a")
        assert err.value.args[0] == "rights", op_name
        assert not (session.get(OWN) or {}).get(code), op_name


def test_m6_force_does_not_skip_rights(site, monkeypatch):
    obj, code = _page(site, "product")
    full = rights(monkeypatch, WEBSITE, os_.KINDS["product"].edit_route)
    session = _req(site, full).session
    aufbau_draft.op(_req(site, full, {}, session), site, code, "toggle", ref="pb-a")
    assert (session.get(OWN) or {}).get(code)
    weak = rights(monkeypatch, WEBSITE)
    with pytest.raises(site_schema.SchemaError) as err:
        aufbau_draft.commit(_req(site, weak, {}, session), site, code, force=True)
    assert err.value.args[0] == "rights"
    assert stored(obj) == {"v": 1}


# 69 ───────────────────────────────────────────────────────────────────────────────────────


def _view(site, user, query):
    from apps.core.site_schema_views import site_schema_view

    request = RequestFactory().get("/dashboard/site/aufbau/", query)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = user
    site.refresh_from_db()
    request.tenant = site
    from django.http import Http404

    try:
        return site_schema_view(request).status_code
    except Http404:
        return 404


VIEW_QUERIES = {
    "page": lambda code: {"seite": code},
    "reset-get": lambda code: {"seite": code, "zuruecksetzen": "1"},
    "fragment": lambda code: {"seite": code, "block": "pb-a", "fragment": "1"},
    "open": lambda code: {"seite": code, "block": "pb-a", "tab": "wie"},
    "banner-back": lambda code: {"seite": code, "von": "banner"},
}


def _banner_back(site, user, code, session=None):
    """«+ Neuer Banner» из окна блока страницы `code`: `banner_views._save` с `schema_seite`
    (новый баннер сразу встаёт в выбор места — в черновик страницы) → (ответ, сообщения,
    сессия)."""
    from django.contrib.messages import get_messages

    from apps.core import banner_views

    post = {"b_title": "Neu", "schema_seite": code, "schema_ref": "pb-ban"}
    request = _req(site, user, post, session)
    resp = banner_views._save(request, None)
    return resp, [str(m) for m in get_messages(request)], request.session


@pytest.mark.parametrize("entry", sorted(VIEW_QUERIES))
def test_m6_object_page_requires_view_right(site, monkeypatch, entry):
    obj, code = _page(site, "product")
    user = SimpleNamespace(is_authenticated=True)
    if entry == "banner-back":
        # ревью sec L-7: второй вход в черновик — сохранение баннера из окна блока
        # (`banner_views._save`), а не только возврат на экран
        set_config(site, page_blocks={"product_detail": [_banner_row()]})
        prod = os_.KINDS["product"]
        rights(monkeypatch, WEBSITE, prod.list_route, prod.edit_route)
        resp, said, session = _banner_back(site, user, code)
        assert resp.status_code == 302
        assert said == ["Banner gespeichert und hier hinzugefügt."]
        assert (session.get(OWN) or {}).get(code), "с правом — в черновик страницы"
        rights(monkeypatch, WEBSITE, prod.list_route)  # без права на товар
        resp, said, session = _banner_back(site, user, code)
        assert resp.status_code == 302
        assert said == ["Banner gespeichert – hier ist er nicht hinzugefügt, bitte auswählen."]
        assert not (session.get(OWN) or {}).get(code), "без права — черновика нет"
    rights(monkeypatch, WEBSITE, os_.KINDS["product"].list_route)
    assert _view(site, user, VIEW_QUERIES[entry](code)) in (200, 302)
    rights(monkeypatch, WEBSITE)
    assert _view(site, user, VIEW_QUERIES[entry](code)) in (403, 404)


def _banner_row():
    return {"key": "banner", "id": "pb-ban", "enabled": True, "data": {}}


# 121 ──────────────────────────────────────────────────────────────────────────────────────

#: публичные функции `aufbau_draft` с параметром `code`, которые НЕ точки входа записи —
#: только читают (с причиной); всё прочее с `code` — вход и обязан звать право первым
READ_ONLY = {
    "is_own_code": "разбор кода без сессии и базы",
    "object_code": "разбор кода без сессии и базы (M6d1 R10)",
    "get": "показ черновика; экран и превью гейтят право просмотра (`may_view`)",
    "info": "счётчик и конфликт для списка страниц, не пишет",
    "own_label": "подпись страницы для списка черновиков, не пишет",
}


def _entry_points() -> list[str]:
    """Точки входа черновика — AST-ом: публичные функции модуля с параметром `code`."""
    tree = ast.parse(inspect.getsource(aufbau_draft))
    found = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
            continue
        args = {a.arg for a in [*node.args.args, *node.args.kwonlyargs]}
        if "code" in args and node.name not in READ_ONLY:
            found.append(node.name)
    return found


def _calls_require_first(func) -> bool:
    """В теле `require` (`object_structure.require` или своя обёртка `_require`) стоит раньше
    первого обращения к сессии (`_raw`, `_all`, `get`, `_working_draft`, `_put`, `session`)."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    session_names = {"_raw", "_all", "get", "_working_draft", "_put", "_own_working"}
    events = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if name in ("require", "_require"):
                events.append((node.lineno, "require"))
            elif name in session_names:
                events.append((node.lineno, "session"))
        elif isinstance(node, ast.Attribute) and node.attr == "session":
            events.append((node.lineno, "session"))
    events.sort()
    return bool(events) and events[0][1] == "require"


def test_m6_draft_entry_points_all_check_rights(site, monkeypatch):
    entries = _entry_points()
    assert {"op", "setting_op", "cancel", "discard", "commit"} <= set(entries), entries
    assert set(READ_ONLY) <= {n for n in dir(aufbau_draft) if not n.startswith("_")}
    missing = [n for n in entries if not _calls_require_first(getattr(aufbau_draft, n))]
    assert missing == []
    # поведенчески — второй вход (`banner_views`): новый баннер на странице объекта без права
    obj, code = _page(site, "product")
    weak = rights(monkeypatch, WEBSITE, "site-banner-new", "site-banner-edit")
    session = _req(site, weak).session
    with pytest.raises(site_schema.SchemaError):
        aufbau_draft.op(_req(site, weak, {}, session), site, code, "pick_add", ref="pb-a")
    assert not (session.get(OWN) or {}).get(code)


def test_m6_unknown_op_on_object_code_denied(site, monkeypatch):
    obj, code = _page(site, "product")
    weak = rights(monkeypatch, WEBSITE)
    session = _req(site, weak).session
    with pytest.raises(site_schema.SchemaError) as err:
        aufbau_draft.op(_req(site, weak, {}, session), site, code, "frobnicate", ref="pb-a")
    assert err.value.args[0] == "rights", "права проверяются раньше разбора операции"
    assert not (session.get(OWN) or {}).get(code)


# 122 ──────────────────────────────────────────────────────────────────────────────────────


def _ofaq_draft(obj, kind):
    from apps.core import faq_content, object_faq

    return {
        "host": os_.legacy_host(os_.ref(kind, obj), obj),
        "ofaq": {"items": [{"q": "Eigene?", "a": "Ja."}], "src": [None], "obj": obj.pk.hex},
        "ofaq_base": faq_content.fingerprint(object_faq.items(obj, kind)),
        # строки черновика с блоком своих вопросов: без них `commit` не публикует (fail-closed)
        "items": [
            {"key": "faq_ref", "id": "pb-ofaq", "enabled": True, "data": {"source": "object"}}
        ],
    }


def test_m6_object_faq_without_user_refused(site):
    from apps.core import object_faq

    obj, _code = _page(site, "product")
    with pytest.raises(site_schema.SchemaError) as err:
        object_faq.commit(obj, "product", _ofaq_draft(obj, "product"), None, [], False)
    assert err.value.args[0] == "rights"


@pytest.mark.parametrize("kind", ["product", "service", "event", "tour"])
def test_m6_object_faq_right_from_kinds(site, monkeypatch, kind):
    from apps.core import object_faq

    obj, _code = _page(site, kind)
    own = rights(monkeypatch, WEBSITE, os_.KINDS[kind].edit_route)
    assert object_faq.commit(obj, kind, _ofaq_draft(obj, kind), own, [], False)
    others = {k.edit_route for k in os_.KINDS.values()} - {os_.KINDS[kind].edit_route}
    foreign = rights(monkeypatch, WEBSITE, *others)
    with pytest.raises(site_schema.SchemaError):
        object_faq.commit(obj, kind, _ofaq_draft(obj, kind), foreign, [], False)


# 124 ──────────────────────────────────────────────────────────────────────────────────────


def test_m6_orphan_group_page_listed_in_picker(site, monkeypatch):
    from apps.promotions.models import PromoGroupPage

    set_config(site, page_blocks={"promo_group": [text_block("pb-g", "Gruppe")]})
    r = os_.Ref("promo_group", "Verwaist")
    body = os_.candidate(site.site_config, r, None)
    body["rows"] = [*body["rows"], text_block("pb-own", "Eigen")]
    row = PromoGroupPage.objects.create(
        key="Verwaist", host=siteconfig.promo_group_host("Verwaist"), structure={"v": 1, **body}
    )
    code = os_.code_of(r, row)
    rights(monkeypatch, WEBSITE, os_.KINDS["promo_group"].list_route)
    user = SimpleNamespace(is_authenticated=True)
    from apps.core.site_schema_views import site_schema_view

    request = RequestFactory().get("/dashboard/site/aufbau/", {"seite": "promo_group"})
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = user
    request.tenant = site
    html = site_schema_view(request).content.decode()
    assert f'value="{code}"' in html
    assert "Verwaist — eigene Struktur" in html
