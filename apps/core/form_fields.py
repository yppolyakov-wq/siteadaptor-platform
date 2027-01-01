"""KA-M2: денежное поле, которое понимает «12,50» на любом языке кабинета.

`type="text" inputmode="decimal"` вместо `type="number"`: числовое поле браузера с немецкой
запятой отдаёт пустую строку (iOS, Telegram), и цена молча терялась. Атрибутов `pattern`/
`required` не ставим: недопустимое скрытое поле во вкладке молча отменяет отправку формы в
Chrome (класс X6-6) — проверку делает сервер."""

from __future__ import annotations

from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.utils import formats, timezone
from django.utils.translation import gettext_lazy as _

from .money import parse_money

DATETIME_LOCAL_FMT = "%Y-%m-%dT%H:%M"

#: Отказ сохранить: значение изменилось, пока страница была открыта. Свежее уже в поле, поэтому
#: 34f: «проверьте значение», а не «перезагрузите» — перезагрузка шлёт прежний POST ещё раз.
RELOAD = _("Die Änderung wurde nicht gespeichert. Bitte den Wert prüfen und noch einmal speichern.")


def format_money(value) -> str:
    """Значение для поля: Decimal → по локали («12,50» в de), строка — как ввёл человек."""
    if value is None or value == "":
        return ""
    if isinstance(value, Decimal | int | float) and not isinstance(value, bool):
        return formats.number_format(Decimal(str(value)), 2, use_l10n=True, force_grouping=False)
    return str(value)


class MoneyInput(forms.TextInput):
    def __init__(self, attrs=None):
        base = {"inputmode": "decimal", "autocomplete": "off"}
        super().__init__({**base, **(attrs or {})})

    def format_value(self, value):
        text = format_money(value)
        return text or None


class MoneyField(forms.DecimalField):
    widget = MoneyInput

    def to_python(self, value):
        if value in self.empty_values:
            return None
        try:
            parsed = parse_money(value)
        except ValueError:
            raise ValidationError(self.error_messages["invalid"], code="invalid") from None
        if parsed is None:
            return None
        return parsed

    def widget_attrs(self, widget):
        # step/min/max — только для числового поля; у текстового они бессмысленны.
        return forms.Field.widget_attrs(self, widget)


def as_shown(value) -> str:
    """Значение так, как его несёт поле формы (время — местное, до минуты)."""
    if value is None:
        return ""
    if hasattr(value, "strftime"):
        local = timezone.localtime(value) if timezone.is_aware(value) else value
        return local.strftime(DATETIME_LOCAL_FMT)
    return str(value)


def resolve_shared(typed, opened: str | None, current):
    """FB-33 33h, 33h2: поле, которое кроме владельца пишут продажи → (значение, отказ).

    Владелец его не менял — остаётся `current` (база, со всеми продажами); меняли оба — отказ.
    `opened` — отметка страницы, None — её нет (страница открыта до выкладки): расхождение с базой
    тоже отказ. `current` читать под блокировкой строки."""
    fresh, shown = as_shown(current), as_shown(typed)
    if shown in (fresh, opened):
        return current, False
    return typed, opened != fresh


class SharedFieldsMixin:
    """Форма, открытая до продажи, не откатывает её: страница несёт отметки `opened_<поле>`
    (`opened_marks` в шаблоне), `clean` формы зовёт `keep_fresh`."""

    SHARED_FIELDS: tuple[str, ...] = ()
    RELOAD = RELOAD

    def opened_marks(self) -> list[tuple[str, str]]:
        """Скрытые поля страницы правки. После ошибки отметка — прежняя: иначе второй Save
        счёл бы правку владельца нетронутой."""
        if self.instance._state.adding:
            return []
        marks = []
        for name in self.SHARED_FIELDS:
            key = f"opened_{name}"
            if self.is_bound and key in self.data:
                marks.append((key, self.data[key]))
            elif not self.is_bound:
                marks.append((key, as_shown(getattr(self.instance, name))))
        return marks

    def keep_fresh(self, cleaned) -> None:
        """Отказ ставит в поле свежее значение и новую отметку — повтор уже осознанный.

        Звать до `_post_clean`: в `instance` ещё строка базы, вьюха читает её под блокировкой."""
        if self.instance._state.adding:
            return
        for name in self.SHARED_FIELDS:
            if name not in cleaned:  # ошибка самого поля
                continue
            current = getattr(self.instance, name)
            if name not in self.data:
                cleaned[name] = current
                continue
            opened = self.data.get(f"opened_{name}")
            cleaned[name], refused = resolve_shared(cleaned[name], opened, current)
            if refused:
                self.data = self.data.copy()
                self.data[name] = self.data[f"opened_{name}"] = as_shown(current)
                self.add_error(name, self.RELOAD)
