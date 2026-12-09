# SE-5a.1 — кэш витрины: CSRF-токен вне кэшированного тела (план, 2026-12-08)

Решение владельца 2026-12-08. Ветка плана `claude/fb33-stack21-session21-3-v4lpu4` (от `main` `3663fd8`); код — отдельной
веткой `claude/se5a1-csrf-cache` от `main` после свода стопки 21 (план её файлов не трогает). Каталог — `docs/task-catalog.md` §3,
строка SE-5a.1. Инвентарь — раздел 3 этого плана (по `docs/recon-template.md`, разделы 2, 3, 8, 10).

## 1. Цель
Главная витрины и страницы портала, на которых есть форма с `{% csrf_token %}` (сердечко Merkzettel, кнопка корзины,
подписка, полосы акций 21d2), снова обслуживаются общим кэшем страниц, а каждый посетитель получает свой рабочий
токен и куку — с JS и без JS. Замер координатора на демо-китах стенда: главная shop несёт 21 вхождение токена,
friseur — 4, retreat — 3; эти главные сейчас не кэшируются (P0-1, `_cacheable`), hotel и restaurant (0) — кэшируются.

Вне цели: кэш других страниц (деталь, листинги — не обёрнуты кэшем), снятие запрета «Rückruf» на главной (вопрос
владельцу §9, п.1), блокирующий режим CSP (roadmap `20-csp-rest`; этот план снимает только его предусловие про кэш).

## 2. Решение и отвергнутые варианты
**Выбрано — метка в теле, подстановка на выдаче.** На промахе кэшируемого запроса страница рисуется в «режиме метки»:
контекст-процессор отдаёт вместо `csrf_token` строку-метку, а `request.csp_nonce` подменяется меткой nonce. В кэш
ложится тело с метками и список меток, которые реально использованы. На каждой выдаче — и с хита, и с промаха, и
когда ответ в кэш не попал — сервер заменяет метку свежим маскированным токеном `django.middleware.csrf.get_token(request)`
(одно значение на ответ, как у Django: ленивый `csrf_token` один на рендер) и меткой nonce — `str()` настоящего
`request.csp_nonce` этого запроса. `get_token` выставляет `CSRF_COOKIE_NEEDS_UPDATE`, и `CsrfViewMiddleware.process_response`
ставит куку и `Vary: Cookie` штатно. Без JS форма уходит с токеном из тела и кукой из ответа — POST проходит.

Отвергнуто:
- **JS из куки** (запись roadmap «P0-1 follow-up», `ensure_csrf_cookie`-эндпоинт) — витрина обязана работать без JS
  (UX-принцип владельца 2026-06-09, вопрос 19 чеклиста); без JS формы давали бы 403.
- **`csrf_exempt` на приёмниках** (сердечко, корзина, подписка) — снимает защиту от CSRF с изменяющих POST
  (подписка — Double-Opt-In письма на чужой адрес, корзина — сессия посетителя); same-origin-проверки вместо токена —
  второй механизм рядом с Django.
- **ESI / дырявый кэш на прокси** — Caddy (`caddy/Caddyfile:33`) не кэширует и ESI не умеет; второй слой кэша и
  инфраструктура ради одной подстановки.
- **Метка = `SECRET_KEY`-производная без хранения в записи** — смена ключа оставила бы в кэше тела со старой меткой
  на TTL (формы без токена); метка хранится в самой записи (Л12).

## 3. Разведка (инвентарь; recon-template §2, §3, §8, §10)

### 3.1 Писатели и читатели кэша (проверено grep вызовов)
- **Писатели записей** — только `apps/core/pagecache.py`: `cache_storefront_page` (`:285`, ключ `_sf_key`
  `sfpage2:{host}:{schema}:{path}:{lang}:v{версия}`, запись `:328`), `cache_public_page` (`:336`, `_pub_key` `pubpage2:…`,
  запись `:360`), `cached_not_found` (`:118`, `_nf_key` `sf404:…` без пути, запись `:157`). Формат записи — `_pack`
  (`:262`, кортеж из трёх: тело, Content-Type, Vary), чтение — `_unpack` (`:269`, принимает только кортеж из трёх).
- **Сброс** — `bump_storefront_cache` (`:49`, версия `sfver:{schema}`): `apps/tenants/apps.py:31-36` (сигнал
  `site_config`), `apps/catalog/views.py:1046`, `apps/booking/views.py:1820`, `apps/stays/views.py:1826`,
  `apps/events/views.py:1232`, `apps/promotions/views.py:56`, `apps/publishing/tasks.py:184`, `apps/tenants/onboarding.py:724`,
  `apps/core/config_migration.py:61`, `apps/core/inline_edit.py:106`, `apps/core/page_settings.py:992,1015`,
  `apps/core/closures.py:230`, `apps/core/object_structure.py:1605`, `apps/core/assistant_actions.py:907`. Срез их не трогает.
