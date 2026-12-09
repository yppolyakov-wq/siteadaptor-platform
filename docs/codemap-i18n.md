# Карта области «переводы» (i18n: интерфейс, контент, списки)

Снято с кода 2026-12-02. Для исполнителя следующей задачи в области: где лежит, кто пишет, кто
читает, что сломается. Что звать и свежие грабли — `.claude/skills/sa-i18n/SKILL.md` (грузить ДО
кода); все грабли темы — `docs/pitfalls.md` §4; единые точки — `docs/project-memory.md` §3; вопросы
ревью окна с переводами — `docs/review-checklist.md` (раздел «И», вопросы 36–37).

Ссылки: `файл::имя` — символ верхнего уровня файла; номеров строк нет намеренно. Справка по файлу —
`uv run python scripts/codemap.py <файл>`, по полю — `--field faq_i18n`, по ключу — `--key i18n`.

## 1. За минуту

Пять языков интерфейса (de/en/tr/ru/uk), одиннадцать языков в реестре витрины. Базовый язык всего —
немецкий (`config/settings/base.py::LANGUAGE_CODE`): он же msgid каталогов и «плоское» значение
контента. Переводов три вида, и они не пересекаются:

| Вид | Что переводит | Где лежит | Кто пишет |
|---|---|---|---|
| **А. Интерфейс (gettext)** | кнопки, подписи, письма, PDF | `locale/de/LC_MESSAGES/django.po` и четыре соседних каталога (en, tr, ru, uk) | разработчик, текстом в конец файла, в том же коммите, что и строка |
| **Б. Контент оверлеем** | названия, описания, тексты сайта | поле модели `<поле>_i18n` = `{язык: текст}` рядом с плоским немецким полем; `Tenant.site_config["i18n"][язык]` — зеркало формы конфига | владелец бизнеса в кабинете; демо — словарями |
| **В. Списки по ключу или позиции** | FAQ, шаги, отзывы, USP, варианты и подписи полей форм | списочные оверлеи (`faq_i18n`, `i18n.<язык>.faq`) — по позиции НОРМАЛИЗОВАННОЙ базы; формы — словари по ключу (`labels_i18n`, `event_types_i18n`) | по одному писателю на вид данных (§3) |

```
ЯЗЫК ЗАПРОСА  LocaleMiddleware (кука django_language, Accept-Language)
   ├─ путь кабинета → CabinetLocaleMiddleware: сессия cabinet_lang → браузер → de
   └─ витрина       → StorefrontLocaleClampMiddleware: ?hl= → кука → кламп к Tenant.active_locales
ПОКАЗ   А: {% trans %} / gettext → .mo (собирает образ)
        Б: I18nMixin.get_overlay / resolve_overlay (скаляр) · siteconfig.localize (site_config)
        В: overlay_seq (плоский список) · overlay_json (вложенный JSON) · form_spec.view (по ключу)
ВВОД    форма кабинета: поля <поле>_<язык> → apply_i18n_overlay / миксины → <поле>_i18n
        Студия: Save на языке перевода → split_translation → site_config["i18n"][язык]
        окно «Seitenaufbau»: POST → block_i18n.take → черновик сессии (btr) → «Speichern» → block_i18n.apply
        кнопка «Übersetzen» (ИИ): только заполняет поля формы на клиенте, сама ничего не сохраняет
```

Три правила: (1) немецкая база авторитетна, базовый язык в оверлей не пишется никогда; (2) переводится
ПОКАЗ, не запись — снимки заказов, value у `<option>`, ключи фасетов остаются немецкими; (3) у каждого
вида данных один писатель переводов.

## 2. Хранение

### 2.1. Язык и его выбор

| Что | Где | Формат, потолки |
|---|---|---|
| реестр языков витрины | `config/settings/base.py::LANGUAGES` | 11 кодов; добавить язык = строка здесь (+ каталог для интерфейса) |
| языки кабинета | `config/settings/base.py::CABINET_LANGUAGES` | de, en, tr, ru, uk — только те, у кого есть каталог |
| путь каталогов | `config/settings/base.py::LOCALE_PATHS` | один каталог `locale/` на проект |
| языки бизнеса | `apps/tenants/models.py::Tenant` — поля `enabled_locales` (JSON-список) и `default_locale`; свойство `active_locales` = включённые ∩ реестр, пусто → `[default_locale]` | public-схема |
| выбор языка кабинета | сессия, ключ `apps/core/i18n_cabinet.py::SESSION_KEY` (`cabinet_lang`) | один код |
| выбор языка витрины | кука `django_language` (стандартная Django), год жизни | один код из `active_locales` |
| язык писем | `apps/notifications/services.py::email_locale` — `default_locale` бизнеса | не язык кабинета отправителя |

