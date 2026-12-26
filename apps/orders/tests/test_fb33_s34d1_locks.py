"""FB-33 34d1: один порядок блокировок при продаже — акции, потом товары, потом варианты.

Гонки — на двух настоящих связях: обе стороны останавливаются после ПЕРВОЙ взятой строки (акции,
товара или варианта) и идут дальше вместе. Разный порядок — взаимная блокировка: Postgres обрывает
одну из сторон, покупатель или владелец получает 500. После правки вторая сторона ждёт на первой же
строке, до барьера не доходит, и первая идёт дальше по таймауту.
"""

import re
import threading
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import OperationalError, connection, connections, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.catalog.models import ProductVariant
from apps.catalog.tests.factories import ProductFactory
from apps.core.sale_locks import lock_for_sale
from apps.inventory.models import StockMovement
from apps.orders import editing, returns, services
from apps.orders.models import Order, OrderItem
from apps.orders.state_machine import OrderSM
from apps.promotions import services as promos
from apps.promotions.models import Promotion

pytestmark = pytest.mark.django_db(transaction=True)

LOW = uuid.UUID(int=1)
HIGH = uuid.UUID(int=2**120)
MEET = 1.5  # с: сколько первая сторона ждёт вторую у барьера
WAIT = 20

_TABLES = {
    "promotions_promotion": "promo",
    "catalog_product": "product",
    "catalog_productvariant": "variant",
}
_LOCK = re.compile(
    r'^(?:SELECT .* FROM (?:"\w+"\.)?"(\w+)".* FOR (?:NO KEY )?UPDATE|UPDATE (?:"\w+"\.)?"(\w+)" SET)',
    re.S,
)


def _locked(sql) -> str:
    """Какую из строк продажи берёт запрос: promo | product | variant | ''."""
    found = _LOCK.match(sql)
    return _TABLES.get(found[1] or found[2], "") if found else ""


@pytest.fixture(autouse=True)
def _env():
    yield
    ContentType.objects.clear_cache()


def _product(pk, stock=10, **kw):
    return ProductFactory(id=pk, base_price=Decimal("10.00"), stock_quantity=stock, **kw)


def _promo(product, pk=None, limit=10, **kw):
    now = timezone.now()
    return Promotion.objects.create(
        **({"id": pk} if pk else {}),
        **{
            "title": {"de": "Aktion"},
            "status": "active",
            "product": product,
            "discount_percent": 30,
            "max_per_customer": 9,
            "available_quantity": limit,
            "starts_at": now - timedelta(days=1),
            "ends_at": now + timedelta(days=5),
            **kw,
        },
    )


def _gift(product, **kw):
    return _promo(product, discount_percent=None, metadata={"gift_min_order": "5.00"}, **kw)


@pytest.fixture(params=["left", "right"])
def race(request):
    """Гонка в обоих порядках: кто взял первую строку раньше, решает не планировщик."""
    return lambda *sides: _run(sides if request.param == "left" else sides[::-1])


