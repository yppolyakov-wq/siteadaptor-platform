"""Локальный агрегатор (SHARED): материализованные активные акции для городских
страниц на основном домене.

Акции живут в TENANT-схемах; здесь — денормализованный снимок в public-схеме
(см. tasks.sync_listing), чтобы выдавать предложения по городу/типу бизнеса без
кросс-схемных запросов. Phase 2 расширит до мульти-доменных порталов
(AggregatorPortal).
"""

from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import I18nMixin
from apps.secrets.fields import EncryptedTextField
from apps.tenants.models import Tenant

from . import search_index


def apply_city_filters(qs, city_category=None, city_tag=None):
    """T-8.13a: единая категория каталога города (раздел или категория) и признак.

    Одна реализация для ленты (`views.listings_for`) и главной портала (T-8.19).
    Неизвестное значение фильтр не включает.
    """
    from apps.core import city_categories

    if city_category:
        keys = city_categories.keys_for_filter(city_category)
        if keys:
            qs = qs.filter(city_category__in=keys)
    if city_tag and city_categories.normalize_tags([city_tag]):
        qs = qs.filter(city_tags__contains=[city_tag])
    return qs


class ListingQuerySet(models.QuerySet):
    def public(self):
        """T-8.6: то, что видит посетитель каталога города (единственная точка чтения).

        Активные, не скрытые модерацией и не принадлежащие бизнесу, который СЕЙЧАС не
        может быть в каталоге (приостановлен, выключен, без согласия, почта не
        подтверждена) — фильтр по живому состоянию тенанта, без ресинка: правка в
        админке действует сразу. Сироты без тенанта не отбрасываются (их чистит синк).
        """
        from django.db.models import Q
        from django.utils import timezone

        from .visibility import withheld_schemas

        # Истёкшее не показываем в момент запроса: beat снимает листинг с задержкой
        # до нескольких минут (а при сбое — дольше), ТЗ 2.0 §8 требует проверки сразу.
        now = timezone.now()
        return (
            self.filter(is_active=True, hidden_at__isnull=True)
            .filter(Q(ends_at__isnull=True) | Q(ends_at__gt=now))
            # Блок Е1 (T-8.26 S4): событие без конца с прошедшим стартом — вон на ВСЕХ
            # путях (страница бизнеса, избранное, shortlist). С `ends_at` идущее событие
            # отсекает фильтр выше по концу. У прочих видов starts_at — начало окна.
            .exclude(listing_kind=self.model.KIND_EVENT, starts_at__lt=now, ends_at__isnull=True)
            .exclude(tenant_schema__in=withheld_schemas())
        )


def _is_platform_host(host) -> bool:
    """Хост наш (поддомен платформы или подтверждённый домен бизнеса)? Fail-closed (ревью
    Г1): без реестра хостов чужим считаем всё, кроме поддоменов платформы — на сайт
    владельца (визитка «eintrag») не утекают `hl`/`cl`."""
    from django.conf import settings

    from apps.tenants.hosts import known_hosts

    host = (host or "").lower()
    base = (getattr(settings, "TENANT_DOMAIN_BASE", "") or "").lower()
    if base and (host == base or host.endswith("." + base)):
        return True
    hosts = known_hosts()
    return host in hosts


