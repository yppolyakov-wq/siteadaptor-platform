"""CRUD товаров в кабинете арендатора (HTMX).

Список с live-search и фильтрами; create/edit/delete; загрузка/удаление картинок.
Все вьюхи требуют логина владельца (логин на субдомене своей схемы).
"""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.core import card_forms, freshness, object_structure, vat
from apps.core.archetypes import FOOD_BUSINESS_TYPES as _FOOD_BUSINESS_TYPES
from apps.core.csv_safe import csv_safe
from apps.core.form_fields import RELOAD, resolve_shared
from apps.core.i18n_input import apply_i18n_overlay, extra_locales, i18n_inputs_for
from apps.core.richtext import clean_input
from apps.core.sale_locks import update_in_order
from apps.inventory.services import log_catalog_change

from . import form_flags, writers
from .forms import CategoryForm, ProductForm, move_category_blocks
from .images import (
    _drop_unused,
    append_photos,
    gallery_primary,
    gallery_remove,
    save_product_image,
)
from .models import (
    Category,
    Combo,
    ComboGroup,
    ComboOption,
    ModifierGroup,
    ModifierOption,
    Product,
    ProductVariant,
)
from .option_styles import MODIFIER_STYLE_KEYS, MODIFIER_STYLES, VARIANT_STYLES

# W2: пищевая маркировка (аллергены/добавки/диеты/происхождение) осмысленна только у
# гастро/еды — секция формы товара показывается только этим архетипам (у прочих скрыта
# CSS-ом, поля остаются в форме → Save их не стирает). X4: источник переехал в
# apps/core/archetypes.py (его же читает навигация); имя здесь сохранено —
# на него ссылаются public_views/siteui/тесты.
FOOD_BUSINESS_TYPES = _FOOD_BUSINESS_TYPES


def _product_form_flags(request):
    """W2: флаги вида формы товара. FB-33 M5d-8 (ревью M5): один источник —
    `apps/catalog/form_flags.py::product_form_flags` (его же читает окно «Inhalt»)."""
    return form_flags.product_form_flags(getattr(request, "tenant", None))


def _i18n_ctx(form, request):
    """Ф1/Ф2: группы i18n-полей формы товара для переключателя языка. name/description —
    full-dict (i18n_groups в табе Basics); origin/ingredients — overlay (per-locale инпуты
    в табе Kennzeichnung, `origin_i18n_inputs`). Оба переключаются глобальным свитчером."""
    from apps.core.i18n_input import i18n_form_groups, i18n_inputs_for

    tenant = getattr(request, "tenant", None)
    ctx = i18n_form_groups(form, tenant, fields=("name", "description"))
    # Ф2: overlay-переводы origin/ingredients (extra-локали; база — плоское поле формы).
    ctx["origin_i18n_inputs"] = i18n_inputs_for(
        getattr(form, "instance", None), tenant, fields=("origin", "ingredients")
    )
    return ctx


def _save_product_overlays(product, request):
    """Ф2: записать overlay-переводы origin/ingredients из POST (`<field>_<loc>`)."""
    from apps.core.i18n_input import apply_i18n_overlay

    changed = apply_i18n_overlay(
        product, request.POST, getattr(request, "tenant", None), fields=("origin", "ingredients")
    )
    if changed:
        product.save(update_fields=changed)


def _parse_price(raw):
    """«4,90» / «4.90» / «1.234,50» / пусто → Decimal или None (пусто/мусор/отрицательное).
    UX-D D6.0b: общий разбор — раньше «NaN» падал на сравнении, «Infinity» шёл в запись.
    Знаков после запятой может быть больше двух: тем же разбором читается и объём для
    Grundpreis («0,125 kg», три знака — ревью D6.0b)."""
    from apps.core.money import parse_money

    try:
        value = parse_money(raw)
    except ValueError:
        return None
    if value is None or not value.is_finite() or value < 0 or value > Decimal("10000000"):
        return None
    return value


def _parse_weight(raw):
    """SHP-1b: вес в граммах: целое 1…1 000 000, иначе None (пусто/мусор = «не знаю»)."""
    value = _parse_int(raw)
    return value if value and 0 < value <= 1_000_000 else None


def _parse_int(raw):
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _handle_uploads(request, obj, *, folder="products") -> None:
    """Сохраняет загруженные файлы в obj.images (FileRef-envelope).

    FB-6: обобщено с товара на любую сущность с JSON-полем `images`
    (Product, Category); folder — подпапка storage."""
    files = request.FILES.getlist("images")
    if not files:
        return
    has_primary = any(img.get("is_primary") for img in obj.images or [])
    refs = []
    for f in files:
        try:
            ref = save_product_image(f, is_primary=not has_primary, folder=folder)
        except ValidationError as exc:
            messages.error(request, f"{f.name}: {'; '.join(exc.messages)}")
            continue
        has_primary = True
        refs.append(ref)
    append_photos(obj, refs)


def _uploaded_variant_image(request, field="image") -> dict | None:
    """Одно фото варианта → FileRef (или None).

    Кривой файл не должен ронять сохранение варианта — цена/остаток важнее
    картинки, поэтому ошибку показываем сообщением и идём дальше."""
    uploaded = request.FILES.get(field)
    if not uploaded:
        return None
    try:
        return save_product_image(uploaded, is_primary=True, folder="variants")
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
        return None


@login_required
def product_list(request):
    """SR-1: страница умерла — единственная поверхность ассортимента теперь
    `/dashboard/angebote/` (вид «Liste» несёт её инструменты). 302 с переносом
    GET на новые имена параметров (прецедент W10-6/X2b)."""
    from urllib.parse import urlencode

    from django.http import HttpResponseRedirect

    params = {}
    if request.GET.get("q"):
        params["q"] = request.GET["q"]
    if request.GET.get("category"):
        params["kategorie"] = request.GET["category"]
    if request.GET.get("active"):
        params["status"] = request.GET["active"]
    url = reverse("sellable-manage")
    if params:
        url += "?" + urlencode(params)
    return HttpResponseRedirect(url)


def _assistant_initial(request, fields: tuple[str, ...], ref_param: str, ref_field: str) -> dict:
    """STU-19c: prefill from the setup helper's link (GET only, whitelisted fields).

    Values only pre-populate the form; the owner still checks and saves them. A category
    is referenced by its German name and resolved here — an unknown name is ignored.
    """
    if request.method != "GET":
        return {}
    initial = {f: request.GET[f][:200] for f in fields if request.GET.get(f)}
    ref = (request.GET.get(ref_param) or "").strip()[:80]
    if ref:
        cat = Category.objects.filter(name__de__iexact=ref).order_by("pk").first()
        if cat is not None:
            initial[ref_field] = cat.pk
    return initial


@login_required
def product_create(request):
    form = ProductForm(
        request.POST or None,
        tenant=getattr(request, "tenant", None),
        initial=_assistant_initial(
            request, ("name_de", "base_price", "description_de"), "category_name", "category"
        ),
    )
    if request.method == "POST" and form.is_valid():
        product = form.save()
        _save_product_overlays(product, request)  # Ф2: переводы origin/ingredients
        # T1: стартовый остаток нового товара → в склад-леджер (реконсиляция). A-4a: тот же
        # пост-шаг, что у писателя ассистента (`catalog.writers`) — один путь создания.
        writers.after_product_created(product, getattr(request.user, "username", ""))
        _handle_uploads(request, product)
        return redirect("catalog:product-edit", pk=product.pk)
    return render(
        request,
        "catalog/product_form.html",
        {
            "form": form,
            "is_create": True,
            "nav": "catalog",
            **_product_form_flags(request),
            **_i18n_ctx(form, request),
        },
    )


def _faq_ctx(request, product) -> dict:
    from apps.core import object_faq

    return object_faq.form_ctx(product, "product", getattr(request, "tenant", None))


