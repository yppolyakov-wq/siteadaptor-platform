"""Процессоры импорта товаров (catalog.Product) и их вариантов (ProductVariant)."""

from decimal import Decimal, InvalidOperation

from django.utils import timezone

from apps.catalog.models import Category, Product, ProductVariant
from apps.core.csv_safe import csv_unsafe

from .base import (
    MAX_COUNT,
    BaseProcessor,
    cell_text,
    count_errors,
    i18n_lags,
    merged_i18n,
    parse_count,
    sent_fields,
)

_COUNTS = {"stock_quantity": MAX_COUNT}  # у товара и у варианта
_TRUE = {"1", "true", "yes", "y", "ja", "wahr", "on"}
_FALSE = {"0", "false", "no", "n", "nein", "falsch", "off"}


def _parse_bool(value, default=True):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


def _parse_decimal(value):
    """Вернуть Decimal или None если распарсить нельзя."""
    if value is None or value == "":
        return None
    text = str(value).strip().replace(" ", "")
    # допускаем запятую как десятичный разделитель (de-формат)
    if "," in text and "." not in text:
        text = text.replace(",", ".")
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return None


_VAT_RATES = (Decimal("0.00"), Decimal("7.00"), Decimal("19.00"))


def _parse_vat(value):
    """«7», «7,00», «7 %» → Decimal("7.00"); не 0/7/19 или мусор → None."""
    if value in (None, ""):
        return None
    rate = _parse_decimal(str(value).replace("%", ""))
    if rate is None:
        return None
    rate = rate.quantize(Decimal("0.01"))
    return rate if rate in _VAT_RATES else None


def _uncsv(value):
    """Ревью WR-6: снять защитный апостроф выгрузки (`'=…`, `'-5 °C`, `'|A1`), иначе CSV не
    ходит туда-обратно — апостроф оседал бы в названии/артикуле навсегда. Префиксы — те же,
    что экранирует выгрузка (`core.csv_safe`, одна точка истины)."""
    return csv_unsafe(value)


class ProductProcessor(BaseProcessor):
    model = Product

    def validate(self, data: dict) -> list[str]:
        errors: list[str] = []

        if not cell_text(data.get("name_de")):
            errors.append("name_de is required")

        raw_price = data.get("base_price")
        if raw_price is None or str(raw_price).strip() == "":
            errors.append("base_price is required")
        else:
            price = _parse_decimal(raw_price)
            if price is None:
                errors.append("base_price is not a valid number")
            elif price < 0:
                errors.append("base_price must be >= 0")

        # KA-12 WR-6: ставка НДС — только законные 0 / 7 / 19 %.
        raw_vat = data.get("vat_rate")
        if raw_vat not in (None, "") and _parse_vat(raw_vat) is None:
            errors.append("vat_rate must be 0, 7 or 19")

        return errors + count_errors(data, _COUNTS)

    def _existing(self, data, match_field):
        """Товар, который обновит строка, — по полю синхронизации (по умолчанию sku)."""
        name = cell_text(_uncsv(data.get("name_de")))
        if match_field == "name_de" and name:
            return Product.objects.filter(name__de=name).first()
        sku = cell_text(_uncsv(data.get("sku")))
        return Product.objects.filter(sku=sku).first() if sku else None

    def rows_to_lock(self, data, *, update_existing, match_field):
        return [], [(self._existing(data, match_field), None)] if update_existing else []

    def create_or_update(self, data: dict, *, update_existing: bool, match_field: str = "sku"):
        data = {key: _uncsv(value) for key, value in data.items()}
        name = {}
        if data.get("name_de"):
            name["de"] = str(data["name_de"]).strip()
        if data.get("name_en"):
            name["en"] = str(data["name_en"]).strip()

        description = {}
        if data.get("description_de"):
            description["de"] = str(data["description_de"]).strip()
        if data.get("description_en"):
            description["en"] = str(data["description_en"]).strip()

        sku = (str(data["sku"]).strip() if data.get("sku") else "") or ""
        base_price = _parse_decimal(data.get("base_price")) or Decimal("0")
        currency = (str(data["currency"]).strip() if data.get("currency") else "") or "EUR"

        is_active = _parse_bool(data.get("is_active"), default=True)

        category = None
        slug = (str(data["category_slug"]).strip() if data.get("category_slug") else "") or ""
        if slug:
            # связываем с существующей категорией; не создаём новую
            category = Category.objects.filter(slug=slug).first()

        fields = {
            "name": name,
            "description": description,
            "base_price": base_price,
            "currency": currency,
            "stock_quantity": parse_count(data.get("stock_quantity")),
            "is_active": is_active,
            "category": category,
        }
        # KA-12 WR-6 (E3.2): новые колонки — только если в файле есть значение (пустая
        # колонка не стирает EAN/UVP/EK/марку при повторном импорте).
        if str(data.get("gtin") or "").strip():
            fields["gtin"] = str(data["gtin"]).strip()[:14]
        if str(data.get("brand") or "").strip():
            fields["brand"] = str(data["brand"]).strip()[:120]
        for key in ("list_price", "cost_price"):
            value = _parse_decimal(data.get(key))
            if value is not None and value >= 0:
                fields[key] = value
        vat = _parse_vat(data.get("vat_rate"))
        if vat is not None:
            fields["vat_rate"] = vat
        # SHP-1b: вес/размеры — только при значении в файле (пустая колонка не стирает)
        for key, cap in (
            ("shipping_weight_g", 1_000_000),
            ("length_cm", 10_000),
            ("width_cm", 10_000),
            ("height_cm", 10_000),
        ):
            number = _parse_measure(data.get(key))
            if number is not None and 0 < number <= cap:
                fields[key] = number
        if str(data.get("bulky") or "").strip():
            fields["bulky"] = _parse_bool(data.get("bulky"), default=False)

        if update_existing:
            existing = self._existing(data, match_field)
            if existing is not None:
                # 33h3: gtin, brand, … попадают в fields только при значении в файле
                fields = sent_fields(fields, data, {"category": "category_slug"})
                names, texts = existing.name, existing.description
                fields["name"] = merged_i18n(existing.name, data, "name")
                fields["description"] = merged_i18n(existing.description, data, "description")
                for key, value in fields.items():
                    setattr(existing, key, value)
                existing.sku = sku or existing.sku
                existing.confirmed_at = timezone.now()  # Г3: CSV-импорт подтверждает
                # 33h2: чужие столбцы из раннего чтения (фото, вопросы, …) импорт не пишет
                own = [*fields, "sku", "confirmed_at", "updated_at"]
                if not existing.slug:
                    own.append("slug")
                existing.save(update_fields=own)
                existing.import_i18n_lagged = i18n_lags(
                    names, fields["name"], data, "name"
                ) or i18n_lags(texts, fields["description"], data, "description")
                return existing

        return Product.objects.create(sku=sku, **fields)