- **Обёрнутые вьюхи.** Витрина: только `storefront_home` (`apps/promotions/public_views.py:272-273`, снаружи —
  `xframe_options_sameorigin`). Портал/агрегатор (`cache_public_page`): `portal_home` (`apps/aggregator/portal_views.py:439`),
  `for_business` (`:903`), машинные ресурсы через `machine_resource(cache_public_page(fn))` (`portal_views.py:1305`,
  `apps/aggregator/views.py:1047`, `apps/core/machine_http.py:39-41`), `platform_finder` (`views.py:525`), `city_listing`
  (`views.py:839`), `offer_page` (`views.py:1201`, снаружи `count_offer_view`). 404 витрины — `not_found_views.py:118`.
- **`_cacheable`** (`:213-259`) — гейт записи для всех трёх: код, `streaming`, `no_store`, `is_rendered`, `response.cookies`,
  `session.modified`, flash (`added_new`/`used`), флаг `CSRF_COOKIE_NEEDS_UPDATE` (`:259`).
- **Флаг сессии** — `has_session = hasattr(request, "session") and not request.session.is_empty()` (`:193`, `:295`, `:342`).
  Куки: `cached_not_found` обходит кэш при ЛЮБОЙ куке (`:199`); `cache_storefront_page` и `cache_public_page` куки не
  смотрят вовсе (Л5).
- **Личное состояние витрины — в сессии (проверено):** Merkzettel — `session["wish"]`/`["wish_promo"]`
  (`apps/orders/wishlist.py:10,28,57`; контекст `apps/core/context.py:33-50`), корзина — `session["cart"]`/`["combo_cart"]`
  (`apps/orders/public_views.py:29,53,177,678`), flash — `_cacheable` + `MessageMiddleware`. Значит «сердечко on»,
  счётчик корзины и flash в кэш не попадут — ПРИ УСЛОВИИ, что сессия загружена до проверки (Л6).
- **Носители токена в теле кэшируемых страниц** (grep `csrf_token|csrf_input|get_token|X-CSRFToken|hx-headers|data-csrf`
  по `templates/`, `apps/`, `static/js/`): только тег `{% csrf_token %}` в формах — `templates/storefront/_wish_heart.html:12`,
  `cards/_add_button.html:13`, `_add_to_cart_form.html:3`, `sections/_block_newsletter.html:12`, `sections/_block_rueckruf.html:10`
  (на главной запрещён, Л17), `_product_card.html`; портал — `templates/aggregator/_cards.html:113,122`,
  `_freshness_banner.html:9`. `{{ csrf_token }}` в JS-конфиге — только `templates/tenant/site_preview.html:52` (кабинет, не
  кэшируется). `csrf_input`, `data-csrf`, `hx-headers` на витрине — нет. Прямых `get_token` в коде приложений — нет
  (только докстринг `pagecache.py:220`). JS витрины берёт токен из поля формы (`FormData`), а не из куки.
- **Встроенный процессор** `django.template.context_processors.csrf` (ленивый `SimpleLazyObject(get_token)`) подключается
  Django всегда (`django/template/context.py:5`), в `TEMPLATES` его нет (`config/settings/base.py:235-251`), порядок
  применения — встроенный, затем свои (`django/template/context.py:256-262`): свой процессор позже перекрывает ключ (Л1).

### 3.2 Настройки и заголовки (вопросы б, в, г, ж)
- `CSRF_USE_SESSIONS`, `CSRF_COOKIE_HTTPONLY` не заданы (умолчания `False`); прод — `CSRF_COOKIE_NAME = "__Host-csrftoken"`,
  `CSRF_COOKIE_SECURE` (`config/settings/production.py:42,62`). Брать имя только из `settings.CSRF_COOKIE_NAME`.
- Порядок middleware (`config/settings/base.py:156-212`): Session → Locale → … → Common → **Csrf** (`:176`) → Auth →
  … → `CSPReportOnlyMiddleware` (`:183`) → … `SessionSchemaGuardMiddleware` (`:188`) → … Messages. Декоратор кэша — внутри
  вьюхи, то есть до `process_response` всех middleware: Csrf ставит куку ПОСЛЕ нашего возврата (`django/middleware/csrf.py:471-483`).
- BREACH: Caddy сжимает (`encode zstd gzip`, `caddy/Caddyfile:33,48`). Защита Django — новая маска на каждый ответ
  (`_mask_cipher_secret`, `django/middleware/csrf.py:114`). Подстановка обязана звать `get_token` на каждый ответ, а не класть
  в кэш маскированное значение (Л14).
- `Vary`: хит уже ставит `Vary: Cookie` (`pagecache.py:279-282`), Csrf — тоже при куке (`django/middleware/csrf.py:269`).
  `Cache-Control` главная не ставит (кроме предпросмотра дизайна, `public_views.py:470-473`); Caddy не кэширует.
