# Карта области «редактор страниц и черновик» (FB-27 / FB-31 / FB-33)

Снято с кода 2026-12-02. Для исполнителя следующей задачи в области: где лежит, кто пишет, кто
читает, что сломается. Модель — `docs/fb33-editor-model-2026-11-19.md`; порядок стопок —
`docs/fb33-map.md`; что звать и грабли — `.claude/skills/sa-block-editor/SKILL.md` (грузить ДО
кода); вопросы ревью — `docs/review-checklist.md` (раздел «И» — окно с переводами).

Ссылки: `файл::имя` — символ верхнего уровня файла; номеров строк нет намеренно. Справка по файлу —
`uv run python scripts/codemap.py <файл>`, по ключу конфига — `--key page_blocks`, по полю —
`--field faq`. Свою структуру объекта (поле `structure`, коды `<вид>@<хост>`, ключ сессии
`aufbau_own`) описывает `docs/codemap-object-structure.md` — здесь только стыки с ней.

## 1. За минуту

Экран «Seitenaufbau» (`/dashboard/site/aufbau/?seite=<код>`) показывает страницу витрины списком
строк: блоки, якоря разделов, ★-строка страницы. Любая правка идёт не в базу, а в **черновик
страницы в сессии**; в `Tenant.site_config` пишет только «Speichern». Окно блока — `<dialog>` с
вкладками (Was · Wie anordnen · Karte · Texte · Seite · Felder) поверх того же экрана; без JS те
же части открываются колонкой по ссылкам `?block=…&tab=…`. Студия (`/dashboard/site/home/`) правит
только содержимое и пишет сразу в базу; её ⚙ ведёт в то же окно.

```
ЧТЕНИЕ  Tenant.site_config (public) ──normalize──► site_schema.load_items / blocks_for
        + черновик сессии ──aufbau_draft.overlay──► копия конфига
              ├─► экран: site_schema_view → декораторы окна → templates/tenant/site_schema.html + _bw_*
              └─► превью витрины: ?preview=1&aufbau=<код> → page_settings.preview_raw → обычный рендер

ЗАПИСЬ  POST op → site_schema_view → aufbau_draft.op (диспетчер по ref и op)
              → site_schema.mutate (строки) | писатель части (form, faq, ofaq, btr, htx, seo, show_on)
              → _settle → сессия                                   ← база не тронута
        POST op=save → aufbau_draft.commit: права → блокировка строки Tenant → сверка отпечатков
              → писатели частей по очереди → normalize → save(site_config) → сигнал сбрасывает кэш витрины
```

Три правила, на которых держится всё остальное:
1. у каждого вида данных **один писатель** (§3), черновик зовёт его и в показе, и в записи;
2. всё, что экран умеет, описано **реестрами** (вкладки, части, поля, виды) — второго списка нет;
3. всё, что лежит в черновике вне строк страницы, зарегистрировано в одной таблице
   `apps/core/aufbau_draft.py::SIDE_PARTS`.

## 2. Хранение

### 2.1. `Tenant.site_config` (JSON, public-схема; всё проходит `apps/tenants/siteconfig.py::normalize`)

| Ключ | Что | Формат и потолки |
|---|---|---|
| `sections` | строки главной | список блоков `{key, id, enabled, width, pos, newline, data…}`; свои блоки — не больше `_MAX_CBLOCKS` (30) на страницу; потолки текста C-блоков — `apps/tenants/siteconfig.py::CBLOCK_INPUT_CAPS` |
| `page_blocks[хост]` | строки прочих страниц (листинги, детали типа, текстовые, `seite:<slug>`, 404, подтверждение) | та же форма; канон — `apps/tenants/siteconfig.py::normalize_page_blocks`; умолчание хоста — `apps/tenants/siteconfig.py::page_rows`; пустой список хранится только у `KEEP_EMPTY_HOSTS`; своих страниц — `_MAX_CONTENT_PAGE_HOSTS` (40) |
| `hero_banners` | выбор баннеров главной | на время правки едет в строке «Banner» (`apps/core/site_schema.py::lift_hero_choice`) |
| `<вид>_detail` и ключи настроек типа | видимость и порядок разделов, настройки ★ | пишет `apps/core/page_settings.py::apply_many`; уровень САЙТА, не страницы |
| `form_fields[форма]` (`anfrage`, `checkout`) | поля форм заявки и корзины | `{mode, labels, custom, next_id, labels_i18n, event_types_i18n}`, только отличия от умолчания; своих вопросов — `apps/core/form_answers.py::MAX_QUESTIONS` (10), подпись — `apps/core/form_spec.py::LABEL_MAX` (120) |
| `faq` | общие вопросы (одни на все страницы) | `[{q, a}]`; `apps/core/faq_content.py::MAX_ITEMS` 12, `MAX_Q` 200, `MAX_A` 2000 |
| `section_titles["faq"]` | общий заголовок FAQ | строка; `apps/core/faq_content.py::TITLE_KEY` |
| `hero`, `about`, `cta`, `process`, `team`, `testimonials`, `trust`, подписи тизеров | тексты секций главной | реестр полей — `apps/core/home_texts.py::FIELDS`; потолки `TITLE_MAX` 120, `TEXT_MAX` 2000, `LIST_MAX` 4000, `URL_MAX` 500 |
| `page_titles[хост]`, `catalog_title`, `catalog_intro` | «Seitentitel» / «Seitenkopf» | хосты — `apps/core/page_title.py::HEAD_HOSTS` |
| `seo.pages[хост]` | SEO страницы (title, description, noindex) | чистит `siteconfig.clean_seo_page`; пустая запись — ключа нет; хостов не больше `_MAX_SEO_PAGES` (60) |
| `i18n.<язык>.…` | оверлеи переводов: блоков (`sections`, `page_blocks.<хост>` — позиционно, выравнивает `apps/tenants/siteconfig.py::realign_block_overlays`), `faq`, `section_titles`, текстов главной, SEO | переводы списков — по ключу или id, не по позиции (`apps/tenants/siteconfig.py::LIST_OVERLAY_KEYS`) |

