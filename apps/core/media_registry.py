"""CM-4: карта мест хранения FileRef-медиа + операции реестра.

Единственный источник знания «где лежат FileRef-копии» — используется
backfill-командой, write-back'ом alt и проверкой занятости перед удалением.
При добавлении НОВОГО места хранения медиа — дописать сюда (рассинхрон
всплывёт тестом test_media_registry_map_covers_known_fields).

Demo-FileRef (SVG-вьюха /medien/demo.svg, без "path") реестром игнорируются.
jobs.JobPhoto (ImageField) — отдельная система, вне CM-4.
FB-33 S3 (1.12): фото блоков — строка-адрес в данных блока (`data["url"]` «Bild», «Foto +
Text», помнящее фото «Text») во всём `site_config` (`page_blocks` всех хостов с переводами,
`sections` главной, черновик Студии, снимки версий) и в своей структуре объекта
(`OwnStructureMixin.structure` целиком) — тоже занятые пути (`_block_image_refs`): без этого
медиатека давала удалить фото блока. Ссылки из текста (блоки, структура, HTML страниц) только
защищают от удаления и в `backfill` не идут (`TEXT_SOURCE`); путь с `..`, ведущим `/`, `\\` или
схемой — не путь (`is_safe_path`). Только чтение; alt у блока своего нет — `write_back_alt`
блоки не трогает.
"""

import logging
import re
from urllib.parse import urlparse

from django.core.files.storage import default_storage

logger = logging.getLogger(__name__)


def _iter_gallery_fields():
    """(queryset, поле-СПИСОК FileRef) — галереи сущностей."""
    from apps.catalog.models import Product
    from apps.events.models import Event, Tour
    from apps.promotions.models import Promotion
    from apps.stays.models import StayUnit

    yield Product.objects.all(), "images"
    yield Promotion.objects.all(), "images"
    yield Event.objects.all(), "images"
    yield Tour.objects.all(), "images"  # MT-1: галерея тур-продукта
    yield StayUnit.objects.all(), "images"


def _iter_single_fields():
    """(queryset, поле-ОДИНОЧНЫЙ FileRef-dict)."""
    from apps.booking.models import Resource
    from apps.core.models import Banner, Extra
    from apps.events.models import BlogPost
    from apps.publishing.models import SocialPost

    yield BlogPost.objects.all(), "cover"
    yield SocialPost.objects.all(), "image"
    yield Extra.objects.all(), "image"
    yield Banner.objects.all(), "image"  # FB-29.2: фото баннеров из библиотеки
    yield Resource.objects.all(), "photo"


def _service_images():
    """Service.image — шим dict|list (UC4-3): нормализуем к списку."""
    from apps.booking.models import Service

    for svc in Service.objects.all():
        yield svc, "image", list(svc.images)


def _site_config_refs(tenant):
    """FileRef-списки внутри site_config (галерея главной + галереи архетипов)."""
    cfg = tenant.site_config or {}
    refs = list(cfg.get("gallery") or [])
    for arch in (cfg.get("archetypes") or {}).values():
        if isinstance(arch, dict):
            refs.extend(arch.get("gallery") or [])
    return [r for r in refs if isinstance(r, dict)]


_IMG_SRC_RE = re.compile(r"""<img\b[^>]*\bsrc\s*=\s*["']([^"']+)["']""", re.I)

#: происхождение ссылки: адрес из ТЕКСТА (данные блока, своя структура, HTML страниц) — только
#: защищает файл от удаления; в реестр (`backfill`) не идёт — текст пишет пользователь, а
#: хранилище общее на всех бизнесов (ревью S3: «Link» кнопки с чужим путём → удаление чужого
#: файла). Фото блоков заносятся в реестр при загрузке (`_register_asset`)
TEXT_SOURCE = "text"
#: строк своей структуры за одну выборку курсора
STRUCTURE_CHUNK = 500
#: признаки строки-ссылки (кроме `MEDIA_URL`): абсолютный адрес и картинка в HTML
_LINK_HINTS = ("http", "<img")


def is_safe_path(path) -> bool:
    """Путь хранилища относительный и без выхода из корня: не путь — ведущий `/`, `\\`,
    сегмент `..`, схема/диск (`:`) или пусто."""
    if not path or not isinstance(path, str):
        return False
    if path.startswith("/") or "\\" in path or ":" in path:
        return False
    return ".." not in path.split("/")


