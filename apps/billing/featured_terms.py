"""FB-33 34c1, 34c2: оплаченный срок продвижения — единственный писатель.

`FeaturedPayment` помнит каждый платёж, `FeaturedTerm` — срок листинга; `AggregatorListing.featured_until`
и `featured_payment_ref` — их отражение (по нему сортирует портал, его же читает прежний релиз при
откате). Больше никто эти поля не пишет (замок — `test_only_featured_terms_writes_the_term`).

34c2: дни идут, только пока листинг стоит в портале. `drop` — единственное удаление листингов — ставит
срок на паузу, `show` — единственное создание — запускает дальше, если бизнес открыт; `move` переносит
срок события в его тур или серию.

Блокировки — всегда `Tenant` → `FeaturedTerm` → листинг, одной транзакцией. Поэтому убитый процесс не
оставляет половины: повтор Stripe либо делает всё, либо видит учтённый платёж.
"""

from datetime import UTC, timedelta
from math import ceil

from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Value
from django.db.models.functions import Greatest
from django.utils import timezone

from apps.tenants.models import Tenant

from .models import FeaturedPayment, FeaturedTerm

#: Исход `pay`: дни добавлены · платёж уже учтён · не понять, чей он или за что (дней нет).
BOOKED = "booked"
DUPLICATE = "duplicate"
REFUSED = "refused"

DAY = timedelta(days=1)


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
    # Кто создаёт или удаляет листинг (`show`, `drop`), ждёт ту же строку бизнеса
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


@transaction.atomic
def drop(rows) -> None:
    """Удалить листинги выборки; их оплаченные дни — на паузу. Единственное удаление листингов.

    Сверка снимает пачками: запросов столько же, сколько у одного листинга, — оплаченных или нет."""
    rows = rows.order_by()
    schemas = set(rows.values_list("tenant_schema", flat=True).distinct())
    if not schemas:
        return
    found = Tenant.objects.select_for_update(no_key=True).filter(schema_name__in=schemas)
    tenants = {t.schema_name: t for t in found.order_by("pk")}
    terms = {
        (t.tenant_id, t.listing_kind, t.source_ref): t
        for t in FeaturedTerm.objects.select_for_update(no_key=True)
        .filter(tenant__in=[t.pk for t in tenants.values()])
        .order_by("pk")
    }
    paid = list(
        rows.filter(
            Q(featured_until__isnull=False)
            | ~Q(featured_payment_ref="")
            | Q(source_ref__in={ref for _tenant, _kind, ref in terms})
        )
        .select_for_update(no_key=True)
        .order_by("pk")
    )
    if paid:
        _pause(paid, tenants, terms)
    rows.delete()


@transaction.atomic
def show(*, tenant_schema: str, listing_kind: str, source_ref: str, write):
    """Поставить листинг в портал: `write()` создаёт или правит строку и возвращает её, стоявшие дни
    идут дальше. → листинг | None — бизнес закрыт или удалён, листинга нет, дни стоят.

    Закрыт ли — решает строка базы под блокировкой: синк мог прочитать бизнес до приостановки."""
    from apps.aggregator.visibility import listable

    key = {"listing_kind": listing_kind, "source_ref": source_ref}
    tenant = _lock_tenant(schema_name=tenant_schema)
    if tenant is None or not listable(tenant):
        drop(_listings(tenant_schema, listing_kind, [source_ref]))
        return None
    term = FeaturedTerm.objects.select_for_update(no_key=True).filter(tenant=tenant, **key).first()
    listing = write()
    if term is None:
        return listing
    _take_over(term, listing, created=False)
    if term.left is not None:
        rest = term.left
        term.until, term.left = timezone.now() + rest, None
        term.save(update_fields=["until", "left", "updated_at"])
        _journal("featured.resumed", term, rest)
    if listing.featured_until != term.until:
        _show(term, listing)
    return listing


def waits():
    """Аннотация выборки листингов: оплаченные дни стоят — или идут, а листинг их не показывает
    (34-BR: его пересоздал прежний релиз во время выката). И те и другие запускает `show`."""
    shown = Greatest(OuterRef("featured_until"), Value(timezone.now()))  # NULL не участвует
    return Exists(
        FeaturedTerm.objects.filter(
            Q(left__isnull=False) | Q(until__gt=shown),
            tenant__schema_name=OuterRef("tenant_schema"),
            listing_kind=OuterRef("listing_kind"),
            source_ref=OuterRef("source_ref"),
        )
    )


