"""FB-33 27k (`25B2-checkout-log`): `except StripeError` на витрине не глотает молча.

Каждый обработчик `StripeError` публичных вьюх оплаты пишет WARNING через
`connect.log_checkout_error` (схема, вид, pk, класс ошибки, `code`, `request_id` — без
текста ошибки: Stripe кладёт в него адрес клиента). Сторож — AST по файлам."""

import ast
import logging
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
FILES = (
    "apps/booking/public_views.py",
    "apps/loyalty/public_views.py",
    "apps/stays/public_views.py",
    "apps/jobs/public_views.py",
    "apps/orders/public_views.py",
    "apps/core/balance_pay.py",
    "apps/events/public_views.py",  # ревью 27-C: тот же класс
)
LOG_CALLS = {"log_checkout_error", "exception", "warning", "error"}
LOGGERS = {"logger", "log", "connect"}  # `messages.error` — не лог


def _catches_stripe(handler) -> bool:
    return handler.type is not None and "StripeError" in ast.unparse(handler.type)


def _logs(handler) -> bool:
    for node in ast.walk(handler):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id.endswith("log_checkout_error"):
                return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = ast.unparse(node.func.value)
            if node.func.attr in LOG_CALLS and owner in LOGGERS:
                return True
    return False


@pytest.mark.parametrize("path", FILES)
def test_stripe_error_handlers_log(path):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    silent = [
        h.lineno
        for h in ast.walk(tree)
        if isinstance(h, ast.ExceptHandler) and _catches_stripe(h) and not _logs(h)
    ]
    assert not silent, f"{path}: except StripeError без лога в строках {silent}"


def _leaks_message(handler) -> bool:
    """`logger.exception` / `exc_info=True` пишут текст ошибки Stripe (в нём — адрес клиента)."""
    for node in ast.walk(handler):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "exception" or any(k.arg == "exc_info" for k in node.keywords):
                return True
    return False


@pytest.mark.parametrize("path", FILES)
def test_stripe_error_handlers_do_not_log_message_text(path):
    """Ревью 27-C (MEDIUM): тот же класс — `exc_info`/`logger.exception` в соседних местах."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    leaky = [
        h.lineno
        for h in ast.walk(tree)
        if isinstance(h, ast.ExceptHandler) and _catches_stripe(h) and _leaks_message(h)
    ]
    assert not leaky, f"{path}: текст ошибки Stripe в логе (строки {leaky}) — log_checkout_error"


def test_log_checkout_error_has_no_message_text(caplog):
    import stripe

    from apps.billing import connect

    exc = stripe.error.InvalidRequestError("Invalid email: erika@example.com", param="x")
    with caplog.at_level(logging.WARNING):
        connect.log_checkout_error("pass", 5, exc)
    text = caplog.text
    assert "erika@example.com" not in text
    assert "InvalidRequestError" in text and "pass" in text and "5" in text
    assert caplog.records[0].levelno == logging.ERROR  # постоянный сбой (ревью 27-C)


@pytest.mark.parametrize(
    "name,level",
    [
        ("APIConnectionError", logging.WARNING),
        ("RateLimitError", logging.WARNING),
        ("AuthenticationError", logging.ERROR),
        ("PermissionError", logging.ERROR),
        ("InvalidRequestError", logging.ERROR),
    ],
)
def test_permanent_stripe_errors_are_errors(caplog, name, level):
    """Ревью 27-C (MEDIUM): отозванный Connect, пустой `connect_id` — не временный сбой;
    WARNING не даёт алерта Sentry, поэтому постоянные классы — ERROR."""
    import stripe

    from apps.billing import connect

    cls = getattr(stripe.error, name)
    exc = cls("x", "param") if name == "InvalidRequestError" else cls("x")
    with caplog.at_level(logging.WARNING):
        connect.log_checkout_error("booking", 1, exc)
    assert caplog.records[-1].levelno == level