class AggregatorListing(I18nMixin, models.Model):
    # Вид листинга (A5/A6): акция / размещение по ночам / событие. Один пул, один
    # шаблон карточки; цена/дата/detail_url наполняются по-разному в sync-задачах.
    KIND_PROMOTION = "promotion"
    KIND_STAY = "stay"
    KIND_EVENT = "event"
    KIND_MENU = "menu"  # MEN-5: набор меню (кейтеринг/гастро) — Combo
    # T-8.11: каталог города = все предложения бизнеса, не только акции.
    KIND_PRODUCT = "product"
    KIND_SERVICE = "service"
    KIND_BUSINESS = "business"
    KINDS = [
        (KIND_PROMOTION, _("Promotion")),
        (KIND_STAY, _("Stay")),
        (KIND_EVENT, _("Event")),
        (KIND_MENU, _("Menu")),
        (KIND_PRODUCT, _("Produkt")),
        (KIND_SERVICE, _("Dienstleistung")),
        (KIND_BUSINESS, _("Unternehmen")),
    ]
    # Виды «предложений» — лента портала по умолчанию (без ?kind=): товары одного
    # магазина иначе вытеснили бы акции всех остальных.
    OFFER_KINDS = (KIND_PROMOTION, KIND_STAY, KIND_EVENT, KIND_MENU)

    AVAILABILITY_SOLD_OUT = "sold_out"
    AVAILABILITY_ON_REQUEST = "on_request"

    # --- источник (тенант + объект) ---
    tenant_schema = models.CharField(max_length=63)
    tenant_slug = models.SlugField(max_length=100)
    business_name = models.CharField(max_length=200)
    business_type = models.CharField(max_length=50, blank=True)
    city = models.CharField(max_length=100, blank=True)
    # T-8.17: slug района (apps.core.districts) — чипы и страницы районов портала.
    district = models.CharField(max_length=100, blank=True)
    # T-8.15: листинг демо-бизнеса — скрыт на настоящих порталах, бейдж «Demo».
    is_demo = models.BooleanField(default=False)
    # R2b: направление/тема для event-листингов (yoga/meditation/…; пусто у
    # promotion/stay). Фильтр «по каталогам/направлениям» в агрегаторе.
    category = models.CharField(max_length=30, blank=True)
    # T-8.13a: ЕДИНАЯ категория каталога города (слаг `core/city_categories`) и
    # признаки — у всех видов листинга. `category` выше остаётся темой события.
    city_category = models.CharField(max_length=40, blank=True, default="", db_index=True)
    city_tags = models.JSONField(default=list, blank=True)
    listing_kind = models.CharField(max_length=20, choices=KINDS, default=KIND_PROMOTION)
    # str(pk) объекта-источника: promo_uuid / StayUnit.pk / Event.pk. Единый ключ
    # листинга вместе с (tenant_schema, listing_kind).
    source_ref = models.CharField(max_length=64, blank=True)
    # Legacy-ключ акций (== source_ref для promotion); nullable — у stay/event пусто.
    promo_uuid = models.UUIDField(null=True, blank=True)

    # --- денормализованная карточка ---
    title = models.JSONField(default=dict)  # {"de": "...", "en": "..."}
    teaser = models.JSONField(default=dict)
    image = models.JSONField(default=dict, blank=True)  # FileRef-envelope
    currency = models.CharField(max_length=3, default="EUR")
    old_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    new_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    discount_percent = models.PositiveSmallIntegerField(null=True, blank=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    detail_url = models.URLField()

    # Гео (G8c): denorm координат бизнеса из Tenant (для карты + «рядом»).
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)

    # MEN-5 (kind=menu): атрибуты набора меню для карточки и фильтров агрегатора.
    # Решения владельца 2026-08-13: цена = базовая сборка «ab X €/Gast», мин.
    # заказ ПОКАЗЫВАЕМ прямо в карточке, блюда отдаём в поиск.
    price_per_person = models.BooleanField(default=False)
    min_persons = models.PositiveSmallIntegerField(default=0)
    event_types = models.JSONField(default=list, blank=True)  # поводы («Hochzeit»)
    diets = models.JSONField(default=list, blank=True)  # объединение диет состава
    # Названия блюд состава — «блюда наружу»: `?q=Rinderfilet` находит карточку
    # набора, не плодя отдельный kind="dish".
    dish_names = models.JSONField(default=list, blank=True)
    # T-8.26 п.5c: размеры (UPPER) и цвета активных вариантов товара — поиск по «Koralle»
    # и фильтр «Größe» (?groesse=M → variant_terms__contains). Только kind=product.
    variant_terms = models.JSONField(default=list, blank=True)

    # T-8.11: наличие товара («" — есть или не учитывается) и бейдж «Neu».
    availability = models.CharField(max_length=20, blank=True, default="")
    is_new = models.BooleanField(default=False)
    # PH-9 (портал, 2026-11-05): что делает кнопка акции (promotions.response: coupon/
    # reserve/buy/inquire/booking/show) и сколько осталось по лимиту — карточка портала
    # пишет «Coupon holen / Zurücklegen» и «noch N Stück» как на витрине. "" / None —
    # не акция или без лимита.
    action = models.CharField(max_length=20, blank=True, default="")
    remaining = models.PositiveIntegerField(null=True, blank=True)
    # SF-8a: что за референс у зачёркнутой `old_price` — чтобы портал/фид печатали
    # то же, что витрина: «UVP» (чужая рекомендация производителя) или низшая цена
    # 30 дней до акции (§ 11 PAngV, SF-7). "" = референса нет / не объявляем.
    PRICE_REFERENCES = [
        ("", ""),
        ("uvp", "UVP"),
        ("lowest30", _("Lowest price in the last 30 days")),
    ]
    price_reference = models.CharField(
        max_length=10, blank=True, default="", choices=PRICE_REFERENCES
    )

    # В2: условие цены акции («2. Stück −50 %») — {kind, n, pay, percent, note}; {} = цена
    # штуки честная. Пока условие есть, new_price — обычная цена штуки, без скидки.
    price_condition = models.JSONField(default=dict, blank=True)
    # В4: состояние товара (код `catalog.Product.CONDITION_CHOICES`; "" = не указано) и
    # примечание {locale: text}. Без choices: расширение каталога не трогает общую таблицу.
    item_condition = models.CharField(max_length=20, blank=True, default="")
    item_condition_note = models.JSONField(default=dict, blank=True)
    # T-8.10d D-1a: марка товара (свой листинг товара или товар-цель акции; у mystery/
    # surprise — пусто, марка раскрыла бы товар). Ищется полнотекстом и фильтром ?marke=.
    brand = models.CharField(max_length=120, blank=True, default="")
    # SHP-6: как бизнес отдаёт товар — ["pickup", "courier", "carrier"] (включённые способы
    # доставки); метка «Abholung · Liefert · Versand» на странице предложения. Пусто — не знаем.
    fulfilment = models.JSONField(default=list, blank=True)

    is_surprise = models.BooleanField(default=False)  # Überraschungstüte (Track B2)
    # Платное продвижение (P2.4a): до этого момента листинг закреплён сверху
    # выдачи с бейджем «Empfohlen». Срок ставит супер-админ (P2.4b добавит
    # самообслуживание через Stripe). sync_listing поле не трогает.
    featured_until = models.DateTimeField(null=True, blank=True, db_index=True)
    # Персистентная идемпотентность featured-платежа: ref последнего применённого
    # платежа (payment_intent). Тот же платёж не продлевает срок повторно даже при
    # потере Redis-дедупа по event.id (аудит 2026-07-01).
    featured_payment_ref = models.CharField(max_length=255, blank=True, default="")
    # D2.3: owner-аналитика продвижения — считаем ТОЛЬКО пока позиция featured
    # (показы: рендер блока split_featured; клики: редирект-счётчик). Кумулятивно
    # по всем оплаченным окнам — владелец видит суммарный эффект.
    featured_impressions = models.PositiveIntegerField(default=0)
    featured_clicks = models.PositiveIntegerField(default=0)
    # T-8.20: поисковый индекс (apps/aggregator/search_index.py) — вектор с весами A–D
    # и свёрнутый текст для поиска опечаток. Пишутся только индексатором (save()).
    search_vector = SearchVectorField(null=True, editable=False)
    search_text = models.TextField(default="", blank=True, editable=False)
    is_active = models.BooleanField(default=True)
    # T-8.6: скрыто модерацией (вручную или авто — три жалобы). Синк поле НЕ трогает
    # (как featured_until), поэтому скрытие переживает правки акции владельцем.
    hidden_at = models.DateTimeField(null=True, blank=True)
    hidden_reason = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ListingQuerySet.as_manager()

    class Meta:
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant_schema", "listing_kind", "source_ref"],
                name="agg_listing_src_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["city", "is_active"], name="agg_city_active_idx"),
            models.Index(fields=["business_type", "city"], name="agg_btype_city_idx"),
            models.Index(fields=["listing_kind", "is_active"], name="agg_kind_active_idx"),
            models.Index(fields=["category", "is_active"], name="agg_category_active_idx"),
            # T-8.7: новинки одного бизнеса для подписок «Folgen».
            models.Index(fields=["tenant_schema", "created_at"], name="agg_schema_created_idx"),
            GinIndex(fields=["search_vector"], name="agg_search_vector_gin"),
            # T-8.20: «часть слова» (LIKE) и опечатки (%>) — по trigram-индексу.
            GinIndex(
                fields=["search_text"], name="agg_search_text_trgm", opclasses=["gin_trgm_ops"]
            ),
        ]

    def __str__(self):
        return f"{self.business_name}: {(self.title or {}).get('de') or self.promo_uuid}"

    def save(self, *args, **kwargs):
        # Инвариант: source_ref — единый ключ источника. У акций он равен
        # str(promo_uuid); выводим автоматически, если задан только legacy-uuid.
        if not self.source_ref and self.promo_uuid:
            self.source_ref = str(self.promo_uuid)
        # T-8.20: индекс поиска — после каждой записи индексируемых полей, в той же
        # транзакции (сбой не оставит листинг без вектора). Массовые .update() этих полей
        # обязаны звать search_index.refresh (refresh_tenant_fields).
        from django.db import router, transaction

        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        fields = kwargs.get("update_fields")
        with transaction.atomic(using=using):
            super().save(*args, **kwargs)
            if fields is None or set(fields) & search_index.INDEXED_FIELDS:
                search_index.refresh_listing(self, using=using)

    @property
    def title_text(self) -> str:
        return self.get_i18n("title")

    @property
    def teaser_text(self) -> str:
        return self.get_i18n("teaser")

    @property
    def district_name(self) -> str:
        """T-8.17: подпись района для карточки (slug → «Gräfrath»)."""
        if not self.district:
            return ""
        from apps.core import districts

        return districts.label(self.city, self.district)

    @property
    def price_is_from(self) -> bool:
        """FB-34.70.0: `new_price` — меньшая из разных цен (виды билета) → печатать с «ab»."""
        from apps.core import price_conditions

        cond = self.price_condition
        return isinstance(cond, dict) and cond.get("kind") == price_conditions.FROM

    @property
    def price_condition_label(self) -> str:
        """В2: подпись условия цены на языке посетителя («2. Stück −50 %») или ""."""
        cond = self.price_condition if isinstance(self.price_condition, dict) else {}
        if not cond:
            return ""
        from apps.core import price_conditions

        return price_conditions.label(cond, cond.get("percent"))

    @property
    def item_condition_label(self) -> str:
        """В4: подпись состояния товара («Retoure – geprüft») или ""."""
        if not self.item_condition:
            return ""
        from apps.catalog.models import Product

        return str(dict(Product.CONDITION_CHOICES).get(self.item_condition, ""))

    @property
    def item_condition_note_text(self) -> str:
        from django.conf import settings
        from django.utils import translation

        note = self.item_condition_note if isinstance(self.item_condition_note, dict) else {}
        lang = translation.get_language() or settings.LANGUAGE_CODE
        return note.get(lang) or note.get(settings.LANGUAGE_CODE) or ""

    @property
    def item_condition_iri(self) -> str:
        """В4: schema.org itemCondition; пусто = «не указано» (не заявляем «новое»)."""
        if not self.item_condition:
            return ""
        from apps.core.sellable import ITEM_CONDITION

        return ITEM_CONDITION.get(self.item_condition, "")

    def with_channel(self, ch: str, lang: str = "", listing_ref: bool = False) -> str:
        """T-8.8: ссылка на сайт бизнеса с атрибуцией канала `?ch=<ch>`.

        Витрина несёт канал скрытыми полями форм и Referer'ом (V5-5, `core.attribution`,
        без cookie) до резерва, купона, заказа и счётчика просмотров по каналам.
        Уже заданный канал не дублируем.
        Для JSON-LD/SEO — чистый detail_url."""
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

        url = self.detail_url or ""
        if not url:
            return url
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return ""  # защита в глубину: в href уходит только http(s)
        query = parse_qsl(parts.query, keep_blank_values=True)
        if not any(k == "ch" for k, _v in query):
            query.append(("ch", ch))
        # T-8.27d: позиция визитки ведёт на ЧУЖОЙ сайт владельца — туда только канал
        # (он видит источник в своей аналитике), без языка портала и номера листинга.
        if not _is_platform_host(parts.hostname):
            return urlunsplit(parts._replace(query=urlencode(query)))
        # Блок Б4: язык портала едет на сайт продавца (`hl`, не `lang` — тот занят
        # фильтром языка событий); витрина примет его, только если он у бизнеса включён.
        if lang and not any(k == "hl" for k, _v in query):
            query.append(("hl", lang))
        # В5 V5-2: переход через счётчик портала несёт и листинг (`cl`) — по нему
        # V5-5 атрибутирует обращение/сделку конкретному предложению. Только по запросу:
        # фид, сводка и `portal_url` остаются прежними.
        if listing_ref and self.pk and not any(k == "cl" for k, _v in query):
            query.append(("cl", str(self.pk)))
        return urlunsplit(parts._replace(query=urlencode(query)))

    @property
    def portal_url(self) -> str:
        """T-8.6: ссылка с каталога города на бизнес с атрибуцией `?ch=portal`;
        блок Б4 — плюс язык, на котором открыт портал (`&hl=`)."""
        from django.utils import translation

        return self.with_channel("portal", lang=translation.get_language() or "")

    @property
    def is_featured_now(self) -> bool:
        from django.utils import timezone

        return bool(self.featured_until and self.featured_until > timezone.now())


