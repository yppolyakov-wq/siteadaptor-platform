"""FB-34.12: почему заказ не принят — один текст на причину для корзины и покупки по акции."""

from __future__ import annotations

from django.utils.translation import gettext as _

from . import preorder


def text(exc, *, secret: bool = False) -> str:
    """Текст отказа `services.OutOfStock` и его видов. `secret` — не называть товар
    (акция-сюрприз)."""
    title = "" if secret else exc.title
    if getattr(exc, "first_day", None):  # срок заказа не соблюдён
        return preorder.first_day_text(title, exc.first_day)
    limit = getattr(exc, "text_limit", None)
    if limit is not None:  # FB-34.14: надпись больше не подходит
        if limit:
            said = _("Die Aufschrift für „%(item)s“ ist zu lang: höchstens %(n)s Zeichen.")
        else:
            said = _("„%(item)s“ gibt es nicht mehr mit Aufschrift.")
        again = _("Bitte entfernen Sie den Artikel und legen Sie ihn neu in den Warenkorb.")
        return f"{said % {'item': exc.title, 'n': limit}} {again}"
    if getattr(exc, "days", ""):  # KA-12 GA-9: Tageskarte — блюдо не в день выдачи
        if not title:
            return _("Das gibt es nur %(days)s.") % {"days": exc.days}
        return _("„%(item)s“ gibt es nur %(days)s.") % {"item": title, "days": exc.days}
    if not title:
        return _("Leider ausverkauft.")
    if getattr(exc, "sold_out_today", False):
        return _("„%(item)s“ ist heute ausverkauft.") % {"item": title}
    return _("Sorry, “%(item)s” is no longer available in this quantity.") % {"item": title}
