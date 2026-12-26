# FB-34.60.6–.7 «Lieferung»: план (2026-12-25)

Макет — `docs/design/fb34-restaurant/B-lieferung/` (утверждён 2026-12-23), описание —
`docs/fb34-designs-structures-2026-12-23.md` §7.2, разведка — `docs/fb34-restaurant-b-recon-2026-12-25.md`,
общие решения — `docs/fb34-restaurant-code-plan-2026-12-25.md` (утверждён 2026-12-25). Без миграций.

## 1. Что рисуем и на чём
Устройство `lieferung` (`design.layout`), тема «Lieferung»: белый и светло-голубой `#e1edf7`, томатный `#c8291d`,
жёлтая корзина `#ffd95a`; Alfa Slab One для заголовков (`alfaslab`) и системный текст.

| Экран | Собираем из | Чего нет в данных — не показываем |
|---|---|---|
| Главная: первый экран | баннер владельца (заголовок, текст, фото кругом) + карточка «Liefern / Selbst abholen» с индексом | часы прибытия («ca. 18:40») — только текст `delivery_time` способа |
| Разделы кругами | секция «Kategorien», готовый вид `circles` | — |
| «Gern bestellt», набор | «Beliebt», `Combo` | — |
| «Hierhin liefern wir», «Selbst abholen» | `shipping.zone_prices`, часы работы | время по зоне, скидка за самовывоз |
| «Bestellen» | листинг разделами, карточки с «+», пакет сбоку и снизу | «ohne Milch» — ждёт юриста |
| Блюдо | варианты «N cm» кольцами, добавки кнопками, сумма на кнопке из `cart_price` | «für zwei» — только если владелец написал в варианте |
| Корзина | действующая `cart.html` в цветах темы | Pfand, «ход заказа» с печью (§6 общего плана) |

## 2. Срезы (после ревью плана, 2026-12-26)
| ID | Что | Файлы (главные) | Замок до кода |
|---|---|---|---|
| .6a | цена зоны: корзина = заказ, письмо, сброс кэша при смене цен доставки | `orders/shipping.py`, `delivery_choice.py`, `shipping_admin.py`, `_fulfillment_choice.html`, `_zone_prices.html`, `cart.html` | `test_fb34_60_zone_price.py` (сделано) |
| .6b | устройство и тема, первый экран с индексом, зоны на главной; счёт зоны — в общий `storefront/_zone_script.html` | `sitetemplates.py`, `context.py`, `lieferung/_start.html`, `_zonen.html` | §3 «Индекс»; второй анонимный запрос главной — из кэша; прочие сайты и «Speisekarte» байт в байт |
| .6c | «Bestellen»: плитки и корзина рядом | `promotions/public_views.py`, `lieferung/bestellen.html`, `orders/bag.py`, `storefront-cart-bag`, `theke/_script.html` | снимок пакета «Theke» до правки = после; `private, no-store`; «+» без JS ведёт на блюдо |
| .7a | блюдо: кольца размеров, добавки, сумма | `lieferung/_gericht.html`, `product_detail.html`, `_buybox.html` | сумма на кнопке = сумма в корзине; нет «cm» — обычные кнопки |
| .7b | корзина, шапка с суммой, панель меню, подвал | `cart.html`, `_header_icons.html`, `menu/_drawer.html` | § 312j: между итогом и кнопкой нет своих блоков |
| .7c | демо «Nonna Pia» (новый кит), 5 языков, приёмка 1440 и 390 | `demo_pizzeria.py`, `demo_kits.py`, `demo_i18n_*`, `scripts/i18n_untranslated.py` | нет пустых разделов; прежние киты без изменений |

Строго подряд: `app.css` и `.po` общие у всех срезов.

**Решено по ревью.** Круглые разделы — готовый вид `circles` («Runde Fotos»), нового вида и среза нет. Шрифт `alfaslab` уже лежит в
`static/fonts`. «Bestellen» — всё меню целиком, то есть `catalog_layout` `preisliste*` + `price_groups_from`, как у карты. «+» — по
образцу `theke/_stepper.html` (ссылка на блюдо + `data-quick-url`), `js-add-form` и `data-tk-form` вместе не ставить: товар ляжет
дважды. Пакет: в `orders/bag.py` реестр оформлений (шаблон, слова, нужен ли слот), ключ — в заголовке `X-Tk-Bag`, пусто и чужое —
«Theke»; у «Lieferung» слот не считаем. Сумма на кнопке — общий скрипт из `theke/_product_form.html`, третьей копии не писать.

## 3. Риски
- **Индекс гостя.** Счёт — в браузере по JSON зон (`window.sfZone.pick`, один на главную и корзину), хранение — `sessionStorage`,
  подстановка — только в пустой `ff-plz` до первого счёта. У поля на главной нет `name`, у формы — `action`; без JS она скрыта, видны
  «ab …» и таблица. Поле заказа `zone_fee_seen` на главную не попадает. Адрес после отказа сервера вернуть из браузера, не из сессии.
- **Способы доставки** — из `delivery_choice.context()["shipping_options"]`: заказы выключены, только самовывоз, курьер без зон, два
  курьера, доставки нет — у каждого случая свой вид; нечего показать — обычный баннер.
- **Предзагрузка фото** первого экрана здесь нужна (у «Speisekarte» выключена) — правило не обобщать.
- **Контраст:** на жёлтой корзине текст тёмный (томатный на жёлтом ≈ 4:1).
- **Пакет «Theke»** общий по коду, но слова свои: шаблон пакета выбирает устройство, а не вьюха с жёстким путём.
- **Кнопка «Tisch reservieren»** здесь вторая: в шапке — корзина с суммой.
- Круглое фото первого экрана — `object-fit`, отдельного поля не заводим.
- Новые виды и темы меняют списки в окнах — эталоны тогда только после слова владельца «эталоны меняй».

## 4. ECC-прогоны
До кода: `sa-storefront`, `sa-deals-money` (.6a, .6c, .7a), `sa-i18n`, `sa-stand`, `accessibility`. Ревью: план — `planner`; .6a — `django-reviewer`
с вопросом о деньгах и `a11y-architect`; .6b — `security-reviewer` (индекс) и `django-reviewer`; .6c, .7a — `django-reviewer`,
`silent-failure-hunter`; .7c — `a11y-architect`, `seo-specialist`. Стенд 1440 и 390, de и ru, с JS и без — каждый срез.
