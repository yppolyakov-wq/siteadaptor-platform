"""SHP-3: единственный писатель способов доставки (экран «Lieferung & Abholung» и мастер).

План `docs/ful-fulfilment-modes-plan-2026-11-09.md`. Правила:
* первое сохранение переносит прежние настройки в строки (`materialize`) — ничего не теряется;
* все суммы — `core.money.parse_amount` (тысячи/запятая; мусор — ошибка, а не 0 €), потолки
  на суммы, вес, число строк зон/весов/адресов (ревью базы SHP-1 §6);
* выключить последний способ нельзя, пока магазин принимает заказы (покупатель не смог бы
  получить заказ); удалять способы нельзя вовсе (только выключать);
* после записи — зеркало прежнего флага `Tenant.delivery_enabled` (= есть включённая
  доставка) для читателей, ещё не переведённых на список (Widerruf, «zzgl. Versand»,
  готовность, заявки) — до SHP-5.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from django.db import transaction
from django.utils.translation import gettext as _

from apps.core.money import parse_amount, to_cents

from . import carriers, delivery_date, shipping
from .models import ShippingMethod

MAX_FEE_CENTS = 100_000  # 1000 € — больше почти наверняка опечатка
MAX_ROWS = 20  # строк зон / весов / пунктов самовывоза
MAX_WEIGHT_G = 1_000_000


class LastMethod(Exception):
    """Нельзя выключить последний способ получения."""


@dataclass
class Parsed:
    values: dict = field(default_factory=dict)
    errors: list = field(default_factory=list)


def _money(post, name, label, parsed: Parsed) -> int:
    raw = (post.get(name) or "").strip()
    if not raw:
        return 0
    try:
        value = parse_amount(raw)
    except ValueError:
        value = None
        parsed.errors.append(_("%(field)s: Betrag nicht erkannt.") % {"field": label})
    cents = to_cents(value) if value is not None else 0
    if cents > MAX_FEE_CENTS:
        parsed.errors.append(_("%(field)s: höchstens 1000 €.") % {"field": label})
        return 0
    return cents


def _int(raw, *, low=1, high=MAX_WEIGHT_G):
    try:
        value = int(str(raw or "").strip())
    except (TypeError, ValueError):
        return None
    return value if low <= value <= high else None


def _kg_to_g(raw):
    """«2», «2,5», «31.5» кг → граммы; пусто/мусор → None."""
    text = str(raw or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        grams = round(float(text) * 1000)
    except (ValueError, OverflowError):  # «inf», «1e400» — мусор, а не ошибка 500
        return None
    return grams if 0 < grams <= MAX_WEIGHT_G else None


def _lines(raw, parsed=None) -> list[list[str]]:
    rows = [
        [part.strip() for part in line.split("|")]
        for line in str(raw or "").splitlines()
        if line.strip()
    ]
    if len(rows) > MAX_ROWS and parsed is not None:
        parsed.errors.append(_("Höchstens %(n)s Zeilen.") % {"n": MAX_ROWS})
    return rows[:MAX_ROWS]


#: FB-30.11: строки формы — отдельными полями. Имя прежнего текстового поля →
#: (префикс полей, колонки). Сентинел `<имя>_present` — «строки пришли полями» (W0:
#: без него читается прежнее текстовое поле — мастер, стенды, старые вкладки).
ROW_FIELDS = {
    "weight_tiers": ("tier", ("kg", "fee")),
    "zones": ("zone", ("plz", "fee", "free", "min")),
    "locations": ("loc", ("name", "address")),
}
#: Пустые строки в конце формы: без скриптов ряд добавляется сохранением.
SPARE_ROWS = 3
#: Сколько номеров полей читает сервер: заполненная строка за пределом `MAX_ROWS` даёт
#: ошибку «höchstens N», а не пропадает молча (ревью FB-30.11).
_SCAN_ROWS = 64


def _field_rows(post, name: str) -> list[list[str]]:
    prefix, cols = ROW_FIELDS[name]
    rows = []
    for i in range(_SCAN_ROWS):
        row = [str(post.get(f"{prefix}_{col}_{i}") or "").strip() for col in cols]
        if any(row):
            rows.append(row)
    return rows


def has_rows(post, name: str) -> bool:
    """Прислала ли форма строки `name` (полями либо прежним текстом). Нет — поле не
    трогаем (W0): форма из другого места не стирает сохранённые строки."""
    return bool(post.get(f"{name}_present")) or name in post


def _rows(post, name: str, parsed=None) -> list[list[str]]:
    """Строки `name`: из отдельных полей (есть сентинел) либо из текста «a | b»."""
    if not post.get(f"{name}_present"):
        return _lines(post.get(name), parsed)
    rows = _field_rows(post, name)
    if len(rows) > MAX_ROWS and parsed is not None:
        parsed.errors.append(_("Höchstens %(n)s Zeilen.") % {"n": MAX_ROWS})
    return rows[:MAX_ROWS]


def form_rows(values, name: str) -> list[dict]:
    """Строки для формы: заполненные и `SPARE_ROWS` пустых. `values` — значения способа
    (текст «a | b») либо присланная форма (после ошибки — ровно то, что набрано). У
    ступеней веса `from` — начало диапазона (предел предыдущей строки)."""
    prefix, cols = ROW_FIELDS[name]
    if values.get(f"{name}_present"):
        raw = _field_rows(values, name)
    else:
        raw = _lines(values.get(name))
    out, start = [], "0"
    for row in [*raw, *([[]] * SPARE_ROWS)][: MAX_ROWS + SPARE_ROWS]:
        cells = {col: (row[n] if n < len(row) else "") for n, col in enumerate(cols)}
        out.append({"i": len(out), "from": start, **cells})
        if name == "weight_tiers" and cells["kg"]:
            start = cells["kg"]
    return out


def _payment_methods(post, parsed: Parsed) -> list[str]:
    """FB-30.13: «Welche Zahlungsarten bei dieser Versandart». Все отмечены → [] (без
    ограничений, новые способы оплаты тоже подходят); ни одного — ошибка, а не «все»."""
    from apps.core import payment_methods as pm

    picked = [c for c in pm.METHODS if c in post.getlist("payment_methods")]
    if not picked:
        parsed.errors.append(_("Bitte mindestens eine Zahlungsart wählen."))
        return []
    return [] if len(picked) == len(pm.METHODS) else picked


def keep_legacy_rule(tenant, kind: str, values: dict) -> None:
    """Ревью FB-30.13: при снятой в 30.12 галочке «Vor Ort bei Lieferung» «все отмечены»
    ([]) у курьера/посылки снова попадало под старый флаг — владелец видел все галочки, а
    «Vor Ort» не предлагалась. Сохраняем тогда явный полный список: способ сам решает."""
    from apps.core import payment_methods as pm

    if values.get("payment_methods") != [] or kind == ShippingMethod.KIND_PICKUP:
        return
    if not pm.on_site_settings(tenant)["delivery"]:
        values["payment_methods"] = list(pm.METHODS)


def _days(post, kind: str, parsed) -> None:
    """FB-34 D7: поля срока датой. Ошибка — у поля словами, значения остаются в форме."""
    v = parsed.values

    def number(key):
        raw = (post.get(key) or "").strip()
        if not raw:
            return None
        if not (
            raw.isascii()
            and raw.isdigit()
            and int(raw[-9:]) <= delivery_date.MAX_DAYS
            and len(raw) < 9
        ):
            parsed.errors.append(
                _("Liefertage: bitte ganze Zahlen von 0 bis %(max)s.")
                % {"max": delivery_date.MAX_DAYS}
            )
            return None
        return int(raw)

    before = len(parsed.errors)
    low, high, handling = number("days_min"), number("days_max"), number("handling_days")
    if len(parsed.errors) == before:
        if (low is None) != (high is None):
            parsed.errors.append(_("Liefertage: bitte „von“ und „bis“ angeben."))
        elif low is not None and low > high:
            parsed.errors.append(_("Liefertage: „von“ darf nicht größer als „bis“ sein."))
        elif low == 0 and kind == ShippingMethod.KIND_CARRIER:
            parsed.errors.append(_("Ein Paket ist mindestens einen Werktag unterwegs."))
    v["days_min"], v["days_max"], v["handling_days"] = low, high, handling or 0
    cutoff = (post.get("cutoff") or "").strip()
    if cutoff and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", cutoff):
        parsed.errors.append(_("Uhrzeit bitte als 14:00 angeben."))
        cutoff = ""
    v["cutoff"] = cutoff
    region = (post.get("ship_region") or "").strip()
    v["ship_region"] = region if re.fullmatch(r"[A-Z1-9]{1,2}", region) else ""


def parse(post, kind: str) -> Parsed:
    """Поля способа из POST формы (без записи). Нерелевантные типу поля игнорируются."""
    parsed = Parsed()
    v = parsed.values
    v["name"] = (post.get("name") or "").strip()[:80]
    v["delivery_time"] = (post.get("delivery_time") or "").strip()[:60]
    if post.get("sec_days") and kind != ShippingMethod.KIND_PICKUP:
        _days(post, kind, parsed)
    v["min_order_cents"] = _money(post, "min_order", _("Mindestbestellwert"), parsed)
    v["fee_cents"] = _money(post, "fee", _("Preis"), parsed)
    v["free_from_cents"] = _money(post, "free_from", _("Kostenlos ab"), parsed)
    v["area_text"] = (post.get("area_text") or "").strip()[:2000]
    if post.get("sec_payments"):
        v["payment_methods"] = _payment_methods(post, parsed)
    if kind == ShippingMethod.KIND_PICKUP and has_rows(post, "locations"):
        locations = []
        for row in _rows(post, "locations", parsed):
            if not row[0]:
                if len(row) > 1 and row[1]:  # адрес без названия — не пропускаем молча
                    parsed.errors.append(_("Abholort ohne Namen."))
                continue
            locations.append(
                {"name": row[0][:120], "address": (row[1] if len(row) > 1 else "")[:200]}
            )
        v["locations"] = locations
    if kind == ShippingMethod.KIND_COURIER and has_rows(post, "zones"):
        zones = []
        for row in _rows(post, "zones", parsed):
            plz = row[0][:200]
            if not plz:
                if any(row[1:]):  # суммы без индекса — не пропускаем молча
                    parsed.errors.append(_("Liefergebiet ohne Postleitzahl."))
                continue
            zone = {"plz": plz}
            for idx, key in ((1, "fee_cents"), (2, "free_cents"), (3, "min_cents")):
                if len(row) > idx and row[idx]:
                    try:
                        amount = parse_amount(row[idx])
                    except ValueError:
                        amount = None
                    if amount is None or to_cents(amount) > MAX_FEE_CENTS:
                        parsed.errors.append(
                            _("Liefergebiet %(plz)s: Betrag nicht erkannt.") % {"plz": plz}
                        )
                        continue
                    zone[key] = to_cents(amount)
            zones.append(zone)
        v["zones"] = zones
        v["restrict_to_zones"] = bool(post.get("restrict_to_zones"))
    if kind == ShippingMethod.KIND_CARRIER:
        carrier = (post.get("carrier") or "").strip()
        if carriers.get(carrier) is None:
            parsed.errors.append(_("Bitte einen Versanddienst wählen."))
            carrier = "other"
        v["carrier"] = carrier
        service = post.get("service") or ShippingMethod.SERVICE_HOME
        point_ok = bool(carriers.get(carrier) and carriers.get(carrier).pickup_point)
        if service == ShippingMethod.SERVICE_POINT and not point_ok:
            parsed.errors.append(_("Dieser Versanddienst hat keine Abholstellen."))
            service = ShippingMethod.SERVICE_HOME
        v["service"] = (
            service
            if service in (ShippingMethod.SERVICE_HOME, ShippingMethod.SERVICE_POINT)
            else ShippingMethod.SERVICE_HOME
        )
        pricing = post.get("pricing") or ShippingMethod.PRICING_FLAT
        v["pricing"] = (
            pricing
            if pricing in (ShippingMethod.PRICING_FLAT, ShippingMethod.PRICING_WEIGHT)
            else "flat"
        )
        tiers = []
        for row in _rows(post, "weight_tiers", parsed):
            grams = _kg_to_g(row[0])
            if grams is None or len(row) < 2 or not row[1]:
                parsed.errors.append(
                    _("Gewichtsstufe „%(row)s“ nicht erkannt.") % {"row": " | ".join(row)}
                )
                continue
            try:
                amount = parse_amount(row[1])
            except ValueError:
                amount = None
            if amount is None or to_cents(amount) > MAX_FEE_CENTS:
                parsed.errors.append(
                    _("Gewichtsstufe „%(row)s“ nicht erkannt.") % {"row": " | ".join(row)}
                )
                continue
            tiers.append({"max_g": grams, "fee_cents": to_cents(amount)})
        tiers.sort(key=lambda t: t["max_g"])
        if len({t["max_g"] for t in tiers}) < len(tiers):
            parsed.errors.append(_("Zwei Gewichtsstufen mit derselben Grenze."))
        if has_rows(post, "weight_tiers"):  # W0: без строк в форме — прежние ступени целы
            v["weight_tiers"] = tiers
        elif v["pricing"] == ShippingMethod.PRICING_WEIGHT:
            tiers = None  # проверку «хоть одна ступень» делает вызывающий по сохранённым
        if v["pricing"] == ShippingMethod.PRICING_WEIGHT and tiers == []:
            parsed.errors.append(_("Für den Preis nach Gewicht mindestens eine Stufe angeben."))
        # необязательные числа: пусто = «нет», опечатка = ошибка (а не тихое «без предела»)
        for name, key, conv in (
            ("packaging_g", "packaging_g", lambda r: _int(r, low=0)),
            ("default_item_g", "default_item_g", lambda r: _int(r, low=0)),
            ("max_weight_kg", "max_weight_g", _kg_to_g),
            ("max_length_cm", "max_length_cm", lambda r: _int(r, high=1000)),
        ):
            raw = (post.get(name) or "").strip()
            value = conv(raw) if raw else None
            if raw and value is None:
                parsed.errors.append(_("„%(value)s“ ist keine gültige Zahl.") % {"value": raw[:20]})
            v[key] = value
        v["packaging_g"] = v["packaging_g"] or 0
        v["default_item_g"] = v["default_item_g"] or 0
        v["bulky_ok"] = bool(post.get("bulky_ok"))
    return parsed


def _lock() -> None:
    """Блокировка списка способов схемы до конца транзакции (ревью SHP-3): два первых
    сохранения одновременно иначе завели бы самовывоз и курьера дважды, а две «выключить»
    обошли бы правило «последний способ»."""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))",
            [f"{getattr(connection, 'schema_name', '')}:shipping-methods"],
        )


@transaction.atomic
def materialize(tenant) -> None:
    """Первое сохранение: перенести прежние настройки в строки (только если строк нет).
    Одной транзакцией под блокировкой: частичный перенос (самовывоз есть, курьера нет)
    после сбоя молча потерял бы доставку."""
    _lock()
    if shipping.has_stored():
        return
    for method in shipping.legacy_methods(tenant):
        method._legacy = False
        method.save()
    shipping.forget(tenant)


def _orders_open(tenant) -> bool:
    try:
        return bool(tenant.is_module_active("orders") or tenant.is_module_active("jobs"))
    except Exception:  # noqa: BLE001 — неизвестно → строже (не даём выключить всё)
        return True


def mirror_legacy(tenant) -> None:
    """Зеркало прежнего флага доставки для ещё не переведённых читателей (до SHP-5) и
    способы получения в каталоге города (SHP-6) — после коммита записи."""
    shipping.forget(tenant)
    # FB-34 D1: доставка стоит в шапке каждой страницы (вид `shop`) — кэш страниц сбросить
    from apps.core.pagecache import bump_storefront_cache

    transaction.on_commit(lambda: bump_storefront_cache(tenant.schema_name))
    on = any(m.kind != ShippingMethod.KIND_PICKUP for m in shipping.stored(tenant))
    if bool(getattr(tenant, "delivery_enabled", False)) != on:
        tenant.delivery_enabled = on
        tenant.save(update_fields=["delivery_enabled", "updated_at"])
    _refresh_city_listings(tenant)


def _refresh_city_listings(tenant) -> None:
    def run():
        try:
            from apps.aggregator.tasks import refresh_fulfilment

            refresh_fulfilment(tenant)
        except Exception:  # noqa: BLE001 — сохранение способа не падает из-за каталога
            import logging

            logging.getLogger(__name__).exception("city listings refresh failed")

    transaction.on_commit(run)


@transaction.atomic
def create(tenant, kind: str, values: dict) -> ShippingMethod:
    if kind not in (
        ShippingMethod.KIND_PICKUP,
        ShippingMethod.KIND_COURIER,
        ShippingMethod.KIND_CARRIER,
    ):
        raise ValueError(kind)
    materialize(tenant)
    last = (
        ShippingMethod.objects.order_by("-sort_order").values_list("sort_order", flat=True).first()
    )
    method = ShippingMethod(kind=kind, sort_order=(last or 0) + 1)
    for key, value in values.items():
        setattr(method, key, value)
    method.save()
    mirror_legacy(tenant)
    return method


@transaction.atomic
def update(tenant, method: ShippingMethod, values: dict) -> ShippingMethod:
    """Правка полей формы: строка перечитывается под блокировкой и пишутся ТОЛЬКО поля
    формы — параллельный «Ausschalten»/порядок не откатываются устаревшей копией."""
    _lock()
    method = ShippingMethod.objects.select_for_update().get(pk=method.pk)
    for key, value in values.items():
        setattr(method, key, value)
    method.save(update_fields=[*values.keys(), "updated_at"])
    mirror_legacy(tenant)
    return method


@transaction.atomic
def set_active(tenant, method: ShippingMethod, on: bool) -> None:
    """Включить/выключить. Последний включённый способ при открытых заказах — LastMethod."""
    materialize(tenant)
    _lock()
    method = ShippingMethod.objects.select_for_update().get(pk=method.pk)
    if not on and method.active and _orders_open(tenant):
        others = ShippingMethod.objects.filter(active=True).exclude(pk=method.pk).exists()
        if not others:
            raise LastMethod
    method.active = bool(on)
    method.save(update_fields=["active", "updated_at"])
    mirror_legacy(tenant)


@transaction.atomic
def move(tenant, method: ShippingMethod, direction: int) -> None:
    """Сдвинуть способ вверх (-1) или вниз (+1) — порядок в корзине."""
    _lock()
    rows = list(ShippingMethod.objects.select_for_update().order_by("sort_order", "created_at"))
    ids = [m.pk for m in rows]
    if method.pk not in ids:
        return
    i = ids.index(method.pk)
    j = i + (1 if direction > 0 else -1)
    if not 0 <= j < len(rows):
        return
    rows[i], rows[j] = rows[j], rows[i]
    for pos, row in enumerate(rows):
        if row.sort_order != pos:
            row.sort_order = pos
            row.save(update_fields=["sort_order", "updated_at"])
    shipping.forget(tenant)


#: SHP-4: способ, который мастер создаёт по галочке «да» (владелец уточнит на экране)
KIND_DEFAULTS = {
    ShippingMethod.KIND_PICKUP: {},
    ShippingMethod.KIND_COURIER: {},
    ShippingMethod.KIND_CARRIER: {
        "carrier": "dhl",
        "service": ShippingMethod.SERVICE_HOME,
        "fee_cents": 499,
        "delivery_time": "2–4 Tage",
    },
}


def kind_active(tenant, kind: str) -> bool:
    return any(m.kind == kind for m in shipping.methods(tenant))


@transaction.atomic
def set_kind(tenant, kind: str, on: bool) -> None:
    """SHP-4 (мастер «Verkauf öffnen»): включить тип способа (существующие строки этого
    типа — или новая с разумными значениями) либо выключить все строки типа. Последний
    включённый способ выключить нельзя — LastMethod (ничего не записано: atomic)."""
    materialize(tenant)
    rows = list(ShippingMethod.objects.select_for_update().filter(kind=kind))
    if on:
        if not rows:
            create(tenant, kind, dict(KIND_DEFAULTS.get(kind, {})))
        for method in rows:
            if not method.active:
                set_active(tenant, method, True)
    else:
        for method in rows:
            if method.active:
                set_active(tenant, method, False)
    shipping.forget(tenant)