class ListingReport(models.Model):
    """T-8.6 «Melden»: жалоба посетителя на карточку каталога города.

    Постмодерация: жалобы копятся в очереди админки; три открытые жалобы с разных
    адресов скрывают карточку до решения модератора (`AUTO_HIDE_AT`).
    """

    # SEC-F-M3: 5 разных сетей (было 3 адреса — хватало трёх телефонов конкурента).
    AUTO_HIDE_AT = 5
    # D2b (T-8.10e): машинная пометка «Text-Check» — не голос жалоб (в ip_hash).
    AUTO_MARKER = "auto"

    REASON_WRONG = "wrong"
    REASON_EXPIRED = "expired"
    REASON_OFFENSIVE = "offensive"
    REASON_SPAM = "spam"
    REASON_OTHER = "other"
    REASONS = [
        (REASON_WRONG, _("Falsche Angaben")),
        (REASON_EXPIRED, _("Angebot gibt es nicht mehr")),
        (REASON_OFFENSIVE, _("Anstößig oder rechtswidrig")),
        (REASON_SPAM, _("Spam oder Betrug")),
        (REASON_OTHER, _("Sonstiges")),
    ]
    STATUS_OPEN = "open"
    STATUS_RESOLVED = "resolved"
    STATUSES = [(STATUS_OPEN, _("Offen")), (STATUS_RESOLVED, _("Erledigt"))]

    listing = models.ForeignKey(AggregatorListing, on_delete=models.CASCADE, related_name="reports")
    reason = models.CharField(max_length=20, choices=REASONS)
    message = models.TextField(blank=True, default="", max_length=1000)
    # Хэш IP (не сам адрес) — только чтобы считать РАЗНЫЕ голоса для автоскрытия.
    ip_hash = models.CharField(max_length=64, blank=True, default="")
    status = models.CharField(max_length=10, choices=STATUSES, default=STATUS_OPEN)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "-created_at"], name="agg_report_queue_idx")]

    def __str__(self):
        return f"{self.get_reason_display()} — {self.listing}"