### 2.2. Каталоги интерфейса

| Что | Где | Формат |
|---|---|---|
| каталоги | `locale/de/LC_MESSAGES/django.po`, `locale/en/LC_MESSAGES/django.po`, `locale/tr/LC_MESSAGES/django.po`, `locale/ru/LC_MESSAGES/django.po`, `locale/uk/LC_MESSAGES/django.po` | ≈41 тыс. строк каждый; набор msgid во всех пяти обязан совпадать; у ru/uk четыре формы множественного числа |
| скомпилированные `.mo` | рядом с `.po`, в git НЕТ | собирает `Dockerfile` (msgfmt по всем каталогам) и CI; локально — polib |
| долг «строка без пути перевода» | `locale/i18n-untranslated-baseline.json` | пополнять только по решению владельца |

### 2.3. Контент

| Что | Где | Формат |
|---|---|---|
| полный словарь | `Category.name`, `Product.name`/`description`, `Promotion.title`/`description` (JSON `{язык: текст}`, база внутри словаря) | читает метод `get_i18n` класса `apps/core/models.py::I18nMixin`; формы — `apps/core/i18n_input.py::DynamicI18nFormMixin` |
| скалярный оверлей | ≈70 полей `<поле>_i18n` в `apps/catalog/models.py`, `apps/booking/models.py`, `apps/stays/models.py`, `apps/events/models.py`, `apps/jobs/models.py`, `apps/orders/models.py`, `apps/loyalty/models.py`, `apps/promotions/models.py`, `apps/collections/models.py`, `apps/reviews/models.py`, `apps/core/models.py`, `apps/tenants/models.py` | `{язык: текст}`, без базового языка; длинные (`RICH_OVERLAY_FIELDS`) — очищенный HTML |
| списочный оверлей | `Service.attributes_i18n`, `faq_i18n` (услуга, товар, юнит), `program_i18n`, `questions_i18n` | `{язык: [..]}`, позиция = индекс нормализованной базы; лишнее игнорируется |
| вложенный JSON | `details_i18n`, `itinerary_i18n` событий и туров | `{язык: <зеркало структуры>}`; служебные ключи — `apps/core/i18n_json.py::SKIP_KEYS` |
| оверлей сайта | `Tenant.site_config["i18n"][язык]` | зеркало ключей из `apps/tenants/siteconfig.py::TRANSLATABLE_KEYS`; блоки — `sections` и `page_blocks.<хост>` позиционно; `seo.pages.<хост>` и старый `anfrage` лежат тут же, но `localize` их не накладывает |
| поля форм | `site_config["form_fields"][форма]`: `labels_i18n` `{поле: {язык: текст}}`, у своего вопроса `label_i18n`/`options_i18n`, у заявки `event_types_i18n` `{немецкий вариант: {язык: текст}}` | имена ключей — `apps/core/form_spec.py::LABELS_I18N`, `apps/core/form_spec.py::EVENTS_I18N`; подпись — до `apps/core/form_spec.py::LABEL_MAX` |
| черновик переводов окна | сессия: `btr` `{ref: {язык: {ключ: текст}}}` и `btr_base` (отпечаток) — `apps/core/block_i18n.py::DRAFT_KEYS` | "" = снять перевод; потолки USP — `apps/core/block_i18n.py::USP_CAPS` |
| демо-словари | `apps/tenants/demo_i18n_en.json`, `apps/tenants/demo_i18n_ru.json`, `apps/tenants/demo_i18n_uk.json`, `apps/tenants/demo_i18n_tr.json` | `{немецкая строка: перевод}`; порядок ключей не сортирован, identity-записей нет |
| задачи ИИ-перевода | кэш Redis (не база) | `apps/core/i18n_translate.py::MAX_ITEMS` 60, `ITEM_MAX` 2000, `TOTAL_MAX` 6000; задача живёт `JOB_TTL` 300 с, итог по отпечатку — `CACHE_TTL` сутки |

## 3. Единственные писатели

