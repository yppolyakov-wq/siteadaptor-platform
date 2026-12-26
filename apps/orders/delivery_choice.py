"""SH-24 → SHP-2: выбор способа получения — ОДИН источник правды для всех продажных
поверхностей (корзина, покупка по акции `/p/<uuid>/kaufen/`, принятие предложения
`/o/<token>/`).

SHP-2 (план `docs/ful-fulfilment-modes-plan-2026-11-09.md`): выбор идёт по СПИСКУ способов
бизнеса (`orders.shipping.methods`) — самовывоз, курьер по городу, транспортные компании
до двери или в пункт выдачи. Поле формы прежнее — `fulfillment`:
* у бизнеса без сохранённых способов значения прежние: `pickup` / `delivery` (форма и
  старые ссылки не меняются; замки SH-24/G4 целы);
* у сохранённых способов значение — id способа; `pickup`/`delivery` по-прежнему понятны
  (первый самовывоз / первая доставка) — устаревшая форма не ломается.

Fail-closed: способ берётся ТОЛЬКО из списка включённых способов этого бизнеса (подмена
поля чужим/выключенным id — ошибка, не тихий самовывоз); выключенный самовывоз выбрать
нельзя; цена считается заново на сервере. Тексты ошибок курьера прежние.
"""

from __future__ import annotations

import json
import re

from django.utils.translation import gettext as _

from . import carriers, delivery_date, shipping
from .models import ShippingMethod

#: `zone_fee_seen`, пока индекс неполный; пусто — страница без скрипта (`_fulfillment_choice.html`)
ZONE_OPEN = "open"
LEGACY_PICKUP, LEGACY_DELIVERY = "pickup", "delivery"
POINT_LABELS = {
    carriers.PACKSTATION: "Packstation",
    carriers.FILIALE: "Postfiliale",
    carriers.PAKETSHOP: "PaketShop",
}


class DeliveryChoice:
    """Результат разбора POST: способ получения, стоимость, адрес, снимок, ошибка."""

    __slots__ = (
        "delivery",
        "shipping_cents",
        "shipping_address",
        "error",
        "method",
        "snapshot",
        "ready",
    )

    def __init__(
        self,
        *,
        delivery=False,
        shipping_cents=0,
        shipping_address="",
        error="",
        method=None,
        snapshot=None,
        ready=None,
    ):
        self.delivery = delivery
        self.shipping_cents = shipping_cents
        self.shipping_address = shipping_address
        self.error = error
        self.method = method
        self.snapshot = snapshot or {}
        self.ready = ready  # день готовности самого долгого товара (FB-34.12)

    def __bool__(self) -> bool:  # «выбор пригоден» = ошибки нет
        return not self.error


def key_of(method: ShippingMethod) -> str:
    """Значение поля формы: id сохранённого способа, у прежних настроек — pickup/delivery."""
    if not shipping.is_legacy(method):
        return str(method.pk)
    return LEGACY_PICKUP if method.kind == ShippingMethod.KIND_PICKUP else LEGACY_DELIVERY


def _pick(options, raw: str):
    for m in options:
        if key_of(m) == raw:
            return m
    pickups = shipping.by_kind(options, ShippingMethod.KIND_PICKUP)
    deliveries = [m for m in options if m.kind != ShippingMethod.KIND_PICKUP]
    if raw == LEGACY_DELIVERY and deliveries:
        return deliveries[0]
    # «delivery» у бизнеса без доставки и пустое поле — самовывоз (как SH-24), если он есть
    if raw in ("", LEGACY_PICKUP, LEGACY_DELIVERY) and pickups:
        return pickups[0]
    if raw == "" and len(options) == 1:
        return options[0]
    return None


def _eur(cents: int) -> str:
    return f"{cents / 100:.2f}".replace(".", ",")


def eur_text(cents: int) -> str:
    """Сумма для показа — «1,50 €»."""
    return f"{_eur(cents)}\u00a0€"


