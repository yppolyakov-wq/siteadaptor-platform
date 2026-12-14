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


def test_log_checkout_error_has_no_message_text(caplog):
    import stripe

    from apps.billing import connect

    exc = stripe.error.InvalidRequestError("Invalid email: erika@example.com", param="x")
    with caplog.at_level(logging.WARNING):
        connect.log_checkout_error("pass", 5, exc)
    text = caplog.text
    assert "erika@example.com" not in text
    assert "InvalidRequestError" in text and "pass" in text and "5" in text
    assert caplog.records[0].levelno == logging.WARNING
