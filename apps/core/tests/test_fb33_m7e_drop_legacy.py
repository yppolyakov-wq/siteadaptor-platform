"""FB-33 стопка 20 M7e (FB-31.7 B4): команда `drop_legacy_page_keys` — снять старые ключи
шаблонов страниц из `site_config` (план `docs/fb33-stack20-plan-2026-12-02.md` §2 Л4, §10).

Замки: без `--apply` — только отчёт; снимается только перенесённое (вид с ключом и без него
один и тот же), остальное — «НЕ ПЕРЕНЕСЕНО» и код ≠ 0; повтор — 0; одна схема — одна
транзакция под блокировкой конфига (сбой схемы не оставляет полуснятых ключей и не роняет
остальных); битая запись — строка «✗» по этой схеме; черновик, история версий и слои
переводов не трогаются и названы в отчёте; выключенный сайт обрабатывается как включённый; флаг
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


def test_inactive_tenant_is_processed_like_any_other():
    """Ревью M7e №4: критерий «перенесено» от активности не зависит — перенос и `--undo`
    ходят по выключенным сайтам, снятие тоже."""
    before = _site()
    tenant = TenantFactory(site_config=copy.deepcopy(before), is_active=False)
    out, error = _run("--apply")
    assert error is None, out
    assert _cfg(tenant) == _without_legacy(before)
    assert "выключен" not in out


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
        want = par.views(before, idx, promos)
    got = pam.drop_tenant(tenant, apply=True)
    assert got.kept == [], kit
    after = _cfg(tenant)
    assert pam.legacy_keys(after) == []
    with pam.legacy_view(True):
        assert par.views(after, idx, promos) == want
    tenant.refresh_from_db()
    assert par.tenant_residue(tenant) == []
    assert pam.drop_tenant(tenant, apply=True).status == pam.DROP_NONE


# ───────── ревью M7e (django, database, silent-failure) ─────────


def _group_page(key: str, structure=None):
    from apps.promotions.models import PromoGroupPage
    from apps.tenants import siteconfig

    return PromoGroupPage.objects.create(
        key=key, host=siteconfig.promo_group_host(key), structure=structure or {"v": 1}
    )


def _broken_tx(**kwargs):
    """Как `mark_for_rollback_on_error` в `Model.save`: ошибка БД помечает транзакцию."""
    from django.db import DatabaseError, transaction

    transaction.set_rollback(True)
    raise DatabaseError("x")


def test_audit_failure_rolls_back_loudly_not_silently():
    """№1: сбой записи события аудита — откат всей схемы, строка «✗», код ≠ 0 (а не тихий
    ROLLBACK с отчётом «снято» и «Готово»)."""
    from django.db import DatabaseError

    from apps.audit.models import AuditEvent

    before = _site()
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    with mock.patch.object(AuditEvent.objects, "create", side_effect=DatabaseError("x")):
        out, error = _run("--apply")
    assert _cfg(tenant) == before, "ключи целы"
    assert f"✗ {tenant.schema_name}" in out
    assert error is not None and tenant.schema_name in str(error)
    assert "снято ключей 2" not in out


def test_broken_transaction_is_not_reported_as_dropped():
    """№1: транзакция помечена к откату (ошибка БД внутри, пойманная ниже) — не «снято»."""
    from apps.audit.models import AuditEvent

    before = _site()
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    got = None
    with mock.patch.object(AuditEvent.objects, "create", side_effect=_broken_tx):
        with pytest.raises(Exception):  # noqa: B017,PT011 — любая, но не тихий успех
            got = pam.drop_tenant(tenant, apply=True)
    assert got is None
    assert _cfg(tenant) == before


def test_materialize_report_matches_the_base_when_the_audit_fails(caplog):
    """№1 в переносе, после 32-CR: журнал пишет под своей точкой сохранения — его сбой не
    откатывает перенос. Отчёт не расходится с базой: «перенесено» — и запись (со снимком для
    отката) действительно лежит в базе, а сбой журнала — в логе, не молча."""
    from apps.audit.models import AuditEvent
    from apps.tenants.models import SiteConfigSnapshot

    raw = {"catalog_page_style": "regale"}
    tenant = TenantFactory(site_config=copy.deepcopy(raw))
    with mock.patch.object(pam, "renderer", return_value=lambda *a, **k: ""):
        with mock.patch.object(AuditEvent.objects, "create", side_effect=_broken_tx) as create:
            report = pam.apply_tenant(tenant)
    assert create.called and report.changed
    assert _cfg(tenant) != raw and "page_blocks" in _cfg(tenant)
    assert SiteConfigSnapshot.objects.filter(tenant=tenant, reason=pam.REASON).count() == 1
    assert "audit_event failed: tenant.updated" in caplog.text


@pytest.mark.parametrize("sender", ["Tenant", "SiteConfigSnapshot"])
def test_materialize_swallowed_db_error_is_not_silent(sender):
    """№1 в переносе: ошибка базы, проглоченная НЕ журналом (приёмник сигнала), помечает
    транзакцию к откату — исключение наружу (команда пишет «ОШИБКА»), сайт не тронут. Ошибка
    на последнем запросе (снимок) раньше давала тихий ROLLBACK с отчётом «перенесено»."""
    from django.db.models.signals import post_save

    from apps.tenants import models

    def swallow(**kwargs):
        try:
            _broken_tx()
        except Exception:  # noqa: BLE001,S110 — ровно этот класс ошибки и проверяем
            pass

    raw = {"catalog_page_style": "regale"}
    tenant = TenantFactory(site_config=copy.deepcopy(raw))
    model = getattr(models, sender)
    post_save.connect(swallow, sender=model)
    try:
        with mock.patch.object(pam, "renderer", return_value=lambda *a, **k: ""):
            with pytest.raises(Exception):  # noqa: B017,PT011 — любая, но не тихий успех
                pam.apply_tenant(tenant)
    finally:
        post_save.disconnect(swallow, sender=model)
    assert _cfg(tenant) == raw


def _code_rows(code: str) -> list:
    """Общие строки страниц групп, записанные по коду шаблона `code`."""
    from apps.core import page_parts as pp
    from apps.promotions import promo_parts

    surface = promo_parts.PROMO_GROUP
    return pp.rows_with(surface, [], pp.from_code(surface, code), explicit=True)


def test_group_with_own_structure_drops_its_key_after_18d1():
    """№2, после 18d-1 (стопка 23, срез 23d; прежде — `…keeps_its_key_waiting_for_18d1`): строки
    «ждёт 18d-1» и итога «Готово, ждут 18d-1: N» больше нет. Ревью 23d HIGH-1: ключ группы со
    своей структурой снимается, только если вид её страницы уже совпадает со старым (здесь —
    «наследует», общие строки групп записаны по коду); вид типа (`layout`) цел; `--undo`
    возвращает ключ. Кода в строках нет — ключ цел, своя строка отчёта, код ≠ 0 (у группы с
    акциями; без акций — «группа без акций», ревью-2 23d MEDIUM-2)."""
    groups = {"Sale": {"style": "magazin", "layout": {"preset": "cols3"}}}
    bare = TenantFactory(site_config={"promo_groups": copy.deepcopy(groups)})
    _group_page("Sale")
    sale = _promo(group="Sale")
    out, error = _run("--apply", "--schema", bare.schema_name)
    assert _cfg(bare) == {"promo_groups": groups}, out
    row = next(r for r in out.splitlines() if "шаблон группы не в строках её страницы" in r)
    assert "promo_groups.Sale.style" in row and "ключ цел" in row
    assert error is not None and "18d-1" not in out
    sale.delete()
    bare.delete()

    before = {"page_blocks": {"promo_group": _code_rows("magazin")}, "promo_groups": groups}
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    before = _cfg(tenant)
    out, error = _run("--apply")
    assert error is None, out
    assert _cfg(tenant) == {**before, "promo_groups": {"Sale": {"layout": {"preset": "cols3"}}}}
    assert "снято 1: promo_groups.Sale.style" in out
    assert "18d-1" not in out
    assert out.rstrip().endswith("Готово")
    out, error = _run("--undo")
    assert error is None, out
    assert _cfg(tenant) == before


def test_group_without_promotions_is_a_manual_decision_not_untransferred():
    """№3 и ревью-2 №3: группа без акций (стиль есть, акций нет) — перенос такие не переносит
    (`orphan:`), а экран типов акций её не показывает: без флага ключ цел, код ≠ 0 и подсказка
    «повторите с `--drop-orphans`»; с флагом — снята под тем же снимком, `--undo` возвращает."""
    before = {"promo_groups": {"Weg": {"style": "magazin"}}}
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    out, error = _run("--apply")
    assert _cfg(tenant) == before
    assert "группа без акций" in out and "promo_groups.Weg.style" in out
    assert "НЕ ПЕРЕНЕСЕНО" not in out
    assert error is not None and "materialize_page_axes" not in str(error)
    assert "решить вручную" in str(error) and "--drop-orphans" in str(error)
    assert "в кабинете" not in str(error), "в кабинете такой группы не видно"

    out, error = _run("--drop-orphans")
    assert error is None, out
    assert "сняло бы (группа без акций) 1: promo_groups.Weg.style" in out
    assert _cfg(tenant) == before

    out, error = _run("--apply", "--drop-orphans")
    assert error is None, out
    assert pam.legacy_keys(_cfg(tenant)) == []
    assert SiteConfigSnapshot.objects.filter(tenant=tenant, reason=REASON).count() == 1
    out, error = _run("--undo")
    assert error is None, out
    assert _cfg(tenant) == before


def _promo(**kw):
    from apps.promotions.tests.factories import PromotionFactory

    return PromotionFactory(**kw)


def test_drop_orphans_takes_only_orphans_not_live_groups_or_live_builtin_types():
    """Ревью-3 №1: охват `--drop-orphans` — только сироты. Живая группа с непереносимым стилем —
    «НЕ ПЕРЕНЕСЕНО»; встроенный тип с живой акцией (`sys:reservation`) перенос не поддерживает —
    своя строка без подсказки про `materialize_page_axes`; группа со своей структурой, чей код
    в строки страницы не записан, — ключ цел, строка «шаблон группы не в строках её страницы»
    (ревью 23d HIGH-1; прежде — «ждёт 18d-1»); снимается только группа без акций — в том числе
    со своей структурой без кода в строках («Leer», ревью-2 23d MEDIUM-2); код ≠ 0."""
    before = {
        "promo_groups": {
            "Live": {"style": "magazin"},
            "sys:reservation": {"style": "magazin"},
            "Sale": {"style": "magazin"},
            "Leer": {"style": "magazin"},
            "Weg": {"style": "magazin"},
        }
    }
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    _promo(group="Live", promo_type="reservation")
    _promo(group="Sale", promo_type="reservation")
    _group_page("Sale")
    _group_page("Leer")
    out, error = _run("--apply", "--drop-orphans")
    groups = _cfg(tenant)["promo_groups"]
    assert set(groups) == {"Live", "sys:reservation", "Sale"}, out
    assert groups["Live"] == groups["sys:reservation"] == groups["Sale"] == {"style": "magazin"}
    rows = next(r for r in out.splitlines() if "шаблон группы не в строках её страницы" in r)
    assert "promo_groups.Sale.style" in rows and "Weg" not in rows and "Live" not in rows
    assert "Leer" not in rows
    kept = next(r for r in out.splitlines() if "НЕ ПЕРЕНЕСЕНО" in r)
    assert "promo_groups.Live.style" in kept and "sys:reservation" not in kept
    builtin = next(r for r in out.splitlines() if "встроенный тип" in r)
    assert "promo_groups.sys:reservation.style" in builtin
    assert "materialize_page_axes" not in builtin
    assert "18d-1" not in out
    dropped = next(r for r in out.splitlines() if ": снято 2:" in r)
    assert "promo_groups.Sale.style" not in dropped and "promo_groups.Weg.style" in dropped
    assert "promo_groups.Leer.style" in dropped
    orphans = next(r for r in out.splitlines() if "снято (группа без акций) 2:" in r)
    assert "promo_groups.Weg.style" in orphans and "promo_groups.Leer.style" in orphans
    assert error is not None and "встроенный тип" in str(error)


def test_builtin_type_without_its_promotions_is_an_orphan_like_in_the_migration():
    """Ревью-3 №2: стиль встроенного типа без акций этого типа перенос считает сиротой
    (`orphan:sys:mystery`) — у снятия то же: «группа без акций», с `--drop-orphans` снят
    (а не «НЕ ПЕРЕНЕСЕНО» с тупиковой подсказкой «сначала materialize_page_axes»)."""
    from apps.core import page_axes_objects as pao

    _promo(group="Live", promo_type="reservation")
    raw = {"promo_groups": {"sys:mystery": {"style": "magazin"}, "Live": {"style": "magazin"}}}
    moved, report = pam.migrate(raw, objects=pao.build_index())
    assert "promo_groups:orphan:sys:mystery" in report.notes, report
    assert not any(n.endswith("orphan:Live") for n in report.notes)
    assert report.surfaces and pam.legacy_keys(moved)
    tenant = TenantFactory(site_config=copy.deepcopy(moved))

    out, error = _run("--apply")
    assert "НЕ ПЕРЕНЕСЕНО" not in out and "встроенный тип" not in out
    line = next(r for r in out.splitlines() if "группа без акций" in r)
    assert "promo_groups.sys:mystery.style" in line
    assert error is not None and "materialize_page_axes" not in str(error)
    assert "sys:mystery" in _cfg(tenant)["promo_groups"]

    out, error = _run("--apply", "--drop-orphans")
    assert error is None, out
    assert "снято (группа без акций) 1: promo_groups.sys:mystery.style" in out
    assert pam.legacy_keys(_cfg(tenant)) == []


def test_undo_with_nothing_to_undo_is_counted_and_schema_refuses():
    """№5: «нечего откатывать» — счётчиком в итоге; с `--schema` — ошибка."""
    tenant = TenantFactory(site_config=_site())
    out, error = _run("--undo")
    assert error is None, out
    assert "нечего откатывать 1" in out
    out, error = _run("--undo", "--schema", tenant.schema_name)
    assert error is not None and "нечего откатывать" in str(error)


def _command_doc() -> str:
    from apps.core.management.commands import drop_legacy_page_keys as cmd

    return cmd.__doc__ or ""


def test_undo_changed_names_the_snapshot_and_the_way_back():
    """№6: «changed» — id снимка и путь восстановления (вручную из снимка или из бэкапа)."""
    tenant = TenantFactory(site_config=_site())
    _run("--apply")
    snap = SiteConfigSnapshot.objects.get(tenant=tenant, reason=REASON)
    Tenant.objects.filter(pk=tenant.pk).update(site_config={**_cfg(tenant), "hero_title": "n"})
    out, error = _run("--undo")
    assert error is not None
    assert f"SiteConfigSnapshot {snap.pk}" in out and "бэкап" in out
    assert "до первого сохранения сайта" in _command_doc()


def _fail_snapshot_for(pk):
    create = SiteConfigSnapshot.objects.create

    def run(**kwargs):
        if kwargs["tenant"].pk == pk:
            raise RuntimeError("x")
        return create(**kwargs)

    return run


def test_cache_bump_runs_once_after_commit_and_not_on_rollback(
    django_capture_on_commit_callbacks,
):
    """№7: сброс кэша — один раз на схему после коммита; при откате не вызывается."""
    tenant = TenantFactory(site_config=_site())
    with mock.patch("apps.core.config_migration.bump", return_value=True) as bump:
        with django_capture_on_commit_callbacks(execute=True):
            out, error = _run("--apply")
    assert error is None, out
    assert [c.args for c in bump.call_args_list] == [(tenant.schema_name,)]

    other = TenantFactory(site_config=_site())
    with mock.patch("apps.core.config_migration.bump", return_value=True) as bump:
        with mock.patch.object(
            SiteConfigSnapshot.objects, "create", side_effect=_fail_snapshot_for(other.pk)
        ):
            with django_capture_on_commit_callbacks(execute=True):
                _run("--apply", "--schema", other.schema_name)
    assert bump.call_args_list == []


def test_cache_bump_failure_is_a_cross_line_and_nonzero(django_capture_on_commit_callbacks):
    """№7: сброс кэша не удался — строка с «✗», код ≠ 0 (ключи сняты)."""
    tenant = TenantFactory(site_config=_site())
    with mock.patch("apps.core.config_migration.bump", return_value=False):
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            got = pam.drop_tenant(tenant, apply=True)
    assert callbacks and got.cache == [False]
    out, err = StringIO(), StringIO()
    with mock.patch.object(pam, "drop_tenant", return_value=got):
        with pytest.raises(CommandError, match="кэш"):
            call_command(CMD, "--apply", stdout=out, stderr=err)
    assert f"✗ {tenant.schema_name}: кэш витрины не сброшен" in err.getvalue()


def test_audit_event_is_written_with_the_dropped_keys():
    """№7: событие `tenant.site_config_cleanup` с ключами; `tenant.updated` не пишется."""
    from apps.audit.models import AuditEvent

    tenant = TenantFactory(site_config=_site())
    AuditEvent.objects.all().delete()
    _run("--apply")
    event = AuditEvent.objects.get(action="tenant.site_config_cleanup")
    assert event.resource_id == str(tenant.pk)
    assert sorted(event.context["keys"]) == ["catalog_page_style", "page_styles.services"]
    assert not AuditEvent.objects.filter(action="tenant.updated").exists()


def test_site_row_is_locked_for_update():
    """№7: запись под блокировкой строки сайта."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    tenant = TenantFactory(site_config=_site())
    with CaptureQueriesContext(connection) as ctx:
        pam.drop_tenant(tenant, apply=True)
    assert any("FOR UPDATE" in q["sql"] for q in ctx.captured_queries)