class SearchQueryLog(models.Model):
    """T-8.21: журнал поиска каталога города — АГРЕГАТ «день × запрос × город × поверхность».

    Без персональных данных: ни IP, ни пользователя, ни сессии, ни времени внутри дня
    (план Р-2; замок `test_model_has_no_personal_fields`). Только для платформы (админка
    public, суперпользователь). Пишет `search_log.log()`, чистит beat `purge_search_log`.
    """

    SURFACE_PORTAL = "portal"
    SURFACE_ENTDECKEN = "entdecken"
    SURFACE_MCP = "mcp"  # T-8.10f: ассистенты (Claude/ChatGPT) через MCP-сервер портала
    SURFACES = [
        (SURFACE_PORTAL, _("Stadtportal")),
        (SURFACE_ENTDECKEN, _("Entdecken")),
        (SURFACE_MCP, _("Assistenten (KI)")),
        ("telegram", _("Telegram-Bot")),  # T-8.28
    ]
    MODES = [
        ("none", _("Nur Filter")),
        ("fts", _("Volltext")),
        ("trigram", _("Ähnliche Schreibweise")),
        ("empty", _("Leere Anfrage")),
    ]

    day = models.DateField(verbose_name=_("Tag"))
    surface = models.CharField(max_length=12, choices=SURFACES, verbose_name=_("Oberfläche"))
    # Строка, не FK: NULL в unique-ключе ломал бы агрегацию, а история переживает портал.
    portal_host = models.CharField(max_length=253, blank=True, default="", verbose_name=_("Portal"))
    city = models.CharField(max_length=100, blank=True, default="", verbose_name=_("Stadt"))
    lang = models.CharField(max_length=8, blank=True, default="", verbose_name=_("Sprache"))
    query_norm = models.CharField(
        max_length=100, blank=True, default="", verbose_name=_("Suchbegriff")
    )
    filters_key = models.CharField(max_length=255, blank=True, default="")
    filters = models.JSONField(default=dict, blank=True, verbose_name=_("Filter"))
    searches = models.PositiveIntegerField(default=0, verbose_name=_("Suchen"))
    zero_results = models.PositiveIntegerField(default=0, verbose_name=_("Ohne Treffer"))
    # Нашлось только по похожему написанию — кандидат в словарь синонимов.
    trigram_hits = models.PositiveIntegerField(default=0, verbose_name=_("Nur Tippfehler-Treffer"))
    last_mode = models.CharField(
        max_length=10, choices=MODES, default="none", verbose_name=_("Modus")
    )
    last_results = models.PositiveIntegerField(default=0, verbose_name=_("Treffer (zuletzt)"))

    class Meta:
        verbose_name = _("Suchanfrage (Stadtkatalog)")
        verbose_name_plural = _("Suchanfragen (Stadtkatalog)")
        ordering = ["-day", "-searches"]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "day",
                    "surface",
                    "portal_host",
                    "city",
                    "lang",
                    "query_norm",
                    "filters_key",
                ],
                name="agg_searchlog_uniq",
            )
        ]
        # Индекс только по дню: purge и сортировка админки; второй колонки (zero_results)
        # нет осознанно — она меняется в каждом «ничего не найдено» и ломала бы HOT-апдейты.
        indexes = [models.Index(fields=["-day"], name="agg_searchlog_day_idx")]

    def __str__(self):
        return f"{self.day} «{self.query_norm}» ×{self.searches}"


