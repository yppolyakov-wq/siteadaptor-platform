"""FB-34.13: данные блока «Wochenplan» для шаблона `sections/_block_week_plan.html`."""

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def week_plan_grid(context, data):
    """`{% week_plan_grid block as wp %}` — сетка или пусто (каталог выключен, товаров нет)."""
    from apps.catalog import week_plan
    from apps.core import modules

    tenant = getattr(context.get("request"), "tenant", None)
    if tenant is None or not modules.is_module_active(tenant, "catalog"):
        return {}
    return week_plan.grid(tenant, data if isinstance(data, dict) else {})
