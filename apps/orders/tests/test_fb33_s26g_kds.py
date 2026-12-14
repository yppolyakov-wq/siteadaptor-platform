"""FB-33 стопка 26, срез 26g (24B (5)): KDS без JS и с читалкой.

- форма действия — настоящая (`action=` + `method="post"`): без JS «Annehmen»/«Fertig» работают;
- `kitchen_action` без `HX-Request` — редирект на доску, с `HX-Request` — партиал;
- фокус после перерисовки доски — по `id` кнопки, иначе на заголовок; новые заказы — вежливая
  live-строка вне `#kds-board`, текст — `blocktrans count` (вопрос 6 плана).
"""

import re
import uuid
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.urls import reverse
from django.utils import translation

from apps.catalog.tests.factories import ProductFactory
from apps.orders import services, views
from apps.orders.models import Order

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]
BOARD = ROOT / "templates" / "orders" / "_kitchen_board.html"
PAGE = ROOT / "templates" / "orders" / "kitchen.html"


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _req(method="get", path="/dashboard/orders/kitchen/", data=None, **extra):
    request = getattr(RequestFactory(), method)(path, data or {}, **extra)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    owner = uuid.uuid4().hex[:8]
    request.user = get_user_model().objects.create_user(
        username=f"o-{owner}", email=f"o-{owner}@test.de", password="pw12345678"
    )
    return request


def _order():
    return services.create_order(
        items=[(ProductFactory(name={"de": "Brot"}), 2)],
        name="Kunde K",
        email=f"k-{uuid.uuid4().hex[:8]}@test.de",
    )


def test_board_form_works_without_js():
    order = _order()
    with translation.override("de"):
        html = views.kitchen(_req()).content.decode()
    action = reverse("orders:kitchen-action", args=[order.pk])
    form = re.search(r"<form[^>]*" + re.escape(action) + r"[^>]*>", html).group(0)
    assert f'action="{action}"' in form
    assert 'method="post"' in form


def test_action_without_htmx_redirects_to_board():
    order = _order()
    resp = views.kitchen_action(_req("post", data={"action": "confirmed"}), pk=order.pk)
    order.refresh_from_db()
    assert order.status == Order.STATUS_CONFIRMED
    assert resp.status_code == 302
    assert resp["Location"] == reverse("orders:kitchen")


def test_action_with_htmx_renders_partial():
    order = _order()
    req = _req("post", data={"action": "confirmed"}, HTTP_HX_REQUEST="true")
    resp = views.kitchen_action(req, pk=order.pk)
    assert resp.status_code == 200
    assert 'id="kds-board"' in resp.content.decode()


def test_cards_carry_order_id_for_the_client_counter():
    order = _order()
    html = views.kitchen_board(_req()).content.decode()
    assert f'data-order-id="{order.pk}"' in html


def test_live_region_outside_board_and_focus_restore():
    page = PAGE.read_text()
    board = BOARD.read_text()
    # live-строка — на странице, не в перерисовываемом партиале
    assert re.search(
        r'aria-live="polite"[^>]*data-kds-live|data-kds-live[^>]*aria-live="polite"', page
    )
    assert "data-kds-live" not in board
    # текст — blocktrans count с тем же msgid, что в каталогах
    assert "neue Bestellung{% plural %}" in page and "count counter=" in page
    # клиент: после перерисовки — фокус по id, иначе на заголовок доски
    assert "htmx:afterSwap" in page and "data-order-id" in page
    assert 'id="kds-title"' in page and 'tabindex="-1"' in page


def test_new_order_texts_cover_every_count_on_the_board():
    _order()
    with translation.override("de"):
        html = views.kitchen(_req()).content.decode()
    assert "1 neue Bestellung<" in html and "2 neue Bestellungen<" in html
    assert html.count("data-kds-new=") == views.KDS_MAX_ORDERS


def test_live_counts_only_new_orders_k6():
    """Ревью 26-C2 (MEDIUM, django + a11y): live-строка считает только заказы со статусом
    «new» без брошенного Checkout (K-6) — карточка с `data-kds-new-order`; заказ, поднятый из
    хвоста переполнения, не «новый»; рост скрытых новых (`data-kds-hidden-new`) — считается."""
    paid = _order()
    html = views.kitchen_board(_req()).content.decode()
    assert re.search(rf'data-order-id="{paid.pk}"[^>]*data-kds-new-order', html)
    assert 'data-kds-hidden-new="0"' in html
    paid.status = Order.STATUS_CONFIRMED
    paid.save(update_fields=["status"])
    html = views.kitchen_board(_req()).content.decode()
    assert "data-kds-new-order" not in html
    page = PAGE.read_text()
    assert "[data-kds-new-order]" in page and "data-kds-hidden-new" in page


def test_unchanged_poll_does_not_swap_board():
    """Ревью a11y 26-C2 (MEDIUM, 2.4.3): поллинг каждые 8 с с той же доской не перерисовывает её
    (фокус и место чтения не сбрасываются) — сравнение текста в `htmx:beforeSwap`."""
    page = PAGE.read_text()
    assert "shouldSwap = false" in page
