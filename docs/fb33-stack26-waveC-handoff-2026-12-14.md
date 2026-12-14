# FB-33 стопка 26 — передача волны C (сессия 26-C, 2026-12-14)

План — `docs/fb33-stack26-plan-2026-12-14.md` §1.3; ветка `claude/fb33-stack26` от `dae4151`.
Сессию остановил перехватчик T-68 (потолок 180 тыс.) после стенда, до ревью ECC.

## Сделано (коммиты)
| Срез | Коммит | Что |
|---|---|---|
| замки | `aa3a9dc` | `apps/orders/tests/test_fb33_s26g_kds.py`, `apps/core/tests/test_fb33_s26_waveC.py` (красные до кода) |
| 26g | `69f4c78` | KDS: у формы `action`+`method="post"`; `kitchen_action` без `HX-Request` → `redirect("orders:kitchen")`; `data-order-id` у карточек; `#kds-title tabindex=-1`; live-строка `[data-kds-live]` (`role=status`, `aria-live=polite`) вне `#kds-board`; тексты `blocktrans count` «%(counter)s neue Bestellung(en)» шаблонами `<template data-kds-new>` на 1…`KDS_MAX_ORDERS`; скрипт: фокус по id после `htmx:afterSwap`, ушла кнопка → заголовок; счёт новых по `data-order-id`. Тесты `test_kitchen.py`, `test_fb33_d2_kds_limit.py` шлют `HX-Request` (партиал — ответ HTMX) |
| 26k | `65ad76a` | `@perm_required("website.edit")` на `banner_new`, `banner_delete` (второй рубеж; GET закрыт правилом маршрута и раньше); roadmap `S18-M6b1b-banner-get` ✅ |
| 26j | верхушка | `text-gray-500/400` → `text-gray-600`: `tour_detail.html`, `_tour_card.html`, `_route.html` (найден стендом: «1 Tag»), `tour_index.html` (счёт стран), отзывы (`sections/_reviews.html`, `_review_card.html`, `reviews.html`); цена «free» `_sellable_card.html`; звёзды отзывов `text-amber-700` → `text-amber-800` (стенд: 4,49:1 на `#f6f2e7`); `aria-label` «Search» у поля поиска шапки; стенд `scripts/fb33_s24a_stand.py::contrast_26j` |

**Эталоны:** слово владельца «эталоны меняй» — в ленте сессии 26-C (2026-12-14). Переснято 21: 13 `golden_fb31p5`
(охраняемые), 7 `golden_fb33_21g_base/tour_*`, 1 `golden_fb33m2b2b`; разница — только класс цвета. `GUARD_DIGEST`
(`apps/core/tests/test_fb33_m6b1_readers.py`) пересчитан. Локально эталоны снимались с `.mo`, собранными `polib`
(без `.mo` рендер идёт по-английски — это и есть «8 локальных падений окружения» передачи волны B).

**⚠️ `GUARD_DIGEST` НЕ закоммичен.** Слово «эталоны меняй» пришло посреди хода, перехватчик T-46 (`owner_word.py`)
его не увидел и отказал коммиту с отметкой. Эталоны fb31p5 закоммичены, отпечаток — нет → на CI ожидаемо красный
один тест `apps/core/tests/test_fb33_m6b1_readers.py::test_m6_legacy_goldens_unchanged`. Шаг для свежей сессии или
координатора после нового сообщения владельца «эталоны меняй»: пересчитать `_digest()` из этого модуля (локально
снято `df6d8108cb092c660e84c357bb5055d1351a747dca769fe33854ca2cbe4e9a64` — сверить пересчётом: после этого значения
переснимались `_route`/звёзды), вписать в `GUARD_DIGEST` с комментарием «стопка 26 26j … слово владельца 2026-12-14»
и коммитом `COORDINATOR_GUARD_OK=1 git commit …`.

## Проверено локально
- 26g: KDS-тесты 27 ✓; 26k: баннеры + замок 31 ✓, `test_staff_walk.py` 3 ✓;
- 26j: эталоны + сторож + замки 211 ✓ (до второго пересъёма); после пересъёма `_route`/звёзд — fb31p5 + m2b2b 135 ✓;
- стенд `fb33_s24a_stand.py` (свежая стенд-БД `platform_s26c_stand`, 1440/390 × de/ru × js/nojs): до правки звёзд и
  `_route` — 516 ✓ / 60 ✗; после — **556 ✓ / 20 ✗**; страницы тура, список туров, отзывы — 0 ✗.

## Не доиграло
- **`preflight --slice` не прошёл**: в контейнере нет `origin/main` (`git merge-base origin/main HEAD` → 128); полный
  гейт — CI на верхушке. После второго пересъёма не перегонялись `test_fb33_21g_nur_text.py` и сторож
  (`test_fb33_m6b1_readers.py`) — отпечаток пересчитан по дереву, должен сойтись.
- **Ревью ECC не проводилось** (django-reviewer, security-reviewer 26k, a11y-architect 26g/26j, e2e-runner) — для
  свежей сессии: дифф `dae4151..HEAD` без docs.
- `app.css` не пересобирался: новых классов нет (`text-gray-600`, `text-amber-800`, `sr-only` уже в сборке) — сверить CI.
- 20 ✗ стенда вне 26j (были и до): главная магазина «Wochenangebote» `text-[10px]` `#9ca3af` на белом 2,54:1;
  кейтеринг `text-gray-500` на кремовом 4,40:1; корзина «2» `#6b7280` на `#e5e7eb` 3,90:1 — в roadmap
  `26j-contrast-rest` (запись — следующей сессии).
- Смок KDS без JS / с JS в браузере не гонялся (только серверные замки).
- Тексты live-строки по-русски проверяются только на CI (локально нет `.mo`); замок — по-немецки.