def test_single_list_of_legacy_site_keys():
    """№8: один список старых ключей уровня сайта, одна функция видов."""
    from apps.core import page_axes_residue as par

    assert not hasattr(pam, "_SITE_CODE_KEYS") and not hasattr(pam, "_SITE_DEFAULT_CODE_KEYS")
    assert par.SITE_KEYS is pam.SITE_KEYS and par.SITE_DEFAULT_KEYS is pam.SITE_DEFAULT_KEYS
    assert callable(getattr(par, "views", None)) and not hasattr(par, "_views")


def test_undo_busy_row_says_retry():
    """№9: `--undo` на занятой строке — «занят — повторите», а не сырой OperationalError."""
    tenant = TenantFactory(site_config=_site())
    _run("--apply")
    busy = OperationalError("lock timeout")
    busy.__cause__ = psycopg.errors.LockNotAvailable()
    with mock.patch.object(pam, "_lock", side_effect=busy):
        out, error = _run("--undo")
    assert "занят" in out and "OperationalError" not in out
    assert error is not None and tenant.schema_name in out


def _commit_tenant(prefix: str):
    """Тенант для тестов с настоящим коммитом (`transaction=True`): соединение — на public."""
    from django.db import connection

    connection.set_schema_to_public()
    return TenantFactory(slug=prefix, site_config=_site())


