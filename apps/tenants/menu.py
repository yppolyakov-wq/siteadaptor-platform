"""S7: резолв многоуровневого меню витрины из site_config['menus'].

Узел (siteconfig._clean_menu_node) → готовый пункт {label, url, icon, children}
для шапки/нижнего меню. Тип определяет построение ссылки и гейтинг по активному
модулю. Узлы без ссылки и без детей отбрасываются; «group»-родитель остаётся,
если есть хоть один резолвимый ребёнок. url НЕ резолвится в шаблоне — здесь, и
недоступный маршрут (NoReverseMatch) гасит узел.
"""

from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext_lazy as _

from apps.core import modules

from . import siteconfig

#: MEN-15: сколько категорий максимум уезжает в подменю (панель шапки не резиновая).
_MAX_MENU_CATEGORIES = 12

_PAGE_URL_NAMES = {
    "home": "storefront-home",
    "offers": "storefront-home",
    "about": "storefront-about",
    # ST-8: отдельные страницы. Ссылка ставится ТОЛЬКО при наличии контента —
    # см. _page_has_content: пустая страница отдаёт 404, поэтому и пункт меню
    # на неё вести не должен.
    "gallery": "storefront-gallery",
    "team": "storefront-team",
    "works": "storefront-arbeiten",  # FB-34.50.13: только в устройстве «Arbeiten»
    "reviews": "storefront-reviews",
    # 2026-08-06 (аудит демо): существующие страницы витрины, до которых не было
    # НИ ОДНОГО пути из меню — посетитель мог попасть только по прямой ссылке.
    "loyalty": "storefront-loyalty",  # /treue/ — бонусная программа
    "gift": "storefront-gutschein",  # /gutschein/ — подарочные сертификаты
    "combos": "storefront-combos",  # /kombi/ — наборы
    "finder": "storefront-finder",  # /finder/ — подбор «3 вопроса»
    "wishlist": "storefront-wishlist",  # /merkzettel/ — избранное
    "account": "account-home",  # /konto/ — личный кабинет клиента
    # Кит TOURS ссылался на страницу "contact" — цели с таким именем не было,
    # и пункт молча выпадал из меню (узел без ссылки отбрасывается).
    "contact": "storefront-message",  # /nachricht/ — форма связи
    # M21.10: текстовые страницы — в меню/подвал можно поставить и «Versand», и
    # правовые страницы (раньше их не было в селекте целей вовсе).
    "shipping": "storefront-shipping",  # /versand/ — пока магазин принимает заказы
    "impressum": "storefront-impressum",
    "privacy": "storefront-privacy",
    "withdrawal": "storefront-withdrawal",
    "agb": "storefront-agb",  # /agb/ — только при тексте (иначе 404)
}

# Подписи целей для редактора меню в кабинете. Список страниц там был захардкожен
# как {home, about} — селект строится из него, поэтому узел с ЛЮБОЙ другой целью
# терял выбор и после Save превращался в «Startseite» (аудит 2026-08-07). Реестр
# один, чтобы новая страница появлялась в редакторе сама.
PAGE_TARGET_LABELS = {
    "home": _("Startseite"),
    "about": _("Über uns"),
    "gallery": _("Galerie"),
    "team": _("Unser Team"),
    "works": _("Arbeiten"),
    "reviews": _("Bewertungen"),
    "loyalty": _("Treue"),
    "gift": _("Geschenkgutschein"),
    "combos": _("Kombi-Angebote"),
    "finder": _("Finder"),
    "wishlist": _("Merkzettel"),
    "account": _("Mein Konto"),
    "contact": _("Kontakt"),
    "shipping": _("Versand"),
    "impressum": _("Impressum"),
    "privacy": _("Datenschutz"),
    "withdrawal": _("Widerruf"),
    "agb": _("AGB"),
}


def _offers_works(tenant) -> bool:
    """FB-34.50.13: «Arbeiten» есть только в своём устройстве страниц; стоящий пункт не теряем."""
    from apps.tenants import sitetemplates

    config = siteconfig.normalize(tenant.site_config)
    items = [
        row
        for part in (config.get("menus") or {}).values()
        if isinstance(part, dict)
        for item in part.get("items") or []
        for row in (item, *(item.get("children") or []))
    ]
    placed = any(r.get("type") == "page" and r.get("target") == "works" for r in items)
    return placed or sitetemplates.layout_of(config) == "salon_arbeiten"


def page_target_choices() -> list[dict]:
    """[{value, label}] всех страниц-целей меню — для селекта в редакторе.
    `offers` не показываем: это легаси-алиас главной."""
    return [
        {"value": key, "label": str(PAGE_TARGET_LABELS[key])}
        for key in _PAGE_URL_NAMES
        if key in PAGE_TARGET_LABELS
    ]


# Гейт по МОДУЛЮ для страниц, у которых он есть (пункт гаснет при выключенном
# модуле — как у archetype-узлов). Ключ = target страницы.
_PAGE_MODULE_GATES = {
    "loyalty": "loyalty",
    "gift": "gift",
    # MEN-3: у "combos" модульного гейта больше НЕТ — страница видна по каталогу
    # (core-модуль, всегда активен), browse-only кейтеринг показывает наборы как
    # Speisekarte; пункт меню держит контент-гейт (наборы существуют) ниже.
    # finder — ОПЦИЯ, а не модуль реестра: у него свой гейт finder.enabled ниже
    # (is_module_active("finder") всегда False и гасил бы пункт).
    "wishlist": "orders",
    "account": "customer_account",
    "contact": "inbox",
    "shipping": "orders",  # M21.10: /versand/ отдаёт 404 без модуля заказов
}

# ST-8: чем «наполнена» страница (ключ site_config или запрос) — гейт пункта меню.
_PAGE_CONTENT_GATES = ("gallery", "team", "works", "reviews", "combos", "agb")