def _snapshot(method, tenant, *, parcel=None, point=None, ready=None) -> dict:
    # прежние настройки: подпись «Pickup/Delivery» ничего не добавляет к виду заказа и
    # застыла бы на языке момента заказа — не пишем (ревью SHP-2)
    label = "" if shipping.is_legacy(method) else shipping.label(method)
    time = delivery_date.time_text(method, tenant, not_before=ready) if label else ""
    weight = parcel.weight_for(method) if parcel is not None else None
    snap = {
        "shipping_method_id": "" if shipping.is_legacy(method) else str(method.pk),
        "shipping_kind": method.kind,
        "shipping_carrier": method.carrier,
        "shipping_service": method.service,
        "shipping_label": f"{label} · {time}" if time else label,
        "shipping_weight_g": weight,
    }
    if point:
        snap.update(point)
    return snap


def snapshot_for(choice, payment: str, tenant) -> dict:
    """Снимок способа для заказа с этой оплатой. FB-34 D7: при Vorkasse срок идёт от
    поступления денег — обещать дату в заказе нельзя."""
    from apps.core import payment_methods as pm

    method = choice.method
    if (
        payment != pm.VORKASSE
        or method is None
        or method.kind == ShippingMethod.KIND_PICKUP
        or shipping.is_legacy(method)
        or not delivery_date.has_days(method)
    ):
        return choice.snapshot
    label = shipping.label(method)
    text = delivery_date.after_payment_text(method, tenant, not_before=choice.ready)
    return {**choice.snapshot, "shipping_label": f"{label} · {text}" if text else label}


def _clean(value, limit: int) -> str:
    """Одна строка без управляющих символов (ревью безопасности SHP-2): перевод строки
    подделал бы строки адреса в карточке/накладной, NUL уронил бы запись (500)."""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or "")).strip()[:limit]


def _address(post) -> tuple[str, str, str]:
    return (
        _clean(post.get("street"), 200),
        _clean(post.get("plz"), 10),
        _clean(post.get("city"), 100),
    )


def _point(post, method) -> tuple[dict | None, str, str]:
    """(поля пункта, адрес-текст, ошибка) для доставки в пункт выдачи компании."""
    carrier = carriers.get(method.carrier)
    kinds = carrier.pickup_point if carrier else ()
    kind = (post.get("point_type") or "").strip()
    if kind not in kinds:
        kind = kinds[0] if len(kinds) == 1 else ""
    ref = _clean(post.get("point_ref"), 40)
    plz = _clean(post.get("point_plz"), 10)
    city = _clean(post.get("point_city"), 100)
    postnummer = re.sub(r"\D", "", post.get("postnummer") or "")[:20]
    if not kind or not ref or not plz or not city:
        return None, "", _("Bitte geben Sie die Abholstelle an (Nummer, PLZ und Ort).")
    if kind == carriers.PACKSTATION and not 6 <= len(postnummer) <= 10:
        return None, "", _("Für die Packstation brauchen wir Ihre DHL-PostNummer.")
    lines = [f"{POINT_LABELS.get(kind, kind)} {ref}"]
    if postnummer:
        lines.append(f"PostNummer {postnummer}")
    lines.append(f"{plz} {city}")
    fields = {
        "pickup_point_type": kind,
        "pickup_point_ref": ref,
        "pickup_point_postnummer": postnummer,
    }
    return fields, "\n".join(lines), ""


