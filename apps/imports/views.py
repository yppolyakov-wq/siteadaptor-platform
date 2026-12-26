"""View'ы wizard'а импорта (все требуют логина).

Шаги: start (upload) → map → preview → status. Задачи ставятся в очередь
с передачей schema_name (connection.schema_name), т.к. Celery работает вне
tenant-контекста.
"""

import logging
import secrets
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.ai.api import AI_LABEL
from apps.core.roles import is_owner

from .forms import ImportUploadForm
from .models import ImportJob
from .tabular import UNREADABLE, read_headers
from .tasks import PREVIEW_MARK, preview_import, run_import

STARTED = ("running", "completed")  # превью больше не ждут
STUCK_AFTER = timedelta(minutes=30)  # пачка пишется секунды: дольше — воркер убит


def _may_map(job) -> bool:
    """34g: сопоставлять колонки заново нельзя, пока импорт пишет строки или уже завершён."""
    stuck = job.status == "running" and job.updated_at < timezone.now() - STUCK_AFTER
    return stuck or job.status not in STARTED


def _unreadable(request, job):
    logger.warning("import %s: unreadable file", job.pk, exc_info=True)
    messages.error(
        request,
        _(
            "Die Datei lässt sich nicht lesen. Bitte speichern Sie sie in Excel als „CSV UTF-8“ "
            "oder als .xlsx und laden Sie sie erneut hoch."
        ),
    )
    return redirect("imports:start")


logger = logging.getLogger(__name__)

# логические поля товара для маппинга колонок
PRODUCT_FIELDS = [
    ("name_de", _("Name (DE) *")),
    ("name_en", _("Name (EN)")),
    ("description_de", _("Beschreibung (DE)")),
    ("description_en", _("Beschreibung (EN)")),
    ("sku", _("SKU")),
    ("base_price", _("Preis *")),
    ("currency", _("Währung")),
    ("stock_quantity", _("Lagerbestand")),
    ("category_slug", _("Kategorie (slug)")),
    ("is_active", _("Aktiv")),
    # KA-12 WR-6 (E3.2): поля выгрузки — CSV ходит туда-обратно без потерь.
    ("gtin", _("EAN / GTIN")),
    ("list_price", _("UVP")),
    ("cost_price", _("Einkaufspreis")),
    ("vat_rate", _("MwSt.-Satz")),
    ("brand", _("Marke")),
    # SHP-1b: Versand
    ("shipping_weight_g", _("Versandgewicht (g)")),
    ("length_cm", _("Länge (cm)")),
    ("width_cm", _("Breite (cm)")),
    ("height_cm", _("Höhe (cm)")),
    ("bulky", _("Sperrgut")),
]

# Выбор разделителя CSV (значение → подпись).
DELIMITER_CHOICES = [
    ("auto", _("Auto")),
    ("comma", _("Komma  ,")),
    ("semicolon", _("Semikolon  ;")),
    ("tab", _("Tab")),
    ("pipe", _("Pipe  |")),
]

# логические поля варианта товара (R1, A1): родитель + атрибуты варианта
VARIANT_FIELDS = [
    ("product_sku", _("Produkt-SKU *")),
    ("product_name_de", _("Produkt-Name (DE) *")),
    ("label", _("Variante (leer = aus Größe/Farbe)")),
    ("size", _("Größe")),
    ("color", _("Farbe")),
    ("sku", _("Varianten-SKU")),
    ("gtin", _("EAN/GTIN")),
    ("price", _("Preis (leer = Produktpreis)")),
    ("content_amount", _("Inhalt (Grundpreis)")),
    ("shipping_weight_g", _("Versandgewicht (g)")),
    ("stock_quantity", _("Lagerbestand")),
    ("is_active", _("Aktiv")),
]

# логические поля акции для маппинга колонок
PROMOTION_FIELDS = [
    ("title_de", _("Titel (DE) *")),
    ("title_en", _("Titel (EN)")),
    ("description_de", _("Beschreibung (DE)")),
    ("description_en", _("Beschreibung (EN)")),
    ("product_sku", _("Produkt-SKU")),
    ("promo_type", _("Typ (reservation/discount)")),
    ("discount_percent", _("Rabatt %")),
    ("price_override", _("Neuer Preis")),
    ("compare_at_price", _("Alter Preis")),
    ("available_quantity", _("Menge")),
    ("max_per_customer", _("Max pro Kunde")),
    ("reservation_ttl_hours", _("Reservierung gültig (Std.)")),
    ("auto_confirm", _("Auto-Bestätigung")),
    ("starts_at", _("Start (YYYY-MM-DD HH:MM)")),
    ("ends_at", _("Ende (YYYY-MM-DD HH:MM)")),
]