| Данные | Писатель | Кто зовёт |
|---|---|---|
| `Tenant.enabled_locales`, `default_locale` | `apps/core/views.py::save_languages` | экран «Sprachen» (`apps/core/views.py::languages_view`) и слайд мастера; демо — `apps/tenants/demo_kits.py::apply_kit` |
| язык кабинета в сессии | `apps/core/i18n_cabinet.py::set_cabinet_locale` | `apps/core/views.py::set_cabinet_lang_view`; вход через Telegram (`apps/core/tg_login.py`, `apps/platform_bot/miniapp.py` — читают список кодов) |
| кука языка витрины | `apps/promotions/public_views.py::set_language` и `apps/core/middleware.py::StorefrontLocaleClampMiddleware` (`?hl=` с портала) | посетитель |
| скалярный оверлей модели | `apps/core/i18n_input.py::apply_i18n_overlay` (вьюха), `apps/core/i18n_input.py::OverlayI18nFormMixin` (ModelForm), `apps/core/i18n_input.py::save_row_translations` (форма «под строкой») | 25 модулей вьюх и форм (`catalog`, `booking`, `stays`, `events`, `promotions`, `collections`, `core`) — список даёт `scripts/codemap.py` |
| списочный оверлей модели | `apps/core/i18n_input.py::apply_seq_overlay` | вьюхи услуг; свои вопросы объекта — `apps/core/object_faq.py::put` |
| блоки и тексты сайта из Студии | `apps/tenants/siteconfig.py::split_translation` (Save на языке перевода: отличие от базы → в оверлей, база на место) | `apps/core/views.py::home_builder_view` |
| запись одного значения оверлея по пути | `apps/tenants/siteconfig.py::set_overlay_value` (низкоуровневая, общая) | `apps/core/block_i18n.py`, `apps/core/faq_content.py`, `apps/core/home_texts.py`, `apps/core/page_title.py`, инлайн-правка в `apps/core/views.py` |
| переводы окна «Seitenaufbau» (C-блоки, «Seitentitel», «Was passiert jetzt», плашки, USP, SEO, пункты главной) | `apps/core/block_i18n.py::take` (в черновик) → `apps/core/block_i18n.py::apply` и `apps/core/block_i18n.py::check` (на «Speichern») | `apps/core/aufbau_draft.py::op` и `apps/core/aufbau_draft.py::commit` |
| общий FAQ и `i18n.<язык>.faq` | `apps/core/faq_content.py::put` (+ `apps/core/faq_content.py::remap_overlay`, `apps/core/faq_content.py::apply_explicit`) | Студия, окно |
| переводы пунктов главной (шаги, команда, отзывы) | `apps/core/home_texts.py::put` → `apps/tenants/siteconfig.py::realign_list_overlays`; переводы окна внутри него кладёт `apps/core/block_i18n.py::put_items` | окно блока, Студия |
| переводы полей форм по ключу | `apps/core/form_spec.py::put` | вкладка «Felder» окна; демо — `apps/core/form_spec.py::set_event_translations` |
| сдвиг переводов блоков вслед за блоком | `apps/tenants/siteconfig.py::realign_block_overlays` | каждый, кто заменяет `sections` или `page_blocks`: `apps/core/site_schema.py`, `apps/core/aufbau_draft.py`, `apps/core/views.py`, `apps/core/page_axes_migration.py` |
| демо-переводы | `apps/tenants/demo_i18n.py::overlay_config` (site_config) и `apps/tenants/demo_i18n.py::translate_tenant_content` (модели) | только `apps/tenants/demo_kits.py::apply_kit`; уже заданный перевод не перезаписывают |

**Где писателей больше одного (осознанно):**
- оверлей блоков `i18n.<язык>.sections` / `page_blocks` пишут и Студия (`split_translation`), и окно
  (`block_i18n`) — решение владельца, Студию на `block_i18n` не переводить;
- сопоставление пунктов списка при этом ОДНО — `apps/tenants/siteconfig.py::_match_items` (для Студии
  и для `apps/core/home_texts.py::item_src`); второго правила не заводить;
- скалярные оверлеи моделей пишут три точки `i18n_input` (вьюха, ModelForm, строка) — семантика общая:
  presence-guard (поля нет в POST — перевод не трогаем), пустое значение удаляет ключ языка;
- `.po` пишет каждый срез руками — дубли (msgctxt, msgid) между параллельными срезами ловит только CI.

## 4. Читатели и порядок разрешения

**Язык кабинета** — `apps/core/i18n_cabinet.py::resolve_cabinet_locale`: сессия → язык браузера
(`apps/core/i18n_cabinet.py::browser_language`, свой разбор заголовка, куку витрины НЕ читает) →
немецкий. Активирует `apps/core/middleware.py::CabinetLocaleMiddleware` только на путях
`apps/core/i18n_cabinet.py::CABINET_PREFIXES`; ответу добавляет `Vary: Accept-Language`. Список для
шапки — `apps/core/i18n_cabinet.py::cabinet_languages` (кладёт `apps/core/context.py`).