def _content_probe(tenant, target: str) -> bool:
    """Проверка наполненности. Запросы — fail-closed: сбой чтения прячет ПУНКТ
    МЕНЮ, но не роняет страницу (то же правило, что у `storefront_reviews`)."""
    if target == "agb":
        # M21.10: /agb/ без текста отдаёт 404 — пункт меню гаснет так же.
        try:
            from apps.core.legal import legal_text

            return bool((legal_text(tenant, "agb") or "").strip())
        except Exception:  # noqa: BLE001 — гейт пункта меню не роняет страницу
            return False
    if target == "works":  # те же условия, что у страницы `/arbeiten/`
        try:
            from apps.booking import works
            from apps.tenants import sitetemplates

            design = sitetemplates.layout_of(siteconfig.normalize(tenant.site_config))
            return (
                design == "salon_arbeiten"
                and tenant.is_module_active("booking")
                and works.visible().exists()
            )
        except Exception:  # noqa: BLE001 — гейт пункта меню не роняет страницу
            return False
    if target != "combos":
        cfg = siteconfig.normalize(tenant.site_config)
        if target == "gallery":
            return bool(cfg.get("gallery") or cfg.get("gallery_video"))
        if target == "team":
            return bool(cfg.get("team"))
        # reviews: кураторские `testimonials` отвечают без запроса.
        if cfg.get("testimonials"):
            return True
    try:
        if target == "combos":
            # Модуль orders активен почти у всех, но наборы есть у единиц — без
            # гейта пункт «Kombi-Angebote» встал бы в шапку каждого тенанта и вёл
            # на пустую страницу.
            from apps.catalog.models import Combo

            return Combo.objects.filter(is_active=True).exists()
        # reviews: портальные BusinessReview — SHARED-модель, читаем по schema_name.
        from django.db import connection

        from apps.aggregator.models import BusinessReview

        return BusinessReview.objects.filter(
            tenant_schema=connection.schema_name, status=BusinessReview.STATUS_PUBLISHED
        ).exists()
    except Exception:  # noqa: BLE001 — гейт пункта меню не должен ронять страницу
        return False


def _page_has_content(tenant, target: str) -> bool:
    """Есть ли что показать на странице ST-8 (иначе пункт меню гасим).

    Результат мемоизируется на объекте тенанта: `resolve_menu` вызывается на
    КАЖДЫЙ рендер (шапка + нижнее меню витрины, контекст-процессор кабинета), а
    гейты `reviews`/`combos` ходят в БД — без мемо это лишние запросы на каждой
    странице. Живёт ровно столько, сколько живёт tenant-объект запроса.
    """
    if target not in _PAGE_CONTENT_GATES:
        return True
    memo = getattr(tenant, "_menu_content_memo", None)
    if memo is None:
        memo = {}
        try:
            tenant._menu_content_memo = memo
        except AttributeError:  # объект без __dict__ — просто считаем каждый раз
            return _content_probe(tenant, target)
    if target not in memo:
        memo[target] = _content_probe(tenant, target)
    return memo[target]


def _gift_reachable(tenant) -> bool:
    """`/gutschein/` живёт не только на модуле gift: без настроенной онлайн-оплаты
    страница отдаёт 404 (`gift_purchase_active`). Тот же гейт, что у ссылки в
    футере (`seo.gift_link_active`) и у плитки первого экрана."""
    try:
        from apps.loyalty.public_views import gift_purchase_active

        return gift_purchase_active(tenant)
    except Exception:  # noqa: BLE001
        return False


def _reverse(name: str):
    try:
        return reverse(name)
    except NoReverseMatch:
        return None


def _reverse_args(name: str, *args):
    try:
        return reverse(name, args=args)
    except NoReverseMatch:
        return None


def _archetype_url(tenant, key: str):
    spec = modules.get_module(key)
    if spec is None or not spec.storefront_landing:
        return None
    if not modules.is_module_active(tenant, key):
        return None
    return _reverse(spec.storefront_landing)


def _category_url(tenant, slug: str):
    # KAT-1: категория = страница /sortiment/<slug>/ (фильтр ?kategorie= умер
    # из внутренних ссылок; правка одной функции чинит меню всех демо-китов).
    if not slug or not modules.is_module_active(tenant, "catalog"):
        return None
    from apps.catalog.models import Category

    if not Category.objects.filter(slug=slug, is_active=True).exists():
        return None
    return _reverse_args("storefront-category", slug)


#: FB-23a: виды панели, которым нужен 3-й уровень авто-категорий.
NESTED_LAYOUTS = ("mega", "columns")


def _category_item(cat) -> dict:
    url = _reverse_args("storefront-category", cat.slug)
    return {
        "label": cat.get_i18n("name"),
        "slug": cat.slug,
        "url": url,
        "icon": cat.icon or "",
        "image": cat.image_url,
        "desc": cat.get_i18n("description"),
        "children": [],
    }


def _category_children(tenant, parent_slug: str, nested: bool = False):
    """MEN-15: дети узла «Kategorien» — живые категории каталога, ОДНИМ запросом.

    Запрос владельца (2026-08-13): «настройка выводить категории во 2-й уровень
    меню с картинками». Список не ведётся руками: добавил категорию — она в
    меню. `parent_slug` пуст → корневые категории; иначе подкатегории названной.

    Ссылка обязана совпадать с плиткой категории (`_category_tile.html`):
    KAT-1 — всегда страница категории /sortiment/<slug>/.

    Мемо на объекте тенанта — как `_page_has_content`: меню резолвится на каждый
    рендер (шапка, нижнее меню, контекст-процессор), а это запрос в БД.
    """
    # catalog — core-модуль (всегда активен): проверка защищает лишь от будущей
    # смены спеки, реальным гейтом служит пустой список категорий.
    if not modules.is_module_active(tenant, "catalog"):
        return []
    memo = getattr(tenant, "_menu_categories_memo", None)
    if memo is None:
        memo = {}
        try:
            tenant._menu_categories_memo = memo
        except AttributeError:
            memo = None
    memo_key = (parent_slug, nested)
    if memo is not None and memo_key in memo:
        return memo[memo_key]

    try:
        from apps.catalog.models import Category

        qs = Category.objects.filter(is_active=True)
        if parent_slug:
            # Ревью MEN-15: JOIN по родителю не наследует ни is_active, ни
            # soft-delete менеджера — без явных условий в подменю попадали дети
            # выключенной и даже удалённой ветки (slug переиспользуем).
            qs = qs.filter(
                parent__slug=parent_slug,
                parent__is_active=True,
                parent__deleted_at__isnull=True,
            )
        else:
            qs = qs.filter(parent__isnull=True)
        rows = list(qs.order_by("sort_order", "slug")[:_MAX_MENU_CATEGORIES])
        # FB-23a: 3-й уровень — подкатегории ВСЕХ веток одним запросом (E10: шапка
        # рендерится на каждой странице, запрос на ветку здесь недопустим).
        grand: dict = {}
        if nested and rows:
            for sub in Category.objects.filter(is_active=True, parent__in=rows).order_by(
                "sort_order", "slug"
            ):
                bucket = grand.setdefault(sub.parent_id, [])
                if len(bucket) < _MAX_MENU_CATEGORIES:
                    bucket.append(sub)
    except Exception:  # noqa: BLE001 — узел меню не должен ронять страницу
        rows, grand = [], {}

    out = []
    for cat in rows:
        # KAT-1: одна цель — страница категории (ветвление лендинг/фильтр умерло).
        url = _reverse_args("storefront-category", cat.slug)
        if not url:
            continue
        out.append(
            {
                "label": cat.get_i18n("name"),
                "slug": cat.slug,
                "url": url,
                "icon": cat.icon or "",
                "image": cat.image_url,
                # MEN-20 (фидбэк «субменю разнообразить, добавить описания»):
                # короткое описание категории под названием плитки. Обрезает
                # шаблон (truncatechars) — здесь данные без вёрстки.
                "desc": cat.get_i18n("description"),
                # FB-23a: 3-й уровень (вид «Mega»/«Spalten») — подкатегории веток.
                "children": [
                    item
                    for item in (_category_item(sub) for sub in grand.get(cat.pk, []))
                    if item["url"]
                ],
            }
        )
    if memo is not None:
        memo[memo_key] = out
    return out


