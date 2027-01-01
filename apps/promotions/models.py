"""Акции и резервирование (TENANT-схема).

Спецификация: phase1-plan-additions.md §3 + паттерны:
- state-machine.md — смена статусов только через PromotionSM/ReservationSM
- anti-oversell.md — атомарное списание остатка (см. services.py)

Прямые присваивания obj.status = ... запрещены — двигаем через FSM.
"""

import uuid
from decimal import ROUND_HALF_UP, Decimal

from django.contrib.postgres.indexes import GinIndex, OpClass
from django.db import models
from django.db.models.functions import Upper
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import I18nMixin, OwnStructureMixin, SoftDeleteMixin, TimestampedModel

_CENTS = Decimal("0.01")
MAX_DISCOUNT_PERCENT = 100  # 34-CR: больше — цена ниже нуля; проверяют форма акции и импорт


class Customer(TimestampedModel):
    """Покупатель. Создаётся при первой брони, переиспользуется по email.

    CRM-минимум (Track C3): клиентов можно заводить и вручную (без брони),
    вешать теги и заметки (apps.crm) — «клиент» не привязан к товару/заказу.
    """

    name = models.CharField(max_length=200)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    note = models.TextField(blank=True)
    tags = models.JSONField(default=list, blank=True)  # ["stammkunde", "vip", …]
    # CO-1 (корпоративный контур v1): привязка гостя к компании-справочнику.
    # Строковая ссылка — crm импортирует promotions, не наоборот.
    company = models.ForeignKey(
        "crm.Company",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="customers",
    )

    # CRM-lite (Track D / D1): откуда появилась запись и явное согласие на
    # маркетинг (UWG §7: рассылать можно только при opt-in; one-click отписка
    # unsubscribed — отдельный флаг и работает поверх).
    SOURCE_RESERVATION = "reservation"
    SOURCE_MANUAL = "manual"
    SOURCE_IMPORT = "import"
    SOURCE_ORDER = "order"  # Click & Collect (Track D / D2)
    CREATED_SOURCES = [
        (SOURCE_RESERVATION, _("Reservation")),
        (SOURCE_MANUAL, _("Manual")),
        (SOURCE_IMPORT, _("Import")),
        (SOURCE_ORDER, _("Order")),
    ]
    created_source = models.CharField(
        max_length=20, choices=CREATED_SOURCES, default=SOURCE_RESERVATION
    )
    marketing_opt_in = models.BooleanField(default=False)
    # G3: момент подтверждения согласия (Double-Opt-In, UWG §7) — доказательство.
    marketing_opt_in_at = models.DateTimeField(null=True, blank=True)
    # PMS-B2: день рождения (опционально, гость/владелец заполняют сами) —
    # питает «Geburtstagsgruß»-кампанию; DSGVO-purge обнуляет вместе с PII.
    birthday = models.DateField(null=True, blank=True)

    # быстрая отписка от писем (one-click): токен в ссылке + флаг
    unsubscribed = models.BooleanField(default=False)
    unsubscribe_token = models.UUIDField(default=uuid.uuid4, editable=False, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["email"], name="customer_email_idx"),
            # KA-12 E10.4: icontains = UPPER(col) LIKE … → trigram index on UPPER(col)
            GinIndex(OpClass(Upper("name"), name="gin_trgm_ops"), name="customer_name_trgm"),
            GinIndex(OpClass(Upper("email"), name="gin_trgm_ops"), name="customer_email_trgm"),
            GinIndex(OpClass(Upper("phone"), name="gin_trgm_ops"), name="customer_phone_trgm"),
        ]

    def __str__(self):
        return self.name or self.email or str(self.pk)