- `Content-Length` ставит `CommonMiddleware` после нас, если заголовка нет (`django/middleware/common.py:112-113`). ETag —
  нет (`ConditionalGetMiddleware` не подключён), gzip в Django — нет.

### 3.3 CSP nonce при кэше (вопрос е)
Не решено: `CSPReportOnlyMiddleware` создаёт `CSPNonce` на запрос (`apps/core/middleware.py:663`) и кладёт nonce в заголовок,
только если шаблон его вывел (`nonce.used`, `:671`). `_base.html` выводит nonce в каждом инлайн-скрипте
(`templates/storefront/_base.html:10,126,201,…`), а `not_found.html` наследует `_base.html`. Итог сегодня: в кэш (главная и
404) ложится тело с nonce ПЕРВОГО посетителя; на хите новый `CSPNonce` не использован — заголовок без nonce, тело с чужим.
В режиме «только отчёт» с `'unsafe-inline'` это не ломает страницу, но это тот же класс (общий «секрет» в теле) и записанное
предусловие блокирующего режима (roadmap `20-csp-rest`: «подменять nonce в теле на хите»). Решение плана — тот же механизм
меток: метка nonce на промахе, подстановка `str(request.csp_nonce)` на каждой выдаче (Л7, Л8). Механизма для переиспользования
нет — этот план его и вводит, общий для токена и nonce.

### 3.4 Тесты и эталоны (§8; вопрос и)
- Замки P0-1 — `apps/core/tests/test_storefront_cache.py`: `test_page_with_csrf_token_is_never_served_from_cache` (`:147`),
  `test_public_page_with_csrf_token_is_never_served_from_cache` (`:202`), `test_csrf_token_with_existing_cookie_branch_is_not_cached`
  (`:245`), `test_cache_hit_does_not_touch_csrf_or_session` (`:386`), `test_real_storefront_home_is_still_cached_by_default` (`:446`,
  ключ строкой `sfpage2:testserver:public:/:de:v0` — `:486`), `test_real_storefront_home_with_a_form_is_not_cached` (`:492`).
  Все первые четыре зовут `get_token` напрямую или рисуют тело без метки — они остаются зелёными и держат правило «токен вне
  метки = не кэшировать». **Переписать по решению владельца 2026-12-08** — только `:492` (главная с формой теперь кэшируется,
  токены у двух посетителей разные).
- 404: `apps/core/tests/test_fb33_m5a_not_found.py:545,570` — на 404 нет форм и CSRF-куки анониму (намеренно) — не трогать (Л9).
  Остальные файлы с `pagecache` — 17 (справка `codemap`); смысл меняется (зелёные по другой причине — поправить докстринг/добавить
  прямую проверку) у `apps/jobs/tests/test_fb33_s21c1_rueckruf.py:769` (мимо кэша из-за куки `rueckruf`), `test_storefront_cache.py:446`,
  `:351` (ветку `used` через куку больше не достать — прямой `_cacheable` с `used=True`, как `:324`). Читатели `_pack` в тестах —
  `test_fb33_m5a2_cache_search.py:127`, `test_fb33_k_404_lock.py:104,129` (умолчание `slots=()`).
- Эталоны: в тестах `PUBLIC_PAGE_CACHE_TTL = 0` (`config/settings/test.py:28`) → декораторы обходят кэш целиком, режим метки
  не включается, а новый процессор вне режима возвращает `{}`. grep по 25 каталогам `golden_*`: 298 файлов с
  `csrfmiddlewaretoken`, все — рендер мимо кэша. Единственный тест с TTL > 0 рядом с эталонами
  (`apps/core/tests/test_fb317_b1b2_migrate.py:189`) рисует с непустой сессией (мимо кэша). **Прогноз эталонов — 0.**

### 3.5 Ловушки