def _combo_children(tenant, category_slug: str):
    """Плитки НАБОРОВ меню для подменю (фидбэк владельца 2026-08-26).

    «Оставить меню картинками по наборам и категориям» — рядом с плитками
    категорий встают сами наборы, чтобы гость видел их прямо из шапки, не
    проваливаясь на отдельную страницу «Menüs & Pakete».

    Берём наборы указанной категории (пусто = все активные). Как и у категорий,
    сюда едут только данные: обрезку описания и вёрстку делает шаблон.
    """
    if not modules.is_module_active(tenant, "catalog"):
        return []
    try:
        from apps.catalog.models import Combo

        qs = Combo.objects.filter(is_active=True, deleted_at__isnull=True)
        if category_slug:
            qs = qs.filter(category__slug=category_slug)
        rows = list(qs.order_by("sort_order", "name")[:_MAX_MENU_CATEGORIES])
    except Exception:  # noqa: BLE001 — узел меню не должен ронять страницу
        rows = []

    out = []
    for combo in rows:
        url = _reverse_args("storefront-combo", combo.pk)
        if not url:
            continue
        images = combo.images or []
        first = images[0] if images else None
        image = first.get("url") if isinstance(first, dict) else (first or "")
        out.append(
            {
                # У набора имя — плоское поле + оверлей переводов (не JSON-поле,
                # как у категории), поэтому `*_localized`, а не `get_i18n`:
                # иначе плитка приходит без подписи (поймано замком).
                "label": combo.name_localized(),
                "url": url,
                "icon": "",
                "image": image or "",
                "desc": combo.description_localized(),
                "children": [],
            }
        )
    return out


def _promo_group_url(tenant, group: str):
    if not group or not modules.is_module_active(tenant, "promotions"):
        return None
    from apps.promotions.models import Promotion

    if not Promotion.objects.filter(Promotion.on_sale_q(), group=group).exists():
        return None
    base = _reverse("storefront-aktionen")
    if not base:
        return None
    from urllib.parse import quote

    return f"{base}?gruppe={quote(group)}"


#: T-8.1: архетипы, чьи лендинги при «Nur Aktionen» скрыты (каталог и корзина).
_AKTIONEN_HIDDEN_ARCHETYPES = frozenset({"catalog", "orders"})


def _hidden_by_profile(tenant, node: dict) -> bool:
    """T-8.1: узел ведёт в каталог/корзину, а у витрины профиль «Nur Aktionen»."""
    from apps.core import storefront_profile

    if not storefront_profile.is_aktionen(tenant):
        return False
    ntype, target = node["type"], node["target"]
    if ntype in ("category", "categories"):
        return True
    if ntype == "archetype":
        return target in _AKTIONEN_HIDDEN_ARCHETYPES
    if ntype == "page":
        return _PAGE_URL_NAMES.get(target) in storefront_profile.CATALOG_URL_NAMES
    return False


#: FB-23a: пункт → конкретная сущность. (модуль, загрузчик) — загрузчик возвращает
#: ссылку на ВИДИМУЮ посетителю запись или None (скрытая/удалённая — пункт гаснет).
def _product_url(target):
    from apps.catalog.models import Product

    obj = Product.objects.filter(pk=target, is_active=True).select_related("category").first()
    return obj.get_absolute_url() if obj else None


def _service_url(target):
    from apps.booking.models import Service

    if not Service.objects.filter(pk=target, is_active=True).exists():
        return None
    return _reverse_args("storefront-service-detail", target)


def _stay_url(target):
    from apps.stays.models import StayUnit

    if not StayUnit.objects.filter(pk=target, is_active=True).exists():
        return None
    return _reverse_args("storefront-unterkunft-unit", target)


def _event_url(target):
    from apps.events.models import Event

    if not Event.objects.filter(pk=target, status=Event.STATUS_PUBLISHED).exists():
        return None
    return _reverse_args("storefront-event", target)


def _tour_url(target):
    from apps.events.models import Tour

    if not Tour.objects.filter(slug=target, is_published=True).exists():
        return None
    return _reverse_args("storefront-tour", target)


def _promotion_url(target):
    from apps.promotions.models import Promotion

    if not Promotion.objects.filter(Promotion.on_sale_q(), pk=target).exists():
        return None
    return _reverse_args("storefront-promotion", target)


def _cpage_url(tenant, slug):
    """M21.6: ссылка на свою страницу — только опубликованную (системный slug ведёт
    на свою системную страницу). Один запрос на рендер меню: карта slug → адрес
    мемоизируется на объекте тенанта (как `_page_has_content`)."""
    from apps.core import content_pages

    memo = getattr(tenant, "_cpage_urls", None)
    if memo is None:
        memo = content_pages.published_urls(tenant)
        try:
            tenant._cpage_urls = memo
        except AttributeError:
            pass
    return memo.get(slug)


_ENTITY_URLS = {
    "product": ("catalog", _product_url),
    "service": ("booking", _service_url),
    "stay": ("stays", _stay_url),
    "event": ("events", _event_url),
    "tour": ("events", _tour_url),
    "promotion": ("promotions", _promotion_url),
    "cpage": (None, None),  # без модуля; ссылку строит _node_url (_cpage_url)
}


