# Карта области «витрина и кэш»

Снято с кода 2026-12-02. Для исполнителя следующей задачи на публичной витрине бизнеса: где лежит,
кто пишет, кто читает, что сломается. Правила «что звать и чего не делать» — скилл
`.claude/skills/sa-storefront/SKILL.md`; единые точки истины — `docs/project-memory.md` §3; грабли —
`docs/pitfalls.md` §3 и §5; оглавление ядра — `docs/codemap-core.md`.

Ссылки: `файл::имя` — символ верхнего уровня файла; номеров строк нет намеренно. Справка по файлу —
`uv run python scripts/codemap.py <файл>`, по полю — `--field site_config`, по ключу — `--key <ключ>`.

## 1. За минуту

Витрина — публичный сайт бизнеса на субдомене или своём домене (схема тенанта). Почти всё, что
владелец настраивает про сайт, лежит в одном JSON-поле `Tenant.site_config` (public-схема); товары,
услуги, номера, события, акции — в моделях схемы бизнеса. HTML рисуется сервером (Django-шаблоны
`templates/storefront/`, HTMX/Alpine — улучшение, а не условие).

**Чтение (посетитель):**
`Tenant.site_config` (сырое) → `apps/core/page_settings.py::raw_config` (сохранённое либо превью)
→ `apps/tenants/siteconfig.py::normalize` (чистит, дописывает умолчания, выбрасывает неизвестное)
→ `apps/tenants/siteconfig.py::localize` (накладывает оверлей языка из ключа `i18n`) → вьюха
(`apps/promotions/public_views.py::storefront_home`, `apps/promotions/public_views.py::product_list`
и вьюхи `public_views.py` остальных приложений) собирает данные через слой ядра
(`apps/core/list_blocks.py::resolve_for`, `apps/core/facets.py::provider_for`,
`apps/core/sellable.py::sellable_for`, `apps/promotions/price_layer.py::attach_promos`) → шаблон и
теги `apps/tenants/templatetags/siteui.py` → HTML. Общий «хром» сайта (меню, шрифты, акцент,
корзина) кладёт контекстный процессор `apps/core/context.py::modules_nav` — он нормализует конфиг
ещё раз, независимо от вьюхи.

**Кэш:** целиком HTML кэшируется только у главной (`apps/core/pagecache.py::cache_storefront_page`)
и у страницы 404 (`apps/core/pagecache.py::cached_not_found`). Остальные страницы витрины рисуются
на каждый запрос.

**Запись (владелец в кабинете):** форма или операция → проверка на границе
(`apps/core/page_settings.py::validate`, `apps/tenants/siteconfig.py::normalize`,
`apps/core/richtext.py::sanitize_page`) → запись `site_config` → сброс кэша
(`apps/core/pagecache.py::bump_storefront_cache`). Писателей `site_config` много (§3.2) — это
главный источник дефектов области.

## 2. Хранение

### 2.1. Поля и модели

| Что | Где | Формат, потолки |
|---|---|---|
| `site_config` | `apps/tenants/models.py::Tenant` (public-схема), JSONField, `default=dict` | словарь ~90 ключей верхнего уровня; допустимый состав — только то, что возвращает `apps/tenants/siteconfig.py::_normalize_impl` |
| `primary_color` | тот же `Tenant`, CharField 7 | акцент сайта — поле, а НЕ ключ конфига; цвет текста на нём — `apps/core/colors.py::ink_on` |
| `published_at`, `email_pending` | тот же `Tenant` | видимость витрины гостям; отдельные поля намеренно (комментарий в модели: ~30 писателей пишут `site_config` целиком и затёрли бы метку) |
| `default_locale`, `enabled_locales` | тот же `Tenant` | языки витрины; оверлеи переводов лежат в `site_config["i18n"]` |
| `impressum`, `privacy_policy`, `withdrawal_policy` | тот же `Tenant`, TextField | плоские правовые тексты — третья ступень резолвера (§4.4) |
| правовой текст по языку | `apps/core/models.py::LegalDoc` (схема бизнеса), пара `kind` + `locale` | `apps/core/legal.py::LEGAL_TEXT_MAX` = 200 000 символов; длиннее — отказ `apps/core/legal.py::LegalTextTooLong`, не обрезка |
| версия кэша витрины | Redis, ключ `sfver:{schema}`, без TTL | целое, растёт на каждый сброс |
| HTML главной | Redis, ключ `sfpage2:{host}:{schema}:{path}:{lang}:v{версия}` | TTL `PUBLIC_PAGE_CACHE_TTL` (120 с в `config/settings/base.py`, 0 в `config/settings/test.py`) |
| HTML страницы 404 | Redis, ключ `sf404:{host}:{schema}:{lang}:v{версия}` — без пути | TTL не больше `apps/core/pagecache.py::NOT_FOUND_CACHE_TTL` (60 с) |
| HTML портала | Redis, ключ `pubpage2:{host}:{path}:{lang}` | только TTL, версии нет (область портала) |

### 2.2. Ключи `site_config` (группами)

Полный перечень — тело `apps/tenants/siteconfig.py::_normalize_impl`; кто пишет и читает один ключ —
`uv run python scripts/codemap.py --key <ключ>`.

