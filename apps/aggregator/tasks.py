"""Материализация AggregatorListing из акций (кросс-схемно, идемпотентно).

Агрегатор — SHARED (public). Акции — в TENANT-схемах. Задача читает акцию в её
schema_context, снимает плоский снимок карточки, затем upsert/удаляет листинг в
public. Дёргается хуком PromotionSM на переходах (active → upsert; ended/paused/
archived → remove). Резистентна к отсутствию акции/тенанта (просто удаляет листинг).
"""

import logging
from decimal import Decimal

from celery import shared_task
from django.conf import settings
from django_tenants.utils import schema_context

from apps.billing import featured_terms
from apps.core.jobs import idempotent_task

logger = logging.getLogger(__name__)

# = AggregatorListing.AVAILABILITY_SOLD_OUT (модель импортируется в задачах лениво).
AVAILABILITY_SOLD_OUT = "sold_out"


# 2026-11-09 (фидбэк владельца «описание не попадает в портал»): описание предложения
# копируется ПОЛНОСТЬЮ на всех языках (было — первые 300 знаков и у номеров/событий только
# немецкий). Разметка rich-text (SR-3) снимается: портал выводит текст как текст.
# Потолок — защита индекса поиска и фида от «простыни», а не обрезка обычного описания.
TEASER_MAX = 2000


def _plain(text) -> str:
    from apps.core.richtext import to_plain

    text = to_plain(text)
    if len(text) > TEASER_MAX:
        cut = text[:TEASER_MAX]
        text = (cut.rsplit(" ", 1)[0] if " " in cut[-80:] else cut).rstrip() + " …"
    return text


