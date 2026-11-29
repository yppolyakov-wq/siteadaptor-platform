"""Общие фикстуры всех тестов."""

import contextlib
import logging

import pytest


@pytest.fixture(autouse=True)
def _fresh_ai_config_cache():
    """AI-CFG: кэш настроек ИИ живёт в процессе и пережил бы откат БД между тестами."""
    from apps.ai import config

    config.reset_cache()
    yield
    config.reset_cache()


@pytest.fixture(autouse=True)
def _no_hidden_schema_creation():
    """Тенант из фабрики без схемы не получает её «по дороге».

    Перечитанный из БД тенант снова несёт auto_create_schema=True (атрибут класса),
    и любой его save() создавал схему всеми миграциями. Схема нужна тесту — фабрика
    с auto_create_schema=True, такие имена сюда не попадают.
    """
    from django.db import connection

    from apps.tenants.models import Tenant
    from apps.tenants.tests import factories

    # Раньше connection.tenant «случайно» выставлял скрытый create_schema соседнего
    # теста; теперь его нет — задаём то же состояние явно (public, как после него).
    if not hasattr(connection, "tenant"):
        connection.set_schema_to_public()

    original = Tenant.create_schema

    def create_schema(self, *args, **kwargs):
        if self.schema_name in factories.SCHEMALESS:
            # Конечное состояние соединения — как после настоящего create_schema
            # (он заканчивается на public): часть кода читает connection.tenant.
            from django.db import connection

            connection.set_schema_to_public()
            return False
        return original(self, *args, **kwargs)

    # Без monkeypatch: autouse-запрос его менял бы порядок разборки у тестов,
    # которые сами патчат через monkeypatch (их undo шёл бы после отката БД).
    Tenant.create_schema = create_schema
    try:
        yield
    finally:
        Tenant.create_schema = original
        factories.SCHEMALESS.clear()


@pytest.fixture(autouse=True)
def _legacy_template_codes(request):
    """FB-31.7 B3b: витрина не читает старые коды шаблонов. Модули, которые проверяют отрисовку
    ПО СТАРЫМ КОДАМ (характеризация шаблонов до B4), объявляют `LEGACY_CODES = True` и видят их
    так же, как при откате `PAGE_LEGACY_READ=1`. B4 удаляет коды и переписывает эти модули."""
    if not getattr(request.module, "LEGACY_CODES", False):
        yield
        return
    from apps.core.page_axes_migration import legacy_view

    with legacy_view(True):
        yield


class StructureSaveIsError(logging.Handler):
    """FB-33 M6 §5.3: `save(update_fields=[…, "structure"])` поле не пишет — в проде
    предупреждение в логе, в тестах ошибка (писатель структуры — только `object_structure`)."""

    def emit(self, record):
        message = record.getMessage()
        if message.startswith("M6: save(update_fields"):
            raise AssertionError(message)


@pytest.fixture(autouse=True)
def _structure_save_is_error():
    log = logging.getLogger("apps.core.models")
    handler = StructureSaveIsError(level=logging.WARNING)
    log.addHandler(handler)
    try:
        yield
    finally:
        log.removeHandler(handler)


def _legacy_born(sender, instance, created, raw=False, **kwargs):
    """Только что вставленная строка получает `{}` — как строка, вставленная старым web.

    Явное значение (`create(structure=…)`, клон с копией) шов молча не сбрасывает — ошибка:
    такой тест проверяет новое хранилище и флага `M6_LEGACY_OBJECTS` нести не должен. `{}`
    явно — то же, что даёт шов."""
    if not created or raw:
        return
    from apps.core.models import structure_born

    if instance.structure not in (structure_born(), {}):
        raise AssertionError(
            f"M6 шов: {sender._meta.label} создан с явным structure={instance.structure!r} — "
            "модуль с M6_LEGACY_OBJECTS сбросил бы его в {}"
        )
    sender._base_manager.filter(pk=instance.pk).update(structure={})
    instance.structure = {}


def _connect_first(signal, receiver, sender, dispatch_uid):
    """Подключить приёмник ПЕРВЫМ: остальные приёмники `post_save` (портал, кэш, поиск)
    видят уже `{}`, а не «рождённое» значение. `Signal.receivers` — закрытое API Django
    (список `(lookup_key, ref, is_async)`); тестовый шов, прод-код его не трогает."""
    signal.connect(receiver, sender=sender, weak=False, dispatch_uid=dispatch_uid)
    with signal.lock:
        ours = [r for r in signal.receivers if r[0][0] == dispatch_uid]
        signal.receivers[:] = ours + [r for r in signal.receivers if r[0][0] != dispatch_uid]
        signal.sender_receivers_cache.clear()


@contextlib.contextmanager
def legacy_objects_seam():
    """FB-33 M6 §4.1: шов тестов старого хранилища. Объект, созданный в тесте (фабрикой,
    `create` или прод-кодом), после вставки получает `structure = {}` («не тронуто») —
    читается старое хранилище. `structure_born`, писатель и читатель не подменяются.

    Ограничение: `bulk_create` не шлёт `post_save` — такие объекты остаются «рождёнными»
    (`{"v": 1}`); тесту старого хранилища с `bulk_create` нужно `update(structure={})` после
    вставки (план §12.5)."""
    from django.apps import apps
    from django.db.models.signals import post_save

    from apps.core.models import OwnStructureMixin

    models = [m for m in apps.get_models() if issubclass(m, OwnStructureMixin)]
    for model in models:
        _connect_first(post_save, _legacy_born, model, f"m6-legacy-{model._meta.label}")
    try:
        yield
    finally:
        for model in models:
            post_save.disconnect(sender=model, dispatch_uid=f"m6-legacy-{model._meta.label}")


@pytest.fixture(autouse=True)
def _m6_legacy_objects(request):
    """Модуль старого хранилища объявляет `M6_LEGACY_OBJECTS = True` (список только
    сокращается — замок `test_m6_legacy_flag_modules_only_shrink`; шов снимает стопка 20)."""
    if not getattr(request.module, "M6_LEGACY_OBJECTS", False):
        yield
        return
    with legacy_objects_seam():
        yield


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    """Замок FB-33 стопка 14: утечка схемы роняла воркер каскадом.

    Тест оставил на соединении схему тенанта или сам тенант (`connection.tenant = t` без
    возврата) — следующий `schema_context` «возвращает» соединение в эту схему, и любой
    `TenantFactory` дальше на воркере падает «Can't create tenant outside the public schema».
    Проверка — после разборки ВСЕХ фикстур теста (и monkeypatch), чтобы не ловить откаты.
    """
    result = yield
    from django.db import connection

    tenant = getattr(connection, "tenant", None)
    leaked = connection.schema_name, getattr(tenant, "schema_name", "public")
    if leaked != ("public", "public"):
        connection.set_schema_to_public()
        pytest.fail(
            f"тест оставил соединение в схеме тенанта {leaked} — верните public в finally "
            "(или `connection.tenant = before` в фикстуре)"
        )
    return result
