"""FB-33 O1 (7.4): отрезок миграций деплоя под ОДНОЙ блокировкой операций над схемами.

    python manage.py run_locked deploy_migrate      # шаг [5/8] scripts/deploy.sh

Раньше каждый шаг (`migrate_schemas --shared`, `ensure_template_schema`,
`migrate_schemas --tenant`) брал блокировку сам и отпускал её — между шагами пересев демо
успевал удалить или создать схему. Теперь блокировка берётся один раз на весь отрезок, шаги
идут подпроцессами (`ops_lock.run_child`): процесс, держащий блокировку, сам ничего не
мигрирует и соединений не теряет.

Шаги и исходы — как были в deploy.sh:

* shared упала — выход с её кодом, дальше не идём;
* шаблон схемы не готов — строка в вывод, идём дальше (схемы создаются миграциями);
* схемы бизнесов: все на последней миграции (`migration_state --check`) — пропуск, если не
  `FORCE_MIGRATE=1`; иначе параллельно, сбой — повтор по одной схеме, его сбой — выход с кодом;
* блокировку не дождались — ничего не запускалось, код `ops_lock.EXIT_BUSY` (75);
* ревью O1: перед повтором по одной схеме — пауза `RETRY_PAUSE`; перед КАЖДЫМ шагом отрезка
  (круг 2) — проверка, что блокировка жива (`ops_lock.still_held`); потеряна — стоп с
  `ops_lock.EXIT_LOST`, следующий шаг не начинается.
"""

import os
import sys
import time

from django.core.management.base import BaseCommand

from apps.core import ops_lock

#: FB-33 M6a1: `lock_timeout` 3 с на каждую DDL миграций схем бизнесов (переменная libpq,
#: слитно): долгая транзакция витрины даёт отказ и повтор, а не очередь за ACCESS EXCLUSIVE.
#: Только схемам бизнесов (и печати значения); `OPTIONS["options"]` у БД перебил бы её
#: (замок `test_m6_databases_options_do_not_override_pgoptions`).
TENANT_PGOPTIONS = "-clock_timeout=3000"
#: Пауза перед повтором по одной схеме, с: долгая транзакция витрины, на которой упал
#: параллельный проход (`lock_timeout` 3 с), успевает закончиться.
RETRY_PAUSE = 10
_SHOW_LOCK_TIMEOUT = (
    "from django.db import connection; c = connection.cursor(); c.execute('SHOW lock_timeout'); "
    "print('    lock_timeout миграций схем:', c.fetchone()[0])"
)


_LOST = (
    "    блокировка операций над схемами потеряна посреди миграций — повтора нет. Проверьте "
    "python manage.py migration_state и запустите деплой снова."
)


def _manage(argv: list[str], env: dict | None = None) -> int:
    return ops_lock.run_child(argv, env=env)


class _Lost(Exception):
    """Блокировки уже нет — следующий шаг отрезка не начинаем."""


def _step(argv: list[str], env: dict | None = None) -> int:
    """Шаг отрезка — только пока блокировка жива (ревью O1, круг 2: её могли снять во время
    прошлого шага, и следующий пошёл бы без защиты от пересева)."""
    if not ops_lock.still_held():
        raise _Lost
    return _manage(argv, env=env)


def _lost_text() -> str:
    if ops_lock._flag_without_holder():
        return (
            f"    блокировки операций над схемами нет: {ops_lock.ENV_HELD}=1, но держатель не "
            f"указан ({ops_lock.ENV_HOLDER} пуст) — переменная из .env? Уберите её и запустите "
            f"деплой снова."
        )
    return _LOST


class Command(BaseCommand):
    help = "Миграции деплоя (shared, шаблон схемы, схемы бизнесов) под одной блокировкой."
    requires_system_checks = []  # проверки делают сами шаги в подпроцессах

    def _say(self, text: str) -> None:
        self.stdout.write(text)
        self.stdout.flush()

    def handle(self, *args, **options):
        try:
            # под `run_locked` блокировка уже у родителя — `hold` молча входит; запущенная
            # руками команда берёт её сама
            with ops_lock.hold(what="deploy_migrate", log=self._say) as lock:
                code = self._segment()
        except ops_lock.Busy as exc:
            self.stderr.write(self.style.ERROR(str(exc)))
            sys.exit(ops_lock.EXIT_BUSY)
        if lock.lost:  # брали сами (не под run_locked) и потеряли по дороге
            self.stderr.write(self.style.ERROR(_LOST))
            code = code or ops_lock.EXIT_LOST
        if code:
            sys.exit(code)

    def _segment(self) -> int:
        try:
            return self._steps()
        except _Lost:
            # держателя сняли (pg_terminate_backend) или соединение оборвалось: пересев мог
            # уже взять блокировку и удалять схемы — мигрировать без неё нельзя
            self.stderr.write(self.style.ERROR(_lost_text()))
            return ops_lock.EXIT_LOST

    def _steps(self) -> int:
        self._say("    [5a] shared (public) schema")
        rc = _step(["migrate_schemas", "--shared"])
        if rc:
            return rc

        self._say("    [5b] schema template (fast schema creation)")
        if _step(["ensure_template_schema"]):
            self._say("    шаблон не готов — новые схемы будут создаваться миграциями")

        self._say("    [5c] tenant schemas")
        if os.environ.get("FORCE_MIGRATE", "0") != "1" and not _step(
            ["migration_state", "--check"]
        ):
            self._say("    все схемы на последней миграции — пропуск")
            return 0
        env = {"PGOPTIONS": TENANT_PGOPTIONS}
        if _step(["shell", "-c", _SHOW_LOCK_TIMEOUT], env=env):
            self._say("    lock_timeout не прочитан — миграции идут дальше")
        if not _step(["migrate_schemas", "--tenant", "--executor=multiprocessing"], env=env):
            return 0
        # взаимная блокировка на public-таблицах и т. п.: миграции атомарны, применённое
        # не повторяется
        self._say(f"    параллельно не вышло — повтор по одной схеме через {RETRY_PAUSE} с")
        time.sleep(RETRY_PAUSE)
        return _step(["migrate_schemas", "--tenant"], env=env)