### 2.2. Поля моделей (схема бизнеса)

| Поле | Модели | Что |
|---|---|---|
| `faq` (JSON) либо `details["faq"]` | виды из `apps/core/object_faq.py::KINDS` (service, product, stay — поле; event, tour — в `details`) | свои вопросы объекта; потолки свои у вида (`max_items`, `max_q`, `max_a`); переводы — оверлеи объекта |
| `page_override` | объекты со страницей детали | старое хранилище разделов объекта; попадает в отпечаток черновика (ключ `override`); после M6 — см. карту object-structure |
| `show_on` баннера | библиотека баннеров | «Wo zeigen»; пишет `apps/core/window_banner.py::commit` под блокировкой баннера |

### 2.3. Сессия (`SESSION_ENGINE` = cache → Redis; не база)

| Ключ сессии | Что | Потолки |
|---|---|---|
| `aufbau_draft` (`apps/core/aufbau_draft.py::SESSION_KEY`) | `{код страницы: черновик}` | `MAX_DRAFTS` 10 настоящих + `MAX_IDLE` 10 «пустых» (только снимок окна, живут `IDLE_TTL` — сутки); при переполнении уходит самый старый |
| `aufbau_own` (`apps/core/aufbau_draft.py::OWN_KEY`) | черновики своих структур | соседняя карта |
| `aufbau_faq_opened`, `aufbau_htx_error` | какой вопрос раскрыт; ошибка поля текстов главной | разовые |

**Черновик** = `{home, host, items, base, …}`: `items` — строки страницы целиком; `base` — отпечаток
сохранённого на первой правке (`apps/core/aufbau_draft.py::_base_fingerprint` от
`apps/core/aufbau_draft.py::_saved_state`: строки + `title`, `next`, `override`, `seo` там, где они
есть). Рядом — части из `SIDE_PARTS`, каждая парой «значение + свой отпечаток»:
`form`/`form_base`, `faq`/`faq_base`, `faq_title`/`faq_title_base`, `ofaq`/`ofaq_base`,
`show_on`/`show_on_base`, `btr`/`btr_base`, `scope`/`scope_base`, `htx`/`htx_base`. Ещё: настройки
типа (`apps/core/aufbau_draft.py::_settings`), снимки окна для «Abbrechen» под
`apps/core/aufbau_draft.py::WINDOW_KEY` (не больше `WINDOW_MAX` — 3, различаются токеном `wopen`).

## 3. Единственные писатели

| Данные | Писатель | Кто зовёт |
|---|---|---|
| черновик в сессии | `apps/core/aufbau_draft.py::_put` (через `apps/core/aufbau_draft.py::_settle`) | `apps/core/aufbau_draft.py::op`, `apps/core/aufbau_draft.py::setting_op`, `apps/core/aufbau_draft.py::cancel`, `apps/core/aufbau_draft.py::discard` |
| строки страницы в черновике | `apps/core/site_schema.py::mutate`; позиция блока — только `apps/core/site_schema.py::place_item` | `aufbau_draft.op` |
| строки страницы в конфиге | `apps/core/site_schema.py::store_items` (выравнивает переводы блоков ВСЕХ хостов) | `apps/core/aufbau_draft.py::commit`; `apps/core/site_schema.py::apply` — правка сразу в базу «для прочих», не для экрана |
| `site_config` из экрана | `apps/core/aufbau_draft.py::commit` (`@transaction.atomic`, `select_for_update` строки `Tenant`) | только `op=save` в `apps/core/site_schema_views.py::site_schema_view` |
| `form_fields[форма]` | `apps/core/form_spec.py::put` (ввод — `apps/core/form_spec.py::parse_post`, слияние с чужой правкой — `apps/core/form_spec.py::merge`) | `commit` через `apps/core/aufbau_draft.py::form_state`; показ в черновике — `apps/core/aufbau_draft.py::_put_form` |
| `faq`, `i18n[*].faq` | `apps/core/faq_content.py::put` (переводы за вопросом — `apps/core/faq_content.py::remap_overlay`, `apps/core/faq_content.py::apply_explicit`) | `commit`; Студия (`apps/core/views.py::home_builder_view`) |
| `section_titles["faq"]` | `apps/core/faq_content.py::put_title` | `commit`, `overlay` |
| свои вопросы объекта | `apps/core/object_faq.py::put`; из формы объекта — `apps/core/object_faq.py::save_from_form` после `apps/core/object_faq.py::lock_fresh`; из окна — `apps/core/object_faq.py::window_op` → `apps/core/object_faq.py::commit` | `aufbau_draft._own_commit`, формы объектов в приложениях |
| тексты секций главной | `apps/core/home_texts.py::put` (форма Студии — `apps/core/home_texts.py::put_form`; канва и мастер — `apps/core/home_texts.py::set_text`; окно — `apps/core/home_texts.py::window_op` → `apps/core/home_texts.py::commit`) | Студия, `apps/core/views.py::site_inline_edit`, `commit` |
| переводы текстов блока из окна | `apps/core/block_i18n.py::take` (в черновик), `apps/core/block_i18n.py::apply` (в конфиг), `apps/core/block_i18n.py::drop` (блок удалён), `apps/core/block_i18n.py::check` (конфликт до записи) | `aufbau_draft.op`, `commit` |
| шапка страницы | `apps/core/page_title.py::put_head` | `apps/core/aufbau_draft.py::_put_title` |
| SEO страницы | `apps/core/content_pages.py::put_page_seo` | `apps/core/page_window.py::commit` (черновик), вкладка «Suchmaschinen» экрана «Seiten» |
| `hidden_on` строки («Zeigen auf», 23h) | `apps/core/site_schema.py::mutate` `op=hidden_on` (условие — `apps/core/site_schema.py::devices_allowed`; часть окна — `apps/core/site_schema.py::devices_part`, подписи — `apps/core/site_schema.py::DEVICE_LABELS`, метка строки — `apps/core/site_schema.py::hidden_label`) | `aufbau_draft.op`; Студия `hidden_on` не пишет (`_OWNED_FIELDS`, старые `hide_*` игнорируются) |
| «Wo zeigen» баннера | `apps/core/window_banner.py::commit` | `commit` |
| настройки типа страницы | `apps/core/page_settings.py::apply_many` | `commit` (в той же транзакции, что блоки) |
| вид блока «Liste» → тип акций | `apps/core/list_blocks.py::apply_type_scope` | `overlay`, `commit`, страховка Студии |
| запись `site_config` Студии | `apps/core/views.py::_studio_store` под блокировкой `apps/core/views.py::_studio_write` | вьюха Студии, канва |