def resolve(post, tenant, subtotal_cents: int, parcel=None, ready=None) -> DeliveryChoice:
    """Разобрать выбор способа из POST (см. модуль). ``parcel`` — профиль посылки
    корзины (`shipping.parcel_for`); None — без проверок веса/размеров. ``ready`` — день,
    когда готов самый долгий товар (`preorder.ready_day`): дата доставки — не раньше."""
    options = shipping.methods(tenant)
    method = _pick(options, (post.get("fulfillment") or "").strip())
    if method is None:
        return DeliveryChoice(error=_("Bitte wählen Sie, wie Sie die Bestellung erhalten möchten."))
    if method.kind == ShippingMethod.KIND_PICKUP:
        quote = shipping.quote(method, subtotal_cents, parcel=parcel)
        if quote["min_cents"] and subtotal_cents < quote["min_cents"]:
            return DeliveryChoice(
                error=_("Minimum order for pickup is %(min)s €.")
                % {"min": _eur(quote["min_cents"])}
            )
        return DeliveryChoice(method=method, snapshot=_snapshot(method, tenant, parcel=parcel))

    point = None
    if method.service == ShippingMethod.SERVICE_POINT:
        point, address, error = _point(post, method)
        if error:
            return DeliveryChoice(error=error)
        plz = point and _clean(post.get("point_plz"), 10)
    else:
        street, plz, city = _address(post)
        if not (street and plz and city):
            return DeliveryChoice(error=_("Please enter your full delivery address."))
        address = f"{street}\n{plz} {city}"
    quote = shipping.quote(method, subtotal_cents, plz or "", parcel=parcel)
    if not quote["deliverable"]:
        if method.kind == ShippingMethod.KIND_COURIER:
            return DeliveryChoice(
                error=_("Sorry, we don't deliver to postal code %(plz)s.") % {"plz": plz}
            )
        return DeliveryChoice(
            error=_("Diese Versandart ist für Ihre Bestellung leider nicht möglich.")
        )
    seen = _clean(post.get("zone_fee_seen"), 9)
    if seen and shipping.zone_prices(method):
        if seen == ZONE_OPEN:  # страница ещё писала «ab»: точной цены гость не видел
            return DeliveryChoice(
                error=_(
                    "Bitte geben Sie Ihre vollständige Postleitzahl ein, dann sehen Sie den "
                    "genauen Lieferpreis."
                )
            )
        # показанный сбор (уже с «бесплатно от») с тех пор вырос — сказать, а не списать больше
        fee = quote["fee_cents"]
        if seen.isdecimal() and fee > int(seen):
            return DeliveryChoice(
                error=_(
                    "Die Lieferung nach %(plz)s kostet jetzt %(fee)s €. Bitte prüfen Sie den "
                    "Betrag und bestellen Sie noch einmal."
                )
                % {"plz": plz, "fee": _eur(fee)}
            )
    if quote["min_cents"] and subtotal_cents < quote["min_cents"]:
        return DeliveryChoice(
            error=_("Minimum order for delivery is %(min)s €.") % {"min": _eur(quote["min_cents"])}
        )
    return DeliveryChoice(
        delivery=True,
        shipping_cents=quote["fee_cents"],
        shipping_address=address,
        method=method,
        snapshot=_snapshot(method, tenant, parcel=parcel, point=point, ready=ready),
        ready=ready,
    )


def zone_rows(prices: dict) -> list[dict]:
    """Таблица зон словами: индексы, цена, порог, минимум; последней — «остальные», если возим."""
    rows = [{"plz": ", ".join(z["p"]), **z} for z in prices["zones"]]
    if prices["rest"]:
        rows.append({"plz": "", **prices["rest"]})
    return [
        {
            "plz": r["plz"],
            "fee": _eur(r["fee"]) if r["fee"] else "",
            "free": _eur(r["free"]) if r["free"] and r["fee"] else "",
            "min": _eur(r["min"]) if r["min"] else "",
        }
        for r in rows
    ]


def _option(method, tenant, subtotal_cents: int, parcel, closed=None, ready=None) -> dict | None:
    from apps.core import payment_methods as pm

    quote = shipping.quote(method, subtotal_cents, parcel=parcel)
    if not quote["deliverable"] and method.kind != ShippingMethod.KIND_COURIER:
        return None  # не влезает/неизвестен вес/Sperrgut — не предлагаем (никогда 0 €)
    if method.kind == ShippingMethod.KIND_COURIER and not shipping.fits(method, parcel):
        return None  # то же у курьера; «вне зоны» решает индекс, его страница ещё не знает
    # показ — сбор ДО порога «frei ab» (порог применяет JS/сервер к итогу); у цены по весу
    # — сбор за вес этой корзины
    base = shipping.quote(method, 0, parcel=parcel)
    fee = base["fee_cents"] if base["deliverable"] else method.fee_cents
    prices = shipping.zone_prices(method)
    if prices:
        # цена зависит от индекса: до него показываем самую низкую, с «ab»
        every = prices["zones"] + ([prices["rest"]] if prices["rest"] else [])
        fee = min((z["fee"] for z in every), default=fee)
    carrier = carriers.get(method.carrier)
    point = method.kind == ShippingMethod.KIND_CARRIER and (
        method.service == ShippingMethod.SERVICE_POINT
    )
    kinds = list(carrier.pickup_point) if (point and carrier) else []
    pays = pm.available(tenant, "order", shipping=method)
    time = delivery_date.text_for(method, tenant, pays, closed=closed, not_before=ready)
    dated = (
        bool(time)
        and delivery_date.has_days(method)
        and delivery_date.binding(tenant)
        and pays != [pm.VORKASSE]
    )
    return {
        "key": key_of(method),
        "kind": method.kind,
        "label": shipping.label(method),
        "zones": json.dumps(prices) if prices else "",
        "zone_rows": zone_rows(prices) if prices else [],
        "time": time,
        "dated": dated,
        # дата при выборе Vorkasse пойдёт от поступления денег — корзина говорит об этом
        "vorkasse_note": dated and pm.VORKASSE in pays,
        "fee_cents": fee,
        "fee_eur": f"{fee / 100:.2f}",
        # показ в списке — по-немецки, с запятой («3,99 €»)
        "fee_text": _eur(fee),
        "free_text": _eur(method.free_from_cents),
        "free_cents": method.free_from_cents,
        "free_eur": f"{method.free_from_cents / 100:.2f}",
        "min_cents": method.min_order_cents,
        "min_eur": f"{method.min_order_cents / 100:.2f}",
        "min_text": eur_text(method.min_order_cents),
        "needs_address": method.kind != ShippingMethod.KIND_PICKUP and not point,
        "point": point,
        "point_types": [(k, POINT_LABELS.get(k, k)) for k in kinds],
        "needs_postnummer": carriers.PACKSTATION in kinds,
        "finder": carrier.finder if (point and carrier) else "",
        "area": method.area_text,
        "locations": method.locations if method.kind == ShippingMethod.KIND_PICKUP else [],
    }