def _description_i18n(value) -> dict:
    """{язык: текст} для каталога города: все языки, без HTML, до TEASER_MAX."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for code, text in value.items():
        clean = _plain(text)
        if clean:
            out[code] = clean
    return out


# В2/В4: поля, которые пишет КАЖДЫЙ построитель снимка. `_upsert_listing` сравнивает только
# ключи из `defaults` — поле, забытое в одном виде, у этого вида никогда не обновится.
def _neutral_v2v4() -> dict:
    return {"price_condition": {}, "item_condition": "", "item_condition_note": {}, "brand": ""}


def _brand(product) -> str:
    """T-8.10d D-1a: марка товара для снимка (схлопнутые пробелы, ≤ 120)."""
    if product is None:
        return ""
    from .search import clean_brand

    return clean_brand(getattr(product, "brand", "") or "", limit=120)


def _item_condition(product) -> dict:
    """В4: состояние товара и примечание {locale: text} для снимка (пусто — не указано)."""
    code = (getattr(product, "condition", "") or "") if product is not None else ""
    if not code:
        return {"item_condition": "", "item_condition_note": {}}
    note = {}
    base = (product.condition_note or "").strip()
    if base:
        note[settings.LANGUAGE_CODE] = base[:255]
    overlay = product.condition_note_i18n if isinstance(product.condition_note_i18n, dict) else {}
    known = {code for code, _name in settings.LANGUAGES}  # мусорные ключи в снимок не идут
    for loc, text in sorted(overlay.items()):
        text = str(text or "").strip()
        if loc in known and loc != settings.LANGUAGE_CODE and text:
            note[loc] = text[:255]
    return {"item_condition": code, "item_condition_note": note}


def _price_condition(promo, mystery: bool) -> dict:
    """В2: снимок условия цены; у mystery пусто — подпись раскрыла бы скидку."""
    cond = None if mystery else promo.price_condition
    if not cond:
        return {}
    percent = int(promo.discount_percent) if promo.discount_percent else None
    return {**cond, "percent": percent}


def _scheme() -> str:
    return "http" if getattr(settings, "DEBUG", False) else "https"


def _snapshot(promotion_id, tenant=None):
    """Снимок карточки акции в ТЕКУЩЕЙ (tenant) схеме → dict или None."""
    from apps.promotions import response
    from apps.promotions.models import Promotion

    promo = Promotion.objects.filter(id=promotion_id).first()
    if promo is None:
        return None
    # T-8.8 (прецедент SF-1.4 на витрине): mystery прячет цену до раскрытия — в снимок
    # каталога города она не попадает вовсе, иначе карточка портала, страница
    # предложения, JSON-LD и открытый фид выдавали бы «секрет» всем агентам.
    mystery = getattr(promo, "discount_style", "") == "mystery"
    return {
        "status": promo.status,
        "title": promo.title or {},
        "teaser": _description_i18n(promo.description),
        "image": promo.primary_image or {},
        "currency": promo.currency,
        # SF-7: цена сравнения — только если снижение законно объявить (§11 PAngV).
        "old_price": None if mystery or not promo.has_discount else promo.old_price,
        "new_price": None if mystery else promo.new_price,
        "discount_percent": None if mystery else promo.discount_percent_display,
        # SF-8a: референс зачёркнутой цены (lowest30 при известной истории; mystery — нет).
        "price_reference": "" if mystery or not promo.has_discount else promo.price_reference,
        "starts_at": promo.starts_at,
        "ends_at": promo.ends_at,
        "is_surprise": promo.is_surprise,
        # T-8.26 п.3: распроданность лимита — честно и у mystery (скрыта цена, не остаток).
        "availability": AVAILABILITY_SOLD_OUT if promo.is_sold_out else "",
        # PH-9: отклик (та же функция, что кнопка на странице акции) и остаток лимита.
        "action": _safe_response(response, promo, tenant),
        "remaining": promo.available_quantity
        if promo.available_quantity is not None and promo.available_quantity > 0
        else None,
        # T-8.13a: категория/признаки каталога города + диеты товара-цели (данные
        # товара — честный источник «vegan/bio», подсказка их не выдумывает).
        "city_category": promo.city_category or "",
        "city_tags": list(promo.city_tags or []),
        "product_diets": list(getattr(promo.product, "diets", None) or [])
        if promo.product_id
        else [],
        # T-8.13b: своя категория товара-цели, сопоставленная с категорией города.
        "product_city_category": _product_city_category(promo),
        "price_condition": _price_condition(promo, mystery),
        # mystery/surprise прячут товар — его состояние и примечание («Dyson, Akku defekt»)
        # раскрыли бы его (ревью В2/В4-1).
        **_item_condition(
            promo.product if promo.product_id and not (mystery or promo.is_surprise) else None
        ),
        # T-8.10d: марка товара-цели — по тому же правилу, что состояние товара.
        "brand": _brand(
            promo.product if promo.product_id and not (mystery or promo.is_surprise) else None
        ),
    }


def _safe_response(response, promo, tenant) -> str:
    try:
        return response.response_for(promo, tenant) or ""
    except Exception:  # noqa: BLE001 — без отклика карточка нейтральна, синк не падает
        logger.warning("aggregator: response_for failed", exc_info=True)
        return ""


def _product_city_category(promo) -> str:
    if not promo.product_id or not getattr(promo.product, "category_id", None):
        return ""
    from apps.catalog import city

    return city.resolve(promo.product.category)


# DCC Р-3: номера в каталоге города — только категории размещения (НЕ весь раздел
# «Reisen & Übernachten»: тур-оператор с койками не должен класть номера в «Touren»).
_ACCOMMODATION_CATEGORIES = ("hotels", "ferienwohnungen")


def _city_fields(kind: str, tenant, snap: dict | None = None) -> dict:
    """T-8.13a: единая категория и признаки каталога города для листинга.

    Акция — своя категория → категория её товара (T-8.13b) → категория бизнеса
    (T-8.22) → подсказка по типу;
    номер — Ferienwohnungen у такого бизнеса, иначе Hotels & Pensionen;
    событие — по теме; меню — Catering. Признаки — из данных (свои/диеты/тема).
    """
    from apps.core import city_categories as cc

    snap = snap or {}
    # T-8.22: своя основная категория бизнеса сильнее подсказки по типу.
    by_type = cc.normalize_category(getattr(tenant, "city_category", "")) or (
        cc.suggest_for_business_type(getattr(tenant, "business_type", ""))
    )
    if kind == "promotion":
        cat = (
            cc.normalize_category(snap.get("city_category"))
            or cc.normalize_category(snap.get("product_city_category"))
            or by_type
        )
        tags = cc.normalize_tags([*snap.get("city_tags", []), *snap.get("product_diets", [])])
    elif kind == "stay":
        # DCC Р-3: категория номера — Ferienwohnungen, если это основная категория
        # бизнеса, иначе Hotels & Pensionen.
        cat = by_type if by_type in _ACCOMMODATION_CATEGORIES else "hotels"
        tags = []
    elif kind in ("event", "tour"):
        theme = snap.get("category") or ""
        default = "touren" if kind == "tour" else "events"
        cat = cc.BY_EVENT_THEME.get(theme, default)
        tags = cc.normalize_tags([theme])
    elif kind == "product":
        # T-8.11: своя категория товара (сопоставление T-8.13b) → тип бизнеса.
        cat = cc.normalize_category(snap.get("city_category")) or by_type
        tags = cc.normalize_tags(snap.get("diets", []))
    elif kind in ("service", "business"):
        cat, tags = by_type, []
    else:  # menu
        cat, tags = "catering", cc.normalize_tags(snap.get("diets", []))
    # T-8.23e: признаки — только уместные для раздела категории (как в форме).
    return {"city_category": cat, "city_tags": cc.allowed_tags(tags, cat)}


def _event_district(tenant, event_city: str) -> str:
    """Район бизнеса для листинга события — только если событие в городе бизнеса."""
    if event_city and event_city.strip().casefold() != (tenant.city or "").strip().casefold():
        return ""
    return tenant.district or ""


def _logo_image(tenant) -> dict:
    """Карточка stay/event без своего фото — фолбэк на логотип бизнеса (A5/A6).

    Шаблон карточки ждёт FileRef-конверт {"url": ...}; пусто → placeholder.
    """
    return {"url": tenant.logo_url} if getattr(tenant, "logo_url", "") else {}


def _own_image(url: str, tenant) -> dict:
    """PIMG: своё фото номера/события/тура → логотип → баннер витрины.

    Раньше stay/event/tour брали ТОЛЬКО логотип: фото, загруженное к событию, в
    каталог города не попадало, а у бизнеса без логотипа карточка была пустой."""
    if url:
        return {"url": url}
    logo = _logo_image(tenant)
    if logo:
        return logo
    hero = (getattr(tenant, "site_config", None) or {}).get("hero_image") or ""
    return {"url": hero} if hero else {}


def _fulfilment(tenant) -> list[str] | None:
    """SHP-6: включённые типы способов доставки бизнеса (чтение в его схеме; мемо на
    объекте тенанта — один запрос на проход по всем его листингам).

    Без онлайн-заказов — пусто (корзины нет, «Erhältlich per» не обещаем). Сбой чтения —
    None: ключ не пишется, прежнее значение листинга остаётся (а не затирается пустым)."""
    cached = getattr(tenant, "_agg_fulfilment", None)
    if cached is not None:
        return cached
    try:
        from apps.core.storefront_state import orders_active
        from apps.orders import shipping

        with schema_context(tenant.schema_name):
            if not orders_active(tenant):
                value = []
            else:
                kinds = {m.kind for m in shipping.methods(tenant)}
                value = [k for k in ("pickup", "courier", "carrier") if k in kinds]
    except Exception:  # noqa: BLE001 — каталог города не падает из-за способов доставки
        logger.exception("fulfilment for %s failed", getattr(tenant, "schema_name", "?"))
        return None
    try:
        tenant._agg_fulfilment = value
    except Exception:  # noqa: BLE001
        pass
    return value


def refresh_fulfilment(tenant) -> int:
    """SHP-6: после правки способов доставки — только колонка `fulfilment` листингов
    бизнеса (не поисковый индекс: способы получения не ищутся)."""
    from .models import AggregatorListing

    tenant.__dict__.pop("_agg_fulfilment", None)
    value = _fulfilment(tenant)
    if value is None:
        return 0
    return AggregatorListing.objects.filter(tenant_schema=tenant.schema_name).update(
        fulfilment=value
    )


def _tenant_base_defaults(tenant) -> dict:
    """Денормализованные поля бизнеса, общие для всех видов листинга."""
    fulfilment = _fulfilment(tenant)
    return {
        **({"fulfilment": fulfilment} if fulfilment is not None else {}),
        "tenant_slug": tenant.slug,
        "business_name": tenant.name,
        "business_type": tenant.business_type,
        "city": tenant.city,
        "district": tenant.district or "",  # T-8.17: чипы/страницы районов портала
        "is_demo": bool(getattr(tenant, "is_demo", False)),  # T-8.15
        "latitude": tenant.latitude,  # G8c: гео для карты/«рядом»
        "longitude": tenant.longitude,
    }


def _upsert_listing(key: dict, defaults: dict) -> bool:
    """Единственная точка записи снимка (T-8.26 п.3, database-reviewer).

    Если строка есть и КАЖДОЕ поле уже равно новому значению — не пишем вовсе: иначе
    ночная сверка переписывала бы весь снимок, сдвигая `updated_at` (lastmod sitemap, даты
    фида, порядок «новые») и плодя мёртвые кортежи с перестройкой GIN-индексов поиска.
    34c2: пишет под `featured_terms.show` — стоявшие оплаченные дни идут дальше, а бизнесу,
    закрытому после чтения, листинг не создаётся.
    Возвращает True, если запись создана или изменена."""
    from .models import AggregatorListing

    rows = AggregatorListing.objects.filter(**key)

    def same(obj) -> bool:
        return obj is not None and all(getattr(obj, f) == v for f, v in defaults.items())

    obj = rows.annotate(days_wait=featured_terms.waits()).first()
    if same(obj) and not obj.days_wait:
        return False
    changed = False

    def write():
        nonlocal changed
        # срок мог ждать рядом с листингом, где менять нечего
        row = rows.select_for_update(no_key=True).first()
        if same(row):
            return row
        changed = True
        return AggregatorListing.objects.update_or_create(**key, defaults=defaults)[0]

    obj = featured_terms.show(**key, write=write)
    if obj is None or not changed:
        return False
    # Демо не модерируем (сидинг 79 китов не должен ставить задачи); v1 — только акции.
    if not obj.is_demo and obj.listing_kind == AggregatorListing.KIND_PROMOTION:
        _enqueue_moderation(obj.pk)
    return True


MODERATION_DELAY = 30


def _enqueue_moderation(listing_id) -> None:
    """D2b-1 (T-8.10e): изменённая карточка → проверка правилами после коммита.
    Сбой брокера синк не роняет: пометка — подсказка модератору, не гейт."""
    from django.db import transaction

    def _send():
        try:
            # Пауза + дедуп: серия правок схлопывается в одну проверку свежего состояния.
            moderate_listing.apply_async(
                kwargs={"listing_id": listing_id, "dedupe_key": f"moderate:{listing_id}"},
                countdown=MODERATION_DELAY,
            )
        except Exception:  # noqa: BLE001
            logger.warning("moderation enqueue failed for listing %s", listing_id)

    transaction.on_commit(_send)


# rate_limit: массовая сверка/первый синк ставит тысячи задач — не «лавиной» по таблице.
@idempotent_task(rate_limit="20/s", lock_timeout=MODERATION_DELAY)
def moderate_listing(*, listing_id) -> None:
    """D2b-1: правила «Text-Check» (скоуп каталога) + дубли → очередь `ListingReport`."""
    from . import moderation
    from .models import AggregatorListing

    listing = AggregatorListing.objects.filter(pk=listing_id).first()
    if listing is None:
        return
    try:
        moderation.moderate(listing)
    except Exception:  # noqa: BLE001 — модерация не должна ронять воркер
        logger.exception("moderation failed for listing %s", listing_id)


def _withheld(tenant) -> bool:
    """Бизнес сейчас не может быть в каталоге города (T-8.5 почта / T-8.6 согласие,
    приостановка, выключен) — листинг не пишется, существующий удаляется."""
    from .visibility import listable

    return not listable(tenant)


def promotion_listing_defaults(tenant, snap, promotion_id) -> dict:
    """Поля листинга акции из снимка — общие для синка и превью в кабинете (T-8.31b):
    что показал бы портал, то и видит владелец (mystery, §11, условия — одинаково)."""
    return {
        **_tenant_base_defaults(tenant),
        **_neutral_v2v4(),
        "promo_uuid": promotion_id,
        "title": snap["title"],
        "teaser": snap["teaser"],
        "image": snap["image"],
        "currency": snap["currency"],
        "old_price": snap["old_price"],
        "new_price": snap["new_price"],
        "discount_percent": snap["discount_percent"],
        "price_reference": snap.get("price_reference", ""),
        "starts_at": snap["starts_at"],
        "ends_at": snap["ends_at"],
        "detail_url": f"{_site(tenant)}/p/{promotion_id}/",
        "is_surprise": snap["is_surprise"],
        "availability": snap.get("availability", ""),
        "action": snap.get("action", ""),
        "remaining": snap.get("remaining"),
        "price_condition": snap.get("price_condition", {}),
        "item_condition": snap.get("item_condition", ""),
        "item_condition_note": snap.get("item_condition_note", {}),
        "brand": snap.get("brand", ""),
        **_city_fields("promotion", tenant, snap),
        "is_active": True,
    }


def sync_listing(tenant_schema, promotion_id) -> str:
    """Чистая логика (вызывается из задачи и тестов): upsert/remove листинга."""
    from apps.tenants.models import Tenant

    from .models import AggregatorListing

    tenant = Tenant.objects.filter(schema_name=tenant_schema).first()
    with schema_context(tenant_schema):
        snap = _snapshot(promotion_id, tenant)

    key = {
        "tenant_schema": tenant_schema,
        "listing_kind": AggregatorListing.KIND_PROMOTION,
        "source_ref": str(promotion_id),
    }

    # Нет акции/тенанта или акция неактивна → листинга в агрегаторе быть не должно.
    if snap is None or tenant is None or _withheld(tenant) or snap["status"] != "active":
        featured_terms.drop(AggregatorListing.objects.filter(**key))
        return "removed"

    _upsert_listing(
        key,
        promotion_listing_defaults(tenant, snap, promotion_id),
    )
    return "upserted"


# Замок не дольше «pending» (60 с): после ошибки следующий опрос обязан снова поставить
# задачу, а не упереться в часовой замок (ревью D-2).
@idempotent_task(lock_timeout=60)
def ai_search_suggest(*, phrase, city, lang, key) -> None:
    """T-8.10d D-2: ИИ-подсказка фильтров для фразы поиска (результат — только в кэш)."""
    from . import ai_search

    ai_search.run(phrase, city, lang, key)


@idempotent_task(lock_timeout=60)
def ai_search_expand(*, q, lang, key) -> None:
    """T-8.34d: немецкие поисковые слова для запроса на языке посетителя (только в кэш)."""
    from . import ai_expand

    ai_expand.run(q, lang, key)


@idempotent_task()
def sync_aggregator_listing(*, tenant_schema, promotion_id):
    """Beat/hook: материализовать листинг акции в агрегаторе."""
    return {"result": sync_listing(tenant_schema, promotion_id)}


# --- A5/A6: листинги по датам (размещение/события) ----------------------------


def _stay_snapshot(unit_id):
    """Снимок юнита размещения в ТЕКУЩЕЙ (tenant) схеме → dict или None.

    Листим, только пока юнит активен (is_active). Цена (2026-11-09) — честная
    «ab … / Nacht»: минимум за ночь среди реально бронируемых заездов ближайших дней
    тем же расчётом, что витрина отеля (`stays.from_price`); ничего не бронируется →
    без цены (а не устаревшая базовая цифра)."""
    from decimal import Decimal

    from apps.stays.from_price import lowest_nightly_cents
    from apps.stays.models import StayUnit

    unit = StayUnit.objects.filter(id=unit_id).prefetch_related("season_rates").first()
    if unit is None or not unit.is_active:
        return None
    lowest = lowest_nightly_cents(unit)
    return {
        "title": unit.name_i18n_full,
        "teaser": _description_i18n(unit.description_i18n_full),
        "new_price": (Decimal(lowest) / 100) if lowest else None,
        "image_url": unit.image_url,
    }


def sync_stay_listing(tenant_schema, unit_id) -> str:
    """Upsert/remove листинга размещения (StayUnit) в агрегаторе (A5)."""
    from apps.tenants.models import Tenant

    from .models import AggregatorListing

    with schema_context(tenant_schema):
        snap = _stay_snapshot(unit_id)

    tenant = Tenant.objects.filter(schema_name=tenant_schema).first()
    key = {
        "tenant_schema": tenant_schema,
        "listing_kind": AggregatorListing.KIND_STAY,
        "source_ref": str(unit_id),
    }
    # Юнит исчез/выключен, нет тенанта или модуль stays неактивен → нет листинга.
    if snap is None or tenant is None or _withheld(tenant) or not tenant.is_module_active("stays"):
        featured_terms.drop(AggregatorListing.objects.filter(**key))
        return "removed"

    _upsert_listing(
        key,
        {
            **_tenant_base_defaults(tenant),
            **_neutral_v2v4(),
            "promo_uuid": None,
            "title": snap["title"],
            "teaser": snap["teaser"],
            "image": _own_image(snap["image_url"], tenant),
            "new_price": snap["new_price"],
            "old_price": None,
            "price_reference": "",  # SF-8a: смена вида не оставляет старое значение
            "discount_percent": None,
            "starts_at": None,
            "ends_at": None,
            "detail_url": f"{_site(tenant)}/unterkunft/{unit_id}/",
            "is_surprise": False,
            **_city_fields("stay", tenant),
            "is_active": True,
        },
    )
    return "upserted"


@idempotent_task()
def reprice_stay_listings(*, tenant_schema):
    """2026-11-09: пересчитать честную «ab» всех активных номеров схемы (stay_reprice)."""
    from apps.tenants.models import Tenant

    tenant = Tenant.objects.filter(schema_name=tenant_schema).first()
    if tenant is None or not tenant.is_module_active("stays"):
        return {"result": "skipped"}
    from apps.stays.models import StayUnit

    with schema_context(tenant_schema):
        ids = [str(i) for i in StayUnit.objects.filter(is_active=True).values_list("id", flat=True)]
    done = 0
    for unit_id in ids:
        try:  # сбой одного номера не останавливает остальные (ночная сверка догонит)
            sync_stay_listing(tenant_schema, unit_id)
            done += 1
        except Exception:
            logger.exception("stay reprice failed: %s %s", tenant_schema, unit_id)
    return {"result": done}


@idempotent_task()
def sync_aggregator_stay(*, tenant_schema, unit_id):
    """Beat/hook: материализовать листинг размещения в агрегаторе."""
    return {"result": sync_stay_listing(tenant_schema, unit_id)}


def _event_price(prices: set[int]) -> dict:
    """FB-34.70.0: цена события — по видам билета, а не по основной цене; разные — с «ab».

    Бесплатный вид рядом с платными («Kind 0 €») цену не прячет: показываем меньшую платную."""
    from decimal import Decimal

    from apps.core import price_conditions

    paid = [p for p in prices if p]
    if not paid:
        return {"new_price": None, "price_condition": {}}
    mark = {"kind": price_conditions.FROM, "free": 0 in prices} if len(prices) > 1 else {}
    return {"new_price": Decimal(min(paid)) / 100, "price_condition": mark}


def _event_snapshot(event_id):
    """Снимок события в ТЕКУЩЕЙ (tenant) схеме → dict или None.

    Листим опубликованные будущие события (прошедшие/черновики/отменённые — нет)."""
    from django.utils import timezone

    from apps.events.models import Event

    event = Event.objects.filter(id=event_id).first()
    if event is None or not event.is_published or event.starts_at < timezone.now():
        return None
    return {
        "title": event.i18n_full("title", "title_i18n"),
        "teaser": _description_i18n(event.i18n_full("description", "description_i18n")),
        **_event_price(event.prices_on_sale()),
        "starts_at": event.starts_at,
        "ends_at": event.ends_at,
        "image_url": event.image_url,
        "category": event.category or "",  # R2b направление для фильтра агрегатора
        "city": event.city or "",  # R2b город события (точнее, чем город бизнеса)
        # T-8.26 п.3: мест нет (ёмкость или все тиры) → «Ausverkauft» в каталоге города
        "availability": AVAILABILITY_SOLD_OUT if event.is_sold_out else "",
    }


def _event_group_ref(event) -> str:
    """6c: ключ группы события — заезды тура/серия листятся ОДНОЙ записью."""
    if event.tour_id:
        return f"tour:{event.tour_id}"
    if event.series_id:
        return f"series:{event.series_id}"
    return ""


def _move_grouped_events(tenant_schema) -> None:
    """34c2: оплаченные дни событий, чьё событие уже в туре или серии, — на ключ группы.

    Обычно их переносит синк события; здесь — оплата, пришедшая на прежний ключ после переноса, и
    событие, которое сверка синкает сразу группой."""
    from apps.events.models import Event

    from .models import AggregatorListing

    kind = AggregatorListing.KIND_EVENT
    paid = [ref for ref in featured_terms.paid_refs(tenant_schema, kind) if ":" not in ref]
    if not paid:
        return
    with schema_context(tenant_schema):
        rows = Event.objects.filter(pk__in=paid).only("id", "tour_id", "series_id")
        refs = {str(e.pk): group for e in rows if (group := _event_group_ref(e))}
    if refs:
        featured_terms.move(tenant_schema=tenant_schema, kind=kind, refs=refs)


def _with_seats(qs):
    """Даты группы с проданными местами — пачками, без запроса на каждую дату."""
    from itertools import batched

    from apps.events.listing import attach_seat_counts

    for chunk in batched(qs.iterator(chunk_size=50), 50):
        attach_seat_counts(chunk)
        yield from chunk


def sync_event_group_listing(tenant_schema, group_ref) -> str:
    """6c: upsert/remove ГРУППОВОГО листинга (заезды тура / серия = одна карточка).

    Payload — ближайший БУДУЩИЙ опубликованный заезд группы; нет такого →
    запись удаляется. detail_url тура ведёт на страницу тура (там все даты),
    серии — на деталь ближайшего события (MX-6 показывает «Weitere Termine»)."""
    from django.utils import timezone as tz

    from apps.tenants.models import Tenant

    from .models import AggregatorListing

    tenant = Tenant.objects.filter(schema_name=tenant_schema).first()
    key = {
        "tenant_schema": tenant_schema,
        "listing_kind": AggregatorListing.KIND_EVENT,
        "source_ref": group_ref,
    }
    nearest_id = None
    tour_slug = tour_title = tour_image = ""
    with schema_context(tenant_schema):
        from apps.events.models import Event

        kind_val, _, ident = group_ref.partition(":")
        qs = Event.objects.filter(status=Event.STATUS_PUBLISHED, starts_at__gte=tz.now())
        qs = qs.filter(tour_id=ident) if kind_val == "tour" else qs.filter(series_id=ident)
        nearest = qs.select_related("tour").order_by("starts_at").first()
        if nearest is not None:
            nearest_id = str(nearest.id)
            if kind_val == "tour" and nearest.tour_id:
                tour_slug = nearest.tour.slug
                tour_title = nearest.tour.title
                tour_image = nearest.tour.image_url
        snap = _event_snapshot(nearest_id) if nearest_id else None
        if snap is not None:
            # T-8.26 п.3: группа распродана, только если распроданы ВСЕ будущие заезды —
            # ближайший без мест при свободных следующих не делает тур «Ausverkauft».
            # Без среза: `all()` останавливается на первом свободном заезде, а срез
            # давал бы ложное «Ausverkauft» у ежедневной серии длиннее среза.
            # FB-34.70.0: цена — по тем же датам, где места есть (у дат она бывает разной).
            prices: set[int] = set()
            for date in _with_seats(qs.order_by("starts_at")):
                if not date.is_sold_out:
                    prices |= date.prices_on_sale()
                    snap["availability"] = ""
            if prices:
                snap.update(_event_price(prices))
            else:
                snap["availability"] = AVAILABILITY_SOLD_OUT

    if snap is None or tenant is None or _withheld(tenant) or not tenant.is_module_active("events"):
        featured_terms.drop(AggregatorListing.objects.filter(**key))
        return "removed"
    detail = (
        f"{_site(tenant)}/tour/{tour_slug}/"
        if tour_slug
        else f"{_site(tenant)}/veranstaltung/{nearest_id}/"
    )
    _upsert_listing(
        key,
        {
            **_tenant_base_defaults(tenant),
            **_neutral_v2v4(),
            "price_condition": snap["price_condition"],
            "city": snap["city"] or _tenant_base_defaults(tenant)["city"],
            # T-8.17: выездное событие в другом городе — район бизнеса к нему не относится
            "district": _event_district(tenant, snap["city"]),
            "category": snap["category"],
            "promo_uuid": None,
            "title": {"de": tour_title} if tour_title else snap["title"],
            "teaser": snap["teaser"],
            "image": _own_image(tour_image or snap["image_url"], tenant),
            "new_price": snap["new_price"],
            "old_price": None,
            "price_reference": "",  # SF-8a: смена вида не оставляет старое значение
            "discount_percent": None,
            "starts_at": snap["starts_at"],
            "ends_at": snap["ends_at"],
            "detail_url": detail,
            "is_surprise": False,
            "availability": snap.get("availability", ""),
            **_city_fields("tour" if tour_slug else "event", tenant, snap),
            "is_active": True,
        },
    )
    return "upserted"


def sync_event_listing(tenant_schema, event_id) -> str:
    """Upsert/remove листинга события (Event) в агрегаторе (A6).

    6c: событие ГРУППЫ (tour/series) делегирует групповой записи, а свою
    per-event строку удаляет (миграционный путь со старых строк)."""
    from apps.tenants.models import Tenant

    from .models import AggregatorListing

    group_ref = ""
    with schema_context(tenant_schema):
        from apps.events.models import Event

        _ev = Event.objects.filter(id=event_id).only("id", "tour_id", "series_id").first()
        if _ev is not None:
            group_ref = _event_group_ref(_ev)
        snap = _event_snapshot(event_id)

    if group_ref:
        # 34c2: ключ листинга сменился — оплаченные дни идут за событием
        featured_terms.move(
            tenant_schema=tenant_schema,
            kind=AggregatorListing.KIND_EVENT,
            refs={str(event_id): group_ref},
        )
        return sync_event_group_listing(tenant_schema, group_ref)

    tenant = Tenant.objects.filter(schema_name=tenant_schema).first()
    key = {
        "tenant_schema": tenant_schema,
        "listing_kind": AggregatorListing.KIND_EVENT,
        "source_ref": str(event_id),
    }
    if snap is None or tenant is None or _withheld(tenant) or not tenant.is_module_active("events"):
        featured_terms.drop(AggregatorListing.objects.filter(**key))
        return "removed"

    _upsert_listing(
        key,
        {
            **_tenant_base_defaults(tenant),
            **_neutral_v2v4(),
            "price_condition": snap["price_condition"],
            # город события точнее города бизнеса (выездной/филиал) — если задан
            "city": snap["city"] or _tenant_base_defaults(tenant)["city"],
            # T-8.17: выездное событие в другом городе — район бизнеса к нему не относится
            "district": _event_district(tenant, snap["city"]),
            "category": snap["category"],  # R2b направление (фильтр агрегатора)
            "promo_uuid": None,
            "title": snap["title"],
            "teaser": snap["teaser"],
            "image": _own_image(snap["image_url"], tenant),
            "new_price": snap["new_price"],
            "old_price": None,
            "price_reference": "",  # SF-8a: смена вида не оставляет старое значение
            "discount_percent": None,
            "starts_at": snap["starts_at"],
            "ends_at": snap["ends_at"],
            "detail_url": f"{_site(tenant)}/veranstaltung/{event_id}/",
            "is_surprise": False,
            "availability": snap.get("availability", ""),
            **_city_fields("event", tenant, snap),
            "is_active": True,
        },
    )
    return "upserted"


def roll_event_group_listings() -> int:
    """6c (beat): групповые записи с ПРОШЕДШИМ ближайшим заездом перекатить на
    следующий (или удалить, если дат больше нет). Без этого карточка тура
    пропадала бы из выдачи (вьюха прячет starts_at в прошлом), хотя будущие
    заезды есть. Возвращает число обработанных записей."""
    from django.utils import timezone as tz

    from .models import AggregatorListing

    stale = AggregatorListing.objects.filter(
        listing_kind=AggregatorListing.KIND_EVENT,
        starts_at__lt=tz.now(),
        source_ref__regex=r"^(tour|series):",
    ).values_list("tenant_schema", "source_ref")
    n = 0
    for tenant_schema, ref in list(stale):
        sync_event_group_listing(tenant_schema, ref)
        n += 1
    return n


@idempotent_task()
def roll_aggregator_event_groups():
    """Обёртка beat: перекат групповых событийных листингов (6c)."""
    return roll_event_group_listings()


@idempotent_task()
def sync_aggregator_event(*, tenant_schema, event_id):
    """Beat/hook: материализовать листинг события в агрегаторе."""
    return {"result": sync_event_listing(tenant_schema, event_id)}


@idempotent_task()
def send_magic_link_email(*, email, url):
    """Письмо со ссылкой входа на портал (P2.3a). dedupe_key — хэш токена.

    Шлём напрямую (send_mail), не через apps.notifications: та модель — TENANT,
    а клиент портала живёт на public-схеме. Дедуп даёт idempotent_task.
    """
    from django.conf import settings
    from django.core.mail import send_mail
    from django.utils.translation import gettext as _

    send_mail(
        subject=_("Ihr Anmelde-Link"),
        message=_(
            "Guten Tag,\n\n"
            "mit diesem Link melden Sie sich an: %(url)s\n\n"
            "Der Link ist 15 Minuten gültig und kann nur einmal verwendet werden.\n"
            "Falls Sie keine Anmeldung angefordert haben, ignorieren Sie diese E-Mail."
        )
        % {"url": url},
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[email],
    )
    return {"sent": email}


def sync_marketing_opt_out(email: str, opt_out: bool, *, tenants=None) -> int:
    """Разнести центральную (от)подписку по схемам: Customer.unsubscribed.

    PortalUser.marketing_opt_out — источник истины на порталах; здесь оно
    доводится до per-tenant Customer (его уважают рассылки бизнесов и
    one-click `/u/<token>/`). tenants инжектится в тестах (физических
    схем там нет — как в reconcile_schema).
    """

    from apps.core import tenant_iter
    from apps.promotions.models import Customer

    if tenants is None:
        # SM11 (ревью): без бизнесов с неудавшейся регистрацией — у них нет схемы, и
        # отписка падала бы на них при каждом повторе.
        tenants = tenant_iter.tenants()

    updated = 0
    failed = []
    for tenant in tenants:
        with tenant_iter.isolated(tenant.schema_name, "apply_marketing_opt_out") as outcome:
            updated += Customer.objects.filter(email__iexact=email).update(unsubscribed=opt_out)
        if outcome.failed:
            failed.append(tenant.schema_name)
    if failed:
        # SM11 (UWG §7): отписка обязана дойти до КАЖДОГО бизнеса. Остальные уже
        # обновлены; задача падает в конце → Celery повторит (идемпотентно).
        raise RuntimeError(f"Отписка не применена в схемах: {', '.join(failed)}")
    return updated


@idempotent_task(autoretry_for=(RuntimeError,), retry_backoff=60, max_retries=6)
def apply_marketing_opt_out(*, email, opt_out):
    """Celery: применить выбор клиента из /konto/ ко всем бизнесам."""
    return {"updated": sync_marketing_opt_out(email, opt_out)}


def resync_on_promotion_save(sender, instance, **kwargs):
    """post_save Promotion: правка активной акции → обновить её листинг.

    SM-хук ловит только переходы статуса; фото/цена/текст, изменённые у уже
    активной акции, иначе оставались бы в листинге устаревшим снимком. dedupe —
    по updated_at (повтор того же сохранения отсекается, новое — проходит);
    enqueue после коммита, чтобы задача не прочитала несохранённые данные.
    Подключение — apps.py::ready (post_save живёт в TENANT-схеме акции).
    """
    if instance.status != "active":
        return
    from django.db import connection, transaction

    schema = connection.schema_name
    dedupe = f"agg:{instance.id}:edit:{instance.updated_at.timestamp()}"
    transaction.on_commit(
        lambda: sync_aggregator_listing.delay(
            dedupe_key=dedupe,
            tenant_schema=schema,
            promotion_id=str(instance.id),
        ),
        robust=True,  # 33b1: см. `_on_commit_sync`
    )


def resync_on_stay_save(sender, instance, **kwargs):
    """post_save StayUnit: правка/активация/деактивация → обновить листинг (A5).

    Задача сама решает upsert vs remove (по is_active + модулю). enqueue после
    коммита, чтобы не прочитать несохранённые данные; dedupe — по updated_at.
    """
    from django.db import connection, transaction

    schema = connection.schema_name
    dedupe = f"agg-stay:{instance.id}:save:{instance.updated_at.timestamp()}"
    transaction.on_commit(
        lambda: sync_aggregator_stay.delay(
            dedupe_key=dedupe, tenant_schema=schema, unit_id=str(instance.id)
        )
    )


def resync_on_stay_delete(sender, instance, **kwargs):
    """post_delete StayUnit: убрать листинг размещения."""
    from django.db import connection, transaction

    schema = connection.schema_name
    unit_id = str(instance.id)
    transaction.on_commit(
        lambda: sync_aggregator_stay.delay(
            dedupe_key=f"agg-stay:{unit_id}:delete", tenant_schema=schema, unit_id=unit_id
        )
    )


def resync_on_event_save(sender, instance, **kwargs):
    """post_save Event: правка опубликованного события → обновить листинг (A6).

    SM-хук ловит смену статуса; цена/дата/текст у уже опубликованного события
    иначе застыли бы в листинге. Задача сама решает upsert vs remove.
    """
    from django.db import connection, transaction

    schema = connection.schema_name
    dedupe = f"agg-event:{instance.id}:save:{instance.updated_at.timestamp()}"
    transaction.on_commit(
        lambda: sync_aggregator_event.delay(
            dedupe_key=dedupe, tenant_schema=schema, event_id=str(instance.id)
        )
    )


@shared_task
def reconcile_aggregator_schema(tenant_schema):
    """T-8.6: реконсиляция всех видов листингов одной схемы (после возврата в каталог)."""
    return reconcile_schema(tenant_schema)


# Потолок разброса ночной сверки: ETA-задачи Redis-брокера переотдаются после
# visibility_timeout (по умолчанию 1 ч) — дальше этого откладывать нельзя.
NIGHTLY_MAX_COUNTDOWN = 3300


@idempotent_task(lock_timeout=86400)
def reconcile_aggregator_schema_job(*, tenant_schema):
    """Та же полная реконсиляция, но с dedupe_key на СУТКИ (ночная сверка T-8.26 п.3):
    рестарт beat (interval-расписание стреляет при старте) не гоняет все схемы заново."""
    return {"result": reconcile_schema(tenant_schema)}


@shared_task
def reconcile_aggregator_nightly():
    """T-8.26 п.3 (Р-5): плановая сверка снимка по ВСЕМ схемам раз в сутки.

    Полная (`reconcile_schema`), не инкрементальная: надёжного признака «тенант менялся»
    нет — дрейф возникает как раз там, где `updated_at` не тронут (массовые `.update()`).
    Разброс `i × AGG_RECONCILE_SPREAD_S` (по умолчанию 20 с): сотня схем растягивается на
    ~35 минут и не забивает воркер; ключ с датой — повтор за сутки не делает работу дважды.
    Демо включены: их показывает портал-превью. Возвращает число поставленных задач.
    """
    from django.utils import timezone

    from apps.tenants.models import Tenant

    spread = int(getattr(settings, "AGG_RECONCILE_SPREAD_S", 20))
    today = timezone.localdate().isoformat()
    schemas = (
        Tenant.objects.exclude(schema_name="public")
        .filter(is_active=True)
        .order_by("pk")
        .values_list("schema_name", flat=True)
    )
    n = 0
    for i, schema in enumerate(schemas):
        reconcile_aggregator_schema_job.apply_async(
            kwargs={"dedupe_key": f"agg-nightly:{schema}:{today}", "tenant_schema": schema},
            countdown=min(i * spread, NIGHTLY_MAX_COUNTDOWN),
        )
        n += 1
    return {"queued": n}


def reconcile_schema(tenant_schema) -> int:
    """Привести агрегатор к полному соответствию для одной схемы.

    Upsert всех активных акций + размещений (stays) + опубликованных будущих
    событий (events) + удаление устаревших листингов. Хуки материализуют по
    будущим переходам; это — для бэкофилла/реконсиляции (команда sync_aggregator).
    Возвращает число активных листингов. AggregatorListing — SHARED (public).
    """
    from apps.tenants.models import Tenant

    from .models import AggregatorListing

    tenant = Tenant.objects.filter(schema_name=tenant_schema).first()
    total = 0

    # --- акции ---
    from apps.promotions.models import Promotion

    with schema_context(tenant_schema):
        promo_ids = [
            str(pid)
            for pid in Promotion.objects.filter(status="active").values_list("id", flat=True)
        ]
    for promo_id in promo_ids:
        sync_listing(tenant_schema, promo_id)
    featured_terms.drop(
        AggregatorListing.objects.filter(
            tenant_schema=tenant_schema, listing_kind=AggregatorListing.KIND_PROMOTION
        ).exclude(source_ref__in=promo_ids)
    )
    total += len(promo_ids)

    # --- размещения (stays) — только если модуль активен ---
    stay_ids = []
    if tenant is not None and tenant.is_module_active("stays"):
        from apps.stays.models import StayUnit

        with schema_context(tenant_schema):
            stay_ids = [
                str(uid)
                for uid in StayUnit.objects.filter(is_active=True).values_list("id", flat=True)
            ]
        for unit_id in stay_ids:
            sync_stay_listing(tenant_schema, unit_id)
    featured_terms.drop(
        AggregatorListing.objects.filter(
            tenant_schema=tenant_schema, listing_kind=AggregatorListing.KIND_STAY
        ).exclude(source_ref__in=stay_ids)
    )
    total += len(stay_ids)

    # --- события (events) — опубликованные будущие, если модуль активен ---
    # 6c: событие группы (tour/series) живёт ГРУППОВОЙ записью — в allowed идёт
    # ref группы, per-event строки групповых чистятся exclude'ом.
    _move_grouped_events(tenant_schema)
    event_refs = []
    if tenant is not None and tenant.is_module_active("events"):
        from django.utils import timezone

        from apps.events.models import Event

        with schema_context(tenant_schema):
            rows = list(
                Event.objects.filter(
                    status=Event.STATUS_PUBLISHED, starts_at__gte=timezone.now()
                ).only("id", "tour_id", "series_id")
            )
            event_refs = list(dict.fromkeys(_event_group_ref(e) or str(e.id) for e in rows))
        # T-8.26 п.3 (database-reviewer): группу синкаем ОДИН раз по ref, а не K раз
        # по каждому заезду (каждый per-event вызов делегировал бы группе заново).
        for ref in event_refs:
            if ref.startswith(("tour:", "series:")):
                sync_event_group_listing(tenant_schema, ref)
            else:
                sync_event_listing(tenant_schema, ref)
    featured_terms.drop(
        AggregatorListing.objects.filter(
            tenant_schema=tenant_schema, listing_kind=AggregatorListing.KIND_EVENT
        ).exclude(source_ref__in=event_refs)
    )
    total += len(event_refs)

    # --- MEN-5: наборы меню (Combo) — каталог core, гейт как в sync_menu_listing ---
    menu_ids = []
    if tenant is not None and tenant.is_module_active("catalog"):
        from apps.catalog.models import Combo

        with schema_context(tenant_schema):
            menu_ids = [
                str(cid)
                for cid in Combo.objects.filter(is_active=True).values_list("id", flat=True)
            ]
        for combo_id in menu_ids:
            sync_menu_listing(tenant_schema, combo_id)
    featured_terms.drop(
        AggregatorListing.objects.filter(
            tenant_schema=tenant_schema, listing_kind=AggregatorListing.KIND_MENU
        ).exclude(source_ref__in=menu_ids)
    )
    total += len(menu_ids)

    # --- T-8.11: товары, услуги и карточка предприятия ---
    total += _reconcile_city_kinds(tenant_schema, tenant)

    featured_terms.pause_lost(tenant_schema)
    return total


def _menu_snapshot(combo_id):
    """MEN-5: снимок набора меню (Combo) в ТЕКУЩЕЙ схеме → dict или None.

    Цена — БАЗОВАЯ сборка (`combo_price_from`, «ab X»); у свободной сборки
    считаем минимум как самое дешёвое блюдо пула (пустая сборка не продаётся).
    Диеты — СТРОГО (решение владельца 2026-08-13): чип «vegan» стоит только у
    набора, где веганское КАЖДОЕ блюдо (пересечение по составу) — гость по
    фильтру «vegan» не должен получить меню с мясным горячим. У свободной
    сборки пересечение считается по пулу: гость волен взять любое блюдо, так
    что обещать диету можно, лишь когда её держит весь пул. Блюда — в dish_names.
    """
    from apps.catalog.combos import combo_price_from, pool_products
    from apps.catalog.models import Combo

    combo = Combo.objects.filter(id=combo_id).prefetch_related("groups__options__product").first()
    if combo is None or not combo.is_active:
        return None
    if combo.free_pool:
        dishes = pool_products(combo)
        price = combo.price + (min((d.base_price for d in dishes), default=0) if dishes else 0)
    else:
        dishes = [o.product for g in combo.groups_active for o in g.options_active if o.product_id]
        price = combo_price_from(combo)
    seen, names = set(), []
    diets: set | None = None  # None = блюд ещё не было (пустой состав → без чипов)
    raw = any("roh" in (d.diets or ()) for d in dishes)  # предупреждение: хватает одного блюда
    for dish in dishes:
        label = str(dish)
        if label not in seen:
            seen.add(label)
            names.append(label)
        dish_diets = set(dish.diets or ())
        diets = dish_diets if diets is None else (diets & dish_diets)
    return {
        "title": {"de": combo.name, **(combo.name_i18n or {})},
        "teaser": _description_i18n(combo.i18n_full("description", "description_i18n")),
        "new_price": price or None,
        "currency": combo.currency or "EUR",
        "image": (combo.images or [{}])[0] if combo.images else {},
        "price_per_person": combo.price_per_person,
        "min_persons": combo.min_persons,
        "event_types": list(combo.event_types or []),
        "diets": sorted((diets or set()) | ({"roh"} if raw else set())),
        "dish_names": names[:40],
    }


def sync_menu_listing(tenant_schema, combo_id) -> str:
    """MEN-5: upsert/remove листинга набора меню в агрегаторе."""
    from apps.tenants.models import Tenant

    from .models import AggregatorListing

    with schema_context(tenant_schema):
        snap = _menu_snapshot(combo_id)

    tenant = Tenant.objects.filter(schema_name=tenant_schema).first()
    key = {
        "tenant_schema": tenant_schema,
        "listing_kind": AggregatorListing.KIND_MENU,
        "source_ref": str(combo_id),
    }
    # Набор исчез/выключен, нет тенанта или каталог недоступен → нет листинга.
    if (
        snap is None
        or tenant is None
        or _withheld(tenant)
        or not tenant.is_module_active("catalog")
    ):
        featured_terms.drop(AggregatorListing.objects.filter(**key))
        return "removed"

    _upsert_listing(
        key,
        {
            **_tenant_base_defaults(tenant),
            **_neutral_v2v4(),
            "promo_uuid": None,
            "title": snap["title"],
            "teaser": snap["teaser"],
            "image": snap["image"] or _logo_image(tenant),
            "currency": snap["currency"],
            "new_price": snap["new_price"],
            "old_price": None,
            "price_reference": "",  # SF-8a: смена вида не оставляет старое значение
            "discount_percent": None,
            "starts_at": None,
            "ends_at": None,
            "detail_url": f"{_site(tenant)}/kombi/{combo_id}/",
            "price_per_person": snap["price_per_person"],
            "min_persons": snap["min_persons"],
            "event_types": snap["event_types"],
            "diets": snap["diets"],
            "dish_names": snap["dish_names"],
            "is_surprise": False,
            **_city_fields("menu", tenant, snap),
            "is_active": True,
        },
    )
    return "upserted"


@idempotent_task()
def sync_aggregator_menu(*, tenant_schema, combo_id):
    """Beat/hook: материализовать листинг набора меню в агрегаторе."""
    return {"result": sync_menu_listing(tenant_schema, combo_id)}


def resync_on_combo_save(sender, instance, **kwargs):
    """post_save Combo: правка/включение/выключение → обновить листинг."""
    from django.db import connection, transaction

    schema = connection.schema_name
    dedupe = f"agg-menu:{instance.id}:save:{instance.updated_at.timestamp()}"
    transaction.on_commit(
        lambda: sync_aggregator_menu.delay(
            dedupe_key=dedupe, tenant_schema=schema, combo_id=str(instance.id)
        )
    )


def resync_on_combo_part_save(sender, instance, **kwargs):
    """post_save/-delete группы или опции: пересинк РОДИТЕЛЬСКОГО набора.

    Состав правится гранулярно (N опций = N сигналов), поэтому dedupe — по id
    набора и метке времени части: пачка правок схлопывается в одну задачу.
    """
    from django.db import connection, transaction

    combo_id = getattr(instance, "combo_id", None) or getattr(
        getattr(instance, "group", None), "combo_id", None
    )
    if not combo_id:
        return
    schema = connection.schema_name
    stamp = getattr(instance, "updated_at", None)
    dedupe = f"agg-menu:{combo_id}:part:{stamp.timestamp() if stamp else ''}"
    transaction.on_commit(
        lambda: sync_aggregator_menu.delay(
            dedupe_key=dedupe, tenant_schema=schema, combo_id=str(combo_id)
        )
    )


def refresh_tenant_fields(tenant) -> int:
    """T-8.17: перенести поля бизнеса (имя/город/район/гео/демо) во ВСЕ его листинги.

    Правка города или района в настройках раньше не доходила до пула — листинги
    обновлялись только при правке самой акции/номера/события. Один UPDATE.
    """
    from .models import AggregatorListing

    fields = _tenant_base_defaults(tenant)
    city, district = fields.pop("city"), fields.pop("district")
    qs = AggregatorListing.objects.filter(tenant_schema=tenant.schema_name)
    n = qs.update(**fields)
    # У события свой город (выездное/филиал) — его не трогаем, район — только в городе бизнеса.
    events = qs.filter(listing_kind=AggregatorListing.KIND_EVENT)
    qs.exclude(listing_kind=AggregatorListing.KIND_EVENT).update(city=city, district=district)
    events.filter(city__iexact=city).update(district=district)
    events.exclude(city__iexact=city).update(district="")
    from . import search_index  # T-8.20: имя/город/район — в индексе поиска

    search_index.refresh(qs)
    return n


# --- T-8.11: каталог города = все предложения бизнеса -----------------------------------
#
# План — docs/t8-11-city-products-plan-2026-10-10.md. Товар попадает, если карточка годится
# к показу (активен, есть фото и цена, не скрыт сам и не скрыт веткой категории); услуга —
# активна и модуль booking включён; предприятие — одна карточка на бизнес. Все три — с теми
# же правилами видимости бизнеса, что акции (_withheld).

#: Сколько дней товар считается «Neu», если у него нет бейджа «neu».
NEW_PRODUCT_DAYS = 14
# Г3-4: бейдж «Neu» владельца действует в каталоге города, только если позиция
# подтверждалась не дольше этого срока (иначе «Neu» висел бы годами).
NEW_BADGE_MAX_DAYS = 30
TENANT_URLCONF = "config.urls_tenant"


def _site(tenant) -> str:
    """T-8.25: основной адрес витрины — свой домен, если подтверждён, иначе поддомен."""
    from apps.tenants.hosts import public_base_url

    return public_base_url(tenant)


def _external_url(tenant, url: str) -> str:
    """T-8.27d: адрес позиции на сайте владельца — только https и только хост сайта,
    владение которым подтверждено токеном при импорте (ревью Г1: `website_url` пишет
    сам владелец, сверять с ним — сверять поле с полем). Иначе '' — листинг не уведёт
    на чужой сайт, даже если кто-то подменил ссылку в карточке товара."""
    from urllib.parse import urlsplit

    from apps.imports.site.crawl import same_site
    from apps.imports.site.verify import tenant_verified_host

    try:
        scheme = urlsplit(url or "").scheme
    except ValueError:
        return ""
    if scheme != "https":
        return ""
    own = tenant_verified_host(tenant)
    if not own or not same_site(url, own):
        return ""
    return url


def _category_hidden(category) -> bool:
    """Скрыта ли категория или кто-то из её предков (до 10 уровней)."""
    node, depth = category, 0
    while node is not None and depth < 10:
        if (
            getattr(node, "hide_in_city", False)
            or getattr(node, "deleted_at", None)
            or not getattr(node, "is_active", True)  # T-8.26 S2: выключенная ветка
        ):
            return True
        node, depth = node.parent, depth + 1
    return False


def _image_ok(image) -> bool:
    return isinstance(image, dict) and bool(image.get("url"))


VARIANT_TERMS_MAX = 40


def _variant_terms(product) -> list[str]:
    """T-8.26 п.5c: размеры (UPPER) и цвета АКТИВНЫХ вариантов, без дублей, до 40.
    Метка варианта («M · Blau») не берётся — она составная и уже разложена на оси."""
    terms: dict[str, None] = {}
    for size, color in (
        product.variants.filter(is_active=True).order_by("pk").values_list("size", "color")
    ):
        for term in ((size or "").strip().upper(), (color or "").strip()):
            if term:
                terms.setdefault(term[:40], None)
    # FB-24e: значения СТАНДАРТНЫХ опций (Material, Geschmack …) — поиск «Leinen» находит
    # товар; свои типы владельца в каталог города не уходят.
    from apps.catalog.models import VariantOption

    for value in (
        VariantOption.objects.filter(variant__product=product, variant__is_active=True)
        .exclude(option_type__standard="")
        .order_by("value__sort_order", "value_id")
        .values_list("value__value", flat=True)
    ):
        if value and value.strip():
            terms.setdefault(value.strip()[:40], None)
    return list(terms)[:VARIANT_TERMS_MAX]


def _stale(tenant, snap) -> bool:
    """Г3: позиция давно не подтверждалась владельцем → не в каталоге города
    («показано = проверено»). Снимается ночной сверкой, возвращается подтверждением."""
    from apps.core import freshness

    return freshness.is_stale(tenant, snap.get("confirmed_at"))


def _product_snapshot(product_id):
    """Снимок товара в ТЕКУЩЕЙ схеме → dict, или None (не годится к показу)."""
    from datetime import timedelta

    from django.urls import reverse
    from django.utils import timezone

    from apps.catalog import city
    from apps.catalog.models import Product

    product = (
        Product.objects.select_related("category", "category__parent").filter(id=product_id).first()
    )
    if product is None or not product.is_active or product.hide_in_city:
        return None
    if product.category_id and _category_hidden(product.category):
        return None
    image = product.primary_image or {}
    price = product.price_from
    if not _image_ok(image) or price is None or price <= 0:
        return None
    if product.slug:
        if product.category_id:
            path = reverse(
                "storefront-product-seo",
                args=[product.category.slug, product.slug],
                urlconf=TENANT_URLCONF,
            )
        else:
            path = reverse("storefront-product-slug", args=[product.slug], urlconf=TENANT_URLCONF)
    else:
        path = reverse("storefront-product", args=[product.pk], urlconf=TENANT_URLCONF)
    if product.primary_action == "request":
        availability = "on_request"
    elif not product.in_stock:
        availability = "sold_out"
    else:
        availability = ""
    fresh = product.created_at and product.created_at >= timezone.now() - timedelta(
        days=NEW_PRODUCT_DAYS
    )
    savings = product.savings_percent if not product.has_variants else None
    return {
        "confirmed_at": product.confirmed_at,
        "external_url": product.external_url,
        "variant_terms": _variant_terms(product),
        "title": {**(product.name or {})},
        "teaser": _description_i18n(product.description),
        "image": image,
        "currency": product.currency or "EUR",
        "new_price": price,
        "old_price": product.list_price if savings else None,
        "discount_percent": savings,
        "price_reference": "uvp" if savings else "",  # SF-8a: это UVP, не своя прежняя цена
        "path": path,
        "availability": availability,
        "is_new": bool(fresh)
        or (
            product.badge == "neu"
            and product.confirmed_at is not None
            and product.confirmed_at >= timezone.now() - timedelta(days=NEW_BADGE_MAX_DAYS)
        ),
        "diets": list(product.diets or []),
        "city_category": city.resolve(product.category) if product.category_id else "",
        **_item_condition(product),
        "brand": _brand(product),
    }


def sync_product_listing(tenant_schema, product_id) -> str:
    """T-8.11: upsert/remove листинга товара в каталоге города."""
    from apps.core.storefront_profile import is_aktionen, is_eintrag
    from apps.tenants.models import Tenant

    from .models import AggregatorListing

    with schema_context(tenant_schema):
        snap = _product_snapshot(product_id)
    tenant = Tenant.objects.filter(schema_name=tenant_schema).first()
    key = {
        "tenant_schema": tenant_schema,
        "listing_kind": AggregatorListing.KIND_PRODUCT,
        "source_ref": str(product_id),
    }
    # Профиль «Nur Aktionen» выключает каталог на сайте (302 на главную) — карточка
    # товара вела бы в никуда. T-8.27d: у визитки «eintrag» карточка ведёт на сайт
    # владельца — листинг жив, только если такой адрес есть и проверен.
    external = ""
    if snap is not None and tenant is not None and is_eintrag(tenant):
        external = _external_url(tenant, snap.get("external_url", ""))
    if (
        snap is None
        or tenant is None
        or _withheld(tenant)
        or (is_aktionen(tenant) and not external)
        or _stale(tenant, snap)
    ):
        featured_terms.drop(AggregatorListing.objects.filter(**key))
        return "removed"
    _upsert_listing(
        key,
        {
            **_tenant_base_defaults(tenant),
            **_neutral_v2v4(),
            "promo_uuid": None,
            "title": snap["title"],
            "teaser": snap["teaser"],
            "image": snap["image"],
            "currency": snap["currency"],
            "new_price": snap["new_price"],
            "old_price": snap["old_price"],
            "discount_percent": snap["discount_percent"],
            "price_reference": snap.get("price_reference", ""),
            "starts_at": None,
            "ends_at": None,
            "detail_url": external or (_site(tenant) + snap["path"]),
            "availability": snap["availability"],
            "is_new": snap["is_new"],
            "diets": snap["diets"],
            "variant_terms": snap["variant_terms"],
            "item_condition": snap["item_condition"],
            "item_condition_note": snap["item_condition_note"],
            "brand": snap["brand"],
            "is_surprise": False,
            **_city_fields("product", tenant, snap),
            "is_active": True,
        },
    )
    return "upserted"


def _service_snapshot(service_id):
    from django.urls import reverse

    from apps.booking.models import Service

    service = Service.objects.filter(id=service_id).first()
    if service is None or not service.is_active or service.hide_in_city:
        return None
    images = service.images or []
    image = images[0] if images and _image_ok(images[0]) else {}
    teaser = service.description_i18n_full
    return {
        "title": service.name_i18n_full,
        "teaser": _description_i18n(teaser),
        "image": image,
        "new_price": (
            (Decimal(service.price_cents) / 100).quantize(Decimal("0.01"))
            if service.price_cents
            else None
        ),
        "price_per_person": service.pricing_mode == "per_person",
        "path": reverse("storefront-service-detail", args=[service.pk], urlconf=TENANT_URLCONF),
        "external_url": service.external_url,
        "confirmed_at": service.confirmed_at,
    }


def sync_service_listing(tenant_schema, service_id) -> str:
    """T-8.11: upsert/remove листинга услуги в каталоге города."""
    from apps.core.storefront_profile import is_eintrag
    from apps.tenants.models import Tenant

    from .models import AggregatorListing

    with schema_context(tenant_schema):
        snap = _service_snapshot(service_id)
    tenant = Tenant.objects.filter(schema_name=tenant_schema).first()
    key = {
        "tenant_schema": tenant_schema,
        "listing_kind": AggregatorListing.KIND_SERVICE,
        "source_ref": str(service_id),
    }
    if (
        snap is None
        or tenant is None
        or _withheld(tenant)
        or not tenant.is_module_active("booking")
        or _stale(tenant, snap)
    ):
        featured_terms.drop(AggregatorListing.objects.filter(**key))
        return "removed"
    _upsert_listing(
        key,
        {
            **_tenant_base_defaults(tenant),
            **_neutral_v2v4(),
            "promo_uuid": None,
            "title": snap["title"],
            "teaser": snap["teaser"],
            "image": snap["image"] or _logo_image(tenant),
            "currency": "EUR",
            "new_price": snap["new_price"],
            "old_price": None,
            "price_reference": "",  # SF-8a: смена вида не оставляет старое значение
            "discount_percent": None,
            "starts_at": None,
            "ends_at": None,
            # T-8.27d: у визитки «eintrag» — страница услуги на сайте владельца.
            "detail_url": (
                (is_eintrag(tenant) and _external_url(tenant, snap.get("external_url", "")))
                or _site(tenant) + snap["path"]
            ),
            "price_per_person": snap["price_per_person"],
            "availability": "",
            "is_new": False,
            "is_surprise": False,
            **_city_fields("service", tenant, snap),
            "is_active": True,
        },
    )
    return "upserted"


def _business_text(tenant) -> dict:
    """Описание предприятия: «Über uns» витрины, иначе подзаголовок баннера."""
    config = tenant.site_config or {}
    text = (config.get("about_text") or config.get("hero_text") or "").strip()
    return _description_i18n({"de": text})


def sync_business_listing(tenant_schema) -> str:
    """T-8.11: карточка самого предприятия (одна на бизнес)."""
    from apps.tenants.models import Tenant

    from .models import AggregatorListing

    tenant = Tenant.objects.filter(schema_name=tenant_schema).first()
    key = {
        "tenant_schema": tenant_schema,
        "listing_kind": AggregatorListing.KIND_BUSINESS,
        "source_ref": "business",
    }
    if tenant is None or _withheld(tenant):
        featured_terms.drop(AggregatorListing.objects.filter(**key))
        return "removed"
    hero = (tenant.site_config or {}).get("hero_image") or ""
    image = {"url": hero} if hero else _logo_image(tenant)
    _upsert_listing(
        key,
        {
            **_tenant_base_defaults(tenant),
            **_neutral_v2v4(),
            "promo_uuid": None,
            "title": {"de": tenant.name},
            "teaser": _business_text(tenant),
            "image": image,
            "currency": "EUR",
            "new_price": None,
            "old_price": None,
            "price_reference": "",  # SF-8a: смена вида не оставляет старое значение
            "discount_percent": None,
            "starts_at": None,
            "ends_at": None,
            "detail_url": _site(tenant) + "/",
            "availability": "",
            "is_new": False,
            "is_surprise": False,
            **_city_fields("business", tenant),
            "is_active": True,
        },
    )
    return "upserted"


def _reconcile_city_kinds(tenant_schema, tenant) -> int:
    """Реконсиляция трёх видов T-8.11 + чистка «сирот». Возвращает число активных."""
    from .models import AggregatorListing

    total = 0
    product_ids: list[str] = []
    service_ids: list[str] = []
    if tenant is not None and not _withheld(tenant):
        from apps.catalog.models import Product

        with schema_context(tenant_schema):
            product_ids = [
                str(pid)
                for pid in Product.objects.filter(is_active=True, hide_in_city=False).values_list(
                    "id", flat=True
                )
            ]
        if tenant.is_module_active("booking"):
            from apps.booking.models import Service

            with schema_context(tenant_schema):
                service_ids = [
                    str(sid)
                    for sid in Service.objects.filter(
                        is_active=True, hide_in_city=False
                    ).values_list("id", flat=True)
                ]
    kept_products = [
        pid for pid in product_ids if sync_product_listing(tenant_schema, pid) == "upserted"
    ]
    kept_services = [
        sid for sid in service_ids if sync_service_listing(tenant_schema, sid) == "upserted"
    ]
    for kind, kept in (
        (AggregatorListing.KIND_PRODUCT, kept_products),
        (AggregatorListing.KIND_SERVICE, kept_services),
    ):
        featured_terms.drop(
            AggregatorListing.objects.filter(
                tenant_schema=tenant_schema, listing_kind=kind
            ).exclude(source_ref__in=kept)
        )
        total += len(kept)
    if sync_business_listing(tenant_schema) == "upserted":
        total += 1
    return total


@idempotent_task()
def reconcile_city_catalog(*, tenant_schema):
    """T-8.26 S2: реконсиляция видов T-8.11 (товары/услуги/бизнес) одной схемы —
    после правки категории (видимость ветки меняется целиком)."""
    from apps.tenants.models import Tenant

    tenant = Tenant.objects.filter(schema_name=tenant_schema).first()
    if tenant is None:
        return {"result": "no-tenant"}
    return {"result": _reconcile_city_kinds(tenant_schema, tenant)}


@idempotent_task()
def sync_aggregator_product(*, tenant_schema, product_id):
    return {"result": sync_product_listing(tenant_schema, product_id)}


@idempotent_task()
def sync_aggregator_service(*, tenant_schema, service_id):
    return {"result": sync_service_listing(tenant_schema, service_id)}


def _on_commit_sync(task, dedupe, **kwargs):
    from django.db import transaction

    # 33b1: отказ брокера — в журнал, не в 500; листинг догонит `reconcile_aggregator_nightly`.
    transaction.on_commit(lambda: task.delay(dedupe_key=dedupe, **kwargs), robust=True)


#: поля товара, которые читает снимок акции на этот товар (`_snapshot`, `Promotion.old_price`,
#: `primary_image`). 33-DR: цена и фото — тоже, иначе импорт цен и удаление фото доходили до ночи
_PRODUCT_FIELDS_IN_PROMOTION = frozenset(
    "base_price currency images category category_id diets brand "
    "condition condition_note condition_note_i18n".split()
)


def resync_on_product_save(sender, instance, **kwargs):
    """post_save/post_delete Product: правка → обновить листинг товара."""
    from django.db import connection

    stamp = instance.updated_at.timestamp() if getattr(instance, "updated_at", None) else 0
    _on_commit_sync(
        sync_aggregator_product,
        f"agg-product:{instance.id}:{stamp}",
        tenant_schema=connection.schema_name,
        product_id=str(instance.id),
    )
    # В4: цена, фото и состояние товара живут и в листинге акции на этот товар. Сохранение без
    # этих полей (склад) акции не трогает — без лишнего запроса.
    update_fields = kwargs.get("update_fields")
    if update_fields is not None and not (set(update_fields) & _PRODUCT_FIELDS_IN_PROMOTION):
        return
    from apps.promotions.models import Promotion

    from . import stock_sync

    ids = Promotion.objects.filter(product_id=instance.id, status="active").values_list(
        "id", flat=True
    )
    for promo_id in ids:
        stock_sync.touch_promotion(promo_id)


# T-8.26 S2: поля категории, от которых зависит видимость ветки в каталоге города.
_CATEGORY_VISIBILITY_FIELDS = frozenset(
    {"is_active", "hide_in_city", "parent", "parent_id", "deleted_at", "city_category"}
)
_CATEGORY_RECONCILE_BUCKET = 30  # с: все правки окна коалесцируются в ОДНУ реконсиляцию


def resync_on_category_save(sender, instance, created=False, update_fields=None, **kwargs):
    """post_save/post_delete Category: правка категории меняет видимость ВСЕЙ ветки
    товаров → реконсиляция видов каталога схемы, а не точечный синк (детей не
    перечисляем).

    Троттлинг (ревью): ключ — схема + окно 30 с, задача ставится с countdown на ширину
    окна, поэтому к моменту запуска все правки окна уже закоммичены и N сохранений
    категорий (импорт, сидинг, перетаскивание) дают ОДНУ реконсиляцию, а не N полных
    проходов по товарам. Удаление не несёт нового `updated_at` — ключ от него не зависит.
    Новая категория товаров не имеет; правка не-видимостных полей (фото, сортировка,
    шаблон) каталог города не меняет — такие сохранения пропускаются.
    """
    import time

    from django.db import connection, transaction

    if created:
        return
    if update_fields is not None and not (set(update_fields) & _CATEGORY_VISIBILITY_FIELDS):
        return
    schema = connection.schema_name

    def send():
        # окно — В МОМЕНТ КОММИТА (тот же класс дефекта, что у stock_sync: длинная
        # транзакция из конца окна иначе теряла бы правку до ночной сверки)
        bucket = int(time.time() // _CATEGORY_RECONCILE_BUCKET)
        reconcile_city_catalog.apply_async(
            kwargs={
                "dedupe_key": f"agg-category-reconcile:{schema}:{bucket}",
                "tenant_schema": schema,
            },
            countdown=_CATEGORY_RECONCILE_BUCKET,
        )

    transaction.on_commit(send)


def resync_on_variant_save(sender, instance, **kwargs):
    """Вариант меняет цену «ab» и наличие товара → пересинк родителя."""
    from django.db import connection

    stamp = instance.updated_at.timestamp() if getattr(instance, "updated_at", None) else 0
    _on_commit_sync(
        sync_aggregator_product,
        f"agg-product:{instance.product_id}:v{instance.id}:{stamp}",
        tenant_schema=connection.schema_name,
        product_id=str(instance.product_id),
    )


def resync_on_service_save(sender, instance, **kwargs):
    from django.db import connection

    stamp = instance.updated_at.timestamp() if getattr(instance, "updated_at", None) else 0
    _on_commit_sync(
        sync_aggregator_service,
        f"agg-service:{instance.id}:{stamp}",
        tenant_schema=connection.schema_name,
        service_id=str(instance.id),
    )


@idempotent_task()
def purge_search_log():
    """Beat (раз в сутки): удалить агрегаты журнала поиска старше retention (T-8.21)."""
    from . import search_log

    return search_log.purge()


@idempotent_task()
def purge_portal_stats():
    """Beat (раз в сутки): удалить агрегаты учёта портала старше retention (В5)."""
    from . import portal_stats

    return portal_stats.purge()


# --- T-8.7 «Folgen»: сводки жителям портала ------------------------------------------------


@idempotent_task()
def send_follow_digests():
    """Beat раз в час: дневные/недельные сводки (гейт 08:00 местного времени внутри)."""
    from . import follow_digest

    return {"queued": follow_digest.run_daily()}


@idempotent_task()
def send_follow_digest_user(*, user_id):
    """Сводка одному жителю (fan-out из send_follow_digests; dedupe_key = user+период)."""
    from . import follow_digest
    from .models import PortalUser

    user = PortalUser.objects.filter(pk=user_id).first()
    if user is None:
        return {"sent": False}
    return {"sent": follow_digest.digest_for_user(user)}


@idempotent_task()
def send_follow_instant():
    """Beat раз в 15 минут: мгновенные подписки на бизнес (тихие часы внутри, fan-out)."""
    from . import follow_digest

    return {"queued": follow_digest.run_instant()}


@idempotent_task()
def send_follow_instant_user(*, user_id):
    from . import follow_digest
    from .models import PortalUser

    user = PortalUser.objects.filter(pk=user_id).first()
    if user is None:
        return {"sent": False}
    return {"sent": follow_digest.instant_for_user(user)}


@idempotent_task()
def send_follow_confirm_email(*, email, url, locale):
    """Письмо Double-Opt-In подписки «Folgen» (UWG §7) — без рекламы, на языке жителя."""
    from django.conf import settings
    from django.core.mail import send_mail
    from django.utils import translation
    from django.utils.translation import gettext as _

    with translation.override(locale or "de"):
        subject = _("Bitte bestätigen Sie Ihr Abonnement")
        body = _(
            "Guten Tag,\n\n"
            "mit diesem Link bestätigen Sie, dass Sie Neuigkeiten erhalten möchten: %(url)s\n\n"
            "Der Link ist 7 Tage gültig. Falls Sie nichts abonniert haben, "
            "ignorieren Sie diese E-Mail — es wird nichts gespeichert."
        ) % {"url": url}
    send_mail(
        subject=subject,
        message=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[email],
    )
    return {"sent": email}


@idempotent_task()
def send_review_decision_email(*, review_id):
    """T-8.35 R5: решение модерации автору отзыва (DSA Art. 17) — на языке жителя."""
    from django.conf import settings
    from django.core.mail import send_mail
    from django.utils import translation
    from django.utils.translation import gettext as _

    from .models import BusinessReview

    review = BusinessReview.objects.select_related("author").filter(pk=review_id).first()
    if review is None or not review.author.email or not review.author.is_active:
        return {"skipped": review_id}
    with translation.override(review.author.locale or "de"):
        if review.status == BusinessReview.STATUS_PUBLISHED:
            subject = _("Ihre Bewertung ist veröffentlicht")
            body = _(
                "Guten Tag,\n\nIhre Bewertung von „%(name)s“ ist jetzt auf dem Stadtportal "
                "sichtbar. Vielen Dank!"
            ) % {"name": review.business_name}
        elif review.status == BusinessReview.STATUS_REJECTED:
            subject = _("Ihre Bewertung wurde nicht veröffentlicht")
            body = _(
                "Guten Tag,\n\nIhre Bewertung von „%(name)s“ haben wir nicht veröffentlicht.\n\n"
                "Begründung: %(reason)s\n\n"
                "Sie können die Bewertung auf der Seite des Geschäfts ändern und erneut senden "
                "oder innerhalb von sechs Monaten über die Kontaktstelle des Portals "
                "widersprechen (Rechtliches)."
            ) % {"name": review.business_name, "reason": review.decision_reason}
        else:
            return {"skipped": review_id}
    send_mail(
        subject=subject,
        message=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[review.author.email],
    )
    return {"sent": review_id}


@idempotent_task()
def purge_follow_digests():
    """Beat раз в сутки: отправленные сводки старше retention (DSGVO-минимизация)."""
    from . import follow_digest

    return follow_digest.purge()


@idempotent_task()
def send_mcp_confirm_email(*, token):
    """T-8.10f F-4c: письмо-подтверждение действия из ассистента.

    В очереди — только токен: адрес лежит зашифрованным в ожидающей записи
    (`mcp.actions`), а в аргументах и результате задачи его нет. Письмо не ушло —
    запись удаляется: ссылку всё равно никто не получил."""
    import math

    from django.conf import settings
    from django.core.mail import EmailMessage
    from django.template.loader import render_to_string
    from django.utils import timezone, translation
    from django.utils.dateparse import parse_datetime

    from apps.tenants.models import Tenant

    from .mcp import actions

    payload = actions.load_pending(token)
    if payload is None:
        return {"sent": False, "reason": "gone"}
    tenant = Tenant.objects.filter(schema_name=payload["schema"]).first()
    url = actions.confirm_url(tenant, payload["promo_id"], token) if tenant else ""
    decline = (
        actions.confirm_url(tenant, payload["promo_id"], token, name="storefront-assistant-decline")
        if tenant
        else ""
    )
    if not url:
        actions.discard(token)
        return {"sent": False, "reason": "no_domain"}
    expires = parse_datetime(payload.get("expires") or "") or timezone.now()
    hours = max(1, math.ceil((expires - timezone.now()).total_seconds() / 3600))
    ctx = {
        "business": payload.get("business") or "",
        "title": payload.get("title") or "",
        "op": payload["op"],
        "qty": payload.get("qty") or 1,
        "confirm_url": url,
        "decline_url": decline,
        "hours": hours,
        "is_demo": bool(payload.get("demo")),
    }
    with translation.override(payload.get("lang") or "de"):
        subject = render_to_string("emails/mcp_confirm_subject.txt", ctx)
        body = render_to_string("emails/mcp_confirm.txt", ctx)
    message = EmailMessage(
        subject=" ".join(subject.split()),
        body=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[payload["email"]],
    )
    try:
        message.send(fail_silently=False)
    except Exception as exc:  # noqa: BLE001 — адрес/ссылку в журнал не пишем
        logger.warning("mcp confirm mail failed: %s", type(exc).__name__)
        actions.discard(token)
        return {"sent": False, "reason": "mail_error"}
    return {"sent": True}


# T-8.28: апдейт бота портала. Дедуп по (бот, update_id) — Telegram повторяет доставку.
@idempotent_task(lock_timeout=86400)
def portal_bot_update(*, bot_pk, update):
    from django.core.cache import cache

    from . import portal_bot
    from .telegram_bot import dedupe_key

    try:
        return {"result": portal_bot.handle(bot_pk, update)}
    except Exception:
        # Сбой обработки не должен «съесть» апдейт на сутки: повтор проходит мимо дедупа.
        cache.delete(f"job_lock:{dedupe_key(bot_pk, update.get('update_id'))}")
        raise


@idempotent_task(lock_timeout=3600)
def purge_portal_chats():
    """T-8.28: сроки хранения чатов бота портала (раз в сутки)."""
    from . import portal_bot

    return {"deleted": portal_bot.purge_chats()}
