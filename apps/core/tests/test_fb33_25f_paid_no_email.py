"""FB-33 25f (M2i-7b, решение владельца §3.1 п.5): пометка «Bezahlt — keine E-Mail-Adresse,
Bestätigung nicht gesendet» в карточках записи, номера, билета — та же строка и разметка
`data-paid-no-email`, что у заказа (`order_detail.html`). Видна, когда сделка оплачена онлайн
(вся сумма или Anzahlung), а адреса у клиента нет (Stripe его не дал или он негоден).
"""

import pytest

from apps.core.tests import test_fb33_d3_mark_paid_characterization as char
from apps.core.tests.test_fb33_d3_refund_open import _card
from apps.promotions.models import Customer

pytestmark = pytest.mark.django_db

_clean_cache, _urlconf, advance_spy, biz, fake_stripe = (
    char._clean_cache,
    char._urlconf,
    char.advance_spy,
    char.biz,
    char.fake_stripe,
)

KINDS = ("booking", "stay", "ticket")
FLAG = "data-paid-no-email"
TEXT = "Bezahlt — keine E-Mail-Adresse, Bestätigung nicht gesendet"


def _no_email(kind):
    obj = char._make(kind)
    Customer.objects.filter(pk=obj.customer_id).update(email="")
    obj.refresh_from_db()
    return obj


@pytest.mark.parametrize("kind", KINDS)
def test_flag_when_paid_online_without_an_address(kind, fake_stripe, biz):
    obj = _no_email(kind)
    char._call(kind, str(obj.pk), "pi_main", payer_email="kein-adresse")
    body = _card(kind, obj, biz)
    assert FLAG in body and TEXT in body


@pytest.mark.parametrize("kind", KINDS)
def test_no_flag_once_stripe_gave_the_address(kind, fake_stripe, biz):
    obj = _no_email(kind)
    char._call(kind, str(obj.pk), "pi_main", payer_email="zahler@example.com")
    assert FLAG not in _card(kind, obj, biz)


@pytest.mark.parametrize("kind", KINDS)
def test_no_flag_without_online_payment(kind, fake_stripe, biz):
    obj = _no_email(kind)
    assert FLAG not in _card(kind, obj, biz)


@pytest.mark.parametrize("kind", KINDS)
def test_no_flag_with_the_address_from_the_form(kind, fake_stripe, biz):
    obj = _no_email(kind)
    Customer.objects.filter(pk=obj.customer_id).update(email="form@example.com")
    char._call(kind, str(obj.pk), "pi_main")
    assert FLAG not in _card(kind, obj, biz)


def test_stay_flag_is_in_the_shared_payment_piece():
    """Номер: пометка — в общем куске оплаты (страница и панель `?box=1` — один источник)."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    piece = (root / "templates/stays/_stay_payment.html").read_text(encoding="utf-8")
    assert FLAG in piece and "deal_paid_no_email" in piece


@pytest.mark.parametrize(
    "view, needle",
    [
        (
            "apps/stays/views.py",
            '"deal_paid_no_email": deal_card.paid_no_email_flag("stay", booking)',
        ),
        ("apps/booking/views.py", '"deal_paid_no_email": _deal_card.paid_no_email_flag('),
    ],
)
def test_drawers_pass_the_flag(view, needle):
    """Ревью 25-B2 (django MEDIUM): шторки (`?box=1` номера и запись из Tagesplan) — та же пометка,
    что в карточке: панель номера рендерит общий кусок, но флаг в её контекст не передавался."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    assert needle in (root / view).read_text(encoding="utf-8")


def test_booking_drawer_shows_the_flag():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    drawer = (root / "templates/booking/_booking_drawer.html").read_text(encoding="utf-8")
    assert FLAG in drawer and "deal_paid_no_email" in drawer