# M21.7: прайс-лист — цены и фасовки по артикулам (правила apps/catalog/price_list.py).
PRICE_LIST_FIELDS = [
    ("sku", _("Artikel *")),
    ("size", _("Packung (z. B. 100 g)")),
    ("price", _("Preis")),
    ("action", _("Aktion: leer = Preis · nur = nur diese Packung · löschen")),
]

# M21.7: автоподбор колонок по заголовку файла (регистр и «ä/ae» не важны). Владелец
# может поменять выбор; без совпадения колонка остаётся «— ignorieren —».
COLUMN_ALIASES = {
    "price_list": {
        "sku": ("artikel", "art", "art.-nr.", "artikelnummer", "sku", "артикул"),
        "size": ("groesse", "größe", "packung", "gewicht", "size", "фасовка", "вес"),
        "price": ("preis", "price", "vk", "цена"),
        "action": ("aktion", "action", "действие"),
    },
    "product": {
        "sku": ("artikel", "art.-nr.", "artikelnummer", "sku"),
        "name_de": ("name", "name_de", "bezeichnung", "produkt"),
        "base_price": ("preis", "price", "base_price"),
    },
}


def guess_column(resource_type: str, header: str) -> str:
    key = (header or "").strip().lower()
    for field, aliases in COLUMN_ALIASES.get(resource_type, {}).items():
        if key == field or key in aliases:
            return field
    return ""


# Поле, по которому ищем существующую запись при обновлении.
MATCH_FIELD_CHOICES = [
    ("sku", _("SKU")),
    ("name_de", _("Name (DE)")),
]

RESOURCE_CHOICES = [
    ("product", _("Produkte")),
    ("product_variant", _("Produktvarianten")),
    ("promotion", _("Aktionen")),
    ("price_list", _("Preisliste (Preise & Packungen)")),
]
RESOURCE_FIELDS = {
    "product": PRODUCT_FIELDS,
    "product_variant": VARIANT_FIELDS,
    "promotion": PROMOTION_FIELDS,
    "price_list": PRICE_LIST_FIELDS,
}
RESOURCE_MATCH_FIELDS = {
    "product": MATCH_FIELD_CHOICES,
    # Вариант всегда upsert по (товар, label) — поле синхронизации не выбирается.
    "product_variant": [("label", _("Variante (label)"))],
    "promotion": [("title_de", _("Titel (DE)"))],
    "price_list": [("sku", _("Artikel"))],
}
RESOURCE_DEFAULT_MATCH = {
    "product": "sku",
    "product_variant": "label",
    "promotion": "title_de",
    "price_list": "sku",
}


@login_required
def import_start(request):
    form = ImportUploadForm()
    if request.method == "POST":
        form = ImportUploadForm(request.POST, request.FILES)
        if form.is_valid():
            resource_type = request.POST.get("resource_type", "product")
            if resource_type not in RESOURCE_FIELDS:
                resource_type = "product"
            upload = form.cleaned_data["source_file"]
            # P0-2 (аудит 2026-09-03 §9.3): имя файла — не путь. Раньше загрузка
            # ложилась как imports/<исходное имя> и угадывалась с любого хоста.
            # Расширение сохраняем: по нему tabular.is_excel выбирает парсер.
            upload.name = f"{uuid.uuid4().hex}{Path(upload.name).suffix.lower()[:8]}"
            job = ImportJob.objects.create(
                resource_type=resource_type,
                status="uploaded",
                source_file=upload,
            )
            return redirect("imports:map", pk=job.pk)

    jobs = ImportJob.objects.all()[:20]
    return render(
        request,
        "imports/import_start.html",
        {
            "form": form,
            "jobs": jobs,
            "resources": RESOURCE_CHOICES,
            "nav": "imports",
            # T-8.27: вход в импорт с сайта — только владельцу (owner-only зона).
            "is_owner": is_owner(request.user),
        },
    )