@login_required
def product_edit(request, pk):
    tenant = getattr(request, "tenant", None)
    saved = False
    if request.method == "POST":
        from apps.core import object_faq

        with transaction.atomic():
            # FB-33 33h2: проверка и запись — по строке под блокировкой: остаток, фото и свои
            # вопросы свежие (`save` пишет все столбцы), продажа ждёт конца сохранения
            rows = Product.objects.select_for_update(no_key=True)
            product = get_object_or_404(rows, pk=pk)
            old_stock = product.stock_quantity  # T1: до правки формы (для леджер-дельты)
            form = ProductForm(request.POST, instance=product, tenant=tenant)
            saved = form.is_valid()
            if saved:
                freshness.stamp(product)  # Г3: Save владельца = «позиция актуальна»
                product = form.save()
                # T1: правка остатка в каталоге пишет движение (не трогая счётчик) →
                # счётчик и леджер сходятся, реконсиляция не «расходится сама».
                log_catalog_change(
                    product=product,
                    old=old_stock,
                    new=product.stock_quantity,
                    actor=getattr(request.user, "username", ""),
                )
    else:
        product = get_object_or_404(Product, pk=pk)
        form = ProductForm(instance=product, tenant=tenant)
    if saved:
        _save_product_overlays(product, request)  # Ф2: переводы origin/ingredients
        _handle_uploads(request, product)
        # FB-33 M6c4 (§9.3): вкладки «Seitenaufbau» нет — структуру страницы форма не пишет
        # (правится только на экране «Seitenaufbau»; поля `ps_*` не читаются).
        # FB-33 M2b-2b: свои вопросы FAQ — по сентинелу, под блокировкой и со сверкой отпечатка
        faq_notes: list = []
        object_faq.save_from_form(
            product, "product", request.POST, getattr(request, "tenant", None), faq_notes
        )
        for note in faq_notes:
            messages.warning(request, note)
        return redirect("catalog:product-edit", pk=product.pk)
    return render(
        request,
        "catalog/product_form.html",
        {
            "form": form,
            "is_create": False,
            "product": product,
            # FB-33 M6c4: строка «Seite im Shop» вместо вкладки «Seitenaufbau»
            "page_row": object_structure.page_row(request, "product", product),
            # FB-33 M2b-2b: свои вопросы FAQ товара (общий редактор форм объекта)
            **_faq_ctx(request, product),
            "variants": product.variants.all(),
            # KA-12 WR-5: цвета вариантов — для «Foto für eine Farbe» (без дублей).
            "variant_colors": sorted(
                {c for c in product.variants.values_list("color", flat=True) if c}, key=str.lower
            ),
            "modifier_groups": product.modifier_groups.prefetch_related("options"),
            # FB-24b/c: оси вариантов товара (типы опций магазина) и поля генератора по ним.
            **_axis_ctx(product),
            # O-2: реестры видов отображения (витрина и кабинет читают один список).
            "variant_styles": VARIANT_STYLES,
            "modifier_styles": MODIFIER_STYLES,
            "nav": "catalog",
            **_product_form_flags(request),
            **_i18n_ctx(form, request),
        },
    )


# ---------------------------------------------------------------------------
# Варианты товара (R1): чай 100/250 г, размеры — CRUD на странице товара
# ---------------------------------------------------------------------------


@login_required
@require_POST
def variant_add(request, pk):
    product = get_object_or_404(Product, pk=pk)
    label = (request.POST.get("label") or "").strip()
    # M4-A: варианты можно заводить осями (размер/цвет) — label тогда собирается
    # из них («S · Blau»). Прежний путь «только label» работает как раньше.
    size = (request.POST.get("size") or "").strip()
    color = (request.POST.get("color") or "").strip()
    if not label:
        label = " · ".join(part for part in (size, color) if part)
    if not label:
        messages.error(request, _("Variant label is required."))
    elif ProductVariant.objects.filter(product=product, label=label).exists():
        messages.error(request, _("A variant with this label already exists."))
    else:
        variant = ProductVariant.objects.create(
            product=product,
            label=label,
            size=size,
            color=color,
            sku=(request.POST.get("sku") or "").strip(),
            gtin=(request.POST.get("gtin") or "").strip(),
            price=_parse_price(request.POST.get("price")),
            content_amount=_parse_price(request.POST.get("content")),
            shipping_weight_g=_parse_weight(request.POST.get("weight_g")),  # SHP-1b
            stock_quantity=_parse_int(request.POST.get("stock")),
            cost_price=_parse_price(request.POST.get("cost")),  # T5
            reorder_point=_parse_int(request.POST.get("reorder_point")),  # T5
            reorder_target=_parse_int(request.POST.get("reorder_target")),  # T5
            sort_order=_parse_int(request.POST.get("sort")) or 0,
        )
        new_image = _uploaded_variant_image(request)
        if new_image:
            variant.images = [new_image]
            variant.save(update_fields=["images", "updated_at"])
        # T1: стартовый остаток варианта → в склад-леджер.
        log_catalog_change(
            product=product,
            variant=variant,
            old=None,
            new=variant.stock_quantity,
            actor=getattr(request.user, "username", ""),
        )
        freshness.confirm(product)  # Г3: правка варианта подтверждает товар
        messages.success(request, _("Variant added."))
    return redirect("catalog:product-edit", pk=pk)


MAX_GENERATED_VARIANTS = 120  # KA-12 WR-5: 12 размеров × 10 цветов — потолок одной операции


def _axis_ctx(product) -> dict:
    """FB-24: строки выбора осей + оси товара для генератора (свои типы — с подписью)."""
    from apps.catalog import option_types, options
    from apps.catalog.models import OptionType
    from apps.catalog.options_views import product_axis_rows

    axes = options.product_axes(product)
    by_code = {t.code: t for t in OptionType.objects.filter(code__in=axes)}
    generator_axes = [
        {
            "code": code,
            "label": option_types.type_label(by_code[code])
            if code in by_code
            else option_types.standard_label(code),
        }
        for code in axes
        if code not in option_types.FIELD_BACKED
    ]
    return {
        "axis_rows": product_axis_rows(product),
        "axes_custom": generator_axes,
        "axes_has_size": "size" in axes,
        "axes_has_color": "color" in axes,
    }


def _axis_values(raw) -> list[str]:
    """«S, M, L» / по строкам → ["S", "M", "L"] (без пустых и дублей, порядок ввода)."""
    seen, out = set(), []
    for part in (raw or "").replace("\n", ",").split(","):
        value = part.strip()[:40]
        if value and value.lower() not in seen:
            seen.add(value.lower())
            out.append(value)
            if len(out) > MAX_GENERATED_VARIANTS:  # ревью WR-5: без «миллиона» значений
                break
    return out


