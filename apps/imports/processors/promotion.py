"""Процессор импорта акций (promotions.Promotion)."""

from apps.catalog.models import Product
from apps.core.money import parse_cell_amount
from apps.promotions.models import MAX_DISCOUNT_PERCENT, Promotion

from .base import (
    MAX_COUNT,
    MAX_SMALL_COUNT,
    BaseProcessor,
    amount_errors,
    cell_text,
    count_errors,
    flag_errors,
    i18n_lags,
    merged_i18n,
    moment_errors,
    parse_count,
    parse_flag,
    parse_moment,
    sent_fields,
)

_COUNTS = {
    "discount_percent": MAX_SMALL_COUNT,
    "available_quantity": MAX_COUNT,
    "max_per_customer": MAX_SMALL_COUNT,
    # 34-CR: срок резерва прибавляют к дате — огромное число роняло страницу акции
    "reservation_ttl_hours": MAX_SMALL_COUNT,
}


_PROMO_TYPES = {
    "": Promotion.RESERVATION,
    "reservation": Promotion.RESERVATION,
    "discount": Promotion.DISCOUNT,
    "reservierung": Promotion.RESERVATION,  # так вид назван в немецком кабинете
    "rabatt": Promotion.DISCOUNT,
}


class PromotionProcessor(BaseProcessor):
    model = Promotion

    def validate(self, data: dict) -> list[str]:
        errors: list[str] = []

        if not cell_text(data.get("title_de")):
            errors.append("title_de is required")

        counts = count_errors(data, _COUNTS)
        errors += counts
        if not counts and (parse_count(data.get("discount_percent")) or 0) > MAX_DISCOUNT_PERCENT:
            errors.append(f"discount_percent must be between 0 and {MAX_DISCOUNT_PERCENT}")
        errors += amount_errors(data, "price_override", "compare_at_price")
        errors += moment_errors(data, "starts_at", "ends_at") + flag_errors(data, "auto_confirm")
        if cell_text(data.get("promo_type")).lower() not in _PROMO_TYPES:
            errors.append("promo_type must be reservation or discount")
        # 34g: опечатка в артикуле отвязывала товар от акции
        sku = cell_text(data.get("product_sku"))
        if sku and not Product.objects.filter(sku=sku).exists():
            errors.append("product_sku not found")
        return errors

    def _existing(self, data, match_field):
        title = cell_text(data.get("title_de"))
        if match_field != "title_de" or not title:
            return None
        return Promotion.objects.filter(title__de=title).first()

    def rows_to_lock(self, data, *, update_existing, match_field):
        existing = self._existing(data, match_field) if update_existing else None
        return [existing.pk] if existing is not None else [], []

    def create_or_update(self, data: dict, *, update_existing: bool, match_field: str = "title_de"):
        title = {}
        if data.get("title_de"):
            title["de"] = str(data["title_de"]).strip()
        if data.get("title_en"):
            title["en"] = str(data["title_en"]).strip()

        description = {}
        if data.get("description_de"):
            description["de"] = str(data["description_de"]).strip()
        if data.get("description_en"):
            description["en"] = str(data["description_en"]).strip()

        product = None
        psku = cell_text(data.get("product_sku"))
        if psku:
            product = Product.objects.filter(sku=psku).first()

        promo_type = _PROMO_TYPES[cell_text(data.get("promo_type")).lower()]

        fields = {
            "title": title,
            "description": description,
            "product": product,
            "promo_type": promo_type,
            "discount_percent": parse_count(data.get("discount_percent")),
            "price_override": parse_cell_amount(data.get("price_override")),
            "compare_at_price": parse_cell_amount(data.get("compare_at_price")),
            "available_quantity": parse_count(data.get("available_quantity")),
            "max_per_customer": parse_count(data.get("max_per_customer")) or 1,
            "reservation_ttl_hours": parse_count(data.get("reservation_ttl_hours")) or 24,
            "auto_confirm": parse_flag(data.get("auto_confirm"), default=False),
            "starts_at": parse_moment(data.get("starts_at")),
            "ends_at": parse_moment(data.get("ends_at"), end_of_day=True),
        }

        if update_existing:
            existing = self._existing(data, match_field)
            if existing is not None:
                # 33h3: нет колонки — поле акции прежнее (остаток, сроки, цены, …)
                fields = sent_fields(fields, data, {"product": "product_sku"})
                titles, texts = existing.title, existing.description
                fields["title"] = merged_i18n(existing.title, data, "title")
                fields["description"] = merged_i18n(existing.description, data, "description")
                for key, value in fields.items():
                    setattr(existing, key, value)
                # 33h: статус и просмотры из раннего чтения импорт не пишет
                existing.save(update_fields=[*fields, "updated_at"])
                existing.import_i18n_lagged = i18n_lags(
                    titles, fields["title"], data, "title"
                ) or i18n_lags(texts, fields["description"], data, "description")
                return existing

        # новые акции — в статусе draft, владелец активирует вручную
        return Promotion.objects.create(status="draft", **fields)
