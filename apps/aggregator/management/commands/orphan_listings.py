"""FB-33 34-BR: `manage.py orphan_listings` — листинги портала, чьего бизнеса в базе больше нет.

Только чтение: ничего не удаляет и ключа удаления не имеет (решение владельца 2026-12-25). Новых таких
листингов не бывает — `billing.featured_terms.forget` уносит их вместе с бизнесом (34c2)."""

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.aggregator.models import AggregatorListing
from apps.support.services import one_line
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = "List portal listings whose business no longer exists (read-only)."

    def handle(self, *args, **opts):
        now, total, paid, schemas = timezone.now(), 0, 0, set()
        rows = (
            AggregatorListing.objects.exclude(
                tenant_schema__in=Tenant.objects.values("schema_name")
            )
            .order_by("tenant_schema", "listing_kind", "source_ref")
            .values_list("tenant_schema", "listing_kind", "title", "detail_url", "featured_until")
        )
        for schema, kind, title, url, until in rows:
            running = until is not None and until > now
            text = next((v for v in (title or {}).values() if v), "—")
            term = (
                f"оплачено до {timezone.localtime(until):%d.%m.%Y}"
                if running
                else "без оплаченного срока"
            )
            self.stdout.write(f"{schema} | {kind} | {one_line(text)} | {url} | {term}")
            total, paid = total + 1, paid + running
            schemas.add(schema)
        self.stdout.write(
            f"Итого: {total} (бизнесов: {len(schemas)}, с идущим оплаченным сроком: {paid})"
        )