| № | Ловушка | file:line | Проверено | Ответ плана |
|---|---|---|---|---|
| Л1 | встроенный процессор `csrf` снять нельзя; свой должен стоять в `TEMPLATES` и перекрывать ключ `csrf_token` только в режиме метки | `django/template/context.py:5` | проверено | срез A: процессор `apps.core.context_processors.csrf_slot` последним в списке; вне режима — `{}` |
| Л2 | `_cacheable` читает флаг `CSRF_COOKIE_NEEDS_UPDATE`, а подстановка через `get_token` его ставит: порядок «проверка → запись → подстановка» | `apps/core/pagecache.py:259` | проверено | §4 шаг 3–5; замок «прямой `get_token` во вьюхе — не кэшируется» (старые `:147`, `:245`) |
| Л3 | ответ промаха, НЕ попавший в кэш (кука, `session.modified`, flash, `no_store`, не 200), тоже несёт метку — подставлять на всех путях промаха | `apps/core/pagecache.py:325-330` | вывод | §4 шаг 5; замок «метки нет ни в одном ответе» |
| Л4 | исключение вьюхи (`Http404`) и ленивый `TemplateResponse`: режим метки и подмена nonce снимаются в `finally`; ленивый рендер идёт уже вне режима | `apps/core/pagecache.py:233-235` | проверено | §4 шаг 2; замок на `Http404` и `TemplateResponse` |
| Л5 | блок «Rückruf» читает подписанную куку `rueckruf` с именем и телефоном и рисует их в теле; кэш витрины куки не смотрит — сегодня спасает только токен формы | `apps/jobs/public_views.py:387` | проверено | §4 шаг 1: белый список кук (CSRF, язык), иначе мимо кэша; замок с кукой `rueckruf` |
| Л6 | (исправлено ревью плана) `session.is_empty()` = False при куке сессии валидного формата и без загрузки — такие запросы мимо кэша уже сегодня; пустая сессия снимает свою куку за один запрос | `django/contrib/sessions/backends/base.py:185-190`, `sessions/middleware.py:31-37` | проверено | белый список кук закрывает Л5 (`rueckruf`), купон (`apps/promotions/public_views.py:2889`), переписку (`apps/inbox/public_views.py:70`) и будущие куки; замок через `Client` с корзиной в сессии |
| Л7 | nonce первого посетителя кэшируется в теле главной и 404; на хите заголовок без nonce | `apps/core/middleware.py:671` | проверено | §3.3: метка nonce во всех трёх декораторах; замок «nonce тела == nonce заголовка на хите» |
| Л8 | `CSPReportOnlyMiddleware` держит локальный объект `nonce`, а не `request.csp_nonce`: подставлять `str()` исходного объекта (ставит `used`), подмену вернуть | `apps/core/middleware.py:663` | проверено | §4 шаг 2, 5 |
| Л9 | 404 намеренно без форм и CSRF-куки (боты на битых адресах) | `apps/core/tests/test_fb33_m5a_not_found.py:545` | проверено | в `cached_not_found` — только метка nonce, метки токена нет; старые замки 404 не трогаем |
| Л10 | случайные значения рендера (`form_token` uuid) в кэшированном теле станут общими, как только токен перестанет мешать кэшу; на главной и портале их сегодня нет | `apps/promotions/public_views.py:2534` | проверено | замок детерминизма: два промаха главной shop дают тела, равные после нормализации меток |
| Л11 | формат записи (кортеж из трёх) общий для трёх префиксов; старые записи в Redis на момент выката | `apps/core/pagecache.py:269-275` | проверено | кортеж из четырёх (+ метки); три элемента читаются как «без меток» (как сегодня), префиксы не меняем — ключ `:486` теста цел |
| Л12 | метка не должна угадываться (иначе текст бизнеса или отзыв с меткой получит токен) и должна совпадать между воркерами и после смены `SECRET_KEY` | `apps/core/pagecache.py:262-266` | вывод | метка — `secrets.token_hex` процесса, хранится в записи; подстановка — по меткам из записи; §5 «инъекция» |
| Л13 | после подстановки `Content-Length` и тело должны совпасть | `django/middleware/common.py:112` | проверено | подстановка внутри декоратора (до Common): хит — новый `HttpResponse`, промах — присвоить `response.content`, чужой `Content-Length` снять |
| Л14 | BREACH при gzip Caddy (`caddy/Caddyfile:33`): маскированный токен нельзя хранить в кэше | `django/middleware/csrf.py:114` | проверено | `get_token` на каждый ответ; замок «два хита — разные маски, оба валидны» |
| Л15 | хит с меткой теперь ставит `Set-Cookie` и `Vary: Cookie`; без `Cache-Control` чужой прокси/CDN мог бы держать тело с токеном | `django/middleware/csrf.py:258-269` | проверено | ответ с подстановкой токена — `Cache-Control: private` (`patch_cache_control`); замок |
| Л16 | `cached_not_found` обходит кэш при любой куке: после SE-5a.1 почти у всех людей есть `csrftoken` — кэш 404 только для ботов | `apps/core/pagecache.py:199` | вывод | так и задумано (M5a-2); не меняем, строка в `project-memory` |
| Л17 | «Rückruf» запрещён на главной ради кэша (ответ 20 стопки 21) | `apps/tenants/siteconfig.py:206-208` | проверено | не трогаем; вопрос владельцу §9 п.1 |
| Л18 | `test_real_storefront_home_with_a_form_is_not_cached` станет неверным по решению; ключ теста `:446` — строкой | `apps/core/tests/test_storefront_cache.py:492` | проверено | §6: переписать по решению 2026-12-08; префикс ключа не меняем (Л11) |
| Л19 | машинные ресурсы (JSON, фиды) обёрнуты `cache_public_page` | `apps/core/machine_http.py:39` | проверено | подстановка только по меткам, записанным при промахе; JSON меток не использует — тело байт-в-байт прежнее; замок |
| Л20 | `impression_beacon` объясняет `csrf_exempt` тем, что «страницы кэшируются без CSRF» | `apps/aggregator/views.py:457-462` | проверено | исключение остаётся (sendBeacon токена не несёт); комментарий — уточнить в срезе A |
| Л21 | докстринг `_cacheable` и запись roadmap обещают «JS из куки» | `apps/core/pagecache.py:213-231` | проверено | срез A правит докстринг; roadmap помечен этим коммитом |
| Л22 | `test_cache_hit_does_not_touch_csrf_or_session` утверждает «хит не трогает CSRF» — для тела с меткой это больше не так | `apps/core/tests/test_storefront_cache.py:386` | проверено | тест остаётся (тело без метки); новый замок — хит тела с меткой ставит флаг и куку |

