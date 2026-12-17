"""Отсчёт акций на витрине (FB-33 29e): срок без JS и формы единиц для reduced-motion.

`cd_deadline` — срок «bis …» в разметке без JS: год только если он не текущий (вопрос 7б плана стопки 29).
`cd_plural_labels` — формы `ngettext` единиц отсчёта по образцам 1/2/5; браузер выбирает образец по
категории `Intl.PluralRules` (one → 1, few → 2, many/other → 5) — скрипт `templates/storefront/_base.html`.
"""

from __future__ import annotations

from django import template
from django.template.defaultfilters import date as date_filter
from django.utils import timezone
from django.utils.translation import ngettext

register = template.Library()

#: Образцы чисел, чьи формы `ngettext` покрывают категории CLDR de/en/tr/ru/uk для целых.
PLURAL_SAMPLES = (1, 2, 5)


@register.filter(expects_localtime=True)
def cd_deadline(value):
    if not value:
        return ""
    fmt = "d.m. H:i" if value.year == timezone.localtime(timezone.now()).year else "d.m.Y H:i"
    return date_filter(value, fmt)


@register.simple_tag
def cd_plural_labels():
    return {
        "d": {str(n): ngettext("%(n)s Tag", "%(n)s Tage", n) for n in PLURAL_SAMPLES},
        "h": {str(n): ngettext("%(n)s Stunde", "%(n)s Stunden", n) for n in PLURAL_SAMPLES},
        "m": {str(n): ngettext("%(n)s Minute", "%(n)s Minuten", n) for n in PLURAL_SAMPLES},
    }