**Язык витрины** — стандартный LocaleMiddleware, затем `StorefrontLocaleClampMiddleware`: `?hl=` из
включённых (и запоминает кукой на GET 200) → иначе активный язык, если он в `active_locales` → иначе
`default_locale` бизнеса. Public-схему (платформа, порталы) кламп не трогает.

**Язык контента в Студии** — третий: `apps/tenants/siteconfig.py::content_locale` (кука витрины,
кламп к `active_locales`); перевод это или база — `apps/tenants/siteconfig.py::is_translation_locale`
(база — `LANGUAGE_CODE`, не `default_locale`). Языки окна «Felder»/«Texte» —
`apps/core/i18n_input.py::window_langs` (язык бизнеса первым, подпись «Deutsch (Ausgangstext)»).

| Что читается | Читатель | Порядок |
|---|---|---|
| строка интерфейса | gettext из `.mo` | перевод → msgid (немецкий); записи нет — молча немецкий |
| скаляр модели | `apps/core/models.py::resolve_overlay` (метод `get_overlay` миксина делегирует сюда) | базовый язык — всегда плоское поле; иначе `overlay[язык]` → база |
| полный словарь | метод `get_i18n` миксина | язык → `de` → `en` → первое непустое |
| плоский список | `apps/core/i18n_seq.py::overlay_seq` | длину задаёт база; пустой или битый перевод пункта → база |
| вложенный JSON | `apps/core/i18n_json.py::overlay_json` | форму задаёт база; списки по позиции; `SKIP_KEYS` и не-строки не трогаются |
| site_config | `apps/tenants/siteconfig.py::localize` (после `normalize`) | глубокий позиционный мердж оверлея языка; ключи `anfrage` и `seo` пропускает; ключ `i18n` из результата убран |
| поля формы | `apps/core/form_spec.py::view`, `apps/core/form_spec.py::event_type_choices` | перевод по ключу → своя немецкая подпись → стандартная (gettext); язык — `apps/core/form_spec.py::shown_locale` |
| SEO страницы | `apps/core/content_pages.py::page_seo` (путь — `apps/core/content_pages.py::seo_tr_path`) | `i18n.<язык>.seo.pages.<хост>` → немецкое |
| свои вопросы объекта | `apps/core/object_faq.py::localized` | черновик → объект, через `overlay_seq` |
| атрибут `lang="de"` у непереведённого текста | `apps/tenants/templatetags/siteui.py::usp_lang`, `apps/tenants/templatetags/siteui.py::item_lang` | есть перевод — атрибута нет |

Основные места вызова `localize`: `apps/promotions/public_views.py`, `apps/tenants/templatetags/siteui.py`,
`apps/core/context.py`, `apps/core/banners.py`, `apps/core/views.py`.

**Кэши.**
- Кэш страниц витрины: язык входит в ключ (`apps/core/pagecache.py::_sf_key`, `_pub_key`, `_nf_key`);
  сброс — `apps/core/pagecache.py::bump_storefront_cache` (версия схемы).
- Демо-словари — процессный кэш `_MAPS` в `apps/tenants/demo_i18n.py` (до перезапуска процесса).
- ИИ-перевод: итог по отпечатку набора строк — `apps/core/i18n_translate.py::cached`; сам истекает.
- `.mo` читается процессом один раз: правка `.po` без пересборки `.mo` и перезапуска не видна.

## 5. Вход пользователя

| URL (см. `config/urls_tenant.py`) | Вьюха | Права и проверка |
|---|---|---|
| `POST /dashboard/cabinet-lang/` | `apps/core/views.py::set_cabinet_lang_view` | вход; код — только из `apps/core/i18n_cabinet.py::cabinet_language_codes`; редирект — свой Referer под кабинетом |
| `GET /lang/?lang=&next=` | `apps/promotions/public_views.py::set_language` | без входа; язык — из `active_locales`, иначе `default_locale`; `next` — только локальный путь |
| `/dashboard/settings/languages/` | `apps/core/views.py::languages_view` | вход + ключ `languages` в таблице `apps/core/view_perms.py`; минимум один язык, дефолт ∈ включённые, коды только из реестра |
| `POST /dashboard/uebersetzen/` | `apps/core/translate_views.py::i18n_translate_start` | вход; задача ИИ включена; подписанный экран (`apps/core/i18n_translate.py::screen_from`) и право ЗАПИСИ этого экрана; язык — `apps/core/i18n_translate.py::target_allowed`; разбор — `apps/core/i18n_translate.py::parse_items`; лимиты `RATE_LIMIT` 20 на пользователя и `RATE_LIMIT_TENANT` 60 за 600 с, с возвратом попытки при отказе очереди |
| `GET` результата перевода | `apps/core/translate_views.py::i18n_translate_result` | вход; id задачи — 32 hex; чужая задача — 404 |
| формы кабинета с полями `<поле>_<язык>` | вьюхи приложений | права экрана; длинные поля — через `apps/core/richtext.py` (`RICH_OVERLAY_FIELDS`); языки — только `apps/core/i18n_input.py::extra_locales` |
| окно «Seitenaufbau», вкладки «Texte»/«Felder» | `apps/core/site_schema_views.py::site_schema_view` | права и черновик — см. карту редактора страниц; поля `tr_<поле>_<язык>`, потолки по виду блока |
| `/rosetta/` (public, `config/urls_public.py`) | django-rosetta | только суперпользователь (`config/rosetta_access.py::can_translate`); на проде правки не сохраняются |