**Порядок записи в `commit` значим** (переставишь — потеряешь переводы): сверка отпечатков и
конфликтов (страница, ключи настроек, охват, заголовок FAQ, FAQ, тексты главной, переводы) → «Wo
zeigen» и SEO → `store_items` → чистка подписей плашек
(`apps/core/hero_tiles.py::prune_label_overlays`) → охват типа → разделы и свои вопросы объекта →
шапка, «Was passiert jetzt» → FAQ и его переводы → заголовок FAQ → поля формы → тексты главной →
`block_i18n.apply` → настройки типа → `normalize` → `save`.

**Где писателей больше одного (осознанно):**
- `page_blocks` и `sections`: экран (через черновик), Студия, пресеты страниц, переносы
  (`page_axes_migration`, `drop_stray_site_search`), импорт и демо-киты — полный список даёт
  `codemap.py --key page_blocks` (44 места). Граница «Студия не трогает структуру» стережётся
  замками (§7), а не одним писателем.
- общий FAQ и тексты главной пишут и окно (через черновик), и Студия (сразу) — одним писателем, но
  двумя путями; расхождение ловят отпечатки `faq_base` / `htx_base`.
- тексты главной: исключения из писателя — импорт сайта и демо-сидеры (собирают конфиг целиком).
- поля формы «Art der Veranstaltung»: старая панель «Anfrage-Formular» пишет тем же нормализатором;
  `apps/core/form_spec.py::sync_legacy_panel` держит их согласованными.

## 4. Читатели и точки входа

**Разбор страницы.** Код страницы (`home`, код типа, `seite:<slug>`, `category@…`) →
`apps/core/site_schema.py::resolve` → `(тип, host, home)`; хост по коду —
`apps/core/site_schema.py::host_for`; обратный разбор — `apps/core/site_schema.py::page_code_of_host`
и `apps/core/site_schema.py::code_for_path` (путь витрины → код).

**Экран (GET).** `site_schema_view`: сохранённый конфиг → `apps/core/aufbau_draft.py::get` →
`apps/core/aufbau_draft.py::overlay` (`scope=False` — только для окна) →
`apps/core/site_schema.py::blocks_for` (строки экрана) → `apps/core/site_schema.py::schema_layout` и
`apps/core/site_schema.py::row_numbers` → выбранная строка `?block=<ref>`; ★-строка —
`apps/core/site_schema.py::page_row_ref` (звать с тенантом) и
`apps/core/page_window.py::pseudo_row`; старый ref `__title` — псевдоним
(`apps/core/site_schema.py::is_title_alias`, 302 со старой ссылки).

**Окно блока — порядок декораторов (как во вьюхе; ядро `fill_options` → виды → карта → вкладки
менять нельзя):** `apps/core/window_banner.py::decorate`, `apps/core/page_window.py::decorate`,
`apps/core/legal_buttons.py::decorate` → `apps/core/site_schema.py::fill_options` →
`apps/core/block_views.py::decorate` → `apps/core/block_card.py::decorate` →
`apps/core/checkout_window.py::decorate` → части FAQ, плашек и «Inhalt»
(`apps/core/window_parts.py::decorate`, `apps/core/window_parts.py::content_part`) →
`apps/core/home_texts.py::decorate` → `apps/core/block_i18n.py::decorate` →
`apps/core/block_window.py::tabs`. Реестры окна: `apps/core/block_window.py::TABS`,
`apps/core/block_window.py::PART_TAB`, `apps/core/block_window.py::PART_ORDER`,
`apps/core/block_window.py::APPLY_FORM_PARTS`; какие части у блока —
`apps/core/block_window.py::parts`; нужен ли кадр «Vorschau» —
`apps/core/block_window.py::has_preview`; подсказки и потолки полей «Texte» —
`apps/core/block_window.py::field_meta`. Каждая часть — партиал `templates/tenant/_bw_fields.html`
и соседи с тем же префиксом; языки окна — `templates/tenant/_bw_langs.html` (с `ns`), список
языков — `apps/core/i18n_input.py::window_langs`.

