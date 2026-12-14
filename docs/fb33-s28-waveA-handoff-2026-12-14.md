# FB-33 стопка 28, волна A — передача (сессия 28-A, 2026-12-14)

Ветка `claude/fb33-stack28` (от `claude/s28-plan` @ `e8968b1`). Сессия остановлена перехватчиком T-68 (потолок
контекста 180 тыс.) — остаток доделывает свежая сессия. План — `docs/fb33-stack28-plan-2026-12-14.md`.

## Сделано (коммиты)
- `c97053e` P0 — якорь `fb33-stack-anchor-s28` + 5 строк §5.2 в пяти `.po` («bis %(date)s» уже был в каталоге — не
  дублировался), замок `apps/core/tests/test_fb33_s28_p0.py`.
- `db7ecd9` P0 — замки волны A до кода (strict xfail).
- `42a4ebe` 28a — nonce у всех инлайн-скриптов витрины (условная форма), `_photo_add_tile` — `sf_nonce=1` только в
  `community/space.html`, `sf_map_loader(storefront=True)` у `_point_map`/`_route` (портал без флага), konto —
  `data-confirm` + обработчик в `_base.html`. Замок — `apps/core/tests/test_fb33_s28a_csp_nonce.py` (сторож по
  замыканию include/extends/тегов от шаблонов витрины, konto, community/space; рендер плитки и карты через middleware).
  Эталонов 0.
- `a1fe18a` 28b — отсчёт WCAG 2.2.2: `aria-live` снят, одна кнопка `.sf-cd-pause` (`[data-cd-pause]`) в начале `<main>`,
  флаг `window.__sfCdPaused` у обоих тикеров, reduced-motion — пауза и без секунд, без JS — «bis dd.mm. HH:MM»
  (`[data-countdown]`), `[data-cd-js]` «Ends in» показывает скрипт. CSS пересобран. Замок —
  `apps/core/tests/test_fb33_s28b_countdown.py`.

## Осталось
1. **Эталоны 28b — ждут слова владельца «эталоны меняй»** (решение 3): красные `golden_fb31p3` (охраняемый, 44),
   `golden_fb32s6` (5), `golden_fb33m2g` (5), `golden_lb4c` (2) + `GUARD_DIGEST` (`apps/core/tests/test_fb33_m6b1_readers.py`).
   Снимать ПОСЛЕ правок a11y ниже (они тоже меняют разметку отсчёта), затем — все тесты с эталонами.
2. **Ревью a11y 28b (CRITICAL/HIGH 0)** — MEDIUM к правке до пересъёмки:
   - M1: сегменты `[data-cd]` без JS показывают «–» без даты (`promotion_detail.html:154-160`,
     `promo_group/_header.html:19-24`) — строка `<p data-cd-nojs>` «bis …», скрипт `_countdown_script` её прячет; замок
     расширить на `[data-cd]`;
   - M2: при reduced-motion «02:13» читается как мм:сс — выводить единицы (подписи из `#sf-cd-labels`);
   - M3: чип «Ending soon» в `lists/_promo_composition.html` — `<span data-cd-js hidden class="sr-only">Ends in</span>`
     внутри `<a>`.
   LOW L1–L6 (имя кнопки «Countdown …», пауза в `sessionStorage`, кнопка без отсчётов после свопа, колонка «sec» при
   reduce, `matchMedia change`, печать) → `docs/roadmap-next-sprints.md`.
3. Отчёты `django-reviewer`, `security-reviewer` и стенд `e2e-runner` (`scripts/fb33_s28b_countdown_stand.py`, если
   агент успел записать — не закоммичен) не дошли до этой сессии — перезапустить ревью свежей сессией по §5.
4. `preflight --slice` (база `e8968b1`) запускался, итог не прочитан — повторить. Локально падает
   `apps/events/tests/test_fb33_e1_review_fixes.py::test_waitlist_success_message_*` (2) и ДО правок (на `e8968b1`) —
   не от волны A (вероятно, локальные `.mo`); проверить на CI.
5. Доки волны (`build-log`, `task-catalog`, `skill-feedback`, §3 `CLAUDE.md`) — не обновлены.