class NewsletterTopic(TimestampedModel, I18nMixin):
    """NT-B1: тема рассылки магазина («Mittagstisch», «Events», «Neue Kuchen»).

    Клиент без выбранных тем получает ВСЁ (и будущие темы); выбрал — только эти. Кампания
    с темой уходит подписчикам этой темы и подписчикам «всего». Тему с кампаниями удалить
    нельзя (PROTECT) — только выключить, иначе потеряется история «кому что шло»."""

    name = models.CharField(max_length=80)
    name_i18n = models.JSONField(default=dict, blank=True)
    position = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    # Подсказка владельцу (тема о категории товаров); авто-рассылок по ней нет.
    category = models.ForeignKey(
        "catalog.Category", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["position", "name"]

    def __str__(self):
        return self.name

    @property
    def name_localized(self) -> str:
        return self.get_overlay("name", "name_i18n")


class CustomerNewsletterTopic(models.Model):
    """NT-B1: выбранная клиентом тема. Нет строк = «все темы». `confirmed_at` + `source` —
    доказательство согласия (Art. 7 DSGVO) вместе с `Customer.marketing_opt_in_at`."""

    SOURCE_FORM = "form"
    SOURCE_PREFERENCES = "preferences"
    SOURCE_CABINET = "cabinet"
    SOURCE_ACCOUNT = "account"
    SOURCES = [
        (SOURCE_FORM, _("Anmeldeformular")),
        (SOURCE_PREFERENCES, _("Einstellungen")),
        (SOURCE_CABINET, _("Kabinett")),
        (SOURCE_ACCOUNT, _("Kundenkonto")),
    ]

    customer = models.ForeignKey(
        "promotions.Customer", on_delete=models.CASCADE, related_name="newsletter_topics"
    )
    topic = models.ForeignKey(NewsletterTopic, on_delete=models.CASCADE, related_name="members")
    confirmed_at = models.DateTimeField(default=timezone.now)
    source = models.CharField(max_length=12, choices=SOURCES, default=SOURCE_FORM)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["customer", "topic"], name="customer_topic_uniq")
        ]

    def __str__(self):
        return f"{self.customer_id} → {self.topic_id}"


class NewsletterCampaign(TimestampedModel):
    """G3: e-mail-рассылка гостям (UWG §7 — только подтвердившим opt-in).

    Владелец пишет тему/текст → отправка всем согласившимся (marketing_opt_in,
    не unsubscribed, с e-mail) через notifications (idempotent по кампании+клиенту).
    one-click отписка — в каждом письме (RFC 8058)."""

    STATUS_DRAFT = "draft"
    STATUS_SENT = "sent"
    STATUSES = [(STATUS_DRAFT, _("Draft")), (STATUS_SENT, _("Sent"))]

    subject = models.CharField(max_length=200)
    body = models.TextField()
    # NT-B1: тема рассылки; пусто = «An alle Abonnenten».
    topic = models.ForeignKey(
        NewsletterTopic, on_delete=models.PROTECT, null=True, blank=True, related_name="campaigns"
    )
    status = models.CharField(max_length=10, choices=STATUSES, default=STATUS_DRAFT)
    sent_at = models.DateTimeField(null=True, blank=True)
    recipient_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.subject


class CouponCampaign(TimestampedModel):
    """B4/CM-9: купон-кампания по сегменту CRM-базы.

    Каждому клиенту сегмента — персональный одноразовый код (Voucher.campaign)
    + письмо. Получатели строятся ПОВЕРХ consented_customers() (UWG §7) —
    не-opt-in недостижим по построению. kind=auto_winback: настройки
    авто-триггера живут на самой кампании (beat читает active/paused —
    без SHARED-миграции Tenant).
    """

    KIND_MANUAL = "manual"
    KIND_AUTO_WINBACK = "auto_winback"
    # PMS-B2: авто-поздравление в день рождения (настройки на кампании-синглтоне).
    KIND_BIRTHDAY = "birthday"
    KINDS = [
        (KIND_MANUAL, _("Manuell")),
        (KIND_AUTO_WINBACK, _("Auto Win-back")),
        (KIND_BIRTHDAY, _("Geburtstag")),
    ]

    STATUS_DRAFT = "draft"
    STATUS_SENT = "sent"
    STATUS_ACTIVE = "active"  # только auto_winback
    STATUS_PAUSED = "paused"  # только auto_winback
    STATUSES = [
        (STATUS_DRAFT, _("Draft")),
        (STATUS_SENT, _("Sent")),
        (STATUS_ACTIVE, _("Active")),
        (STATUS_PAUSED, _("Paused")),
    ]

    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=20, choices=KINDS, default=KIND_MANUAL)

    # Сегмент (AND-комбинация; всё пустое = вся opt-in-база).
    tag = models.CharField(max_length=50, blank=True, default="")
    inactive_days = models.PositiveIntegerField(null=True, blank=True)
    top_ltv = models.PositiveIntegerField(null=True, blank=True)

    # Параметры персонального кода (percent ИЛИ cents, как у Voucher).
    discount_percent = models.PositiveSmallIntegerField(null=True, blank=True)
    discount_cents = models.PositiveIntegerField(null=True, blank=True)
    min_order_cents = models.PositiveIntegerField(default=0)
    valid_days = models.PositiveIntegerField(default=30)  # срок кода от выдачи

    # Письмо (DE, авторский текст владельца — как NewsletterCampaign).
    subject = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    # NT-B1: тема рассылки; пусто = все согласившиеся (как раньше).
    topic = models.ForeignKey(
        NewsletterTopic,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="coupon_campaigns",
    )

    status = models.CharField(max_length=10, choices=STATUSES, default=STATUS_DRAFT)
    sent_at = models.DateTimeField(null=True, blank=True)
    recipient_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name

    @property
    def discount_eur(self):
        return (self.discount_cents or 0) / 100