Ответ ИИ проверяется до показа: `apps/core/i18n_translate.py::protect` и `restore` прячут теги, адреса,
плейсхолдеры; `apps/core/i18n_translate.py::check_item` сверяет числа, контакты и длину.

Единственные партиалы ввода: `templates/tenant/_i18n_switch.html` (выпадашка языка, группы
`data-i18n-loc`; тег `apps/core/templatetags/cabinet.py::lang_switch`), `templates/tenant/_i18n_translate_js.html`
(единственный клиент кнопки «Übersetzen»; контекст — `apps/core/templatetags/cabinet.py::i18n_translate_ctx`),
`templates/tenant/_bw_tr.html` (поле перевода в окне блока).

## 6. Фоновые задачи, команды, деплой

| Что | Где | Когда |
|---|---|---|
| задача ИИ-перевода | `apps/core/tasks.py::i18n_translate_job` → `apps/core/i18n_translate.py::run_job` | по кнопке; идемпотентна, одна на пользователя |
| перенос позиционных переводов вариантов заявки в `event_types_i18n` | `apps/core/management/commands/form_i18n_realign.py` (чистая часть — `apps/core/form_spec.py::absorb_legacy_event_i18n`) | шаг `scripts/deploy.sh` после подъёма web; повтор — no-op; откат — `--undo` |
| поиск испорченной немецкой базы USP/trust/before_after | `apps/tenants/management/commands/usp_overlay_check.py` | вручную, только чтение, автопочинки нет |
| сборка `.mo` | `Dockerfile` | при сборке образа; отдельного шага в `scripts/deploy.sh` нет |
| пересев демо с переводами | `seed_demo_tenants` → `apps/tenants/demo_kits.py::apply_kit` | после деплоя, если менялись словари (входят в отпечаток — `apps/tenants/demo_fingerprint.py`) |
| замер покрытия демо | `scripts/demo_i18n_gap.py`, `apps/tenants/demo_i18n_measure.py` | вручную |

### Стопка 20 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/core/object_structure.py::applies_draft` — описано в карте `docs/codemap-object-structure.md` (раздел «Стопка 20»).
- Снятие старых ключей шаблонов страниц (B4, команда `drop_legacy_page_keys`, ops владельца): `apps/core/page_axes_migration.py::drop_tenant` (расчёт `apps/core/page_axes_migration.py::drop_plan`, запись одной транзакцией со снимком; итог `apps/core/page_axes_migration.py::DropOutcome`; битые настройки — описано в карте `docs/codemap-object-structure.md` (раздел «Стопка 20»).
- `apps/core/pagecache.py::NOT_FOUND_LOCK_TTL` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 20»).
- `apps/core/middleware.py::CSPNonce` и `apps/core/middleware.py::CSP_NONCE_IN_HEADER` (FB-33 E1) — описано в карте `docs/codemap-cabinet.md` (раздел «Стопка 20»).
- `apps/tenants/siteconfig.py::list_matches` — индекс старого пункта списка для каждого нового по значению ключевого поля (k-й дубль ↔ k-й дубль); одно правило для `apps/tenants/siteconfig.py::realign_list_overlays` и сверки «изменено» в `apps/core/home_texts.py`.
- `apps/notifications/services.py::ENQUEUE_FAILED` — описано в карте `docs/codemap-deals-money.md` (раздел «Стопка 20»).

