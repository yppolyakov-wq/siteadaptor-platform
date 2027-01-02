"""Booking-календарь / запись по времени (Track D / D3, TENANT).

Запись = интервал времени на ресурсе (стол/мастер/комната/услуга), в отличие от
количественного резерва акций (promotions.Reservation). Анти-двойное-бронирование
— атомарная проверка пересечений интервалов под блокировкой ресурса
(services.book, зеркало anti-oversell). Расписание — недельные правила
(AvailabilityRule) + точечные исключения (ClosedDate).
"""

from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core import payment_methods
from apps.core.i18n_seq import overlay_seq
from apps.core.models import I18nMixin, OwnStructureMixin, TimestampedModel
from apps.promotions.models import Customer

# KA-12 E4.4a: потолок буфера после визита — единственный источник. На нём держится
# нижняя граница выборок пересечений (занятость кончается не позже end + потолок),
# поэтому он закреплён и в форме, и валидатором, и ограничением БД.
MAX_BUFFER_MINUTES = 480
# KA-12 E4.4b: потолки знаковых дельт варианта услуги (± 10 000 € / ± 8 ч).
MAX_VARIANT_PRICE_DELTA = 1_000_000
MAX_VARIANT_MINUTES_DELTA = 480
MAX_VARIANTS_PER_SERVICE = 12
# KA-12 E4.4b (B6): политика отмены услуги — окно бесплатной отмены (ч, ≤ 30 дней),
# поздняя отмена «удержать Anzahlung» или «всегда вернуть», самоперенос ≤ 2 раз.
MAX_CANCEL_WINDOW_HOURS = 720
MAX_SELF_RESCHEDULES = 2
LATE_CANCEL_KEEP = "keep_deposit"
LATE_CANCEL_REFUND = "refund"