| Группа | Ключи | Нормализатор и потолки |
|---|---|---|
| Главная: секции | `sections` (порядок, `enabled`, стиль, раскладка), `section_titles`, `section_intros` | `apps/tenants/siteconfig.py::normalize_sections`; реестр `apps/tenants/siteconfig.py::SECTIONS`; стили `apps/tenants/siteconfig.py::SECTION_STYLES` |
| Главная: тексты и баннеры | `hero_title`, `hero_text`, `about_title`, `about_text` и остальное из `apps/tenants/siteconfig.py::TEXT_FIELDS`; `heroes`, `hero_style`, `hero_image`, `hero_banners`, `cta` | `apps/tenants/siteconfig.py::normalize_heroes`; `apps/tenants/siteconfig.py::HERO_STYLES` |
| Содержимое секций | `faq`, `testimonials`, `team`, `gallery`, `gallery_video`, `process`, `trust`, `usp_bar`, `before_after` | `apps/tenants/siteconfig.py::clean_testimonials`, `apps/tenants/siteconfig.py::clean_usp`; потолки — приватные константы `_MAX_*` того же файла (12 пунктов, 24 фото) |
| Блоки страниц | `page_blocks[<host>]` — строки блоков по хостам; `block_templates`, `page_templates` | `apps/tenants/siteconfig.py::normalize_page_blocks`; хосты `apps/tenants/siteconfig.py::PAGE_BLOCK_HOSTS`; запреты `apps/tenants/siteconfig.py::banned_blocks`; до 30 блоков на хост |
| Раскладки листингов | `catalog_layout`, `service_index_layout`, `stay_index_layout`, `events_index_layout`, `detail_related_layout`, `cart_upsell_layout` | `apps/tenants/siteconfig.py::normalize_layout`; необязательные — `apps/tenants/siteconfig.py::OPTIONAL_PAGE_LAYOUTS` |
| Шаблоны страниц | `catalog_page_style`, `promo_page_style`, `page_styles`, `promo_groups`, `promo_grouping`, `promo_layout` | `apps/tenants/siteconfig.py::normalize_page_styles`, `apps/tenants/siteconfig.py::normalize_promo_groups`; реестр `apps/core/compositions.py::COMPOSITIONS` |
| Детальные страницы | `product_detail`, `service_detail`, `stay_detail`, `event_detail` | `apps/tenants/siteconfig.py::normalize_detail_sections`; раскладки `apps/tenants/siteconfig.py::DETAIL_LAYOUTS` |
| Сортировки и флаги | `catalog_sort`, `catalog_show_filters`, `catalog_subcats_first`, `cart_show_upsell`, `quick_add`, `wishlist`, `lots_enabled` | `apps/tenants/siteconfig.py::PAGE_CONFIG_KEYS`, `apps/tenants/siteconfig.py::CATALOG_SORT_KEYS` |
| Дизайн | `site_defaults`, `typography`, `font`, `theme`, `design` | `apps/tenants/siteconfig.py::normalize_site_defaults`, `apps/tenants/siteconfig.py::normalize_typography`; ширины `apps/tenants/siteconfig.py::PAGE_WIDTH_CLASSES` |
| Меню и подвал | `menus`, `nav`, `menu_labels`, `menu_show_prices` | `apps/tenants/siteconfig.py::MENU_NODE_TYPES`, `apps/tenants/siteconfig.py::MENU_LAYOUTS`; до 20 пунктов на уровень, глубина 3 |
| SEO | `seo` (внутри — `pages`), `page_titles` | `apps/tenants/siteconfig.py::normalize_seo`, `apps/tenants/siteconfig.py::normalize_seo_pages`; `apps/tenants/siteconfig.py::SEO_PAGE_TITLE_MAX` 70, `apps/tenants/siteconfig.py::SEO_PAGE_DESCRIPTION_MAX` 200 |
| Переводы | `i18n[<язык>]` — оверлей поверх базового языка | `apps/tenants/siteconfig.py::TRANSLATABLE_KEYS`, `apps/tenants/siteconfig.py::NON_TRANSLATABLE_FIELDS`, `apps/tenants/siteconfig.py::LIST_OVERLAY_KEYS` |
| Служебные | `history` (до 8 снимков), `_draft`, `_draft_ts` (черновик Студии; из выдачи normalize их нет) | `apps/tenants/siteconfig.py::normalize_history`, `apps/tenants/siteconfig.py::push_history` |
| Чужие области в том же поле | `board`, `status_labels`, `status_defs`, `status_edges`, `transitions`, `sales_views`, `directions`, `booking`, `anfrage`, `notify`, `onboarding`, `readiness`, `next_steps`, `pickup_slots`, `payment_on_site`, `demo`, `demo_kit` | свои `normalize_*` в том же файле; владельцы — кабинет, сделки, мастер. Витрина их не рисует, но ЛЮБОЙ писатель конфига целиком обязан их сохранить |

## 3. Писатели

### 3.1. Где писатель один

| Что | Писатель | Кто зовёт |
|---|---|---|
| Одна настройка страницы (вид, сортировка, шаблон, раскладка детали) | `apps/core/page_settings.py::write` (несколько разом — `apps/core/page_settings.py::write_many`): блокировка строки `Tenant`, `validate`, `QuerySet.update`, сброс кэша в `on_commit` | кабинет «Seitenvorlage» (`apps/core/page_templates.py`), экран дизайна (`apps/core/design_page.py`), помощник (`apps/core/assistant_actions.py`) |
| Сохранение Студии | `apps/core/views.py::_studio_store` через `apps/core/views.py::_studio_write` (поддерево хостов своих структур всегда берётся из базы) | вьюхи Студии в `apps/core/views.py` |
| Строки страниц «Seitenaufbau» | `apps/core/aufbau_draft.py::commit` | экран структуры — область page-editor |
| Правовой текст по языку | `apps/core/legal.py::save_legal_doc` (чистит через `apps/core/richtext.py::clean_page_input`; пустой текст удаляет строку) | `apps/core/content_page_views.py::legal_page_edit` |
| Применение дизайна / сборки | `apps/tenants/sitetemplates.py::_write` (база — полная копия текущего конфига) через `apps/tenants/sitetemplates.py::apply_template`, `apps/tenants/sitetemplates.py::apply_look`, `apps/tenants/sitetemplates.py::apply_bundle` | мастер, экран дизайна, демо-сидер |
| Версия кэша витрины | `apps/core/pagecache.py::bump_storefront_cache` | §4.3 |
| Остаток акции (`quantity_claimed`) | `apps/promotions/price_layer.py::claim_units` / `apps/promotions/price_layer.py::return_units` | `apps/orders/services.py`, `apps/orders/editing.py`, `apps/booking/services.py`, `apps/stays/services.py`, конечные автоматы и `apps/core/status_effects.py` — область deals-money |
| Автоматическая правка конфига при деплое | `apps/core/config_migration.py::write_with_snapshot` (снимок «до», откат `apps/core/config_migration.py::undo`) | команды §6 |

### 3.2. Где писателей `site_config` больше одного

По `scripts/codemap.py --field site_config`: около 200 мест записи примерно в 40 файлах. Писатели
делятся на три способа, и у каждого свои последствия для кэша:

| Способ | Примеры | Сброс кэша главной |
|---|---|---|
| `tenant.save(update_fields=[… "site_config" …])` | `apps/core/views.py::sections_view`, `apps/core/views.py::menu_builder_view`, `apps/core/views.py::seo_settings_view`, `apps/core/views.py::site_inline_edit`, `apps/core/banners.py`, `apps/core/content_pages.py`, `apps/core/setup_steps.py`, `apps/tenants/onboarding.py`, `apps/promotions/views.py` | сам, сигналом `apps/tenants/apps.py::_bump_storefront_cache_on_config_save` |
| `Tenant.objects.filter(pk=…).update(site_config=…)` | `apps/core/page_settings.py::write`, `apps/core/assistant_actions.py::_write_page`, `apps/core/config_migration.py::write_with_snapshot` | сигнала нет — писатель обязан сам звать сброс в `on_commit` |
| `tenant.save()` без `update_fields` | искать при ревью | сигнал молчит (условие — `site_config` в `update_fields`) |

