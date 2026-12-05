"""FB-31.7 B4 (FB-33 стопка 20 M7e): снять старые коды шаблонов страниц из настроек сайтов.

Старые ключи `site_config` (`page_styles`, `catalog_page_style`, `promo_page_style`,
`site_defaults.category_page_style | promo_group_style | promo_detail_style`,
`promo_groups[<тип>]` строкой и `promo_groups[<тип>].style`) с B3b никто не читает — вид держат
строки «Seitenaufbau». Команда их удаляет. Это удаление данных, поэтому:

* **ops владельца, не шаг `deploy.sh`**: запускать после бэкапа и сверки
  (`materialize_page_axes --residue` = 0), под общим замком деплоя:
  `python manage.py run_locked drop_legacy_page_keys --apply`;
* **без `--apply` — только отчёт** (то же самое — `--dry-run`): ничего не пишет;
* снимается только **перенесённое**: ключ уходит, если вид всех поверхностей с ним и без него
  один и тот же при чтении старых кодов (как при откате `PAGE_LEGACY_READ=1`). Иначе ключ
  остаётся — строка «НЕ ПЕРЕНЕСЕНО», код выхода ≠ 0;
* ключ группы акций **со своей структурой** не снимается — «ждёт 18d-1» (шаблон группы без
  хоста перенос M6 не перевёл, стопка 23); это ожидаемо, код 0, итог «Готово, ждут 18d-1: N»;
* ключ группы **без акций** (не встроенной, без своей структуры) перенос не переносит —
  строка «группа без акций — решить вручную», ключ цел, код ≠ 0;
* снятый ключ, который вид не задавал (недопустимый код, группа сверх потолка), помечен
  «снято (не читалось)»;
* одна схема — одна транзакция под блокировкой строки сайта, общим писателем переносов
  (`config_migration.write_with_snapshot`) со снимком и обязательным событием аудита
  `tenant.site_config_cleanup` (сбой журнала — откат схемы). Сбой схемы — строка «✗», её
  ключи целы, остальные схемы идут дальше, код ≠ 0. Кэш витрины сбрасывается после коммита;
  не сбросился — строка «✗», код ≠ 0;
* битые настройки (не словарь, код не строкой) — «✗» по этой схеме, сайт не тронут;
* черновик (`_draft`), история версий (`history`) и слои переводов (`i18n`) не трогаются —
  называются в отчёте («не тронуто»), битые из них считаются в итоге. Выключенные сайты
  обрабатываются так же, как включённые. Поля `Category.page_style` / `Promotion.page_style`
  команда не трогает.

Побочные эффекты: открытые черновики сайтов получат разовый `DraftConflict` (настройки
сменились под ними). Пересев демо, публикация старого черновика или восстановление версии из
истории могут вернуть ключи — **повтор команды безопасен** (снимет перенесённое снова; без
ключей — 0).

`--undo` возвращает ключи последнего снятия. Окно отката — **до первого сохранения сайта**:
после него — «changed» с id снимка `SiteConfigSnapshot`; восстановление вручную из снимка или
из бэкапа. Порядок откатов: сначала `drop_legacy_page_keys --undo`, затем (если нужно
вернуть старое чтение) `materialize_page_axes --undo` при `PAGE_LEGACY_READ=1`.

Повтор — 0 ключей. Настройку `PAGE_LEGACY_READ` снимают ПОСЛЕ запуска команды владельцем.
"""

import logging

from django.core.management.base import BaseCommand, CommandError
from django.db import OperationalError

