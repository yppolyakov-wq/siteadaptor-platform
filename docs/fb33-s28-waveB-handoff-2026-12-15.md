# FB-33 стопка 28, волна B — передача (сессия 28-B, 2026-12-15)

Ветка `claude/fb33-stack28` (от `c4249ce`). План — `docs/fb33-stack28-plan-2026-12-14.md` §1.2.

## Сделано (коммиты)
- **28c** `f2ac381` — флаг `CSP_ENFORCE_STOREFRONT` (env, по умолчанию выкл.); `apps/core/middleware.py`:
  `CSP_ENFORCE_SKIP_PREFIXES` (⊇ `CABINET_PREFIXES` и `_BLOCK_PREFIXES` рамок; `/accounts/`, `/admin/`, `/anmelden/`,
  `/start/`, `/tg/`, `/team/beitreten/`, `/vorschau/`, `/design-testen/`), `CSP_ENFORCE_SKIP_PARAMS` (`preview`,
  `tpl`, `look`, `bundle`), `_enforce_storefront_csp` (флаг ∧ `nonce.used` ∧ схема бизнеса ∧ путь ∧ без превью),
  `'unsafe-inline'` снят только из `script-src`, свой CSP вьюхи не перебивается. MEDIUM ревью 28a закрыт (nonce у
  `account/tg_start.html`, `account/owner_start.html`). Замок `test_fb33_s28c_csp_enforce.py`.
- **28c стенд** `2cff078`, `69e93d2` — `scripts/fb33_s28_csp_stand.py`: сервер с `CSP_ENFORCE_STOREFRONT=1`, киты
  shop, restaurant-demo, friseur, hotel — **212 ✓, 0 ✗** (ссылки главной, konto, `data-confirm`, кабинет Report-Only).
  Найдено: `sl.settle` (eval Playwright) и `page.request` (мимо подмены хостов) — грабля `docs/pitfalls.md` §5.
- **28e** `741ab10` — `_keep_checkout_input(…, err_fields)` → `_err`; `cart_view` → `checkout_err`; `cart.html`:
  `aria-invalid`/`aria-describedby`/`autofocus` только по ошибке, `autocomplete="name"`; эталоны
  `golden_fb33m2h/cart-*` ×6. Замок `apps/orders/tests/test_fb33_s28e_cart_name.py`.
- **28f** `3027a7b` — `site_menu.html`: `<div data-menu-editor hidden>` (снимает скрипт после `render()`),
  `<noscript>` внутри формы. Замок `test_fb33_s28f_menu_nojs.py`.
- **28d** `9766e2f` — `static/src/app.css`: `html:not(.dark) body.flex-col.overflow-x-hidden` (набор классов только у
  `<body>` витрины) `.text-gray-400/500` → `#5b6472`, `.text-emerald-600` → `#047857`; подпись сортировки на <640px —
  sr-only вместо `display:none`. Стенд 24a: 556 ✓ 20 ✗ → **576 ✓ 0 ✗**; проба: деталь акции, сортировка 390,
  `.dark` и кабинет не задеты. Эталонов 0. Замок `test_fb33_s28d_contrast.py`.

## Осталось
1. Итоги ревью волны B (`django-reviewer`, `security-reviewer`, `a11y-architect`) — см. отчёт диспетчеру; находки
   CRITICAL/HIGH — замок + правка, LOW → roadmap.
2. Цель «← Back» 64×20 на детали акции — не тронута: правка разметки задевает охраняемые эталоны `golden_fb31p3`;
   по WCAG 2.5.8 проходит исключением по отступу (соседних целей в круге 24 px нет) — оставить в roadmap.
3. `preflight.py --slice` целиком и `e2e-runner` по стендам — не гонялись; доки волны (`build-log`, `task-catalog`,
   roadmap: снять MEDIUM 28c из `28a-review-rest`, отметить `28b-stand-finds`) — не обновлены.

## Не проверено
CI ветки после `c4249ce`; режим без JS для 28f — только серверным тестом (стенд не гонялся); ветка оффера
`/angebot/` (ошибка e-mail) без связи поля и ошибки.
