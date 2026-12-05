"""FB-33 стопка 20 M7e (FB-31.7 B4): команда `drop_legacy_page_keys` — снять старые ключи
шаблонов страниц из `site_config` (план `docs/fb33-stack20-plan-2026-12-02.md` §2 Л4, §10).

Замки: без `--apply` — только отчёт; снимается только перенесённое (вид с ключом и без него
один и тот же), остальное — «НЕ ПЕРЕНЕСЕНО» и код ≠ 0; повтор — 0; одна схема — одна
транзакция под блокировкой конфига (сбой схемы не оставляет полуснятых ключей и не роняет
остальных); битая запись — строка «✗» по этой схеме; черновик, история версий и слои
переводов не трогаются и названы в отчёте; выключенный сайт пропущен с отметкой; флаг
`PAGE_LEGACY_READ` на месте, в `deploy.sh` команды нет.
"""

import copy
from io import StringIO
from pathlib import Path
from unittest import mock

import psycopg
import pytest
from django.conf import settings as dj_settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError

from apps.core import page_axes_migration as pam
from apps.tenants.models import SiteConfigSnapshot, Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

CMD = "drop_legacy_page_keys"
REASON = "fb31.7-drop-legacy-keys"
LEGACY_TOP = ("page_styles", "catalog_page_style", "promo_page_style")


def _run(*args):
    """→ (вывод stdout+stderr, CommandError | None): отчёт нужен и при коде ≠ 0."""
    out, err = StringIO(), StringIO()
    error = None
    try:
        call_command(CMD, *args, stdout=out, stderr=err)
    except CommandError as exc:
        error = exc
    return out.getvalue() + err.getvalue(), error


def _moved(raw: dict) -> dict:
    """Настройки после переноса FB-31.7: строки держат вид, старые ключи ещё лежат."""
    new, report = pam.migrate(raw)
    assert report.changed and not report.mismatches, report.surfaces
    return new


def _site(extra: dict | None = None) -> dict:
    cfg = _moved({"catalog_page_style": "regale", "page_styles": {"services": "kompakt"}})
    assert all(k in cfg for k in ("catalog_page_style", "page_styles", "page_blocks"))
    return {**cfg, **(extra or {})}


def _cfg(tenant):
    return Tenant.objects.values_list("site_config", flat=True).get(pk=tenant.pk)


def _without_legacy(cfg: dict) -> dict:
    return {k: v for k, v in cfg.items() if k not in LEGACY_TOP}


def test_without_flag_only_reports_and_deletes_nothing():
    """§10: команда без флага не удаляет."""
    before = _site()
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    for args in ((), ("--dry-run",)):
        out, error = _run(*args)
        assert error is None, out
        assert _cfg(tenant) == before
        assert not SiteConfigSnapshot.objects.filter(tenant=tenant).exists()
        assert tenant.schema_name in out
        assert "catalog_page_style" in out and "page_styles.services" in out
        assert "сняло бы ключей 2" in out


def test_apply_drops_transferred_keys_and_nothing_else():
    before = _site({"i18n": {"ru": {"hero_title": "Привет"}}, "hero_title": "Hallo"})
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    out, error = _run("--apply")
    assert error is None, out
    after = _cfg(tenant)
    assert not any(k in after for k in LEGACY_TOP)
    assert after == _without_legacy(before), "остальные байты настроек — как были"
    snap = SiteConfigSnapshot.objects.get(tenant=tenant, reason=REASON)
    assert snap.before["catalog_page_style"] == "regale"
    assert snap.before["page_styles"] == {"services": "kompakt"}
    assert "снято ключей 2" in out


def test_rerun_after_apply_is_a_noop():
    tenant = TenantFactory(site_config=_site())
    _run("--apply")
    after = _cfg(tenant)
    for args in (("--apply",), ()):
        out, error = _run(*args)
        assert error is None, out
        assert "ключей 0" in out
        assert _cfg(tenant) == after
    assert SiteConfigSnapshot.objects.filter(tenant=tenant).count() == 1


def test_key_without_rows_is_kept_and_reported():
    """Ключ ещё нужен: строк нет — данные не перенесены, удалять нельзя."""
    before = {**_moved({"page_styles": {"services": "kompakt"}}), "catalog_page_style": "regale"}
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    out, error = _run("--apply")
    after = _cfg(tenant)
    assert after["catalog_page_style"] == "regale", "непереносённое не теряем"
    assert "page_styles" not in after, "перенесённое снято"
    assert "НЕ ПЕРЕНЕСЕНО" in out and "catalog_page_style" in out
    assert error is not None and "не перенесено" in str(error)
    out, error = _run()
    assert error is not None and "НЕ ПЕРЕНЕСЕНО" in out, "и сухой прогон не молчит об остатке"


