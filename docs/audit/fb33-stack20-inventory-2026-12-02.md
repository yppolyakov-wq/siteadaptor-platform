# FB-33 стопка 20 — инвентарь отложенного (сверка с кодом)

Дата сверки: 2026-12-02. Источники: `docs/roadmap-next-sprints.md` блок «FB-33 — отложено (M7-0)», строки с ⏳ (172); `docs/fb33-remaining-plan-2026-11-24.md` §3.3 (17 пунктов через «·», из них 11 — дубли roadmap, 6 новых). Код, тесты и другие файлы не менялись, тесты не запускались; вердикты — по чтению кода и `git log -S`.

## 1. Сводка

Всего уникальных пунктов: **178** (172 roadmap + 6 новых из §3.3); ещё 11 пунктов §3.3 — дубли roadmap (см. §6, в счёт не входят).

| вердикт | число |
|---|---|
| актуально | 112 |
| сделано | 27 |
| устарело | 1 |
| решение | 31 |
| ops | 2 |
| не понял | 5 |
| **итого** | **178** |

«Актуально» механических: **36 из 112**.

Размер «актуально»: L — 4, M — 42, S — 66.

По классам (актуально / сделано / устарело / решение / ops / не понял):

| класс | всего | актуально | сделано | устарело | решение | ops | не понял | механ. |
|---|---|---|---|---|---|---|---|---|
| Решение владельца | 18 | 0 | 1 | 0 | 17 | 0 | 0 | 0 |
| Код-редактор | 39 | 25 | 8 | 1 | 4 | 0 | 1 | 2 |
| Код-витрина | 24 | 15 | 4 | 0 | 5 | 0 | 0 | 3 |
| Деньги | 13 | 5 | 5 | 0 | 2 | 1 | 0 | 1 |
| ПДн | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 |
| a11y | 19 | 16 | 2 | 0 | 1 | 0 | 0 | 11 |
| Стенды и процесс | 13 | 8 | 1 | 0 | 1 | 0 | 3 | 3 |
| Ops | 7 | 4 | 1 | 0 | 1 | 1 | 0 | 2 |
| Уборка | 36 | 33 | 3 | 0 | 0 | 0 | 0 | 14 |
| Уборка (§3.3) | 6 | 5 | 0 | 0 | 0 | 0 | 1 | 0 |

Примечание: «сделано» по 27 пунктам — доказательство в §3; ⏳ в roadmap по ним устарели (в т.ч. `S16-hook-redis` стоит и как ✅ в стопке 16, и как ⏳).

## 2. Актуально

Размер: S — до ~30 строк в 1–2 файлах, M — несколько файлов, L — новая модель/миграция/экран. «Механ.»: да — правка по образцу без проектных решений.

