"""FB-33 стопка 19 M6g2 (стенд, решение владельца): ссылка «Anderes … öffnen» плашки своей
структуры есть у каждого вида реестра `object_structure.KINDS` (полнота — без ручного списка);
без подписи шаблон пустую ссылку «→» не выводит."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apps.core import object_structure as os_
from apps.core import site_schema
from apps.core.tests.test_fb33_m6a2_support import full_rights, product
from apps.core.tests.test_fb33_m6e2_screen import _code, _get


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def _german():
    from django.utils import translation

    with translation.override("de"):
        yield


@pytest.fixture
def site():
    from apps.core.tests.test_fb33_m6a2_support import site_ctx

    for tenant in site_ctx():
        tenant.disabled_modules = []
        tenant.save(update_fields=["disabled_modules"])
        yield tenant


_RED = pytest.mark.xfail(strict=True, reason="M6g2: подписи новых видов ещё нет")
_NEW = {"combo", "blog_post", "teacher", "text"}


@pytest.mark.parametrize(
    "kind", [pytest.param(k, marks=_RED) if k in _NEW else k for k in sorted(os_.KINDS)]
)
def test_m6g2_other_label_for_every_kind(kind):
    assert str(site_schema._OTHER_LABELS.get(kind, "")).strip(), kind


@pytest.mark.parametrize(
    ("kind", "label"),
    [
        ("combo", "Anderes Kombi-Angebot öffnen"),
        ("blog_post", "Anderen Beitrag öffnen"),
        ("teacher", "Anderen Lehrer öffnen"),
        ("text", "Andere Seite öffnen"),
    ],
)
@_RED
def test_m6g2_other_label_words(kind, label):
    assert str(site_schema._OTHER_LABELS.get(kind, "")) == label


@_RED
@pytest.mark.django_db
def test_m6g2_no_empty_other_link(site, monkeypatch):
    """Подписи нет — ссылки «→» нет (адрес списка есть); подпись есть — ссылка есть."""
    full_rights(monkeypatch)
    code = _code("product", product())
    user = SimpleNamespace(is_authenticated=True)
    html = _get(site, user, {"seite": code}).content.decode()
    assert "data-schema-other" in html
    labels = {k: v for k, v in site_schema._OTHER_LABELS.items() if k != "product"}
    monkeypatch.setattr(site_schema, "_OTHER_LABELS", labels)
    html = _get(site, user, {"seite": code}).content.decode()
    assert "data-schema-other" not in html