## 4. Механизм (срез A, `apps/core/pagecache.py`)
1. **Вход в кэш** (оба страничных декоратора): к нынешним условиям — «у запроса нет кук, кроме `settings.CSRF_COOKIE_NAME`
   и `settings.LANGUAGE_COOKIE_NAME`» (Л5, Л6). Любая другая кука (сессия, `messages`, `rueckruf`, будущие) — мимо кэша
   целиком: не читать и не писать. `cached_not_found` — как был (любая кука → мимо).
2. **Промах.** Перед вызовом вьюхи — режим метки на запросе (атрибут, например `request._pagecache_slots`), подмена
   `request.csp_nonce` объектом-меткой (если атрибут есть); в `finally` — снять режим и вернуть исходный nonce (Л4, Л8).
   Процессор `csrf_slot` в режиме возвращает `{"csrf_token": <ленивая метка>}`, отмечая использование; объект-метка nonce
   отмечает `used` в `__str__`, как `CSPNonce`.
3. **Запись** — `_cacheable` как сейчас (флаг CSRF от прямого `get_token` по-прежнему = не кэшировать, Л2), `_pack` пишет
   четвёртый элемент: кортеж использованных меток (`("csrf", <метка>)`, `("nonce", <метка>)`).
4. **Хит** — `_unpack` возвращает ответ и метки записи; нет меток — ответ байт-в-байт как сегодня (Л19).
5. **Подстановка** (`_fill`, одна функция для хита и промаха, до возврата из декоратора — Л13): токен —
   `get_token(request)` один раз на ответ, все вхождения метки; nonce — `str(request.csp_nonce)`; при подстановке токена —
   `patch_cache_control(private=True)` (Л15). На промахе — по меткам, отмеченным в этом запросе, независимо от того, попал
   ли ответ в кэш (Л3). `streaming` и непрорисованный ответ меток не несут (режим снят до рендера).
6. **404** (`cached_not_found`): только метка nonce вокруг `render()` и подстановка на хите и промахе; метки токена нет (Л9).
7. **Сбой слоя** — как сейчас fail-open, но подстановка не глотается молча: метка, оставшаяся в теле, — ERROR в лог и
   рендер мимо кэша (запрос не должен уйти с меткой вместо токена).

## 5. Инъекция метки (вопрос з)
Метка — `sfslot-` + `secrets.token_hex(16)`, своя на процесс, хранится в записи; в ответ посетителю она не уходит никогда
(подстановка на всех путях, замок «метки нет ни в одном ответе»). Пользователь не может её знать, значит не может вставить в
текст бизнеса, отзыв или название, чтобы получить токен в «чужом» месте. Даже при совпадении токен ушёл бы в тело той же
страницы того же посетителя — свой токен, видимый ему же; утечка третьему лицу возможна только через внешний адрес в
`href`/`src` — для этого нужна известная метка. Риск — LOW, замок — «метка из записи, а не из модуля»: запись с чужой меткой
(другой процесс) подставляется верно.

## 6. Замки до кода (первый коммит среза A, strict xfail; затем снять xfail)
Файл `apps/core/tests/test_se5a1_csrf_slot.py` (свой тест среза), настоящая главная через `RequestFactory` и полный стек
`django.test.Client` (`CACHES` locmem, `PUBLIC_PAGE_CACHE_TTL=60`, `ROOT_URLCONF="config.urls_tenant"`):
1. Анонимная главная с формами (C-блок подписки + товар с сердечком и кнопкой корзины) кэшируется: второй запрос — без вызова
   вьюхи (патч `siteconfig.normalize`, как в `:446`).
2. Два анонима (два `Client`) после хита получают РАЗНЫЕ значения `csrfmiddlewaretoken`, у каждого `Set-Cookie` CSRF-куки, и
   POST без JS (`enforce_csrf_checks=True`) сердечка, корзины и подписки с токеном из тела и кукой из ответа — не 403.
