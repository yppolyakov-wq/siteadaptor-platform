"""Редактор блоков «богатой страницы» — общий для события и тура (MT-1).

`Event.details` и `Tour.details` — одна и та же схема (`apps/events/details.py`),
поэтому и редактор один: поля формы, заполнение начальных значений и сборка
нормализованного словаря живут здесь, а формы просто подмешивают их.

Поля добавляются в `__init__` формы (`fields.update`), а не объявляются в классе:
для ModelForm объявленные поля и так рендерятся ПОСЛЕ модельных, а блоки лендинга
идут последними — порядок формы события остаётся прежним.
"""

import hashlib
import json

from django import forms
from django.utils.translation import gettext_lazy as _

from . import details as details_mod

# form-field → (details-key, record-keys | None). None = простой список строк.
LIST_FIELDS = {
    "for_whom_text": ("for_whom", None),
    "accommodation_text": ("accommodation", None),
    "price_includes_text": ("price_includes", None),
    "price_excludes_text": ("price_excludes", None),
    "bring_text": ("bring", None),
    "includes_text": ("includes", ("title", "text")),
    "hosts_text": ("hosts", ("name", "role", "photo")),
    "testimonials_text": ("testimonials", ("name", "city", "text", "photo", "rating")),
    "before_after_text": ("before_after", ("before", "after", "text")),
    "certifications_text": ("certifications", ("name", "issuer", "icon")),
}
SCALAR_FIELDS = ("promise", "idea", "venue", "food", "price_note")
#: FB-33 31h: поле формы → столбцы с адресом картинки (`check_photos`); новый столбец адреса — сюда
PHOTO_COLUMNS = {
    "hosts_text": ("photo",),
    "testimonials_text": ("photo",),
    "before_after_text": ("before", "after"),
    "certifications_text": ("icon",),
}
#: сколько знаков отклонённого адреса показать в ошибке поля
_URL_SHOWN = 200


def _ta(rows=3, ph=""):
    return forms.Textarea(attrs={"rows": rows, "placeholder": ph})


def form_fields() -> dict:
    """Свежий набор полей редактора (по экземпляру на форму — поля stateful)."""
    return {
        "promise": forms.CharField(required=False, label=_("Kurzversprechen (Hero)")),
        "for_whom_text": forms.CharField(
            required=False, widget=_ta(4), label=_("Für wen (eine Zeile pro Punkt)")
        ),
        "idea": forms.CharField(required=False, widget=_ta(3), label=_("Idee / Atmosphäre")),
        "includes_text": forms.CharField(
            required=False,
            widget=_ta(5, _("Yoga | Sanfte Praxis morgens & abends")),
            label=_("Was ist dabei (Titel | Text)"),
        ),
        "venue": forms.CharField(required=False, widget=_ta(3), label=_("Ort / Veranstaltungsort")),
        "accommodation_text": forms.CharField(
            required=False, widget=_ta(4), label=_("Unterkunft (eine Zeile pro Punkt)")
        ),
        "food": forms.CharField(required=False, widget=_ta(3), label=_("Verpflegung")),
        "hosts_text": forms.CharField(
            required=False,
            widget=_ta(3, "Mara Lind | Yogalehrerin | /media/…/foto.jpg"),
            label=_("Leitung (Name | Rolle | Foto-URL)"),
        ),
        "price_includes_text": forms.CharField(
            required=False, widget=_ta(4), label=_("Im Preis enthalten (eine Zeile pro Punkt)")
        ),
        "price_excludes_text": forms.CharField(
            required=False, widget=_ta(3), label=_("Nicht enthalten (eine Zeile pro Punkt)")
        ),
        "price_note": forms.CharField(
            required=False, label=_("Preis-Hinweis (Frühbucher, Varianten …)")
        ),
        "bring_text": forms.CharField(
            required=False, widget=_ta(4), label=_("Mitbringen (eine Zeile pro Punkt)")
        ),
        "testimonials_text": forms.CharField(
            required=False,
            widget=_ta(4, "Johanna | Köln | Hat mich geerdet. | /media/…/foto.jpg | 5"),
            label=_("Stimmen (Name | Stadt | Text | Foto-URL | Sterne 1–5)"),
        ),
        "before_after_text": forms.CharField(
            required=False,
            widget=_ta(3, "/media/…/vorher.jpg | /media/…/nachher.jpg | 3 Tage Detox"),
            label=_("Vorher/Nachher (Vorher-URL | Nachher-URL | Text)"),
        ),
        "certifications_text": forms.CharField(
            required=False,
            widget=_ta(3, "Yoga Alliance RYT-500 | Yoga Alliance | /media/…/logo.svg"),
            label=_("Zertifikate / Auszeichnungen (Name | Aussteller | Logo-URL)"),
        ),
    }


