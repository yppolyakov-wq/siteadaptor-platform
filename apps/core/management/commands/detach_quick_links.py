"""FB-33 M2c-2: «Быстрые ссылки» из баннера главной — в отдельный блок (шаг `deploy.sh`).

По всем сайтам (или --schema). Набор-ссылки → блок «Schnellzugriff» сразу после баннера
(у «Bento» — скрытым); форма дат → секция «Suche»; топ услуг → секция или список из трёх.
Перед записью — снимок настроек в базе; `--undo` возвращает его, если настройки с тех пор не
меняли. Повтор — 0 изменений. Сбой одного сайта не останавливает остальные.
Порядок (M2c-4): в `deploy.sh` перенос идёт ДО подъёма нового web и до `materialize_page_axes`;
откаты — в обратном порядке: сначала `materialize_page_axes --undo`, затем этот.

M2c-4 (2026-11-20): витрина ключ `hero_widget` больше не читает. На чистых данных перенос —
0 изменений (ловит копии баз со старым ключом). `--undo` вернул бы ключ, которого витрина не
видит, — плитки пропали бы; поэтому откат только с `--force` и только вместе с откатом кода.
"""

import logging

from django.core.management.base import BaseCommand, CommandError

from apps.core import object_structure
from apps.core import quick_links_migration as qlm
from apps.tenants.models import Tenant

logger = logging.getLogger(__name__)

UNDO_WARNING = (
    "ВНИМАНИЕ: после M2c-4 витрина ключ hero_widget не читает — откат вернёт ключ, а блок "
    "«Schnellzugriff» снимет: плитки пропадут. Откатывать только вместе с откатом кода "
    "(--undo --force)."
)


#: старый ключ виджета баннера (M2c-4 его никто не читает)
LEGACY_KEY = "hero_widget"


def _stale(value) -> bool:
    rows = value.get("rows") if isinstance(value, dict) else None
    return any(
        isinstance(r, dict) and isinstance(r.get("data"), dict) and LEGACY_KEY in r["data"]
        for r in rows or ()
    )


def patch_copies(tenant, *, dry_run: bool = False):
    """FB-33 M6b2 (§5.2a, §6.2 Б): своих структур страниц (`object_structure.walk`) перенос
    не касается — блок «Schnellzugriff» в копию не добавляется (это расширение); старый ключ
    `hero_widget` в данных блоков копии только снимается, через
    `patch_system(caller="quick_links")` (сужение; команда деплоя — пачками по
    `MIGRATE_BATCH`, занятые копии — в `remaining`, M6c2a).
    → (найдено копий, `Patched` | None при `--dry-run` или когда найти нечего)."""
    from django_tenants.utils import tenant_context

    with tenant_context(tenant):
        refs = [r for r, value in object_structure.walk(live=True) if _stale(value)]
        if dry_run or not refs:
            return len(refs), None

        def transform(copy: dict):
            if not _stale(copy):
                return None
            rows = [
                {**r, "data": {k: v for k, v in r["data"].items() if k != LEGACY_KEY}}
                if _stale({"rows": [r]})
                else r
                for r in copy["rows"]
            ]
            return {**copy, "rows": rows}

        return len(refs), object_structure.patch_system(refs, transform, caller="quick_links")