@login_required
@require_POST
def variant_generate(request, pk):
    """KA-12 WR-5 (E3.1): все сочетания «размеры × цвета» одним действием. Существующие
    варианты пропускаются (по метке), цена/остаток — общие; стартовый остаток — в леджер."""
    from itertools import product as cartesian

    from django.db import transaction

    from apps.catalog import option_types, options
    from apps.catalog.models import OptionType

    product = get_object_or_404(Product, pk=pk)
    sizes = _axis_values(request.POST.get("sizes")) or [""]
    colors = _axis_values(request.POST.get("colors")) or [""]
    # FB-24c: своих осей у товара до двух (всего ≤ 3) — значения тем же вводом «A, B».
    axes = options.product_axes(product)
    extra_types = list(
        OptionType.objects.filter(code__in=[c for c in axes if c not in option_types.FIELD_BACKED])
    )
    extra_types.sort(key=lambda t: axes.index(t.code))
    extra_values = [_axis_values(request.POST.get(f"axis_{t.code}")) or [""] for t in extra_types]
    # Ревью WR-5: размер произведения проверяем ДО построения списка сочетаний.
    total = len(sizes) * len(colors)
    for vals in extra_values:
        total *= len(vals)
    too_many = total > MAX_GENERATED_VARIANTS
    combos = [] if too_many else [c for c in cartesian(sizes, colors, *extra_values) if any(c)]
    if not combos and not too_many:
        messages.error(request, _("Bitte Größen und/oder Farben angeben."))
        return redirect("catalog:product-edit", pk=pk)
    if too_many or len(combos) > MAX_GENERATED_VARIANTS:
        messages.error(
            request,
            _("Höchstens %(n)s Varianten auf einmal.") % {"n": MAX_GENERATED_VARIANTS},
        )
        return redirect("catalog:product-edit", pk=pk)
    price = _parse_price(request.POST.get("price"))
    stock = _parse_int(request.POST.get("stock"))
    created = 0
    with transaction.atomic():
        existing = set(
            ProductVariant.objects.filter(product=product).values_list("label", flat=True)
        )
        order = ProductVariant.objects.filter(product=product).count()
        for combo in combos:
            size, color, *rest = combo
            values = {"size": size, "color": color}
            values.update({t.code: v for t, v in zip(extra_types, rest, strict=True)})
            ordered = {c: values.get(c, "") for c in [*axes, "size", "color"] if c in values}
            label = option_types.axes_label(ordered)[:100]
            if label in existing:
                continue
            variant = ProductVariant.objects.create(
                product=product,
                label=label,
                size=size,
                color=color,
                price=price,
                stock_quantity=stock,
                sort_order=order + created,
            )
            for option_type, value in zip(extra_types, rest, strict=True):
                if value:
                    options.set_variant_option(variant, option_type, value)
            existing.add(label)
            created += 1
            log_catalog_change(
                product=product,
                variant=variant,
                old=None,
                new=variant.stock_quantity,
                actor=getattr(request.user, "username", ""),
            )
    if created:
        freshness.confirm(product)
        messages.success(request, _("%(n)s Varianten angelegt.") % {"n": created})
    else:
        messages.info(request, _("Alle Kombinationen gibt es schon."))
    return redirect("catalog:product-edit", pk=pk)


@login_required
@require_POST
def variant_color_photo(request, pk):
    """KA-12 WR-5 (E3.1): одно фото на ЦВЕТ — для всех вариантов этого цвета сразу
    (5 размеров синего = одна загрузка, а не пять)."""
    product = get_object_or_404(Product, pk=pk)
    color = (request.POST.get("color") or "").strip()
    variants = (
        list(ProductVariant.objects.filter(product=product, color__iexact=color)) if color else []
    )
    if not variants:
        messages.error(request, _("Keine Varianten mit dieser Farbe."))
        return redirect("catalog:product-edit", pk=pk)
    image = _uploaded_variant_image(request)
    if not image:
        messages.error(request, _("Bitte ein Foto auswählen."))
        return redirect("catalog:product-edit", pk=pk)
    from django.db import transaction

    with transaction.atomic():
        for variant in variants:
            variant.images = [image]
            variant.save(update_fields=["images", "updated_at"])
    messages.success(
        request,
        _("Foto für %(n)s Varianten in „%(color)s“ gesetzt.")
        % {"n": len(variants), "color": color},
    )
    return redirect("catalog:product-edit", pk=pk)


@login_required
@require_POST
def variant_update(request, pk, vid):
    get_object_or_404(ProductVariant, pk=vid, product_id=pk)
    # файл — до блокировки: долгое хранилище не держит строку
    new_image = _uploaded_variant_image(request)
    try:
        with transaction.atomic():
            variant = _write_variant(request, pk, vid, new_image)
    except Exception:  # 33-DR: запись не удалась — новый файл не остаётся лишним
        _drop_unused([new_image] if new_image else [])
        raise
    if variant is None:  # FB-33 33h2: остаток меняли и владелец, и продажи — переспросить
        _drop_unused([new_image] if new_image else [])
        messages.error(request, RELOAD)
    else:
        freshness.confirm(variant.product)  # Г3: правка варианта подтверждает товар
        messages.success(request, _("Variant updated."))
    return redirect("catalog:product-edit", pk=pk)


def _write_variant(request, pk, vid, new_image):
    """Строка варианта из формы, под блокировкой; None — отказ, ничего не записано."""
    # 33-DR: сначала товар — как смета и производство; иначе взаимная блокировка на COMMIT
    get_object_or_404(Product.objects.select_for_update(no_key=True), pk=pk)
    rows = ProductVariant.objects.select_for_update(no_key=True)
    variant = get_object_or_404(rows, pk=vid, product_id=pk)
    old_stock = variant.stock_quantity  # T1: до правки (для леджер-дельты)
    variant.price = _parse_price(request.POST.get("price"))
    variant.content_amount = _parse_price(request.POST.get("content"))
    if "stock" in request.POST:
        variant.stock_quantity, refused = resolve_shared(
            _parse_int(request.POST["stock"]), request.POST.get("opened_stock"), old_stock
        )
        if refused:
            return None
    variant.cost_price = _parse_price(request.POST.get("cost"))  # T5
    variant.reorder_point = _parse_int(request.POST.get("reorder_point"))  # T5
    variant.reorder_target = _parse_int(request.POST.get("reorder_target"))  # T5
    variant.sort_order = _parse_int(request.POST.get("sort")) or 0
    # Фидбэк 2026-08-04: артикул варианта редактируется из кабинета (раньше —
    # только CSV-импортом; поле в модели было с M4-A).
    variant.sku = (request.POST.get("sku") or "").strip()
    variant.gtin = (request.POST.get("gtin") or "").strip()
    variant.is_active = bool(request.POST.get("is_active"))
    fields = []
    # SHP-1b: вес варианта — только если форма его прислала (presence-guard, W0)
    if request.POST.get("weight_present"):
        variant.shipping_weight_g = _parse_weight(request.POST.get("weight_g"))
        fields.append("shipping_weight_g")
    # M4-A: оси пишем ТОЛЬКО если форма их прислала (presence-guard, инвариант W0)
    # — иначе частичная форма стёрла бы размер/цвет.
    if request.POST.get("axes_present"):
        variant.size = (request.POST.get("size") or "").strip()
        variant.color = (request.POST.get("color") or "").strip()
        fields += ["size", "color"]
    # M4-A довод (2026-08-01): фото варианта. Поле завели в M4-A и витрина
    # подменяет им главное фото, но загрузить его было НЕЧЕМ — заполнял только
    # демо-кит. Одно фото на вариант: галерея товара остаётся у товара.
    if new_image or request.POST.get("remove_image"):
        variant.images = [new_image] if new_image else []
        fields.append("images")
    # I18N-10: переводы МЕТОК (label/size/color) для витрины. Плоские поля выше
    # остаются ключами учёта; apply_i18n_overlay сам presence-guard'ит (поля нет
    # в POST → перевод не трогаем).
    fields += apply_i18n_overlay(
        variant, request.POST, getattr(request, "tenant", None), fields=("label", "size", "color")
    )
    variant.save(
        update_fields=fields
        + [
            "price",
            "content_amount",
            "stock_quantity",
            "cost_price",
            "reorder_point",
            "reorder_target",
            "sort_order",
            "sku",
            "gtin",
            "is_active",
            "updated_at",
        ]
    )
    # T1: правка остатка варианта в каталоге пишет движение (реконсиляция).
    log_catalog_change(
        product=variant.product,
        variant=variant,
        old=old_stock,
        new=variant.stock_quantity,
        actor=getattr(request.user, "username", ""),
    )
    return variant


@login_required
@require_POST
def variant_delete(request, pk, vid):
    get_object_or_404(ProductVariant, pk=vid, product_id=pk).delete()
    messages.success(request, _("Variant removed."))
    return redirect("catalog:product-edit", pk=pk)


