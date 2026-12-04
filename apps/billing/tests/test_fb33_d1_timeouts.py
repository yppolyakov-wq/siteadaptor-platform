"""FB-33 D1 (S13-timeouts): возврат и создание Checkout на connected account идут своим
клиентом Stripe с таймаутом и ограниченным числом сетевых повторов — параметры на вызов,
общие настройки `stripe.*` (их делят вебхук и dj-stripe) не трогаются. Повтор POST безопасен:
ключ идемпотентности один на все попытки. «Не ответил» доходит до вызывающего исключением."""

import json

import pytest
import stripe

from apps.billing import connect

SESSION = {
    "connect_id": "acct_1",
    "amount_cents": 1500,
    "product_name": "Bestellung B-1",
    "metadata": {"kind": "order", "order_id": "o1"},
    "success_url": "https://s",
    "cancel_url": "https://c",
}


class _Recorder:
    """Клиент оплат без сети: что и с какими опциями ушло бы в Stripe."""

    def __init__(self, result=None, error=None):
        self.calls = []
        self.accounts = []
        self.result, self.error = result, error

    def client(self, connect_id):
        rec = self
        rec.accounts.append(connect_id)

        def call(name):
            def create(params=None, options=None):
                rec.calls.append((name, params, options))
                if rec.error is not None:
                    raise rec.error
                return rec.result

            return create

        class _Sessions:
            create = staticmethod(call("checkout"))

        class _Refunds:
            create = staticmethod(call("refund"))

        class _Intents:
            create = staticmethod(call("intent"))

        class _V1:
            refunds = _Refunds
            payment_intents = _Intents

            class checkout:  # noqa: N801
                sessions = _Sessions

        class _Client:
            v1 = _V1

        return _Client


@pytest.fixture
def no_global_calls(monkeypatch):
    """Старый путь через общие настройки `stripe.*` больше не используется."""

    def refuse(*a, **k):
        pytest.fail("вызов через общий клиент stripe.*")

    monkeypatch.setattr(stripe.Refund, "create", refuse)
    monkeypatch.setattr(stripe.checkout.Session, "create", refuse)


def test_payment_client_has_timeout_and_bounded_retries(monkeypatch):
    seen = {}

    class _Fake:
        def __init__(self, api_key, **kw):
            seen.update(kw)

    monkeypatch.setattr(stripe, "StripeClient", _Fake)
    connect._payment_client("acct_x")
    assert seen["stripe_account"] == "acct_x"
    assert seen["max_network_retries"] == connect.PAYMENT_RETRIES
    assert getattr(seen["http_client"], "_timeout", None) == connect.PAYMENT_TIMEOUT
    assert 0 < connect.PAYMENT_TIMEOUT < 80  # короче умолчания библиотеки
    # худший случай (все попытки до таймаута) укладывается в таймаут веб-воркера (60 с)
    assert connect.PAYMENT_TIMEOUT * (connect.PAYMENT_RETRIES + 1) < 60


def test_no_secret_key_is_refused_locally(settings, no_global_calls):
    """Ключа нет — отказ тем же исключением, что раньше, и без запроса в сеть."""
    settings.STRIPE_LIVE_MODE = False
    settings.STRIPE_TEST_SECRET_KEY = ""
    with pytest.raises(stripe.error.AuthenticationError):
        connect.refund(connect_id="acct_1", payment_intent="pi_9", idempotency_key="k")
    with pytest.raises(stripe.error.AuthenticationError):
        connect.connected_checkout_session(**SESSION)


def test_global_stripe_settings_untouched(monkeypatch, no_global_calls):
    rec = _Recorder(result={"url": "u", "id": "cs_1"})
    monkeypatch.setattr(connect, "_payment_client", rec.client, raising=False)
    before = (stripe.max_network_retries, stripe.default_http_client)
    connect.refund(connect_id="acct_1", payment_intent="pi_1", idempotency_key="k")
    connect.connected_checkout_session(**SESSION)
    assert (stripe.max_network_retries, stripe.default_http_client) == before


def test_refund_full_goes_through_payment_client(monkeypatch, no_global_calls):
    rec = _Recorder()
    monkeypatch.setattr(connect, "_payment_client", rec.client, raising=False)
    connect.refund(connect_id="acct_1", payment_intent="pi_9", idempotency_key="refund-pi_9")
    assert rec.accounts == ["acct_1"]
    assert rec.calls == [("refund", {"payment_intent": "pi_9"}, {"idempotency_key": "refund-pi_9"})]