def _parse_measure(value):
    """Вес и размеры (SHP-1b): непонятное пропускаем, поле прежнее — без отказа строки."""
    try:
        return parse_count(value)
    except ValueError:
        return None


def _find_parent_product(data: dict):
    """Найти родительский товар по product_sku или product_name_de (sku в приоритете)."""
    psku = (str(data["product_sku"]).strip() if data.get("product_sku") else "") or ""
    if psku:
        product = Product.objects.filter(sku=psku).first()
        if product is not None:
            return product
    pname = (str(data["product_name_de"]).strip() if data.get("product_name_de") else "") or ""
    if pname:
        return Product.objects.filter(name__de=pname).first()
    return None


class ProductVariantProcessor(BaseProcessor):
    """Массовый импорт вариантов товара (R1, A1): чай 100/250 г, размеры одежды.

    Родитель ищется по product_sku или product_name_de; вариант уникален в
    пределах товара по label (variant_product_label_uniq). Матч при повторном
    импорте (M4-A): сначала по осям (product, size, color), затем фолбэк по
    label — иначе тот же товар задвоился бы, когда файл содержит оси, а
    существующий вариант заведён ещё без них. Label можно не передавать: при
    заданных осях он собирается моделью («S · Blau»). Пустая цена варианта →
    берётся Product.base_price (R1).
    """

    model = ProductVariant

    def validate(self, data: dict) -> list[str]:
        errors: list[str] = []
        if not (cell_text(data.get("product_sku")) or cell_text(data.get("product_name_de"))):
            errors.append("product_sku or product_name_de is required")
        elif _find_parent_product(data) is None:
            errors.append("parent product not found")
        if not any(cell_text(data.get(key)) for key in ("label", "size", "color")):
            errors.append("label or size/color is required")
        raw_price = data.get("price")
        if raw_price not in (None, "") and _parse_decimal(raw_price) is None:
            errors.append("price is not a valid number")
        return errors + count_errors(data, _COUNTS)

    def _existing(self, product, label, size, color):
        variant = None
        if size or color:
            variant = ProductVariant.objects.filter(product=product, size=size, color=color).first()
        if variant is None:
            # Фолбэк по label (в т.ч. по собранному из осей) — вариант мог быть
            # заведён до появления осей; upsert вместо дубля.
            probe_label = label or ProductVariant(size=size, color=color).axis_label()
            if probe_label:
                variant = ProductVariant.objects.filter(product=product, label=probe_label).first()
        return variant

    def rows_to_lock(self, data, *, update_existing, match_field):
        product = _find_parent_product(data)
        if product is None:
            return [], []
        axes = [cell_text(data.get(key)) for key in ("label", "size", "color")]
        return [], [(product, self._existing(product, *axes))]

    def create_or_update(self, data: dict, *, update_existing: bool, match_field: str = "label"):
        product = _find_parent_product(data)
        if product is None:  # validate уже отсеял; страховка на гонку
            raise ValueError("parent product not found")
        label = (str(data["label"]).strip() if data.get("label") else "") or ""
        size = (str(data["size"]).strip() if data.get("size") else "") or ""
        color = (str(data["color"]).strip() if data.get("color") else "") or ""

        fields = {
            "sku": (str(data["sku"]).strip() if data.get("sku") else "") or "",
            "gtin": (str(data["gtin"]).strip() if data.get("gtin") else "") or "",
            "price": _parse_decimal(data.get("price")),  # None → наследует base_price
            "content_amount": _parse_decimal(data.get("content_amount")),
            "stock_quantity": parse_count(data.get("stock_quantity")),
            "is_active": _parse_bool(data.get("is_active"), default=True),
        }

        variant = self._existing(product, label, size, color)
        if variant is None:
            variant = ProductVariant(product=product)
        else:  # 33h3: нет колонки — поле варианта прежнее
            fields = sent_fields(fields, data)
        if size or color:  # 33-DR: у найденного по названию ось без колонки прежняя
            for axis, value in sent_fields({"size": size, "color": color}, data).items():
                setattr(variant, axis, value)
        if label:
            variant.label = label
        for key, value in fields.items():
            setattr(variant, key, value)
        weight = _parse_measure(data.get("shipping_weight_g"))  # SHP-1b: пусто — не трогаем
        if weight is not None and 0 < weight <= 1_000_000:
            variant.shipping_weight_g = weight
        if variant._state.adding:
            variant.save()
        else:  # 33h2: чужие столбцы (фото, закупка, …) импорт не пишет
            own = [*fields, "size", "color", "label", "shipping_weight_g", "updated_at"]
            variant.save(update_fields=own)
        return variant
