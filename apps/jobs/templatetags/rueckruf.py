"""FB-33 21c1: модель блока «Rückruf» для шаблона `sections/_block_rueckruf.html`."""

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def rueckruf_state(context, block_id=""):
    """`{% rueckruf_state block_id as rr %}` — якорь, id полей, потолки и итог прошлой
    отправки (`apps/jobs/public_views.py::rueckruf_state`). Без запроса — пустая модель.

    FB-33 21c2: `rr.show` — рисовать ли форму. Нет — при выключенном модуле заявок (приёмник
    ответил бы 404) и при повторе того же блока в одном ответе (блок без id дважды: id полей
    повторились бы). В предпросмотре (Студия, «Vorschau» окна) итог отправки не читается:
    кука одноразовая, её показ — только настоящей витрине."""
    from apps.core import modules
    from apps.jobs import public_views

    request = context.get("request")
    if request is None:
        from django.http import HttpRequest

        request = HttpRequest()
    preview = bool(context.get("is_preview")) or request.GET.get("preview") == "1"
    state = public_views.rueckruf_state(request, block_id, flash=not preview)
    tenant = getattr(request, "tenant", None)
    state["show"] = tenant is not None and modules.is_module_active(tenant, "jobs")
    if state["show"]:
        seen = getattr(request, "_rueckruf_drawn", None)
        if seen is None:
            seen = request._rueckruf_drawn = set()
        if state["bid"] in seen:
            state["show"] = False
        seen.add(state["bid"])
    return state
