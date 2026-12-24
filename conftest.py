"""Общие фикстуры всех тестов."""

import contextlib
import logging
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent


def regen_vars(environ) -> list[str]:
    """Переменные пересъёмки эталонов в окружении: `*_REGEN` (любое непустое) и
    `*_GOLDEN=update`, `LB4C_WRITE=1`."""
    out = []
    for name, value in environ.items():
        # любое непустое: часть тестов читает `bool(environ.get(...))`, для них и "0" — пересъёмка
        if name.endswith("_REGEN") and value:
            out.append(name)
        elif (name.endswith("_GOLDEN") and value == "update") or (
            name == "LB4C_WRITE" and value == "1"
        ):
            out.append(name)
    return sorted(out)


def stale_mo(root: Path = ROOT) -> list[str]:
    """Каталоги, у которых `.mo` нет или он старше `.po` (как `preflight.stale_catalogs`)."""
    stale = []
    for po in sorted(root.glob("locale/*/LC_MESSAGES/*.po")):
        mo = po.with_suffix(".mo")
        if not mo.is_file() or mo.stat().st_mtime < po.stat().st_mtime:
            stale.append(po.relative_to(root).as_posix())
    return stale


def pytest_configure(config):
    """24p (S23c-regen-mo): пересъёмка эталонов при устаревшем `.mo` молча пишет в эталоны de/ru
    английские msgid — остановить прогон до первого теста."""
    names = regen_vars(os.environ)
    stale = stale_mo() if names else []
    if stale:
        pytest.exit(
            f"Пересъёмка эталонов ({', '.join(names)}) при устаревшем .mo: {', '.join(stale)}. "
            "Соберите .mo: `uv run python scripts/preflight.py --fast` (или polib save_as_mofile) "
            "и повторите.",
            returncode=4,
        )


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


def _born_tenant(config):
    """Тенант проверки копии: у части эталонов `connection.tenant` — `FakeTenant` схемы;
    тогда — несохранённый `Tenant` с конфигом эталона, все модули и языки."""
    from django.conf import settings
    from django.db import connection

    from apps.tenants.models import Tenant

    current = getattr(connection, "tenant", None)
    if isinstance(current, Tenant):
        return current
    langs = [code for code, _name in settings.LANGUAGES]
    return Tenant(
        schema_name=connection.schema_name,
        site_config=config or {},
        disabled_modules=[],
        enabled_locales=langs,
    )


def _axes_done(config, kind):
    """Порядок деплоя: шаг FB-31.7 `materialize_page_axes` (свои коды шаблонов категории,
    акции, группы → строки осей) идёт ДО переноса — кандидат строится по его итогу (копия
    кода не читает, Р3-A11)."""
    import copy

    from apps.core import page_axes_objects as pao

    step = {
        "category": pao.migrate_categories,
        "promo": pao.migrate_promos,
        "promo_group": pao.migrate_groups,
    }.get(kind)
    if step is None:
        return config
    from apps.core import page_axes_migration as pam

    out, result = step(copy.deepcopy(config or {}), pao.build_index())
    # шаг не должен отказать (иначе кандидат строился бы не по итогу деплоя)
    assert result.status in ("", pam.DONE, pam.SAME), (kind, result.status, result.notes)
    return out


def _born_page(real):
    """FB-33 M6b1b (Р3-A7, замок 106): режим «born» сторожей эталонов. Объект «не тронуто»,
    который витрина читает через `page()`, сначала становится своей копией — тем же путём, что
    перенос и сидер: `candidate(legacy=True)` → проверка писателя → запись с `src="seed"`
    (тенант эталонов часто не сохранён — блокировки `write_system` недоступны, поэтому
    значение пишется точечным `update`, как `_store`). Эталон обязан совпасть с «legacy»."""
    from apps.core import object_structure as ost

    made: set = set()  # объекты, рождённые здесь: тест может править их старые данные дальше

    def page(config, kind, obj, *, draft=None):
        target = obj
        if kind == "promo_group" and isinstance(obj, str):
            target = ost.group_page(obj)
            if target is None and obj:
                from apps.promotions.models import PromoGroupPage
                from apps.tenants import siteconfig

                host = siteconfig.promo_group_host(obj)
                target = PromoGroupPage.objects.create(key=obj, host=host, structure={})
        mark = (type(target).__name__, getattr(target, "pk", None)) if target is not None else None
        if mark in made:
            target.structure = {}  # копия обвязки — заново из старых данных объекта
        if target is not None and ost.state_of(target) == ost.STATE_LEGACY:
            made.add(mark)
            r = ost.ref(kind, target)
            body = ost.candidate(_axes_done(config, kind), r, target, legacy=True)
            value = ost._check(
                r,
                ost.materialize(kind, {**body, "src": "seed"}),
                system=True,
                tenant=_born_tenant(config),
            )
            type(target)._base_manager.filter(pk=target.pk).update(structure=value)
            target.structure = value
        return real(config, kind, target if target is not None else obj, draft=draft)

    return page