Пересечения, на которых уже ошибались: ключи шаблонов и раскладок пишут и Студия, и кабинет — часть
из них закреплена за кабинетом (`apps/core/page_settings.py::CABINET_OWNED`, защита —
`apps/core/page_settings.py::protect_owned`); `section_titles` целиком пишут Студия, FAQ и
демо-сидер; `page_blocks` пишут Студия, «Seitenaufbau», баннеры (`apps/core/banners.py`), свои
страницы (`apps/core/content_pages.py`) и писатель своей структуры
(`apps/core/object_structure.py`); `i18n` пишут Студия через
`apps/tenants/siteconfig.py::split_translation` и окно переводов (область i18n).

## 4. Читатели и точки входа

### 4.1. Порядок разрешения конфига

1. `apps/core/page_settings.py::preview_raw`: без `?preview=1` — сохранённый конфиг. С ним, по
   порядку: `stand=saved` → сохранённый; `tpl=<код>:<значение>` → сохранённый с одной подменой в
   памяти (`apps/core/page_settings.py::preview_config`); `aufbau=<код>` → сохранённый плюс черновик
   структуры; иначе черновик Студии из сессии (`site_preview_draft`). Ветки `tpl` и `aufbau` —
   только члену команды с правом сайта.
2. `apps/tenants/siteconfig.py::normalize` — под `translation.override(None)`: хранимые подписи
   всегда msgid, результат не зависит от языка запроса.
3. `apps/tenants/siteconfig.py::localize` — оверлей `i18n[<язык>]`.
4. Точечные читатели поверх нормализованного: `apps/tenants/siteconfig.py::section_layout`,
   `apps/tenants/siteconfig.py::page_config`, `apps/tenants/siteconfig.py::page_rows`,
   `apps/tenants/siteconfig.py::detail_layout`, `apps/tenants/siteconfig.py::page_template_code`.

### 4.2. Слой логики → рендер

| Задача | Читатель | Шаблон или тег |
|---|---|---|
| Карточка услуги, номера, события | `apps/core/sellable.py::sellable_for` → `apps/core/sellable.py::SellableEntity`; поля — `apps/core/sellable.py::display_fields` | `apps/core/templatetags/sellable_ui.py::sellable_card`, `templates/storefront/_sellable_card.html` |
| Карточка товара | `apps/catalog/prefetch.py::prefetch_cards` (пачкой, без N+1) | `templates/storefront/_product_card.html`, комбо — `templates/storefront/_combo_card.html` |
| Форма карточки | `apps/core/card_forms.py::card_form` (объект → категория → сайт), допустимость у вида — `apps/core/card_forms.py::forms_for_view`, `apps/core/card_forms.py::card_applies` | `apps/tenants/templatetags/siteui.py::card_form` |
| Покупка | поле `purchase_mode` адаптера | `templates/storefront/_buybox.html` |
| Листинг: фильтры, поиск, сортировка | `apps/core/facets.py::provider_for` → класс по `apps/core/facets.py::FacetProvider` (товар, услуга, номер, событие, акция; иначе `apps/core/facets.py::NullFacets`) | `templates/storefront/listing.html`, `templates/storefront/_catalog_filters.html` |
| Шаблон (композиция) страницы | `apps/core/compositions.py::resolve`, допустимость — `apps/core/compositions.py::valid_for`, `apps/core/compositions.py::styles_for` | каталог `templates/storefront/composition` |
| Блок «Liste» и секции главной | `apps/core/list_blocks.py::resolve_for`, `apps/core/list_blocks.py::resolve_section`, вид — `apps/core/list_blocks.py::effective_view` | `apps/tenants/templatetags/siteui.py::list_block`, каталог `templates/storefront/lists` |
| Блоки страницы | `apps/tenants/templatetags/siteui.py::page_blocks`, `apps/tenants/templatetags/siteui.py::render_block`; реестр шаблонов `apps/tenants/templatetags/siteui.py::CBLOCK_TEMPLATES` | `templates/storefront/_page_blocks.html`, каталог `templates/storefront/sections` |
| Сетка | `apps/tenants/templatetags/siteui.py::sf_grid_attrs`, `apps/tenants/templatetags/siteui.py::grid_classes` → `apps/tenants/siteconfig.py::grid_attr_string` | атрибуты на контейнере списка |
| Разделы детальной | реестр `apps/core/detail_sections.py::DETAIL_SECTIONS` (`apps/core/detail_sections.py::sections_for`); поток — `apps/core/detail_parts.py::flow`, неподвижное — `apps/core/detail_parts.py::fixed_parts`; конфиг страницы — `apps/core/detail_parts.py::page_config` | `templates/storefront/_detail_sections.html`, `templates/storefront/detail.html` |
| Меню и подвал | `apps/tenants/menu.py::resolve_menu`, `apps/tenants/menu.py::resolve_footer` (пункты без содержимого и выключенных модулей скрываются) | `templates/storefront/_header_nav.html`, `templates/storefront/_base.html` |
| Цена акции | `apps/promotions/price_layer.py::promo_line_price` («показано = списано»), пачкой — `apps/promotions/price_layer.py::attach_promos`, `apps/promotions/price_layer.py::product_promo_map` | `templates/storefront/_discount_display.html`, `templates/storefront/_price.html` |
| JSON-LD | `apps/core/seo.py::entity_ld`, `apps/core/seo.py::offer_ld`, `apps/core/seo.py::localbusiness_ld`, `apps/core/seo.py::itemlist_ld`, `apps/core/seo.py::breadcrumb_ld`, `apps/core/seo.py::faqpage_ld` | контекстный процессор `apps/core/context_processors.py::seo` |
| Мета title и description | `apps/core/seo_meta.py::resolve`, `apps/core/seo_meta.py::clamp`; у страниц — `apps/tenants/templatetags/siteui.py::page_seo` | `templates/storefront/_base.html` |
| Rich-text | `apps/core/richtext.py::sanitize` (короткие поля), `apps/core/richtext.py::sanitize_page` (страницы), `apps/core/richtext.py::to_plain` (фид, PDF, JSON-LD) | — |

### 4.2a. Детальная страница объекта читает свою структуру (M6, стопки 18–19)

Вьюха детальной страницы любого из двенадцати видов (`apps/core/object_structure.py::KINDS`) берёт
`own_page` через `apps/core/detail_parts.py::object_page` и рисует по `apps/core/detail_parts.py::page_config`
— общая страница типа или копия объекта. Подробно — `docs/codemap-object-structure.md` §4 и §8. Для витрины важно:

- ответ, к которому применён черновик превью, не кэшируется: `apps/core/detail_parts.py::draft_applies` → `no-store`;
- закреплённые 🔒 разделы («Kontakt» у «Über uns», «Versandkosten» у «Versand», PAngV) не скрываются и стоят на
  месте реестра: `apps/core/detail_parts.py::locked_keys`, `apps/core/detail_parts.py::locked_in_place`;
- старый хост `seite:<slug>` читается только по одному правилу — `apps/core/object_structure.py::reads_old_host`;
- поток разделов Kombi — `apps/orders/public_views.py::_combo_flow`; сбой построения — предупреждение в лог и
  прежняя разметка, а не 500 (`apps/orders/public_views.py::_safe_combo_flow`);