def test_promo_group_codes_string_and_dict():
    """Группа акций: мусорный код вид не задаёт — снимается; оси группы (`layout`) остаются."""
    layout = {"preset": "cols3"}
    before = {"promo_groups": {"Sale": {"style": "zzz", "layout": layout}, "Alt": "zzz"}}
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    out, error = _run("--apply")
    assert error is None, out
    assert _cfg(tenant) == {"promo_groups": {"Sale": {"layout": layout}}}


def test_failed_schema_rolls_back_and_others_continue():
    """Сбой посреди записи: у упавшей схемы ключи целы (одна транзакция), остальные сняты,
    в отчёте «✗», код ≠ 0."""
    before = _site()
    bad = TenantFactory(site_config=copy.deepcopy(before))
    good = TenantFactory(site_config=copy.deepcopy(before))
    create = SiteConfigSnapshot.objects.create

    def flaky(**kwargs):
        if kwargs["tenant"].pk == bad.pk:
            raise RuntimeError("диск полон")
        return create(**kwargs)

    with mock.patch.object(SiteConfigSnapshot.objects, "create", side_effect=flaky):
        out, error = _run("--apply")
    assert _cfg(bad) == before, "ни одного полуснятого ключа"
    assert _cfg(good) == _without_legacy(before)
    assert f"✗ {bad.schema_name}" in out and "RuntimeError" in out
    assert error is not None and bad.schema_name in str(error)
    assert good.schema_name not in str(error)


@pytest.mark.parametrize(
    "broken",
    [
        ["not", "a", "dict"],
        {"page_styles": "x"},
        {"page_styles": {"services": 5}},
        {"catalog_page_style": ["regale"]},
        {"site_defaults": "x"},
        {"site_defaults": {"category_page_style": 7}},
        {"promo_groups": 5},
        {"promo_groups": {"Sale": 5}},
        {"promo_groups": {"Sale": {"style": ["x"]}}},
    ],
)
def test_broken_record_is_a_cross_line_not_a_crash(broken):
    good_before = _site()
    bad = TenantFactory(site_config=copy.deepcopy(broken))
    good = TenantFactory(site_config=copy.deepcopy(good_before))
    out, error = _run("--apply")
    assert _cfg(bad) == broken, "непонятное не трогаем"
    assert _cfg(good) == _without_legacy(good_before), "остальные схемы идут дальше"
    assert f"✗ {bad.schema_name}" in out
    assert error is not None and bad.schema_name in str(error)


def test_draft_history_and_translation_layers_are_listed_not_touched():
    old = {"catalog_page_style": "regale"}
    extra = {
        "_draft": copy.deepcopy(old),
        "history": [{"config": copy.deepcopy(old)}, {"config": {"hero_title": "x"}}],
        "i18n": {"ru": {"promo_page_style": "kopfbild", "hero_title": "Привет"}},
    }
    before = _site(extra)
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    out, error = _run("--apply")
    assert error is None, out
    after = _cfg(tenant)
    assert after == _without_legacy(before)
    for key in extra:
        assert after[key] == extra[key], key
    line = next(row for row in out.splitlines() if "не тронуто" in row)
    assert tenant.schema_name in line
    assert "черновик: 1" in line and "история: 1" in line and "переводы ru: 1" in line


def test_inactive_tenant_is_skipped_with_a_mark():
    before = _site()
    tenant = TenantFactory(site_config=copy.deepcopy(before), is_active=False)
    out, error = _run("--apply")
    assert error is None, out
    assert _cfg(tenant) == before
    assert tenant.schema_name in out and "выключен" in out
    assert "пропущено выключенных 1" in out


def test_busy_row_is_reported_and_nonzero():
    before = _site()
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    busy = OperationalError("lock timeout")
    busy.__cause__ = psycopg.errors.LockNotAvailable()
    with mock.patch.object(pam, "_lock", side_effect=busy):
        out, error = _run("--apply")
    assert _cfg(tenant) == before
    assert "занят" in out and error is not None and "занято" in str(error)


