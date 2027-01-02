"""FB-34.50.31: «Arbeiten» — что видно на сайте, разбор формы кабинета и удаление со снимком."""

import logging
from datetime import date

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import Resource, Service, ServiceVariant, Work

logger = logging.getLogger(__name__)

MAX_ORDER = 999
MAX_TITLE, MAX_TEXT = 120, 500
FIRST_YEAR = 1990  # раньше — опечатка в дате согласия
FOLDER = "works"


def visible():
    """Единственная выборка для витрины: согласие отмечено, снимок и услуга на месте, вариант — тот."""
    return (
        Work.objects.filter(is_active=True, service__is_active=True)
        .filter(
            Q(consent=Work.CONSENT_NO_PERSON)
            | Q(consent=Work.CONSENT_WRITTEN, consent_on__isnull=False)
        )
        .filter(Q(with_variant=False) | Q(variant__is_active=True))
        .filter(photo__url__gt="")
        .select_related("service", "variant", "resource")
    )


def master(work):
    """Кого назвать рядом с работой: ушедшего мастера на сайте не называем, работа остаётся."""
    resource = work.resource
    return resource if resource is not None and resource.is_active else None


def hidden_reason(work) -> str:
    """Почему работы нет на сайте — словами для кабинета; "" — видна."""
    if not work.is_active:
        return _("ausgeblendet")
    if work.service is None:
        return _("Leistung fehlt")
    if not work.service.is_active:
        return _("Leistung ist nicht aktiv")
    if work.with_variant and work.variant is None:
        return _("Variante fehlt")
    if work.with_variant and not work.variant.is_active:
        return _("Variante ist nicht aktiv")
    if not work.photo_url:
        return _("Bild fehlt")
    return ""


def _find(queryset, pk):
    try:
        return queryset.filter(pk=pk).first() if pk else None
    except (ValueError, ValidationError):
        return None


def parse(post, work: Work | None = None) -> tuple[dict, dict]:
    """(значения полей, ошибки у полей). Услуга и вариант приходят одним полем: `услуга[:вариант]`."""
    errors, values = {}, {}
    values["title"] = " ".join(post.get("title", "").split())
    if not values["title"]:
        errors["title"] = _("Bitte einen Namen angeben.")
    elif len(values["title"]) > MAX_TITLE:
        errors["title"] = _("Höchstens 120 Zeichen.")
    values["text"] = post.get("text", "").replace("\r\n", "\n").strip()
    if len(values["text"]) > MAX_TEXT:
        errors["text"] = _("Höchstens 500 Zeichen.")
    for name, value in post.items():
        limit = {"title": MAX_TITLE, "text": MAX_TEXT}.get(name.partition("_")[0])
        if "_" in name and limit and len(value.replace("\r\n", "\n")) > limit:
            errors["i18n"] = _("Eine Übersetzung ist zu lang.")

    service_pk, _sep, variant_pk = post.get("offer", "").partition(":")
    values["service"] = _find(Service.objects.all(), service_pk)
    values["variant"] = _find(ServiceVariant.objects.filter(service=values["service"]), variant_pk)
    values["with_variant"] = bool(variant_pk)
    if values["service"] is None or (variant_pk and values["variant"] is None):
        errors["offer"] = _("Bitte die Leistung wählen, die auf dem Bild zu sehen ist.")
    master = post.get("resource", "")
    allowed = Q(type=Resource.TYPE_STAFF) | Q(pk=work.resource_id if work else None)
    values["resource"] = _find(Resource.objects.filter(allowed), master)
    if master and values["resource"] is None:
        errors["resource"] = _("Diese Person gibt es nicht mehr.")

    values["consent"] = post.get("consent", "")
    values["consent_on"] = None
    if values["consent"] not in dict(Work.CONSENTS):
        errors["consent"] = _("Ohne diese Angabe zeigen wir das Bild nicht.")
        try:  # введённая дата остаётся в форме
            values["consent_on"] = date.fromisoformat(post.get("consent_on", ""))
        except ValueError:
            pass
    elif values["consent"] == Work.CONSENT_WRITTEN:
        try:
            values["consent_on"] = date.fromisoformat(post.get("consent_on", ""))
        except ValueError:
            errors["consent_on"] = _("Bitte das Datum der Einwilligung angeben.")
        else:
            if values["consent_on"].year < FIRST_YEAR:
                errors["consent_on"] = _("Bitte das Datum der Einwilligung angeben.")
            elif values["consent_on"] > timezone.localdate():
                errors["consent_on"] = _("Das Datum liegt in der Zukunft.")

    raw = post.get("sort_order", "").strip() or "0"
    if raw.isascii() and raw.isdigit() and len(raw) <= 3 and int(raw) <= MAX_ORDER:
        values["sort_order"] = int(raw)
    else:
        errors["sort_order"] = _("Bitte eine ganze Zahl von 0 bis 999.")
        values["sort_order"] = raw[:20]  # набранное остаётся в поле
    values["is_active"] = bool(post.get("is_active"))
    return values, errors


def store_photo(uploaded) -> dict:
    """Снимок человека публичен — без EXIF: координаты дома, время, модель телефона."""
    from apps.catalog.images import (
        save_product_image,
        shrink_large_photo,
        strip_metadata,
        validate_image,
    )

    uploaded = shrink_large_photo(uploaded)
    fmt = validate_image(uploaded)
    try:
        uploaded = strip_metadata(uploaded, fmt)
    except ValueError as exc:  # слишком много точек для перекодирования
        raise ValidationError(
            _("Dieses Bild konnten wir nicht lesen. Bitte ein anderes wählen.")
        ) from exc
    return save_product_image(uploaded, is_primary=True, folder=FOLDER)


def delete(work) -> bool:
    """Запись и файл: снятая работа не остаётся доступной по прямому адресу снимка. False — записи
    нет, но файл остался: он стоит где-то ещё или хранилище не ответило (владельцу говорим это)."""
    from apps.catalog.images import delete_stored_image

    ref = dict(work.photo) if isinstance(work.photo, dict) else {}
    work.delete()
    if not ref.get("path"):
        return True
    try:
        return delete_stored_image(ref)
    except Exception:  # noqa: BLE001 — сбой хранилища: запись уже снята с сайта
        logger.exception("work photo not removed: %s", ref["path"])
        return False
