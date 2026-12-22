"""FB-33 32a: форма события и тура заполняется немецкой БАЗОЙ, а не переводом.

До среза `landing.fill_initial` брал `obj.landing` — базу с оверлеем языка кабинета: «Speichern»
без правок на ru/en записывал перевод в `details`, и немецкий посетитель видел чужой язык.
Здесь — настоящий круг GET → POST через вьюхи, адреса картинок «до/после» мимо оверлея и отчёт
`details_base_report` (только чтение, без содержимого записей в выводе)."""

import copy
import re
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import translation

from apps.core import i18n_json
from apps.core.tests.form_post import form_post
from apps.events import details as details_mod
from apps.events import views
from apps.events.models import Event, Tour
from apps.events.tests.test_tours import _cab
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KINDS = ("event", "tour")
PHOTO = "/media/e/a.jpg"
BASE = {
    "promise": "Ankommen",
    "idea": "Ruhe im Wald",
    "venue": "Haus am See",
    "food": "Vegetarisch",
    "price_note": "Frühbucher bis Mai",
    "for_whom": ["Anfänger", "Paare"],
    "bring": ["Matte", "Decke"],
    "includes": [{"title": "Morgenkreis", "text": "Sanfte Praxis"}],
    "hosts": [{"name": "Mara", "role": "Leitung", "photo": PHOTO}],
    "testimonials": [
        {"name": "Anna", "city": "Köln", "text": "Hat geerdet", "photo": PHOTO, "rating": "5"}
    ],
    "before_after": [{"before": "/media/v.jpg", "after": "/media/n.jpg", "text": "Erholt"}],
    "certifications": [{"name": "RYT", "issuer": "Verband", "icon": "/media/l.svg"}],
    "faq": [{"q": "Parken?", "a": "Ja."}],
}
OVERLAYS = {
    "ru": {
        "promise": "Приезжайте",
        "idea": "Тишина в лесу",
        "venue": "Дом у озера",
        "for_whom": ["Новичкам", ""],
        "bring": ["Коврик", ""],
        "includes": [{"title": "Утренний круг", "text": "Мягкая практика"}],
        "hosts": [{"name": "Мара", "role": "Ведущая", "photo": ""}],
        "testimonials": [{"name": "Анна", "city": "Кёльн", "text": "Помогло", "photo": ""}],
        # адреса в оверлее — так их мог записать переводчик до 32a
        "before_after": [{"before": "/media/ru1.jpg", "after": "/media/ru2.jpg", "text": "Отдых"}],
    },
    "en": {
        "promise": "Arrive",
        "idea": "Quiet in the forest",
        "venue": "House by the lake",
        "bring": ["Mat", ""],
        "hosts": [{"name": "Mara", "role": "Host", "photo": ""}],
        "before_after": [{"before": "", "after": "", "text": "Rested"}],
    },
}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _make(kind, details=None, i18n=None, title="Geheimer Titel"):
    values = {
        "title": title,
        "details": copy.deepcopy(BASE if details is None else details),
        "details_i18n": copy.deepcopy(OVERLAYS if i18n is None else i18n),
    }
    if kind == "event":
        return Event.objects.create(starts_at="2030-01-01T10:00:00Z", **values)
    return Tour.objects.create(slug=f"geheimer-slug-{Tour.objects.count()}", **values)


def _view(kind):
    return views.event_edit if kind == "event" else views.tour_edit


def _open(kind, obj) -> dict:
    """Поля формы записи так, как их пришлёт браузер."""
    resp = _view(kind)(_cab(), pk=obj.pk)
    assert resp.status_code == 200
    forms = re.findall(r"<form\b.*?</form>", resp.content.decode(), re.S)
    (page,) = [f for f in forms if 'name="details_base"' in f]
    data, _parser = form_post(re.sub(r"<form\b[^>]*>", '<form id="f">', page, count=1), "f")
    # пустой `<select multiple>` браузер не шлёт — помощник отдаёт его как None
    return {name: values for name, values in data.items() if values != [None]}


