# FB-34.60.1–.5 · «Speisekarte»: основа и первый дизайн ресторана (план шагов, 2026-12-25)

До 25.12 — FB-34.20.1–.5.

Общий план — `docs/fb34-restaurant-code-plan-2026-12-25.md` (утверждён владельцем 2026-12-25 по рекомендациям §8). Макеты —
`docs/design/fb34-restaurant/A-speisekarte/`, описание — `docs/fb34-designs-structures-2026-12-23.md` §7.1. База — `8973d48`.

## 1. Шаг .1 — что проверено чтением
| Вопрос §10 | Ответ |
|---|---|
| что пишет выбор сборки | `sitetemplates.apply_bundle` → `_bundle_config`: Look семьи, оси сборки, затем `design = {look, bundle}` целиком |
| что пишет выбор темы | `apply_look` → `_look_config`: `design = {**design, look}` — `bundle` остаётся |
| откуда `storefront_look` | `apps/core/context.py` из `cfg["design"]["look"]`; превью `?look=`/`?bundle=` и демо-переключатель кладут туда же |
| кто ещё пишет `design` | только `demo_kits.kit_site_config` (мимо `apply_bundle`) |
| проверка | `siteconfig.normalize`: неизвестные `look` и `bundle` отбрасываются |
| другие читатели «Katalog» | `apps/orders/public_views.py`, `apps/promotions/public_views.py` — по `design.look`; не трогаем |

## 2. Шаг .1 — решение
1. Хранение: `site_config["design"]["layout"]`. Пустого ключа нет.
2. Значение объявляет сборка: поле `layout` записи `BUNDLES`. Допустимые значения — из `BUNDLES` (`sitetemplates.layout_keys()`),
   второго списка нет. Проверка в `normalize` рядом с `look`/`bundle`.
3. Пишет одна функция `sitetemplates.design_of(bundle, look=None)`: её зовут `_bundle_config`, превью (`apply_preview_bundle`) и
   демо-кит (два последних передают свою тему — она главнее темы сборки). Сборка без `layout` ключ снимает; выбор «Layout-Vorlage»
   (`apply_template`) — тоже: это другая композиция. Галочка «Startseite neu aufbauen» на устройство не влияет; без неё шапка и
   состав главной — владельца, поэтому страницы устройства обязаны работать с любой шапкой.
4. `apply_look` ключ не трогает, а под устройством не трогает шапку и баннер (`theme_free_axes`); предпросмотр темы — так же.
5. Шаблоны: `storefront_layout`, `<body data-sf-layout="…">`; без ключа атрибута нет — байт в байт.
6. Тема под устройством: поле семьи `layout` — такая тема предлагается только под своим устройством. Темы без поля предлагаются
   всем, кроме `katalog` при заданном устройстве: «Katalog» пока сам включает свои страницы, два устройства смешались бы.
   Одно правило — `sitetemplates.look_fits`; его спрашивают списки тем, `apply_look` (отказ — False, записи нет), предпросмотр и мастер.
7. Свой цвет темы — поле семьи `accent`; строки в `ARCHETYPE_LOOK_ACCENTS` не нужны (там позиционный порядок на 16 типов).
8. «Das ändert sich» называет смену устройства отдельной строкой.
9. Записи `speisekarte` (семья и сборка) — в конец списков.

## 3. Срезы
| Срез | Зависит от | Свои файлы | Общие файлы | Эталоны | Ветка |
|---|---|---|---|---|---|
| FB-34.60.1 | — | `apps/tenants/sitetemplates.py`, `apps/tenants/siteconfig.py`, `apps/core/context.py`, `apps/core/design_page.py`, `apps/core/setup_steps.py`, `apps/core/views.py`, `apps/tenants/demo_kits.py`, `templates/storefront/_base.html` | — | 0 | |
| FB-34.60.2 | FB-34.60.1 | `apps/catalog/food.py`, `apps/catalog/pdf.py`, `apps/tenants/templatetags/siteui.py`, `templates/storefront/_price_list.html`, `templates/storefront/_price_row_labels.html` | `static/css/app.css` | 0 | |
| FB-34.60.3 | FB-34.60.2 | `templates/storefront/sections/_hero.html`, `templates/storefront/menu/_drawer.html`, `apps/booking/public_views.py`, `config/urls_tenant.py`, `+apps/booking/free_tables.py` | `static/css/app.css` | 0 | |
| FB-34.60.4 | FB-34.60.3 | `templates/storefront/booking_slots.html`, `templates/storefront/product_detail.html`, `apps/booking/public_views.py` | `static/css/app.css` | 0 | |
| FB-34.60.5 | FB-34.60.4 | `apps/tenants/demo_kits.py`, `+apps/tenants/demo_gasthaus.py` | — | 0 | |

Эталоны буквы аллергенов (.2) — отдельно, только после слова владельца «эталоны меняй»; число уточняется прогоном.

## 4. Замки шага .1
- сайт без ключа: главная, каталог, товар, корзина — одинаковы до и после (эталоны витрины не меняются; атрибута `data-sf-layout` нет);
- `normalize`: известный ключ живёт, мусор и чужой тип отбрасываются, ключ без `look` и `bundle` живёт;
- смена темы не меняет устройство; смена сборки на обычную снимает его; повторное применение ничего не меняет;
- предпросмотр `?bundle=`, демо-переключатель и демо-кит дают то же устройство, что применение;
- `katalog` под устройством не предлагается и присланный отклоняется; чужая тема устройства тоже;
- панель «Das ändert sich» называет смену устройства; показ панели и «Abbrechen» ничего не пишут.

## 5. Ревью плана (`planner`, 2026-12-25)
HIGH: тема кита и `?look=` не затираются темой сборки; тема под устройством не меняет шапку и баннер; `look_accent` не падает на
семье без строки палитры — внесено в §2 и в замки. MEDIUM: мастер и шаблон — внесено. Отложено:
- вьюхи читают сохранённый конфиг без предпросмотра — `layout_for(request, cfg)` заводится в .2 вместе с первой вьюхой, которой он нужен;
- «вернуть прежний дизайн одной кнопкой» (снимок в историю перед применением) — `docs/roadmap-next-sprints.md`;
- недоделанный дизайн виден в списке сразу: ветку не сводить в `main` до приёмки .5.

## 6. ECC-прогоны
| Шаг | Скиллы до кода | Агенты |
|---|---|---|
| .1 | `sa-storefront`, `sa-block-editor`, `django-tdd` | `planner` (этот план), `django-reviewer`, `silent-failure-hunter` |
| .2–.5 | + `sa-i18n`, `sa-stand`, `accessibility`, `seo` | `django-reviewer`, `a11y-architect`, `database-reviewer` (.3), `seo-specialist` (.5) |
| .12 | — | `django-reviewer` (вместе с .1) |
