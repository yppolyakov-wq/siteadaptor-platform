"""FB-34.13: данные блока «Wochenplan» для шаблона `sections/_block_week_plan.html`."""

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def week_plan_grid(context, data):
    """`{% week_plan_grid block as wp %}` — сетка или пусто (товаров со своими днями нет)."""
    from apps.catalog import week_plan

    tenant = getattr(context.get("request"), "tenant", None)
    if tenant is None:
        return {}
    return week_plan.grid(tenant, data if isinstance(data, dict) else {})
