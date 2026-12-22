"""FB-33 29d (`28h-cblock-orphans`): уборка сирот `media/cblock/` — фото C-блоков Студии.

Фото, загруженное на канве в неопубликованный черновик, остаётся в хранилище, если черновик
сбросили или блок удалили до публикации. Хранилище общее на все бизнесы (путь
`cblock/<uuid>.<ext>` без схемы), поэтому ссылки собираются по ВСЕМ бизнесам, включая
неактивные, и ДО листинга хранилища:

* `Tenant.site_config` целиком — опубликованное, черновики `_draft*` с переводами блоков;
* места использования библиотеки медиа (`media_registry.used_paths` в схеме бизнеса: адреса S3
  разрешаются по строкам `MediaAsset`);
* (31-CR) ВСЕ модели схемы бизнеса (`tenant_models`) и наши модели public (`shared_models`: снимки
  отката, портал) — каждая колонка, кроме чисел и дат, с корзиной. Списка моделей нет нарочно: он
  трижды не видел живых ссылок. Исключение — только `NOT_REFS`, с причиной. Строки без `cblock`
  отсеивает SQL (`_rows_with_refs`). Вне БД ссылки живут не дольше порога возраста: сессия
  (черновик Студии) и ссылка «Teilen» (7 суток).

В строках `site_config`, снимков и текстов ссылкой считается любое вхождение `cblock/<имя>` — с
любым хостом и строкой запроса или вовсе без адреса (лишняя защита безвредна). Строка
`MediaAsset` сама по себе ссылкой НЕ считается: неиспользуемое фото C-блока уходит из «Medien»
вместе с файлом. Файл старше порога (сутки и не меньше жизни сессии) без ссылки удаляется
вместе со строкой `MediaAsset` (`--apply`; по умолчанию — `--dry-run`), только если он сирота в
ОБОИХ сборах ссылок — до листинга хранилища и после (30f: ссылка, появившаяся за время
листинга, файл спасает). Fail-closed: сбой чтения любого бизнеса, снимков, текстов, листинга или
второго сбора — ничего не удалять, ERROR в лог. Строка бизнеса без PG-схемы или со схемой без
единой таблицы при сбое провижининга — не сбой: читается только его `site_config`; у готового
бизнеса нет схемы — сбой (31-CR); схема,
мигрированная частично, — сбой (31e). Файл не удалился — остальные удаляются, затем команда и
задача падают. Предохранитель по объёму (31-CR2, `_guard`): база ответила пусто без ошибки — ни
один файл папки не занят, или сирот подозрительно много — ноль удалений, ERROR с цифрами, команда
и задача падают; обход — только флаг команды `--allow-mass-delete`. Удаление — только файлов прямо в
`CBLOCK_FOLDER`, без подпапок, `..`, скрытых имён и `\\`. Возраст файла на S3 — `LastModified`
из листинга (без запроса на каждый файл), иначе — `get_modified_time`.
"""

import json
import logging
import re
from datetime import timedelta
from urllib.parse import unquote

from django.conf import settings
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, models
from django.db.models.functions import Cast
from django.db.utils import ProgrammingError
from django.utils import timezone
from django_tenants.utils import get_public_schema_name, schema_context, schema_exists

from apps.catalog.images import CBLOCK_FOLDER

logger = logging.getLogger(__name__)

#: файл моложе — не трогаем: загрузка на канве до сохранения черновика и (29-CR) блок, который
#: есть только в сессионном черновике `site_preview_draft` — сессия в кэше живёт
#: `SESSION_COOKIE_AGE`, её ссылки уборке не видны. «Старше суток» решения 4 — нижняя граница.
_SESSION_AGE = timedelta(seconds=settings.SESSION_COOKIE_AGE)
CBLOCK_ORPHAN_MIN_AGE = max(timedelta(days=1), _SESSION_AGE) + timedelta(days=1)
#: статусы провижининга, при которых схема может быть без таблиц (сбой регистрации)
_UNPROVISIONED = ("failed", "pending")
#: 31-CR2, предохранитель (`_guard`). Обычная неделя — единицы брошенных черновиков. Не удаляем:
#: - сирот больше `ORPHAN_GUARD_MIN` И больше этой доли от суммы «сироты + занятые файлы»: база
#:   могла ответить частично. Число — чтобы маленькая папка (две сироты на один живой файл) не
#:   блокировала уборку навсегда; это и есть наибольшая тихая потеря такой папки за прогон;
#: - сирот больше `ORPHAN_GUARD_MAX` при любой доле: на большой папке доля потерю прячет.
ORPHAN_GUARD_SHARE = 0.25
ORPHAN_GUARD_MIN = 5
ORPHAN_GUARD_MAX = 50
#: строк снимков отката за одну выборку курсора
SNAPSHOT_CHUNK = 200
#: имя файла в `cblock/` внутри строки-ссылки
_REF_RE = re.compile(re.escape(CBLOCK_FOLDER) + r"(?:\\*/)+([A-Za-z0-9][A-Za-z0-9._-]*)")
_SAFE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


