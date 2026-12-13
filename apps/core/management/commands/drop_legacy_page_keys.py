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
* ключ группы акций **со своей структурой** (18d-1, стопка 23) снимается, если вид её
  страницы уже совпадает со старым — тем, что показывал её шаблон (перенос M6 с 18d-1 пишет
  шаблон группы в строки копии). Иначе (отметка старше 18d-1: код в строки не записан) —
  строка «шаблон группы не в строках её страницы», ключ цел, код ≠ 0: перенести вручную в
  «Seitenaufbau» или решить владельцу. Решено («страница — как в строках») — `--drop-marked`
  снимает такие ключи вместе с перенесёнными под тем же снимком (в отчёте — «снято (шаблон
  группы не в строках — решено)», `--undo` их возвращает, сухой прогон — «сняло бы (…)»);
  страница группы не меняется. Без флага — как было. Группу без акций флаг не снимает
  (`--drop-orphans`). Группа с отметкой свой `style` не читает, поэтому
  общая сверка о ней молчит — её вид сверяется отдельно, только по строкам (старые коды сайта
  не читаются, какой бы ни была настройка `PAGE_LEGACY_READ`: исход один и тот же);
* ключ группы **без акций** (как у переноса — `orphan:`, в т.ч. встроенный тип `sys:*` без
  акций этого типа; со своей структурой — если её шаблон не в строках её страницы: вручную
  переносить нечем) перенос не переносит, а экран типов акций такую
  группу не показывает — строка «группа без акций — решить вручную», ключ цел, код ≠ 0;
  `--drop-orphans` снимает такие ключи вместе с перенесёнными под тем же снимком (в отчёте —
  «снято (группа без акций)», `--undo` их возвращает): при `PAGE_LEGACY_READ=0` этот стиль
  посетитель уже не видит;
* ключ **встроенного типа с акциями** (`sys:*`) перенос не поддерживает — строка «встроенный
  тип — перенос не поддерживает (B3)», ключ цел, код ≠ 0 (roadmap `20-m7e-sys-style`);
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

Внутри чужой внешней транзакции (`atomic` вокруг вызова) снятие — «снято» до её коммита, сброс
кэша отложен до него; сама команда так не запускается.

После выката стопки 23 (18d-1: шаблон группы без хоста перенос M6 пишет в строки копии) команду
запустить ещё раз — она снимет ключи групп со своей структурой, которые до 18d-1 оставались
в отчёте строкой «ждёт 18d-1», если вид страницы группы уже совпадает со старым; иначе —
строка «шаблон группы не в строках её страницы», ключ цел, код ≠ 0. Группы со своей
структурой свой `style` не читают, а вид их страницы команда сверяет только по строкам,
поэтому порядок с `PAGE_LEGACY_READ` для них не важен.