- своя текстовая страница — `apps/core/content_page_views.py::storefront_page` (`_text_blocks`, поток — `apps/core/detail_parts.py::flow_ctx`).

### 4.3. Кэш страниц: ключи и сброс

Мимо кэша главной (`apps/core/pagecache.py::cache_storefront_page`): TTL 0, не GET, любой
query-параметр, непустая сессия (владелец, корзина), нет схемы или хоста. После рендера запись
отклоняет `apps/core/pagecache.py::_cacheable`: код не 200, `response.no_store`, неотрендеренный
`TemplateResponse`, любая `Set-Cookie`, изменённая за рендер сессия, flash-сообщения, использованный
CSRF-токен. Хост ключа — домен без порта (`apps/core/pagecache.py::_cache_host`), ключ собирает
`apps/core/pagecache.py::_sf_key`. Страница 404 строже: мимо кэша ещё и при ЛЮБОЙ cookie.

SE-5a.1 (2026-12-09): вход в кэш главной и портала — только без кук, кроме CSRF и языковой
(`apps/core/pagecache.py::_shared_cookies_only`). На промахе процессор
`apps/core/context_processors.py::csrf_slot` (последним в `TEMPLATES`) отдаёт метку
`apps/core/pagecache.py::CSRF_SLOT` вместо токена, `request.csp_nonce` подменён меткой
`apps/core/pagecache.py::NONCE_SLOT`; запись — кортеж из четырёх (метки в записи). На каждой выдаче
`apps/core/pagecache.py::_fill` подставляет свежий `get_token` и nonce, ставит `Cache-Control: private`.
Остаток метки — только точными метками (`apps/core/pagecache.py::SLOT_RE` лишь проверяет формат
меток записи); сбой — ERROR с окном `apps/core/pagecache.py::PAGE_WARN_EVERY`, удаление записи,
рендер без режима. Ловушка: прямой `get_token` во вьюхе по-прежнему уводит ответ мимо кэша.

Сброс — только инкремент версии; старые записи умирают по TTL. Кто зовёт
`apps/core/pagecache.py::bump_storefront_cache`:

| Событие | Место |
|---|---|
| `Tenant.save` с `site_config` в `update_fields` | сигнал `apps/tenants/apps.py::_bump_storefront_cache_on_config_save` |
| запись одной настройки | `apps/core/page_settings.py::write`, `apps/core/page_settings.py::write_many` |
| запись своей структуры объекта | `apps/core/object_structure.py::_bump` |
| правка помощником | `apps/core/assistant_actions.py::_write_page` |
| инлайн-правка на канве | `apps/core/inline_edit.py::dispatch` |
| обрезка фото товара, услуги, номера, события, акции | `apps/catalog/views.py::product_photo_edit`, `apps/booking/views.py::service_photo_edit`, `apps/stays/views.py::stay_photo_edit`, `apps/events/views.py::event_photo_edit`, `apps/promotions/views.py::promotion_photo_edit` |
| «Website veröffentlichen» | `apps/tenants/onboarding.py::_after_publish` |
| дни закрытия | `apps/core/closures.py::_bump` |
| запланированный блог вышел | задача `apps/publishing/tasks.py::send_due_content` |
| перенос конфига при деплое | `apps/core/config_migration.py::bump` |

Обычное сохранение товара, услуги или акции версию НЕ трогает (вызовов сброса там нет) — главная
показывает прежнюю карточку до TTL (120 с). Цена на детальной и в листинге при этом свежая: эти
страницы не кэшируются.

### 4.4. Правовые тексты

`apps/core/legal.py::legal_text`: `LegalDoc` на текущем языке → `LegalDoc` на языке по умолчанию →
плоское поле `Tenant` → генерируемый текст. Виды — `apps/core/legal.py::legal_kinds`. Шаблон —
`templates/storefront/legal.html`.

### Ст.23 — новые имена (`map_drift`, закрытие 23st, 2026-12-13)

- `apps/core/banners.py::LISTING_PLACES` — места баннеров «Katalog» (`katalog:<код>` → url-name листинга и модуль; 23b), `OBJECT_PLACE_TYPES` — виды мест-страниц объектов.
- `apps/core/detail_parts.py::is_cart_summary, cart_summary_texts, cart_summary_shown, clean_cart_summary, put_cart_summary` + `CART_SUMMARY_REF`, `CART_SUMMARY_KEYS`, `CART_SUMMARY_MAX` — свои тексты итога корзины (23k): единственный писатель `put_cart_summary`, чистка в `normalize` и черновике, витрина — `cart_summary_shown`.
- `apps/core/site_schema.py::cart_summary_op, is_cart_summary_edit` — правка текстов итога в черновике (только `update` «Überschrift»/«Hinweis», прочее — отказ, § 312j BGB); `WINDOW_SERVICE_FIELDS` — служебные поля формы окна (`sprache`).
- `apps/core/object_structure.py::GroupCodeUnfit` — код шаблона группы акций строками не записать (23d, перенос `drop_legacy_page_keys`); `NAMES_INLINE_MAX` — до 3 имён строкой, длиннее — `<li>` (23o4, Y-8).
- `apps/core/card_forms.py::STANDARD` — значение «Standard» формы карточки (витрина сводит к "").
- `apps/core/window_banner.py::KIND_PARAM` — `?wo_art=` шага «＋ Ort hinzufügen» (23b).
- `apps/tenants/templatetags/siteui.py::row_own_card` — своя форма карточки строки без дефолта сайта (23w).

## 5. Вход пользователя

**Посетитель.** Маршруты — `config/urls_tenant.py` (список путей — `CLAUDE.md` §4). Основные вьюхи
витрины — в `apps/promotions/public_views.py` (главная, `/sortiment/`, `/aktionen/`, «Über uns»,
право, язык: `apps/promotions/public_views.py::set_language`); услуги — `apps/booking/public_views.py`,
номера — `apps/stays/public_views.py`, события — `apps/events/public_views.py`, корзина и заказ —
`apps/orders/public_views.py`, заявки — `apps/jobs/public_views.py`.

- Гейты до вьюхи: `apps/core/middleware.py::PendingStorefrontMiddleware` (неподтверждённая почта —
  503 «bald online» и noindex), `apps/core/middleware.py::SuspendedTenantMiddleware`,
  `apps/core/middleware.py::ModuleGatingMiddleware`,
  `apps/core/middleware.py::StorefrontLocaleClampMiddleware` (язык — только из включённых),
  профиль «только акции» — `apps/core/storefront_profile.py::redirect_if_aktionen`.
- Фильтры и сортировка листинга приходят GET-параметрами; допустимые ключи даёт провайдер фасетов и
  `apps/tenants/siteconfig.py::listing_sort_keys` — неизвестное значение отбрасывается, а не
  подставляется в запрос.