**Вкладка «Felder».** Модель — `apps/core/form_spec.py::panel`; состояние правки —
`apps/core/form_spec.py::edit_state`; на витрине форму читают `apps/core/form_spec.py::view` и
проверка обязательности `apps/core/form_spec.py::missing` (только вьюха формы, сервисы сделок её
не знают). Какая строка несёт вкладку — `apps/core/site_schema.py::FORM_ROWS` /
`apps/core/site_schema.py::form_of`.

**Превью витрины.** `?preview=1&aufbau=<код>` → `apps/core/page_settings.py::preview_raw`: черновик
накладывается только члену команды с правом сайта (`apps/core/page_settings.py::_may_preview`),
один раз на запрос (`request._aufbau_cfg`). Кадр «Vorschau» в окне строит только
`static/js/aufbau_preview.js` (слушает события `aufbau:window-open`, `aufbau:window-close`,
`aufbau:saved` из `static/js/aufbau.js`). Свои вопросы объекта в превью —
`apps/core/object_faq.py::put_shown` (служебный ключ конфига, в базу не попадает).

**Из Студии в окно.** ⚙ → `/dashboard/site/aufbau/oeffnen/` →
`apps/core/window_link_views.py::site_schema_open` →
`apps/core/window_links.py::studio_settings_url` (ключ секции канвы → ref строки:
`apps/core/window_links.py::canvas_key`; адрес окна — `apps/core/window_links.py::block_window_url`).

**Кэши и сброс.**
- HTML витрины: `apps/core/pagecache.py::cache_storefront_page`, ключ включает версию `site_config`.
  Сброс — сигнал `apps/tenants/apps.py::_bump_storefront_cache_on_config_save` на сохранение
  `Tenant` с `site_config` → `apps/core/pagecache.py::bump_storefront_cache`. Запрос с непустой
  сессией или с query-параметрами идёт мимо кэша — поэтому превью черновика не кэшируется.
- Запись своих вопросов объекта и копии структуры идёт в схему бизнеса, строку `Tenant` не
  сохраняет — сброс там делает сам писатель (не проверено построчно, см. §10).
- В процессе: подписи полей формы объекта (`apps/core/site_schema.py::object_field_label` — кэш на
  процесс), мемо запроса `request._aufbau_cfg`.

### Ст.23 — новые имена (`map_drift`, закрытие 23st, 2026-12-13)

- `apps/core/detail_parts.py::is_cart_summary, cart_summary_texts, cart_summary_shown, clean_cart_summary, put_cart_summary` + `CART_SUMMARY_REF`, `CART_SUMMARY_KEYS`, `CART_SUMMARY_MAX` — свои тексты итога корзины (23k): единственный писатель `put_cart_summary`, чистка в `normalize` и черновике, витрина — `cart_summary_shown`.
- `apps/core/site_schema.py::cart_summary_op, is_cart_summary_edit` — правка текстов итога в черновике (только `update` «Überschrift»/«Hinweis», прочее — отказ, § 312j BGB); `WINDOW_SERVICE_FIELDS` — служебные поля формы окна (`sprache`).
- `apps/core/object_structure.py::GroupCodeUnfit` — код шаблона группы акций строками не записать (23d, перенос `drop_legacy_page_keys`); `NAMES_INLINE_MAX` — до 3 имён строкой, длиннее — `<li>` (23o4, Y-8).
- `apps/core/object_faq.py::LINKS_SHOWN, LINKS_PER_KIND` — ссылки на формы объектов в подсказке общего FAQ: 8 сразу, остальное под «Alle N zeigen»; выборка вида ограничена 100 (23l).
- `apps/core/block_views.py::SHELF_VIEW, PROMO_SHELF_HOST` — вид «Regale» и хост полок групп акций (23r).
- `apps/core/block_window.py::TAB_ALIASES` — старая вкладка `?tab=karte` → «Wie anordnen» (23w).
- `apps/core/form_spec.py::BAND_FULL_FIELDS` — обязательные поля, уводящие полосу формы на полную `/anfrage/` (23n).
- `apps/core/card_forms.py::STANDARD` — значение «Standard» формы карточки (витрина сводит к "").
- `apps/core/window_banner.py::KIND_PARAM` — `?wo_art=` шага «＋ Ort hinzufügen» (23b).
- `apps/tenants/templatetags/siteui.py::row_own_card` — своя форма карточки строки без дефолта сайта (23w).

## 5. Вход пользователя

