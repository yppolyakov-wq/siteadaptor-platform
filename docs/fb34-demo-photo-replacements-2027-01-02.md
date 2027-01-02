# FB-34 · Замены для демо-фото без известного источника (2027-01-02)

Список для решения владельца. **Ни один файл и ни одна ссылка в демо не изменены**; `food-box` не рассматривался.

Откуда брали: фото, которые уже лежат в `static/demo/photos/` и имеют запись в `SOURCES.md` (CC0 или общественное
достояние), рисунки `scripts/gen_demo_garments.py` и находки в Wikimedia Commons. Картинки нейросети
не брали — решение владельца (`project-memory.md`, раздел AMP). Каждая пара просмотрена глазами; по составу демо-китов и адресам источников
проверено, что замена не повторяет фото того же демо.

| Итог | Файлов |
|---|---|
| Источник нашёлся, менять не нужно | 1 |
| Есть фото из проекта | 17 |
| Есть фото из Wikimedia Commons | 1 |
| Есть только рисунок (вид станет проще) | 5 |
| Нет замены | 55 |
| **Всего** | **79** |

Все пары картинками: «было» слева, «стало» справа — `docs/design/fb34-width/foto-ersatz.webp`.

## Источник нашёлся

`ol-w-skirt` (`outlet`) — это другая обрезка кадра `shop-atelier-mode`: совпали 245 точек, вид тот же.
https://stocksnap.io/photo/fashion-clothes-ZN97ZIF3ZU — CC0 1.0 (stocksnap, автор: Hannah Morgan). Достаточно записать источник. Сам кадр — вешалки с одеждой, плиссированной юбки на нём нет.

## Фото из проекта

| Старый файл | Демо | Замена | Чем отличается | Автор | Лицензия | Ссылка |
|---|---|---|---|---|---|---|
| `bademantel-morgen-waffel` | `online_shop`, `home_shop` | `ol-w-bathrobe` | два сложенных махровых халата на кровати; старый — на человеке | не указан | CC0 1.0 | https://www.rawpixel.com/image/6070620/free-public-domain-cc0-photo |
| `bettwaesche-halm-leinen` | `online_shop`, `home_shop` | `hotel-bed` | застеленная кровать в комнате; постель видна, но мельче | Travel Adventures | CC0 1.0 | https://stocksnap.io/photo/hotel-bed-XVTMPEYKEE |
| `blog-ersatzteile-werkbank` | `online_shop` | `handyman-tools` | верстак с деталями вместо молотка | U.S. Air Force photo by Senior Airman Greydon Furstenau | public domain (работа ведомства США) | https://commons.wikimedia.org/wiki/File:Global_Readiness_Starts_Here-_Incirlik_Maintainers_Train_for_Aircraft_Recovery_in_Contested_Environments_(9197247).jpg |
| `chukka-heide` | `online_shop` | `ol-boots-chelsea` | рыжие кожаные ботинки на шнурках; рядом галстук и камера | Markus Spiske | CC0 1.0 | https://stocksnap.io/photo/leather-shoes-DC246EC89C |
| `espressotasse-klein-paar` | `online_shop`, `home_shop`, `coffee_shop` | `cappuccino` | белая чашка на блюдце, но с капучино | Hello Goodbye | CC0 1.0 | https://stocksnap.io/photo/coffee-cappuccino-UXO5P8KFS5 |
| `handfilter-kegel-keramik` | `online_shop`, `home_shop`, `coffee_shop` | `ol-filter-coffee` | стеклянный фильтр-кофейник, кадр тёмный; самого керамического конуса нет | не указан | CC0 1.0 | https://www.rawpixel.com/image/3283223/free-photo-image-coffee-maker-banister |
| `haus-shoes-derby` | `fashion_house` | `ol-sub-stiefel` | рыжие туфли на шнурках вместо чёрных, тот же ракурс | не указан | CC0 1.0 | https://www.rawpixel.com/image/3284270/free-photo-image-shoe-man-apparel-beauty |
| `kaffee-abendrot-entkoffeiniert` | `online_shop`, `sg_roesterei_bergbohne`, `home_shop`, `coffee_shop` | `markt-kaffee-aktion` | зёрна россыпью и чашка на дереве | не указан | CC0 1.0 | https://www.rawpixel.com/image/5902433/photo-image-public-domain-wooden-coffee |
| `kaffee-werkbank-espresso` | `online_shop`, `sg_roesterei_bergbohne`, `home_shop`, `coffee_shop` | `markt-kaffee` | холдер с молотым кофе на зёрнах | не указан | CC0 1.0 | https://www.rawpixel.com/image/6023348/photo-image-background-public-domain-coffee |
| `muetze-birke` | `online_shop`, `lookbook_boutique` | `ol-w-hat` | вязаная шапка с помпоном на человеке, лица не видно | не указан | CC0 1.0 | https://www.rawpixel.com/image/5923445/photo-image-background-face-design |
| `ol-cat-schuhe` | `outlet` | `bereich-sneaker` | белые кеды на светлом фоне, без знака марки | Kristin Hardwick | CC0 1.0 | https://stocksnap.io/photo/sneakers-shoes-U20YIXFQBC |
| `ol-shoes-derby` | `outlet` | `bereich-halbschuhe` | светло-коричневые туфли рядом со стопкой рубашек | Terje Sollie | CC0 1.0 | https://stocksnap.io/photo/fashion-clothes-3WTQ3M15W8 |
| `teekanne-bauch-steinzeug` | `online_shop`, `sg_pfannenwerk`, `home_shop`, `coffee_shop` | `tea-ceremony` | тёмный глиняный чайник с пиалами | не указан | CC0 1.0 | https://www.rawpixel.com/image/6031383/photo-image-public-domain-free-chinese |
| `teller-tief-suppe` | `online_shop`, `home_shop` | `minestrone-soup` | глубокая тарелка с овощным супом | не указан | CC0 1.0 | https://www.rawpixel.com/image/5959856/free-public-domain-cc0-photo |
| `trailschuh-geroell` | `online_shop` | `ol-boots-hiking` | походные ботинки на камнях | не указан | CC0 1.0 | https://www.rawpixel.com/image/6023251/photo-image-public-domain-nature-person |
| `winterstiefel-firn` | `online_shop` | `ol-boots-winter` | зимние ботинки того же фасона, на дощатом настиле | не указан | CC0 1.0 | https://www.rawpixel.com/image/3284437/free-photo-image-apparel-bean-boots-bokeh |
| `wochenplaner-kante-a5` | `online_shop`, `home_shop` | `journal-book` | раскрытый блокнот с ручкой на тёмном столе | Negative Space | CC0 1.0 | https://stocksnap.io/photo/office-work-13UNSPJHCZ |

