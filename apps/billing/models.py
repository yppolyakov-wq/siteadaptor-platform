"""Биллинг — модели (SHARED, public): Nutzungsgebühr и оплаченное продвижение листингов (34c1).

Статус подписки живёт на Tenant (см. state_machine). `UsageFeeRecord` — журнал помесячной
платы за пользование системой (вариант B, P2.5-fee): по одной записи на
(tenant, период) — это и идемпотентность beat'а (месяц выставляется один раз),
и аудит-след того, что мы начислили продавцу.
"""

from datetime import timedelta

from django.db import models


class UsageFeeRecord(models.Model):
    tenant = models.ForeignKey(
        "tenants.Tenant", on_delete=models.CASCADE, related_name="usage_fees"
    )
    period = models.CharField(max_length=7)  # "YYYY-MM"
    gmv_cents = models.PositiveIntegerField(default=0)  # оборот за период (брутто)
    fee_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    fee_cents = models.PositiveIntegerField(default=0)
    stripe_invoice_item_id = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-period"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "period"], name="usagefee_tenant_period_uniq"
            ),
        ]

    def __str__(self):
        return f"{self.tenant_id} {self.period}: {self.fee_cents}c"


class FeaturedPayment(models.Model):
    """FB-33 34c1: учтённый платёж за продвижение листинга — один раз навсегда.

    Повтор узнаётся по `payment_ref`, где бы сейчас ни жил срок (`FeaturedTerm`), и служит следом для
    споров. Пишет только `featured_terms`. Имён и адресов здесь нет; строка уходит вместе с бизнесом.
    """

    tenant = models.ForeignKey(
        "tenants.Tenant", on_delete=models.CASCADE, related_name="featured_payments"
    )
    payment_ref = models.CharField(max_length=255, unique=True)  # payment_intent Stripe
    #: None — платёж учтён до 34c1, срок стоял только на листинге: число дней не записано.
    days = models.PositiveSmallIntegerField(null=True, blank=True)
    # За какой листинг заплачено; срок мог потом переехать на другой ключ.
    listing_kind = models.CharField(max_length=20)
    source_ref = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.tenant_id} {self.listing_kind}:{self.source_ref} +{self.days}"


class FeaturedTerm(models.Model):
    """FB-33 34c1: оплаченный срок продвижения одного листинга.

    Идёт — задан `until`; стоит (листинга нет в портале) — задан `left`, сколько осталось.
    `AggregatorListing.featured_until` — отражение для сортировки портала. Пишет только `featured_terms`.
    """

    tenant = models.ForeignKey(
        "tenants.Tenant", on_delete=models.CASCADE, related_name="featured_terms"
    )
    listing_kind = models.CharField(max_length=20)
    source_ref = models.CharField(max_length=64)
    until = models.DateTimeField(null=True, blank=True)
    left = models.DurationField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "listing_kind", "source_ref"], name="featuredterm_key_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(until__isnull=True) | models.Q(left__isnull=True),
                name="featuredterm_runs_or_waits",
            ),
            models.CheckConstraint(
                condition=models.Q(left__isnull=True) | models.Q(left__gte=timedelta(0)),
                name="featuredterm_left_not_negative",
            ),
        ]

    def __str__(self):
        return f"{self.tenant_id} {self.listing_kind}:{self.source_ref}"
