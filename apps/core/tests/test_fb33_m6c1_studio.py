"""FB-33 M6c1: Студия не правит своих структур объекта, категории, группы (решения 10, 19).

План `docs/fb33-m6-plan-2026-11-27.md` §5.5 (строки Студии), §5.6 (замки «один писатель»),
§8.5 («Студия и помощник»), §11.1 (абзац M6c1); замки §15 57–61.

Восемь путей Студии: Save, `add_block`, его fetch-ветка, `use_block_template`, пресет
страницы, «Version wiederherstellen», автосейв и превью-черновик. После каждого сырое
поддерево хостов своих структур (`page_blocks[<хост>]` и `i18n.<язык>.page_blocks.<хост>`)
равно прежнему байт-в-байт — и у объекта «не тронуто» (`{}`), и у объекта с `v`.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    category,
    legacy,
    product,
    set_config,
    site_ctx,
    stored,
)

pytestmark = pytest.mark.django_db

#: поле, которого `normalize` блока не знает: путь, прогнавший хост через `normalize`,
#: его снимет — так видно, что Студия переписала поддерево хоста своей структуры
JUNK = "m6c1_raw"


@pytest.fixture
def site():
    yield from site_ctx()


def _req(method, path, tenant, data=None, **extra):
    factory = RequestFactory()
    if method == "json":
        request = factory.post(
            path, data=json.dumps(data or {}), content_type="application/json", **extra
        )
    else:
        request = getattr(factory, method)(path, data or {}, **extra)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = SimpleNamespace(is_authenticated=True)
    request.tenant = tenant
    return request


def _builder(tenant, data=None, method="post", **extra):
    from apps.core import views

    return views.home_builder_view(_req(method, "/dashboard/site/home/", tenant, data, **extra))


def _block(bid, title, **data):
    return {"key": "text", "id": bid, "enabled": True, "data": {"title": title, **data}}


def _host_of(obj) -> str:
    from apps.catalog.models import Category

    kind = "category" if isinstance(obj, Category) else "product"
    return os_.legacy_host(os_.ref(kind, obj), obj)


def _seed(site, host, *, history=None, templates=None, **extra):
    """Сырой конфиг (мимо `normalize`): хост структуры с полем `JUNK` и его перевод."""
    config = {
        "page_blocks": {
            host: [_block("pbm6c1a", "Eigener Block", **{JUNK: "1"})],
            "promos": [_block("pbm6c1p", "Aktionen-Block")],
        },
        "i18n": {"en": {"page_blocks": {host: [{"data": {"title": "Own block", JUNK: "1"}}]}}},
    }
    if history is not None:
        config["history"] = history
    if templates is not None:
        config["block_templates"] = templates
    config.update(extra)
    set_config(site, **config)
    return config


def _subtree(config) -> dict:
    """Сырое поддерево хостов своих структур: блоки и оверлеи переводов."""
    config = config if isinstance(config, dict) else {}
    pb = config.get("page_blocks") or {}
    out = {"pb": {h: rows for h, rows in pb.items() if os_.is_structure_host(h)}, "i18n": {}}
    for lang, layer in (config.get("i18n") or {}).items():
        hosts = (layer or {}).get("page_blocks") or {}
        picked = {h: rows for h, rows in hosts.items() if os_.is_structure_host(h)}
        if picked:
            out["i18n"][lang] = picked
    return out


def _db_config(tenant):
    from apps.tenants.models import Tenant

    return Tenant.objects.filter(pk=tenant.pk).values_list("site_config", flat=True).get()


# ───────── восемь путей: каждый возвращает конфиг, который он записал или показал ─────────


def _path_save(site, host):
    _seed(site, host)
    post = {
        "pb_present": "1",
        "pb_id": ["pbm6c1a"],
        "pb_page_pbm6c1a": host,
        "cb_type_pbm6c1a": "text",
        "order_cb_pbm6c1a": "1",
        "enabled_cb_pbm6c1a": "on",
        "cb_pbm6c1a_title": "Aus der Studie",
    }
    _builder(site, post)
    return _db_config(site)


def _path_add_block(site, host):
    _seed(site, host)
    _builder(site, {"action": "add_block", "block_type": "text", "page_key": host})
    return _db_config(site)


def _path_add_block_fetch(site, host):
    _seed(site, host)
    _builder(
        site,
        {"action": "add_block", "block_type": "text", "page_key": host},
        HTTP_X_REQUESTED_WITH="fetch",
    )
    return _db_config(site)


def _path_use_block_template(site, host):
    tpl = {"key": "text", "label": "Vorlage", "data": {"title": "Aus der Vorlage"}}
    _seed(site, host, templates={"tplm6c1": tpl})
    _builder(site, {"action": "use_block_template:tplm6c1", "page_key": host})
    return _db_config(site)


def _path_page_preset(site, host):
    _seed(site, host)
    _builder(site, {"action": "use_page_preset:catalog:standard"})
    return _db_config(site)


def _path_restore_version(site, host):
    old = {"page_blocks": {host: [_block("pbm6c1old", "Alte Version")]}}
    _seed(site, host, history=[{"ts": "2026-11-01T10:00:00+00:00", "config": old}])
    _builder(site, {"action": "restore_version:0"})
    return _db_config(site)


def _draft_post(site, host):
    from apps.core import views

    payload = {"page_blocks": {host: [_block("pbm6c1a", "Aus dem Entwurf")]}}
    request = _req("json", "/dashboard/site/preview-draft/", site, payload)
    views.site_preview_draft(request)
    return request


def _path_autosave(site, host):
    """Автосейв — как его покажет Студия: черновик из базы, восстановленный в новой сессии."""
    _seed(site, host)
    _draft_post(site, host)
    request = _req("get", "/dashboard/site/home/", site)
    site.refresh_from_db()
    from apps.core import views

    views.home_builder_view(request)
    return request.session["site_preview_draft"]


def _path_preview_draft(site, host):
    _seed(site, host)
    return _draft_post(site, host).session["site_preview_draft"]


# ───────── M6c1 ревью DR-M1: прочие записи конфига Студии (девятый путь и дальше) ─────────

_HISTORY = [{"ts": "2026-11-01T10:00:00+00:00", "config": {}}]


def _path_save_gallery_video(site, host):
    _seed(site, host)
    _builder(site, {"action": "save_gallery_video", "gallery_video": "https://example.org/v"})
    return _db_config(site)


def _path_label_version(site, host):
    _seed(site, host, history=copy.deepcopy(_HISTORY))
    _builder(site, {"action": "label_version:0", "version_label": "Ostern"})
    return _db_config(site)


def _path_save_version(site, host):
    _seed(site, host)
    _builder(site, {"action": "save_version", "version_label": "Vorher"})
    return _db_config(site)


def _path_save_block_template(site, host):
    _seed(site, host)
    _builder(
        site,
        {
            "action": "save_block_template:pbm6c1p",
            "cb_type_pbm6c1p": "text",
            "cb_pbm6c1p_title": "T",
        },
    )
    return _db_config(site)


def _path_delete_block_template(site, host):
    tpl = {"key": "text", "label": "Vorlage", "data": {"title": "Aus der Vorlage"}}
    _seed(site, host, templates={"tplm6c1": tpl})
    _builder(site, {"action": "delete_block_template:tplm6c1"})
    return _db_config(site)


def _path_use_page_template(site, host):
    _seed(site, host, page_templates={"ptm6c1": {"label": "P", "sections": []}})
    _builder(site, {"action": "use_page_template:ptm6c1"})
    return _db_config(site)


def _path_add_type_block(site, host):
    _seed(site, host)
    _builder(site, {"action": "add_type_block:rabatt"})
    return _db_config(site)


PATHS = {
    "save": _path_save,
    "add_block": _path_add_block,
    "add_block_fetch": _path_add_block_fetch,
    "use_block_template": _path_use_block_template,
    "page_preset": _path_page_preset,
    "restore_version": _path_restore_version,
    "autosave": _path_autosave,
    "preview_draft": _path_preview_draft,
    "save_gallery_video": _path_save_gallery_video,
    "label_version": _path_label_version,
    "save_version": _path_save_version,
    "save_block_template": _path_save_block_template,
    "delete_block_template": _path_delete_block_template,
    "use_page_template": _path_use_page_template,
    "add_type_block": _path_add_type_block,
}


#: M6c1 ревью DR-M1/DR-M3: пути, которые ещё переписывают хосты своих структур (strict xfail)
_RED = {
    "autosave",
    "save_gallery_video",
    "label_version",
    "save_version",
    "use_page_template",
    "add_type_block",
}
_XF = pytest.mark.xfail(strict=True, reason="FB-33 M6c1 ревью: путь Студии мимо одной точки")
PATH_PARAMS = [pytest.param(p, marks=_XF) if p in _RED else p for p in PATHS]


def _object(state):
    obj = product()
    if state == "legacy":
        legacy(obj)
    return obj


# 57 ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", PATH_PARAMS)
def test_m6_no_config_writer_accepts_object_hosts(site, path):
    """Сквозной (§5.6): структура объекта и хосты своих структур после пути Студии те же —
    у товара и у категории; новых хостов структур путь не создаёт."""
    obj, cat = _object("legacy"), legacy(category(slug="m6c1-kat"))
    for target in (obj, cat):
        host = _host_of(target)
        before_structure = stored(target)
        seeded = _subtree(_seed(site, host))
        after = PATHS[path](site, host)
        assert _subtree(after) == seeded, (path, host)
        assert stored(target) == before_structure


# 58 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_studio_form_hides_structure_hosts(site):
    obj = _object("legacy")
    host = _host_of(obj)
    _seed(site, host)
    body = _builder(site, method="get").content.decode()
    assert f'data-pb-page="{host}"' not in body
    assert f'name="pb_page_pbm6c1a" value="{host}"' not in body
    assert 'data-pb-page="promos"' in body  # прочие страницы — как раньше


# 59 ───────────────────────────────────────────────────────────────────────────────────────


def _own(obj, kind="product"):
    """Своя копия объекта (запись мимо писателя — только подготовка теста)."""
    from apps.tenants import siteconfig

    config = siteconfig.normalize(_tenant_config())
    value = {"v": os_.VERSION, **os_.candidate(config, os_.ref(kind, obj), obj)}
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=value)
    obj.structure = value
    assert os_.state_of(obj) == os_.STATE_OWN
    return obj


def _tenant_config():
    from django.db import connection

    return connection.tenant.site_config or {}


def test_m6_studio_no_add_block_on_own_page_gear_to_seitenaufbau(site):
    from apps.core import window_links

    obj = _own(product(slug="m6c1-eigen"))
    code = os_.code_of(os_.ref("product", obj), obj)
    request = _req("get", "/dashboard/site/home/", site)
    # ⚙ на странице со своей структурой — «Seitenaufbau» этой страницы, а не общая схема типа
    url = window_links.studio_settings_url(request, obj.get_absolute_url(), "fremd")
    assert url == window_links.page_url(code)
    url = window_links.studio_settings_url(request, obj.get_absolute_url(), "")
    assert url == window_links.page_url(code)
    # «＋ Block» хоста страницы отклоняется, без записи
    host = _host_of(obj)
    before = _db_config(site)
    _builder(site, {"action": "add_block", "block_type": "text", "page_key": host})
    assert _subtree(_db_config(site)) == _subtree(before)
    # холст: у хоста своей структуры «＋» и ручек ⠿ нет (правило в разметке Студии)
    body = _builder(site, method="get").content.decode()
    assert "pbHostInForm(curPbHost)" in body


# 60 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_version_restore_keeps_structures(site):
    obj = _object("legacy")
    host = _host_of(obj)
    after = _path_restore_version(site, host)
    rows = after["page_blocks"][host]
    assert [b["id"] for b in rows] == ["pbm6c1a"]  # не «Alte Version» из снимка


@pytest.mark.parametrize("state", ["legacy", "marked"])
@pytest.mark.parametrize("path", PATH_PARAMS)
def test_m6_version_restore_keeps_structure_hosts_bytewise(site, state, path):
    obj = _object(state)
    host = _host_of(obj)
    seeded = copy.deepcopy(_subtree(_seed(site, host)))
    after = PATHS[path](site, host)
    assert json.dumps(_subtree(after), sort_keys=True) == json.dumps(seeded, sort_keys=True)


# 61 ───────────────────────────────────────────────────────────────────────────────────────


def test_m6_assistant_cannot_write_object_hosts(site, monkeypatch):
    """Помощник хосты структур и поле `structure` не пишет: его запись страницы — только
    настройки типа (`assistant_actions._write_page`)."""
    import ast
    import inspect

    from apps.core import assistant_actions

    tree = ast.parse(inspect.getsource(assistant_actions))
    texts = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)]
    assert "page_blocks" not in texts and "page_override" not in texts
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert "structure" not in attrs
    assert not {"write", "write_system", "patch_system"} & {
        n.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute)
        and isinstance(n.value, ast.Name)
        and n.value.id in ("object_structure", "os_")
    }