- Публичные формы: honeypot и лимит по IP — `apps/core/ratelimit.py::hit`.
- Битый адрес — `apps/core/not_found_views.py::storefront_404` (обработчик один на ROOT_URLCONF,
  сам проверяет тенанта, схему, портал, метод).

**Владелец.** Права по имени маршрута — реестр `apps/core/view_perms.py::rule_for`
(`website.view` / `website.edit`), декоратор `apps/core/view_perms.py::perm_required`, членство —
`apps/core/middleware.py::CabinetOwnerAccessMiddleware`. Проверка значений:
`apps/core/page_settings.py::validate` (значение из реестра вариантов `apps/core/page_settings.py::schema`
и гейт композиции `apps/core/page_settings.py::composition_gate`; отказ —
`apps/core/page_settings.py::PageSettingError`), тексты блоков —
`apps/tenants/siteconfig.py::cap_block_texts` и `apps/tenants/siteconfig.py::CBLOCK_TEXT_CAPS`,
ссылки меню — приватный `_menu_href` в `apps/tenants/siteconfig.py`, HTML —
`apps/core/richtext.py::clean_input` и `apps/core/richtext.py::clean_page_input`. Превью чужому не
отдаётся: `apps/core/page_settings.py::_may_preview`.

## 6. Фоновые задачи, команды, шаги деплоя

| Что | Где | Связь с областью |
|---|---|---|
| Beat раз в 300 с: посты и запланированный блог | `apps/publishing/tasks.py::send_due_content` | сбрасывает кэш схемы, если вышла запись блога |
| `detach_quick_links` (шаг 6c, до старта нового web) | `apps/core/management/commands/detach_quick_links.py` | переносит плитки баннера в блок — пишет `page_blocks` |
| `import_banners` | `apps/core/management/commands/import_banners.py` | слайды `heroes` → библиотека баннеров |
| `materialize_page_axes` (есть `--residue`, `--undo`) | `apps/core/management/commands/materialize_page_axes.py` | коды шаблонов страниц → оси блоков |
| `form_i18n_realign` | `apps/core/management/commands/form_i18n_realign.py` | выравнивает оверлеи переводов форм |
| `drop_stray_site_search` | `apps/core/management/commands/drop_stray_site_search.py` | убирает блок поиска с хостов, где он запрещён |
| `migrate_object_structures` | `apps/core/management/commands/migrate_object_structures.py` | область object-structure; сбрасывает кэш по схеме |
| `seed_demo_tenants` (после деплоя, вручную) | `apps/tenants/management/commands/seed_demo_tenants.py` | пишет `site_config` демо-бизнесов целиком |
| `usp_overlay_check` | `apps/tenants/management/commands/usp_overlay_check.py` | сверка оверлеев `usp_bar` |

Все шаги — в `scripts/deploy.sh`, сбой шага не валит деплой, а печатает предупреждение с командой
повтора. Автоправки конфига идут через `apps/core/config_migration.py::write_with_snapshot`.
Своих Celery-задач у модулей области нет.

### Стопка 20 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/tenants/management/commands/seed_demo_tenants.py::SeedIncomplete` — описано в карте `docs/codemap-object-structure.md` (раздел «Стопка 20»).
- `apps/core/middleware.py::CSPNonce` и `apps/core/middleware.py::CSP_NONCE_IN_HEADER` (FB-33 E1) — описано в карте `docs/codemap-cabinet.md` (раздел «Стопка 20»).
- `apps/core/pagecache.py::NOT_FOUND_LOCK_TTL` — срок (10 с) замка прогрева записи 404 в кэше витрины; держатель упал — замок истечёт сам (FB-33 K 9.10).
- `apps/core/object_structure.py::applies_draft` — описано в карте `docs/codemap-object-structure.md` (раздел «Стопка 20»).
- `apps/tenants/siteconfig.py::list_matches` — описано в карте `docs/codemap-i18n.md` (раздел «Стопка 20»).

