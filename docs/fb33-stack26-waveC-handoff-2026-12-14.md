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

**`GUARD_DIGEST`** закоммичен вместе с 26j (`df6d8108…`) после повторного слова владельца. Первое «эталоны меняй»
пришло посреди хода, и перехватчик T-46 его не засчитал. Значение снято до второго пересъёма (`_route`, звёзды);
число изменённых fb31p5 при пересъёме не поменялось, но сторож после него не перегонялся. Красный
`test_m6_legacy_goldens_unchanged` на CI → пересчитать `_digest()` и закоммитить с `COORDINATOR_GUARD_OK=1`.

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

## Итог 26-C2 (хвосты волны C, 2026-12-14)
Красный CI `12f2d94` (run 49292922257, g1: 22 ✗) — второй пересъём 26j (`_route`, звёзды) шёл после снятия эталонов.
| Коммит | Что |
|---|---|
| `30a80e0` | замки 22c3/22c4/22c (`test_fb33_s22_p0.py`) переписаны: звёзды в файлах отзывов (`STARS_800`) — amber-800, прочие — amber-700; правило не снято |
| `85ce8ec` | ревью волны C: live-строка KDS считает только новые заказы (K-6, `data-kds-new-order`, рост `data-kds-hidden-new`); поллинг без изменений не перерисовывает доску (фокус и место чтения сохраняются); amber-800 у «Join waitlist»/«on request» тура; roadmap `26c-review-low`, `26j-contrast-rest`; 2 строки `skill-feedback.md` |
| верхушка | эталоны тура: 6 `golden_fb31p5/obj-tour-*`, 7 `golden_fb33m2g/tour-*`, 5 `golden_fb33_21g_base/tour_*` — разница только `text-gray-500→600`, `text-amber-700→800` (сверено заменой); `GUARD_DIGEST` `4bc4bf5f…` — слово владельца «эталоны меняй» в ленте 26-C2 |

- Сверка с планом 26j: все изменения тура — классы цвета на кремовом фоне Look, побочных нет.
- Ревью (один круг, дифф `dae4151..`): security-reviewer — чисто (192 ✓); django-reviewer — 2 MEDIUM (счёт live-строки → исправлен; поведение скрипта держат строковые замки → смок + roadmap); a11y-architect — 5 MEDIUM (счёт live-строки и пустой поллинг → исправлены; amber тура → исправлен; итог действия/двойное нажатие → `26c-review-low`; `_sellable_card`/`_header_icons:33` — старый долг → `26j-contrast-rest`). HIGH нет — повтора нет.
- Смок KDS (standlib, стенд-БД `platform_s26c2_stand`, кит restaurant + `fb33_d2_kds_stand.py --setup`), 1440/390, de, js/nojs: **38 ✓ / 0 ✗** — PRG без JS, фокус после перерисовки, live-строка вне доски, пустой поллинг не трогает доску. Скрипт смока — в scratchpad сессии; сценарий в постоянный стенд — `26c-review-low` (3).
- Локально: эталоны + сторож + замки 26 — 2868 ✓; `preflight --slice` — чисто (10351 ✓; `apps/core/views.py` — CI).
- `app.css` не пересобирался: новых классов нет.