class Promotion(SoftDeleteMixin, I18nMixin, OwnStructureMixin):
    DISCOUNT = "discount"
    RESERVATION = "reservation"
    PROMO_TYPES = [(DISCOUNT, _("Discount")), (RESERVATION, _("Reservation"))]

    # FB-20: метка на карточке («Neu», «Beliebt») — реестр apps/core/labels.py.
    badge = models.CharField(max_length=20, blank=True, default="")

    @property
    def badge_label(self) -> str:
        """FB-20: переводимая подпись метки (на витрине — язык клиента)."""
        from apps.core.labels import label_for

        return label_for(self.badge)

    # FB-29 R5: своя структура страницы поверх общей — {hidden, shown, layout, blocks_first}
    # (`apps.core.object_structure`). `db_default`: во время деплоя старые контейнеры ещё
    # пишут строки без этого поля.
    page_override = models.JSONField(default=dict, db_default={}, blank=True)
    title = models.JSONField(default=dict)  # {"de": "...", "en": "..."}
    description = models.JSONField(default=dict)

    product = models.ForeignKey(
        "catalog.Product",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="promotions",
    )
    # P1 «ценовой слой» (план promo-price-layer-plan-2026-08-03): цель акции —
    # ровно ОДНА из сущностей (product выше — исторический первый FK). Акция без
    # цели остаётся законной («свободная», чекаут custom_lines-заказом).
    service = models.ForeignKey(
        "booking.Service",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="promotions",
    )
    stay_unit = models.ForeignKey(
        "stays.StayUnit",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="promotions",
    )
    combo = models.ForeignKey(
        "catalog.Combo",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="promotions",
    )
    # KA-12 PR-1 (WR-9): область акции шире одного товара — «вся категория» (вместе с
    # подкатегориями) или «весь магазин». Цена считается от цены КАЖДОГО товара
    # (`price_layer` подставляет виртуальную копию акции с этим товаром), поэтому для
    # области допустим только процент: «новая цена»/«старая цена» — свойства одного товара.
    category = models.ForeignKey(
        "catalog.Category",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="scope_promotions",
    )
    whole_shop = models.BooleanField(default=False)
    # Условия применения к услуге (паттерн StaySettings.auto_discount_rules):
    # {"weekdays": [0..6], "hour_from": 10, "hour_to": 14, "resource_id": "..."}
    # — «счастливые часы»/конкретный мастер. Пусто = без ограничений.
    target_rules = models.JSONField(default=dict, blank=True)

    promo_type = models.CharField(max_length=20, choices=PROMO_TYPES, default=RESERVATION)
    # Скидку владелец задаёт ЛИБО в %, ЛИБО новой ценой (price_override) —
    # остальное считаем (см. свойства old_price/new_price/discount_*).
    discount_percent = models.PositiveSmallIntegerField(null=True, blank=True)
    # KA-12 PR-2: «−X € pro Stück» — третий вид выгоды (рядом с % и новой ценой); работает
    # и для акции области (PR-1): «−1 € auf alle Brote» от цены каждого товара.
    discount_off = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    price_override = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    # Старая (зачёркнутая) цена: если пусто — фолбэк на base_price товара.
    compare_at_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    # Картинки акции (FileRef-envelope, как у товара). Если пусто — фолбэк на фото товара.
    images = models.JSONField(default=list, blank=True)

    # null = без лимита (для discount); для reservation задаёт остаток
    available_quantity = models.IntegerField(null=True, blank=True)
    max_per_customer = models.PositiveSmallIntegerField(default=1)

    # настройки брони
    reservation_ttl_hours = models.PositiveIntegerField(default=24)
    auto_confirm = models.BooleanField(default=False)

    # витрина: показывать обратный отсчёт и зачёркивать старую цену
    show_countdown = models.BooleanField(default=False)
    strikethrough_old_price = models.BooleanField(default=True)

    # «Überraschungstüte» / анти-waste: сюрприз-пакет уценённых остатков (Track B2).
    # Поверх обычной брони — отдельная механика не нужна, только пресет + бейдж.
    is_surprise = models.BooleanField(default=False)

    # FB-33 21d1: владелец отметил акцию для блока «Empfohlen» страницы акций. Не платное
    # продвижение портала (`promotion_feature`). `db_default`: во время деплоя старые
    # контейнеры ещё пишут строки без этого поля.
    empfohlen = models.BooleanField(default=False, db_default=False)

    # UE2-2: стиль вывода скидки на витрине (ветвление в _discount_display.html).
    # "" = автоматически (легаси-вид: %-бейдж, иначе −€; цена по флагам) — default
    # сохраняет вид существующих акций. Только презентация: свойства цены/
    # has_discount/анти-оверселл не зависят от стиля.
    DISCOUNT_STYLES = [
        ("", _("Automatisch")),
        ("percent", _("Prozent-Badge (−30 %)")),
        ("badge", _("Betrag-Badge (−5 €)")),
        ("strikethrough", _("Nur durchgestrichener Preis")),
        ("festpreis", _("Nur neuer Preis (Festpreis)")),
        ("ab", _("Ab-Preis („ab 7,50 €“)")),
        ("countdown", _("Countdown-Akzent")),
        ("surprise", _("Überraschung im Fokus")),
        # UE2-3: цена/фото скрыты до клика-раскрытия (чистая презентация,
        # бронь/остаток не зависят). AlterField choices — без изменения БД.
        ("mystery", _("Mystery — Preis bis Klick versteckt")),
    ]
    discount_style = models.CharField(
        max_length=20, choices=DISCOUNT_STYLES, default="", blank=True
    )

    # DL-19: ФОРМА карточки этой акции (реестр core.card_forms). Пусто = форма из
    # настроек сайта (site_defaults.promo_card); своя побеждает общую. Только
    # презентация — цена/лимит/бронь от формы не зависят.
    card_style = models.CharField(max_length=16, blank=True, default="")

    # STU-15a: ШАБЛОН СТРАНИЦЫ этой акции (реестр `promotions.group_styles`). Пусто =
    # шаблон из настроек сайта (`site_defaults.promo_detail_style`); своё побеждает
    # общее — то же правило, что у формы карточки и у шаблона категории (DL-19/DL-20).
    # Только презентация: цена, лимит и бронь от шаблона не зависят.
    page_style = models.CharField(max_length=16, blank=True, default="")

    # Авто-повтор акции (Track B3b): beat клонирует завершившуюся со сдвигом окна
    # на интервал. Наследник один (recurrence уходит к нему, у родителя гасится),
    # поэтому цепочка не ветвится.
    NO_RECUR, DAILY, WEEKLY = "", "daily", "weekly"
    RECURRENCE = [(NO_RECUR, "—"), (DAILY, _("Täglich")), (WEEKLY, _("Wöchentlich"))]
    recurrence = models.CharField(max_length=10, choices=RECURRENCE, default=NO_RECUR, blank=True)

    # S6: группа/направление акции («Fastfood», «Fertiggerichte»…) — для отдельных
    # подразделов витрины (/aktionen/?gruppe=…) и целей меню (promo_group).
    # Свободный текст: набор групп определяет владелец, фильтр — по точному значению.
    group = models.CharField(max_length=50, blank=True, default="", db_index=True)
    # Переводим только МЕТКУ группы; ключ фасета (?gruppe=) остаётся плоским
    # значением, иначе ссылки на подраздел разъехались бы между локалями.
    group_i18n = models.JSONField(default=dict, blank=True)
    # T-8.13a: категория каталога города (слаг `core/city_categories`; пусто =
    # подсказка по типу бизнеса) и признаки (vegan, regional, …). Рубрика `group` —
    # своя у бизнеса и в город не уходит; эти два поля — общие для всех.
    city_category = models.CharField(max_length=40, blank=True, default="")
    city_tags = models.JSONField(default=list, blank=True)

    # Ревью 2026-08-19: подписи статуса жили СЛОВАРЁМ во вьюхе (X6-3), поэтому
    # каждый новый экран печатал сырой код, пока ключ не прокинут руками (так и
    # случилось с аналитикой). Источник подписей — модель: `get_status_display`
    # работает везде по умолчанию. AlterField choices-only → DDL не порождает.
    STATUSES = [
        ("draft", _("Entwurf")),
        ("scheduled", _("Geplant")),
        ("active", _("Aktiv")),
        ("paused", _("Pausiert")),
        ("ended", _("Beendet")),
        ("archived", _("Archiviert")),
    ]

    status = models.CharField(max_length=20, choices=STATUSES, default="draft", db_index=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)

    # аналитика: счётчик просмотров публичной страницы акции
    views = models.PositiveIntegerField(default=0)

    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            # планировщик статусов (scheduled→active, active→ended) ходит по ним
            models.Index(fields=["status", "starts_at"], name="promo_status_starts_idx"),
            models.Index(fields=["status", "ends_at"], name="promo_status_ends_idx"),
        ]

    def __str__(self):
        return self.get_i18n("title") or str(self.pk)

    @property
    def title_text(self) -> str:
        return self.get_i18n("title")

    @property
    def description_text(self) -> str:
        return self.get_i18n("description")

    @property
    def group_localized(self) -> str:
        """Метка группы на текущей локали (ключ фильтра — плоский `group`)."""
        return self.get_overlay("group", "group_i18n")

    # --- цена и скидка --------------------------------------------------

    @staticmethod
    def _dec(value):
        return None if value is None else Decimal(str(value))

    @property
    def currency(self) -> str:
        return self.product.currency if self.product_id and self.product else "EUR"

    @property
    def regular_price(self):
        """Обычная цена — база расчёта акционной: compare_at_price, иначе base_price
        товара, иначе None. Для ОБЪЯВЛЕНИЯ снижения не годится — см. `old_price`."""
        if self.compare_at_price is not None:
            return self._dec(self.compare_at_price)
        if self.product_id and self.product:
            return self._dec(self.product.base_price)
        return None

    @property
    def prior_lowest_price(self):
        """SF-7 (§11 PAngV): низшая цена товара/набора за 30 дней до старта акции
        (история цены + прошлые акции) или None — `reference_price.prior_low`."""
        from . import reference_price

        return reference_price.prior_low(self)

    @property
    def old_price(self):
        """Цена СРАВНЕНИЯ для витрины (зачёркнутая, «statt», база процента и
        «Sie sparen»). SF-7: по EuGH C-330/23 / BGH I ZR 183/24 — не выше низшей
        цены 30 дней до снижения; у товаров/наборов обычная цена ограничивается
        `prior_lowest_price`. Услуги, номера, свободные акции — как прежде."""
        regular = self.regular_price
        if regular is None:
            return None
        low = self.prior_lowest_price
        if low is not None and low < regular:
            return self._dec(low)
        return regular

    @property
    def is_perishable(self) -> bool:
        """SF-8b: исключение § 11 Abs. 4 PAngV по флагу владельца (и выключателю)."""
        from . import reference_price

        return reference_price.is_perishable(self)

    @property
    def reference_capped(self) -> bool:
        """SF-7: цена сравнения урезана 30-дневным минимумом (подсказка владельцу)."""
        regular = self.regular_price
        return regular is not None and self.old_price is not None and self.old_price < regular

    @property
    def price_condition(self) -> dict | None:
        """В2: условие цены («2. Stück −50 %», «2 für 1», «ab 3 Stück»). Пока оно
        есть, акция НЕ меняет цену штуки — см. `apps/core/price_conditions.py`."""
        from apps.core import price_conditions

        return price_conditions.of(self)

    @property
    def price_condition_label(self) -> str:
        from apps.core import price_conditions

        if self.discount_style == "mystery":
            return ""  # подпись раскрыла бы скидку; цена штуки всё равно обычная
        return price_conditions.label(self.price_condition, self.discount_percent)

    @property
    def new_price(self):
        """Новая цена: price_override, иначе обычная цена со скидкой %, иначе обычная.
        В2: при условии цены — обычная цена (скидка действует не на каждую штуку)."""
        regular = self.regular_price
        if self.price_condition:
            return regular
        if self.price_override is not None:
            return self._dec(self.price_override)
        if self.discount_percent and regular is not None:
            factor = (Decimal(100) - Decimal(int(self.discount_percent))) / Decimal(100)
            return (regular * factor).quantize(_CENTS, rounding=ROUND_HALF_UP)
        if self.discount_off and regular is not None:
            return max(regular - self._dec(self.discount_off), Decimal("0.00"))
        return regular

    @property
    def discount_off_label(self) -> str:
        """PR-2: бейдж «−1,00 €» для выгоды в евро ('' — иначе)."""
        if not self.discount_off or self.price_condition:
            return ""
        return "−" + f"{self._dec(self.discount_off):.2f}".replace(".", ",") + " €"

    @property
    def lowers_price(self) -> bool:
        """Ценовой слой: акционная цена ниже обычной — акция применяется к цене
        (корзина, баннер товара). Объявлять ли СНИЖЕНИЕ — решает `has_discount`."""
        regular, new = self.regular_price, self.new_price
        return regular is not None and new is not None and new < regular

    @property
    def has_discount(self) -> bool:
        """Можно ли объявить снижение (зачёркнутая цена, бейдж, «Sie sparen»):
        акционная цена ниже цены сравнения `old_price` (SF-7)."""
        old, new = self.old_price, self.new_price
        return old is not None and new is not None and new < old

    @property
    def discount_amount(self):
        if not self.has_discount:
            return None
        return (self.old_price - self.new_price).quantize(_CENTS)

    @property
    def grundpreis(self):
        """DL-13 C5 (PAngV, аудит DL-12 P3): Grundpreis по ПРОМО-цене — у акции на
        весовой/объёмный товар без вариантов (кг/л как у карточки товара);
        иначе None (свободная акция, услуга, номер, товар с вариантами)."""
        if not (self.product_id and self.product) or self.product.has_variants:
            return None
        from apps.catalog.pricing import grundpreis

        return grundpreis(self.new_price, self.product.unit, self.product.content_amount)

    @property
    def discount_percent_display(self):
        """Целый процент скидки для бейджа (−XX %) — от цены сравнения (SF-7).
        Введённый владельцем процент показывается как есть, только пока цена
        сравнения равна обычной; урезанная — процент пересчитывается. Акция без
        цены вовсе («−20 % auf alles») — процент владельца, как прежде."""
        if self.price_condition:
            return None  # В2: «2. −50 %» — не «−50 % на всё»
        if self.discount_percent and self.regular_price is None:
            return int(self.discount_percent)
        if not self.has_discount:
            return None
        old = self.old_price
        if self.discount_percent and self.price_override is None and old == self.regular_price:
            return int(self.discount_percent)
        if old > 0:
            pct = (Decimal(1) - (self.new_price / old)) * Decimal(100)
            return int(pct.to_integral_value(rounding=ROUND_HALF_UP)) or None
        return None

    @property
    def lowest_30d_display(self):
        """§11 PAngV: строка «Niedrigster Preis der letzten 30 Tage» — та же цена
        сравнения; показываем, только когда история цены известна и снижение
        объявлено (иначе честнее промолчать)."""
        if self.has_discount and self.prior_lowest_price is not None:
            return self.old_price
        return None

    @property
    def price_reference(self) -> str:
        """SF-8a: что за референс у зачёркнутой цены — для снимка каталога города.
        "lowest30" = низшая цена 30 дней (SF-7); "" = референса нет/не объявляем."""
        return "lowest30" if self.lowest_30d_display is not None else ""

    # --- витрина: медиа и таймер ---------------------------------------

    @property
    def primary_image(self):
        """Главное фото акции; фолбэк на главное фото привязанного товара."""
        imgs = self.images or []
        for img in imgs:
            if img.get("is_primary"):
                return img
        if imgs:
            return imgs[0]
        if self.product_id and self.product:
            return self.product.primary_image
        return None

    @property
    def target(self):
        """P1: базовая сущность акции (product/service/stay_unit/combo) или None
        («свободная» акция). Ровно одна — гарантирует clean()/форма."""
        return self.product or self.service or self.stay_unit or self.combo

    def save(self, *args, **kwargs):
        # PR-1: виртуальная копия «акция × товар» (price_layer.scope_copy) живёт только
        # в памяти — её сохранение переписало бы товар у настоящей акции категории.
        if getattr(self, "_scope_virtual", False):
            raise RuntimeError("virtual scope promotion must not be saved")
        super().save(*args, **kwargs)

    @property
    def scope_kind(self) -> str:
        """PR-1: «category» / «shop» для акции на область, иначе ''. Виртуальная копия
        (price_layer.scope_copy) помнит область оригинала, хотя привязана к товару."""
        origin = getattr(self, "_scope_origin", None)
        if origin is not None:
            return origin
        if self.product_id or self.service_id or self.stay_unit_id or self.combo_id:
            return ""
        if self.whole_shop:
            return "shop"
        if self.category_id:
            return "category"
        return ""

    @property
    def target_kind(self) -> str:
        """Kind цели в терминах SellableEntity ('' у свободной акции)."""
        if self.product_id:
            return "product"
        if self.service_id:
            return "service"
        if self.stay_unit_id:
            return "stay"
        if self.combo_id:
            return "combo"
        return ""

    @property
    def gallery_images(self) -> list:
        """Фото для галереи детальной: своя галерея акции, иначе фото товара
        (фидбэк 2026-07-29 — миниатюры под главным фото)."""
        if self.images:
            return list(self.images)
        if self.product_id and self.product:
            return list(self.product.images or [])
        return []

    @property
    def seconds_left(self):
        """Секунд до ends_at (для обратного отсчёта). None если конца нет."""
        if not self.ends_at:
            return None
        delta = (self.ends_at - timezone.now()).total_seconds()
        return int(delta) if delta > 0 else 0

    @staticmethod
    def on_sale_q():
        """SF-10: акция «в продаже» на витрине — действует И лимит не исчерпан.

        Исчерпанная акция уходит из цены товара/услуги/номера и из списков витрины;
        возврат лимита (отмена) возвращает её сама — без перехода статуса. Страница
        самой акции живёт дальше (QR, флаер, лист ожидания)."""
        return models.Q(status="active") & (
            models.Q(available_quantity__isnull=True) | models.Q(available_quantity__gt=0)
        )

    @property
    def is_sold_out(self) -> bool:
        """Лимитированная акция распродана (остаток 0)."""
        return self.available_quantity is not None and self.available_quantity <= 0

    @property
    def is_new(self) -> bool:
        """Стартовала в последние 7 дней — чип «Neu» на карточке (Prospekt-культура:
        покупатель ищет новинки недели). Повторяющиеся акции новыми не считаем."""
        if self.recurrence:
            return False
        start = self.starts_at or self.created_at
        return bool(start) and (timezone.now() - start).days < 7

    @property
    def time_left_label(self):
        """DL-19: КОРОТКИЙ остаток времени для кольца («2 T.», «5 Std.»). Полный
        счётчик остаётся партом `countdown`; в кружок 44 px влезают два знака."""
        if not self.ends_at:
            return ""
        secs = int((self.ends_at - timezone.now()).total_seconds())
        if secs <= 0:
            return _("over")
        if secs >= 86400:
            return _("%(n)s d") % {"n": secs // 86400}
        if secs >= 3600:
            return _("%(n)s h") % {"n": secs // 3600}
        return _("%(n)s min") % {"n": max(1, secs // 60)}

    @property
    def time_left_pct(self):
        """DL-19 (форма «Countdown-Ring»): доля ОСТАВШЕГОСЯ окна акции, 0..100.

        None — если срок не задан (кольцо рисовать нечем: «сколько осталось»
        без конца окна не определено). Считается от старта, а не от «сегодня»:
        кольцо должно пустеть по мере хода акции."""
        if not self.ends_at:
            return None
        start = self.starts_at or self.created_at
        if not start:
            return None
        total = (self.ends_at - start).total_seconds()
        if total <= 0:
            return 0
        left = (self.ends_at - timezone.now()).total_seconds()
        return max(0, min(100, round(left / total * 100)))


class PromoGroupPage(TimestampedModel, OwnStructureMixin):
    """FB-33 M6 (решения 3, 15, 27): страница группы акций — носитель своей структуры.

    Группа не объект: ключ — точная строка `Promotion.group` (≤ 50) либо встроенный `sys:*`.
    Строки нет — группа читается по-старому (`legacy`); строку создаёт перенос или первая
    запись (`object_structure`, M6a2), витрина её не создаёт. Страница переживает последнюю
    акцию своей группы. `host` — `siteconfig.promo_group_host(key)`, считается при создании
    (поиск по коду страницы без перебора групп). План §4.1, §4.5.
    """

    key = models.CharField(max_length=64, unique=True)
    host = models.CharField(max_length=48, unique=True)

    class Meta:
        ordering = ["key"]
        constraints = [
            # `bulk_create` минует `save()`: пустые ключ и код страницы держит БД.
            models.CheckConstraint(
                condition=~models.Q(key=""), name="promo_group_page_key_nonempty"
            ),
            models.CheckConstraint(
                condition=~models.Q(host=""), name="promo_group_page_host_nonempty"
            ),
        ]

    def __str__(self):
        return self.key

    def save(self, *args, **kwargs):
        if not self.key:
            raise ValueError("PromoGroupPage: пустой key — у страницы группы нет кода")
        if self._state.adding and not self.host:
            from apps.tenants.siteconfig import promo_group_host

            self.host = promo_group_host(self.key)
        super().save(*args, **kwargs)


class PromotionChannelView(models.Model):
    """T-8.6: просмотры страницы акции по каналу (portal/flyer/schaufenster/…, «direkt»).

    Один счётчик на пару (акция, канал); `Promotion.views` остаётся общим итогом.
    """

    promotion = models.ForeignKey(
        "promotions.Promotion", on_delete=models.CASCADE, related_name="channel_views"
    )
    channel = models.CharField(max_length=30)
    views = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["promotion", "channel"], name="promo_channel_uniq")
        ]

    def __str__(self):
        return f"{self.channel}: {self.views}"


class PromotionDailyView(models.Model):
    """Г4-1: просмотры страницы акции по дням (локальная дата бизнеса).

    `Promotion.views` и `PromotionChannelView` — накопительные итоги без дат; из них
    недельное окно для дайджеста владельцу не посчитать. Одна строка на (акция, день).
    """

    promotion = models.ForeignKey(
        "promotions.Promotion", on_delete=models.CASCADE, related_name="daily_views"
    )
    day = models.DateField()
    views = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["promotion", "day"], name="promo_daily_view_uniq")
        ]

    def __str__(self):
        return f"{self.day}: {self.views}"


