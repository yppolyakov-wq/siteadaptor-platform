"""Конструктор витрины v1 (Track C2): схема и нормализация Tenant.site_config.

Главная витрины собирается из готовых секций; владелец управляет порядком,
видимостью и текстами hero/about в кабинете («Site»). Это сознательно НЕ
drag-and-drop конструктор страниц (vision Модуль 20, Phase 3+) — настройка
блоков поверх фиксированных шаблонов.

site_config = {
    "sections": [{"key": "promotions", "enabled": true}, ...],  # в порядке показа
    "hero_title": "...", "hero_text": "...",
    "about_title": "...", "about_text": "...",
    "onboarding": {...},  # состояние Onboarding-Wizard (D0c, apps.tenants.onboarding)
}
"""

import logging
import re
import time
import unicodedata
import uuid
from functools import cache

from django.core.signals import setting_changed
from django.utils.translation import gettext_lazy as _

from apps.catalog.category_styles import VALID_PAGE_STYLES as _CATEGORY_PAGE_STYLES
from apps.catalog.category_styles import VALID_ROOT_STYLES as _ROOT_PAGE_STYLES
from apps.catalog.option_styles import VARIANT_STYLE_KEYS as _CATALOG_VARIANT_STYLE_KEYS
from apps.core import (
    card_forms,
    detail_sections,
    faq_content,
    faq_views,
    home_texts,
    object_structure,
)
from apps.promotions.group_styles import VALID_GROUP_STYLES as _GROUP_PAGE_STYLES
from apps.promotions.group_styles import VALID_PROMO_PAGE_STYLES as _PROMO_PAGE_STYLES
from apps.promotions.group_styles import (
    VALID_PROMOTION_DETAIL_STYLES as _PROMO_DETAIL_STYLES,
)

# O-2: допустимые значения дефолтного вида выбора вариантов. Берём ИЗ реестра
# каталога (option_styles тянет только gettext — моделей не грузит), чтобы
# список не разъехался с витриной и кабинетом. "" отбрасываем: это дефолт,
# в конфиге он не материализуется (golden целы).
_VARIANT_STYLE_KEYS = tuple(k for k in _CATALOG_VARIANT_STYLE_KEYS if k)

# DL-20: то же для шаблона страницы категории — источник один, реестр каталога.
_CATEGORY_PAGE_STYLE_KEYS = tuple(k for k in _CATEGORY_PAGE_STYLES if k)
_GROUP_PAGE_STYLE_KEYS = tuple(k for k in _GROUP_PAGE_STYLES if k)
# STU-15a: шаблон страницы ОДНОЙ акции — тот же приём (реестр акций, "" отбрасываем).
_PROMO_DETAIL_STYLE_KEYS = tuple(k for k in _PROMO_DETAIL_STYLES if k)

# (key, подпись для кабинета, включена ли по умолчанию)
SECTIONS = [
    ("hero", _("Welcome banner"), False),
    # A.3 (T-B): тонкая «полоса доверия» под hero — иконка+подпись (Versand/Widerruf/
    # sichere Zahlung/Meisterbetrieb…). Выкл по умолчанию; показываем при наличии пунктов.
    ("usp_bar", _("Trust bar"), False),
    # FD-2: CTA-полоса Finder («вопросы → 3 предложения») — первый вопрос чипами.
    # ОПЦИЯ (решение владельца 2026-07-18): выкл по умолчанию; рендер дополнительно
    # гейтится finder.enabled (голден-регенерация 2026-07-18 — см. build-log).
    ("finder", _("Finder"), False),
    # H2: быстрый поиск размещения по датам (для отелей/пансионов). По умолчанию
    # выкл — показывается, только если включён и активен модуль stays.
    ("stay_search", _("Booking search (stays)"), False),
    # Карточки номеров прямо на главной (для отелей/пансионов). По умолчанию
    # выкл — показывается, только если включён и активен модуль stays.
    ("stay_rooms", _("Rooms (stays)"), False),
    # A3: блок «Leistungen & Preise» — услуги с ценой/длительностью (primary item
    # архетипа booking). Выкл по умолчанию — показываем при активном модуле booking
    # и наличии услуг (Service). Карточка ведёт к выбору времени.
    ("services", _("Services & prices"), False),
    ("promotions", _("Current offers"), True),
    # M20U-2: сетка категорий каталога (товары). Выкл по умолчанию — показываем,
    # только если включена и есть активные категории.
    ("categories", _("Categories"), False),
    ("products", _("Products"), True),
    # M20U-2: ближайшие мероприятия/ретриты (primary items архетипа events).
    # Выкл по умолчанию; показываем при активном модуле events и наличии событий.
    ("events", _("Events"), False),
    # MT-F1: тур-продукты (мото/квадро-туры). Главный товар тур-оператора жил
    # только на /touren/, поэтому его главная выглядела пустой. Выкл по
    # умолчанию; рендер дополнительно гейтится модулем events И наличием
    # опубликованных туров. ⚠️ Осознанная регенерация golden (новая известная
    # секция дописывается normalize'ом — прецедент FD-2/DS-3b).
    ("tours", _("Tours"), False),
    # S2: сетка тизеров активных архетипов («Наши разделы / Unsere Bereiche»).
    # По умолчанию выкл — легаси-витрины не затронуты; включают в кабинете/демо.
    # HF-1 (фидбэк владельца 2026-07-31, п. 14): лента новостей/блога на главной.
    # Выкл по умолчанию; рендер дополнительно гейтится активным модулем blog и
    # наличием опубликованных постов — пустой секции не появится.
    ("blog", _("News"), False),
    ("archetypes", _("Our offerings"), False),
    ("about", _("About us"), False),
    # P4: «как мы работаем» (шаги) и команда — по умолчанию выключены.
    ("process", _("How it works"), False),
    ("team", _("Team"), False),
    # M20 ⑤a: контент-секции (по умолчанию выключены — легаси не затронут).
    ("cta", _("Call to action"), False),
    ("testimonials", _("Testimonials"), False),
    ("trust", _("Trust & credentials"), False),  # P3: рейтинг + знаки + «Seit …»
    # G8/#6: блок отзывов клиентов (читается из SHARED BusinessReview). По
    # умолчанию выключен — показываем, только если у бизнеса есть отзывы.
    ("reviews", _("Customer reviews"), False),
    ("faq", _("FAQ"), False),
    ("gallery", _("Photo gallery"), False),
    # A7: «Vorher / Nachher» — интерактивный слайдер кейсов санации (Handwerker/
    # Werkstatt/Studios). Выкл по умолчанию; показываем при наличии before_after.
    ("before_after", _("Before & after"), False),
    # DS-3b/4b (Fokus): мини-форма заявки НА ГЛАВНОЙ (поля AF-1; партиал AF-2,
    # гейт модуля jobs внутри). Выкл по умолчанию; ПОЗИЦИЯ — в конце страницы
    # (макет: доверие → форма → футер). ⚠️ Осознанная регенерация golden.
    ("anfrage", _("Anfrage"), False),
    ("contact", _("Contact & opening hours"), True),
]
_MAX_MARKS = 8  # потолок знаков доверия
_MAX_USP = 6  # потолок пунктов полосы доверия (usp_bar)

# A.3 (T-B): набор предустановленных иконок полосы доверия. Ключ → emoji (как в
# нижнем таб-баре витрины — без внешних ресурсов, GDPR-safe). Произвольный ключ →
# фолбэк "check". Single source of truth для шаблона `_usp_bar.html` и билдера.
USP_ICONS = {
    "shipping": "🚚",  # Versand / Lieferung
    "returns": "↩️",  # Widerruf / Rückgabe
    "payment": "💳",  # sichere Zahlung
    "secure": "🔒",  # SSL / Datenschutz
    "local": "📍",  # regional / vor Ort
    "meister": "🛠️",  # Meisterbetrieb / Handwerk
    "support": "💬",  # persönlicher Service
    "quality": "✅",  # geprüfte Qualität
    "bio": "🌿",  # Bio / nachhaltig
    "clock": "⏰",  # schnell / Öffnungszeiten
    "check": "✓",  # фолбэк / generisch
}
USP_ICON_KEYS = list(USP_ICONS)


def usp_icon(token: str) -> str:
    """Emoji-символ пункта полосы доверия по токену (фолбэк — «✓»)."""
    return USP_ICONS.get(token, USP_ICONS["check"])


_MAX_GALLERY = 24  # потолок фото в галерее
_MAX_ARCHETYPES = 30  # потолок пер-архетипных оверрайдов тизеров (S2)
_MAX_COVER_GALLERY = 12  # потолок фото в галерее раздела (S3b)
_KNOWN = {key for key, _label, _on in SECTIONS}

# D.2 (анти-Битрикс Phase 2): повторяемые «простые блоки» (C-блоки) — НЕ в SECTIONS
# (множественные, с собственным `id` и `data`). Владелец собирает из них контент
# («собрать сайт из кубиков»). Живут в той же `site_config["sections"]`.
REPEATABLE_BLOCKS = (
    "text",
    "image",
    "image_text",
    "button",
    "spacer",
    "promo",
    # LB-1 (решения владельца 2026-10-02, план docs/lb-list-blocks-plan-2026-10-02.md):
    # блок «Liste» — ЧТО выводим (источник × фильтр × сортировка × лимит) и КАК
    # (сетка/лента, колонки, ряды, форма карточки) на любой странице. Вырос из
    # PT-6 «акции ОДНОГО типа»: тот стал частным случаем (источник = акции,
    # фильтр = тип) и читается через LEGACY_CBLOCK_ALIASES. Фикс-секция
    # `promotions` одна по построению (дедуп по ключу), а C-блок повторяемый —
    # «Anti-Food-Waste» лентой и «Neu im Sortiment» сеткой рядом. Соседний `promo`
    # показывает ОДНУ акцию — в каталоге блоков своя семья (FB-33 M2a): не список.
    "list",
    "stats",
    "newsletter",
    # FB-22b: баннер на ЛЮБОЙ странице — свои фото/текст/ссылка/оформление/даты
    # (поля слайда главной; рендер — заголовок h2, не h1 страницы).
    "banner",
    # FB-27 R6: «Textseite einbinden» — текст своей страницы (`core.ContentPage`) на
    # другой странице, целиком или началом; «Kontakt & Öffnungszeiten» — карточка
    # контактов из настроек бизнеса там, где её поставил владелец (ключ не `contact`:
    # так называется фикс-секция главной).
    "textpage",
    "contact_card",
    # FB-33 стопка 21 (21b, P2-5, ответ 6): «Visitenkarte» — вид семьи «Kontakt & Öffnungszeiten»:
    # карточка «So finden Sie uns» (та, что рядом с формой заявки) блоком на любой странице
    "visitenkarte",
    # FB-33 стопка 21 (21c2, P2-5, ответы 7 и 20): «Rückruf» — форма «перезвоните мне» блоком
    # на любой странице, кроме главной и страниц без полей ввода (`banned_blocks`); своих
    # данных нет; рисуется только при включённом модуле заявок
    "rueckruf",
    # FB-33 M2c: «Schnellzugriff» — плитки-входы (запись, звонок, маршрут…) отдельным
    # блоком, а не внутри баннера (решение владельца 2026-11-19)
    "quick_links",
    # FB-33 M5a: «Suche» — поле поиска по сайту (GET `?q=` на адрес поиска витрины); в
    # «+ Block» предлагается только на странице 404 (`block_catalog.LibraryEntry.only`)
    "site_search",
    # FB-33 стопка 21 (21d2): полосы страницы акций — «Empfohlen», «Endet bald», «Demnächst» —
    # блоками на других страницах; на самой странице акций это её строки (`PROMO_STRIP_KEYS`)
    "promo_featured",
    "promo_ending",
    "promo_upcoming",
    # FB-34.13: сетка «товар × день недели» (`apps/catalog/week_plan.py`)
    "week_plan",
)
#: FB-33 стопка 21 (21d2): ключи полос; на хосте `promos` они — встроенные строки (одна на
#: ключ, без id и данных), блоками там их не ставят (`banned_blocks`, ревью плана №11)
PROMO_STRIP_KEYS = ("promo_featured", "promo_ending", "promo_upcoming")
#: FB-33 стопка 21 (21c2): блок «Rückruf» и страница, где он стоит умолчанием (`page_rows`)
RUECKRUF_BLOCK = "rueckruf"
RUECKRUF_HOST = "anfrage"
#: постоянный id строки по умолчанию: черновик «Seitenaufbau» сам не «меняется»; у блока с
#: этим id якорь и id полей прежние (`#rueckruf`, `id_rc_name` — `apps/jobs/public_views.py`)
RUECKRUF_DEFAULT_ID = "rr-anfrage"
#: C-блоки с полями ввода, которых нет на главной (ответ 20: на главной — плитка-ссылка
#: «Rückruf anfordern» на страницу с формой). Причина после SE-5a.1 — не токен CSRF (он в кэше
#: меткой), а подписанная кука «Rückruf»: ответ с ней идёт мимо кэша главной. Снятие запрета —
#: задача `se5a1-rueckruf-home`
HOME_BANNED_BLOCKS = frozenset({RUECKRUF_BLOCK})
#: FB-27 R6: варианты карточки контактов (пусто — карточка в две колонки).
CONTACT_STYLES = ("split", "map_first", "compact")
# LB-1: легаси-ключи C-блоков → канонический тип. Псевдоним принимается на ВСЕХ
# входах конфига (главная, страницы, сохранённые шаблоны блоков) и приёмниками
# Save/вставки — вкладка Студии, открытая до деплоя, не уронит блок; в
# нормализованном конфиге остаётся только канонический ключ.
LEGACY_CBLOCK_ALIASES = {"promo_list": "list"}
_MAX_CBLOCKS = 30


def cblock_type(key) -> str:
    """Канонический тип C-блока (легаси-псевдоним → новый ключ); "" — не C-блок."""
    if not isinstance(key, str):
        return ""
    key = LEGACY_CBLOCK_ALIASES.get(key, key)
    return key if key in REPEATABLE_BLOCKS else ""


# LB-1: источники блока «Liste». `card` — вид сущности в реестре форм карточки
# (`core.card_forms`), `facets` — kind провайдера фасетов: сортировки и фильтры
# блок берёт У ПРОВАЙДЕРА, а не заводит свои (правило STU-9 «не обещать того,
# чего выдача не умеет»). LB-3d: `module` — без него источник не показывается и
# не предлагается в редакторе; `filters` — поля данных блока, которые источник
# хранит (normalize отбрасывает чужие, правило LB-1). Поле фильтра называется по
# СМЫСЛУ и одно на все источники, которые его используют: в строке редактора поля
# всех источников живут в DOM (W0), и два контрола с одним именем дали бы два
# значения в POST.
LIST_SOURCES = {
    "promotions": {
        "card": card_forms.PROMO,
        "facets": "promotion",
        "label": _("Aktionen"),
        "module": "promotions",
        # LB-4d: «Gilt für» — цель акции (волна PL): товар / услуга / номер / набор
        "filters": ("type", "endet", "phase", "rabatt", "ziel"),
    },
    "products": {
        "card": card_forms.PRODUCT,
        "facets": "product",
        "label": _("Produkte"),
        "module": "catalog",
        "filters": ("category", "collection", "only"),
    },
    "services": {
        "card": card_forms.PRODUCT,
        "facets": "service",
        "label": _("Leistungen"),
        "module": "booking",
        "filters": ("collection", "only"),
    },
    "stays": {
        "card": card_forms.PRODUCT,
        "facets": "stay",
        "label": _("Zimmer"),
        "module": "stays",
        "filters": ("collection",),
    },
    "events": {
        "card": card_forms.PRODUCT,
        "facets": "event",
        "label": _("Veranstaltungen"),
        "module": "events",
        "filters": ("event_category", "only"),
    },
    # LB-3d-2: у туров, наборов и категорий сортировок нет — порядок владельца
    # (`sort_order`), как у `/touren/`, `/kombi/` и `/sortiment/`; `facets: None`.
    "tours": {
        "card": card_forms.PRODUCT,
        "facets": None,
        "label": _("Reisen"),
        "module": "events",
        "filters": ("country",),
    },
    "combos": {
        "card": card_forms.PRODUCT,
        "facets": None,
        # у гастро — «Menü-Pakete» (`list_blocks.source_label`, по типу бизнеса)
        "label": _("Sets & Pakete"),
        "module": "catalog",
        "filters": ("category",),
    },
    # Плитка категории форм карточки не знает — `card: None`, строка «Kartenform»
    # у такого источника скрыта, а normalize форму не хранит.
    "categories": {
        "card": None,
        "facets": None,
        "label": _("Kategorien"),
        "module": "catalog",
        "filters": ("category",),
    },
    # LB-3d-3: проверенные отзывы о сущностях (reviews.Review) — нигде, кроме деталей,
    # не выводились. Сортировка своя (провайдера фасетов у отзывов нет).
    "reviews": {
        "card": None,
        "facets": None,
        "label": _("Bewertungen"),
        "module": "reviews",
        "filters": ("entity", "stars", "only"),
    },
    "blog": {
        "card": None,
        "facets": None,
        "label": _("Blog"),
        "module": "blog",
        "filters": (),
    },
}
LIST_SOURCE_DEFAULT = "promotions"  # легаси-блок PT-6 источника не знал
LIST_PROMO_ENDS = ("heute", "woche")  # = чипы «Endet heute / diese Woche» /aktionen/
# LB-3: «Demnächst» — запланированные акции с будущим стартом (как встроенная
# «Vorschau» страницы акций). В редакторе — пункт селекта «Zeitraum» рядом с
# «Endet …» (одно поле `endet`), в хранении — свой ключ `phase`.
LIST_PHASES = ("upcoming",)
# LB-4d: «Gilt für» — на что действует акция (FK волны PL). Ключи — те же виды
# сущностей, что у отзывов (`LIST_REVIEW_KINDS`), кроме события: у акции его нет.
LIST_PROMO_TARGETS = ("product", "service", "stay", "combo")
# Быстрый фильтр «Auswahl» по источнику: у товаров — подборки витрины, у услуг —
# видео-консультации (LS-1), у событий — ближайшие две недели.
LIST_ONLY = {
    "products": ("featured", "sale", "available"),
    "services": ("video",),
    "events": ("soon",),
    "reviews": ("text",),  # LB-3d-3: только отзывы с текстом
}
# LB-3d-3: отзывы о каких сущностях (= reviews.Review.KIND_*) и «ab N ★».
LIST_REVIEW_KINDS = ("product", "service", "stay", "event", "combo")
LIST_REVIEW_STARS = (3, 4, 5)
LIST_PRODUCT_ONLY = LIST_ONLY["products"]
_EVENT_CATEGORY_MAX = 30  # = Event.category max_length
_TOUR_COUNTRY_MAX = 80  # = Tour.country max_length
# Сортировки сверх провайдера: «empfohlene zuerst» — порядок секции товаров главной.
LIST_EXTRA_SORTS = {"products": ("featured",), "reviews": ("best",)}
#: "szene" (FB-34 D5) — фото подборки с точками; действует у товаров с выбранной подборкой с фото,
#: иначе блок рисует обычную сетку.
LIST_OUTPUTS = ("grid", "slider", "szene")
LIST_LIMIT_DEFAULT = 12  # как у блока PT-6
LIST_LIMIT_MAX = 24
#: FB-27 R5: источники, у которых состав блока можно набрать вручную («Einzeln»).
LIST_PICK_SOURCES = (
    "promotions",
    "products",
    "services",
    "stays",
    "events",
    "tours",
    "categories",
)


def clean_pick(raw) -> list[str]:
    """Ручной состав блока «Liste»: ключи записей в порядке владельца — только формат
    UUID, без дублей, не больше `LIST_LIMIT_MAX`. В БД не ходит (purge-safe): запись,
    которой больше нет, на сайте просто не показывается."""
    import uuid

    out: list[str] = []
    if isinstance(raw, str):
        # строка формы Студии переносит состав одним скрытым полем «a,b,c»
        raw = [part for part in raw.split(",") if part.strip()]
    if not isinstance(raw, (list, tuple)):
        return out
    for value in raw:
        try:
            key = str(uuid.UUID(str(value).strip()))
        except (ValueError, AttributeError, TypeError):
            continue
        if key not in out:
            out.append(key)
        if len(out) >= LIST_LIMIT_MAX:
            break
    return out


_LIST_SLUG_RE = re.compile(r"^[-\w]{1,80}$")


@cache
def list_sort_keys(source: str) -> frozenset:
    """Допустимые сортировки источника — ключи его провайдера фасетов (+ свои)."""
    from apps.core.facets import provider_for

    spec = LIST_SOURCES.get(source)
    if spec is None:
        return frozenset()
    keys = set(provider_for(spec["facets"]).sort_keys())
    return frozenset(keys | set(LIST_EXTRA_SORTS.get(source, ())))


def _int_in(raw, low: int, high: int) -> int:
    """Целое в границах [low, high], иначе 0 (мусор и «вне диапазона» не пишутся)."""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 0
    return value if low <= value <= high else 0


def _clean_list_block(d: dict) -> dict:
    """LB-1: данные блока «Liste» — только поля СВОЕГО источника, presence-minimal.

    Пустое значение оси вида значит «как у всех» (тип → страница источника → сайт),
    поэтому не пишется: иначе блок «запомнил» бы чужой дефолт и перестал следовать
    за настройкой типа.
    """
    from apps.promotions.facets import DISCOUNT_PRESETS

    source = d.get("source") if d.get("source") in LIST_SOURCES else LIST_SOURCE_DEFAULT
    out = {"source": source}
    if source == "promotions":
        # Ключ типа — то же плоское значение, что у фасета `?gruppe=` (своя рубрика
        # или встроенный `sys:*`). Существование НЕ проверяем запросом в БД
        # (purge-safe): мусорный тип даёт пустую выдачу, и блок исчезает.
        kind = _s(d.get("type"))[:_PROMO_GROUP_KEY_MAX]
        if kind:
            out["type"] = kind
        # LB-3: «Demnächst» приходит из селекта «Zeitraum» значением `endet` (одно
        # поле — приёмники Save/черновика не меняются) или ключом `phase` (пресеты,
        # демо). У будущих акций нет ни срока «Endet …», ни покупки, поэтому
        # фильтры срока и скидки у такого блока не хранятся — тип хранится.
        phase = d.get("phase") if d.get("phase") in LIST_PHASES else ""
        if not phase and d.get("endet") in LIST_PHASES:
            phase = d["endet"]
        if phase:
            out["phase"] = phase
        # LB-4d: цель сужает и действующие, и будущие акции — хранится при любой фазе
        if d.get("ziel") in LIST_PROMO_TARGETS:
            out["ziel"] = d["ziel"]
        if not phase:
            if d.get("endet") in LIST_PROMO_ENDS:
                out["endet"] = d["endet"]
            rabatt = _int_in(d.get("rabatt"), 1, 100)
            if rabatt in DISCOUNT_PRESETS:
                out["rabatt"] = rabatt
    else:
        filters = LIST_SOURCES[source]["filters"]
        for field in ("category", "collection"):
            value = _s(d.get(field))
            if field in filters and value and _LIST_SLUG_RE.match(value):
                out[field] = value
        # LB-3d: тема события — ключ таксономии или своя категория владельца (MX-6),
        # то есть свободный текст: существование не проверяем (purge-safe, как тип акции)
        theme = _s(d.get("event_category"))[:_EVENT_CATEGORY_MAX]
        if "event_category" in filters and theme:
            out["event_category"] = theme
        # LB-3d-2: страна тура — БАЗОВОЕ значение (ключ группы /touren/); в нём бывают
        # пробелы и «&», поэтому не слаг. Существование не проверяем (purge-safe).
        country = _s(d.get("country"))[:_TOUR_COUNTRY_MAX]
        if "country" in filters and country:
            out["country"] = country
        # LB-3d-3: отзывы — вид сущности и «ab N ★»
        if "entity" in filters and d.get("entity") in LIST_REVIEW_KINDS:
            out["entity"] = d["entity"]
        stars = _int_in(d.get("stars"), 1, 5)
        if "stars" in filters and stars in LIST_REVIEW_STARS:
            out["stars"] = stars
        if d.get("only") in LIST_ONLY.get(source, ()):
            out["only"] = d["only"]
    if source in LIST_PICK_SOURCES:
        pick = clean_pick(d.get("pick"))
        if pick:
            out["pick"] = pick
    sort = d.get("sort")
    # у «Demnächst» порядок один — по старту (сортировки провайдера про скидку и срок)
    if isinstance(sort, str) and sort in list_sort_keys(source) and "phase" not in out:
        out["sort"] = sort
    # «Höchstens 50» значит «как можно больше» — клампим к потолку, а не выбрасываем.
    limit = _clamp_int(d.get("limit"), 1, LIST_LIMIT_MAX)
    if limit:
        out["limit"] = limit
    title = _s(d.get("title"))[:120]
    if title:
        out["title"] = title
    intro = _s(d.get("intro"))[:300]
    if intro:
        out["intro"] = intro
    if d.get("out") in LIST_OUTPUTS:
        # «Foto mit Punkten» — только у товаров подборки: у другого источника оси нет
        if d["out"] != "szene" or (out.get("source") == "products" and out.get("collection")):
            out["out"] = d["out"]
    cols = _int_in(d.get("cols"), 1, 6)
    if cols:
        out["cols"] = cols
    rows = _int_in(d.get("rows"), _MIN_ROWS, _MAX_ROWS)
    if rows:
        out["rows"] = rows
    # пауза автопрокрутки ленты; нет ключа = не крутить (решение DL-16.1)
    speed = _int_in(d.get("speed"), _MIN_SPEED, _MAX_SPEED)
    if speed:
        out["speed"] = speed
    # LB-4c: вид-композиция блока — из реестра видов секции его источника
    # (прайс-листы товаров, spotlight/banner/rows акций, формы плиток категорий).
    style = d.get("style")
    style = style if isinstance(style, str) and style in list_styles(source) else ""
    # FB-33 M1c: вид побеждает — форма, которой у вида нет (у прайс-листа и строк акций
    # карточки нет вовсе), не хранится. Раньше она молча ужимала колонки прайс-листа
    # («deal» → не больше двух), хотя поле обещало только форму карточки.
    card = d.get("card")
    kind = LIST_SOURCES[source]["card"]
    if (
        isinstance(card, str)
        and card
        and card_forms.card_applies(kind, style)  # FB-33 M3-4: один предикат с окном
        and card_forms.normalize_for_view(style, kind, card) == card
    ):
        out["card"] = card
    if style:
        out["style"] = style
    return out


# LB-4 (план docs/lb4-home-lists-archetypes-plan-2026-10-04.md §2–§3): списочная
# секция главной — это блок «Liste» с закреплённым источником. Ключ секции остаётся
# её идентичностью (якоря меню, сборки, киты, переводы заголовков, golden), а оси
# «ЧТО» блока — фильтр, сортировка, форма карточки — лежат в `row["data"]`.
BUILTIN_LIST_SOURCES = {
    "promotions": "promotions",
    "products": "products",
    "categories": "categories",
    "services": "services",
    "stay_rooms": "stays",
    "events": "events",
    "tours": "tours",
    "blog": "blog",
}
# Чего у встроенной строки в `data` не бывает: источник задан ключом, лимит —
# легаси-полем `limit`, заголовок/интро — `section_titles`/`section_intros`, а вид
# (лента, колонки, ряды, темп) — полный `layout` строки.
_BUILTIN_DATA_DROP = (
    "source",
    "limit",
    "title",
    "intro",
    "out",
    "cols",
    "rows",
    "speed",
    "style",  # LB-4c: вид встроенной строки — её легаси-поле `style`
)


def clean_builtin_list_data(key, raw) -> dict:
    """LB-4: оси «ЧТО» встроенного списка — поля его источника, presence-minimal."""
    source = BUILTIN_LIST_SOURCES.get(key)
    if source is None or not isinstance(raw, dict):
        return {}
    data = _clean_list_block({**raw, "source": source})
    for field in _BUILTIN_DATA_DROP:
        data.pop(field, None)
    return data


_MAX_STAT_ITEMS = 4  # GK-4: пар «число+подпись» в полосе цифр (больше — шум)


def _text_style(d: dict) -> dict:
    """UC6-2: стиль текста блока — только НЕ-дефолтные валидные значения
    (дефолт = ключа нет → старые конфиги байт-в-байт, golden-замки живы).
    Цвет — ТОЛЬКО палитра темы (accent/muted), решение владельца 2026-07-06."""
    out = {}
    if d.get("align") in ("center", "right"):
        out["align"] = d["align"]
    if d.get("size") in ("sm", "lg", "xl"):
        out["size"] = d["size"]
    if d.get("color") in ("accent", "muted"):
        out["color"] = d["color"]
    return out


def _clean_cblock_data(key: str, raw) -> dict:
    """Санитизация данных C-блока по типу (строки; неизвестные ключи отброшены).

    FB-33 M3-3d: поля другого вида пары («Von einer Seite ↔ Eigener Text») блок хранит
    неактивными — список `block_catalog.INACTIVE_FIELDS`, значения проверяет тот же код,
    что у своего вида; рендер их не видит (`block_catalog.active_data`)."""
    from apps.core import block_catalog

    d = raw if isinstance(raw, dict) else {}
    out = _clean_cblock_own(key, d)
    kept = block_catalog.inactive_fields(key)
    donor = _INACTIVE_DONORS.get(key)
    if kept and donor is not None:
        remembered = donor(d)
        for field in kept:
            if field not in out and field in remembered:
                out[field] = remembered[field]
    return out


def _clean_textpage(d: dict) -> dict:
    """FB-27 R6: страница — по UUID (смена адреса блок не ломает), без запроса в БД:
    удалённая или снятая с публикации страница на сайте просто не выводится."""
    page = clean_pick([d.get("page")])
    return {
        **({"page": page[0]} if page else {}),
        **({"mode": "teaser"} if d.get("mode") == "teaser" else {}),
    }


def _contact_style(d: dict) -> dict:
    """Вид карточки контактов (`CONTACT_STYLES`); у «Visitenkarte» — запомненный от «Karte»
    (FB-33 стопка 21, 21b): смена вида туда и обратно вид карты не теряет."""
    return {"style": d["style"]} if d.get("style") in CONTACT_STYLES else {}


def _photo_side(d: dict) -> dict:
    return {"side": d["side"]} if d.get("side") in ("left", "right") else {}


def _photo_rounded(d: dict) -> dict:
    # UC6-4: скругление фото блока — "" (стандарт rounded-2xl) | none | 3xl;
    # только валидные НЕ-дефолтные значения (старые конфиги байт-в-байт).
    return {"rounded": d["rounded"]} if d.get("rounded") in ("none", "3xl") else {}


def _own_text_remembered(d: dict) -> dict:
    """FB-33 M3-3d: что «Von einer Seite» помнит от «Eigener Text»/«Foto + Text» — те же
    проверки, что у своих видов; пустые строки и значения по умолчанию не храним (вид их
    восстановит сам): сторона `left` без фото — это просто умолчание «Foto + Text».

    Длина: те же правила, что у своего вида — нормализация не режет (иначе круг
    «Eigener Text → Von einer Seite → обратно» терял бы текст); потолки — на вводе
    (`cap_block_texts`: панель «Seitenaufbau» и форма Студии)."""
    out = {k: _s(d.get(k)) for k in ("title", "body", "url") if _s(d.get(k))}
    side = _photo_side(d)
    if side and ("url" in out or side["side"] != "left"):
        out.update(side)
    return {**out, **_text_style(d), **_photo_rounded(d)}


#: FB-33 M3-3d (ревью): потолки длины текстов блоков «Text» / «Foto + Text» на ВВОДЕ —
#: одни для активного и запомненного вида (запомненное — это прежний активный текст).
#: Тело — 20 000 знаков: длинный текст панель не режет (замок FB-27 R3 `test_long_text_is_not_cut_off`
#: — 12 000 знаков); потолок лишь от мусора, и с сообщением, не молча.
CBLOCK_TEXT_CAPS = {"title": 200, "body": 20_000, "url": 500}
#: FB-33 M3-5a: потолки ввода по типу блока — один источник для записи (панель, Студия) и для
#: `maxlength` полей (вкладка «Texte», форма Студии). Кнопка: подпись 200, ссылка 500; фото —
#: подпись 200.
CBLOCK_INPUT_CAPS: dict[str, dict[str, int]] = {
    "text": CBLOCK_TEXT_CAPS,
    "image_text": CBLOCK_TEXT_CAPS,
    "button": {"label": 200, "url": 500},
    "image": {"caption": 200},
}


def cap_block_texts(key: str, data: dict, stored: dict | None = None) -> tuple[dict, bool]:
    """Обрезать присланные тексты блока по `CBLOCK_INPUT_CAPS` (только ввод: сохранённое
    раньше нормализация не режет — витрина не меняется). `stored` — данные блока до правки:
    присланное без изменений (длинный текст из прошлого) не режется. Возвращает (данные,
    обрезано ли)."""
    caps = CBLOCK_INPUT_CAPS.get(key)
    if not caps or not isinstance(data, dict):
        return data, False
    out, capped = dict(data), False
    for field, cap in caps.items():
        value = out.get(field)
        if stored is not None and isinstance(value, str):
            if value.strip() == str(stored.get(field) or "").strip():
                continue
        if isinstance(value, str) and len(value.strip()) > cap:
            out[field] = value.strip()[:cap]
            capped = True
    return out, capped


def cap_note():
    from django.utils.translation import gettext

    return gettext("Ein Text war zu lang und wurde gekürzt.")


#: FB-33 29c (`28-C-review-low` (6), решение владельца §3 п.5): потолок длины адреса фото C-блока.
PHOTO_URL_MAX = 500
#: Типы C-блоков, у которых `url` — адрес фото (у «Text» — запомненное фото пары «Foto + Text»;
#: у «Banner» — фото своего слайда, 30-ABR).
PHOTO_URL_BLOCKS = ("image", "image_text", "text", "banner")


#: FB-33 30c (29-B-review-low (6)): WARNING «хранилище без адресов» — раз в окно (секунд), не на
#: каждый вызов. Отметка модульная — окно на процесс (по одному сообщению на воркер; §7.1 п. 21).
_LOG_EVERY = 300
_storage_warned_at = 0.0
#: FB-33 31c2: сколько сбоев окно подавило — число уходит в следующий WARNING.
_storage_suppressed = 0
#: FB-33 31c2: (ключ, ответ) последнего удачного `_storage_origin` — на процесс; сбой не хранится.
_storage_origin_cached: tuple | None = None
#: FB-33 30c: свой путь фото — только под этими префиксами (плюс `MEDIA_URL`/`STATIC_URL` путём).
_OWN_PHOTO_PREFIXES = ("/medien/",)
#: Кодировки, которые браузер или прокси читают как разделитель пути — отказ в любом регистре.
_PHOTO_PATH_ESCAPES = ("%2f", "%5c")


def _own_photo_prefixes() -> tuple[str, ...]:
    from django.conf import settings

    found = [
        p
        for p in (getattr(settings, "MEDIA_URL", ""), getattr(settings, "STATIC_URL", ""))
        if isinstance(p, str) and p.startswith("/") and not p.startswith("//") and p != "/"
    ]
    return tuple(p if p.endswith("/") else p + "/" for p in found) + _OWN_PHOTO_PREFIXES


def _photo_path_safe(path: str) -> bool:
    """Путь без `\\`, `%2f`, `%5c` и без сегментов `.`/`..` (с `%2e` любого регистра) — их браузер
    сворачивает или читает как разделитель, и префикс медиа перестаёт что-либо значить."""
    low = path.lower()
    if "\\" in path or any(esc in low for esc in _PHOTO_PATH_ESCAPES):
        return False
    return not any(seg in ("..", ".") for seg in low.replace("%2e", ".").split("/"))


def reset_storage_origin(**_kwargs) -> None:
    """FB-33 31c2: забыть адрес хранилища (смена настроек в тестах, подмена `default_storage.url`)."""
    global _storage_origin_cached
    _storage_origin_cached = None


setting_changed.connect(reset_storage_origin, dispatch_uid="siteconfig.reset_storage_origin")


def _storage_origin() -> tuple[str, str, str] | None:
    """(схема, хост, путь-префикс) адресов хранилища медиа, если оно отдаёт абсолютные адреса (S3),
    иначе None. Префикс — путь до имени файла (29-BR: у path-style S3 хост общий для всех клиентов,
    свой — только `/<бакет>/…`). Удачный ответ кэшируется на процесс (31c2: `url()` у S3 с подписью
    считает её каждый раз), сбой — нет."""
    from urllib.parse import urlsplit

    from django.conf import settings
    from django.core.files.storage import default_storage

    global _storage_origin_cached, _storage_suppressed, _storage_warned_at
    name = "cblock/probe.jpg"
    try:
        key = (settings.MEDIA_URL, default_storage.__class__)
        cached = _storage_origin_cached
        if cached is not None and cached[0] == key:
            return cached[1]
        probe = urlsplit(default_storage.url(name))
    except Exception:  # noqa: BLE001 — хранилище без адресов: только свой хост
        now = time.monotonic()
        if not _storage_warned_at or now - _storage_warned_at >= _LOG_EVERY:
            log.warning(
                "photo url check: storage url unavailable (suppressed: %d)",
                _storage_suppressed,
                exc_info=True,
            )
            _storage_warned_at, _storage_suppressed = now, 0
        else:
            _storage_suppressed += 1
        return None
    origin = None
    if probe.scheme and probe.netloc:
        path = probe.path
        prefix = path[: -len(name)] if path.endswith(name) else path.rsplit("/", 1)[0] + "/"
        origin = (probe.scheme.lower(), probe.netloc.lower(), prefix or "/")
    _storage_origin_cached = (key, origin)
    return origin


def photo_url_ok(url) -> bool:
    """FB-33 29c/30c: адрес фото при ЗАПИСИ — только свои медиа: путь своего хоста под префиксом медиа
    (`MEDIA_URL`/`STATIC_URL` путём, `/medien/`; не `//…` и не `\\`) или `https` хоста хранилища
    (S3); пустой — «без фото». Потолок `PHOTO_URL_MAX`. Внешний пиксель-трекер на витрине не
    проходит. Сохранённое раньше не трогаем — решает вызывающий (`check_photo_url`)."""
    from urllib.parse import urlsplit

    if not isinstance(url, str):
        return False
    url = url.strip()
    if not url:
        return True
    if len(url) > PHOTO_URL_MAX or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return False
    if "\\" in url:  # `\` браузер читает как `/` — путь вне префикса (обе ветки)
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    # 30c (§7.1 п. 2): обход префикса сегментами `..`/`.` и кодировками — до сверки, в обеих ветках
    if not _photo_path_safe(parts.path):
        return False
    if url.startswith("/"):
        if url.startswith("//") or parts.scheme or parts.netloc:
            return False
        path = parts.path
        return any(path.startswith(p) and len(path) > len(p) for p in _own_photo_prefixes())
    origin = _storage_origin()
    if origin is None:
        return False
    scheme, host, prefix = origin
    if (scheme, parts.scheme.lower(), parts.netloc.lower()) != ("https", "https", host):
        return False
    # 29-BR (security HIGH): свой бакет, а не любой на общем хосте
    path = parts.path
    return path.startswith(prefix) and len(path) > len(prefix)


def check_photo_url(key: str, data: dict, stored: dict | None = None) -> tuple[dict, bool]:
    """FB-33 29c: присланный адрес фото C-блока, не прошедший `photo_url_ok`, заменить прежним
    (`stored`, иначе пусто). Присланное без изменений (сохранённый раньше внешний адрес) не
    трогаем — решение §3 п.5, без переноса. Возвращает (данные, отклонён ли)."""
    if key not in PHOTO_URL_BLOCKS or not isinstance(data, dict) or "url" not in data:
        return data, False
    sent = data.get("url")
    url, refused = keep_photo_url(sent, (stored or {}).get("url"))
    if not refused:
        return data, False
    log.info("photo url refused for %s block: %r", key, str(sent)[:200])
    return {**data, "url": url}, True


def keep_photo_url(sent, stored) -> tuple[str, bool]:
    """FB-33 29g: одно правило записи адреса фото (C-блок, баннер `hero_image`). Присланное без
    изменений (после strip) — сохранённое, даже внешнее (решение §3 п.5, без переноса); прошедшее
    `photo_url_ok` — присланное без пробелов; иначе — сохранённое и отметка «отклонено».
    Возвращает (адрес, отклонён ли)."""
    old = str(stored or "").strip()
    if isinstance(sent, str) and sent.strip() == old:
        return old, False
    if photo_url_ok(sent):
        return sent.strip(), False
    return old, True


def _photo_cblocks(cfg: dict) -> list[tuple[str, dict]]:
    """(id или "", данные) фото C-блоков по `sections` и всем хостам `page_blocks` (блок,
    перенесённый между хостами, сохраняет id)."""
    out: list[tuple[str, dict]] = []
    lists = [cfg.get("sections")]
    pages = cfg.get("page_blocks")
    if isinstance(pages, dict):
        lists.extend(pages.values())
    for blocks in lists:
        for b in blocks if isinstance(blocks, list) else ():
            if (
                isinstance(b, dict)
                and isinstance(b.get("data"), dict)
                # 30-ABR (security M-1, как 29-BR у Save): `url` не фото-вида — не «своё фото»
                and (cblock_type(b.get("key")) or b.get("key")) in PHOTO_URL_BLOCKS
            ):
                out.append((_s(b.get("id")), b["data"]))
    return out


def drop_photoless_rows(config: dict) -> dict:
    """FB-33 31-ABR: после отказа по фото слайд или кейс «Vorher/Nachher» может стать пустым, и
    `normalize` его выбросит. Перевод лежит по позиции — убираем строку вместе с её местом во
    всех языках, иначе соседи получили бы чужой текст. Возвращает новый конфиг."""
    keep = {
        "heroes": lambda r: r.get("image") or r.get("title") or r.get("text"),
        "before_after": lambda r: r.get("before") and r.get("after"),
    }
    out = dict(config)
    for key, alive in keep.items():
        rows = out.get(key) if isinstance(out.get(key), list) else []
        gone = {i for i, r in enumerate(rows) if not (isinstance(r, dict) and alive(r))}
        if not gone:
            continue
        out[key] = [r for i, r in enumerate(rows) if i not in gone]
        langs = out.get("i18n") if isinstance(out.get("i18n"), dict) else {}
        out["i18n"] = {
            lang: {**node, key: [t for i, t in enumerate(node[key]) if i not in gone]}
            if isinstance(node, dict) and isinstance(node.get(key), list)
            else node
            for lang, node in langs.items()
        }
    return out


def _dict_rows(value) -> list[tuple[int, dict]]:
    rows = value if isinstance(value, list) else []
    return [(i, item) for i, item in enumerate(rows) if isinstance(item, dict)]


def _hero_photos(cfg: dict):
    return [(f"heroes.{i}.image", h, "image") for i, h in _dict_rows(cfg.get("heroes"))]


def _testimonial_photos(cfg: dict):
    rows = _dict_rows(cfg.get("testimonials"))
    return [(f"testimonials.{i}.photo", t, "photo") for i, t in rows]


def _team_photos(cfg: dict):
    return [(f"team.{i}.photo", m, "photo") for i, m in _dict_rows(cfg.get("team"))]


def _before_after_photos(cfg: dict):
    return [
        (f"before_after.{i}.{key}", ref, key)
        for i, ref in _dict_rows(cfg.get("before_after"))
        for key in ("before", "after")
    ]


def _menu_photos(cfg: dict):
    """Картинки узлов меню: шапка и нижняя панель с подменю, колонки подвала."""
    menus = cfg.get("menus") if isinstance(cfg.get("menus"), dict) else {}
    parts = {k: v if isinstance(v, dict) else {} for k, v in menus.items()}
    todo = [(f"menus.{k}", parts[k].get("items")) for k in ("top", "bottom") if k in parts]
    for i, col in _dict_rows(parts.get("footer", {}).get("columns")):
        todo.append((f"menus.footer.{i}", col.get("items")))
    out = []
    while todo:
        where, items = todo.pop()
        for i, node in _dict_rows(items):
            out.append((f"{where}.{i}.image", node, "image"))
            todo.append((f"{where}.{i}", node.get("children")))
    return out


#: FB-33 31c1: фото в списках без id — функция отдаёт (место, владелец ключа, ключ). Один вид —
#: одна функция: «неизменённое» ищется только среди адресов своего вида.
_LISTED_PHOTOS = (
    _hero_photos,
    _testimonial_photos,
    _team_photos,
    _before_after_photos,
    _menu_photos,
)


def guard_photo_urls(new: dict, old: dict) -> list[str]:
    """FB-33 30d (29h): правило записи адреса фото (`keep_photo_url`/`check_photo_url`) на всём
    конфиге — для писателей, кладущих чужой снимок целиком (черновик Студии, шаблон страницы,
    откат версии, экран меню). Ключи: `hero_image`, `archetypes[*].hero_image`, `url` фото C-блоков
    `sections` и `page_blocks[*]` (по id) — отклонённое заменяется значением `old` того же места
    (нет — пусто); списки без id `_LISTED_PHOTOS` (слайды, отзывы, команда, «Vorher/Nachher»,
    меню) — отклонённое пусто. Звать ПОСЛЕ `normalize`, под блокировкой строки (31c1). Меняет `new` на месте; возвращает
    места отказов (для INFO-лога, одно предупреждение — на вызывающем)."""
    refused: list[str] = []
    old = old if isinstance(old, dict) else {}

    def _keep(holder, key, stored, where):
        if not isinstance(holder, dict) or not isinstance(holder.get(key), str):
            return
        holder[key], bad = keep_photo_url(holder[key], stored)
        if bad:
            refused.append(where)

    _keep(new, "hero_image", old.get("hero_image"), "hero_image")
    old_arch = old.get("archetypes") if isinstance(old.get("archetypes"), dict) else {}
    arch = new.get("archetypes")
    for key, item in arch.items() if isinstance(arch, dict) else ():
        stored = old_arch.get(key)
        stored = stored.get("hero_image") if isinstance(stored, dict) else ""
        _keep(item, "hero_image", stored, f"archetypes.{key}.hero_image")
    # 30-ABR, 31c1: у этих списков нет id — перестановка не делает сохранённый адрес «чужим»:
    # неизменённым считается адрес любого сохранённого элемента того же вида; отказ — пусто
    # (фото соседа по месту показало бы чужой снимок)
    for slots in _LISTED_PHOTOS:
        stored = {_s(item.get(key)) for _where, item, key in slots(old)} - {""}
        for where, item, key in slots(new):
            if _s(item.get(key)) not in stored:
                _keep(item, key, "", where)
    old_blocks: dict = {}
    for bid, data in _photo_cblocks(old):
        old_blocks.setdefault(bid, []).append(data)
    # 31-ABR: блоку без id `normalize` каждый раз даёт новый — его сохранённый адрес ищем среди
    # блоков, чьих id в новом конфиге нет
    new_ids = {bid for bid, _data in _photo_cblocks(new)}
    orphans = [d for bid, rows in old_blocks.items() if not bid or bid not in new_ids for d in rows]
    lists = [("sections", new.get("sections"))]
    pages = new.get("page_blocks")
    if isinstance(pages, dict):
        lists.extend((f"page_blocks.{host}", blocks) for host, blocks in pages.items())
    for where, blocks in lists:
        for b in blocks if isinstance(blocks, list) else ():
            if not isinstance(b, dict) or not isinstance(b.get("data"), dict):
                continue
            own = old_blocks.get(_s(b.get("id")))
            sent = _s(b["data"].get("url"))
            same = [d for d in own or orphans if sent and _s(d.get("url")) == sent]
            stored = (same or own or [None])[0]
            data, bad = check_photo_url(b.get("key"), b["data"], stored)
            if bad:
                b["data"] = data
                refused.append(f"{where}.{b.get('id')}")
    return refused


def photo_url_note():
    from django.utils.translation import gettext

    return gettext("Ungültige URL.")


#: Чистильщик запомненных полей другого вида пары (поля — `INACTIVE_FIELDS`).
_INACTIVE_DONORS = {
    "text": _clean_textpage,
    "image_text": _clean_textpage,
    "textpage": _own_text_remembered,
    "visitenkarte": _contact_style,  # FB-33 стопка 21 (21b)
}


#: FB-33 стопка 21 (M0-9, ответ 12): «Fotos zeigen» галереи — сколько фото показать (нет ключа — все).
GALLERY_PHOTO_COUNTS = (3, 4, 6, 8, 9, 12)


def gallery_view_settings(d: dict) -> dict:
    """«Fotos zeigen» и «Abstand» галереи (ссылочный блок и секция главной): ключи только при
    выборе владельца. `photos` — число из `GALLERY_PHOTO_COUNTS`; `gap` — ось `layout.gap`
    (`LAYOUT_GAPS`), у блока без ключа — как у секции главной."""
    out = {}
    try:
        photos = int(d.get("photos") or 0)
    except (TypeError, ValueError):
        photos = 0
    if photos in GALLERY_PHOTO_COUNTS:
        out["photos"] = photos
    if d.get("gap") in _LAYOUT_GAPS:
        out["gap"] = d["gap"]
    return out


def _clean_cblock_own(key: str, d: dict) -> dict:
    """Поля своего вида C-блока (без запомненных полей другого вида)."""
    # UC2-3(b): ссылочные секции-справочники — без собственных данных (контент
    # глобальный site.<key>; оси width/pos/visual — общие оси C-блока).
    if key in PAGE_REF_BLOCKS:
        # FB-33 M2b: свой вид блока — из видов его базовой секции (пусто — стандартный,
        # как было); контента у блока нет по-прежнему
        style = d.get("style")
        base = key[: -len("_ref")]
        out = {"style": style} if style and style in SECTION_STYLES.get(base, ()) else {}
        if key == "faq_ref" and d.get("source") == "object":
            out["source"] = "object"  # FB-33 M2b-2b: свои вопросы объекта (нет ключа — общие)
        if key == "gallery_ref":
            out.update(
                gallery_view_settings(d)
            )  # FB-33 стопка 21 (M0-9): «Fotos zeigen», «Abstand»
        return out
    if key == "quick_links":
        # FB-33 M3-5b: набор + скрытые плашки и свои подписи (только ключи набора)
        from apps.core.hero_tiles import clean_data

        return clean_data(d)
    rounded = _photo_rounded(d)
    if key == "text":
        out = {"title": _s(d.get("title")), "body": _s(d.get("body")), **_text_style(d)}
        if _s(d.get("url")):
            # FB-33 M2e (решение владельца): «Фото + текст» → «Только текст» — фото помнится
            # (не показывается), обратно — на месте; без фото ключей нет (конфиги прежние)
            out["url"] = _s(d.get("url"))
            if d.get("side") in ("left", "right"):
                out["side"] = d["side"]
            out.update(rounded)
        return out
    if key == "image":
        return {"url": _s(d.get("url")), "caption": _s(d.get("caption")), **rounded}
    if key == "image_text":
        side = d.get("side")
        return {
            "url": _s(d.get("url")),
            "title": _s(d.get("title")),
            "body": _s(d.get("body")),
            "side": side if side in ("left", "right") else "left",
            **_text_style(d),
            **rounded,
        }
    if key == "button":
        return {"label": _s(d.get("label")), "url": _s(d.get("url"))}
    if key == "promo":
        # UE1-1 (D2=LIVE): promo_pk — строка-UUID БЕЗ запроса в БД (purge-safe;
        # существование/активность проверяет рендер _block_promo, fail-safe).
        # discount_style здесь НЕ живёт — источник един: Promotion (UE2-2).
        align = d.get("align")
        badge = d.get("badge_pos")
        return {
            "promo_pk": _s(d.get("promo_pk"))[:36],
            "align": align if align in ("left", "center", "right") else "left",
            "badge_pos": badge
            if badge in ("top-left", "top-right", "bottom-left", "bottom-right", "none")
            else "top-left",
            "show_button": bool(d.get("show_button")),
            "button_label": _s(d.get("button_label"))[:40],
            # UC6-6f: подсказка стиля скидки (каскад: акция главнее, см. PROMO_STYLE_HINTS).
            **({"style_hint": d["style_hint"]} if d.get("style_hint") in PROMO_STYLE_HINTS else {}),
        }
    if key == "list":
        return _clean_list_block(d)
    if key == "textpage":
        return _clean_textpage(d)
    if key == "contact_card":
        return _contact_style(d)
    if key == "visitenkarte":
        return {}  # своих данных нет: карточка из настроек бизнеса; вид «Karte» помнится (ниже)
    if key in PROMO_STRIP_KEYS:
        return {}  # FB-33 21d2: своих данных нет — выборка общая (`promo_parts.strip_data`)
    if key == "week_plan":
        from apps.catalog import week_plan

        return week_plan.clean(d)
    if key == RUECKRUF_BLOCK:
        return {}  # FB-33 21c2: своих данных нет — тексты формы общие, поля не настраиваются
    if key == "spacer":
        # ST-7a: высота отступа — только НЕ-дефолтные валидные значения
        # ("" = py-6 как раньше → ключа нет, старые конфиги байт-в-байт).
        return {"height": d["height"]} if d.get("height") in ("sm", "lg", "xl") else {}
    if key == "newsletter":
        # GK-8: блок подписки — форма рендерится ВСЕГДА (дефолтные msgid), данные
        # лишь оверрайды заголовка/текста/кнопки; всё пустое → {} (presence-minimal).
        out = {
            k: v
            for k, v in {
                "title": _s(d.get("title"))[:80],
                "body": _s(d.get("body"))[:200],
                "button_label": _s(d.get("button_label"))[:40],
            }.items()
            if v
        }
        return out
    if key == "banner":
        # FB-22b: та же санитизация, что у слайда главной (normalize_heroes: безопасные
        # ссылки, цель из списка меню, оформление, даты); фото — в `url` (как у прочих
        # C-блоков: 📷 на канве синхронизирует форму по {url}). Пустой баннер остаётся
        # блоком — владелец заполняет его в панели.
        slide = normalize_heroes([{**d, "image": d.get("url"), "title": d.get("title") or " "}])
        h = slide[0] if slide else {}
        out = {
            "url": h.get("image", ""),
            "title": _s(d.get("title"))[:200],
            "text": h.get("text", ""),
            "button_label": h.get("button_label", ""),
            "button_url": h.get("button_url", ""),
        }
        for k in ("link", "align", "overlay", "tone", "starts", "ends", "click_all"):
            if k in h:
                out[k] = h[k]
        if d.get("height") in ("sm", "lg"):
            out["height"] = d["height"]
        # FB-29.2: баннеры из библиотеки вместо своего слайда блока
        out.update(clean_banner_choice(d))
        return out
    if key == "stats":
        # GK-4: полоса цифр — rows = [{value, label}] (НЕ "items": у dict в Django-
        # шаблоне .items — метод). Принимает и текст textarea «wert | label» построчно
        # (live-draft канал шлёт сырое поле формы) — канонизируем в список.
        raw_rows = d.get("rows")
        if isinstance(raw_rows, str):
            raw_rows = [
                {"value": v.strip(), "label": lbl.strip()}
                for v, _, lbl in (line.partition("|") for line in raw_rows.splitlines())
                if v.strip()
            ]
        rows = []
        for item in raw_rows if isinstance(raw_rows, list) else []:
            if not isinstance(item, dict) or not _s(item.get("value")):
                continue
            rows.append({"value": _s(item.get("value"))[:12], "label": _s(item.get("label"))[:40]})
            if len(rows) >= _MAX_STAT_ITEMS:
                break
        return {"rows": rows} if rows else {}
    return {}


_DEVICES = ("mobile", "tablet", "desktop")


def _clean_hidden_on(raw) -> list:
    """SE-3c-mid: список устройств, на которых секция скрыта (подмножество _DEVICES)."""
    return [d for d in _DEVICES if isinstance(raw, list) and d in raw]


# UC6-3: у C-блоков шире набор ширин, чем у секций: доли контейнера
# («текст на 2/3 экрана» — запрос владельца; UC6-3b: + 1/3..1/6).
# Секции остаются на _LAYOUT_WIDTHS.
CBLOCK_WIDTHS = ("contained", "full", "w23", "w12", "w13", "w14", "w15", "w16")
# UC6-3a: узкие ширины — кандидаты на размещение В РЯД (md:flex).
NARROW_WIDTHS = ("w23", "w12", "w13", "w14", "w15", "w16")


def group_block_rows(blocks: list) -> list:
    """UC6-3a: последовательные УЗКИЕ C-блоки складываются в один ряд
    (`{"key": "_row", "row": [...]}` → home.html рендерит md:flex).
    Блок с `newline=True` принудительно начинает новый ряд; широкие блоки
    и фикс-секции ряд разрывают. Чистая функция — только для рендера."""
    from fractions import Fraction

    out, row, used = [], None, Fraction(0)
    for b in blocks:
        narrow = isinstance(b, dict) and b.get("width") in NARROW_WIDTHS
        if not narrow:
            row = None
            out.append(b)
            continue
        share = _ROW_SHARE[b["width"]]
        # FB-30.8: ряд не шире страницы — блок, который не помещается, начинает новый ряд
        if row is None or b.get("newline") or used + share > 1:
            row = {"key": "_row", "row": [b]}
            used = Fraction(0)
            out.append(row)
        else:
            row["row"].append(b)
        used += share
    return out


def _share(a: int, b: int):
    from fractions import Fraction

    return Fraction(a, b)


_ROW_SHARE = {
    "w23": _share(2, 3),
    "w12": _share(1, 2),
    "w13": _share(1, 3),
    "w14": _share(1, 4),
    "w15": _share(1, 5),
    "w16": _share(1, 6),
}


# UC6-5: демо-данные нового C-блока — вставка сразу даёт живой пример (DE-рыба,
# владелец правит под себя); раньше пустой блок выглядел как «ничего не произошло»
# (на витрине — только placeholder в превью). spacer/promo — осознанно без демо
# (spacer без данных; promo требует реальную акцию — рендер fail-safe).
CBLOCK_DEMO_DATA = {
    "text": {
        "title": "Über uns",
        "body": (
            "Erzählen Sie hier in zwei bis drei Sätzen, was Ihr Geschäft besonders "
            "macht — Ihre Geschichte, Ihre Spezialität, Ihr Team."
        ),
    },
    "image": {
        "url": "/medien/demo.svg?kw=laden&w=1200&h=600",
        "caption": "Bildunterschrift — klicken und ersetzen",
    },
    "image_text": {
        "url": "/medien/demo.svg?kw=team&w=800&h=600",
        "title": "Frisch, regional, mit Herz",
        "body": (
            "Beschreiben Sie hier ein Angebot oder eine Besonderheit — "
            "das Foto können Sie jederzeit austauschen."
        ),
        "side": "left",
    },
    "button": {"label": "Mehr erfahren", "url": "/ueber-uns/"},
    # LB-1: вставка блока «Liste» сразу показывает живые акции (не пустой якорь);
    # пресеты ниже переключают на товары/фильтры. Канон normalize (замок round-trip).
    "list": {"source": "promotions", "title": "Aktuelle Angebote"},
    # GK-8: демо-оверрайды блока подписки (round-trip замок builder).
    "newsletter": {
        "title": "Bleiben Sie auf dem Laufenden",
        "body": "Neuigkeiten und Angebote — kein Spam, jederzeit abbestellbar.",
    },
    # FB-22b: демо баннера (round-trip через _clean_cblock_data — замок).
    # FB-29.2 S7: у нового блока своего слайда нет — баннеры выбираются из библиотеки.
    "banner": {"url": "", "title": "", "text": "", "button_label": "", "button_url": ""},
    # GK-4: демо ОБЯЗАНО быть байт-в-байт равно _clean_cblock_data("stats", demo)
    # (замок test_cblocks_builder: round-trip demo-данных).
    "stats": {
        "rows": [
            {"value": "12", "label": "Jahre Erfahrung"},
            {"value": "500+", "label": "zufriedene Kunden"},
            {"value": "4,9 ★", "label": "Bewertung"},
        ]
    },
}


# UC6-6c: пресеты отображения при вставке блока («выбор шаблона с преднастрой-
# ками и демо-данными» — фидбэк владельца). Стандарт (key "") — голые демо-
# данные CBLOCK_DEMO_DATA; каждый пресет — оверрайды поверх демо: data-ключи
# и/или block-props (width/pos/newline/visual). Лейблы DE — как демо-контент.
CBLOCK_VARIANTS = {
    # LB-1: «что выводим» в один клик — примеры владельца «акции» и «новые
    # предложения»; вид каждого пресета наследуется (тип/страница), кроме ленты.
    "list": [
        {
            "key": "ending",
            "label": _("Endet heute — Leiste"),
            "data": {"endet": "heute", "title": "Nur noch heute", "out": "slider"},
        },
        {
            "key": "deals",
            "label": _("Stärkste Rabatte"),
            "data": {"sort": "rabatt", "title": "Die stärksten Rabatte"},
        },
        {
            "key": "new",
            "label": _("Neu im Sortiment"),
            "data": {"source": "products", "sort": "newest", "title": "Neu im Sortiment"},
        },
        {
            "key": "featured",
            "label": _("Empfehlungen"),
            "data": {"source": "products", "only": "featured", "title": "Unsere Empfehlungen"},
        },
        {
            "key": "sale",
            "label": _("Reduzierte Produkte"),
            "data": {"source": "products", "only": "sale", "title": "Jetzt reduziert"},
        },
        {
            "key": "new_strip",
            "label": _("Neuheiten als Leiste"),
            "data": {
                "source": "products",
                "sort": "newest",
                "title": "Frisch eingetroffen",
                "out": "slider",
            },
        },
        # LB-4d: по пресету на каждый источник блока. Инсертер показывает только те,
        # чей модуль включён и кому есть что показать (`list_blocks.library_presets`,
        # главный товар архетипа — первым). Без «title» — подпись по выборке, она
        # переводится (как у блоков «Prospekt»): «Video-Beratung», «Angebote für Zimmer».
        {
            "key": "services",
            "label": _("Unsere Leistungen"),
            "data": {"source": "services", "title": "Unsere Leistungen"},
        },
        {
            "key": "video",
            "label": _("Video-Beratung"),
            "data": {"source": "services", "only": "video"},
        },
        {
            "key": "rooms",
            "label": _("Zimmer als Leiste"),
            "data": {"source": "stays", "title": "Unsere Zimmer", "out": "slider"},
        },
        {
            "key": "events_next",
            "label": _("Nächste Termine"),
            "data": {"source": "events", "title": "Nächste Termine"},
        },
        {
            "key": "events_soon",
            "label": _("In den nächsten 14 Tagen"),
            "data": {"source": "events", "only": "soon", "out": "slider"},
        },
        {
            "key": "tours",
            "label": _("Unsere Reisen"),
            "data": {"source": "tours", "title": "Unsere Reisen"},
        },
        # подпись — по типу бизнеса («Menü-Pakete» у гастро): вьюха берёт её у источника
        {"key": "combos", "label": _("Sets & Pakete"), "data": {"source": "combos"}},
        {
            "key": "categories",
            "label": _("Unsere Bereiche"),
            "data": {"source": "categories", "title": "Unsere Bereiche"},
        },
        {
            "key": "reviews",
            "label": _("Kundenstimmen ab 4 ★"),
            "data": {"source": "reviews", "stars": 4, "title": "Das sagen unsere Kunden"},
        },
        {
            "key": "blog",
            "label": _("Aus dem Blog"),
            "data": {"source": "blog", "title": "Aus dem Blog"},
        },
        {
            "key": "promo_rooms",
            "label": _("Angebote für Zimmer"),
            "data": {"source": "promotions", "ziel": "stay"},
        },
        {
            "key": "promo_services",
            "label": _("Angebote für Leistungen"),
            "data": {"source": "promotions", "ziel": "service"},
        },
    ],
    "text": [
        {"key": "intro", "label": _("Intro zentriert"), "data": {"align": "center", "size": "lg"}},
        {
            "key": "quote",
            "label": _("Zitat"),
            "data": {"align": "center", "size": "lg", "color": "muted"},
            "visual": {"padding": 24},
        },
        {
            "key": "banner",
            "label": _("Akzent-Banner"),
            "data": {"align": "center", "size": "xl", "color": "accent"},
            "visual": {"padding": 24, "radius": 16, "shadow": True},
        },
        {
            "key": "note",
            "label": _("Notiz 2/3"),
            "data": {"size": "sm", "color": "muted"},
            "width": "w23",
        },
        # UC6-6c2: донаполнение (курс владельца — ~10 видов на тип).
        {
            "key": "headline",
            "label": _("Nur Überschrift"),
            "data": {"body": "", "size": "xl", "align": "center"},
        },
        {
            "key": "card",
            "label": _("Weiße Karte"),
            "visual": {"background": "#ffffff", "shadow": True, "radius": 16, "padding": 24},
        },
        {
            "key": "softband",
            "label": _("Band auf Vollbreite"),
            "width": "full",
            "data": {"align": "center"},
            "visual": {"background": "#f9fafb", "padding": 32},
        },
        {"key": "intro_left", "label": _("Intro links groß"), "data": {"size": "lg"}},
        {
            "key": "quote_side",
            "label": _("Zitat rechts 2/3"),
            "data": {"color": "muted", "size": "lg"},
            "width": "w23",
            "pos": "right",
        },
        # UC6-8: донаполнение до 10 видов на тип.
        {
            "key": "small_note_left",
            "label": _("Kleiner Hinweis links 1/3"),
            "data": {"size": "sm", "color": "muted"},
            "width": "w13",
            "pos": "left",
        },
    ],
    "image": [
        {"key": "full", "label": _("Vollbreite"), "width": "full", "data": {"rounded": "none"}},
        {"key": "framed", "label": _("Mit Schatten"), "visual": {"shadow": True, "radius": 16}},
        {"key": "square", "label": _("Eckig"), "data": {"rounded": "none"}},
        {"key": "half", "label": _("Halbbreit links"), "width": "w12", "pos": "left"},
        {"key": "half_right", "label": _("Halbbreit rechts"), "width": "w12", "pos": "right"},
        {"key": "third", "label": _("Drittel zentriert"), "width": "w13"},
        {
            "key": "polaroid",
            "label": _("Polaroid"),
            "visual": {"background": "#ffffff", "shadow": True, "radius": 8, "padding": 12},
        },
        {
            "key": "wide_soft",
            "label": _("Weich gerundet + Schatten"),
            "data": {"rounded": "3xl"},
            "visual": {"shadow": True},
        },
        {"key": "narrow", "label": _("Schmal 2/3"), "width": "w23"},
        # UC6-8: донаполнение до 10 видов.
        {"key": "quarter_right", "label": _("Viertel rechts"), "width": "w14", "pos": "right"},
    ],
    "image_text": [
        {"key": "right", "label": _("Foto rechts"), "data": {"side": "right"}},
        {
            "key": "card",
            "label": _("Karte mit Schatten"),
            "visual": {"shadow": True, "radius": 16, "padding": 16},
        },
        {"key": "accent", "label": _("Akzent-Titel"), "data": {"color": "accent", "size": "lg"}},
        {"key": "compact", "label": _("Kompakt 2/3"), "width": "w23", "data": {"size": "sm"}},
        {
            "key": "band",
            "label": _("Band auf Vollbreite"),
            "width": "full",
            "visual": {"background": "#f9fafb", "padding": 32},
        },
        {"key": "muted", "label": _("Gedämpft"), "data": {"color": "muted"}},
        {
            "key": "right_card",
            "label": _("Foto rechts + Karte"),
            "data": {"side": "right"},
            "visual": {"shadow": True, "radius": 16, "padding": 16},
        },
        {
            "key": "compact_right",
            "label": _("Kompakt 2/3, Foto rechts"),
            "width": "w23",
            "data": {"side": "right", "size": "sm"},
        },
        {
            "key": "accent_card",
            "label": _("Akzent-Karte"),
            "data": {"color": "accent"},
            "visual": {"shadow": True, "radius": 16, "padding": 16},
        },
        # UC6-8: донаполнение до 10 видов.
        {
            "key": "band_right",
            "label": _("Band Vollbreite, Foto rechts"),
            "width": "full",
            "data": {"side": "right"},
            "visual": {"background": "#f9fafb", "padding": 32},
        },
        {
            # GK-7: цитата основателя — фото сбоку, приглушённая крупная цитата;
            # только существующие data-ключи (санитайзер не расширяем).
            "key": "founder",
            "label": _("Gründer-Zitat"),
            "data": {
                "side": "right",
                "size": "lg",
                "color": "muted",
                "title": "— Anna Muster, Gründerin",
                "body": "„Wir kochen, wie wir selbst am liebsten essen: frisch, "
                "saisonal und mit Zeit für die Details.“",
                "rounded": "3xl",
            },
            "visual": {"shadow": True},
        },
    ],
    "button": [
        {
            "key": "framed",
            "label": _("Mit Schatten"),
            "visual": {"shadow": True, "radius": 16, "padding": 16},
        },
        {"key": "right", "label": _("Rechtsbündig 1/3"), "width": "w13", "pos": "right"},
        {"key": "left", "label": _("Linksbündig 1/3"), "width": "w13", "pos": "left"},
        {
            "key": "band",
            "label": _("Band mit Hintergrund"),
            "width": "full",
            "visual": {"background": "#f9fafb", "padding": 24},
        },
        # UC6-8: донаполнение до 10 видов (кнопка = label/url; варьируем ширину/
        # положение/фон-подложку — визуал применяется к обёртке .cb-box).
        {"key": "center_third", "label": _("Drittel zentriert"), "width": "w13"},
        {"key": "quarter_right", "label": _("Viertel rechts"), "width": "w14", "pos": "right"},
        {"key": "quarter_left", "label": _("Viertel links"), "width": "w14", "pos": "left"},
        {"key": "half", "label": _("Halbbreit"), "width": "w12"},
        {"key": "wide", "label": _("Vollbreite"), "width": "full"},
        {
            "key": "soft_band",
            "label": _("Weiches Band"),
            "width": "full",
            "visual": {"background": "#f3f4f6", "padding": 20, "radius": 16},
        },
    ],
    # UC6-6f: варианты промо-блока = стили вывода скидки (style_hint; каскад —
    # явный Promotion.discount_style главнее подсказки блока).
    "promo": [
        {"key": "percent", "label": _("Prozent-Badge (−30 %)"), "data": {"style_hint": "percent"}},
        {"key": "badge", "label": _("Betrag-Badge (−5 €)"), "data": {"style_hint": "badge"}},
        {
            "key": "strikethrough",
            "label": _("Durchgestrichener Preis"),
            "data": {"style_hint": "strikethrough"},
        },
        {"key": "festpreis", "label": _("Nur neuer Preis"), "data": {"style_hint": "festpreis"}},
        {"key": "ab", "label": _("Ab-Preis"), "data": {"style_hint": "ab"}},
        {"key": "countdown", "label": _("Countdown-Akzent"), "data": {"style_hint": "countdown"}},
        {"key": "surprise", "label": _("Überraschungstüte"), "data": {"style_hint": "surprise"}},
        {
            "key": "mystery",
            "label": _("Mystery (Preis versteckt)"),
            "data": {"style_hint": "mystery"},
        },
        # UC6-8: донаполнение до 10 видов (стиль скидки × раскладка).
        {
            "key": "percent_wide",
            "label": _("Prozent, Vollbreite"),
            "data": {"style_hint": "percent"},
            "width": "full",
        },
        {
            "key": "countdown_center",
            "label": _("Countdown zentriert, ohne Badge"),
            "data": {"style_hint": "countdown", "align": "center", "badge_pos": "none"},
        },
    ],
    # ST-7a: отступ — 4 высоты ("" = Standard py-6; height presence-minimal).
    "spacer": [
        {"key": "schmal", "label": _("Schmal"), "data": {"height": "sm"}},
        {"key": "standard", "label": _("Standard")},
        {"key": "gross", "label": _("Groß"), "data": {"height": "lg"}},
        {"key": "sehr_gross", "label": _("Sehr groß"), "data": {"height": "xl"}},
    ],
    # GK-4: варианты полосы цифр — только data-оси (каждый обязан пережить
    # normalize — замок variants). update() заменяет rows целиком, не доливает.
    "stats": [
        {"key": "drei", "label": _("3 Zahlen")},
        {
            "key": "vier",
            "label": _("4 Zahlen"),
            "data": {
                "rows": [
                    {"value": "12", "label": "Jahre Erfahrung"},
                    {"value": "500+", "label": "zufriedene Kunden"},
                    {"value": "10.000+", "label": "Gäste bewirtet"},
                    {"value": "4,9 ★", "label": "Bewertung"},
                ]
            },
        },
        {
            "key": "zwei",
            "label": _("2 Zahlen"),
            "data": {
                "rows": [
                    {"value": "500+", "label": "zufriedene Kunden"},
                    {"value": "4,9 ★", "label": "Bewertung"},
                ]
            },
        },
        {
            "key": "seit",
            "label": _("Seit Jahr"),
            "data": {
                "rows": [
                    {"value": "Seit 2012", "label": "für Sie da"},
                    {"value": "100 %", "label": "frisch gekocht"},
                    {"value": "4,9 ★", "label": "Bewertung"},
                ]
            },
        },
    ],
}


def cblock_insert_preset(btype: str, variant: str) -> dict:
    """UC6-6c: поля нового C-блока при вставке — демо-данные + оверрайды пресета.
    Неизвестный/пустой variant → стандарт (только демо). Возвращает block-item
    поля (data + width/pos/newline/visual); normalize дальше валидирует."""
    out = {"data": dict(CBLOCK_DEMO_DATA.get(btype, {}))}
    for v in CBLOCK_VARIANTS.get(btype, []):
        if v["key"] == variant:
            if btype == "list" and "title" not in v.get("data", {}):
                # LB-4d: демо-заголовок («Aktuelle Angebote») — про стандартный блок
                # акций; пресет без своего заголовка подписывается по выборке.
                out["data"].pop("title", None)
            out["data"].update(v.get("data", {}))
            for prop in ("width", "pos", "newline", "visual"):
                if prop in v:
                    out[prop] = v[prop]
            break
    return out


def _clean_cblock(item: dict) -> dict:
    """C-блок → {key, id, enabled, data}. id сохраняется (или генерится).

    LB-1: легаси-ключ переписывается в канонический тип (см. LEGACY_CBLOCK_ALIASES);
    ссылочные секции страниц (PAGE_REF_BLOCKS) проходят как есть."""
    key = cblock_type(item["key"]) or item["key"]
    bid = _s(item.get("id")) or uuid.uuid4().hex[:12]
    w = item.get("width")
    f = item.get("font")
    out = {
        "key": key,
        "id": bid,
        "enabled": bool(item.get("enabled", True)),
        "data": _clean_cblock_data(key, item.get("data")),
        "hidden_on": _clean_hidden_on(item.get("hidden_on")),  # SE-3c-mid
        "width": w if w in CBLOCK_WIDTHS else "contained",  # SE-3e + UC6-3
        "font": f if f in FONTS else "",  # H1.5
    }
    # UC6-3: положение узкого блока (w23/w12) в контейнере; дефолт (центр) —
    # без ключа, чтобы старые конфиги оставались байт-в-байт.
    if item.get("pos") in ("left", "right"):
        out["pos"] = item["pos"]
    # UC6-3a: принудительный перенос — узкий блок начинает НОВЫЙ ряд.
    if item.get("newline"):
        out["newline"] = True
    # UC6-6b: visual (тень/фон/отступ/радиус) на C-блоках — ключ добавляется
    # ТОЛЬКО при ненулевых значениях (старые конфиги байт-в-байт, golden живы).
    vis = _clean_visual(item.get("visual"))
    if vis["radius"] or vis["shadow"] or vis["background"] or vis["padding"]:
        out["visual"] = vis
    return out


# UC6-7: C-блоки на ЛЮБОЙ странице — отдельный хост page_blocks
# ({page_key: [cblock,…]}); `sections` остаётся home-only (golden-паритет).
# Whitelist страниц; legal сознательно исключён (право должно быть видимым —
# DACH-риск, решение uc2-3-плана).
PAGE_BLOCK_HOSTS = (
    "catalog",
    # FB-30.16 R5 (стратегия FB-31): «Alle Kategorien» — общие блоки страниц категорий без
    # своей схемы; пока не сохранены, действуют блоки каталога (копия при первом сохранении)
    "category",
    "events",
    "stay_rooms",
    "services",
    "cart",
    "event_detail",
    "product_detail",
    "service_detail",
    "stay_detail",
    "info",  # «Über uns» (M21.11: только она — у каждой страницы свой набор)
    "versand",  # M21.11: «Versand» — свой набор блоков
    "blog",
    # STU-14: страницы, у которых блоков не было вовсе. Каждый хост ОБЯЗАН выводиться
    # шаблоном витрины (замок `test_every_declared_block_host_is_actually_rendered`) —
    # иначе владелец ставит блок, сохраняет и не находит его на странице.
    "tours",  # /touren/
    "promos",  # /aktionen/ — единственный листинг без блоков
    "team",  # /team/ — раньше делили общий хост `info` с «О нас»…
    "gallery",  # /galerie/ — …и блок, добавленный там, не выводился нигде
    "reviews",  # /bewertungen/
    "blog_post",  # деталь статьи (индекс имел свой хост, деталь — нет)
    "loyalty",  # /treue/ — лендинги архетипа: доступны из «Seite ▾»…
    "gift",  # /gutschein/
    "anfrage",  # /anfrage/
    "message",  # /nachricht/ (контакт)
    "wishlist",  # /merkzettel/
    "combos",  # /kombi/
    "finder",  # /finder/
    "lookbook",  # /lookbook/<slug>/
    "promo_detail",  # FB-29 R2: страница акции — свои блоки (и место для баннеров)
    # FB-32 S6g-1: страницы без блоков — теперь со своей схемой
    "teachers",  # /lehrer/
    "event_calendar",  # /veranstaltung/kalender/
    "passes",  # /karten/
    "booking_slots",  # /termin/<ресурс>/ и /tisch/ — выбор времени
    "combo_detail",  # /kombi/<pk>/ — FB-32 S6g-3
    # FB-33 M2h: подтверждения (заказ, запись, номер, билет, стол) — один набор блоков
    "confirmation",
    # FB-33 M5a: страница 404 витрины; ключа нет — блоки по умолчанию (`page_rows`)
    "not_found",
    # FB-31 P3 R6: «Alle Angebotsgruppen» — общие блоки страниц групп акций (пока не
    # сохранены, группы показывают блоки обзора `/aktionen/`, как и раньше)
    "promo_group",
    # FB-33 стопка 19 M6d1: общие типы своих структур — «Lehrerseite» (`Teacher`) и
    # «Textseite» (`ContentPage`, решения 5 и 6); выводят их витрины M6d2 и M6e1
    "teacher_detail",
    "textseite",
)

# UC2-3(b) («да» владельца 2026-07-19): ссылочные секции-справочники — типы
# блоков, разрешённые ТОЛЬКО в page_blocks (страницы), НЕ в home-sections (там
# настоящие секции; normalize_sections их отбрасывает → golden целы). Рендер —
# готовый партиал секции с ГЛОБАЛЬНЫМ справочником site.<key> (контент один на
# весь сайт, правится в конструкторе главной — честная семантика «показать
# этот блок и здесь»).
# AF-2b: + формы (anfrage_ref — заявка, гейт jobs; message_ref — контакт-форма,
# гейт inbox) — рендер общих партиалов форм, POST в штатные приёмники.
PAGE_REF_BLOCKS = (
    "faq_ref",
    "team_ref",
    "gallery_ref",
    "testimonials_ref",
    "anfrage_ref",
    "message_ref",
)

# STU-12b: ЕДИНЫЕ переводимые имена типов C-блоков — библиотека блоков (инсертер),
# строки формы и крошка колонки называют тип одним словом (раньше строка формы
# печатала сырой ключ `image_text`). Ключи = REPEATABLE_BLOCKS + PAGE_REF_BLOCKS.
CBLOCK_LABELS = {
    "text": _("Text"),
    "image": _("Image"),
    "image_text": _("Image + text"),
    "button": _("Button"),
    "spacer": _("Spacer"),
    "promo": _("Promotion"),
    "list": _("Liste"),
    "stats": _("Numbers"),
    "newsletter": _("Newsletter"),
    "banner": _("Banner"),
    "textpage": _("Textseite"),
    "contact_card": _("Kontakt & Öffnungszeiten"),
    "visitenkarte": _("Visitenkarte"),  # FB-33 стопка 21 (21b)
    "week_plan": _("Wochenplan"),  # FB-34.13
    "rueckruf": _("Rückruf"),  # FB-33 стопка 21 (21c2)
    "promo_featured": _("Empfohlen"),  # FB-33 стопка 21 (21d2)
    "promo_ending": _("Endet bald"),
    "promo_upcoming": _("Demnächst"),
    "quick_links": _("Schnellzugriff"),
    "site_search": _("Suche"),
    "faq_ref": _("FAQ anzeigen"),
    "team_ref": _("Team anzeigen"),
    "gallery_ref": _("Galerie anzeigen"),
    "testimonials_ref": _("Stimmen anzeigen"),
    "anfrage_ref": _("Anfrage-Formular"),
    "message_ref": _("Kontaktformular"),
}


# Фидбэк 2026-08-26 («добавь на страницу кейтеринга галерею, отзывы, команду»):
# «catalog» — ОДИН хост на весь каталог, блоки появились бы и на /sortiment/, и на
# каждой странице категории. KAT-1 сделал категорию страницей, поэтому у неё может
# быть и свой набор блоков: хост «catalog:<slug>». Слаг — строгим паттерном
# (в site_config попадает только то, что похоже на слаг категории), число таких
# хостов ограничено, чтобы конфиг не рос без предела.
CATEGORY_HOST_PREFIX = "catalog:"
_MAX_CATEGORY_HOSTS = 120  # FB-31.7 B1b-2 (владелец): свои шаблоны категорий → свои хосты
_MAX_CONTENT_PAGE_HOSTS = 40
# Слаг — по семантике SlugField Django (буквы/цифры/дефис/подчёркивание,
# регистр значим): у живого тенанта категория вполне может называться
# «Sommer_2026», и узкий шаблон молча выбросил бы её блоки.
_CATEGORY_HOST_RE = re.compile(r"^catalog:[-\w]{1,60}$")
#: FB-31 P3 R6: своя схема одной группы акций — «promo_group:<md5 ключа группы>» (ключ
#: группы — свободный текст, в адрес хоста его не кладём)
PROMO_GROUP_HOST_PREFIX = "promo_group:"
_PROMO_GROUP_HOST_RE = re.compile(r"^promo_group:[0-9a-f]{32}\Z")
_MAX_PROMO_GROUP_HOSTS = 40
#: M21.11 (решение владельца): у КАЖДОЙ своей страницы свой набор блоков — хост
#: «seite:<slug>». Стопка 16 E10 (решение владельца 2026-11-26): алфавит — `SlugField`
#: модели (`ContentPage.slug`, A–Z и «_» приходят из импорта и админки), адреса не меняются.
#: ЕДИНСТВЕННЫЙ регэксп хоста своей страницы — читатели зовут `is_content_page_host`.
CONTENT_PAGE_HOST_RE = re.compile(r"^seite:[-a-zA-Z0-9_]{1,80}\Z")
#: FB-29.4b: СВОИ блоки объекта (товар, услуга), видимые только на его странице — хост
#: «product:<uuid hex>» / «service:<uuid hex>». Свой потолок: объектов тысячи, а конфиг
#: читается на каждом запросе. FB-33 M6b2: состав — вывод из единого реестра видов
#: (`object_structure.KINDS`, прежний поимённо: товар, услуга, номер, событие, акция, тур).
OBJECT_HOST_KINDS = object_structure.object_host_kinds()
_MAX_OBJECT_HOSTS = 120  # общий на все виды (товар, услуга, номер, событие, акция, тур)
_OBJECT_HOST_RE = re.compile(rf"^(?:{'|'.join(OBJECT_HOST_KINDS)}):[0-9a-f]{{32}}\Z")


def is_object_host(host) -> bool:
    return isinstance(host, str) and bool(_OBJECT_HOST_RE.match(host))


def object_hosts_full(config, host) -> bool:
    """Своих блоков у объектов уже столько, сколько хранит normalize, и у этого объекта
    их ещё нет — новый хост молча пропал бы при сохранении."""
    blocks = (config.get("page_blocks") or {}) if isinstance(config, dict) else {}
    if host in blocks:
        return False
    return sum(1 for k in blocks if is_object_host(k)) >= _MAX_OBJECT_HOSTS


def is_content_page_host(host) -> bool:
    """Хост блоков своей текстовой страницы `seite:<slug>` (`CONTENT_PAGE_HOST_RE`)."""
    return isinstance(host, str) and bool(CONTENT_PAGE_HOST_RE.match(host))


def is_page_block_host(host) -> bool:
    """UC6-7 + KAT-1: допустимый хост page_blocks — фикс-страница или категория."""
    if not isinstance(host, str):
        return False
    if len(host) > 100:
        return False
    return (
        host in PAGE_BLOCK_HOSTS
        or bool(_CATEGORY_HOST_RE.match(host))
        or is_content_page_host(host)
        or bool(_OBJECT_HOST_RE.match(host))
        or bool(_PROMO_GROUP_HOST_RE.match(host))
    )


def is_promo_group_host(host) -> bool:
    return isinstance(host, str) and bool(_PROMO_GROUP_HOST_RE.match(host))


def promo_group_host(key) -> str:
    """Хост своих блоков группы акций по её ключу ("" — пустой ключ)."""
    import hashlib

    # ключ — как хранит акция и как приходит в `?gruppe=` (без обрезки: иначе «Sale» и
    # «Sale » делили бы один хост при разных выборках, ревью R6)
    if not isinstance(key, str) or not key.strip():
        return ""
    return PROMO_GROUP_HOST_PREFIX + hashlib.md5(key.encode(), usedforsecurity=False).hexdigest()


def shared_promo_group_host(config: dict) -> str:
    """FB-31 P3 R6: чьи блоки показывает группа без своей схемы — «Alle Angebotsgruppen»,
    если сохранена, иначе обзор акций (как до R6)."""
    blocks = (config or {}).get("page_blocks") or {}
    return "promo_group" if isinstance(blocks, dict) and "promo_group" in blocks else "promos"


# LB-2 (план lb-list-blocks §11, решение владельца Р-1а): страницы с ОСНОВНЫМ списком
# (фильтры, поиск, страницы). Их блоки стоят над или под ним: маркер `{"key": "main"}`
# в page_blocks[хост] делит блоки на «до списка» и «после». Маркер первым = вид, как
# раньше (все блоки под списком), поэтому в этом положении он не хранится.
MAIN_LIST_HOSTS = (
    "catalog",
    "category",
    "promos",
    "services",
    "stay_rooms",
    "events",
    "tours",
    "combos",
    "lookbook",
    "wishlist",
    "blog",
    "reviews",
    "promo_group",  # FB-31 P3 R6: страница группы акций — тот же список акций
    # FB-31 P4 R8: «Team» и «Galerie» — ★ = список людей / фото (вид «nur hier»)
    "team",
    "gallery",
)
MAIN_LIST_KEY = "main"


def has_main_list(host) -> bool:
    """Есть ли у страницы хоста основной список (листинги + страницы категорий)."""
    if not isinstance(host, str):
        return False
    return (
        host in MAIN_LIST_HOSTS
        or bool(_CATEGORY_HOST_RE.match(host))
        or bool(_PROMO_GROUP_HOST_RE.match(host))
    )


def is_main_marker(item) -> bool:
    return isinstance(item, dict) and item.get("key") == MAIN_LIST_KEY


# FB-31 P0: поля маркера ★ — вид основного списка, который раньше задавал шаблон страницы
# (`catalog_page_style`): «Darstellung» элементов, полка «Im Fokus» и подсказка сетки LAY-5.
MAIN_MARKER_STYLES = ("raster", "schaufenster", "magazin", "mosaik", "preisliste")
MAIN_MARKER_GRIDS = ("cols2", "cols4", "cols5", "cols6", "preisliste")


def clean_main_marker(item, host: str = "") -> dict:
    """Маркер ★ с известными полями вида; мусор отбрасывается (presence-minimal). У страниц
    с поверхностью осей (FB-31 P3: акции) поля ★ — оси этой поверхности."""
    out = {"key": MAIN_LIST_KEY}
    if not isinstance(item, dict):
        return out
    surface = part_surface(host)
    if surface is not None:
        for axis in surface.axes:
            if axis.key == MAIN_LIST_KEY and axis.accepts(item.get(axis.field)):
                out[axis.field] = item[axis.field]
        return out
    if item.get("style") in MAIN_MARKER_STYLES:
        out["style"] = item["style"]
    if item.get("focus") is True:
        out["focus"] = True
    if item.get("grid") in MAIN_MARKER_GRIDS:
        out["grid"] = item["grid"]
    return out


#: FB-30.16: навигационные виды блока «Kategorien» на странице каталога (у списка категорий
#: главной их нет); единый реестр — его читает и `apps/catalog/catalog_parts`.
CATALOG_CATEGORY_VIEWS = ("regale", "tabs", "index", "side", "wegweiser")
#: «Automatisch» — владелец явно выбрал обычный вид (плитки/чипы) поверх кода шаблона.
CATALOG_CATEGORY_AUTO = "auto"
#: FB-30.16 R5b: строки шапки и сетов страницы каталога/категорий (вид — в `style`)
CATALOG_HEAD_KEY = "page_head"
CATALOG_SETS_KEY = "combos"
CATALOG_PART_STYLES = {
    "categories": (*CATALOG_CATEGORY_VIEWS, CATALOG_CATEGORY_AUTO),
    CATALOG_HEAD_KEY: ("aus", "titelbild"),
    CATALOG_SETS_KEY: ("below", "above"),
}


#: FB-31.7 B1b: код шаблона уровня сайта → хост его строк и путь старого ключа
PAGE_TEMPLATE_HOSTS = {
    "catalog_page_style": ("catalog", ("catalog_page_style",)),
    # «Alle Kategorien» (B1b-2): переносится только ВМЕСТЕ со своими шаблонами категорий —
    # строки общего шаблона перекрыли бы `Category.page_style`, а свой шаблон обязан
    # побеждать (ревью B1b-1). Поэтому перенос уровня сайта его пропускает (OBJECT_BOUND).
    "category_page_style": ("category", ("site_defaults", "category_page_style")),
    "promo_page_style": ("promos", ("promo_page_style",)),
    "promo_group_style": ("promo_group", ("site_defaults", "promo_group_style")),
    "promo_detail_style": ("promo_detail", ("site_defaults", "promo_detail_style")),
}


#: шаблоны, чей перенос связан с объектами (своими кодами) — не переносятся сами по себе
OBJECT_BOUND_TEMPLATE_KEYS = frozenset({"category_page_style"})


def _pp_surface(host: str):
    from apps.promotions import promo_parts

    return {
        "promos": promo_parts.PROMOS,
        "promo_group": promo_parts.PROMO_GROUP,
        "promo_detail": promo_parts.PROMO_DETAIL,
    }.get(host)


class TemplateNotExpressible(ValueError):
    """Шаблон нельзя записать строками без смены вида (скрытая строка оси, которую заменял
    бы код) — выбор не принимается, настройки не меняются (ревью B1b-1: молча терялся)."""


def set_page_template(cfg: dict, code_key: str, code: str) -> dict:
    """FB-31.7 B1b: владелец выбрал шаблон страницы — он пишется СТРОКАМИ схемы (оси), а
    старый ключ снимается (иначе пустой «Standard» снова отдал бы ось старому коду). Свои
    блоки и их порядок не трогаются, их переводы едут за ними. Копия.
    `TemplateNotExpressible` — шаблон строками не выразить (настройки не тронуты)."""
    from apps.catalog import catalog_parts
    from apps.core import page_axes_migration
    from apps.core import page_parts as pp

    host, path = PAGE_TEMPLATE_HOSTS[code_key]
    out = dict(cfg or {})
    if len(path) == 1:
        out.pop(path[0], None)
    else:
        parent = dict(out.get(path[0]) or {}) if isinstance(out.get(path[0]), dict) else {}
        parent.pop(path[1], None)
        out[path[0]] = parent
    norm = normalize(out)
    if is_shared_catalog_host(host):
        # шаблон — решение владельца целиком: вид «Kategorien» тоже (строка включается)
        rows = catalog_parts.write_rows(
            page_rows(norm, host), catalog_parts.from_code(code), root=host == "catalog"
        )
    else:
        s = _pp_surface(host)
        dropped = drop_page_views({**out, "page_blocks": norm.get("page_blocks") or {}}, host)
        base = (dropped.get("page_blocks") or {}).get(host) or []
        rows = pp.materialize_rows(s, base, code) if code else base
        if rows is None:
            raise TemplateNotExpressible(code_key)
    return page_axes_migration._with_host_rows(out, norm, host, rows)


def page_template_parts(cfg: dict, code_key: str):
    """Оси страницы шаблона `code_key`, как их видит посетитель (строки поверх старого ключа)."""
    from apps.catalog import catalog_parts
    from apps.core import page_parts as pp

    host, path = PAGE_TEMPLATE_HOSTS[code_key]
    cfg = cfg if isinstance(cfg, dict) else {}
    node = cfg
    for part in path:
        node = node.get(part) if isinstance(node, dict) else None
    from apps.core.page_axes_migration import read_old

    old = read_old(node) if isinstance(node, str) else ""  # FB-31.7 B3b: ключ не читается
    if is_shared_catalog_host(host):
        parts = catalog_parts.effective(cfg, host, code=old)
        if host == "catalog" and parts.head and catalog_parts.legacy_code(parts) == "sets":
            # правило витрины корня: у «sets» шапка видна, только если её включили строкой
            rows = page_rows(cfg, host)
            if not any(
                r.get("key") == catalog_parts.HEAD_KEY and not r.get("id") and r.get("style")
                for r in rows
            ):
                from dataclasses import replace

                parts = replace(parts, head="")
        return parts
    s = _pp_surface(host)
    return pp.effective(s, cfg, host, code=old)


def page_template_is(cfg: dict, code_key: str, code: str) -> bool:
    """Видит ли посетитель ровно шаблон `code` (по осям, не по ближайшему коду — ревью B1b-1)."""
    from apps.catalog import catalog_parts
    from apps.core import page_parts as pp

    host, _path = PAGE_TEMPLATE_HOSTS[code_key]
    parts = page_template_parts(cfg, code_key)
    if is_shared_catalog_host(host):
        want = catalog_parts.from_code(code)
        if host == "catalog" and code == "sets":
            want = catalog_parts.Parts(sets="above")  # у корня «sets» шапки не видно
        return parts == want
    return parts == pp.from_code(_pp_surface(host), code)


def page_template_code(cfg: dict, code_key: str) -> str:
    """FB-31.7 B1b: шаблон, который сейчас видит посетитель, — по строкам поверх старого
    ключа (тем же правилом, что витрина)."""
    from apps.catalog import catalog_parts
    from apps.core import page_parts as pp

    host, path = PAGE_TEMPLATE_HOSTS[code_key]
    cfg = cfg if isinstance(cfg, dict) else {}
    node = cfg
    for part in path:
        node = node.get(part) if isinstance(node, dict) else None
    from apps.core.page_axes_migration import read_old

    old = read_old(node) if isinstance(node, str) else ""  # FB-31.7 B3b: ключ не читается
    if is_shared_catalog_host(host):
        parts = catalog_parts.effective(cfg, host, code=old)
        code = catalog_parts.legacy_code(parts)
        if host == "catalog" and parts.sets == "above" and not parts.head:
            code = "sets"
        return code
    s = _pp_surface(host)
    return pp.legacy_code(s, pp.effective(s, cfg, host, code=old))


def drop_catalog_views(cfg: dict, host: str = "catalog") -> dict:
    """FB-30.16 (ревью R4): владелец выбрал шаблон каталога в Студии/«Seitenvorlage» — это
    его последнее решение: виды блоков каталога, выбранные раньше в «Seitenaufbau»
    (вид «Kategorien», вид/сетка ★), снимаются, чтобы шаблон снова действовал. Копия."""
    cfg = dict(cfg or {})
    blocks = dict(cfg.get("page_blocks") or {})
    rows = blocks.get(host)
    if not isinstance(rows, list):
        return cfg
    kept = []
    for row in rows:
        if isinstance(row, dict) and row.get("key") == "categories" and not row.get("id"):
            continue
        if is_main_marker(row):
            row = {k: v for k, v in row.items() if k not in ("style", "grid", "focus")}
        kept.append(row)
    blocks[host] = kept
    cfg["page_blocks"] = blocks
    return cfg


def _detail_anchor_keys(host) -> frozenset:
    from apps.core import detail_parts

    return detail_parts.anchor_keys(host) if isinstance(host, str) else frozenset()


def _axis_section_keys(host) -> frozenset:
    from apps.core import detail_parts

    return (
        detail_parts.AXIS_SECTIONS.get(host, frozenset()) if isinstance(host, str) else frozenset()
    )


def compact_section_rows(blocks: list, anchor_keys, axis_keys=frozenset()) -> list:
    """FB-32 S6f: `_compact_detail_anchors` + строки осей-разделов: голая строка оси (без
    вида) хранится только как место — пока стоят якоря; без них она ничего не значит."""
    blocks = _compact_detail_anchors(blocks, anchor_keys)
    if axis_keys and not any(
        b.get("key") in anchor_keys and not b.get("id") for b in blocks if isinstance(b, dict)
    ):
        blocks = [
            b
            for b in blocks
            if not (
                isinstance(b, dict)
                and b.get("key") in axis_keys
                and not b.get("id")
                and not b.get("style")
            )
        ]
    return blocks


def _compact_detail_anchors(blocks: list, anchor_keys) -> list:
    """FB-31 P5: каноническая форма — якоря разделов не хранятся, если ни один свой блок не
    стоит между разделами (все — после последнего якоря = прежний хвост страницы)."""
    last = max(
        (i for i, b in enumerate(blocks) if b.get("key") in anchor_keys and not b.get("id")),
        default=-1,
    )
    if last < 0:
        return blocks
    before_last = [b for b in blocks[:last] if b.get("id")]
    if before_last:
        return blocks
    return [b for b in blocks if b.get("id") or b.get("key") not in anchor_keys]


def is_shared_catalog_host(host) -> bool:
    """FB-33 стопка 15 M5e-3: ОБЩАЯ страница каталога — корень или «Alle Kategorien» (не своя
    схема одной категории: у неё нет своего кода шаблона и своего ключа Студии)."""
    return host in ("catalog", "category")


def is_catalog_host(host) -> bool:
    """FB-33 стопка 15 M5e-3: страница каталога — корень (`catalog`), «Alle Kategorien»
    (`category`) или своя схема одной категории (`catalog:<slug>`). Один предикат для строк,
    видов и окон этих страниц (замок `test_one_catalog_predicate`)."""
    return isinstance(host, str) and (
        is_shared_catalog_host(host) or bool(_CATEGORY_HOST_RE.match(host))
    )


def page_builtin_keys(host) -> frozenset:
    """FB-31 P0: какие встроенные строки-списки (как на главной) может хранить страница.
    Пилот — каталог и его категории: блок «Kategorien»; P3 — строки осей страниц акций."""
    if is_catalog_host(host):
        return frozenset({"categories", CATALOG_HEAD_KEY, CATALOG_SETS_KEY})
    surface = part_surface(host)
    if surface is not None:
        # FB-32 S6f: и якоря разделов детали акции («Weitere Aktionen») — их рисует страница
        from apps.core import detail_parts

        keys = frozenset(surface.keys()) | detail_parts.anchor_keys(host)
        return keys | frozenset(PROMO_STRIP_KEYS) if host == "promos" else keys
    # FB-31 P5: строки-якоря разделов детали (порядок и видимость — в `<module>_detail`)
    from apps.core import detail_parts

    return frozenset(detail_parts.section_keys(host)) if isinstance(host, str) else frozenset()


#: FB-31 P3: хосты страниц акций → поверхность осей (`apps/promotions/promo_parts.py`)
_PROMO_SURFACE_HOSTS = {"promos": "promos", "promo_detail": "promo", "promo_group": "promo_group"}


def part_surface(host):
    """Поверхность осей блоков страницы хоста (`apps/core/page_parts.Surface`) или None.
    Каталог — свой модуль (`catalog_parts`) до уборки P6."""
    if not isinstance(host, str):
        return None
    name = _PROMO_SURFACE_HOSTS.get(host)
    if name is None and host.startswith("promo:") and is_object_host(host):
        name = "promo"
    if name is None and is_promo_group_host(host):
        name = "promo_group"
    if name is None:
        # FB-31 P4: девять листингов (хост номеров — `stay_rooms`), «Team», «Galerie»
        from apps.core import listing_parts

        return listing_parts.BY_HOST.get(host)
    from apps.promotions import promo_parts

    return promo_parts.SURFACES[name]


def part_styles(host, key) -> tuple:
    """Допустимые виды встроенной строки `key` на хосте (явное «как обычно» — тоже вид)."""
    if is_catalog_host(host):
        return CATALOG_PART_STYLES.get(key, ())
    surface = part_surface(host)
    if surface is None:
        return ()
    out: list[str] = []
    for axis in surface.axes:
        if axis.key == key and axis.field == "style":
            out += [v for v in (axis.off, *axis.values) if v]
    return tuple(out)


def drop_page_views(cfg: dict, host: str) -> dict:
    """FB-31 P3: владелец выбрал шаблон страницы в Студии/кабинете — виды её блоков,
    выбранные раньше в «Seitenaufbau», снимаются, чтобы шаблон снова действовал. Копия."""
    surface = part_surface(host)
    if surface is None:
        return drop_catalog_views(cfg, host)
    cfg = dict(cfg or {})
    blocks = dict(cfg.get("page_blocks") or {})
    rows = blocks.get(host)
    if not isinstance(rows, list):
        return cfg
    keys = set(surface.keys())
    fields = {a.field for a in surface.axes if a.key == MAIN_LIST_KEY}
    # FB-32 S6f: строка оси, которая ещё и место раздела (при якорях) — остаётся без вида,
    # иначе выбор шаблона перенёс бы свои блоки над «Angebot»
    places = (
        _axis_section_keys(host)
        if any(
            isinstance(r, dict) and r.get("key") in _detail_anchor_keys(host) and not r.get("id")
            for r in rows
        )
        else frozenset()
    )
    kept = []
    for row in rows:
        if isinstance(row, dict) and row.get("key") in places and not row.get("id"):
            kept.append({"key": row["key"]})
            continue
        if isinstance(row, dict) and row.get("key") in keys and not row.get("id"):
            continue
        if is_main_marker(row):
            row = {k: v for k, v in row.items() if k not in fields}
        kept.append(row)
    blocks[host] = kept
    cfg["page_blocks"] = blocks
    return cfg


def split_at_main(blocks) -> tuple[list, list]:
    """(над основным списком, под ним). Без маркера — всё под списком, как раньше."""
    blocks = list(blocks or [])
    for i, item in enumerate(blocks):
        if is_main_marker(item):
            return blocks[:i], blocks[i + 1 :]
    return [], blocks


def main_list_sequence(host, blocks) -> list:
    """Блоки хоста с маркером на своём месте — неявный маркер встаёт первым.

    По этой последовательности нумеруют строки панели и вставка без перезагрузки:
    «Position» основного списка всегда видна владельцу, даже пока маркер не хранится.
    """
    blocks = list(blocks or [])
    if has_main_list(host) and not any(is_main_marker(b) for b in blocks):
        blocks = [{"key": MAIN_LIST_KEY}, *blocks]
    # FB-30.16 R4: на странице каталога блок «Kategorien» стоит всегда и прямо над ★ — так
    # он и рисуется на витрине (навигация категорий прикреплена к списку товаров).
    # FB-33 стопка 15 M5e-3: и у своей схемы одной категории — те же строки, что у общей
    if is_catalog_host(host):

        def _take(key):
            row = next((b for b in blocks if b.get("key") == key and not b.get("id")), None)
            return row, [b for b in blocks if b is not row]

        cat, blocks = _take("categories")
        head, blocks = _take(CATALOG_HEAD_KEY)
        sets, blocks = _take(CATALOG_SETS_KEY)
        at = next(i for i, b in enumerate(blocks) if is_main_marker(b))
        blocks.insert(at, cat or {"key": "categories", "enabled": True})
        # шапка — первой строкой (на витрине она над всем); сеты — над категориями
        # или сразу под ★, как их рисует страница
        blocks.insert(0, head or {"key": CATALOG_HEAD_KEY, "enabled": True})
        sets = sets or {"key": CATALOG_SETS_KEY, "enabled": True}
        at = next(i for i, b in enumerate(blocks) if is_main_marker(b))
        if sets.get("style") == "above":
            blocks.insert(at - 1, sets)
        else:
            blocks.insert(at + 1, sets)
        return blocks
    # FB-31 P3: строки осей страниц акций — шапка первой, навигация групп прямо над ★,
    # «Angebot» детали — первой (на витрине предложение стоит над своими блоками)
    surface = part_surface(host)
    if surface is not None:
        pinned = {}
        for key in surface.keys():
            row = next((b for b in blocks if b.get("key") == key and not b.get("id")), None)
            blocks = [b for b in blocks if b is not row]
            pinned[key] = row or {"key": key, "enabled": True}
        if CATALOG_HEAD_KEY in pinned:
            blocks.insert(0, pinned.pop(CATALOG_HEAD_KEY))
        # FB-33 стопка 21 (21d2, проверочный круг M1): витрина рисует полосы вплотную к ★ —
        # над списком после всех блоков над ним, под списком до всех блоков под ним; схема
        # показывает их там же (шаг через C-блок на своей стороне ★ порядка не меняет)
        star = next((i for i, b in enumerate(blocks) if is_main_marker(b)), None)
        if host == "promos" and star is not None:

            def _is_strip(b):
                return not b.get("id") and b.get("key") in PROMO_STRIP_KEYS

            top, bottom = blocks[:star], blocks[star + 1 :]
            blocks = [
                *[b for b in top if not _is_strip(b)],
                *[b for b in top if _is_strip(b)],
                blocks[star],
                *[b for b in bottom if _is_strip(b)],
                *[b for b in bottom if not _is_strip(b)],
            ]
        at = next((i for i, b in enumerate(blocks) if is_main_marker(b)), None)
        # FB-33 стопка 21 (21d2, ревью M4): полосы прямо над ★ витрина рисует под навигацией
        # групп (в сетке списка) — навигация встаёт над ними
        while (
            host == "promos"
            and at
            and not blocks[at - 1].get("id")
            and blocks[at - 1].get("key") in PROMO_STRIP_KEYS
        ):
            at -= 1
        for row in pinned.values():
            if at is None:
                blocks.insert(0, row)
            else:
                blocks.insert(at, row)
                at += 1
    return blocks


def page_rows(config: dict, host: str) -> list:
    """Сохранённые блоки хоста; у «Alle Kategorien» (`category`), пока она не сохранена, —
    блоки каталога (так их и показывает витрина категорий)."""
    blocks = (config or {}).get("page_blocks") or {}
    if host == "category" and "category" not in blocks:
        return list(blocks.get("catalog") or [])
    # FB-31 P3 R6: группа акций без своих блоков — общие группы, затем обзор акций. От
    # обзора берутся только свои блоки и место ★ (его строки осей группе чужие).
    if is_promo_group_host(host) and host not in blocks:
        return page_rows(config, "promo_group")
    if host == "promo_group" and "promo_group" not in blocks:
        return [
            {"key": MAIN_LIST_KEY} if is_main_marker(b) else b
            for b in blocks.get("promos") or []
            if isinstance(b, dict) and (b.get("id") or is_main_marker(b))
        ]
    # FB-33 M5a: страница 404, пока её не правили, — «Suche» и «Beliebt»; ключ есть (и пуст)
    # — ровно то, что сохранено
    if host == "not_found" and "not_found" not in blocks:
        from apps.core import not_found_page

        return not_found_page.default_rows()
    rows = list(blocks.get(host) or [])
    # FB-33 стопка 21 (21c2, ревью плана №4): «Anfrage» без строки «Rückruf» (старый конфиг,
    # страницу не правили) — блок стоит умолчанием в хвосте, как раньше его ставил шаблон;
    # строка сохранена, в том числе скрытая, — ровно она. Переноса данных нет.
    if host == RUECKRUF_HOST and not any(
        isinstance(b, dict) and b.get("key") == RUECKRUF_BLOCK for b in rows
    ):
        rows.append(rueckruf_default_row())
    # FB-33 стопка 21 (21d2, ревью плана №5; ревью среза H1/M4): «Promos» без строк полос
    # (старый конфиг) — полосы стоят умолчанием сразу ПЕРЕД маркером списка: витрина рисует
    # строки полос до ★ над списком (как их рисовал шаблон), после ★ — под ним. Маркера нет
    # (неявный ★ стоит первым, блоки под списком) — полосы и ★ встают в начало. Строка
    # сохранена, в том числе скрытая, — ровно она. Переноса данных нет (деплой-шаг
    # `page_axes_migration.template_rows` умолчания не материализует).
    if host == "promos" and not any(
        isinstance(b, dict) and b.get("key") in PROMO_STRIP_KEYS for b in rows
    ):
        defaults = [promo_strip_row(key) for key in PROMO_STRIP_DEFAULT_ORDER]
        at = next((i for i, b in enumerate(rows) if is_main_marker(b)), None)
        if at is None:
            rows[0:0] = [*defaults, {"key": MAIN_LIST_KEY}]
        else:
            rows[at:at] = defaults
    return rows


#: порядок полос по умолчанию на странице акций: выделенное, срочное, будущее
PROMO_STRIP_DEFAULT_ORDER = PROMO_STRIP_KEYS


def promo_strip_row(key: str, enabled: bool = True) -> dict:
    """Встроенная строка полосы страницы акций в хранимой форме (свежая копия)."""
    return {"key": key, "enabled": bool(enabled)}


def rueckruf_visible_row(config: dict) -> dict | None:
    """Первая ВИДИМАЯ строка «Rückruf» страницы «Anfrage» (с умолчанием строк хоста): включена
    и не скрыта ни на одном устройстве. Её якорь — единственное место, куда можно вести
    плитку «Rückruf anfordern», GET приёмника и его запасной переход; нет строки — `None`."""
    for row in page_rows(config, RUECKRUF_HOST):
        if (
            isinstance(row, dict)
            and row.get("key") == RUECKRUF_BLOCK
            and row.get("enabled", True)
            and not row.get("hidden_on")
        ):
            return row
    return None


def rueckruf_default_row() -> dict:
    """Строка «Rückruf» страницы «Anfrage» по умолчанию — в хранимой форме (свежая копия)."""
    return _clean_cblock({"key": RUECKRUF_BLOCK, "id": RUECKRUF_DEFAULT_ID, "enabled": True})


def shared_category_host(config: dict) -> str:
    """Хост блоков страниц категорий без своей схемы: «Alle Kategorien», если сохранена,
    иначе каталог."""
    return "category" if "category" in ((config or {}).get("page_blocks") or {}) else "catalog"


def category_host(slug) -> str:
    """Хост блоков страницы категории (пустой слаг → «», рендер тихо пропустит)."""
    slug = _s(slug)
    host = f"{CATEGORY_HOST_PREFIX}{slug}"
    return host if _CATEGORY_HOST_RE.match(host) else ""


def has_own_schema(config, host) -> bool:
    """FB-27 R7: есть ли у страницы категории СВОЯ схема — хотя бы один свой блок
    (включая скрытые) в её хосте. `config` — НОРМАЛИЗОВАННЫЙ: по сырому ответ расходился
    бы с тем, что рисует витрина (маркер основного списка, неизвестные типы, хост сверх
    потолка), и страница осталась бы вовсе без блоков."""
    if not isinstance(config, dict) or not isinstance(host, str):
        return False
    if not _CATEGORY_HOST_RE.match(host):
        return False
    blocks = (config.get("page_blocks") or {}).get(host)
    return isinstance(blocks, list) and any(isinstance(b, dict) and b.get("id") for b in blocks)


def category_hosts_full(config, host) -> bool:
    """FB-27 R7: своих схем категорий уже столько, сколько хранит normalize, и у этой
    категории её ещё нет — новая схема молча пропала бы при сохранении."""
    blocks = (config.get("page_blocks") or {}) if isinstance(config, dict) else {}
    if host in blocks:
        return False
    return sum(1 for k in blocks if _CATEGORY_HOST_RE.match(str(k))) >= _MAX_CATEGORY_HOSTS


def _page_block_hosts(raw: dict) -> list:
    """Хосты для нормализации: фикс-whitelist + категорийные из самого конфига
    (детерминированный порядок — фикс-хосты, затем категории по алфавиту)."""
    extra = sorted(k for k in raw if is_page_block_host(k) and k not in PAGE_BLOCK_HOSTS)
    # FB-27 R7: у категорий и своих страниц потолки РАЗДЕЛЬНЫЕ — раньше общий срез по
    # алфавиту первым выбрасывал блоки текстовых страниц («catalog:» раньше «seite:»).
    cats = [k for k in extra if k.startswith(CATEGORY_HOST_PREFIX)]
    # FB-33 S2 (19-cap-order): потолок объектных хостов общий — при переполнении режутся
    # хосты видов, что в реестре дальше (новые виды), а не `product:` по алфавиту
    objects = sorted(
        (k for k in extra if is_object_host(k)),
        key=lambda k: (OBJECT_HOST_KINDS.index(k.split(":", 1)[0]), k),
    )
    if len(objects) > _MAX_OBJECT_HOSTS:
        # ревью S2: переполнение не молча — число и виды отрезанных (без хостов и текста)
        cut = objects[_MAX_OBJECT_HOSTS:]
        log.warning(
            "siteconfig: object host cap %s reached, dropped %s hosts of kinds %s",
            _MAX_OBJECT_HOSTS,
            len(cut),
            ",".join(sorted({k.split(":", 1)[0] for k in cut})),
        )
    groups = [k for k in extra if is_promo_group_host(k)]
    pages = [
        k
        for k in extra
        if not k.startswith(CATEGORY_HOST_PREFIX)
        and not is_object_host(k)
        and not is_promo_group_host(k)
    ]
    return (
        list(PAGE_BLOCK_HOSTS)
        + cats[:_MAX_CATEGORY_HOSTS]
        + pages[:_MAX_CONTENT_PAGE_HOSTS]
        + objects[:_MAX_OBJECT_HOSTS]
        + groups[:_MAX_PROMO_GROUP_HOSTS]
    )


#: FB-33 M2h / M5a: хосты без блоков с полями ввода (подтверждение — рядом данные сделки;
#: 404 — страница любого битого адреса, без cookie)
FORMLESS_HOSTS = ("confirmation", "not_found")
#: FB-33 M5a: хосты, чей ПУСТОЙ список хранится — сам ключ значит «сохранена» (иначе
#: «удалил все блоки» молча вернуло бы блоки по умолчанию или общие)
KEEP_EMPTY_HOSTS = ("category", "promo_group", "not_found")


log = logging.getLogger(__name__)


def _log_dropped(key: str, host: str) -> None:
    """Стопка 14 E8 (ревью): снятие блока «только 404» оставляет след (хост, без ПДн)."""
    if key in NOT_FOUND_ONLY_BLOCKS:
        log.info("siteconfig: dropped %s from %s", key, host)


#: FB-33 стопка 14 E8: блоки только для страницы 404 (поле поиска — на прочих страницах поиск
#: стоит в шапке); на любом другом хосте, включая главную, их нет
NOT_FOUND_ONLY_BLOCKS = frozenset({"site_search"})


#: FB-33 стопка 21 (21b, ревью плана №19 и ревью среза): страницы, где визитка уже стоит
#: колонкой шаблона (`anfrage.html`, `message_contact.html`, `promotion_detail.html`) — блок
#: «Visitenkarte» дублировал бы её (сверка с шаблонами — замок `test_fb33_s21_21b`)
CARD_COLUMN_HOSTS = ("anfrage", "message", "promo_detail")


def banned_blocks(host: str) -> frozenset:
    """Блоки, которых на хосте нет: у подтверждения — блоки с полями ввода, у страницы 404 —
    они же и «Liste»; «Suche» (`NOT_FOUND_ONLY_BLOCKS`) — везде, кроме 404 (главная —
    `"home"`); «Rückruf» — ещё и на главной (`HOME_BANNED_BLOCKS`: кука «Rückruf» уводит
    ответ мимо её кэша; снятие запрета — задача `se5a1-rueckruf-home`); «Visitenkarte» — на хостах с колонкой визитки (`CARD_COLUMN_HOSTS`). Один
    вопрос для normalize, показа и «+ Block». Хост своей структуры объекта (`promo:<hex>`)
    отвечает запретами хоста своего типа (`promo_detail`) — проверочный круг 21b."""
    if is_object_host(host):
        from apps.core import object_structure

        kind = object_structure.KINDS.get(host.split(":", 1)[0])
        host = (kind.shared if kind is not None else "") or host
    if host == "not_found":
        from apps.core import not_found_page

        return not_found_page.FORM_BLOCKS
    if host in FORMLESS_HOSTS:
        from apps.core.confirmation_page import FORM_BLOCKS

        return FORM_BLOCKS | NOT_FOUND_ONLY_BLOCKS
    if host == "promos":  # 21d2: на странице акций полосы — её строки, не C-блоки
        return NOT_FOUND_ONLY_BLOCKS | frozenset(PROMO_STRIP_KEYS)
    if host == "promo_group" or is_promo_group_host(host):
        # 21d2 (ревью M3, LB-3): на странице группы акций полосы всего магазина дублировали бы
        # выдачу — как блоки «Liste» с акциями, которые там прячет `pb_hide_promo_lists`
        return NOT_FOUND_ONLY_BLOCKS | frozenset(PROMO_STRIP_KEYS)
    if host == "home":
        return NOT_FOUND_ONLY_BLOCKS | HOME_BANNED_BLOCKS
    if host in CARD_COLUMN_HOSTS:
        return NOT_FOUND_ONLY_BLOCKS | {"visitenkarte"}
    return NOT_FOUND_ONLY_BLOCKS


def normalize_page_blocks(raw) -> dict:
    """UC6-7: привести page_blocks к {host: [cblock,…]} — whitelist хостов,
    каждый блок через _clean_cblock, кап _MAX_CBLOCKS на страницу.
    Пусто → {} (ключ в normalize добавляется presence-minimal — golden живы)."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for key in _page_block_hosts(raw):
        items = raw.get(key)
        if not isinstance(items, list):
            continue
        blocks = []
        # LB-2: маркер основного списка — только на страницах с таким списком, один,
        # вне капа блоков. Позиция = сколько блоков стоит над списком. FB-31 P0: маркер
        # несёт поля вида (`clean_main_marker`).
        main_at = None
        marker = {"key": MAIN_LIST_KEY}
        can_main = has_main_list(key)
        builtin_ok = page_builtin_keys(key)
        builtin_seen = set()
        anchor_keys = _detail_anchor_keys(key)
        axis_keys = _axis_section_keys(key)
        # FB-33 M2h-5 (ревью): на подтверждении блоков с формами нет — любой писатель
        # (импорт шаблона, Студия, ассистент, старый конфиг) их здесь не сохранит
        # FB-33 M5a: то же на странице 404
        banned = banned_blocks(key)
        dropped = False  # стопка 14 E8 (ревью): снят запрещённый блок — пустой список хранится
        # FB-32 S6f: голая строка оси хранится как место, если есть якоря разделов
        keep_bare = axis_keys and any(
            isinstance(i, dict) and i.get("key") in anchor_keys and not i.get("id") for i in items
        )
        for item in items:
            # FB-31 P5: якорь раздела детали — только позиция (без полей), один на раздел
            bkey = item.get("key") if isinstance(item, dict) else None
            if bkey in anchor_keys and not item.get("id"):
                if bkey not in builtin_seen:
                    builtin_seen.add(bkey)
                    blocks.append({"key": bkey})
                continue
            if is_main_marker(item):
                if can_main and main_at is None:
                    main_at = len(blocks)
                    marker = clean_main_marker(item, key)
                continue
            # FB-31 P0: встроенная строка-список (как на главной) — одна на ключ, чистится
            # тем же `_section_entry`, что секции главной.
            bkey = item.get("key") if isinstance(item, dict) else None
            # FB-33 стопка 21 (21d2): строка полосы акций — ключ и «включена»; скрытая хранится
            if bkey in PROMO_STRIP_KEYS and key == "promos" and not item.get("id"):
                if bkey not in builtin_seen:
                    builtin_seen.add(bkey)
                    blocks.append(promo_strip_row(bkey, item.get("enabled", True)))
                continue
            if bkey in builtin_ok and not (bkey in PROMO_STRIP_KEYS and item.get("id")):
                if bkey not in builtin_seen:
                    builtin_seen.add(bkey)
                    if bkey == "categories":
                        entry = _section_entry(bkey, bool(item.get("enabled", True)), item)
                    else:  # шапка и сеты — только вид, без полей секции главной
                        entry = {"key": bkey, "enabled": True}
                    if item.get("style") in part_styles(key, bkey):
                        entry["style"] = item["style"]
                    elif bkey != "categories":
                        entry.pop("style", None)
                    # FB-30.16 R4: строка без выбранного вида ничего не хранит (её
                    # всегда показывает схема) — не пишем, конфиги не разрастаются
                    if entry.get("style"):
                        blocks.append(entry)
                    elif keep_bare and bkey in axis_keys:
                        blocks.append({"key": bkey})  # FB-32 S6f: только место раздела
                continue
            if sum(1 for b in blocks if b.get("id")) >= _MAX_CBLOCKS:
                continue  # кап, но маркер дальше по списку ещё ищем
            # UC2-3(b): на страницах, кроме обычных C-блоков, допускаются
            # ссылочные секции-справочники (PAGE_REF_BLOCKS); в home-sections
            # они по-прежнему невалидны.
            if isinstance(item, dict) and (
                cblock_type(item.get("key")) or item.get("key") in PAGE_REF_BLOCKS
            ):
                btype = cblock_type(item.get("key")) or item.get("key")
                if btype in banned:
                    dropped = True
                    _log_dropped(btype, key)
                    continue
                blocks.append(_clean_cblock(item))
        # маркер первым без полей = «все блоки под списком» = вид, как раньше: не храним
        if main_at is not None and (main_at or len(marker) > 1):
            blocks.insert(main_at, marker)
        if anchor_keys:
            blocks = compact_section_rows(blocks, anchor_keys, axis_keys)
        # FB-30.16 R5 (ревью): «Alle Kategorien» хранится и пустой — сам ключ значит
        # «сохранена», иначе «удалил все блоки» молча вернуло бы блоки каталога
        # (R6: так же «Alle Angebotsgruppen»)
        # FB-33 M5a: и страница 404 — пустой ключ ≠ блоки по умолчанию
        # стопка 14 E8 (ревью): страница, где был лишь запрещённый блок («Suche» вне 404),
        # хранит `[]` — иначе она молча получила бы блоки по умолчанию
        if blocks or dropped or key in KEEP_EMPTY_HOSTS or is_promo_group_host(key):
            out[key] = blocks
    return out


# SE-4a: пользовательские блок-шаблоны (многоразовые C-блоки) — {id: {key,label,data}}
# в site_config. Владелец сохраняет блок как шаблон и вставляет его в другие места.
_MAX_BLOCK_TEMPLATES = 50

# SE-4b: шаблоны страниц — {id: {label, sections}}: именованный снимок ВСЕГО набора
# секций главной. Владелец сохраняет компоновку и применяет одним кликом.
_MAX_PAGE_TEMPLATES = 20

# SE-5b: история опубликованных версий site_config — [{ts, config}] (новейшая первая).
# Откат публикации одним кликом. Хранится в самом site_config (без миграций).
_MAX_HISTORY = 8

# SE-5b/5b-2: служебные ключи, которые НЕ попадают в снимки истории (анти-рекурсия и
# чтобы автосейв-черновик `_draft` не раздувал историю). normalize() их и так дропает.
_SNAPSHOT_EXCLUDE = ("history", "_draft", "_draft_ts", "_draft_htx", "_draft_lang")


def normalize_history(raw) -> list:
    """SE-5b: история версий — список {ts:str, config:dict}. Из каждого снимка выкинуты
    служебные ключи (`history`/`_draft*` — анти-рекурсия/раздувание). Кап `_MAX_HISTORY`."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("config"), dict):
            continue
        snap = {k: v for k, v in item["config"].items() if k not in _SNAPSHOT_EXCLUDE}
        entry = {"ts": _s(item.get("ts")), "config": snap}
        # A3: именованные версии — необязательная подпись снимка (кламп 60).
        label = _s(item.get("label"))[:60]
        if label:
            entry["label"] = label
        out.append(entry)
        if len(out) >= _MAX_HISTORY:
            break
    return out


def push_history(prev_published, existing_history, ts: str) -> list:
    """SE-5b: добавить снимок prev_published (без служебных ключей) в начало истории.
    Пустой prev (первая публикация) → история без изменений. ts — ISO-строка (передаём
    извне, чтобы функция оставалась чистой/тестируемой)."""
    snap = {k: v for k, v in (prev_published or {}).items() if k not in _SNAPSHOT_EXCLUDE}
    if not snap:
        return normalize_history(existing_history)
    return normalize_history([{"ts": ts, "config": snap}] + list(existing_history or []))


def normalize_block_templates(raw) -> dict:
    """SE-4a: привести block_templates к {id: {key, label, data}}. key ∈
    REPEATABLE_BLOCKS, data санитизируется по типу (как C-блок). Пусто → {} (без
    регрессии для legacy-конфигов)."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for tid, tpl in list(raw.items())[:_MAX_BLOCK_TEMPLATES]:
        key = cblock_type(tpl.get("key")) if isinstance(tpl, dict) else ""
        if not key:
            continue
        # FB-33 M3-3d (ревью, решение): шаблон блока хранит ТОЛЬКО активный вид —
        # запомненный другой вид (страница, свой текст) остаётся у самого блока
        from apps.core import block_catalog

        out[_s(tid) or uuid.uuid4().hex[:12]] = {
            "key": key,
            "label": _s(tpl.get("label"))[:120],
            "data": block_catalog.active_data(key, _clean_cblock_data(key, tpl.get("data"))),
        }
    return out


# M20R-1: универсальный layout-движок секций-сеток. Пресет = быстрый выбор
# раскладки (анти-Битрикс), `cols/mobile/gap/width` — ручной override («Дополнительно»).
LAYOUT_PRESETS = {
    "list": {"cols": 1, "mobile": 1, "gap": "md"},  # вертикальный список
    "cols2": {"cols": 2, "mobile": 1, "gap": "md"},
    "cols3": {"cols": 3, "mobile": 2, "gap": "md"},
    "cols4": {"cols": 4, "mobile": 2, "gap": "md"},
    # DS-6: плитка до 6 в ряд (владелец: «плитка по 2–6 шт») — доступно всем
    # страничным пикерам раскладки.
    "cols5": {"cols": 5, "mobile": 2, "gap": "sm"},
    "cols6": {"cols": 6, "mobile": 2, "gap": "sm"},
    "gallery": {"cols": 4, "mobile": 2, "gap": "sm"},  # плотная сетка
}
LAYOUT_PRESET_KEYS = list(LAYOUT_PRESETS)
# DS-3a: НЕ-сеточные виды вывода конкретных страниц (валидны только там).
PAGE_EXTRA_PRESETS = {
    "catalog_layout": (
        "preisliste",
        "preisliste_foto",
        "preisliste_kompakt",
        "preisliste_2sp",
        # MEN-14 (запрос владельца 2026-08-13 «список с картинками в 2 и 3 колонки»):
        # те же строки с мини-фото, но сеткой — на мобильном всегда 1 колонка
        # (строка с фото и ценой в две колонки на телефоне нечитаема).
        "preisliste_foto_2sp",
        "preisliste_foto_3sp",
        "preisliste_karte",
        # MEN-16 (запрос владельца «визуализировать меню как книгу в 2 столбца
        # с листанием»): тот же прайс, но страницами-разворотами.
        "preisliste_buch",
    ),
    # MEN-18 (фидбэк 2026-08-17 «для услуг плюс список, список с картинками и
    # в 2 колонки»): прайс-виды листинга услуг /termin/. Подмножество семейства:
    # kompakt/karte/buch — гастро-виды каталога, услугам не предлагаем.
    "service_index_layout": (
        "preisliste",
        "preisliste_foto",
        "preisliste_2sp",
        "preisliste_foto_2sp",
    ),
}
_LAYOUT_WIDTHS = ("contained", "full")
#: Ширины встроенной секции главной: вид контейнера + доли (FB-29.5).
SECTION_WIDTHS = (*_LAYOUT_WIDTHS, "w23", "w12", "w13")
_LAYOUT_GAPS = ("sm", "md", "lg")
#: FB-33 стопка 21 (M0-9): «Abstand» в окне блока — та же ось `layout.gap`, подписи макета
LAYOUT_GAPS = _LAYOUT_GAPS
LAYOUT_GAP_LABELS = {"sm": _("klein"), "md": _("mittel"), "lg": _("groß")}

# SE-3a: микрошаблоны «Quick styles» — готовые облики секции-сетки (комбинация
# существующего layout-пресета + visual radius/shadow/padding). Применяются на
# ФРОНТЕ: кнопка распаковывает пресет в обычные инпуты секции (layout/visual) →
# live-preview → Save сохраняет распакованные значения. НЕ отдельное поле config.
# Инвариант: preset ∈ LAYOUT_PRESETS; radius 0..24, padding 0..32 (как _clean_*).
MICRO_TEMPLATES = {
    "minimal": {
        "label": _("Minimal"),
        "preset": "cols3",
        "radius": 0,
        "shadow": False,
        "padding": 0,
    },
    "soft": {
        "label": _("Soft cards"),
        "preset": "cols3",
        "radius": 16,
        "shadow": True,
        "padding": 16,
    },
    "bold": {"label": _("Bold grid"), "preset": "cols4", "radius": 8, "shadow": True, "padding": 8},
    "magazine": {
        "label": _("Magazine"),
        "preset": "list",
        "radius": 0,
        "shadow": False,
        "padding": 0,
    },
    "gallery": {
        "label": _("Gallery"),
        "preset": "gallery",
        "radius": 8,
        "shadow": False,
        "padding": 0,
    },
}


def micro_templates() -> list[dict]:
    """SE-3a: список микрошаблонов для UI (ключ + поля облика)."""
    return [{"key": k, **v} for k, v in MICRO_TEMPLATES.items()]


# Секции-сетки → дефолтная раскладка (воспроизводит текущие захардкоженные гриды,
# чтобы M20R-1 не дал визуальной регрессии). Прочие секции layout не несут.
GRID_SECTION_DEFAULTS = {
    "categories": {"preset": "cols4"},  # M20U-2: карточки категорий
    "events": {"preset": "cols3"},  # M20U-2: карточки ближайших мероприятий
    "tours": {"preset": "cols2", "mobile": 1},  # MT-F1: карточка поездки — крупная
    "blog": {"preset": "cols3"},  # HF-1: карточки новостей
    # A3: услуги (как service_index sm:grid-cols-2). LB-4d-3: секция рисует СТРОЧНЫЕ
    # карточки — на телефоне одна колонка при любом пресете (`mobile_max`).
    "services": {"preset": "cols2", "mobile": 1, "mobile_max": 1},
    "products": {"preset": "cols4"},  # было grid-cols-2 lg:grid-cols-4 (mobile 2)
    "stay_rooms": {"preset": "cols3", "mobile": 1},  # было grid-cols-1 sm:2 lg:3
    "promotions": {"preset": "cols3"},  # было 2 mobile / 3 lg
    "archetypes": {"preset": "cols3", "mobile": 1},  # было grid-cols-1 sm:2 lg:3
    "team": {"preset": "cols4"},  # было grid-cols-2 sm:3 lg:4
    "testimonials": {"preset": "cols2"},  # было grid-cols-1 sm:2 (mobile 1)
    "reviews": {"preset": "cols3", "mobile": 1},  # было sm:2 lg:3
    "gallery": {"preset": "gallery"},  # было grid-cols-2 sm:3 lg:4
}

# M20U-7: секции-превью на главной с настраиваемым числом элементов (source.limit).
# Ключ → дефолт (воспроизводит текущее поведение storefront_home). Прочие секции-
# сетки (categories/stay_rooms/team/…) показывают всё — лимит к ним не применяем.
# DS-5: + categories (владелец задаёт число плиток; ⚠️ материализация limit —
# осознанная golden-регенерация 2026-08-12).
# DL-13 (C4, решение владельца «лимит 9»): секция акций главной — 9 карточек
# (3 полных ряда по 3) + ссылка «Alle Aktionen» — раньше выводила ВСЕ активные
# акции (у демо 15 → главная превращалась в /aktionen/). ⚠️ материализация
# limit/show_all у promotions — осознанная golden-регенерация 2026-09-02.
GRID_SECTION_LIMITS = {
    "products": 8,
    "events": 6,
    "blog": 3,
    "categories": 30,
    "tours": 6,
    "promotions": 9,
}
# ^ дефолт categories = максимум: раньше секция выводила ВСЕ категории —
#   меньший дефолт молча отрезал бы плитки существующим сайтам (регрессия).
_SECTION_LIMIT_MAX = 30  # DS-5: было 24

# M20U-7: источник товаров секции products. featured_first — текущее поведение
# (избранные вперёд, затем новые); newest — только по дате; featured_only —
# только избранные.
PRODUCT_SOURCES = ("featured_first", "newest", "featured_only")
PRODUCT_SOURCE_DEFAULT = "featured_first"

# Purge-safe статические таблицы Tailwind-классов (динамические строки нельзя —
# их вырежет purge). mobile=база, sm=планшет (капд до 3), lg=десктоп.
_GRID_MOBILE = {1: "grid-cols-1", 2: "grid-cols-2"}
_GRID_SM = {
    1: "sm:grid-cols-1",
    2: "sm:grid-cols-2",
    3: "sm:grid-cols-3",
    4: "sm:grid-cols-4",  # SE-3c: явный пер-девайс планшет до 4 колонок
}
_GRID_LG = {
    1: "lg:grid-cols-1",
    2: "lg:grid-cols-2",
    3: "lg:grid-cols-3",
    4: "lg:grid-cols-4",
    5: "lg:grid-cols-5",
    6: "lg:grid-cols-6",  # DS-5
}
_GRID_GAP = {"sm": "gap-3", "md": "gap-4 md:gap-6", "lg": "gap-6 md:gap-8"}
# Планшетный (sm) шаг по числу колонок десктопа — плавный спуск вниз.
_SM_FROM_COLS = {1: 1, 2: 2, 3: 2, 4: 3, 5: 3, 6: 3}  # DS-5: +6


def _clamp(value, lo, hi, default):
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


#: FB-30 (фидбэк владельца): число колонок и «вид» сетки — одно значение. Вид «N в строке»
#: (`colsN`/`list`) и поле колонок не должны расходиться между Студией и «Seitenaufbau».
_COLS_PRESETS = {1: "list", 2: "cols2", 3: "cols3", 4: "cols4", 5: "cols5", 6: "cols6"}


def preset_for_cols(preset, cols):
    """Вид сетки, совпадающий с числом колонок: «N в строке» → тот, где N = `cols`.
    Особые виды (галерея, прайс-лист) не трогаются."""
    try:
        n = int(cols)
    except (TypeError, ValueError):
        return preset
    if (preset or "cols3") in _COLS_PRESETS.values() and n in _COLS_PRESETS:
        return _COLS_PRESETS[n]
    return preset


#: FB-31 P5 R7: «Höchstens» у «Ähnliche Produkte» (8 — как раньше, не хранится)
RELATED_MAX = (4, 8, 12)
RELATED_MAX_DEFAULT = 8


def normalize_related_layout(raw) -> dict:
    """Раскладка «Ähnliche Produkte»: общая сетка (`normalize_layout`, по умолчанию cols4)
    и поля вида R7 — presence-minimal: `raster: True` (всегда сетка; при `scroll` —
    Slider главнее) и `max` 4 | 12."""
    out = normalize_layout(raw, {"preset": "cols4"})
    raw = raw if isinstance(raw, dict) else {}
    if raw.get("raster") and not out.get("scroll"):
        out["raster"] = True
    try:
        limit = int(raw.get("max"))
    except (TypeError, ValueError):
        limit = RELATED_MAX_DEFAULT
    if limit in RELATED_MAX and limit != RELATED_MAX_DEFAULT:
        out["max"] = limit
    return out


def related_mode(layout) -> str:
    """ "auto" (лента, если товаров больше ряда — как раньше) | "raster" | "slider"."""
    layout = layout if isinstance(layout, dict) else {}
    if layout.get("scroll"):
        return "slider"
    return "raster" if layout.get("raster") else "auto"


def normalize_layout(raw, default=None, extra_presets=()) -> dict:
    """Привести layout секции к канону {preset, width, cols, mobile, gap}.

    Старт — пресет (из default или raw), затем ручные override. Значения клампятся;
    мусор → дефолт. Back-compat: пустой raw → раскладка из default-пресета секции.
    DS-3a: `extra_presets` — НЕ-сеточные виды конкретной страницы (напр.
    "preisliste" у каталога); grid-параметры для них берутся из "list" (шаблон
    ветвится сам), в общий реестр LAYOUT_PRESETS они не попадают — пикеры других
    страниц их не видят.
    """
    default = default or {"preset": "cols3"}
    base_preset = default.get("preset", "cols3")
    raw = raw if isinstance(raw, dict) else {}
    preset = raw.get("preset", base_preset)
    if preset not in LAYOUT_PRESETS and preset not in extra_presets:
        preset = base_preset
    eff = {
        **LAYOUT_PRESETS.get(preset, LAYOUT_PRESETS["list"]),
        **{k: v for k, v in default.items() if k != "preset"},
    }
    cols = _clamp(raw.get("cols", eff["cols"]), 1, 6, eff["cols"])  # DS-5: до 6
    mobile_max = eff.get("mobile_max", 2)
    mobile = min(_clamp(raw.get("mobile", eff["mobile"]), 1, 2, eff["mobile"]), mobile_max)
    # SE-3c: явный пер-девайс планшет (1..4). 0 = «авто» (вывод из cols/mobile, как было) —
    # back-compat: legacy без tablet → прежний планшетный шаг (_SM_FROM_COLS).
    tablet = _clamp(raw.get("tablet", eff.get("tablet", 0)), 0, 4, 0)
    gap = raw.get("gap", eff.get("gap", "md"))
    if gap not in _LAYOUT_GAPS:
        gap = "md"
    width = raw.get("width", "contained")
    if width not in _LAYOUT_WIDTHS:
        width = "contained"
    out = {
        "preset": preset,
        "width": width,
        "cols": cols,
        "mobile": mobile,
        "tablet": tablet,
        "gap": gap,
    }
    # DS-5: симметрия неполного ряда / горизонтальный скролл — presence-minimal
    # (ключ только при True; golden целы). scroll побеждает balance в рендере.
    if raw.get("balance"):
        out["balance"] = True
    if raw.get("scroll"):
        out["scroll"] = True
    # DL-11: хвост неполного последнего ряда — "" = обрезать (дефолт, ключ НЕ
    # пишется → golden целы) | "show" = показать всё (прежнее поведение) |
    # "fill" = добить ряд плиткой-подсказкой. Рендер — CSS по data-sf-cols/
    # data-sf-tail (grid_attr_string), на каждом брейкпоинте свои колонки.
    tail = raw.get("tail")
    if tail in _LAYOUT_TAILS:
        out["tail"] = tail
    # LAY-3b (уточнение владельца 2026-09-09): «сколько рядов показывать»,
    # «сколько выводить на странице» и «скорость переключения» слайдера. Все три
    # presence-minimal — golden-эталоны целы, старые конфиги не переписываются.
    #
    # Ряды, а не абсолютное число: владелец сформулировал цель как «10 — как раз
    # 2 ряда по 5». Абсолютный лимит перестаёт быть ровным при смене колонок
    # (5 → 4, и 10 даёт полтора ряда) — ровно та рваная картина, которую лечили
    # DL-11/DL-14/DL-15. Эффективный лимит считает `effective_limit`.
    rows = _clamp_int(raw.get("rows"), _MIN_ROWS, _MAX_ROWS)
    if rows:
        out["rows"] = rows
    page_size = _clamp_int(raw.get("page_size"), _MIN_PAGE_SIZE, _MAX_PAGE_SIZE)
    if page_size:
        out["page_size"] = page_size
    # Автопрокрутка ВЫКЛЮЧЕНА по умолчанию и остаётся таковой: карусель, которая
    # уезжает сама, вредит доступности и конверсии (решение DL-16.1 «слайдер без
    # автопрокрутки»). Ключ появляется, только когда владелец включил её сам.
    speed = _clamp_int(raw.get("speed"), _MIN_SPEED, _MAX_SPEED)
    if speed:
        out["speed"] = speed
    return out


# LAY-3b: границы новых параметров оси вывода.
_MIN_ROWS, _MAX_ROWS = 1, 6
_MIN_PAGE_SIZE, _MAX_PAGE_SIZE = 6, 96
_MIN_SPEED, _MAX_SPEED = 3, 15  # секунды между слайдами; 0/пусто = не крутить


def _clamp_int(raw, low: int, high: int) -> int:
    """Целое в границах; мусор и «не задано» → 0 (ключ не пишется).

    Ноль намеренно значит «не задано», а не «ноль штук»: у всех трёх параметров
    ноль бессмыслен (ноль рядов, нулевая страница, нулевая пауза), а «нет ключа»
    — обычная для конфига семантика «как раньше».
    """
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 0
    if value <= 0:
        return 0
    return max(low, min(high, value))


def output_mode(layout) -> str:
    """Тип вывода поверхности: "grid" | "slider".

    Производное от существующего ключа `scroll` — новый ключ не заводим, чтобы
    не переписывать конфиги живых сайтов (инвариант волны LAY, Р-2).
    """
    return "slider" if (layout or {}).get("scroll") else "grid"


def effective_limit(layout, explicit=None):
    """Сколько элементов показать на поверхности; None = все.

    Приоритет: явное число (у секций главной оно уже есть — `limit_<ключ>`) →
    `cols × rows` → «все». Ноль в `explicit` значит «не задано» (формы шлют
    пустое поле как 0), а не «не показывать ничего».
    """
    if explicit:
        return int(explicit)
    layout = layout or {}
    rows = layout.get("rows") or 0
    if not rows:
        return None
    cols = layout.get("cols") or LAYOUT_PRESETS.get(layout.get("preset"), {}).get("cols") or 1
    return int(cols) * int(rows)


# DL-14: + spread («Verteilen») — неполный последний ряд раскладывается по ширине
# (flex-wrap + space-evenly, ширина плитки как у колонки; CSS генератора).
_LAYOUT_TAILS = ("show", "fill", "spread")
_COLS_TRIPLET_RE = re.compile(r"^[1-6]/[1-6]/[1-6]$")
# DL-14 авто-колонки: элементов меньше колонок окна → колонки = число элементов,
# но не ниже пола (планшет 2, десктоп 3; телефон без изменений) — одна карточка на
# всю ширину десктопа была бы огромной. Ключа нет: применяется везде, где число
# элементов известно при рендере (count=), классы Tailwind не меняются — атрибут
# data-sf-auto + CSS переопределяют grid-template-columns.
_AUTO_COLS_FLOOR = (None, 2, 3)


def auto_cols_triplet(triplet, count) -> tuple[tuple[int, int, int], bool]:
    """(триплет после кламп-а по числу элементов, изменился ли). count ≤ 0 → 1:1."""
    if not isinstance(count, int) or count <= 0:
        return tuple(triplet), False
    out = []
    for n, floor in zip(triplet, _AUTO_COLS_FLOOR, strict=True):
        if floor is None:
            out.append(n)
        else:
            out.append(max(min(n, floor), min(n, count)))
    out = tuple(out)
    return out, out != tuple(triplet)


def grid_cols_triplet(layout) -> tuple[int, int, int]:
    """DL-11: число колонок (телефон, планшет, десктоп) из layout — ЕДИНСТВЕННЫЙ
    источник чисел для grid_class_string, атрибутов data-sf-cols и аудита демо.
    SE-3c: явный планшет (tablet>0) побеждает; иначе авто-вывод (_SM_FROM_COLS)."""
    lay = normalize_layout(layout if isinstance(layout, dict) else None)
    cols, mobile = lay["cols"], lay["mobile"]
    tablet = lay.get("tablet", 0)
    sm = tablet if tablet else max(mobile, _SM_FROM_COLS[cols])
    sm = min(max(sm, 1), 4)
    return mobile, sm, cols


def grid_class_string(layout) -> str:
    """Готовая Tailwind-строка грида из layout (purge-safe, из статических таблиц).

    DS-5: режимы scroll (горизонтальная лента со snap) и balance (flex-wrap с
    центрированием неполного ряда) подменяют grid-классы целиком — работает у
    всех секций-сеток без правок шаблонов (классы генерятся здесь центрально).
    """
    lay = normalize_layout(layout if isinstance(layout, dict) else None)
    cols, gap = lay["cols"], lay["gap"]
    if lay.get("scroll"):
        return " ".join(["sf-scroll-grid", _GRID_GAP[gap]])
    if lay.get("balance"):
        return " ".join(["sf-balance-grid", f"sf-bal-{cols}", _GRID_GAP[gap]])
    mobile, sm, cols = grid_cols_triplet(lay)
    return " ".join(["grid", _GRID_MOBILE[mobile], _GRID_SM[sm], _GRID_LG[cols], _GRID_GAP[gap]])


def grid_attr_string(layout, cols=None, tail=None, count=None, more=False, default_tail="trim"):
    """DL-11: атрибуты сетки для CSS «полных рядов»: data-sf-cols="<тел>/<планш>/<деск>"
    + data-sf-tail="trim|show|fill|spread". Классы Tailwind не трогаем (замки
    характеризации целы) — CSS в app.css (генератор scripts/gen_fill_rows_css.py)
    скрывает хвост неполного ряда (trim), растягивает плитку-подсказку .sf-filler
    (fill) или раскладывает неполный ряд по ширине (spread, DL-14) на каждом
    брейкпоинте отдельно. scroll/balance (DS-5) — своя механика → пусто.

    `cols` — переопределение триплета для хардкоженных сеток ("1/2/3"); `tail` —
    принудительный режим; `default_tail` — дефолт без ключа в раскладке (главная
    trim, листинги spread); `count` — число элементов → авто-колонки (DL-14,
    атрибут data-sf-auto); `more` — в сетке есть хвостовая кнопка .sf-more
    («Alle anzeigen» при скрытии, DL-14) — CSS считает ряды без неё."""
    lay = normalize_layout(layout if isinstance(layout, dict) else None)
    if lay.get("scroll"):
        # DL-16.1 (S1): лента получает слайдер-примитив (стрелки/точки) даром; правила
        # полных рядов к ней не применяются.
        # LAY-3b: параметры слайдера уезжают в разметку — сколько строк в слайде и
        # с какой паузой крутить. Без них контролы владельца ничего бы не меняли
        # (класс «обещание без исполнения», правило STU-9). Пауза = 0/нет ключа —
        # слайдер стоит на месте, как и было до волны.
        attrs = 'data-sf-slider="1"'
        if lay.get("rows"):
            attrs += f' data-sf-rows="{lay["rows"]}"'
        if lay.get("speed"):
            attrs += f' data-sf-speed="{lay["speed"]}"'
        return attrs
    if lay.get("balance"):
        return ""
    if isinstance(cols, str) and _COLS_TRIPLET_RE.match(cols):
        triplet = tuple(int(n) for n in cols.split("/"))
    else:
        triplet = grid_cols_triplet(lay)
    triplet, auto = auto_cols_triplet(triplet, count)
    cols = "/".join(str(n) for n in triplet)
    if tail not in _LAYOUT_TAILS and tail != "trim":
        tail = lay.get("tail") or default_tail
    attrs = f'data-sf-cols="{cols}" data-sf-tail="{tail}"'
    if auto:
        attrs += ' data-sf-auto="1"'
    if more:
        attrs += ' data-sf-more="1"'
    return attrs


def section_layout(config, key) -> dict:
    """Layout секции `key` из нормализованного config (или дефолт секции)."""
    default = GRID_SECTION_DEFAULTS.get(key)
    for item in (config or {}).get("sections", []):
        if isinstance(item, dict) and item.get("key") == key:
            layout = (
                item["layout"]
                if isinstance(item.get("layout"), dict)
                else normalize_layout(None, default)
            )
            return _narrow_layout(layout, item.get("width"))
    return normalize_layout(None, default)


#: FB-29: секция в узкой ширине (⅔, ½, ⅓) — столько колонок, сколько в неё помещается;
#: иначе четыре колонки считались бы по ширине окна, и карточки выходили крошечными.
_NARROW_COLS = {"w23": 3, "w12": 2, "w13": 1}


def _narrow_layout(layout: dict, width) -> dict:
    cap = _NARROW_COLS.get(width)
    cols = layout.get("cols")
    if not cap or not isinstance(cols, int) or cols <= cap:
        return layout
    return {**layout, "cols": cap}


def section_rows(config, key="products") -> int:
    """MEN-24c: кап строк на группу прайс-вида секции (0 = без капа)."""
    for item in config.get("sections", []):
        if isinstance(item, dict) and item.get("key") == key:
            return _clamp(item.get("rows"), 1, 20, 0)
    return 0


def section_limit(config, key) -> int:
    """M20U-7: сколько элементов выводит секция-превью `key` (клампится 1..MAX).

    Берётся из конфига секции, иначе дефолт `GRID_SECTION_LIMITS`. Для секций без
    настраиваемого лимита возвращает дефолт 8 (на всякий случай).

    LAY-3c: если владелец задал РЯДЫ (`layout.rows`), они побеждают — число
    элементов считается как «колонки × ряды» и потому всегда даёт полные ряды.
    Отличить «владелец выставил 8» от «8 — дефолт» здесь невозможно (`limit`
    материализуется всегда), поэтому правило простое и предсказуемое: выставил
    ряды — получил ряды; не трогал — работает прежний лимит.
    """
    default = GRID_SECTION_LIMITS.get(key, 8)
    for item in (config or {}).get("sections", []):
        if isinstance(item, dict) and item.get("key") == key:
            # FB-29: в узкой секции колонок меньше — «колонки × ряды» считаем по ним же
            by_rows = effective_limit(_narrow_layout(item.get("layout") or {}, item.get("width")))
            if by_rows:
                return _clamp(by_rows, 1, _SECTION_LIMIT_MAX, default)
            return _clamp(item.get("limit"), 1, _SECTION_LIMIT_MAX, default)
    return default


# M20U-7: секции главной с настраиваемым владельцем заголовком (иначе шаблон берёт
# дефолтный {% trans %}). Хранится в config["section_titles"][key].
SECTION_TITLE_KEYS = {
    "promotions",
    "categories",
    "products",
    "events",
    "tours",
    # MT-F3: заголовок/подпись формы заявки на главной — у тур-оператора это
    # «приватный выезд», а не «смета на работы».
    "anfrage",
    "stay_rooms",
    "services",
    "blog",
    # FB-34 («Outlet»): «Warum so günstig?» вместо «So funktioniert's»
    "process",
}
_SECTION_TITLE_MAX = 80
# FB-33 E5: заголовки, которые хранит `normalize`, но не правит канва и Студия: общий заголовок
# FAQ (пишет только `faq_content.put_title`, окно блока FAQ). Писатель `section_titles`
# целиком обязан переносить их (Студия пересобирает только `SECTION_TITLE_KEYS`).
SECTION_TITLE_STORED_KEYS = SECTION_TITLE_KEYS | {faq_content.TITLE_KEY}

# H1 (контент-настройка секции, Q4): опциональное описание под заголовком секции
# главной — вводный текст над гридом. Те же ключи, что у заголовка. Хранится в
# config["section_intros"][key]; пусто → на витрине не выводится (виден/правится в ?preview=1).
SECTION_INTRO_KEYS = SECTION_TITLE_KEYS
_SECTION_INTRO_MAX = 300

# M20U-7: секции с ссылкой «View all» → её можно скрыть (show_all=False).
SECTION_VIEWALL_KEYS = {
    "categories",
    "products",
    "promotions",  # DL-13 (C4): «Alle Aktionen» при лимите 9
    "events",
    "stay_rooms",
    "services",
    "blog",
    "tours",
}


def section_title(config, key) -> str:
    """Кастомный заголовок секции `key` (или "" → шаблон выводит дефолт)."""
    titles = (config or {}).get("section_titles")
    if isinstance(titles, dict):
        return _s(titles.get(key))[:_SECTION_TITLE_MAX]
    return ""


def section_intro(config, key) -> str:
    """H1: описание секции `key` под заголовком (или "" — нечего выводить)."""
    intros = (config or {}).get("section_intros")
    if isinstance(intros, dict):
        return _s(intros.get(key))[:_SECTION_INTRO_MAX]
    return ""


def product_source(config) -> str:
    """M20U-7: источник товаров секции-превью products (PRODUCT_SOURCES)."""
    for item in (config or {}).get("sections", []):
        if isinstance(item, dict) and item.get("key") == "products":
            src = item.get("source")
            return src if src in PRODUCT_SOURCES else PRODUCT_SOURCE_DEFAULT
    return PRODUCT_SOURCE_DEFAULT


def section_show_all(config, key) -> bool:
    """M20U-7: показывать ли ссылку «View all» секции `key` (по умолчанию True)."""
    for item in (config or {}).get("sections", []):
        if isinstance(item, dict) and item.get("key") == key:
            return bool(item.get("show_all", True))
    return True


def section_style(config, key) -> str:
    """Вид отображения секции `key` ("" — стандартный).

    Внутри рендера секций стиль приходит в `section_row.style`, но СТРАНИЦЫ
    (например /sortiment/) рисуются вне `render_block` — им нужен прямой ридер.
    """
    for item in (config or {}).get("sections", []):
        if isinstance(item, dict) and item.get("key") == key:
            return str(item.get("style") or "")
    return ""


_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _clean_radius(value) -> int:
    """SE-3d: радиус карточки 0..24px (мусор/None → 0)."""
    try:
        return max(0, min(24, int(value))) if value is not None else 0
    except (TypeError, ValueError):
        return 0


def _clean_padding(value) -> int:
    """SE-3d: внутренний отступ карточки 0..32px (мусор/None → 0)."""
    try:
        return max(0, min(32, int(value))) if value is not None else 0
    except (TypeError, ValueError):
        return 0


def _clean_bg(value) -> str:
    """SE-3d: цвет фона карточки — валидный #rrggbb или "" (= без фона)."""
    value = value.strip() if isinstance(value, str) else ""
    return value if _HEX_COLOR_RE.match(value) else ""


def _clean_visual(raw) -> dict:
    """SE-3d: привести visual-параметры секции к канону {radius,shadow,background,padding}.
    Пустые (0/false/"") = текущий облик карточки (без регрессии для legacy)."""
    v = raw if isinstance(raw, dict) else {}
    return {
        "radius": _clean_radius(v.get("radius")),
        "shadow": bool(v.get("shadow", False)),
        "background": _clean_bg(v.get("background")),
        "padding": _clean_padding(v.get("padding")),
    }


def section_visual(config, key) -> dict:
    """SE-3d: визуальные параметры секции (radius/shadow/background/padding)."""
    for item in (config or {}).get("sections", []):
        if (
            isinstance(item, dict)
            and item.get("key") == key
            and isinstance(item.get("visual"), dict)
        ):
            return _clean_visual(item["visual"])
    return _clean_visual(None)


# FLT-3a: ширина контейнера витрины (шапка, main, подвал) → класс Tailwind.
# FB-34 (решение владельца 2026-12-23): 1536 px по умолчанию, ещё 1280 и 1760; на весь экран
# сайт не растягивается. «full» — прежнее «Volle Breite»: читается как 1760, не предлагается.
PAGE_WIDTHS = ("normal", "wide", "xwide", "full")
LOGO_SIZES = ("l", "xl")
PAGE_WIDTH_CLASSES = {
    "": "max-w-screen-2xl",
    "wide": "max-w-screen-2xl",
    "normal": "max-w-7xl",
    "xwide": "max-w-[1760px]",
    "full": "max-w-[1760px]",
}


def normalize_site_defaults(raw) -> dict:
    """SE-2d/SE-3d: глобальные дефолты стиля карточек («весь сайт»). Применяются ко
    всем сеткам витрины, если у секции/страницы нет своего visual-override. Дефолты
    0/false/"" = текущее поведение (без регрессии для legacy-конфигов)."""
    sd = raw if isinstance(raw, dict) else {}
    out = {
        "card_radius": _clean_radius(sd.get("card_radius")),
        "card_shadow": bool(sd.get("card_shadow", False)),
        "card_bg": _clean_bg(sd.get("card_bg")),
        "card_padding": _clean_padding(sd.get("card_padding")),
    }
    # ST-7c: ФОРМА карточки (архетипный вид: overlay — текст поверх фото,
    # compact — узкая строка). Ключ ТОЛЬКО при валидном не-дефолте ("" =
    # текущая форма → golden целы).
    # DL-19: допустимые значения — реестр `core.card_forms` (единственный источник;
    # раньше тот же список был захардкожен здесь, в китах и в <option> Studio).
    if sd.get("card_style") in card_forms.keys_for(card_forms.PRODUCT):
        out["card_style"] = sd["card_style"]
    # DL-16.4/DL-19: форма карточки АКЦИИ ("" | preis | regal | lookbook | deal | coupon | ring)
    if sd.get("promo_card") in card_forms.keys_for(card_forms.PROMO):
        out["promo_card"] = sd["promo_card"]
    # DL-16.4 (P2): фото на карточке товара листаются (точки/стрелки/свайп) — "on"
    if sd.get("card_slider") in ("on", True):
        out["card_slider"] = "on"
    # DL-10a (фидбэк владельца): ФОРМА кадра на карточках — "round" (круглые
    # фото) | "wide" (шире, 16:9). Пусто = зашитый в разметку вид (квадрат /
    # 3:2 / 4:3), поэтому ключ presence-minimal и golden-эталоны целы.
    if sd.get("media_shape") in ("round", "wide"):
        out["media_shape"] = sd["media_shape"]
    # FB-21: формат фото по МЕСТАМ (product/promo/sellable/category/combo/tour) —
    # {place: {ratio, fit}}; ключ только при непустом (presence-minimal, golden целы).
    from apps.core import media_places

    places = media_places.clean(sd.get("media_places"))
    if places:
        out["media_places"] = places
    # O-2 (2026-08-01): дефолтный вид выбора вариантов для всего магазина; товар
    # может его переопределить. Ключ ТОЛЬКО при валидном не-пустом значении
    # ("" = выпадающий список, как раньше → golden целы).
    if sd.get("variant_style") in _VARIANT_STYLE_KEYS:
        out["variant_style"] = sd["variant_style"]
    # DL-20: ШАБЛОН СТРАНИЦЫ КАТЕГОРИИ на весь сайт; своё значение категории
    # (`Category.page_style`) его побеждает — резолвер `category_styles.page_style`.
    # Ключ ТОЛЬКО при валидном не-пустом значении ("" = Standard → golden целы).
    if sd.get("category_page_style") in _CATEGORY_PAGE_STYLE_KEYS:
        out["category_page_style"] = sd["category_page_style"]
    # DL-20: то же для СТРАНИЦЫ ГРУППЫ АКЦИЙ; выбор конкретной группы живёт в
    # top-level `promo_groups` (модели группы нет) и побеждает этот дефолт.
    if sd.get("promo_group_style") in _GROUP_PAGE_STYLE_KEYS:
        out["promo_group_style"] = sd["promo_group_style"]
    # STU-15a: шаблон СТРАНИЦЫ АКЦИИ на весь сайт; своё значение акции
    # (`Promotion.page_style`) его побеждает — резолвер `promotion_detail_style`.
    if sd.get("promo_detail_style") in _PROMO_DETAIL_STYLE_KEYS:
        out["promo_detail_style"] = sd["promo_detail_style"]
    # FB-33 M2c-4: ключ плиток баннера снят — быстрые ссылки блоком
    # «Schnellzugriff», форма дат и топ услуг — секциями; старый ключ выпадает.
    # DS-1: фон СТРАНИЦЫ (тёплая подложка Look-семейств: крем/песок). Ключ ТОЛЬКО
    # при валидном hex ("" = bg-gray-50 как раньше → golden целы); в тёмной теме
    # не применяется (правило в _base.html скоуплено html:not(.dark)).
    if _clean_bg(sd.get("page_bg")):
        out["page_bg"] = _clean_bg(sd.get("page_bg"))
    # DL-2: ХРОМ карточек (рамка/тень как у семейства): hard — толстая рамка +
    # жёсткая тень (проспект), hairline — волосяная линейка без тени (газета),
    # line — тонкая рамка (утилитарный/тёмный). Ключ ТОЛЬКО при валидном
    # значении ("" = прежний облик → golden целы).
    if sd.get("card_chrome") in ("hard", "hairline", "line"):
        out["card_chrome"] = sd["card_chrome"]
    # STU-8: ширина текстовой колонки («О нас», правовые, блог). "" = страница как
    # была → ключ presence-minimal, golden-эталоны целы.
    # STU-11: добавлена ЯВНАЯ «narrow». Без неё пункт «Schmale Spalte (Standard)» был
    # визуальным no-op на /team/, /galerie/, /bewertungen/, /blog/ — там ограничителя
    # не было изначально, поэтому "" и «Volle Breite» рисовали одно и то же.
    if sd.get("text_width") in ("narrow", "wide", "full"):
        out["text_width"] = sd["text_width"]
    # FLT-3a/M21.5: ширина витрины. "" = на всю ширину; "wide" — 1536 px;
    # "normal" — 1280 px; "full" — то же, что "".
    if sd.get("page_width") in PAGE_WIDTHS:
        out["page_width"] = sd["page_width"]
    # M21.5: размер логотипа в шапке ("" = прежние 32 px).
    if sd.get("logo_size") in LOGO_SIZES:
        out["logo_size"] = sd["logo_size"]
    return out


def effective_card_visual(config, key) -> dict:
    """SE-2d/SE-3d: визуальные параметры карточек секции `key` с учётом наследования.

    Пер-секционный override (любой заданный параметр) ПОБЕЖДАЕТ глобальный дефолт;
    иначе берётся глобальный стиль карточек `site_defaults` («весь сайт»). Пустой
    site_defaults → нули/false/"" = текущее поведение."""
    config = config or {}
    sec = section_visual(config, key)
    if sec["radius"] > 0 or sec["shadow"] or sec["background"] or sec["padding"] > 0:
        return sec
    sd = normalize_site_defaults(config.get("site_defaults"))
    return {
        "radius": sd["card_radius"],
        "shadow": sd["card_shadow"],
        "background": sd["card_bg"],
        "padding": sd["card_padding"],
    }


# UA4-1 (slice B): единый нормализатор конфига секций детали. Ключи/подписи/флаги
# (orderable/hideable) — в реестре `apps.core.detail_sections` (единый источник);
# здесь только нормализация сохранённого `config['<module>_detail']`. Модуль → config-
# ключ (events→event_detail, catalog→product_detail; booking/stays добавит slice C).
_DETAIL_SECTION_CONFIG_KEY = {
    "events": "event_detail",
    "catalog": "product_detail",
    "booking": "service_detail",  # slice C
    "stays": "stay_detail",  # slice C
}


def detail_section_config_key(module: str) -> str:
    """Ключ в site_config, где лежит {order?, hidden} секций детали для module."""
    return _DETAIL_SECTION_CONFIG_KEY.get(module, f"{module}_detail")


# STU-15b: РАСКЛАДКА страницы детали — одна ось на все четыре вида сущностей.
# "" = прежний вид (галерея слева, тело под ней); "tabs" = секции тела вкладками
# (на телефоне аккордеон); "breit" = кадр во всю ширину, тело шире. Ключ вложен в
# `<kind>_detail` рядом с `hidden`, presence-minimal — golden-эталоны целы.
DETAIL_LAYOUTS = ("tabs", "breit")


#: FB-31 P5: модули, у которых порядок разделов хранится, только если владелец его задал
_PRESENCE_ORDER_MODULES = frozenset({"booking", "combo", "page"})  # M6d1: решение 14


#: M6d1: модули с раскреплённым порядком, чей `<module>_detail` хранит только `order`
#: (= `detail_parts.UNPINNED_MODULES`; замок `test_fb33_m6d1_kinds`)
UNPINNED_ORDER_MODULES = ("combo", "page")


#: FB-33 стопка 21 (P2-4): виды раздела «Weitere Termine» детали события — ключ в
#: `config["event_detail"]`; "" (без ключа) = «Zeilen», как сегодня. Подписи — `EVENT_DATES_VIEW_LABELS`.
EVENT_DATES_VIEW_KEY = "dates_view"
EVENT_DATES_VIEWS = ("kacheln", "kalender")
EVENT_DATES_VIEW_LABELS = {
    "": _("Zeilen"),
    "kacheln": _("Kacheln"),
    "kalender": _("Kalender"),
}


def normalize_detail_sections(raw, module: str) -> dict:
    """Привести `config['<module>_detail']` к нормальному виду по реестру:
    orderable-модуль (event) → {order:[known], hidden:[known]}; hide-only (product) →
    {hidden:[known]}. Неизвестные ключи отбрасываются.

    STU-15b: сюда же переехала раскладка (`layout`) — она была только у товара
    (DL-16.6), хотя у услуги, номера и события тело устроено так же (data-driven
    цикл секций UA4-2). Ключ добавляется ТОЛЬКО при валидном значении.
    """
    keys = detail_sections.section_keys(module)
    orderable = any(s.orderable for s in detail_sections.sections_for(module))
    d = raw if isinstance(raw, dict) else {}
    hidden = sorted({k for k in (d.get("hidden") or []) if k in keys})
    out = {"hidden": hidden}
    if not orderable:
        # FB-31 P5: порядок разделов услуги задаёт «Seitenaufbau» — ключ только если задан
        # (presence-minimal: эталоны нормализации и Студия без ручек порядка не меняются)
        if module in _PRESENCE_ORDER_MODULES:
            order, seen = [], set()
            for k in d.get("order") or []:
                if k in keys and k not in seen:
                    order.append(k)
                    seen.add(k)
            if order:
                out["order"] = order
    else:
        order, seen = [], set()
        for k in d.get("order") or []:
            if k in keys and k not in seen:
                order.append(k)
                seen.add(k)
        out = {"order": order, "hidden": hidden}
    if d.get("layout") in DETAIL_LAYOUTS:
        out["layout"] = d["layout"]
    # FB-33 стопка 21 (P2-4, ответ 1): вид раздела «Weitere Termine» события — ключ только
    # при выборе владельца (пусто — «Zeilen», как сегодня; эталоны нормализации живы)
    if module == "events" and d.get(EVENT_DATES_VIEW_KEY) in EVENT_DATES_VIEWS:
        out[EVENT_DATES_VIEW_KEY] = d[EVENT_DATES_VIEW_KEY]
    return out


def detail_section_hidden(config, module: str) -> set:
    """Множество СКРЫТЫХ секций детали module (для рендера/билдера)."""
    raw = (config or {}).get(detail_section_config_key(module))
    hidden = set(normalize_detail_sections(raw, module).get("hidden", []))
    from apps.core import detail_parts

    for key, flag in detail_parts.VISIBILITY_KEYS.get(module, {}).items():
        if (config or {}).get(flag) is False:
            hidden.add(key)  # FB-32 S4/S6a: видимость раздела — прежний ключ
    for key, flag in detail_parts.VISIBILITY_ON.get(module, {}).items():
        if (config or {}).get(flag) is not True:
            hidden.add(key)  # FB-33 M2h: по умолчанию выключен
    # ревью S6a: раздел, который скрыть нельзя (текст страницы), не скрыт и устаревшим значением
    hidden -= {s.key for s in detail_sections.sections_for(module) if not s.hideable}
    # FB-33 M2f (LMIV): у еды «Zutaten/Allergene» не скрыт ничем (тип — текущего сайта)
    hidden -= detail_parts.food_locked(module, None)
    return hidden


def detail_section_order(config, module: str) -> list[str]:
    """Порядок ВИДИМЫХ секций детали module: сохранённый order (известные) + недостающие
    в порядке реестра, минус hidden. Пустой/мусорный config → полный список реестра.
    FB-33 M2g: без разделов «на месте» (их рисует страница там, где они были)."""
    keys = detail_sections.flow_keys(module)
    nd = normalize_detail_sections((config or {}).get(detail_section_config_key(module)), module)
    hidden = set(nd.get("hidden", []))
    saved = [k for k in nd.get("order", []) if k in keys]
    order = saved + [k for k in keys if k not in set(saved)]
    return [k for k in order if k not in hidden]


# Обратная совместимость: прежние per-архетипные имена/сигнатуры сохранены (много
# импортов в views/шаблонах) — теперь тонкие обёртки над generic-нормализатором.
# KEYS выводятся из реестра (единый источник, порядок = порядок рендера).
# FB-33 M2g: тематические разделы события (цикл и вкладки) — без разделов «на месте»
# (группы, серия, приватный выезд тура скрываются, но не двигаются)
EVENT_DETAIL_SECTION_KEYS = detail_sections.flow_keys("events")
PRODUCT_DETAIL_SECTION_KEYS = detail_sections.section_keys("catalog")


def normalize_event_detail(raw) -> dict:
    return normalize_detail_sections(raw, "events")


def event_detail_order(config) -> list[str]:
    return detail_section_order(config, "events")


def normalize_product_detail(raw) -> dict:
    # DL-16.6 (D2) → STU-15b: раскладку держит generic-нормализатор (одна ось на все
    # виды деталей), здесь остаётся обёртка ради прежних импортов.
    return normalize_detail_sections(raw, "catalog")


def product_detail_hidden(config) -> set:
    return detail_section_hidden(config, "catalog")


# STU-15b: kind витрины → ключ конфига детали. `product`/`catalog` — синонимы:
# на витрине сущность зовётся product, в конфиге модуль — catalog.
_DETAIL_LAYOUT_KEYS = {
    "product": "product_detail",
    "catalog": "product_detail",
    "service": "service_detail",
    "booking": "service_detail",
    "stay": "stay_detail",
    "stays": "stay_detail",
    "event": "event_detail",
    "events": "event_detail",
    "tour": "event_detail",  # FB-31 P5 R9: тур — раскладка страницы событий
}


def detail_layout(config, kind: str) -> str:
    """Раскладка страницы детали для вида сущности: "" | "tabs" | "breit".

    Читает и нормализованный, и СЫРОЙ конфиг (значение приезжает из живого черновика
    канвы). Незнакомый вид или мусорное значение → "" (прежний вид), а не ошибка.
    """
    key = _DETAIL_LAYOUT_KEYS.get((kind or "").strip())
    node = (config or {}).get(key) if key and isinstance(config, dict) else None
    val = node.get("layout") if isinstance(node, dict) else None
    return val if val in DETAIL_LAYOUTS else ""


def product_detail_layout(config) -> str:
    """DL-16.6: "" | "tabs" — обёртка над generic-резолвером (прежние вызовы целы)."""
    return detail_layout(config, "product")


# --- UC1-1 (U-C): единый реестр секций по ТИПУ СТРАНИЦЫ ---------------------
# Одна модель (page_type, section) НАД двумя существующими реестрами: home —
# SECTIONS этого модуля (первичный источник главной), детальные — реестр
# apps.core.detail_sections (UA4-1). Потребители U-C (инспектор/draft/канва)
# читают страницы ЧЕРЕЗ этот фасад, а не через частные списки. Осознанное
# отклонение от буквы uc-плана §5: реестры остаются первичными, фасад — над
# ними (цель — единый API — та же; риск для горячего normalize()-пути ниже;
# зафиксировано в uc-plan §11). page_type `listing`/`info`/`legal` — UC1-2.
PAGE_DETAIL_MODULES = {
    "product_detail": "catalog",
    "event_detail": "events",
    "service_detail": "booking",
    "stay_detail": "stays",
}

# UC1-2: не-детальные page_type. Слоты листинга — структурные блоки каркаса
# `listing.html` (U-B); скрытие/порядок пока НЕ управляются конфигом — реестр
# даёт инспектору знание страницы, управление придёт с UC2-3/UC3-2. info/legal —
# first-class страницы текстового контента (D3; AGB — E-2/L5 через LegalDoc).
LISTING_SECTIONS = (
    ("header", _("Header & intro")),
    ("facets", _("Filters")),
    ("toolbar", _("Search & sort")),
    ("grid", _("Items grid")),
    ("pagination", _("Pagination")),
    ("empty", _("Empty state")),
    ("after", _("After-content")),
)
INFO_SECTIONS = (("about", _("About us")),)
LEGAL_SECTIONS = (
    ("impressum", "Impressum"),
    ("datenschutz", "Datenschutz"),
    ("widerruf", "Widerruf"),
    ("agb", "AGB"),  # E-2/L5: страница есть только при заданном LegalDoc-тексте
)
_STATIC_PAGE_SECTIONS = {
    "listing": LISTING_SECTIONS,
    "info": INFO_SECTIONS,
    "legal": LEGAL_SECTIONS,
}


def page_types() -> tuple[str, ...]:
    """Все page_type единого реестра: главная + детальные + листинг + инфо/право."""
    return ("home", *PAGE_DETAIL_MODULES, *_STATIC_PAGE_SECTIONS)


def page_section_keys(page_type: str) -> tuple[str, ...]:
    """Ключи секций страницы в дефолтном порядке; неизвестный page_type → ()."""
    if page_type == "home":
        return tuple(key for key, _label, _on in SECTIONS)
    if page_type in _STATIC_PAGE_SECTIONS:
        return tuple(key for key, _label in _STATIC_PAGE_SECTIONS[page_type])
    module = PAGE_DETAIL_MODULES.get(page_type)
    return detail_sections.section_keys(module) if module else ()


def page_section_labels(page_type: str) -> dict:
    """{key: lazy label} секций страницы — единый источник подписей инспектора."""
    if page_type == "home":
        return {key: label for key, label, _on in SECTIONS}
    if page_type in _STATIC_PAGE_SECTIONS:
        return dict(_STATIC_PAGE_SECTIONS[page_type])
    module = PAGE_DETAIL_MODULES.get(page_type)
    return detail_sections.section_labels(module) if module else {}


# UC1-3 (SE-9c): эмодзи-иконки секций ГЛАВНОЙ для рейла билдера (перенос из
# apps/core/views.py — реестр держит KEYS+LABELS+ICONS вместе). Дефолт — 🧩.
SECTION_ICONS = {
    "anfrage": "📝",  # DS-3b: мини-форма заявки на главной
    "hero": "🖼",
    "usp_bar": "✨",
    "finder": "🧭",  # FD-2: CTA «вопросы → 3 предложения»
    "stay_search": "🔎",
    "stay_rooms": "🛏️",
    "services": "🛠️",
    "promotions": "🏷️",
    "categories": "🗂️",
    "products": "🛍️",
    "events": "📅",
    "tours": "🏍",  # MT-F1: поездки (тур-продукт)
    "blog": "📰",  # HF-1: лента новостей
    "archetypes": "🧭",
    "about": "ℹ️",
    "process": "🪜",
    "team": "👥",
    "cta": "📣",
    "testimonials": "💬",
    "trust": "🛡️",
    "reviews": "⭐",
    "faq": "❓",
    "gallery": "🏞️",
    "before_after": "🔁",
    "contact": "✉️",
}


def page_section_icons(page_type: str) -> dict:
    """{key: emoji} секций страницы; для страниц без своих иконок — {} (потребитель
    подставляет дефолт 🧩)."""
    return dict(SECTION_ICONS) if page_type == "home" else {}


def page_inspector(config, page_type: str) -> list[dict]:
    """UC1-3: строки инспектора секций ДЕТАЛЬНОЙ страницы из единого реестра —
    [{key, label, visible[, order]}]. hide-only модули — порядок реестра; orderable
    (event) — сохранённый порядок + order (1-based), как строил home_builder_view
    вручную. home — НЕ здесь (свой формат с layout/visual/…); не-детальный
    page_type → [] (fail-safe)."""
    module = PAGE_DETAIL_MODULES.get(page_type)
    if module is None:
        return []
    nd = normalize_detail_sections((config or {}).get(detail_section_config_key(module)), module)
    hidden = set(nd.get("hidden", []))
    keys = detail_sections.section_keys(module)
    labels = detail_sections.section_labels(module)
    if not any(s.orderable for s in detail_sections.sections_for(module)):
        # FB-31 P5 (ревью): порядок, заданный в «Seitenaufbau», — тот же, что на странице
        saved = nd.get("order", [])
        keys = saved + [k for k in keys if k not in saved]
        return [{"key": k, "label": labels.get(k, k), "visible": k not in hidden} for k in keys]
    seen = set(nd.get("order", []))
    full = nd.get("order", []) + [k for k in keys if k not in seen]
    return [
        {"key": k, "label": labels.get(k, k), "order": i + 1, "visible": k not in hidden}
        for i, k in enumerate(full)
    ]


def page_sections(config, page_type: str) -> list[str]:
    """Упорядоченные ВИДИМЫЕ ключи секций страницы из конфига — ЛЮБОЙ page_type.

    home: enabled фикс-секции и включённые C-блоки в порядке конфига; детальные —
    сохранённый порядок минус скрытые (делегат `detail_section_order`); listing/
    info/legal — фиксированный порядок реестра (конфиг-управление — UC2-3/UC3-2).
    Неизвестный page_type → [] (fail-safe). `normalize_sections` определён ниже —
    поздняя привязка в runtime, порядок объявлений в модуле не важен."""
    config = config if isinstance(config, dict) else {}
    if page_type == "home":
        entries = normalize_sections(config.get("sections", []))
        return [e["key"] for e in entries if e.get("enabled")]
    if page_type in _STATIC_PAGE_SECTIONS:
        return list(page_section_keys(page_type))
    module = PAGE_DETAIL_MODULES.get(page_type)
    if module is None:
        return []
    return detail_section_order(config, module)


# Сортировка каталога: ключи валидны для keyset-пагинации (поле — реальная колонка БД,
# не JSON-имя). Маппинг ключ→(поле, descending) живёт во вьюхе product_list.
CATALOG_SORT_KEYS = ("newest", "price_asc", "price_desc")

#: T-8.1: профили витрины (ключ `profile`). "aktionen" = «Nur Aktionen»: визитка + акции,
#: каталог/корзина скрыты (`apps/core/storefront_profile.py`).
# T-8.27d: "eintrag" = «Nur Eintrag» — визитка, позиции в каталоге города ведут на
# сайт владельца.
STOREFRONT_PROFILES = ("aktionen", "eintrag")

# STU-15c: ДЕФОЛТ СОРТИРОВКИ листингов услуг/номеров/событий. У каталога такая
# настройка есть с UB2-2 (`catalog_sort`), а на трёх других листингах владелец мог
# менять только раскладку: порядок был жёстко задан вьюхой, хотя сами провайдеры
# фасетов (UB2-1) сортировать умеют. Ключи presence-minimal → golden целы.
# Допустимые значения берём У ПРОВАЙДЕРА (единый источник с витринным тулбаром),
# лениво и с кэшем: siteconfig не должен тянуть доменные модули на загрузке.
LISTING_SORT_KINDS = {"services_sort": "service", "stays_sort": "stay", "events_sort": "event"}
#: FB-31 P4 R6: умолчание порядка списков без фасетного провайдера (выбор владельца, у
#: посетителя переключателя нет). Нет ключа — порядок вьюхи, как раньше.
PAGE_SORTS = {
    "tours_sort": ("next", "name"),  # нет ключа = порядок владельца (sort_order, title)
    "blog_sort": ("oldest",),  # нет ключа = новые сверху
    "reviews_sort": ("best",),  # нет ключа = новые сверху
}


@cache
def listing_sort_keys(config_key: str) -> tuple[str, ...]:
    """Ключи сортировки листинга — те же, что предлагает его тулбар посетителю."""
    kind = LISTING_SORT_KINDS.get(config_key or "")
    if not kind:
        return ()
    from apps.core.facets import provider_for

    return tuple(provider_for(kind).sort_keys().keys())


# --- UC2-1: page-scoped draft-модуль --------------------------------------------
# Единая декларация «какие плоские конфиг-ключи принадлежат какому page_type» +
# generic-наложение per-page ключей драфта. Хранение ОСТАЁТСЯ плоским (решение
# «виртуальный фасад», docs/uc2-1-page-draft-plan-2026-07-02.md §2): «pages» —
# срез, не ключ конфига; normalize/history/storefront-ридеры не тронуты.
# «cart» есть в реестре, но не в page_types() — у корзины нет своей страницы
# редактора, её ключ правится панелью каталога.
_PAGE_DETAIL_KEYS = ("event_detail", "product_detail", "service_detail", "stay_detail")
_PAGE_LAYOUT_KEYS = (
    "catalog_layout",
    "events_index_layout",
    "stay_index_layout",
    "service_index_layout",
)
# LAY-5: дефолты страничных раскладок в ОДНОМ месте — по ним резолвер понимает,
# трогал ли владелец сетку. Раньше они были рассыпаны по normalize и по вьюхам,
# и «шаблон уважает выбор владельца» было не на чем построить.
# LAY-3a-2: страницы, у которых сетка была зашита литералом в шаблоне (разведка —
# план LAY §13). Ключ presence-minimal, как `service_index_layout`: пока владелец
# не выбрал раскладку, ключа нет и страница рисуется прежними классами (пиксельная
# неизменность ненастроенных витрин). Дефолт описывает ровно ту прежнюю сетку —
# он нужен правилу Р-3 (`layout_is_untouched`), а не для материализации.
OPTIONAL_PAGE_LAYOUTS = {
    "promo_index_layout": {"preset": "cols3", "mobile": 2},  # /aktionen/
    "combos_layout": {"preset": "cols4", "mobile": 2},  # /kombi/
    "tours_layout": {"preset": "cols2", "mobile": 1},  # /touren/
    "lookbook_layout": {"preset": "cols4", "mobile": 1},  # /lookbook/<slug>/
    "reviews_page_layout": {"preset": "cols2", "mobile": 1},  # /bewertungen/
    "wishlist_layout": {"preset": "cols4", "mobile": 1},  # /merkzettel/
    "blog_index_layout": {"preset": "cols3", "mobile": 1},  # /blog/
}

PAGE_LAYOUT_DEFAULTS = {
    "catalog_layout": {"preset": "cols3"},
    "events_index_layout": {"preset": "list"},
    "stay_index_layout": {"preset": "cols3", "mobile": 1},
    "service_index_layout": {"preset": "cols2"},
    **OPTIONAL_PAGE_LAYOUTS,
}


def optional_page_layout(config, key: str):
    """LAY-3a-2: раскладка страницы из `OPTIONAL_PAGE_LAYOUTS` или `None`.

    `None` означает «владелец сетку не задавал» — шаблон рисует прежние классы.
    """
    value = (config or {}).get(key)
    return value if isinstance(value, dict) else None


def page_layout_ctx(config, key: str, name: str) -> dict:
    """Контекст витрины для такой раскладки: `<name>_grid` (классы Tailwind, пусто =
    прежняя вёрстка) и `<name>_layout` (объект для `sf_grid_attrs`)."""
    layout = optional_page_layout(config, key)
    return {
        f"{name}_grid": grid_class_string(layout) if layout else "",
        f"{name}_layout": layout,
    }


def layout_is_untouched(layout, key: str) -> bool:
    """Раскладка страницы `key` равна её дефолту (владелец сетку не менял)?

    Нужен решению владельца Р-3 (волна LAY): плотность, которую подразумевает
    шаблон страницы, — рекомендация, а не приказ. Раньше выбор шаблона снимал
    явные колонки («выставил 5 в ряд, выбрал Magazin — стало 2»).

    `tail` и параметры «типа вывода» из сравнения исключены (прецедент
    `layout_is_default` для секций главной): они описывают не плотность, а
    поведение хвоста и ленты, и не должны запрещать рекомендацию.
    """
    default = normalize_layout(
        None,
        PAGE_LAYOUT_DEFAULTS.get(key),
        extra_presets=PAGE_EXTRA_PRESETS.get(key, ()),
    )
    skip = ("tail", "rows", "page_size", "speed", "scroll", "balance")
    current = {k: v for k, v in (layout or {}).items() if k not in skip}
    return current == {k: v for k, v in default.items() if k not in skip}


_PAGE_BOOL_KEYS = ("catalog_show_filters", "catalog_subcats_first", "cart_show_upsell")
# DL-21.1: строковые шаблоны СТРАНИЦ (валидатор → "" = снять ключ); группа объявлена явно,
# чтобы замок «реестр PAGE_CONFIG_KEYS = группы применения» видел ключ, а не ad-hoc ветку.
#: Ключ шаблона страницы → его нормализатор. Реестр, а не ветка `if`: у каждой
#: поверхности свой набор допустимых кодов, и добавление новой не должно требовать
#: правки `apply_page_payload`.
#: STU-18g (фидбэк владельца 2026-09-11 «в каталоге шаблон меняется сразу при клике,
#: у акций — только после Save и перезагрузки»): обзор акций отсутствовал здесь, и
#: живой черновик его выбор молча выбрасывал — правка была видна только после Save.
_PAGE_STYLE_KEYS = ("catalog_page_style", "promo_page_style")


PAGE_CONFIG_KEYS = {
    "home": (),  # sections/section_titles/… — собственный generic-путь драфта
    "product_detail": ("product_detail",),
    "event_detail": ("event_detail",),
    "service_detail": ("service_detail",),
    "stay_detail": ("stay_detail",),
    "listing": (
        "catalog_layout",
        "events_index_layout",
        "stay_index_layout",
        "service_index_layout",
        "catalog_show_filters",
        "catalog_sort",
        "catalog_subcats_first",
        "catalog_page_style",  # DL-21.1: шаблон корневой страницы каталога
        "promo_page_style",  # DL-21.2: шаблон обзорной страницы акций (STU-18g)
        "page_styles",  # STU-18d: композиция девяти листингов
        # STU-15c: дефолт сортировки листингов услуг/номеров/событий.
        "services_sort",
        "stays_sort",
        "events_sort",
    ),
    "cart": ("cart_show_upsell",),
    "info": (),
    "legal": (),
}


def apply_page_payload(cfg: dict, data: dict) -> None:
    """Generic-наложение page-scoped ключей драфта на конфиг (UC2-1, слайс B).

    Семантика 1:1 с прежними per-page ветками site_preview_draft: детальные —
    dict как есть (normalize_* чистят на следующем normalize), раскладки —
    только валидный preset (⚠️ service_index_layout не материализуется
    normalize'ом — особенность сохранена: кладём только присланный валидный),
    флаги — строгий bool, сортировка — по CATALOG_SORT_KEYS. Невалидное
    молча игнорируется (драфт fail-safe, как раньше)."""
    # FB-31 P6 (решение владельца): разделы деталей правит только «Seitenaufbau» —
    # черновик Студии их не накладывает (`_PAGE_DETAIL_KEYS` остаются в реестре ключей
    # страниц для среза конфига и превью).
    for key in _PAGE_LAYOUT_KEYS:
        lay = data.get(key)
        # DS-5c (находка адверсариального ревью): страничные extra-пресеты
        # (прайс-виды каталога) валидны и в драфте — паритет с Save-путём.
        if isinstance(lay, dict) and (
            lay.get("preset") in LAYOUT_PRESETS
            or lay.get("preset") in PAGE_EXTRA_PRESETS.get(key, ())
        ):
            # LAY-3b: параметры «типа вывода» тоже уезжают в черновик — иначе
            # выбор «слайдер / 2 ряда / 24 на странице» был бы виден только после
            # Save. Клампы делает normalize_layout ниже по общему пути.
            cfg[key] = {
                k: lay[k]
                for k in ("preset", "scroll", "tail", "rows", "page_size", "speed")
                if k in lay
            }
    for key in _PAGE_BOOL_KEYS:
        if isinstance(data.get(key), bool):
            cfg[key] = data[key]
    if data.get("catalog_sort") in CATALOG_SORT_KEYS:
        cfg["catalog_sort"] = data["catalog_sort"]
    # STU-15c: дефолт сортировки листингов — "" законно (снимает ключ).
    for key in LISTING_SORT_KINDS:
        if key not in data:
            continue
        if data.get(key) in listing_sort_keys(key):
            cfg[key] = data[key]
        else:
            cfg.pop(key, None)
    # FB-31 P6: шаблоны страниц (каталог, обзор акций, девять листингов) — только
    # «Seitenaufbau»; черновик Студии их не накладывает.


def page_config(config, page_type: str) -> dict:
    """Срез нормализованного конфига для page_type — {key: value} по реестру.

    Ключи, отсутствующие в нормализованном конфиге (напр. нематериализованный
    service_index_layout), не попадают в срез. Неизвестный page_type → {}."""
    cfg = normalize(config)
    return {k: cfg[k] for k in PAGE_CONFIG_KEYS.get(page_type, ()) if k in cfg}


TEXT_FIELDS = [
    "hero_title",
    "hero_text",
    "about_title",
    "about_text",
    # H1.2: заголовок и интро страницы каталога (сущность «список»), правятся инлайн.
    "catalog_title",
    "catalog_intro",
    # Заголовок и примечание страницы корзины — правятся инлайн на канве.
    "cart_title",
    "cart_note",
    # Заголовок блока кросс-селла («Passt dazu») в корзине — правится инлайн.
    "cart_upsell_title",
    # H1.2: тэглайн подвала сайта (виден на всех страницах), правится инлайн.
    "footer_text",
]

# M20: вложенные текстовые поля секций, редактируемые инлайн (dotted path
# "<секция>.<поле>"). Белый список — защита от записи произвольных ключей.
NESTED_TEXT_FIELDS = ["cta.title", "cta.text"]

# Стиль hero-баннера: plain — белая карточка (дефолт, как было), accent —
# фон акцентным цветом (Tenant.primary_color). Гейтим цветной фон флагом, а не
# самим primary_color: у легаси-тенантов он "#000000" и без флага витрина
# выглядит как раньше.
# DS-3b (Fokus): "split" — текст слева на чистом поле, фото справа (hero_image
# или первый слайд heroes; слайдер при split не крутится — ограничение v1).
# DL-13 (C1/C2): "fullscreen" — full-bleed фото ~86 vh с текстом слева снизу и
# «стеклянной» карточкой первой акции (без фото честно падает на accent);
# "bento" — мозаика плиток (акция дня · категория · часы · Newsletter · рейтинг),
# плитки без данных выпадают. Управление — селект «Banner» билдера (был чекбокс
# hero_accent: Save безусловно писал accent/plain и затирал split любой сборки).
HERO_STYLES = ("plain", "accent", "split", "fullscreen", "bento", "mosaik")
HERO_STYLE_LABELS = (
    ("plain", _("Banner: Standard")),
    ("accent", _("Banner: Akzentfläche")),
    ("split", _("Banner: Text + Foto")),
    ("fullscreen", _("Banner: Vollbild-Foto")),
    ("bento", _("Banner: Bento-Kacheln")),
    ("mosaik", _("Banner: Foto mit Kacheln")),
)

# Навигация витрины (M20 ④): пункты шапки, их порядок и стиль.
# (key, подпись, url_name, требуемый модуль | None). offers/products — всегда
# доступны; остальные показываются только при активном модуле.
NAV_ITEMS = [
    ("offers", _("Offers"), "storefront-home", None),
    ("products", _("Products"), "storefront-products", None),
    ("booking", _("Book"), "storefront-termin", "booking"),
    ("stays", _("Stay"), "storefront-unterkunft", "stays"),
    ("events", _("Events"), "storefront-events", "events"),
    ("jobs", _("Request a quote"), "storefront-anfrage", "jobs"),
    ("inbox", _("Ask a question"), "storefront-message", "inbox"),
    # HF-1 (фидбэк владельца 2026-07-31, пп. 7/9/14): акции, страница «О нас» и
    # новости были достижимы только вручную собранным меню — в дефолтной шапке их
    # не было вовсе. Теперь это обычные пункты: акции и новости гейтятся своим
    # модулем, «О нас» доступна всегда (страница витрины есть у каждого бизнеса).
    ("promotions", _("Aktionen"), "storefront-aktionen", "promotions"),
    ("blog", _("News"), "storefront-blog", "blog"),
    ("about", _("About us"), "storefront-about", None),
    # ST-8 (запрос владельца «не разделы на главной, а отдельные страницы»):
    # галерея/отзывы/команда как самостоятельные пункты. Модуля у них нет —
    # гейт по НАЛИЧИЮ контента живёт в menu._page_has_content (пустая страница
    # отдаёт 404, поэтому и пункт не должен вести в никуда).
    ("gallery", _("Galerie"), "storefront-gallery", None),
    ("team", _("Unser Team"), "storefront-team", None),
    ("reviews", _("Bewertungen"), "storefront-reviews", None),
    # 2026-08-06 (аудит демо): страницы, до которых из меню не было пути.
    # 4-й элемент — требуемый модуль: пункт гаснет, если модуль выключен.
    # НЕ добавляем сюда `account`/`wishlist`: у них уже есть иконки в шапке
    # (_header_icons.html 👤/♥) — пункт меню был бы вторым входом в то же место.
    # `combos` дополнительно гейтится наличием наборов (menu._page_has_content):
    # модуль orders включён почти у всех, а пустая страница набора — не пункт меню.
    ("loyalty", _("Treue"), "storefront-loyalty", "loyalty"),
    ("gift", _("Geschenkgutschein"), "storefront-gutschein", "gift"),
    ("combos", _("Kombi-Angebote"), "storefront-combos", "orders"),
]
_NAV_KNOWN = {key for key, _l, _u, _m in NAV_ITEMS}
# Стиль шапки: classic (лого слева + ссылки справа, как было), centered (лого
# по центру, ссылки под ним), minimal (только лого, всё меню в бургере), panel (FB-34.3:
# кнопка «Menü», рядом строка разделов, всё меню — в выезжающей панели), shop (FB-34 D1: строка
# о доставке, та же кнопка, большой поиск, разделы отдельной строкой).
NAV_STYLES = ("classic", "centered", "minimal", "panel", "shop")
#: Виды шапки, где всё меню живёт в выезжающей панели (`storefront/menu/_drawer.html`).
PANEL_NAV_STYLES = ("panel", "shop")

# S7: многоуровневое меню. Узел = {label, type, target, enabled, icon, children}.
# type определяет, как строится ссылка (резолв — apps.tenants.menu):
#   archetype  → target = ключ модуля (catalog/booking/…), ссылка из реестра;
#   category   → target = slug категории каталога (/sortiment/?kategorie=…);
#   promo_group→ target = группа акций (S6; до S6 ссылки нет);
#   page       → target = спец-страница витрины (home/offers; loyalty — S5);
#   url        → target = произвольный URL (внешний/относительный);
#   anchor     → target = якорь секции главной (#aktionen);
#   group      → без своей ссылки, только родитель выпадающего подменю;
#   categories → MEN-15: авто-подменю категорий каталога с картинками. target
#                пуст = корневые категории, иначе slug родителя (его подкатегории).
#                Список НЕ ведётся руками: добавил категорию — она в меню.
# FB-30.14: пункт-функция нижней панели (не ссылка на страницу): открыть меню сайта,
# поиск, корзина, акции, звонок, кабинет клиента. Реестр целей — здесь, рендер — menu.py.
MENU_ACTIONS = ("menu", "search", "cart", "deals", "call", "account")

MENU_NODE_TYPES = (
    "action",
    "archetype",
    "category",
    "categories",
    "promo_group",
    "page",
    "url",
    "anchor",
    "group",
    # FB-23a: пункт ведёт на конкретную сущность (target = её pk; тур — slug).
    "product",
    "service",
    "stay",
    "event",
    "tour",
    "promotion",
    # M21.6: своя страница сайта (target = slug core.ContentPage).
    "cpage",
)
_MAX_MENU_ITEMS = 20  # потолок пунктов на уровень
# FB-23a (решение владельца 2026-11-07): 3 уровня — как стандарт рынка (Shopify).
_MENU_MAX_DEPTH = 3
#: FB-23a: вид выпадающей панели пункта верхнего уровня. "" (ключа нет) = как раньше:
#: плитки, если у подпунктов есть фото, иначе список. list · tiles · mega (как портал:
#: слева подразделы, справа 3-й уровень) · columns (подразделы — колонки, 3-й уровень —
#: ссылки под ними) · strip (полоса иконок/фото под шапкой).
MENU_LAYOUTS = ("list", "tiles", "mega", "columns", "strip")
_MENU_DESC_MAX = 120
#: FB-23d: подвал из колонок ссылок — потолки.
_FOOTER_MAX_COLUMNS = 6
_FOOTER_MAX_LINKS = 12


#: FB-33 32g2: схемы, с которыми адрес владельца пишется (`_menu_href`) и выводится в `href`
#: (`siteui.safe_href`) — один список на хранение и вывод
HREF_SCHEMES = ("http://", "https://", "mailto:", "tel:", "sms:", "whatsapp:")


def _menu_href(value) -> str:
    """Ссылка/картинка пункта меню: только `HREF_SCHEMES` и относительные (правило
    `siteui.safe_href`); `javascript:`, `data:`, `//host` → "" (узел-url тогда выпадет)."""
    s = _s(value)[:500]
    # FB-33 стопка 15 M5e-1a (ревью security №3): управляющие символы, пробелы и `\` внутри
    # ссылки браузер толкует по-своему (`/\host` — чужой сайт, `java\tscript:`) — не пускаем
    if any(c.isspace() or c == "\\" or unicodedata.category(c) in ("Cc", "Cf") for c in s):
        return ""
    low = s.lower()
    if low.startswith(HREF_SCHEMES) or s.startswith(("#", "?")):
        return s  # FB-33 32g: `?kat=…` — та же страница с фильтром, схемы нет
    if s.startswith("/") and not s.startswith("//"):
        return s
    return ""


def _menu_locales() -> tuple[str, ...]:
    from django.conf import settings

    return tuple(code for code, _name in settings.LANGUAGES)


# Соответствие легаси-пунктов nav → узлы меню (для вывода menus.top из nav).
_NAV_KEY_TO_NODE = {
    "offers": ("page", "home"),
    "products": ("archetype", "catalog"),
    "booking": ("archetype", "booking"),
    "stays": ("archetype", "stays"),
    "events": ("archetype", "events"),
    "jobs": ("archetype", "jobs"),
    "inbox": ("archetype", "inbox"),
    "promotions": ("archetype", "promotions"),  # HF-1
    "blog": ("archetype", "blog"),  # HF-1
    "about": ("page", "about"),  # HF-1
    "gallery": ("page", "gallery"),  # ST-8
    "team": ("page", "team"),  # ST-8
    "reviews": ("page", "reviews"),  # ST-8
    "loyalty": ("page", "loyalty"),
    "gift": ("page", "gift"),
    "combos": ("page", "combos"),
    # `account` в NAV_ITEMS не входит (иконка 👤 в шапке), но маппинг оставляем:
    # владелец может добавить текстовый пункт вручную в конструкторе меню.
    "account": ("page", "account"),
}


def cover_href(value) -> str:
    """FB-33 32g: ссылка кнопки обложки — правило `_menu_href`, но рабочую ссылку владельца
    приводим, а не стираем: обычный пробел внутри адреса — `%20` (так его читал браузер),
    `www.host` — с `https://`, адрес без схемы и без `/`, `#`, `?` в начале — с `/` (32g2).

    `:` до первого `/`, `?`, `#` — чужая схема (`javascript:`) или порт (`host:8080`): не отличить,
    поэтому пусто. `//host` и `/\\host` тоже пусты: их отверг `_menu_href`, `/` к ним не дописываем."""
    s = _s(value).strip().replace(" ", "%20")
    if not s or s.startswith(("/", "#", "?")) or s.lower().startswith(HREF_SCHEMES):
        return _menu_href(s)
    if ":" in re.split(r"[/?#]", s, maxsplit=1)[0]:
        return ""
    return _menu_href(("https://" if re.match(r"www\.[^./?#]", s, re.I) else "/") + s)


def _clean_menu_node(raw, depth: int):
    """Узел меню из произвольного value; None — если без подписи. Глубина
    ограничена _MENU_MAX_DEPTH (дети дальше не разбираются)."""
    if not isinstance(raw, dict):
        return None
    label = _s(raw.get("label"))[:80]
    if not label:
        return None
    ntype = raw.get("type") if raw.get("type") in MENU_NODE_TYPES else "url"
    target = _s(raw.get("target"))
    if ntype == "url":
        target = _menu_href(target)  # FB-23a: javascript:/data: в шапку не пускаем
    if ntype == "action" and target not in MENU_ACTIONS:
        return None  # FB-30.14: неизвестная функция — пункт выпадает, а не ведёт в никуда
    node = {
        "label": label,
        "type": ntype,
        "target": target,
        "enabled": bool(raw.get("enabled", True)),
        "icon": _s(raw.get("icon"))[:8],
        "children": [],
    }
    # i18n (двуязычная витрина): переводы подписи узла {"de":..,"en":..}; пусто →
    # одноязычно (label). menu._resolve выбирает по локали. Ключ добавляем только
    # при наличии переводов — легаси-меню не раздуваем.
    # Фидбэк 2026-08-26: узел «categories» может показывать в подменю ещё и
    # НАБОРЫ меню («меню картинками по наборам и категориям»). Ключ presence-
    # minimal: пишем только при True, иначе legacy-меню раздувалось бы флагом.
    if raw.get("with_combos"):
        node["with_combos"] = True
    li18n = raw.get("label_i18n")
    if isinstance(li18n, dict):
        # FB-23a: переводы на ВСЕ языки витрины (было только de/en).
        allowed = _menu_locales()
        clean_li18n = {loc: _s(v) for loc, v in li18n.items() if loc in allowed and _s(v)}
        if clean_li18n:
            node["label_i18n"] = clean_li18n
    # FB-23a: фото и подпись пункта, авто-подкатегории у пункта-категории, вид
    # выпадашки у верхнего уровня — все presence-minimal (легаси-меню не раздуваем).
    image = _menu_href(raw.get("image"))
    if image.lower().startswith(("http://", "https://", "/")):
        node["image"] = image
    desc = _s(raw.get("desc"))[:_MENU_DESC_MAX]
    if desc:
        node["desc"] = desc
        tr = raw.get("desc_i18n")  # FB-34.26: как label_i18n; без подписи перевод не нужен
        tr = {
            loc: _s(text)[:_MENU_DESC_MAX]
            for loc, text in (tr.items() if isinstance(tr, dict) else ())
            if loc in _menu_locales() and _s(text)
        }
        if tr:
            node["desc_i18n"] = tr
    if ntype == "category" and raw.get("auto"):
        node["auto"] = True
    if depth == 1 and raw.get("layout") in MENU_LAYOUTS:
        node["layout"] = raw["layout"]
    if depth < _MENU_MAX_DEPTH and isinstance(raw.get("children"), list):
        for child in raw["children"][:_MAX_MENU_ITEMS]:
            cleaned = _clean_menu_node(child, depth + 1)
            if cleaned is not None:
                node["children"].append(cleaned)
    return node


def _clean_menu_items(raw):
    out = []
    if isinstance(raw, list):
        for item in raw[:_MAX_MENU_ITEMS]:
            node = _clean_menu_node(item, 1)
            if node is not None:
                out.append(node)
    return out


def _nav_to_menu_nodes(nav: dict) -> list[dict]:
    """Вывести узлы top-меню из легаси-nav (та же плоская шапка)."""
    labels = {key: label for key, label, _u, _m in NAV_ITEMS}
    nodes = []
    for item in nav["items"]:
        mapping = _NAV_KEY_TO_NODE.get(item["key"])
        if mapping is None:
            continue
        ntype, target = mapping
        nodes.append(
            {
                "label": str(labels.get(item["key"], item["key"])),
                "type": ntype,
                "target": target,
                "enabled": bool(item["enabled"]),
                "icon": "",
                "children": [],
            }
        )
    return nodes


def _normalize_menus(raw, nav: dict) -> dict:
    """top/bottom меню. Нет `menus` → top из nav, bottom выключен (авто таб-бар)."""
    if not isinstance(raw, dict):
        return {
            "top": {
                "style": nav["style"],
                "sticky": nav["sticky"],
                "items": _nav_to_menu_nodes(nav),
            },
            "bottom": {"enabled": False, "items": []},
        }
    top = raw.get("top") if isinstance(raw.get("top"), dict) else {}
    bottom = raw.get("bottom") if isinstance(raw.get("bottom"), dict) else {}
    top_style = top.get("style")
    out = {
        "top": {
            "style": top_style if top_style in NAV_STYLES else nav["style"],
            "sticky": bool(top.get("sticky", nav["sticky"])),
            "items": _clean_menu_items(top.get("items")),
        },
        "bottom": {
            "enabled": bool(bottom.get("enabled", False)),
            "items": _clean_menu_items(bottom.get("items")),
        },
    }
    # FB-23d: подвал из колонок ссылок; нет колонок — ключа нет (прежний подвал
    # байт-в-байт, golden целы).
    footer = raw.get("footer") if isinstance(raw.get("footer"), dict) else {}
    columns = _clean_footer_columns(footer.get("columns"))
    if columns:
        out["footer"] = {"columns": columns}
    return out


def _clean_footer_columns(raw) -> list[dict]:
    out = []
    if not isinstance(raw, list):
        return out
    allowed = _menu_locales()
    for col in raw[:_FOOTER_MAX_COLUMNS]:
        if not isinstance(col, dict):
            continue
        label = _s(col.get("label"))[:60]
        links = []
        for item in (col.get("items") or [])[:_FOOTER_MAX_LINKS]:
            # ссылка подвала — лист: детей не бывает (глубина = последний уровень)
            node = _clean_menu_node(item, _MENU_MAX_DEPTH)
            if node is not None:
                links.append(node)
        if not label and not links:
            continue
        clean = {"label": label, "items": links}
        li18n = col.get("label_i18n")
        if isinstance(li18n, dict):
            tr = {loc: _s(v)[:60] for loc, v in li18n.items() if loc in allowed and _s(v)}
            if tr:
                clean["label_i18n"] = tr
        out.append(clean)
    return out


# Шрифты витрины (P2a). ТОЛЬКО системные стеки — без загрузки веб-шрифтов
# (Google Fonts через CDN = риск GDPR в DE; self-host WOFF2 — отдельно, когда
# будут файлы). (body_stack, head_stack) для CSS-переменных --font-body/--font-head.
_SANS = (
    'ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, '
    '"Helvetica Neue", Arial, sans-serif'
)
_SERIF = 'Georgia, Cambria, "Times New Roman", Times, serif'
_ROUNDED = 'ui-rounded, "SF Pro Rounded", "Hiragino Maru Gothic ProN", system-ui, sans-serif'
FONTS = {
    "system": (_SANS, _SANS),  # дефолт — как было
    "serif": (_SANS, _SERIF),  # элегантные serif-заголовки + sans-тело
    "rounded": (_ROUNDED, _ROUNDED),  # мягкий округлый
    # DS-1: self-hosted WOFF2 (static/fonts, OFL; @font-face в app.css с
    # unicode-range latin/latin-ext/cyrillic) — грузятся лениво, только когда
    # семейство реально в --font-head. Тело остаётся системным (скорость/CLS).
    "editorial": (_SANS, '"Playfair Display", Georgia, Cambria, serif'),
    "organic": (_SANS, '"Nunito", ui-rounded, system-ui, sans-serif'),
    # DL-1: display-гарнитуры «акционных» Look'ов (latin/latin-ext; кириллических
    # сабсетов у этих семейств нет — заголовки на ru/uk честно падают в фолбэк).
    "condensed": (_SANS, '"Barlow Condensed", "Arial Narrow", Arial, sans-serif'),
    "bricolage": (_SANS, '"Bricolage Grotesque", "Helvetica Neue", Arial, sans-serif'),
    "space": (_SANS, '"Space Grotesk", "Helvetica Neue", Arial, sans-serif'),
    "schibsted": (_SANS, '"Schibsted Grotesk", "Helvetica Neue", Arial, sans-serif'),
    # DL-13 (2026-09-02): шесть новых Look-семейств (self-hosted, OFL).
    "archivo": (_SANS, '"Archivo", "Helvetica Neue", Arial, sans-serif'),
    "archivo_black": (_SANS, '"Archivo Black", Impact, "Arial Black", sans-serif'),
    "quicksand": (_SANS, '"Quicksand", ui-rounded, system-ui, sans-serif'),
    "alfaslab": (_SANS, '"Alfa Slab One", "Rockwell", Georgia, serif'),
    "cormorant": (_SANS, '"Cormorant Garamond", Georgia, Cambria, serif'),
    "manrope": (_SANS, '"Manrope", "Helvetica Neue", Arial, sans-serif'),
}


def font_stacks(font_key: str) -> tuple[str, str]:
    """(body_stack, head_stack) по ключу шрифта; неизвестный → system."""
    return FONTS.get(font_key, FONTS["system"])


# SE-3b: глобальная типографика витрины. Намеренно НЕ управляем абсолютным
# размером шрифта — витрина на Tailwind с фикс-классами text-* (em-каскад почти не
# работает, а единый размер заголовков сломал бы типошкалу). Управляем тем, что
# ложится чисто: НАЧЕРТАНИЕ заголовков (вес) и МЕЖСТРОЧНЫЙ интервал тела. Пары
# шрифтов — отдельный контрол `font` (FONTS). Пустые (0/0.0) = дефолт без регрессии.
FONT_WEIGHTS = (300, 400, 500, 600, 700, 800)


def _clean_weight(value) -> int:
    """SE-3b: начертание из набора FONT_WEIGHTS (иначе 0 = «не задано»)."""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return 0
    return v if v in FONT_WEIGHTS else 0


def _clean_line_height(value) -> float:
    """SE-3b: межстрочный интервал 1.0..2.0 (иначе 0.0 = «не задан»)."""
    if value in (None, ""):
        return 0.0
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    return round(v, 2) if 1.0 <= v <= 2.0 else 0.0


def normalize_typography(raw) -> dict:
    """SE-3b: глобальная типографика {weight_head, line_height}. Пустые = дефолт."""
    t = raw if isinstance(raw, dict) else {}
    return {
        "weight_head": _clean_weight(t.get("weight_head")),
        "line_height": _clean_line_height(t.get("line_height")),
    }


_MAX_ITEMS = 12  # потолок строк для FAQ/Testimonials (анти-флуд)


def _s(value) -> str:
    return value.strip() if isinstance(value, str) else ""


_MAX_HEROES = 6  # потолок слайдов баннера-слайдера (M20U-2)


#: FB-22: оформление слайда баннера. Нет ключа = прежний вид (по центру, тёмная вуаль,
#: белый текст).
HERO_SLIDE_STYLE = {
    "align": ("left", "center", "right"),
    "overlay": ("none", "light", "dark"),
    "tone": ("light", "dark"),
}
_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


#: FB-29.2: сколько баннеров из библиотеки показывает одно место (слайдер).
BANNER_PICK_MAX = 10


def clean_banner_choice(raw) -> dict:
    """FB-29.2: выбор места показа баннеров — {pick, auto, interval, arrows},
    presence-minimal: `pick` — UUID из библиотеки в порядке владельца; автопрокрутка
    включена, пока явно не выключена; интервал 4–12 с (6 — умолчание, не хранится);
    стрелки — только когда включены. Пусто — ключа нет вовсе."""
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    pick = clean_pick(raw.get("pick"))[:BANNER_PICK_MAX]
    if pick:
        out["pick"] = pick
    if _is_off(raw.get("auto")):
        out["auto"] = False
    try:
        interval = int(raw.get("interval") or 0)
    except (TypeError, ValueError):
        interval = 0
    if 4 <= interval <= 12 and interval != 6:
        out["interval"] = interval
    if raw.get("arrows") and not _is_off(raw.get("arrows")):
        out["arrows"] = True
    # FB-29.2 S6: блок-место — показывает баннеры, которым ТЕКУЩАЯ страница задана в
    # «Wo zeigen» (место на странице задаёт структура, список страниц — сам баннер).
    if raw.get("from_page") and not _is_off(raw.get("from_page")):
        out["from_page"] = True
    # FB-32 S3: «Ein Banner» — из нескольких выбранных показывается первый, без слайдера
    # (остальные остаются в списке); без ключа — слайдер, как раньше.
    if raw.get("single") and not _is_off(raw.get("single")):
        out["single"] = True
    return out


def _is_off(value) -> bool:
    """«Выключено» из формы или JSON: False, 0, "0", "false", "off", "no"."""
    if isinstance(value, str):
        return value.strip().lower() in ("0", "false", "off", "no")
    return value is False or value == 0 and value is not None and not isinstance(value, bool)


def normalize_heroes(raw) -> list[dict]:
    """M20U-2: слайды баннера → [{image, title, text, button_label, button_url}].

    Пустые (без image/title/text) отбрасываются; кап _MAX_HEROES. Back-compat:
    отсутствие/мусор → [], тогда витрина показывает одиночный hero_* как раньше.
    """
    out = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        h = {
            "image": _s(item.get("image")),
            "title": _s(item.get("title"))[:200],
            "text": _s(item.get("text"))[:400],
            "button_label": _s(item.get("button_label"))[:60],
            # FB-22: только безопасные схемы (как пункт меню) — javascript:/data: → ""
            "button_url": _menu_href(item.get("button_url"))[:300],
        }
        # FB-22: ссылка из списка целей меню («type:target»), оформление и даты показа —
        # presence-minimal (старые слайды байт-в-байт).
        link = _s(item.get("link"))
        if ":" in link and link.split(":", 1)[0] in MENU_NODE_TYPES:
            h["link"] = link[:200]
        for key, allowed in HERO_SLIDE_STYLE.items():
            if item.get(key) in allowed:
                h[key] = item[key]
        for key in ("starts", "ends"):
            day = _s(item.get(key))
            if _ISO_DAY.match(day):
                h[key] = day
        if item.get("click_all"):
            h["click_all"] = True
        if h["image"] or h["title"] or h["text"]:
            out.append(h)
        if len(out) >= _MAX_HEROES:
            break
    return out


def _clean_gallery(value, cap: int) -> list[dict]:
    """FileRef-список (dict'ы с непустым url), не длиннее cap. Для галерей."""
    out = []
    for ref in value if isinstance(value, list) else []:
        if isinstance(ref, dict) and ref.get("url"):
            out.append(ref)
        if len(out) >= cap:
            break
    return out


def _clean_pairs(value, key_a: str, key_b: str) -> list[dict]:
    """Список dict'ов {key_a, key_b} из произвольного value — обе строки, первая
    непустая (иначе пропуск); максимум _MAX_ITEMS. Для FAQ/Testimonials."""
    out = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        a, b = _s(item.get(key_a)), _s(item.get(key_b))
        if a:
            out.append({key_a: a, key_b: b})
        if len(out) >= _MAX_ITEMS:
            break
    return out


def clean_testimonials(value) -> list[dict]:
    """GK-6: отзывы-витрина — {name, text} + presence-minimal `stars` (1..5) и
    `photo` (URL-строка, как team.photo). Общий _clean_pairs не расширяем — его
    делят faq/process (golden целы: без extras выход байт-в-байт прежний)."""
    out = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        name, text = _s(item.get("name")), _s(item.get("text"))
        if not name:
            continue
        entry = {"name": name, "text": text}
        try:
            stars = int(str(item.get("stars", "")).strip() or 0)
        except (TypeError, ValueError):
            stars = 0
        if 1 <= stars <= 5:
            entry["stars"] = stars
        photo = _s(item.get("photo"))[:500]
        if photo:
            entry["photo"] = photo
        out.append(entry)
        if len(out) >= _MAX_ITEMS:
            break
    return out


def testimonials_to_text(items) -> str:
    """GK-6: сериализация отзывов в textarea: «Name | Text[ | Sterne][ | Foto-URL]»
    (хвостовые части — только при заполненных; 2-частный round-trip байт-в-байт)."""
    lines = []
    for i in items or []:
        line = f"{i.get('name', '')} | {i.get('text', '')}".rstrip(" |")
        if i.get("stars") or i.get("photo"):
            line += f" | {i.get('stars') or ''}"
        if i.get("photo"):
            line += f" | {i['photo']}"
        lines.append(line)
    return "\n".join(lines)


def text_to_testimonials(text: str) -> list[dict]:
    """GK-6: парс «Name | Text | Sterne | Foto-URL» (валидация в clean_testimonials)."""
    items = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split("|", 3)]
        items.append(
            {
                "name": parts[0],
                "text": parts[1] if len(parts) > 1 else "",
                "stars": parts[2] if len(parts) > 2 else "",
                "photo": parts[3] if len(parts) > 3 else "",
            }
        )
    return clean_testimonials(items)


def pairs_to_text(items, key_a: str, key_b: str) -> str:
    """Сериализация пар в textarea кабинета: «A | B» по строке."""
    return "\n".join(f"{i.get(key_a, '')} | {i.get(key_b, '')}".rstrip(" |") for i in items or [])


def text_to_pairs(text: str, key_a: str, key_b: str) -> list[dict]:
    """Парс textarea кабинета: строка «A | B» → {key_a, key_b} (первое « | » — разделитель)."""
    pairs = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        a, _sep, b = line.partition("|")
        pairs.append({key_a: a.strip(), key_b: b.strip()})
    return pairs[:_MAX_ITEMS]


def clean_usp(value) -> list[dict]:
    """A.3: пункты полосы доверия → [{icon, label}]. icon валидируется по USP_ICONS
    (неизвестный → "check"), label обязателен (иначе пропуск). Максимум _MAX_USP."""
    out = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        label = _s(item.get("label"))
        if not label:
            continue
        icon = item.get("icon")
        entry = {"icon": icon if icon in USP_ICONS else "check", "label": label}
        # GK-5: опциональное описание столпа — presence-minimal (без text старые
        # конфиги байт-в-байт, golden целы; паттерн _text_style).
        text = _s(item.get("text"))[:200]
        if text:
            entry["text"] = text
        out.append(entry)
        if len(out) >= _MAX_USP:
            break
    return out


def stats_to_text(rows) -> str:
    """GK-4: сериализация полосы цифр в textarea редактора: «wert | label» по строке
    (обратный путь — строковая ветка rows в _clean_cblock_data)."""
    return "\n".join(f"{r.get('value', '')} | {r.get('label', '')}" for r in rows or [])


# Поля контент-секций (CTA/FAQ/Testimonials/Process/Team/Trust), общие для формы
# «Site» и конструктора главной (M20d). Имена полей едины во всех формах.
# FB-33 стопка 15 M5e-1a (A14): источник имён — `home_texts.FIELDS`, здесь — производный
# кортеж плюс поля, которые пишет не `home_texts` (FAQ — `faq_content`).
CONTENT_FIELDS = tuple(
    name for key in home_texts.CONTENT_KEYS for name in home_texts.names(key)
) + (
    "faq_text",
    "faq_present",  # LAY-1b: сентинел пар полей FAQ (см. _faq_from_form)
)


def _faq_from_form(get) -> list[dict]:
    """LAY-1b: FAQ приходит парами полей `faq_q_<i>` / `faq_a_<i>`.

    Владелец просил «заголовок и описание отдельными полями и кнопочку добавить»
    вместо одной простыни «Вопрос | Ответ» — слоты нумерованные, пустые строки
    отбрасываются (как и раньше), кап `_MAX_ITEMS` держит анти-флуд.

    Обратная совместимость обязательна: `faq_text` шлют старые формы, демо-киты и
    прежний живой черновик. Сентинел `faq_present` рисует новая форма — по нему и
    различаем, иначе POST без FAQ-полей стёр бы список.
    """
    if not _s(get("faq_present", "")):
        return text_to_pairs(get("faq_text", "") or "", "q", "a")
    pairs = []
    for i in range(_MAX_ITEMS):
        q = _s(get(f"faq_q_{i}", ""))
        if not q:
            continue
        pairs.append({"q": q, "a": _s(get(f"faq_a_{i}", ""))})
    return pairs


def parse_content_section(key: str, get):
    """FB-33 стопка 15 M5e-1a: одна контент-секция из формы — единственный разбор (его зовут
    `parse_content_sections` и писатель `home_texts.put`). `get(name, default="")`."""

    def g(name):
        return get(name, "") or ""

    if key == "cta":
        return {
            "title": g("cta_title"),
            "text": g("cta_text"),
            "button_label": g("cta_button_label"),
            "button_url": g("cta_button_url"),
        }
    if key == "testimonials":
        return text_to_testimonials(g("testimonials_text"))  # GK-6: 4-part
    if key == "process":
        return text_to_pairs(g("process_text"), "title", "text")
    if key == "team":
        return [
            {"name": p["name"], "role": p["text"], "photo": ""}
            for p in text_to_pairs(g("team_text"), "name", "text")
        ]
    if key == "trust":
        return {
            "since": g("trust_since").strip(),
            "marks": [m.strip() for m in g("trust_marks").splitlines() if m.strip()],
        }
    raise KeyError(key)


def parse_content_sections(get) -> dict:
    """M20d: разобрать контент-секции из формы в фрагмент site_config.

    `get(name, default="")` — request.POST.get / data.get. Возвращает {cta, faq, testimonials,
    process, team, trust}. Секции главной пишет `home_texts.put` (FB-33 стопка 15
    M5e-1a) тем же разбором `parse_content_section`; здесь — сборка из него. Пункты полосы
    доверия (`usp_bar`) форма Студии не пишет — их правит «Seitenaufbau» (M7d)."""
    out = {key: parse_content_section(key, get) for key in home_texts.CONTENT_KEYS}
    out["faq"] = _faq_from_form(get)
    return out


def default_nav() -> dict:
    return {
        "style": "classic",
        "sticky": True,
        "items": [{"key": key, "enabled": True} for key, _l, _u, _m in NAV_ITEMS],
    }


def default_sections() -> list[dict]:
    return [{"key": key, "enabled": enabled} for key, _label, enabled in SECTIONS]


# --- i18n (мультиязычная витрина): платформенный механизм, переводы — у тенанта -
# Базовая локаль site_config — `LANGUAGE_CODE` (немецкий): значения-строки, как
# раньше. Переводы других локалей живут оверлеем config["i18n"][locale] =
# {<зеркало текстовых полей>} и накладываются `localize()` перед рендером. Механизм
# есть у каждого тенанта. Базовый рендер (DE) не меняется — нулевой риск регрессий.
#
# L1 (Волна L): множество оверлей-локалей — ГЕНЕРИК по реестру `settings.LANGUAGES`
# (все языки платформы, кроме базовой), а НЕ захардкоженный ("en",). Добавить язык
# в систему = добавить локаль в `settings.LANGUAGES` (+ `.po/.mo`), без правки этого
# кода. `normalize()` — tenant-free (десятки вызовов), поэтому фильтруем по реестру;
# per-tenant «какие из них показывать» решает `Tenant.active_locales` (переключатель/
# set_language). Данные оверлея переживают выключение локали у тенанта.
def overlay_locales() -> set[str]:
    """Локали-оверлеи = все языки реестра, кроме базовой (`LANGUAGE_CODE` хранится
    как базовые строки site_config, оверлеить её незачем)."""
    from django.conf import settings

    return {code for code, _label in settings.LANGUAGES} - {settings.LANGUAGE_CODE}


def _clean_i18n(raw) -> dict:
    """Оставить только оверлеи поддерживаемых (реестром) локалей (dict→dict).
    Структуру оверлея не валидируем строго — `localize` накладывает лишь совпадающие
    по форме поля (см. `_deep_overlay`)."""
    if not isinstance(raw, dict):
        return {}
    allowed = overlay_locales()
    return {loc: ov for loc, ov in raw.items() if loc in allowed and isinstance(ov, dict)}


def _deep_overlay(base: dict, ov: dict) -> None:
    """Наложить оверлей `ov` на `base` на месте: dict∘dict — рекурсивно, list∘list —
    позиционно (i-й перевод поверх i-го базового dict; лишние элементы оверлея
    игнорируем — перевод не плодит секций), иначе значение оверлея замещает."""
    for key, val in ov.items():
        cur = base.get(key)
        if isinstance(val, dict) and isinstance(cur, dict):
            _deep_overlay(cur, val)
        elif isinstance(val, list) and isinstance(cur, list):
            for i, item in enumerate(val):
                if i >= len(cur):
                    break
                if isinstance(item, dict) and isinstance(cur[i], dict):
                    _deep_overlay(cur[i], item)
                else:
                    cur[i] = item
        else:
            base[key] = val


def _put(node, key, value):
    """Записать `value` в `node[key]`, где узел — dict или список (числовой ключ)."""
    if isinstance(key, int):
        while len(node) <= key:
            node.append({})
        node[key] = value
    else:
        node[key] = value


def _child(node, key, next_key):
    """Достать (или создать) контейнер под `key`, зная форму следующего сегмента."""
    empty_type = list if isinstance(next_key, int) else dict
    if isinstance(key, int):
        while len(node) <= key:
            node.append(empty_type())
        if not isinstance(node[key], empty_type):
            node[key] = empty_type()
        return node[key]
    cur = node.get(key)
    if not isinstance(cur, empty_type):
        cur = empty_type()
        node[key] = cur
    return cur


def set_value(config: dict, path, value) -> None:
    """Записать значение в БАЗУ конфига по пути ("faq", 0, "q").

    Числовой сегмент означает список. Промежуточные узлы создаются по форме
    СЛЕДУЮЩЕГО сегмента, поэтому путь не может «сломать» структуру.
    """
    node = config
    for i, key in enumerate(path[:-1]):
        node = _child(node, key, path[i + 1])
    _put(node, path[-1], value)


def set_overlay_value(config: dict, locale: str, path, value) -> None:
    """LAY-6c: записать ПЕРЕВОД (`config["i18n"][locale]`) по тому же пути.

    Оверлей — зеркало формы базы (см. контракт выше), поэтому путь один и тот же;
    отличается только корень. Недостающие элементы списка добиваются пустыми:
    `_deep_overlay` мёржит списки позиционно, и «дыра» в оверлее означает
    «перевода нет», то есть показывается база.
    """
    root = config.get("i18n")
    if not isinstance(root, dict):
        root = {}
        config["i18n"] = root
    node = root.get(locale)
    if not isinstance(node, dict):
        node = {}
        root[locale] = node
    set_value(node, path, value)


# LAY-6d: списки контента (`faq`, `testimonials`, `process`, `team`) оверлеятся
# ПОЗИЦИОННО. Пока владелец добавляет в конец, это работает; удалит второй вопрос
# или поменяет порядок — переводы садятся на чужие элементы (русский ответ под
# немецким вопросом, к которому не относится). Ключ, по которому узнаём «тот же
# элемент», — главное текстовое поле записи. FB-33 стопка 16 D9: у пункта полосы доверия
# это `label` (поля `title` у него нет), у кейса «Vorher / Nachher» — фото `before`; без
# записи здесь `split_translation` не узнавал пункт, и Save Студии на языке перевода
# уносил переведённый текст в немецкую базу.
LIST_OVERLAY_KEYS = {
    "faq": "q",
    "testimonials": "name",
    "process": "title",
    "team": "name",
    "usp_bar": "label",
    "before_after": "before",
}


# LAY-6b: ключи site_config, которые несут ПЕРЕВОДИМЫЙ контент. Реестр появился в
# обходе демо-переводов (`demo_i18n`) — по правилу волны (LAY-2, «один реестр»)
# владелец списка теперь один, а demo_i18n его потребитель.
TRANSLATABLE_KEYS = (
    "hero_title",
    "hero_text",
    "about_title",
    "about_text",
    "section_titles",
    "section_intros",
    "cta",
    "faq",
    "testimonials",
    "process",
    "heroes",
    "trust",
    "archetypes",
    "usp_bar",
    "team",
    # FB-33 M2i-5b: `anfrage` (варианты формы заявки) — не оверлей: значения на основном
    # языке, их перевод — `form_fields.anfrage.event_types_i18n` по тексту (`form_spec`)
    "before_after",
    "page_titles",  # FB-33 M2d
    "confirmation_next",  # FB-33 M2h
    # FB-33 ст.23 23k: тексты итога корзины — перевод в окне строки «Zusammenfassung»
    "cart_summary_title",
    "cart_summary_note",
    # FB-33 стопка 15 M5e-2b (A4): шапка каталога — перевод в окне ★-строки, как у блоков
    "catalog_title",
    "catalog_intro",
)

# Строковые поля, которые переводу НЕ подлежат: адреса, файлы, служебные коды и
# токены оформления. Без этого списка правка ссылки кнопки, сделанная на русском,
# уехала бы в перевод — на немецкой витрине ссылка осталась бы прежней. Список
# чёрный, а не белый, осознанно: новое ТЕКСТОВОЕ поле должно переводиться само,
# а имена нетекстовых стабильны (замок «URL и фото не уезжают в перевод»).
NON_TRANSLATABLE_FIELDS = frozenset(
    {
        "id",
        "key",
        "type",
        "slug",
        "url",
        "href",
        "link",
        "target",
        "image",
        "photo",
        "icon",
        "video",
        "style",
        "preset",
        "variant",
        "color",
        "align",
        "size",
        "width",
        "cols",
        "layout",
        "date",
        "enabled",
        "visible",
        "hidden",  # FB-33 M3-5b: скрытые плашки Schnellzugriff — ключи, не текст
        # LB-1: кодовые поля блока «Liste» — смена источника/фильтра/вида в
        # редакторе на ru иначе уехала бы в русский оверлей, а немецкая витрина
        # продолжила бы показывать прежнюю выборку.
        "source",
        "endet",
        "phase",
        "daily",  # FB-34.13: выбор «и то, что каждый день», не текст
        "category",
        "only",
        "sort",
        "out",
        "card",
        # LB-3d: фильтры новых источников — тоже коды (слаг подборки, тема события,
        # страна тура — базовое значение, по которому /touren/ строит группы)
        "collection",
        "event_category",
        "country",
        # LB-3d-3: вид отзываемой сущности и порог звёзд — коды выборки
        "entity",
        "stars",
        # FB-27 R6: ключ страницы и режим блока «Textseite» — коды, не текст
        "page",
        "mode",
        # FB-33 M3-3d (ревью): сторона и скругление фото блока — коды оформления
        "side",
        "rounded",
        # FB-33 стопка 16 D9: фото кейса «Vorher / Nachher» — адреса, не текст (узнанный по
        # месту кейс с новым фото иначе увёз бы фото в перевод, немецкая база — старое)
        "before",
        "after",
    }
)


def _is_translatable_field(name) -> bool:
    """Поле переводимо, если это не служебное имя и не «…_url/_image/_at»."""
    if not isinstance(name, str):
        return False
    if name in NON_TRANSLATABLE_FIELDS:
        return False
    return not name.endswith(("_url", "_image", "_at", "_id", "_key", "_color", "_style"))


def _item_identity(item, field: str) -> str:
    """Ключ сопоставления элемента списка: свой id/key, иначе главное текстовое поле.
    Элемент-строка (метки `trust.marks`) — сам свой ключ (D9: иначе переведённая метка
    не узнавалась и уходила в базу)."""
    if isinstance(item, str):
        return "s:" + item if item else ""
    if not isinstance(item, dict):
        return ""
    for k in ("id", "key"):
        if item.get(k):
            return f"{k}:{item[k]}"
    return "t:" + str(item.get(field, ""))


def _match_items(new_idents, old_idents, by_place: bool = False, leftover: bool = False) -> list:
    """Индекс старого элемента для каждого нового (`None` — новый элемент).

    `old_idents[i]` — личности i-го старого элемента (`_item_identity`). Одинаковые личности
    (два кейса с одним фото, пустой ключ `t:`) сопоставляются по порядку вхождения: k-й
    дубль ↔ k-й дубль; старый элемент достаётся не больше чем одному новому.
    `by_place` (решение владельца 2026-11-26, D9): не узнанный по ключу элемент — тот, что
    стоял на этом месте, если длина списка не изменилась (переименовали сам ключ: метку,
    вопрос, заголовок шага); добавление и удаление элементов — только по ключу.
    `leftover` (стопка 16 T6, ревью D2 — одно правило окна и Студии): при той же длине и
    остаток — не узнанные новые ↔ свободные старые — по порядку (переставили и переименовали:
    место переименованного уже занято).
    """
    slots: dict = {}
    for i, idents in enumerate(old_idents):
        for ident in dict.fromkeys(idents):
            slots.setdefault(ident, []).append(i)
    used, out = set(), []
    for ident in new_idents:
        idx = next((i for i in slots.get(ident, ()) if i not in used), None) if ident else None
        if idx is not None:
            used.add(idx)
        out.append(idx)
    if by_place and len(new_idents) == len(old_idents):
        for j, idx in enumerate(out):
            if idx is None and j not in used:
                out[j] = j
                used.add(j)
        if leftover:
            free = iter(i for i in range(len(old_idents)) if i not in used)
            out = [idx if idx is not None else next(free, None) for idx in out]
    return out


def _split_node(new, old, field: str, old_overlay=None):
    """Разложить значение на (база, перевод). Перевод — только там, где ТЕКСТ
    отличается от базового; структура (числа, флаги, коды, адреса) остаётся из
    `new`. `None` во второй позиции = переводить нечего.

    Списки сопоставляются по «личности» элемента (id/key, иначе главное текстовое
    поле — в языке перевода тоже, поэтому передаётся старый оверлей): при
    перестановке и удалении перевод едет за своим элементом, а не за позицией.
    """
    if isinstance(new, str):
        if isinstance(old, str) and old and new != old:
            return old, new
        return new, None
    if isinstance(new, dict):
        base, ov = {}, {}
        old = old if isinstance(old, dict) else {}
        old_overlay = old_overlay if isinstance(old_overlay, dict) else {}
        for key, val in new.items():
            if not _is_translatable_field(key):
                base[key] = val
                continue
            b, o = _split_node(val, old.get(key), field, old_overlay.get(key))
            base[key] = b
            if o is not None:
                ov[key] = o
        return base, (ov or None)
    if isinstance(new, list):
        old = old if isinstance(old, list) else []
        old_overlay = old_overlay if isinstance(old_overlay, list) else []
        # личность старого элемента: сперва по переводу (владелец правит переведённый
        # текст), затем по базе — иначе элемент «не узнаётся» и терял бы перевод.
        old_idents = []
        for i, item in enumerate(old):
            tr = old_overlay[i] if i < len(old_overlay) else None
            shown = _item_identity(tr, field)
            shown = "" if shown == "t:" else shown  # ключа в переводе нет — показан базой
            own = _item_identity(item, field)
            old_idents.append([x for x in (shown, own) if x and not (shown and x == "t:")])
        matched = _match_items(
            [_item_identity(item, field) for item in new], old_idents, by_place=True, leftover=True
        )
        base, ov, any_tr = [], [], False
        for item, idx in zip(new, matched, strict=True):
            if idx is None:
                base.append(item)  # новый элемент: базы у него нет (§12.4)
                ov.append({} if isinstance(item, dict) else item)
                continue
            b, o = _split_node(
                item, old[idx], field, old_overlay[idx] if idx < len(old_overlay) else None
            )
            base.append(b)
            ov.append(o if o is not None else ({} if isinstance(item, dict) else item))
            any_tr = any_tr or o is not None
        return base, (ov if any_tr else None)
    return new, None


def split_translation(payload: dict, base: dict, locale: str) -> dict:
    """LAY-6b: разложить сохраняемый конфиг на базу и ПЕРЕВОД локали.

    Редактор работает в ОДНОМ языке (§12): панель показывает тексты выбранной
    локали, поэтому Save приносит их в базовых полях. Здесь текст, отличающийся от
    базового, уезжает в `payload["i18n"][locale]`, а базовая строка возвращается на
    место. Структура (порядок, видимость, раскладки, стили, адреса, фото) — общая
    для всех языков и остаётся из формы.

    `payload` мутируется и возвращается.
    """
    if not isinstance(payload, dict) or not isinstance(base, dict) or not locale:
        return payload
    i18n = payload.get("i18n")
    i18n = dict(i18n) if isinstance(i18n, dict) else {}
    node = dict(i18n.get(locale) or {})
    for key in TRANSLATABLE_KEYS:
        if key not in payload:
            continue
        field = LIST_OVERLAY_KEYS.get(key, "title")
        new_base, ov = _split_node(payload[key], base.get(key), field, node.get(key))
        payload[key] = new_base
        if ov is not None:
            node[key] = ov
        else:
            node.pop(key, None)
    # C-блоки: переводим только ДАННЫЕ блока (ключ, тип и оформление — структура).
    for key in ("sections", "page_blocks"):
        if key not in payload:
            continue
        new_base, ov = _split_blocks(payload[key], base.get(key), node.get(key))
        payload[key] = new_base
        if ov is not None:
            node[key] = ov
        else:
            node.pop(key, None)
    if node:
        i18n[locale] = node
    else:
        i18n.pop(locale, None)
    if i18n:
        payload["i18n"] = i18n
    else:
        payload.pop("i18n", None)
    return payload


def _split_blocks(new, old, old_overlay):
    """Блоки страницы/секции: список блоков или {хост: [блок…]}. Переводится `data`."""
    if isinstance(new, dict):
        base, ov = {}, {}
        old = old if isinstance(old, dict) else {}
        old_overlay = old_overlay if isinstance(old_overlay, dict) else {}
        for host, rows in new.items():
            b, o = _split_blocks(rows, old.get(host), old_overlay.get(host))
            base[host] = b
            if o is not None:
                ov[host] = o
        return base, (ov or None)
    if not isinstance(new, list):
        return new, None
    old = old if isinstance(old, list) else []
    old_overlay = old_overlay if isinstance(old_overlay, list) else []
    # блоки без id/key (`t:`) и с одинаковым key — по порядку вхождения, а не все на первый
    matched = _match_items(
        [_item_identity(item, "title") for item in new],
        [[_item_identity(item, "title")] for item in old],
    )
    base, ov, any_tr = [], [], False
    for item, idx in zip(new, matched, strict=True):
        if idx is None or not isinstance(item, dict):
            base.append(item)
            ov.append({})
            continue
        old_item = old[idx] if isinstance(old[idx], dict) else {}
        old_ov = old_overlay[idx] if idx < len(old_overlay) else None
        old_ov = old_ov.get("data") if isinstance(old_ov, dict) else None
        b, o = _split_node(item.get("data"), old_item.get("data"), "title", old_ov)
        entry = dict(item)
        if "data" in item:
            entry["data"] = b
        base.append(entry)
        ov.append({"data": o} if o is not None else {})
        any_tr = any_tr or o is not None
    return base, (ov if any_tr else None)


def content_locale(request, tenant) -> str:
    """Язык КОНТЕНТА редактора = язык, на котором рендерится канва.

    Источник один — cookie витрины (`django_language`), склампленная к
    `active_locales` тем же правилом, что `StorefrontLocaleClampMiddleware`. Язык
    кабинета живёт отдельно (сессия `cabinet_lang`), поэтому кука свободна и
    гарантирует совпадение панели с кадром.
    """
    from django.conf import settings as _s

    allowed = list(getattr(tenant, "active_locales", None) or []) or [_s.LANGUAGE_CODE]
    loc = (request.COOKIES.get(_s.LANGUAGE_COOKIE_NAME) or "").strip()
    if loc in allowed:
        return loc
    default = getattr(tenant, "default_locale", "") or ""
    if default in allowed:
        return default
    return _s.LANGUAGE_CODE if _s.LANGUAGE_CODE in allowed else allowed[0]


def is_translation_locale(tenant, locale: str) -> bool:
    """Локаль — это ПЕРЕВОД (а не базовый слот плоских строк)?

    База — `settings.LANGUAGE_CODE` (см. `overlay_locales`), а НЕ `default_locale`
    тенанта: у тенанта с русским дефолтом оверлей `ru` существует (демо-киты его
    сеют) и замещает базу — правка, ушедшая в базу, была бы не видна вовсе.
    """
    return bool(
        locale
        and locale in (getattr(tenant, "active_locales", None) or [])
        and locale in overlay_locales()
    )


def _list_item_ident(item, field: str):
    """Личность элемента списка для `realign_list_overlays` — значение ключевого поля
    (пустое значение тоже ключ); не словарь — без личности (`None`)."""
    return "v:" + str(item.get(field, "")) if isinstance(item, dict) else None


def list_matches(old_items, new_items, field: str) -> list:
    """Индекс старого пункта списка для каждого нового (`None` — новый) по значению ключевого
    поля; одинаковые значения — k-й дубль ↔ k-й дубль (`_match_items`). Одно правило для
    `realign_list_overlays` и сверки «изменено» `home_texts.drop_changed` (ревью S2)."""
    old_items = old_items if isinstance(old_items, list) else []
    return _match_items(
        [_list_item_ident(it, field) for it in new_items or ()],
        [[_list_item_ident(it, field)] if isinstance(it, dict) else [] for it in old_items],
    )


def realign_list_overlays(config: dict, new_lists: dict, key_fields: dict | None = None) -> dict:
    """Переставить переводы списков вслед за изменившейся базой.

    `config` — конфиг СО СТАРОЙ базой и оверлеями; `new_lists` — новые значения
    списков (то, что владелец только что сохранил). Возвращает config с оверлеями,
    выровненными по новой базе: перевод едет за своим элементом, удалённый элемент
    забирает перевод с собой, у нового элемента перевода нет (пустая «дыра» в
    оверлее = показывать базу).

    Приём тот же, что у моделей (`core.i18n_seq.apply_seq_overlay`, волна I18N-12),
    но ключ здесь — содержимое базового элемента, а не позиция: только так
    перестановка не путает переводы.
    """
    overlay = config.get("i18n")
    if not isinstance(overlay, dict) or not overlay:
        return config
    keys = key_fields or LIST_OVERLAY_KEYS
    for list_key, new_items in (new_lists or {}).items():
        field = keys.get(list_key)
        if not field or not isinstance(new_items, list):
            continue
        old_items = config.get(list_key)
        if not isinstance(old_items, list):
            continue
        # индекс старого элемента для каждого нового по значению ключа; одинаковые
        # значения — k-й дубль ↔ k-й дубль (FB-33 S2, S16-realign-dup: раньше `setdefault`
        # сводил все дубли на первое вхождение и перевод второго терялся)
        found = list_matches(old_items, new_items, field)
        for node in overlay.values():
            if not isinstance(node, dict) or not isinstance(node.get(list_key), list):
                continue
            old_tr = node[list_key]
            node[list_key] = [old_tr[i] if i is not None and i < len(old_tr) else {} for i in found]
    return config


def realign_block_overlays(
    config: dict, new_sections=None, new_page_blocks=None, skip_locale=None
) -> None:
    """LB-2 §11.7: переводы C-блоков едут за своим БЛОКОМ, а не за позицией.

    Оверлей `i18n[<локаль>]["sections"]` / `[…]["page_blocks"][<хост>]` мёржится
    позиционно (`_deep_overlay`), поэтому перестановка, удаление или вставка блока в
    середину сдвигали переводы на чужие блоки. Зовётся ДО замены списков: `config`
    ещё со СТАРЫМИ (нормализованными) списками, `new_*` — новые в сыром виде; их
    нормализуем здесь же, чтобы позиции совпали с тем, что сохранится. Сопоставление —
    по личности элемента (`_item_identity`: id C-блока, key фикс-секции и маркера
    основного списка). `skip_locale` — язык, который выравнивает `split_translation`
    (Save в языке перевода); его не трогаем. Мутирует `config["i18n"]` на месте.
    """
    overlay = config.get("i18n") if isinstance(config, dict) else None
    if not isinstance(overlay, dict) or not overlay:
        return

    def remap(old_items, new_items, old_tr):
        # одинаковые личности (два блока с одним id) — k-й ↔ k-й (FB-33 S2, S16-realign-dup)
        found = _match_items(
            [_item_identity(item, "title") for item in new_items],
            [
                [_item_identity(item, "title")]
                for item in (old_items if isinstance(old_items, list) else [])
            ],
        )
        moved = [old_tr[idx] if idx is not None and idx < len(old_tr) else {} for idx in found]
        while moved and not moved[-1]:
            moved.pop()  # хвост без переводов не храним — как и раньше
        return moved

    sections = normalize_sections(new_sections) if new_sections is not None else None
    pages = normalize_page_blocks(new_page_blocks) if new_page_blocks is not None else None
    old_pages = config.get("page_blocks") if isinstance(config.get("page_blocks"), dict) else {}
    for loc, node in overlay.items():
        if loc == skip_locale or not isinstance(node, dict):
            continue
        if sections is not None and isinstance(node.get("sections"), list):
            node["sections"] = remap(config.get("sections"), sections, node["sections"])
            if not node["sections"]:
                node.pop("sections")
        if pages is not None and isinstance(node.get("page_blocks"), dict):
            kept = {}
            for host, rows in node["page_blocks"].items():
                if isinstance(rows, list):
                    rows = remap(old_pages.get(host), pages.get(host) or [], rows)
                if rows:
                    kept[host] = rows
            if kept:
                node["page_blocks"] = kept
            else:
                node.pop("page_blocks")


# ключи `i18n.<язык>`, которые `localize` не накладывает (их перевод читает свой модуль)
_NOT_SHOWN_OVERLAY = frozenset({"anfrage", "seo"})


def localize(config: dict, locale: str | None) -> dict:
    """Свернуть нормализованный site_config к строкам текущей локали.

    Накладывает оверлей `config["i18n"][locale]` поверх базовых (DE) значений и
    убирает служебный ключ `i18n` (шаблоны получают обычные строки). locale пустой
    или базовый (нет оверлея) → базовые значения. Чистая копия — вход не мутируется.
    """
    import copy

    base = copy.deepcopy(config if isinstance(config, dict) else {})
    overlay = base.pop("i18n", None) or {}
    ov = overlay.get(locale) if locale else None
    if isinstance(ov, dict):
        # FB-33 M2i-5b: варианты формы заявки (`anfrage`) — значения, которые проверяет
        # `/anfrage/` и хранит заявка: всегда на основном языке. Их перевод показа —
        # `form_spec.event_type_choices` (ключом по тексту; старый позиционный оверлей
        # `i18n.<язык>.anfrage` читается только там, до переноса `form_i18n_realign`)
        # FB-33 стопка 16 D9: `seo` — тоже не оверлей показа: ключ `seo` хранит переводы
        # T1b, показ — через писателя T1b; наложенный здесь он ушёл бы Save Студии на языке
        # перевода в немецкую базу (`split_translation` его не разбирает)
        _deep_overlay(base, {k: v for k, v in ov.items() if k not in _NOT_SHOWN_OVERLAY})
    return base


# UC6-6d: варианты отображения фикс-секций («FAQ — 5 примеров» — фидбэк
# владельца). "" (без ключа) = стандартный вид — старые конфиги байт-в-байт.
# Расширяемый реестр: новые секции со стилями добавлять сюда + ветвление в
# шаблоне секции по section_row.style.
SECTION_STYLES = {
    # "" = аккордеон (текущий); FB-33 M2b-2a: один список видов FAQ — `apps/core/faq_views.py`
    "faq": faq_views.STYLE_KEYS,
    # UC6-6d2: «подобные FAQ» — отзывы и шаги (по 5 видов с дефолтом).
    "testimonials": ("quotes", "list", "accent", "single"),  # "" = карточки-сетка
    "process": ("timeline", "row", "minimal", "twocol"),  # "" = карточки с кружками
    # UC6-6f: остальные секции по фидбэку владельца.
    # FB-33 стопка 21 (M0-9, ответ 11): + «Mosaik» (Galerie) и «Karussell» (Team); пустой ключ
    # галереи остаётся сеткой с переключателем посетителя (Л24). Второй список тех же видов —
    # `apps/core/listing_parts.py::TEAM, GALLERY` (замок синхронности, Л22).
    "gallery": ("strip", "large", "polaroid", "soft", "mosaik"),  # "" = квадратная сетка
    # UC6-8: team/trust дотянуты до 5 видов (Standard + 4) — как faq/подобные.
    "team": ("circles", "list", "compact", "duo", "karussell"),  # "" = карточки-сетка
    "trust": ("left", "badges", "plain", "cards", "compact"),  # "" = карточка по центру;
    # DS-3b compact: рейтинг + 2 цитаты + marks одной полосой (вместо 4 секций)
    # ST-2: контакт-секция — 4 вида ("" = карточка 2 колонки + карта снизу).
    "contact": CONTACT_STYLES,  # FB-33 M2a: один кортеж с карточкой контактов (C-блок)
    # ST-7b: стили простых секций — ключи-лейблы реюзятся из реестра выше.
    "cta": ("cards", "minimal", "left"),  # "" = акцент-band по центру
    "about": ("plain", "accent", "single"),  # "" = белая карточка
    "usp_bar": ("plain", "cards", "compact", "pillars", "kacheln"),  # "" = карточка-полоса; GK-5
    "reviews": ("quotes", "list", "single"),  # "" = сетка карточек
    # Фидбэк 2026-08-07 («категории картинками + размер из Studio»): форма плитки
    # категории. Ширину даёт раскладка секции (колонки), высоту — этот стиль.
    # "" = 4:3, как рисовала секция главной до правки.
    # FB-32 S5b: + виды каталога «Regale», «Index», «Wegweiser» (один построитель
    # `apps/catalog/category_views.py`; «Reiter»/«Seitenspalte» — только в каталоге)
    "categories": ("square", "tall", "wide", "schild", "compact", "regale", "index", "wegweiser"),
    # DS-3a (Fokus): вид вывода товаров — «прайс-лист» (группы по категориям,
    # строка с отточием и ценой; "" = сетка карточек, как было). DS-4b: у
    # категорий compact = строка-плитка «фото 46px + имя + ab-цена + стрелка».
    # DS-5b/5c (фидбэк 2026-08-12): семейство прайс-видов — с фото 40px, компакт
    # (без описаний, плотные строки), двухколоночный (колонки md+, группы целые),
    # «классическая карта» (центр-заголовки групп, описание курсивом под блюдом —
    # как печатные меню кафе/ресторанов).
    "products": (
        "preisliste",
        "preisliste_foto",
        "preisliste_kompakt",
        "preisliste_2sp",
        "preisliste_foto_2sp",  # MEN-14: строки с фото в 2 колонки
        "preisliste_foto_3sp",  # MEN-14: то же в 3 колонки (широкий экран)
        "preisliste_karte",
        "preisliste_buch",  # MEN-16: разворот книги с перелистыванием
    ),
    # DS-4b (Fokus): форма заявки на главной — «band» (акцент-полоса со слим-
    # полями в строку, как в концепт-макете); "" = обычная карточка-форма AF-2.
    "anfrage": ("band",),
    # DL-3 (акционные сборки): spotlight — первая акция крупно + чипы «Endet
    # bald» над гридом; rows — компактные строки «процент-первым» (Marktplatz).
    # "" = прежний грид байт-в-байт.
    "promotions": ("spotlight", "rows", "banner"),  # DL-7d: + широкий баннер-дил
}
# LB-4c (план docs/lb4-home-lists-archetypes-plan-2026-10-04.md §6): виды блока
# «Liste» — ТЕ ЖЕ, что у секции главной его источника (один реестр видов на сайт,
# а не второй набор): прайс-листы товаров, spotlight/banner/rows акций, формы плиток
# категорий. У остальных источников видов-композиций нет — у них есть форма карточки.
LIST_STYLES = {
    "products": SECTION_STYLES["products"],
    "promotions": SECTION_STYLES["promotions"],
    # FB-32: блок «Liste» — те же виды, что у секции (и виды каталога — один построитель)
    "categories": SECTION_STYLES["categories"],
}


def list_styles(source: str) -> tuple:
    """Виды-композиции блока «Liste» источника `source` (пусто — видов нет)."""
    return LIST_STYLES.get(source, ())


#: Класс аспекта плитки категории по стилю секции (см. _category_tile.html).
CATEGORY_TILE_ASPECTS = {
    "": "aspect-[4/3]",
    "square": "aspect-square",
    "tall": "aspect-[3/4]",
    "wide": "aspect-video",
    "schild": "aspect-[6/7]",
}
# Лейблы вариантов для селекта билдера (DE — как прочий канва-контент).
SECTION_STYLE_LABELS = {
    "list": _("Offene Liste"),
    "twocol": _("Zwei Spalten"),
    "cards": _("Karten"),
    "numbered": _("Nummeriert"),
    "quotes": _("Große Zitate"),
    "accent": _("Akzent-Rand"),
    "single": _("Einzeln zentriert"),
    "timeline": _("Zeitstrahl"),
    "row": _("In einer Reihe"),
    "minimal": _("Minimal"),
    "strip": _("Filmstreifen"),
    "large": _("Große Kacheln"),
    "polaroid": _("Polaroid"),
    "soft": _("Stark gerundet"),
    "circles": _("Runde Fotos"),
    "compact": _("Kompakt"),
    "left": _("Linksbündig"),
    "badges": _("Abzeichen"),
    "plain": _("Ohne Karte"),
    "duo": _("Foto seitlich"),  # UC6-8: team — широкие карточки
    "split": _("Karte seitlich"),  # ST-2: contact
    "map_first": _("Karte zuerst"),
    # Формы плитки категории (2026-08-07).
    "pillars": _("Säulen"),  # GK-5: usp_bar — икона+заголовок+абзац
    "kacheln": _("Symbol links"),  # FB-34 D3: usp_bar — плитка со значком слева
    "schild": _("Schild auf Foto"),  # FB-34 D3: рубрика — белая подпись на фото
    "square": _("Quadratisch"),
    "tall": _("Hochformat"),
    "wide": _("Breitbild"),
    # FB-32 S5b: виды каталога у секции «Kategorien» главной
    "regale": _("Regale"),
    "index": _("Index"),
    "wegweiser": _("Wegweiser"),
    "preisliste": _("Preisliste"),  # DS-3a: товары строками с ценой
    "preisliste_foto": _("Preisliste mit Fotos"),  # DS-5b: + мини-фото 40px
    "preisliste_kompakt": _("Preisliste kompakt"),  # DS-5c: без описаний, плотно
    "preisliste_2sp": _("Preisliste zweispaltig"),  # DS-5c: колонки md+
    "preisliste_foto_2sp": _("Fotoliste zweispaltig"),  # MEN-14
    "preisliste_foto_3sp": _("Fotoliste dreispaltig"),  # MEN-14
    "preisliste_karte": _("Speisekarte klassisch"),  # DS-5c: печатная карта
    "preisliste_buch": _("Speisekarte zum Blättern"),  # MEN-16: книга-разворот
    "band": _("Farbband"),  # DS-4b: anfrage — слим-форма на акцент-полосе
    "spotlight": _("Deal der Woche groß"),  # DL-3: акция-фичер + Endet-bald-чипы
    "rows": _("Rabatt-Zeilen"),  # DL-3: строки «процент-первым»; 21g — подпись (ключ rows прежний)
    "banner": _("Breites Banner"),  # DL-7d: первая акция широкой картой
    # FB-33 стопка 21 (M0-9): свои подписи новых видов (Л23 — не общий словарь чужих ключей)
    "karussell": _("Karussell"),  # Team: карточки лентой, стрелки и свайп
    "mosaik": _("Mosaik"),  # Galerie: фото разной высоты
}

# UC6-6f: подсказка стиля скидки у промо-БЛОКА (фидбэк владельца «пресеты промо-
# блока из 7 стилей»). Источник стиля един — Promotion.discount_style (решение
# UE2-2); hint блока применяется ТОЛЬКО когда у акции стиль не задан ("").
# Ключи = Promotion.DISCOUNT_STYLES (дублируем константой: siteconfig не
# импортирует модели приложений).
PROMO_STYLE_HINTS = (
    "percent",
    "badge",
    "strikethrough",
    "festpreis",
    "ab",
    "countdown",
    "surprise",
    "mystery",
)


def _section_entry(key, enabled, raw_item):
    """Нормализовать одну фикс-секцию (порядок/видимость/layout/visual/hidden_on)."""
    # M20R-1: секции-сетки несут layout (пресет+override); прочие — нет.
    raw_item = raw_item if isinstance(raw_item, dict) else {}
    entry = {"key": key, "enabled": enabled}
    if key in GRID_SECTION_DEFAULTS:
        entry["layout"] = normalize_layout(raw_item.get("layout"), GRID_SECTION_DEFAULTS[key])
    # M20U-7: секции-превью несут настраиваемый лимит элементов.
    if key in GRID_SECTION_LIMITS:
        entry["limit"] = _clamp(
            raw_item.get("limit"), 1, _SECTION_LIMIT_MAX, GRID_SECTION_LIMITS[key]
        )
    # M20U-7: источник товаров секции products (избранные/новые/избр.-первыми).
    if key == "products":
        src = raw_item.get("source")
        entry["source"] = src if src in PRODUCT_SOURCES else PRODUCT_SOURCE_DEFAULT
        # MEN-24c: кап СТРОК на группу прайс-вида («Zeilen je Kategorie») —
        # presence-minimal (ключ только при заданном значении, golden целы);
        # limit не переиспользуем: он про число КАРТОЧЕК сеточной ветки.
        rows = _clamp(raw_item.get("rows"), 1, 20, 0)
        if rows:
            entry["rows"] = rows
    # M20U-7: видимость ссылки «View all» (по умолчанию показана).
    if key in SECTION_VIEWALL_KEYS:
        entry["show_all"] = bool(raw_item.get("show_all", True))
    # DS-5: плитка категорий — высота фото (px; отсутствие = аспект по стилю) и
    # состав инфо-строки (ab-цена / счётчик товаров). Presence-minimal.
    if key == "categories":
        img_h = _clamp(raw_item.get("img_h"), 80, 480, 0)
        if img_h:
            entry["img_h"] = img_h
        ti = raw_item.get("tile_info")
        if isinstance(ti, list):
            ti = [t for t in ("price", "count") if t in ti]
            if ti:
                entry["tile_info"] = ti
    # SE-3d: визуальные параметры (radius/shadow/background/padding) — для всех
    # секций кроме C-блоков. Пустые = текущий облик (без регрессии для legacy).
    entry["visual"] = _clean_visual(raw_item.get("visual"))
    # SE-3c-mid: скрыть секцию на устройствах (mobile/tablet/desktop). Пусто = везде.
    entry["hidden_on"] = _clean_hidden_on(raw_item.get("hidden_on"))
    # SE-3e: ширина контейнера секции — "contained" (в общем макс-контейнере) или
    # "full" (во всю ширину экрана, full-bleed). Действует на ЛЮБУЮ секцию (не только
    # сетки); общий размер контейнера задан в шаблоне (_base.html max-w-7xl).
    # FB-29.5: + доли контейнера (⅔, ½, ⅓) — узкие соседние секции встают в один ряд,
    # как свои блоки (`group_block_rows`); `newline` начинает новый ряд.
    w = raw_item.get("width")
    entry["width"] = w if w in SECTION_WIDTHS else "contained"
    if raw_item.get("newline") and entry["width"] in NARROW_WIDTHS:
        entry["newline"] = True
    # H1.5: пер-секционный шрифт (пара body/head из FONTS) — оверрайд глобального для
    # текстов этой секции. "" = наследовать глобальный (без регрессии).
    f = raw_item.get("font")
    entry["font"] = f if f in FONTS else ""
    # UC6-6d: вариант отображения секции (SECTION_STYLES); дефолт — БЕЗ ключа
    # (старые конфиги байт-в-байт, golden живы).
    if raw_item.get("style") in SECTION_STYLES.get(key, ()):
        entry["style"] = raw_item["style"]
    if key == "gallery" and "photos" in raw_item:
        # FB-33 стопка 21 (M0-9): «Fotos zeigen» секции главной; «Abstand» — её `layout.gap`
        entry.update({k: v for k, v in gallery_view_settings(raw_item).items() if k == "photos"})
    # LB-4: оси «ЧТО» встроенного списка (фильтр/сортировка/форма карточки) —
    # presence-minimal: без выбора владельца ключа нет, golden байт-в-байт.
    if key in BUILTIN_LIST_SOURCES:
        raw_data = raw_item.get("data")
        if isinstance(raw_data, dict) and entry.get("style"):
            # FB-33 M1c: вид строки решает, какая форма карточки у неё хранится
            raw_data = {**raw_data, "style": entry["style"]}
        data = clean_builtin_list_data(key, raw_data)
        if data:
            entry["data"] = data
    return entry


def normalize_sections(raw_sections) -> list:
    """Привести список секций к валидной схеме: фикс-секции дедупятся и дописываются
    в конец со своими дефолтами, C-блоки сохраняют порядок (кап `_MAX_CBLOCKS`).

    Вынесено в module-level (SE-4b), чтобы переиспользовать и для снимков page-шаблонов.
    """
    seen = set()
    sections = []
    cblocks = 0
    banned = banned_blocks("home")  # FB-33 стопка 14 E8: «Suche» на главной не живёт
    for item in raw_sections if isinstance(raw_sections, list) else []:
        key = item.get("key") if isinstance(item, dict) else None
        if key in _KNOWN and key not in seen:
            sections.append(_section_entry(key, bool(item.get("enabled")), item))
            seen.add(key)
        elif cblock_type(key) in banned:
            _log_dropped(cblock_type(key), "home")
            continue
        elif cblock_type(key) and cblocks < _MAX_CBLOCKS:
            # D.2: C-блоки множественные — порядок сохраняем, по key не дедупим.
            sections.append(_clean_cblock(item))
            cblocks += 1
    for key, _label, enabled in SECTIONS:
        if key not in seen:
            sections.append(_section_entry(key, enabled, None))
    return sections


def normalize_page_templates(raw) -> dict:
    """SE-4b: привести page_templates к {id: {label, sections}}. sections прогоняются
    через `normalize_sections` (та же санитизация, что и для главной). Пусто → {}
    (без регрессии для legacy-конфигов). Кап `_MAX_PAGE_TEMPLATES`."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for tid, tpl in list(raw.items())[:_MAX_PAGE_TEMPLATES]:
        if not isinstance(tpl, dict):
            continue
        out[_s(tid) or uuid.uuid4().hex[:12]] = {
            "label": _s(tpl.get("label"))[:120],
            "sections": normalize_sections(tpl.get("sections")),
        }
    return out


# W5: канонические стадии Kanban-доски (= apps.core.pipeline.STAGES). Дублируем
# кортеж, чтобы siteconfig не импортировал core (слой tenants → core только лениво).
_BOARD_STAGES = ("intake", "in_progress", "done", "terminal")
_BOARD_LABEL_MAX = 40


# FB-4a/FB-4b: статусы, переименовываемые владельцем (кабинет-отображение;
# FSM/письма/публичная витрина НЕ трогаются). order (FB-4a) + service/stay (FB-4b).
_STATUS_LABEL_KINDS = {
    "order": ("new", "confirmed", "ready", "picked_up", "shipped", "cancelled", "returned"),
    "booking": ("pending", "confirmed", "fulfilled", "cancelled", "no_show"),
    "stay": ("pending", "confirmed", "fulfilled", "cancelled", "no_show"),
    # SM-2 (решение владельца 2026-08-10, паритет всем шести направлениям):
    # коды 1:1 с status_registry.BUILTIN — замок в test_ablaeufe_parity.
    "job": ("new", "quoted", "accepted", "done", "invoiced", "declined", "cancelled"),
    "ticket": ("pending", "confirmed", "attended", "cancelled"),
    "reservation": ("pending", "confirmed", "fulfilled", "cancelled", "expired"),
}
_STATUS_LABEL_MAX = 40


def status_label_statuses(kind: str):
    """FB-4a/b: коды статусов kind, переименовываемых владельцем (или None). Публичный
    аксессор для core-вьюхи сохранения (слой tenants → core только лениво)."""
    return _STATUS_LABEL_KINDS.get(kind)


def normalize_status_labels(raw) -> dict:
    """FB-4a/b: {kind: {status: label}} — только известные kind/статусы, label ≤40.
    Пусто → {} (ключ в normalize не появляется — golden-паритет)."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for kind, statuses in _STATUS_LABEL_KINDS.items():
        node = raw.get(kind)
        if not isinstance(node, dict):
            continue
        labels = {}
        for st in statuses:
            val = _s(node.get(st))[:_STATUS_LABEL_MAX]
            if val:
                labels[st] = val
        if labels:
            out[kind] = labels
    return out


def normalize_transitions(raw) -> dict:
    """FB-3: правила переходов {kind: {src: [dst,...]}} — какие уже-легальные переходы
    показывать из src. СТРУКТУРНЫЙ whitelist (kind/src/dst — известные статусы); саму
    легальность (dst ∈ allowed_targets) обеспечивает СЛОЙ ЧТЕНИЯ (transactions
    пересекает с FSM) + apply() — тут core не импортируем (слой tenants). Пустой список
    у src ОСМЫСЛЕН (скрыть не-danger переходы) — материализуется. Пусто → {} (golden)."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for kind, statuses in _STATUS_LABEL_KINDS.items():
        node = raw.get(kind)
        if not isinstance(node, dict):
            continue
        sset = set(statuses)
        rules = {}
        for src, dsts in node.items():
            if src not in sset or not isinstance(dsts, (list, tuple)):
                continue
            rules[src] = [d for d in dsts if d in sset]
        if rules:
            out[kind] = rules
    return out


def normalize_status_defs(raw) -> dict:
    """FB-3 Вариант B: пользовательские определения статусов {kind: [def,...]}.

    def = {code, label, role, stage, blocks_capacity, counts_in_reports, revenue_recognized}.
    Whitelist: kind ∈ _STATUS_LABEL_KINDS (SM-2b/SM-3: все шесть направлений); code — slug
    [a-z0-9_] ≤20 (SM-3: status у всех шести моделей — varchar(20); длиннее ронял бы
    apply() DataError'ом), НЕ совпадает со встроенным статусом и не дублируется в kind;
    role ∈ ROLES; stage ∈ STAGES; флаги — bool.
    Presence-minimal → {} (golden). Реестр core импортируем лениво (слой tenants → core)."""
    raw = raw if isinstance(raw, dict) else {}
    from apps.core.status_registry import BUILTIN, ROLES, STAGES

    out = {}
    for kind in _STATUS_LABEL_KINDS:
        node = raw.get(kind)
        if not isinstance(node, list):
            continue
        builtin_codes = set(BUILTIN.get(kind, {}))
        seen, defs = set(), []
        for d in node:
            if not isinstance(d, dict):
                continue
            # SM-3: кламп 20 = max_length поля status всех шести моделей
            code = re.sub(r"[^a-z0-9_]+", "_", _s(d.get("code")).strip().lower()).strip("_")[:20]
            role, stage = _s(d.get("role")), _s(d.get("stage"))
            if not code or code in builtin_codes or code in seen:
                continue
            if role not in ROLES or stage not in STAGES:
                continue
            seen.add(code)
            row = {
                "code": code,
                "label": _s(d.get("label"))[:40] or code,
                "role": role,
                "stage": stage,
                "blocks_capacity": bool(d.get("blocks_capacity")),
                "counts_in_reports": bool(d.get("counts_in_reports")),
                "revenue_recognized": bool(d.get("revenue_recognized")),
            }
            if role == "cancelled" and d.get("no_refund"):
                row["no_refund"] = True  # KA-12 E1.12: presence-minimal
            defs.append(row)
        if defs:
            out[kind] = defs
    return out


def normalize_status_edges(raw) -> dict:
    """FB-3 Вариант B: кастом-переходы {kind: [{src, dst}]} (граф тенанта поверх FSM).

    Структурный whitelist: kind ∈ _STATUS_LABEL_KINDS (все шесть); src/dst — непустые слаги, src≠dst;
    дубли отброшены. Семантику (оба статуса известны + ≥1 кастом-эндпоинт, чтобы не
    добавить built-in↔built-in shortcut в обход FSM) проверяет СЛОЙ ЧТЕНИЯ
    (status_registry.custom_edges) + apply(). Presence-minimal → {} (golden)."""
    raw = raw if isinstance(raw, dict) else {}

    def _code(v):
        # SM-3: кламп согласован с normalize_status_defs (рёбра матчатся с дефами)
        return re.sub(r"[^a-z0-9_]+", "_", _s(v).strip().lower()).strip("_")[:20]

    out = {}
    for kind in _STATUS_LABEL_KINDS:
        node = raw.get(kind)
        if not isinstance(node, list):
            continue
        seen, edges = set(), []
        for e in node:
            if not isinstance(e, dict):
                continue
            src, dst = _code(e.get("src")), _code(e.get("dst"))
            if not src or not dst or src == dst or (src, dst) in seen:
                continue
            seen.add((src, dst))
            edges.append({"src": src, "dst": dst})
        if edges:
            out[kind] = edges
    return out


def normalize_board(raw) -> dict:
    """W5: настройки доски (labels/order/hidden) — только известные стадии.

    labels: {stage: строка ≤40}; order: перестановка стадий (дубли/чужое отброшены);
    hidden: скрытые стадии (в порядке STAGES). Каждый под-ключ материализуется только
    при непустом → пустой board → {} (ключ `board` в normalize не появляется, golden-
    паритет). Правила переходов (V4) тут НЕ трогаем."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    labels_in = raw.get("labels")
    if isinstance(labels_in, dict):
        labels = {}
        for stage in _BOARD_STAGES:
            val = _s(labels_in.get(stage))[:_BOARD_LABEL_MAX]
            if val:
                labels[stage] = val
        if labels:
            out["labels"] = labels
    order_in = raw.get("order")
    if isinstance(order_in, list):
        seen, order = set(), []
        for stage in order_in:
            if stage in _BOARD_STAGES and stage not in seen:
                order.append(stage)
                seen.add(stage)
        if order:
            out["order"] = order
    hidden_in = raw.get("hidden")
    if isinstance(hidden_in, list):
        hidden = [stage for stage in _BOARD_STAGES if stage in set(hidden_in)]
        if hidden:
            out["hidden"] = hidden
    return out


def normalize_sales_views(raw) -> dict:
    """Единая страница Verkäufe (2026-08-03): выбранный вид на kind.

    {kind: view} только по известным парам из реестра `sales_page.KIND_VIEWS`;
    ключ материализуется ТОЛЬКО при непустом (golden-паритет). НЕ путать с
    удалённым легаси `orders_view` — тот дропается normalize'ом и остаётся
    дропаемым (иная семантика: одна страница на весь хаб)."""
    from apps.core.sales_page import KIND_VIEWS

    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for kind, views in KIND_VIEWS.items():
        if raw.get(kind) in views:
            out[kind] = raw[kind]
    return out


# FD-1: Finder «вопросы → 3 предложения» (план fd1-finder-plan-2026-07-18).
_MAX_FINDER_QUESTIONS = 6
_MAX_FINDER_CHIPS = 8
_FINDER_MATCH_SLUGS = ("collection", "category")


def _clean_finder_match(raw) -> dict:
    """match-спека чипа: только известные ключи с валидными значениями.
    words — скоринг по имени/описанию; collection/category — slug (+баллы);
    price_min/max — жёсткий фильтр в EUR (> 0)."""
    d = raw if isinstance(raw, dict) else {}
    out = {}
    words_in = d.get("words") if isinstance(d.get("words"), list) else []
    words = [_s(w)[:40] for w in words_in if isinstance(w, str) and w.strip()]
    if words:
        out["words"] = words[:10]
    for key in _FINDER_MATCH_SLUGS:
        if _s(d.get(key)):
            out[key] = _s(d.get(key))[:80]
    for key in ("price_min", "price_max"):
        try:
            val = float(d.get(key))
        except (TypeError, ValueError):
            continue
        if val > 0:
            out[key] = round(val, 2)
    return out


# M7d-pg: режим «по времени» (DL-13 C3, ключ `promo_grouping`) снят — normalize ключ не выдаёт,
# сохранённое «time» в данных остаётся, но не читается: /aktionen/ рисует вид групп.
# DL-16.2 (A3): раскладка секций-групп на /aktionen/ — "" сетка (как было) или
# "slider": каждая группа — горизонтальная лента со стрелками (S1) + «Alle anzeigen».
PROMO_LAYOUTS = ("slider",)


def normalize_promo_layout(raw) -> str:
    return raw if raw in PROMO_LAYOUTS else ""


def apply_legacy_promo_slider(layout, legacy):
    """LAY-7c: легаси-ключ `promo_layout` включает ту же ленту, что ось вывода.

    Решение владельца 2026-09-10: «сеткой или лентой» управляет ОДИН контрол —
    ось вывода. Отдельная настройка `promo_layout` (DL-16.2 A3) убрана из панели,
    но продолжает читаться: её пишут конфиги живых сайтов и демо-киты, а во вьюхе
    её же выставляет композиция «Regale». Здесь она превращается в `scroll`, и
    дальше существует ОДИН путь рендера. Без легаси-ключа раскладка не трогается
    (в т.ч. остаётся пустой, если владелец ничего не задавал).
    """
    if normalize_promo_layout(legacy) != "slider" or (layout or {}).get("scroll"):
        # Возвращаем ВХОД как есть (в т.ч. None): вызывающий отличает «правило не
        # сработало» по тождеству. Подмена None на {} однажды уже стоила паритета —
        # пустая раскладка материализовала дефолтные классы поверх композиции.
        return layout
    return normalize_layout({**(layout or {}), "scroll": True})


# DL-20: шаблон страницы КОНКРЕТНОЙ группы акций — {<группа>: <стиль>}. Модели группы
# нет (`Promotion.group` — свободный текст), поэтому выбор «только для этой группы»
# хранится здесь, ключом служит то же плоское значение, что и у фасета `?gruppe=`.
# Ключ верхнего уровня пишется ТОЛЬКО при непустом словаре → golden-эталоны целы.
_PROMO_GROUP_KEY_MAX = 50  # = Promotion.group.max_length
_PROMO_GROUPS_MAX = 60


def normalize_catalog_page_style(raw) -> str:
    """DL-21.1: шаблон корневой `/sortiment/` — реестр каталога без «preisliste»."""
    return raw if isinstance(raw, str) and raw in _ROOT_PAGE_STYLES and raw else ""


def normalize_page_styles(raw) -> dict:
    """STU-18d: композиция ЛИСТИНГОВ — {<поверхность>: <код>}.

    Один presence-minimal ключ на девять страниц вместо девяти плоских: девять
    ключей повторили бы ту самую раздробленность реестров, которую разбирала
    волна LAY (план STU-18 §11.3). Значения валидируются реестром композиций —
    он же гейтит, какие коды на поверхности вообще существуют, поэтому чужой
    код (например «Мозаика», которая живёт осью сетки) просто не сохранится.
    Ключ пишется ТОЛЬКО при непустом словаре → golden-эталоны целы.
    """
    from apps.core import compositions

    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for surface in sorted(compositions.LISTING_SURFACES):
        code = raw.get(surface)
        if (
            isinstance(code, str)
            and code.strip()
            and code.strip() in compositions.valid_for(surface)
        ):
            out[surface] = code.strip()
    return out


def normalize_promo_page_style(raw) -> str:
    """DL-21.2: шаблон обзорной `/aktionen/` — реестр `group_styles.PROMO_PAGE_STYLES`."""
    return raw if isinstance(raw, str) and raw in _PROMO_PAGE_STYLES and raw else ""


def normalize_promo_groups(raw) -> dict:
    """PT-2/PT-3: настройки ТИПА акции — {<ключ типа>: <шаблон> | {...}}.

    Ключ — то же плоское значение, что у фасета `?gruppe=`: своя рубрика
    владельца либо встроенный тип с префиксом `sys:` (реестр
    `apps.promotions.promo_types`). Значение исторически было одной строкой —
    шаблоном страницы (DL-20); решение владельца Р-3 добавило к типу ещё три
    оси вывода, поэтому значение может быть словарём:

        {"style": <композиция>, "layout": {...}, "card": <форма карточки>}

    Пока у типа задан ТОЛЬКО шаблон, значение сохраняется строкой — конфиги
    живых сайтов и golden-эталоны не переписываются (инвариант волны LAY).
    """
    from apps.core import card_forms

    if not isinstance(raw, dict):
        return {}
    card_keys = card_forms.keys_for(card_forms.PROMO)
    out: dict = {}
    for key, value in list(raw.items())[:_PROMO_GROUPS_MAX]:
        name = str(key or "").strip()[:_PROMO_GROUP_KEY_MAX]
        if not name:
            continue
        if isinstance(value, dict):
            entry: dict = {}
            style = str(value.get("style") or "").strip()
            if style in _GROUP_PAGE_STYLE_KEYS and style:
                entry["style"] = style
            layout = value.get("layout")
            if isinstance(layout, dict) and layout:
                entry["layout"] = normalize_layout(
                    layout, PAGE_LAYOUT_DEFAULTS["promo_index_layout"]
                )
            card = str(value.get("card") or "").strip()
            # FB-33 ст.23 23w (решение владельца 2026-12-11, ревью MEDIUM-2): тип хранит и
            # сентинел «Standard» (`card_forms.STANDARD`, перенос охватом «Den ganzen Typ»);
            # у страницы и блоков типа карточка есть всегда — читатели сводят его к ""
            if card in card_keys or card == card_forms.STANDARD:
                entry["card"] = card
            if not entry:
                continue
            # только шаблон → прежняя строковая форма (конфиги не переписываем)
            out[name] = entry["style"] if set(entry) == {"style"} else entry
            continue
        style = str(value or "").strip()
        if style in _GROUP_PAGE_STYLE_KEYS:
            out[name] = style
    return out


def normalize_directions(raw) -> dict:
    """AIS-M M-1: режим направления {"<ключ>": {"mode": "zeigen"|"verkaufen"}}.

    Ключ резервируется заранее (первый писатель — W4-5), чтобы Save конструктора не ронял
    его (класс W0/W6). Presence-minimal: пусто — ключа в конфиге нет (golden целы)."""
    from apps.core import directions

    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for key, value in raw.items():
        if directions.get(key) is None or not isinstance(value, dict):
            continue
        mode = value.get("mode")
        if mode in directions.MODES:
            out[key] = {"mode": mode}
    return out


def normalize_presence(raw) -> dict:
    """LS-2 «Jetzt erreichbar»: {"mode": "on"|"off"}; auto — ДЕФОЛТ и в конфиг
    не пишется (presence-minimal, golden-паритет). Мусор → auto (пусто)."""
    raw = raw if isinstance(raw, dict) else {}
    mode = raw.get("mode")
    return {"mode": mode} if mode in ("on", "off") else {}


def _rule_int(value, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def normalize_booking(raw) -> dict:
    """KA-12 E6.4c: правила онлайн-записи. Сейчас одно — «Anzahlung nach
    Nichterscheinen»: {"no_show_deposit": {"after": 1..10, "days": 30..730,
    "cents": 1..100000?}}. Ключ ТОЛЬКО при включённом правиле (presence-minimal,
    golden-паритет); мусор → правило выключено."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    rule = raw.get("no_show_deposit")
    if isinstance(rule, dict):
        clean = {
            "after": _rule_int(rule.get("after"), 1, 10, 2),
            "days": _rule_int(rule.get("days"), 30, 730, 365),
        }
        cents = _rule_int(rule.get("cents"), 0, 100000, 0)
        if cents > 0:
            clean["cents"] = cents
        out["no_show_deposit"] = clean
    # KA-12 GA-1: онлайн-бронь столов — до instant_max гостей сразу подтверждена,
    # до online_max — «Gruppenanfrage», больше — «bitte anrufen». Ключ только при
    # включённом правиле; instant_max не больше online_max.
    tables = raw.get("tables")
    if isinstance(tables, dict):
        online_max = _rule_int(tables.get("online_max"), 1, 50, 50)
        instant_max = min(_rule_int(tables.get("instant_max"), 0, 50, 0), online_max)
        out["tables"] = {"instant_max": instant_max, "online_max": online_max}
    return out


_ANFRAGE_FIELDS = ("date", "guests", "event_type")  # канонический порядок
_MAX_EVENT_TYPES = 12
_EVENT_TYPE_MAX = 60  # символов в варианте «Art der Veranstaltung»


def normalize_anfrage(raw) -> dict:
    """AF-1: событийные поля формы заявки /anfrage/ (Catering/Partyservice).

    {"fields": ["date","guests","event_type"], "event_types": ["Hochzeit", …]}.
    Ключ `anfrage` материализуется при непустом fields или списке вариантов
    (presence-minimal; без fields форма прежняя — FB-33 M2i-5). fields — подмножество
    _ANFRAGE_FIELDS в каноническом порядке; event_types — строки владельца
    (кап 12 × 60), сохраняются и без поля event_type (черновик наполнения)."""
    raw = raw if isinstance(raw, dict) else {}
    chosen = raw.get("fields")
    chosen = {f for f in (chosen if isinstance(chosen, list) else []) if isinstance(f, str)}
    fields = [f for f in _ANFRAGE_FIELDS if f in chosen]
    out = {"fields": fields} if fields else {}
    types = []
    for item in raw.get("event_types") if isinstance(raw.get("event_types"), list) else []:
        text = item.strip()[:_EVENT_TYPE_MAX] if isinstance(item, str) else ""
        # FB-33 M2i-5b (architect): дубли схлопываются с сохранением порядка — вариант и его
        # перевод (`form_fields.anfrage.event_types_i18n`) узнаются по тексту
        if text and text not in types:
            types.append(text)
        if len(types) >= _MAX_EVENT_TYPES:
            break
    if types:
        # FB-33 M2i-5 (ревью): варианты хранятся и без событийных полей — выключил все поля,
        # включил «Art der Veranstaltung» снова — список на месте. Форму меняет только `fields`
        # (витрина рисует выбор при включённом поле)
        out["event_types"] = types
    return out


CARD_AMENITIES_MAX = 6  # больше пиктограмм на карточке — уже шум, не информация


def normalize_card_amenities(raw) -> list:
    """HF-2: ключи удобств, показываемых пиктограммами на карточке номера.

    Пустой список = дефолт (первые несколько удобств самого номера), поэтому в
    конфиг ключ не пишется. Валидация по реестру `stays.AMENITIES` — мусор и
    несуществующие ключи отбрасываются, порядок реестра, дубли схлопываются."""
    from apps.stays.models import AMENITIES

    known = [key for key, _label, _icon in AMENITIES]
    chosen = {k for k in (raw if isinstance(raw, list) else []) if isinstance(k, str)}
    return [k for k in known if k in chosen][:CARD_AMENITIES_MAX]


def normalize_finder(raw) -> dict:
    """FD-1: конфиг Finder — {"enabled": bool, "questions": [{key,label,chips}]}.

    Ключ `finder` в normalize материализуется ТОЛЬКО при непустом (golden-паритет,
    паттерн board/seo). enabled — только при True. Пустые questions → страница
    берёт пресет архетипа (apps.core.finder); кастом-дерево пишет кабинет (FD-3)."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    if raw.get("enabled"):
        out["enabled"] = True
    questions_in = raw.get("questions") if isinstance(raw.get("questions"), list) else []
    questions = []
    for q in questions_in:
        if not isinstance(q, dict):
            continue
        key, label = _s(q.get("key"))[:40], _s(q.get("label"))[:120]
        chips_in = q.get("chips") if isinstance(q.get("chips"), list) else []
        chips = []
        for c in chips_in:
            if not isinstance(c, dict):
                continue
            ckey, clabel = _s(c.get("key"))[:40], _s(c.get("label"))[:80]
            if ckey and clabel:
                chips.append(
                    {"key": ckey, "label": clabel, "match": _clean_finder_match(c.get("match"))}
                )
            if len(chips) >= _MAX_FINDER_CHIPS:
                break
        if key and label and chips:
            questions.append({"key": key, "label": label, "chips": chips})
        if len(questions) >= _MAX_FINDER_QUESTIONS:
            break
    if questions:
        out["questions"] = questions
    return out


def normalize_seo(raw) -> dict:
    """SEO-2: per-тип шаблоны мета (title/description) для движка seo_meta.

    Только известные page_types (home/listing/detail/category); строки чистятся и
    обрезаются (шаблон, не рендер — рендер клампит resolve). Пустой тип/поле —
    пропуск. SEO-3b: `allow_ai` материализуется ТОЛЬКО когда явно False (дефолт
    True = разрешено; golden-паритет). Пусто целиком → {} (ключ `seo` НЕ
    материализуется). Так настройки переживают normalize (иначе любое сохранение
    билдера их бы стёрло — неизвестные секции отбрасываются)."""
    from apps.core import seo_meta

    if not isinstance(raw, dict):
        return {}
    raw_t = raw.get("templates") if isinstance(raw.get("templates"), dict) else {}
    templates = {}
    for pt in seo_meta.PAGE_TYPES:
        entry_in = raw_t.get(pt) if isinstance(raw_t.get(pt), dict) else {}
        entry = {}
        title = _s(entry_in.get("title"))[:200]
        desc = _s(entry_in.get("description"))[:300]
        if title:
            entry["title"] = title
        if desc:
            entry["description"] = desc
        if entry:
            templates[pt] = entry
    result = {}
    if templates:
        result["templates"] = templates
    if raw.get("allow_ai") is False:  # дефолт True → ключ не материализуем
        result["allow_ai"] = False
    pages = normalize_seo_pages(raw.get("pages"))
    if pages:
        result["pages"] = pages
    return result


#: FB-27 «Seiten»: свои заголовок, описание и запрет индексации текстовой страницы —
#: по хосту её блоков (`info`, `versand`, `seite:<slug>`), как и сами блоки.
SEO_PAGE_HOSTS = ("info", "versand")
SEO_PAGE_TITLE_MAX = 70
SEO_PAGE_DESCRIPTION_MAX = 200
_MAX_SEO_PAGES = 60


def is_seo_page_host(host) -> bool:
    return isinstance(host, str) and (host in SEO_PAGE_HOSTS or is_content_page_host(host))


def clean_seo_page(raw) -> dict:
    """Одна запись SEO страницы: только заданное (presence-minimal), строки обрезаны."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    title = " ".join(_s(raw.get("title")).split())[:SEO_PAGE_TITLE_MAX]
    description = " ".join(_s(raw.get("description")).split())[:SEO_PAGE_DESCRIPTION_MAX]
    if title:
        out["title"] = title
    if description:
        out["description"] = description
    if raw.get("noindex") is True:
        out["noindex"] = True
    return out


def normalize_seo_pages(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    out = {}
    for host in sorted(k for k in raw if is_seo_page_host(k))[:_MAX_SEO_PAGES]:
        entry = clean_seo_page(raw[host])
        if entry:
            out[host] = entry
    return out


PICKUP_SLOT_STEPS = (15, 30, 60)


def normalize_pickup_slots(raw) -> dict | None:
    """KA-W1: {"step", "capacity", "lead", "days"} с клампами; мусор/выключено → None.

    step — длина окна (15/30/60 мин), capacity — заказов на окно (0 = без лимита),
    lead — минимум минут до окна (время на сборку), days — на сколько дней вперёд."""
    if not isinstance(raw, dict) or not raw.get("on", True):
        return None

    def _int(key, default, lo, hi):
        try:
            value = int(raw.get(key, default))
        except (TypeError, ValueError):
            value = default
        return max(lo, min(hi, value))

    step = _int("step", 30, 15, 60)
    if step not in PICKUP_SLOT_STEPS:
        step = 30
    return {
        "step": step,
        "capacity": _int("capacity", 0, 0, 999),
        "lead": _int("lead", 60, 0, 2880),
        "days": _int("days", 7, 1, 14),
    }


GIFT_WRAP_MAX_CENTS = 100_00


def normalize_gift_wrap(raw) -> dict | None:
    """FB-34.D3: {"price_cents": 0…GIFT_WRAP_MAX_CENTS} — магазин упаковывает в подарок; мусор → None
    (не «бесплатно»: битая цена не должна дарить работу магазина)."""
    cents = raw.get("price_cents") if isinstance(raw, dict) else None
    if type(cents) is not int or not 0 <= cents <= GIFT_WRAP_MAX_CENTS:
        return None
    return {"price_cents": cents}


PAYMENT_ON_SITE_KINDS = ("", "cash", "card", "both")


def normalize_payment_on_site(raw) -> dict | None:
    """FB-30.12: подвид «оплаты на месте» и можно ли платить на месте при доставке.

    {"kind": ""|"cash"|"card"|"both", "delivery": bool}; неизвестный подвид → "" (без
    уточнения в подписи), не словарь → None (ключ не пишется, действует прежнее поведение)."""
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind", "")
    if kind not in PAYMENT_ON_SITE_KINDS:
        kind = ""
    return {"kind": kind, "delivery": raw.get("delivery", True) is not False}


def normalize(config) -> dict:
    """Привести произвольный site_config к валидной схеме.

    Неизвестные секции отбрасываются, отсутствующие дописываются в конец со
    своим дефолтом — старые конфиги переживают добавление новых секций.

    T-1: нормализация ЛОКАЛЕ-СТАБИЛЬНА — lazy-подписи (метки меню и т.п.)
    материализуются в ХРАНИМЫЙ конфиг всегда как msgid (перевод выключен на
    время прогона), иначе содержимое site_config зависело бы от языка
    запроса, а golden-эталоны — от активного каталога переводов.
    """
    from django.utils import translation

    with translation.override(None):
        return _normalize_impl(config)


def _normalize_impl(config) -> dict:
    config = config if isinstance(config, dict) else {}

    normalized = {"sections": normalize_sections(config.get("sections", []))}
    # SEO-2: per-тип мета-шаблоны (переживают нормализацию; ключ только при непустом).
    seo = normalize_seo(config.get("seo"))
    if seo:
        normalized["seo"] = seo
    # SM-1 (2026-08-10): ключ ui_mode (режим Простой/Эксперт) снесён вместе с
    # механизмом — normalize его ДРОПАЕТ, как classic_ui (W-CL).
    # W-CL (2026-08-05, решение владельца Р-1): режим «Klassische Ansicht» снесён —
    # ключ classic_ui дропается нормализацией (паттерн retired-ключа orders_view ниже).
    # ST-1: тёмный Look витрины — ключ ТОЛЬКО при "dark" (presence-minimal,
    # golden-паритет; светлая = отсутствие ключа). Посетительский тумблер
    # sf-theme (localStorage) остаётся сильнее — это лишь ДЕФОЛТ сайта.
    if config.get("theme") == "dark":
        normalized["theme"] = "dark"
    # W5: настройки Kanban-доски (переименование/порядок/скрытие колонок); ключ
    # ТОЛЬКО при непустом (golden-паритет старых конфигов).
    board = normalize_board(config.get("board"))
    if board:
        normalized["board"] = board
    # ST-5b: ключ orders_view УДАЛЁН (фидбэк 2026-07-28 — маппинг фиксированный,
    # архетип-дефолт; нормализация дропает легаси-значения самоочисткой).
    # Verkäufe-страница (2026-08-03): выбранный вид на kind; ключ ТОЛЬКО при
    # непустом (golden-паритет).
    sv = normalize_sales_views(config.get("sales_views"))
    if sv:
        normalized["sales_views"] = sv
    # SR-1: вид обзора Sortiment; единственное недефолтное значение — "liste"
    # (kacheln = дефолт → ключ не материализуется, golden-паритет).
    if config.get("sortiment_view") == "liste":
        normalized["sortiment_view"] = "liste"
    # DL-8a: выбранный дизайн ({look, bundle, layout}) — пишут apply_look/apply_bundle;
    # `layout` (FB-34.20) — устройство страниц, его пишет только выбор сборки;
    # питает бейдж «Aktiv» страницы Design и data-sf-look витрины. Валидация
    # по реестрам — ленивый импорт (siteconfig не импортирует sitetemplates
    # на уровне модуля: тот сам импортирует siteconfig). Presence-minimal.
    dsg = config.get("design")
    if isinstance(dsg, dict) and (dsg.get("look") or dsg.get("bundle") or dsg.get("layout")):
        from apps.tenants import sitetemplates as _st

        clean = {}
        if _st.get_look_family(str(dsg.get("look") or "")) is not None:
            clean["look"] = str(dsg["look"])
        if _st.get_bundle(str(dsg.get("bundle") or "")) is not None:
            clean["bundle"] = str(dsg["bundle"])
        if isinstance(dsg.get("layout"), str) and dsg["layout"] in _st.layout_keys():
            clean["layout"] = dsg["layout"]
        if clean:
            normalized["design"] = clean
    # FD-1: Finder («вопросы → 3 предложения»); ключ ТОЛЬКО при непустом.
    fnd = normalize_finder(config.get("finder"))
    if fnd:
        normalized["finder"] = fnd
    # LS-2: присутствие «Jetzt erreichbar»; ключ ТОЛЬКО при override (auto = нет ключа).
    presence = normalize_presence(config.get("presence"))
    if presence:
        normalized["presence"] = presence
    promo_layout = normalize_promo_layout(config.get("promo_layout"))
    if promo_layout:
        normalized["promo_layout"] = promo_layout
    # DL-20: шаблоны страниц отдельных групп акций; ключ ТОЛЬКО при непустом словаре.
    promo_groups = normalize_promo_groups(config.get("promo_groups"))
    if promo_groups:
        normalized["promo_groups"] = promo_groups
    # DL-21.1: шаблон КОРНЕВОЙ страницы каталога; ключ ТОЛЬКО при валидном значении.
    catalog_page_style = normalize_catalog_page_style(config.get("catalog_page_style"))
    if catalog_page_style:
        normalized["catalog_page_style"] = catalog_page_style
    # DL-21.2: шаблон ОБЗОРНОЙ страницы акций; ключ ТОЛЬКО при валидном значении.
    promo_page_style = normalize_promo_page_style(config.get("promo_page_style"))
    if promo_page_style:
        normalized["promo_page_style"] = promo_page_style
    # STU-18d: композиция девяти листингов; ключ ТОЛЬКО при непустом словаре.
    page_styles = normalize_page_styles(config.get("page_styles"))
    if page_styles:
        normalized["page_styles"] = page_styles
    # KA-12 E6.4c: правила онлайн-записи; ключ ТОЛЬКО при включённом правиле.
    booking_rules = normalize_booking(config.get("booking"))
    if booking_rules:
        normalized["booking"] = booking_rules
    # AF-1: событийные поля формы /anfrage/; ключ ТОЛЬКО при непустом (golden-паритет).
    anfrage = normalize_anfrage(config.get("anfrage"))
    if anfrage:
        normalized["anfrage"] = anfrage
    # FB-33 M2i: «Поля форм» — режимы полей заявки и оформления; ключ ТОЛЬКО при отличиях
    # от умолчания (умолчание событийных полей — прежний `anfrage.fields`).
    from apps.core import form_spec

    src_ff, src_i18n = config.get("form_fields"), config.get("i18n")
    if form_spec.has_legacy(config):
        # FB-33 M2i-5b (ВРЕМЕННЫЙ запасной путь до `form_i18n_realign`): старый позиционный
        # перевод вариантов `i18n.*.anfrage` — ключом по тексту по НЕдедуплицированному
        # списку (`absorb_legacy_event_i18n` на копии); сохранение сайта его впитывает
        import copy as _copy

        tmp = {
            "anfrage": config.get("anfrage"),
            "form_fields": _copy.deepcopy(src_ff),
            "i18n": _copy.deepcopy(src_i18n),
        }
        form_spec.absorb_legacy_event_i18n(tmp)
        src_ff, src_i18n = tmp.get("form_fields"), tmp.get("i18n")
    ff = form_spec.normalize_all(
        src_ff,
        (anfrage or {}).get("fields") or (),
        (anfrage or {}).get("event_types") or (),
    )
    if ff:
        normalized["form_fields"] = ff
    # HF-2: какие удобства показывать на карточке номера; ключ ТОЛЬКО при выборе
    # владельца (пусто = дефолт «первые несколько удобств номера») — golden-паритет.
    ca = normalize_card_amenities(config.get("stay_card_amenities"))
    if ca:
        normalized["stay_card_amenities"] = ca
    # FB-4a: свои имена статусов заказа; ключ ТОЛЬКО при непустом (golden-паритет).
    sl = normalize_status_labels(config.get("status_labels"))
    if sl:
        normalized["status_labels"] = sl
    # FB-3: правила переходов статусов; ключ ТОЛЬКО при непустом (golden-паритет).
    tr = normalize_transitions(config.get("transitions"))
    if tr:
        normalized["transitions"] = tr
    # FB-3 Вариант B: пользовательские определения статусов; ключ ТОЛЬКО при непустом.
    sd = normalize_status_defs(config.get("status_defs"))
    if sd:
        normalized["status_defs"] = sd
    # FB-3 Вариант B: кастом-переходы; ключ ТОЛЬКО при непустом (golden-паритет).
    se = normalize_status_edges(config.get("status_edges"))
    if se:
        normalized["status_edges"] = se
    # UC6-7: C-блоки не-home страниц; ключ ТОЛЬКО при непустом (golden-паритет).
    pb = normalize_page_blocks(config.get("page_blocks"))
    if pb:
        normalized["page_blocks"] = pb
    # SE-4a: пользовательские блок-шаблоны (переживают нормализацию).
    normalized["block_templates"] = normalize_block_templates(config.get("block_templates"))
    # SE-4b: шаблоны страниц (снимки компоновки секций).
    normalized["page_templates"] = normalize_page_templates(config.get("page_templates"))
    # SE-5b: история опубликованных версий (откат публикации).
    normalized["history"] = normalize_history(config.get("history"))
    for field in TEXT_FIELDS:
        value = config.get(field, "")
        normalized[field] = value.strip() if isinstance(value, str) else ""
    hero_style = config.get("hero_style")
    normalized["hero_style"] = hero_style if hero_style in HERO_STYLES else "plain"
    # Фон-фото hero (M20 demo): URL картинки-баннера; пусто → как раньше (accent/plain).
    normalized["hero_image"] = _s(config.get("hero_image"))
    # M20U-2: слайдер главных баннеров (heroes[]); пусто → одиночный hero выше (back-compat).
    normalized["heroes"] = normalize_heroes(config.get("heroes"))
    # FB-29.2: баннеры главной, ВЫБРАННЫЕ из библиотеки; есть выбор — он вместо `heroes`.
    hero_banners = clean_banner_choice(config.get("hero_banners"))
    if hero_banners:
        normalized["hero_banners"] = hero_banners
    # Шрифт витрины (P2a): системный стек по ключу; неизвестный → system.
    font = config.get("font")
    normalized["font"] = font if font in FONTS else "system"
    # SE-3b: глобальная типографика (начертание заголовков + межстрочный интервал).
    normalized["typography"] = normalize_typography(config.get("typography"))
    # Навигация витрины (M20 ④): стиль + sticky + пункты (порядок владельца,
    # неизвестные отброшены, недостающие дописаны включёнными). Легаси без nav →
    # дефолт (classic/sticky/все включены) = текущее поведение, без регрессии.
    nav_in = config.get("nav") if isinstance(config.get("nav"), dict) else {}
    nav_items, nav_seen = [], set()
    for item in nav_in.get("items", []):
        key = item.get("key") if isinstance(item, dict) else None
        if key in _NAV_KNOWN and key not in nav_seen:
            nav_items.append({"key": key, "enabled": bool(item.get("enabled"))})
            nav_seen.add(key)
    for key, _l, _u, _m in NAV_ITEMS:
        if key not in nav_seen:
            nav_items.append({"key": key, "enabled": True})
    nav_style = nav_in.get("style")
    normalized["nav"] = {
        "style": nav_style if nav_style in NAV_STYLES else "classic",
        "sticky": bool(nav_in.get("sticky", True)),
        "items": nav_items,
    }
    # DS-3b (Fokus): CTA primary-действия в шапке (+акцент пункта таб-бара).
    # Presence-minimal: ключ только при включении — golden целы.
    if nav_in.get("cta"):
        normalized["nav"]["cta"] = True
    # KAT-1: тумблер category_landings УМЕР (прецедент classic_ui) — категория
    # теперь ВСЕГДА страница /sortiment/<slug>/, а шапку решает Category.page_style;
    # normalize ключ ДРОПАЕТ (не переносим в normalized).
    # DS-7b: цены в меню (прайс-виды/плитки). Дефолт ПОКАЗЫВАТЬ; ключ
    # материализуется только при False. PAngV-гейт применяет вьюха/форма
    # (скрытие только для browse-only меню) — normalize хранит намерение.
    if config.get("menu_show_prices") is False:
        normalized["menu_show_prices"] = False
    # MEN-24a: маркировка (диеты/аллергены) в витринном прайс-листе —
    # presence-minimal, дефолт ВЫКЛ (иконки не «зарастают» без спроса).
    if config.get("menu_labels"):
        normalized["menu_labels"] = True
    # S7: многоуровневое меню (top + bottom). Дерево узлов с привязкой к
    # архетипам/категориям/страницам/URL/якорям; глубина 2. Легаси без `menus`
    # → top выводим из `nav` (та же плоская шапка, без регрессии), bottom —
    # выключен (используется авто таб-бар T2b).
    normalized["menus"] = _normalize_menus(config.get("menus"), normalized["nav"])
    # Контент-секции (M20 ⑤a): FAQ, отзывы, CTA. Все опциональны; пустое — пропуск.
    normalized["faq"] = _clean_pairs(config.get("faq"), "q", "a")
    # GK-6: свой клинер (stars/photo presence-minimal; пары — байт-в-байт прежние).
    normalized["testimonials"] = clean_testimonials(config.get("testimonials"))
    # P4: шаги «как мы работаем» (заголовок|текст) и команда (имя/роль/фото).
    normalized["process"] = _clean_pairs(config.get("process"), "title", "text")
    team = []
    for item in config.get("team") or []:
        if not isinstance(item, dict):
            continue
        name = _s(item.get("name"))
        if name:
            member = {"name": name, "role": _s(item.get("role")), "photo": _s(item.get("photo"))}
            # FB-34.11: мастер записи (`booking/team_link.py`); нет связи — нет ключа
            master = clean_pick([item.get("resource")])
            if master:
                member["resource"] = master[0]
            team.append(member)
        if len(team) >= _MAX_ITEMS:
            break
    normalized["team"] = team
    # Знаки доверия (P3): год основания + список меток (Meisterbetrieb/Bio/TÜV…).
    trust_in = config.get("trust") if isinstance(config.get("trust"), dict) else {}
    marks = [_s(m) for m in (trust_in.get("marks") or []) if isinstance(m, str) and _s(m)]
    normalized["trust"] = {"since": _s(trust_in.get("since")), "marks": marks[:_MAX_MARKS]}
    # A.3 (T-B): полоса доверия — список {icon, label}.
    normalized["usp_bar"] = clean_usp(config.get("usp_bar"))
    cta = config.get("cta") if isinstance(config.get("cta"), dict) else {}
    normalized["cta"] = {
        "title": _s(cta.get("title")),
        "text": _s(cta.get("text")),
        "button_label": _s(cta.get("button_label")),
        # ревью M5e-1a №3: и сохранённое импортом или сидером — только безопасная ссылка
        "button_url": _menu_href(cta.get("button_url")),
    }
    # Галерея (M20 ⑤b): список FileRef-dict'ов (как Product.images); грузятся
    # через apps.catalog.images.save_product_image, хранятся в site_config.
    gallery = []
    for ref in config.get("gallery") if isinstance(config.get("gallery"), list) else []:
        if isinstance(ref, dict) and ref.get("url"):
            gallery.append(ref)
        if len(gallery) >= _MAX_GALLERY:
            break
    normalized["gallery"] = gallery
    # T1: видео в галерее — один URL (YouTube/Vimeo/прямой файл). Рендерится
    # GDPR-дружелюбно (2-Klick / youtube-nocookie) в секции галереи.
    normalized["gallery_video"] = _s(config.get("gallery_video"))
    # A7: кейсы «Vorher / Nachher» — список {before, after, text}. Обе картинки
    # обязательны (иначе слайдеру нечего сравнивать); текст опционален.
    before_after = []
    for ref in config.get("before_after") if isinstance(config.get("before_after"), list) else []:
        if isinstance(ref, dict) and _s(ref.get("before")) and _s(ref.get("after")):
            before_after.append(
                {
                    "before": _s(ref.get("before")),
                    "after": _s(ref.get("after")),
                    "text": _s(ref.get("text")),
                }
            )
        if len(before_after) >= _MAX_GALLERY:
            break
    normalized["before_after"] = before_after
    # S2: пер-архетипные оверрайды тизеров секции «Наши разделы». Ключ —
    # ключ модуля (catalog/booking/…); значения переопределяют дефолт из реестра
    # (storefront_label/blurb) и прячут отдельный тизер. Картинка тизера — в S3
    # (обложка архетипа). Список активных архетипов витрина берёт из реестра;
    # здесь только оверрайды, поэтому набор ключей не валидируем по тенанту.
    archetypes = {}
    raw_arch = config.get("archetypes")
    if isinstance(raw_arch, dict):
        for key, ov in list(raw_arch.items())[:_MAX_ARCHETYPES]:
            if not isinstance(key, str) or not isinstance(ov, dict):
                continue
            archetypes[key] = {
                "label": _s(ov.get("label")),
                "blurb": _s(ov.get("blurb")),
                "hidden": bool(ov.get("hidden")),
                # S3: «обложка» раздела — интро-текст и hero-фото над лендингом.
                "intro": _s(ov.get("intro")),
                "hero_image": _s(ov.get("hero_image")),
                # Фидбэк 2026-07-28: кнопка на слайдере обложки (пусто = дефолтный
                # якорь «Discover» вниз к содержимому).
                "button_label": _s(ov.get("button_label")),
                # FB-33 32g: ссылка идёт в `href` — правило адресов меню и баннеров
                "button_url": cover_href(ov.get("button_url")),
                # S3b: галерея раздела (FileRef-список, как галерея главной).
                "gallery": _clean_gallery(ov.get("gallery"), _MAX_COVER_GALLERY),
            }
    normalized["archetypes"] = archetypes
    # T2c: быстрый заказ («+»/модалка-конфигуратор) на карточках витрины.
    # Дефолт True (поведение по умолчанию); владелец может вернуть «как раньше»
    # (карточка просто ведёт на страницу товара, без «+»).
    normalized["quick_add"] = bool(config.get("quick_add", True))
    # A9: Kfz-Werkstatt — запрашивать структурные данные авто (Kennzeichen/HSN/TSN)
    # в Anfrage + AutoRepair-разметка. Дефолт False (Handwerker/прочие — без авто-полей).
    normalized["jobs_vehicle"] = bool(config.get("jobs_vehicle", False))
    # S4: стартовая страница витрины — "home" (общая главная, дефолт) либо ключ
    # архетипа (standalone: корень `/` ведёт на его лендинг). Валидность (активен
    # ли архетип) проверяется при рендере; здесь просто строка.
    normalized["storefront_root"] = _s(config.get("storefront_root")) or "home"
    # 2026-07-30: явный «главный товар» (hero-CTA/buybar) НЕЗАВИСИМО от корня витрины.
    # С активным jobs эвристика _PRIORITY делала primary=jobs (Bäckerei/Metzgerei c
    # Partyservice: hero-CTA «Angebot anfragen» вместо Sortiment). Presence-minimal:
    # пусто/не-архетип → ключа нет (легаси-резолюция по приоритету, golden целы).
    _pm = _s(config.get("primary_module"))
    if _pm in {"events", "stays", "booking", "jobs", "catalog", "promotions"}:
        normalized["primary_module"] = _pm
    # M3 Boutique: Click&Reserve «In der Anprobe» — presence-minimal (ключ только
    # при True; выключено = ключа нет, golden целы).
    if config.get("anprobe"):
        normalized["anprobe"] = True
    # MEN-9 (кейтеринг, решение владельца «продавать сразу не нужно, но через
    # корзину прогонять как заказ на просчёт»): корзина и чекаут работают, но
    # заказ — НЕОБЯЗЫВАЮЩИЙ запрос: без оплаты, без §312j-кнопки, письма
    # говорят «Anfrage». Presence-minimal (ключ только при True — golden целы).
    if config.get("quote_cart"):
        normalized["quote_cart"] = True
    # KA-W1: время самовывоза (слоты из часов работы). Presence-minimal: ключ только
    # при включённой опции — без него чекаут прежний байт-в-байт, golden целы.
    _slots = normalize_pickup_slots(config.get("pickup_slots"))
    if _slots:
        normalized["pickup_slots"] = _slots
    _wrap = normalize_gift_wrap(config.get("gift_wrap"))  # FB-34.D3, presence-minimal
    if _wrap:
        normalized["gift_wrap"] = _wrap
    _on_site = normalize_payment_on_site(config.get("payment_on_site"))
    if _on_site is not None:
        normalized["payment_on_site"] = _on_site
    # T-8.1: профиль витрины «Nur Aktionen» — визитка + акции, каталог и корзина не
    # видны ниоткуда (apps/core/storefront_profile.py). Presence-minimal: ключ только
    # при известном значении — golden целы, мусор дропается.
    if config.get("profile") in STOREFRONT_PROFILES:
        normalized["profile"] = config["profile"]
    # M20U-7 (per-page): раскладка сетки страницы каталога /sortiment/. Дефолт cols3
    # воспроизводит прежнюю захардкоженную сетку (grid-cols-2 lg:grid-cols-3).
    normalized["catalog_layout"] = normalize_layout(
        config.get("catalog_layout"),
        {"preset": "cols3"},
        extra_presets=PAGE_EXTRA_PRESETS["catalog_layout"],
    )
    # Показывать ли фасет-фильтры (диеты) на странице каталога. Дефолт True (как было).
    normalized["catalog_show_filters"] = bool(config.get("catalog_show_filters", True))
    # Сортировка каталога по умолчанию (keyset-пагинация поддерживает поле+направление).
    _sort = config.get("catalog_sort")
    normalized["catalog_sort"] = _sort if _sort in CATALOG_SORT_KEYS else "newest"
    # STU-15c: дефолт сортировки листингов услуг/номеров/событий. В отличие от
    # каталога ключ НЕ материализуется: его отсутствие = порядок вьюхи (Meta ordering
    # услуг, ближайшая дата у событий) — ненастроенные витрины не меняются.
    for _lk in LISTING_SORT_KINDS:
        _lv = config.get(_lk)
        if _lv in listing_sort_keys(_lk):
            normalized[_lk] = _lv
    for _pk, _allowed in PAGE_SORTS.items():  # FB-31 P4 R6, presence-minimal
        if config.get(_pk) in _allowed:
            normalized[_pk] = config[_pk]
    # Показывать ли подкатегории карточками первыми (при выбранной категории). Дефолт True.
    normalized["catalog_subcats_first"] = bool(config.get("catalog_subcats_first", True))
    # Показывать ли блок кросс-селла («Passt dazu») в корзине. Дефолт True (как было).
    normalized["cart_show_upsell"] = bool(config.get("cart_show_upsell", True))
    # M21.11: карточка «Kontakt & Öffnungszeiten» на «Über uns» выключается в
    # «Seitenaufbau». Presence-minimal: ключ живёт только как False (по умолчанию видна).
    if config.get("about_contact") is False:
        normalized["about_contact"] = False
    # FB-32 S6e: «More posts» под записью блога скрывается строкой «Seitenaufbau» (тоже
    # presence-minimal)
    if config.get("blog_show_more") is False:
        normalized["blog_show_more"] = False
    # FB-32 S6f: «Weitere Aktionen» под деталью акции скрывается строкой «Seitenaufbau»
    # FB-33 M2g: и «Teilen»/визитка в колонке «Angebot» (presence-minimal)
    for flag in ("promo_show_related", "promo_show_share", "promo_show_card"):
        if config.get(flag) is False:
            normalized[flag] = False
    # FB-33 M2h: «Was passiert jetzt» на подтверждении — один свой текст на сайт (presence-minimal)
    from apps.core import confirmation_page as _cp

    _next = _cp.clean_next(config.get(_cp.NEXT_KEY))
    if _next:
        normalized[_cp.NEXT_KEY] = _next
    # FB-33 ст.23 23k: свои «Überschrift»/«Hinweis» итога корзины (presence-minimal, потолки —
    # `detail_parts.CART_SUMMARY_MAX`)
    from apps.core import detail_parts as _dp

    for _field, _key in _dp.CART_SUMMARY_KEYS.items():
        _text = _dp.clean_cart_summary(_field, config.get(_key))
        if _text:
            normalized[_key] = _text
    # FB-33 M2h: «Empfehlungen» на подтверждении — по умолчанию выключены (хранится только True)
    if config.get("confirm_show_recommend") is True:
        normalized["confirm_show_recommend"] = True
    # FB-32 S6g-3: блоки под Kombi-Detail скрываются строками «Seitenaufbau»
    for flag in (
        "combo_show_reviews",
        "combo_show_examples",
        "combo_show_cta",
        "combo_show_related",
    ):
        if config.get(flag) is False:
            normalized[flag] = False
    # M20U-7 (per-page): раскладка сетки номеров /unterkunft/. Дефолт cols3 mobile1
    # воспроизводит прежнюю сетку (grid-cols-1 sm:2 lg:3).
    normalized["stay_index_layout"] = normalize_layout(
        config.get("stay_index_layout"), {"preset": "cols3", "mobile": 1}
    )
    # M20U-7 (per-page): раскладка индекса событий /veranstaltung/. Дефолт list =
    # прежний вертикальный список (без регрессии); cols2/3 → сетка карточек.
    normalized["events_index_layout"] = normalize_layout(
        config.get("events_index_layout"), {"preset": "list"}
    )
    # UB1-1 (per-page): раскладка листинга услуг /termin/. В отличие от соседей ключ
    # НЕ материализуется на каждом normalize: его отсутствие = легаси-грид шаблона
    # (пиксельная неизменность ненастроенных витрин). Появляется, когда владелец
    # выбрал пресет на канве; выбор «Standard» удаляет ключ (home_builder POST).
    if isinstance(config.get("service_index_layout"), dict):
        normalized["service_index_layout"] = normalize_layout(
            config["service_index_layout"],
            {"preset": "cols2"},
            # MEN-18: прайс-виды услуг (список/с фото/2 колонки) — как у каталога.
            extra_presets=PAGE_EXTRA_PRESETS["service_index_layout"],
        )
    # LAY-3a-2: раскладки страниц с прежде захардкоженной сеткой. Как у
    # `service_index_layout`: пишем ТОЛЬКО заданное владельцем — отсутствие ключа
    # означает «прежняя вёрстка шаблона».
    for _opt_key, _opt_default in OPTIONAL_PAGE_LAYOUTS.items():
        if isinstance(config.get(_opt_key), dict):
            normalized[_opt_key] = normalize_layout(config[_opt_key], _opt_default)
    # M20U-4: порядок/видимость тематических секций детальной события.
    normalized["event_detail"] = normalize_event_detail(config.get("event_detail"))
    # Видимость опциональных секций детальной товара (описание/инфо/отзывы/похожие).
    normalized["product_detail"] = normalize_product_detail(config.get("product_detail"))
    # UA4-1 slice C: видимость секций детальной услуги/номера (generic-нормализатор).
    normalized["service_detail"] = normalize_detail_sections(
        config.get("service_detail"), "booking"
    )
    normalized["stay_detail"] = normalize_detail_sections(config.get("stay_detail"), "stays")
    # FB-33 стопка 19 M6d1 (решение 14): порядок разделов Kombi и «Textseite» — только
    # заданный владельцем (видимость Kombi — прежние ключи `combo_show_*`, у текста — нет)
    for _mod in UNPINNED_ORDER_MODULES:
        _key = detail_section_config_key(_mod)
        _order = normalize_detail_sections(config.get(_key), _mod).get("order")
        if _order:
            normalized[_key] = {"order": _order}
    # SE-2d: глобальные дефолты стиля карточек («весь сайт»; наследуются сетками
    # без своего visual-override). Пустые 0/false → без регрессии для legacy.
    normalized["site_defaults"] = normalize_site_defaults(config.get("site_defaults"))
    # M20U-7 (per-page): раскладка блока «похожие товары» на детальной. Дефолт
    # cols4 воспроизводит прежнюю сетку (grid-cols-2 lg:grid-cols-4).
    normalized["detail_related_layout"] = normalize_related_layout(
        config.get("detail_related_layout")
    )
    # FB-32 S4b: вид «Passt dazu» корзины — как у «Ähnliche»; presence-minimal (ревью):
    # без выбора владельца ключа нет — корзина рисует прежние 4 карточки сеткой, и любое
    # сохранение нормализованного конфига вид молча не включит
    if isinstance(config.get("cart_upsell_layout"), dict):
        normalized["cart_upsell_layout"] = normalize_related_layout(config["cart_upsell_layout"])
    # M20U-7: кастомные заголовки секций главной (только известные ключи, обрезка).
    titles = config.get("section_titles")
    clean_titles = {}
    if isinstance(titles, dict):
        for key, value in titles.items():
            if key in SECTION_TITLE_STORED_KEYS and isinstance(value, str) and _s(value):
                clean_titles[key] = _s(value)[:_SECTION_TITLE_MAX]
    normalized["section_titles"] = clean_titles
    # H1: описания секций главной (контент-настройка Q4) — те же правила, что у заголовков.
    intros = config.get("section_intros")
    clean_intros = {}
    if isinstance(intros, dict):
        for key, value in intros.items():
            if key in SECTION_INTRO_KEYS and isinstance(value, str) and _s(value):
                clean_intros[key] = _s(value)[:_SECTION_INTRO_MAX]
    normalized["section_intros"] = clean_intros
    # FB-33 M2d: свой заголовок и вступление страниц-списков и форм — только непустые
    # (без ключа страница рисует прежние тексты, golden целы)
    from apps.core import page_title

    page_titles = page_title.normalize(config.get("page_titles"))
    if page_titles:
        normalized["page_titles"] = page_titles
    # Состояние Onboarding-Wizard (D0c) живёт в том же JSON — сохранение
    # конструктора не должно его затирать.
    if isinstance(config.get("onboarding"), dict):
        normalized["onboarding"] = config["onboarding"]
    # AIS-W W4-0: исключение из гейта продажи (ставит readiness_report). Только True —
    # отсутствие ключа = прежний конфиг (golden целы).
    readiness = config.get("readiness")
    if isinstance(readiness, dict) and readiness.get("exempt") is True:
        normalized["readiness"] = {"exempt": True}
    # AIS W4-5a: ответы «Verkauf öffnen» со значением по умолчанию («nein») — пишет только
    # `apps.core.sell_questions` под блокировкой; Save конструктора их не роняет.
    verkauf = config.get("verkauf")
    if isinstance(verkauf, dict):
        clean = {
            kind: [str(k)[:40] for k in verkauf[kind]][:50]
            for kind in ("no", "ok")
            if isinstance(verkauf.get(kind), list) and verkauf[kind]
        }
        if clean:
            normalized["verkauf"] = clean
    # AIS W4-5c: спрятанные карточки «Nächster Schritt» — пишет `apps.core.next_steps.hide`
    nxt = config.get("next_steps")
    if isinstance(nxt, dict) and isinstance(nxt.get("hidden"), dict):
        normalized["next_steps"] = {
            "hidden": {str(k)[:40]: str(v)[:40] for k, v in list(nxt["hidden"].items())[:20]}
        }
    # AIS-M M-1: режимы направлений (presence-minimal).
    directions_cfg = normalize_directions(config.get("directions"))
    if directions_cfg:
        normalized["directions"] = directions_cfg
    # Реестр id демо-контента (M20, apps.tenants.demo) — чтобы «Demo löschen»
    # удалил ровно созданное. Тоже переживает сохранение конструктора.
    if isinstance(config.get("demo"), dict):
        normalized["demo"] = config["demo"]
    # T-10 D-2: отпечаток демо-кита (`apps.tenants.demo_fingerprint`) — пересев только
    # изменённых демо; сохранение конструктора не должно его стирать.
    if isinstance(config.get("demo_kit"), dict):
        normalized["demo_kit"] = config["demo_kit"]
    # W7a (аудит 2026-08-05): операционные узлы, которые пишут ДРУГИЕ экраны
    # кабинета мимо конструктора — уведомления/Telegram владельца
    # (apps.notifications.prefs, apps.telegram.notify), настройки склада
    # (apps.inventory) и presence-minimal read-hook'и витрины. Без passthrough
    # сохранение любого normalize-экрана (билдер/SEO/Finder/мастер) молча
    # стирало их (класс W0/W6). Ключи presence-minimal: отсутствуют — не
    # материализуем (golden целы).
    if isinstance(config.get("notify"), dict):
        normalized["notify"] = config["notify"]
    if isinstance(config.get("low_stock_threshold"), int) and not isinstance(
        config.get("low_stock_threshold"), bool
    ):
        normalized["low_stock_threshold"] = config["low_stock_threshold"]
    if isinstance(config.get("lots_enabled"), bool):
        normalized["lots_enabled"] = config["lots_enabled"]
    if isinstance(config.get("wishlist"), bool):
        normalized["wishlist"] = config["wishlist"]
    if config.get("primary_service_cta") in ("booking", "request"):
        normalized["primary_service_cta"] = config["primary_service_cta"]
    # i18n-оверлеи переводов (двуязычная витрина) — переживают нормализацию;
    # `localize()` накладывает их перед рендером. Базовый рендер (DE) не трогаем.
    i18n = _clean_i18n(src_i18n)
    if i18n:
        normalized["i18n"] = i18n
    return normalized


def enabled_sections(tenant) -> list[str]:
    """Упорядоченные ключи включённых секций главной для витрины."""
    return [s["key"] for s in normalize(tenant.site_config)["sections"] if s["enabled"]]
