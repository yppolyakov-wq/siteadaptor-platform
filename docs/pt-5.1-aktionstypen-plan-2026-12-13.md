# PT-5.1 — экран «Aktionstypen»: «Standard» и «Wie im Design» (план, 2026-12-13)

**ID:** PT-5.1 — углубление PT-5 (экран `/promotions/typen/`, семейство PT, `pt-promo-types-plan-2026-09-11.md`).
Закрывает пункты roadmap `S23w-type-screen-standard` (ревью 23w MEDIUM-2) и `S23w-type-screen-word`
(ревью 23w, database MEDIUM-1). Решение владельца: отдельной задачей — **канвас → утверждение → код**.
Этот документ — этап «канвас»; кода приложения в нём нет.

Канвас: `docs/design/aktionstypen-2026-12-13/aktionstypen.html` (три варианта, 1440 и 390).

## 1. Что сейчас не так

Экран: `apps/promotions/views.py::_promo_type_rows` (строки), `promo_type_save` (запись),
шаблон `templates/promotions/promo_type_list.html`, общий пикер `templates/tenant/_cardform_picker.html`
с `items=card_forms.forms_for(PROMO)`.

1. **Тип с `card: "standard"` не отмечает ни одной плитки** (`S23w-type-screen-standard`). Сентинел
   `card_forms.STANDARD` попадает в `promo_groups[тип].card` охватом «Den ganzen Typ» из окна блока (23w,
   решение №19 «тип хранит Standard»). В `forms_for(PROMO)` ключа `standard` нет → `aria-pressed` у всех
   плиток `false`, сводка «Kartenform: —» (`card_labels.get("standard")` → `""`). Значение не теряется —
   скрытое поле шлёт его обратно (замок `test_type_screen_save_keeps_standard_and_reset_drops_it`), но
   владелец не видит, что выбрано, и не может выбрать «Standard» сам.
2. **Одно слово — два смысла** (`S23w-type-screen-word`). Плитка экрана с ключом `""` подписана реестром
   «Standard», а значит «как в Design» (`public_views._type_output`: `settings.card or site_defaults.promo_card`).
   В окне блока «Standard» — базовая форма платформы мимо Design (`card_forms.resolve`), а наследование —
   отдельная плитка «Wie im Design (X)» (`block_card.pick`). Владелец, у которого в Design стоит «Coupon»,
   жмёт на экране типов «Standard» и получает купон.
3. Подсказка под кнопкой «Leer = wie auf der Aktionsseite insgesamt.» говорит о раскладке и не объясняет
   карточку; источника наследования (Design) экран не называет и ссылки туда не даёт.

## 2. Цель (рендер, без смены хранения)

Экран говорит теми же словами, что окно блока: первая плитка — «Wie im Design (X)» (пустой ключ,
наследование, X — действующая форма из `site_defaults.promo_card`), вторая — «Standard» (`standard`, базовая
форма), дальше формы реестра. Тип с `standard` отмечает «Standard», сводка — «Kartenform: Standard»;
тип без своей — «Kartenform: Wie im Design (X)».

Хранение, FSM, URL, вьюхи-маршруты, `nav_registry` не трогаются. `promo_type_save` уже пишет `card:<ключ>`
как пришло, `normalize_promo_groups` уже принимает `standard` — изменение записи не нужно (проверить замком).

## 3. Точки изменения (по варианту A/B; C — §5)

| Файл | Что | Примечание |
|---|---|---|
| `apps/promotions/views.py::promo_type_list`, `_promo_type_rows` | `items` экрана: `("", "Wie im Design (X)", …)`, `("standard", "Standard", hint "")`, затем `forms_for(PROMO)` без `""`; `row.card_label` по этому списку | X — `card_forms.label_for(site_defaults.promo_card, PROMO)`; один расчёт на запрос, не на строку |
| `templates/promotions/promo_type_list.html` | сводка; строка наследования под пикером (вариант B); текст подсказки | — |
| `templates/tenant/_cardform_picker.html` | **не меняется** (общий с Design: там `""` и есть базовая форма) | — |
| `templates/tenant/_cardform_thumb.html` | мини-макет для ключа `standard` = макет `""` | одна ветка `{% if key == "standard" %}` или нормализация ключа во вьюхе |
| `apps/core/card_forms.py` | **предпочтительно не трогать**; если нужна общая функция «плитки с наследованием» для экрана и окна — только после согласования (единая точка — `block_card.pick` для окна) | не плодить второй список форм |
| `locale/*/django.po` | «Wie im Design (%(label)s)» уже есть в окне (23w) — переиспользовать msgid; новые строки — только по варианту B («Ändern im Design») | 5 языков |

