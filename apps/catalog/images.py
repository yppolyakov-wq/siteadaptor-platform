"""Сохранение картинок товара в FileRef-envelope (доп. 2.2).

Формат элемента Product.images:
  {"id","url","alt":{de,en},"mime_type","size","is_primary","sort_order"}
"""

import logging
import uuid

from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.db import DatabaseError, InterfaceError, ProgrammingError, connection, transaction
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _
from PIL import Image, UnidentifiedImageError
from PIL.Image import DecompressionBombError
from psycopg.errors import UndefinedTable

MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}

logger = logging.getLogger(__name__)
_EXT = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
_MIME = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


def validate_image(uploaded, *, max_bytes=MAX_IMAGE_BYTES) -> str:
    """Проверяет размер и реальный формат (через Pillow). Возвращает формат."""
    if uploaded.size > max_bytes:
        raise ValidationError(_("Image too large (max 5 MB)."))
    try:
        # SEC-G2: декодеры прочих форматов (TIFF/EPS/BMP…) к файлу не подпускаем —
        # большинство CVE Pillow именно там; принимаем только то, что и так разрешено.
        img = Image.open(uploaded, formats=list(_MIME))
        img.verify()  # проверка целостности
        fmt = img.format
    except UnidentifiedImageError as exc:
        # С whitelist форматов любой чужой формат (GIF/TIFF/BMP…) не распознаётся —
        # подсказка про допустимые форматы полезнее, чем «не картинка».
        raise ValidationError(_("Allowed formats: JPEG, PNG, WEBP.")) from exc
    except (
        OSError,
        SyntaxError,
        ValueError,
        DecompressionBombError,
    ) as exc:
        # SyntaxError/ValueError: Pillow на битых чанках (напр. «broken PNG file»)
        # — отдаём чистый 400, а не 500 (важно для замены фото на канве редактора).
        # DecompressionBombError: маленький файл с огромными размерами (bomb) → 400.
        raise ValidationError(_("Not a valid image file.")) from exc
    finally:
        uploaded.seek(0)
    if fmt == "MPO":
        # Камера iPhone (и многие Android) пишет JPEG с доп. кадром (Multi-Picture Format):
        # Pillow называет его MPO, браузеры показывают как обычный JPEG.
        fmt = "JPEG"
    if fmt not in ALLOWED_FORMATS:
        raise ValidationError(_("Allowed formats: JPEG, PNG, WEBP."))
    if fmt == "JPEG" and _too_many_scans(uploaded):
        raise ValidationError(_("Dieses Foto konnten wir nicht verarbeiten."))
    return fmt


#: Проходов («сканов») в JPEG: обычный снимок — 1, прогрессивный — около 10. Каждый заставляет пройти
#: весь кадр, а весит сотню байт: лёгкий файл с тысячами сканов занимал бы воркер минутами.
MAX_JPEG_SCANS = 64


def _too_many_scans(uploaded) -> bool:
    """Считаем метки начала скана, не раскрывая кадр (у PNG и WEBP сканов нет)."""
    uploaded.seek(0)
    try:
        data = uploaded.read()
        return data[:2] == b"\xff\xd8" and data.count(b"\xff\xda") > MAX_JPEG_SCANS
    finally:
        uploaded.seek(0)


#: FB-18b: фото с камеры телефона (12–48 Мпикс) весят 5–15 МБ — раньше их молча
#: отвергал лимит 5 МБ, и «фото пропадало» при правке акции из Mini App. Такие файлы
#: уменьшаем до длинной стороны SHRINK_SIDE и сохраняем как обычные.
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
SHRINK_SIDE = 2560


