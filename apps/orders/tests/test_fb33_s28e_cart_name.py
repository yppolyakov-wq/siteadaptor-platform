"""FB-33 стопка 28, срез 28e: поле корзины при серверной ошибке связано с текстом ошибки (WCAG 3.3.1, 1.3.1).

План `docs/fb33-stack28-plan-2026-12-14.md` §1.2, §6: `aria-invalid`, `aria-describedby` на `<p id="cart-<поле>-err">`
и `autofocus` (первое поле с ошибкой) — только в состоянии ошибки; несколько полей — каждое своё `-err`;
без ошибки — только `autocomplete="name"` у имени (1.3.5).
"""

import re

import pytest

from apps.orders import public_views
from apps.orders.tests.test_fb33_m2i34_checkout import (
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
