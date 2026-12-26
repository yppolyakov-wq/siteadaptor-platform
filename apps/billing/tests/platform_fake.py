"""FB-33 27c: подмена клиента платформы `connect._platform_client` для тестов подписки.

`patch_platform(monkeypatch, checkout=fn)` — `fn(**params)` получает параметры вызова, как
прежняя подмена `stripe.checkout.Session.create(**kw)`; ответ `dict` оборачивается в
`StripeObject` (у него нет `.get` — как в бою)."""

import uuid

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


# --- FB-33 34b: подписки у Stripe -----------------------------------------------------------


def sub(status="active", *, end=None, start=None, tenant=None, id=None, **extra):
    """Подписка, как её отдаёт API с `2025-03-31.basil`: период — у позиций."""
    item = {"object": "subscription_item"}
    if end is not None:
        item["current_period_end"] = int(end.timestamp())
    if start is not None:
        item["current_period_start"] = int(start.timestamp())
    return {
        "object": "subscription",
        "id": id or f"sub_{uuid.uuid4().hex[:10]}",
        "status": status,
        "items": {"object": "list", "data": [item]},
        "metadata": {"tenant_id": str(tenant.pk)} if tenant is not None else {},
        **extra,
    }


class FakeSubscriptions:
    """`v1.subscriptions` клиента Stripe: `customers` — что вернёт `list` по каждому клиенту.

    Поиск идёт по тем же строкам; `index` — устаревший индекс (то, что поиск ещё помнит).
    Ответы — настоящие `StripeObject` (без `.get`, не `dict`), как в бою."""

    def __init__(self, customers):
        self.customers = {c: list(rows) for c, rows in customers.items()}
        self.missing = set()
        self.index = None
        self.has_more = False
        self.error = None
        self.search_error = None
        self.calls = []
        self.timeouts = []
        self.on_call = lambda name: None

    @staticmethod
    def _answer(rows, kind, **extra):
        body = {"object": kind, "data": rows, **extra}
        return stripe.StripeObject.construct_from(body, "sk_test")

    def list(self, params=None, options=None):
        customer = params["customer"]
        self.calls.append(("list", customer))
        self.on_call("list")
        if self.error:
            raise self.error
        assert params["status"] == "all", "без status=all отменённые подписки не видны"
        if customer in self.missing:
            raise stripe.error.InvalidRequestError(
                "No such customer: secret@example.org", param="customer", code="resource_missing"
            )
        rows = [{"customer": customer, **row} for row in self.customers.get(customer, [])]
        return self._answer(rows, "list", has_more=self.has_more)

    def search(self, params=None, options=None):
        self.calls.append(("search", params["query"]))
        self.on_call("search")
        if self.error or self.search_error:
            raise self.error or self.search_error
        source = self.customers if self.index is None else self.index
        rows = [
            {"customer": customer, **row}
            for customer, subs in source.items()
            for row in subs
            if row["metadata"].get("tenant_id")
            and f'metadata["tenant_id"]:"{row["metadata"]["tenant_id"]}"' == params["query"]
        ]
        return self._answer(rows, "search_result", has_more=False, next_page=None)


def patch_subscriptions(monkeypatch, **customers):
    """`patch_subscriptions(monkeypatch, cus_x=[sub("active")])` — что сейчас знает Stripe."""
    fake = FakeSubscriptions(customers)
    client = _NS()
    client.v1 = _NS()
    client.v1.subscriptions = fake

    def build(timeout):
        fake.timeouts.append(timeout)
        return client

    monkeypatch.setattr(connect, "_sync_client", build, raising=False)
    return fake


def warned(tenant, at=None):
    """34-BR: письмо о неоплате почта приняла (`at`; по умолчанию — в день неоплаты): без него за
    неоплату не закрывают. → бизнес."""
    from apps.billing import closing
    from apps.notifications.models import Notification

    tenant.refresh_from_db(fields=["subscription_ends_at"])
    if closing.warned_at(tenant) is None:
        Notification.objects.create(
            dedupe_key=f"{closing._case(tenant)}first",
            type="subscription_unpaid",
            recipient="chef@example.de",
            status="sent",
            sent_at=at or tenant.subscription_ends_at,
        )
    return tenant
