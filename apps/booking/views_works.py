"""FB-34.50.31: кабинет → «Arbeiten»: список, форма, удаление со снимком."""

import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.core import permissions
from apps.core.i18n_input import apply_i18n_overlay, i18n_inputs_for
from apps.core.pagecache import bump_storefront_cache

from . import works
from .models import Resource, Service, ServiceVariant, Work
from .salon_works import MAX_WORKS

logger = logging.getLogger(__name__)

PER_PAGE = 60
#: поля в порядке формы: фокус — на первое с ошибкой
FIELDS = ("photo", "consent", "consent_on", "title", "text", "offer", "resource", "sort_order")


def _refresh_site(request):
    transaction.on_commit(lambda: bump_storefront_cache(request.tenant.schema_name))


@login_required
def work_list(request):
    from django.core.paginator import Paginator

    found = Work.objects.select_related("service", "variant", "resource")
    q = request.GET.get("q", "").strip()
    if q:
        found = found.filter(title__icontains=q)
    page = Paginator(found, PER_PAGE).get_page(request.GET.get("page"))
    for work in page:
        work.hidden_reason = works.hidden_reason(work)
    ctx = {"nav": "works", "page": page, "q": q, "max_works": MAX_WORKS}
    return render(request, "booking/works.html", ctx)


def _offers(work) -> list[dict]:
    """Услуги с вариантами для одного списка; выбранная, но выключенная остаётся в нём."""
    variants = {}
    for v in ServiceVariant.objects.order_by("sort_order", "id"):
        if v.is_active or (work and v.pk == work.variant_id):
            variants.setdefault(v.service_id, []).append(v)
    return [
        {"service": s, "variants": variants.get(s.pk, [])}
        for s in Service.objects.order_by("name")
        if s.is_active or (work and s.pk == work.service_id)
    ]


def _form(request, work, values, errors, status=200):
    shown = work or Work()
    if errors:  # набранные переводы остаются в форме
        apply_i18n_overlay(shown, request.POST, request.tenant, ("title", "text"))
    picked = values.get("service")
    offer = str(picked.pk) if picked else ""
    if offer and values.get("with_variant"):
        offer = f"{offer}:{values['variant'].pk}" if values.get("variant") else ""
    masters = Resource.objects.filter(
        Q(type=Resource.TYPE_STAFF) | Q(pk=work.resource_id if work else None)
    ).order_by("sort_order", "name")
    context = {
        "nav": "works",
        "work": work,
        "v": values,
        "errors": errors,
        "first_error": next((f for f in FIELDS if f in errors), ""),
        "offer": offer,
        "offers": _offers(work),
        "masters": masters,
        "consents": Work.CONSENTS,
        "can_delete": permissions.has_perm(request.user, "sortiment.delete"),
        "i18n_inputs": i18n_inputs_for(shown, request.tenant, ("title", "text")),
    }
    return render(request, "booking/work_form.html", context, status=status)


def _values(work) -> dict:
    names = ("title", "text", "service", "variant", "with_variant", "resource")
    names += ("consent", "consent_on", "sort_order", "is_active")
    return {n: getattr(work, n) for n in names}


@login_required
def work_new(request):
    from apps.promotions.quick import drop_files

    if request.method != "POST":
        return _form(request, None, {"is_active": True, "sort_order": 0}, {})
    values, errors = works.parse(request.POST)
    if not request.FILES.get("photo"):
        errors["photo"] = _("Bitte ein Bild wählen.")
    photo = None
    if not errors:
        try:
            photo = works.store_photo(request.FILES["photo"])
        except ValidationError as exc:
            errors["photo"] = " ".join(exc.messages)
        except Exception:  # noqa: BLE001 — хранилище: фото исправно, причина — в журнал
            logger.exception("work photo not stored")
            errors["photo"] = _("Das Bild ließ sich gerade nicht speichern. Bitte noch einmal.")
    if errors:
        return _form(request, None, values, errors, status=422)
    work = Work(**values, photo=photo)
    apply_i18n_overlay(work, request.POST, request.tenant, ("title", "text"))
    try:
        work.save()
    except Exception:
        drop_files([photo])  # записи нет — снимок человека не оставляем
        raise
    _refresh_site(request)
    messages.success(request, _("Arbeit gespeichert."))
    return redirect("booking:works")


@login_required
def work_edit(request, pk):
    """Снимок здесь не меняется: согласие дано на него, новый снимок — новая работа."""
    work = get_object_or_404(Work.objects.select_related("service", "variant", "resource"), pk=pk)
    if request.method != "POST":
        return _form(request, work, _values(work), {})
    values, errors = works.parse(request.POST, work)
    if errors:
        return _form(request, work, values, errors, status=422)
    with transaction.atomic():  # удалили в соседней вкладке — 404, а не сбой записи
        work = get_object_or_404(Work.objects.select_for_update(), pk=pk)
        for name, value in values.items():
            setattr(work, name, value)
        changed = apply_i18n_overlay(work, request.POST, request.tenant, ("title", "text"))
        work.save(update_fields=[*values, *changed, "updated_at"])
    _refresh_site(request)
    messages.success(request, _("Arbeit gespeichert."))
    return redirect("booking:works")


@login_required
@require_POST
def work_delete(request, pk):
    gone = works.delete(get_object_or_404(Work, pk=pk))
    _refresh_site(request)
    if gone:
        messages.success(request, _("Arbeit und Bild sind gelöscht."))
    else:
        messages.error(
            request,
            _(
                "Die Arbeit ist gelöscht, die Bilddatei aber noch da: Sie wird an anderer Stelle "
                "benutzt oder ließ sich nicht löschen. Bitte sehen Sie unter „Medien“ nach."
            ),
        )
    return redirect("booking:works")
