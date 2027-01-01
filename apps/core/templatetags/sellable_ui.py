"""UB1-2: единая карточка продаваемой сущности (услуга/номер) — листинги + home-секции.

Идентичность/медиа/ссылка/CTA-подпись — из контракта `SellableEntity` (адаптеры
делегируют i18n/цену/фото модели); мета-строки и сырые цены для инлайн-прайс-эдита —
per-kind из `obj` в партиале. Контракт сознательно НЕ раздуваем (решение владельца
2026-07-02): бейджи/мета — параметры вызова; `badges` в контракте появится вместе с
product (UB1-3).
"""

from django import template
from django.utils.translation import get_language

from apps.core import card_forms
from apps.core.sellable import sellable_for

register = template.Library()

# kind → data-edit-model инлайн-редактора канвы (site_inline_edit).
_EDIT_MODELS = {"service": "service", "stay": "stay"}


@register.inclusion_tag("storefront/_sellable_card.html", takes_context=True)
def sellable_card(
    context,
    kind,
    obj,
    variant="vertical",
    href="",
    query="",
    edit=True,
    cta="",
    badge="",
    price_total=None,
    show_area=False,
    show_min_nights=False,
    show_description=True,
    h2=False,
):
    """Карточка sellable-сущности для гридов листингов и home-секций.

    `href` — override ссылки (home-услуги ведут на слот-пикер, поиск по датам — на
    юнит с датами); `query` — доклейка к detail_url (embed); `edit=False` — без
    инлайн-едит-хуков (search-результаты); `cta` — "purchase" (пилюля
    purchase_label) | "select" (пилюля Select у date-search) | "" (без);
    `badge` — текст бейджа (Festpreis); `price_total` — цена за диапазон дат
    (date-search stays, вместо from-€/night); `show_area` — м² в мета-строке
    (home-номера); `show_min_nights` — заметка «min. N nights» (браузинг номеров);
    `show_description=False` — карточка без описания (search-результаты);
    `h2` — заголовок h2 (листинги) вместо h3 (home-секции)."""
    card = sellable_for(kind, obj, get_language())
    return {
        "card": card,
        "obj": obj,
        # ST-7c → LAY-4: ФОРМА карточки через ОБЩИЙ резолвер `card_forms.card_form`
        # (своё у объекта → у его категории → дефолт сайта). Раньше здесь брался
        # только сайтовый дефолт, поэтому на листингах услуг/номеров/событий и в
        # лукбуке выбор «только для этого товара / этой категории» не действовал
        # вовсе — пилюля охвата в Studio обманывала. Сайтовый дефолт по-прежнему
        # приходит processor-переменной: inclusion-шаблон её сам не видит.
        "card_style": card_forms.card_form(
            obj, context.get("storefront_card_style", ""), "product"
        ),
        # HF-2: пиктограммы удобств на карточке номера (пересечение выбора
        # владельца с удобствами номера; у прочих kind — пусто).
        "amenities": (
            obj.card_amenity_badges(only=context.get("storefront_card_amenities", ()))
            if kind == "stay"
            else []
        ),
        "variant": variant,
        "href": (href or card.detail_url) + query,
        "edit": edit,
        "edit_model": _EDIT_MODELS.get(kind, ""),
        "cta": cta,
        "badge": badge,
        "price_total": price_total,
        "show_area": show_area,
        "show_min_nights": show_min_nights,
        "show_description": show_description,
        "h2": h2,
    }


@register.inclusion_tag("storefront/_variant_picker.html", takes_context=True)
def variant_picker(context, product):
    """O-2: свотчи выбора варианта в выбранном владельцем виде.

    Вид: `product.variant_style` → дефолт магазина (`site_defaults.variant_style`)
    → "" (обычный список; тогда партиал ничего не рисует, и форма остаётся
    байт-в-байт прежней). Оси считаем ЗДЕСЬ, чтобы шаблон не тянул логику:
    уникальные цвета/размеры в порядке вариантов, цвет → HEX по словарю.
    """
    from apps.catalog import option_styles

    style = option_styles.variant_style(product, context.get("storefront_variant_style", ""))
    # FB-24d: свои оси товара (Material, Geschmack, …) — ряды выбора поверх того же
    # селекта; с ними вид всегда «оси». Без своих осей — ровно прежнее поведение.
    custom_rows = _custom_axis_rows(product)
    if custom_rows:
        style = "axes"
    variants = list(product.active_variants) if style else []
    for v in variants:
        v.color_hex = option_styles.color_hex(v.color)
    colors, sizes = [], []
    for v in variants:
        if v.color and all(c["name"] != v.color for c in colors):
            # I18N-10: `name` — КЛЮЧ сопоставления осей (его читает скрипт и
            # data-color опций), `label` — подпись для покупателя на его языке.
            colors.append(
                {
                    "name": v.color,
                    "label": v.color_localized,
                    "hex": option_styles.color_hex(v.color),
                    "image": v.image_url,
                }
            )
        if v.size and all(s["name"] != v.size for s in sizes):
            sizes.append({"name": v.size, "label": v.size_localized})
    # Вид «две оси» без обеих осей выродился бы в один ряд — честно падаем в кнопки.
    if not custom_rows and style == "axes" and not (colors and sizes):
        style = "buttons"
    return {
        "product": product,
        "variant_style": style,
        "variants": variants,
        "variant_colors": colors,
        "variant_sizes": sizes,
        "custom_axes": custom_rows,
        "storefront_look": context.get("storefront_look", ""),
    }


def _custom_axis_rows(product) -> list[dict]:
    """FB-24d: ряды своих осей товара + `pick_axes` на вариантах (атрибуты опций селекта).

    Варианты кладутся в кэш `_pf_active_variants` (та же конвенция, что у предзагрузки
    карточек), поэтому цикл опций селекта видит ТЕ ЖЕ объекты с осями."""
    from django.db.models import prefetch_related_objects

    from apps.catalog import option_types, options
    from apps.catalog.models import OptionType

    codes = [c for c in options.product_axes(product) if c not in option_types.FIELD_BACKED]
    if not codes:
        return []
    variants = list(product.active_variants)
    prefetch_related_objects(variants, "option_links__option_type", "option_links__value")
    product.__dict__["_pf_active_variants"] = variants
    types = {t.code: t for t in OptionType.objects.filter(code__in=codes)}
    rows = []
    for code in codes:
        t = types.get(code)
        if t is None:
            continue
        seen: dict[str, dict] = {}
        for v in variants:
            link = next((lk for lk in v.option_links.all() if lk.option_type_id == t.pk), None)
            pairs = getattr(v, "pick_axes", [])
            if link is not None:
                pairs.append((code, link.value.value))
                seen.setdefault(
                    link.value.value,
                    {
                        "name": link.value.value,
                        "label": link.value.value_localized,
                        "hex": link.value.hex,
                        "order": link.value.sort_order,
                    },
                )
            v.pick_axes = pairs
        if seen:
            values = sorted(seen.values(), key=lambda x: x["order"])
            rows.append(
                {
                    "code": code,
                    "label": option_types.type_label(t),
                    "dots": t.display == "color",
                    "values": values,
                }
            )
    return rows