def shrink_large_photo(uploaded, *, by_side=False):
    """Большое фото (5–20 МБ, JPEG/PNG/WEBP) → уменьшенная копия ≤ 5 МБ, иначе тот же файл.
    `by_side` — уменьшить и лёгкий файл, если сторона длиннее SHRINK_SIDE.

    Ничего не решает за проверку: битый/чужой файл возвращается как есть, и
    `validate_image` честно назовёт причину."""
    import io

    from django.core.files.base import ContentFile
    from PIL import ImageOps

    size = getattr(uploaded, "size", 0) or 0
    if size > MAX_UPLOAD_BYTES or (size <= MAX_IMAGE_BYTES and not by_side):
        return uploaded
    try:
        if _too_many_scans(uploaded):
            return uploaded
        with Image.open(uploaded, formats=list(_MIME)) as img:
            if img.size[0] * img.size[1] > MAX_STRIP_PIXELS:
                return uploaded
            if size <= MAX_IMAGE_BYTES and max(img.size) <= SHRINK_SIDE:
                return uploaded
            fmt = "JPEG" if img.format == "MPO" else img.format
            icc = img.info.get("icc_profile")
            # сначала уменьшить: JPEG тогда раскрывается сразу мельче, а не целиком в памяти
            img.thumbnail((SHRINK_SIDE, SHRINK_SIDE))
            img = ImageOps.exif_transpose(img)
            if img.mode.startswith("I"):  # 16 бит на точку: в JPEG не пишется
                img = img.point(lambda v: v * (1 / 256)).convert("L")
            if fmt == "PNG":  # прозрачность сохраняем, а вес режем
                fmt = "WEBP" if img.mode in ("RGBA", "LA", "P") else "JPEG"
            if fmt == "JPEG" and img.mode not in ("RGB", "L"):
                icc = None if img.mode == "CMYK" else icc  # профиль печати к RGB не подходит
                img = img.convert("RGB")
            params = {"icc_profile": icc} if icc else {}  # цвет снимка с широким охватом
            for side, quality in ((SHRINK_SIDE, 85), (SHRINK_SIDE, 70), (1600, 70)):
                img.thumbnail((side, side))
                out = io.BytesIO()
                img.save(out, format=fmt, quality=quality, **params)
                if out.tell() <= MAX_IMAGE_BYTES:
                    break
    except Exception:  # noqa: BLE001 — причину назовёт validate_image
        logger.info("photo not shrunk (schema %s)", _schema_name(), exc_info=True)
        return uploaded
    finally:
        uploaded.seek(0)
    if out.tell() > MAX_IMAGE_BYTES:
        return uploaded
    name = getattr(uploaded, "name", "photo") or "photo"
    return ContentFile(out.getvalue(), name=name)


#: FB-33 29d: папка фото C-блоков Студии — одна константа для загрузки (`core.views`), раздачи
#: (`core.media_views.PUBLIC_PREFIXES`) и уборки сирот (`cleanup_cblock_orphans`).
CBLOCK_FOLDER = "cblock"


def save_product_image(uploaded, *, is_primary=False, sort_order=0, folder="products") -> dict:
    """Валидирует, сохраняет в storage и возвращает FileRef-dict."""
    _refuse_heavy(uploaded)
    uploaded = shrink_large_photo(uploaded)
    if uploaded.size > MAX_IMAGE_BYTES:
        _refuse_huge(uploaded)
    fmt = _checked_format(uploaded)
    name = f"{folder}/{uuid.uuid4().hex}.{_EXT[fmt]}"
    saved_name = default_storage.save(name, uploaded)
    ref = {
        "id": uuid.uuid4().hex,
        "url": default_storage.url(saved_name),
        "path": saved_name,  # для удаления из storage
        "alt": {"de": "", "en": ""},
        "mime_type": _MIME[fmt],
        "size": uploaded.size,
        "is_primary": is_primary,
        "sort_order": sort_order,
    }
    _register_asset(ref, folder)
    return ref


# --- разбор загрузок формы (FB-34.80.1) -------------------------------------------------
# Один на все формы: годное берём, о негодном говорим человеку имя и причину. Предел — `validate_image`.

PHOTO_NAMES_SHOWN = 5
PHOTO_NAME_MAX = 40