def _entity_url(tenant, ntype: str, target: str):
    module, loader = _ENTITY_URLS[ntype]
    if not target or (module and not modules.is_module_active(tenant, module)):
        return None
    try:
        return loader(target)
    except Exception:  # noqa: BLE001 — мусорный pk/удалённая запись не роняют шапку
        return None


def _node_url(tenant, node: dict):
    ntype, target = node["type"], node["target"]
    if _hidden_by_profile(tenant, node):
        return None
    if ntype == "cpage":
        return _cpage_url(tenant, target) if target else None
    if ntype in _ENTITY_URLS:
        return _entity_url(tenant, ntype, target)
    if ntype == "archetype":
        return _archetype_url(tenant, target)
    if ntype == "category":
        return _category_url(tenant, target)
    if ntype == "categories":
        # MEN-15: сам пункт кликабелен, подменю — категории. При заданном
        # target узел означает КОНКРЕТНУЮ ветку, поэтому и ведёт в неё (ревью:
        # раньше «Essen» с подменю своих подкатегорий открывал весь каталог).
        if not modules.is_module_active(tenant, "catalog"):
            return None
        return _category_url(tenant, target) or _reverse("storefront-products")
    if ntype == "promo_group":
        return _promo_group_url(tenant, target)
    if ntype == "action":
        return _action_url(tenant, target)
    if ntype == "page":
        name = _PAGE_URL_NAMES.get(target)
        if not name or not _page_has_content(tenant, target):
            return None
        gate = _PAGE_MODULE_GATES.get(target)
        if gate and not modules.is_module_active(tenant, gate):
            return None
        if target == "finder":
            from apps.core import finder as _finder

            if not _finder.enabled(tenant):
                return None
        if target == "gift" and not _gift_reachable(tenant):
            return None
        if target == "wishlist":
            # SF-4a: страница гейтится ОПЦИЕЙ wishlist, а не только модулем orders —
            # пункт меню при выключенной опции вёл в 404 (находка сверки 2026-08-31).
            from apps.orders import wishlist as _wishlist

            if not _wishlist.enabled(tenant):
                return None
        return _reverse(name)
    if ntype == "url":
        return siteconfig._menu_href(target) or None  # FB-23a: и для старых конфигов
    if ntype == "anchor":
        if not target:
            return None
        return target if target.startswith(("#", "/")) else f"/#{target}"
    # group: своей ссылки нет — родитель выпадающего подменю, держится на детях.
    # Фидбэк 2026-07-30 («кнопка Акция не кликабельная»): если ВСЕ дети —
    # promo_group, у группы есть осмысленная цель — страница всех акций;
    # клик по пункту ведёт туда, hover по-прежнему раскрывает подменю.
    if ntype == "group":
        kids = node.get("children") or []
        if kids and all(k.get("type") == "promo_group" for k in kids):
            return (
                _reverse("storefront-aktionen") if tenant.is_module_active("promotions") else None
            )
    return None


# Якоря перевода: стандартные подписи меню приходят из ДАННЫХ (site_config/демо-
# киты), а не из gettext-литералов, поэтому makemessages их не извлечёт. Перечисляем
# их здесь gettext_lazy, чтобы msgid'ы жили в каталогах и переводились на язык
# витрины через фолбэк _node_label. (Кастомные подписи владельца — не msgid'ы,
# gettext вернёт их без изменений.)
_MENU_LABEL_ANCHORS = (
    _("Start"),
    _("Galerie"),
    _("Zimmer & Preise"),
    _("Bewertungen"),
    _("Hausordnung"),
    _("FAQ"),
    _("Über uns"),
    _("Kontakt"),
    _("Jetzt buchen"),
    _("Buchen"),
    _("Zimmer"),
    _("Speisekarte"),
    _("Angebote"),
    _("Termine"),
    _("Leistungen"),
    _("Anfahrt"),
    # SF-4a: пункт Merkzettel в нижнем меню кита aktionsmarkt.
    _("Merkliste"),
    # ST-8: подписи новых страниц (галерея/отзывы/команда) в демо-меню.
    _("Unser Team"),
    _("Meister"),
    _("Referenzen"),
    # 2026-08-06 (аудит демо): 23 подписи демо-меню не были объявлены здесь и
    # потому оставались немецкими на всех языках витрины.
    _("Damen"),
    _("Herren"),
    _("Accessoires"),
    _("Shop"),
    _("Catering"),
    _("Retreats"),
    _("Touren"),
    _("Events & Ausflüge"),
    _("Wellness & Extras"),
    _("Treue & Aktionen"),
    _("Einzelsitzung"),
    _("Sitzung"),
    _("Lehrer"),
    _("Teile"),
    _("Partyservice"),
    _("Party"),
    _("Korb"),
    _("Vorbestellung"),
    _("Wochenangebote"),
    _("Hausmacher-Wochen"),
    _("Dauertiefpreis"),
    # FB-34.50.5: меню демо «Preisliste»
    _("Preise"),
    _("Stempelkarte"),
    _("Pflegeprodukte"),
    _("Anti-Food-Waste"),
    _("Räumung"),
    # Аудит 2026-08-06: размещение ретрита в меню (номера/места в общей комнате).
    _("Unterkunft"),
    # MEN-20: наборы меню — ручной ребёнок подменю «Speisekarte» кита catering.
    _("Menüs & Pakete"),
    # Catering-Welle 2026-08-25: подменю «Catering» у pranasy (Speisekarte /
    # Menüs & Pakete / Anfrage) — якорь держит msgid при makemessages.
    _("Anfrage"),
    # Фидбэк 2026-08-26: «наша работа» — галерея работ в подменю кейтеринга.
    _("Unsere Arbeit"),
)


#: FB-30.14: подписи функций для редактора меню (реестр целей — siteconfig.MENU_ACTIONS).
ACTION_LABELS = {
    "menu": _("Menü der Website öffnen"),
    "search": _("Suche"),
    "cart": _("Warenkorb"),
    "deals": _("Angebote"),
    "call": _("Anrufen"),
    "account": _("Kundenkonto"),
}


