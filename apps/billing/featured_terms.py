"""FB-33 34c1: оплаченный срок продвижения — единственный писатель.

`FeaturedPayment` помнит каждый платёж, `FeaturedTerm` — срок листинга; `AggregatorListing.featured_until`
и `featured_payment_ref` — их отражение (по нему сортирует портал, его же читает прежний релиз при
откате). Больше никто эти поля не пишет (замок — `test_only_featured_terms_writes_the_term`).

Блокировки — всегда `Tenant` → `FeaturedTerm` → листинг, одной транзакцией. Поэтому убитый процесс не
оставляет половины: повтор Stripe либо делает всё, либо видит учтённый платёж.
"""

from datetime import UTC, timedelta

from django.db import transaction
from django.utils import timezone

from apps.tenants.models import Tenant

from .models import FeaturedPayment, FeaturedTerm

#: Исход `pay`: дни добавлены · платёж уже учтён · не понять, чей он или за что (дней нет).
BOOKED = "booked"
DUPLICATE = "duplicate"
REFUSED = "refused"


@transaction.atomic
def pay(*, tenant_id, tenant_schema: str, kind: str, source_ref: str, days: int, payment_ref: str):
    """Учесть оплату продвижения. → `BOOKED` | `DUPLICATE` | `REFUSED`.

    Срок идёт — продлевается от него (истёк — от сейчас). Листинга нет или срок на паузе — дни ждут в
    `left`: запуск с паузы — не дело оплаты."""
    if days <= 0 or not payment_ref or not _known_key(kind, source_ref):
        return REFUSED
    tenant = _lock_tenant(schema_name=tenant_schema, pk=tenant_id)
    if tenant is None:
        return REFUSED
    if FeaturedPayment.objects.filter(payment_ref=payment_ref).exists():
        return DUPLICATE
    # Строка срока — раньше вопроса «есть ли листинг»: её ждёт тот, кто листинг создаёт (34c2)
    term, created = _lock_term(tenant, kind, source_ref)
    listing = _lock_listing(tenant_schema, kind, source_ref)
    _take_over(term, listing, created=created)
    _payment, new = FeaturedPayment.objects.get_or_create(
        payment_ref=payment_ref,
        defaults={"tenant": tenant, "days": days, "listing_kind": kind, "source_ref": source_ref},
    )
    if not new:  # тот же платёж уже стоял на листинге до 34c1
        return DUPLICATE
    now, bought = timezone.now(), timedelta(days=days)
    running = max(term.until, now) if term.until else now
    if listing is None or term.left is not None:
        rest = term.left if term.left is not None else running - now
        term.until, term.left = None, rest + bought
    else:
        term.until = running + bought
    term.save(update_fields=["until", "left", "updated_at"])
    _show(term, listing, payment_ref)
    return BOOKED


@transaction.atomic
def set_until(listing, until, *, actor=None) -> None:
    """Срок рукой оператора (админка листингов): дата или None — закончить. Остаток на паузе, если он
    был, заменяется датой; прежнее — в журнале."""
    schema, kind, ref = listing.tenant_schema, listing.listing_kind, listing.source_ref
    tenant = _lock_tenant(schema_name=schema)
    term, left = None, None
    # `listing` формы уже несёт новую дату — прежнюю спрашиваем у базы
    if tenant is not None and (until or _has_date(schema, kind, ref)):
        term, created = _lock_term(tenant, kind, ref)
    row = _lock_listing(schema, kind, ref)
    if row is None:
        return
    before = row.featured_until
    if term is not None:
        _take_over(term, row, created=created)
        left = term.left
        term.until, term.left = until, None
        term.save(update_fields=["until", "left", "updated_at"])
        _show(term, row)
    elif before != until:
        # бизнеса уже нет — строке срока не на что сослаться
        row.featured_until = until
        row.save(update_fields=["featured_until", "updated_at"])
    if before == until and left is None:
        return
    from apps.audit.services import audit_event

    changes = {"until": [_iso(before), _iso(until)]}
    if left is not None:
        changes["left_seconds"] = [int(left.total_seconds()), None]
    audit_event(
        action="featured.set",
        resource_type="aggregator_listing",
        resource_id=row.pk,
        actor=actor,
        changes=changes,
        tenant_schema=schema,
    )


