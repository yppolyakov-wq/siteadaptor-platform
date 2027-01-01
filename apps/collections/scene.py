"""FB-34 D5: образ подборки — фото с точками на товарах («Die Leseecke»).

Точки лежат в записи самого фото: `Collection.images[n]["points"] = {pk товара: [x, y]}` —
проценты от ширины и высоты фото. Удалили или заменили фото — точек нет (они были про него).
Единственный писатель — `save_points`; показ — `build` (блок «Liste», вывод «Foto mit Punkten»,
и страница Lookbook)."""

from __future__ import annotations

from decimal import Decimal

from django.db import transaction

from apps.core.money import parse_amount

from .models import Collection

#: Столько товаров у одного фото: больше точек не разобрать, список не помещается рядом.
MAX_POINTS = 8


def photo_of(collection) -> dict | None:
    """Фото образа — главное, иначе первое с адресом."""
    rows = [i for i in (collection.images or []) if isinstance(i, dict) and i.get("url")]
    return next((i for i in rows if i.get("is_primary")), rows[0] if rows else None)


def points_of(photo: dict) -> dict:
    points = photo.get("points")
    return points if isinstance(points, dict) else {}


def available(slug: str) -> bool:
    """Есть ли у подборки фото — предлагать ли «Foto mit Punkten» в окне блока."""
    col = Collection.objects.filter(slug=slug, is_active=True).first() if slug else None
    return bool(col and photo_of(col))


def _alt(raw) -> str:
    """Описание фото на языке посетителя: `images.py` хранит словарь по языкам."""
    from django.conf import settings
    from django.utils.translation import get_language

    if isinstance(raw, dict):
        raw = raw.get(get_language()) or raw.get(settings.LANGUAGE_CODE)
    return raw.strip() if isinstance(raw, str) else ""


def _direct(product) -> bool:
    """Можно ли положить в корзину одной кнопкой: без выбора варианта и обязательных добавок."""
    return (
        product.in_stock
        and product.primary_action != "request"
        and not product.has_variants
        and not product.has_modifiers
        and not product.inscription_max
    )


def _fixed_price(product) -> bool:
    """Одна цена при любом выборе: иначе сумма образа обещала бы то, чего нет."""
    return bool(
        product.in_stock
        and product.primary_action != "request"
        and not product.price_on_request
        and not (
            product.has_variants
            and (
                product.price_varies
                # акция есть, но на размер со своей ценой не действует — цена зависит от выбора
                or (
                    getattr(product, "promo", None)
                    and getattr(product, "promo_price", None) is None
                )
            )
        )
        and not product.has_modifiers
    )


def of_product(product) -> dict | None:
    """Образ, в котором есть этот товар: первая активная подборка с фото И точками на нём, или None.

    Точки отличают образ от обычной подборки («Sale», «Geschenke» с обложкой — не «So tragen wir es»)."""
    from apps.promotions.price_layer import attach_promos

    for col in product.collections.filter(is_active=True).order_by("sort_order", "name")[:10]:
        photo = photo_of(col)
        if not photo or not points_of(photo):
            continue
        goods = col.products.filter(is_active=True).select_related("category")
        rest = list(goods.exclude(pk=product.pk)[: MAX_POINTS * 2])
        if not rest:
            continue
        # сам товар — первым и при любой длине подборки: страница про него
        rows = [*goods.filter(pk=product.pk), *rest]
        attach_promos(rows)
        return build(col.slug, rows, first=product.pk)
    return None