class Resource(I18nMixin, TimestampedModel):
    TYPE_TABLE = "table"
    TYPE_STAFF = "staff"
    TYPE_ROOM = "room"
    TYPE_SERVICE = "service"
    TYPES = [
        (TYPE_TABLE, _("Table")),
        (TYPE_STAFF, _("Staff")),
        (TYPE_ROOM, _("Room")),
        (TYPE_SERVICE, _("Service")),
    ]

    name = models.CharField(max_length=120)
    type = models.CharField(max_length=20, choices=TYPES, default=TYPE_TABLE)
    # Сколько записей допустимо на один и тот же интервал (стол/мастер = 1,
    # зал/групповая услуга = N).
    capacity = models.PositiveSmallIntegerField(default=1)
    # G9: считать вместимость по сумме party_size (групповой курс: «ich + 3
    # Freunde» = 4 места), а не по числу броней. False (умолч.) — стол/мастер/зал,
    # где бронь = 1 единица, party_size информативен (не ломаем рестораны).
    counts_party_size = models.BooleanField(default=False)
    # KA-12 GA-3 (Gastro): стол с местами. `seats` — сколько гостей помещается (NULL —
    # места не заданы, как раньше); `min_seats` — с какого числа гостей стол выдаётся
    # онлайн (2-местный не отдаём одному, если есть столик на одного); `zone` — зал/
    # терраса для плана зала; `sort_order` — порядок подбора; `bookable_online` —
    # стол только для стойки (VIP, у окна).
    seats = models.PositiveSmallIntegerField(null=True, blank=True)
    min_seats = models.PositiveSmallIntegerField(default=1)
    zone = models.CharField(max_length=40, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    bookable_online = models.BooleanField(default=True)
    # KA-12 GA-5: комбинация столов («Tisch 3+4») — сама ресурс-стол, её `parts` —
    # столы, которые она занимает. Бронь комбинации держит каждый стол-часть, бронь
    # части — комбинацию (`apps.booking.occupancy`). Один уровень: часть не бывает
    # комбинацией.
    parts = models.ManyToManyField(
        "self", symmetrical=False, related_name="combinations", blank=True
    )
    is_active = models.BooleanField(default=True)
    # P2.5b: депозит за запись (центы; 0 = без депозита). Анти-no-show.
    deposit_cents = models.PositiveIntegerField(default=0)
    # Анти-фрод: даже после оплаты держать бронь pending до ручного подтверждения
    # бизнесом (по умолчанию оплата сразу авто-подтверждает).
    require_manual_confirm = models.BooleanField(default=False)
    # A3: профиль мастера (для type=staff) — должность, био и фото; пусто = как раньше.
    title = models.CharField(max_length=120, blank=True)  # «Stylistin», «SHK-Meister»
    bio = models.TextField(blank=True)
    # I18N-12: показ мастера/ресурса на локали. Имя переводим тоже: у ресторана
    # это «Terrasse»/«Fensterplatz» (не имя человека), а у мастера в демо — имя,
    # которого в словаре нет → `t()` вернёт None и строка останется как есть.
    name_i18n = models.JSONField(default=dict, blank=True)
    title_i18n = models.JSONField(default=dict, blank=True)
    bio_i18n = models.JSONField(default=dict, blank=True)
    photo = models.JSONField(default=dict, blank=True)  # FileRef-конверт {url, …}

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def name_localized(self, locale: str | None = None) -> str:
        """I18N-12: показное имя ресурса (стол/мастер/зал) на локали."""
        return self.get_overlay("name", "name_i18n", locale)

    def title_localized(self, locale: str | None = None) -> str:
        """I18N-12: должность мастера на локали."""
        return self.get_overlay("title", "title_i18n", locale)

    def bio_localized(self, locale: str | None = None) -> str:
        """I18N-12: описание мастера на локали."""
        return self.get_overlay("bio", "bio_i18n", locale)

    @property
    def photo_url(self) -> str:
        """A3: URL фото мастера (или ''), безопасно к не-dict значению."""
        return self.photo.get("url", "") if isinstance(self.photo, dict) else ""

    @property
    def deposit_eur(self):
        """UX-D D3.0: предоплата в евро (Decimal) — для денежного поля («5,50», не «6»)."""
        from decimal import Decimal

        return Decimal(self.deposit_cents or 0) / 100


class Service(I18nMixin, TimestampedModel, OwnStructureMixin):
    """Услуга с ценой и длительностью (G10): «Ölwechsel — 30 мин, 49 €».

    Бизнес-уровень: бронируется на любом свободном ресурсе под её длительность
    (привязка к конкретным мастерам/постам — отложено). Цена → выручка при
    выполнении (fulfilled); депозит — как у Resource (анти-no-show, P2.5b)."""

    name = models.CharField(max_length=120)
    # A3: описание услуги («что входит») — богатая карточка на витрине; пусто = не показываем.
    description = models.TextField(blank=True)
    # L3 (Волна L): переводы имени/описания на НЕОСНОВНЫЕ локали (оверлей
    # {locale: str}). Базовая локаль — в плоских name/description (source of truth,
    # без дрейфа). Аксессоры *_localized / *_i18n_full — через I18nMixin.
    name_i18n = models.JSONField(default=dict, blank=True)
    description_i18n = models.JSONField(default=dict, blank=True)
    # A3: фото услуги (FileRef-конверт {url, alt, …}, как обложка) — богатая карточка;
    # пусто = карточка без фото (как раньше).
    image = models.JSONField(default=dict, blank=True)
    duration_minutes = models.PositiveSmallIntegerField(default=30)
    # KA-12 E4.4a: буфер после визита (уборка/подготовка) держит ресурс дольше
    # записи; минимальный срок и горизонт записи — только для витрины.
    buffer_after_minutes = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(MAX_BUFFER_MINUTES)]
    )
    min_lead_minutes = models.PositiveIntegerField(default=0)
    max_days_ahead = models.PositiveSmallIntegerField(null=True, blank=True)
    # B6: правила отмены/самопереноса; снимком уходят в запись при бронировании.
    cancel_window_hours = models.PositiveSmallIntegerField(
        default=24, validators=[MaxValueValidator(MAX_CANCEL_WINDOW_HOURS)]
    )
    late_cancel = models.CharField(
        max_length=12,
        choices=[
            (LATE_CANCEL_KEEP, _("Anzahlung einbehalten")),
            (LATE_CANCEL_REFUND, _("Immer erstatten")),
        ],
        default=LATE_CANCEL_KEEP,
    )
    price_cents = models.PositiveIntegerField(default=0)
    # DC-8: ставка НДС услуги (DE — обычно 19 %). Снимком уходит в запись.
    vat_rate = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("19.00"))
    deposit_cents = models.PositiveIntegerField(default=0)
    # KA-12 E4.2a: навыки — какие мастера/посты оказывают услугу. Пусто = любой
    # активный ресурс (как раньше); иначе слоты, назначение и выбор мастера — только
    # из этого списка.
    resources = models.ManyToManyField("Resource", blank=True, related_name="services")
    is_active = models.BooleanField(default=True)
    # T-8.11: владелец не хочет эту услугу в каталоге города.
    hide_in_city = models.BooleanField(default=False)
    # T-8.27: адрес услуги на сайте владельца (импорт с сайта, визитка «eintrag»).
    external_url = models.URLField(max_length=500, blank=True, default="")
    # Г3: последнее явное подтверждение владельца (не updated_at — его сдвигают продажи
    # и фоновые записи). default=now: при миграции все позиции получают полный срок.
    confirmed_at = models.DateTimeField(default=timezone.now)
    # FB-20: метка на карточке («Neu», «Beliebt») — реестр apps/core/labels.py.
    badge = models.CharField(max_length=20, blank=True, default="")

    @property
    def badge_label(self) -> str:
        """FB-20: переводимая подпись метки (на витрине — язык клиента)."""
        from apps.core.labels import label_for

        return label_for(self.badge)

    # LS-1: видео-консультация (v1 = WhatsApp-видео, wa.me-линк в письмах и на
    # детали; НИКАКОЙ записи разговоров — §201 StGB). Бронь — обычным движком.
    is_video = models.BooleanField(default=False)
    # FB-29.4b: своя структура страницы услуги поверх общей — {hidden, shown, layout}
    # (`apps.core.object_structure`) и своя форма карточки (реестр `core.card_forms`).
    # Пусто = как у всех услуг.
    # `db_default`: во время деплоя старые контейнеры ещё пишут строки без этих полей.
    page_override = models.JSONField(default=dict, db_default={}, blank=True)
    card_style = models.CharField(max_length=16, blank=True, default="", db_default="")
    # UA4-3: богатая карточка услуги (A3/A7/A9). attributes — свободные строки
    # (спецификации/фичи, list[str]); faq — вопросы-ответы (list[{q,a}]); оба
    # нормализуются на чтении (garbage-safe, см. *_list). primary_action — per-service
    # override основного действия детали (реш.2, читает archetypes.primary_service_action).
    attributes = models.JSONField(default=list, blank=True)
    faq = models.JSONField(default=list, blank=True)
    # Оверлеи переводов списочных полей: {locale: [...]} с выравниванием по
    # индексу НОРМАЛИЗОВАННОГО базового списка (см. apps/core/i18n_seq.py).
    attributes_i18n = models.JSONField(default=dict, blank=True)
    faq_i18n = models.JSONField(default=dict, blank=True)
    primary_action = models.CharField(
        max_length=10,
        blank=True,
        choices=[("booking", _("Termin buchen")), ("request", _("Anfrage"))],
    )
    # MX-5 (Tripster-модель): режим цены Работы. "" = за бронь (как всегда);
    # per_person — цена × человек (групповая экскурсия/класс). party_size брони
    # при этом несёт число людей.
    pricing_mode = models.CharField(
        max_length=12,
        blank=True,
        default="",
        choices=[("", _("pro Termin")), ("per_person", _("pro Person"))],
    )
    # UB3-2: подборки владельца («Damen», «Färben & Pflege») — услуга может входить
    # в несколько; на витрине это фасет-чипы листинга (?kollektion=<slug>).
    collections = models.ManyToManyField(
        "collections.Collection", blank=True, related_name="services"
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(buffer_after_minutes__lte=MAX_BUFFER_MINUTES),
                name="booking_service_buffer_cap",
            ),
            models.CheckConstraint(
                condition=models.Q(cancel_window_hours__lte=MAX_CANCEL_WINDOW_HOURS),
                name="booking_service_cancel_window_cap",
            ),
            models.CheckConstraint(
                condition=models.Q(late_cancel__in=[LATE_CANCEL_KEEP, LATE_CANCEL_REFUND]),
                name="booking_service_late_cancel_valid",
            ),
        ]

    def __str__(self):
        return self.name

    def name_localized(self, locale: str | None = None) -> str:
        """L3: имя услуги на локали (перевод из name_i18n, иначе базовое name)."""
        return self.get_overlay("name", "name_i18n", locale)

    def description_localized(self, locale: str | None = None) -> str:
        """L3: описание услуги на локали (перевод из description_i18n, иначе базовое)."""
        return self.get_overlay("description", "description_i18n", locale)

    @property
    def name_i18n_full(self) -> dict:
        """L3: полный i18n-словарь имени (база + оверлей) — для адаптера U-A."""
        return self.i18n_full("name", "name_i18n")

    @property
    def description_i18n_full(self) -> dict:
        """L3: полный i18n-словарь описания (база + оверлей) — для адаптера U-A."""
        return self.i18n_full("description", "description_i18n")

    @property
    def price_eur(self) -> float:
        return self.price_cents / 100

    @property
    def images(self) -> list:
        """UC4-3 (D4a): галерея услуги — шим над JSONField `image`: легаси-
        одиночный FileRef-dict → [dict]; список (новый формат photo-edit) — как
        есть. Без миграции: JSONField хранит оба формата, запись — всегда список."""
        if isinstance(self.image, list):
            return [i for i in self.image if isinstance(i, dict) and i.get("url")]
        if isinstance(self.image, dict) and self.image.get("url"):
            return [self.image]
        return []

    @property
    def image_url(self) -> str:
        """A3: URL главного фото услуги (или ''), безопасно к любому формату."""
        imgs = self.images
        for img in imgs:
            if img.get("is_primary"):
                return img.get("url", "")
        return imgs[0].get("url", "") if imgs else ""

    @property
    def attributes_list(self) -> list:
        """UA4-3: нормализованные атрибуты услуги (garbage→[], без краша)."""
        return normalize_service_attributes(self.attributes)

    @property
    def faq_list(self) -> list:
        """UA4-3: нормализованный FAQ услуги [{q,a}] (garbage→[], без краша)."""
        return normalize_service_faq(self.faq)

    def attributes_localized(self, locale: str | None = None) -> list:
        """Атрибуты на локали: база + оверлей `attributes_i18n` поэлементно."""
        return overlay_seq(self.attributes_list, self.attributes_i18n, locale)

    def faq_localized(self, locale: str | None = None) -> list:
        """FAQ на локали: перевод q/a из `faq_i18n`, фолбэк на базу поэлементно."""
        return overlay_seq(self.faq_list, self.faq_i18n, locale, keys=("q", "a"))