Слабее остальных: `blog-ersatzteile-werkbank`, `handfilter-kegel-keramik`, `espressotasse-klein-paar`,
`bettwaesche-halm-leinen` — тема та же, предмет другой или мелкий.

## Wikimedia Commons

Лицензия сверена на странице каждого файла. Поиск остановлен на 6 именах из 79: сервер почти на каждый запрос просил
подождать. Для `armband-gischt`, `armband-ufer`, `backpack-office`, `bartoel-kiefer-flakon` там подходящего не нашлось.

| Старый файл | Демо | Новое фото | Автор | Лицензия | Ссылка |
|---|---|---|---|---|---|
| `armreif-moos` | `online_shop`, `sg_funkenflug` | открытый серебряный браслет; подходит к описанию товара («Offener Armreif») | не указан; передано музеем Metropolitan Museum of Art | CC0 1.0 | https://commons.wikimedia.org/wiki/File:Bangle_MET_26.7.1470_EGDP010557.jpg |
| `bademantel-morgen-waffel` (запасной) | `online_shop`, `home_shop` | белый халат на вешалке; видны бирка гостиницы и дата съёмки, нужна обрезка — поэтому первым назван `ol-w-bathrobe` | JohnLEE Brothers | CC0 1.0 | <https://commons.wikimedia.org/wiki/File:MC_%E6%BE%B3%E9%96%80_Macau_Cotai_%E4%B8%8A%E8%92%B2%E4%BA%AC_Grand_Lisboa_Palace_%E9%85%92%E5%BA%97_hotel_bath_room_%E7%99%BD%E8%89%B2%E6%B5%B4%E8%A2%8D_white_bathrobe_November_2024_R12S_01.jpg> |

## Только рисунок

Рисует программа проекта, вопроса о правах нет. Рядом с фотографиями рисунок заметен, вид принятых дизайнов изменится.

| Старый файл | Демо | Рисунок |
|---|---|---|
| `cardigan-moor-grobstrick` | `online_shop`, `fashion_house` | `mode-strickjacke-kapitaen-grau` |
| `guertel-tau` | `online_shop`, `sg_riemenwerk`, `leather_workshop` | `mode-lederguertel-werft` |
| `hose-anker-chino` | `online_shop`, `fashion_house` | `mode-chino-deich` |
| `ol-m-chinos` | `outlet` | `mode-chino-deich` |
| `schal-zeder` | `online_shop`, `fashion_house`, `lookbook_boutique` | `mode-wollschal-nordwind` |

## Нет замены

Третья колонка — что есть частично; в итог это не засчитано.