#: режим текущего теста сторожа эталонов (читает `golden_text`)
_GOLDEN_MODE = {"mode": "legacy"}
_PB_HOST_ATTR = re.compile(r' data-pb-host="[^"]*"')


def golden_text(html: str) -> str:
    """Текст для сверки с эталоном: в режиме «born» без `data-pb-host` — на своей структуре
    метка хоста не печатается (решение 19, §12.1; как `page_axes_migration._PB_HOST`)."""
    if _GOLDEN_MODE["mode"] == "born":
        return _PB_HOST_ATTR.sub("", html)
    return html


def golden_rewrites() -> bool:
    """Можно ли переснимать эталон в этом тесте (`<MOD>_GOLDEN=update`): только в режиме
    «legacy» — «born» обязан совпасть с эталоном, а не переписать его."""
    return _GOLDEN_MODE["mode"] != "born"


@pytest.fixture
def m6_golden_mode(request, monkeypatch):
    """«legacy» — объекты сторожа не тронуты (шов); «born» — копия рождается при чтении."""
    mode = getattr(request, "param", "legacy")
    if mode == "born":
        from apps.core import object_structure as ost

        monkeypatch.setattr(ost, "page", _born_page(ost.page))
    monkeypatch.setitem(_GOLDEN_MODE, "mode", mode)
    return mode


def pytest_generate_tests(metafunc):
    """Сторож эталонов (`M6_BORN_GOLDEN = True`) идёт в обоих режимах (§12.1)."""
    if getattr(metafunc.module, "M6_BORN_GOLDEN", False):
        if "m6_golden_mode" in metafunc.fixturenames:
            metafunc.parametrize("m6_golden_mode", ["legacy", "born"], indirect=True)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    """Замок FB-33 стопка 14: утечка схемы роняла воркер каскадом.

    Тест оставил на соединении схему тенанта или сам тенант (`connection.tenant = t` без
    возврата) — следующий `schema_context` «возвращает» соединение в эту схему, и любой
    `TenantFactory` дальше на воркере падает «Can't create tenant outside the public schema».
    Проверка — после разборки ВСЕХ фикстур теста (и monkeypatch), чтобы не ловить откаты.
    """
    result = yield
    from django.core.files.storage import default_storage
    from django.db import connection

    # 33f: `monkeypatch.setattr(default_storage, …)` вместе с подменой `STORAGES` — откат сажает метод
    # прежнего хранилища на новое, и следующий тест «удаляет» файл в чужой папке
    for name in ("delete", "exists", "save", "open", "url"):
        getattr(default_storage._wrapped, "__dict__", {}).pop(name, None)

    tenant = getattr(connection, "tenant", None)
    leaked = connection.schema_name, getattr(tenant, "schema_name", "public")
    if leaked != ("public", "public"):
        connection.set_schema_to_public()
        pytest.fail(
            f"тест оставил соединение в схеме тенанта {leaked} — верните public в finally "
            "(или `connection.tenant = before` в фикстуре)"
        )
    return result


#: FB-33 D1: транспорты `stripe`, которые ходят в сеть (какие есть в установленной версии).
_STRIPE_TRANSPORTS = (
    "RequestsClient",
    "HTTPXClient",
    "UrlFetchClient",
    "PycurlClient",
    "UrllibClient",
    "Urllib2Client",
    "AIOHTTPClient",
)
_STRIPE_SENDERS = ("request", "request_stream", "request_async", "request_stream_async")


@pytest.fixture(autouse=True, scope="session")
def _no_real_stripe_http():
    """FB-33 D1: тесты не ходят в Stripe по сети. Забытый мок раньше тихо уходил в
    `api.stripe.com` (и «проходил» на 401 или таймауте) — теперь тест падает с адресом вызова.
    Подменяются только настоящие транспорты; свой транспорт теста (наследник
    `stripe.HTTPClient` со своим `request`) и подмена `stripe.RequestsClient` не задеты."""
    from stripe import _http_client

    def blocker(name):
        def blocked(self, method=None, url=None, *args, **kwargs):
            pytest.fail(f"real Stripe HTTP in tests: {method} {url} via {name} — замокай вызов")

        blocked.blocked_in_tests = True
        return blocked

    saved = []
    for cls_name in _STRIPE_TRANSPORTS:
        cls = getattr(_http_client, cls_name, None)
        if cls is None:
            continue
        for sender in _STRIPE_SENDERS:
            if sender in vars(cls):
                saved.append((cls, sender, vars(cls)[sender]))
                setattr(cls, sender, blocker(f"{cls_name}.{sender}"))
    try:
        yield
    finally:
        for cls, sender, original in saved:
            setattr(cls, sender, original)
