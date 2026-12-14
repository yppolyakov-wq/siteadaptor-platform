"""FB-33 27f (roadmap `MC`, план стопки 27 §1.2): сторож ручного разбора чисел.

Сумма из формы читается одним разбором `apps/core/money.py` (`parse_amount`/`parse_money`):
«1.234,50» — тысячи, мусор и лишние знаки — ошибка формы. Ручное `x.replace(",", ".")` читает
«1.234,50» мусором, а «1,234» — 1,234 €. Новое такое место в коде приложений — красный замок;
оставшиеся — белый список с причиной и числом вызовов (уменьшать можно, расти — нет)."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

# путь → (число вызовов, почему не `parse_amount`)
ALLOWED = {
    "apps/core/money.py": (2, "сам разбор"),
    "apps/finance/bank.py": (1, "выписка банка: своё правило тысяч до замены"),
    "apps/orders/offers.py": (1, "своё правило тысяч до замены"),
    "apps/imports/processors/product.py": (1, "импорт"),
    "apps/imports/management/commands/import_cscart.py": (1, "импорт"),
    "apps/imports/site/structured.py": (2, "импорт"),
    "apps/imports/cscart.py": (1, "импорт"),
    "apps/orders/shipping_admin.py": (1, "вес, кг — MC-rest"),
    "apps/catalog/price_list.py": (1, "фасовка «0,125 kg» — MC-rest"),
    "apps/core/setup_steps.py": (1, "цена мастера — MC-rest"),
    "apps/promotions/message_parse.py": (1, "сумма из сообщения — MC-rest"),
    "apps/catalog/facets.py": (1, "фильтр витрины, не запись — MC-rest"),
    "apps/aggregator/query_intent.py": (1, "поиск портала, не запись"),
    "apps/aggregator/ai_search.py": (1, "поиск портала, не запись"),
    "apps/aggregator/views.py": (1, "поиск портала, не запись"),
    "apps/ai/config_form.py": (1, "настройки ИИ, не деньги"),
    "apps/events/itinerary.py": (2, "маршрут: км/часы, не деньги"),
    "apps/core/form_answers.py": (1, "ответ анкеты, не деньги"),
    "apps/core/setup_assistant.py": (1, "часы, не деньги"),
    "apps/core/views.py": (1, "чипы фасет, не деньги — MC-rest"),
    "apps/core/i18n_translate.py": (1, "числа в тексте перевода"),
}


def _comma_to_dot_calls(tree) -> int:
    n = 0
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "replace"
            and len(node.args) == 2
            and all(isinstance(a, ast.Constant) for a in node.args)
            and [a.value for a in node.args] == [",", "."]
        ):
            n += 1
    return n


def _found():
    out = {}
    for path in sorted((ROOT / "apps").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if "/tests/" in rel or "/migrations/" in rel:
            continue
        n = _comma_to_dot_calls(ast.parse(path.read_text(encoding="utf-8")))
        if n:
            out[rel] = n
    return out


def test_manual_comma_parsing_only_in_whitelist():
    found = _found()
    extra = {p: n for p, n in found.items() if n > ALLOWED.get(p, (0, ""))[0]}
    assert not extra, f"ручной replace(',', '.') — звать apps.core.money.parse_amount: {extra}"


def test_whitelist_is_not_stale():
    found = _found()
    stale = {p: n for p, (n, _) in ALLOWED.items() if found.get(p, 0) < n}
    assert not stale, f"место ушло — уменьшить/снять строку белого списка: {stale}"


def test_27e_27f_modules_are_clean():
    found = _found()
    for path in (
        "apps/jobs/views.py",
        "apps/events/views.py",
        "apps/inventory/views_purchasing.py",
        "apps/core/inline_edit.py",
        "apps/stays/night_rates.py",
        "apps/core/vat.py",
    ):
        assert path not in found, path