@transaction.atomic
def move(*, tenant_schema: str, kind: str, refs: dict[str, str]) -> None:
    """Ключ листинга сменился (`refs`: прежний → новый): прежние листинги удалить, остаток срока
    прибавить к сроку нового ключа. Стоящие там дни запустит `show`."""
    drop(_listings(tenant_schema, kind, list(refs)))
    moving = Q(listing_kind=kind, source_ref__in=list(refs))
    if not FeaturedTerm.objects.filter(moving, tenant__schema_name=tenant_schema).exists():
        return
    tenant = _lock_tenant(schema_name=tenant_schema)
    if tenant is None:
        return
    now = timezone.now()
    terms = FeaturedTerm.objects.select_for_update(no_key=True).filter(moving, tenant=tenant)
    for term in terms.order_by("pk"):
        rest = _rest(term, now)
        if rest:
            target, created = _lock_term(tenant, kind, refs[term.source_ref])
            listing = _lock_listing(tenant_schema, kind, target.source_ref)
            _take_over(target, listing, created=created)
            if target.until and target.until > now:
                target.until += rest
            else:
                target.until, target.left = None, (target.left or timedelta(0)) + rest
            target.save(update_fields=["until", "left", "updated_at"])
            _show(target, listing)
            _journal("featured.moved", term, rest, to=target.source_ref)
        term.delete()


@transaction.atomic
def pause_lost(tenant_schema: str) -> None:
    """Срок идёт, а листинга в портале нет (удалил прежний релиз во время выката) — на паузу."""
    running = FeaturedTerm.objects.filter(
        tenant__schema_name=tenant_schema, until__gt=timezone.now()
    )
    lost = running.exclude(
        Exists(
            _listings(tenant_schema, OuterRef("listing_kind"), [OuterRef("source_ref")]).values(
                "pk"
            )
        )
    )
    if not lost.exists():
        return
    tenant = _lock_tenant(schema_name=tenant_schema)
    now = timezone.now()
    for pk in list(lost.order_by("pk").values_list("pk", flat=True)):
        term = FeaturedTerm.objects.select_for_update(no_key=True).get(pk=pk, tenant=tenant)
        term.until, term.left = None, _rest(term, now)
        term.save(update_fields=["until", "left", "updated_at"])
        if term.left:  # срок мог кончиться, пока ждали бизнес
            _journal("featured.paused", term, term.left)


@transaction.atomic
def forget(tenant) -> None:
    """Бизнес удаляют: листинги, платежи и сроки уходят вместе с ним. Новый бизнес с тем же адресом
    не получит ни их, ни прежнего срока с листинга.

    Каскад собрал свои строки ДО блокировки бизнеса: оплата, успевшая перед ней, осталась бы вне
    его и сорвала бы удаление — поэтому свои таблицы чистим здесь."""
    from apps.aggregator.models import AggregatorListing

    Tenant.objects.select_for_update().filter(pk=tenant.pk).first()
    AggregatorListing.objects.filter(tenant_schema=tenant.schema_name).delete()
    FeaturedTerm.objects.filter(tenant_id=tenant.pk).delete()
    FeaturedPayment.objects.filter(tenant_id=tenant.pk).delete()


def paid_refs(tenant_schema: str, kind: str) -> set[str]:
    """Ключи листингов вида, за которые бизнес платил: по сроку и по листингу, купленному до 34c1."""
    from apps.aggregator.models import AggregatorListing

    terms = FeaturedTerm.objects.filter(tenant__schema_name=tenant_schema, listing_kind=kind)
    rows = AggregatorListing.objects.filter(
        tenant_schema=tenant_schema, listing_kind=kind, featured_until__isnull=False
    )
    return {*terms.values_list("source_ref", flat=True), *rows.values_list("source_ref", flat=True)}


def days_waiting(tenant_schema: str, kind: str, source_ref: str) -> int | None:
    """Сколько оплаченных дней стоит на паузе (начатый день — целый) — для страниц продвижения."""
    left = (
        FeaturedTerm.objects.filter(
            tenant__schema_name=tenant_schema,
            listing_kind=kind,
            source_ref=source_ref,
            left__gt=timedelta(0),
        )
        .values_list("left", flat=True)
        .first()
    )
    return ceil(left / DAY) if left else None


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