class PortalStat(models.Model):
    """В5: учёт результатов каталога города — АГРЕГАТ «день × бизнес × предложение ×
    действие × канал» (план docs/v5-portal-analytics-plan-2026-10-17.md).

    Без персональных данных: ни IP, ни UA, ни сессии, ни времени внутри дня (замок
    `test_model_has_no_personal_fields`). Повторы одного посетителя за день отсекает
    `portal_stats` суточной солью в кэше — в БД она не попадает. Ключ листинга —
    строка `(tenant_schema, listing_kind, source_ref)`, а не FK: листинг пересоздаётся
    синком, история переживает; `listing_kind=""` — строка бизнеса целиком.
    """

    ACTIONS = [
        ("impression", _("In Listen gesehen")),
        ("view", _("Angebot geöffnet")),
        ("click", _("Weiter zu Ihnen")),
        ("contact", _("Kontakt aufgenommen")),
        ("deal", _("Bestellungen & Anfragen")),
    ]
    ACTIONS_CODES = [code for code, _label in ACTIONS]
    CHANNELS = [
        ("portal", _("Stadtportal")),
        ("entdecken", _("Entdecken")),
        ("mcp", _("Assistenten (KI)")),  # T-8.10f
        ("telegram", _("Telegram-Bot")),  # T-8.28: ссылки из бота портала
    ]
    CHANNEL_CODES = [code for code, _label in CHANNELS]

    day = models.DateField(verbose_name=_("Tag"))
    tenant_schema = models.CharField(max_length=63, verbose_name=_("Betrieb"))
    listing_kind = models.CharField(max_length=20, blank=True, default="")
    source_ref = models.CharField(max_length=64, blank=True, default="")
    # Только для заголовка на экране — НЕ FK (листинг пересоздаётся синком).
    listing_id = models.IntegerField(null=True, blank=True)
    action = models.CharField(max_length=12, choices=ACTIONS, verbose_name=_("Aktion"))
    channel = models.CharField(max_length=12, choices=CHANNELS, verbose_name=_("Kanal"))
    is_demo = models.BooleanField(default=False, verbose_name=_("Demo"))
    count = models.PositiveIntegerField(default=0, verbose_name=_("Anzahl"))

    class Meta:
        verbose_name = _("Besuch aus dem Stadtportal")
        verbose_name_plural = _("Besuche aus dem Stadtportal")
        ordering = ["-day", "-count"]
        # Ключ начинается с бизнеса — он же обслуживает экран владельца
        # (`tenant_schema = ? AND day >= ?`), отдельный индекс не нужен (database-ревью).
        constraints = [
            models.UniqueConstraint(
                fields=["tenant_schema", "day", "action", "channel", "listing_kind", "source_ref"],
                name="agg_pstat_uniq",
            )
        ]
        # `count` не в индексе, но HOT ещё требует места на странице — его даёт fillfactor
        # 75 в миграции 0030. Индекс по дню — для чистки и фильтров админки.
        indexes = [models.Index(fields=["day"], name="agg_pstat_day_idx")]

    def __str__(self):
        return f"{self.day} {self.tenant_schema} {self.action} ×{self.count}"


