"""FB-33 стопка 23, срез 23y (хвост стопки 19 «19-screen-inactive-type», ловушка Л43).

Экран «Seitenaufbau» открывал страницу объекта и при выключенном типе (группа «Nur diese
Seite»), хотя сохранить её нельзя: `aufbau_draft._own_target` → `ref_for_code` →
`SchemaError("page")`. Теперь `site_schema.object_row` проверяет `page_settings.type_active`
тем же правилом, что и выбор типов (`type_groups`) и `resolve`; проверка — одна на тип за
запрос экрана, сколько бы строк объектов ни было (черновики «weitere Entwürfe»).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apps.core import aufbau_draft, page_settings, site_schema
from apps.core.tests.test_fb33_m6a2_support import full_rights
from apps.core.tests.test_fb33_m6e2_screen import _code, _german, _get, _urlconf, site  # noqa: F401

pytestmark = pytest.mark.django_db

TITLE = "Zebra-Notiz"


def _post(title=TITLE, slug="zebra"):
    from apps.events.models import BlogPost

    return BlogPost.objects.create(title=title, slug=slug, is_published=True)


def _blog_off(site):  # noqa: F811
    type(site).objects.filter(pk=site.pk).update(disabled_modules=["blog"])
    site.refresh_from_db()


def test_object_row_of_an_inactive_type_is_none(site):  # noqa: F811
    code = _code("blog_post", _post())
    assert site_schema.object_row({}, code, tenant=site) is not None
    _blog_off(site)
    assert site_schema.object_row({}, code, tenant=site) is None


def test_screen_does_not_open_the_object_page_of_an_inactive_type(site, monkeypatch):  # noqa: F811
    full_rights(monkeypatch)
    owner = SimpleNamespace(is_authenticated=True)
    code = _code("blog_post", _post())
    assert TITLE in _get(site, owner, {"seite": code}).content.decode()
    _blog_off(site)
    html = _get(site, owner, {"seite": code}).content.decode()
    assert TITLE not in html  # ни группы «Nur diese Seite», ни заголовка страницы объекта


def test_type_active_once_per_type_however_many_object_rows(site, monkeypatch):  # noqa: F811
    full_rights(monkeypatch)
    owner = SimpleNamespace(is_authenticated=True)
    codes = [_code("blog_post", _post(f"Post {i}", f"post-{i}")) for i in range(4)]
    calls = []
    real = page_settings.type_active

    def counting(tenant, type_code):
        calls.append(type_code)
        return real(tenant, type_code)

    monkeypatch.setattr(page_settings, "type_active", counting)

    def blog_checks(drafts):
        monkeypatch.setattr(aufbau_draft, "dirty_codes", lambda request: list(drafts))
        calls.clear()
        _get(site, owner, {"seite": codes[0]})
        return calls.count("blog_post")

    one = blog_checks(codes[:1])
    assert one >= 1
    assert blog_checks(codes) == one


def test_every_screen_caller_passes_the_tenant():
    """Без арендатора `object_row` тип не проверяет (вызовы тестов и справок) — экран
    обязан передать его в каждом вызове."""
    import ast
    import inspect

    from apps.core import site_schema_views

    calls = [
        node
        for node in ast.walk(ast.parse(inspect.getsource(site_schema_views)))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "object_row"
    ]
    assert calls
    for call in calls:
        assert {"tenant", "active"} <= {k.arg for k in call.keywords}, ast.dump(call)