def take_photos(
    files, take, *, max_count, limit=None, over="", max_pixels=None, max_bytes=None
) -> tuple[list, list[tuple[str, str]]]:
    """Разобрать присланные файлы → (взятые [(имя, результат `take`)], непринятые [(имя, причина)]).

    `take(файл)` сохраняет или готовит одно фото; `ValidationError` — причина словами, прочий сбой
    (хранилище) — в журнал, человеку общими словами. `max_count` — сколько ещё можно сейчас,
    `limit` — весь предел (его называет причина), `over` — своя причина для лишних. `max_pixels` —
    сколько пикселей всего берёмся перекодировать за один запрос: лёгкий файл раскрывается в десятки
    мегапикселей и занимает воркер. `max_bytes` — сколько байт всего берём за один запрос."""
    files = list(files or [])
    taken, rejected, pixels, weight = [], [], 0, 0
    for f in files[:max_count]:
        name = getattr(f, "name", "") or ""
        # лишний вес, лишние точки и не картинки в счёт не идут: их с верной причиной отвергнет `take`
        limited = max_pixels is not None or max_bytes is not None
        size = _pixels(f) if limited and f.size <= MAX_UPLOAD_BYTES else 0
        if 0 < size <= MAX_STRIP_PIXELS:
            if (max_pixels is not None and pixels + size > max_pixels) or (
                max_bytes is not None and weight + f.size > max_bytes
            ):
                rejected.append((name, _("Die Fotos sind zusammen zu groß.")))
                continue
            pixels, weight = pixels + size, weight + f.size
        try:
            taken.append((name, take(f)))
        except ValidationError as exc:
            rejected.append((name, " ".join(exc.messages)))
        except Exception:  # noqa: BLE001 — одно фото не роняет форму: введённое важнее
            logger.exception("photo not stored (schema %s)", _schema_name())
            rejected.append((name, _("Das Foto konnte gerade nicht gespeichert werden.")))
    over = over or _("Höchstens %(n)s Fotos sind möglich.") % {"n": limit or max_count}
    rejected += [(getattr(f, "name", "") or "", over) for f in files[max_count:]]
    return taken, rejected


def _pixels(uploaded) -> int:
    """Число пикселей по заголовку файла, без декодирования. Не картинка — 0: причину назовёт проверка."""
    try:
        uploaded.seek(0)
        with Image.open(uploaded, formats=list(_MIME)) as img:
            return img.size[0] * img.size[1]
    except DecompressionBombError:
        return MAX_STRIP_PIXELS + 1
    except Exception:  # noqa: BLE001 — битый файл: отказ и текст — за `validate_image`
        return 0
    finally:
        uploaded.seek(0)


def _refuse_heavy(uploaded) -> None:
    """Больше 20 МБ не берём; до 20 МБ уменьшаем сами, поэтому «max 5 MB» было бы неправдой."""
    if uploaded.size > MAX_UPLOAD_BYTES:
        mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        raise ValidationError(_("Das Foto ist zu groß (höchstens %(mb)s MB).") % {"mb": mb})


def _checked_format(uploaded) -> str:
    """Формат файла, который прошёл уменьшение. Остался тяжёлым — чужой, битый или не уменьшился:
    называем настоящую причину, а не «max 5 MB»."""
    fmt = validate_image(uploaded, max_bytes=MAX_UPLOAD_BYTES)
    if uploaded.size > MAX_IMAGE_BYTES:
        raise ValidationError(_("Dieses Foto konnten wir nicht verarbeiten."))
    return fmt


def _refuse_huge(uploaded) -> None:
    if _pixels(uploaded) > MAX_STRIP_PIXELS:
        raise ValidationError(_("Das Foto hat zu viele Bildpunkte."))


def clean_photo(uploaded):
    """Фото чужого человека (заявка, лента группы): реальный формат ∈ JPEG/PNG/WEBP, без EXIF — в снимке
    с телефона координаты дома, — имя uuid, чтобы `.html`/`.svg` не легли на домен бизнеса. До 20 МБ
    (решение владельца 2027-01-02): длинная сторона больше `SHRINK_SIDE` уменьшается."""
    _refuse_heavy(uploaded)
    _refuse_huge(uploaded)
    uploaded = shrink_large_photo(uploaded, by_side=True)
    fmt = _checked_format(uploaded)
    try:
        clean = strip_metadata(uploaded, fmt)
    except Exception as exc:  # noqa: BLE001 — не перекодировано: как есть не сохраняем
        logger.warning("photo not re-encoded (schema %s)", _schema_name(), exc_info=True)
        raise ValidationError(_("Dieses Foto konnten wir nicht verarbeiten.")) from exc
    clean.name = f"{uuid.uuid4().hex}.{_EXT[fmt]}"
    return clean