@login_required
def import_map(request, pk):
    job = get_object_or_404(ImportJob, pk=pk)
    # P0-2: после completed файл удалён (и `cleanup_import_files` чистит
    # брошенные) — шаг маппинга без файла падал бы на read_headers. Честно
    # отправляем на статус: строки уже в job.rows, а новый импорт = новая загрузка.
    if not job.source_file:
        messages.info(
            request, _("Die Importdatei wurde bereits entfernt. Bitte laden Sie sie erneut hoch.")
        )
        return redirect("imports:status", pk=job.pk)

    if request.method == "POST":
        delimiter = request.POST.get("delimiter", "auto")
        mapping = {}
        # заголовки читаем уже выбранным разделителем
        try:
            headers = read_headers(job.source_file, delimiter_key=delimiter)
        except UNREADABLE:
            return _unreadable(request, job)
        for header in headers:
            logical = request.POST.get(f"map__{header}", "").strip()
            if logical:
                mapping[header] = logical
        default_match = RESOURCE_DEFAULT_MATCH.get(job.resource_type, "sku")
        # 34g: своя метка у каждого сопоставления — повторное превью не «дубль» первого.
        mark = secrets.token_hex(8)
        with transaction.atomic():
            job = get_object_or_404(ImportJob.objects.select_for_update(), pk=pk)
            if not _may_map(job):  # импорт уже пишет строки по прежнему сопоставлению
                return redirect("imports:status", pk=job.pk)
            job.column_mapping = mapping
            job.options = {
                **(job.options or {}),
                "delimiter": delimiter,
                "update_existing": bool(request.POST.get("update_existing"))
                or job.resource_type == "price_list",
                "match_field": request.POST.get("match_field") or default_match,
                PREVIEW_MARK: mark,
            }
            job.status = "mapped"
            job.error_summary = ""
            job.total_rows = job.ok_rows = job.error_rows = job.processed_rows = 0
            job.save()

        preview_import.delay(
            dedupe_key=f"preview:{job.id}:{mark}",
            schema_name=connection.schema_name,
            job_id=str(job.id),
        )
        return redirect("imports:preview", pk=job.pk)

    # GET: показываем заголовки по авто-определённому разделителю
    try:
        headers = read_headers(job.source_file)
    except UNREADABLE:
        return _unreadable(request, job)
    return render(
        request,
        "imports/import_map.html",
        {
            "job": job,
            "headers": headers,
            "columns": [{"name": h, "guess": guess_column(job.resource_type, h)} for h in headers],
            "is_price_list": job.resource_type == "price_list",
            "fields": RESOURCE_FIELDS.get(job.resource_type, PRODUCT_FIELDS),
            "delimiters": DELIMITER_CHOICES,
            "match_fields": RESOURCE_MATCH_FIELDS.get(job.resource_type, MATCH_FIELD_CHOICES),
            "nav": "imports",
        },
    )


@login_required
def import_preview(request, pk):
    job = get_object_or_404(ImportJob, pk=pk)

    if request.method == "POST" and job.status == "previewed":
        mark = (job.options or {}).get(PREVIEW_MARK, "")
        run_import.delay(
            # метка — и в ключе: запуск, пропущенный из-за нового превью, не съест следующий
            dedupe_key=f"run:{job.id}:{mark}",
            mark=mark,
            schema_name=connection.schema_name,
            job_id=str(job.id),
        )
        return redirect("imports:status", pk=job.pk)

    if request.method == "POST" and job.status not in STARTED:
        return redirect("imports:preview", pk=job.pk)  # старая вкладка: превью ещё нет
    if job.status in STARTED:  # 34-CR: иначе страница вечно ждала бы превью
        return redirect("imports:status", pk=job.pk)
    return render(request, "imports/import_preview.html", {"job": job, "nav": "imports"})


@login_required
def import_status(request, pk):
    job = get_object_or_404(ImportJob, pk=pk)
    template = (
        "imports/_status_card.html"
        if request.headers.get("HX-Request")
        else "imports/import_status.html"
    )
    return render(request, template, {"job": job, "nav": "imports"})


# --- T-8.27 «Импорт с сайта клиента» -----------------------------------------------------