## 4. Замки (до кода, красными)

1. Тип с `card: "standard"` → плитка `data-cf-key="standard"` `aria-pressed="true"`, сводка «Kartenform: Standard».
2. Тип без `card` → отмечена плитка `""`, её подпись «Wie im Design (X)», X — из `site_defaults.promo_card`
   (Design = `coupon` → «Wie im Design (Coupon)»); при пустом Design — «Wie im Design (Standard)».
3. На экране типов ни одна плитка с ключом `""` не подписана голым «Standard» (слово — только у `standard`).
4. POST `card:<тип>=standard` сохраняет `standard`; `card:<тип>=` снимает ключ (уже есть —
   `test_type_screen_save_keeps_standard_and_reset_drops_it`, оставить).
5. Экран Design (`sd_promo_card`) не изменился: плитка `""` там по-прежнему «Standard» (замок от утечки в общий пикер).
6. Вариант B: ссылка «im Design ändern» ведёт на `page_settings.design_url("promo_card_form")`.
7. Эталоны: `promo_type_list` в golden-наборах — прогноз через `scripts/codemap.py --plan` до кода.

## 5. Варианты (канвас)

- **A. Как в окне блока.** Плитки: «Wie im Design (X)» · «Standard» · формы. Сводка свёрнутого типа —
  подпись отмеченной плитки. Меньше всего кода, одно слово = один смысл везде.
- **B. A + строка наследования (рекомендация).** То же, плюс под пикером строка «Wie im Design: Coupon ·
  im Design ändern →» (как `data-schema-card-inherit` в окне), подсказка под Save — про оба смысла
  пустого («Leer = wie im Design bzw. auf der Aktionsseite»). Видно, откуда берётся форма, и куда идти менять.
- **C. Переключатель «Wie im Design / Eigene Form».** Сегмент сверху; плитки (включая «Standard») показываются
  только при «Eigene Form». Чище для новичка, но второй элемент управления, которого нет в окне блока
  (два разных интерфейса для одной оси), нужен JS-показ/скрытие и без-JS-фолбэк; больше замков.

## 6. ECC-прогоны (для этапа кода)

| Шаг | Что |
|---|---|
| до кода | скиллы `sa-cabinet-screen`, `sa-block-editor` (окно блока, плитки «Karte»), `sa-i18n`, `sa-stand`; `docs/pitfalls.md` §3 |
| план | ревью плана по `docs/review-checklist.md` (без агента — правка рендера) |
| после кода | `django-reviewer` (всегда); `a11y-architect` — подписи плиток, `aria-pressed`, строка наследования (`aria-describedby`) |
| приёмка | стенд на `scripts/standlib.py`: 1440/390 × de/ru × JS/без JS — экран типов с типом `standard`, без карточки и с своей формой |
| не нужны | `security-reviewer` (ввода и прав не добавляется), `database-reviewer` (миграций нет), `silent-failure-hunter` |

## 7. Решения владельца (2026-12-13)

1. **Вариант B.** Плитки «Wie im Design (X)» · «Standard» · формы реестра + строка под пикером
   «Wie im Design: X · im Design ändern →»; ссылка — `page_settings.design_url("promo_card_form")`.
2. Сводка свёрнутого типа при наследовании — «Kartenform: Wie im Design (Coupon)».
3. Подсказка под «Speichern» — «Leer = wie im Design (Kartenform) bzw. wie auf der Aktionsseite (Raster).»
4. Вариант C не выбран.

Рамка: только рендер — хранение, `promo_type_save`, URL, FSM, `nav_registry` не трогаются; общий
`_cardform_picker.html` не меняется (экран Design не задет); миграций нет. Мини-макет плитки «Wie im
Design (X)» — макет действующей формы X (обёртка `thumb` экрана типов, как в окне блока; общий
`_cardform_thumb.html` не меняется).