class Command(BaseCommand):
    help = "FB-33 M2c: плитки баннера главной -> отдельный блок «Schnellzugriff»"

    def add_arguments(self, parser):
        parser.add_argument("--schema", default="", help="один сайт (иначе все)")
        parser.add_argument("--dry-run", action="store_true", help="только отчёт, без записи")
        parser.add_argument("--undo", action="store_true", help="откат последнего переноса")
        parser.add_argument(
            "--force",
            action="store_true",
            help="с --undo: откатить, хотя витрина ключ уже не читает (вместе с откатом кода)",
        )
        parser.add_argument(
            "--residue", action="store_true", help="у скольких сайтов ещё остался hero_widget"
        )

    def handle(self, *args, **options):
        if options["schema"] == "public":
            raise CommandError("public — платформа, а не сайт бизнеса")
        if options["force"] and not options["undo"]:
            raise CommandError("--force — только вместе с --undo")
        if options["undo"] and options["dry_run"]:
            raise CommandError("--undo не поддерживает --dry-run")
        if options["undo"]:
            self.stderr.write(UNDO_WARNING)  # и с --force: откат без отката кода теряет плитки
            if not options["force"]:
                raise CommandError("--undo без --force не выполняется (см. предупреждение выше)")
        tenants = Tenant.objects.exclude(schema_name="public").order_by("schema_name")
        if options["schema"]:
            tenants = tenants.filter(schema_name=options["schema"])
            if not tenants.exists():
                raise CommandError(f"нет такого сайта: {options['schema']}")
        if options["residue"]:
            self._residue(tenants)
            return
        done = skipped = busy = nothing = broken = busy_copies = 0
        failed = []
        for tenant in tenants.only("pk", "schema_name"):
            try:
                if options["undo"]:
                    result = qlm.undo_tenant(tenant)
                    if result == "undone":
                        done += 1
                        self.stdout.write(f"{tenant.schema_name}: undone")
                    elif result == "none":
                        nothing += 1
                    elif result == "changed":
                        skipped += 1
                        self.stderr.write(
                            f"{tenant.schema_name}: changed — настройки меняли после переноса, "
                            "откат не выполнен"
                        )
                    continue
                # ревью SF-MEDIUM: сбой копий не отменяет основной перенос плиток
                try:
                    found, got = patch_copies(tenant, dry_run=options["dry_run"])
                except Exception as exc:  # noqa: BLE001 — основной перенос идёт дальше
                    logger.exception("detach_quick_links: %s copies failed", tenant.schema_name)
                    failed.append(f"{tenant.schema_name} (копии: {type(exc).__name__})")
                    self.stderr.write(f"{tenant.schema_name}: ОШИБКА копий {type(exc).__name__}")
                    found, got = 0, None
                if found:
                    self.stdout.write(
                        f"{tenant.schema_name}: своих структур с hero_widget {found}"
                        + (
                            f", снято {got.done}, пропущено {got.skipped}, занято "
                            f"{len(got.remaining)}, исчезли {got.gone}"
                            if got
                            else ""
                        )
                    )
                    if got:
                        busy_copies += len(got.remaining)
                    if got and got.skipped_refs:
                        self.stdout.write(
                            f"{tenant.schema_name}: пропущены копии: "
                            + object_structure.describe_refs(got.skipped_refs)
                        )
                    if got and got.skipped:
                        broken += got.skipped
                        logger.warning(
                            "detach_quick_links: %s — %d copies skipped (broken)",
                            tenant.schema_name,
                            got.skipped,
                        )
                result = qlm.apply_tenant(tenant, dry_run=options["dry_run"])
                if result.action.startswith("skip:"):
                    skipped += 1
                    logger.warning(
                        "detach_quick_links: %s skipped (%s)", tenant.schema_name, result.action
                    )
                    self.stderr.write(
                        f"{tenant.schema_name}: ПРОПУЩЕНО ({result.action[5:]}) — оставлено как есть"
                    )
                elif result.action == qlm.BUSY:
                    busy += 1
                    self.stderr.write(f"{tenant.schema_name}: занят — повтор на следующем деплое")
                elif result.changed:
                    done += 1
                    verb = "would-move" if options["dry_run"] else "moved"
                    self.stdout.write(f"{tenant.schema_name}: {verb} ({result.action})")
            except Exception as exc:  # noqa: BLE001 — один сайт не останавливает остальные
                logger.exception("detach_quick_links: %s failed", tenant.schema_name)
                failed.append(tenant.schema_name)
                self.stderr.write(f"{tenant.schema_name}: ОШИБКА {type(exc).__name__}: {exc}")
        label = "Откат" if options["undo"] else ("Проверка" if options["dry_run"] else "Перенос")
        self.stdout.write(
            f"{label}: сайтов {'изменилось бы' if options['dry_run'] else 'изменено'} {done}, "
            f"пропущено {skipped}, занято {busy}"
            + (f", нечего откатывать {nothing}" if options["undo"] else "")
        )
        if failed:
            raise CommandError(f"не обработаны сайты: {', '.join(failed)}")
        if broken:
            # ревью SF-HIGH: битая копия осталась со старым ключом — код ≠ 0 (WARN шага деплоя)
            raise CommandError(f"битых копий: {broken} — чинить вручную")
        if busy_copies:
            # M6c2a: копия, занятая соседней транзакцией (`SKIP LOCKED`), со старым ключом
            raise CommandError(f"занято копий: {busy_copies} — повторите команду")
        if skipped and not options["undo"]:
            # пропущенный сайт остался со старым ключом, а витрина его не читает (M2c-4) —
            # плиток там нет; код ≠ 0, чтобы шаг деплоя показал WARN
            raise CommandError(f"пропущено сайтов: {skipped} — плитки на них не показаны")
        self.stdout.write(self.style.SUCCESS("Готово"))

    def _residue(self, tenants):
        """Сколько сайтов ещё со старым ключом — в настройках или в своих структурах страниц
        (копиях; та же проверка «устарело», что у переноса). Остаток или сбой чтения → код ≠ 0
        (шаг деплоя печатает WARN): витрина ключ не читает, плиток у таких сайтов нет."""
        left, broken = [], []
        for tenant in tenants.only("pk", "schema_name", "site_config"):
            try:
                found, _got = patch_copies(tenant, dry_run=True)
                if qlm.residue(tenant) or found:
                    left.append(tenant.schema_name)
            except Exception:  # noqa: BLE001 — один сайт не роняет проверку остальных
                logger.exception("detach_quick_links --residue: %s failed", tenant.schema_name)
                broken.append(tenant.schema_name)
        for name in left:
            self.stderr.write(f"{name}: ОСТАТОК hero_widget")
        for name in broken:
            self.stderr.write(f"{name}: ОШИБКА чтения настроек")
        self.stdout.write(f"quick_links residue: {len(left)}")
        if left or broken:
            raise CommandError(
                f"остаток {len(left)}, не проверено {len(broken)} — запустите detach_quick_links"
            )
