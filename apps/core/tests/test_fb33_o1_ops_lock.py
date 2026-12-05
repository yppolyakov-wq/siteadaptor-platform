"""FB-33 O1 (стопка 20): блокировка операций над схемами — отрезок миграций деплоя целиком.

* 7.4 — миграции деплоя (shared, шаблон схемы, схемы бизнесов) идут под ОДНОЙ блокировкой:
  раньше каждый шаг брал свою, и между шагами пересев демо успевал удалить схему;
* F31 — ручной `manage.py migrate[_schemas]` в обход `run_locked`: блокировка занята — отказ до
  первой миграции, свободна — предупреждение;
* 7.5 — `seed_demo_tenants` с упавшим китом выходит с кодом ≠ 0;
* 7.6 — подпроцессы, которым блокировку передал родитель, не пишут WARNING каждый.
"""

from __future__ import annotations

import os
import pathlib
import sys
from io import StringIO
from unittest import mock

import pytest
from django.core.management import CommandError, call_command

pytestmark = pytest.mark.django_db

ROOT = pathlib.Path(__file__).resolve().parents[3]


@pytest.fixture
def ops_lock(monkeypatch):
    from apps.core import ops_lock as module

    monkeypatch.delenv(module.ENV_HELD, raising=False)
    monkeypatch.delenv(getattr(module, "ENV_HOLDER", "SITEADAPTOR_OPS_LOCK_HOLDER"), raising=False)
    monkeypatch.delenv("FORCE_MIGRATE", raising=False)
    return module


def _code(text: str) -> str:
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))


def _main_body() -> str:
    """Тело `main()` deploy.sh без комментариев (шаг [8] переноса структур — своя функция)."""
    text = (ROOT / "scripts" / "deploy.sh").read_text()
    return _code(text.split("\nmain() {", 1)[1])


def _locked(ops_lock) -> bool:
    try:
        with ops_lock.session_lock(timeout=0):
            return False
    except ops_lock.Busy:
        return True


# --- 7.4: один замок на весь отрезок миграций ---------------------------------------------


def test_deploy_migration_segment_takes_the_lock_once():
    body = _main_body()
    locked = [ln for ln in body.splitlines() if "run_locked" in ln]
    assert len(locked) == 1, locked
    assert "manage.py run_locked deploy_migrate" in locked[0]
    # отдельных шагов миграций со своей блокировкой больше нет
    for name in ("migrate_schemas", "ensure_template_schema"):
        assert name not in body, name
    # занято — понятный стоп, а не повтор
    assert 'if [ "$rc" = "$LOCK_BUSY" ]; then lock_busy_stop; fi' in body


class _Steps:
    """Подмена `deploy_migrate._manage`: пишет вызовы и держится ли блокировка в этот момент."""

    def __init__(self, ops_lock, codes=None):
        self.ops_lock, self.codes, self.calls = ops_lock, dict(codes or {}), []

    def __call__(self, argv, env=None):
        key = " ".join(argv)
        self.calls.append((key, dict(env or {}), _locked(self.ops_lock)))
        for prefix, code in self.codes.items():
            if key.startswith(prefix):
                return code.pop(0) if isinstance(code, list) else code
        return 0