### Стопка 21 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/core/aufbau_draft.py::FORM_ASK` и `form_spec_key` — описано в карте `docs/codemap-page-editor.md` (раздел «Стопка 21»); `apps/core/form_spec.py::ASK_KEY`, `split_type_changes`; `apps/core/block_window.py::felder_posted`, `felder_ask_anchor`, `felder_type_anchor` — описано в карте `docs/codemap-page-editor.md` (раздел «Стопка 21»).
- `apps/core/object_structure.py::SECTION_VIEW_KEY`, `SECTION_VIEW_KINDS`; `apps/core/detail_parts.py::VIEW_ROWS`, `VIEW_SITE`, `follows_site`, `section_views`, `clean_view`, `view_field`, `view_row`, `put_row_view`, `row_choice`, `shared_view`, `in_place_op`; `apps/core/detail_sections.py::view_field_of`; `apps/core/site_schema.py::section_view_fields`, `section_view_options`, `MODULE_BLOCKS`, `GALLERY_VIEW_FIELDS`, `gallery_view_options` — описано в карте `docs/codemap-object-structure.md` (раздел «Стопка 21»).
- `apps/tenants/siteconfig.py::RUECKRUF_BLOCK` и `RUECKRUF_HOST`, `RUECKRUF_DEFAULT_ID`, `HOME_BANNED_BLOCKS`, `rueckruf_default_row`, `rueckruf_visible_row`, `PROMO_STRIP_KEYS`, `PROMO_STRIP_DEFAULT_ORDER`, `promo_strip_row`, `GALLERY_PHOTO_COUNTS`, `gallery_view_settings`, `LAYOUT_GAPS`, `LAYOUT_GAP_LABELS`, `CARD_COLUMN_HOSTS`, `EVENT_DATES_VIEW_KEY`, `EVENT_DATES_VIEWS`, `EVENT_DATES_VIEW_LABELS` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 21»).
- `apps/tenants/templatetags/siteui.py::photos_limit` и `gap_class`, `mosaik_big` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 21»).

## 7. Замки, эталоны, стенды

**Гейты (порядок от быстрого к строгому):**
1. хук после правки файла — `.claude/hooks/i18n-watch.sh`; хук коммита — `.githooks/pre-commit`
   (ставит `scripts/install-git-hooks.sh`, вручную на каждой копии);
2. `scripts/preflight.py`, шаг i18n = `scripts/i18n_quickcheck.py` + `scripts/i18n_untranslated.py` с
   `--check`;
3. только CI (`.github/workflows/ci.yml` — файл вне корней замка, путь словами): `msgfmt
   --check-format` по всем каталогам, `scripts/i18n_gap.py` (нужен xgettext), снова `i18n_untranslated`;
4. сводка состояния каталогов — `scripts/i18n_status.py`.

| Тест | Что стережёт |
|---|---|
| `apps/core/tests/test_i18n_guard.py` | нет новых строк без пути перевода; gettext в f-строке; одинаковые msgid в пяти каталогах; подписи форм переводимы |
| `apps/core/tests/test_lang_switch.py` | экран с полями перевода имеет выпадашку языка; свой механизм — запись в `_OWN_MECHANISM` |
| `apps/core/tests/test_cabinet_i18n.py`, `apps/core/tests/test_languages_cabinet.py` | язык кабинета, экран «Sprachen» |
| `apps/tenants/tests/test_locale.py`, `apps/tenants/tests/test_locale_clamp.py` | `active_locales`, кламп витрины, `?hl=` |
| `apps/core/tests/test_i18n_input.py`, `apps/core/tests/test_lay6d_list_overlay.py` | оверлеи форм, `overlay_seq` |
| `apps/tenants/tests/test_i18n_localize.py`, `apps/core/tests/test_block_overlay_realign.py`, `apps/core/tests/test_lay6ab_content_locale.py` | `localize`, сдвиг переводов блоков, язык контента Студии |
| `apps/tenants/tests/test_s16_d9_studio_overlay_base.py` | Save Студии на языке перевода не портит немецкую базу; сюда — каждый новый ключ и список |
| `apps/core/tests/test_fb33_m35c_block_i18n.py`, `apps/core/tests/test_s16_t1a_usp_i18n.py`, `apps/core/tests/test_s16_t1b_seo_i18n.py`, `apps/core/tests/test_s16_t6_item_i18n.py`, `apps/core/tests/test_s16_t2_felder_langs.py` | писатель окна, USP, SEO, пункты главной, языки окна |
| `apps/core/tests/test_fb27_r3_width.py` | правка немецкого снимает перевод поля |
| `apps/core/tests/test_fb33_m2i5b_core.py`, `apps/core/tests/test_fb33_m2i5b_realign.py` | переводы форм по ключу, команда переноса |
| `apps/core/tests/test_ais5_translate.py`, `apps/core/tests/test_fb33_m2i5c_translate.py`, `apps/core/tests/test_s16_t4_translate_parts.py` | ИИ-перевод: права, лимиты, части |
| `apps/tenants/tests/test_demo_kits.py`, `apps/tenants/tests/test_demo_i18n_pipeline.py` | нет identity-записей в словарях; обходы демо |
| `apps/core/tests/test_documents_i18n.py`, `apps/core/tests/test_email_i18n_owner.py`, `apps/promotions/tests/test_email_i18n.py`, `apps/platform_bot/tests/test_i18n_bot.py` | PDF, письма, бот |
| `apps/core/tests/test_template_comments.py` | при любой правке шаблонов |

