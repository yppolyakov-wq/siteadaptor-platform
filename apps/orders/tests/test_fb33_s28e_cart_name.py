"""FB-33 стопка 28, срез 28e: поле корзины при серверной ошибке связано с текстом ошибки (WCAG 3.3.1, 1.3.1).

План `docs/fb33-stack28-plan-2026-12-14.md` §1.2, §6: `aria-invalid`, `aria-describedby` на `<p id="cart-<поле>-err">`
и `autofocus` (первое поле с ошибкой) — только в состоянии ошибки; несколько полей — каждое своё `-err`;
без ошибки — только `autocomplete="name"` у имени (1.3.5).
"""

import re

import pytest

from apps.orders import public_views
from apps.orders.tests.test_fb33_m2i34_checkout import (
    QUESTIONS,
    _cart,
    _checkout_form,
    _ff,
    _post,
    _tenant,
    _tenant_urlconf,  # noqa: F401 — фикстура
)

pytestmark = pytest.mark.django_db

KEY = public_views.CHECKOUT_INPUT_KEY


def _tag(form, field_id):
    return re.search(r"<(?:input|textarea)[^>]*\bid=\"" + field_id + r"\"[^>]*>", form).group(0)


def test_without_error_name_has_autocomplete_only():
    form = _checkout_form(_cart(_tenant()))
    tag = _tag(form, "id_name")
    assert 'autocomplete="name"' in tag
    assert "aria-invalid" not in form and "autofocus" not in form and "-err" not in form


def test_missing_name_keeps_err_field_in_session():
    request, resp, _p = _post({"name": ""}, _tenant())
    assert resp.status_code == 302
    assert request.session[KEY]["_err"] == ["name"]


def test_name_error_links_field_and_text():
    form = _checkout_form(_cart(_tenant(), {KEY: {"name": "", "_err": ["name"]}}))
    tag = _tag(form, "id_name")
    assert 'aria-invalid="true"' in tag and 'aria-describedby="cart-name-err"' in tag
    assert " autofocus" in tag
    assert re.search(r'<p id="cart-name-err"[^>]*>[^<]+</p>', form)


def test_felder_gaps_mark_each_field_with_own_error():
    cfg = _ff(mode={"email": "req", "phone": "req"}, custom=[])
    request, _resp, _p = _post({"name": "Anna", "email": "", "phone": ""}, _tenant(cfg))
    assert request.session[KEY]["_err"] == ["email", "phone"]
    form = _checkout_form(_cart(_tenant(cfg), {KEY: request.session[KEY]}))
    email, phone = _tag(form, "id_email"), _tag(form, "id_phone")
    assert 'aria-describedby="cart-email-err"' in email and " autofocus" in email
    assert 'aria-describedby="cart-phone-err"' in phone and "autofocus" not in phone
    assert 'id="cart-email-err"' in form and 'id="cart-phone-err"' in form
    assert form.count("autofocus") == 1


def test_unknown_err_key_is_ignored():
    form = _checkout_form(_cart(_tenant(), {KEY: {"name": "A", "_err": ["evil", "q1"]}}))
    assert "aria-invalid" not in form


# --- 29f (4): ревью 28e — ответы своих вопросов, aria у `q<N>`, текст пустого e-mail, рамка ошибки -----------


def test_missing_name_keeps_question_answers():
    """Ветка «нет имени» раньше не знала вопросов формы — ответы `q<N>` терялись."""
    request, resp, _p = _post({"name": "", "q1": "Nüsse", "q2": "4"}, _tenant(_ff()))
    assert resp.status_code == 302
    kept = request.session[KEY]
    assert kept["answers"] == {"q1": "Nüsse", "q2": "4"} and kept["_err"] == ["name"]
    form = _checkout_form(_cart(_tenant(_ff()), {KEY: kept}))
    assert 'value="Nüsse"' in _tag(form, "id_q1")


def test_question_gap_marks_question_field():
    cfg = _ff()
    request, _resp, _p = _post({"name": "Anna", "q1": ""}, _tenant(cfg))
    assert request.session[KEY]["_err"] == ["q1"]
    form = _checkout_form(_cart(_tenant(cfg), {KEY: request.session[KEY]}))
    tag = _tag(form, "id_q1")
    assert 'aria-invalid="true"' in tag and 'aria-describedby="cart-q1-err"' in tag
    assert " autofocus" in tag and "border-red-600" in tag
    assert re.search(r'<p id="cart-q1-err"[^>]*>[^<]*Allergien[^<]*</p>', form)
    assert "aria-invalid" not in _tag(form, "id_q2")


def test_question_err_only_for_current_questions_and_builtin_first():
    cfg = _ff(mode={"email": "req"})
    request, _resp, _p = _post({"name": "Anna", "email": "", "q1": ""}, _tenant(cfg))
    assert request.session[KEY]["_err"] == ["email", "q1"]
    form = _checkout_form(
        _cart(_tenant(cfg), {KEY: {**request.session[KEY], "_err": ["email", "q1", "q9"]}})
    )
    assert " autofocus" in _tag(form, "id_email") and "autofocus" not in _tag(form, "id_q1")
    assert "cart-q9-err" not in form and form.count("autofocus") == 1


def test_empty_required_email_says_empty_not_invalid():
    cfg = _ff(mode={"email": "req"}, custom=[])
    request, _resp, _p = _post({"name": "Anna", "email": ""}, _tenant(cfg))
    form = _checkout_form(_cart(_tenant(cfg), {KEY: request.session[KEY]}))
    err = re.search(r'<p id="cart-email-err"[^>]*>([^<]+)</p>', form).group(1)
    assert "gültige" not in err and "E-Mail" in err


def test_invalid_email_keeps_valid_address_text():
    cfg = _ff(mode={"email": "req"}, custom=[])
    request, _resp, _p = _post({"name": "Anna", "email": "kein-at"}, _tenant(cfg))
    form = _checkout_form(_cart(_tenant(cfg), {KEY: request.session[KEY]}))
    err = re.search(r'<p id="cart-email-err"[^>]*>([^<]+)</p>', form).group(1)
    assert "gültige E-Mail-Adresse" in err


@pytest.mark.parametrize("field", ["name", "email", "phone", "note"])
def test_error_field_has_red_border(field):
    cfg = _ff(mode={"email": "req", "phone": "req", "note": "req"}, custom=[])
    form = _checkout_form(_cart(_tenant(cfg), {KEY: {"name": "", "_err": [field]}}))
    tag = _tag(form, f"id_{field}")
    assert "border-red-600" in tag and "border-gray-300" not in tag
    others = [f for f in ("name", "email", "phone", "note") if f != field]
    assert all("border-red-600" not in _tag(form, f"id_{f}") for f in others)


def test_anfrage_questions_unchanged_without_err():
    """`_form_questions.html` общий с заявкой: без `err` разметка вопросов прежняя."""
    form = _checkout_form(_cart(_tenant(_ff())))
    assert "aria-invalid" not in form and "border-red-600" not in form and "cart-q" not in form
    assert len(QUESTIONS) == 4