#: виды колонок, где адреса быть не может; прочие, и неизвестные тоже, читаются как текст
NO_TEXT = frozenset(
    "AutoField BigAutoField SmallAutoField BigIntegerField IntegerField SmallIntegerField "
    "PositiveBigIntegerField PositiveIntegerField PositiveSmallIntegerField BooleanField "
    "DateField DateTimeField TimeField DurationField DecimalField FloatField UUIDField "
    "GenericIPAddressField BinaryField".split()
)
#: Модели, чьё вхождение — НЕ ссылка (причина обязательна; замок `test_fb33_s31cr_orphans_all`)
NOT_REFS = {
    "core.MediaAsset": "реестр «Medien»: строка есть у каждой загрузки; неиспользуемое уходит с ней",
}


class RefsUnavailable(RuntimeError):
    """Ссылки хоть одного бизнеса не прочитаны — удалять нельзя."""


class CleanupFailed(RuntimeError):
    """Уборка не прошла (ссылки или листинг не прочитаны, файл не удалился) — задача beat
    падает громко."""


def safe_cblock_path(name) -> str:
    """Путь `cblock/<имя>` для имени из листинга — или пусто, если имя не простое имя файла."""
    from apps.core.media_registry import is_safe_path

    if not isinstance(name, str) or not _SAFE_NAME_RE.fullmatch(name) or ".." in name:
        return ""
    path = f"{CBLOCK_FOLDER}/{name}"
    return path if is_safe_path(path) else ""


def _names_in(value, into: set) -> None:
    """Имена из значения колонки. 31-CR: ссылка — любое вхождение, в JSON и в ключе словаря
    (`str` JSON-значения целиком), и с закодированным адресом (`%2F`, `\\/`, `//`)."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if CBLOCK_FOLDER in text:
        for name in {*_REF_RE.findall(text), *_REF_RE.findall(unquote(text))}:
            # 29-CR: «…/cblock/x.jpg.» в тексте — точка предложения не отрывает ссылку
            into.add(f"{CBLOCK_FOLDER}/{name}")
            into.add(f"{CBLOCK_FOLDER}/{name.rstrip('._-')}")


def _is_text(field) -> bool:
    """Колонка, где может лежать адрес. По виду хранения, а не списком классов полей."""
    return field.concrete and not field.is_relation and field.get_internal_type() not in NO_TEXT


def _models_of(app_names) -> list:
    """Все модели приложений с хранимой таблицей, кроме `NOT_REFS`, — по порядку реестра Django."""
    from django.apps import apps

    return [
        m
        for config in apps.get_app_configs()
        if config.name in app_names
        for m in config.get_models(include_auto_created=True)
        if m._meta.managed and not m._meta.proxy and m._meta.label not in NOT_REFS
    ]


def tenant_models() -> list:
    """31-CR (HIGH): ВСЕ модели схемы бизнеса. Прежний список «моделей с контентом» трижды не
    видел живых ссылок (стопки 29, 30, 31: баннеры, рассылки, тариф); новая модель теперь входит
    сама. Журнал помощника (`AssistantChange`) — не место живой ссылки (откат фото не возвращает),
    читается как все: лишняя защита безвредна."""
    return _models_of(set(settings.TENANT_APPS))


def shared_models() -> list:
    """Наши модели public: бизнесы, снимки, портал. Сторонние (Stripe, сессии) адресов фото
    Студии не держат; у приложений из обоих списков таблицы public читаются здесь."""
    return _models_of({name for name in settings.SHARED_APPS if name.startswith("apps.")})


def _rows_with_refs(model):
    """`::text` колонок тех строк модели (с корзиной), где есть `cblock`.

    31e (30-C-review-medium (1)): отбор в SQL — в Python не тянем тексты всех бизнесов. `Cast` в
    `text` — ко ВСЕМ колонкам: `__contains` у `JSONField` — это `@>` (вхождение объекта), он
    отсеял бы ссылки, и живые файлы удалились бы. Менеджер — `_base_manager`: менеджер модели
    вправе скрывать строки (корзина), а их фото живые."""
    fields = [f.attname for f in model._meta.concrete_fields if _is_text(f)]
    rows = model._base_manager.order_by()
    if not fields:  # 30-CR: `values_list()` без полей вернул бы все колонки
        return rows.none().values_list("pk")
    texts = {f"ref{i}text": Cast(name, models.TextField()) for i, name in enumerate(fields)}
    has_ref = models.Q()
    for alias in texts:
        has_ref |= models.Q(**{f"{alias}__contains": CBLOCK_FOLDER})
    return rows.annotate(**texts).filter(has_ref).values_list(*texts)


def _text_names(into: set, found_models=None) -> None:
    """`cblock/<имя>` в любой колонке любой модели схемы (`tenant_models`) — любым вхождением, а
    не только адресом, похожим на ссылку медиа. Вызывать в схеме."""
    from apps.core.media_registry import ROWS_CHUNK

    for model in tenant_models() if found_models is None else found_models:
        for row in _rows_with_refs(model).iterator(chunk_size=ROWS_CHUNK):
            for text in row:
                _names_in(text or "", into)


def _tenant_schema_refs(tenant) -> tuple[set, set]:
    """(занятые пути, пути строк `MediaAsset` в `cblock/`) из схемы бизнеса."""
    from apps.core import media_registry
    from apps.core.models import MediaAsset

    with schema_context(tenant.schema_name):
        used = {p for p in media_registry.used_paths(tenant) if p.startswith(CBLOCK_FOLDER + "/")}
        _text_names(used)
        # 31e (30-C-review-low (6)): и по пути — строка с чужим `folder` иначе пережила бы файл
        rows = MediaAsset.objects.filter(
            models.Q(folder=CBLOCK_FOLDER) | models.Q(path__startswith=f"{CBLOCK_FOLDER}/")
        )
        assets = set(rows.values_list("path", flat=True))
    return used, assets


def _schema_has_tables(schema: str) -> bool:
    """Есть ли в самой схеме хоть одна таблица (журнал миграций один — ещё пусто). Не `introspection.table_names()`: при
    `search_path` «схема, public» он видит и таблицы public."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_tables "
            "WHERE schemaname = %s AND tablename <> 'django_migrations')",
            [schema],
        )
        return cursor.fetchone()[0]