def lock(listing):
    """Взять под блокировку всё, от чего зависит срок листинга, и вернуть его свежую строку.

    Форма админки сверяет по ней «что было при открытии»: оплата между сверкой и записью ждёт."""
    schema, kind, ref = listing.tenant_schema, listing.listing_kind, listing.source_ref
    tenant = _lock_tenant(schema_name=schema)
    if tenant is not None:
        FeaturedTerm.objects.select_for_update(no_key=True).filter(
            tenant=tenant, listing_kind=kind, source_ref=ref
        ).first()
    return _lock_listing(schema, kind, ref)


def _known_key(kind: str, source_ref: str) -> bool:
    from apps.aggregator.models import AggregatorListing

    longest = AggregatorListing._meta.get_field("source_ref").max_length
    return kind in dict(AggregatorListing.KINDS) and 0 < len(source_ref) <= longest


def _lock_tenant(*, schema_name: str, pk=None):
    """Строка бизнеса. `pk` из metadata обязан совпасть со схемой: новый бизнес с тем же адресом
    платежей прежнего не получает."""
    rows = Tenant.objects.select_for_update(no_key=True).filter(schema_name=schema_name)
    if pk is not None:
        if not str(pk).isdecimal():
            return None
        rows = rows.filter(pk=pk)
    return rows.first()


def _has_date(schema: str, kind: str, source_ref: str) -> bool:
    """Есть ли что заканчивать: дата на листинге или строка срока."""
    from apps.aggregator.models import AggregatorListing

    key = {"listing_kind": kind, "source_ref": source_ref}
    dated = AggregatorListing.objects.filter(tenant_schema=schema, featured_until__isnull=False)
    return (
        dated.filter(**key).exists()
        or FeaturedTerm.objects.filter(tenant__schema_name=schema, **key).exists()
    )


def _lock_term(tenant, kind: str, source_ref: str):
    """(строка срока под блокировкой, создана ли сейчас)."""
    key = {"tenant": tenant, "listing_kind": kind, "source_ref": source_ref}
    return FeaturedTerm.objects.select_for_update(no_key=True).get_or_create(**key)


def _lock_listing(schema: str, kind: str, source_ref: str):
    from apps.aggregator.models import AggregatorListing

    rows = AggregatorListing.objects.select_for_update(no_key=True)
    return rows.filter(tenant_schema=schema, listing_kind=kind, source_ref=source_ref).first()


def _take_over(term, listing, *, created: bool) -> None:
    """Срок и платёж, которые записал на листинг прежний релиз, — в свои таблицы.

    Узнаётся по новой строке срока или по платежу, которого таблица не знает: старый процесс во время
    выката и откат кода пишут прямо в листинг."""
    if listing is None:
        return
    ref, shown = listing.featured_payment_ref, listing.featured_until
    unknown = bool(ref) and not FeaturedPayment.objects.filter(payment_ref=ref).exists()
    if not (created or unknown):
        return
    if term.left is not None:
        if listing.is_featured_now:
            term.until, term.left = shown + term.left, None
    elif shown and (term.until is None or shown > term.until):
        term.until = shown
    term.save(update_fields=["until", "left", "updated_at"])
    if unknown:
        FeaturedPayment.objects.create(
            tenant=term.tenant,
            payment_ref=ref,
            listing_kind=term.listing_kind,
            source_ref=term.source_ref,
        )


def _show(term, listing, payment_ref: str = "") -> None:
    """Отразить срок на листинге. Стоящий срок портал не показывает."""
    if listing is None:
        return
    listing.featured_until = term.until
    if payment_ref:
        listing.featured_payment_ref = payment_ref
    listing.save(update_fields=["featured_until", "featured_payment_ref", "updated_at"])


def _iso(value) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None