3. Метки нет ни в одном ответе: хит, промах, промах, не попавший в кэш (кука, flash, `session.modified`), `Http404` из
   вьюхи, ленивый `TemplateResponse`.
4. Ответ с кукой, не входящей в белый список (`sessionid` пустой сессии, `rueckruf`, `messages`), и запрос с непустой
   сессией (корзина) — не читают и не пишут кэш; через полный стек `Client` (Л6).
5. Прямой `get_token` во вьюхе — по-прежнему не кэшируется (старые `:147`, `:245` зелёные без правки).
6. Портал: `cache_public_page` — замки 1–3 на синтетической вьюхе с `{% csrf_token %}`; машинный ресурс (JSON) — тело
   байт-в-байт без подстановки, `get_token` не зван.
7. 404: тело без формы и без CSRF-куки (старые `test_fb33_m5a_not_found.py:545,570` зелёные), на хите nonce тела ==
   nonce заголовка `Content-Security-Policy-Report-Only`.
8. Nonce на главной: хит — nonce тела == nonce заголовка, у двух хитов nonce разные.
9. Детерминизм (Л10): два промаха главной демо-кита shop — тела равны после замены токена и nonce на `X`.
10. `Cache-Control: private` у ответа с подставленным токеном; у ответа без меток заголовок не появился.
11. Старая запись (кортеж из трёх) читается как хит без меток (Л11).
Переписать по решению владельца 2026-12-08 (вопрос 55 чеклиста): `test_real_storefront_home_with_a_form_is_not_cached`
(`apps/core/tests/test_storefront_cache.py:492`) → «главная с формой кэшируется, токены посетителей разные». Остальные
замки P0-1 не ослаблять.

### 6.1 Правки ревью плана (`planner`, 2026-12-09; отчёт `scratchpad/review-se5a1/plan.md`) — сильнее текста §4 и §6 выше
1. **Порядок промаха:** режим метки → `view()` → `finally` (снять режим, вернуть исходный `request.csp_nonce`) → `_cacheable` →
   `_pack` → `cache.set` → `_fill`. `_fill` до `_pack` кладёт в кэш токен первого посетителя; до `finally` — подставляет метку в
   себя. Замок: запись в кэше содержит метки и не содержит ни токена, ни nonce первого ответа.
2. **Метки:** обычные строки `sfslot-<token_hex(16)>`, отдельные для токена и nonce, одной длины, ни одна не префикс другой
   (замок). Использованные — по `label in response.content` после рендера, не флагами. Объект-метка nonce не вызываемый, без
   ложных `__len__`/`__bool__`; замок: `{% if request.csp_nonce %}nonce="{{ request.csp_nonce }}"{% endif %}` в режиме рисует метку.
3. **Белый список кук** — одна функция в `pagecache.py` на оба страничных декоратора, имена из `settings.CSRF_COOKIE_NAME` и
   `settings.LANGUAGE_COOKIE_NAME` в момент вызова; замок с `override_settings(CSRF_COOKIE_NAME="__Host-csrftoken")`. Старая
   кука `csrftoken` у браузеров в проде — мимо кэша (цена). Пустое имя куки — чужая.
4. **404:** режим метки nonce — только вокруг `render()` промаха (`pagecache.py:154`); подстановка — во всех трёх точках
   возврата (хит `:141-143`, повторное чтение под замком `:151-153`, промах `:162`), `_read_not_found` отдаёт ответ и метки;
   пути без записи (`:140,145,149`) — без режима. Замки на каждую ветку, включая HEAD-хит и исключение `render()` (уход в `_plain`).
5. **`Cache-Control: private`** — у любого ответа с подстановкой (токен или nonce). Машинные ресурсы (`machine_resource` ставит
   `public` и ETag по телу, `apps/core/machine_http.py:23-30`): тело без меток, `get_token` не зван, `private` не появился — замок.
6. **Формат:** `_pack(response, slots=())` — умолчание сохраняет вызовы в тестах; запись из трёх — хит без меток; старый код
   запись из четырёх считает промахом (откат безопасен); старые записи после выката несут nonce первого посетителя до TTL —
   допустимо в режиме отчёта.
7. **Сбои:** молчаливые `except: pass` вокруг `cache.get`/`cache.set` (`pagecache.py:319-320,329-330,351-352,361-362`) →
   WARNING с окном на процесс (как `_warn_not_found_cache`); метка, оставшаяся после `_fill`, — ERROR с путём и повторный рендер
   без режима метки.
8. **xfail:** strict xfail — только замки, красные до кода (1, 2, 3 в формулировке «запись с меткой есть И ответ без метки», 8,
   положительная половина 10). Замки 5, 11, отрицательные половины 7 и 10 — обычные сторожевые тесты (до кода зелёные, strict
   xfail дал бы XPASS).
