"""FB-33 34g: сбой импорта без трассировки на экране; повторное сопоставление колонок."""

import logging
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.catalog.models import Product
from apps.imports import tasks, views
from apps.imports.models import ImportJob
from apps.imports.processors.product import ProductProcessor

pytestmark = pytest.mark.django_db

SECRET = "geheime Zeile"


@pytest.fixture(autouse=True)
def fresh():
    cache.clear()
    with translation.override("de"):
        yield


@pytest.fixture
def queue(monkeypatch):
    """Очередь Celery: задачи ждут, тест запускает их сам."""
    calls = []
    for task in (tasks.preview_import, tasks.run_import):
        monkeypatch.setattr(task, "delay", lambda _t=task, **kw: calls.append((_t, kw)))
    return calls


def _drain(queue):
    done = []
    while queue:
        task, kw = queue.pop(0)
        done.append(task(**kw))
    return done


def _request(view, job, data=None, method="post", seen=None):
    req = getattr(RequestFactory(), method)("/", data or {})
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.user = get_user_model().objects.get_or_create(username="chef")[0]
    req.tenant = None
    response = view(req, pk=job.pk)
    job.refresh_from_db()
    if seen is not None:
        seen.extend(str(m) for m in get_messages(req))
    return response


def _new_job(text="A;B;C\nB-1;Brot;2,50\nB-2;Kuchen;3,00\n"):
    return ImportJob.objects.create(
        status="uploaded", source_file=SimpleUploadedFile("p.csv", text.encode())
    )


WRONG = {"map__A": "sku", "map__B": "base_price", "map__C": "name_de", "delimiter": "semicolon"}
RIGHT = {"map__A": "sku", "map__B": "name_de", "map__C": "base_price", "delimiter": "semicolon"}


# --- повторное сопоставление ---------------------------------------------------------------


def test_second_mapping_is_counted_again(queue):
    job = _new_job()
    _request(views.import_map, job, WRONG)
    _drain(queue)
    job.refresh_from_db()
    assert (job.status, job.ok_rows, job.error_rows) == ("previewed", 0, 2)
    _request(views.import_map, job, RIGHT)
    assert (job.status, job.ok_rows, job.error_rows) == ("mapped", 0, 0), "прежний счёт не показан"
    _drain(queue)
    job.refresh_from_db()
    assert (job.status, job.ok_rows, job.error_rows) == ("previewed", 2, 0)
    assert job.rows.count() == 2


def test_a_preview_overtaken_by_a_new_mapping_writes_nothing(queue, monkeypatch):
    """Первое превью ещё считает, когда владелец сопоставил колонки заново."""
    job = _new_job()
    _request(views.import_map, job, WRONG)
    real, once = tasks.read_rows, []

    def slow(*args, **kwargs):
        rows = list(real(*args, **kwargs))
        if not once:
            once.append(1)
            _request(views.import_map, job, RIGHT)
        return rows

    monkeypatch.setattr(tasks, "read_rows", slow)
    task, kw = queue.pop(0)
    task(**kw)
    job.refresh_from_db()
    assert (job.status, job.rows.count()) == ("mapped", 0)
    _drain(queue)
    job.refresh_from_db()
    assert (job.status, job.ok_rows, job.rows.count()) == ("previewed", 2, 2)


def test_an_overtaken_preview_that_fails_does_not_fail_the_job(queue, monkeypatch):
    job = _new_job()
    _request(views.import_map, job, WRONG)

    def broken(*args, **kwargs):
        _request(views.import_map, job, RIGHT)
        raise RuntimeError("Datei weg")

    with monkeypatch.context() as m:
        m.setattr(tasks, "read_rows", broken)
        task, kw = queue.pop(0)
        with pytest.raises(RuntimeError):
            task(**kw)
    job.refresh_from_db()
    assert (job.status, job.error_summary) == ("mapped", "")
    _drain(queue)
    job.refresh_from_db()
    assert job.status == "previewed"


def test_two_previews_do_not_double_the_rows(queue):
    job = _new_job()
    _request(views.import_map, job, RIGHT)
    _request(views.import_map, job, RIGHT)
    assert len(queue) == 2
    _drain(queue)
    job.refresh_from_db()
    assert (job.total_rows, job.rows.count()) == (2, 2)


def test_import_waits_for_the_new_preview(queue):
    """«Import starten» из старой вкладки: строки прежние, а сопоставление уже новое."""
    job = _new_job()
    _request(views.import_map, job, RIGHT)
    _drain(queue)
    _request(views.import_map, job, WRONG)
    response = _request(views.import_preview, job)
    assert response.url.endswith("/preview/")
    # запуск уже стоял в очереди до нового сопоставления
    tasks.run_import(dedupe_key=None, schema_name="public", job_id=str(job.id))
    job.refresh_from_db()
    assert job.status == "mapped" and not Product.objects.exists()


def test_run_after_a_skipped_run_is_not_swallowed(queue):
    """Ключ запуска держится час: пропущенный запуск не должен съесть следующий."""
    job = _new_job()
    _request(views.import_map, job, RIGHT)
    _drain(queue)
    _request(views.import_preview, job)
    _request(views.import_preview, job)  # второй тап
    _request(views.import_map, job, RIGHT)
    results = _drain(queue)
    assert not Product.objects.exists()
    assert any((r or {}).get("reason") == "duplicate" for r in results)
    _request(views.import_preview, job)
    _drain(queue)
    job.refresh_from_db()
    assert job.status == "completed" and Product.objects.count() == 2


