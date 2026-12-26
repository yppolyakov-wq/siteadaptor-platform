"""Процессоры импорта товаров (catalog.Product) и их вариантов (ProductVariant)."""

from decimal import Decimal

from django.utils import timezone

from apps.catalog.models import Category, Product, ProductVariant
from apps.core.csv_safe import csv_unsafe
from apps.core.money import parse_cell_amount, parse_money

from .base import (
    MAX_COUNT,
    BaseProcessor,
    amount_errors,
    cell_errors,
    cell_text,
    count_errors,
    flag_errors,
    i18n_lags,
    length_errors,
    merged_i18n,
    parse_count,
    parse_flag,
    sent_fields,
)

_COUNTS = {"stock_quantity": MAX_COUNT}  # у товара и у варианта
# «Inhalt» — столбец с тремя знаками после запятой
_CONTENT = {"places": 3, "max_value": Decimal("9999999.999")}
_LENGTHS = {"sku": 100, "gtin": 14, "brand": 120}
_VARIANT_LENGTHS = {"label": 100, "size": 40, "color": 40, "sku": 100, "gtin": 14}


def _parse_currency(value) -> str:
    """34g: код валюты. Пусто → EUR; не код («Taler») — ValueError, раньше падала вся пачка."""
    text = cell_text(value).upper()
    if text in ("", "€", "EURO"):
        return "EUR"
    if len(text) != 3 or not (text.isascii() and text.isalpha()):
        raise ValueError("not a currency")
    return text


_VAT_RATES = (Decimal("0.00"), Decimal("7.00"), Decimal("19.00"))


def _parse_vat(value):
    """«7», «7,00», «7 %» → Decimal("7.00"); не 0/7/19 или мусор → None."""
    if value in (None, ""):
        return None
    try:  # «19.000» здесь понятно: ставок только три
        rate = parse_money(str(value).replace("%", ""))
    except ValueError:
        return None
    return next((known for known in _VAT_RATES if known == rate), None)


def _uncsv(value):
    """Ревью WR-6: снять защитный апостроф выгрузки (`'=…`, `'-5 °C`, `'|A1`), иначе CSV не
    ходит туда-обратно — апостроф оседал бы в названии/артикуле навсегда. Префиксы — те же,
    что экранирует выгрузка (`core.csv_safe`, одна точка истины)."""
    return csv_unsafe(value)


class ProductProcessor(BaseProcessor):
    model = Product

    def validate(self, data: dict) -> list[str]:
        data = {key: _uncsv(value) for key, value in data.items()}  # как при записи
        errors: list[str] = []

        if not cell_text(data.get("name_de")):
            errors.append("name_de is required")

        raw_price = data.get("base_price")
        if raw_price is None or str(raw_price).strip() == "":
            errors.append("base_price is required")
        errors += amount_errors(data, "base_price", "list_price", "cost_price")

        # KA-12 WR-6: ставка НДС — только законные 0 / 7 / 19 %.
        raw_vat = data.get("vat_rate")
        if raw_vat not in (None, "") and _parse_vat(raw_vat) is None:
            errors.append("vat_rate must be 0, 7 or 19")

        errors += count_errors(data, _COUNTS) + flag_errors(data, "is_active", "bulky")
        errors += length_errors(data, _LENGTHS)
        errors += cell_errors(data, ("currency",), _parse_currency, "is not valid")
        # Адрес удалённой категории пишет наша же выгрузка — он, как раньше, «без категории».
        slug = cell_text(data.get("category_slug"))
        if slug and not Category.all_objects.filter(slug=slug).exists():
            errors.append("category_slug not found")
        return errors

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

        sku = cell_text(data.get("sku"))
        base_price = parse_cell_amount(data.get("base_price")) or Decimal("0")
        currency = _parse_currency(data.get("currency"))

        is_active = parse_flag(data.get("is_active"), default=True)

        category = None
        slug = cell_text(data.get("category_slug"))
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
        for key in ("gtin", "brand"):
            if cell_text(data.get(key)):
                fields[key] = cell_text(data[key])
        for key in ("list_price", "cost_price"):
            value = parse_cell_amount(data.get(key))
            if value is not None:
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
        if data.get("bulky") not in (None, ""):  # `False` и 0 из Excel — это «нет», а не пусто
            fields["bulky"] = parse_flag(data.get("bulky"), default=False)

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
    psku = cell_text(data.get("product_sku"))
    if psku:
        product = Product.objects.filter(sku=psku).first()
        if product is not None:
            return product
    pname = cell_text(data.get("product_name_de"))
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
        else:
            errors += self._label_errors(data)
        errors += amount_errors(data, "price")
        errors += amount_errors(data, "content_amount", **_CONTENT)
        errors += count_errors(data, _COUNTS) + flag_errors(data, "is_active")
        return errors + length_errors(data, _VARIANT_LENGTHS)

    def _label_errors(self, data) -> list[str]:
        """34g: строка нашла вариант по размеру и цвету, а название занято соседним — база
        отказала бы (`variant_product_label_uniq`), и вся пачка осталась бы незаписанной."""
        product = _find_parent_product(data)
        axes = [cell_text(data.get(key)) for key in ("label", "size", "color")]
        if product is None or not axes[0]:
            return []
        own = self._existing(product, *axes)
        others = ProductVariant.objects.filter(product=product, label=axes[0])
        if own is not None and others.exclude(pk=own.pk).exists():
            return ["label is already used by another variant"]
        return []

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
        label, size, color = (cell_text(data.get(key)) for key in ("label", "size", "color"))

        fields = {
            "sku": cell_text(data.get("sku")),
            "gtin": cell_text(data.get("gtin")),
            "price": parse_cell_amount(data.get("price")),  # None → наследует base_price
            "content_amount": parse_cell_amount(data.get("content_amount"), **_CONTENT),
            "stock_quantity": parse_count(data.get("stock_quantity")),
            "is_active": parse_flag(data.get("is_active"), default=True),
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
