"""FB-34.90.0: непонятная сумма в кабинете номеров — отказ у поля, а не 0 €.

Опечатка в цене молча делала номер бесплатным (мягкий разбор D6.0b). Пустая цена ночи — тоже отказ,
явный 0 разрешён; пустые выходные и предоплата — по-прежнему 0."""

import re
from datetime import date

import pytest

from apps.core.models import Membership
from apps.stays import stay_settings_views, views
from apps.stays.form_input import amount_cents
from apps.stays.models import RatePlan, SeasonRate, StaySettings, StayUnit
from apps.stays.tests.test_d4_room_page import _req
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

BAD = "8O,00"  # буква «O» вместо нуля


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _unit():
    return StayUnit.objects.create(
        name="Doppelzimmer", price_cents=8000, weekend_price_cents=9500, deposit_cents=5000
    )


def _settings_post(unit, **kw):
    data = {
        "action": "unit_settings",
        "unit": str(unit.pk),
        "name": "Seeblick",
        "price_eur": "80.00",
        "weekend_price_eur": "95.00",
        "deposit_eur": "50.00",
        "max_guests": "3",
        "tab": "basis",
    }
    return {**data, **kw}


def _send(view, data, **kw):
    """POST → (запрос, ответ, страница после возврата в той же сессии)."""
    request = _req("post", data)
    response = view(request, **kw)
    page = _req("get", _query(response.url))
    page.session = request.session
    return request, response, view(page, **kw).content.decode()


def _query(url):
    return dict(
        pair.split("=") for pair in url.partition("?")[2].partition("#")[0].split("&") if pair
    )


def _field(html, name):
    return re.search(rf'<input name="{name}"[^>]*>', html).group(0)


def _errors(request):
    return [str(m) for m in request._messages if m.level_tag == "error"]


@pytest.mark.parametrize(
    "raw, cents",
    [
        ("", 0),
        (None, 0),
        ("0", 0),
        ("79,50", 7950),
        ("1.234,50", 123450),
        ("12,50 €", 1250),
        ("abc", None),
        (BAD, None),
        ("-5", None),
        ("NaN", None),
        ("1e999", None),
        ("19,999", None),
        ("1.500", None),
    ],
)
def test_amount_cents(raw, cents):
    assert amount_cents(raw) == cents


@pytest.mark.parametrize(
    "name, attr",
    [
        ("price_eur", "price_cents"),
        ("weekend_price_eur", "weekend_price_cents"),
        ("deposit_eur", "deposit_cents"),
    ],
)
def test_room_keeps_its_amount_and_shows_the_typo(name, attr):
    unit = _unit()
    before = getattr(unit, attr)
    request, response, html = _send(views.units, _settings_post(unit, **{name: BAD}), pk=unit.pk)
    unit.refresh_from_db()
    assert getattr(unit, attr) == before
    assert unit.name == "Seeblick" and unit.max_guests == 3  # остальное сохранено
    assert len(_errors(request)) == 1 and "gespeichert" in _errors(request)[0]
    assert "tab=preise" in response.url  # поле и ошибка — на этой вкладке
    field = _field(html, name)
    assert f'value="{BAD}"' in field and 'aria-invalid="true"' in field
    assert html.count('aria-invalid="true"') == 1


def test_typo_is_shown_once():
    unit = _unit()
    request, _response, _html = _send(views.units, _settings_post(unit, price_eur=BAD), pk=unit.pk)
    page = _req("get", {"tab": "preise"})
    page.session = request.session
    assert 'value="80.00"' in _field(views.units(page, pk=unit.pk).content.decode(), "price_eur")


def test_typo_does_not_appear_on_another_room():
    unit, other = _unit(), _unit()
    request = _req("post", _settings_post(unit, price_eur=BAD))
    views.units(request, pk=unit.pk)
    page = _req("get", {"tab": "preise"})
    page.session = request.session
    assert BAD not in views.units(page, pk=other.pk).content.decode()