### Стопка 21 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/tenants/siteconfig.py::RUECKRUF_BLOCK` (21c2): блок «Rückruf» (`rueckruf`; модуль `jobs`, `site_schema.MODULE_BLOCKS`) и его страница по умолчанию — `RUECKRUF_HOST` (`anfrage`); `RUECKRUF_DEFAULT_ID` — постоянный id строки по умолчанию (якорь `#rueckruf` и id полей прежние); `rueckruf_default_row()` — эта строка в хранимой форме, `rueckruf_visible_row(config)` — первая видимая строка (единственное место, куда ведут плитка «Rückruf anfordern» и запасной переход приёмника); `HOME_BANNED_BLOCKS` — C-блоки с полями ввода, которых нет на главной (токен CSRF выключил бы её кэш).
- `apps/tenants/siteconfig.py::PROMO_STRIP_KEYS` (21d2): ключи полос «Empfohlen»/«Endet bald»/«Demnächst» — встроенные строки хоста `promos` (блоками там не ставятся); `PROMO_STRIP_DEFAULT_ORDER` — порядок по умолчанию, `promo_strip_row(key, enabled)` — такая строка в хранимой форме. Данные полос — `apps/promotions/promo_parts.py` (карта `docs/codemap-object-structure.md`).
- `apps/tenants/siteconfig.py::GALLERY_PHOTO_COUNTS` (21e, M0-9): «Fotos zeigen» галереи — допустимые числа фото; `gallery_view_settings(d)` — «Fotos zeigen» и «Abstand» ссылочного блока и секции главной (ключи только при выборе владельца); `LAYOUT_GAPS`/`LAYOUT_GAP_LABELS` — «Abstand» в окне блока (ось `layout.gap`) и подписи; `CARD_COLUMN_HOSTS` (21b) — страницы, где блок «Visitenkarte» не нужен (карточка есть колонкой шаблона). Селекты — `site_schema.GALLERY_VIEW_FIELDS`/`gallery_view_options`; в шаблонах — `siteui.photos_limit`/`gap_class`/`mosaik_big`.
- `apps/tenants/siteconfig.py::EVENT_DATES_VIEW_KEY` (21a, P2-4): ключ `dates_view` в `config["event_detail"]`; `EVENT_DATES_VIEWS` (`kacheln`, `kalender`; пусто — «Zeilen») и `EVENT_DATES_VIEW_LABELS` — виды раздела «Weitere Termine» детали события.
- `apps/tenants/templatetags/siteui.py::photos_limit` (21e): фильтр «Fotos zeigen» — первые n фото; `gap_class` — класс «Abstand» вида из `siteconfig.LAYOUT_GAPS` (нет ключа — литерал вида); `mosaik_big` — крупная плитка 2×2 «Mosaik» только если на планшетном шаге ≥ 2 колонок.
- `apps/jobs/public_views.py::RueckrufForm` (21c1/21c2): ввод «Rückruf» (без e-mail: подделанный POST привязал бы лид к чужому клиенту CRM); потолки — `RUECKRUF_LIMITS` (`RUECKRUF_NAME_MAX`, `RUECKRUF_PHONE_MAX`, `RUECKRUF_TIME_MAX`), `RUECKRUF_NEXT_MAX` (длина возвратного пути); итог едет на страницу с блоком в подписанной куке `RUECKRUF_COOKIE` (`RUECKRUF_SALT`, `RUECKRUF_COOKIE_AGE`), без сессии анонима; повтор того же имени и телефона в `RUECKRUF_REPEAT_WINDOW` — один лид (второй запрос ждёт первого до `RUECKRUF_PENDING_WAIT`); `rueckruf_state(request, block_id)` — модель блока для шаблона.
- `apps/events/listing.py::event_dates`, `dates_view`, `calendar_months`, `DATES_FUTURE_LIMIT`, `DATES_PAST_LIMIT`, `SEATS_LOW`, `BERLIN`; `apps/events/public_views.py::EVENT_OVER_TAG` — описано в карте `docs/codemap-deals-money.md` (раздел «Стопка 21»).
- `apps/core/aufbau_draft.py::FORM_ASK` и `form_spec_key` — описано в карте `docs/codemap-page-editor.md` (раздел «Стопка 21»); `apps/core/form_spec.py::ASK_KEY`, `split_type_changes`; `apps/core/block_window.py::felder_posted`, `felder_ask_anchor`, `felder_type_anchor` — описано в карте `docs/codemap-page-editor.md` (раздел «Стопка 21»).
- `apps/core/site_schema.py::DEVICE_LABELS`, `devices_allowed`, `devices_part`, `hidden_label` — «Zeigen auf» (`hidden_on`, 23h), описано в карте `docs/codemap-page-editor.md` (§3); витрина читает `hidden_on` в `templates/storefront/_section_block.html`.
- `apps/core/object_structure.py::SECTION_VIEW_KEY`, `SECTION_VIEW_KINDS`; `apps/core/detail_parts.py::VIEW_ROWS`, `VIEW_SITE`, `follows_site`, `section_views`, `clean_view`, `view_field`, `view_row`, `put_row_view`, `row_choice`, `shared_view`, `in_place_op`; `apps/core/detail_sections.py::view_field_of`; `apps/core/site_schema.py::section_view_fields`, `section_view_options`, `MODULE_BLOCKS`, `GALLERY_VIEW_FIELDS`, `gallery_view_options` — описано в карте `docs/codemap-object-structure.md` (раздел «Стопка 21»).
- `apps/promotions/promo_parts.py::strip_data`, `strip_plan`, `strip_sides`, `upcoming_columns`, `STRIP_KEYS`, `STRIP_KIND` и потолки полос — описано в карте `docs/codemap-object-structure.md` (раздел «Стопка 21»).

### Стопка 29 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/tenants/siteconfig.py::keep_photo_url(sent, stored)` (29g) — одно правило адреса фото при записи: неизменённый
  сохранённый адрес — как есть, иначе `photo_url_ok` (путь своего хоста или https хоста хранилища в префиксе своего
  бакета, 29-BR), отказ — сохранённое; `check_photo_url` C-блока и Save `hero_image` (`home_builder_view`) — через него;
  `photo_url_note` — текст отказа «Ungültige URL.»; `PHOTO_URL_BLOCKS` — виды C-блока с адресом фото; `PHOTO_URL_MAX` — потолок 500 (29c).
  Прочие писатели (`site_preview_draft`, `site_sections` `hero_{key}`, `use_block_template`, восстановление версии,
  помощник) — ещё мимо него: roadmap `29-G-review`, `29-B-review-medium`, стопка 30.
- `apps/tenants/templatetags/siteui.py::css_url` (29g) — процент-кодирует выход из `url('…')` (`'"()\<>`, пробел,
  управляющие); каждый `url('{{ … }}')` шаблона — через него (замок-сканер `test_fb33_s29g_hero_url.py`);
  `section_inks` (29-DR) — своя пара `--sf-muted`/`--sf-ok` у секции со своим фоном на сайте с тёмными карточками.
- `apps/core/colors.py::muted_ink_on`, `ok_ink_on` и `MUTED_ON_DARK`/`MUTED_ON_LIGHT`/`OK_ON_DARK`/`OK_ON_LIGHT` (29f, 29-DR) —
  приглушённый и зелёный текст на тёмном фоне карточек (`--sf-bg`), ≥ 4,5:1; контекст `storefront_card_muted`/`storefront_card_ok`.
- `apps/core/pagecache.py::SF_BUMP_ATTEMPTS` (29c) — одна повторная попытка `add`+`incr` версии кэша витрины (версия от
  времени); `apps/tenants/tasks.py::bump_storefront_cache_task` — повтор сброса после сбоя сигнала
  (`STOREFRONT_BUMP_RETRIES`, пауза `apps/tenants/apps.py::STOREFRONT_BUMP_RETRY_DELAY`, сбой — `StorefrontBumpFailed`).
- `apps/catalog/images.py::photo_error` (29b) — один писатель ответа патчей фото (товар, услуга, номер, событие, акция,
  C-блок): JSON `{error}` 400, `ValueError` — общий текст без внутренностей; `postPhoto` Студии показывает `error`.
- `apps/tenants/tasks.py::cleanup_cblock_orphans_task` (29d) — beat раз в неделю над командой `cleanup_cblock_orphans`
  (сироты `media/cblock/`, `CBLOCK_FOLDER` в `apps/catalog/images.py`; порог `CBLOCK_ORPHAN_MIN_AGE`; ops — dry-run до
  первого деплоя, `project-memory.md` §2).

### Стопка 30 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/tenants/siteconfig.py::guard_photo_urls` (30d) — сверка адресов фото при записи конфига целиком (`hero_image`,
  `archetypes[*].hero_image`, `heroes[*].image`, фото C-блоков `sections`/`page_blocks` по id, «Banner» в `PHOTO_URL_BLOCKS`
  с 30-ABR): черновик Студии, шаблоны блока и страницы, откат версии; каждый адрес — через `keep_photo_url`. Отзывы,
  команда, меню и `before_after` — с 31c1.
- `scripts/preflight.py::NONCE_GUARDS`, `NONCE_SOURCES`, `NOT_NONCE_GUARDS` (30b) — реестр рендер-сторожей nonce/CSP витрины:
  правка источника из `NONCE_SOURCES` берёт сторожей в `preflight --slice`; тест с nonce вне реестра и вне `NOT_NONCE_GUARDS` —
  красный замок (`apps/core/tests/test_preflight_plan.py`).

### Стопка 31 (FB-33): новые имена