**Эталоны** (переснимать, когда меняется подпись поля перевода или порядок языков окна):
`apps/core/tests/golden_fb33m35c`, `apps/core/tests/golden_fb33m2i5b`, `apps/core/tests/golden_fb33s16t3`,
`apps/core/tests/golden_s15_m5e1a`. Перед пересъёмкой собрать `.mo` polib — иначе эталон запишет
немецкую строку вместо перевода. Правка `templates/tenant/_bw_tr.html` задевает эталоны всех окон с
полями перевода (стопка 16: 14 эталонов при прогнозе 0).

**Стенды:** `scripts/fb33_m2i5b_i18n_stand.py` (переводы полей формы), `scripts/fb33_m35c_i18n_stand.py`
(переводы текстов блока); каркас — `scripts/standlib.py`, приёмка на de и ru.

## 8. Ловушки

1. **Сохранить `.po` через `polib.save()`** — переформатирует весь каталог (дифф в десятки тысяч
   строк). polib только читает и собирает `.mo`; записи дописывать текстом в конец, запись с `\n` в
   msgid — через `polib.POEntry` в строку.
2. **Добавить `{% trans %}` без записи в пяти каталогах** — локально зелено, строка молча немецкая,
   CI (`i18n_gap`) красный. «Уже есть в `.po`» проверять парой (msgctxt, msgid).
3. **`i18n_quickcheck.py` без аргументов** видит только незакоммиченное, не видит untracked и
   `.txt`-шаблоны писем — перед пушем стопки гнать по списку файлов от `origin/main`.
4. **Взять язык кабинета через `get_language_from_request`** — прочтёт куку витрины, кабинет поедет
   за выбором посетителя. Только `resolve_cabinet_locale`.
5. **Считать базой контента `Tenant.default_locale`** — база всегда `LANGUAGE_CODE` (de); у бизнеса
   с русским дефолтом оверлей `ru` существует и замещает базу. Проверка —
   `apps/tenants/siteconfig.py::is_translation_locale`.
6. **Новый переводимый ключ site_config** без записи в `TRANSLATABLE_KEYS` — Save Студии на языке
   перевода унесёт перевод в немецкую базу; нетекстовое поле без записи в
   `apps/tenants/siteconfig.py::NON_TRANSLATABLE_FIELDS` — ссылка или фото уедут в перевод.
7. **Новый список без `id`/`title`** — поле пункта в `apps/tenants/siteconfig.py::LIST_OVERLAY_KEYS`,
   иначе `split_translation` не узнаёт пункт (живой дефект D9: USP, before_after).
8. **Заменить `sections`/`page_blocks`, не позвав `realign_block_overlays` ДО замены** — переводы
   сядут на чужие блоки (оверлей позиционный).
9. **Засеять списочный или JSON-оверлей по сырому полю** — индексы берутся из НОРМАЛИЗОВАННОЙ базы;
   порядок «нормализация → перевод → фильтр», иначе строки разъедутся.
10. **Читать или писать перевод списка по позиции в новом коде** — едет при перестановке и удалении,
    два одинаковых вопроса получают один перевод. Только ключ или id; сопоставление — `_match_items`.
11. **Правка немецкого текста в окне снимает перевод поля** (`block_i18n.take`), а у подписей полей
    формы (`labels_i18n`) такой логики НЕТ: кто меняет подпись программно (пресет,
    `apps/core/form_spec.py::apply_preset`), обязан заменить и переводы.
12. **Перевести value варианта select или вариант заявки** — сломаются `selected`, CSV, сохранённые
    ответы. Value немецкое и стабильное, перевод только в подписи; `localize` ключ `anfrage` не
    накладывает намеренно.
13. **Наложить `i18n.<язык>.seo` через `localize`** — Save Студии унесёт SEO-перевод в немецкую базу;
    показ SEO — только `page_seo`.