class Reservation(TimestampedModel):
    promotion = models.ForeignKey(Promotion, on_delete=models.CASCADE, related_name="reservations")
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="reservations")

    # короткий человекочитаемый код для выдачи (R-XXXXXX)
    reference_code = models.CharField(max_length=12, unique=True)
    quantity = models.PositiveIntegerField(default=1)

    status = models.CharField(max_length=20, default="pending", db_index=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    fulfilled_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    note = models.TextField(blank=True)

    # канал привлечения (?ch= в ссылке/QR): instagram, flyer, schaufenster…
    source_channel = models.CharField(max_length=50, blank=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "expires_at"], name="resv_status_expires_idx"),
            models.Index(fields=["promotion", "status"], name="resv_promo_status_idx"),
        ]

    def __str__(self):
        return self.reference_code


class WaitlistEntry(TimestampedModel):
    """Запись в лист ожидания, когда акция распродана.

    Контакт берём с согласия для одного уведомления о наличии (DSGVO).
    """

    promotion = models.ForeignKey(Promotion, on_delete=models.CASCADE, related_name="waitlist")
    name = models.CharField(max_length=200, blank=True)
    email = models.EmailField()
    notified = models.BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            # один email в листе ожидания на акцию
            models.UniqueConstraint(fields=["promotion", "email"], name="uniq_waitlist_promo_email")
        ]

    def __str__(self):
        return f"{self.email} → {self.promotion_id}"
