"""FB-33 21c1: модель блока «Rückruf» для шаблона `sections/_block_rueckruf.html`."""

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def rueckruf_state(context, block_id=""):
    """`{% rueckruf_state block_id as rr %}` — якорь, id полей, потолки и итог прошлой
    отправки (`apps/jobs/public_views.py::rueckruf_state`). Без запроса — пустая модель."""
    from apps.jobs import public_views

    request = context.get("request")
    if request is None:
        from django.http import HttpRequest

        request = HttpRequest()
    return public_views.rueckruf_state(request, block_id)
