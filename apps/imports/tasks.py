"""Celery-задачи импорта: preview (dry-run) и run (запись).

Задачи выполняются ВНЕ tenant-контекста → вся работа с БД оборачивается в
schema_context(schema_name). Идемпотентность — через idempotent_task
(dedupe по dedupe_key). См. docs/references/patterns/csv-import-wizard.md.
"""

import logging

from django.db import DataError, IntegrityError, transaction
from django_tenants.utils import schema_context

from apps.core.jobs import idempotent_task
from apps.core.sale_locks import lock_for_sale

from .models import ImportJob, ImportRow
from .processors import get_processor
from .tabular import EXTRA_CELLS, apply_mapping, read_rows

BATCH_SIZE = 500
# 34e: пометка записанной строки (не ошибка, статус «ok»): немецкий текст изменён, а перевод
# прежний. На строке, а не счётчиком в памяти: повтор прерванного импорта разницы уже не видит.
I18N_LAGGED = "i18n_lagged"
# 34g: метка сопоставления колонок в `job.options` — по ней превью узнаёт, что его обогнали.
PREVIEW_MARK = "preview"
# Коды в `error_summary` — текст по ним даёт шаблон, подробности сбоя — в журнале.
PREVIEW_FAILED = "preview_failed"
RUN_FAILED = "run_failed"
logger = logging.getLogger(__name__)


def drop_source_file(job) -> bool:
    """P0-2: убрать загрузку клиента из общего /media/ (storage + поле). Best-effort:
    сбой хранилища не должен превратить УСПЕШНЫЙ импорт в failed — поле тогда
    остаётся заполненным, и `cleanup_import_files` доберёт файл позже. True —
    поле очищено (файла нет)."""
    if not job.source_file:
        return False
    name = job.source_file.name
    try:
        job.source_file.delete(save=False)
    except Exception:  # noqa: BLE001 — storage недоступен: импорт уже состоялся
        logger.warning("import %s: файл %s не удалён, повторит cleanup_import_files", job.pk, name)
        return False
    job.save(update_fields=["source_file", "updated_at"])
    return True


def _mark(job) -> str:
    return (job.options or {}).get(PREVIEW_MARK, "")


def _mark_failed(schema_name, job_id, code, mark=None):
    """Пометить job как failed кодом причины (best-effort). Вызывать из `except`: трассировка
    — в журнал, владельцу бизнеса её не показываем. `mark` — превью, которое упало: колонки
    уже сопоставили заново → задание ведёт новое превью, его не трогаем."""
    logger.exception("import %s (%s): %s", job_id, schema_name, code)
    try:
        with schema_context(schema_name), transaction.atomic():
            job = ImportJob.objects.select_for_update().filter(id=job_id).first()
            if job is not None and mark in (None, _mark(job)):
                job.status = "failed"
                job.error_summary = code
                job.save(update_fields=["status", "error_summary", "updated_at"])
    except Exception:  # noqa: BLE001 — не маскируем исходную ошибку падением here
        logger.exception("import %s (%s): not marked as failed", job_id, schema_name)


def _count_lagged(job) -> None:
    """Сколько товаров или акций с отставшим переводом — для итога импорта (по одному разу)."""
    marked = job.rows.filter(errors__contains=[I18N_LAGGED])
    count = marked.order_by().values("created_object_id").distinct().count()
    job.options = {**(job.options or {}), I18N_LAGGED: count}


def _row_errors(processor, raw, data) -> list[str]:
    if raw.get(EXTRA_CELLS):
        return ["more cells than columns"]
    return processor.validate(data)


def _write_row(processor, row, job, *, update_existing, match_field) -> bool:
    """Записать строку. False — строка негодна сейчас, что бы ни говорило превью: оно могло
    быть посчитано до выката, а родитель варианта — удалён после него (34e)."""
    data = apply_mapping(row.raw, job.column_mapping)
    errors = _row_errors(processor, row.raw, data)
    if errors:
        row.status, row.errors = "error", errors
        return False
    try:
        with transaction.atomic():  # 34g: отказ базы — ошибка строки, а не всей пачки
            obj = processor.create_or_update(
                data, update_existing=update_existing, match_field=match_field
            )
    except (DataError, IntegrityError):
        logger.exception("import %s: line %s refused by the database", job.pk, row.line_no)
        row.status, row.errors = "error", ["row could not be saved"]
        return False
    row.created_object_id = str(obj.pk)
    if getattr(obj, "import_i18n_lagged", False):
        row.errors = [I18N_LAGGED]
    return True


def _lock_batch(processor, batch, job, **how) -> None:
    """Строки пачки, которые двигает и продажа, — до записи и в её порядке (34-CR)."""
    promo_ids, targets = [], []
    for row in batch:
        promos, goods = processor.rows_to_lock(apply_mapping(row.raw, job.column_mapping), **how)
        promo_ids += promos
        targets += goods
    lock_for_sale(promo_ids, targets)


def _preview_row(processor, job, line_no, raw) -> ImportRow:
    errors = _row_errors(processor, raw, apply_mapping(raw, job.column_mapping))
    status = "error" if errors else "ok"
    return ImportRow(job=job, line_no=line_no, raw=raw, status=status, errors=errors)


