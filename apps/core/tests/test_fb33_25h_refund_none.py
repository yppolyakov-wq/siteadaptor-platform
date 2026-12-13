"""FB-33 25h (20-refund-none-mail, решение владельца 2026-12-13 — вопрос 4): поздняя оплата
отменённой сделки, которую вернуть автоматически нельзя (у бизнеса нет Stripe Connect —
`RefundResult.NONE`; банковский аванс по отменённой сделке — платежа Stripe нет), больше не
остаётся только WARNING-ом: владельцу — письмо «Zahlung nicht erstattet — bitte manuell»
(одно на платёж), в карточке — пометка «Rückerstattung offen». Законно оставленное
(«nicht erstatten», повтор вебхука) — без письма."""

import pytest

from apps.core import payment_holds
from apps.core.tests import test_fb33_d3_mark_paid_characterization as char
from apps.core.tests import test_fb33_d3_refund_open as card
from apps.notifications.models import Notification

pytestmark = pytest.mark.django_db

_clean_cache, _urlconf, advance_spy, biz, fake_stripe = (
    char._clean_cache,
    char._urlconf,
    char.advance_spy,
    char.biz,
    char.fake_stripe,
)

KINDS = ("booking", "stay", "ticket")


def _manual_mails(obj):
    return list(
        Notification.objects.filter(
            type="refund_failed_owner", dedupe_key__contains=":manual:"
        ).filter(dedupe_key__contains=str(obj.pk))
    )


@pytest.mark.parametrize("kind", KINDS)
def test_late_payment_without_connect_mails_owner_and_flags_card(kind, fake_stripe, biz):
    obj = char._make(kind)
    card._cancel(obj)
    biz.stripe_connect_id = ""
    biz.save(update_fields=["stripe_connect_id"])
    char._call(kind, str(obj.pk), "pi_late")
    char._call(kind, str(obj.pk), "pi_late")  # повтор вебхука — без второго письма
    mails = _manual_mails(obj)
    assert len(mails) == 1
    assert mails[0].recipient == "chef@example.com"
    assert "manuell" in mails[0].payload["body"]
    assert fake_stripe.calls == []
    body = card._card(kind, obj, biz)
    assert card.FLAG in body and card.TEXT in body


@pytest.mark.parametrize("kind", KINDS)
def test_bank_advance_on_cancelled_deal_mails_owner_and_flags_card(kind, fake_stripe, biz):
    obj = char._make(kind)
    model = type(obj)
    model.objects.filter(pk=obj.pk).update(status="cancelled", payment_state=model.PAYMENT_PAID)
    obj.refresh_from_db()
    payment_holds.settle_late_safely(kind, obj, newly_paid=True)
    assert len(_manual_mails(obj)) == 1
    body = card._card(kind, obj, biz)
    assert card.FLAG in body


@pytest.mark.parametrize("kind", KINDS)
def test_no_mail_when_late_payment_refunded(kind, fake_stripe, biz):
    obj = char._make(kind)
    card._cancel(obj)
    char._call(kind, str(obj.pk), "pi_late")
    assert _manual_mails(obj) == []
    assert card.FLAG not in card._card(kind, obj, biz)


def test_no_mail_for_live_deal_without_connect(fake_stripe, biz):
    obj = char._make("booking")
    biz.stripe_connect_id = ""
    biz.save(update_fields=["stripe_connect_id"])
    char._call("booking", str(obj.pk), "pi_main")
    assert _manual_mails(obj) == []