@pytest.mark.django_db(transaction=True)
def test_cache_bump_exception_under_real_commit_is_a_cross_line():
    """Ревью-2 №1 (вместо текстового замка `robust=True`): колбэк сброса кэша бросает
    исключение (под `robust=True` Django его глотает, `cache` пуст) — не успех: «✗ … кэш»,
    код ≠ 0, ключи сняты."""
    tenant = _commit_tenant("m7ec")
    with mock.patch("apps.core.config_migration.bump", side_effect=RuntimeError("redis")):
        out, error = _run("--apply")
    assert f"✗ {tenant.schema_name}: кэш витрины не сброшен" in out
    assert error is not None and "кэш" in str(error)
    assert not any(k in _cfg(tenant) for k in LEGACY_TOP)


@pytest.mark.django_db(transaction=True)
def test_real_commit_is_dropped_and_missing_commit_is_rolled_back():
    """Ревью-2 №2а: настоящий коммит — DROPPED, кэш сброшен один раз; колбэков коммита не было
    (`on_commit` подменён) — `DropRolledBack`, в отчёте «✗», код ≠ 0.

    Вторая половина моделирует состояние, недостижимое в autocommit (вне блока `atomic` коммит
    после записи есть всегда, колбэки ставятся): это защита на случай, когда снятие вызвано
    внутри чужой транзакции, которая коммит не провела."""
    from django.db import transaction

    tenant = _commit_tenant("m7ed")
    with mock.patch("apps.core.config_migration.bump", return_value=True):
        got = pam.drop_tenant(tenant, apply=True)
    assert got.status == pam.DROPPED and got.cache == [True]

    other = _commit_tenant("m7ee")
    with mock.patch.object(transaction, "on_commit", lambda *a, **k: None):
        with pytest.raises(pam.DropRolledBack):
            pam.drop_tenant(other, apply=True)
    Tenant.objects.filter(pk=other.pk).update(site_config=_site())
    with mock.patch.object(transaction, "on_commit", lambda *a, **k: None):
        out, error = _run("--apply", "--schema", other.schema_name)
    assert f"✗ {other.schema_name}" in out and "DropRolledBack" in out
    assert error is not None


