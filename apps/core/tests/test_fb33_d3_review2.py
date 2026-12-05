"""FB-33 D3 (стопка 20), правки ревью, круг 2: пометка «Rückerstattung offen» записи, номера,
билета.

п.3 — письмо `partial` пишет любой частичный возврат (переплата, Minderung, жест доброй воли)
НЕотменённой сделки; после отмены с «nicht erstatten» или неявки деньги у бизнеса законно —
прежний сбой частичного возврата не делает отмену «незавершённым возвратом».
п.4 — шторка записи (Termin, `?box=1`) показывает ту же пометку, что карточка.
"""

import uuid

import pytest
from django.contrib.auth import get_user_model
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.booking.tests.test_cabinet import _with_owner_role
from apps.core import refunds
from apps.core.tests import test_fb33_d3_mark_paid_characterization as char
from apps.core.tests.test_fb33_d3_refund_open import FLAG, TEXT, _cancel, _card

pytestmark = pytest.mark.django_db

# общие фикстуры замка-характеризации (регистрация в этом модуле)
_clean_cache, _urlconf, advance_spy, biz, fake_stripe = (
    char._clean_cache,
    char._urlconf,
    char.advance_spy,
    char.biz,
    char.fake_stripe,
)


def _failed_partial(kind, obj, fake_stripe, tenant):
    fake_stripe.mode = "declined"
    result = refunds.refund_partial(
        kind, obj, cents=1000, method="card", tenant=tenant, reason="minderung"
    )
    assert result == refunds.RefundResult.FAILED
    fake_stripe.mode = "ok"
    obj.refresh_from_db()


# --- п.3 ------------------------------------------------------------------------------


def test_no_flag_when_stay_kept_after_earlier_minderung_failure(fake_stripe, biz):
    obj = char._make("stay")
    char._call("stay", str(obj.pk), "pi_main")
    obj.refresh_from_db()
    _failed_partial("stay", obj, fake_stripe, biz)
    source = obj.status
    _cancel(obj)
    refunds.refund_on_cancel("stay", obj, "cancelled", source, biz, refund=False)
    obj.refresh_from_db()
    assert obj.payment_state == "paid"
    assert FLAG not in _card("stay", obj, biz)


@pytest.mark.parametrize("kind", ["booking", "stay"])
def test_no_flag_on_no_show_after_failed_goodwill_partial(kind, fake_stripe, biz):
    obj = char._make(kind)
    char._call(kind, str(obj.pk), "pi_main")
    obj.refresh_from_db()
    _failed_partial(kind, obj, fake_stripe, biz)
    type(obj).objects.filter(pk=obj.pk).update(status="no_show")
    obj.refresh_from_db()
    assert FLAG not in _card(kind, obj, biz)


# --- п.4 ------------------------------------------------------------------------------


def _booking_box(obj, tenant):
    from apps.booking import views as booking_views

    request = RequestFactory().get("/dashboard/", {"box": "1"})
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    o = uuid.uuid4().hex[:8]
    request.user = _with_owner_role(
        get_user_model().objects.create_user(f"d3k-{o}", f"d3k-{o}@t.de", "pw12345678")
    )
    request.tenant = tenant
    return booking_views.booking_detail(request, pk=obj.pk).content.decode()


def test_booking_flag_in_box_panel(fake_stripe, biz):
    obj = char._make("booking")
    _cancel(obj)
    fake_stripe.mode = "declined"
    char._call("booking", str(obj.pk), "pi_late")
    box = _booking_box(obj, biz)
    assert FLAG in box and TEXT in box
    assert _card("booking", obj, biz).count(FLAG) == 1