def save_photos(files, *, folder, max_count, strip=False) -> tuple[list, list[tuple[str, str]]]:
    """Сохранить фото формы → (FileRef-ы, непринятые). `strip` — убрать EXIF (`clean_photo`)."""

    def take(f):
        if strip:
            f = clean_photo(f)
        return save_product_image(f, folder=folder)

    taken, rejected = take_photos(
        files, take, max_count=max_count, **(FOREIGN_LIMITS if strip else {})
    )
    return [{**ref, "sort_order": i} for i, (_name, ref) in enumerate(taken)], rejected


def add_photos(obj, files, *, folder, max_count=None, limit=None) -> str:
    """Дописать фото формы к `obj.images` → что сказать человеку («» — вошли все). `max_count` —
    сколько за один раз, `limit` — сколько всего. Главным становится первое, если главного нет."""
    files = list(files or [])
    at_once = len(files) if max_count is None else max_count
    taken, rejected = take_photos(
        files,
        lambda f: save_product_image(f, folder=folder),
        max_count=at_once,
        over=_("Höchstens %(n)s Fotos auf einmal.") % {"n": at_once},
    )
    refs = [{**ref, "is_primary": i == 0} for i, (_name, ref) in enumerate(taken)]
    added = append_photos(obj, refs, limit=limit)
    full = _("Höchstens %(n)s Fotos sind möglich.") % {"n": limit}
    rejected += [(name, full) for name, _ref in taken[added:]]
    return photo_note(len(files), rejected)


def uploaded_photo(request, field, *, folder) -> dict | None:
    """Одно фото формы кабинета → FileRef; нет файла или не принято — None, причина сообщением
    (запись формы не падает; прежнее фото вызывающий меняет, только если его просили удалить)."""
    from django.contrib import messages

    uploaded = request.FILES.get(field)
    if not uploaded:
        return None
    taken, rejected = take_photos(
        [uploaded], lambda f: save_product_image(f, is_primary=True, folder=folder), max_count=1
    )
    if rejected:
        messages.error(request, photo_note(1, rejected))
        return None
    return taken[0][1]


def photo_note(total: int, rejected) -> str:
    """Что стало с фото: «2 von 3 Fotos gespeichert. Nicht dabei: bild.jpg (Grund)». Всё
    сохранено — пусто. Имена файлов присланы клиентом: обрезаны, экранирует шаблон."""
    if not rejected:
        return ""
    shown = []
    for name, why in rejected[:PHOTO_NAMES_SHOWN]:
        name = "".join(c for c in name if c.isprintable())
        short = name if len(name) <= PHOTO_NAME_MAX else name[: PHOTO_NAME_MAX - 1] + "…"
        shown.append(f"{short or _('Foto')} ({why.rstrip('.')})")
    if len(rejected) > PHOTO_NAMES_SHOWN:
        shown.append(f"+{len(rejected) - PHOTO_NAMES_SHOWN}")
    return _("%(ok)s von %(total)s Fotos gespeichert. Nicht dabei: %(list)s.") % {
        "ok": total - len(rejected),
        "total": total,
        "list": ", ".join(shown),
    }


def _register_asset(ref: dict, folder: str) -> None:
    """CM-4: запись в реестр MediaAsset. Реестр вторичен к файлу: сбой строки загрузку не роняет, но
    виден в журнале (FB-33 32e). Своя точка сохранения — иначе проглоченная ошибка базы ломает
    внешнюю транзакцию вызывающего."""
    from apps.core.models import MediaAsset

    try:
        with transaction.atomic():
            MediaAsset.objects.get_or_create(
                path=ref["path"],
                defaults={
                    "url": ref["url"],
                    "folder": folder,
                    "mime_type": ref["mime_type"],
                    "size": ref["size"],
                },
            )
    except Exception as exc:  # noqa: BLE001 — индекс не критичен для загрузки
        if _no_registry_here(exc):
            return
        logger.exception(
            "media registry: no row for uploaded file %s (%s)", ref["path"], _schema_name()
        )