def test_rollback_mark_without_exception_is_not_dropped():
    """Ревью-2 №2б: журнал только помечает транзакцию к откату (`set_rollback(True)`), не
    бросая исключения, — снятие не выдаётся за успех: исключение, настройки целы."""
    from django.db import transaction

    before = _site()
    tenant = TenantFactory(site_config=copy.deepcopy(before))

    def mark_only(**kwargs):
        transaction.set_rollback(True)

    with mock.patch("apps.audit.services.audit_event", side_effect=mark_only):
        with pytest.raises(pam.DropRolledBack):
            pam.drop_tenant(tenant, apply=True)
    assert _cfg(tenant) == before
    assert not SiteConfigSnapshot.objects.filter(tenant=tenant).exists()


def test_undo_snapshot_lookup_failure_does_not_stop_the_undo():
    """Ревью-2 №4: id снимка не прочитался — «снимок: не прочитан», откат остальных идёт."""
    from django.db import DatabaseError

    tenant = TenantFactory(site_config=_site())
    _run("--apply")
    Tenant.objects.filter(pk=tenant.pk).update(site_config={**_cfg(tenant), "hero_title": "n"})
    with mock.patch.object(pam, "drop_snapshot_id", side_effect=DatabaseError("x")):
        out, error = _run("--undo")
    assert "снимок: не прочитан" in out
    assert error is not None and "настройки меняли" in str(error)