class PortalOperator(models.Model):
    """T-8.35: оператор городского портала — для Impressum (§ 5 DDG), Datenschutz (ответственный,
    Art. 13 DSGVO) и контакта DSA (Art. 11/12). Реквизиты вписывает владелец в админке — в git
    их нет. Один оператор может вести несколько порталов (задел T-8.12)."""

    name = models.CharField("Name / Firma", max_length=200)
    legal_form = models.CharField(
        "Rechtsform", max_length=60, blank=True, help_text="z. B. Einzelunternehmen, GmbH, UG"
    )
    representative = models.CharField(
        "Vertretungsberechtigt", max_length=200, blank=True, help_text="bei GmbH/UG/AG/e. V."
    )
    street = models.CharField("Straße und Hausnummer", max_length=200, blank=True)
    zip_city = models.CharField("PLZ und Ort", max_length=120, blank=True)
    country = models.CharField("Land", max_length=60, blank=True, default="Deutschland")
    email = models.EmailField("E-Mail", blank=True)
    phone = models.CharField("Telefon", max_length=40, blank=True)
    register = models.CharField(
        "Registereintrag",
        max_length=200,
        blank=True,
        help_text="z. B. Amtsgericht Wuppertal, HRB 12345",
    )
    vat_id = models.CharField("USt-IdNr.", max_length=20, blank=True)
    responsible_mstv = models.TextField(
        "Verantwortlich i. S. d. § 18 Abs. 2 MStV",
        blank=True,
        help_text="Name und Anschrift; leer = wie Betreiber",
    )
    dsa_email = models.EmailField(
        "Kontaktstelle DSA (Art. 11/12)", blank=True, help_text="leer = E-Mail des Betreibers"
    )
    supervisory_authority = models.TextField(
        "Datenschutz-Aufsichtsbehörde",
        blank=True,
        help_text="zuständig nach Sitz des Betreibers, z. B. LDI NRW",
    )
    reviewed_at = models.DateField(
        "Rechtstexte geprüft am",
        null=True,
        blank=True,
        help_text="erst nach Prüfung durch Rechtsanwalt setzen — sonst „Entwurf“",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Portal operator"
        verbose_name_plural = "Portal operators"

    def __str__(self):
        return self.name


class AggregatorPortal(I18nMixin, models.Model):
    """Брендированный мульти-доменный портал над пулом AggregatorListing (P2.1).

    Привязан к своему хосту (поддомен *.siteadaptor.de или custom-домен) и сужает
    выдачу по городу и/или типу бизнеса. Резолвер (apps.aggregator.middleware)
    сопоставляет request.get_host() → портал: кладёт его в request.portal и
    подменяет request.urlconf на config.urls_portal (страницы — portal_views).
    SHARED (public-схема), как и листинги.
    """

    KIND_CITY = "city"
    KIND_VERTICAL = "vertical"
    KIND_COMBO = "combo"
    KIND_THEME = "theme"  # T-8.14: тематический портал (признаки/разделы)
    KINDS = [
        (KIND_CITY, _("City")),
        (KIND_VERTICAL, _("Vertical")),
        (KIND_COMBO, _("City + type")),
        (KIND_THEME, _("Thema")),
    ]

    host = models.CharField(max_length=253, unique=True)  # полный хост — ключ резолвера
    kind = models.CharField(max_length=20, choices=KINDS, default=KIND_CITY)

    # Фильтры выдачи. Любой может быть пустым (тогда портал шире по этой оси).
    city = models.CharField(max_length=100, blank=True)
    business_type = models.CharField(max_length=50, blank=True, choices=Tenant.BUSINESS_TYPES)
    # T-8.14: тема — признаки («любой из») и разделы/категории каталога города («любой
    # из»); между осями — И, пустая ось не ограничивает. Читает `portal_scope`.
    theme_tags = models.JSONField(default=list, blank=True)
    theme_categories = models.JSONField(default=list, blank=True)

    # Брендинг (i18n-JSON {"de": "...", "en": "..."}).
    title = models.JSONField(default=dict)
    tagline = models.JSONField(default=dict, blank=True)
    intro = models.JSONField(default=dict, blank=True)
    logo_url = models.URLField(blank=True)
    primary_color = models.CharField(max_length=7, default="#111827")
    # T-8.15: показывать листинги демо-бизнесов (превью для партнёров до запуска).
    # Новый портал по умолчанию честный — только настоящие бизнесы.
    show_demo = models.BooleanField(default=False)
    # T-8.35: кто отвечает за портал (Rechtliches). Пусто — страницы «Entwurf».
    operator = models.ForeignKey(
        PortalOperator, null=True, blank=True, on_delete=models.PROTECT, related_name="portals"
    )

    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["host"]
        indexes = [
            models.Index(fields=["is_active"], name="agg_portal_active_idx"),
        ]

    def __str__(self):
        scope = self.city or (self.get_business_type_display() if self.business_type else "") or "—"
        return f"{self.host} ({scope})"

    def clean(self):
        """T-8.14: тема — только известные ключи справочника (иначе молча пустая выдача)."""
        from django.core.exceptions import ValidationError

        from apps.core import city_categories

        errors = {}
        raw_tags = self.theme_tags if isinstance(self.theme_tags, list) else []
        raw_cats = self.theme_categories if isinstance(self.theme_categories, list) else []
        if not isinstance(self.theme_tags, list | type(None)):
            errors["theme_tags"] = _("Erwartet wird eine Liste.")
        if not isinstance(self.theme_categories, list | type(None)):
            errors["theme_categories"] = _("Erwartet wird eine Liste.")
        tags = [str(v).strip() for v in raw_tags if str(v).strip()]
        known_tags = city_categories.normalize_tags(tags)
        bad = [t for t in tags if t not in known_tags]
        if bad:
            errors["theme_tags"] = _("Unbekannte Merkmale: %(keys)s") % {"keys": ", ".join(bad)}
        cats = [str(v).strip() for v in raw_cats if str(v).strip()]
        bad = [c for c in cats if not city_categories.keys_for_filter(c)]
        if bad:
            errors["theme_categories"] = _("Unbekannte Bereiche: %(keys)s") % {
                "keys": ", ".join(bad)
            }
        if errors:
            raise ValidationError(errors)
        self.theme_tags = list(dict.fromkeys(known_tags))
        self.theme_categories = list(dict.fromkeys(cats))

    @property
    def theme_summary(self) -> str:
        from apps.core import city_categories

        parts = [city_categories.tag_label(t) for t in self.theme_tags or []]
        parts += [city_categories.label(c) for c in self.theme_categories or []]
        return ", ".join(str(p) for p in parts)

    @property
    def title_text(self) -> str:
        return self.get_i18n("title")

    @property
    def tagline_text(self) -> str:
        return self.get_i18n("tagline")

    @property
    def intro_text(self) -> str:
        return self.get_i18n("intro")


class PortalBot(models.Model):
    """Telegram-бот портала агрегатора (TG4, SHARED/public).

    Один бот на портал; webhook на хосте портала /tg/<secret>/. На /start бот
    открывает выдачу портала как Telegram Mini App. Токен из @BotFather задаётся
    в unfold-админке (порталы — admin/команда-managed, кабинета у них нет).
    """

    portal = models.OneToOneField(
        AggregatorPortal, on_delete=models.CASCADE, related_name="telegram_bot"
    )
    # SEC-G10: токен бота шифруется at-rest (как у TelegramBot бизнеса).
    token = EncryptedTextField(blank=True)
    bot_username = models.CharField(max_length=64, blank=True)
    webhook_secret = models.CharField(max_length=48, blank=True)
    is_active = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.portal.host}: {self.bot_username or 'bot'}"

    def save(self, *args, **kwargs):
        if not self.webhook_secret:
            import secrets

            self.webhook_secret = secrets.token_urlsafe(24)
        super().save(*args, **kwargs)