@pytest.mark.parametrize("status", ["running", "completed"])
def test_a_started_import_cannot_be_mapped_again(queue, status):
    job = _new_job()
    ImportJob.objects.filter(pk=job.pk).update(status=status)
    response = _request(views.import_map, job, RIGHT)
    assert response.url.endswith("/status/") and not queue
    assert job.status == status and job.column_mapping == {}


# --- сбой импорта --------------------------------------------------------------------------


def _card(job):
    return render_to_string("imports/_status_card.html", {"job": job})


def test_failed_import_shows_a_short_text_and_logs_the_details(queue, monkeypatch, caplog):
    job = _new_job()
    _request(views.import_map, job, RIGHT)
    _drain(queue)
    _request(views.import_preview, job)

    def broken(*args, **kwargs):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(ProductProcessor, "create_or_update", broken)
    with caplog.at_level(logging.ERROR, logger="apps.imports.tasks"):
        with pytest.raises(RuntimeError):
            _drain(queue)
    job.refresh_from_db()
    assert (job.status, job.error_summary) == ("failed", "run_failed")
    logged = [r for r in caplog.records if r.name == "apps.imports.tasks"]
    assert len(logged) == 1 and str(job.pk) in logged[0].getMessage()
    assert SECRET in str(logged[0].exc_info[1])
    html = _card(job)
    assert "Der Import wurde abgebrochen." in html
    assert SECRET not in html and "run_failed" not in html


def test_failed_preview_names_the_check(queue):
    job = _new_job()
    _request(views.import_map, job, RIGHT)
    with job.source_file.storage.open(job.source_file.name, "wb") as f:
        f.write(b"A;B;C\n\xff\xfe;x;1\n")  # не UTF-8
    with pytest.raises(UnicodeDecodeError):
        _drain(queue)
    job.refresh_from_db()
    assert (job.status, job.error_summary) == ("failed", "preview_failed")
    assert "Die Prüfung ist fehlgeschlagen." in _card(job)


def test_an_old_traceback_in_the_base_is_not_shown():
    trace = f'{SECRET}\nTraceback (most recent call last):\n  File "/app/x.py", line 1'
    html = _card(ImportJob.objects.create(status="failed", error_summary=trace))
    assert "Traceback" not in html and SECRET not in html
    assert "Der Import wurde abgebrochen." in html
    # удачный повтор после сбоя: прежний отказ не виден
    html = _card(ImportJob.objects.create(status="completed", error_summary=trace))
    assert "Traceback" not in html and "abgebrochen" not in html


# --- ревью 34g -----------------------------------------------------------------------------


def test_a_waiting_run_does_not_write_by_a_newer_mapping(queue):
    """Запуск ждал в очереди, а колонки сопоставили заново и новое превью уже готово."""
    job = _new_job()
    _request(views.import_map, job, RIGHT)
    _drain(queue)
    _request(views.import_preview, job)
    run = queue.pop()
    _request(views.import_map, job, RIGHT)
    _drain(queue)
    task, kw = run
    task(**kw)
    job.refresh_from_db()
    assert job.status == "previewed" and not Product.objects.exists()
    _request(views.import_preview, job)
    _drain(queue)
    assert Product.objects.count() == 2


def test_a_stuck_import_can_be_mapped_again(queue):
    """Воркер убит посреди записи: «running» навсегда — не тупик."""
    job = _new_job()
    ImportJob.objects.filter(pk=job.pk).update(
        status="running", updated_at=timezone.now() - timedelta(hours=1)
    )
    response = _request(views.import_map, job, RIGHT)
    assert response.url.endswith("/preview/") and job.status == "mapped"


def test_preview_page_of_a_broken_run_does_not_blame_the_check():
    job = _new_job()
    ImportJob.objects.filter(pk=job.pk).update(status="failed", error_summary="run_failed")
    html = _request(views.import_preview, job, method="get").content.decode()
    assert "Der Import wurde abgebrochen." in html and "Die Prüfung ist" not in html


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("p.csv", "Name;Preis\nBrötchen;1\n".encode("cp1252")),  # «CSV (Trennzeichen-getrennt)»
        ("p.csv", "Name;Preis\nBrot;1\n".encode("utf-16")),
        ("p.csv", b"Name;Preis\nBr\x00ot;1\n"),
        ("p.xlsx", b"PK\x03\x04 kaputt"),
        ("p.xlsx", b"Name;Preis\n"),
    ],
    ids=["ansi", "utf16", "nul", "broken-xlsx", "csv-as-xlsx"],
)
@pytest.mark.parametrize("method", ["get", "post"])
def test_an_unreadable_file_is_explained_not_a_500(queue, name, body, method):
    job = ImportJob.objects.create(status="uploaded", source_file=SimpleUploadedFile(name, body))
    req_messages = []
    response = _request(views.import_map, job, method=method, seen=req_messages)
    assert response.status_code == 302 and response.url.endswith("/start/")
    assert "CSV UTF-8" in req_messages[0] and not queue