- `apps/tenants/siteconfig.py::drop_photoless_rows` (31-ABR) — слайд или кейс «Vorher/Nachher», опустевший после отказа по фото,
  уходит вместе со своим местом в переводах; `reset_storage_origin` (31c2) — сброс кэша адреса хранилища (тесты, смена настроек).
- `apps/core/tests/test_fb33_s31d_config_writers.py::ALLOWED` (31d) — белый список писателей `site_config` с причинами.

### Стопка 32 (FB-33): новые имена

- `apps/tenants/siteconfig.py::HREF_SCHEMES`, `cover_href` (32g, 32g2) — ссылка кнопки обложки: рабочая приводится, опасная схема — пусто.
- `apps/tenants/onboarding.py::change_state` (32b3) — состояние мастера от свежей строки; `form_step` (32-CR) — шаг из формы.
- `apps/imports/cscart.py::DesignParts`, `DesignDone`, `DESIGN_COLUMNS`, `HOME_SECTIONS` (32b4) — перенос дизайна: сеть до блокировки, одна запись после.

### Стопка 33 (FB-33): новые имена

- `apps/catalog/images.py::delete_stored_image` (33f) — единственное удаление файла фото, спрашивает `media_registry.is_path_used`; `delete_after_commit` (33e1) — то же после записи
  строки; `append_photos`, `fresh_photos` (33e3) — список фото от строки под блокировкой без ключа; `gallery_primary` (33e2) — выбор главного фото.

## 7. Замки, эталоны, стенды

| Что стережёт | Тесты |
|---|---|
| Контракт сущности и карточки | `apps/core/tests/test_sellable.py`, `apps/core/tests/test_sellable_card.py`, `apps/tenants/tests/test_services_section.py`, `apps/catalog/tests/test_buybox_parity.py` |
| Листинги и композиции | `apps/catalog/tests/test_listing_parity.py`, `apps/catalog/tests/test_composition_parity.py`, `apps/core/tests/test_lay2_compositions.py`, `apps/core/tests/test_stu18d_compositions.py`, `apps/core/tests/test_facets.py`, `apps/core/tests/test_axis_coverage.py` |
| Формы карточки | `apps/core/tests/test_lay4_card_forms.py`, `apps/core/tests/test_fb33_m3_4_karte.py` |
| Блок «Liste» | `apps/core/tests/test_list_blocks.py`, `apps/core/tests/test_list_block_sources.py`, `apps/core/tests/test_list_block_scope.py` |
| normalize и состав ключей | `apps/tenants/tests/test_siteconfig.py`, `apps/tenants/tests/test_normalize_golden.py` (эталоны — `apps/tenants/tests/golden`, наборы конфигов — `apps/tenants/tests/golden_configs.py`) |
| Настройки страниц | `apps/core/tests/test_page_settings.py` |
| Кэш | `apps/core/tests/test_pagecache.py`, `apps/core/tests/test_fb33_m5a2_cache_search.py`, `apps/core/tests/test_fb33_m5a_not_found.py` |
| SEO | `apps/core/tests/test_entity_jsonld.py`, `apps/core/tests/test_seo_meta.py`, `apps/core/tests/test_fb27_seiten_seo.py` |
| Rich-text и право | `apps/core/tests/test_richtext.py`, `apps/core/tests/test_legal.py` |
| Меню | `apps/tenants/tests/test_menu.py`, `apps/tenants/tests/test_m21_10_menu_targets.py` |
| Цена акции | `apps/promotions/tests/test_price_layer_storefront.py` |
| Детальные страницы (эталоны) | `apps/core/tests/test_fb31p5_detail_golden.py` (`apps/core/tests/golden_fb31p5`) |
| Каталог и главная (эталоны) | `apps/catalog/tests/test_fb3016_catalog_golden.py` (`apps/catalog/tests/golden_fb3016`), `apps/tenants/tests/test_fb32_home_categories_golden.py` (`apps/tenants/tests/golden_fb32`) |
| Шаблоны | `apps/core/tests/test_template_comments.py`, `apps/core/tests/test_frame_escape_links.py`, `apps/tenants/tests/test_template_sweep.py` |

- Гейт перед пушем — `scripts/preflight.py`: при правке шаблона сам добирает ВСЕ тесты с эталонами
  (`scripts/preflight.py::golden_tests`), проверяет свежесть `static/css/app.css`
  (`scripts/preflight.py::_css`); правка `apps/core` тянет тесты `apps/tenants`.
- Эталоны переснимать только осознанно: изменение разметки карточки, листинга или блока задевает
  наборы `golden_fb31p5`, `golden_fb3016`, `golden_fb32` и наборы редактора в `apps/core/tests`.
- Стенды (Python-Playwright, 1440 и 390, de и ru, с JS и без): каркас `scripts/standlib.py`
  (`scripts/standlib.py::open_page` с `js=False`, матрица `scripts/standlib.py::matrix`); по витрине —
  `scripts/fb33_m2i34_cart_stand.py`,
  `scripts/fb33_m5e1b_hometext_stand.py`, `scripts/fb33_m5e2b_seitenkopf_stand.py`,
  `scripts/fb33_m39c_targets_stand.py`; золотые пути — `scripts/golden_paths.py`.
- Без JS: панель фильтров раскрыта правилом в `<noscript>` (`templates/storefront/_catalog_filters.html`),
  у формы листинга есть кнопка «Apply» в `<noscript>` (`templates/storefront/listing.html`), контактный
  buy-box — `templates/storefront/_buybox_contact.html`; переключатель вида сетки без JS — ссылками,
  со скриптом — `templates/storefront/_grid_view_script.html`. Серверный тест высоту и видимость без JS
  не видит — только стенд.

## 8. Ловушки

1. **Новый ключ `site_config` без ветки в normalize** — первое же сохранение Студии его сотрёт
   (`apps/tenants/siteconfig.py::_normalize_impl` выбрасывает неизвестное). Ключ → normalize → замок
   → эталон `apps/tenants/tests/test_normalize_golden.py`.
2. **Писатель конфига целиком из снимка запроса** затирает чужие ключи, записанные между чтением и
   записью. Точечная запись — под `select_for_update`, как `apps/core/page_settings.py::write`.
3. **`.update(site_config=…)` кэш не сбрасывает**: сигнал
   `apps/tenants/apps.py::_bump_storefront_cache_on_config_save` видит только `save` с `update_fields`.
   Сброс — вручную в `on_commit`. То же для записи в поле ОБЪЕКТА (своя структура, части страницы).
4. **`tenant.save()` на тенанте без схемы создаёт схему** (минуты миграций) — поэтому точечные
   писатели идут через `QuerySet.update` (`docs/pitfalls.md` §2).
5. **В тестах TTL 0 — кэш выключен**, дефект кэша pytest не увидит. Сверка «до = после» рендером —
   только с непустой сессией и хостом сайта: ключ не зависит от содержимого конфига.