@login_required
def website_start(request):
    """Старт: адрес сайта + согласие правообладателя → прогон в Celery."""
    from .models import SiteImportRun
    from .site import service

    _owner_only(request)
    from .site import verify

    tenant = request.tenant
    error = ""
    url = request.POST.get("url", "") if request.method == "POST" else tenant.website_url
    if request.method == "POST":
        if request.POST.get("consent") != "1":
            error = _("Bitte bestätigen Sie, dass Sie Inhaber der Website sind.")
        else:
            try:
                run = service.start_run(user=request.user, url=url)
            except service.StartError as exc:
                error = str(exc)
            else:
                # website_url ставится только после подтверждения владения (service).
                return redirect("imports:website-run", pk=run.pk)
    return render(
        request,
        "imports/website_start.html",
        {
            "url": url,
            "error": error,
            "runs": SiteImportRun.objects.all()[:10],
            "verify_meta": verify.meta_tag(),
            "verify_token": verify.token(),
            "verify_file": verify.FILE_PATH,
            "verified_host": verify.verified_host(),
        },
    )


def _owner_only(request) -> None:
    """Импорт с сайта — только владельцу (защита в глубину поверх middleware)."""
    from django.core.exceptions import PermissionDenied

    if not is_owner(request.user):
        raise PermissionDenied


PROFILE_LABELS = {
    "phone": _("Telefon"),
    "address": _("Adresse"),
    "opening_hours_structured": _("Öffnungszeiten"),
    "description": _("Beschreibung"),
}
_PROFILE_TENANT_ATTR = {
    "phone": "contact_phone",
    "address": "address",
    "opening_hours_structured": "opening_hours_structured",
}


def _profile_rows(run, tenant):
    rows = []
    for key, label in PROFILE_LABELS.items():
        value = (run.profile or {}).get(key)
        if not value:
            continue
        if key == "description":
            current = (tenant.site_config or {}).get("about_text", "")
        else:
            current = getattr(tenant, _PROFILE_TENANT_ATTR[key], "")
        if key == "opening_hours_structured":
            value = ", ".join(f"{d}: {v[0]}–{v[1]}" for d, v in sorted(value.items()))
        rows.append({"key": key, "label": label, "value": value, "filled": bool(current)})
    return rows


@login_required
def website_run(request, pk):
    """Статус прогона → «Prüfen & veröffentlichen»: выбор, правка, применение."""
    from apps.catalog.models import Category

    from .models import SiteImportRun
    from .site import apply, verify

    _owner_only(request)
    run = get_object_or_404(SiteImportRun, pk=pk)
    tenant = request.tenant
    back = _wizard_back(request)

    def to_run():  # AIS-3: возврат в мастер переживает POST-циклы экрана
        from django.urls import reverse
        from django.utils.http import urlencode

        location = reverse("imports:website-run", args=[run.pk])
        return redirect(location + ("?" + urlencode({"next": back}) if back else ""))

    items = list(run.items.all())
    action = request.POST.get("action") if request.method == "POST" else None
    if action == "verify":
        if verify.ensure(run):
            from .site.service import _adopt_website

            _adopt_website(run)
            messages.success(request, _("Website bestätigt."))
        else:
            messages.error(
                request,
                _("Der Bestätigungscode wurde auf Ihrer Website nicht gefunden."),
            )
        return to_run()
    if action == "eintrag":
        # T-8.27d (Р-A): визитка — витрина без каталога, позиции ведут на сайт владельца.
        if not _can_eintrag(tenant, run):
            messages.error(request, _("Die Visitenkarte ist für diesen Import nicht möglich."))
            return to_run()
        if not _enable_eintrag(tenant):  # соседняя вкладка выбрала другой профиль
            messages.error(request, _("Die Visitenkarte ist für diesen Import nicht möglich."))
            return to_run()
        messages.success(
            request, _("Visitenkarte aktiviert: Ihre Artikel verlinken auf Ihre Website.")
        )
        return to_run()
    if request.method == "POST" and run.status == SiteImportRun.STATUS_READY:
        decisions = {
            str(item.pk): {
                "name": request.POST.get(f"name_{item.pk}", ""),
                "price": request.POST.get(f"price_{item.pk}", ""),
                "description": request.POST.get(f"desc_{item.pk}", ""),
                "category": request.POST.get(f"category_{item.pk}", ""),
            }
            for item in items
            if request.POST.get(f"take_{item.pk}") == "1"
        }
        fields = [k for k in PROFILE_LABELS if request.POST.get(f"profile_{k}") == "1"]
        try:
            result = apply.apply_items(run, tenant, decisions)
        except apply.ApplyError as exc:
            messages.error(request, APPLY_ERRORS.get(str(exc), APPLY_ERRORS["not_ready"]))
            return to_run()
        apply.apply_profile(run, tenant, fields)
        messages.success(
            request,
            _("%(created)s neu, %(updated)s aktualisiert. Fotos werden im Hintergrund geladen.")
            % {"created": result.created, "updated": result.updated},
        )
        if result.over_limit:
            messages.warning(request, apply_limit_message(result.over_limit))
        if result.errors:
            messages.error(
                request,
                _("Nicht gespeichert: %(names)s. Bitte prüfen und erneut versuchen.")
                % {"names": ", ".join(result.errors[:10])},
            )
        return to_run()
    return render(
        request,
        "imports/website_run.html",
        {
            "run": run,
            "items": items,
            "active": run.status in SiteImportRun.ACTIVE,
            "profile": run.profile or {},
            "profile_rows": _profile_rows(run, tenant),
            "categories": Category.objects.filter(is_active=True).order_by("sort_order"),
            "usage": apply.usage(tenant),
            "contact_email": _contact_email(),
            "ai_label": AI_LABEL,
            "can_eintrag": _can_eintrag(tenant, run),
            "verified": verify.is_verified(run),
            "verify_meta": verify.meta_tag(),
            "verify_file": verify.FILE_PATH,
            "verify_token": verify.token(),
            "wizard_back": back,
        },
    )