def _with_payments(
    method, tenant, subtotal_cents: int, parcel, closed=None, ready=None
) -> dict | None:
    """FB-30.13: опция способа + его правило оплаты (`pays` — коды через пробел, пусто —
    все). Способ, с которым нечем заплатить, не предлагается: ноль способов оплаты на
    чекауте не бывает (сервер отказывает и сам)."""
    from apps.core import payment_methods as pm

    option = _option(method, tenant, subtotal_cents, parcel, closed, ready)
    if not option:
        return None
    allowed = pm.allowed_with(method, tenant)
    # фирма со счётом — тоже покупатель: способ «nur auf Rechnung» не прячем от всех
    buyer = pm.COMPANY if pm.invoice_enabled(tenant) else pm.PRIVATE
    if allowed is not None and not allowed & set(
        pm.available(tenant, "order", customer_type=buyer)
    ):
        return None
    option["pays"] = " ".join(sorted(allowed)) if allowed is not None else ""
    return option


def context(tenant, subtotal_cents: int = 0, parcel=None, ready=None) -> dict:
    """Данные для партиала `storefront/_fulfillment_choice.html`.

    ``shipping_options`` — включённые способы, которые подходят корзине (слишком тяжёлое/
    громоздкое/без веса — не предлагается). Прежние ключи (`delivery_enabled`, сбор/порог/
    минимум первой доставки) остаются для частей корзины, что их читают (подсказка «ещё X €
    до бесплатной доставки», итог)."""
    if tenant is None:
        return {"delivery_enabled": False, "shipping_options": []}
    methods = shipping.methods(tenant)
    closed = (
        delivery_date.closed_ahead(tenant) if any(map(delivery_date.has_days, methods)) else None
    )
    options = [
        o
        for o in (_with_payments(m, tenant, subtotal_cents, parcel, closed, ready) for m in methods)
        if o
    ]
    deliveries = [o for o in options if o["kind"] != ShippingMethod.KIND_PICKUP]
    ctx = {
        "shipping_options": options,
        "ship_vorkasse_note": any(o["vorkasse_note"] for o in options),
        "delivery_enabled": bool(deliveries),
        "ship_subtotal_cents": subtotal_cents,
        "has_pickup": any(o["kind"] == ShippingMethod.KIND_PICKUP for o in options),
        # способы есть, но ни один не берёт эту корзину (вес/размер/Sperrgut) — честно сказать
        "no_shipping_possible": not options,
    }
    if deliveries:
        first = deliveries[0]
        ctx.update(
            {
                "delivery_fee_cents": first["fee_cents"],
                "delivery_fee_eur": first["fee_eur"],
                "delivery_free_cents": first["free_cents"],
                "delivery_free_eur": first["free_eur"],
                "delivery_min_cents": first["min_cents"],
                "delivery_min_eur": first["min_eur"],
                "delivery_zoned": bool(first["zones"]),
                "delivery_fee_text": first["fee_text"],
            }
        )
    return ctx