9. **Условия замков:** nonce — с явным `override_settings(CSP_REPORT_ONLY="default-src 'self'; script-src 'self' 'unsafe-inline'")`;
   замки nonce и куки — через `Client` (у `RequestFactory` нет `csp_nonce` и Csrf-middleware); замок 8 — на хите и на промахе.
10. **Кука CSRF неверного формата** ставит флаг в `process_request` (`django/middleware/csrf.py:401-405`) — промах не кэшируется
   (безопасно, ожидаемо).
11. **Нормализаторы эталонов** (`_HEX32`, `_CSRF`, `_NONCE`) скрыли бы утёкшую метку — от утечки держат замок 3 и стенд B
   (поиск `sfslot-` в сыром теле).
12. **Ответы владельца 2026-12-09 (вопросы исполнителя A, до кода):** остаток метки после `_fill` ищется полным шаблоном
   `sfslot-[0-9a-f]{32}` (буквальное «sfslot-» в тексте бизнеса кэшу не мешает); найден — ERROR с окном на процесс, рендер
   вьюхи заново без режима метки, битая запись удаляется (`cache.delete`). `Cache-Control: private` — у любого ответа с
   подстановкой, то есть у каждой главной и каждой 404 (nonce есть всегда); предпросмотр дизайна (`private, no-store`) не трогаем.
13. **Ответ владельца 2026-12-09 после ревью A** (находка трёх ревьюеров: полный шаблон по всему телу даёт атаку текстом
   бизнеса — кэш общей страницы выключен, двойной рендер, двойной счёт `featured_impressions`): остаток метки ищется только
   ТОЧНЫМИ метками — метки записи и `CSRF_SLOT`/`NONCE_SLOT` процесса; прочий текст вида `sfslot-<hex32>` — текст. Остальное
   п.12 (ERROR с окном, рендер без режима, `cache.delete`) — как было. Отменяет «полный шаблон» п.12.

## 7. Срезы

Волны (по `plan_check`): 1 — P0; 2 — A; 3 — B. Срез A трогает безопасность (CSRF, куки, кэш) → `fable` и полное ревью (T-41).
Документы (`docs/build-log.md`, `docs/task-catalog.md`, `docs/project-memory.md` строка `pagecache`, `docs/pitfalls.md`,
грабли `sa-storefront`) — координатор на верхушке.

| Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка | Модель |
|---|---|---|---|---|---|---|
| P0 | — | `docs/se5a1-csrf-cache-plan-2026-12-08.md`, `docs/task-catalog.md`, `docs/roadmap-next-sprints.md` | — | 0 | `claude/fb33-stack21-session21-3-v4lpu4` | opus |
| A | P0 | `apps/core/pagecache.py:118-365`, `apps/core/context_processors.py`, `config/settings/base.py:235-251`, `apps/aggregator/views.py:457-462`, `apps/core/tests/test_storefront_cache.py:492-523`, `+apps/core/tests/test_se5a1_csrf_slot.py`, `apps/jobs/tests/test_fb33_s21c1_rueckruf.py`, `apps/core/tests/test_fb33_m5a2_cache_search.py`, `apps/aggregator/tests/test_portal_pages.py`, `apps/core/machine_http.py`, `apps/tenants/siteconfig.py` | `docs/build-log.md`, `docs/project-memory.md`, `docs/pitfalls.md`, `docs/skill-feedback.md` | 0 | `claude/se5a1-csrf-cache` | fable |
| B | A | `+scripts/se5a1_cache_stand.py` | — | 0 | `claude/se5a1-csrf-cache` | sonnet |

- **A** — механизм §4, замки §6 первым коммитом (strict xfail), затем код и снятие xfail; докстринги `_cacheable`,
  `cache_storefront_page`, модуля (Л21); комментарий `impression_beacon` (Л20). Гейт — `preflight.py --slice`; ядро → CI.
- **B** — стенд на `scripts/standlib.py` (Python-Playwright, без `playwright install`), стенд-БД с демо-китами: shop,
  friseur, retreat, hotel, restaurant + портал Solingen. На каждом: два контекста без JS, `GET /` ×2 → запись кэша есть
  (`pagecache._sf_key` в процессе стенда), токены контекстов разные, кука выдана; POST сердечка/корзины/подписки из тела
  после хита — не 403; nonce тела == nonce заголовка; ни в одном ответе нет `sfslot-`. Отчёт — таблица «бизнес · кэш до ·
  кэш после · POST» в передачу. Образец замера — `scripts/fb33_m5c_measure.py`.

## 8. ECC-прогоны