def _action_url(tenant, target: str) -> str | None:
    """FB-30.14: адрес пункта-функции. «menu» — якорь мобильного меню шапки (кнопка на
    витрине его открывает); остальные — существующие страницы с гейтами модулей; функция,
    которой у бизнеса нет (нет корзины, телефона, акций), — пункт не показывается."""
    if target == "menu":
        return "#sf-nav-mobile"
    if target == "search":
        from apps.core.context import _SEARCH_ROUTES, _primary_search_module

        module = _primary_search_module(tenant) or "catalog"
        route = _SEARCH_ROUTES.get(module)
        if not route or not modules.is_module_active(tenant, module):
            return None
        return _reverse(route)
    if target == "cart":
        return _reverse("storefront-cart") if modules.is_module_active(tenant, "orders") else None
    if target == "deals":
        if not modules.is_module_active(tenant, "promotions"):
            return None
        return _reverse("storefront-aktionen") or "/#aktionen"
    if target == "account":
        if not modules.is_module_active(tenant, "customer_account"):
            return None
        return _reverse("account-home")
    if target == "call":
        import re

        phone = re.sub(r"[^\d+]", "", getattr(tenant, "public_phone", "") or "")
        return f"tel:{phone}" if phone else None
    return None


def _node_label(node: dict) -> str:
    """Подпись узла на текущей локали (i18n): явный `label_i18n[locale]` →
    иначе gettext базовой подписи. Стандартные пункты («Kontakt», «Galerie»,
    «Jetzt buchen» …) — msgid'ы хрома и переводятся на язык витрины; кастомные
    подписи владельца не являются msgid'ами → gettext вернёт их без изменений."""
    from django.utils.translation import get_language, gettext

    li18n = node.get("label_i18n") or {}
    explicit = li18n.get(get_language() or "de")
    return explicit or gettext(node["label"])


def _resolve(tenant, node: dict, depth: int = 1, *, actions: bool = False, panel: bool = False):
    if not node.get("enabled", True):
        return None
    # FB-30.14 (ревью): пункт-функция живёт только в нижней панели — в шапке и подвале
    # «открыть меню» вело бы в само меню; узел из импорта/правки конфига там пропускаем.
    if node.get("type") == "action" and not actions:
        return None
    children = [
        c
        for c in (_resolve(tenant, k, depth + 1, panel=panel) for k in node.get("children", []))
        if c
    ]
    # FB-23a: авто-подкатегории — у узла «Kategorien» всегда, у пункта-категории по
    # переключателю `auto`; 3-й уровень, только если до него хватает глубины.
    # 3-й уровень авто-категорий нужен только панелям «Mega»/«Spalten» — прочим меню
    # лишний запрос на каждую страницу ни к чему.
    nested = depth == 1 and node.get("layout") in NESTED_LAYOUTS
    if node["type"] == "category" and node.get("auto") and depth < siteconfig._MENU_MAX_DEPTH:
        children = children + _category_children(tenant, node["target"], nested)
    if node["type"] == "categories":
        # MEN-15: дети собираются из живых категорий (владелец список не ведёт).
        # Ручные дети, если их положили, остаются впереди авто-списка.
        children = children + _category_children(tenant, node["target"], nested)
        # Фидбэк 2026-08-26: у гастро в то же подменю едут наборы меню —
        # «картинками по наборам и категориям».
        if node.get("with_combos"):
            children = children + _combo_children(tenant, node["target"])
    # FB-34.3: в панели раздел «Sortiment» без своих подпунктов показывает живые категории.
    if (
        panel
        and not children
        and (node["type"], node.get("target")) == ("archetype", "catalog")
        and not _hidden_by_profile(tenant, node)
    ):
        children = _category_children(tenant, "")
    url = _node_url(tenant, node)
    if url is None and not children:
        return None
    out = {
        "label": _node_label(node),
        "url": url,
        "icon": node.get("icon", ""),
        "children": children,
        # MEN-15: подсказка рендеру — рисовать подменю плитками с фото. Считаем
        # здесь, а не в шаблоне: у категории без фото плитка выродится в серый
        # прямоугольник, поэтому сетку включаем только если фото ЕСТЬ.
        "has_images": any(c.get("image") for c in children),
    }
    # FB-23a: своё фото/подпись пункта (у авто-категорий они приходят из каталога).
    if node.get("image"):
        out["image"] = node["image"]
    if node.get("desc"):
        from django.utils.translation import get_language

        out["desc"] = (node.get("desc_i18n") or {}).get(get_language() or "de") or node["desc"]
    if node["type"] == "action":
        out["action"] = node["target"]
    if panel:
        out["kind"] = node["type"]
        if node["type"] == "category":
            out["slug"] = node["target"]
    if depth == 1:
        out["layout"] = node.get("layout") or ("tiles" if out["has_images"] else "list")
    return out


def _menus_of(tenant, cfg=None) -> dict:
    """STU-12c: дерево меню из ПЕРЕДАННОГО нормализованного конфига (черновик
    превью `?preview=1`), иначе — из сохранённого. Раньше шапка витрины читала только
    сохранённый конфиг, и правки стиля/пунктов в Студии были видны лишь после Save."""
    if isinstance(cfg, dict) and isinstance(cfg.get("menus"), dict):
        return cfg["menus"]
    return siteconfig.normalize(tenant.site_config)["menus"]


def resolve_menu(tenant, side: str, cfg=None, *, panel: bool = False) -> list[dict]:
    """Готовое дерево пунктов для стороны меню ('top' | 'bottom'); `panel` — для вида
    шапки «Menü-Knopf»: с числами товаров у категорий."""
    side_cfg = _menus_of(tenant, cfg).get(side, {})
    items = side_cfg.get("items", [])
    if side == "top" and _derived_home_is_duplicate(tenant, cfg):
        items = [n for n in items if (n.get("type"), n.get("target")) not in LITE_DERIVED_SKIP]
    out = [
        r for r in (_resolve(tenant, n, actions=side == "bottom", panel=panel) for n in items) if r
    ]
    return _with_counts(tenant, out) if panel else out


#: FB-34.3: разделов в строке рядом с кнопкой (инструкция владельца: 4–6), остальные — в панели.
PANEL_ROW_MAX = 6


