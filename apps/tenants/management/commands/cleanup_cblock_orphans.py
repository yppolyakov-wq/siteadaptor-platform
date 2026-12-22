"""FB-33 29d (`28h-cblock-orphans`): уборка сирот `media/cblock/` — фото C-блоков Студии.

Фото, загруженное на канве в неопубликованный черновик, остаётся в хранилище, если черновик
сбросили или блок удалили до публикации. Хранилище общее на все бизнесы (путь
`cblock/<uuid>.<ext>` без схемы), поэтому ссылки собираются по ВСЕМ бизнесам, включая
неактивные, и ДО листинга хранилища:

* `Tenant.site_config` целиком — опубликованное, черновики `_draft*` с переводами блоков;
* снимки отката `SiteConfigSnapshot.before`;
* места использования библиотеки медиа (`media_registry.used_paths` в схеме бизнеса: фото
  сущностей, своя структура, тексты; адреса S3 разрешаются по строкам `MediaAsset`);
* (30f, 31e) все текстовые и JSON-колонки моделей с контентом (`_content_models`, с корзиной):
  свои страницы, правовые тексты, объекты со своей структурой (описание, структура, блоки
  страницы события), владельцы фото. Строки без `cblock/` отсеивает SQL (`_rows_with_refs`).

В строках `site_config`, снимков и текстов ссылкой считается любое вхождение `cblock/<имя>` — с
любым хостом и строкой запроса или вовсе без адреса (лишняя защита безвредна). Строка
`MediaAsset` сама по себе ссылкой НЕ считается: неиспользуемое фото C-блока уходит из «Medien»
вместе с файлом. Файл старше порога (сутки и не меньше жизни сессии) без ссылки удаляется
вместе со строкой `MediaAsset` (`--apply`; по умолчанию — `--dry-run`), только если он сирота в
ОБОИХ сборах ссылок — до листинга хранилища и после (30f: ссылка, появившаяся за время
листинга, файл спасает). Fail-closed: сбой чтения любого бизнеса, снимков, текстов, листинга или
второго сбора — ничего не удалять, ERROR в лог. Строка бизнеса без PG-схемы или со схемой без
единой таблицы (сбой провижининга) — не сбой: читается только его `site_config`; схема,
мигрированная частично, — сбой (31e). Файл не удалился — остальные удаляются, затем команда и
задача падают. Удаление — только файлов прямо в
`CBLOCK_FOLDER`, без подпапок, `..`, скрытых имён и `\\`. Возраст файла на S3 — `LastModified`
из листинга (без запроса на каждый файл), иначе — `get_modified_time`.
"""

import logging
import re
from datetime import timedelta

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
#: строк снимков отката за одну выборку курсора
SNAPSHOT_CHUNK = 200
#: имя файла в `cblock/` внутри строки-ссылки
_REF_RE = re.compile(re.escape(CBLOCK_FOLDER) + r"/([A-Za-z0-9][A-Za-z0-9._-]*)")
_SAFE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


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
    from apps.core.media_registry import _strings

    for text in _strings(value):
        if CBLOCK_FOLDER in text:
            for name in _REF_RE.findall(text):
                # 29-CR: «…/cblock/x.jpg.» в тексте — точка предложения не отрывает ссылку
                into.add(f"{CBLOCK_FOLDER}/{name}")
                into.add(f"{CBLOCK_FOLDER}/{name.rstrip('._-')}")


def _manager(model):
    """Менеджер со строками корзины, если он есть: удалённое в корзину возвращается с фото."""
    return getattr(model, "all_objects", model.objects)


def _content_models() -> list:
    """Модели схемы бизнеса, в чьих строках владелец мог оставить адрес фото: свои страницы,
    правовые тексты, объекты со своей структурой, владельцы фото реестра (`media_registry`)."""
    from itertools import chain

    from apps.booking.models import Service
    from apps.core import media_registry
    from apps.core.models import ContentPage, LegalDoc

    photos = chain(media_registry._iter_gallery_fields(), media_registry._iter_single_fields())
    found = [ContentPage, LegalDoc, *media_registry._structure_models()]
    found += [*(qs.model for qs, _field in photos), Service]
    return list(dict.fromkeys(found))


