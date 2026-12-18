"""FB-33 29d (`28h-cblock-orphans`): уборка сирот `media/cblock/` — фото C-блоков Студии.

Фото, загруженное на канве в неопубликованный черновик, остаётся в хранилище, если черновик
сбросили или блок удалили до публикации. Хранилище общее на все бизнесы (путь
`cblock/<uuid>.<ext>` без схемы), поэтому ссылки собираются по ВСЕМ бизнесам, включая
неактивные, и ДО листинга хранилища:

* `Tenant.site_config` целиком — опубликованное, черновики `_draft*` с переводами блоков;
* снимки отката `SiteConfigSnapshot.before`;
* места использования библиотеки медиа (`media_registry.used_paths` в схеме бизнеса: фото
  сущностей, своя структура, тексты; адреса S3 разрешаются по строкам `MediaAsset`);
* (30f) тексты схемы бизнеса — свои страницы (`ContentPage.body`/`body_i18n`), правовые тексты
  (`LegalDoc.text`), описания объектов со своей структурой и сама структура (с корзиной).

В строках `site_config`, снимков и текстов ссылкой считается любое вхождение `cblock/<имя>` — с
любым хостом и строкой запроса или вовсе без адреса (лишняя защита безвредна). Строка
`MediaAsset` сама по себе ссылкой НЕ считается: неиспользуемое фото C-блока уходит из «Medien»
вместе с файлом. Файл старше порога (сутки и не меньше жизни сессии) без ссылки удаляется
вместе со строкой `MediaAsset` (`--apply`; по умолчанию — `--dry-run`), только если он сирота в
ОБОИХ сборах ссылок — до листинга хранилища и после (30f: ссылка, появившаяся за время
листинга, файл спасает). Fail-closed: сбой чтения любого бизнеса, снимков, текстов, листинга или
второго сбора — ничего не удалять, ERROR в лог. Строка бизнеса без PG-схемы (сбой
провижининга) — не сбой: читается только его `site_config`. Удаление — только файлов прямо в
`CBLOCK_FOLDER`, без подпапок, `..`, скрытых имён и `\\`. Возраст файла на S3 — `LastModified`
из листинга (без запроса на каждый файл), иначе — `get_modified_time`.
"""

import logging
import re
from datetime import timedelta

from django.conf import settings
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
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
#: текстовые поля объектов со своей структурой, где владелец мог вписать адрес фото
_TEXT_FIELDS = ("description", "description_i18n", "structure")


class RefsUnavailable(RuntimeError):
    """Ссылки хоть одного бизнеса не прочитаны — удалять нельзя."""


class CleanupFailed(RuntimeError):
    """Уборка не прошла (ссылки или листинг не прочитаны) — задача beat падает громко."""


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


def _text_names(into: set) -> None:
    """30f (29-C-review-medium (1)): `cblock/<имя>` в текстах схемы — любым вхождением, а не
    только адресом, похожим на ссылку медиа (`media_registry._text_refs`). Вызывать в схеме."""
    from apps.core.media_registry import STRUCTURE_CHUNK, _structure_models
    from apps.core.models import ContentPage, LegalDoc

    pages = _manager(ContentPage).order_by().values_list("body", "body_i18n")
    for row in pages.iterator(chunk_size=STRUCTURE_CHUNK):
        _names_in(list(row), into)
    docs = _manager(LegalDoc).order_by().values_list("text", flat=True)
    for text in docs.iterator(chunk_size=STRUCTURE_CHUNK):
        _names_in(text, into)
    for model in _structure_models():
        names = {f.name for f in model._meta.get_fields()}
        fields = [f for f in _TEXT_FIELDS if f in names]
        if not fields:  # 30-CR: `values_list()` без полей вернул бы все колонки
            continue
        rows = _manager(model).order_by().values_list(*fields)
        for row in rows.iterator(chunk_size=STRUCTURE_CHUNK):
            _names_in(list(row), into)
    _photo_field_names(into)


def _photo_field_names(into: set) -> None:
    """30-CR (HIGH): поля фото реестра (`media_registry`) — любым вхождением `cblock/<имя>`, и в
    `url`: `used_paths` берёт только `path`, а баннер со своим адресом из «Medien» и перенесённый
    C-блок «Banner» хранят одно `url`. С корзиной — восстановленная запись вернётся с фото."""
    from itertools import chain

    from apps.booking.models import Service
    from apps.core.media_registry import (
        ROWS_CHUNK,
        _iter_gallery_fields,
        _iter_single_fields,
    )

    fields = [
        (qs.model, field) for qs, field in chain(_iter_gallery_fields(), _iter_single_fields())
    ]
    fields.append((Service, "image"))
    for model, field in fields:
        values = _manager(model).order_by().values_list(field, flat=True)
        for value in values.iterator(chunk_size=ROWS_CHUNK):
            _names_in(value, into)


def _tenant_schema_refs(tenant) -> tuple[set, set]:
    """(занятые пути, пути строк `MediaAsset` в `cblock/`) из схемы бизнеса."""
    from apps.core import media_registry
    from apps.core.models import MediaAsset

    with schema_context(tenant.schema_name):
        used = {p for p in media_registry.used_paths(tenant) if p.startswith(CBLOCK_FOLDER + "/")}
        _text_names(used)
        assets = set(MediaAsset.objects.filter(folder=CBLOCK_FOLDER).values_list("path", flat=True))
    return used, assets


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
            if isinstance(exc, ProgrammingError) and tenant.provisioning_status in _UNPROVISIONED:
                # 29-CR: схема есть, таблиц нет (регистрация упала, схему не сносим) — как без схемы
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
    files, modified = [], {}
    for page in paginator.paginate(Bucket=storage.bucket_name, Delimiter="/", Prefix=prefix):
        for entry in page.get("Contents", ()):
            key = entry.get("Key", "")
            if key == prefix or not key.startswith(prefix):
                continue
            name = key[len(prefix) :]
            files.append(name)
            if entry.get("LastModified") is not None:
                modified[name] = entry["LastModified"]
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
            self.stderr.write(f"cblock: не удалено {result['delete_failed']} — см. журнал")