def test_dry_run_failure_does_not_claim_a_rollback():
    """Ревью-2 №5: сбой в сухом прогоне — «ошибка расчёта, ничего не записано», без слов про
    откат транзакции (её не было)."""
    TenantFactory(site_config=_site())
    with mock.patch.object(pam, "drop_plan", side_effect=RuntimeError("x")):
        out, _error = _run()
    assert "ошибка расчёта, ничего не записано" in out
    assert "транзакция схемы откатилась" not in out
    with mock.patch.object(pam, "drop_plan", side_effect=RuntimeError("x")):
        out, _error = _run("--apply")
    assert "транзакция схемы откатилась" in out


def test_drop_touched_is_built_from_site_keys_and_residue_has_no_all():
    """Ревью-2 №8: тронутые ключи снятия — из одного списка; `__all__` у сверки снят."""
    from apps.core import page_axes_residue as par

    assert pam.DROP_TOUCHED == (*pam.SITE_KEYS, "site_defaults", "promo_groups")
    assert not hasattr(par, "__all__")


def test_docs_name_the_18d1_rerun():
    """Ревью-2 №6: после 18d-1 (стопка 23) команду запустить ещё раз; снятие флага при
    «ждут 18d-1» безопасно — и в докстринге команды, и у настройки."""
    doc = _command_doc()
    base = Path(dj_settings.BASE_DIR, "config", "settings", "base.py").read_text()
    for text in (doc, base):
        assert "18d-1" in text and "ещё раз" in text