class PortalUser(models.Model):
    """Клиентская идентичность на порталах (P2.3, SHARED/public).

    Конечный потребитель агрегатора — НЕ django.contrib.auth.User (те — владельцы
    бизнесов в tenant-схемах). Входит по magic-link (apps.aggregator.auth):
    пароля нет, переход по ссылке из письма = подтверждение email. Живёт в
    лёгкой сессии (request.session["portal_user_id"]). Cross-tenant: один
    аккаунт видит свои данные по всем бизнесам (брони подтянутся в P2.3c по
    email-связке с per-tenant Customer).
    """

    # T-8.28: житель из Telegram-бота портала — без почты (NULL уникальности не мешает).
    email = models.EmailField(unique=True, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    # Центральная отписка от писем бизнесов (P2.3d): источник истины для
    # порталов; синхронизируется в per-tenant Customer.unsubscribed задачей
    # apply_marketing_opt_out. Транзакционные письма (бронь) идут всегда.
    marketing_opt_out = models.BooleanField(default=False)
    last_login_at = models.DateTimeField(null=True, blank=True)
    # T-8.7: язык писем портала (сводка «Folgen»); пусто → de. Язык ТЕНАНТА тут неверен.
    locale = models.CharField(max_length=10, blank=True, default="")
    # T-8.7: случайный токен управления всеми подписками (ссылка из письма без входа).
    follow_token = models.CharField(max_length=64, unique=True, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.email or f"telegram #{self.pk}"


class PortalChat(models.Model):
    """T-8.28: личный чат жителя с ботом портала (SHARED/public).

    Заводится только когда житель подписывается («Folgen») — поиск в чате ничего не
    хранит. Один `PortalUser` на пару «бот + чат»; сообщения идут только через бот того
    портала, где подписались. Удаление — `/daten_loeschen` (каскадом подписки и сводки).
    """

    bot = models.ForeignKey(PortalBot, on_delete=models.CASCADE, related_name="chats")
    chat_id = models.BigIntegerField()
    user = models.OneToOneField(PortalUser, on_delete=models.CASCADE, related_name="portal_chat")
    locale = models.CharField(max_length=10, blank=True, default="")
    blocked_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    # T-8.10h H-7i (Art. 18): житель приостановил сводки — подписки целы, сообщений нет.
    paused_at = models.DateTimeField(null=True, blank=True)
    # H-7i (Art. 16): язык выбран явно в /berichtigen — тогда он сильнее языка Telegram
    # (иначе `locale` — лишь язык первого контакта и не должен «залипать»).
    locale_chosen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["bot", "chat_id"], name="portal_chat_uniq"),
        ]

    def __str__(self):
        return f"{self.bot_id}:{self.pk}"


class FavoriteListing(models.Model):
    """Избранное клиента портала (P2.3b, SHARED/public).

    CASCADE по листингу сознательно: листинг исчезает из агрегатора вместе с
    завершением акции — «сохранённое предложение» по природе временное.
    """

    user = models.ForeignKey(PortalUser, on_delete=models.CASCADE, related_name="favorites")
    listing = models.ForeignKey(
        AggregatorListing, on_delete=models.CASCADE, related_name="favorited_by"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["user", "listing"], name="favorite_uniq"),
        ]

    def __str__(self):
        return f"{self.user.email} → {self.listing_id}"


class FollowSubscription(models.Model):
    """T-8.7 «Folgen»: подписка жителя на бизнес / раздел справочника / район (SHARED).

    Строка появляется ТОЛЬКО после подтверждения (Double-Opt-In, UWG §7): до клика по
    ссылке из письма состояние живёт в подписанном токене, в БД ничего нет.
    `confirmed_at` + `source_host` — доказательство согласия (Art. 7 DSGVO).
    Не путать с биллинговой подпиской тенанта (`apps.billing`).
    """

    TARGET_BUSINESS = "business"
    TARGET_SECTION = "section"
    TARGET_DISTRICT = "district"
    # T-8.10d: подписка на набор фильтров поиска (район, категория, слово, марка, компания…).
    TARGET_QUERY = "query"
    # NT-A1: отдельная категория справочника, признак (vegan/halal/…) и марка товара.
    TARGET_CATEGORY = "category"
    TARGET_TAG = "tag"
    TARGET_BRAND = "brand"
    TARGETS = [
        (TARGET_BUSINESS, _("Unternehmen")),
        (TARGET_SECTION, _("Bereich")),
        (TARGET_DISTRICT, _("Stadtteil")),
        (TARGET_QUERY, _("Suche")),
        (TARGET_CATEGORY, _("Kategorie")),
        (TARGET_TAG, _("Merkmal")),
        (TARGET_BRAND, _("Marke")),
    ]
    FREQ_DAILY = "daily"
    FREQ_WEEKLY = "weekly"
    FREQ_INSTANT = "instant"
    FREQUENCIES = [
        (FREQ_DAILY, _("Täglich")),
        (FREQ_WEEKLY, _("Wöchentlich")),
        (FREQ_INSTANT, _("Sofort")),
    ]
    CHANNEL_EMAIL = "email"
    CHANNEL_TELEGRAM = "telegram"  # Р-7: шов, канал не реализован
    CHANNELS = [(CHANNEL_EMAIL, "E-Mail"), (CHANNEL_TELEGRAM, "Telegram")]

    user = models.ForeignKey(PortalUser, on_delete=models.CASCADE, related_name="follows")
    target_kind = models.CharField(max_length=20, choices=TARGETS)
    # schema_name бизнеса | ключ раздела/категории city_categories | slug района | sha256
    # набора (query) | ключ признака | марка (как в каталоге, сравнение без регистра)
    target_key = models.CharField(max_length=100)
    # T-8.10d: канонический набор фильтров {"v": 1, "p": [[ключ, значение], …]}; у прочих
    # видов пусто. Только публичные параметры поиска — без координат и радиуса.
    query = models.JSONField(default=dict, blank=True)
    # Город области раздела/района (districts.city_label); у бизнеса пусто.
    city = models.CharField(max_length=100, blank=True, default="")
    portal = models.ForeignKey(
        AggregatorPortal, on_delete=models.SET_NULL, null=True, blank=True, related_name="follows"
    )
    frequency = models.CharField(max_length=10, choices=FREQUENCIES, default=FREQ_DAILY)
    channel = models.CharField(max_length=10, choices=CHANNELS, default=CHANNEL_EMAIL)
    # Отписка от ЭТОЙ подписки одной ссылкой из письма.
    token = models.CharField(max_length=64, unique=True)
    confirmed_at = models.DateTimeField()
    source_host = models.CharField(max_length=253, blank=True, default="")
    last_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "target_kind", "target_key", "city", "channel"],
                name="follow_uniq",
            ),
            # «Sofort» — у бизнеса и у комбинации фильтров (Р-3, T-8.10d.1 P4): раздел/район/
            # категория — всегда сводкой.
            models.CheckConstraint(
                condition=~models.Q(frequency="instant")
                | models.Q(target_kind__in=("business", "query")),
                name="follow_instant_business_or_query",
            ),
            # T-8.10d: у подписки на поиск набор обязателен (иначе это «всё подряд»).
            models.CheckConstraint(
                condition=~models.Q(target_kind="query") | ~models.Q(query={}),
                name="follow_query_payload",
            ),
        ]
        indexes = [
            # Кто следит за бизнесом/разделом (instant-рассылка, админка). Индекс по
            # frequency/channel не заводим: 6 значений — планировщик его не возьмёт.
            models.Index(fields=["target_kind", "target_key"], name="follow_target_idx"),
        ]

    def __str__(self):
        return f"{self.user_id} → {self.target_kind}:{self.target_key}"