def _deploy_migrate(monkeypatch, steps, *args):
    from apps.core.management.commands import deploy_migrate

    monkeypatch.setattr(deploy_migrate, "_manage", steps)
    out, err = StringIO(), StringIO()
    code = 0
    try:
        call_command("deploy_migrate", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code
    return code, out.getvalue() + err.getvalue()


def test_segment_runs_every_step_under_one_lock(ops_lock, monkeypatch):
    taken = []
    real = ops_lock.session_lock

    def counting(*a, **kw):
        taken.append(kw.get("what"))
        return real(*a, **kw)

    monkeypatch.setattr(ops_lock, "session_lock", counting)
    steps = _Steps(ops_lock, {"migration_state --check": 1})
    code, _out = _deploy_migrate(monkeypatch, steps)
    names = [c[0] for c in steps.calls]
    assert code == 0
    assert names[0] == "migrate_schemas --shared"
    assert names[1] == "ensure_template_schema"
    assert names[2] == "migration_state --check"
    assert names[-1] == "migrate_schemas --tenant --executor=multiprocessing"
    assert all(locked for _n, _e, locked in steps.calls), steps.calls
    assert len([w for w in taken if w]) == 1  # одна блокировка на весь отрезок
    assert not _locked(ops_lock)  # и после отрезка снята
    # lock_timeout — только миграциям схем бизнесов и печати его значения
    for name, env, _locked_now in steps.calls:
        tenant = name.startswith("migrate_schemas --tenant") or name.startswith("shell")
        assert (env.get("PGOPTIONS") == "-clock_timeout=3000") is tenant, (name, env)


def test_segment_stops_when_shared_migration_fails(ops_lock, monkeypatch):
    steps = _Steps(ops_lock, {"migrate_schemas --shared": 3})
    code, _out = _deploy_migrate(monkeypatch, steps)
    assert code == 3
    assert [c[0] for c in steps.calls] == ["migrate_schemas --shared"]


def test_segment_survives_a_missing_template(ops_lock, monkeypatch):
    steps = _Steps(ops_lock, {"ensure_template_schema": 1, "migration_state --check": 1})
    code, out = _deploy_migrate(monkeypatch, steps)
    assert code == 0
    assert "шаблон" in out
    assert steps.calls[-1][0].startswith("migrate_schemas --tenant")


def test_segment_skips_tenants_when_all_applied_unless_forced(ops_lock, monkeypatch):
    steps = _Steps(ops_lock, {"migration_state --check": 0})
    code, out = _deploy_migrate(monkeypatch, steps)
    assert code == 0 and "пропуск" in out
    assert not any(c[0].startswith("migrate_schemas --tenant") for c in steps.calls)

    monkeypatch.setenv("FORCE_MIGRATE", "1")
    steps = _Steps(ops_lock, {"migration_state --check": 0})
    code, _out = _deploy_migrate(monkeypatch, steps)
    assert code == 0
    assert not any(c[0].startswith("migration_state") for c in steps.calls)
    assert steps.calls[-1][0].startswith("migrate_schemas --tenant")


def test_segment_retries_tenants_one_by_one_then_fails_loudly(ops_lock, monkeypatch, no_pause):
    steps = _Steps(
        ops_lock,
        {
            "migration_state --check": 1,
            "migrate_schemas --tenant --executor": 1,
            "migrate_schemas --tenant": [4],
        },
    )
    code, out = _deploy_migrate(monkeypatch, steps)
    tenant = [c[0] for c in steps.calls if c[0].startswith("migrate_schemas --tenant")]
    assert tenant == [
        "migrate_schemas --tenant --executor=multiprocessing",
        "migrate_schemas --tenant",
    ]
    assert code == 4 and "по одной схеме" in out


def test_segment_with_busy_lock_runs_nothing_and_says_busy(ops_lock, monkeypatch):
    steps = _Steps(ops_lock)
    monkeypatch.setenv("OPS_LOCK_TIMEOUT", "0")
    with ops_lock.session_lock(timeout=0, what="seed_demo_tenants"):
        code, out = _deploy_migrate(monkeypatch, steps)
    assert code == ops_lock.EXIT_BUSY
    assert steps.calls == [] and "seed_demo_tenants" in out


def test_child_is_stopped_when_the_parent_is_cancelled(ops_lock, monkeypatch):
    """SIGTERM (docker stop, отмена деплоя) родителю — подпроцесс миграций не остаётся сиротой
    без блокировки."""
    seen = {}

    class Proc:
        def wait(self, timeout=None):
            if "terminated" in seen:
                return -15
            raise SystemExit(143)

        def terminate(self):
            seen["terminated"] = True

        def kill(self):
            seen["killed"] = True

    monkeypatch.setattr(ops_lock.subprocess, "Popen", lambda *a, **kw: Proc())
    with pytest.raises(SystemExit):
        ops_lock.run_child(["migrate_schemas", "--shared"])
    assert seen.get("terminated")


# --- F31: ручной migrate в обход run_locked -------------------------------------------------


@pytest.fixture
def manual_migrate(ops_lock, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["manage.py", "migrate_schemas", "--tenant"])
    if hasattr(ops_lock, "_guard_done"):
        monkeypatch.setattr(ops_lock, "_guard_done", False)
    return ops_lock


def test_manual_migrate_is_refused_while_the_lock_is_held(manual_migrate):
    ops_lock = manual_migrate
    with ops_lock.session_lock(timeout=0, what="seed_demo_tenants"):
        with pytest.raises(CommandError) as exc:
            ops_lock.guard_manual_migrate(sender=None)
    assert "run_locked" in str(exc.value) and "seed_demo_tenants" in str(exc.value)


def test_manual_migrate_with_free_lock_warns_and_leaves_no_lock(manual_migrate, caplog):
    ops_lock = manual_migrate
    with caplog.at_level("WARNING", logger="apps.core.ops_lock"):
        ops_lock.guard_manual_migrate(sender=None)
        ops_lock.guard_manual_migrate(sender=None)  # на каждое приложение — не повторяется
    assert caplog.text.count("run_locked") == 1
    assert not _locked(ops_lock)


def test_guard_is_silent_under_run_locked_and_outside_manage_py(
    manual_migrate, monkeypatch, caplog
):
    ops_lock = manual_migrate
    with ops_lock.session_lock(timeout=0):  # даже занятая не мешает тем, кому её передали
        monkeypatch.setenv(ops_lock.ENV_HELD, "1")
        with caplog.at_level("WARNING", logger="apps.core.ops_lock"):
            ops_lock.guard_manual_migrate(sender=None)
        monkeypatch.delenv(ops_lock.ENV_HELD)
        # регистрация бизнеса, Celery, pytest — не ручной migrate
        for argv in (["gunicorn"], ["pytest"], ["manage.py", "ensure_template_schema"]):
            monkeypatch.setattr(sys, "argv", argv)
            monkeypatch.setattr(ops_lock, "_guard_done", False)
            ops_lock.guard_manual_migrate(sender=None)
    assert "run_locked" not in caplog.text


def test_guard_listens_to_pre_migrate():
    import weakref

    from django.db.models.signals import pre_migrate

    from apps.core import ops_lock

    found = []
    for item in pre_migrate.receivers:
        ref = item[1]
        found.append(ref() if isinstance(ref, weakref.ReferenceType) else ref)
    assert ops_lock.guard_manual_migrate in found


# --- 7.5: код выхода пересева -------------------------------------------------------------


@pytest.fixture
def seed(ops_lock, monkeypatch):
    from apps.tenants.management.commands import seed_demo_tenants as cmd

    monkeypatch.setenv(ops_lock.ENV_HELD, "1")  # блокировка — забота test_ops_lock
    return cmd


def test_seed_with_a_failed_kit_exits_non_zero(seed):
    def fake(self, key, options):
        if key == "hotel":
            raise RuntimeError("boom")
        return True

    with mock.patch.object(seed.Command, "_seed_one", fake):
        with pytest.raises(CommandError) as exc:
            call_command(
                "seed_demo_tenants", "--kit", "cafe,hotel", stdout=StringIO(), stderr=StringIO()
            )
    assert "hotel" in str(exc.value)


def test_seed_parallel_with_a_failed_kit_exits_non_zero(seed):
    with mock.patch.object(
        seed.Command, "_seed_parallel", lambda self, k, o, j: (["cafe"], ["hotel"])
    ):
        with pytest.raises(CommandError) as exc:
            call_command(
                "seed_demo_tenants", "--kit", "cafe,hotel", "--jobs", "2", stdout=StringIO()
            )
    assert "hotel" in str(exc.value)


def test_seed_without_failures_exits_zero(seed):
    with mock.patch.object(seed.Command, "_seed_one", lambda self, k, o: True):
        call_command("seed_demo_tenants", "--kit", "cafe,hotel", stdout=StringIO())


# --- 7.6: подпроцессы родителя молчат --------------------------------------------------------


def test_children_of_the_holder_do_not_warn(ops_lock, monkeypatch, caplog):
    holder = getattr(ops_lock, "ENV_HOLDER", "SITEADAPTOR_OPS_LOCK_HOLDER")
    monkeypatch.setenv(ops_lock.ENV_HELD, "1")
    monkeypatch.setenv(holder, str(os.getppid()))  # родитель этого процесса держит блокировку
    with caplog.at_level("WARNING", logger="apps.core.ops_lock"):
        with ops_lock.hold(timeout=0, what="seed_demo_tenants --kit cafe"):
            pass
    assert "seed_demo_tenants" not in caplog.text


def test_holder_tells_children_its_pid(ops_lock):
    holder = getattr(ops_lock, "ENV_HOLDER", "SITEADAPTOR_OPS_LOCK_HOLDER")
    with ops_lock.hold(timeout=0):
        assert os.environ.get(holder) == str(os.getpid())
    assert holder not in os.environ


# --- ревью O1, круг 1 ---------------------------------------------------------------------------


def _kill_lock_holder() -> None:
    """Оборвать соединение, держащее блокировку (как `pg_terminate_backend` оператора), и
    дождаться, пока Postgres её снимет."""
    import time

    from django.db import connection

    from apps.core import ops_lock

    args = [ops_lock.KEY >> 32, ops_lock.KEY & 0xFFFFFFFF]
    where = (
        " FROM pg_locks WHERE locktype = 'advisory' AND granted AND objsubid = 1"
        " AND classid = %s AND objid = %s"
        # только своя база: соседние прогоны на том же Postgres держат свои блокировки
        " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_terminate_backend(pid)" + where, args)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            cursor.execute("SELECT count(*)" + where, args)
            if not cursor.fetchone()[0]:
                return
            time.sleep(0.05)
    pytest.fail("блокировка не снялась после pg_terminate_backend")


@pytest.fixture
def no_pause(monkeypatch):
    from apps.core.management.commands import deploy_migrate

    if hasattr(deploy_migrate, "RETRY_PAUSE"):
        monkeypatch.setattr(deploy_migrate, "RETRY_PAUSE", 0)


# п. 1 (HIGH): воркер пула мигрирует несколько пачек — отказ на каждой, не только на первой
def test_guard_refuses_every_time_while_busy(manual_migrate):
    ops_lock = manual_migrate
    with ops_lock.session_lock(timeout=0, what="deploy_migrate"):
        for _ in range(2):
            with pytest.raises(CommandError):
                ops_lock.guard_manual_migrate(sender=None)


# п. 2: пробы воркеров одного ручного migrate_schemas не мешают друг другу
def test_overlapping_guard_probes_do_not_refuse_each_other(manual_migrate):
    """Проба другого воркера идёт прямо сейчас (держит пробную блокировку) — не отказ."""
    ops_lock = manual_migrate
    other = ops_lock._connect()
    try:
        other.ensure_connection()
        other.set_autocommit(True)
        with other.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock_shared(%s)", [ops_lock.KEY])
            assert cursor.fetchone()[0]
        ops_lock.guard_manual_migrate(sender=None)  # без CommandError
    finally:
        other.close()
    assert not _locked(ops_lock)


def test_guard_probe_refuses_on_exclusive_lock_of_another_connection(manual_migrate):
    ops_lock = manual_migrate
    with ops_lock.session_lock(timeout=0, what="seed_demo_tenants"):
        with pytest.raises(CommandError):
            ops_lock.guard_manual_migrate(sender=None)


# п. 3: потеря блокировки посреди отрезка
def test_lost_lock_fails_run_locked(ops_lock, monkeypatch):
    def child(argv, env=None):
        _kill_lock_holder()  # оператор снял держателя, пока команда шла
        return 0

    monkeypatch.setattr(ops_lock, "run_child", child)
    with pytest.raises(SystemExit) as exc:
        call_command(
            "run_locked", "migrate_schemas", "--tenant", stdout=StringIO(), stderr=StringIO()
        )
    assert exc.value.code not in (0, None, ops_lock.EXIT_BUSY)
    assert not _locked(ops_lock)


def test_segment_does_not_retry_without_lock(ops_lock, monkeypatch, no_pause):
    calls = []

    def steps(argv, env=None):
        key = " ".join(argv)
        calls.append(key)
        if key == "migration_state --check":
            return 1
        if key.startswith("migrate_schemas --tenant --executor"):
            _kill_lock_holder()
            return 1
        return 0

    code, out = _deploy_migrate(monkeypatch, steps)
    assert "migrate_schemas --tenant" not in calls, calls
    assert code not in (0, None, ops_lock.EXIT_BUSY)
    assert "блокиров" in out


def test_busy_message_tells_to_terminate_only_a_dead_holder(ops_lock):
    with ops_lock.session_lock(timeout=0, what="seed_demo_tenants"):
        with pytest.raises(ops_lock.Busy) as exc:
            with ops_lock.session_lock(timeout=0):
                pass
    text = str(exc.value)
    assert f"pid {os.getpid()}" in text  # процесс держателя виден в подписи соединения
    assert "pg_terminate_backend" in text and "живого держателя не снимать" in text


# п. 4: пауза перед повтором по одной схеме
def test_segment_pauses_before_retry_one_by_one(ops_lock, monkeypatch):
    from apps.core.management.commands import deploy_migrate

    slept = []
    monkeypatch.setattr(deploy_migrate.time, "sleep", slept.append)
    steps = _Steps(
        ops_lock,
        {
            "migration_state --check": 1,
            "migrate_schemas --tenant --executor": 1,
            "migrate_schemas --tenant": [0],
        },
    )
    code, out = _deploy_migrate(monkeypatch, steps)
    assert code == 0
    assert deploy_migrate.RETRY_PAUSE == 10
    assert slept == [10] and "через 10 с" in out


# п. 5: неизвестный кит или группа — код ≠ 0
def test_seed_unknown_kit_exits_non_zero_sequential_and_parallel(seed):
    with mock.patch.object(seed.Command, "_seed_one", lambda self, k, o: True):
        with pytest.raises(CommandError) as exc:
            call_command(
                "seed_demo_tenants",
                "--kit",
                "cafe,no-such-kit",
                stdout=StringIO(),
                stderr=StringIO(),
            )
    assert "no-such-kit" in str(exc.value)

    with mock.patch.object(seed.Command, "_seed_parallel", lambda self, k, o, j: (list(k), [])):
        with pytest.raises(CommandError) as exc:
            call_command(
                "seed_demo_tenants",
                "--kit",
                "cafe,hotel,no-such-kit",
                "--jobs",
                "2",
                stdout=StringIO(),
                stderr=StringIO(),
            )
    assert "no-such-kit" in str(exc.value)


def test_seed_unknown_group_exits_non_zero(seed):
    with mock.patch.object(seed.Command, "_seed_one", lambda self, k, o: True):
        with pytest.raises(CommandError) as exc:
            call_command(
                "seed_demo_tenants",
                "--group",
                "no-such-group",
                "--kit",
                "cafe",
                stdout=StringIO(),
                stderr=StringIO(),
            )
    assert "no-such-group" in str(exc.value)


# п. 6: второй SIGTERM во время остановки ребёнка
def test_second_sigterm_during_stop_still_kills_child(ops_lock, monkeypatch):
    seen = {}

    class Proc:
        def wait(self, timeout=None):
            raise SystemExit(143)  # и первый, и второй SIGTERM

        def terminate(self):
            seen["terminated"] = True

        def kill(self):
            seen["killed"] = True

    monkeypatch.setattr(ops_lock.subprocess, "Popen", lambda *a, **kw: Proc())
    with pytest.raises(SystemExit):
        ops_lock.run_child(["migrate_schemas", "--shared"])
    assert seen.get("killed")


# п. 7: внуки держателя молчат; флаг без держателя — WARNING и у сторожа
def test_grandchildren_of_holder_do_not_warn(ops_lock, monkeypatch, caplog):
    monkeypatch.setenv(ops_lock.ENV_HELD, "1")
    monkeypatch.setenv(ops_lock.ENV_HOLDER, "1")  # держатель — не родитель, а дед
    with caplog.at_level("WARNING", logger="apps.core.ops_lock"):
        with ops_lock.hold(timeout=0, what="seed_demo_tenants --kit cafe"):
            pass
    assert "seed_demo_tenants" not in caplog.text


def test_guard_warns_when_held_flag_has_no_holder(manual_migrate, monkeypatch, caplog):
    ops_lock = manual_migrate
    monkeypatch.setenv(ops_lock.ENV_HELD, "1")
    with caplog.at_level("WARNING", logger="apps.core.ops_lock"):
        ops_lock.guard_manual_migrate(sender=None)
    assert ops_lock.ENV_HELD in caplog.text


# --- ревью O1, круг 2 ---------------------------------------------------------------------------


# п. 1: держатель деплоя — pid 1 контейнера `compose run`: без хоста pid ничего не говорит на хосте
def test_holder_signature_identifies_container(ops_lock, monkeypatch):
    import socket

    from django.db import connection

    host = "3f2a9c1be7d4"  # в докере имя хоста — id контейнера
    monkeypatch.setattr(socket, "gethostname", lambda: host)
    what = "migrate_schemas --tenant " + "ж" * 80  # длинная подпись операции (кириллица — 2 байта)
    with ops_lock.session_lock(timeout=0, what=what):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT application_name FROM pg_stat_activity WHERE application_name LIKE %s",
                [f"ops-lock: pid {os.getpid()} %"],
            )
            names = [row[0] for row in cursor.fetchall()]
        with pytest.raises(ops_lock.Busy) as exc:
            with ops_lock.session_lock(timeout=0):
                pass
    assert len(names) == 1, names
    name = names[0]
    assert host in name  # обрезается «что», а не хост
    assert len(name.encode()) <= 63
    assert len(ops_lock._app_name(what).encode()) <= 63
    text = str(exc.value)
    assert host in text and "docker ps" in text and f"docker exec {host} ps" in text
    assert "живого держателя не снимать" in text