def _merged(lang) -> dict:
    """Что записала бы форма до 32a: база с наложенным переводом."""
    base = details_mod.normalize(BASE)
    return i18n_json.overlay_json(base, OVERLAYS, lang)


# --- форма --------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("lang", ["de", "ru", "en"])
def test_resave_without_edits_keeps_base_and_overlay(kind, lang):
    obj = _make(kind)
    with translation.override(lang):
        data = _open(kind, obj)
        resp = _view(kind)(_cab(method="post", data=data), pk=obj.pk)
    assert resp.status_code == 302
    obj.refresh_from_db()
    assert details_mod.normalize(obj.details) == details_mod.normalize(BASE)
    assert obj.details_i18n == OVERLAYS


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("lang", ["ru", "en"])
def test_fields_show_the_german_base(kind, lang):
    obj = _make(kind)
    with translation.override(lang):
        data = _open(kind, obj)
    assert data["promise"] == ["Ankommen"]
    assert data["bring_text"][0].split() == ["Matte", "Decke"]
    assert "Mara | Leitung" in data["hosts_text"][0]
    assert "/media/v.jpg | /media/n.jpg | Erholt" in data["before_after_text"][0]


@pytest.mark.parametrize("kind", KINDS)
def test_storefront_still_gets_the_translation(kind):
    """`landing` не тронут: витрина и `memo.py` показывают перевод."""
    obj = _make(kind)
    with translation.override("ru"):
        assert obj.landing["promise"] == "Приезжайте"
        assert obj.landing["bring"] == ["Коврик", "Decke"]


# --- адреса «до/после» ----------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_overlay_does_not_replace_before_after_addresses(kind):
    obj = _make(kind)
    with translation.override("ru"):
        row = obj.landing["before_after"][0]
    assert row == {"before": "/media/v.jpg", "after": "/media/n.jpg", "text": "Отдых"}


def test_before_after_addresses_are_not_translated():
    row = {"before_after": [{"before": "/media/v.jpg", "after": "/media/n.jpg", "text": "Erholt"}]}
    assert i18n_json.collect_strings(row) == ["Erholt"]
    built = i18n_json.build_overlay(row, lambda s: s.upper())
    assert built == {"before_after": [{"before": "", "after": "", "text": "ERHOLT"}]}


# --- отчёт ----------------------------------------------------------------------


@pytest.fixture
def tenant(db):
    return TenantFactory(schema_name="s32a_report")


def _run():
    out, err = StringIO(), StringIO()
    failed = None
    try:
        call_command("details_base_report", stdout=out, stderr=err)
    except CommandError as exc:
        failed = str(exc)
    return out.getvalue(), err.getvalue(), failed


def _lines(out, obj) -> list[str]:
    return [line for line in out.splitlines() if str(obj.pk) in line]


@pytest.mark.parametrize("kind", KINDS)
def test_report_finds_a_spoiled_record_only_in_its_language(tenant, kind):
    obj = _make(kind, details=_merged("ru"))
    out, _err, failed = _run()
    assert failed is None
    (line,) = _lines(out, obj)
    assert line.startswith(f"s32a_report {kind} {obj.pk} ru: ")
    assert "испорчено, вероятно" in line
    assert "оценка снизу" in out


@pytest.mark.parametrize("kind", KINDS)
def test_report_is_silent_on_whole_records(tenant, kind):
    whole = _make(kind)
    names = {
        "hosts": [{"name": "Mara", "role": "Host", "photo": PHOTO}],
        "testimonials": [{"name": "Anna", "city": "Köln", "text": "Great", "rating": "5"}],
        "certifications": [{"name": "RYT", "issuer": "Verband", "icon": "/media/l.svg"}],
        "before_after": [{"before": "/media/v.jpg", "after": "/media/n.jpg", "text": ""}],
        "price_note": "120",
    }
    base = {**BASE, "price_note": "120"}
    same_names = _make(kind, details=base, i18n={"en": names})
    only_faq = _make(kind, i18n={"ru": {"faq": copy.deepcopy(BASE["faq"])}})
    out, _err, failed = _run()
    assert failed is None
    for obj in (whole, same_names, only_faq):
        assert _lines(out, obj) == []


