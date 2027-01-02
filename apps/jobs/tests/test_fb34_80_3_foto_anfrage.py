"""FB-34.80.3: «Foto genügt» — первый экран с местом для фото и заявка вопросами. Без скриптов
это одна длинная форма, и отправляет она то же, что обычная форма заявки."""

import re
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.utils import translation

from apps.jobs import public_views
from apps.jobs.models import Job
from apps.jobs.tests.test_fb34_80_2_werk_pages import WERK, _req, _tenant
from apps.tenants import siteconfig

pytestmark = pytest.mark.django_db

FIELDS = (
    "title description site_address email phone photos event_date guest_count event_type"
).split()


@pytest.fixture(autouse=True)
def _env(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    cache.clear()
    with translation.override("de"):
        yield


def _questions(count, **extra):
    kinds = ("choice", "text", "bool", "number", "date", "textarea")
    rows = []
    for i in range(1, count + 1):
        kind = kinds[(i - 1) % len(kinds)]
        row = {"id": f"q{i}", "type": kind, "label": f"Frage Nr. {i}?", **extra}
        if kind == "choice":
            row["options"] = ["Ja", "Nein"]
        rows.append(row)
    return {"custom": rows, "next_id": count + 1}


def _site(layout=True, count=0, modes=None, **extra):
    config = dict(WERK) if layout else {}
    entry = {**_questions(count, **extra)}
    if modes:
        entry["mode"] = modes
    config["form_fields"] = {"anfrage": entry}
    return config


def _form(tenant, path="/anfrage/", data=None):
    method = "post" if data is not None else "get"
    response = public_views.anfrage(_req(tenant, path, data, method))
    html = response.content.decode()
    start = html.index("<form", html.index('enctype="multipart/form-data"') - 200)
    return response, html, html[start : html.index("</form>", start)]


def _names(form):
    return set(re.findall(r'\sname="([^"]+)"', form))


CASES = {
    "plain": {},
    "questions": {"count": 10},
    "all_on": {"modes": {k: "opt" for k in FIELDS}},
    "required": {"modes": {"photos": "req", "email": "req", "site_address": "req"}},
    "photos_off": {"modes": {"photos": "off", "description": "off"}},
}


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("vehicle", [False, True])
def test_same_fields_as_the_plain_form(case, vehicle):
    """Новый вид спрашивает ровно то же: пропавшее поле — потерянный ответ клиента."""
    forms = []
    for layout in (False, True):
        config = {**_site(layout, **CASES[case]), "jobs_vehicle": vehicle}
        config["anfrage"] = {"fields": True, "event_types": ["Hochzeit"]}
        tenant = _tenant(config, delivery_enabled=True, service_area_plz="79100-79115")
        forms.append(_form(tenant)[2])
    assert "data-wk-ask" in forms[1] and "data-wk-ask" not in forms[0]
    assert _names(forms[1]) == _names(forms[0])

    def required(form):
        tags = re.findall(r"<(?:input|select|textarea)[^>]*\srequired[^>]*>", form)
        return {re.search(r'name="([^"]+)"', tag)[1] for tag in tags}

    assert required(forms[1]) == required(forms[0])


@pytest.mark.parametrize("count", [0, 1, 10])
def test_every_question_is_open_without_scripts(count):
    """«По одному» — дело скрипта: без него ничего не спрятано, кнопка отправки видна."""
    _, _, form = _form(_tenant(_site(count=count)))
    steps = re.findall(r"<(?:div|fieldset)[^>]*data-wk-step[^>]*>", form)
    assert (
        len(steps) == 4 + count
    )  # фото, что случилось, машина (мастерская), контакт + свои вопросы
    assert not [s for s in steps if "hidden" in s]
    assert re.search(r'<button type="submit"(?![^>]*hidden)', form)
    assert re.search(r"<p[^>]*data-wk-next[^>]*hidden", form)  # «Weiter» без скрипта мёртвая


def test_choice_is_buttons_with_the_german_value():
    _, _, form = _form(_tenant(_site(count=1)))
    assert 'type="radio" name="q1" value="Ja"' in form
    assert "<select" not in form
    assert "Keine Angabe" in form  # необязательный выбор можно снять
    _, _, form = _form(_tenant(_site(count=1, mode="req")))
    assert "Keine Angabe" not in form


def test_old_design_keeps_its_page():
    _, html, _ = _form(_tenant(_site(layout=False, count=1)))
    assert "data-wk" not in html and "data-anfrage-layout" in html


def test_refusal_keeps_everything_and_opens_all():
    config = _site(count=2, modes={"photos": "opt"})
    from django.core.files.uploadedfile import SimpleUploadedFile

    photo = SimpleUploadedFile("a.jpg", b"x", content_type="image/jpeg")
    data = {
        "photos": photo,
        "title": "Lampe",
        "q1": "Nein",
        "q2": "zweiter Stock",
        "description": "Altbau",
    }
    response, html, form = _form(_tenant(config), data=data)
    assert response.status_code == 422 and Job.objects.count() == 0
    assert 'value="Lampe"' in form and ">Altbau</textarea>" in form
    assert re.search(r'name="q1" value="Nein"[^>]*checked', form)
    assert 'value="zweiter Stock"' in form
    assert 'id="anfrage-name-err"' in form and form.count(" autofocus") == 1
    assert "data-photos-again" in form
    assert "data-wk-back" in form  # скрипт не прячет вопросы после отказа


def test_topic_and_details_come_from_the_link():
    _, _, form = _form(_tenant(_site()), "/anfrage/?betreff=Dimmer&details=Bad%20oben")
    assert 'value="Dimmer"' in form and ">Bad oben</textarea>" in form


def test_script_takes_the_photo_out_of_the_browser_store():
    """Фото с главной лежит только в браузере клиента: страница заявки забирает его и стирает."""
    _, html, _ = _form(_tenant(_site()))
    assert "indexedDB" in html and ".delete(" in html and "data-wk-again" in html


# --- первый экран --------------------------------------------------------------------


def _hero(config, tenant=None, **context):
    site = siteconfig.normalize({**config, "hero_title": "Ein Foto genügt", "hero_text": "Text X"})
    tenant = tenant or _tenant(config)
    request = RequestFactory().get("/")
    request.tenant, request.user, request.session = tenant, AnonymousUser(), {}
    request.resolver_match = SimpleNamespace(url_name="storefront-home")
    ctx = {"site": site, "storefront_layout": "werk_foto", "storefront_jobs_enabled": True}
    return render_to_string("storefront/sections/_hero.html", {**ctx, **context}, request=request)


START = {**WERK, "hero_style": "split"}


def test_start_offers_the_photo():
    html = _hero(START)
    assert "data-wk-start" in html and html.count("<h1") == 1
    assert "Ein Foto genügt" in html and "Text X" in html
    assert 'href="/anfrage/"' in html  # без скриптов — на страницу заявки
    assert re.search(r"<button[^>]*data-wk-pick[^>]*hidden", html)
    assert "indexedDB" in html


def test_start_without_photos_or_requests():
    """Фото выключены — обещать их нельзя; заявок нет — первый экран обычный."""
    config = {**START, "form_fields": {"anfrage": {"mode": {"photos": "off"}}}}
    html = _hero(config)
    assert "data-wk-start" in html and "data-wk-pick" not in html and "indexedDB" not in html
    assert "Foto schicken" not in html and 'href="/anfrage/"' in html
    html = _hero(START, storefront_jobs_enabled=False)
    assert "data-wk-start" not in html and "/anfrage/" not in html


def test_other_designs_keep_their_start():
    assert "data-wk-start" not in _hero(START, storefront_layout="")