# --- UA4-3: нормализаторы богатой карточки услуги (по образцу events/details) -----
_ATTR_MAX_LEN = 200
_ATTRS_MAX = 12
_FAQ_Q_MAX = 200
_FAQ_A_MAX = 1000
_FAQ_MAX = 12


def normalize_service_attributes(raw) -> list:
    """Свободные строки-атрибуты → чистый list[str] (непустые, обрезанные, ≤12)."""
    if not isinstance(raw, (list, tuple)):
        return []
    out = []
    for item in raw:
        if isinstance(item, str):
            s = item.strip()[:_ATTR_MAX_LEN]
            if s:
                out.append(s)
        if len(out) >= _ATTRS_MAX:
            break
    return out


def normalize_service_faq(raw) -> list:
    """FAQ → list[{q,a}] с непустым q; q/a обрезаны; ≤12. Мусор игнорируется."""
    if not isinstance(raw, (list, tuple)):
        return []
    out = []
    for item in raw:
        if isinstance(item, dict):
            q = str(item.get("q", "") or "").strip()[:_FAQ_Q_MAX]
            a = str(item.get("a", "") or "").strip()[:_FAQ_A_MAX]
            if q:
                out.append({"q": q, "a": a})
        if len(out) >= _FAQ_MAX:
            break
    return out