def _url_to_path(url: str, assets, prefix: str) -> tuple[str, str]:
    """(путь хранилища, адрес без строки запроса и фрагмента) по адресу файла.

    Локальное хранилище — путь адреса под `MEDIA_URL` (и абсолютный адрес своего хоста);
    S3 — адрес записи реестра (подписанные адреса меняют подпись), запасной ход — окончание
    адреса на путь записи (сменился домен S3/CDN). Небезопасный путь — пусто."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return "", ""
    bare = parsed._replace(query="", fragment="").geturl()
    path = ""
    if prefix.startswith("/"):
        if parsed.path.startswith(prefix):
            path = parsed.path[len(prefix) :]
    elif bare.startswith(prefix):
        path = bare[len(prefix) :]
    if not path:
        by_url, paths = assets()
        path = by_url.get(bare, "")
        if not path:
            parts = parsed.path.lstrip("/").split("/")
            path = next(
                (c for c in ("/".join(parts[i:]) for i in range(len(parts))) if c in paths), ""
            )
    return (path, bare) if is_safe_path(path) else ("", "")


def _strings(value):
    """Все строки внутри JSON-значения (данные блока, вложенные списки, переводы)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _text_refs(texts):
    """Ссылки на медиа в строках (адрес целиком или `<img src>` в HTML) — с пометкой
    `TEXT_SOURCE`. В разбор идут только строки, похожие на ссылку; записи реестра читаются
    одним запросом и только если адрес не под `MEDIA_URL`."""
    from django.conf import settings

    from apps.core.models import MediaAsset

    prefix = settings.MEDIA_URL or "/media/"
    cache = []

    def assets():
        if not cache:
            by_url, paths = {}, set()
            for url, path in MediaAsset.objects.exclude(path="").values_list("url", "path"):
                paths.add(path)
                if url:
                    by_url[url.split("#", 1)[0].split("?", 1)[0]] = path
            cache.append((by_url, paths))
        return cache[0]

    seen = set()
    for text in texts:
        if not text or text in seen:
            continue
        lower = text.lower()
        if prefix not in text and not any(h in lower for h in _LINK_HINTS):
            continue
        seen.add(text)
        candidates = _IMG_SRC_RE.findall(text) if "<img" in lower else [text]
        for url in candidates:
            path, bare = _url_to_path(url, assets, prefix)
            if path:
                yield {"path": path, "url": bare, "source": TEXT_SOURCE}


def _html_image_refs():
    """M21.8: картинки ВНУТРИ текста — свои страницы (импорт CS-Cart и «🖼 Bild»
    редактора) и правовые тексты. Без этого медиатека считала их свободными и давала
    удалить — страница «Versand» оставалась с битой картинкой. Только защита (`TEXT_SOURCE`)."""
    from apps.core.models import ContentPage, LegalDoc

    def texts():
        for page in ContentPage.objects.all():
            yield page.body
            for text in (page.body_i18n or {}).values():
                if isinstance(text, str):
                    yield text
        for doc in LegalDoc.objects.all():
            yield doc.text

    yield from _text_refs(texts())


def _structure_models():
    """Модели со своей структурой — по одному разу (виды делят модель)."""
    from apps.core import object_structure

    seen = []
    for kind in object_structure.KINDS:
        model = object_structure.model_of(kind)
        if model not in seen:
            seen.append(model)
    return seen


def _block_image_refs(tenant=None):
    """FB-33 S3: фото блоков — ВЕСЬ `site_config` (`page_blocks` с переводами, блоки главной
    `sections`, черновик Студии `_draft`, снимки `history`, `hero_image`, фото команды) и вся
    своя структура объектов (с корзиной: блоки удалённого в корзину объекта возвращаются вместе
    с ним). Наследующие структуры (без `USER_KEYS`) не выбираются; строки — курсором."""
    from apps.core import object_structure

    def texts():
        if tenant is not None:
            yield from _strings(tenant.site_config or {})
        keys = sorted(object_structure.USER_KEYS)
        for model in _structure_models():
            manager = getattr(model, "all_objects", model.objects)
            rows = (
                manager.filter(structure__has_any_keys=keys)
                .order_by()
                .values_list("structure", flat=True)
            )
            for value in rows.iterator(chunk_size=STRUCTURE_CHUNK):
                yield from _strings(value)

    yield from _text_refs(texts())


