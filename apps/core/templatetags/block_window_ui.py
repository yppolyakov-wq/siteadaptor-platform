"""FB-33 M3-5a: окно блока в шаблонах — форма, которую применяют кнопки вкладок, и контракт
полей вкладки «Texte» (`apps/core/block_window.py`)."""

from django import template

from apps.core import block_window

register = template.Library()


@register.filter
def bw_field(field, selected):
    """{max, max_hint, example, hint, described} поля формы «fields»."""
    return block_window.field_meta(selected, field)


@register.filter
def bw_apply_form(window, read_only=False):
    """{part, form, name, value} — кнопки вкладок применяют эту форму; None — ссылки (и в
    «Nur ansehen», ревью M6e2 F3: кнопка в выключенном fieldset мертва)."""
    return None if read_only else block_window.apply_form(window)


@register.filter
def bw_link_hint(window, read_only=False):
    """Вкладки-ссылки, а у открытой — форма с «Übernehmen»: подсказка до перехода (в «Nur
    ansehen» применять нечего — подсказки нет)."""
    return False if read_only else block_window.link_hint(window)
