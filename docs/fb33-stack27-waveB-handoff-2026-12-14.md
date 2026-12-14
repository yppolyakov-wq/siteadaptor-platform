# FB-33 стопка 27 — передача волны B (сессия 27-B, 2026-12-14)

План — `docs/fb33-stack27-plan-2026-12-14.md`; передача волны A — `docs/fb33-stack27-waveA-handoff-2026-12-14.md`.
Ветка `claude/fb33-stack27` (от `c7da4fa`), без миграций.

## Сделано
- **27e** — суммы сделок через `apps/core/money.py::parse_amount`:
  - смета Handwerker (`apps/jobs/views.py`, сохранение строк): кол-во — `parse_money` (пусто → 1, «0» → 0,01);
    цена — `allow_negative=True` (строка «Rabatt −50», как в счёте); EK — потолок `_MAX_COST_RATE` (поле 8,2);
  - книга поставщиков события (`apps/events/views.py`): `_cents` бросает `ValueError` (пусто → 0),
    `_add_supplier_booking` возвращает текст ошибки ("" — успех), сумма в валюте — потолок (12,2);
    проверка «оплаченная без суммы» — внутри `_add_supplier_booking`;
  - скидка рекламации (`apps/inventory/views_purchasing.py`) — разбор только при решении «Nachlass».
- **27f** — `apps/core/inline_edit.py` (`_parse_decimal` → `parse_amount`, процент — `parse_money`),
  `apps/stays/night_rates.py::parse_action` (знаковый процент `allow_negative=True`), `apps/core/vat.py::_rate`
  (`parse_money`; мусор — прежние `None`/default).
- Общая ошибка формы — `money.FORM_ERROR` (lazy, пять `.po`, в списке `S27_MSGIDS` замка P0).
- AST-сторож `apps/core/tests/test_fb33_s27_money_guard.py`: белый список `ALLOWED` с числом вызовов
  `replace(",", ".")`; ушло место — уменьшить строку (второй тест ловит устаревшее).
- Замки — `apps/core/tests/test_fb33_s27_waveB.py`. Старые замки, державшие «мусор → 0/None», переписаны
  (`events/tests/test_t2_logistics_roster.py`: `test_absurd_numbers_…`, `test_garbage_fields_…`).

## Ревью (один круг: django-reviewer, security-reviewer, silent-failure-hunter)
HIGH 1 (минус-строка сметы блокировала сохранение) + MEDIUM 4 (qty «0» → 1, EK 1 000 000 → 500, текст ошибки только про
знаки, мёртвая `_MAX_INT`) — закрыты замками и правкой. LOW и было-до-среза — roadmap `27e/27f-low`, `27e-job-total-cap`.

## Не доиграло
- Локально 5 падений, воспроизводятся и без правок волны B (PDF рекламации `test_erp8_cabinet` ×2,
  `jobs/test_public` ×2, `test_fb33_s21c1_rueckruf`) — среда (gettext/шрифты), CI волны A был зелёным.
- Гейт `preflight --slice` (до правок ревью): 5028 passed, 2 failed — `test_fb33_s27_p0` (строка `.po` менялась посреди
  прогона; повтор зелёный) и `test_preflight_plan` (сторож не был в `SOURCE_SCANNERS` — внесён, повтор зелёный). После
  правок ревью — только поимённые тесты (123 passed); полный прогон — CI.

## Что знать волне C
- `apps/core/money.py` теперь импортирует `gettext_lazy` (модуль не годится для скриптов без Django).
- Новое ручное `replace(",", ".")` в `apps/` — красный сторож; разбор — `parse_amount`, ошибка — `money.FORM_ERROR`.
- Волна C (27g–27k) с файлами волны B не пересекается.