`--undo` возвращает ключи последнего снятия. Окно отката — **до первого сохранения сайта**:
после него — «changed» с id снимка `SiteConfigSnapshot`; восстановление вручную из снимка или
из бэкапа. Порядок откатов: сначала `drop_legacy_page_keys --undo`, затем (если нужно
вернуть старое чтение) `materialize_page_axes --undo` при `PAGE_LEGACY_READ=1`. Откат переноса
своих структур `migrate_object_structures --undo` после снятия такую копию не откатывает: объект
остаётся со своей копией, в отчёте — заметка `lh_mismatch` (старые данные страницы уже не те,
что при переносе), остальные объекты откатываются — сначала `drop_legacy_page_keys --undo`.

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
        parser.add_argument(
            "--drop-orphans",
            action="store_true",
            help="снять и шаблоны групп без акций (их не видно в кабинете)",
        )
        parser.add_argument(
            "--drop-marked",
            action="store_true",
            help=(
                "снять и шаблоны помеченных групп, чей код не в строках её страницы "
                "(решено владельцем: страница — как в строках)"
            ),
        )

    def handle(self, *args, **options):
        if options["schema"] == "public":
            raise CommandError("public — платформа, а не сайт бизнеса")
        if options["apply"] and options["dry_run"]:
            raise CommandError("--apply и --dry-run вместе не задаются")
        if options["undo"] and (
            options["apply"]
            or options["dry_run"]
            or options["drop_orphans"]
            or options["drop_marked"]
        ):
            raise CommandError(
                "--undo не сочетается с --apply, --dry-run, --drop-orphans и --drop-marked"
            )
        tenants = Tenant.objects.exclude(schema_name="public").order_by("schema_name")
        if options["schema"]:
            tenants = tenants.filter(schema_name=options["schema"])
            if not tenants.exists():
                raise CommandError(f"нет такого сайта: {options['schema']}")
        tenants = tenants.only("pk", "schema_name")
        if options["undo"]:
            return self._undo(tenants, one=bool(options["schema"]))
        return self._drop(
            tenants,
            apply=options["apply"],
            drop_orphans=options["drop_orphans"],
            drop_marked=options["drop_marked"],
        )

    def _drop(self, tenants, *, apply: bool, drop_orphans: bool, drop_marked: bool = False):
        schemas = keys = kept_keys = busy = raced = gone = stale_cache = 0
        orphan_keys = builtin_keys = nested_broken = row_keys = decided_keys = 0
        kept_sites: list[str] = []
        orphan_sites: list[str] = []
        builtin_sites: list[str] = []
        row_sites: list[str] = []
        failed: list[str] = []
        for tenant in tenants:
            schemas += 1
            name = tenant.schema_name
            try:
                got = pam.drop_tenant(
                    tenant, apply=apply, drop_orphans=drop_orphans, drop_marked=drop_marked
                )
            except pam.BrokenConfig as exc:  # ожидаемая форма отказа — без трассы
                logger.warning("drop_legacy_page_keys: %s broken config: %s", name, exc)
                failed.append(name)
                self.stderr.write(f"✗ {name}: настройки битые: {exc} — сайт не тронут")
                continue
            except Exception as exc:  # noqa: BLE001 — один сайт не останавливает остальные
                logger.exception("drop_legacy_page_keys: %s failed", name)
                failed.append(name)
                tail = (
                    "транзакция схемы откатилась, ключи не сняты"
                    if apply
                    else "ошибка расчёта, ничего не записано"
                )
                self.stderr.write(f"✗ {name}: {type(exc).__name__}: {exc} — {tail}")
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
                if got.dropped_orphans:
                    self.stdout.write(
                        f"{name}: {verb} (группа без акций) {len(got.dropped_orphans)}: "
                        f"{', '.join(got.dropped_orphans)}"
                    )
                if got.dropped_marked:
                    decided_keys += len(got.dropped_marked)
                    self.stdout.write(
                        f"{name}: {verb} (шаблон группы не в строках — решено) "
                        f"{len(got.dropped_marked)}: {', '.join(got.dropped_marked)}"
                    )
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
            if got.builtin:
                builtin_keys += len(got.builtin)
                builtin_sites.append(name)
                self.stderr.write(
                    f"✗ {name}: встроенный тип — перенос не поддерживает (B3) "
                    f"{len(got.builtin)}: {', '.join(got.builtin)} — ключ цел"
                )
            if got.not_in_rows:
                row_keys += len(got.not_in_rows)
                row_sites.append(name)
                self.stderr.write(
                    f"✗ {name}: шаблон группы не в строках её страницы: "
                    f"{', '.join(got.not_in_rows)} — ключ цел; перенести вручную в "
                    "«Seitenaufbau» или решить владельцу"
                )
            if got.nested:
                nested_broken += sum(1 for n in got.nested if n.endswith(pam.NESTED_BROKEN))
                self.stdout.write(f"{name}: не тронуто — {'; '.join(got.nested)}")
            # ревью-2 №1: пустой `cache` при «снято» (колбэк упал под robust=True) — тоже сбой;
            # отложенный до коммита внешней транзакции (`deferred`) — нет
            deferred = got.deferred and not got.cache
            if got.status == pam.DROPPED and got.cache != [True] and not deferred:
                stale_cache += 1
                self.stderr.write(f"✗ {name}: кэш витрины не сброшен (ключи сняты)")
        label, verb = ("Снятие", "снято ключей") if apply else ("Проверка", "сняло бы ключей")
        self.stdout.write(
            f"{label}: схем {schemas}, {verb} {keys} (по решению {decided_keys}), не перенесено {kept_keys} "
            f"(сайтов {len(kept_sites)}), групп без акций {orphan_keys}, встроенных типов "
            f"{builtin_keys}, шаблон группы не в строках {row_keys}, "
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
                "вручную: завести акцию группы или повторите с --drop-orphans (при "
                "PAGE_LEGACY_READ=0 посетитель этот стиль уже не видит)"
            )
        if builtin_sites:
            problems.append(
                f"встроенный тип — перенос не поддерживает (B3), ключей {builtin_keys} у "
                f"сайтов: {', '.join(builtin_sites)} — ключ цел, ждёт переноса встроенных типов"
            )
        if row_sites:
            problems.append(
                f"шаблон группы не в строках её страницы, ключей {row_keys} у сайтов: "
                f"{', '.join(row_sites)} — ключ цел; перенести вручную в «Seitenaufbau» или "
                "решить владельцу; решено — повторите с --drop-marked (страница останется "
                "такой, как в строках)"
            )
        if busy:
            problems.append(f"занято сайтов: {busy} — повторите команду")
        if raced:
            problems.append(f"менялись во время прогона сайтов: {raced} — повторите команду")
        if stale_cache:
            problems.append(f"кэш витрины не сброшен у сайтов: {stale_cache}")
        if problems:
            raise CommandError("; ".join(problems))
        self.stdout.write(self.style.SUCCESS("Готово"))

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
                try:
                    where = f"из снимка SiteConfigSnapshot {pam.drop_snapshot_id(tenant)}"
                except Exception:  # noqa: BLE001 — ошибка БД не обрывает откат остальных
                    logger.exception("drop_legacy_page_keys --undo: %s snapshot lookup", name)
                    where = "из снимка (снимок: не прочитан)"
                self.stderr.write(
                    f"✗ {name}: changed — настройки меняли после снятия, откат не выполнен; "
                    f"восстановить вручную {where} или из бэкапа"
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