| Старый файл | Демо | Примечание |
|---|---|---|
| `armband-gischt` | `online_shop`, `sg_funkenflug`, `lookbook_boutique` |  |
| `armband-ufer` | `online_shop`, `sg_funkenflug`, `lookbook_boutique` |  |
| `backpack-office` | `online_shop`, `sg_riemenwerk` |  |
| `bartoel-kiefer-flakon` | `online_shop`, `sg_schaumkrone`, `home_shop` |  |
| `besteck-gerade-edelstahl` | `online_shop`, `sg_pfannenwerk`, `home_shop` |  |
| `braeter-sonntag-emaille` | `online_shop`, `sg_pfannenwerk`, `home_shop` |  |
| `brille-licht` | `online_shop`, `sg_scharfblick` |  |
| `campingbesteck-falt-titan` | `online_shop` |  |
| `campinglampe-docht-laterne` | `online_shop`, `sg_gluehfaden` |  |
| `creolen-ebbe` | `online_shop`, `lookbook_boutique` |  |
| `derby-kanzlei` | `online_shop` | тот же кадр, что `ol-shoes-derby`; обе пары туфель из проекта в этом демо уже стоят |
| `duft-nordwind-flakon` | `online_shop`, `home_shop` |  |
| `fineliner-linie-set` | `online_shop`, `sg_papierflieger`, `home_shop` |  |
| `fueller-halm-kolben` | `online_shop`, `home_shop` |  |
| `geschirrtuch-streifen-set` | `online_shop`, `home_shop` |  |
| `handtuch-frottee-hand` | `online_shop`, `home_shop` |  |
| `heftchen-dreier-a6` | `online_shop`, `home_shop` |  |
| `kaffee-coldbrew-flasche` | `online_shop`, `sg_roesterei_bergbohne`, `home_shop` |  |
| `kakao-winter-raspel` | `online_shop`, `home_shop` |  |
| `kette-kiesel` | `online_shop`, `sg_funkenflug` |  |
| `keycase-leather` | `online_shop`, `sg_riemenwerk` |  |
| `koerperbuerste-trocken-sisal` | `online_shop`, `home_shop` |  |
| `koerperlotion-leinen-flasche` | `online_shop`, `sg_schaumkrone`, `home_shop` |  |
| `lippenbalsam-winter-dose` | `online_shop`, `home_shop` |  |
| `messer-kante-koch` | `online_shop`, `sg_pfannenwerk`, `home_shop` |  |
| `ohrhaenger-farn` | `online_shop`, `sg_funkenflug`, `lookbook_boutique` |  |
| `ol-keychain` | `outlet` |  |
| `ol-mini-pc` | `outlet` |  |
| `ol-screen-glass` | `outlet` |  |
| `ol-sub-sportbekleidung` | `outlet` | на снимке видно лицо — менять в первую очередь |
| `ol-ultrabook` | `outlet` |  |
| `ordner-ruecken-paar` | `online_shop`, `home_shop` |  |
| `packsack-ordnung-set` | `online_shop` |  |
| `picknickdecke-wiese-rolle` | `online_shop` |  |
| `postkarten-kueste-set` | `online_shop`, `sg_schleifchen`, `home_shop` |  |
| `radierer-spitzer-paar` | `online_shop`, `sg_federkiel`, `home_shop` |  |
| `raumduft-nordhang-diffusor` | `online_shop`, `home_shop` |  |
| `ring-firn` | `online_shop`, `sg_funkenflug`, `lookbook_boutique` |  |
| `rucksack-grat-wandern` | `online_shop` |  |
| `schale-mulde-set` | `online_shop`, `home_shop` |  |
| `schlafsack-nacht-mumie` | `online_shop` |  |
| `schokolade-weide-milch` | `online_shop`, `home_shop`, `coffee_shop` |  |
| `seife-kohle-minze` | `online_shop`, `sg_schaumkrone`, `home_shop` |  |
| `shampoo-regen-fest` | `online_shop`, `sg_schaumkrone`, `home_shop` |  |
| `suitcase-cabin` | `online_shop` |  |
| `tee-feldrand-kraeuter` | `online_shop`, `sg_lindenbluete`, `home_shop`, `coffee_shop` |  |
| `tee-nebel-sencha` | `online_shop`, `sg_roesterei_bergbohne`, `home_shop`, `coffee_shop`, `sushi_delivery` |  |
| `tee-ofenwaerme-rooibos` | `online_shop`, `home_shop`, `coffee_shop` |  |
| `tee-zweite-ernte-darjeeling` | `online_shop`, `home_shop`, `coffee_shop` |  |
| `tischleuchte-knick-stahl` | `online_shop`, `sg_gluehfaden`, `home_shop` |  |
| `vase-halm-glas` | `online_shop`, `home_shop` |  |
| `wanderstoecke-schritt-paar` | `online_shop` |  |
| `wandkalender-jahr-bogen` | `online_shop`, `home_shop` |  |
| `weinglas-stiel-paar` | `restaurant`, `online_shop`, `home_shop` | `red-wine` подошло бы в `online_shop` и `home_shop`, в `restaurant` оно уже стоит |
| `zelt-zwei-kuppel` | `online_shop` | единственная палатка в проекте уже стоит в этом демо |