| URL (имя) | Вьюха | Что принимает |
|---|---|---|
| `/dashboard/site/aufbau/` (`site-schema`) | `apps/core/site_schema_views.py::site_schema_view` | GET: `seite`, `block`, `tab`, `sprache`, `wopen`, `von`, `ansicht`, `abbruch`, `zuletzt`, `offen`, `neu`, `entfernen`, `zuruecksetzen`; POST: `op`, `ref`, `type`, `value`, `after`, `zeile`, `wopen`, `force`, `zu_tab`, `pick_op`, `setting`, поля частей |
| `/dashboard/site/aufbau/oeffnen/` (`site-schema-open`) | `apps/core/window_link_views.py::site_schema_open` | GET `page`, `block`, `tab` → 302 только внутрь экрана |
| `/dashboard/site/home/` (`site-home`) | `apps/core/views.py::home_builder_view` | Студия: содержимое, пишет сразу |
| `/dashboard/site/preview/draft/`, `/dashboard/site/preview/edit/` | `apps/core/views.py::site_preview_draft`, `apps/core/views.py::site_inline_edit` | черновик превью Студии; правка на канве |

**Права.** Все четыре имени — в таблице `apps/core/view_perms.py` (просмотр сайта / правка сайта);
вьюхи под `login_required`. Страница своей структуры дополнительно: на GET — право просмотра вида
(иначе `templates/tenant/schema_no_access.html`, 403), на каждой операции черновика —
`apps/core/aufbau_draft.py::_require` (оба права, `user=None` = отказ). Свои вопросы объекта — право
формы объекта (`Kind.edit_route` в `apps/core/object_structure.py::KINDS`, проверка — `apps/core/object_faq.py`). Охват «Den ganzen Typ» —
`apps/core/list_panel.py::scope_allowed`; отозванное право снимает охват и в показе, и в записи.

**Валидация на границе.**
- операция: неизвестная или недопустимая → `apps/core/site_schema.py::SchemaError` с кодом; вьюха
  переводит код в немецкую фразу (`full`, `hosts`, `ids`, `rights`, `page`, `too_big`,
  `faq_conflict`, `htx_conflict`, `btr_conflict`, `ofaq_rights`, `ofaq_conflict`, …); конфликт
  страницы — `apps/core/aufbau_draft.py::DraftConflict`; занятая строка — отказ «повторите позже»;
- токен окна — `apps/core/aufbau_draft.py::clean_token`; ref — `apps/core/window_links.py::clean_ref`;
  путь возврата `von` — `apps/core/site_schema_views.py::_page_path` (потолок `VON_MAX`);
- кнопка вкладки без JS: `apps/core/block_window.py::goto_tab` и
  `apps/core/block_window.py::default_op` (белый список `OP_DEFAULTS`);
- поля: `form_spec.parse_post`, `apps/core/faq_content.py::clean_input`,
  `apps/core/object_faq.py::clean_input`, потолки `home_texts`, ссылка кнопки — только
  http(s)/mailto/tel/относительная; страница блока — `apps/core/site_schema.py::page_embeddable`;
  вид — `apps/core/site_schema.py::check_view_available`; перед записью —
  `apps/core/aufbau_draft.py::_check_normalized` (черновик обязан пережить `normalize` без потерь);
- отказ `op=setting` без `value` в POST (иначе пустое значение молча стёрло бы настройку).

## 6. Фоновые задачи, команды, шаги деплоя

Своих Celery-задач у области нет. `apps/promotions/tasks.py` и `apps/tenants/demo_kits.py` лишь
ловят `DraftConflict` писателя своей структуры.

| Команда (`apps/core/management/commands/`) | Шаг `scripts/deploy.sh` | Что делает |
|---|---|---|
| `detach_quick_links` (+ `--residue`) | 6c, до старта нового web | плитки баннера → блок «Schnellzugriff» |
| `import_banners` | после подъёма | слайды главной и блоков → библиотека баннеров |
| `materialize_page_axes` (+ `--residue`, `--undo`) | после подъёма | шаблоны страниц → оси вида в строках |
| `form_i18n_realign` | после подъёма | переводы «Art der Veranstaltung» из позиционного оверлея в `form_fields.anfrage.event_types_i18n` |
| `drop_stray_site_search` | после подъёма | снимает блок поиска вне 404 из хранимых списков |
| `migrate_object_structures` | после подъёма | соседняя карта |

Все шаги идемпотентны, сбой деплой не останавливает (`warn_step`). Откаты переносов — в обратном
порядке (сначала `materialize_page_axes --undo`, потом плитки) — `docs/pitfalls.md` §2.

### Стопка 20 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/core/object_structure.py::applies_draft` — описано в карте `docs/codemap-object-structure.md` (раздел «Стопка 20»).
- `apps/core/pagecache.py::NOT_FOUND_LOCK_TTL` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 20»).
- `apps/promotions/tasks.py::live_offer_q` — описано в карте `docs/codemap-deals-money.md` (раздел «Стопка 20»).
- `scripts/fb33_m37_preview_stand.py::SETUP` и `scripts/fb33_m37_preview_stand.py::setup` — подготовка стенда превью окна блока: создаёт товар в тенанте `ptx` (`--setup`, печатает READY); сам стенд — после неё.
- `apps/tenants/siteconfig.py::list_matches` — описано в карте `docs/codemap-i18n.md` (раздел «Стопка 20»).

### Стопка 21 (FB-33): новые имена (map_drift при закрытии стопки)