def _is_unprovisioned(tenant, exc: Exception) -> bool:
    """29-CR: схема есть, а таблиц нет вовсе (регистрация упала, схему не сносим) — ссылок в ней
    быть не может. 31e (30-C-review-low (5)): хоть одна таблица есть — схема мигрирована
    частично, что в ней осталось, неизвестно: fail-closed. Сбой проверки — тоже."""
    if not isinstance(exc, ProgrammingError) or tenant.provisioning_status not in _UNPROVISIONED:
        return False
    try:
        partial = _schema_has_tables(tenant.schema_name)
    except Exception:
        logger.error("cblock orphans: schema %s unreadable", tenant.schema_name, exc_info=exc)
        logger.exception("cblock orphans: table check failed for %s", tenant.schema_name)
        raise RefsUnavailable(tenant.schema_name) from exc
    if partial:
        logger.error(
            "cblock orphans: schema %s partially migrated (%s) — finish or drop it, "
            "cleanup is blocked",
            tenant.schema_name,
            tenant.provisioning_status,
        )
    return not partial


def collect_refs() -> tuple[set, dict]:
    """(занятые пути `cblock/…`, путь → схемы со строкой `MediaAsset`). Сбой — `RefsUnavailable`."""
    from apps.tenants.models import Tenant

    used: set = set()
    assets: dict = {}
    tenants = Tenant.objects.exclude(schema_name=get_public_schema_name()).order_by("pk")
    for tenant in tenants.iterator(chunk_size=SNAPSHOT_CHUNK):
        _names_in(tenant.site_config or {}, used)
        try:
            schema_used, schema_assets = _tenant_schema_refs(tenant)
        except Exception as exc:
            try:
                exists = schema_exists(tenant.schema_name)
            except Exception:
                # 30f (29-C-review-low (5)): сбой проверки не прячет исходную ошибку — в журнале обе
                logger.error(
                    "cblock orphans: schema %s unreadable", tenant.schema_name, exc_info=exc
                )
                logger.exception("cblock orphans: schema_exists failed for %s", tenant.schema_name)
                raise RefsUnavailable(tenant.schema_name) from exc
            if not exists:
                # 31-CR: у рабочего бизнеса схемы нет — авария (переименована, восстанавливается):
                # его ссылки неизвестны, удалять нельзя
                if tenant.provisioning_status not in _UNPROVISIONED:
                    logger.error(
                        "cblock orphans: schema %s of a %s tenant is missing, cleanup is blocked",
                        tenant.schema_name,
                        tenant.provisioning_status,
                        exc_info=exc,
                    )
                    raise RefsUnavailable(tenant.schema_name) from exc
                logger.warning(
                    "cblock orphans: schema %s missing, site_config only", tenant.schema_name
                )
                continue
            if _is_unprovisioned(tenant, exc):
                logger.warning(
                    "cblock orphans: schema %s not provisioned (%s), site_config only",
                    tenant.schema_name,
                    tenant.provisioning_status,
                )
                continue
            raise RefsUnavailable(tenant.schema_name) from exc
        used |= schema_used
        for path in schema_assets:
            assets.setdefault(path, []).append(tenant.schema_name)
    # 31-CR: public целиком — снимки отката, колонки `Tenant` вне `site_config` (и строка
    # самой платформы), карточки и лого портала
    with schema_context(get_public_schema_name()):
        _text_names(used, shared_models())
    return used, assets


