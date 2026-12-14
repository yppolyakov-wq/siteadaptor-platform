# FB-33 стопка 27 — передача волны A (сессия 27-A, 2026-12-14)

Ветка `claude/fb33-stack27` от `claude/s27-plan` @ `91738cf`. План — `docs/fb33-stack27-plan-2026-12-14.md`
(ответы владельца вписаны в §3 первым коммитом). Сессия упёрлась в потолок контекста 180 тыс. (T-68) на 27c.

## Сделано (коммиты по порядку)
| Срез | Коммит | Что |
|---|---|---|
| P0 | `d7eaaca` | ответы владельца на 11 вопросов — §3 плана, статус «утверждён» |
| P0 | `c099f6e` | якорь `fb33-stack-anchor-s27` в пяти `.po`; строки §5.2 (27b тема/тело, 27g две строки) во все пять; замок `apps/core/tests/test_fb33_s27_p0.py` (зелёный, s26 тоже зелёный) |
| 27a | красные замки → код | `apps/events/tests/test_fb33_s27a_mandate.py`; код: `billing/webhooks.py` (`_epoch_to_dt` ловит `ValueError/TypeError/OverflowError/OSError` → WARNING + `None`; `_period_end` отдаёт `datetime`, мусорные позиции `items.data[]` пропускает; `past_due`/`unpaid` при пустом `subscription_ends_at` — WARNING), `billing/connect.py` (`logger`, `INSTALLMENT_KIND`, `mandate_from_payment_intent(tenant_schema=…)` + `_check_installment_meta`: чужие `tenant_schema`/`kind` → `MandateMismatch(final)`, ключей нет → WARNING и допуск), `events/payments.py` (вебхук первой доли: Stripe ответил без мандата или `resource_missing` → `_mark_no_mandate_safely` — общая обёртка с проходом; проход сортирует доли `plan__updated_at, plan_id, sequence`; неудачное чтение → `_touch(plan)`); `test_fb33_s26b_mandate.py` — в `call_args` добавлен `tenant_schema` |
| 27b | красные замки → код | `apps/events/tests/test_fb33_s27b_offline.py`; код: `events/payments.py` (`OFFLINE_OWNER_DAYS=3`, `OFFLINE_EVENT_DAYS=1`, `_offline_too_long`, `_mail_offline_safely`; ветка `NO_ANSWER_ERRORS` в `_charge_one` → `transaction.on_commit(..., robust=True)`; `IN_FLIGHT` не пишет), `events/notifications.py::enqueue_installment_offline` (ключ `installment:<доля>:offline:owner` — префикс уже в `OWNER_MAIL_KEYS`, правка `dsgvo.py` не нужна), шаблоны `templates/emails/installment_offline{,_subject}.txt` |

Локально зелёные: `test_fb33_s27a_mandate.py`, `test_fb33_s27b_offline.py`, `test_fb33_s26b_mandate.py`,
`test_fb33_s26a_stripe_rest.py`, `billing/tests/test_webhooks.py`, `events/tests/test_installment_payment.py`,
`crm/tests -k "owner_mail or registry or dsgvo"`. `test_fb33_e1_review_fixes.py::test_waitlist_success_*` падает
локально и на базе без правок (не наше — протухшие `.mo`/CSS локально; сверить по CI).

## Не доиграло (сделать волне B / новой сессии 27-A2 до волны B)
1. **27c — не начат кодом.** Замки-черновик — ниже (§«Черновик замков 27c»): положить в
   `apps/billing/tests/test_fb33_s27c_platform_client.py`, закоммитить красными, затем код:
   `apps/billing/services.py` — снять `_client()`/`stripe.api_key`; вызовы через `connect._platform_client()`:
   `v1.customers.create(params=…)`, `v1.checkout.sessions.create(params=…)` (×3, включая featured и повтор без купона
   на `InvalidRequestError`), `v1.billing_portal.sessions.create(params=…)`, `v1.invoice_items.create(params=…,
   options={"idempotency_key": …})`; чтение `connect._val(obj, "id"/"url")`; снять мёртвый `connect._client`
   (`connect.py:84-86`, вызовов нет). Старые тесты, патчащие `stripe.Customer/checkout.Session.create`, перевести на
   подмену `connect._platform_client`: `billing/tests/test_services.py` (3), `billing/tests/test_featured.py` (3),
   `partners/tests/test_partners.py` (2); `test_fb33_d1_timeouts.py::no_global_calls` — проверить.
   `billing/views.py:150` (`StripeError` без лога) — у 27c по плану.