def _listings(tenant_schema: str, kind, source_refs: list):
    from apps.aggregator.models import AggregatorListing

    return AggregatorListing.objects.filter(
        tenant_schema=tenant_schema, listing_kind=kind, source_ref__in=source_refs
    )


def _rest(term, now) -> timedelta | None:
    """Сколько оплаченного времени осталось — идёт срок или стоит. None — нисколько."""
    if term.left is not None:
        return term.left or None
    return term.until - now if term.until and term.until > now else None


def _take_over(term, listing, *, created: bool) -> None:
    """Срок и платёж, которые записал на листинг прежний релиз, — в свои таблицы.

    Узнаётся по новой строке срока или по платежу, которого таблица не знает: старый процесс во время
    выката и откат кода пишут прямо в листинг."""
    if listing is None:
        return
    ref = listing.featured_payment_ref
    unknown = bool(ref) and not FeaturedPayment.objects.filter(payment_ref=ref).exists()
    if not (created or unknown):
        return
    _adopt(term, listing)
    term.save(update_fields=["until", "left", "updated_at"])
    if unknown:
        _old_payment(term.tenant, listing).save(force_insert=True)


def _adopt(term, listing) -> None:
    """Дата листинга — в срок (только поля, без записи)."""
    shown = listing.featured_until
    if term.left is not None:
        if listing.is_featured_now:
            term.until, term.left = shown + term.left, None
    elif shown and (term.until is None or shown > term.until):
        term.until = shown


def _old_payment(tenant, listing) -> FeaturedPayment:
    return FeaturedPayment(
        tenant=tenant,
        payment_ref=listing.featured_payment_ref,
        listing_kind=listing.listing_kind,
        source_ref=listing.source_ref,
    )


def _pause(listings, tenants, terms) -> None:
    """Сроки удаляемых листингов — на паузу, прежние сроки и платежи — в таблицы; всё пачкой.

    `tenants` (по схеме) и `terms` (по ключу) уже под блокировкой."""
    now = timezone.now()
    refs = {x.featured_payment_ref for x in listings if x.featured_payment_ref}
    known = set(
        FeaturedPayment.objects.filter(payment_ref__in=refs).values_list("payment_ref", flat=True)
    )
    payments, added, changed, paused = {}, [], [], []
    for listing in listings:
        tenant = tenants.get(listing.tenant_schema)
        if tenant is None:  # бизнеса уже нет — сроку не на кого сослаться
            continue
        ref = listing.featured_payment_ref
        unknown = bool(ref) and ref not in known
        if unknown:
            payments[ref] = _old_payment(tenant, listing)
        key = {"listing_kind": listing.listing_kind, "source_ref": listing.source_ref}
        term = terms.get((tenant.pk, *key.values()))
        created = term is None
        if created:
            if not listing.is_featured_now:
                continue
            term = FeaturedTerm(tenant=tenant, **key)
        if created or unknown:
            _adopt(term, listing)
        if term.left is None and (rest := _rest(term, now)):
            term.until, term.left = None, rest
            paused.append(term)
        term.updated_at = now  # `bulk_update` сам его не ставит
        (added if created else changed).append(term)
    FeaturedPayment.objects.bulk_create(payments.values())
    FeaturedTerm.objects.bulk_create(added)
    FeaturedTerm.objects.bulk_update(changed, ["until", "left", "updated_at"])
    for term in paused:
        _journal("featured.paused", term, term.left)


def _show(term, listing, payment_ref: str = "") -> None:
    """Отразить срок на листинге. Стоящий срок портал не показывает."""
    if listing is None:
        return
    listing.featured_until = term.until
    if payment_ref:
        listing.featured_payment_ref = payment_ref
    listing.save(update_fields=["featured_until", "featured_payment_ref", "updated_at"])


def _journal(action: str, term, rest: timedelta, **changes) -> None:
    from apps.audit.services import audit_event

    audit_event(
        action=action,
        resource_type="featured_term",
        resource_id=f"{term.listing_kind}:{term.source_ref}",
        changes={"left_seconds": int(rest.total_seconds()), **changes},
        tenant_schema=term.tenant.schema_name,
    )


def _iso(value) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None