def test_refund_partial_and_without_key(monkeypatch, no_global_calls):
    rec = _Recorder()
    monkeypatch.setattr(connect, "_payment_client", rec.client, raising=False)
    connect.refund(
        connect_id="acct_1", payment_intent="pi_9", idempotency_key="part-700", amount_cents=700
    )
    connect.refund(connect_id="acct_1", payment_intent="pi_9")
    assert rec.calls[0] == (
        "refund",
        {"payment_intent": "pi_9", "amount": 700},
        {"idempotency_key": "part-700"},
    )
    # своего ключа нет — не подставляем пустой: ключ на запрос ставит библиотека
    assert rec.calls[1] == ("refund", {"payment_intent": "pi_9"}, {})


@pytest.mark.parametrize(
    "exc",
    [
        stripe.error.APIConnectionError("timeout", should_retry=True),
        stripe.error.InvalidRequestError("charge_already_refunded", "payment_intent"),
    ],
)
def test_refund_failure_reaches_the_caller(monkeypatch, exc):
    """Таймаут не превращается в «успех»: вызывающий ставит «Rückerstattung offen»."""
    rec = _Recorder(error=exc)
    monkeypatch.setattr(connect, "_payment_client", rec.client, raising=False)
    with pytest.raises(type(exc)):
        connect.refund(connect_id="acct_1", payment_intent="pi_9", idempotency_key="k")


def test_checkout_goes_through_payment_client(monkeypatch, no_global_calls, settings):
    settings.BILLING_APPLICATION_FEE_PERCENT = {}
    rec = _Recorder(result={"url": "https://checkout/1", "id": "cs_1"})
    monkeypatch.setattr(connect, "_payment_client", rec.client, raising=False)
    assert connect.connected_checkout_session(**SESSION) == "https://checkout/1"
    assert connect.connected_checkout(**SESSION, expires_at=1900000000) == (
        "https://checkout/1",
        "cs_1",
    )
    assert connect.installment_checkout_session(**SESSION) == "https://checkout/1"
    assert rec.accounts == ["acct_1"] * 3
    plain, held, installment = (params for _, params, _ in rec.calls)
    assert "stripe_account" not in plain  # аккаунт — у клиента, не в параметрах запроса
    assert plain["mode"] == "payment" and plain["metadata"] == SESSION["metadata"]
    assert plain["line_items"][0]["price_data"]["unit_amount"] == 1500
    assert held["expires_at"] == 1900000000
    assert installment["customer_creation"] == "always"
    assert installment["payment_intent_data"]["setup_future_usage"] == "off_session"


def test_checkout_timeout_reaches_the_caller(monkeypatch):
    rec = _Recorder(error=stripe.error.APIConnectionError("timeout", should_retry=True))
    monkeypatch.setattr(connect, "_payment_client", rec.client, raising=False)
    with pytest.raises(stripe.error.APIConnectionError):
        connect.connected_checkout_session(**SESSION)


def test_checkout_result_read_from_a_real_stripe_object(monkeypatch):
    """Ответ своего клиента — `StripeObject`, не словарь: чтения `["url"]` и `.get("id")`
    работают и на нём (`.get` объекту возвращает dj-stripe, `djstripe/_stripe_compat.py`)."""
    session = stripe.checkout.Session.construct_from(
        {"id": "cs_real", "url": "https://checkout/real"}, "sk_test_x"
    )
    rec = _Recorder(result=session)
    monkeypatch.setattr(connect, "_payment_client", rec.client, raising=False)
    assert connect.connected_checkout(**SESSION) == ("https://checkout/real", "cs_real")
    rec.result = stripe.checkout.Session.construct_from({"url": "https://checkout/x"}, "sk")
    assert connect.connected_checkout(**SESSION) == ("https://checkout/x", "")


