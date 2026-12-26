"""Celery-задачи импорта: preview (dry-run) и run (запись).

Задачи выполняются ВНЕ tenant-контекста → вся работа с БД оборачивается в
schema_context(schema_name). Идемпотентность — через idempotent_task
(dedupe по dedupe_key). См. docs/references/patterns/csv-import-wizard.md.
"""

import logging
import traceback

from django.db import transaction
from django_tenants.utils import schema_context

from apps.core.jobs import idempotent_task
from apps.core.sale_locks import lock_for_sale

from .models import ImportJob, ImportRow
from .processors import get_processor
from .tabular import apply_mapping, read_rows

BATCH_SIZE = 500
# 34e: пометка записанной строки (не ошибка, статус «ok»): немецкий текст изменён, а перевод
# прежний. На строке, а не счётчиком в памяти: повтор прерванного импорта разницы уже не видит.
I18N_LAGGED = "i18n_lagged"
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


def _mark_failed(schema_name, job_id, exc):
    """Пометить job как failed с текстом ошибки (best-effort)."""
    try:
        with schema_context(schema_name):
            job = ImportJob.objects.filter(id=job_id).first()
            if job is not None:
                job.status = "failed"
                job.error_summary = (str(exc) or repr(exc))[:5000]
                job.save(update_fields=["status", "error_summary", "updated_at"])
    except Exception:  # noqa: BLE001 — не маскируем исходную ошибку падением here
        pass


def _count_lagged(job) -> None:
    """Сколько товаров или акций с отставшим переводом — для итога импорта (по одному разу)."""
    marked = job.rows.filter(errors__contains=[I18N_LAGGED])
    count = marked.order_by().values("created_object_id").distinct().count()
    job.options = {**(job.options or {}), I18N_LAGGED: count}


def _write_row(processor, row, job, *, update_existing, match_field) -> bool:
    """Записать строку. False — строка негодна сейчас, что бы ни говорило превью: оно могло
    быть посчитано до выката, а родитель варианта — удалён после него (34e)."""
    data = apply_mapping(row.raw, job.column_mapping)
    errors = processor.validate(data)
    if errors:
        row.status, row.errors = "error", errors
        return False
    obj = processor.create_or_update(data, update_existing=update_existing, match_field=match_field)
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


@idempotent_task()
def preview_import(dedupe_key=None, schema_name=None, job_id=None):
    """Dry-run: прогнать все строки через validate() без записи в БД."""
    try:
        with schema_context(schema_name):
            job = ImportJob.objects.get(id=job_id)
            processor = get_processor(job.resource_type)

            # перезапуск превью не должен задваивать строки
            job.rows.all().delete()

            delimiter = (job.options or {}).get("delimiter")
            total = ok = error = 0
            for line_no, raw in enumerate(
                read_rows(job.source_file, delimiter_key=delimiter), start=1
            ):
                data = apply_mapping(raw, job.column_mapping)
                errors = processor.validate(data)
                ImportRow.objects.create(
                    job=job,
                    line_no=line_no,
                    raw=raw,
                    status="error" if errors else "ok",
                    errors=errors,
                )
                total += 1
                if errors:
                    error += 1
                else:
                    ok += 1

            job.total_rows = total
            job.ok_rows = ok
            job.error_rows = error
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
    except Exception as exc:  # noqa: BLE001
        _mark_failed(schema_name, job_id, f"{exc}\n{traceback.format_exc()}")
        raise


@idempotent_task()
def run_import(dedupe_key=None, schema_name=None, job_id=None):
    """Запись валидных строк батчами (транзакция на батч)."""
    try:
        with schema_context(schema_name):
            job = ImportJob.objects.get(id=job_id)
            processor = get_processor(job.resource_type)
            update_existing = bool(job.options.get("update_existing", False))
            match_field = (job.options or {}).get("match_field") or "sku"

            job.status = "running"
            job.processed_rows = 0
            job.save(update_fields=["status", "processed_rows", "updated_at"])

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
    except Exception as exc:  # noqa: BLE001
        _mark_failed(schema_name, job_id, f"{exc}\n{traceback.format_exc()}")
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