def test_concurrent_save_is_recomputed_not_overwritten():
    """Кабинет сохранил настройки между расчётом и записью — пересчёт, чужая правка цела."""
    before = _site()
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    real = pam._lock
    calls = []

    def racing(model, pk):
        if not calls:
            Tenant.objects.filter(pk=pk).update(site_config={**before, "hero_title": "neu"})
        calls.append(pk)
        return real(model, pk)

    with mock.patch.object(pam, "_lock", side_effect=racing):
        out, error = _run("--apply")
    assert error is None, out
    assert _cfg(tenant) == {**_without_legacy(before), "hero_title": "neu"}


def test_undo_restores_the_keys_and_apply_can_run_again():
    before = _site()
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    _run("--apply")
    out, error = _run("--undo", "--schema", tenant.schema_name)
    assert error is None and "undone" in out, out
    assert _cfg(tenant) == before
    out, error = _run("--apply")
    assert error is None and _cfg(tenant) == _without_legacy(before)


def test_undo_refuses_when_settings_changed_since():
    tenant = TenantFactory(site_config=_site())
    _run("--apply")
    changed = {**_cfg(tenant), "hero_title": "neu"}
    Tenant.objects.filter(pk=tenant.pk).update(site_config=changed)
    out, error = _run("--undo")
    assert _cfg(tenant) == changed
    assert "changed" in out and error is not None


def test_flag_combinations_are_refused():
    for args in (("--apply", "--dry-run"), ("--undo", "--apply"), ("--schema", "public")):
        with pytest.raises(CommandError):
            call_command(CMD, *args, stdout=StringIO(), stderr=StringIO())
    with pytest.raises(CommandError, match="нет такого сайта"):
        call_command(CMD, "--schema", "nope", stdout=StringIO(), stderr=StringIO())


def test_legacy_keys_lists_only_codes():
    cfg = {
        "page_styles": {"services": "kompakt", "events": ""},
        "catalog_page_style": "",
        "promo_page_style": "kopfbild",
        "site_defaults": {"category_page_style": "navigator", "card": "x"},
        "promo_groups": {"A": "prospekt", "B": {"style": "prospekt"}, "C": {"layout": {}}},
    }
    assert pam.legacy_keys(cfg) == [
        ("page_styles", "services"),
        ("promo_page_style",),
        ("site_defaults", "category_page_style"),
        ("promo_groups", "A"),
        ("promo_groups", "B", "style"),
    ]
    assert pam.legacy_keys(None) == [] and pam.legacy_keys({}) == []


def test_flag_stays_and_deploy_does_not_run_the_command():
    """Л4: флаг `PAGE_LEGACY_READ` снимается ПОСЛЕ запуска команды владельцем; команда — ops,
    в `deploy.sh` не встраивается."""
    root = Path(dj_settings.BASE_DIR)
    assert "drop_legacy_page_keys" not in (root / "scripts" / "deploy.sh").read_text()
    base = (root / "config" / "settings" / "base.py").read_text()
    assert 'PAGE_LEGACY_READ = env.bool("PAGE_LEGACY_READ", default=False)' in base
    assert dj_settings.PAGE_LEGACY_READ is False
    with pam.legacy_view(False):
        assert pam.read_old("regale") == ""


@pytest.mark.parametrize("kit", ["aktionsmarkt", "clothing", "outlet", "pranasy"])
def test_demo_kits_lose_only_transferred_keys_and_keep_the_view(settings, kit):
    """Настоящие данные китов (свои шаблоны категорий, типы акций): после снятия остатка нет,
    вид всех поверхностей при чтении старых кодов тот же, повтор — 0."""
    from apps.core import page_axes_residue as par
    from apps.tenants import demo_kits

    settings.ROOT_URLCONF = "config.urls_tenant"
    tenant = TenantFactory(schema_name="public", slug=f"m7e{kit[:8]}", name="K")
    assert demo_kits.apply_kit(tenant, kit) is True
    before = _cfg(tenant)
    idx, promos = pam._drop_objects(tenant)
    with pam.legacy_view(True):
        want = par._views(before, idx, promos)
    got = pam.drop_tenant(tenant, apply=True)
    assert got.kept == [], kit
    after = _cfg(tenant)
    assert pam.legacy_keys(after) == []
    with pam.legacy_view(True):
        assert par._views(after, idx, promos) == want
    tenant.refresh_from_db()
    assert par.tenant_residue(tenant) == []
    assert pam.drop_tenant(tenant, apply=True).status == pam.DROP_NONE