def _with_counts(tenant, items: list[dict]) -> list[dict]:
    """Число товаров у каждой категории дерева — двумя запросами на всё меню. Узлы копируем:
    дети категорий лежат в мемо тенанта."""
    from apps.catalog.wegweiser import branch_counts

    def _has(nodes):
        return any(n.get("slug") or _has(n["children"]) for n in nodes)

    if not _has(items):
        return items
    # Мемо — на тенанте запроса, как у категорий: меню рисуется и в вложенных рендерах.
    counts = getattr(tenant, "_menu_counts_memo", None)
    if counts is None:
        counts = tenant._menu_counts_memo = branch_counts()

    def _copy(node):
        out = {**node, "children": [_copy(c) for c in node["children"]]}
        if node.get("slug"):
            out["count"] = counts.get(node["slug"], 0)
        return out

    return [_copy(n) for n in items]


def with_goods(tenant, items: list[dict]) -> list[dict]:
    """FB-34 («Lookbook»): пункту-категории без подразделов — два его товара (`goods`).
    Мемо — на тенанте запроса; сбой меню не роняет — раздел остаётся ссылкой."""
    import logging

    from django.db import DatabaseError, transaction

    from apps.catalog.wegweiser import menu_goods

    slugs = [n["slug"] for n in items if n.get("slug") and not n["children"]]
    if not slugs:
        return items
    goods = getattr(tenant, "_menu_goods_memo", None)
    if goods is None:
        try:
            with transaction.atomic():
                goods = menu_goods(slugs)
        except DatabaseError:
            logging.getLogger(__name__).warning("menu: товары разделов не собрались", exc_info=True)
            goods = {}
        tenant._menu_goods_memo = goods
    return [{**n, "goods": goods.get(n.get("slug")) or []} for n in items]


def with_photos(tenant, items: list[dict]) -> list[dict]:
    """FB-34 («Hofladen»): разделу-категории — её фото. Сбой меню не роняет."""
    from apps.catalog.bargains import quietly
    from apps.catalog.models import Category

    slugs = [n["slug"] for n in items if n.get("slug") and not n.get("image")]
    if not slugs:
        return items
    photos = tenant.__dict__.setdefault("_menu_photo_memo", {})
    missing = [s for s in slugs if s not in photos]
    if missing:
        rows = quietly(lambda: list(Category.objects.filter(slug__in=missing)), [])
        photos.update({**dict.fromkeys(missing, ""), **{c.slug: c.image_url for c in rows}})
    return [{**n, "image": n.get("image") or photos.get(n.get("slug")) or ""} for n in items]


def with_advice(tenant, items: list[dict]) -> list[dict]:
    """FB-34 («Berater»): разделу-категории — вкусы и выбор из его товаров (`advisor.menu_groups`);
    такому разделу товары в панели не нужны. Сбой меню не роняет."""
    from apps.catalog.advisor import menu_groups
    from apps.catalog.bargains import quietly

    slugs = [n["slug"] for n in items if n.get("slug") and not n["children"]]
    if not slugs:
        return items
    groups = tenant.__dict__.get("_menu_advice_memo")
    if groups is None:
        groups = tenant._menu_advice_memo = quietly(menu_groups, {}, tenant, slugs)
    return [{**n, "groups": groups.get(n.get("slug")) or []} for n in items]


def with_low_prices(tenant, items: list[dict], *, prices: bool = True) -> list[dict]:
    """FB-34 («Outlet»): разделу — низшая цена к оплате («ab 5,90 €») вместо числа и его фото.

    `prices=False` — витрина без заказов, где владелец скрыл цены: остаётся только фото."""
    from apps.catalog.bargains import menu_extras, quietly

    if not any(n.get("slug") for n in items):
        return items
    extras = getattr(tenant, "_menu_low_memo", None)
    if extras is None:
        extras = tenant._menu_low_memo = quietly(menu_extras, {})
    out = []
    for node in items:
        extra = extras.get(node.get("slug")) or {}
        image = node.get("image") or extra.get("image") or ""
        low = extra.get("low_price") if prices else None
        out.append({**node, "low_price": low, "image": image})
    return out


def mark_current(items: list[dict], full_path: str) -> list[dict]:
    """Раздел, в котором находится страница `full_path` (`request.get_full_path()`): "page" — она
    сама, "true" — внутри него. Якорь (`/#faq`) разделом не бывает, адрес с `?` — только целиком.

    Побеждает самый точный адрес: на `/sortiment/licht/` это «Licht», а не «Sortiment»."""

    path = full_path.split("?")[0]

    def _own(node):
        url = node.get("url") or ""
        if "#" in url:
            return 0
        inside = len(url) > 1 and "?" not in url and path.startswith(url.rstrip("/") + "/")
        return len(url) if url in (path, full_path) or inside else 0

    def _score(node):
        return max([_own(node), *(_score(c) for c in node["children"])])

    scores = [_score(i) for i in items]
    best = max(scores, default=0)
    # поровну (раздел и чужой подпункт с тем же адресом) — текущий тот, чей адрес свой
    own = [i for i, n in enumerate(items) if best and _own(n) == best]
    at = own[0] if own else (scores.index(best) if best else -1)
    return [
        {
            **n,
            "current": ("page" if n.get("url") in (path, full_path) else "true") if i == at else "",
        }
        for i, n in enumerate(items)
    ]


#: FB-34 D1: у вида `shop` строка разделов во всю ширину — лишнее прячет скрипт панели.
SHOP_ROW_MAX = 10


def is_category_menu(items: list[dict]) -> bool:
    """Меню состоит в основном из категорий — кнопка зовётся «Kategorien», а не «Menü»."""
    n = sum(1 for i in items if i.get("kind") == "category")
    return n >= 3 and n * 2 > len(items)


def panel_row(items: list[dict], limit: int = PANEL_ROW_MAX) -> list[dict]:
    """Строка разделов: первые `limit`; текущий раздел в ней всегда."""
    row = items[:limit]
    current = next((i for i in items if i.get("current")), None)
    if current is not None and current not in row:
        row = [*row[:-1], current]
    return row


#: Пункты автоменю, которых нет в шапке лёгкой витрины (своё меню владелец не собирал):
#: «Angebote» → главная — дубль логотипа и «Aktionen» (T-8.32a); «Angebot anfordern»
#: (заявка) и «Eine Frage stellen» (чат) — вход в них уже есть у самой акции и в
#: плавающей кнопке чата, в шапке они спорили с акциями (фидбэк владельца 2026-10-23).
LITE_DERIVED_SKIP = frozenset({("page", "home"), ("archetype", "jobs"), ("archetype", "inbox")})


