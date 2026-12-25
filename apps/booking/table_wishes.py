"""FB-34.20.4: пожелания к столу кнопками — складываются в примечание к брони.

В базу уходит немецкий текст (его читает хозяин), гость видит свой язык. Неизвестные ключи из
формы молча не пишем: список закрытый."""

from django.utils import translation
from django.utils.translation import gettext_lazy as _

WISHES = (
    ("kinderstuhl", _("Kinderstuhl")),
    ("hund", _("Hund kommt mit")),
    ("rollstuhl", _("Platz für Rollstuhl")),
    ("geburtstag", _("Geburtstag")),
)

NOTE_MAX = 2000


def note_with_wishes(keys, note: str) -> str:
    """«Kinderstuhl, Geburtstag» первой строкой примечания, текст гостя — под ней."""
    chosen = set(keys)
    with translation.override("de"):
        line = ", ".join(str(label) for key, label in WISHES if key in chosen)
    return "\n".join(part for part in (line, (note or "").strip()) if part)[:NOTE_MAX]