| Когда | Кто / что | Зачем |
|---|---|---|
| до кода, A | скиллы `sa-increment`, `sa-storefront` (кэш страниц, работа без JS), `django-security` (CSRF, куки), `django-tdd` | единые точки, грабли витрины, CSRF Django |
| до кода, B | скилл `sa-stand` | стенд без JS, `standlib` |
| ревью плана (до раздачи) | `planner` по `docs/review-checklist.md` → файл `scratchpad/review-se5a1/plan.md` | один круг по плану дешевле кругов правок |
| после кода A | `security-reviewer` (обязательно: CSRF, куки, утечка между посетителями, BREACH, инъекция метки) | ввод, авторизация, общий кэш |
| после кода A | `django-reviewer` (`opus`) по `docs/review-checklist.md` | всегда |
| после кода A | `silent-failure-hunter` | fail-open кэша, подстановка не должна глотаться (§4 п.7) |
| после B | `e2e-runner` — стенд B, обход с замером кэша, режим без JS | POST после хита на живом стеке |
| перед FF в `main` | полный `preflight.py` координатором; CI на ветке | ядро зовут все приложения |

## 9. Вопросы владельцу (до раздачи среза A)
1. **«Rückruf» на главной.** После SE-5a.1 форма на главной кэш не ломает; кука результата «Rückruf» (имя, телефон)
   уводит такой ответ мимо кэша. Снимать запрет `HOME_BANNED_BLOCKS` (ответ 20 стопки 21)? Рекомендация: да, отдельной
   задачей после стенда B (своё окно, эталоны «+ Block»), не в этом срезе.
2. **Белый список кук** (CSRF и язык; любая другая кука — мимо кэша). Цена: посетитель с оставшейся кукой пустой сессии
   кэш не получает. Рекомендация: принять — это закрывает Л5 и Л6 построением.
3. **Nonce CSP — в этом же срезе** (общий механизм, снимает предусловие блокирующего режима из `20-csp-rest`). Рекомендация: да.
4. **Портал** (`cache_public_page`) — тот же механизм (паритет декораторов, замки P0-1 параметризованы обоими). Рекомендация: да.

**Ответы владельца 2026-12-08** (по рекомендации координатора):
1. «Rückruf» на главной — **нет** в SE-5a.1; снятие `HOME_BANNED_BLOCKS` — отдельной задачей после стенда B (roadmap `se5a1-rueckruf-home`).
2. Белый список кук (CSRF и язык) — **да**.
3. Nonce CSP в этом же срезе — **да**.
4. Портал (`cache_public_page`) тем же механизмом — **да**.
Срок: одна из следующих сессий, отдельной задачей (карта `docs/fb33-map.md`, строка SE-5a.1); до раздачи среза A — ревью плана `planner`.

## 10. Ревью плана (`docs/review-checklist.md`, 2026-12-08) — только «риск есть»

| № | Риск | Замок / что в плане |
|---|---|---|
| 1, 2 | второй путь записи кэша или второй список «персональных» признаков рядом с `_cacheable` | всё в `pagecache.py`, одна `_fill` для хита и промаха; вход — одно условие на оба декоратора (§4 п.1, 5) |
| 3 | `get_token` дважды на ответ или по вызову на метку → разные маски в одном теле | один вызов на ответ; замок 2 сравнивает все вхождения в теле |
| 6 | старая запись из трёх элементов, чужая метка другого процесса | замок 11; метка из записи (§5) |
| 8 | fail-open слоя кэша молча оставит метку вместо токена | §4 п.7 (ERROR + рендер мимо кэша); `silent-failure-hunter` |
| 13 | в тестах TTL 0 — замки обязаны включать кэш явно и идти через полный стек | замки 2, 4 через `Client` с `override_settings(PUBLIC_PAGE_CACHE_TTL=60, CACHES=locmem)` |
| 14 | замок «не кэшируется» мог бы пройти и без правки | замки 1–3, 8 — strict xfail до кода; проверка вызова вьюхи патчем, а не наличием строки |
| 19 | без JS POST после хита | замок 2 с `enforce_csrf_checks=True`, стенд B без JS |
| 28 | права: приёмники POST не меняются, `csrf_exempt` не добавляется | замок 2 (403 без токена остаётся 403 — отрицательный случай) |
| 38 | `Vary` на хите, язык в ключе | старые замки `test_cache_hit_preserves_vary_header`, `test_language_in_cache_key` не трогаем; замок 10 (`Cache-Control`) |
| 39 | прогноз эталонов | grep 25 каталогов `golden_*`: рендер с TTL 0 мимо режима метки → 0 (§3.4) |
| 44 | замок кэша «зелёный только потому, что TTL 0» | все замки §6 — с TTL 60 |
| 53 | процессор `csrf_slot` зовётся на каждом рендере всех страниц | вне режима — один `getattr` и `{}`; без запросов к БД |
| 55 | старые тесты, которые решение делает неверными | найден `:492` (§6); перед кодом A — прогон `test_storefront_cache.py`, `test_pagecache.py`, `test_fb33_m5a_not_found.py`, `test_fb33_k_404_lock.py` с включённым механизмом, список — в передачу |