- `apps/core/aufbau_draft.py::FORM_ASK` (21h, Л30): часть черновика `form_ask` — {id вопроса: новый тип}, смена «Art der Antwort» ждёт подтверждения (без JS второй POST `f_type_ok`/`f_type_no`, с JS диалог `aufbau.js`); не данные сайта: «Speichern» не пишет, «Fertig»/«Abbrechen» снимают; `form_spec_key()` — ключ показа (`form_spec.ASK_KEY`). `apps/core/form_spec.py::split_type_changes` убирает неподтверждённую смену типа из полей вкладки ДО записи и возвращает {id: тип}; `ASK_KEY` — ключ вопросов в превью. Якоря возврата (a11y): `apps/core/block_window.py::felder_posted` (POST «Felder» с полем типа), `felder_ask_anchor` (блок вопроса), `felder_type_anchor` (select типа после ответа без JS).
- `apps/core/block_catalog.py::family_blocks` (21b): ключи повторяемых блоков семьи — «стоит ли на странице блок семьи» в любом виде («Über uns» и смена «Karte» → «Visitenkarte»).
- `apps/core/object_structure.py::SECTION_VIEW_KEY`, `SECTION_VIEW_KINDS`; `apps/core/detail_parts.py::VIEW_ROWS`, `VIEW_SITE`, `follows_site`, `section_views`, `clean_view`, `view_field`, `view_row`, `put_row_view`, `row_choice`, `shared_view`, `in_place_op`; `apps/core/detail_sections.py::view_field_of`; `apps/core/site_schema.py::section_view_fields`, `section_view_options`, `MODULE_BLOCKS`, `GALLERY_VIEW_FIELDS`, `gallery_view_options` — описано в карте `docs/codemap-object-structure.md` (раздел «Стопка 21»).
- `apps/tenants/siteconfig.py::RUECKRUF_BLOCK` и `RUECKRUF_HOST`, `RUECKRUF_DEFAULT_ID`, `HOME_BANNED_BLOCKS`, `rueckruf_default_row`, `rueckruf_visible_row`, `PROMO_STRIP_KEYS`, `PROMO_STRIP_DEFAULT_ORDER`, `promo_strip_row`, `GALLERY_PHOTO_COUNTS`, `gallery_view_settings`, `LAYOUT_GAPS`, `LAYOUT_GAP_LABELS`, `CARD_COLUMN_HOSTS`, `EVENT_DATES_VIEW_KEY`, `EVENT_DATES_VIEWS`, `EVENT_DATES_VIEW_LABELS` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 21»).
- `apps/tenants/templatetags/siteui.py::photos_limit` и `gap_class`, `mosaik_big` — описано в карте `docs/codemap-storefront.md` (раздел «Стопка 21»).

### Стопка 23 (FB-33): новые имена (map_drift)

- `apps/core/object_structure.py::text_reads_old_host` (23o3) — одно правило «своя страница `seite:<slug>` читает старый хост» с явным `tenant`: экран без черновика (`aufbau_draft.own_saved`, состояние A — иначе строки кандидата `object_structure.candidate` → `aufbau_draft._body_items`) и общие строки R8 (`site_schema._with_shared_rows`). Замки — `apps/core/tests/test_fb33_s23o3_candidate.py`.

## 7. Замки, эталоны, стенды

Тестов области — около 175 файлов с префиксом `test_fb33_` в `apps/core/tests/` плюс `test_fb27_`;
точный набор по файлу даёт `codemap.py`. Опорные:

| Что стережёт | Файл |
|---|---|
| эталоны окна «до» (пересъёмка `FB33_M3_REGEN=1`, только на верхушке стопки и со свежими `.mo`) | `apps/core/tests/test_fb33_m3_window_before.py`, каталог `apps/core/tests/golden_fb33m3` |
| окно, вкладки, кнопка по умолчанию, без JS | `apps/core/tests/test_fb33_m3_window.py`, `apps/core/tests/test_fb33_e3_wie_nojs.py`, `apps/core/tests/test_fb33_m37_preview.py` |
| черновик: отпечатки, конфликт, отмена | `apps/core/tests/test_fb27_r2_draft.py`, `apps/core/tests/test_fb27_r4_settings.py`, `apps/core/tests/test_fb33_e9_cancel_anchor.py`, `apps/core/tests/test_fb33_stack3_joints.py` |
| один писатель FAQ | `apps/core/tests/test_fb33_m35b_faq_writers.py`, `apps/core/tests/test_fb33_m2b2b_object_faq.py` |
| один писатель полей форм | `apps/core/tests/test_fb33_m2i5_before.py`, `apps/core/tests/test_fb33_m2i5_draft.py` |
| один писатель текстов главной (ast) и эталон | `apps/core/tests/test_s15_m5e1a_home_texts.py`, `apps/core/tests/golden_s15_m5e1a` |
| переводы окна | `apps/core/tests/test_fb33_m35c_block_i18n.py`, `apps/core/tests/test_fb33_m35c_before.py`, `apps/core/tests/golden_fb33m35c`, `apps/core/tests/golden_fb33s16t3` |
| ★-строка, вставка и строки схемы | `apps/core/tests/test_fb33_m5b_page_row.py`, `apps/core/tests/test_fb33_m5c0_insert.py`, `apps/core/tests/test_fb33_m5c1_rows.py` |
| «Inhalt» и реестр источников | `apps/core/tests/test_fb33_m5d2_core.py`, `apps/core/tests/golden_fb33m5d2` |
| Студия не правит структуру; писатели Студии | `apps/core/tests/test_fb27_r8_studio_boundary.py`, `apps/core/tests/test_fb31p6_studio_writers.py`, `apps/core/tests/test_fb33_m6c1_studio.py`, `apps/core/tests/test_fb33_m4b_studio_dupes.py` |
| ссылки Студия → окно | `apps/core/tests/test_fb33_m4_window_links.py`, `apps/core/tests/test_fb33_e2_studio_links.py` |
| библиотека блоков | `apps/core/tests/test_fb33_m2a_block_catalog.py` |
| эта карта | `apps/core/tests/test_area_maps.py` |