14. **Переименовать пункт и переставить в одной форме** — перевод без ключа в отпечатке ложится на
    чужой пункт; ключи пунктов лежат в `btr_base`, старый формат сверяется прежней формулой (иначе
    ложный конфликт у черновиков, открытых до деплоя).
15. **`gettext` в модульной константе, в f-строке, под псевдонимом `_t`/`_l`, `_(переменная)` в
    цикле** — не извлекается или замерзает на немецком. Подписи per-locale полей — `format_lazy`.
16. **Немецкий литерал в `log.warning`** или пара строк в кортеже («stays», «StayUnit») — хук
    коммита примет за непереведённый текст. Журнал — по-английски, модель — «app.Model».
17. **Сортировать демо-словарь или вписать identity-запись** — дифф на тысячи строк и красный
    `test_demo_kits`. Имена и топонимы — в `apps/tenants/demo_i18n.py::PROPER_NAMES`.
18. **Тест через полный стек `Client`** оставляет активным язык последнего ответа — соседние тесты
    идут на чужом языке; `TenantFactory` по умолчанию de+en («один язык» — `enabled_locales=["de"]`).
19. **Сравнивать «стандартную подпись» на одном языке** — язык кабинета у GET окна и у POST правки
    может отличаться; сравнивать на любом языке платформы (`apps/core/hero_tiles.py::_all_languages`).
20. **Письмо, собранное в Python, без `translation.override(email_locale())`** — уйдёт клиенту на
    языке кабинета владельца; `gettext_lazy` в данных для JSON — сериализовать `DjangoJSONEncoder`.

## 9. Соседние области

| Сосед | Граница |
|---|---|
| редактор страниц (карта codemap-page-editor) | черновик сессии, окно блока, вкладки — там; здесь только то, как переводы попадают в черновик (`btr`) и в `i18n.<язык>` |
| своя структура объекта (карта codemap-object-structure) | переводы копии структуры — запись `apps/core/block_i18n.py::apply_own`, проверка `apps/core/object_structure.py::_check_i18n`; хранение и коды — там |
| витрина (карта codemap-storefront) | рендер, кэш страниц, SEO и JSON-LD — там; здесь — выбор языка и то, что язык входит в ключ кэша |
| кабинет (карта codemap-cabinet) | навигация, права экрана «Sprachen», шторка — там; здесь — язык кабинета и партиалы ввода переводов |
| сделки и деньги (карта codemap-deals-money) | снимки заказа и документы на базовом языке; DATEV и налоговые обозначения не переводятся |
| портал (карта codemap-portal) | язык порталов (public-схема) кламп витрины не трогает; `?hl=` — единственный стык |
| склад (карта codemap-inventory) | общих данных с переводами нет |

## 10. Чего в карте нет / что не проверено

- **Поимённого списка всех ≈70 полей `<поле>_i18n`** и вьюх, которые их пишут, нет — только модули;
  точный список — `scripts/codemap.py` с `--field <поле>`.
- **Внутренности Save Студии** (`home_builder_view`): проверено только место вызова
  `split_translation`; ветки автосейва, истории версий и превью-черновика не читались.
- **Сброс кэша витрины при сохранении перевода в поле модели** не прослежен; для `site_config` о
  сигнале сброса сказано в карте редактора страниц, сам сигнал здесь не проверялся.
- **Язык порталов, Telegram-ботов, PDF и документов** (`apps/core/documents.py`, `apps/platform_bot`,
  `apps/aggregator`) — названы только их тесты; как там выбирается язык, не разбиралось.
- **Переводы меню** (`apps/tenants/menu.py`), правовых текстов (`legal.py`), мета-заготовок SEO
  (`seo_meta.py`) и языковые адреса (hreflang — отложено, «S16-hreflang») не разбирались.
- **Слайд мастера с языками** и то, кто ещё зовёт `save_languages`, — по докстрингу, не по вызовам.
- **Гейты CI** описаны по `ci.yml` и скиллу; `i18n_gap.py` и `msgfmt` локально не запускаются, не
  проверялись. Стенды не гонялись. Состав эталонов «переснимать» — по журналу находок, не по прогону.
- **Точная семантика `get_i18n`** при основном языке не de (фолбэк зашит на `de` → `en`) — как есть в
  коде, последствия для бизнеса с другим дефолтом не проверялись.
- **Rosetta** — только доступ; рабочий цикл правок через неё не проверялся.
- Числа (строк в каталогах, полей, языков) — на дату снятия; замок их не стережёт.
