"""FB-34.50.40: где после обновления закроется запись через сайт — ТОЛЬКО ЧТЕНИЕ.

    python manage.py booking_online_report [--tenant <schema>] [--json] [--with-demo]

До .40 сайт предлагал и мастеров без отметки «Online buchbar» («wer zuerst frei ist»); теперь —
только с отметкой. Отчёт показывает услуги, которые совсем перестанут записывать через сайт
(«zu»), и услуги, где мастеров станет меньше («weniger»). Запускается ДО обновления сервера, на
прежнем коде: поэтому правило посчитано здесь по полям моделей, без `availability.providers`."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError
from django_tenants.utils import schema_context

from apps.tenants.models import Tenant


def report_for(tenant) -> dict | None:
    """Строка отчёта или None, если у бизнеса ничего не меняется. Зовётся внутри его схемы."""
    from apps.booking.models import Resource, Service
    from apps.core import modules

    active = {r.pk: r for r in Resource.objects.filter(is_active=True).order_by("name")}
    if all(r.bookable_online for r in active.values()):
        return None
    closed, fewer = [], []
    for service in Service.objects.filter(is_active=True).prefetch_related("resources"):
        chosen = [r.pk for r in service.resources.all()]
        # мастера не выбраны — услугу оказывают все; выбраны — только работающие из них
        pool = [active[pk] for pk in chosen if pk in active] if chosen else list(active.values())
        hidden = [r.name for r in pool if not r.bookable_online]
        if hidden:
            row = {"service": service.name, "not_online": hidden}
            (closed if len(hidden) == len(pool) else fewer).append(row)
    if not closed and not fewer:
        return None
    return {
        "schema": tenant.schema_name,
        "name": tenant.name,
        "demo": bool(tenant.is_demo),
        "booking_on": modules.is_module_active(tenant, "booking"),
        "closed": closed,
        "fewer": fewer,
    }


class Command(BaseCommand):
    help = "Услуги, где без «Online buchbar» закроется запись через сайт (только чтение)."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", help="одна схема")
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--with-demo", action="store_true", help="включить демо-бизнесы")

    def handle(self, *args, **opts):
        tenants = Tenant.objects.exclude(schema_name="public").order_by("schema_name")
        if opts.get("tenant"):
            tenants = tenants.filter(schema_name=opts["tenant"])
        if not opts.get("with_demo"):
            tenants = tenants.filter(is_demo=False)
        rows, failed, checked = [], [], 0
        for tenant in tenants:
            checked += 1
            try:
                with schema_context(tenant.schema_name):
                    row = report_for(tenant)
            except Exception as exc:  # noqa: BLE001 — одна сломанная схема не прячет остальные
                failed.append({"schema": tenant.schema_name, "error": type(exc).__name__})
                continue
            if row:
                rows.append(row)
        if opts.get("json"):
            data = {"checked": checked, "rows": rows, "failed": failed}
            self.stdout.write(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            self._print(rows, checked)
        if failed:
            names = ", ".join(f"{f['schema']} ({f['error']})" for f in failed)
            raise CommandError(f"Не проверены: {names}")

    def _print(self, rows, checked):
        for row in rows:
            off = "" if row["booking_on"] else " — модуль записи выключен"
            self.stdout.write(f"{row['schema']} · {row['name']}{off}")
            for mark, key in (("ЗАКРОЕТСЯ", "closed"), ("меньше мастеров", "fewer")):
                for item in row[key]:
                    names = ", ".join(item["not_online"])
                    self.stdout.write(f"   {mark}: {item['service']} (без отметки: {names})")
        closed = sum(len(r["closed"]) for r in rows if r["booking_on"])
        self.stdout.write(
            f"\nПроверено бизнесов: {checked}; затронуто: {len(rows)}; "
            f"услуг, где запись через сайт закроется: {closed}. Ничего не изменено. "
            "Вернуть запись — отметка «Online buchbar» у мастера в кабинете."
        )