def _run(sides):
    """Обе стороны в своих связях; вторая начинает, когда первая уже держит строку. → ошибки
    (пусто — обе прошли)."""
    meet = threading.Barrier(len(sides))
    errors, first, started = [], {}, threading.Event()

    def run(n, call):
        def wrapper(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            kind = _locked(sql)
            if kind and n not in first and context["cursor"].rowcount:
                first[n] = kind
                started.set()
                try:
                    meet.wait(MEET)
                except threading.BrokenBarrierError:
                    pass  # вторая ждёт нашу строку — так и должно быть
            return result

        try:
            with connection.execute_wrapper(wrapper), transaction.atomic():
                call()
        except Exception as exc:  # noqa: BLE001 — ошибка потока — в проверку
            errors.append(exc)
        finally:
            started.set()
            connections.close_all()

    threads = [threading.Thread(target=run, args=(n, call)) for n, call in enumerate(sides)]
    for t in threads:
        t.start()
        started.wait(WAIT)
    for t in threads:
        t.join(WAIT)
    assert not any(t.is_alive() for t in threads), "сторона зависла"
    # Жертва взаимной блокировки могла не взять ничего — тогда важнее её ошибка
    assert errors or len(first) == len(sides), f"сторона не взяла ни одной строки: {first}"
    return errors


def _buy(*items, **kw):
    # объекты — свежие: сторона читает их сама, как запрос витрины
    def call():
        fresh = []
        for product, qty in items:
            if isinstance(product, ProductVariant):
                v = ProductVariant.objects.select_related("product").get(pk=product.pk)
                fresh.append((v.product, v, qty))
            else:
                fresh.append((type(product).objects.get(pk=product.pk), qty))
        services.create_order(items=fresh, name="K", **kw)

    return call


def _purchase(promo, qty=1):
    return lambda: promos.purchase(Promotion.objects.get(pk=promo.pk), quantity=qty, name="K")


def _cancel(order, dst="cancelled"):
    return lambda: OrderSM().apply(Order.objects.get(pk=order.pk), dst)


def _stock(obj):
    return type(obj).objects.values_list("stock_quantity", flat=True).get(pk=obj.pk)


def _limit(promo):
    return Promotion.objects.values_list("available_quantity", flat=True).get(pk=promo.pk)


# --- Гонки ---------------------------------------------------------------------


def test_purchase_and_cancel_of_the_same_promotion(race):
    product = _product(LOW)
    promo = _promo(product)
    order = promos.purchase(promo, quantity=2, name="A")
    assert race(_purchase(promo), _cancel(order)) == []
    assert (_stock(product), _limit(promo)) == (9, 9)


def test_purchase_and_position_edit(race):
    product = _product(LOW)
    promo = _promo(product)
    order = promos.purchase(promo, quantity=3, name="A")
    item = order.items.get()
    edit = lambda: editing.set_item_qty(Order.objects.get(pk=order.pk), item.pk, 1)  # noqa: E731
    assert race(_purchase(promo), edit) == []
    assert (_stock(product), _limit(promo)) == (8, 8)


def test_two_carts_with_two_promotions_in_different_order(race):
    a, b = _product(LOW), _product(HIGH)
    pa, pb = _promo(a), _promo(b)
    assert race(_buy((a, 1), (b, 1)), _buy((b, 1), (a, 1))) == []
    assert [_stock(a), _stock(b), _limit(pa), _limit(pb)] == [8, 8, 8, 8]


@pytest.mark.parametrize("dst", ["cancelled", "returned"])
@pytest.mark.parametrize("variant_pk", [None, HIGH, LOW])
def test_buying_and_restocking_two_goods(race, dst, variant_pk):
    """Строки заказа — в порядке корзины, обратном порядку блокировок покупки."""
    a = _product(HIGH if variant_pk == LOW else LOW)
    if variant_pk:
        b = ProductVariant.objects.create(
            id=variant_pk, product=_product(uuid.uuid4(), None), label="M", stock_quantity=10
        )
        order = services.create_order(items=[(b.product, b, 2), (a, 2)], name="A")
    else:
        b = _product(HIGH)
        order = services.create_order(items=[(b, 2), (a, 2)], name="A")
    if dst == "returned":
        Order.objects.filter(pk=order.pk).update(status="picked_up")
    assert race(_buy((a, 1), (b, 1)), _cancel(order, dst)) == []
    assert (_stock(a), _stock(b)) == (9, 9)


def test_buying_and_returning_two_goods(race):
    a, b = _product(LOW), _product(HIGH)
    order = services.create_order(items=[(b, 2), (a, 2)], name="A")
    Order.objects.filter(pk=order.pk).update(status="picked_up")
    lines = [
        returns.Line(item_pk=str(i.pk), qty=1, restock=True, expected_returned=0)
        for i in order.items.all()
    ]
    assert [i.product_id for i in order.items.all()] == [HIGH, LOW]
    give_back = lambda: returns.return_goods(order, lines)  # noqa: E731
    assert race(_buy((a, 1), (b, 1)), give_back) == []
    assert (_stock(a), _stock(b)) == (8, 8)


@pytest.mark.parametrize("limit", [None, 10])
def test_gift_and_buying_the_gift_product(race, limit):
    """Подарок выпадает последним: его товар брали после товара корзины, покупатель — раньше."""
    present, bread = _product(LOW), _product(HIGH)
    gift = _gift(present, limit=limit)
    assert race(_buy((bread, 1), with_gift=True), _buy((present, 1), (bread, 1))) == []
    assert (_stock(present), _stock(bread)) == (8, 8)
    assert _limit(gift) == (None if limit is None else 9)
    assert OrderItem.objects.filter(promotion=gift).count() == 1


def test_gift_limit_and_promotion_in_the_cart(race):
    """Лимит подарка брали после товаров — акция после товара."""
    present, bread = _product(LOW), _product(HIGH)
    gift, promo = _gift(present, pk=LOW), _promo(bread, pk=HIGH)
    order = services.create_order(items=[(bread, 1)], name="A", with_gift=True)
    assert order.items.count() == 2
    assert race(_buy((bread, 1), with_gift=True), _cancel(order)) == []
    assert (_stock(present), _stock(bread), _limit(gift), _limit(promo)) == (9, 9, 9, 9)


@pytest.mark.parametrize("limit", [None, 10])
def test_purchase_and_reservation_cancel(race, limit):
    product = _product(LOW)
    promo = _promo(product, limit=limit, auto_confirm=True)
    res = promos.reserve(promo, name="R", quantity=2)
    assert _stock(product) == 8
    assert race(_purchase(promo), lambda: promos.cancel(res)) == []
    assert _stock(product) == 9
    assert _limit(promo) == (None if limit is None else 9)


# --- Чужая вставка со ссылкой на товар не держит продажу -------------------------


def _flows():
    product = _product(LOW)
    promo = _promo(product)
    variant_owner = _product(HIGH, None)
    variant = ProductVariant.objects.create(product=variant_owner, label="M", stock_quantity=10)
    plain = _product(uuid.uuid4())
    order = services.create_order(items=[(plain, 3), (variant_owner, variant, 3)], name="A")
    items = {i.product_id: i for i in order.items.all()}
    sold = services.create_order(items=[(plain, 2)], name="B")
    done = services.create_order(items=[(plain, 2)], name="C")
    Order.objects.filter(pk=done.pk).update(status="picked_up")
    line = returns.Line(str(done.items.get().pk), 1, True, 0)
    res = promos.reserve(promo, name="R", quantity=1)
    deal = promos.purchase(promo, quantity=2, name="D")
    return [product, plain, variant], {
        "order": _buy((plain, 1), (variant, 1)),
        "purchase": _purchase(promo),
        "edit": lambda: editing.set_item_qty(order, items[plain.pk].pk, 1),
        "edit_variant": lambda: editing.set_item_qty(order, items[variant_owner.pk].pk, 1),
        "edit_promo": lambda: editing.set_item_qty(deal, deal.items.get().pk, 1),
        "cancel_promo": _cancel(deal),
        "add_promo": lambda: editing.add_item(order, product=product, qty=1),
        "cart_promo": _buy((product, 1), (variant, 1)),
        "add": lambda: editing.add_item(order, product=plain, qty=1),
        "cancel": _cancel(sold),
        "return": lambda: returns.return_goods(done, [line]),
        "reserve": lambda: promos.reserve(promo, name="R2", email="r2@example.com", quantity=1),
        "reserve_cancel": lambda: promos.cancel(res),
    }


FLOWS = [
    "order",
    "purchase",
    "edit",
    "edit_variant",
    "add",
    "edit_promo",
    "cancel_promo",
    "add_promo",
    "cart_promo",
    "cancel",
    "return",
    "reserve",
    "reserve_cancel",
]


def _sell_during_insert(rows, call):
    """Продажа идёт, пока чужая транзакция держит вставку со ссылкой на те же строки."""
    held, done = threading.Event(), threading.Event()

    def insert():
        try:
            with transaction.atomic():
                with connection.cursor() as cur:
                    # Django проверяет внешние ключи на COMMIT — здесь момент COMMIT растянут
                    cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
                for row in rows:
                    is_variant = isinstance(row, ProductVariant)
                    StockMovement.objects.create(
                        product=row.product if is_variant else row,
                        variant=row if is_variant else None,
                        kind="adjustment",
                        delta=0,
                        source="manual",
                    )
                held.set()
                done.wait(WAIT)
        finally:
            held.set()
            connections.close_all()

    thread = threading.Thread(target=insert)
    thread.start()
    try:
        assert held.wait(WAIT)
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '700ms'")
            try:
                call()
            except OperationalError as exc:
                pytest.fail(f"продажа ждёт чужую вставку: {exc}")
    finally:
        done.set()
        thread.join(WAIT)


@pytest.mark.parametrize("name", FLOWS)
def test_a_foreign_insert_does_not_block_the_sale(name):
    """`FOR UPDATE` ждёт вставку со ссылкой на товар, `FOR NO KEY UPDATE` — нет."""
    rows, flows = _flows()
    _sell_during_insert(rows, flows[name])


# --- Порядок SQL в одной связи ---------------------------------------------------


def _lock_kinds(call) -> list[str]:
    """Какие строки взяты, по порядку. Запрос, не нашедший строк, ничего не запер."""
    kinds = []

    def wrapper(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if (kind := _locked(sql)) and context["cursor"].rowcount:
            kinds.append(kind)
        return result

    with connection.execute_wrapper(wrapper):
        call()
    return kinds


@pytest.mark.parametrize("name", FLOWS)
def test_promotions_first_then_products_then_variants(name):
    """Каждый вид берётся впервые по порядку; повторное чтение взятой строки не в счёт."""
    _rows, flows = _flows()
    kinds = list(dict.fromkeys(_lock_kinds(flows[name])))
    assert kinds
    assert kinds == sorted(kinds, key=["promo", "product", "variant"].index)


def test_unlimited_promotion_is_not_locked():
    """Акция без лимита ничего не списывает: заказы с ней друг друга не ждут."""
    product = _product(LOW)
    promo = _promo(product, limit=None)
    order = services.create_order(items=[(product, 1)], name="A")
    assert order.items.get().promotion_id == promo.pk
    assert "promo" not in _lock_kinds(_buy((product, 1)))
    assert "promo" not in _lock_kinds(_purchase(promo))


# --- Сам помощник ------------------------------------------------------------------


def _helper_sql(*args, **kw) -> list[str]:
    with transaction.atomic(), CaptureQueriesContext(connection) as ctx:
        lock_for_sale(*args, **kw)
    return [q["sql"] for q in ctx.captured_queries if q["sql"].startswith("SELECT")]


def test_helper_takes_each_kind_once_sorted_by_key():
    a, b = _product(LOW), _product(HIGH)
    promo = _promo(a)
    variant = ProductVariant.objects.create(product=b, label="M", stock_quantity=1)
    sql = _helper_sql([str(promo.pk), promo.pk], [(b, None), (a.pk, None), (a, None), (b, variant)])
    assert [_locked(s) for s in sql] == ["promo", "product", "variant"]
    by_key = re.compile(r'^SELECT "\w+"\."id" .* ORDER BY (1|"\w+"\."id") ASC FOR NO KEY UPDATE$')
    assert all(by_key.match(s) for s in sql), sql


def test_helper_asks_nothing_for_free_lines():
    assert _helper_sql([], [(None, None)]) == []


def test_helper_locks_soft_deleted_rows():
    product = _product(LOW)
    promo = _promo(product)
    product.delete()
    promo.delete()

    def call():
        with transaction.atomic():
            lock_for_sale([promo.pk], [(product.pk, None)])

    assert _lock_kinds(call) == ["promo", "product"]