def _listing() -> tuple[list, dict]:
    """(имена файлов прямо в `cblock/`, имя → `LastModified`). Подпапки не обходим.

    30f (29-C-review-low (8)): у S3 возраст берётся из того же листинга (`list_objects`, как
    `S3Storage.listdir`), без HEAD на каждый файл; у прочих хранилищ — пустой словарь."""
    storage = default_storage
    if not hasattr(storage, "bucket"):
        _dirs, files = storage.listdir(CBLOCK_FOLDER)
        return files, {}
    prefix = storage._normalize_name(CBLOCK_FOLDER).rstrip("/") + "/"
    paginator = storage.connection.meta.client.get_paginator("list_objects")
    files, modified, cut = [], {}, False
    for page in paginator.paginate(Bucket=storage.bucket_name, Delimiter="/", Prefix=prefix):
        cut = bool(page.get("IsTruncated"))
        for entry in page.get("Contents", ()):
            key = entry.get("Key", "")
            if key == prefix or not key.startswith(prefix):
                continue
            name = key[len(prefix) :]
            files.append(name)
            if entry.get("LastModified") is not None:
                modified[name] = entry["LastModified"]
    if cut:
        # 31f: за последней страницей есть ещё, но маркера нет — botocore молча закончил обход.
        # Удалится меньше, а не больше: остаток доберёт следующий прогон
        logger.warning("cblock orphans: S3 listing cut after %s files (no marker)", len(files))
    return files, modified


def _orphans(used: set) -> tuple[list, set, int, int]:
    """(пути-сироты старше порога, занятые пути, файлов в папке, пропущено). Сбой листинга —
    исключение."""
    # 29-CR: без предпроверки `exists` — у S3 «папка» не объект, `exists("cblock")` ложно
    # при полном листинге; пусто только у локального хранилища без папки
    try:
        files, listed = _listing()
    except FileNotFoundError:
        return [], set(), 0, 0
    cutoff = timezone.now() - CBLOCK_ORPHAN_MIN_AGE
    orphans, live, skipped = [], set(), 0
    for name in files:
        path = safe_cblock_path(name)
        if not path:
            logger.warning("cblock orphans: unsafe name %r skipped", name)
            skipped += 1
            continue
        if path in used:
            live.add(path)
            continue
        try:
            modified = listed.get(name) or default_storage.get_modified_time(path)
        except Exception:  # noqa: BLE001 — возраст не узнать: fail-closed, не удаляем
            logger.warning("cblock orphans: no mtime for %s, kept", path, exc_info=True)
            skipped += 1
            continue
        if modified < cutoff:
            orphans.append(path)
    return orphans, live, len(files), skipped


def _guard(orphans: int, live: int) -> str:
    """31-CR2: причина не удалять (с цифрами) или пусто. `live` — файлы папки, занятые в ОБОИХ
    сборах ссылок: база, ответившая пусто хотя бы раз, даёт ноль."""
    if not orphans:
        return ""
    if not live:
        return f"no file of the folder is referenced, {orphans} orphan(s)"
    share = orphans / (orphans + live)
    if orphans > ORPHAN_GUARD_MAX or (orphans > ORPHAN_GUARD_MIN and share > ORPHAN_GUARD_SHARE):
        return (
            f"{orphans} orphan(s) against {live} referenced file(s), {share:.0%}; limits: "
            f"{ORPHAN_GUARD_MIN} files and {ORPHAN_GUARD_SHARE:.0%}, or {ORPHAN_GUARD_MAX} files"
        )
    return ""