2. **27d** — не начат (план §1.1, замки §6: 60 билетов → 3 прохода, одна сводка; билет падает всегда — нет цикла).
3. **Гейт `preflight.py --slice` не прогнан** (потолок). Ruff прошёл коммит-хуком на каждом коммите.
4. **Ревью ECC не проводилось** (django-reviewer, security-reviewer, silent-failure-hunter — по 27a–27d одним кругом
   после 27c/27d). `plan_check --verify` не прогнан.
5. Не записано: `docs/build-log.md`, `docs/task-catalog.md`, `docs/skill-feedback.md` — при закрытии волны.

## Что знать волне B
- `parse_amount` и формы — без пересечений с волной A. `apps/events/payments.py` после 27a/27b: новые имена
  `_mark_no_mandate_safely`, `_touch`, `_offline_too_long`, `_mail_offline_safely`, константы
  `OFFLINE_OWNER_DAYS`, `OFFLINE_EVENT_DAYS`; `connect.INSTALLMENT_KIND`.
- Тесты с письмами после коммита: колбэки `django_capture_on_commit_callbacks` должны выполняться ВНУТРИ `mock.patch`
  письма (иначе подмена снята раньше колбэка) — грабля для `docs/pitfalls.md`/`skill-feedback.md`.
- У `Notification` тела нет полем — `payload["body"]`.

## Черновик замков 27c
```python
"""FB-33 27c (roadmap `25a-rest`, план стопки 27 §1.1; ответ владельца 9 — поздний возврат
в Celery — следующей стопкой).

Подписка платформы (`apps/billing/services.py`) зовёт Stripe своим клиентом
`connect._platform_client()` (таймаут, ограниченные повторы), а не общим `stripe.*` с глобальным
`api_key`; ответы — объекты SDK (`StripeObject`, без `.get`), читаются `connect._val`. Мёртвый
`connect._client` снят.
"""

import ast
from pathlib import Path

import pytest
import stripe

from apps.billing import connect, services
from apps.tenants.tests.factories import TenantFactory

SERVICES = Path(services.__file__)


class _Svc:
    def __init__(self, log, name, obj):
        self.log, self.name, self.obj = log, name, obj

    def create(self, params=None, options=None):
        self.log.append((self.name, params or {}, options or {}))
        return stripe.StripeObject.construct_from(self.obj, "sk_test")


def fake_platform(monkeypatch, log=None):
    """Подмена `connect._platform_client`: ответы — `StripeObject`, вызовы — в `log`."""
    log = [] if log is None else log

    class _NS:
        pass

    v1 = _NS()
    v1.customers = _Svc(log, "customers", {"id": "cus_p"})
    v1.checkout = _NS()
    v1.checkout.sessions = _Svc(log, "checkout", {"id": "cs_1", "url": "https://co"})
    v1.billing_portal = _NS()
    v1.billing_portal.sessions = _Svc(log, "portal", {"id": "bps_1", "url": "https://portal"})
    v1.invoice_items = _Svc(log, "invoice_items", {"id": "ii_1"})
    client = _NS()
    client.v1 = v1
    monkeypatch.setattr(connect, "_platform_client", lambda: client)
    return log


@pytest.fixture
def no_global_stripe(monkeypatch):
    def refuse(*a, **k):
        pytest.fail("вызов через общий клиент stripe.*")

    for target in (
        stripe.Customer,
        stripe.checkout.Session,
        stripe.billing_portal.Session,
        stripe.InvoiceItem,
    ):
        monkeypatch.setattr(target, "create", refuse)


def test_services_has_no_global_api_key():
    src = SERVICES.read_text(encoding="utf-8")
    assert "stripe.api_key" not in src
    tree = ast.parse(src)
    bad = [
        ast.unparse(n)
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "get"
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id in {"customer", "session", "item"}
    ]
    assert not bad, bad


def test_connect_dead_client_removed():
    assert not hasattr(connect, "_client")


@pytest.mark.django_db
def test_subscription_calls_go_through_platform_client(monkeypatch, no_global_stripe, settings):
    settings.STRIPE_PRICE_ID = "price_1"
    log = fake_platform(monkeypatch)
    tenant = TenantFactory(stripe_customer_id="")
    assert services.ensure_stripe_customer(tenant) == "cus_p"
    tenant.refresh_from_db()
    assert tenant.stripe_customer_id == "cus_p"
    assert services.create_checkout_session(tenant, success_url="s", cancel_url="c") == (
        "https://co"
    )
    assert services.create_billing_portal_session(tenant, return_url="r") == "https://portal"
    assert (
        services.create_usage_invoice_item(tenant, amount_cents=500, description="Mai")
        == "ii_1"
    )
    names = [n for n, _p, _o in log]
    assert names == ["customers", "checkout", "portal", "invoice_items"]
    _n, params, options = log[-1]
    assert params["amount"] == 500 and params["customer"] == "cus_p"
    assert options == {"idempotency_key": f"usage-fee:{tenant.pk}:Mai"}


@pytest.mark.django_db
def test_partner_coupon_refused_retries_without_discount(monkeypatch, no_global_stripe):
    calls = []

    class _Sessions:
        def create(self, params=None, options=None):
            calls.append(params)
            if "discounts" in params:
                raise stripe.error.InvalidRequestError("No such coupon", param="coupon")
            return stripe.StripeObject.construct_from({"url": "https://plain"}, "sk_test")

    fake_platform(monkeypatch)
    monkeypatch.setattr(connect._platform_client().v1.checkout, "sessions", _Sessions())
    monkeypatch.setattr(services, "_partner_discounts", lambda t: {"discounts": [{"coupon": "x"}]})
    tenant = TenantFactory(stripe_customer_id="cus_have")
    url = services.create_checkout_session(tenant, success_url="s", cancel_url="c")
    assert url == "https://plain"
    assert len(calls) == 2 and "discounts" not in calls[1]


@pytest.mark.django_db
def test_featured_checkout_through_platform_client(monkeypatch, no_global_stripe):
    from apps.billing.featured import get_plans

    log = fake_platform(monkeypatch)
    tenant = TenantFactory(stripe_customer_id="cus_have")
    days = get_plans()[0].days
    url = services.create_featured_checkout_session(
        tenant,
        listing_kind="stay",
        source_ref="1",
        days=days,
        title="T",
        success_url="s",
        cancel_url="c",
    )
    assert url == "https://co"
    assert log[0][0] == "checkout" and log[0][1]["mode"] == "payment"
```