def test_empty_weekend_and_deposit_still_mean_zero():
    unit = _unit()
    data = _settings_post(unit, weekend_price_eur="", deposit_eur="")
    request, _response, _html = _send(views.units, data, pk=unit.pk)
    unit.refresh_from_db()
    assert (unit.price_cents, unit.weekend_price_cents, unit.deposit_cents) == (8000, 0, 0)
    assert not _errors(request)


@pytest.mark.parametrize("raw", ["", "   ", "€", "\xa0€ "])
def test_empty_price_is_refused_at_the_field(raw):
    """Слово владельца 2027-01-02: пустая цена — отказ, прежняя цена остаётся."""
    unit = _unit()
    request, response, html = _send(views.units, _settings_post(unit, price_eur=raw), pk=unit.pk)
    unit.refresh_from_db()
    assert unit.price_cents == 8000 and unit.name == "Seeblick"
    assert len(_errors(request)) == 1 and "0 für kostenlos" in _errors(request)[0]
    assert "tab=preise" in response.url
    assert 'aria-invalid="true"' in _field(html, "price_eur")
    assert "0 für kostenlos" in html[html.index('id="unit-price-err"') :][:300]


def test_explicit_zero_price_is_allowed_and_free_rooms_stay_editable():
    unit = _unit()
    request, _response, html = _send(views.units, _settings_post(unit, price_eur="0"), pk=unit.pk)
    unit.refresh_from_db()
    assert unit.price_cents == 0 and not _errors(request)
    page = views.units(_req("get", {"tab": "preise"}), pk=unit.pk).content.decode()
    shown = re.search(r'value="([^"]*)"', _field(page, "price_eur")).group(1)
    request, _response, _html = _send(
        views.units, _settings_post(unit, price_eur=shown, name="Frei"), pk=unit.pk
    )
    unit.refresh_from_db()
    assert unit.name == "Frei" and unit.price_cents == 0 and not _errors(request)


def test_form_without_amount_fields_leaves_amounts_alone():
    unit = _unit()
    data = {k: v for k, v in _settings_post(unit).items() if not k.endswith("_eur")}
    request = _req("post", data)
    views.units(request, pk=unit.pk)
    unit.refresh_from_db()
    assert (unit.price_cents, unit.weekend_price_cents, unit.deposit_cents) == (8000, 9500, 5000)
    assert unit.name == "Seeblick" and not _errors(request)


@pytest.mark.parametrize(
    "raw, cents", [("", None), (None, None), (BAD, None), ("€", None), ("0", 0), ("80", 8000)]
)
def test_new_room_needs_a_price(raw, cents):
    """Три входа создания: шторка «＋ Zimmer», прежний адрес списка, слайд мастера."""
    from apps.core import setup_steps
    from apps.stays import unit_new_views

    def sent(**data):
        return {k: v for k, v in data.items() if v is not None}

    drawer = unit_new_views.unit_new(_req("post", sent(name="Neu", price_eur=raw)))
    if cents is None:
        assert drawer.status_code == 200
        assert 'aria-invalid="true"' in _field(drawer.content.decode(), "price_eur")
    old = _req("post", sent(action="unit", name="Neu", price_eur=raw))
    views.units(old)
    wizard = _req("post", sent(offer_name="Neu", offer_price=raw))
    wizard.tenant = TenantFactory.build(
        business_type="hotel", disabled_modules=["events", "booking"]
    )
    setup_steps.create_offer(wizard)
    made = list(StayUnit.objects.values_list("price_cents", flat=True))
    assert made == ([] if cents is None else [cents] * 3)
    assert bool(_errors(old)) == bool(_errors(wizard)) == (cents is None)


def test_season_without_a_price_is_not_added():
    unit = _unit()
    data = {
        "action": "rate",
        "unit": str(unit.pk),
        "start_date": "2030-07-01",
        "end_date": "2030-07-31",
        "price_eur": "",
        "tab": "preise",
    }
    request, _response, _html = _send(views.units, data, pk=unit.pk)
    assert not SeasonRate.objects.exists() and _errors(request)