class AvailabilityRule(TimestampedModel):
    """Недельное правило работы ресурса: weekday + окно + шаг слота."""

    WEEKDAYS = [
        (0, _("Montag")),
        (1, _("Dienstag")),
        (2, _("Mittwoch")),
        (3, _("Donnerstag")),
        (4, _("Freitag")),
        (5, _("Samstag")),
        (6, _("Sonntag")),
    ]

    resource = models.ForeignKey(Resource, on_delete=models.CASCADE, related_name="rules")
    weekday = models.PositiveSmallIntegerField(choices=WEEKDAYS)  # как date.weekday()
    start_time = models.TimeField()
    end_time = models.TimeField()
    slot_minutes = models.PositiveSmallIntegerField(default=30)

    class Meta:
        ordering = ["weekday", "start_time"]

    def __str__(self):
        return f"{self.resource}: {self.get_weekday_display()} {self.start_time}–{self.end_time}"


class ClosedDate(TimestampedModel):
    """Исключение из расписания: выходной/праздник (resource=None — весь бизнес)."""

    resource = models.ForeignKey(
        Resource, on_delete=models.CASCADE, related_name="closed_dates", null=True, blank=True
    )
    date = models.DateField()
    reason = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["date"]

    def __str__(self):
        return f"{self.date} ({self.reason or 'geschlossen'})"