Прочие каталоги эталонов рядом: `apps/core/tests/golden_fb33m2i5`, `apps/core/tests/golden_fb33m35b`,
`apps/core/tests/golden_fb33m2b2b`, `apps/core/tests/golden_fb33e3`. Файлы с ручной пересъёмкой
(`REGEN`): кроме названных — `apps/core/tests/test_fb33_m3_2_nojs.py`,
`apps/core/tests/test_fb33_m3_3_nojs.py`. Общие эталоны окна и `static/css/app.css` из параллельного
среза не коммитить.

**Стенды** (Python-Playwright, каркас `scripts/standlib.py`; 1440 и 390, de и ru, с JS и без):
окно — `scripts/fb33_m3_window_stand.py` (тенант — `scripts/text_pages_stand.py`); обход владельца
— `scripts/fb33_m3_9_owner_stand.py` (`--selftest`); схема и строки —
`scripts/fb33_m5c_schema_stand.py`, `scripts/fb33_m5b2_page_row_stand.py`; «Vorschau» —
`scripts/fb33_m37_preview_stand.py`; тексты главной — `scripts/fb33_m5e1b_hometext_stand.py`;
переводы — `scripts/fb33_m35c_i18n_stand.py`; граница Студии — `scripts/studio_boundary_stand.py`;
старый общий — `scripts/aufbau_stand.py`. Гейт перед пушем — `scripts/preflight.py`.

## 8. Ловушки

1. **Новый ключ в `_saved_state`** меняет отпечаток у всех открытых черновиков → ложный конфликт у
   каждого владельца с открытой правкой. Нужен фильтр «ключа нет в черновике» и в
   `_base_fingerprint`, и в `_settle`.
2. **Новая часть черновика мимо `SIDE_PARTS`** — `_settle` сочтёт черновик чистым и выбросит его,
   а «Abbrechen» окна (`apps/core/aufbau_draft.py::_revert`) часть не откатит. Снимок
   (`apps/core/aufbau_draft.py::_snapshot`) у каждой части свой.
3. **Вставка блока между `if "faq"` и его `elif` в `commit`** — переводы вопросов молча перестают
   публиковаться (было, стопка 14). Порядок шагов `commit` — §3.
4. **Конфликт переводов проверять ДО `store_items`**: перестановка и чистка сдвигают сохранённые
   переводы, после записи сверять уже не с чем.
5. **`store_items` с одним хостом вместо всех** стирает переводы блоков остальных страниц —
   `realign_block_overlays` сверяет каждый хост оверлея с переданным набором.
6. **Постоянные номера `q<n>` в черновике** — номер удалённого вопроса достанется новому, ответы
   старых сделок прилипнут к чужому вопросу. В черновике только временные `n<k>`; `q<n>` выдаёт
   `form_spec.put` под блокировкой от сохранённого `next_id`.
7. **`form_spec.put` снимает пустую запись** — «не задано» и «задано пусто» неразличимы; настройка,
   которая действует пустой, должна храниться явным значением (как явное `off` у событийных полей).
8. **Форма объекта на `ModelForm.save()`** пишет все столбцы и затирает свои вопросы FAQ,
   набранные в окне, — писать через `object_faq` после `lock_fresh`.
9. **Блок `faq_ref` с `source=object` — не общий FAQ.** Считать его общим
   (`apps/core/aufbau_draft.py::_is_faq_row`) — окно начнёт править общий список, а удаление блока
   спрячет правку.
10. **Удалённый блок обязан снять свои переводы** (`block_i18n.drop`), иначе конфликт видит ушедшие
    блоки и «Speichern» отказывает без видимой причины.
11. **Форма «＋» или «⋯» с `ref` выбранного блока**: `aufbau_draft.op` выбирает ветку по `ref`, не
    по `op` — вставка уйдёт в правку заголовка или правовой строки. Вставка — полем `after`, без
    `ref`; формы строки — с `zeile=1` (иначе «Abbrechen» окна тихо отменит скрытие).
12. **`overlay` кормит и превью, и окно.** Преобразование «для показа» (вид ушёл типу, оси блока
    сняты) в окне ломает поля — окно зовёт `overlay(scope=False)`.
13. **`page_row_ref` без тенанта** всегда отвечает `__page`; вторая копия правила ★-строки уже была
    находкой ревью — правило одно.
14. **Ключ секции канвы ≠ ref строки схемы.** Точное совпадение ref проверять раньше снятия
    префикса; перевод ключа в адрес — только `studio_settings_url`.
15. **Студия: сервер учится понимать новое ДО шаблона** — иначе открытая старая панель шлёт снятые
    ключи и «Speichern» их стирает. Запись Студии — только `_studio_store`.
16. **`aufbau.js`: окно со скриптами прячет «Übernehmen» и пишет по `change`.** Программное
    заполнение поля без `change` не сохранится; `static/js/aufbau.js::hideApply` прячет ПЕРВУЮ
    `button[value=update]`; авто-применение радио-плиток — только у форм из
    `static/js/aufbau.js::FORMS`; первая кнопка формы не `op=update` → запись в `_DEFAULT_SUBMIT`.