6. **Ключ кэша — только через `apps/core/pagecache.py::_sf_key`**: сырой `get_host()` даёт анониму
   по записи Redis на каждый выдуманный порт; путь с произвольным сегментом — ставить `no_store`.
7. **Запись в сессию анонима на GET** (плашка, счётчик, тост) выводит ответ из кэша и ставит cookie
   каждому боту. Форма с `{% csrf_token %}` на главной — тоже мимо кэша (`_cacheable`).
8. **Кэшируется только главная.** Ставя декоратор на другую вьюху, проверить всё личное в теле:
   корзина, «Merkzettel», имя клиента, стол `?tisch`, абсолютный адрес в JSON-LD (хост в ключе).
9. **Сохранение товара или акции главную не сбрасывает** — до 120 с прежняя карточка. Обещая
   «мгновенно», добавить сброс в писатель, а не уменьшать TTL.
10. **Правка адаптера `SellableEntity`** ломает секции главной в `apps/tenants`: они рисуют карточки
    через стабы контракта; связи у несохранённого объекта молча пусты (`_state.adding`, не `pk`).
11. **Цена акции вне `apps/promotions/price_layer.py`** (в шаблоне, вьюхе) расходится со списанием в
    заказе; mystery-акция не должна раскрываться показом цены
    (`apps/promotions/price_layer.py::mystery_promo_for_product`).
12. **Поток, вкладки и якоря детали читают `apps/core/detail_parts.py::flow_section_keys`**, а не
    `section_keys`: иначе раздел «на месте» попадёт в поток дважды.
13. **Тег без `site` в контексте** (`grid_classes`) молча берёт умолчание; литерал `cols=` не должен
    побеждать раскладку владельца — правило живёт только в `apps/tenants/templatetags/siteui.py::sf_grid_attrs`.
14. **Снятый чекбокс не приходит**: булев ключ формы требует сентинела `*_present`, иначе первое
    сохранение обнуляет выбор. Объединённая форма — сентинел на каждую секцию.
15. **Вид списка сильнее формы карточки** (`apps/core/card_forms.py::normalize_for_view`): новый вид
    у источника с карточками — сразу в `apps/core/card_forms.py::VIEW_SHAPES`, иначе форма молча
    сбросится.
16. **Tailwind-класс, собранный в Python** (сетки, `PAGE_WIDTH_CLASSES`, цвета плашек), без safelist
    в `tailwind.config.js` вырезается — выбор владельца падает в одну колонку. Новый класс →
    пересборка и коммит `static/css/app.css`.
17. **Многострочный `{# #}`** утекает текстом на страницу; партиал в паритетной разметке — без
    конечного перевода строки (сдвиг пробелов ломает эталоны).
18. **`{{ block.super }}` гасит `VariableDoesNotExist`** в пустой `<main>` с кодом 200 — значения для
    фильтров резолвить во вьюхе.
19. **Тип страницы по пути не читать**: `/sortiment/<uuid>/` — товар, `/sortiment/<slug>/` —
    категория. Только разобранный `resolver_match`; пустой тип — «неизвестная страница», не главная.
20. **Страница 404** рисуется без cookie и тяжёлых выборок; запасной рубеж — ответ без шаблона
    (`apps/core/not_found_views.py::_plain`). Поля бизнеса (имя, телефон) версию кэша не меняют —
    до минуты 404 покажет прежние.
21. **Переведённый `<title>` или мета** — до кода вопрос 38 `docs/review-checklist.md` (`Vary`,
    canonical, JSON-LD бизнеса); Google-рейтинг в JSON-LD не класть; от индекса закрывать `<meta>` и
    `X-Robots-Tag`, не robots `Disallow`.

Журнал находок — `docs/skill-feedback.md` (по кэшу: записи 2026-11-27 и 2026-11-30 — запись в поле
объекта и «Speichern» только частей не сбрасывали кэш).

## 9. Соседние области

Соседние карты называются по схеме docs/codemap-<область>.md; существует пока не каждая.

| Область | Граница |
|---|---|
| object-structure (карта есть: `docs/codemap-object-structure.md`) | поле `structure` объекта, `apps/core/object_structure.py`; витрина получает уже подменённый конфиг через `apps/core/detail_parts.py::page_config` |
| page-editor | «Seitenaufbau», окно блока, черновики (`apps/core/aufbau_draft.py`, `apps/core/site_schema.py`), Студия; здесь — только то, что они пишут в `site_config`, и как это читается |
| i18n | каталоги `locale/`, язык кабинета, окно переводов; здесь — ключ `i18n` и `apps/tenants/siteconfig.py::localize` |
| deals-money | корзина, оформление, FSM, списание остатка акции; здесь — показ цены и buy-box до отправки формы |
| inventory | остатки (`apps/inventory/services.py`); карточка только читает наличие |
| portal | `apps/aggregator/`, кэш `apps/core/pagecache.py::cache_public_page` (только TTL); читает `site_config` при синхронизации листинга |
| cabinet | навигация, права, экраны `/dashboard/`; здесь — только писатели конфига сайта |

## 10. Чего в карте нет / что не проверено

- Полный список ключей `site_config` не выписан (таблица §2.2 — группы, ~90 ключей); потолки
  названы для части ключей, остальные — в приватных константах `_MAX_*` файла siteconfig.
- Писатели `site_config` перечислены по файлам и способам, не все ~200 мест; у каждого конкретного
  писателя наличие `update_fields` и сброса кэша НЕ сверялось — третья строка таблицы §3.2 («save
  без update_fields») названа как класс риска, конкретных мест не найдено и не искалось.
- Утверждение «сохранение товара, услуги, акции кэш не сбрасывает» — по grep вызовов
  `bump_storefront_cache` (найдены только обрезка фото и инлайн-правка); сигналы моделей каталога
  отдельно не читались.
- Вьюхи витрины по приложениям названы файлами; права и валидация каждой публичной формы (корзина,
  бронь, заявка, отзыв) не разбирались — это deals-money и свои приложения.
- Поведение без JS описано по разметке `<noscript>` и скилла; стенды не запускались, слайдер,
  галерея, вкладки детали и модальные окна без JS не проверены.
- `apps/tenants/sitetemplates.py` (состав `LOOK_FAMILIES`, `BUNDLES`) и `apps/tenants/menu.py`
  (гейты целей, `target_sets`) — только точки входа, без разбора правил.
- `apps/core/compositions.py`: гейты `requires` и причины исключений не расписаны.
- Вложенные каталоги `templates/storefront/` (cards, category, menu, promo_group, promo_page) —
  не разобраны; какой шаблон рисует какой вид списка, не сведено.
- Заголовки ответа (`Vary`, `X-Robots-Tag`, `Cache-Control`), sitemap и robots — не проверялись.
- Тесты не запускались (кроме замка карты); число запросов на страницу не замерялось.