class Pass(TimestampedModel):
    """Mehrfachkarte / 10er-Karte (G9): пакет визитов клиента.

    Владелец выпускает карту (продажа офлайн/на стойке), клиент гасит по коду
    онлайн при записи или владелец вручную в кабинете. Один кредит = один визит;
    списание атомарно (services.redeem_pass). Привязка к курсу/услуге — отложено
    (карта общая)."""

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="passes")
    label = models.CharField(max_length=120, default="Mehrfachkarte")
    code = models.CharField(max_length=12, unique=True)  # "K-XXXXXX"
    credits_total = models.PositiveSmallIntegerField(default=10)
    credits_used = models.PositiveSmallIntegerField(default=0)
    valid_until = models.DateField(null=True, blank=True)  # пусто = бессрочно
    is_active = models.BooleanField(default=True)
    # A3: карта может быть привязана к конкретной услуге/курсу (null = любая).
    service = models.ForeignKey(
        "Service", on_delete=models.SET_NULL, null=True, blank=True, related_name="passes"
    )
    # A3: онлайн-продажа (Stripe) — id платежа для идемпотентности выпуска.
    stripe_payment_intent = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.label} {self.code} ({self.credits_left}/{self.credits_total})"

    @property
    def credits_left(self) -> int:
        return max(0, self.credits_total - self.credits_used)

    @property
    def is_valid(self) -> bool:
        if not self.is_active or self.credits_left <= 0:
            return False
        return self.valid_until is None or self.valid_until >= timezone.localdate()