from apps.core import config_migration as _cm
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
        tenants = tenants.only("pk", "schema_name")
        if options["undo"]:
            return self._undo(tenants, one=bool(options["schema"]))
        return self._drop(tenants, apply=options["apply"])

    def _drop(self, tenants, *, apply: bool):
        schemas = keys = kept_keys = busy = raced = gone = stale_cache = 0
        waiting = orphan_keys = nested_broken = 0
        kept_sites: list[str] = []
        orphan_sites: list[str] = []
        failed: list[str] = []
        for tenant in tenants:
            schemas += 1
            name = tenant.schema_name
            try:
                got = pam.drop_tenant(tenant, apply=apply)
            except pam.BrokenConfig as exc:  # ожидаемая форма отказа — без трассы
                logger.warning("drop_legacy_page_keys: %s broken config: %s", name, exc)
                failed.append(name)
                self.stderr.write(f"✗ {name}: настройки битые: {exc} — сайт не тронут")
                continue
            except Exception as exc:  # noqa: BLE001 — один сайт не останавливает остальные
                logger.exception("drop_legacy_page_keys: %s failed", name)
                failed.append(name)
                self.stderr.write(
                    f"✗ {name}: {type(exc).__name__}: {exc} — транзакция схемы откатилась, "
                    "ключи не сняты"
                )
                continue
            if got.status == pam.DROP_GONE:
                gone += 1
                self.stdout.write(f"{name}: сайт удалён во время прогона")
                continue
            if got.status == pam.BUSY:
                busy += 1
                self.stderr.write(f"✗ {name}: занят — ключи не тронуты, повторите команду")
            elif got.status == pam.RACED:
                raced += 1
                self.stderr.write(
                    f"✗ {name}: настройки или объекты менялись во время прогона — ключи не "
                    "тронуты, повторите команду"
                )
            elif got.status in (pam.DROP_WOULD, pam.DROPPED):
                keys += len(got.dropped)
                verb = "снято" if got.status == pam.DROPPED else "сняло бы"
                self.stdout.write(f"{name}: {verb} {len(got.dropped)}: {', '.join(got.dropped)}")
                if got.unread:
                    self.stdout.write(
                        f"{name}: {verb} (не читалось) {len(got.unread)}: {', '.join(got.unread)}"
                    )
            if got.kept:
                kept_keys += len(got.kept)
                kept_sites.append(name)
                self.stderr.write(
                    f"✗ {name}: НЕ ПЕРЕНЕСЕНО {len(got.kept)}: {', '.join(got.kept)} — "
                    "без ключа вид сменился бы, оставлено как есть"
                )
            if got.orphans:
                orphan_keys += len(got.orphans)
                orphan_sites.append(name)
                self.stderr.write(
                    f"✗ {name}: группа без акций — решить вручную {len(got.orphans)}: "
                    f"{', '.join(got.orphans)} (перенос такие группы не переносит; ключ цел)"
                )
            if got.waiting:
                waiting += len(got.waiting)
                self.stdout.write(
                    f"{name}: ждёт 18d-1 {len(got.waiting)}: {', '.join(got.waiting)} — группа "
                    "со своей структурой, шаблон группы ещё не перенесён; ключ цел"
                )
            if got.nested:
                nested_broken += sum(1 for n in got.nested if n.endswith(pam.NESTED_BROKEN))
                self.stdout.write(f"{name}: не тронуто — {'; '.join(got.nested)}")
            if any(ok is False for ok in got.cache):
                stale_cache += 1
                self.stderr.write(f"✗ {name}: кэш витрины не сброшен (ключи сняты)")
        label, verb = ("Снятие", "снято ключей") if apply else ("Проверка", "сняло бы ключей")
        self.stdout.write(
            f"{label}: схем {schemas}, {verb} {keys}, не перенесено {kept_keys} "
            f"(сайтов {len(kept_sites)}), групп без акций {orphan_keys}, ждут 18d-1 {waiting}, "
            f"занято {busy}, менялись во время прогона {raced}, исчезли {gone}, "
            f"с ошибкой {len(failed)}, битых копий {nested_broken}, кэш не сброшен {stale_cache}"
        )
        problems = []
        if failed:
            problems.append(f"не обработаны сайты: {', '.join(failed)}")
        if kept_sites:
            problems.append(
                f"не перенесено ключей {kept_keys} у сайтов: {', '.join(kept_sites)} "
                "(сначала materialize_page_axes)"
            )
        if orphan_sites:
            problems.append(
                f"групп без акций {orphan_keys} у сайтов: {', '.join(orphan_sites)} — решить "
                "вручную (снять шаблон группы в кабинете или завести акцию группы)"
            )
        if busy:
            problems.append(f"занято сайтов: {busy} — повторите команду")
        if raced:
            problems.append(f"менялись во время прогона сайтов: {raced} — повторите команду")
        if stale_cache:
            problems.append(f"кэш витрины не сброшен у сайтов: {stale_cache}")
        if problems:
            raise CommandError("; ".join(problems))
        done = f"Готово, ждут 18d-1: {waiting}" if waiting else "Готово"
        self.stdout.write(self.style.SUCCESS(done))

    def _undo(self, tenants, *, one: bool):
        done = changed = nothing = busy = 0
        failed: list[str] = []
        for tenant in tenants:
            name = tenant.schema_name
            try:
                result = pam.drop_undo_tenant(tenant)
            except OperationalError as exc:
                if not _cm.is_lock_timeout(exc):
                    logger.exception("drop_legacy_page_keys --undo: %s failed", name)
                    failed.append(name)
                    self.stderr.write(f"✗ {name}: {type(exc).__name__}: {exc}")
                    continue
                busy += 1
                self.stderr.write(f"✗ {name}: занят — откат не выполнен, повторите команду")
                continue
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
                snap = pam.drop_snapshot_id(tenant)
                self.stderr.write(
                    f"✗ {name}: changed — настройки меняли после снятия, откат не выполнен; "
                    f"восстановить вручную из снимка SiteConfigSnapshot {snap} или из бэкапа"
                )
            else:
                nothing += 1
        self.stdout.write(
            f"Откат: сайтов возвращено {done}, не возвращено {changed}, "
            f"нечего откатывать {nothing}, занято {busy}"
        )
        problems = []
        if failed:
            problems.append(f"не обработаны сайты: {', '.join(failed)}")
        if changed:
            problems.append(f"настройки меняли после снятия у сайтов: {changed}")
        if busy:
            problems.append(f"занято сайтов: {busy} — повторите команду")
        if one and nothing:
            problems.append("нечего откатывать: снятий у этого сайта нет")
        if problems:
            raise CommandError("; ".join(problems))
        self.stdout.write(self.style.SUCCESS("Готово"))