def _schema_name() -> str:
    return getattr(connection, "schema_name", "") or "?"


def _no_registry_here(exc: Exception) -> bool:
    """32-ER: публичный хост (быстрая регистрация, `promotions/`) — таблицы реестра в `public` нет:
    `core` — приложение схем бизнеса. Это не сбой: ERROR не нужен, файл удаляется без строки."""
    from apps.core.models import MediaAsset

    if not (isinstance(exc, ProgrammingError) and isinstance(exc.__cause__, UndefinedTable)):
        return False
    return _schema_name() == "public" and MediaAsset._meta.db_table in str(exc)


def delete_stored_image(file_ref: dict) -> bool:
    """Удаляет строку реестра (CM-4), затем файл из storage. True — файла больше нет.

    33f: файлом пользуется кто-то ещё (`media_registry.is_path_used`) — файл и строка остаются;
    проверка не ответила — тоже. Звать, когда ссылка вызывающего уже убрана из базы.

    FB-33 32e: порядок — как у уборки `cblock/` (`cleanup_cblock_orphans._delete`): сбой строки оставляет
    файл целым и пишется в журнал — лучше сирота, чем строка библиотеки на несуществующий файл.
    Сбой самого хранилища пробрасывается вызывающему и возвращает строку (32-ER): файл виден в
    «Medien», удаление можно повторить.

    33a: ошибка базы не выходит наружу и на границах своей транзакции — вызывающий часто сам
    обрабатывает ошибку, его транзакция уже оборвана, и `atomic()` бросает на входе."""
    path = file_ref.get("path")
    if not path:
        return False
    from apps.core import media_registry
    from apps.core.models import MediaAsset

    file_gone = False
    try:
        with transaction.atomic():
            try:
                with transaction.atomic():
                    if media_registry.is_path_used(path):
                        logger.info("media registry: file %s still in use, kept", path)
                        return False
                    MediaAsset.objects.filter(path=path).delete()
            except Exception as exc:  # noqa: BLE001 — причина в журнале, файл остаётся
                if not _no_registry_here(exc):
                    logger.exception(
                        "media registry: row not deleted, file %s kept (%s)", path, _schema_name()
                    )
                    return False
            if default_storage.exists(path):
                default_storage.delete(path)
            file_gone = True
    except (DatabaseError, InterfaceError):  # хранилище таких не бросает — его сбой идёт наружу
        if file_gone:
            logger.exception(
                "media registry: file %s already deleted, its row may remain (%s)",
                path,
                _schema_name(),
            )
        else:
            logger.exception(
                "media registry: no transaction, file %s kept (%s)", path, _schema_name()
            )
    return file_gone


def delete_after_commit(file_ref: dict) -> None:
    """FB-33 33e1: удалить файл фото, когда строка без него уже записана.

    Вызывающий держит `transaction.atomic()` и `select_for_update()` вокруг «прочитать → изменить
    список → `save()`»: отказ записи или откат отменяет и удаление. Сбой хранилища после коммита — в
    журнал Django (`robust`), ответ владельцу обычный. Вне `atomic` файл уходит сразу — держит сканер
    `test_fb33_s33e1_photo_order.py`."""
    transaction.on_commit(lambda: delete_stored_image(file_ref), robust=True)


# --- Пер-слайд управление галереей на канве (id-keyed) ---------------------------
# Товар/Событие/Номер: images — список FileRef со стабильным `id`. Операции ниже
# работают по id, поэтому редактор может заменить/удалить КОНКРЕТНЫЙ слайд, добавить
# фото и держать корректное «главное» (is_primary) без формы в кабинете.