class PassPlan(I18nMixin, TimestampedModel):
    """A3: покупаемый онлайн тариф Mehrfachkarte (бизнес задаёт в кабинете).

    Покупка через Stripe Connect выпускает клиенту Pass с этими параметрами
    (credits/срок/привязка к услуге)."""

    label = models.CharField(max_length=120, default="Mehrfachkarte")
    label_i18n = models.JSONField(default=dict, blank=True)  # I18N-12
    credits = models.PositiveSmallIntegerField(default=10)
    price_cents = models.PositiveIntegerField(default=0)
    valid_days = models.PositiveSmallIntegerField(default=0)  # 0 = бессрочно
    service = models.ForeignKey(
        "Service", on_delete=models.SET_NULL, null=True, blank=True, related_name="pass_plans"
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["price_cents", "label"]

    def __str__(self):
        return f"{self.label} ({self.credits}× / {self.price_cents / 100:.2f})"

    def label_localized(self, locale: str | None = None) -> str:
        """I18N-12: название абонемента на локали (база — плоское `label`)."""
        return self.get_overlay("label", "label_i18n", locale)

    @property
    def price_eur(self):
        from decimal import Decimal

        return Decimal(self.price_cents) / 100


class Booking(TimestampedModel):
    STATUS_PENDING = "pending"
    STATUS_CONFIRMED = "confirmed"
    STATUS_FULFILLED = "fulfilled"
    STATUS_CANCELLED = "cancelled"
    STATUS_NO_SHOW = "no_show"
    STATUSES = [
        (STATUS_PENDING, _("Pending")),
        (STATUS_CONFIRMED, _("Confirmed")),
        (STATUS_FULFILLED, _("Fulfilled")),
        (STATUS_CANCELLED, _("Cancelled")),
        (STATUS_NO_SHOW, _("No-show")),
    ]
    # Статусы, занимающие слот (пересечения считаем только по ним).
    ACTIVE_STATUSES = (STATUS_PENDING, STATUS_CONFIRMED)

    resource = models.ForeignKey(Resource, on_delete=models.PROTECT, related_name="bookings")
    # G10: услуга (опц.) — null = общая бронь по времени (стол/комната). SET_NULL:
    # удаление услуги не трогает брони, снимок цены остаётся.
    service = models.ForeignKey(
        Service, on_delete=models.SET_NULL, null=True, blank=True, related_name="bookings"
    )
    # KA-12 E4.4b: вариант услуги + снимок его имени на языке витрины (вариант могут
    # переименовать/удалить — запись помнит, что именно было куплено).
    variant = models.ForeignKey(
        "ServiceVariant",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="bookings",
    )
    variant_label = models.CharField(max_length=100, blank=True, default="")
    # B6: снимок правил отмены на момент брони ({} = старая запись: бесплатно до
    # начала, возврат, без самопереноса) + сколько раз гость сам переносил.
    cancel_policy = models.JSONField(default=dict, blank=True)
    reschedule_count = models.PositiveSmallIntegerField(default=0)
    price_cents = models.PositiveIntegerField(default=0)  # снимок цены услуги
    # G9: Mehrfachkarte, которой оплачен визит (SET_NULL — карту можно аннулировать,
    # бронь остаётся). null = обычная оплата/депозит/без карты.
    card = models.ForeignKey(
        "Pass", on_delete=models.SET_NULL, null=True, blank=True, related_name="bookings"
    )
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="bookings")
    reference_code = models.CharField(max_length=12, unique=True)  # "T-XXXXXX"
    # DC-4 (ТЗ владельца 2026-08-25): внешний номер сделки — номер кассы, портала
    # или бумажной книги; вводится вручную и ищется поиском сделок. Машинные
    # ключи импорта (external_ref у брони номера) этим полем НЕ подменяются.
    external_code = models.CharField(max_length=50, blank=True, db_index=True)
    # DC-6: счёт, выставленный по записи (finance.Invoice в той же схеме) —
    # без жёсткого FK, как у заявки; повторный клик переиспользует черновик.
    invoice_id = models.UUIDField(null=True, blank=True)
    # DC-8: СНИМОК ставки НДС записи (каталог может поменять ставку позже).
    vat_rate = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("19.00"))
    # DC-9: область действия скидки владельца.
    DISCOUNT_SCOPES = [("deal", _("Ganzer Termin")), ("position", _("Leistung"))]
    discount_scope = models.CharField(max_length=12, choices=DISCOUNT_SCOPES, default="deal")
    # HF-6: несколько периодов, выбранных гостем ЗА ОДИН РАЗ, — это N записей с
    # общим кодом группы (план hf6-multislot-plan-2026-07-31 §2, вариант A). Так
    # движок занятости, календарь и перенос продолжают работать с обычными
    # интервалами; пусто = одиночная бронь, поведение прежнее.
    group_code = models.CharField(max_length=12, blank=True, db_index=True)
    start = models.DateTimeField()
    end = models.DateTimeField()
    # KA-12 E4.4a: конец занятости ресурса с буфером услуги (NULL = `end`).
    occupied_until = models.DateTimeField(null=True, blank=True)
    party_size = models.PositiveSmallIntegerField(default=1)
    # KA-12 GA-1: онлайн-бронь стола выше порога «Sofort bestätigen» — «Gruppenanfrage»,
    # подтверждает только владелец (оплата депозита не подтверждает). Снимком: вебхук и
    # beat не видят живого site_config.
    is_large_party = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=STATUSES, default=STATUS_PENDING)
    note = models.TextField(blank=True)
    source_channel = models.CharField(max_length=50, blank=True)
    # P3 «ценовой слой»: бронь из акции — по FK возвращается лимит кампании при
    # отмене (строковая ссылка: promotions уже импортирует booking.Service).
    promotion = models.ForeignKey(
        "promotions.Promotion",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="bookings",
    )
    # Напоминание (D3c, beat): чтобы слать ровно одно.
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    # B2.2: напоминание о незавершённой оплате депозита — дедуп «одно на бронь».
    payment_reminder_sent_at = models.DateTimeField(null=True, blank=True)
    # UA4-4b wiring: post-visit письмо (danke + запрос отзыва об услуге, beat) —
    # ровно одно на запись, как post_stay_sent_at у StayBooking.
    post_visit_sent_at = models.DateTimeField(null=True, blank=True)

    # P2.5b: онлайн-депозит через Stripe Connect (деньги → бизнесу напрямую).
    PAYMENT_NONE = "none"
    PAYMENT_PENDING = "pending"
    PAYMENT_PAID = "paid"
    # KA-H6: онлайн оплачена только Anzahlung (deposit < итога) — остаток открыт.
    # Раньше вебхук ставил «paid», и остаток пропадал из виду (кнопка оплаты гасла).
    PAYMENT_DEPOSIT = "deposit"
    PAYMENT_REFUNDED = "refunded"
    PAYMENT_STATES = [
        (PAYMENT_NONE, _("None")),
        (PAYMENT_PENDING, _("Pending")),
        (PAYMENT_DEPOSIT, _("Deposit paid")),
        (PAYMENT_PAID, _("Paid")),
        (PAYMENT_REFUNDED, _("Refunded")),
    ]
    deposit_cents = models.PositiveIntegerField(default=0)  # снимок с ресурса
    payment_state = models.CharField(max_length=10, choices=PAYMENT_STATES, default=PAYMENT_NONE)
    # SH-23c: способ оплаты и тип покупателя — как у заказа (общий реестр
    # `apps.core.payment_methods`). Пусто = сделка создана до волны или бизнес
    # предлагает единственный способ; `payment_due_at` держит место до срока
    # (решение владельца Р-4: счёт — до Zahlungsziel, Vorkasse — 3 дня).
    payment_method = models.CharField(
        max_length=16, choices=payment_methods.METHOD_CHOICES, blank=True, default=""
    )
    customer_type = models.CharField(
        max_length=10, choices=payment_methods.CUSTOMER_TYPES, default=payment_methods.PRIVATE
    )
    billing_company = models.CharField(max_length=200, blank=True)
    billing_vat_id = models.CharField(max_length=30, blank=True)
    # CO-2e (В-2): адрес фирмы для счёта (§ 14 UStG), снимок с витрины/карточки.
    billing_address = models.TextField(blank=True)
    payment_due_at = models.DateTimeField(null=True, blank=True)
    stripe_payment_intent = models.CharField(max_length=200, blank=True)  # для refund
    # #7: снимок выбранных Extras [{label, price_cents}] — сумма входит в total_cents
    # (выручку), переживает изменение/удаление Extra.
    extras = models.JSONField(default=list, blank=True)
    # B1.2: промокод/Gutschein (loyalty.Voucher) — снимок кода и скидки (центы);
    # гасится атомарно в services.book (зеркало events/stays).
    voucher_code = models.CharField(max_length=40, blank=True)
    discount_cents = models.PositiveIntegerField(default=0)
    # KA-12 B2-1: сколько из скидки оплачено сертификатом с остатком (Wertgutschein —
    # средство платежа, не Rabatt). Пишется при списании; 0 у легаси-сделок (там
    # действует признак «код = сертификат», `finance.certificate_cents`).
    voucher_paid_cents = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["start"]
        indexes = [
            # Поиск пересечений по ресурсу/интервалу и календарь-вид.
            models.Index(fields=["resource", "start"], name="booking_resource_start_idx"),
            models.Index(fields=["status", "start"], name="booking_status_start_idx"),
            # KA-12 E10.4: hot lists/search (payments, Offene Posten, sales lists, CRM, inbox)
            models.Index(
                fields=["payment_state", "created_at"], name="booking_paystate_created_idx"
            ),
            models.Index(fields=["status", "created_at"], name="booking_status_created_idx"),
            # KA-12 E4.4a: нижняя граница пересечений `end > start − потолок буфера`.
            models.Index(fields=["resource", "end"], name="booking_resource_end_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(reschedule_count__lte=10), name="booking_reschedule_cap"
            ),
        ]

    @property
    def service_label(self) -> str:
        """KA-12 E4.4b: «Услуга · Вариант» из снимка (вариант могли удалить)."""
        name = self.service.name if self.service_id else ""
        if self.variant_label:
            return f"{name} · {self.variant_label}" if name else self.variant_label
        return name

    def __str__(self):
        return f"{self.reference_code} {self.resource} {self.start:%d.%m %H:%M}"

    @property
    def price_eur(self) -> float:
        return self.price_cents / 100

    @property
    def extras_cents(self) -> int:
        """Сумма выбранных Extras (#7), центы."""
        return sum(int(e.get("price_cents", 0)) for e in (self.extras or []))

    @property
    def total_cents(self) -> int:
        """Итого = цена услуги + Extras − скидка Gutschein (выручка/отображение)."""
        return max(0, self.price_cents + self.extras_cents - self.discount_cents)

    @property
    def total_eur(self) -> float:
        return self.total_cents / 100

    @property
    def balance_cents(self) -> int:
        """KA-H6: остаток после онлайн-Anzahlung (0, если оплачено целиком/не платили)."""
        if self.payment_state != self.PAYMENT_DEPOSIT:
            return 0
        return max(0, int(self.total_cents) - int(self.deposit_cents))

    @property
    def balance_eur(self):
        from decimal import Decimal

        return Decimal(self.balance_cents) / 100