# ---------------------------------------------------------------------------
# Модификаторы / Extras блюда (A4 Gastro): группы + опции — CRUD на товаре
# ---------------------------------------------------------------------------


@login_required
@require_POST
def modifier_group_add(request, pk):
    product = get_object_or_404(Product, pk=pk)
    name = (request.POST.get("name") or "").strip()
    if not name:
        messages.error(request, _("Group name is required."))
    else:
        ModifierGroup.objects.create(
            product=product,
            name=name,
            min_select=_parse_int(request.POST.get("min")) or 0,
            max_select=_parse_int(request.POST.get("max")) or 0,
            sort_order=_parse_int(request.POST.get("sort")) or 0,
        )
        messages.success(request, _("Modifier group added."))
    return redirect("catalog:product-edit", pk=pk)


@login_required
@require_POST
def modifier_group_update(request, pk, gid):
    group = get_object_or_404(ModifierGroup, pk=gid, product_id=pk)
    group.name = (request.POST.get("name") or group.name).strip()
    group.min_select = _parse_int(request.POST.get("min")) or 0
    group.max_select = _parse_int(request.POST.get("max")) or 0
    group.sort_order = _parse_int(request.POST.get("sort")) or 0
    group.is_active = bool(request.POST.get("is_active"))
    fields = ["name", "min_select", "max_select", "sort_order", "is_active", "updated_at"]
    # O-2: вид выбора — под сентинелом (частичная форма не должна его сбрасывать).
    if request.POST.get("style_present"):
        style = (request.POST.get("display_style") or "").strip()
        group.display_style = style if style in MODIFIER_STYLE_KEYS else ""
        fields.append("display_style")
    # I18N-10: перевод названия группы («Teig» → «Тесто») для витрины.
    fields += apply_i18n_overlay(
        group, request.POST, getattr(request, "tenant", None), fields=("name",)
    )
    group.save(update_fields=fields)
    messages.success(request, _("Modifier group updated."))
    return redirect("catalog:product-edit", pk=pk)


@login_required
@require_POST
def modifier_group_delete(request, pk, gid):
    get_object_or_404(ModifierGroup, pk=gid, product_id=pk).delete()
    messages.success(request, _("Modifier group removed."))
    return redirect("catalog:product-edit", pk=pk)


@login_required
@require_POST
def modifier_option_add(request, pk, gid):
    group = get_object_or_404(ModifierGroup, pk=gid, product_id=pk)
    label = (request.POST.get("label") or "").strip()
    if not label:
        messages.error(request, _("Option label is required."))
    else:
        ModifierOption.objects.create(
            group=group,
            label=label,
            sku=(request.POST.get("sku") or "").strip(),  # фидбэк 2026-08-04
            price_delta=_parse_price(request.POST.get("delta")) or Decimal("0"),
            sort_order=_parse_int(request.POST.get("sort")) or 0,
            # O-2: фото опции (для видов «плитки»/«список с фото»).
            image=_uploaded_variant_image(request) or {},
        )
        messages.success(request, _("Option added."))
    return redirect("catalog:product-edit", pk=pk)


@login_required
@require_POST
def modifier_option_update(request, pk, gid, oid):
    option = get_object_or_404(ModifierOption, pk=oid, group_id=gid, group__product_id=pk)
    option.label = (request.POST.get("label") or option.label).strip()
    option.sku = (request.POST.get("sku") or "").strip()  # фидбэк 2026-08-04
    option.price_delta = _parse_price(request.POST.get("delta")) or Decimal("0")
    option.sort_order = _parse_int(request.POST.get("sort")) or 0
    option.is_active = bool(request.POST.get("is_active"))
    opt_fields = ["label", "sku", "price_delta", "sort_order", "is_active", "updated_at"]
    new_image = _uploaded_variant_image(request)
    if new_image or request.POST.get("remove_image"):
        option.image = new_image or {}
        opt_fields.append("image")
    # I18N-10: перевод метки опции; в заказ по-прежнему уходит плоский снимок.
    opt_fields += apply_i18n_overlay(
        option, request.POST, getattr(request, "tenant", None), fields=("label",)
    )
    option.save(update_fields=opt_fields)
    messages.success(request, _("Option updated."))
    return redirect("catalog:product-edit", pk=pk)


@login_required
@require_POST
def modifier_option_delete(request, pk, gid, oid):
    get_object_or_404(ModifierOption, pk=oid, group_id=gid, group__product_id=pk).delete()
    messages.success(request, _("Option removed."))
    return redirect("catalog:product-edit", pk=pk)