def iter_all_refs(tenant=None):
    """Все FileRef-dict'ы тенанта (включая копии) — генератор.

    tenant нужен только для site_config-галерей (None → пропустить их)."""
    for qs, field in _iter_gallery_fields():
        for obj in qs:
            for ref in getattr(obj, field) or []:
                if isinstance(ref, dict):
                    yield ref
    for qs, field in _iter_single_fields():
        for obj in qs:
            ref = getattr(obj, field)
            if isinstance(ref, dict) and ref:
                yield ref
    for _svc, _field, refs in _service_images():
        yield from refs
    yield from _html_image_refs()
    yield from _block_image_refs(tenant)
    if tenant is not None:
        yield from _site_config_refs(tenant)


def used_paths(tenant=None) -> set:
    """Множество storage-путей, на которые ссылается хоть одна сущность."""
    return {ref.get("path") for ref in iter_all_refs(tenant) if ref.get("path")}


def backfill(tenant=None) -> int:
    """Идемпотентный засев реестра из существующих FileRef-копий (unique path).

    Возвращает число созданных записей. Вызывать в схеме тенанта."""
    from apps.core.models import MediaAsset

    created = 0
    seen = set()
    for ref in iter_all_refs(tenant):
        if ref.get("source") == TEXT_SOURCE:
            continue  # ссылка из текста только защищает — в реестр не идёт
        path = ref.get("path")
        if not path or path in seen:
            continue
        if not is_safe_path(path):
            logger.warning("media registry: backfill skips unsafe path %r", path)
            continue
        seen.add(path)
        _, was_created = MediaAsset.objects.get_or_create(
            path=path,
            defaults={
                "url": ref.get("url", ""),
                "folder": path.split("/", 1)[0] if "/" in path else "",
                "mime_type": ref.get("mime_type", ""),
                "size": int(ref.get("size") or 0),
                "alt": ref.get("alt") or {},
            },
        )
        created += int(was_created)
    return created


def write_back_alt(path: str, alt: dict, tenant=None) -> int:
    """Обновить alt во ВСЕХ FileRef-копиях с данным path (+ site_config тенанта).

    Возвращает число обновлённых объектов. Источник рендера — FileRef, поэтому
    редактор alt на «Medien» обязан прописать его в копии."""
    updated = 0
    for qs, field in _iter_gallery_fields():
        for obj in qs:
            refs = getattr(obj, field) or []
            if _apply_alt(refs, path, alt):
                obj.save(update_fields=[field, "updated_at"])
                updated += 1
    for qs, field in _iter_single_fields():
        for obj in qs:
            ref = getattr(obj, field)
            if isinstance(ref, dict) and ref.get("path") == path:
                ref["alt"] = dict(alt)
                setattr(obj, field, ref)
                obj.save(update_fields=[field, "updated_at"])
                updated += 1
    for svc, field, refs in _service_images():
        if _apply_alt(refs, path, alt):
            svc.image = refs  # шим: запись всегда списком
            svc.save(update_fields=[field, "updated_at"])
            updated += 1
    if tenant is not None:
        cfg = tenant.site_config or {}
        changed = _apply_alt(cfg.get("gallery") or [], path, alt)
        for arch in (cfg.get("archetypes") or {}).values():
            if isinstance(arch, dict) and _apply_alt(arch.get("gallery") or [], path, alt):
                changed = True
        if changed:
            tenant.site_config = cfg
            tenant.save(update_fields=["site_config"])
            updated += 1
    return updated


def _apply_alt(refs: list, path: str, alt: dict) -> bool:
    changed = False
    for ref in refs:
        if isinstance(ref, dict) and ref.get("path") == path:
            ref["alt"] = dict(alt)
            changed = True
    return changed


def delete_unused(asset, tenant=None) -> bool:
    """Удалить файл+запись, ТОЛЬКО если path нигде не используется (защита от
    битых ссылок). True — удалено. Небезопасный путь (`is_safe_path`) — отказ без исключения:
    хранилище общее на всех бизнесов."""
    if asset.path and not is_safe_path(asset.path):
        logger.warning("media registry: refused to delete unsafe path %r", asset.path)
        return False
    if asset.path in used_paths(tenant):
        return False
    if asset.path and default_storage.exists(asset.path):
        default_storage.delete(asset.path)
    asset.delete()
    return True
