"""FB-33 31h: адреса фото «богатой страницы» события и тура и фото преподавателя.

Новый внешний адрес — ошибка поля «Ungültige URL.» (как у блоков и баннеров, 29c/30c); уже
сохранённый — остаётся: форма без правок сохраняется, строки можно менять местами. Ничего
сохранённого форма молча не стирает и не подменяет."""

from datetime import timedelta

import pytest
from django.utils import timezone, translation

from apps.events import landing
from apps.events.forms import EventForm, TeacherForm, TourForm
from apps.events.models import Event, Teacher, Tour

pytestmark = pytest.mark.django_db

EXT = "https://fremd.example/alt.jpg"
NEW = "https://fremd.example/neu.jpg"
OWN = "/media/events/foto.jpg"

#: поле формы, ключ `details`, столбец адреса, строка с адресом
CASES = [
    ("hosts_text", "hosts", "photo", "Mara | Leitung | {}"),
    ("testimonials_text", "testimonials", "photo", "Anna | Köln | Toll! | {} | 5"),
    ("before_after_text", "before_after", "before", "{} | | Erholt"),
    ("before_after_text", "before_after", "after", " | {} | Erholt"),
    ("certifications_text", "certifications", "icon", "RYT-500 | Yoga Alliance | {}"),
]
KINDS = ["event", "tour"]


def _obj(kind, details=None, **kw):
    if kind == "tour":
        return Tour.objects.create(title="Reise", slug="reise", details=details or {}, **kw)
    return Event.objects.create(
        title="Retreat", starts_at=timezone.now() + timedelta(days=30), details=details or {}, **kw
    )


def _form(kind, obj=None, **data):
    """Форма как из браузера: все поля с начальными значениями, поверх — правки."""
    cls = TourForm if kind == "tour" else EventForm
    unbound = cls(instance=obj) if obj is not None else cls()
    base = {}
    for name in unbound.fields:
        value = unbound[name].value()
        if value not in (None, False, "", []):
            base[name] = str(value)
    base.update(title="Retreat", **data)
    if kind == "event":
        base.update(starts_at="2099-01-01T10:00", capacity="20", price_eur="0")
    kwargs = {"instance": obj} if obj is not None else {}
    return cls({**base, **data}, **kwargs)


def _record(row):
    return [part.strip() for part in row.split("|")]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(("field", "key", "col", "row"), CASES)
def test_new_external_is_field_error(kind, field, key, col, row):
    form = _form(kind, **{field: row.format(NEW)})
    assert not form.is_valid()
    assert list(form.errors) == [field]
    assert "Ungültige URL." in str(form.errors[field])
    assert NEW in str(form.errors[field])  # какая из строк — видно


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(("field", "key", "col", "row"), CASES)
def test_own_photo_is_saved(kind, field, key, col, row):
    form = _form(kind, **{field: row.format(OWN)})
    assert form.is_valid(), form.errors
    assert form.save().details[key][0][col] == OWN


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(("field", "key", "col", "row"), CASES)
def test_stored_external_survives_resave(kind, field, key, col, row):
    """Форма без правок: сохранённое не стёрто и не изменено."""
    obj = _obj(kind, {key: [_record(row.format(EXT))]})
    before = obj.landing
    form = _form(kind, obj)
    assert form.is_valid(), form.errors
    saved = form.save()
    saved.refresh_from_db()
    assert saved.landing == before
    assert saved.details[key][0][col] == EXT


@pytest.mark.parametrize("kind", KINDS)
def test_stored_external_reordered_twins_and_new_row(kind):
    """Две одинаковые строки, перестановка, правка соседнего текста и своя новая строка."""
    obj = _obj(kind, {"hosts": [["Mara", "Yoga", EXT], ["Mara", "Yoga", EXT], ["Ben", "", ""]]})
    text = f"Ben | |\r\nMara | Yoga | {EXT}\r\nMara Lind | Yoga | {EXT}\r\nIda | | {OWN}"
    form = _form(kind, obj, hosts_text=text)
    assert form.is_valid(), form.errors
    assert [h["photo"] for h in form.save().details["hosts"]] == ["", EXT, EXT, OWN]


@pytest.mark.parametrize("kind", KINDS)
def test_one_new_external_among_stored_refuses_and_writes_nothing(kind):
    obj = _obj(kind, {"hosts": [["Mara", "Yoga", EXT]]})
    form = _form(kind, obj, hosts_text=f"Mara | Yoga | {EXT}\nBen | | {NEW}")
    assert not form.is_valid()
    assert EXT not in str(form.errors["hosts_text"])
    obj.refresh_from_db()
    assert obj.landing["hosts"] == [{"name": "Mara", "role": "Yoga", "photo": EXT}]