def _delete(path: str, schemas: list) -> bool:
    from apps.core.models import MediaAsset

    # 29-CR: сначала строки реестра, потом файл — сбой строки оставит файл (следующий прогон
    # повторит), а не строку библиотеки на несуществующий файл
    try:
        for schema in schemas:
            with schema_context(schema):
                MediaAsset.objects.filter(path=path).delete()
        default_storage.delete(path)
    except Exception:  # noqa: BLE001 — один файл не валит уборку, причина в лог
        logger.exception("cblock orphans: delete failed for %s", path)
        return False
    return True


def cleanup(*, apply: bool, allow_mass_delete: bool = False) -> dict:
    """Найти (и при `apply` удалить) сирот `cblock/`. Счёт — в лог и в результат.

    `blocked` — причина предохранителя (`_guard`), и при `apply=False`: отчёт показывает, что он
    сработал бы. `allow_mass_delete` снимает только его, не сбой чтения."""
    result = {
        "files": 0,
        "orphans": 0,
        "live": 0,
        "deleted": 0,
        "delete_failed": 0,
        "skipped": 0,
        "blocked": "",
        "failed": False,
    }
    try:
        used, assets = collect_refs()
        orphans, live, result["files"], result["skipped"] = _orphans(used)
        # 30f (29-C-review-medium (2)): ссылка могла появиться за время листинга — удаляем только
        # сироту обоих сборов; сбой второго сбора — как первого
        used_again, assets_again = collect_refs() if orphans else (live, {})
    except Exception:
        logger.exception("cblock orphans: references or listing unavailable — nothing deleted")
        result["failed"] = True
        return result
    orphans = [path for path in orphans if path not in used_again]
    for path, schemas in assets_again.items():
        known = assets.setdefault(path, [])
        known.extend(s for s in schemas if s not in known)
    result["orphans"], result["live"] = len(orphans), len(live & used_again)
    for path in orphans:  # список — для сверки с живыми баннерами до `--apply` и след удалённого
        logger.info("cblock orphans: orphan %s", path)
    result["blocked"] = _guard(result["orphans"], result["live"])
    if result["blocked"] and apply and not allow_mass_delete:
        logger.error("cblock orphans: %s — nothing deleted", result["blocked"])
        return result
    if result["blocked"]:
        note = "guard bypassed by --allow-mass-delete" if apply else "guard would stop --apply"
        logger.warning("cblock orphans: %s: %s", note, result["blocked"])
    if apply:
        result["deleted"] = sum(_delete(path, assets.get(path, [])) for path in orphans)
        result["delete_failed"] = len(orphans) - result["deleted"]
    logger.info("cblock orphans (%s): %s", "apply" if apply else "dry-run", result)
    return result


class Command(BaseCommand):
    help = (
        "Сироты media/cblock/ (фото C-блоков без ссылки, старше суток): --dry-run; --apply удаляет."
    )

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Только отчёт (по умолчанию).")
        mode.add_argument("--apply", action="store_true", help="Удалять файлы и строки MediaAsset.")
        parser.add_argument(
            "--allow-mass-delete",
            action="store_true",
            help="Снять предохранитель по объёму — только после сверки списка сирот из --dry-run.",
        )

    def handle(self, *args, apply=False, allow_mass_delete=False, **options):
        result = cleanup(apply=apply, allow_mass_delete=allow_mass_delete)
        if result["failed"]:
            raise CommandError("cblock: ссылки или листинг не прочитаны — ничего не удалено")
        mode = "apply" if apply else "dry-run"
        self.stdout.write(
            f"[{mode}] cblock: файлов {result['files']}, занято {result['live']}, "
            f"сирот {result['orphans']}, удалено {result['deleted']}, пропущено {result['skipped']}"
        )
        if result["blocked"] and allow_mass_delete:
            self.stdout.write(f"cblock: предохранитель снят флагом — {result['blocked']}")
        elif result["blocked"]:
            text = (
                f"cblock: предохранитель — {result['blocked']}. Проверить базу и список сирот "
                "в журнале; удалить всё равно — --apply --allow-mass-delete"
            )
            if apply:
                raise CommandError(f"{text}. Ничего не удалено")
            self.stdout.write(f"{text}. С --apply удаления не будет")
        if result["delete_failed"]:
            # 31e (30-C-review-low (4)): весь список пройден, но код возврата — не 0
            raise CommandError(f"cblock: не удалено {result['delete_failed']} — см. журнал")
