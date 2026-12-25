# FB-34.20–34.26 — код дизайна пекарни A «Theke» (план, 2026-12-24)

Макеты — `docs/design/fb34-bakery-cafe/A-theke/` (утверждены 2026-12-23). План — агент `planner`, сверено с кодом. Порядок работы — `CLAUDE.md` §5.
Правило: сайты без этого дизайна не меняются ни на байт; новых экранов кабинета, видов баннера, форм карточки и блоков нет, поэтому эталоны
и `GUARD_DIGEST` не нужны. Ветка look — `{% if storefront_look == 'theke' %}` в строку, шаблоны — `templates/storefront/theke/`.

## 1. Где живёт выбранный день и час
Сессия, ключ `pickup_choice` (ISO окна); пишет только POST `warenkorb/zeit/`. Непустая сессия сама уводит страницу мимо общего кэша; гость без
выбора видит общую нейтральную страницу. GET в сессию не пишет, просроченное читается как «нет выбора». Выбор — удобство, не бронь: место занимает
`create_order`, сервер верит только полю `pickup_slot` формы. Окно заняли — «voll» и ближайшие свободные; товар не пекут — строка остаётся с
«wieder am …». Окна у магазина выключены — дизайн работает без выбора дня.

## 2. Срезы
| ID | Что | Файлы | Замки | Миграции |
|---|---|---|---|---|
| .20 | день и час до товара (сервер) | `orders/pickup_choice.py`, `catalog/day_range.py`, `pickup_slots.slots_for(with_full=)`, `preorder.order_until`, адрес | `test_fb34_pickup_choice.py`, `test_fb34_day_range.py` | нет |
| .21 | пакет «Ihre Tüte» и счётчик; дизайн известен `normalize`, в галерее его нет (`PREPARED_FAMILIES`) | `orders/bag.py`, фрагмент `warenkorb/tuete/`, `theke/{_row,_stepper,_bag,_phone_bar,_script}.html` | `test_fb34_theke_bag.py`: сумма пакета = сумма корзины | нет |
| .22 | главная и вся витрина на выбранный день | `catalog/theke_page.py`, `theke/{_home,_listing,_day_picker}.html` | `test_fb34_theke_home.py`, `test_fb34_theke_list.py` | нет |
| .23 | страница хлеба: половина/целый и нарезка плитками, «Bestellen bis» | `theke/{_product,_variants,_facts}.html` | `test_fb34_theke_product.py` | нет |
| .24 | оформление и подтверждение | `theke/{_slot_tiles,_checkout_bag,_confirmation}.html` | `test_fb34_theke_checkout.py` | нет |
| .25 | короткий номер выдачи | `Order.pickup_number`, выдача под блокировкой на день; письмо, PDF, карточка, список, поиск | `test_fb34_pickup_number.py` | `orders/0035` (сверить) |
| .26 | галерея, меню, демо | `LOOK_FAMILIES`, `BUNDLES`, `theke/_menu_day.html`, демо, стенд | `test_fb34_theke_design.py`; числа в `test_looks.py`, `test_bundles.py` | нет |

Деньги: пакет считают те же `_cart_rows` и `_cart_lines`, второй арифметики нет.

## 3. Решения
**Приняты по рекомендации (владелец может изменить):** текст — системный шрифт, заголовки Archivo Black; «Bis Samstag!» без имени (страница открыта по
коду); отмены клиентом не обещаем — телефон магазина; €/kg у каждой позиции с весом; пустые аллергены — «Angaben bitte im Laden erfragen»;
на телефоне закреплённая кнопка ведёт к пакету, «Zahlungspflichtig bestellen» — только рядом с составом и суммой (§ 312j BGB); название в галерее — «Tüte»
(«Theke» есть у мясной); короткий номер — свой счёт на день.

**Ждут владельца:** «Heute ausverkauft» сейчас запрещает заказ и на другой день (`orders/services.py::_reserve_stock`) — рекомендация: запрет только на
сегодняшнюю выдачу, но это меняет все сайты; до ответа такой товар закрыт на любой день.

**К юристу:** €/kg у штучных булочек; злак и орех поимённо (LMIV) — в справочнике `catalog/food.py` они обобщены; текст «пакета спасения» и исключение
из отзыва; «Bäckermeister» — только если правда.

**Отложено:** «jeden Samstag», «wie letzten Samstag», изменить/отменить клиентом, напоминание, календарь, графическая полоса хранения, срок
«накануне до 18 Uhr». Элемента, которого нет, на сайте не показываем.

## 4. Пересечение с «Katalog»
Логика — в новых модулях, во вьюхах один вызов; общие реестры — только в .26; `app.css` и `.po` при конфликте пересобирать.

## 5. ECC-прогоны
| Срез | Ревью | Браузер |
|---|---|---|
| .20 | django, security, database | — |
| .21 | django, security, silent-failure | «+»/«−», две вкладки, без JS |
| .22 | django, database, a11y | 1600/1440/390, два гостя при TTL > 0 |
| .23 | django, a11y | варианты, нарезка, сумма на кнопке |
| .24 | django, security, silent-failure, a11y | два гостя на последнее окно |
| .25 | django, database, silent-failure | номер в кабинете |
| .26 | django, a11y | меню, смена дизайна туда и обратно |

Скиллы до кода: `sa-increment`, `sa-storefront`, `sa-i18n`; `sa-deals-money` — .20, .21, .24, .25; `database-migrations` — .25; `sa-stand` — .21–.26.
