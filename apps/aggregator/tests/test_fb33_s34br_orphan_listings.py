"""FB-33 34-BR (решение владельца 2026-12-25): список листингов портала, чьего бизнеса больше нет.

Команда только читает: удаление — отдельным решением владельца."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.aggregator.models import AggregatorListing
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


def _listing(schema, ref, **kw):
    title = {"de": kw.pop("title", "Zimmer")}
    return AggregatorListing.objects.create(
        tenant_schema=schema,
        tenant_slug=schema,
        business_name="Hof",
        listing_kind="stay",
        source_ref=ref,
        detail_url=f"https://{schema}.example.de/u/{ref}/",
        title=title,
        **kw,
    )


def _run(*args):
    out = StringIO()
    call_command("orphan_listings", *args, stdout=out)
    return out.getvalue()


def test_lists_only_listings_without_a_business():
    alive = TenantFactory(is_active=False)  # закрытый бизнес в базе есть
    _listing(alive.schema_name, "1", title="Lebt")
    _listing("weg_eins", "2", title="Alt\nZeile")
    until = timezone.now() + timedelta(days=5)
    _listing("weg_zwei", "3", title="Bezahlt", featured_until=until)
    _listing("weg_zwei", "4", title="Vorbei", featured_until=timezone.now() - timedelta(days=5))
    text = _run()
    assert "Lebt" not in text and alive.schema_name not in text
    [old] = [line for line in text.splitlines() if "Alt Zeile" in line]
    assert "weg_eins" in old and "stay" in old and "https://weg_eins.example.de/u/2/" in old
    paid = [line for line in text.splitlines() if f"{timezone.localtime(until):%d.%m.%Y}" in line]
    assert len(paid) == 1 and "Bezahlt" in paid[0]
    assert text.splitlines()[-1] == "Итого: 3 (бизнесов: 2, с идущим оплаченным сроком: 1)"


def test_reads_only_and_has_no_switch_to_delete():
    _listing("weg", "1")
    with CaptureQueriesContext(
        connection,
    ) as seen:
        _run()
    assert seen.captured_queries
    assert all(q["sql"].lstrip().upper().startswith("SELECT") for q in seen.captured_queries)
    assert AggregatorListing.objects.count() == 1
    for switch in ("--apply", "--delete"):
        with pytest.raises(CommandError):
            _run(switch)


def test_nothing_found():
    assert _run().strip() == "Итого: 0 (бизнесов: 0, с идущим оплаченным сроком: 0)"
