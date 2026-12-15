# FB-33 стопка 28, волна A — передача (сессия 28-A, 2026-12-14)

## Сессия 28-A2 (2026-12-15) — доводка; остановлена потолком T-68 (180 тыс.)
Ветка `claude/fb33-stack28` @ `d7ea1bd`. **Сделано:** a11y M1–M3 (`467eb9f`); замки ревью 28a (`cd454a5`, `f287c88`:
флаг у общих партиалов, теги-включения, `javascript:`/`on…=`, рендер детали акции через middleware); «Ends in» у
истёкшего (`7562bf6`); стенд `scripts/fb33_s28b_countdown_stand.py` + доки волны (`19ba2be`, `c4d3d61`); сканер в
`SOURCE_SCANNERS` (`065fbcf`); плавающий тест стопки 27 по UTC (`d7ea1bd`). Ревью django/security — CRITICAL/HIGH 0.
**Слово владельца получено:** «Да, эталоны меняй» — ответ в окне вопроса сессии 28-A2 (2026-12-15). Свежей сессии слово
нужно спросить заново (перехватчик читает журнал своей сессии).
**Осталось (где остановился):**
1. Собрать `.mo` (пересъёмка отказывает при устаревшем `.mo`): `uv run python scripts/preflight.py --fast` или polib
   `save_as_mofile` по пяти `locale/*/LC_MESSAGES/django.po`.
2. Пересъёмка: `FB31P3_GOLDEN=update FB32S6_GOLDEN=update FB33M2G_GOLDEN=update LB4C_WRITE=1 uv run pytest
   apps/promotions/tests/test_fb31p3_promo_golden.py apps/core/tests/test_fb32_s6_pages_golden.py
   apps/core/tests/test_fb33_m2g_before.py apps/core/tests/test_lb4c_section_parity.py --reuse-db`; дифф — только
   текст/разметка отсчёта (`bis …`, `data-cd-nojs`, `data-cd-js`, без `aria-live`), иное — стоп и отчёт.
3. `GUARD_DIGEST` (`apps/core/tests/test_fb33_m6b1_readers.py:300`) — пересчитать `_digest()` с комментарием «стопка 28
   28b: отсчёт WCAG 2.2.2 — слово владельца 2026-12-15 (сессия 28-A2)»; затем прогнать все тесты с эталонами.
4. Коммит `FB-33 28b: эталоны …`, push; §3 `CLAUDE.md` — при закрытии стопки.
**Не проверено:** итог CI `d7ea1bd` (ожидаемо красный только эталонами 28b); шапка группы `promo_group/_header.html` стендом.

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