class _FlakyHTTP(stripe.HTTPClient):
    """Транспорт: первые `fail` попыток — таймаут, затем ответ 200; заголовки — в `seen`."""

    name = "flaky"

    def __init__(self, fail=1, **kw):
        super().__init__()
        self.fail, self.seen = fail, []

    def _sleep_time_seconds(self, num_retries, response=None):
        return 0

    def request(self, method, url, headers, post_data=None):
        self.seen.append(dict(headers))
        if len(self.seen) <= self.fail:
            raise stripe.error.APIConnectionError("timed out", should_retry=True)
        body = {"id": "re_1", "object": "refund", "url": "https://checkout/1"}
        return json.dumps(body).encode(), 200, {}

    def close(self):
        pass


@pytest.fixture
def flaky(monkeypatch, settings, no_global_calls):
    settings.STRIPE_LIVE_MODE = False
    settings.STRIPE_TEST_SECRET_KEY = "sk_test_d1"
    made = []

    def build(timeout=None, **kw):
        made.append(_FlakyHTTP(fail=build.fail))
        return made[-1]

    build.fail = 1
    build.made = made
    monkeypatch.setattr(stripe, "RequestsClient", build)
    return build


def _keys(http):
    return [h.get("Idempotency-Key") for h in http.seen]


def test_network_retry_of_refund_reuses_our_idempotency_key(flaky):
    """Двойной возврат недопустим: повтор после таймаута идёт с тем же ключом."""
    assert connect.PAYMENT_RETRIES >= 1
    connect.refund(connect_id="acct_1", payment_intent="pi_9", idempotency_key="refund-pi_9")
    http = flaky.made[-1]
    assert _keys(http) == ["refund-pi_9"] * 2
    assert {h.get("Stripe-Account") for h in http.seen} == {"acct_1"}


def test_network_retry_without_own_key_reuses_the_generated_one(flaky):
    """Своего ключа нет (Checkout): библиотека ставит ключ сама — один на все попытки."""
    connect.connected_checkout_session(**SESSION)
    keys = _keys(flaky.made[-1])
    assert len(keys) == 2 and keys[0] and keys[0] == keys[1]
    connect.refund(connect_id="acct_1", payment_intent="pi_9")
    keys = _keys(flaky.made[-1])
    assert len(keys) == 2 and keys[0] and keys[0] == keys[1]


def test_retries_are_bounded_then_the_error_surfaces(flaky):
    flaky.fail = 99
    with pytest.raises(stripe.error.APIConnectionError):
        connect.refund(connect_id="acct_1", payment_intent="pi_9", idempotency_key="k")
    assert len(flaky.made[-1].seen) == connect.PAYMENT_RETRIES + 1


# --- правки ревью (круг 1) ---------------------------------------------------------


def test_payment_timeout_is_split_and_fits_the_web_worker(monkeypatch):
    """Таймаут `requests` — отдельно на соединение и на чтение; худший случай считается по
    обоим, по всем попыткам и с паузами между ними."""
    seen = {}

    class _Fake:
        def __init__(self, api_key, **kw):
            seen.update(kw)

    monkeypatch.setattr(stripe, "StripeClient", _Fake)
    connect._payment_client("acct_x")
    assert seen["http_client"]._timeout == (
        connect.PAYMENT_CONNECT_TIMEOUT,
        connect.PAYMENT_TIMEOUT,
    )
    attempts = connect.PAYMENT_RETRIES + 1
    pauses = connect.PAYMENT_RETRIES * stripe.HTTPClient.MAX_DELAY
    worst = (connect.PAYMENT_CONNECT_TIMEOUT + connect.PAYMENT_TIMEOUT) * attempts + pauses
    # gunicorn: 180 с в проде (`docker-compose.prod.yml`), 60 с — умолчание образа (`Dockerfile`)
    assert worst < 60


def test_tests_cannot_reach_stripe_over_http(settings):
    """Предохранитель корневого `conftest.py`: настоящий транспорт Stripe в тестах не ходит в
    сеть, а валит тест — забытый мок виден сразу, а не «401 от api.stripe.com»."""
    assert getattr(stripe.RequestsClient.request, "blocked_in_tests", False)  # до вызова
    settings.STRIPE_LIVE_MODE = False
    settings.STRIPE_TEST_SECRET_KEY = "sk_test_guard"
    client = connect._payment_client("acct_guard")
    with pytest.raises(pytest.fail.Exception, match="real Stripe HTTP in tests"):
        client.v1.refunds.create(params={"payment_intent": "pi_guard"})


def test_own_test_transports_are_not_blocked():
    assert not getattr(_FlakyHTTP.request, "blocked_in_tests", False)