17. **Тег шаблона на своей строке или вынос куска `_bw_*` в партиал** сдвигает пробелы → падают
    байтовые эталоны окна. Пересъёмка — осознанно, со сверкой списка изменившихся случаев.
18. **`aria-hidden` у фокусируемого** (в том числе sr-only «Übernehmen») запрещён замком;
    исключение — невидимая кнопка по умолчанию с `tabindex="-1"`. Высоту целей окна задаёт
    `static/src/app.css`, утилита в шаблоне проигрывает по специфичности.
19. **Блоки хоста по умолчанию** (`apps/core/not_found_page.py::DEFAULT_ROWS`) — с постоянными id и
    без хранимого текста, иначе черновик «меняется» сам при открытии.
20. **Черновик живёт в сессии на кэше.** Очистка Redis, выход или одиннадцатая страница с правками
    молча снимают черновик; `commit` тогда возвращает False — об успехе сообщать нельзя. Старые
    сессии несут ключи `__title` — их переименовывает `apps/core/aufbau_draft.py::_raw`, два снимка
    одного окна сливает `apps/core/aufbau_draft.py::_merge_snapshot` по токену.

Читатель текста блока берёт `apps/core/block_catalog.py::active_data` (запомненные поля другого
вида блока — `INACTIVE_FIELDS`), а не сырое `data`. Журнал находок — `docs/skill-feedback.md`.

### Со стопки 19

- Экран страницы объекта без права на объект — «Nur ansehen» целиком: `apps/core/aufbau_draft.py::may_edit`,
  `apps/core/site_schema_views.py::_read_only_rows` (действия правки сняты у строк; запись и так отказана сервером).
- Параметр `von` принимает только существующую и видимую посетителю страницу:
  `apps/core/site_schema.py::path_page_visible`.
- SEO своей страницы `seite:<slug>` — часть черновика вне копии (`apps/core/aufbau_draft.py::OWN_ONLY_PARTS`);
  остальное про страницы объектов — `docs/codemap-object-structure.md`, таблица «Точки стопки 19».

## 9. Соседние области

| Область | Карта | Граница |
|---|---|---|
| своя структура объекта | `docs/codemap-object-structure.md` | коды `<вид>@<хост>`, ключ сессии `aufbau_own`, ветки `_own_*` в `aufbau_draft`, поле `structure`, перенос; экран и окно общие |
| витрина | `docs/codemap-storefront.md` | рендер блоков, листинги, карточки, `detail_sections`, кэш страниц; редактор отдаёт конфиг, рисует витрина |
| i18n | `docs/codemap-i18n.md` | каталоги `.po`, язык кабинета, оверлеи контента в целом; здесь — только переводы, набранные в окне (`block_i18n`, `labels_i18n`) |
| кабинет | `docs/codemap-cabinet.md` | навигация, права (`view_perms`, `permissions`), шторка, формы объектов (включая вкладку со своими вопросами FAQ) |
| сделки и деньги | `docs/codemap-deals-money.md` | ответы на свои вопросы формы в сделке (`form_answers`), подпись кнопки § 312j — не править |
| склад, портал | `docs/codemap-inventory.md`, `docs/codemap-portal.md` | прямых стыков нет |

Ядро целиком — `docs/codemap-core.md`; единые точки — `docs/project-memory.md` §3.

## 10. Чего в карте нет / что не проверено

- **Студия описана по границе, не изнутри.** `home_builder_view` (около 700 строк) не разобрана по
  веткам: какие ключи конфига пишет каждая вкладка Студии и какие из них пересекаются с окном —
  не перечислено. Шаблон — `templates/tenant/site_home.html`.
- **`site_schema.py` (5 тыс. строк) прочитан по оглавлению и точкам входа.** Не разобраны: виды
  листингов и их доступность (`CATEGORY_VIEW_CHOICES`, `PROMO_PART_CHOICES`), ручной состав
  (`pick_*`), пресеты строк, ширины, `merge_structure` (слияние структуры из формы Студии).
- **`aufbau.js` — по оглавлению функций.** Очередь отправок, реле ошибок, перетаскивание ⠿ и замер
  раскладки не прослежены; контракт событий с `aufbau_preview.js` взят из памяти проекта.
- **Сброс кэша витрины после записи своих вопросов объекта** (запись в схему бизнеса, строка
  `Tenant` не сохраняется) — не прослежен до вызова.
- **Формат оверлеев `i18n.*`** для каждой части (точные пути ключей) — не выписан; пути считают
  `home_texts.tr_path`, `content_pages.seo_tr_path`, `block_i18n`.
- **Потолок размера черновика в сессии** проверяется только у своей структуры
  (`_check_own_size`); у обычной страницы предел — потолки `normalize`. Поведение при очень
  большой сессии не проверено.
- **Экран «Seiten»** (`/dashboard/site/pages/`, свои страницы, вкладка SEO) и библиотека баннеров
  — только как соседние писатели; свои карты им не заведены.
- Замок `test_area_maps.py` сверяет имена и пути, но не смысл: порядок шагов `commit` и порядок
  декораторов сняты чтением кода 2026-12-02, тесты при съёмке не запускались (кроме замка карты).
- Числа («около 175 тестов», «44 места записи `page_blocks`») — на дату съёмки.
