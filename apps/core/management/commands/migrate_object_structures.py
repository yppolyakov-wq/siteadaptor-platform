"""FB-33 M6b3: перенос старых данных страниц объектов в свою структуру (план
`docs/fb33-m6-plan-2026-11-27.md` §8.1–§8.3).

Шаг `deploy.sh` [8] — последним из переносов, под `run_locked`. По всем схемам бизнеса (или
`--schema <имя>`; `public` и неизвестное имя — отказ): ядро `apps.core.structure_migration` —
одна схема за вызов, схема — сайт соединения. Здесь — обход схем, аргументы, сверка HTML
(`--verify-render`), вывод и код выхода.

    migrate_object_structures [--schema S] [--dry-run] [--verify-render N|all] [--max-seconds N]
    migrate_object_structures --residue     # остаток: что ещё читается старым путём
    migrate_object_structures --undo        # откат переноса (§8.3) — новым кодом ДО отката кода

Вывод и журнал — без текстов бизнеса: схема, вид, pk (у группы — md5 ключа), тип ошибки.
«Готово» — только если ни одна схема не упала и нет пропусков, занятых строк и остатка;
иначе код выхода ≠ 0 (деплой — `warn_step`). Упавшая схема не останавливает остальные.

Заметки (O2, 18c-5): незнакомая версия поля (`version`) — объект не читается и не правится как
задумано — код ≠ 0; `overcap`, `ghost`, `series`, `claimed` и пр. — о старых данных, которых
посетитель и так не видит (или о пропуске, уже названном), код выхода не меняют.

`--max-seconds N` (шаг деплоя): после срока объекты не начинаются — начатый доигрывает (своя
транзакция), прочие объекты схемы — `left`, следующие схемы — «не дошли»; код ≠ 0, повтор
берёт непернесённое (ревью O2 №3: и внутри схемы). 0 — без срока.
"""

from __future__ import annotations

import logging
import re
import sys
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from apps.core import object_structure as os_
from apps.core import structure_migration as sm
from apps.tenants.models import Tenant

logger = logging.getLogger(__name__)

#: сверка HTML по умолчанию — столько объектов на вид на сайт (§8.1 №4)
VERIFY_RENDER_DEFAULT = 3
#: заметки отчёта, которые держат код выхода ≠ 0 (прочие — сведения о старых данных)
FAILING_NOTES = ("version",)
#: маршрут детальной страницы вида (аргумент — pk)
_ROUTES = {
    "product": "storefront-product",
    "service": "storefront-service-detail",
    "stay": "storefront-unterkunft-unit",
    "event": "storefront-event",
    "promo": "storefront-promotion",
}


#: метка редактора «чей хост держит блоки» — у копии её нет вовсе (посетитель её не видит;
#: помощник рендера выравнивает только значение)
_PB_HOST_ATTR = re.compile(r'\s+data-pb-host="[^"]*"')
_SPACE = re.compile(r"\s+")


def _verify_limit(raw: str) -> int | None:
    """`N` (≥ 0) или `all` → None (все)."""
    if str(raw).strip().lower() == "all":
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise CommandError("--verify-render: число или all") from None
    if value < 0:
        raise CommandError("--verify-render: число ≥ 0 или all")
    return value


def _max_seconds(raw) -> int:
    """`--max-seconds`: целое ≥ 0 (0 — без срока)."""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise CommandError("--max-seconds: целое число секунд ≥ 0") from None
    if value < 0:
        raise CommandError("--max-seconds: целое число секунд ≥ 0")
    return value


def _object_path(r: os_.Ref, obj) -> str:
    """Адрес страницы объекта на витрине (в схеме тенанта)."""
    from django.urls import reverse

    from apps.core import page_axes_objects

    if r.kind == "category":
        return page_axes_objects.page_url("categories", obj.slug)
    if r.kind == "promo_group":
        return page_axes_objects.page_url("promo_groups", r.key)
    if r.kind == "tour":
        return reverse("storefront-tour", args=[obj.slug], urlconf="config.urls_tenant")
    if r.kind == "text":  # M6g1: своя страница — по слагу (`/<slug>/`)
        return reverse("storefront-content-page", args=[obj.slug], urlconf="config.urls_tenant")
    return reverse(_ROUTES[r.kind], args=[obj.pk], urlconf="config.urls_tenant")