def test_staff_without_price_right_gets_no_price_error():
    unit = _unit()
    request = _req("post", _settings_post(unit, price_eur=BAD), role=Membership.ROLE_STAFF)
    views.units(request, pk=unit.pk)
    unit.refresh_from_db()
    assert unit.price_cents == 8000 and not _errors(request)


def test_season_with_a_typo_is_not_added():
    unit = _unit()
    data = {
        "action": "rate",
        "unit": str(unit.pk),
        "start_date": "2030-07-01",
        "end_date": "2030-07-31",
        "price_eur": BAD,
        "label": "Sommer",
        "tab": "preise",
    }
    request, _response, html = _send(views.units, data, pk=unit.pk)
    assert not SeasonRate.objects.exists() and _errors(request)
    for value in (BAD, "2030-07-01", "2030-07-31", "Sommer"):
        assert f'value="{value}"' in html
    assert html.count('aria-invalid="true"') == 1
    _send(views.units, {**data, "price_eur": "99,50"}, pk=unit.pk)
    assert SeasonRate.objects.get().price_cents == 9950
    assert SeasonRate.objects.get().start_date == date(2030, 7, 1)


@pytest.mark.parametrize("name", ["kurtaxe_eur", "kurtaxe_child_eur"])
def test_kurtaxe_keeps_its_amount_and_shows_the_typo(name):
    row = StaySettings.load()
    row.kurtaxe_cents, row.kurtaxe_child_cents, row.kurtaxe_children_free = 350, 100, True
    row.save()
    data = {
        "action": "kurtaxe",
        "kurtaxe_eur": "4,00",
        "kurtaxe_label": "Gästebeitrag",
        "kurtaxe_children_present": "1",
        "kurtaxe_child_eur": "2,00",
        name: BAD,
    }
    request, _response, html = _send(stay_settings_views.stay_settings, data)
    row = StaySettings.load()
    assert (row.kurtaxe_cents, row.kurtaxe_child_cents, row.kurtaxe_children_free) == (
        350,
        100,
        True,
    )
    assert _errors(request)
    assert f'value="{BAD}"' in _field(html, name) and 'aria-invalid="true"' in _field(html, name)
    assert 'value="Gästebeitrag"' in _field(html, "kurtaxe_label")
    assert (
        "checked"
        not in re.search(r'<input type="checkbox" name="kurtaxe_children_free"[^>]*>', html)[0]
    )


def test_old_forms_do_not_create_free_entries():
    """Старые вкладки браузера: тариф и номер с опечаткой в сумме не создаются."""
    request = _req("post", {"action": "rateplan", "name": "Flex", "surcharge_eur": BAD})
    views.units(request)
    assert not RatePlan.objects.exists() and _errors(request)
    request = _req("post", {"action": "unit", "name": "Zimmer", "price_eur": BAD})
    views.units(request)
    assert not StayUnit.objects.exists() and _errors(request)


def test_old_kurtaxe_form_does_not_wipe_the_child_amount():
    """Форма без детских полей: после отказа они показаны из базы, а не пустыми."""
    row = StaySettings.load()
    row.kurtaxe_cents, row.kurtaxe_child_cents, row.kurtaxe_children_free = 350, 100, True
    row.save()
    data = {"action": "kurtaxe", "kurtaxe_eur": BAD, "kurtaxe_label": "Kurtaxe"}
    _request, _response, html = _send(stay_settings_views.stay_settings, data)
    assert 'value="1.00"' in _field(html, "kurtaxe_child_eur")
    assert "checked" in re.search(r'name="kurtaxe_children_free"[^>]*>', html)[0]


def test_old_list_address_leads_to_the_field():
    unit = _unit()
    request = _req("post", _settings_post(unit, price_eur=BAD))
    assert str(unit.pk) in views.units(request).url