class ServiceVariant(I18nMixin, TimestampedModel):
    """KA-12 E4.4b: вариант услуги — «Kurzhaar / Langhaar»: дельты к цене и длительности.

    Хранит ТОЛЬКО отклонения от услуги (знаковые, с потолком в БД): база услуги
    меняется — варианты едут вместе с ней. Итоговую длину/цену считают
    `pricing.effective_minutes`/`variant_price_cents` (кламп ≥ 5 мин и ≥ 0 €)."""

    service = models.ForeignKey(Service, on_delete=models.CASCADE, related_name="variants")
    name = models.CharField(max_length=100)
    name_i18n = models.JSONField(default=dict, blank=True)
    price_delta_cents = models.IntegerField(
        default=0,
        validators=[
            MinValueValidator(-MAX_VARIANT_PRICE_DELTA),
            MaxValueValidator(MAX_VARIANT_PRICE_DELTA),
        ],
    )
    duration_delta_minutes = models.SmallIntegerField(
        default=0,
        validators=[
            MinValueValidator(-MAX_VARIANT_MINUTES_DELTA),
            MaxValueValidator(MAX_VARIANT_MINUTES_DELTA),
        ],
    )
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["service", "name"], name="booking_variant_service_name_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(price_delta_cents__gte=-MAX_VARIANT_PRICE_DELTA)
                & models.Q(price_delta_cents__lte=MAX_VARIANT_PRICE_DELTA),
                name="booking_variant_price_cap",
            ),
            models.CheckConstraint(
                condition=models.Q(duration_delta_minutes__gte=-MAX_VARIANT_MINUTES_DELTA)
                & models.Q(duration_delta_minutes__lte=MAX_VARIANT_MINUTES_DELTA),
                name="booking_variant_duration_cap",
            ),
        ]

    def __str__(self):
        return f"{self.service} · {self.name}"

    def name_localized(self, locale: str | None = None) -> str:
        return self.get_overlay("name", "name_i18n", locale)

    @property
    def price_delta_eur(self) -> float:
        return self.price_delta_cents / 100