def render_check(tenant):
    """`check(ref, obj, value) -> bool | None` для ядра: страница объекта до переноса и с
    копией `value` совпадает по HTML (помощник рендера `materialize_page_axes`: нормализует
    `data-pb-host`, токены форм, nonce). Каждый рендер — новый запрос без памяток прошлого.
    Страницы нет ни до, ни после (404 / ответ ≠ 200) — None: «не сверено», не «совпало»;
    есть только с одной стороны — расхождение (ревью №4).

    «После» — копия записывается системным входом писателя в транзакции, которая
    откатывается после рендера (подмены поля мимо писателя нет; строки сайта и объекта
    заблокированы только на время одного рендера; так и при `--dry-run`). Сбой рендера не
    глотается: ядро отличает занятость (busy) и сбой (`render_error`) от расхождения и не
    ставит им памятку (ревью №2).

    M6g1 G6: у рождённой (`born=True`) HTML «до» без её старых блоков — сверяется только «после»:
    ответ 200 и блоки копии (`data-sf-section="<id>"`) на странице, иначе исключение (ядро —
    `render_error`). Запись «после» — по отпечатку текущего значения поля (`base`). Страница
    анониму не отдаётся (не опубликована, 404) — None: «не сверено», копия пишется (G11)."""
    from django.http import Http404

    from apps.core import page_axes_migration

    render = page_axes_migration.renderer(tenant)

    def at(config, path):
        try:
            html = render.at(config, path)
        except Http404:
            return None  # как ответ ≠ 200 у помощника: страницы нет
        if html is None:
            return None
        # пробелы между тегами (пустые ветки шаблона) посетитель не видит
        return _SPACE.sub(" ", _PB_HOST_ATTR.sub("", html))

    def check(r: os_.Ref, obj, value: dict, *, born: bool = False) -> bool | None:
        path = _object_path(r, obj)
        config = sm._fresh_config(tenant)
        before = None if born else at(config, path)
        body = {k: v for k, v in value.items() if k not in os_.SYSTEM_KEYS}
        current = (
            type(obj)._base_manager.filter(pk=obj.pk).values_list("structure", flat=True).first()
            if obj is not None
            else None
        )
        base = os_.fingerprint(current if current is not None else {})
        with transaction.atomic():
            os_.write_system(r, body, caller="migrate", src="migrate", base=base)
            after = at(config, path)
            transaction.set_rollback(True)
        if born:
            if after is None:
                return None  # G11: страница снята с витрины — «не сверено», не сбой
            ids = [
                x["id"]
                for x in body.get("rows") or []
                if isinstance(x, dict) and x.get("id") and x.get("enabled", True)
            ]
            if any(f'data-sf-section="{bid}"' not in after for bid in ids):
                raise RuntimeError("born page: copy not rendered")
            return True
        if before is None and after is None:
            return None  # страницы нет (снят с витрины): сверять нечего — «не сверено»
        return before == after

    return check


