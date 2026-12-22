"""FB-33 31-CR (HIGH): уборка `media/cblock/` видит ссылку в ЛЮБОЙ модели, а не в списке «моделей
с контентом» — он трижды (стопки 29, 30, 31) не видел живых ссылок, и файлы удалились бы.

Новая модель или колонка входит в обход сама; исключить её можно только строкой с причиной.
"""

import pytest
from django.apps import apps
from django.conf import settings
from django.db import models
from django.db.utils import ProgrammingError

from apps.tenants.management.commands import cleanup_cblock_orphans as mod
from apps.tenants.models import SiteConfigSnapshot, Tenant
from apps.tenants.tests.factories import TenantFactory
from apps.tenants.tests.test_fb33_s29d_cblock_orphans import _cleanup, _file
from apps.tenants.tests.test_fb33_s30f_orphans_texts import media  # noqa: F401 — фикстура
from apps.tenants.tests.test_fb33_s31e_orphans_sql import _broken_schema, _fill

pytestmark = pytest.mark.django_db


def _tenant(n: str, **kw):
    return TenantFactory(schema_name=f"cbo31c_{n}", slug=f"cbo31c-{n}", **kw)


@pytest.mark.parametrize(
    "label",
    [
        "core.AssistantChange.items",  # журнал помощника: откат фото не вернёт, защита лишняя, но безвредна
        "core.AssistantChange.undo_report",
        "stays.StaySettings.house_rules",
        "stays.RatePlan.description",
        "promotions.NewsletterCampaign.body",
        "promotions.CouponCampaign.body",
        "imports.SiteImportItem.data",
        "jobs.Job.description",
    ],
)
def test_reference_outside_content_models_keeps_file(media, label):  # noqa: F811
    app, name, field = label.split(".")
    _tenant("m1")
    path = next(iter(_fill([(apps.get_model(app, name), [field])])))
    kept = _file(media, path.split("/")[1])
    orphan = _file(media, "a7" * 16 + ".jpg")
    result = _cleanup(apply=True)
    assert result["failed"] is False and kept.exists() and not orphan.exists()


def test_reference_in_tenant_logo_and_snapshot_keeps_file(media):  # noqa: F811
    logo, snap = _file(media, "b7" * 16 + ".jpg"), _file(media, "b8" * 16 + ".jpg")
    tenant = _tenant("m2")
    Tenant.objects.filter(pk=tenant.pk).update(logo_url=f"https://cdn.example/cblock/{logo.name}")
    SiteConfigSnapshot.objects.create(
        tenant=tenant, reason="x", before={f"/media/cblock/{snap.name}": 1}, after_hash="h"
    )  # ссылка — ключом словаря
    result = _cleanup(apply=True)
    assert result["failed"] is False and logo.exists() and snap.exists()


@pytest.mark.parametrize(
    "text",
    ["/i?u=%2Fmedia%2Fcblock%2F{}", "\\/media\\/cblock\\/{}", "x cblock/{}.", "/media/cblock//{}"],
)
def test_escaped_slash_is_a_reference(text):
    name = "c7" * 16 + ".jpg"
    for value in (text.format(name), {"a": [text.format(name)]}):
        found: set = set()
        mod._names_in(value, found)
        assert f"cblock/{name}" in found


def test_every_model_is_walked_or_excluded_with_a_reason():
    # раздельно: в тестах tenant-приложения входят и в SHARED_APPS — общий список скрыл бы дыру
    for names, walked in (
        (settings.TENANT_APPS, mod.tenant_models()),
        ([n for n in settings.SHARED_APPS if n.startswith("apps.")], mod.shared_models()),
    ):
        every = {
            m._meta.label
            for c in apps.get_app_configs()
            if c.name in names
            for m in c.get_models(include_auto_created=True)
            if m._meta.managed and not m._meta.proxy
        }
        assert every - {m._meta.label for m in walked} <= set(mod.NOT_REFS)
    assert "core.AssistantChange" in {m._meta.label for m in mod.tenant_models()}
    assert "tenants.Tenant" in {m._meta.label for m in mod.shared_models()}
    assert set(mod.NOT_REFS) == {"core.MediaAsset"}  # новое исключение — осознанно, здесь же
    assert all(str(reason).strip() for reason in mod.NOT_REFS.values())


def test_every_text_like_column_is_read():
    """Колонка вне отбора — только числового вида; незнакомый вид поля читается как текст."""
    textual = (models.CharField, models.TextField, models.JSONField, models.FileField)
    for model in [*mod.tenant_models(), *mod.shared_models()]:
        skipped = [f for f in model._meta.concrete_fields if not mod._is_text(f)]
        assert not [f.name for f in skipped if isinstance(f, textual) and not f.is_relation]


@pytest.mark.parametrize("status, blocked", [("ready", True), ("failed", False)])
def test_missing_schema_of_ready_tenant_deletes_nothing(media, monkeypatch, status, blocked):  # noqa: F811
    _tenant("m3", provisioning_status=status)
    orphan = _file(media, "d7" * 16 + ".jpg")

    def broken(tenant):
        raise ProgrammingError("no schema")

    monkeypatch.setattr(mod, "_tenant_schema_refs", broken)
    monkeypatch.setattr(mod, "schema_exists", lambda schema: False)
    result = _cleanup(apply=True)
    assert (result["failed"], orphan.exists()) == (blocked, blocked)


def test_schema_with_migration_journal_only_is_empty(media, monkeypatch):  # noqa: F811
    tenant = _tenant("m4", provisioning_status="failed")
    _broken_schema(monkeypatch, tenant, "django_migrations")
    assert _cleanup(apply=True)["failed"] is False