def _rows_with_refs(model):
    """Строки модели (с корзиной), где `cblock/` есть хоть в одной текстовой или JSON-колонке.

    31e (30-C-review-medium (1)): отбор в SQL — в Python не тянем тексты всех бизнесов. `Cast` в
    `text` — ко ВСЕМ колонкам: `__contains` у `JSONField` — это `@>` (вхождение объекта), он
    отсеял бы ссылки, и живые файлы удалились бы. `/` в `jsonb::text` не экранируется. Колонки —
    по типу, а не списком имён: фото ведущих и отзывов события лежат в `details`, а не в
    описании; забытая колонка здесь стоит удалённого живого фото."""
    fields = [
        f.name
        for f in model._meta.concrete_fields
        if isinstance(f, (models.CharField, models.TextField, models.JSONField))
    ]
    if not fields:  # 30-CR: `values_list()` без полей вернул бы все колонки
        return model.objects.none().values_list("pk")
    texts = {f"text{i}": Cast(name, models.TextField()) for i, name in enumerate(fields)}
    has_ref = models.Q()
    for alias in texts:
        has_ref |= models.Q(**{f"{alias}__contains": f"{CBLOCK_FOLDER}/"})
    return _manager(model).order_by().alias(**texts).filter(has_ref).values_list(*fields)


def _text_names(into: set) -> None:
    """`cblock/<имя>` в строках схемы — любым вхождением, а не только адресом, похожим на ссылку
    медиа (`media_registry._text_refs`): 30f — тексты и своя структура, 30-CR (HIGH) — поля фото
    (`used_paths` берёт только `path`, а баннер из «Medien» хранит одно `url`), 31e — все
    текстовые и JSON-колонки этих моделей. Вызывать в схеме."""
    from apps.core.media_registry import ROWS_CHUNK

    for model in _content_models():
        for row in _rows_with_refs(model).iterator(chunk_size=ROWS_CHUNK):
            _names_in(list(row), into)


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
    """Есть ли в самой схеме хоть одна таблица. Не `introspection.table_names()`: при
    `search_path` «схема, public» он видит и таблицы public."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = %s)", [schema])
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
    from apps.tenants.models import SiteConfigSnapshot, Tenant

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
                logger.info(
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
    snapshots = SiteConfigSnapshot.objects.order_by().values_list("before", flat=True)
    for before in snapshots.iterator(chunk_size=SNAPSHOT_CHUNK):
        _names_in(before, used)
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


def _orphans(used: set) -> tuple[list, int, int]:
    """(пути-сироты старше суток, файлов в папке, пропущено). Сбой листинга — исключение."""
    # 29-CR: без предпроверки `exists` — у S3 «папка» не объект, `exists("cblock")` ложно
    # при полном листинге; пусто только у локального хранилища без папки
    try:
        files, listed = _listing()
    except FileNotFoundError:
        return [], 0, 0
    cutoff = timezone.now() - CBLOCK_ORPHAN_MIN_AGE
    orphans, skipped = [], 0
    for name in files:
        path = safe_cblock_path(name)
        if not path:
            logger.warning("cblock orphans: unsafe name %r skipped", name)
            skipped += 1
            continue
        if path in used:
            continue
        try:
            modified = listed.get(name) or default_storage.get_modified_time(path)
        except Exception:  # noqa: BLE001 — возраст не узнать: fail-closed, не удаляем
            logger.warning("cblock orphans: no mtime for %s, kept", path, exc_info=True)
            skipped += 1
            continue
        if modified < cutoff:
            orphans.append(path)
    return orphans, len(files), skipped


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


def cleanup(*, apply: bool) -> dict:
    """Найти (и при `apply` удалить) сирот `cblock/`. Счёт — в лог и в результат."""
    result = {
        "files": 0,
        "orphans": 0,
        "deleted": 0,
        "delete_failed": 0,
        "skipped": 0,
        "failed": False,
    }
    try:
        used, assets = collect_refs()
        orphans, result["files"], result["skipped"] = _orphans(used)
        # 30f (29-C-review-medium (2)): ссылка могла появиться за время листинга — удаляем только
        # сироту обоих сборов; сбой второго сбора — как первого
        used_again, assets_again = collect_refs() if orphans else (set(), {})
    except Exception:
        logger.exception("cblock orphans: references or listing unavailable — nothing deleted")
        result["failed"] = True
        return result
    orphans = [path for path in orphans if path not in used_again]
    for path, schemas in assets_again.items():
        known = assets.setdefault(path, [])
        known.extend(s for s in schemas if s not in known)
    result["orphans"] = len(orphans)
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

    def handle(self, *args, apply=False, **options):
        result = cleanup(apply=apply)
        if result["failed"]:
            raise CommandError("cblock: ссылки или листинг не прочитаны — ничего не удалено")
        mode = "apply" if apply else "dry-run"
        self.stdout.write(
            f"[{mode}] cblock: файлов {result['files']}, сирот {result['orphans']}, "
            f"удалено {result['deleted']}, пропущено {result['skipped']}"
        )
        if result["delete_failed"]:
            # 31e (30-C-review-low (4)): весь список пройден, но код возврата — не 0
            raise CommandError(f"cblock: не удалено {result['delete_failed']} — см. журнал")