def test_three_races_are_raced_not_busy_and_keep_the_report():
    """№11: сверка трижды не сошлась — RACED («менялись во время прогона»), `kept` в отчёте."""
    before = {**_site(), "promo_page_style": "kopfbild"}
    TenantFactory(site_config=copy.deepcopy(before))
    with mock.patch.object(pam._cm, "write_with_snapshot", return_value=None):
        out, error = _run("--apply")
    assert "менялись во время прогона" in out
    assert "promo_page_style" in out, "НЕ ПЕРЕНЕСЕНО не теряется"
    assert error is not None


def test_raced_outcome_keeps_kept_and_nested():
    before = {**_site({"_draft": {"catalog_page_style": "regale"}}), "promo_page_style": "kopfbild"}
    tenant = TenantFactory(site_config=copy.deepcopy(before))
    with mock.patch.object(pam._cm, "write_with_snapshot", return_value=None):
        got = pam.drop_tenant(tenant, apply=True)
    assert got.status == getattr(pam, "RACED", "raced")
    assert got.kept == ["promo_page_style"] and got.nested


def test_empty_non_dict_section_is_empty_not_broken():
    """№12: пустая не-словарная запись (`[]`, `""`) — пусто, а не «битая»."""
    assert pam.legacy_keys({"page_styles": [], "promo_groups": "", "site_defaults": []}) == []