def _derived_home_is_duplicate(tenant, cfg) -> bool:
    """T-8.32a: шапка лёгкой витрины, выведенная из легаси-nav (своего меню владелец не
    собирал), без лишних пунктов (`LITE_DERIVED_SKIP`).
    Меню, собранное владельцем, не трогаем — там «Start» мог быть поставлен осознанно."""
    from apps.core import packages

    if not packages.package_of(tenant).lite:
        return False
    # Только сырой конфиг: normalize ВСЕГДА кладёт `menus` (выводя их из nav),
    # поэтому по переданному cfg «собрал ли владелец меню» не определить.
    raw = getattr(tenant, "site_config", None)
    if not (isinstance(raw, dict) and isinstance(raw.get("menus"), dict)):
        return True
    # Мастер, дизайн и регистрация сохраняют конфиг через normalize — в `menus` при
    # этом ложится то же автоменю. Меню «собрано владельцем», только если его пункты
    # отличаются от выведенных из nav (фидбэк 2026-10-23: бизнес из бота).
    # Сравниваем СТРУКТУРУ (тип, цель, вкл.), не подписи: подпись автоменю пишется на
    # языке момента сохранения.
    memo = getattr(tenant, "_sa_lite_menu_derived", None)
    if memo is not None and memo[0] is raw:  # меню рисуется несколько раз за запрос
        return memo[1]
    normalized = siteconfig.normalize(raw)
    derived = siteconfig._normalize_menus(None, normalized["nav"])["top"]["items"]
    result = _shape(normalized["menus"]["top"]["items"]) == _shape(derived)
    try:
        tenant._sa_lite_menu_derived = (raw, result)
    except AttributeError:
        pass
    return result


def _shape(items) -> list:
    return [
        (n.get("type"), n.get("target"), n.get("enabled", True), _shape(n.get("children") or []))
        for n in items
    ]


def top_meta(tenant, cfg=None) -> tuple[str, bool]:
    """(style, sticky) верхнего меню."""
    top = _menus_of(tenant, cfg)["top"]
    return top["style"], top["sticky"]


def bottom_enabled(tenant, cfg=None) -> bool:
    return _menus_of(tenant, cfg)["bottom"]["enabled"]


def resolve_footer(tenant, cfg=None) -> list[dict]:
    """FB-23d: колонки подвала [{label, items:[{label,url,icon}]}]; [] — колонок нет
    (подвал прежний). Ссылки резолвятся теми же правилами, что шапка; колонка без
    живых ссылок выпадает."""
    from django.utils.translation import get_language

    out = []
    for col in (_menus_of(tenant, cfg).get("footer") or {}).get("columns", []):
        items = [
            r
            for r in (_resolve(tenant, n, siteconfig._MENU_MAX_DEPTH) for n in col["items"])
            if r and r["url"]
        ]
        if not items:
            continue
        label = (col.get("label_i18n") or {}).get(get_language() or "de") or col["label"]
        out.append({"label": label, "items": items})
    return out


def target_sets(tenant) -> dict:
    """STU-16d: доступные цели пунктов меню — ОДИН источник для экрана
    «Menü-Generator» и для селекта цели в панели Студии.

    Возврат: {archetypes, categories, category_parents, pages, promo_groups} —
    каждая запись `{value, label}`. Код перенесён из `menu_builder_view` без
    изменений поведения (комментарии-уроки сохранены).
    """
    archetype_targets = [
        {"value": s.key, "label": s.storefront_label or s.label_de}
        for s in modules.active_modules(tenant)
        if s.storefront_landing
    ]
    category_targets = []
    parent_targets = []
    if modules.is_module_active(tenant, "catalog"):
        from apps.catalog.models import Category

        # MEN-15: подпись — локализованное имя. Раньше в селект уезжал сырой
        # JSONField ({'de': 'Buffets'}), поэтому владелец выбирал цель вслепую.
        # Порядок — как в каталоге (sort_order), а не по строке словаря.
        cats = list(Category.objects.filter(is_active=True).order_by("sort_order", "slug"))
        roots = [c for c in cats if c.parent_id is None]
        kids = {}
        for c in cats:
            if c.parent_id is not None:
                kids.setdefault(c.parent_id, []).append(c)
        # Порядок селекта — как в каталоге: корневая, под ней её ветка с
        # отступами по уровню (плоский список вперемешку читался как случайный).
        # Ревью MEN-15: обход обязан покрыть ВСЕ живые категории. Первая версия
        # выводила только корни и их прямых детей — категория 3-го уровня и
        # активный ребёнок ВЫКЛЮЧЕННОГО родителя пропадали из селекта, и Save
        # молча переставлял такой пункт меню на первую опцию (класс W0).
        category_targets = []
        seen = set()

        def _walk(node, depth):
            if node.pk in seen:
                return
            seen.add(node.pk)
            prefix = "— " * depth
            category_targets.append(
                {"value": node.slug, "label": f"{prefix}{node.get_i18n('name')}"}
            )
            for child in kids.get(node.pk, []):
                _walk(child, depth + 1)

        for root in roots:
            _walk(root, 0)
        for cat in cats:  # осиротевшие ветки (родитель выключен/удалён) — в конце
            _walk(cat, 0)
        # Цели для узла «Kategorien»: пусто = корневые, иначе подкатегории этой.
        parent_targets = [
            {"value": "", "label": str(_("Alle Hauptkategorien"))},
        ] + [{"value": c.slug, "label": c.get_i18n("name")} for c in roots]
    # Аудит 2026-08-07: список был захардкожен как {home, about}, поэтому узел с
    # любой другой целью (Galerie/Bewertungen/Team/Treue/…) не находил себя в
    # селекте, браузер выбирал первый пункт, и после Save пункт вёл на главную.
    # Источник — реестр страниц меню: новая страница появляется здесь сама.
    page_targets = page_target_choices()
    if not _offers_works(tenant):
        page_targets = [p for p in page_targets if p["value"] != "works"]
    promo_group_targets = []
    if modules.is_module_active(tenant, "promotions"):
        from apps.promotions.models import Promotion

        groups = (
            Promotion.objects.filter(Promotion.on_sale_q())
            .exclude(group="")
            .values_list("group", flat=True)
            .distinct()
        )
        promo_group_targets = [{"value": g, "label": g} for g in sorted(set(groups))]
    return {
        # FB-30.14: функции нижней панели (вид пункта «Funktion»)
        "actions": [{"value": k, "label": str(v)} for k, v in ACTION_LABELS.items()],
        "archetypes": archetype_targets,
        "categories": category_targets,
        "category_parents": parent_targets,
        "pages": page_targets,
        "promo_groups": promo_group_targets,
        **_entity_targets(tenant),
    }