| ID | класс | суть | место | разм. | риск | механ. |
|---|---|---|---|---|---|---|
| ст.18 · M6c2b-2 | Код-редактор | object_structure.write: перепроверка _type_active под блокировкой (гонка) | apps/core/object_structure.py::write | S | данные | нет |
| ст.18 · M6c2b-4 | Код-редактор | code_for_path без пользователя не фильтрует неактивные объекты по may_view | apps/core/site_schema.py::code_for_path | S | безопасность (LOW) | нет |
| ст.6 · 6.17a | Код-редактор | ~80 видов блоков без окна вне M5d | scripts/fb33_m5d_inventory.py; apps/core/block_catalog.py | L | UX | нет |
| ст.3 · 3.6 | Код-редактор | Переводы своих вопросов объекта в окне | templates/tenant/_bw_faq.html (полей перевода у своих вопросов нет) | M | UX | нет |
| ст.3 · 3.7 | Код-редактор | aufbau_draft.info не показывает конфликт своих вопросов | apps/core/aufbau_draft.py::info | S | UX/данные | нет |
| ст.3 · 3.8 | Код-редактор | Ссылки на формы на общем хосте: первые 8 без поиска | apps/core/object_faq.py::LINKS_MAX | S | UX | нет |
| ст.3 · 3.12 | Код-редактор | Снимок show_on общий: «Abbrechen» вернёт места второго баннер-блока | apps/core/aufbau_draft.py::SIDE_PARTS (show_on/show_on_base) | M | UX/данные | нет |
| ст.3 · 3.14 | Код-редактор | Тексты итога корзины (Überschrift/Zeile für die Summe/Hinweis) не редактируются | templates/storefront/cart.html (итог); apps/core/form_spec.py | M | UX | нет |
| ст.2 · 2.3 | Код-редактор | Явный «Standard» поверх формы из Design | apps/core/block_card.py | S | UX | нет |
| ст.2 · 2.4 | Код-редактор | Значок ✓ на выбранной плитке вида | templates/tenant/_view_tiles.html | S | a11y/UX | нет |
| ст.2 · 2.9 | Код-редактор | «Wie anordnen» без JS: две формы, набранное при уходе теряется | templates/tenant/_block_window.html; apps/core/block_window.py | M | UX/данные | нет |
| ст.1 · 1.8 | Код-редактор | Плитки вида у about/process/cta/testimonials/trust/reviews/contact | apps/core/block_views.py::View (thumb_style); templates/tenant/_style_thumb.html | M | UX | нет |
| ст.1 · 1.9 | Код-редактор | Одна группа «Darstellung» вместо двух осей; вид «Liste» товаров главной | templates/tenant/_schema_list_field.html | M | UX | нет |
| ст.1 · 1.10 | Код-редактор | Подсказка «Regale» у «Liste» с source=categories | apps/core/block_views.py::View("regale") | S | UX | нет |
| ст.1 · 1.13 | Код-редактор | Плитки смены вида в две колонки, в макете M0-9 — три | templates/tenant/_view_tiles.html (grid-cols-2) | S | UX | да |
| ст.8 · 8.1 | Код-редактор | site_search ограничен хостом not_found только в «+ Block»; normalize принимает на любом | apps/tenants/siteconfig.py::normalize (site_search) | S | данные | нет |
| ст.10 · 10.4 | Код-редактор | Класс ui-tone-run («запущено») у плашки «Hauptliste» | templates/tenant/_cb_row.html; templates/tenant/site_schema.html | S | UX/a11y | да |
| ст.12 · 12.1 | Код-редактор | «Beispiele unserer Arbeit» без ссылки: нет записи nav_registry галереи | apps/core/detail_sections.py (раздел «Beispiele unserer Arbeit») | M | UX | нет |
| ст.12 · 12.4 | Код-редактор | «— ausgefüllt. / — leer.» для галочки «Video-Beratung» | apps/core/window_parts.py (_FILLED/_LIST_THIS) | S | a11y | нет |
| ст.12 · 12.5 | Код-редактор | Фраза про «Versandarten…» в note до «Er gehört fest…» | templates/tenant/_bw_inhalt.html | S | UX | нет |
| ст.7 · 7.1 | Код-редактор | Блок только с card при охвате «Den ganzen Typ» снимает layout типа; нет раздельного охвата по осям | apps/core/list_blocks.py::apply_type_scope | M | данные/UX | нет |
| передача · G10 | Код-редактор | page_row_ref(None, code) отвечает __page для любого типа | apps/core/site_schema.py::page_row_ref | S | UX | нет |
| ст.15 · S15-draft-fp | Код-редактор | Восстановленный черновик Студии не несёт отпечатка текстов секций главной | apps/core/aufbau_draft.py::_base_fingerprint | M | данные | нет |
| ст.15 · S15-usp-wie | Код-редактор | У usp_bar «Wie anordnen» ссылками, без JS набранное теряется | templates/tenant/_block_window.html (usp_bar) | M | UX/данные | нет |
| ст.15 · S15-von | Код-редактор | Параметр von принимает несуществующую текстовую страницу | apps/core/site_schema_views.py::_page_path (+ site_schema.code_for_path) | S | безопасность (LOW) | нет |
| ст.13 · S13-event-anchor | Код-витрина | Без JS после ошибки брони события редирект без #buchen | apps/events/public_views.py (редирект после ошибки брони) | S | UX | да |
| ст.13 · S13-event-early | Код-витрина | Ранние отказы брони события (имя, 429, нет мест, промокод) теряют ввод | apps/events/public_views.py (EVENT_INPUT_KEY слот сессии) | M | UX | нет |
| ст.14 · S14-E4-route-fp | Код-витрина | Маршрут тура и разделы структуры формой тура пишутся без своей сверки | apps/events/views.py::_save_form_fresh; apps/events/landing.py | M | данные | нет |
| ст.14 · S14-E4-compat | Код-витрина | Убрать ветку «нет details_base в POST — без проверки» после выката (выкат 2026-12-02 состоялся) | apps/events/views.py::_save_form_fresh | S | безопасность (LOW) | да |
| ст.14 · S14-a11y-targets | Код-витрина | 16 целей < 44 px вне схемы «Seitenaufbau» (сайдбар, Öffnen/Speichern/Verwerfen) | static/src/app.css (.ui-btn 40 px) | M | a11y | нет |
| ст.14 · S14-E1-L6 | Код-витрина | ⚙ на ключ страницы не несёт von: окно «Seite» правит настройки типа | apps/core/site_schema.py::settings_url | S | UX | нет |
| ст.13 · S13-d8-meta | Код-витрина | Страницы платформы/портала по токену получают только заголовок X-Robots-Tag, без meta | apps/core/middleware.py (X-Robots-Tag); шаблоны платформы/портала | M | безопасность/SEO | нет |
| ст.5 · 5.1a, 5.1b, 5.1c | Код-витрина | Якоря data-sf-section у разделов детали товара, корзины, подтверждения | templates/storefront/product_detail.html (есть только product_detail:21); cart.html; order_confirmation.html | M | UX | нет |
| ст.5 · 5.3 | Код-витрина | Ответы на удалённые до POST вопросы корзины теряются молча | apps/core/form_answers.py | S | данные | нет |
| ст.5 · 5.4 | Код-витрина | KDS: расшифровка custom_answers на каждый поллинг, без лимита | apps/orders/views.py (order.kds_answers = form_answers.rows) | M | производительность | нет |
| ст.1 · 1.3b | Код-витрина | Полоса главной: textarea однострочно, choice/bool не рисует | templates/storefront/sections/_anfrage.html (band_custom) | M | UX | нет |
| ст.9 · 9.3 | Код-витрина | «Slide» → «Banner-Slide» у фото категории | templates/storefront/_category_header.html (aria-label) | S | a11y/i18n | да |
| ст.9 · 9.10 | Код-витрина | Прогрев кэша 404 без блокировки | apps/core/pagecache.py::cached_not_found | S | производительность | нет |
| S13-§10.2-L6 | Код-витрина | Неоплаченные new (онлайн-оплата не дошла) стоят в голове доски KDS | apps/orders/views.py (выборка active на доске) | S | UX/учёт | нет |
| ст.15 · S15-intro-nl | Код-витрина | Вступления листингов схлопывают переносы строк (whitespace-pre-line только в каталоге) | templates/storefront/category/_root_header.html и др. шаблоны листингов | M | UX | нет |
| ст.13 · S13-advance | Деньги | advance.py зовёт settle_late_payment без защиты (settle_late_safely) | apps/finance/advance.py:254 | S | деньги | да |
| ст.13 · S13-notify-pending | Деньги | notify при сбое постановки в очередь оставляет строку с dedupe_key: повтор не создаётся | apps/notifications/services.py::notify | S | учёт | нет |
| ст.13 · S13-refund-open | Деньги | Пометка «Rückerstattung offen» в карточках записи, номера, билета (есть только у заказа) | apps/orders/payments.py::refund_open — образец; booking/stays/events не имеют | M | деньги/UX | нет |
| ст.13 · S13-timeouts | Деньги | Таймаут и max_network_retries у connect.refund и создания Checkout | apps/billing/connect.py::refund (retries=0 только у expire_session) | S | деньги | нет |
| S13-§9.5 | Деньги | Session.expire и при ручной отмене заказа владельцем (сейчас только автоотмена) | apps/orders/tasks.py (единственный вызов expire_open_sessions) | M | деньги | нет |
| S13-D5-offer | ПДн | Offer без FK на клиента при удалении по Art. 17 сохраняет имя/e-mail/note | apps/crm/dsgvo.py (ERASURE_POLICY, _email_linked без оферт) | M | ПДн | нет |
| ст.13 · S13-base-role | a11y | Роль сообщения об ошибке в storefront/_base.html: status → alert | templates/storefront/_base.html:332 | S | a11y | да |
| ст.13 · S13-kds | a11y | Доска KDS: text-gray-400 (контраст 2.54), кнопки 36 px | templates/orders/_kitchen_board.html | S | a11y | да |
| ст.13 · S13-event-form | a11y | Имя/e-mail/телефон брони события только с placeholder (нет label, maxlength) | templates/storefront/event_detail.html:81-83 | S | a11y | да |
| ст.13 · S13-csp | a11y | Инлайн-скрипты страницы события без nonce (CSP report-only) | templates/storefront/event_detail.html; apps/core/middleware.py::CSPReportOnlyMiddleware | M | безопасность | нет |
| ст.1 · 1.5 | a11y | Видимый фокус <summary> FAQ (меняет эталоны главной) | templates/storefront/sections/_faq.html; _faq_own.html | S | a11y | да |
| ст.1 · 1.11 | a11y | Рамка border-gray-200 < 3:1, устаревший текст про Seitenvorlage | templates/tenant/_schema_catalog_view.html | S | a11y | да |
| ст.2 · 2.15 | a11y | Контраст text-amber-600 ≈3,2:1 (эталоны многих сайтов) | templates/storefront/sections/_hero_widget.html; _hero_tiles.html | S | a11y | да |
| ст.5 · 5.6 | a11y | «Name *» в корзине без sr-only «(Pflichtfeld)» | templates/storefront/cart.html:129 | S | a11y | да |
| ст.8 · 8.12 | a11y | Плавная прокрутка слайдера без prefers-reduced-motion | templates/storefront/_slider_script.html (scrollBy/scrollTo smooth) | S | a11y | да |
| ст.9 · 9.4 | a11y | Без JS точки обложки и шапки — мёртвые кнопки | templates/storefront/_archetype_cover.html; _category_header.html | S | a11y | нет |
| ст.9 · 9.6 | a11y | Прочие кандидаты мелких целей (10 шаблонов: _fulfillment_choice, products, lookbook, …) | templates/storefront/{_fulfillment_choice,products,lookbook,wishlist,finder,offer,termin_manage,sections/_cta,menu/_panel_columns,booking_index} | M | a11y | да |
| ст.10 · 10.3 | a11y | Плашка «Hauptliste» + фраза «Die Hauptliste …» — повтор слова | templates/tenant/site_schema.html; _cb_row.html | S | UX | да |
| ст.11 · 11.5 | a11y | «Menü» без JS не переключает вкладки | templates/tenant/site_menu.html | M | a11y | нет |
| ст.11 · 11.6 | a11y | Нет <noscript> у «Menü» | templates/tenant/site_menu.html | S | a11y | да |
| ст.11 · 11.7 | a11y | Стрелки между вкладками «Menü» (APG) | templates/tenant/site_menu.html (role=tablist) | S | a11y | нет |
| ст.12 · 12.6 | a11y | Без JS после «Abbrechen» скрытой строки нет якоря #schema-row-… | apps/core/site_schema_views.py (редирект после Abbrechen) | S | a11y | нет |
| ст.8 · 8.3 | Стенды и процесс | Замки превью 404 подменяют _may_preview (monkeypatch) | apps/core/tests/test_fb33_m5a_not_found.py:588 | S | тесты | нет |
| ст.8 · 8.4 | Стенды и процесс | Замки 404 (R7) без resolver_match | apps/core/tests/test_fb33_m5a_not_found.py | S | тесты | нет |
| ст.8 · 8.13 | Стенды и процесс | LB4C_WRITE пишет даты маской | apps/core/tests/test_lb4c_section_parity.py (WRITE) | S | тесты | да |
| ст.8 · 8.14 | Стенды и процесс | Стенд C5 на свежей БД требует двух --setup (в шапке один) | scripts/fb33_m2i34_c5_window_stand.py (шапка) | S | стенд | да |
| ст.10 · 10.7 | Стенды и процесс | Замки-«греп» в test_fb33_m5b2_review2 | apps/core/tests/test_fb33_m5b2_review2.py | S | тесты | нет |
| передача · G4 | Стенды и процесс | Стенд M3-7 по умолчанию ждёт блок m3d1 (STAND_REF=st35c не в шапке) | scripts/fb33_m37_preview_stand.py:24 | S | стенд | да |
| передача · G11 | Стенды и процесс | Оракул подписи ★ — регэксп | apps/core/tests/test_fb33_m5b_page_row.py:129 | S | тесты | нет |
| ст.16 · S16-realign-dup | Стенды и процесс | realign_list_overlays и remap в realign_block_overlays сводят одинаковые ключи на первое вхождение | apps/tenants/siteconfig.py::realign_list_overlays / realign_block_overlays (setdefault) | M | данные (переводы) | нет |
| ст.7 · 7.4 | Ops | Одна блокировка на весь отрезок миграций деплоя (сейчас по шагу) | scripts/deploy.sh; apps/core/ops_lock.py::hold | M | данные | нет |
| ст.7 · 7.5 | Ops | seed_demo_tenants: код выхода ≠ 0, если часть китов упала | apps/tenants/management/commands/seed_demo_tenants.py::_seed (только печатает ошибки) | S | ops | да |
| ст.7 · 7.6 | Ops | WARNING «блокировку держит родитель» на каждый кит при --jobs — одной строкой | apps/core/ops_lock.py::hold (ENV_HELD) | S | ops | да |
| передача · F31 | Ops | Нет защиты от ручного migrate в обход run_locked | apps/core/ops_lock.py; scripts/deploy.sh | M | данные | нет |
| ст.18 · M6c2b-7 | Уборка | Мёртвый старый путь коммита объектов _commit_object/_commit_sections/OBJECT_EDIT_VIEWS (+ замки) | apps/core/aufbau_draft.py::_commit_object, ::OBJECT_EDIT_VIEWS | M | учёт | да |
| ст.18 · 18c-1 | Уборка | «Только чтение» экрана целиком: прятать «⋯», «Block hinzufügen», «Speichern» (решение 30 принято) | apps/core/site_schema_views.py; templates/tenant/site_schema.html | M | UX/безопасность | нет |
| ст.18 · 18c-3 | Уборка | Состояние A страницы объекта показывает строки общей структуры, а не кандидата; ★ layout | apps/core/aufbau_draft.py (own_saved/_own_rows); _own_setting_op | L | UX | нет |
| ст.18 · 18c-4 | Уборка | losses() отдаёт готовые строки: нужен структурный вывод (Y-8, lang у имён) | apps/core/object_structure.py::losses | M | a11y | нет |
| ст.18 · 18c-5 | Уборка | LOW M6b3: md5 ключа памятки пропусков, код выхода, шаг deploy.sh без таймаута | apps/core/structure_migration.py; scripts/deploy.sh | M | данные | нет |
| ст.18 · 18c-6 | Уборка | LOW M6c4: обёртка events/views.py::_page_row; deviations() без вызовов; два способа code_of/category_code; мёртвые msgid | apps/events/views.py::_page_row; apps/core/object_structure.py::deviations, ::code_of; apps/core/site_schema.py::category_code | M | учёт | нет |
| ст.18 · 18c-8 | Уборка | counts дублирует условие own_filter (a2_note уже вынесен) | apps/core/object_structure.py::counts → site_schema.own_filter; aufbau_draft.py::a2_note сделан | S | учёт | да |
| ст.18 · 18d-1 | Уборка | Шаблон группы акций без хоста (style, «regale») не переносится: candidate() не читает код | apps/core/object_structure.py::candidate; apps/core/structure_migration.py | M | данные | нет |
| ст.18 · 18d-2 | Уборка | has_legacy_data — второе определение «старые данные», без style групп | apps/core/object_structure.py::has_legacy_data | S | данные | нет |
| ст.18 · 18d-3 | Уборка | Календарь событий на ru показывает месяц по-немецки (_DE_MONTHS) | apps/events/public_views.py::_DE_MONTHS | S | UX/i18n | да |
| ст.18 · 18d-4 | Уборка | Сценарии плана не покрыты стендом (gilt, picker, names, caps, parts, newsec); 7 подстрочных замков aufbau.js | scripts/fb33_m6_struktur_stand.py | L | тесты | нет |
| ст.18 · 18d-5 | Уборка | Остаток переноса обходится в деплое дважды-трижды (--residue, два warn_step) | scripts/deploy.sh; apps/core/structure_migration.py | S | ops | нет |
| ст.18 · 18d-6 | Уборка | Шапка _object_page_row.html про Kartenform устарела; хрупкий split в замке | templates/tenant/_object_page_row.html:1; apps/catalog/tests/test_fb33_m6c4_form_row.py::test_m6c4_1_product_page_row_in_basics | S | учёт | да |
| ст.18 · 18d-7 | Уборка | Сидер M6b4: запись без lock_timeout; приватный вызов group_page_for_host из demo_kits | apps/tenants/demo_kits.py (os_.group_page_for_host); apps/core/object_structure.py | M | данные | нет |
| ст.18 · 18d-8 | Уборка | Старый текст вопроса «Ungespeicherte Änderungen…» в замке/стенде Студии — сверить | scripts/fb33_m4_studio_settings_stand.py:182; apps/core/tests/test_fb33_m4_window_links.py | S | тесты | нет |
| ст.18 · 18d-9 | Уборка | SYSTEM_CALLER_FILES содержит demo_i18n.py без вызовов писателя | apps/core/tests/test_fb33_m6a2_registry.py::SYSTEM_CALLER_FILES | S | учёт | да |
| ст.18 · 18d-10 | Уборка | test_m6_readers_classified красный: structure_migration.py не в перечне A/B/C (стопка 19) | apps/core/tests/test_fb33_m6b1_readers.py::test_m6_readers_classified | S | тесты | да |
| ст.18 · 18d-11 | Уборка | plan_check не знает удалённых файлов и .po-коммитов координатора; формат «ветка → ветка» | scripts/plan_check.py | M | процесс | нет |
| ст.13 · S13-mark-paid | Уборка | Тело mark_*_paid трижды (booking/stays/events) + второй платёж заказа inline — свести | apps/{booking,stays,events}/payments.py; apps/orders/payments.py::mark_order_paid | M | деньги | нет |
| ст.1 · 1.6a | Уборка | Старый конструктор подписывает виды FAQ по SECTION_STYLE_LABELS, не по faq_views | apps/tenants/siteconfig.py::SECTION_STYLE_LABELS; templates/tenant/site_home.html | M | учёт | нет |
| ст.1 · 1.12 | Уборка | media_registry не учитывает фото блоков (GC медиа) | apps/core/media_registry.py (docstring: блоки не сканируются); block_catalog.INACTIVE_FIELDS | M | данные | нет |
| ст.4 · 4.10 | Уборка | aufbau_url в контексте Студии шаблоном не читается | apps/core/views.py ("aufbau_url") | S | учёт | да |
| ст.5 · 5.11 | Уборка | Мёртвый JS «Liste»: [data-lb-source] в site_home.html | templates/tenant/site_home.html:2869-2870 | S | учёт | да |
| ст.5 · 5.12 | Уборка | «Im Kabinett ändern» / «Manage slides» — старые области Студии | templates/tenant/site_home.html:313; templates/tenant/_stu19_summary.html:13 | S | учёт | нет |
| ст.3 · 3.3 | Уборка | Мёртвые msgid «Kompakte Zeile», «Preis-Etikett» ×5 .po (в коде нет) | locale/{de,en,ru,tr,uk}/LC_MESSAGES/django.po | S | учёт | да |
| ст.2 · 2.7 | Уборка | Мёртвая ветка f.name == "card" | templates/tenant/_schema_list_field.html:3,14 | S | учёт | да |
| ст.8 · 8.9 | Уборка | i18n_input.extra_locales глотает исключение без лога | apps/core/i18n_input.py::extra_locales | S | учёт | да |
| ст.9 · 9.1 | Уборка | Общий JS «точка + aria-current» в трёх шаблонах | templates/storefront/_archetype_cover.html; _category_header.html; sections/_banner_slider_script.html | M | учёт | нет |
| ст.10 · 10.6 | Уборка | Двойной расчёт page_row_ref/pseudo_row во вьюхе | apps/core/site_schema_views.py (страницы ~286, 825, 833, 970) | S | учёт | нет |
| ст.11 · 11.8 | Уборка | Миниатюры строк схемы — снос отдельной уборкой | templates/tenant/_schema_thumb.html | S | учёт | нет |
| ст.7 · 7.2 | Уборка | Вызовы apply_type_scope в Студии (Save, site_preview_draft) только чистят случайный ключ | apps/core/views.py (apply_type_scope) | S | учёт | да |
| ст.7 · 7.3 | Уборка | msgid «Den ganzen Typ» (без имени) ×5 .po не используется | locale/*/LC_MESSAGES/django.po (msgid "Den ganzen Typ"); в коде только «…: %(typ)s» | S | учёт | да |
| S13-D6 | Уборка | Три копии CSV-помощника рядом с core/csv_safe.csv_safe | apps/aggregator/admin.py::_csv_safe; apps/catalog/views.py::_csv_safe; apps/core/legacy_redirects.py::_safe_cell | S | безопасность (CSV-инъекция) | да |
| M7 · promo_grouping рядом с «Abschnitte» (38 мест) | Уборка (§3.3) | Второй список/ключ promo_grouping рядом с Abschnitte | apps/promotions/views.py::_promo_grouping; apps/tenants/siteconfig.py::normalize_promo_grouping | M | учёт | нет |
| M7 · подпись «Kartenform der Produkte und Leistungen» у номеров/событий/туров | Уборка (§3.3) | Подпись настройки product_card_form вводит в заблуждение для номеров, событий, туров | apps/core/page_settings.py (product_card_form) | S | UX | нет |
| M7 · «Feinschliff» Студии, use_page_preset, add_type_block | Уборка (§3.3) | Остаток FB-27: действия Студии use_page_preset:/add_type_block: и ключ «Feinschliff» | apps/core/views.py (действия use_page_preset:, add_type_block:); apps/core/site_schema.py | M | учёт | нет |
| M7 · второй писатель usp_bar | Уборка (§3.3) | usp_bar пишут home_builder_view (старый конструктор) и parse_content_sections | apps/core/views.py::home_builder_view (x['usp_bar']=); apps/tenants/siteconfig.py::parse_content_sections | M | данные | нет |
| M7 · FB-31.7 B4 и PAGE_LEGACY_READ | Уборка (§3.3) | Не сделана команда drop_legacy_page_keys (B4); флаг PAGE_LEGACY_READ остаётся | apps/core/page_axes_migration.py (PAGE_LEGACY_READ); config/settings/base.py:344; команды drop_legacy_page_keys нет | L | данные | нет |

## 3. Сделано / устарело (в roadmap — ✅)

| ID | чем закрыт / почему устарел |
|---|---|
| ст.5 · 5.2 | **сделано**: allow-scripts в кадре «Vorschau» — static/js/aufbau_preview.js (sandbox="allow-same-origin"); замок test_fb33_m37_preview.py::test_frame_sandbox_has_no_scripts_forms_or_top_navigation |
| ст.18 · M6c2b-1 | **сделано**: ★ настройки на странице объекта (setting_codes/row_settings отдавали []) — apps/core/site_schema.py::_own_setting_codes / row_settings (M6c3/M6c4) |
| ст.4 · 4.11 | **сделано**: «Auf der Seite bearbeiten» вело на образец типа — apps/core/site_schema_views.py (E1: `von` → preview_url объекта) |
| ст.4 · 4.12 | **сделано**: «Seitenaufbau öffnen» у баннера не на главной — голый экран — apps/core/views.py (E2, ст.14); замок apps/core/tests/test_fb33_e2_studio_links.py |
| ст.5 · 5.10 | **сделано**: Ссылка «Liste» блока страницы (не главной) на окно — apps/core/views.py (E2, ст.14); test_fb33_e2_studio_links.py |
| ст.3 · 3.4 | **сделано**: Форма события/тура перезаписывает прочие ключи details — apps/events/views.py::_save_form_fresh (details_base, E4); apps/events/landing.py::fingerprint |
| ст.3 · 3.5 | **сделано**: «Überschrift» блока FAQ в окне, черновик её не держал — templates/tenant/_bw_faq.html (faq_title); apps/core/aufbau_draft.py (FAQ_TITLE_KEYS, E5) |
| ст.3 · 3.10 | **устарело**: Ось «Breite der Seite» на одну страницу — строки «Breite der Seite» в коде нет |
| ст.10 · 10.5 | **сделано**: Имя главного списка в blocks_for без тенанта («Sets & Pakete» у гастро) — apps/core/site_schema.py::main_list_name(host, tenant); blocks_for передаёт tenant |
| ст.12 · 12.3 | **сделано**: «Woher» — одна подпись вкладки, не из нескольких полей — apps/core/detail_sections.py (M5d-8, E7) |
| ст.1 · 1.3a | **сделано**: Перевод закреплённых подписей заявки («What do you need?») — templates/storefront/_anfrage_form.html ({% trans %}); msgid в 5 .po (ru «Что вам нужно?») |
| ст.8 · 8.6 | **сделано**: Превью подтверждения несёт JSON-LD — templates/storefront/_base.html:30 (storefront_personal_noindex скрывает localbusiness_jsonld; D7) |
| ст.9 · 9.11 | **сделано**: JSON-LD на выдаче ?q= — templates/storefront/_base.html:30 (storefront_search_noindex; D7) |
| ст.7 · 7.14 | **сделано**: «Jetzt bezahlen» видна за минуты до отмены / при оплате «в пути» — apps/orders/payments.py::pay_window_closed / payment_processing; templates/storefront/order_confirmation.html (D4a) |
| ст.6 · 6.8b | **сделано**: mark_order_paid → False = 200 без заказа молча — apps/billing/webhooks.py::_money_not_booked (D3) |
| ст.6 · 6.18c | **сделано**: Лишний лог/запрос на повтор вебхука (catch_up при «same») — apps/orders/payments.py::mark_order_paid (missing_customer_mails, D3) |
| ст.7 · 7.11 | **сделано**: Session.expire в Stripe при автоотмене не зовётся — apps/orders/payments.py::expire_open_sessions; apps/orders/tasks.py (D4a) |
| ст.7 · 7.12 | **сделано**: «Второй intent» у брони/номера/билета — apps/booking\|stays\|events/payments.py (payment_holds.is_extra_payment/record_extra_payment, D4b) |
| передача · F21 | **сделано**: Два платежа на неотменённом заказе (вернуть второй сразу) — apps/core/payment_holds.py::is_extra_payment; apps/orders/payments.py::_is_late_new_payment (D4a/D4b) |
| ст.5 · 5.5 | **сделано**: Notification.payload с ответами владельцу — в DSGVO-карту — docs/dsgvo-review.md:14 (payload, срок 30 дней); apps/notifications/tasks.py::purge_payloads |
| ст.12 · 12.11 | **сделано**: registration.collect не сверяет select со списком (формула в CSV) — apps/events/registration.py::invalid_selects (D6) |
| ст.18 · M6c2b-5 | **сделано**: Без права просмотра страницы объекта — голый 404 — templates/tenant/schema_no_access.html (M6c3, 44c1661b5) |
| ст.18 · M6c2b-6 | **сделано**: Отмена, вернувшая к общей структуре, не объявляется; подписи «eigene Struktur» — apps/core/site_schema_views.py (текст «Diese Seite zeigt wieder die gemeinsame Struktur.»); M6c3 (5891189b3, 792bf95a0) |
| ст.16 · S16-hook-redis | **сделано**: Хук сессии экспортировал REDIS_CACHE_URL=…/1 (база кэша pytest) — .claude/hooks/session-start.sh (экспорта нет); дубль ✅-строки ст.16 в roadmap |
| ст.3 · 3.18 | **сделано**: lock_timeout для migrate_schemas — scripts/deploy.sh (PGOPTIONS=-clock_timeout=3000 у migrate_schemas --tenant; M6a1) |
| ст.18 · 18c-2 | **сделано**: Замки M6c3 91/92/93 проверяли подстроки aufbau.js — стенд — scripts/fb33_m6_struktur_stand.py; коммиты 448dbfbff, 24477eda8 |
| ст.18 · 18c-7 | **сделано**: Текст data-ps-leave у «Gemeinsame Struktur bearbeiten»; строка «Seite im Shop» у товара (решения 31–32) — коммиты 29d9efdb9, 9791ad518, 6fde38925 (M6c4.1) |
| ст.9 · 9.13 | **сделано**: _default_rows кэширует dict — apps/core/site_schema.py::_default_rows (lru_cache, возвращает tuple) |

## 4. Решение владельца и ops

| ID | вердикт | суть |
|---|---|---|
| ст.4 · 4.8 | решение | «Speichern und öffnen» у ⚙ Студии при несохранённых правках |
| ст.6 · 6.6 | решение | Остальные онлайн-оплаты требуют e-mail до оплаты, адрес из вебхука не берут |
| ст.6 · 6.7 | решение | Принятый риск: письма на непроверенный адрес из Stripe, «старейший клиент» по e-mail |
| ст.3 · 3.1 | решение | Путаница «Kompakt mit Foto» (форма) и «Kompakte Zeilen» (вид) |
| ст.3 · 3.2 | решение | Форма карточки «Nur Text» (строка без фото): макет за владельцем |
| ст.1 · 1.7 | решение | Новые виды Team/Galerie, «Fotos zeigen», «Abstand» |
| ст.8 · 8.2 | решение | Заголовок «Beliebt» у набора «Hauptmenü» на любой странице |
| ст.8 · 8.7 | решение | Сбросивший все поля владелец при смене типа получит пресет снова |
| ст.8 · 8.10 | решение | Контраст неактивной точки слайдера / обложки bg-white/50 (~1,5:1) |
| ст.8 · 8.11 | решение | Серые ссылки подвала text-gray-400 |
| ст.10 · 10.1 | решение | «in ★ bearbeiten» ≠ доступному имени (WCAG 2.5.3) |
| ст.11 · 11.3 | решение | Новый блок получает CBLOCK_DEMO_DATA |
| ст.12 · 12.2 | решение | «In der Anprobe zurücklegen»: ключ site_config["anprobe"] без экрана |
| ст.7 · 7.9 | решение | Брошенные онлайн-заказы С e-mail висят бессрочно: отменять ли через 72 ч |
| ст.7 · 7.10 | решение | Лимит пересоздания неоплаченных заказов (удержание товара серией брошенных) |
| ст.7 · 7.15 | решение | Сообщить владельцу, что повтор возврата покрывает «отменил оплаченный, Stripe отказал» |
| S13-D5-event-cancel | решение | Сводка владельцу «Veranstaltung abgesagt» несёт коды билетов: стирать ли |
| ст.18 · M6c2b-3 | решение | Семантика «сброс → набран перевод → Speichern»: копия или write(None) |
| ст.1 · 1.6c | решение | «Erste Frage geöffnet» у FAQ — строки в коде нет (новая опция) |
| ст.8 · 8.8 | решение | Язык, включённый позже, не получает перевод подписи пресета (принято «в безопасную сторону») |
| ст.15 · S15-vorher | решение | «Vorher & nachher» без экрана правки (решение владельца 2026-11-25) |
| ст.14 · S14-E4-photos | решение | При отказе формы события/тура фото и delete_image не сохраняются (решение 2026-11-24: просьба в сообщении) |
| ст.9 · 9.8 | решение | Query и cookie обходят кэш 404 — принято |
| ст.9 · 9.9 | решение | Поля Tenant на 404 устаревают до 60 с — принято |
| S13-§9.9 | решение | Подтверждения /bestellung/<code>/ несут LocalBusiness и без noindex — после мнения seo-specialist |
| S13-§10.2-L7 | решение | FAQPage на выдаче ?q= — вопрос seo-specialist |
| ст.13 · S13-replay | ops | Повтор старых Stripe-событий второго платежа после деплоя D4 станет «новым вторым платежом» |
| ст.7 · 7.13 | решение | Писем владельцу «заказ отменён автоматически» и «поздняя оплата возвращена» нет |
| S13-§9.12 | решение | Автовозврат оплаты без сделки (Connect): сейчас письмо «Zahlung nicht verbucht» |
| ст.9 · 9.5 | решение | Автоход обложки 6 с без кнопки паузы (WCAG 2.2.2) |
| ст.16 · S16-hreflang | решение | Переводы SEO страницы отдаются на одном адресе; языковые адреса и hreflang (решение 2026-11-26) |
| ст.1 · 1.1 | ops | Снять позиционный legacy_event_i18n после form_i18n_realign и --residue на сервере (до 2026-12-15) |
| ст.9 · 9.7 | решение | Кэш 404 не заменяет лимит частоты |

## 5. Не понял

| ID | почему |
|---|---|
| ст.3 · 3.11 | Виды мест «Katalog»/«Seite» в «Wo zeigen», «Wo zeigen» у слайдера — apps/core/window_banner.py: формулировка не соотносится с конкретным символом |
| ст.7 · 7.7 | Студия (studio_pages) и прочие списки страниц вне site_schema — гейт «Versand без заказов» не проверен — это проверка, а не дефект: нужен стенд/ручной прогон |
| передача · I1 | Итог обхода верхушки стопки 12 в build-log.md не записан — запись в docs/build-log.md; исходных данных обхода в коде нет |
| ст.16 · S16-m2i5c-stand | Стенд m2i5c --only-t4 на БД среза T3 не находит кнопку «Übersetzen» — нужен запуск стенда: дефект стенда или окружения не определить по коду |
| M7 · пресет «Raster» каталога | Неясно, что именно убирать: «raster» — режим по умолчанию каталога — apps/catalog/catalog_parts.py (parts.products or "raster") |

## 6. Дубли и связки

Дубли §3.3 ↔ roadmap (одно и то же):

- M7 · миниатюры строк схемы ↔ ст.11 · 11.8
- M7 · мёртвый JS «Liste» ↔ ст.5 · 5.11
- M7 · aufbau_url ↔ ст.4 · 4.10
- M7 · ветка f.name == "card" ↔ ст.2 · 2.7
- M7 · SECTION_STYLE_LABELS старого конструктора ↔ ст.1 · 1.6a
- M7 · мёртвые msgid «Den ganzen Typ» ↔ ст.7 · 7.3
- M7 · мёртвые msgid «Kompakte Zeile», «Preis-Etikett» ↔ ст.3 · 3.3
- M7 · три копии JS «точка + aria-current» ↔ ст.9 · 9.1
- M7 · _default_rows кэширует dict ↔ ст.9 · 9.13
- M7 · двойной page_row_ref/pseudo_row ↔ ст.10 · 10.6
- M7 · extra_locales глотает исключение ↔ ст.8 · 8.9

Связки внутри roadmap (одна правка закрывает или затрагивает оба):
- ст.5 · 5.4 ↔ ст.13 D2 · S13-§10.2-L6 (KDS: лимит расшифровки / неоплаченные `new` в голове доски)
- ст.7 · 7.11 (сделано) ↔ S13-§9.5 (`Session.expire` при ручной отмене) — тот же `expire_open_sessions`
- ст.7 · 7.12 (сделано) ↔ F21 (сделано) ↔ S13-mark-paid (свод тела `mark_*_paid`)
- ст.6 · 6.8b ↔ ст.6 · 6.18c ↔ S13-§9.12 (D3: вебхук без сделки)
- ст.8 · 8.6 ↔ ст.9 · 9.11 (оба сделаны D7) ↔ S13-§9.9 ↔ S13-§10.2-L7 (остаток D7 — мнение `seo-specialist`)
- S13-D5-event-cancel ↔ S13-D5-offer ↔ ст.5 · 5.5 (D5, ПДн; 5.5 сделано)
- ст.3 · 3.4 (сделано) ↔ S14-E4-route-fp ↔ S14-E4-compat ↔ S14-E4-photos (один модуль `events/views.py::_save_form_fresh`)
- ст.9 · 9.4 ↔ ст.9 · 9.5 ↔ ст.8 · 8.12 ↔ ст.9 · 9.1 (обложка/слайдер: общий JS и шаблоны)
- ст.11 · 11.5 ↔ 11.6 ↔ 11.7 (экран «Menü», один шаблон `site_menu.html`)
- ст.8 · 8.10 ↔ ст.8 · 8.11 ↔ ст.2 · 2.15 ↔ ст.1 · 1.11 ↔ ст.1 · 1.5 ↔ ст.9 · 9.6 ↔ S13-kds ↔ S14-a11y-targets (контраст/цели — одна a11y-волна; эталоны)
- ст.8 · 8.3 ↔ 8.4 ↔ 10.7 ↔ G11 (гигиена замков: подмена, греп, регэксп)
- ст.18 · M6c2b-7 ↔ 18c-6 ↔ 18c-8 ↔ 18d-2 ↔ 18d-9 ↔ 18d-10 (хвосты `object_structure`/реестра: мёртвый код, второе определение, перечни замков)
- ст.18 · 18c-2 (сделано) ↔ 18d-4 (продолжение: сценарии стенда и 7 подстрочных замков)
- ст.18 · 18c-5 ↔ 18d-5 ↔ 18d-7 (шаг `deploy.sh`/сидер: таймауты, двойной обход остатка)
- ст.18 · 18c-7 (сделано) ↔ 18d-8 (старый текст вопроса в замке/стенде Студии)
- ст.18 · 18c-3 ↔ 18c-1 (экран «Seitenaufbau» объекта; срез M6e2)
- ст.3 · 3.3 ↔ ст.7 · 7.3 ↔ 18c-6 (мёртвые msgid; правка `.po` — через координатора, i18n-гейт на CI)
- ст.7 · 7.4 ↔ F31 ↔ 3.18 (сделано) (блокировки/`lock_timeout` миграций)
- ст.7 · 7.5 ↔ 7.6 (`seed_demo_tenants`/`ops_lock`)
- S15-usp-wie ↔ M7 · второй писатель `usp_bar` (оба про `usp_bar`)
- ст.3 · 3.1 ↔ M7 · подпись «Kartenform der Produkte und Leistungen» (карточные формы)
- ст.1 · 1.6a ↔ ст.1 · 1.9 (виды секций старого конструктора и «Darstellung»)
- S13-D6 (3 копии CSV-помощника) ↔ ст.12 · 12.11 (сделано, `invalid_selects`) — одна тема CSV-инъекций
- S16-hook-redis (⏳) ↔ ✅-строка S16-hook-redis (дубль в самом roadmap)