class FollowDigest(models.Model):
    """T-8.7: отправленная сводка (дедуп периода + ключи показанных элементов).

    Строка вставляется ДО отправки: unique(user, period_key) — второй прогон того же
    часа выходит по IntegrityError. `item_keys` («schema|kind|ref») закрывают повтор
    после пересоздания листинга синком. Чистится beat'ом через retention.
    """

    user = models.ForeignKey(PortalUser, on_delete=models.CASCADE, related_name="follow_digests")
    period_key = models.CharField(max_length=40)  # "d:2026-10-16" | "i:2026-10-16T08:15"
    item_keys = models.JSONField(default=list, blank=True)
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "period_key"], name="follow_digest_uniq"),
        ]
        indexes = [models.Index(fields=["sent_at"], name="follow_digest_sent_idx")]

    def __str__(self):
        return f"{self.user_id}:{self.period_key}"


class BusinessReview(models.Model):
    """Отзыв клиента портала о бизнесе (G8, SHARED/public).

    Привязан к бизнесу (tenant_schema), а не к отдельной акции — один автор
    (PortalUser) оставляет один отзыв на бизнес. T-8.35 R5: премодерация (pending →
    published/rejected решением оператора, `review_moderation`); супер-админ может скрыть
    (hidden). Агрегат — BusinessRating (только published).
    """

    STATUS_PUBLISHED = "published"
    STATUS_HIDDEN = "hidden"
    # T-8.35 R5 (решение владельца 2026-11-17): премодерация — новый/изменённый отзыв ждёт
    # решения оператора; бизнес видит очередь и может возразить (Einwand).
    STATUS_PENDING = "pending"
    STATUS_REJECTED = "rejected"
    STATUSES = [
        (STATUS_PUBLISHED, _("Published")),
        (STATUS_HIDDEN, _("Hidden")),
        (STATUS_PENDING, _("Pending review")),
        (STATUS_REJECTED, _("Rejected")),
    ]

    tenant_schema = models.CharField(max_length=63)
    tenant_slug = models.SlugField(max_length=100)
    business_name = models.CharField(max_length=200, blank=True)  # снимок для админки
    author = models.ForeignKey(PortalUser, on_delete=models.CASCADE, related_name="reviews")
    rating = models.PositiveSmallIntegerField()  # 1..5 (валидируется во вьюхе)
    comment = models.TextField(blank=True)
    # I18N-12: перевод ПОКАЗА (только демо; отзывы реальных гостей не переводим).
    comment_i18n = models.JSONField(default=dict, blank=True)
    # Решение 1а (2026-08-06): публичный ответ владельца — как у entity-отзывов
    # (CM-6.2); пишется из кабинета (вкладка «Über den Betrieb»), виден на портале.
    reply_text = models.TextField(blank=True, default="")
    replied_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=STATUS_PUBLISHED)
    # T-8.35 R5: решение модерации с обоснованием (DSA Art. 17) и возражение бизнеса.
    decision_reason = models.TextField("Begründung der Entscheidung", blank=True, default="")
    decided_at = models.DateTimeField(null=True, blank=True)
    objection_text = models.TextField("Einwand des Geschäfts", blank=True, default="")
    objection_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["author", "tenant_schema"], name="review_author_business_uniq"
            ),
        ]
        indexes = [
            models.Index(fields=["tenant_schema", "status"], name="review_business_status_idx"),
        ]

    def __str__(self):
        return f"{self.business_name or self.tenant_slug}: {self.rating}★"

    def comment_localized(self, locale: str | None = None) -> str:
        """I18N-12: показ отзыва на локали (заполняет только демо-сидер)."""
        from apps.core.models import resolve_overlay

        return resolve_overlay(self.comment, self.comment_i18n, locale)

    @property
    def stars(self) -> str:
        return "★" * self.rating + "☆" * (5 - self.rating)


class BusinessRating(models.Model):
    """Денормализованный агрегат рейтинга бизнеса (G8) — быстрые звёзды в выдаче.

    Одна строка на tenant_schema; пересчитывается при создании/модерации отзыва
    (apps.aggregator.reviews.recompute_rating). Листинги джойнятся по схеме.
    """

    tenant_schema = models.CharField(max_length=63, unique=True)
    avg_rating = models.DecimalField(max_digits=3, decimal_places=2, default=0)  # 0.00–5.00
    review_count = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.tenant_schema}: {self.avg_rating} ({self.review_count})"