def test_report_puts_a_weak_match_under_question(tenant):
    one = {**BASE, "promise": OVERLAYS["ru"]["promise"]}  # один лист: меньше порога
    obj = _make("event", details=one)
    out, _err, _failed = _run()
    (line,) = _lines(out, obj)
    assert "под вопросом" in line and "испорчено" not in line


@pytest.mark.parametrize("matched", [2, 4])
def test_report_needs_half_of_the_comparable_texts(tenant, matched):
    """Совпало 2 из 5 — меньше половины; 4 из 5 — вероятная порча."""
    ov = {"for_whom": ["а1", "а2", "а3", "а4", "а5"]}
    base = {"for_whom": ov["for_whom"][:matched] + ["x"] * (5 - matched)}
    obj = _make("tour", details=base, i18n={"ru": ov})
    out, _err, _failed = _run()
    (line,) = _lines(out, obj)
    assert ("испорчено, вероятно" in line) is (matched == 4)


def test_report_writes_nothing(tenant):
    obj = _make("event", details=_merged("ru"))
    before = Event.objects.filter(pk=obj.pk).values().get()
    with CaptureQueriesContext(connection) as ctx:
        _run()
    sqls = [q["sql"].lstrip().upper() for q in ctx.captured_queries]
    assert sqls and not [s for s in sqls if s.startswith(("INSERT", "UPDATE", "DELETE", "ALTER"))]
    assert Event.objects.filter(pk=obj.pk).values().get() == before


def _content_words() -> list[str]:
    texts = i18n_json.collect_strings(BASE) + i18n_json.collect_strings(OVERLAYS)
    return [*texts, "Geheimer", "geheimer-slug", PHOTO]


def test_report_shows_no_content(tenant):
    for kind in KINDS:
        _make(kind, details=_merged("ru"))
    out, err, _failed = _run()
    assert out.count("испорчено, вероятно") >= 2
    assert [w for w in _content_words() if w in out + err] == []


def test_unreadable_schema_is_named_and_fails_without_the_message(tenant, monkeypatch, caplog):
    from apps.events.management.commands import details_base_report as mod

    TenantFactory(schema_name="s32a_broken")
    obj = _make("event", details=_merged("ru"))
    real = mod.schema_report

    def broken(schema):
        if schema == "s32a_broken":
            raise RuntimeError("Geheimer Titel Mara")
        return real(schema)

    monkeypatch.setattr(mod, "schema_report", broken)
    out, err, failed = _run()
    assert "s32a_broken: НЕ ПРОЧИТАНА (RuntimeError)" in out + err
    assert failed and "s32a_broken" in failed
    assert _lines(out, obj)  # остальные схемы прочитаны
    assert "Geheimer" not in out + err + failed + caplog.text


def test_unreadable_record_does_not_hide_the_rest(tenant):
    """Мусор в `details` одной записи: строка с типом ошибки, прочие посчитаны, код ненулевой."""
    bad = _make("event", details={"hosts": 5, "promise": "Geheimer Text"})
    good = _make("event", details=_merged("ru"))
    out, err, failed = _run()
    (line,) = [x for x in (out + err).splitlines() if str(bad.pk) in x]
    assert "НЕ ПРОЧИТАНА (TypeError)" in line
    assert _lines(out, good)
    assert failed and "Geheimer" not in out + err + failed


def test_report_has_no_write_flag():
    from apps.events.management.commands.details_base_report import Command

    parser = Command().create_parser("manage.py", "details_base_report")
    own = {a.dest for a in parser._actions}
    assert not own & {"apply", "fix", "write", "restore", "undo"}
