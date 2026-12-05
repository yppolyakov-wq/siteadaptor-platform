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


@pytest.mark.xfail(strict=True, reason="O1 7.4: шаги миграций берут блокировку каждый")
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


@pytest.mark.xfail(strict=True, reason="O1 7.4: команды deploy_migrate ещё нет")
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


@pytest.mark.xfail(strict=True, reason="O1 7.4: команды deploy_migrate ещё нет")
def test_segment_stops_when_shared_migration_fails(ops_lock, monkeypatch):
    steps = _Steps(ops_lock, {"migrate_schemas --shared": 3})
    code, _out = _deploy_migrate(monkeypatch, steps)
    assert code == 3
    assert [c[0] for c in steps.calls] == ["migrate_schemas --shared"]


@pytest.mark.xfail(strict=True, reason="O1 7.4: команды deploy_migrate ещё нет")
def test_segment_survives_a_missing_template(ops_lock, monkeypatch):
    steps = _Steps(ops_lock, {"ensure_template_schema": 1, "migration_state --check": 1})
    code, out = _deploy_migrate(monkeypatch, steps)
    assert code == 0
    assert "шаблон" in out
    assert steps.calls[-1][0].startswith("migrate_schemas --tenant")


@pytest.mark.xfail(strict=True, reason="O1 7.4: команды deploy_migrate ещё нет")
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


@pytest.mark.xfail(strict=True, reason="O1 7.4: команды deploy_migrate ещё нет")
def test_segment_retries_tenants_one_by_one_then_fails_loudly(ops_lock, monkeypatch):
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


@pytest.mark.xfail(strict=True, reason="O1 7.4: команды deploy_migrate ещё нет")
def test_segment_with_busy_lock_runs_nothing_and_says_busy(ops_lock, monkeypatch):
    steps = _Steps(ops_lock)
    monkeypatch.setenv("OPS_LOCK_TIMEOUT", "0")
    with ops_lock.session_lock(timeout=0, what="seed_demo_tenants"):
        code, out = _deploy_migrate(monkeypatch, steps)
    assert code == ops_lock.EXIT_BUSY
    assert steps.calls == [] and "seed_demo_tenants" in out


@pytest.mark.xfail(strict=True, reason="O1 7.4: общего run_child ещё нет")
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


@pytest.mark.xfail(strict=True, reason="O1 F31: защиты ручного migrate ещё нет")
def test_manual_migrate_is_refused_while_the_lock_is_held(manual_migrate):
    ops_lock = manual_migrate
    with ops_lock.session_lock(timeout=0, what="seed_demo_tenants"):
        with pytest.raises(CommandError) as exc:
            ops_lock.guard_manual_migrate(sender=None)
    assert "run_locked" in str(exc.value) and "seed_demo_tenants" in str(exc.value)


@pytest.mark.xfail(strict=True, reason="O1 F31: защиты ручного migrate ещё нет")
def test_manual_migrate_with_free_lock_warns_and_leaves_no_lock(manual_migrate, caplog):
    ops_lock = manual_migrate
    with caplog.at_level("WARNING", logger="apps.core.ops_lock"):
        ops_lock.guard_manual_migrate(sender=None)
        ops_lock.guard_manual_migrate(sender=None)  # на каждое приложение — не повторяется
    assert caplog.text.count("run_locked") == 1
    assert not _locked(ops_lock)


@pytest.mark.xfail(strict=True, reason="O1 F31: защиты ручного migrate ещё нет")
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


@pytest.mark.xfail(strict=True, reason="O1 F31: защиты ручного migrate ещё нет")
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


@pytest.mark.xfail(strict=True, reason="O1 7.5: пересев с ошибкой выходит с 0")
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


@pytest.mark.xfail(strict=True, reason="O1 7.5: пересев с ошибкой выходит с 0")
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


@pytest.mark.xfail(strict=True, reason="O1 7.6: каждый подпроцесс пишет WARNING")
def test_children_of_the_holder_do_not_warn(ops_lock, monkeypatch, caplog):
    holder = getattr(ops_lock, "ENV_HOLDER", "SITEADAPTOR_OPS_LOCK_HOLDER")
    monkeypatch.setenv(ops_lock.ENV_HELD, "1")
    monkeypatch.setenv(holder, str(os.getppid()))  # родитель этого процесса держит блокировку
    with caplog.at_level("WARNING", logger="apps.core.ops_lock"):
        with ops_lock.hold(timeout=0, what="seed_demo_tenants --kit cafe"):
            pass
    assert "seed_demo_tenants" not in caplog.text


@pytest.mark.xfail(strict=True, reason="O1 7.6: держатель не сообщает свой pid")
def test_holder_tells_children_its_pid(ops_lock):
    holder = getattr(ops_lock, "ENV_HOLDER", "SITEADAPTOR_OPS_LOCK_HOLDER")
    with ops_lock.hold(timeout=0):
        assert os.environ.get(holder) == str(os.getpid())
    assert holder not in os.environ