@pytest.mark.parametrize("raw", ["1.500", "1,500", "0,005", "19,999", BAD])
def test_neighbour_forms_ask_instead_of_guessing(raw):
    """«1.500» — тысяча пятьсот или полтора: новый номер, тариф и календарь цен переспрашивают."""
    from apps.stays import night_rates, settings_actions, unit_new_views

    _values, errors = unit_new_views.parse_unit({"name": "Z", "price_eur": raw, "deposit_eur": raw})
    assert {"price_eur", "deposit_eur"} <= set(errors)
    _values, errors = settings_actions.parse_rate_plan({"name": "Flex", "surcharge_eur": raw})
    assert "surcharge_eur" in errors
    with pytest.raises(ValueError):
        night_rates.money_cents(raw)


def test_wizard_keeps_typed_room_after_a_bad_price():
    from django.template.loader import render_to_string

    from apps.core import setup_steps

    request = _req("post", {"offer_name": "Seeblick", "offer_price": BAD, "gap_deal": "1"})
    request.tenant = TenantFactory.build(
        business_type="hotel", disabled_modules=["events", "booking"]
    )
    setup_steps.create_offer(request)
    assert not StayUnit.objects.exists()
    kept = setup_steps._offer_refused(request)
    html = render_to_string(
        "tenant/setup/_step_offer.html",
        {"offer_kind": "stays", "offer_url": "stays:units", "offer_refused": kept},
    )
    assert 'value="Seeblick"' in html and f'value="{BAD}"' in html and " checked" in html
    assert html.count('aria-invalid="true"') == 1 and 'id="offer-price-err"' in html
    assert setup_steps._offer_refused(request) == {}  # показано один раз


def test_staff_save_does_not_bring_an_old_price_back(monkeypatch):
    """Владелец сменил цену, пока сотрудник сохранял описание: цена остаётся новой."""
    unit = _unit()
    real = views.get_object_or_404

    def stale(*args, **kw):
        obj = real(*args, **kw)
        StayUnit.objects.filter(pk=unit.pk).update(price_cents=9900)
        return obj

    monkeypatch.setattr(views, "get_object_or_404", stale)
    views.units(_req("post", _settings_post(unit), role=Membership.ROLE_STAFF), pk=unit.pk)
    unit.refresh_from_db()
    assert unit.price_cents == 9900 and unit.name == "Seeblick"


def test_own_gap_discount_is_saved():
    """Своя скидка номера «Lücken-Deal» присваивалась, но не записывалась — «Unit saved.»."""
    unit = _unit()
    data = _settings_post(unit, gap_present="1", gap_max_nights="3", gap_discount_percent="20")
    views.units(_req("post", data), pk=unit.pk)
    unit.refresh_from_db()
    assert (unit.gap_max_nights, unit.gap_discount_percent) == (3, 20)
    views.units(_req("post", _settings_post(unit)), pk=unit.pk)  # полей нет — не трогаем
    unit.refresh_from_db()
    assert (unit.gap_max_nights, unit.gap_discount_percent) == (3, 20)
    off = _settings_post(unit, gap_present="1", gap_max_nights="0", gap_discount_percent="0")
    views.units(_req("post", off, role=Membership.ROLE_STAFF), pk=unit.pk)
    unit.refresh_from_db()
    assert unit.gap_max_nights == 3  # без «Preise» скидку не меняют
    views.units(_req("post", off), pk=unit.pk)
    unit.refresh_from_db()
    assert (unit.gap_max_nights, unit.gap_discount_percent) == (0, 0)


def test_two_refused_amounts_are_both_named():
    unit = _unit()
    data = _settings_post(unit, price_eur="", deposit_eur=BAD)
    request, _response, html = _send(views.units, data, pk=unit.pk)
    assert "0 für kostenlos" in _errors(request)[0] and "25,00" in _errors(request)[0]
    assert html.count('aria-invalid="true"') == 2