def gallery_replace(images, image_id, uploaded, *, folder="products") -> list:
    """Заменить фото новым файлом В МЕСТЕ (новый FileRef наследует is_primary/sort_order
    старого, старый файл уходит из storage после коммита — `delete_after_commit`):
      • `image_id` задан и найден → меняем именно этот слайд (📷 на миниатюре);
      • `image_id` пуст → меняем ГЛАВНОЕ фото (📷 на карточке; для одиночного фото —
        честная замена без дубля-миниатюры);
      • галерея пуста → добавить как главное; id задан, но не найден (устаревший) →
        добавить как новое (чтобы не потерять загруженный файл)."""
    images = list(images or [])
    new = save_product_image(uploaded, folder=folder)
    target = None
    if image_id:
        target = next((i for i, img in enumerate(images) if img.get("id") == image_id), None)
    elif images:
        target = next((i for i, img in enumerate(images) if img.get("is_primary")), 0)
    if target is None:
        new["is_primary"] = not images
        new["sort_order"] = len(images)
        images.append(new)
        return images
    old = images[target]
    new["is_primary"] = old.get("is_primary", target == 0)
    new["sort_order"] = old.get("sort_order", target)
    delete_after_commit(old)  # не плодить осиротевшие файлы
    images[target] = new
    return images


def gallery_add(images, uploaded, *, folder="products") -> list:
    """Добавить фото в конец галереи (главное только если галерея была пуста)."""
    images = list(images or [])
    new = save_product_image(uploaded, is_primary=not images, sort_order=len(images), folder=folder)
    images.append(new)
    return images


def gallery_remove(images, image_id) -> list:
    """Удалить фото по id (файл — после коммита, `delete_after_commit`); если убрали главное — назначить главным
    первое оставшееся, чтобы галерея не осталась без primary."""
    images = list(images or [])
    kept = []
    for img in images:
        if img.get("id") == image_id:
            delete_after_commit(img)
            continue
        kept.append(img)
    if kept and not any(i.get("is_primary") for i in kept):
        kept[0]["is_primary"] = True
    return kept


def append_photos(obj, refs, *, limit=None) -> int:
    """FB-33 33e3: дописать сохранённые фото к `obj.images` → сколько вошло (`limit` — потолок списка).

    Файлы вызывающий сохраняет ДО вызова: долгое хранилище не держит строку. Список — от строки под
    блокировкой: соседняя вкладка могла его изменить. Блокировка — без ключа (`no_key`): полная ждала бы
    заказ, который ссылается на строку, а он — её (33-CR). Запись не удалась — новые файлы убираются, не
    вошедшие в потолок — тоже; `obj` получает записанный список."""
    if not refs:
        return 0
    recorded = False
    try:
        with transaction.atomic():
            rows = type(obj)._default_manager.select_for_update(no_key=True)
            row = get_object_or_404(rows, pk=obj.pk)
            images = list(row.images or [])
            room = len(refs) if limit is None else max(0, limit - len(images))
            for ref in refs[:room]:
                has_primary = any(img.get("is_primary") for img in images)
                primary = not images or (bool(ref.get("is_primary")) and not has_primary)
                images.append({**ref, "is_primary": primary, "sort_order": len(images)})
            row.images = images
            row.save(update_fields=["images", "updated_at"])
            recorded = True
    except BaseException:
        if not recorded:  # обрыв на самом COMMIT: записано или нет — неизвестно, файлы остаются
            _drop_unused(refs)
        raise
    _drop_unused(refs[room:])
    obj.images = images
    return len(refs[:room])


def _drop_unused(refs) -> None:
    """Убрать новые файлы, на которые строка не ссылается. Сбой хранилища — в журнал: исходная ошибка
    не подменяется, прочие файлы убираются."""
    for ref in refs:
        try:
            delete_stored_image(ref)
        except Exception:  # noqa: BLE001 — S3/сеть: файл останется сиротой
            logger.exception("new photo %s not removed", ref.get("path"))


def fresh_photos(obj) -> None:
    """FB-33 33e3: список фото — как в базе, под блокировкой строки. Звать в `transaction.atomic()` перед
    `ModelForm.save`: она пишет все столбцы и вернула бы фото, удалённое, пока форма сохранялась.
    `no_key` — как в `append_photos`."""
    if obj._state.adding:
        return
    rows = type(obj)._default_manager.select_for_update(no_key=True).filter(pk=obj.pk)
    for (images,) in rows.values_list("images"):
        obj.images = images