## Итог сессии 27-A2 (доделка волны A, 2026-12-14)
- **27c** — замки `apps/billing/tests/test_fb33_s27c_platform_client.py` (+ лог отказа обмена OAuth) → код: `billing/services.py`
  зовёт `connect._platform_client()` (`v1.customers/checkout.sessions/billing_portal.sessions/invoice_items.create(params=…)`,
  ключ usage-fee — в `options`), ответы через `connect._val`, ответ без `id`/`url` — `stripe.error.APIError`; глобальный
  `stripe.api_key` и мёртвый `connect._client` сняты; `billing/views.py::payments_callback` — WARNING с `exc_info`. Старые тесты
  переведены на подмену `apps/billing/tests/platform_fake.py::patch_platform`; фикстура D4a больше не подменяет `_client`.
- **27d** — замки `apps/events/tests/test_fb33_s27d_mass_cancel.py` → код: `services.cancel_event_tickets_pass`,
  `finish_with_rest`, константы `REFUND_CALLS_MAX=25`, `CANCEL_PASSES_MAX=40`, `CANCEL_PASS_COUNTDOWN=60`;
  `cancel_event_tickets_now(limit, exclude, carry)` — сводка только без остатка; задача `cancel_event_tickets(pass_no, failed,
  carry)` ставит себя `apply_async(countdown=60)`; падение прохода — ERROR и повтор (номер прохода растёт) или сводка с остатком.
- **Гейт:** `preflight --slice` — 3983 passed (до правок ревью); `plan_check --verify` P0, 27a–27d — чисто.
- **Ревью одним кругом** (django-reviewer, security-reviewer, silent-failure-hunter): 0 CRITICAL / 0 HIGH / 6 MEDIUM.
  Исправлено замками: обрыв цепочки 27d при падении прохода (все трое), потерянная сводка без адреса/при сбое `notify` → ERROR,
  окончательный `MandateMismatch` в вебхуке первой доли → отметка сразу и ERROR. В roadmap: `27c-checkout-500` (кабинет не
  ловит `StripeError` подписки — 500, было и до 27c), `27d-dup-chain` (повторная доставка задачи — две цепочки, сводка одна;
  вместе с beat-страховкой), `27a–27d-low`.
- `test_fb33_e1_review_fixes::test_waitlist_success_*` — в `--slice` не входит; сверка по CI 49356793496 (на момент пуша
  ещё шёл) — за диспетчером.

## Что знать волне B (дополнение 27-A2)
- `apps/events/services.py`: новые `cancel_event_tickets_pass`, `finish_with_rest`, `_json_pk`; `_notify_owner_event_cancelled`
  пишет ERROR при потере сводки. `apps/events/tasks.py` получил модульный `logger`.
- Подмена Stripe для подписки платформы в тестах — только `platform_fake.patch_platform` (не `stripe.X.create`).
- Скиллы `django-celery` и `error-handling` в 27-A2 не грузились (экономия контекста); правила взяты из `sa-deals-money`.