# п. 2: одна проба сторожа на вызов migrate по схеме, а не на каждое приложение
def test_guard_probes_once_per_migrate_call(manual_migrate, monkeypatch):
    from django.apps import apps as global_apps
    from django.core.management.sql import emit_pre_migrate_signal

    ops_lock = manual_migrate
    probes = []
    monkeypatch.setattr(ops_lock, "_taken_by_other", lambda what: probes.append(what))
    for _schema in range(2):
        emit_pre_migrate_signal(0, False, "default", plan=None, apps=global_apps)
    assert len(probes) == 2, len(probes)  # по одной на каждый migrate


# п. 3: блокировку сняли посреди [5a] — [5b] и [5c] без неё не идут
def test_segment_stops_between_steps_when_lock_lost(ops_lock, monkeypatch, no_pause):
    monkeypatch.delenv(ops_lock.ENV_BACKEND, raising=False)
    calls = []

    def steps(argv, env=None):
        key = " ".join(argv)
        calls.append(key)
        if key == "migrate_schemas --shared":
            _kill_lock_holder()
        return 0

    code, out = _deploy_migrate(monkeypatch, steps)
    assert calls == ["migrate_schemas --shared"], calls
    assert code == ops_lock.EXIT_LOST
    assert "блокиров" in out


# п. 5: флаг без держателя — блокировки нет, «жива» сказать нельзя
def test_still_held_is_false_for_flag_without_holder(ops_lock, monkeypatch):
    monkeypatch.setenv(ops_lock.ENV_HELD, "1")
    monkeypatch.delenv(ops_lock.ENV_HOLDER, raising=False)
    monkeypatch.delenv(ops_lock.ENV_BACKEND, raising=False)
    assert ops_lock.still_held() is False
    monkeypatch.setenv(ops_lock.ENV_HOLDER, "1")  # старый родитель без ENV_BACKEND — живой
    assert ops_lock.still_held() is True