def gallery_primary(images, image_id) -> list:
    """Сделать фото главным. Фото уже нет (соседняя вкладка удалила) — главным остаётся прежнее."""
    images = list(images or [])
    if any(img.get("id") == image_id for img in images):
        for img in images:
            img["is_primary"] = img.get("id") == image_id
    return images


def apply_gallery_op(images, *, op, image_id, uploaded, folder) -> list:
    """Диспетчер пер-слайд операций галереи для эндпоинтов товара/события/номера.
    op ∈ {replace, add, remove}. ValueError — неизвестный op / нет файла для replace|add.
    ValidationError (из save_product_image) — пробрасывается вызывающему (битый файл)."""
    if op == "remove":
        return gallery_remove(images, image_id)
    if op in ("add", "replace"):
        if not uploaded:
            raise ValueError("image required")
        if op == "add":
            return gallery_add(images, uploaded, folder=folder)
        return gallery_replace(images, image_id, uploaded, folder=folder)
    raise ValueError(f"unknown gallery op: {op}")


def photo_error(exc: Exception):
    """FB-33 29b: единственный писатель ответа об ошибке патча фото (пять галерей и C-блок).

    JSON `{"error": …}` с кодом 400 — `postPhoto` Студии показывает причину владельцу. Ошибка проверки
    файла (`ValidationError`) — её тексты; `ValueError` (нет файла, неизвестная операция) — общий текст
    без внутренностей."""
    from django.http import JsonResponse

    if isinstance(exc, ValidationError):
        text = "; ".join(exc.messages)
    else:
        logger.info("photo patch rejected: %s", exc)  # 29-A ревью: причина — в лог, не владельцу
        text = _("Vorschau nicht gespeichert — bitte erneut versuchen.")
    return JsonResponse({"error": text}, status=400)


#: SEC-G14: предел пикселей для перекодирования без EXIF.
MAX_STRIP_PIXELS = 60_000_000
#: FB-34.80.1: сколько пикселей перекодируем за один запрос чужих фото (6 снимков по 24 Мпикс проходят).
MAX_REQUEST_PIXELS = 150_000_000
#: Сколько байт чужих фото берём за один запрос: меньше предела тела в Caddy (50 МБ), чтобы отказ
#: был нашим — со словами и введённым, а не пустой страницей 413.
MAX_REQUEST_BYTES = 40 * 1024 * 1024
#: Пределы одного запроса для фото чужих людей (заявка, лента группы) — в `take_photos`.
FOREIGN_LIMITS = {"max_pixels": MAX_REQUEST_PIXELS, "max_bytes": MAX_REQUEST_BYTES}


def strip_metadata(uploaded, fmt: str):
    """SEC-G14 (аудит 2026-11-01): перекодировать фото без EXIF/XMP (GPS-координаты,
    модель телефона, время съёмки). Ориентация из EXIF применяется к пикселям, чтобы
    фото не легло боком. → ContentFile с тем же именем; формат прежний."""
    import io

    from django.core.files.base import ContentFile
    from PIL import ImageOps

    if _too_many_scans(uploaded):
        raise ValueError("too many JPEG scans")
    with Image.open(uploaded, formats=list(_MIME)) as img:
        # Ревью волны 3: 5 МБ PNG может нести ~170 Мпикс — декодирование съело бы
        # гигабайт памяти воркера. Фото с телефона — до ~50 Мпикс.
        width, height = img.size
        if width * height > MAX_STRIP_PIXELS:
            raise ValueError("image too large to re-encode")
        icc = img.info.get("icc_profile")
        # FB-34.80.1: комментарий JPEG Pillow переносит в новый файл сам — там тоже личное
        img.info.pop("comment", None)
        img = ImageOps.exif_transpose(img)
        if fmt == "JPEG" and img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        out = io.BytesIO()
        params = {"quality": 90} if fmt in ("JPEG", "WEBP") else {}
        if icc:
            params["icc_profile"] = icc  # цвет фото без сдвига на широком охвате
        img.save(out, format=fmt, **params)
    return ContentFile(out.getvalue(), name=getattr(uploaded, "name", "photo"))
