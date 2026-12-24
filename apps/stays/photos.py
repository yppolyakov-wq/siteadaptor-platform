"""Фото номера: сохранение пачкой с отчётом об ошибках (AIS-W W4-2).

Раньше ошибка любого файла молча пропускалась (`except Exception: continue`): владелец видел
«готово», а фото не было — и номер оставался без онлайн-брони (readiness `zimmer.room`)."""

from __future__ import annotations

import logging

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

logger = logging.getLogger(__name__)

MAX_PER_UPLOAD = 8
MAX_PER_UNIT = 24


def add_unit_photos(unit, uploaded) -> tuple[int, list[str]]:
    """Сохранить фото номера. Первое — обложка, если фото ещё нет.

    Возвращает (сохранено, [причина по каждому несохранённому файлу])."""
    from apps.catalog.images import append_photos, save_product_image

    if not uploaded:
        return 0, []
    before = len(unit.images or [])
    refs: list[dict] = []
    failed: list[str] = []
    files = list(uploaded)
    if len(files) > MAX_PER_UPLOAD:
        failed.append(_("Höchstens %(n)s Fotos auf einmal.") % {"n": MAX_PER_UPLOAD})
        files = files[:MAX_PER_UPLOAD]
    full = _("Höchstens %(n)s Fotos je Zimmer.") % {"n": MAX_PER_UNIT}
    for f in files:
        if before + len(refs) >= MAX_PER_UNIT:
            failed.append(full)
            break
        try:
            refs.append(save_product_image(f, folder="stays"))
        except ValidationError as exc:
            failed.append(f"{getattr(f, 'name', '')}: {' '.join(exc.messages)}")
            continue
        except Exception:
            logger.exception("unit photo upload failed (unit=%s)", unit.pk)
            failed.append(
                _("%(name)s: Foto konnte nicht gespeichert werden.")
                % {"name": getattr(f, "name", "")}
            )
            continue
    saved = append_photos(unit, refs, limit=MAX_PER_UNIT)
    if saved < len(refs) and full not in failed:  # место заняла соседняя вкладка
        failed.append(full)
    return saved, failed
