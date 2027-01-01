# FB-34.60.6 «Lieferung»: разведка до плана (2026-12-25)

По чтению кода после влития `main` `a429dc0`; номера строк — ориентир, искать по именам. Общий план —
`docs/fb34-restaurant-code-plan-2026-12-25.md` §3.2, макет — `docs/fb34-designs-structures-2026-12-23.md` §7.2.

## 1. Дефект: цена доставки по зоне (чинить первым, отдельным коммитом, ревью денег)
- `apps/orders/shipping.py::quote` с индексом знает цену, минимум и порог зоны. Корзина
  (`apps/orders/delivery_choice.py::context` → `_option`) зовёт его **без индекса** и берёт общие
  `free_cents`/`min_cents`; при `restrict_to_zones` показывает `method.fee_cents`. Заказ
  (`delivery_choice.resolve`) берёт цену зоны.
- Пример: общая цена 3,90, зона 42651 — 9,90 (минимум 15, бесплатно от 50). Товаров на 20 €: корзина 23,90,
  заказ 29,90. На 12 €: отказ только при отправке. На 60 €: корзина 63,90, заказ 60,00.
- Тот же партиал `_fulfillment_choice.html` — у покупки по акции и у предложения (`offer.html`);
  Telegram открывает обычную витрину. `headline` (строка шапки) курьера не берёт — дефекта нет.
- Рядом: порог «бесплатно от» корзина сравнивает с суммой после кода, заказ — до скидки; `price_seen` доставку
  не включает; ветка ошибки доставки не возвращает адрес и контакты; `emails/order_created.txt` — без строки
  доставки и с «Bezahlt wird bei der Abholung» для доставки; `/versand/` не пишет минимум и порог зоны.
- Теста «корзина = заказ для зоны» нет — он первый.
- Эталоны корзины (`golden_fb33m2h/cart-*`, `golden_fb32s6`, `golden_fb33m2g`, `golden_fb31p3`) — только самовывоз:
  новую разметку выводить лишь у курьера с зонами, общую строку `<input … data-ship-option>` не менять.

## 2. Индекс гостя
- Не в сессию, не в адрес страницы, не в журнал (сейчас так и есть; отдельного замка нет — написать).
- Главная кэшируется: ответ по индексу сервером в неё не рисовать. Зоны — JSON в странице, счёт в браузере,
  индекс — `sessionStorage`; паритет JS с `quote()` — тест на общей таблице случаев. Без JS — честное «ab» и таблица зон.

## 3. Что уже есть
- «+»: `cards/_add_button.html`. Корзина сбоку и снизу: `apps/orders/bag.py`, `storefront/theke/_bag.html`,
  `_stepper.html`, `_phone_bar.html`, маршрут `storefront-cart-bag` (рисует только шаблон «Theke», тексты про самовывоз).
- Строка корзины и число — `storefront/katalog/_cart_row.html`, `_qty.html`, `_cart_script.html`.
- Круглого вида разделов нет: новый вид — `SECTION_STYLES["categories"]`, `CATEGORY_TILE_ASPECTS`,
  `SECTION_STYLE_LABELS`, `block_views.CATEGORY_VIEWS`, `_category_tile.html`, `_style_thumb.html`.

## 4. Куда добавить устройство `lieferung`
- `sitetemplates.py`: `LOOK_FAMILIES`, `COMPOSITIONS`, `BUNDLES` — в конец; `layout_keys`/`layout_of`/`normalize`/
  `data-sf-layout` подхватят сами.
- Сравнения `== "speisekarte"` сами не сработают: `core/context.py` (предзагрузка фото, кнопка шапки),
  `promotions/public_views.py`, `booking/public_views.py`, `_hero.html`, `_products.html`, `menu/_drawer.html`,
  `product_detail.html`. Вьюхам, где устройство меняет страницу, — `layout_config`; `cart_view` его не зовёт.
- CSS — до блока `M21.10`, сразу с парой `.dark`; шаблоны `storefront/lieferung/`; `.po` ×5; свой демо-кит.

## 5. Замки, которые заденет
`test_fb33_m6b1_readers.py`, `test_fb33_m2c4_no_hero_widget.py`, `test_sell_gate.py` (имена `book`, `create_order`,
`purchase`), `test_fb33_m2i34_form_spec.py`, `test_form_a11y.py`, `test_control_names.py`, `test_fb33_s28a_csp_nonce.py`,
`test_fb33_s28d_contrast.py`, `test_looks.py`, `test_bundles.py`, `test_fb34_20_layout.py`, `test_fb33_m2h_before.py`
(§ 312j: между итогом и кнопкой своих блоков нет); при новом виде разделов — `test_fb32_home_categories_golden.py`,
`test_fb32_s5a_category_views.py`, `test_lb4c_*`, `test_cblocks.py`.