@idempotent_task()
def preview_import(dedupe_key=None, schema_name=None, job_id=None):
    """Dry-run: прогнать все строки через validate() без записи в каталог.

    Строки задания подменяются в конце одной транзакцией (34g): превью, которое обогнали
    новое сопоставление или запуск, не пишет ничего, а два подряд не задваивают строки."""
    mark = None
    try:
        with schema_context(schema_name):
            job = ImportJob.objects.get(id=job_id)
            mark = _mark(job)
            processor = get_processor(job.resource_type)
            delimiter = (job.options or {}).get("delimiter")
            source = read_rows(job.source_file, delimiter_key=delimiter)
            rows = [_preview_row(processor, job, n, raw) for n, raw in enumerate(source, start=1)]

            with transaction.atomic():
                job = ImportJob.objects.select_for_update().get(id=job_id)
                if _mark(job) != mark or job.status in ("running", "completed"):
                    logger.info("import %s: preview overtaken, dropped", job_id)
                    return {"skipped": True, "reason": "overtaken"}
                job.rows.all().delete()
                ImportRow.objects.bulk_create(rows, batch_size=BATCH_SIZE)
                job.total_rows = len(rows)
                job.error_rows = sum(row.status == "error" for row in rows)
                job.ok_rows = job.total_rows - job.error_rows
                job.options = {k: v for k, v in (job.options or {}).items() if k != I18N_LAGGED}
                job.status = "previewed"
                job.save(
                    update_fields=[
                        "total_rows",
                        "ok_rows",
                        "error_rows",
                        "options",
                        "status",
                        "updated_at",
                    ]
                )
    except Exception:  # noqa: BLE001
        _mark_failed(schema_name, job_id, PREVIEW_FAILED, mark)
        raise


@idempotent_task()
def run_import(dedupe_key=None, schema_name=None, job_id=None, mark=None):
    """Запись валидных строк батчами (транзакция на батч).

    `mark` — сопоставление, чьё превью владелец видел, нажимая «Run import» (34g)."""
    try:
        with schema_context(schema_name):
            with transaction.atomic():
                job = ImportJob.objects.select_for_update().get(id=job_id)
                seen = mark is None or (mark == _mark(job) and job.status == "previewed")
                if job.status == "mapped" or not seen:  # колонки уже сопоставили заново
                    logger.info("import %s: run dropped, preview changed", job_id)
                    return {"skipped": True, "reason": "preview changed"}
                job.status = "running"
                job.processed_rows = 0
                job.save(update_fields=["status", "processed_rows", "updated_at"])
            processor = get_processor(job.resource_type)
            update_existing = bool(job.options.get("update_existing", False))
            match_field = (job.options or {}).get("match_field") or "sku"

            ok_rows = list(job.rows.filter(status="ok").order_by("line_no"))
            for start in range(0, len(ok_rows), BATCH_SIZE):
                batch = ok_rows[start : start + BATCH_SIZE]
                with transaction.atomic():
                    _lock_batch(
                        processor,
                        batch,
                        job,
                        update_existing=update_existing,
                        match_field=match_field,
                    )
                    written = sum(
                        _write_row(
                            processor,
                            row,
                            job,
                            update_existing=update_existing,
                            match_field=match_field,
                        )
                        for row in batch
                    )
                    ImportRow.objects.bulk_update(batch, ["created_object_id", "status", "errors"])
                    refused = len(batch) - written
                    job.processed_rows += written
                    job.ok_rows -= refused
                    job.error_rows += refused
                    _count_lagged(job)
                    job.save(
                        update_fields=[
                            "processed_rows",
                            "ok_rows",
                            "error_rows",
                            "options",
                            "updated_at",
                        ]
                    )

            job.status = "completed"
            job.save(update_fields=["status", "updated_at"])
            # P0-2: файл больше не нужен (строки уже в job.rows) — не держим
            # загрузку клиента в общем /media/ бессрочно. Статус записан ДО
            # удаления: сбой storage не откатывает состоявшийся импорт.
            drop_source_file(job)
    except Exception:  # noqa: BLE001
        _mark_failed(schema_name, job_id, RUN_FAILED)
        raise


@idempotent_task(soft_time_limit=600, time_limit=660)
def run_site_import(schema_name=None, run_id=None):
    """T-8.27: обход сайта клиента и черновик импорта. Сбой → failed (без текста ошибки
    в БД: только код — тело чужого ответа и URL с параметрами не храним)."""
    from .models import SiteImportRun
    from .site import service

    with schema_context(schema_name):
        run = SiteImportRun.objects.filter(pk=run_id).first()
        if run is None or run.status not in SiteImportRun.ACTIVE:
            return {"skipped": True}
        try:
            service.execute(run)
        except Exception as exc:  # noqa: BLE001 — прогон не должен зависнуть в crawling
            logger.warning("site import %s failed: %s", run_id, type(exc).__name__)
            SiteImportRun.objects.filter(pk=run.pk).update(
                status=SiteImportRun.STATUS_FAILED, error_code="internal"
            )
            return {"failed": True}
        return {"status": run.status}


@idempotent_task()
def fetch_site_import_images(schema_name=None, run_id=None):
    """T-8.27c: фото применённых позиций после коммита (сеть — не в транзакции)."""
    from .models import SiteImportRun
    from .site import apply

    with schema_context(schema_name):
        run = SiteImportRun.objects.filter(pk=run_id).first()
        if run is None:
            return {"skipped": True}
        return {"saved": apply.fetch_images(run)}