def build(slug: str, products, *, first=None) -> dict | None:
    """Данные образа; None — подборки или фото нет (блок остаётся обычным списком).

    `products` — уже с ценами акций (`attach_promos`); точка есть не у каждого товара, но в
    списке рядом с фото стоят все. `first` — pk товара, который обязан стоять первым."""
    col = Collection.objects.filter(slug=slug, is_active=True).first() if slug else None
    photo = photo_of(col) if col else None
    products = list(products)
    if photo is None or not products:
        return None
    points = points_of(photo)
    # товар с точкой обязан стоять в списке, даже если порядок или предел блока его не взяли
    seen = {str(p.pk) for p in products}
    missing = [pk for pk in points if pk not in seen]
    if missing:
        from apps.promotions.price_layer import attach_promos

        extra = list(col.products.filter(is_active=True, pk__in=missing))
        attach_promos(extra)
        products += extra
    products = sorted(products, key=lambda p: (p.pk != first, str(p.pk) not in points))
    products = products[:MAX_POINTS]
    rows = []
    for p in products:
        spot = points.get(str(p.pk))
        # строкой: число в CSS не должно получить запятую текущего языка
        x, y = (f"{v:g}" for v in spot) if spot else ("", "")
        promo = getattr(p, "promo_price", None)
        price = p.price_from if p.has_variants else p.base_price
        rows.append({"p": p, "x": x, "y": y, "price": price if promo is None else promo})
    direct = len(rows) > 1 and all(_direct(r["p"]) for r in rows)
    # цена «всего образа» — только когда показан весь образ и она одна при любом выборе
    fixed = (
        len(rows) > 1
        and all(_fixed_price(r["p"]) for r in rows)
        and len({r["p"].currency for r in rows}) == 1
        and col.products.filter(is_active=True).count() == len(rows)
    )
    return {
        "photo": photo["url"],
        "alt": _alt(photo.get("alt")),
        "title": col.name_localized(),
        "text": col.description_localized(),
        "rows": rows,
        "total": sum((r["price"] for r in rows), Decimal("0")) if direct else None,
        "slug": col.slug,
        # сумма образа: «zum Look» показывает её и там, где размеры ещё надо выбрать
        "look_total": sum((r["price"] for r in rows), Decimal("0")) if fixed else None,
        "together": [r["p"].pk for r in rows] if direct else [],
        "currency": rows[0]["p"].currency,
    }


def _percent(raw: str) -> float | int | None:
    try:
        value = parse_amount(raw.replace("%", "").strip(), max_value=100)
    except ValueError:
        return None
    if value is None:
        return None
    value = round(float(value), 1)
    return int(value) if value == int(value) else value


def parse_points(post, members) -> tuple[dict, set]:
    """({pk: [x, y] | None}, {pk с неверным вводом}) из полей `x_<pk>`/`y_<pk>`. Обе пустые —
    None (точку убрать); чего в форме не было, того нет и в ответе; чужие товары не читаются."""
    out, bad = {}, set()
    for pk in map(str, members):
        if f"x_{pk}" not in post:
            continue
        raw = [(post.get(f"{axis}_{pk}") or "").strip() for axis in ("x", "y")]
        if not any(raw):
            out[pk] = None
            continue
        spot = [_percent(v) for v in raw]
        if None in spot:
            bad.add(pk)
        else:
            out[pk] = spot
    return out, bad


@transaction.atomic
def save_points(collection, image_id: str, points: dict) -> bool:
    """Записать точки фото под блокировкой строки (фото правит и другая вкладка). Точки товаров,
    которых в форме не было (временно выключен), остаются; ушедших из подборки — убираются."""
    col = Collection.objects.select_for_update().get(pk=collection.pk)
    for img in col.images or []:
        if isinstance(img, dict) and image_id and str(img.get("id")) == image_id:
            members = {str(pk) for pk in col.products.values_list("pk", flat=True)}
            merged = {**points_of(img), **points}
            merged = {pk: spot for pk, spot in merged.items() if spot and pk in members}
            img.pop("points", None)
            if merged:
                img["points"] = merged
            col.save(update_fields=["images", "updated_at"])
            return True
    return False


@transaction.atomic
def change_photos(collection, *, remove="", uploaded=None) -> None:
    """Добавить или удалить фото подборки. Список читается заново под блокировкой: иначе запись
    после долгой загрузки файла стёрла бы точки, сохранённые тем временем в другой вкладке."""
    from apps.catalog.images import apply_gallery_op

    col = Collection.objects.select_for_update().get(pk=collection.pk)
    col.images = apply_gallery_op(
        col.images,
        op="remove" if remove else "add",
        image_id=remove,
        uploaded=uploaded,
        folder="collections",
    )
    col.save(update_fields=["images", "updated_at"])