def test_broken_config_is_a_warning_and_nested_broken_is_counted(caplog):
    """№13: битые настройки — WARNING без трассы; битые вложенные копии — счётчик в итоге."""
    import logging

    TenantFactory(site_config={"page_styles": "x"})
    TenantFactory(site_config=_site({"_draft": {"page_styles": "x"}}))
    with caplog.at_level(logging.WARNING):
        out, error = _run("--apply")
    rows = [r for r in caplog.records if "drop_legacy_page_keys" in r.getMessage()]
    assert rows and all(r.levelno == logging.WARNING and not r.exc_info for r in rows)
    assert "битых копий 1" in out


def test_dropped_keys_that_set_no_view_are_marked_unread():
    """№13: снятый ключ, который вид не задавал (недопустимый код) — «снято (не читалось)»."""
    TenantFactory(site_config={**_site(), "promo_groups": {"Alt": "zzz"}})
    out, error = _run("--apply")
    assert error is None, out
    line = next((r for r in out.splitlines() if "не читалось" in r), "")
    assert "promo_groups.Alt" in line and "catalog_page_style" not in line


#: №14: что сидер китов ещё пишет старыми ключами (roadmap `20-m7e-kits`): пересев этих
#: китов возвращает ключ — повтор команды его снимает (перенесено, вид тот же)
KIT_LEGACY: dict[str, list[str]] = {
    "clothing": ["site_defaults.category_page_style"],
    "outlet": ["site_defaults.category_page_style"],
}


@pytest.mark.parametrize("kit", ["aktionsmarkt", "clothing", "outlet", "pranasy"])
def test_fresh_demo_kit_seeds_no_legacy_keys(settings, kit):
    """№14: свежий кит после сида — без старых ключей (иначе пересев демо вернёт их)."""
    from apps.tenants import demo_kits

    settings.ROOT_URLCONF = "config.urls_tenant"
    tenant = TenantFactory(schema_name="public", slug=f"m7f{kit[:8]}", name="K")
    assert demo_kits.apply_kit(tenant, kit) is True
    got = [pam.key_label(p) for p in pam.legacy_keys(_cfg(tenant))]
    assert got == KIT_LEGACY.get(kit, []), got


def test_command_doc_names_the_undo_order_and_safe_repeat():
    """№15: порядок откатов, запуск через run_locked, DraftConflict, повтор безопасен."""
    doc = _command_doc()
    for needle in (
        "drop_legacy_page_keys --undo",
        "materialize_page_axes --undo",
        "PAGE_LEGACY_READ=1",
        "run_locked drop_legacy_page_keys --apply",
        "DraftConflict",
        "повтор команды безопасен",
    ):
        assert needle in doc, needle