@login_required
def product_delete(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if request.method == "POST":
        product.delete()  # soft-delete
        return redirect("sellable-manage")
    return render(
        request,
        "catalog/product_confirm_delete.html",
        {"product": product, "nav": "catalog"},
    )


@login_required
def product_image_delete(request, pk, image_id):
    """Удаляет одну картинку товара (из списка и из storage)."""
    product = get_object_or_404(Product, pk=pk)
    if request.method == "POST":
        # Список — от строки под блокировкой: соседняя вкладка могла его изменить (33e1).
        with transaction.atomic():
            product = get_object_or_404(Product.objects.select_for_update(), pk=pk)
            product.images = gallery_remove(product.images, image_id)
            product.save(update_fields=["images", "updated_at"])
    return redirect("catalog:product-edit", pk=pk)


@login_required
def product_image_primary(request, pk, image_id):
    """Делает выбранную картинку главной."""
    product = get_object_or_404(Product, pk=pk)
    if request.method == "POST":
        # Список — от строки под блокировкой: соседняя вкладка могла удалить фото (33e2).
        with transaction.atomic():
            product = get_object_or_404(Product.objects.select_for_update(), pk=pk)
            product.images = gallery_primary(product.images, image_id)
            product.save(update_fields=["images", "updated_at"])
    return redirect("catalog:product-edit", pk=pk)


# ---------------------------------------------------------------------------
# Категории (CRUD + иерархия)
# ---------------------------------------------------------------------------


def _category_tree() -> list:
    """Плоский список живых категорий в порядке дерева.

    Каждой записи проставляем .level (глубина) и .product_count. Категории,
    чей родитель удалён/отсутствует, показываем как корневые (не теряем их).
    """
    cats = list(Category.objects.all())
    alive_ids = {c.pk for c in cats}
    children_map: dict = {}
    for c in cats:
        key = c.parent_id if c.parent_id in alive_ids else None
        children_map.setdefault(key, []).append(c)

    counts = dict(
        Product.objects.values("category_id")
        .annotate(n=Count("id"))
        .values_list("category_id", "n")
    )

    rows: list = []

    def walk(parent_key, level):
        for c in sorted(children_map.get(parent_key, []), key=lambda x: (x.sort_order, x.slug)):
            c.level = level
            c.product_count = counts.get(c.pk, 0)
            rows.append(c)
            walk(c.pk, level + 1)

    walk(None, 0)
    return rows


def _descendants(category) -> list:
    """Все живые потомки категории (без неё самой)."""
    result: list = []
    stack = list(Category.objects.filter(parent=category))
    while stack:
        node = stack.pop()
        result.append(node)
        stack.extend(Category.objects.filter(parent=node))
    return result


@login_required
def category_list(request):
    """SR-4 (канвас Kategorien): плитки с фото — фото и имя кликабельны →
    форма категории; подкатегории — чипами в плитке родителя."""
    if request.method == "POST" and request.POST.get("action") == "city_map":
        return _save_city_map(request)  # старая форма списка (до UX-D D8.3)
    tree = _category_tree()
    roots, cur = [], None
    for c in tree:
        if c.level == 0:
            cur = {"cat": c, "children": []}
            roots.append(cur)
        elif cur is not None:
            cur["children"].append(c)
    return render(
        request,
        "catalog/category_list.html",
        {
            "nav": "categories",
            "categories": tree,
            "roots": roots,
            # UX-D D8.3: сопоставление с каталогом города — свой экран; здесь сводка.
            "city_summary": _city_summary(tree) if tree else None,
        },
    )


def _city_summary(tree) -> dict:
    return {
        "total": len(tree),
        "own": sum(1 for c in tree if c.city_category),
        "hidden": sum(1 for c in tree if c.hide_in_city),
    }


@login_required
def category_city_map(request):
    """UX-D D8.3: «Zuordnung zum Stadtkatalog» — выпадающий список у каждой категории
    (до 50 полей) жил под плитками списка; теперь свой экран (та же форма и запись)."""
    if request.method == "POST":
        return _save_city_map(request, back="catalog:category-city-map")
    tree = _category_tree()
    return render(
        request,
        "catalog/category_city_map.html",
        {
            "nav": "categories",
            "city_map": _city_map_rows(tree),  # T-8.13b
            "city_map_groups": _city_map_groups(request, tree),
        },
    )


def _city_map_rows(tree) -> list[dict]:
    """T-8.13b: строки «своя категория → категория города» (выбор + что выйдет само)."""
    from apps.core import city_categories as cc

    from . import city

    rows = []
    for c in tree:
        auto = city.auto_for(c)
        rows.append(
            {
                "cat": c,
                "own": cc.normalize_category(c.city_category),
                "auto_label": cc.label(auto) if auto else _("ohne Zuordnung"),
            }
        )
    return rows


def _city_map_groups(request, tree):
    """Категории разделов своего типа бизнеса; уже выбранные у строк — сохраняются."""
    from apps.core import city_categories as cc

    tenant = getattr(request, "tenant", None)
    keep = {c.city_category for c in tree if c.city_category}
    return cc.grouped_choices(getattr(tenant, "business_type", None), keep=keep)


def _save_city_map(request, back="catalog:category-list"):
    """Пишем только присланные строки; чужой id и неизвестный слаг игнорируются."""
    from apps.core import city_categories as cc

    ids = request.POST.getlist("map_id")
    changed = 0
    btype = getattr(getattr(request, "tenant", None), "business_type", "")
    for cat in Category.objects.filter(pk__in=[i for i in ids if _is_uuid(i)]):
        value = cc.normalize_category(request.POST.get(f"map_{cat.pk}", ""))
        # Чужой типу бизнеса раздел не принимаем (прежний выбор строки остаётся).
        if value != cat.city_category and not cc.category_allowed(value, btype):
            value = cat.city_category
        # T-8.11: строка несёт и «не в каталоге города» (галочка; строка прислана → снятая
        # галочка значит «показывать»).
        hide = bool(request.POST.get(f"hide_{cat.pk}"))
        if value != cat.city_category or hide != cat.hide_in_city:
            cat.city_category = value
            cat.hide_in_city = hide
            cat.save(update_fields=["city_category", "hide_in_city"])
            changed += 1
    if changed:
        _resync_city_catalog(request)
    messages.success(request, _("Zuordnung gespeichert (%(n)s geändert).") % {"n": changed})
    return redirect(back)


def _resync_city_catalog(request) -> None:
    """Акции на товары этих категорий получают новую рубрику города сразу."""
    from django.db import connection, transaction

    from apps.aggregator.tasks import reconcile_aggregator_schema

    schema = connection.schema_name
    transaction.on_commit(lambda: reconcile_aggregator_schema.delay(schema))


def _is_uuid(value) -> bool:
    import uuid

    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


@login_required
def category_create(request):
    form = CategoryForm(
        request.POST or None,
        tenant=getattr(request, "tenant", None),
        initial=_assistant_initial(request, ("name_de", "description_de"), "parent_name", "parent"),
    )
    if request.method == "POST" and form.is_valid():
        category = form.save()
        _handle_uploads(request, category, folder="categories")  # FB-6: фото категории
        return redirect("catalog:category-list")
    return render(
        request,
        "catalog/category_form.html",
        {
            "form": form,
            "is_create": True,
            "nav": "categories",
            # STU-12j (F9): формы карточки товаров ЭТОЙ категории (плитки, как у товара)
            "category_card_forms": card_forms.forms_for(card_forms.PRODUCT),
            **_i18n_ctx(form, request),
        },
    )


@login_required
def category_edit(request, pk):
    category = get_object_or_404(Category, pk=pk)
    form = CategoryForm(
        request.POST or None, instance=category, tenant=getattr(request, "tenant", None)
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        if {"city_category", "hide_in_city"} & set(form.changed_data):  # T-8.13b/T-8.11
            _resync_city_catalog(request)
        _handle_uploads(request, category, folder="categories")  # FB-6: фото категории
        return redirect("catalog:category-list")
    return render(
        request,
        "catalog/category_form.html",
        {
            "form": form,
            "is_create": False,
            "category": category,
            "nav": "categories",
            # FB-33 M6c4: строка «Seite im Shop» — вид страницы категории в «Seitenaufbau»
            "page_row": object_structure.page_row(request, "category", category),
            # STU-12j (F9): формы карточки товаров ЭТОЙ категории (плитки, как у товара)
            "category_card_forms": card_forms.forms_for(card_forms.PRODUCT),
            **_i18n_ctx(form, request),
        },
    )


@login_required
@require_POST
def category_inline_edit(request):
    """SE-2c-3: инлайн-правка имени категории прямо на канве витрины (?preview=1).

    JSON {category_pk, value} → пишет Category.name['de'] живой категории (AliveManager
    исключает удалённые). Только владелец (login_required на субдомене схемы). 204/400.
    """
    import json

    from django.http import HttpResponse, HttpResponseBadRequest

    try:
        data = json.loads(request.body or b"{}")
    except (ValueError, TypeError):
        return HttpResponseBadRequest()
    pk = data.get("category_pk")
    value = data.get("value", "")
    value = value.strip() if isinstance(value, str) else ""
    if not pk or not value:
        return HttpResponseBadRequest()
    try:
        category = Category.objects.get(pk=pk)
    except (Category.DoesNotExist, ValidationError, ValueError):
        return HttpResponseBadRequest()
    name = dict(category.name or {})
    name["de"] = value
    category.name = name
    category.save(update_fields=["name", "updated_at"])
    return HttpResponse(status=204)


@login_required
@require_POST
def product_inline_edit(request):
    """Инлайн-правка товара на канве — тонкий алиас единого диспетчера (UC2-4).

    Контракт/URL прежние: JSON {pk, field, value}; вайтлист/семантика полей —
    декларация INLINE_REGISTRY["product"] (apps/core/inline_edit.py):
    name/description → i18n['de'] (имя пустым не сохраняем), base_price —
    Decimal, только без вариантов; bump кэша — только на цене (как раньше)."""
    from apps.core.inline_edit import dispatch

    return dispatch(request, "product")


@login_required
@require_POST
def product_photo_edit(request):
    """M4 / пер-слайд: править галерею товара прямо на канве витрины (multipart).

    POST: pk, op ∈ {replace, add, remove}, image_id (для replace/remove), image
    (файл для replace/add). replace заменяет КОНКРЕТНЫЙ слайд по id в месте (одиночное
    фото → честная замена без дубля); add — добавляет; remove — удаляет. Реюз
    catalog.images.apply_gallery_op (валидация Pillow + storage + корректный primary).
    Сброс кэша витрины. Только владелец (login_required). 204; ошибка — JSON {"error"} 400 (29b).
    """
    from django.core.exceptions import ValidationError
    from django.db import transaction
    from django.http import HttpResponse, HttpResponseBadRequest

    from apps.catalog.images import apply_gallery_op, photo_error

    pk = request.POST.get("pk")
    op = request.POST.get("op", "replace")
    image_id = request.POST.get("image_id", "")
    uploaded = request.FILES.get("image")
    if not pk:
        return HttpResponseBadRequest()
    try:
        # Блокируем строку на время read-modify-write JSON-поля images — иначе две
        # параллельные правки (add+remove) затрут изменения друг друга (lost update).
        with transaction.atomic():
            product = Product.objects.select_for_update().get(pk=pk)
            product.images = apply_gallery_op(
                product.images, op=op, image_id=image_id, uploaded=uploaded, folder="products"
            )
            product.save(update_fields=["images", "updated_at"])
    except Product.DoesNotExist:
        return HttpResponseBadRequest()
    except (ValidationError, ValueError) as exc:
        return photo_error(exc)  # FB-33 29b: причина владельцу JSON-ом
    schema = getattr(getattr(request, "tenant", None), "schema_name", None)
    if schema:
        from apps.core.pagecache import bump_storefront_cache

        bump_storefront_cache(schema)
    return HttpResponse(status=204)


@login_required
def category_image_delete(request, pk, image_id):
    """FB-6: удаляет одну картинку категории (из списка и из storage)."""
    category = get_object_or_404(Category, pk=pk)
    if request.method == "POST":
        # Список — от строки под блокировкой: соседняя вкладка могла его изменить (33e1).
        with transaction.atomic():
            category = get_object_or_404(Category.objects.select_for_update(), pk=pk)
            category.images = gallery_remove(category.images, image_id)
            category.save(update_fields=["images", "updated_at"])
    return redirect("catalog:category-edit", pk=pk)


@login_required
def category_image_primary(request, pk, image_id):
    """FB-6: делает выбранную картинку категории главной (плитка витрины)."""
    category = get_object_or_404(Category, pk=pk)
    if request.method == "POST":
        # Список — от строки под блокировкой: соседняя вкладка могла удалить фото (33e2).
        with transaction.atomic():
            category = get_object_or_404(Category.objects.select_for_update(), pk=pk)
            category.images = gallery_primary(category.images, image_id)
            category.save(update_fields=["images", "updated_at"])
    return redirect("catalog:category-edit", pk=pk)


@login_required
def category_delete(request, pk):
    """Удаление категории (soft).

    Если есть подкатегории или товары — даём выбрать стратегию:
    reparent (перевесить детей на родителя, товары отвязать), cascade
    (удалить ветку целиком, товары отвязать) или cancel.
    """
    category = get_object_or_404(Category, pk=pk)
    children = list(Category.objects.filter(parent=category))
    product_count = Product.objects.filter(category=category).count()
    descendants = _descendants(category)
    branch = [category, *descendants]
    descendant_product_count = Product.objects.filter(category__in=branch).count()
    has_dependencies = bool(children) or product_count > 0

    if request.method == "POST":
        strategy = request.POST.get("strategy", "")

        if not has_dependencies:
            category.delete()
            move_category_blocks(category.slug, None)  # FB-27 R7
            messages.success(request, _("Category deleted."))
            return redirect("catalog:category-list")

        if strategy == "reparent":
            Category.objects.filter(parent=category).update(parent=category.parent)
            update_in_order(Product.objects.filter(category=category), category=None)
            category.delete()
            move_category_blocks(category.slug, None)  # FB-27 R7
            messages.success(
                request, _("Category deleted; subcategories moved up and products detached.")
            )
            return redirect("catalog:category-list")

        if strategy == "cascade":
            update_in_order(Product.objects.filter(category__in=branch), category=None)
            Category.objects.filter(pk__in=[c.pk for c in branch]).delete()  # bulk soft-delete
            # Ревью FB-29.2c: своя схема и места показа баннеров уходят и у каждой
            # категории ветки — иначе новая категория с тем же адресом получила бы их.
            for gone in branch:
                move_category_blocks(gone.slug, None)
            messages.success(request, _("Category and its subcategories deleted."))
            return redirect("catalog:category-list")

        # cancel / неизвестная стратегия — ничего не делаем
        return redirect("catalog:category-list")

    return render(
        request,
        "catalog/category_confirm_delete.html",
        {
            "category": category,
            "children": children,
            "product_count": product_count,
            "descendant_count": len(descendants),
            "descendant_product_count": descendant_product_count,
            "has_dependencies": has_dependencies,
            "nav": "categories",
        },
    )


# --- Combo-наборы (A4 Gastro): кабинет CRUD ----------------------------------------


@login_required
def combo_list(request):
    combos = Combo.objects.prefetch_related("groups__options").order_by("sort_order", "created_at")
    return render(request, "catalog/combo_list.html", {"combos": combos, "nav": "combos"})


def _apply_combo_extras(combo, request) -> list[str]:
    """MEN-2: поля «набора меню» из POST (create+edit). Возвращает имена полей.

    Форма выводит все поля всегда (W0-инвариант) — presence-сентинелы не нужны.
    """
    raw_cat = (request.POST.get("category") or "").strip()
    category = None
    if raw_cat:
        try:
            category = Category.objects.filter(pk=raw_cat).first()
        except (ValueError, ValidationError):
            category = None
    combo.category = category
    combo.price_per_person = bool(request.POST.get("price_per_person"))
    # PositiveSmallIntegerField: кламп, чтобы кривой ввод не ронял save (DataError).
    combo.min_persons = min(_parse_int(request.POST.get("min_persons")) or 0, 5000)
    types: list[str] = []
    for part in (request.POST.get("event_types") or "").replace("\n", ",").split(","):
        p = part.strip()[:40]
        if p and p not in types:
            types.append(p)
    combo.event_types = types[:12]  # кап как у anfrage.event_types (AF-1)
    combo.free_pool = bool(request.POST.get("free_pool"))
    return ["category", "price_per_person", "min_persons", "event_types", "free_pool"]


def _combo_form_ctx(request):
    """MEN-2: категории для привязки + подсказки поводов из словаря AF-1."""
    site = getattr(getattr(request, "tenant", None), "site_config", None) or {}
    anfrage = site.get("anfrage") if isinstance(site.get("anfrage"), dict) else {}
    raw_types = anfrage.get("event_types")
    suggestions = (
        [s for s in raw_types if isinstance(s, str)] if isinstance(raw_types, list) else []
    )
    return {
        "categories": Category.objects.order_by("sort_order", "slug"),
        "event_type_suggestions": suggestions,
    }


@login_required
def combo_create(request):
    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        price = _parse_price(request.POST.get("price"))
        if not name or price is None:
            messages.error(request, _("Name and price are required."))
        else:
            combo = Combo(
                name=name,
                description=clean_input((request.POST.get("description") or "").strip()),
                price=price,
                sort_order=_parse_int(request.POST.get("sort")) or 0,
                is_active=bool(request.POST.get("is_active")),
                # VAT-2: ставка набора (по ней считается позиция заказа).
                vat_rate=vat.parse_rate(request.POST.get("vat_rate"), Decimal("19.00")),
            )
            apply_i18n_overlay(combo, request.POST, getattr(request, "tenant", None))  # L3d
            _apply_combo_extras(combo, request)  # MEN-2
            combo.save()
            _handle_uploads(request, combo, folder="combos")  # MEN-2: галерея набора
            return redirect("catalog:combo-edit", pk=combo.pk)
    return render(
        request,
        "catalog/combo_form.html",
        {
            "combo": None,
            "nav": "combos",
            "extra_locales": extra_locales(getattr(request, "tenant", None)),
            **_combo_form_ctx(request),
        },
    )


@login_required
def combo_edit(request, pk):
    combo = get_object_or_404(Combo.objects.prefetch_related("groups__options"), pk=pk)
    if request.method == "POST":
        combo.name = (request.POST.get("name") or combo.name).strip()
        price = _parse_price(request.POST.get("price"))
        if price is not None:
            combo.price = price
        combo.description = clean_input((request.POST.get("description") or "").strip())
        combo.sort_order = _parse_int(request.POST.get("sort")) or 0
        combo.is_active = bool(request.POST.get("is_active"))
        # VAT-2: чужое значение оставляет прежнюю ставку (защита от подмены).
        combo.vat_rate = vat.parse_rate(request.POST.get("vat_rate"), combo.vat_rate)
        _uf = ["name", "price", "description", "sort_order", "is_active", "vat_rate", "updated_at"]
        _uf += _apply_combo_extras(combo, request)  # MEN-2
        _uf += apply_i18n_overlay(combo, request.POST, getattr(request, "tenant", None))  # L3d
        combo.save(update_fields=_uf)
        _handle_uploads(request, combo, folder="combos")  # MEN-2: галерея набора
        messages.success(request, _("Saved."))
        return redirect("catalog:combo-edit", pk=pk)
    products = Product.objects.filter(is_active=True).order_by("name")
    combo.i18n_inputs = i18n_inputs_for(combo, getattr(request, "tenant", None))  # L3d
    return render(
        request,
        "catalog/combo_form.html",
        {
            "combo": combo,
            "products": products,
            "nav": "combos",
            # FB-33 M6f1: строка «Seite im Shop» (у нового Kombi её нет — Y-21)
            "page_row": object_structure.page_row(request, "combo", combo),
            "extra_locales": extra_locales(getattr(request, "tenant", None)),
            **_combo_form_ctx(request),
        },
    )


@login_required
def combo_image_delete(request, pk, image_id):
    """MEN-2: удаляет одно фото набора (из списка и из storage) — как у категории."""
    combo = get_object_or_404(Combo, pk=pk)
    if request.method == "POST":
        # Список — от строки под блокировкой: соседняя вкладка могла его изменить (33e1).
        with transaction.atomic():
            combo = get_object_or_404(Combo.objects.select_for_update(), pk=pk)
            combo.images = gallery_remove(combo.images, image_id)
            combo.save(update_fields=["images", "updated_at"])
    return redirect("catalog:combo-edit", pk=pk)


@login_required
def combo_image_primary(request, pk, image_id):
    """MEN-2: делает фото набора главным (карточка/агрегатор)."""
    combo = get_object_or_404(Combo, pk=pk)
    if request.method == "POST":
        # Список — от строки под блокировкой: соседняя вкладка могла удалить фото (33e2).
        with transaction.atomic():
            combo = get_object_or_404(Combo.objects.select_for_update(), pk=pk)
            combo.images = gallery_primary(combo.images, image_id)
            combo.save(update_fields=["images", "updated_at"])
    return redirect("catalog:combo-edit", pk=pk)


@login_required
def combo_delete(request, pk):
    combo = get_object_or_404(Combo, pk=pk)
    if request.method == "POST":
        combo.delete()  # soft-delete
        return redirect("catalog:combo-list")
    return render(request, "catalog/combo_confirm_delete.html", {"combo": combo, "nav": "combos"})


@login_required
@require_POST
def combo_group_add(request, pk):
    combo = get_object_or_404(Combo, pk=pk)
    label = (request.POST.get("label") or "").strip()
    if not label:
        messages.error(request, _("Group name is required."))
    else:
        ComboGroup.objects.create(
            combo=combo,
            label=label,
            included=bool(request.POST.get("included")),  # MEN-2
            min_select=_parse_int(request.POST.get("min")) or 0,
            max_select=_parse_int(request.POST.get("max")) or 0,
            sort_order=_parse_int(request.POST.get("sort")) or 0,
        )
        messages.success(request, _("Group added."))
    return redirect("catalog:combo-edit", pk=pk)


@login_required
@require_POST
def combo_group_update(request, pk, gid):
    group = get_object_or_404(ComboGroup, pk=gid, combo_id=pk)
    group.label = (request.POST.get("label") or group.label).strip()
    group.included = bool(request.POST.get("included"))  # MEN-2
    group.min_select = _parse_int(request.POST.get("min")) or 0
    group.max_select = _parse_int(request.POST.get("max")) or 0
    group.sort_order = _parse_int(request.POST.get("sort")) or 0
    group.is_active = bool(request.POST.get("is_active"))
    # E9.10: переводы названия группы — в той же форме (presence-guard).
    i18n_changed = apply_i18n_overlay(
        group, request.POST, getattr(request, "tenant", None), fields=("label",)
    )
    group.save(
        update_fields=[
            "label",
            "included",
            "min_select",
            "max_select",
            "sort_order",
            "is_active",
            "updated_at",
            *i18n_changed,
        ]
    )
    messages.success(request, _("Group updated."))
    return redirect("catalog:combo-edit", pk=pk)


@login_required
@require_POST
def combo_group_delete(request, pk, gid):
    get_object_or_404(ComboGroup, pk=gid, combo_id=pk).delete()
    messages.success(request, _("Group removed."))
    return redirect("catalog:combo-edit", pk=pk)


@login_required
@require_POST
def combo_option_add(request, pk, gid):
    group = get_object_or_404(ComboGroup, pk=gid, combo_id=pk)
    product = Product.objects.filter(pk=request.POST.get("product"), is_active=True).first()
    if product is None:
        messages.error(request, _("Please choose a product."))
    else:
        ComboOption.objects.create(
            group=group,
            product=product,
            price_delta=_parse_price(request.POST.get("delta")) or Decimal("0"),
            sort_order=_parse_int(request.POST.get("sort")) or 0,
        )
        messages.success(request, _("Option added."))
    return redirect("catalog:combo-edit", pk=pk)


@login_required
@require_POST
def combo_option_update(request, pk, gid, oid):
    option = get_object_or_404(ComboOption, pk=oid, group_id=gid, group__combo_id=pk)
    option.price_delta = _parse_price(request.POST.get("delta")) or Decimal("0")
    option.sort_order = _parse_int(request.POST.get("sort")) or 0
    option.is_active = bool(request.POST.get("is_active"))
    option.save(update_fields=["price_delta", "sort_order", "is_active", "updated_at"])
    messages.success(request, _("Option updated."))
    return redirect("catalog:combo-edit", pk=pk)


@login_required
@require_POST
def combo_option_delete(request, pk, gid, oid):
    get_object_or_404(ComboOption, pk=oid, group_id=gid, group__combo_id=pk).delete()
    messages.success(request, _("Option removed."))
    return redirect("catalog:combo-edit", pk=pk)


_BULK_MAX = 200  # KA-12 WR-6: как лимит списка Sortiment


def _bulk_products(request):
    ids = [i for i in request.POST.getlist("ids")[:_BULK_MAX] if _is_uuid_str(i)]
    return list(Product.objects.filter(pk__in=ids))


def _parse_signed(raw):
    """«−10», «-2,50», «+5» → Decimal (со знаком); пусто/мусор → None."""
    from apps.core.money import parse_money

    raw = (raw or "").strip().replace("\u2212", "-").lstrip("+")
    try:  # UX-D D6.0b: общий разбор со знаком (знаков после запятой — сколько ввели)
        value = parse_money(raw)
    except ValueError:
        return None
    return value if value is not None and value.is_finite() else None


def _is_uuid_str(value) -> bool:
    import uuid

    try:
        uuid.UUID(str(value))
    except (TypeError, ValueError):
        return False
    return True


def _bulk_back(request):
    """M21.5: вернуть на ту же страницу списка (фильтры, страница, размер страницы)."""
    from django.urls import reverse

    from apps.core.owner_login import safe_next

    return redirect(safe_next(request, request.POST.get("next", ""), reverse("sellable-manage")))


@login_required
@require_POST
def products_bulk_delete(request):
    """M21.5: удалить выбранные товары — тем же soft-delete, что одиночное «Löschen»
    (история заказов цела; право — как у одиночного удаления, `sortiment.delete`)."""
    from django.db import transaction

    products = _bulk_products(request)
    if not products:
        messages.error(request, _("Bitte zuerst Produkte auswählen."))
        return _bulk_back(request)
    with transaction.atomic():
        for product in products:
            product.delete()
    messages.success(request, _("%(n)s Produkte gelöscht.") % {"n": len(products)})
    return _bulk_back(request)


@login_required
@require_POST
def products_bulk_visibility(request):
    """KA-12 WR-6 (E3.2): показать/скрыть выбранные товары одним действием — тем же
    сервисом, что одиночный тумблер (`toggle_visibility`: подтверждение свежести Г3)."""
    from django.db import transaction

    from apps.core.sellable_manage import toggle_visibility

    products = _bulk_products(request)
    visible = request.POST.get("action") == "show"
    if not products:
        messages.error(request, _("Bitte zuerst Produkte auswählen."))
        return _bulk_back(request)
    changed = 0
    with transaction.atomic():
        for product in products:
            if product.is_active != visible:
                toggle_visibility("product", product.pk, visible)
                changed += 1
    messages.success(request, _("%(n)s Produkte aktualisiert.") % {"n": changed})
    return _bulk_back(request)


@login_required
@require_POST
def products_bulk_price(request):
    """KA-12 WR-6 (E3.2): цена выбранных товаров — «= X €», «± X %», «± X €». Через
    `.save()` по одному: PriceLog фиксирует каждое изменение (§11 PAngV — минимум 30 дней)."""
    from apps.catalog import bulk_price

    mode = request.POST.get("mode", "")
    amount = _parse_signed(request.POST.get("amount"))
    products = _bulk_products(request)
    if not products or amount is None or mode not in bulk_price.MODES:
        messages.error(request, _("Bitte Produkte auswählen und einen Betrag angeben."))
        return _bulk_back(request)
    if mode == "pct" and not bulk_price.PCT_MIN <= amount <= bulk_price.PCT_MAX:
        messages.error(request, _("Prozent zwischen −90 und 500."))
        return _bulk_back(request)
    # ревью WR-6: «1e30» → InvalidOperation/overflow; одна проверка с помощником (A-4d)
    if not bulk_price.valid(mode, amount):
        messages.error(request, _("Bitte Produkte auswählen und einen Betrag angeben."))
        return _bulk_back(request)
    from django.db import transaction

    with transaction.atomic():
        changed = _apply_bulk_price(products, mode, amount)
    messages.success(request, _("%(n)s Preise geändert.") % {"n": changed})
    return _bulk_back(request)


def _apply_bulk_price(products, mode, amount) -> int:
    from apps.catalog import bulk_price

    changed = 0
    for product in products:
        base = Decimal(str(product.base_price))
        new = bulk_price.new_price(base, mode, amount)
        if new != base:
            product.base_price = new
            product.save(update_fields=["base_price", "updated_at"])
            changed += 1
    return changed


_EXPORT_COLUMNS = (
    "name_de",
    "name_en",
    "description_de",
    "description_en",
    "sku",
    "gtin",
    "base_price",
    "list_price",
    "cost_price",
    "vat_rate",
    "currency",
    "stock_quantity",
    "category_slug",
    "brand",
    "is_active",
    # SHP-1b: отправка (в конце — прежние колонки на своих местах)
    "shipping_weight_g",
    "length_cm",
    "width_cm",
    "height_cm",
    "bulky",
)


@login_required
def products_export_csv(request):
    """KA-12 WR-6 (E3.2): выгрузка товаров теми же колонками, что понимает импорт
    (CSV ходит туда-обратно). Разделитель «;» (Excel DE), BOM для умлаутов."""
    import csv

    from django.http import HttpResponse

    from apps.core import roles

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="produkte.csv"'
    response.write("\ufeff")
    writer = csv.writer(response, delimiter=";")
    writer.writerow(_EXPORT_COLUMNS)
    rows = 0
    for p in Product.objects.select_related("category").order_by("name__de", "pk"):
        name = p.name if isinstance(p.name, dict) else {}
        desc = p.description if isinstance(p.description, dict) else {}
        writer.writerow(
            [
                csv_safe(name.get("de", "")),
                csv_safe(name.get("en", "")),
                csv_safe(desc.get("de", "")),
                csv_safe(desc.get("en", "")),
                csv_safe(p.sku),
                csv_safe(p.gtin),
                p.base_price,
                "" if p.list_price is None else p.list_price,
                "" if p.cost_price is None else p.cost_price,
                p.vat_rate,
                csv_safe(p.currency),
                "" if p.stock_quantity is None else p.stock_quantity,
                csv_safe(p.category.slug) if p.category_id else "",
                csv_safe(p.brand),
                "1" if p.is_active else "0",
                *("" if v is None else v for v in (p.shipping_weight_g, p.length_cm, p.width_cm)),
                "" if p.height_cm is None else p.height_cm,
                "1" if p.bulky else "0",
            ]
        )
        rows += 1
    roles.audit_export(request, "products", rows)
    return response


@login_required
def products_merge(request):
    """Фидбэк 2026-08-04 «Zusammenführen»: объединить отдельные товары в ОДНУ
    карточку с вариантами. Шаг 1 (POST ids из списка товаров) — подтверждение
    с выбором главного; шаг 2 (POST ids+main) — merge.merge_products и редирект
    в форму главного товара (варианты уже на вкладке)."""
    if request.method != "POST":
        return redirect("sellable-manage")
    products = list(Product.objects.filter(pk__in=request.POST.getlist("ids")))
    if len(products) < 2:
        messages.error(request, _("Select at least two products to merge."))
        return redirect("sellable-manage")
    main_id = request.POST.get("main", "")
    if not main_id:
        return render(request, "catalog/merge_confirm.html", {"products": products})
    main = next((p for p in products if str(p.pk) == main_id), None)
    if main is None:
        messages.error(request, _("Select at least two products to merge."))
        return redirect("sellable-manage")
    from .merge import merge_products

    merged, refused = merge_products(
        main,
        [p for p in products if p.pk != main.pk],
        actor=getattr(request.user, "username", ""),
    )
    if merged:
        messages.success(request, _("%(n)s products merged as variants.") % {"n": merged})
    for name in refused:
        messages.error(
            request,
            _("“%(name)s” already has variants or extras — skipped.") % {"name": name},
        )
    return redirect("catalog:product-edit", pk=main.pk)


@login_required
def combo_feature(request, pk):
    """MEN-5: продвижение набора меню в агрегаторе (generic self-serve featured —
    зеркало unit_feature/event_feature, apps.aggregator.featuring)."""
    from apps.aggregator import featuring
    from apps.aggregator.models import AggregatorListing

    combo = get_object_or_404(Combo, pk=pk)
    return featuring.render_feature_page(
        request,
        obj_title=combo.name,
        kind=AggregatorListing.KIND_MENU,
        source_ref=str(combo.pk),
        listable=combo.is_active,
        not_listed_hint=_(
            "Nur aktive Menü-Sets erscheinen im Verzeichnis und können beworben "
            "werden. Aktivieren Sie das Set zuerst."
        ),
        back_url=reverse("catalog:combo-list"),
        checkout_url=reverse("catalog:combo-feature-checkout", args=[combo.pk]),
        nav="combos",
    )


@login_required
@require_POST
def combo_feature_checkout(request, pk):
    """MEN-5: разовый Stripe-Checkout за продвижение набора → редирект на оплату."""
    from apps.aggregator import featuring
    from apps.aggregator.models import AggregatorListing
    from apps.aggregator.tasks import sync_menu_listing

    combo = get_object_or_404(Combo, pk=pk)
    return featuring.start_feature_checkout(
        request,
        kind=AggregatorListing.KIND_MENU,
        source_ref=str(combo.pk),
        title=combo.name,
        listable=combo.is_active,
        not_listable_msg=_("Nur aktive Menü-Sets können beworben werden."),
        sync=sync_menu_listing,
        feature_page_url=reverse("catalog:combo-feature", args=[combo.pk]),
    )