def test_stored_address_counts_only_for_its_own_block():
    obj = _obj("event", {"hosts": [["Mara", "Yoga", EXT]]})
    form = _form("event", obj, testimonials_text=f"Anna | Köln | Toll! | {EXT} | 5")
    assert not form.is_valid()
    assert list(form.errors) == ["testimonials_text"]


@pytest.mark.parametrize("kind", KINDS)
def test_stored_separator_in_text_does_not_block_resave(kind):
    """«|» или перевод строки в сохранённом (демо, прежние записи) сдвигает столбцы при показе в
    поле — форма без правок всё равно сохраняется, а не упирается в «Ungültige URL.»."""
    obj = _obj(
        kind,
        {
            "hosts": [{"name": "Mara | Ben", "role": "Yoga", "photo": EXT}],
            "testimonials": [{"name": "A", "text": "Eins\nB | C | D | Zwei", "photo": EXT}],
            "certifications": [{"name": "RYT", "icon": "https://fremd.example/a|b.svg"}],
        },
    )
    form = _form(kind, obj)
    assert form.is_valid(), form.errors


@pytest.mark.parametrize("kind", KINDS)
def test_cabinet_in_other_language_resaves(kind):
    """Кабинет не на немецком (32a): поле показывает немецкую базу, форма без правок проходит и
    адрес базы цел. Адрес, который есть только в переводе, сохранённым больше не считается."""
    obj = _obj(
        kind,
        {"before_after": [[EXT, OWN, "Erholt"]]},
        details_i18n={"ru": {"before_after": [{"before": NEW, "after": "", "text": "Отдых"}]}},
    )
    with translation.override("ru"):
        form = _form(kind, obj)
        assert form.data["before_after_text"] == f"{EXT} | {OWN} | Erholt"
        assert form.is_valid(), form.errors
        assert form.save().details["before_after"] == [
            {"before": EXT, "after": OWN, "text": "Erholt"}
        ]
        form = _form(kind, obj, before_after_text=f"{NEW} | {OWN} | Erholt")
        assert list(form.errors) == ["before_after_text"]


@pytest.mark.parametrize("bad", ["javascript:alert(1)", "//fremd.example/a.jpg", "/media/../x.jpg"])
def test_bad_addresses_refused(bad):
    assert not _form("event", hosts_text=f"Mara | Yoga | {bad}").is_valid()
    assert not TeacherForm({"name": "Mara", "photo_url": bad}).is_valid()


def test_every_photo_column_of_the_schema_is_guarded():
    """Новый столбец адреса в схеме лендинга обязан попасть под правило."""
    columns = {"photo", "icon", "image", "url", "src", "before", "after"}
    expected = {
        fname: tuple(c for c in rec if c in columns)
        for fname, (_key, rec) in landing.LIST_FIELDS.items()
        if rec and columns & set(rec)
    }
    assert landing.PHOTO_COLUMNS == expected


def test_placeholders_do_not_suggest_refused_address():
    for name, field in landing.form_fields().items():
        assert "http" not in str(field.widget.attrs.get("placeholder", "")), name


# --- преподаватель -----------------------------------------------------------


def test_teacher_own_photo_is_saved():
    form = TeacherForm({"name": "Mara", "photo_url": f" {OWN} "})
    assert form.is_valid(), form.errors
    assert form.save().photo_url == OWN


def test_teacher_new_external_is_field_error():
    form = TeacherForm({"name": "Mara", "photo_url": NEW})
    assert not form.is_valid()
    assert form.errors["photo_url"] == ["Ungültige URL."]


def test_teacher_stored_external_survives_and_change_is_refused():
    teacher = Teacher.objects.create(name="Mara", photo_url=EXT)
    form = TeacherForm({"name": "Mara Lind", "photo_url": EXT}, instance=teacher)
    assert form.is_valid(), form.errors
    form.save()
    teacher.refresh_from_db()
    assert (teacher.name, teacher.photo_url) == ("Mara Lind", EXT)
    form = TeacherForm({"name": "Mara", "photo_url": NEW}, instance=teacher)
    assert not form.is_valid()
    teacher.refresh_from_db()
    assert teacher.photo_url == EXT
    form = TeacherForm({"name": "Mara", "photo_url": ""}, instance=teacher)  # убрать можно
    assert form.is_valid() and form.save().photo_url == ""


def test_teacher_too_long_is_error():
    form = TeacherForm({"name": "Mara", "photo_url": "/media/" + "a" * 500})
    assert not form.is_valid() and "photo_url" in form.errors


def test_teacher_field_keeps_place_and_label():
    form = TeacherForm()
    assert list(TeacherForm.Meta.fields).index("photo_url") == 3
    names = [n for n in form.fields if n in TeacherForm.Meta.fields]
    assert names == list(TeacherForm.Meta.fields)
    assert str(form.fields["photo_url"].label) == "Foto-URL"
    assert form.fields["photo_url"].widget.input_type == "text"  # `url` не пустил бы `/media/…`