def _wizard_back(request) -> str:
    """AIS-3: `next` — только путь мастера этого хоста (иначе пусто: открытого редиректа нет)."""
    from django.urls import reverse

    from apps.core.owner_login import safe_next

    value = safe_next(request, request.GET.get("next", ""), default="")
    return value if value.startswith(reverse("setup")) else ""


APPLY_ERRORS = {
    "not_ready": _("Dieser Import wurde bereits übernommen oder ist nicht mehr aktuell."),
    "stale": _("Es gibt einen neueren Import. Bitte übernehmen Sie den neuesten."),
    "unverified": _("Bitte bestätigen Sie zuerst, dass die Website Ihnen gehört."),
}


def _can_eintrag(tenant, run) -> bool:
    """Предложить визитку: импорт применён, сайт подтверждён, сайт бизнеса — https на
    подтверждённом хосте, профиль ещё не лёгкий. Проверяется и на POST (сервер)."""
    from apps.core import storefront_profile

    from .site.crawl import same_site
    from .site.verify import verified_host

    website = tenant.website_url or ""
    own = verified_host()
    return (
        run.status == run.STATUS_APPLIED
        and bool(own)
        and website.startswith("https://")
        and same_site(website, own)
        and not storefront_profile.is_aktionen(tenant)
    )


def _enable_eintrag(tenant) -> bool:
    """Профиль «eintrag» — точечной записью свежего конфига, затем пересинхронизация
    каталога города: листинги сразу ведут на сайт владельца (не ждут ночной сверки).
    Лёгкий профиль уже выбран в соседней вкладке (`_can_eintrag` судил по запросу) — цел.
    True — визитка включена (в том числе уже была: двойной клик)."""
    from django.db import connection, transaction

    from apps.aggregator.tasks import reconcile_city_catalog
    from apps.core import config_write, storefront_profile

    already = False

    def mutate(row):
        nonlocal already
        if storefront_profile.is_aktionen(row):
            already = storefront_profile.is_eintrag(row)
            return config_write.SKIP
        row.site_config["profile"] = storefront_profile.EINTRAG

    if not config_write.update_config(tenant, mutate):
        return already
    schema = connection.schema_name
    transaction.on_commit(
        lambda: reconcile_city_catalog.delay(
            dedupe_key=f"city-reconcile:{schema}:eintrag", tenant_schema=schema
        )
    )
    return True


def _contact_email() -> str:
    from apps.promotions.limits import contact_email

    return contact_email()


def apply_limit_message(count: int) -> str:
    return _(
        "%(n)s Artikel wurden nicht übernommen: Der kostenlose Import umfasst bis zu "
        "%(limit)s Artikel. Mehr? Schreiben Sie uns: %(contact)s"
    ) % {"n": count, "limit": settings.IMPORT_FREE_ITEMS, "contact": _contact_email()}