class Work(I18nMixin, TimestampedModel):
    """FB-34.50.31: «Arbeit» — снимок результата вместе с услугой, длиной и мастером: гость показывает
    на фото «So möchte ich es auch» и сразу видит минуты и цену.

    Снимок человека — только с его письменного согласия (KUG § 22): запись без отметки не создаётся,
    отозвали — запись удаляется вместе с файлом. Что видно на сайте, решает `works.visible`."""

    CONSENT_WRITTEN = "written"
    CONSENT_NO_PERSON = "no_person"
    CONSENTS = [
        (CONSENT_WRITTEN, _("Die Person hat schriftlich zugestimmt")),
        (CONSENT_NO_PERSON, _("Auf dem Bild ist kein Mensch zu erkennen")),
    ]

    title = models.CharField(max_length=120)
    title_i18n = models.JSONField(default=dict, blank=True)
    text = models.TextField(blank=True)
    text_i18n = models.JSONField(default=dict, blank=True)
    photo = models.JSONField(
        default=dict, blank=True
    )  # FileRef; снимок не заменяется (согласие — на него)
    service = models.ForeignKey(Service, on_delete=models.SET_NULL, null=True, related_name="works")
    variant = models.ForeignKey(
        ServiceVariant, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # Вариант удалили — цена услуги без него была бы не той, что на фото: такую работу прячем.
    with_variant = models.BooleanField(default=False)
    resource = models.ForeignKey(
        Resource, on_delete=models.SET_NULL, null=True, blank=True, related_name="works"
    )
    consent = models.CharField(max_length=12, choices=CONSENTS)
    consent_on = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "-created_at"]
        constraints = [
            # согласие человека — всегда с датой
            models.CheckConstraint(
                condition=models.Q(consent="no_person")
                | models.Q(consent="written", consent_on__isnull=False),
                name="booking_work_consent",
            )
        ]

    def __str__(self):
        return self.title

    def title_localized(self, locale: str | None = None) -> str:
        return self.get_overlay("title", "title_i18n", locale)

    def text_localized(self, locale: str | None = None) -> str:
        return self.get_overlay("text", "text_i18n", locale)

    @property
    def photo_url(self) -> str:
        return self.photo.get("url", "") if isinstance(self.photo, dict) else ""


class ServiceSeasonRate(TimestampedModel):
    """HF-5 (фидбэк владельца 2026-07-31, п. 2): цена услуги на диапазон дат.

    Зеркало `stays.SeasonRate`: у номеров сезонные цены были, у услуг — нет, хотя
    сезонность у мастера ровно та же (праздники, высокий сезон, акционная неделя).
    Перебивает базовую цену услуги на [start_date, end_date] включительно. Окна
    пересекаться не должны (гард в кабинете); при пересечении берётся первое по
    дате начала — как у номеров.
    """

    service = models.ForeignKey(Service, on_delete=models.CASCADE, related_name="season_rates")
    label = models.CharField(max_length=120, blank=True)  # «Feiertage», «Hochsaison»
    start_date = models.DateField()
    end_date = models.DateField()  # включительно
    price_cents = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["start_date"]

    def __str__(self):
        return f"{self.service}: {self.start_date}–{self.end_date}"

    @property
    def price_eur(self) -> float:
        return self.price_cents / 100
