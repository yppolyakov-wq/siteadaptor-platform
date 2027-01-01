"""FB-33 34-S: «Abo & Rechnung» и импорт показывают ответ человеку, а статус подписки — словами.

Стенд: Stripe не ответил или подписка уже оплачена — кнопка «Jetzt bezahlen» возвращала тот же экран
без единого слова: сообщение писали, шаблон его не выводил. Так же молчал отказ нечитаемого файла."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
import stripe
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.billing import state_machine, views
from apps.core.models import Membership
from apps.events.models import Event
from apps.events.views import event_feature_checkout
from apps.imports import views as import_views
from apps.promotions.models import Promotion
from apps.promotions.views import promotion_feature_checkout
from apps.tenants.tests.factories import TenantFactory

ROOT = Path(__file__).resolve().parents[3]
STATUSES = (
    state_machine.TRIAL,
    state_machine.TRIAL_EXPIRED,
    state_machine.ACTIVE,
    state_machine.PAST_DUE,
    state_machine.SUSPENDED,
    state_machine.CANCELED,
)


def _page(view, status=state_machine.PAST_DUE, text="", **kw):
    tenant = TenantFactory(subscription_status=status, **kw)
    user = get_user_model().objects.create_user(username=f"u{tenant.pk}", email="u@example.de")
    Membership.objects.create(user=user, role="owner")
    request = RequestFactory().get("/dashboard/billing/")
    request.user, request.tenant, request.session = user, tenant, SessionStore()
    request._messages = FallbackStorage(request)
    if text:
        messages.error(request, text)
    return view(request).content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("view", [views.billing, import_views.import_start])
def test_the_page_shows_the_message(view, settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    html = _page(view, text="Stripe antwortet nicht")
    assert re.search(r'role="alert"[^>]*>Stripe antwortet nicht<', html)


@pytest.mark.parametrize(
    "path",
    [
        p.relative_to(ROOT).as_posix()
        for folder in ("billing", "imports")
        for p in sorted((ROOT / "templates" / folder).glob("[!_]*.html"))
        if "tenant/_base_dashboard.html" in p.read_text(encoding="utf-8")
        and p.name not in ("import_map.html", "import_preview.html")  # сюда с сообщением не ведут
    ],
)
def test_every_screen_people_are_sent_to_shows_messages(path):
    """`billing/views.py` и `imports/views.py` отвечают сообщением и переходом на эти экраны."""
    source = (ROOT / path).read_text(encoding="utf-8")
    assert "tenant/_settings_messages.html" in source or "for m in messages" in source


@pytest.mark.django_db
@pytest.mark.parametrize("lang", ["de", "ru"])
@pytest.mark.parametrize("status", STATUSES)
def test_the_status_is_a_word_not_a_code(status, lang, settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    with translation.override(lang):
        html = _page(views.billing, status)
        label = str(views.STATUS_LABELS[status])
    shown = re.search(r"data-subscription-status[^>]*>([^<]+)<", html).group(1)
    assert shown == label != status


def test_the_table_of_imports_does_not_widen_the_phone_screen():
    """Стенд, 390 px: таблица прежних импортов растягивала сетку — карточка загрузки уходила за правый
    край и обрезалась. `grid-cols-1` — колонка не шире экрана, таблица прокручивается в своей рамке."""
    source = (ROOT / "templates/imports/import_start.html").read_text(encoding="utf-8")
    grid = re.search(r'<div class="([^"]*)" data-d7-cols>', source).group(1).split()
    assert "grid-cols-1" in grid
    assert re.search(r'<div class="ui-card overflow-x-auto">\s*<table', source)


# --- продвижение: Stripe не ответил (27c-checkout-500) ---------------------------------------


def _silent(*args, **kw):
    raise stripe.error.APIConnectionError("down")


def _buy(view, pk, monkeypatch, settings, days="7"):
    settings.ROOT_URLCONF = "config.urls_tenant"
    settings.STRIPE_TEST_SECRET_KEY = "sk_test_x"  # noqa: S105
    monkeypatch.setattr("apps.billing.services.create_featured_checkout_session", _silent)
    request = RequestFactory().post("/x/", {"days": days})
    request.user = get_user_model().objects.create_user(username="o", email="o@example.de")
    request.tenant, request.session = TenantFactory(), SessionStore()
    request._messages = FallbackStorage(request)
    response = view(request, pk)
    return response, [str(m) for m in messages.get_messages(request)]


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["promotion", "event"])
def test_silent_stripe_is_a_message_on_the_promote_page(kind, monkeypatch, settings):
    now = timezone.now()
    if kind == "promotion":
        monkeypatch.setattr("apps.aggregator.tasks.sync_listing", lambda *a: "")
        row = Promotion.objects.create(title={"de": "A"}, status="active", starts_at=now)
        view, url = promotion_feature_checkout, f"/promotions/{row.pk}/feature/"
    else:
        monkeypatch.setattr("apps.aggregator.tasks.sync_event_listing", lambda *a: "")
        row = Event.objects.create(title="F", status="published", starts_at=now + timedelta(days=9))
        view, url = event_feature_checkout, f"/dashboard/events/{row.pk}/feature/"
    with translation.override("de"):
        response, said = _buy(view, row.pk, monkeypatch, settings)
    assert (response.status_code, response["Location"]) == (302, url)
    assert said and "Stripe antwortet gerade nicht" in said[0]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "error",
    [
        stripe.error.InvalidRequestError("No such customer", "customer"),
        stripe.error.AuthenticationError("bad key"),
        stripe.error.PermissionError("not allowed"),
    ],
)
def test_a_refusal_of_stripe_does_not_ask_to_try_again(error, monkeypatch, settings):
    """34-Z: Stripe ответил отказом (клиент удалён, ключ) — повтор не поможет, просим написать нам."""
    monkeypatch.setattr("apps.aggregator.tasks.sync_listing", lambda *a: "")
    row = Promotion.objects.create(title={"de": "A"}, status="active", starts_at=timezone.now())

    def refuse(*args, **kw):
        raise error

    with translation.override("de"):
        monkeypatch.setattr(f"{__name__}._silent", refuse)
        _, said = _buy(promotion_feature_checkout, row.pk, monkeypatch, settings)
    assert said == ["Die Zahlung lässt sich gerade nicht öffnen. Bitte schreiben Sie uns."]


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["promotion", "event"])
def test_forged_days_are_a_message_not_a_crash(kind, monkeypatch, settings):
    """34-Z: «²» проходит `isdigit`, а `int` на нём падает."""
    now = timezone.now()
    if kind == "promotion":
        row = Promotion.objects.create(title={"de": "A"}, status="active", starts_at=now)
        view = promotion_feature_checkout
    else:
        row = Event.objects.create(title="F", status="published", starts_at=now + timedelta(days=9))
        view = event_feature_checkout
    response, said = _buy(view, row.pk, monkeypatch, settings, days="²")
    assert response.status_code == 302 and len(said) == 1
