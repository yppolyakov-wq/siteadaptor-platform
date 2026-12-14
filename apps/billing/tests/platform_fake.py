"""FB-33 27c: подмена клиента платформы `connect._platform_client` для тестов подписки.

`patch_platform(monkeypatch, checkout=fn)` — `fn(**params)` получает параметры вызова, как
прежняя подмена `stripe.checkout.Session.create(**kw)`; ответ `dict` оборачивается в
`StripeObject` (у него нет `.get` — как в бою)."""

import stripe

from apps.billing import connect


class _NS:
    pass


class _Svc:
    def __init__(self, fn):
        self.fn = fn

    def create(self, params=None, options=None):
        res = self.fn(**(params or {}))
        if isinstance(res, dict):
            return stripe.StripeObject.construct_from(res, "sk_test")
        return res


def _refuse(**params):
    raise AssertionError("неожиданный вызов Stripe")


def patch_platform(monkeypatch, *, customers=None, checkout=None, portal=None, invoice_items=None):
    v1 = _NS()
    v1.customers = _Svc(customers or _refuse)
    v1.checkout = _NS()
    v1.checkout.sessions = _Svc(checkout or _refuse)
    v1.billing_portal = _NS()
    v1.billing_portal.sessions = _Svc(portal or _refuse)
    v1.invoice_items = _Svc(invoice_items or _refuse)
    client = _NS()
    client.v1 = v1
    monkeypatch.setattr(connect, "_platform_client", lambda: client)
    return client