class Command(BaseCommand):
    help = "FB-33 M6b3: перенести старые данные страниц объектов в их свою структуру"

    def add_arguments(self, parser):
        parser.add_argument("--schema", default="", help="одна схема бизнеса (иначе все)")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="тот же отчёт, без записи (сверка HTML --verify-render всё равно идёт: копия "
            "пишется в откатываемой транзакции под блокировкой сайта и строки объекта)",
        )
        parser.add_argument(
            "--residue",
            action="store_true",
            help="только остаток: что ещё читается старым путём (ничего не пишет)",
        )
        parser.add_argument(
            "--undo",
            action="store_true",
            help="откат: вернуть в {} то, что пометил перенос (до отката кода)",
        )
        parser.add_argument(
            "--verify-render",
            default=str(VERIFY_RENDER_DEFAULT),
            help=f"сверка HTML: N объектов на вид (по умолчанию {VERIFY_RENDER_DEFAULT}) или all",
        )
        parser.add_argument(
            "--max-seconds",
            default="0",
            help="срок шага: после него объекты и схемы не начинаются (код ≠ 0); 0 — без срока",
        )

    def handle(self, *args, **options):
        if options["residue"] and options["undo"]:
            raise CommandError("--residue и --undo вместе не бывают")
        verify = _verify_limit(options["verify_render"])
        budget = _max_seconds(options["max_seconds"])
        tenants = self._tenants(options["schema"])
        mode = "residue" if options["residue"] else "undo" if options["undo"] else "migrate"
        dry_run = bool(options["dry_run"]) and mode == "migrate"
        # прежнее состояние соединения — как было (тесты держат сайт в `connection.tenant`
        # при схеме public)
        before = (getattr(connection, "tenant", None), connection.schema_name)
        totals = {"schemas": 0, "own": 0, "inherit": 0, "undone": 0, "skipped": 0}
        problems: list[str] = []
        unreached: list[str] = []
        started = time.monotonic()
        try:
            for tenant in tenants:
                schema = tenant.schema_name
                if budget and time.monotonic() - started >= budget:
                    unreached.append(schema)
                    continue
                totals["schemas"] += 1
                deadline = started + budget if budget else None
                try:
                    connection.set_tenant(tenant)
                    report = self._run(mode, tenant, dry_run, verify, deadline)
                except Exception as exc:  # noqa: BLE001 — схема не роняет остальные (S-9)
                    # без `exc_info` и `str(exc)`: DETAIL базы несёт тексты бизнеса (Р3-S9)
                    logger.error("m6 migrate failed: %s schema=%s", type(exc).__name__, schema)
                    self.stderr.write(f"{schema} FAILED {type(exc).__name__}")
                    problems.append(schema)
                    continue
                for line in report.lines():
                    self.stdout.write(line)
                totals["own"] += sum(report.own.values())
                totals["inherit"] += sum(report.inherit.values())
                totals["undone"] += sum(report.undone.values())
                skipped = sum(len(v) for v in report.skipped.values())
                totals["skipped"] += skipped
                remaining = (
                    skipped
                    + sum(report.busy.values())
                    + sum(report.left.values())
                    + len(report.failed)
                    + len(report.residue)
                    + sum(len(report.notes.get(note, ())) for note in FAILING_NOTES)
                    # копии записаны, а кэш витрины не сброшен (`config_migration.bump`)
                    + int(bool(report.written and not report.dry_run and not report.bumped))
                )
                if remaining:
                    problems.append(schema)
        finally:
            prev_tenant, prev_schema = before
            if prev_tenant is not None and prev_schema == prev_tenant.schema_name:
                connection.set_tenant(prev_tenant)
            else:
                connection.set_schema_to_public()
                if prev_tenant is not None:
                    connection.tenant = prev_tenant
        self._summary(mode, dry_run, totals, problems)
        if unreached:
            self.stderr.write(
                f"НЕ ГОТОВО: срок {budget} с вышел, схем не дошли — {len(unreached)}: "
                + ", ".join(unreached)
            )
        if problems:
            self.stderr.write(
                f"НЕ ГОТОВО: схем с остатком, пропусками или сбоем — {len(problems)}: "
                + ", ".join(problems)
            )
        if problems or unreached:
            sys.exit(1)
        self.stdout.write(self.style.SUCCESS("Готово"))

    def _tenants(self, schema: str):
        tenants = Tenant.objects.exclude(schema_name="public").order_by("schema_name")
        if not schema:
            return list(tenants)
        if schema == "public":
            raise CommandError("public — платформа, а не сайт бизнеса")
        found = list(tenants.filter(schema_name=schema))
        if not found:
            raise CommandError("нет такой схемы бизнеса")
        return found

    def _run(self, mode: str, tenant, dry_run: bool, verify, deadline: float | None = None):
        if mode == "residue":
            return sm.residue_schema(tenant)
        if mode == "undo":
            return sm.undo_schema(tenant)
        check = render_check(tenant) if verify != 0 else None
        report = sm.migrate_schema(
            tenant, dry_run=dry_run, render_check=check, verify_render=verify, deadline=deadline
        )
        if dry_run:
            return report
        # M6b3.1 R3: перенос не говорит «Готово», если `--residue` (шаг deploy.sh после
        # переноса, план §8.2 — warn_step при остатке) скажет «НЕ ГОТОВО»
        busy, left = sum(report.busy.values()), sum(report.left.values())
        if busy or left:
            # занятые и не дошедшие — счётчики без ключей: по объектам остаток не сверить без
            # двойного счёта; код ≠ 0 уже держат сами `busy`/`left`. Ревью O2, круг 2 №3:
            # `left` у переноса — только срок шага, «заняты» ему не пишем
            parts = [f"{busy} заняты"] if busy else []
            parts += [f"{left} не дошли — срок"] if left else []
            self.stdout.write(
                f"{tenant.schema_name}: остаток не сверен: {', '.join(parts)} — повторить перенос"
            )
            return report
        try:
            residue = sm.residue_schema(tenant).residue
        except Exception as exc:  # noqa: BLE001 — перенос записан, его отчёт не теряем
            logger.error(
                "m6 residue after migrate failed: %s schema=%s",
                type(exc).__name__,
                tenant.schema_name,
            )
            report.failed.append(("-", "-", type(exc).__name__))
            return report
        # объекты, уже названные пропуском или сбоем, вторым остатком не повторяются
        named = {(kind, ident) for items in report.skipped.values() for kind, ident in items}
        named |= {(kind, ident) for kind, ident, _err in report.failed}
        report.residue += [row for row in residue if row[:2] not in named]
        return report

    def _summary(self, mode: str, dry_run: bool, totals: dict, problems: list) -> None:
        n = totals["schemas"]
        if mode == "residue":
            self.stdout.write(f"residue: {len(problems)} (схем {n})")
        elif mode == "undo":
            self.stdout.write(f"Откат: схем {n}, возвращено {totals['undone']}")
        else:
            label = "Проверка" if dry_run else "Перенос"
            self.stdout.write(
                f"{label}: схем {n}, своих {totals['own']}, наследует {totals['inherit']}, "
                f"пропущено {totals['skipped']}"
            )
