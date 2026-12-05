"""FB-31.7 B4 (FB-33 стопка 20 M7e): снять старые коды шаблонов страниц из настроек сайтов.

Старые ключи `site_config` (`page_styles`, `catalog_page_style`, `promo_page_style`,
`site_defaults.category_page_style | promo_group_style | promo_detail_style`,
`promo_groups[<тип>]` строкой и `promo_groups[<тип>].style`) с B3b никто не читает — вид держат
строки «Seitenaufbau». Команда их удаляет. Это удаление данных, поэтому:

* **ops владельца, не шаг `deploy.sh`**: запускать после бэкапа и сверки
  (`materialize_page_axes --residue` = 0);
* **без `--apply` — только отчёт** (то же самое — `--dry-run`): ничего не пишет;
* снимается только **перенесённое**: ключ уходит, если вид всех поверхностей с ним и без него
  один и тот же при чтении старых кодов (как при откате `PAGE_LEGACY_READ=1`). Иначе ключ
  остаётся — строка «НЕ ПЕРЕНЕСЕНО», код выхода ≠ 0;
* одна схема — одна транзакция под блокировкой строки сайта, общим писателем переносов
  (`config_migration.write_with_snapshot`) со снимком: `--undo` возвращает ключи, если
  настройки с тех пор не меняли. Сбой схемы — строка «✗», её ключи целы, остальные схемы
  идут дальше, код ≠ 0;
* битые настройки (не словарь, код не строкой) — «✗» по этой схеме, сайт не тронут;
* черновик (`_draft`), история версий (`history`) и слои переводов (`i18n`) не трогаются —
  называются в отчёте («не тронуто»); выключенные сайты (`is_active=False`) пропускаются с
  отметкой. Поля `Category.page_style` / `Promotion.page_style` команда не трогает.

Повтор — 0 ключей. Настройку `PAGE_LEGACY_READ` снимают ПОСЛЕ запуска команды владельцем.
"""

import logging

from django.core.management.base import BaseCommand, CommandError

from apps.core import page_axes_migration as pam
from apps.tenants.models import Tenant

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "FB-31.7 B4: снять старые коды шаблонов страниц (без --apply — только отчёт)"

    def add_arguments(self, parser):
        parser.add_argument("--schema", default="", help="один сайт (иначе все)")
        parser.add_argument("--apply", action="store_true", help="удалить (иначе только отчёт)")
        parser.add_argument(
            "--dry-run", action="store_true", help="только отчёт — так и по умолчанию"
        )
        parser.add_argument("--undo", action="store_true", help="откат последнего снятия")

    def handle(self, *args, **options):
        if options["schema"] == "public":
            raise CommandError("public — платформа, а не сайт бизнеса")
        if options["apply"] and options["dry_run"]:
            raise CommandError("--apply и --dry-run вместе не задаются")
        if options["undo"] and (options["apply"] or options["dry_run"]):
            raise CommandError("--undo не сочетается с --apply и --dry-run")
        tenants = Tenant.objects.exclude(schema_name="public").order_by("schema_name")
        if options["schema"]:
            tenants = tenants.filter(schema_name=options["schema"])
            if not tenants.exists():
                raise CommandError(f"нет такого сайта: {options['schema']}")
        tenants = tenants.only("pk", "schema_name", "is_active")
        if options["undo"]:
            return self._undo(tenants)
        return self._drop(tenants, apply=options["apply"])

    def _drop(self, tenants, *, apply: bool):
        schemas = keys = kept_keys = inactive = busy = gone = stale_cache = 0
        kept_sites: list[str] = []
        failed: list[str] = []
        for tenant in tenants:
            schemas += 1
            name = tenant.schema_name
            try:
                if not tenant.is_active:
                    inactive += 1
                    self.stdout.write(f"{name}: пропущен — сайт выключен, ключи не тронуты")
                    continue
                got = pam.drop_tenant(tenant, apply=apply)
            except Exception as exc:  # noqa: BLE001 — один сайт не останавливает остальные
                logger.exception("drop_legacy_page_keys: %s failed", name)
                failed.append(name)
                self.stderr.write(f"✗ {name}: {type(exc).__name__}: {exc} — сайт не тронут")
                continue
            if got.status == pam.BUSY:
                busy += 1
                self.stderr.write(f"✗ {name}: занят — ключи не тронуты, повторите команду")
                continue
            if got.status == pam.DROP_GONE:
                gone += 1
                self.stdout.write(f"{name}: сайт удалён во время прогона")
                continue
            if got.status in (pam.DROP_WOULD, pam.DROPPED):
                keys += len(got.dropped)
                verb = "снято" if got.status == pam.DROPPED else "сняло бы"
                self.stdout.write(f"{name}: {verb} {len(got.dropped)}: {', '.join(got.dropped)}")
            if got.kept:
                kept_keys += len(got.kept)
                kept_sites.append(name)
                self.stderr.write(
                    f"✗ {name}: НЕ ПЕРЕНЕСЕНО {len(got.kept)}: {', '.join(got.kept)} — "
                    "без ключа вид сменился бы, оставлено как есть"
                )
            if got.nested:
                self.stdout.write(f"{name}: не тронуто — {'; '.join(got.nested)}")
            if any(ok is False for ok in got.cache):
                stale_cache += 1
                self.stderr.write(f"{name}: кэш витрины не сброшен (ключи сняты)")
        label, verb = ("Снятие", "снято ключей") if apply else ("Проверка", "сняло бы ключей")
        self.stdout.write(
            f"{label}: схем {schemas}, {verb} {keys}, не перенесено {kept_keys} "
            f"(сайтов {len(kept_sites)}), пропущено выключенных {inactive}, занято {busy}, "
            f"исчезли {gone}, с ошибкой {len(failed)}, кэш не сброшен {stale_cache}"
        )
        problems = []
        if failed:
            problems.append(f"не обработаны сайты: {', '.join(failed)}")
        if kept_sites:
            problems.append(
                f"не перенесено ключей {kept_keys} у сайтов: {', '.join(kept_sites)} "
                "(сначала materialize_page_axes)"
            )
        if busy:
            problems.append(f"занято сайтов: {busy} — повторите команду")
        if stale_cache:
            problems.append(f"кэш витрины не сброшен у сайтов: {stale_cache}")
        if problems:
            raise CommandError("; ".join(problems))
        self.stdout.write(self.style.SUCCESS("Готово"))

    def _undo(self, tenants):
        done = changed = 0
        failed: list[str] = []
        for tenant in tenants:
            name = tenant.schema_name
            try:
                result = pam.drop_undo_tenant(tenant)
            except Exception as exc:  # noqa: BLE001 — один сайт не останавливает остальные
                logger.exception("drop_legacy_page_keys --undo: %s failed", name)
                failed.append(name)
                self.stderr.write(f"✗ {name}: {type(exc).__name__}: {exc}")
                continue
            if result == "undone":
                done += 1
                self.stdout.write(f"{name}: undone")
            elif result == "changed":
                changed += 1
                self.stderr.write(
                    f"✗ {name}: changed — настройки меняли после снятия, откат не выполнен"
                )
        self.stdout.write(f"Откат: сайтов возвращено {done}, не возвращено {changed}")
        problems = []
        if failed:
            problems.append(f"не обработаны сайты: {', '.join(failed)}")
        if changed:
            problems.append(f"настройки меняли после снятия у сайтов: {changed}")
        if problems:
            raise CommandError("; ".join(problems))
        self.stdout.write(self.style.SUCCESS("Готово"))