#: FB-23a: сколько записей одного вида в выборе цели (товаров бывает тысячи —
#: в редакторе FB-23c у товара будет поиск, селекту хватает первых).
_ENTITY_TARGET_LIMIT = 200


def _entity_targets(tenant) -> dict:
    """FB-23a: цели «конкретная запись» — только включённых модулей и видимые."""
    out = {
        key: []
        for key in (
            "products",
            "services",
            "stays",
            "events",
            "tours",
            "promotions",
            "content_pages",
        )
    }

    def _add(key, module, rows, label):
        if module and not modules.is_module_active(tenant, module):
            return
        try:
            out[key] = [
                {"value": value, "label": text}
                for value, text in ((v, label(o)) for v, o in rows())
                if text
            ][:_ENTITY_TARGET_LIMIT]
        except Exception:  # noqa: BLE001 — редактор меню не роняется из-за одной модели
            out[key] = []

    from apps.booking.models import Service
    from apps.catalog.models import Product
    from apps.core.models import ContentPage
    from apps.events.models import Event, Tour
    from apps.promotions.models import Promotion
    from apps.stays.models import StayUnit

    lim = _ENTITY_TARGET_LIMIT
    _add(
        "products",
        "catalog",
        lambda: ((str(o.pk), o) for o in Product.objects.filter(is_active=True)[:lim]),
        lambda o: o.get_i18n("name"),
    )
    _add(
        "services",
        "booking",
        lambda: ((str(o.pk), o) for o in Service.objects.filter(is_active=True)[:lim]),
        lambda o: o.name_localized(),
    )
    _add(
        "stays",
        "stays",
        lambda: ((str(o.pk), o) for o in StayUnit.objects.filter(is_active=True)[:lim]),
        lambda o: o.name_localized(),
    )
    _add(
        "events",
        "events",
        lambda: (
            (str(o.pk), o)
            for o in Event.objects.filter(status=Event.STATUS_PUBLISHED).order_by("-starts_at")[
                :lim
            ]
        ),
        lambda o: o.title_text,
    )
    _add(
        "tours",
        "events",
        lambda: ((o.slug, o) for o in Tour.objects.filter(is_published=True)[:lim]),
        lambda o: o.title_text,
    )
    _add(
        "promotions",
        "promotions",
        lambda: ((str(o.pk), o) for o in Promotion.objects.filter(Promotion.on_sale_q())[:lim]),
        lambda o: o.title_text,
    )
    _add(
        "content_pages",
        None,
        lambda: ((o.slug, o) for o in ContentPage.objects.filter(is_published=True)[:lim]),
        lambda o: o.title_localized(),
    )
    return out


def target_options(tenant) -> list[dict]:
    """Плоский список целей для ОДНОГО селекта: [{group, value, label, available}].

    `value` = "<type>:<target>" — ровно пара, которую кладёт в узел редактор
    Студии. Узел «categories» (авто-подменю живых категорий) тоже здесь: без
    него добавить в шапку выпадающий список категорий из Студии было нельзя.

    `available=False` значит, что ИМЕННО СЕЙЧАС витрина такой пункт покажет не
    сможет (страница пуста — гейт ST-8, модуль выключен): проверяем тем же
    `_resolve`, что рисует меню, и такую цель селект показывает выключенной с
    пометкой. Молча прятать нельзя (цель не найти), молча предлагать — тоже:
    ровно так и появлялся пункт, который «добавил, а ничего не произошло».
    """
    sets = target_sets(tenant)
    groups = (
        (_("Seiten"), "page", sets["pages"]),
        (_("Bereiche"), "archetype", sets["archetypes"]),
        (_("Kategorien"), "category", sets["categories"]),
        (_("Aktionsgruppen"), "promo_group", sets["promo_groups"]),
        # FB-23a: конкретные записи
        (_("Produkte"), "product", sets["products"]),
        (_("Leistungen"), "service", sets["services"]),
        (_("Zimmer"), "stay", sets["stays"]),
        (_("Veranstaltungen"), "event", sets["events"]),
        (_("Touren"), "tour", sets["tours"]),
        (_("Aktionen"), "promotion", sets["promotions"]),
        (_("Eigene Seiten"), "cpage", sets["content_pages"]),
    )
    pairs = []
    for label, ntype, items in groups:
        for item in items:
            pairs.append((str(label), ntype, item))
        # Узел «Kategorien» кладём ВНУТРЬ своей группы: `regroup` в шаблоне режет
        # список по соседству, и запись в конце открыла бы второй optgroup с тем
        # же именем.
        if ntype == "category" and items:
            pairs.append(
                (str(label), "categories", {"value": "", "label": str(_("Alle Kategorien"))})
            )
    out: list[dict] = []
    for group, ntype, item in pairs:
        node = {
            "label": item["label"],
            "type": ntype,
            "target": item["value"],
            "enabled": True,
            "children": [],
        }
        # FB-23a: записи уже отобраны видимыми (_entity_targets) — без запроса на
        # каждую из сотни товаров.
        available = ntype in _ENTITY_URLS or _resolve(tenant, node) is not None
        out.append(
            {
                "group": group,
                "value": f"{ntype}:{item['value']}",
                "label": item["label"],
                "available": available,
            }
        )
    return out


def link_targets(tenant, limit: int = 300) -> list[dict]:
    """M21.11 P5: цели «📄 Link zu einer Seite» редактора страниц — те же записи, что
    у меню, но готовой ссылкой: [{group, label, url}]. Только то, что витрина сейчас
    откроет (адрес строит тот же `_node_url`, что рисует меню). «Alle Kategorien» —
    узел меню, а не страница, поэтому здесь его нет."""
    out: list[dict] = []
    for opt in target_options(tenant):
        if not opt["available"]:
            continue
        ntype, _sep, target = opt["value"].partition(":")
        if ntype == "categories":
            continue
        node = {"type": ntype, "target": target, "label": opt["label"], "children": []}
        try:
            url = _node_url(tenant, node)
        except Exception:  # noqa: BLE001 — одна битая цель не роняет форму
            url = None
        if url and url.startswith("/") and not url.startswith("//"):
            out.append({"group": opt["group"], "label": opt["label"], "url": url})
        if len(out) >= limit:
            break
    return out