def fill_initial(form, obj) -> None:
    """Начальные значения полей — из немецкой БАЗЫ записи (FB-33 32a). Не из `obj.landing`: там поверх
    базы лежит перевод языка кабинета, и сохранение без правок записало бы его в `details`."""
    base = details_mod.normalize(obj.details)
    for key in SCALAR_FIELDS:
        form.fields[key].initial = base.get(key, "")
    for fname, (key, rec) in LIST_FIELDS.items():
        form.fields[fname].initial = (
            details_mod.records_to_text(base.get(key), rec)
            if rec
            else details_mod.list_to_text(base.get(key))
        )


def _photo_addresses(value, rec, columns) -> list[str]:
    """Непустые адреса столбцов `columns` в записях блока (list[dict] или строки поля)."""
    rows = details_mod._records(value, rec)
    return [row[col] for row in rows for col in columns if row[col]]


def check_photos(form) -> None:
    """FB-33 31h: новый адрес картинки — только свои медиа (`siteconfig.keep_photo_url`), иначе
    ошибка поля. У строк нет id, поэтому «без изменений» = адрес есть среди сохранённых ТОГО ЖЕ
    блока этой записи (перестановка и правка текста рядом — не новый адрес). Сохранённое — и как
    в базе, и как его показало поле (`fill_initial`: «|» и перевод строки в тексте сдвигают
    столбцы) — форма без правок не упирается в ошибку. Данные не меняются: отказ — до записи."""
    from apps.tenants import siteconfig

    stored = details_mod.normalize(getattr(form.instance, "details", None))
    for fname, columns in PHOTO_COLUMNS.items():
        key, rec = LIST_FIELDS[fname]
        sent = _photo_addresses((form.cleaned_data.get(fname) or "").splitlines(), rec, columns)
        if not sent:
            continue
        as_text = details_mod.records_to_text(stored[key], rec).splitlines()
        known = set(_photo_addresses(stored[key], rec, columns))
        known.update(_photo_addresses(as_text, rec, columns))
        for url in dict.fromkeys(sent):
            _url, refused = siteconfig.keep_photo_url(url, url if url in known else "")
            if refused:  # адрес в сообщении: в поле много строк
                form.add_error(fname, f"{siteconfig.photo_url_note()} {url[:_URL_SHOWN]}")


def collect(cleaned_data: dict) -> dict:
    """Собрать нормализованный `details` из очищенных данных формы."""
    raw = {key: cleaned_data.get(key, "") for key in SCALAR_FIELDS}
    for fname, (key, _rec) in LIST_FIELDS.items():
        raw[key] = (cleaned_data.get(fname) or "").splitlines()
    return details_mod.normalize(raw)


def apply(obj, kind: str, cleaned_data: dict) -> None:
    """Блоки формы — в `obj.details` (без `save`). Свои вопросы FAQ форма здесь не пишет
    (FB-33 M2b-2b, ревью): они остаются, как у объекта (свежие — `object_faq.lock_fresh`
    до записи формы), а правка пар полей идёт отдельно `object_faq.save_from_form` — под
    блокировкой и со сверкой отпечатка."""
    new = collect(cleaned_data)
    old = obj.details if isinstance(obj.details, dict) else {}
    new.update(faq=old.get("faq") or [])  # прежние вопросы — их меняет только `object_faq`
    obj.details = new


def fingerprint(obj) -> str:
    """FB-33 стопка 14 E4: отпечаток `details` объекта БЕЗ своих вопросов (`faq` — свой
    отпечаток `object_faq.fingerprint`). Форма несёт его скрытым `details_base`; запись формы
    сверяет его под блокировкой строки (`events/views.py::_save_form_fresh`). Не словарь — как `{}`."""
    raw = obj.details if isinstance(obj.details, dict) else {}
    return _digest({k: v for k, v in raw.items() if k != "faq"})


def route_fingerprint(obj) -> str:
    """FB-33 стопка 20 E2: отпечаток маршрута тура (`itinerary` как хранится). Форма несёт его
    скрытым `itinerary_base`; запись формы с маршрутом сверяет его под той же блокировкой, что
    и `details_base` (`events/views.py::_save_form_fresh`)."""
    return _digest(getattr(obj, "itinerary", None))


def _digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()
