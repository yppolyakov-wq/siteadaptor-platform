"""Date-range-Buchung / Übernachtung (Track E / E1, TENANT).

Движок «по ночам» — параллель apps.booking (по времени суток). Бронь = диапазон
дат ``[arrival, departure)`` (ночь выезда снова свободна); инвентарь = StayUnit с
``quantity`` идентичных юнитов (Ferienwohnung = 1, «Doppelzimmer» = N). Анти-
овербукинг — атомарная пер-ночная проверка занятости под блокировкой строки юнита
(services.book_stay, зеркало anti-oversell/booking). Переиспользуем Customer,
Stripe-Connect-оплату (P2.5b/c), finance, notifications и реестр модулей.
"""

import contextlib
import contextvars
from decimal import Decimal

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core import payment_methods
from apps.core.models import I18nMixin, OwnStructureMixin, TimestampedModel
from apps.promotions.models import Customer
from apps.secrets.fields import EncryptedTextField

# 2026-11-09: память StaySettings.load() на время StaySettings.memo() (расчёт «ab»).
_SETTINGS_MEMO: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "stays_settings_memo", default=None
)

# H3: каталог удобств номера (key, метка DE, эмодзи) — чек-лист на юните,
# иконки на витрине. Узкий фиксированный список под малый отель DACH.
AMENITIES = [
    ("wifi", _("WLAN"), "📶"),
    ("tv", _("TV"), "📺"),
    ("bath", _("Eigenes Bad"), "🛁"),
    ("shower", _("Dusche"), "🚿"),
    ("balcony", _("Balkon/Terrasse"), "🌅"),
    ("aircon", _("Klimaanlage"), "❄️"),
    ("kitchen", _("Küche/Kitchenette"), "🍳"),
    ("minibar", _("Minibar"), "🧊"),
    ("safe", _("Safe"), "🔒"),
    ("desk", _("Schreibtisch"), "🖥️"),
    ("coffee", _("Kaffee/Tee"), "☕"),
    ("hairdryer", _("Föhn"), "💨"),
    ("parking", _("Parkplatz"), "🅿️"),
    ("petfriendly", _("Haustiere erlaubt"), "🐾"),
    ("wheelchair", _("Barrierefrei"), "♿"),
    ("nonsmoking", _("Nichtraucher"), "🚭"),
]
_AMENITY_LABELS = {key: (label, icon) for key, label, icon in AMENITIES}
_AMENITY_KEYS = {key for key, _l, _i in AMENITIES}


class StayUnit(I18nMixin, TimestampedModel, OwnStructureMixin):
    """Тип размещения. ``quantity`` — сколько идентичных юнитов этого типа
    доступно за ночь (анти-овербукинг пускает, пока занятость ночи < quantity).
    Ferienwohnung/Ferienhaus = 1, «Doppelzimmer ×3» = 3."""

    TYPE_ROOM = "room"
    TYPE_APARTMENT = "apartment"
    TYPE_HOUSE = "house"
    TYPE_BED = "bed"
    TYPE_PITCH = "pitch"
    TYPES = [
        (TYPE_ROOM, _("Zimmer")),
        (TYPE_APARTMENT, _("Ferienwohnung")),
        (TYPE_HOUSE, _("Ferienhaus")),
        (TYPE_BED, _("Bett (Schlafsaal)")),
        (TYPE_PITCH, _("Stellplatz")),
    ]

    # FB-20: метка на карточке («Neu», «Beliebt») — реестр apps/core/labels.py.
    badge = models.CharField(max_length=20, blank=True, default="")

    @property
    def badge_label(self) -> str:
        """FB-20: переводимая подпись метки (на витрине — язык клиента)."""
        from apps.core.labels import label_for

        return label_for(self.badge)

    name = models.CharField(max_length=120)
    type = models.CharField(max_length=20, choices=TYPES, default=TYPE_ROOM)
    description = models.TextField(blank=True)
    # L3 (Волна L): переводы имени/описания на НЕОСНОВНЫЕ локали (оверлей
    # {locale: str}). База — в плоских name/description (source of truth, без
    # дрейфа). Аксессоры *_localized / *_i18n_full — через I18nMixin.
    name_i18n = models.JSONField(default=dict, blank=True)
    description_i18n = models.JSONField(default=dict, blank=True)
    quantity = models.PositiveSmallIntegerField(default=1)
    # Цена за ночь (центы, брутто; Stripe-native). Итого = ночи × price_cents.
    price_cents = models.PositiveIntegerField(default=0)
    # DC-8 (решение владельца 2026-08-26): ставка НДС номера. В DE проживание —
    # 7 % (§12 Abs. 2 Nr. 11 UStG); завтрак и прочие допы идут по своей ставке
    # (Aufteilungsgebot), Kurtaxe — вне НДС. Значение попадает СНИМКОМ в бронь.
    vat_rate = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("7.00"))
    # A5a: цена за ночь в Fr/Sa, если задана (0 = как обычная). Сезонные окна —
    # в SeasonRate (перебивают и базу, и выходные).
    weekend_price_cents = models.PositiveIntegerField(default=0)
    # Фидбэк 2026-07-30: Lücken-Deal НА КОНКРЕТНЫЙ номер (не только глобально).
    # 0 = наследовать настройку тенанта (StaySettings.gap_*); >0 перебивает её.
    gap_max_nights = models.PositiveSmallIntegerField(default=0)
    gap_discount_percent = models.PositiveSmallIntegerField(default=0)
    min_nights = models.PositiveSmallIntegerField(default=1)
    max_guests = models.PositiveSmallIntegerField(default=2)
    # FB-29 R5: своя структура страницы поверх общей — {hidden, shown, layout, blocks_first}
    # (`apps.core.object_structure`). `db_default`: во время деплоя старые контейнеры ещё
    # пишут строки без этого поля.
    page_override = models.JSONField(default=dict, db_default={}, blank=True)
    # FB-33 M2b-2b: свои вопросы FAQ номера [{q, a}] и их переводы {locale: [{q?, a?}]} по
    # позиции (пишет только `apps.core.object_faq`). `db_default` — как у `page_override`.
    faq = models.JSONField(default=list, db_default=[], blank=True)
    faq_i18n = models.JSONField(default=dict, db_default={}, blank=True)
    is_active = models.BooleanField(default=True)
    # P2.5b-аналог: депозит за бронь (центы; 0 = без депозита). Анти-no-show.
    deposit_cents = models.PositiveIntegerField(default=0)
    # Даже после оплаты держать бронь pending до ручного подтверждения бизнесом.
    require_manual_confirm = models.BooleanField(default=False)
    # Фото номера: список FileRef-конвертов (как catalog.Product.images):
    # {"id","url","alt","is_primary","sort_order"}. Первое/primary — обложка.
    images = models.JSONField(default=list, blank=True)
    # H3: богатая карточка номера. area_sqm — площадь, м² (0 = не указана);
    # bed_type — свободный текст («Doppelbett», «2 Einzelbetten», «Queensize»);
    # amenities — список ключей из AMENITIES (удобства, иконки на витрине).
    area_sqm = models.PositiveSmallIntegerField(default=0)
    bed_type = models.CharField(max_length=80, blank=True)
    amenities = models.JSONField(default=list, blank=True)
    # UB3-2: подборки владельца («Mit Seeblick», «Familienzimmer») — номер может
    # входить в несколько; на витрине это фасет-чипы листинга (?kollektion=<slug>).
    collections = models.ManyToManyField(
        "collections.Collection", blank=True, related_name="stay_units"
    )

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def faq_list(self) -> list:
        """FB-33 M2b-2b: свои вопросы FAQ [{q, a}] (мусор → [], без краша)."""
        from apps.core import object_faq

        return object_faq.items(self, "stay")

    def faq_localized(self, locale: str | None = None) -> list:
        """FB-33 M2b-2b: свои вопросы на языке витрины (перевод поэлементно, иначе база)."""
        from apps.core import object_faq

        return object_faq.localized(self, "stay", locale)

    def name_localized(self, locale: str | None = None) -> str:
        """L3: имя юнита на локали (перевод из name_i18n, иначе базовое name)."""
        return self.get_overlay("name", "name_i18n", locale)

    def description_localized(self, locale: str | None = None) -> str:
        """L3: описание юнита на локали (перевод из description_i18n, иначе базовое)."""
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
    def amenity_badges(self) -> list:
        """[(label, icon), …] для активных удобств — в порядке каталога AMENITIES."""
        chosen = set(self.amenities or [])
        return [(label, icon) for key, label, icon in AMENITIES if key in chosen]

    def card_amenity_badges(self, only=(), limit=4) -> list:
        """HF-2: пиктограммы удобств для КАРТОЧКИ номера (короткий список).

        `only` — выбор владельца (site_config["stay_card_amenities"]): показываем
        пересечение с удобствами номера, чтобы карточка не обещала того, чего в
        этом номере нет. Пусто — первые `limit` удобств самого номера."""
        chosen = set(self.amenities or [])
        if only:
            chosen &= set(only)
        return [(label, icon) for key, label, icon in AMENITIES if key in chosen][:limit]

    @property
    def image_url(self) -> str:
        """URL обложки (primary или первое фото); пусто, если фото нет."""
        if not self.images:
            return ""
        primary = next((i for i in self.images if i.get("is_primary")), self.images[0])
        return primary.get("url", "")

    @property
    def price_eur(self) -> float:
        return self.price_cents / 100

    @property
    def deposit_eur(self) -> float:
        return self.deposit_cents / 100

    @property
    def weekend_price_eur(self) -> float:
        return self.weekend_price_cents / 100


class RatePlanQuerySet(models.QuerySet):
    def for_unit(self, unit):
        """Z-4: тарифы, применимые к категории — ``applies_to_all`` или эта категория
        в ``units``. Через Exists: без дублей и distinct(), ordering сохраняется."""
        through = RatePlan.units.through
        return self.filter(
            models.Q(applies_to_all=True)
            | models.Exists(through.objects.filter(rateplan=models.OuterRef("pk"), stayunit=unit))
        )


class RatePlan(I18nMixin, TimestampedModel):
    """Тариф (Rate Plan, H1) — альтернативный способ продать те же номера: Basis,
    Nicht-stornierbar, mit Frühstück, Halbpension, Frühbucher, Flexibel. Z-4: тариф
    для всех категорий (``applies_to_all``) или только для ``units``; явный флаг, а не
    «пустой набор = все» — удаление последней категории не расширяет тариф. Цена = посуточная (база/сезон/выходные) с
    модификатором тарифа ``percent_adjust`` (%) + надбавкой за ночь ``surcharge_cents``
    (напр. завтрак +12 €/ночь). Условия отмены показываем гостю ДО оплаты."""

    MEAL_NONE = "none"
    MEAL_BREAKFAST = "breakfast"
    MEAL_HALF = "half_board"
    MEAL_FULL = "full_board"
    MEALS = [
        (MEAL_NONE, _("Ohne Verpflegung")),
        (MEAL_BREAKFAST, _("Frühstück")),
        (MEAL_HALF, _("Halbpension")),
        (MEAL_FULL, _("Vollpension")),
    ]

    CANCEL_FLEXIBLE = "flexible"
    CANCEL_NONREF = "non_refundable"
    CANCELLATIONS = [
        (CANCEL_FLEXIBLE, _("Kostenlose Stornierung")),
        (CANCEL_NONREF, _("Nicht erstattbar")),
    ]

    name = models.CharField(max_length=120)
    description = models.CharField(max_length=300, blank=True)
    # L3/DL: overlay-переводы (база в плоском поле = de, переводы тут).
    name_i18n = models.JSONField(default=dict, blank=True)
    description_i18n = models.JSONField(default=dict, blank=True)
    # Модификатор посуточной цены, % со знаком: −10 = тариф дешевле на 10 %,
    # +5 = надбавка. 0 = базовая цена.
    percent_adjust = models.SmallIntegerField(default=0)
    # Надбавка за ночь (центы) — питание/сервис. Складывается после процента.
    surcharge_cents = models.PositiveIntegerField(default=0)
    meal_plan = models.CharField(max_length=20, choices=MEALS, default=MEAL_NONE)
    cancellation = models.CharField(max_length=20, choices=CANCELLATIONS, default=CANCEL_FLEXIBLE)
    # Бесплатная отмена до N дней до заезда (для flexible; 0 = до дня заезда).
    free_cancel_days = models.PositiveSmallIntegerField(default=0)
    # G7: предоплата по тарифу, % от итога (0 = без предоплаты / оплата на месте;
    # 100 = полная Vorkasse). Если задан и подключён Stripe Connect — гость платит
    # этот % онлайн при брони. 0 → фолбэк на депозит юнита (E4), если он задан.
    prepayment_percent = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    # Z-4 (E4.6c): для всех категорий или только для выбранных. False + пустой набор =
    # тариф нигде не продаётся (осознанно — не «для всех»).
    applies_to_all = models.BooleanField(default=True)
    units = models.ManyToManyField(StayUnit, blank=True, related_name="rate_plans")

    objects = RatePlanQuerySet.as_manager()

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name

    def unit_ids(self) -> set:
        """pk категорий тарифа (из prefetch-кэша; без prefetch — запрос на тариф)."""
        return {u.pk for u in self.units.all()}

    def applies_to(self, unit) -> bool:
        """Паритет с ``RatePlanQuerySet.for_unit`` (замок test_z4)."""
        return self.applies_to_all or unit.pk in self.unit_ids()

    @property
    def meal_included(self) -> bool:
        return self.meal_plan != self.MEAL_NONE

    @property
    def surcharge_eur(self) -> float:
        return self.surcharge_cents / 100

    def name_localized(self, locale: str | None = None) -> str:
        """L3/DL: имя тарифа на локали (перевод из name_i18n, иначе базовое name)."""
        return self.get_overlay("name", "name_i18n", locale)

    def description_localized(self, locale: str | None = None) -> str:
        return self.get_overlay("description", "description_i18n", locale)


class SeasonRate(TimestampedModel):
    """Сезонный тариф юнита (A5a): цена за ночь на диапазон дат [start, end]
    включительно. Перебивает базовую и выходную цену. Окна не должны
    пересекаться (гард — ``services.add_season_rate``, Z-4); при старом пересечении
    берётся первое по ``start_date``."""

    unit = models.ForeignKey(StayUnit, on_delete=models.CASCADE, related_name="season_rates")
    label = models.CharField(max_length=120, blank=True)  # «Hochsaison», «Weihnachten»
    start_date = models.DateField()
    end_date = models.DateField()  # включительно
    price_cents = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["start_date"]

    def __str__(self):
        return f"{self.unit}: {self.start_date}–{self.end_date}"

    @property
    def price_eur(self) -> float:
        return self.price_cents / 100


class Room(TimestampedModel):
    """PMS-R1 (план pms-rooms-plan-2026-07-28): физический номер («101») внутри
    категории StayUnit. Разбивка ПОВЕРХ счётчика (Вариант A, паттерн склада):
    пока комнат нет — ничего не меняется нигде; при заведённых quantity
    синхронизируется с числом активных комнат (services.sync_room_quantity)."""

    HK_CLEAN = "clean"
    HK_DIRTY = "dirty"
    HK_INSPECTED = "inspected"
    HK_STATES = [
        (HK_CLEAN, _("Sauber")),
        (HK_DIRTY, _("Zu reinigen")),
        (HK_INSPECTED, _("Geprüft")),
    ]

    unit = models.ForeignKey(StayUnit, on_delete=models.CASCADE, related_name="rooms")
    number = models.CharField(max_length=40)
    sort_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    notes = models.CharField(max_length=200, blank=True)
    # PMS-R4 (хаускипинг-lite): выезд гостя → dirty; стойка отмечает «Sauber».
    housekeeping = models.CharField(max_length=12, choices=HK_STATES, default=HK_CLEAN)

    class Meta:
        ordering = ["sort_order", "number"]
        constraints = [
            models.UniqueConstraint(fields=["unit", "number"], name="stays_room_unique_number")
        ]

    def __str__(self):
        return f"{self.number} · {self.unit.name}"


class NightRate(TimestampedModel):
    """KA-12 Z-2 (E4.6): переопределение ОДНОЙ ночи категории — цена и ограничения дня.

    Храним только переопределённые дни (нейтральная строка запрещена constraint'ом —
    сервис её удаляет). Цена ночи: NightRate → SeasonRate → выходные → база, затем
    тариф и occupancy. Ограничения — только витрина (как G12): ``stop_sell`` — ночь
    не продаётся онлайн; ``min_nights`` — минимум ночей при заезде в этот день;
    ``no_checkin``/``no_checkout`` — запрет заезда/выезда в этот день. Брони уже
    проданных ночей не трогаются (их цена — снимок ``StayBooking.night_prices``)."""

    unit = models.ForeignKey(
        StayUnit, on_delete=models.CASCADE, related_name="night_rates", db_index=False
    )
    day = models.DateField()
    price_cents = models.PositiveIntegerField(null=True, blank=True)  # None — цену не трогаем
    stop_sell = models.BooleanField(default=False)
    min_nights = models.PositiveSmallIntegerField(default=0)
    no_checkin = models.BooleanField(default=False)
    no_checkout = models.BooleanField(default=False)

    class Meta:
        constraints = [
            # Имя явно: копия шаблонной схемы (T-10) сверяет имена constraint'ов.
            models.UniqueConstraint(fields=["unit", "day"], name="stays_nightrate_unit_day_uniq"),
            models.CheckConstraint(
                condition=models.Q(min_nights__lte=365), name="stays_nightrate_min_nights_cap"
            ),
            models.CheckConstraint(
                condition=models.Q(price_cents__isnull=True) | models.Q(price_cents__gt=0),
                name="stays_nightrate_price_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(price_cents__isnull=False)
                | models.Q(stop_sell=True)
                | models.Q(min_nights__gt=0)
                | models.Q(no_checkin=True)
                | models.Q(no_checkout=True),
                name="stays_nightrate_not_neutral",
            ),
        ]

    def __str__(self):
        return f"{self.unit_id} {self.day}"


class UnitBlock(TimestampedModel):
    """Блокировка дат юнита (ремонт/своё проживание/Wartung). Занимает ночи
    ``[start_date, end_date]`` ВКЛЮЧИТЕЛЬНО — считается как занятость при подборе
    (в отличие от брони, где departure — день выезда, уже свободный)."""

    unit = models.ForeignKey(StayUnit, on_delete=models.CASCADE, related_name="blocks")
    start_date = models.DateField()
    end_date = models.DateField()  # последняя заблокированная ночь (включительно)
    reason = models.CharField(max_length=120, blank=True)
    # A5b: источник блока. "" = ручной; иначе pk ICalSource (импортированные блоки
    # пересоздаются при синке, ручные не трогаем).
    source_id_ref = models.CharField(max_length=40, blank=True, db_index=True)
    # KA-12 E4.10a: блок КОНКРЕТНОЙ комнаты (ремонт 104). NULL — прежний блок категории
    # (iCal/OTA всегда без комнаты). В ёмкости считается так же — за один номер; гостю
    # эту комнату не назначить, в шахматке блок стоит в её полосе.
    room = models.ForeignKey(
        "Room", on_delete=models.SET_NULL, null=True, blank=True, related_name="blocks"
    )

    class Meta:
        ordering = ["start_date"]

    def __str__(self):
        return f"{self.unit}: {self.start_date}–{self.end_date}"


class StayBooking(TimestampedModel):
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
    # Статусы, занимающие ночи (пересечения считаем только по ним).
    ACTIVE_STATUSES = (STATUS_PENDING, STATUS_CONFIRMED)

    unit = models.ForeignKey(StayUnit, on_delete=models.PROTECT, related_name="bookings")
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="stays")
    reference_code = models.CharField(max_length=12, unique=True)  # "S-XXXXXX"
    # DC-4 (ТЗ владельца 2026-08-25): внешний номер сделки — номер кассы, портала
    # или бумажной книги; вводится вручную и ищется поиском сделок. Машинные
    # ключи импорта (external_ref у брони номера) этим полем НЕ подменяются.
    external_code = models.CharField(max_length=50, blank=True, db_index=True)
    # DC-8: СНИМОК ставки НДС на момент брони (смена ставки в каталоге не
    # переписывает прошлые сделки — GoBD). Допы несут свою ставку в снимке.
    vat_rate = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("7.00"))
    # DC-9: на что действует скидка владельца — вся сделка (дефолт) или позиция.
    DISCOUNT_SCOPES = [("deal", _("Ganze Buchung")), ("position", _("Übernachtung"))]
    discount_scope = models.CharField(max_length=12, choices=DISCOUNT_SCOPES, default="deal")
    arrival = models.DateField()
    departure = models.DateField()
    guests = models.PositiveSmallIntegerField(default=1)  # итого (adults + children)
    # G5: число забронированных номеров этого типа в одной брони (семьи/группы).
    # Бронь занимает ``rooms`` из quantity на каждую ночь; цена/депозит × rooms.
    rooms = models.PositiveSmallIntegerField(default=1)
    # PMS-R2: назначенный физический номер (NULL = «ohne Zimmer» — легитимно:
    # онлайн/OTA-брони приходят без номера; назначает стойка). Комната
    # принадлежит категории — при смене unit сбрасывается (move_stay).
    room = models.ForeignKey(
        Room, on_delete=models.SET_NULL, null=True, blank=True, related_name="bookings"
    )
    # KA-12 E4.10b: при rooms > 1 — остальные назначенные номера (первый — `room`,
    # его читают шахматка, карточка и хаускипинг). Всего назначено ≤ rooms.
    extra_rooms = models.ManyToManyField(Room, blank=True, related_name="extra_bookings")
    # KA-12 Z-1: цены ночей на момент брони [[iso, cents, label], …] — на ОДИН номер,
    # после тарифа/occupancy, до авто-скидки. Источник разбивки карточки: прайс,
    # изменённый после брони, сделку не переписывает. Пусто — легаси-бронь.
    night_prices = models.JSONField(default=list, blank=True)
    # H5: разбивка гостей (вместимость = adults + children ≤ max_guests). guests
    # держим как итог для совместимости; adults/children — для Kurtaxe и отображения.
    adults = models.PositiveSmallIntegerField(default=1)
    children = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=20, choices=STATUSES, default=STATUS_PENDING)
    note = models.TextField(blank=True)
    source_channel = models.CharField(max_length=50, blank=True)
    # G11: id брони во внешнем канале (Booking/Airbnb…) — для идемпотентного импорта.
    external_ref = models.CharField(max_length=120, blank=True, db_index=True)
    # KA-12 Z-5 (О-7): отметки стойки — НЕ статус FSM. checked_out_at ставит хук
    # перехода в fulfilled (кнопка/доска/Heute); NULL у fulfilled = закрыто автоматикой.
    checked_in_at = models.DateTimeField(null=True, blank=True)
    checked_out_at = models.DateTimeField(null=True, blank=True)
    # Напоминание перед заездом (beat, E3): чтобы слать ровно одно.
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    # B2.3: напоминание о незавершённой предоплате — дедуп «одно на бронь».
    payment_reminder_sent_at = models.DateTimeField(null=True, blank=True)
    # G2: post-stay письмо (благодарность + запрос отзыва) после выезда — ровно одно.
    post_stay_sent_at = models.DateTimeField(null=True, blank=True)
    # Снимок цены за ночь (центы) на момент брони — цена юнита может меняться.
    price_cents = models.PositiveIntegerField(default=0)
    # Снимок ИТОГА (центы) — с учётом сезонных/выходных тарифов (A5a). Считается
    # в services.book_stay/move_stay (pricing.quote_total); finance берёт его.
    total_cents = models.PositiveIntegerField(default=0)
    # #7: снимок выбранных Extras (Frühstück/Parkplatz …): [{label, price_cents}].
    # Сумма уже включена в total_cents. Переживает изменение/удаление Extra.
    extras = models.JSONField(default=list, blank=True)
    # H1: выбранный тариф (для статистики; SET_NULL — тариф можно удалить).
    rate_plan = models.ForeignKey(
        "RatePlan", null=True, blank=True, on_delete=models.SET_NULL, related_name="bookings"
    )
    # H1: снимок тарифа на момент брони — переживает удаление/правку RatePlan и
    # несёт модификаторы для пересчёта при переносе (move_stay). Ключи: name,
    # meal_plan/meal_label, cancellation/cancellation_label, free_cancel_days,
    # percent_adjust, surcharge_cents. Сумма уже в total_cents.
    rate_snapshot = models.JSONField(default=dict, blank=True)

    # P2.5b/c reuse: депозит/предоплата через Stripe Connect (деньги → бизнесу).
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
    deposit_cents = models.PositiveIntegerField(default=0)  # снимок с юнита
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
    # A5: выставленная Rechnung (finance.Invoice.id) — гард от двойного счёта.
    invoice_id = models.UUIDField(null=True, blank=True)
    # H9: снимок Kurtaxe (курортный сбор) на бронь, центы. Уже включён в total_cents;
    # хранится отдельно для отдельной строки счёта (часто без 7 % Beherbergung-НДС).
    kurtaxe_cents = models.PositiveIntegerField(default=0)
    # H4a: применённый промокод (Voucher) — снимок кода и суммы скидки (центы).
    # Скидка уже вычтена из total_cents; снимок переживает изменение/удаление ваучера.
    voucher_code = models.CharField(max_length=12, blank=True)
    discount_cents = models.PositiveIntegerField(default=0)
    # KA-12 B2-1: сколько из скидки оплачено сертификатом с остатком (Wertgutschein —
    # средство платежа, не Rabatt). Пишется при списании; 0 у легаси-сделок (там
    # действует признак «код = сертификат», `finance.certificate_cents`).
    voucher_paid_cents = models.PositiveIntegerField(default=0)
    # G4: авто-скидка (LOS / Frühbucher / Last-Minute) на проживание — снимок суммы
    # (центы) и подписи. Уже вычтена из total_cents; считается в services по датам/
    # сроку до заезда и настройкам StaySettings. Отдельно от промокода (стыкуется).
    auto_discount_cents = models.PositiveIntegerField(default=0)
    auto_discount_label = models.CharField(max_length=80, blank=True)
    # P4 «ценовой слой»: бронь из акции — по FK возвращается лимит кампании при
    # отмене (строковая ссылка: promotions уже ссылается на stays.StayUnit).
    promotion = models.ForeignKey(
        "promotions.Promotion",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="stay_bookings",
    )

    class Meta:
        ordering = ["arrival"]
        indexes = [
            # Поиск пересечений по юниту/дате и календарь загрузки.
            models.Index(fields=["unit", "arrival"], name="stay_unit_arrival_idx"),
            models.Index(fields=["status", "arrival"], name="stay_status_arrival_idx"),
            # KA-12 E10.4: hot lists/search (payments, Offene Posten, sales lists, CRM, inbox)
            models.Index(fields=["payment_state", "created_at"], name="stay_paystate_created_idx"),
            models.Index(fields=["status", "created_at"], name="stay_status_created_idx"),
        ]

    def __str__(self):
        return f"{self.reference_code} {self.unit} {self.arrival:%d.%m}–{self.departure:%d.%m}"

    @property
    def nights(self) -> int:
        return (self.departure - self.arrival).days

    @property
    def total_eur(self):
        from decimal import Decimal

        return Decimal(self.total_cents) / 100

    @property
    def kurtaxe_eur(self):
        from decimal import Decimal

        return Decimal(self.kurtaxe_cents) / 100

    @property
    def discount_eur(self):
        from decimal import Decimal

        return Decimal(self.discount_cents) / 100

    @property
    def auto_discount_eur(self):
        from decimal import Decimal

        return Decimal(self.auto_discount_cents) / 100

    @property
    def deposit_eur(self):
        from decimal import Decimal

        return Decimal(self.deposit_cents) / 100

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


class ICalSource(TimestampedModel):
    """Внешний iCal-фид (Booking.com/Airbnb) для юнита (A5b). Синк заводит блоки
    на занятые диапазоны (UnitBlock с source_id_ref=pk), анти-двойная-бронь."""

    unit = models.ForeignKey(StayUnit, on_delete=models.CASCADE, related_name="ical_sources")
    label = models.CharField(max_length=80, blank=True)  # «Booking.com», «Airbnb»
    url = models.URLField(max_length=500)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_status = models.CharField(max_length=120, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["label"]

    def __str__(self):
        return f"{self.unit}: {self.label or self.url}"


class Channel(TimestampedModel):
    """G11: внешний канал продаж (Booking.com/Airbnb/Expedia/прочее) на тенанта.

    Vendor-agnostic запись о подключённом канале: учёт броней из него
    (StayBooking.source_channel/external_ref), статус и лог последней синхронизации.
    Реальный 2-way (ARI-push + reservations-API) требует партнёрских ключей OTA —
    подключается адаптером позже; iCal-импорт занятости работает уже сейчас (A5b).
    """

    KIND_BOOKING = "booking"
    KIND_AIRBNB = "airbnb"
    KIND_EXPEDIA = "expedia"
    KIND_OTHER = "other"
    KINDS = [
        (KIND_BOOKING, _("Booking.com")),
        (KIND_AIRBNB, _("Airbnb")),
        (KIND_EXPEDIA, _("Expedia")),
        (KIND_OTHER, _("Anderer Kanal")),
    ]

    kind = models.CharField(max_length=20, choices=KINDS, default=KIND_OTHER)
    name = models.CharField(max_length=120, blank=True)  # метка (напр. «Booking — Hauptkonto»)
    is_active = models.BooleanField(default=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_status = models.CharField(max_length=200, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["kind", "name"]

    def __str__(self):
        return self.name or self.get_kind_display()


class StaySettings(I18nMixin, TimestampedModel):
    """Настройки размещения на тенанта (H9) — синглтон в схеме тенанта.

    Kurtaxe/Tourismusabgabe: сбор за взрослого за ночь (центы; 0 = выключено). Дети
    по умолчанию бесплатно (малый отель — без возрастных сеток). Сумма брони =
    adults × nights × kurtaxe_cents."""

    kurtaxe_cents = models.PositiveIntegerField(default=0)
    kurtaxe_label = models.CharField(max_length=80, default="Kurtaxe")
    kurtaxe_children_free = models.BooleanField(default=True)
    # KA-12 Z-6: ставка за ребёнка за ночь (центы) — действует при kurtaxe_children_free=False.
    kurtaxe_child_cents = models.PositiveIntegerField(default=0)
    # H6: Hausordnung / правила проживания (свободный текст; пусто = страницы нет).
    house_rules = models.TextField(blank=True)
    # L3/DL: overlay-перевод Hausordnung (база = de-плоское поле, переводы тут).
    house_rules_i18n = models.JSONField(default=dict, blank=True)

    @property
    def kurtaxe_eur(self):
        """Ставка взрослого в €. Z-6: без свойства форма показывала пустое поле, и
        сохранение одной Hausordnung обнуляло Kurtaxe."""
        from decimal import Decimal

        return Decimal(self.kurtaxe_cents) / 100

    @property
    def kurtaxe_child_eur(self):
        from decimal import Decimal

        return Decimal(self.kurtaxe_child_cents) / 100

    def house_rules_localized(self, locale: str | None = None) -> str:
        """L3/DL: Hausordnung на локали (перевод из house_rules_i18n, иначе база)."""
        return self.get_overlay("house_rules", "house_rules_i18n", locale)

    # G4: авто-скидки на проживание — список правил (несколько на тип, многоступенчато).
    # Правило: {"kind": los|early_bird|last_minute, "threshold": int, "percent": int}.
    #   los: ночей ≥ threshold; early_bird: до заезда ≥ threshold дней;
    #   last_minute: до заезда ≤ threshold дней. Применяется к проживанию (без
    #   Extras/Kurtaxe); из подходящих берётся максимальный процент (не суммируются).
    auto_discount_rules = models.JSONField(default=list, blank=True)

    KIND_LOS = "los"
    KIND_EARLY = "early_bird"
    KIND_LAST = "last_minute"
    AUTO_DISCOUNT_KINDS = [
        (KIND_LOS, _("Langzeit (ab N Nächten)")),
        (KIND_EARLY, _("Frühbucher (ab N Tagen vorher)")),
        (KIND_LAST, _("Last-Minute (bis N Tage vorher)")),
    ]

    # G12: правила продаж («Verkaufsregeln», revenue management) — список правил
    # (паттерн G4). Правило: {"start": "YYYY-MM-DD"|"", "end": ""|…, "unit": "<pk>"|"",
    #   "min_nights": int, "max_nights": int, "no_checkin": [0..6], "no_checkout": [0..6]}
    # min/max/no_checkin матчатся по ДАТЕ ЗАЕЗДА в периоде, no_checkout — по дате
    # выезда; пустые границы = всегда, пустой unit = все номера. Гейтится ТОЛЬКО
    # витрина (кабинет владельца — walk-in — правила не ограничивают).
    restriction_rules = models.JSONField(default=list, blank=True)
    # G12: окно бронирования — глубина (макс. дней вперёд; 0 = выкл, жёсткий кап —
    # горизонт витрины) и минимальный срок до заезда в днях (0 = можно на сегодня).
    max_advance_days = models.PositiveSmallIntegerField(default=0)
    min_advance_days = models.PositiveSmallIntegerField(default=0)

    # PMS-D: ручные occupancy-правила цены («занятость ≥ X % → ±Y % на ночь»).
    # Правило: {"occupancy": 1..100, "percent": −50..+50}. ТОЛЬКО витрина
    # (стойка/reprice — базовая цена); без автопилота и цен конкурентов.
    occupancy_rules = models.JSONField(default=list, blank=True)

    # Lücken-Deal (фидбэк 2026-07-28): суперскидка на короткие промежутки
    # между бронями. gap_max_nights = 0 → выкл; иначе свободный отрезок
    # ≤ N ночей, зажатый занятыми ночами с обеих сторон, продаётся со
    # скидкой gap_discount_percent (лучший из кандидатов G4, не суммируется).
    gap_max_nights = models.PositiveSmallIntegerField(default=0)
    gap_discount_percent = models.PositiveSmallIntegerField(default=25)
    # KA-12 Z-5 (Р-8): час check-out (местное время) — после него автоматика закрывает
    # выезд сегодняшнего дня; check-in — только подсказка стойке в «Heute».
    checkin_hour = models.PositiveSmallIntegerField(default=15)
    checkout_hour = models.PositiveSmallIntegerField(default=14)

    def clean_restriction_rules(self) -> list[dict]:
        """G12: очищенный список правил продаж (кап 50, валидные поля/диапазоны)."""
        out = []
        for r in self.restriction_rules or []:
            if not isinstance(r, dict):
                continue
            try:
                rule = {
                    "start": str(r.get("start", ""))[:10],
                    "end": str(r.get("end", ""))[:10],
                    "unit": str(r.get("unit", ""))[:40],
                    "min_nights": max(0, min(int(r.get("min_nights", 0) or 0), 365)),
                    "max_nights": max(0, min(int(r.get("max_nights", 0) or 0), 365)),
                    "no_checkin": sorted(
                        {int(d) for d in (r.get("no_checkin") or []) if 0 <= int(d) <= 6}
                    ),
                    "no_checkout": sorted(
                        {int(d) for d in (r.get("no_checkout") or []) if 0 <= int(d) <= 6}
                    ),
                }
            except (TypeError, ValueError):
                continue
            # Пустое правило (ничего не ограничивает) не храним.
            if (
                rule["min_nights"]
                or rule["max_nights"]
                or rule["no_checkin"]
                or rule["no_checkout"]
            ):
                out.append(rule)
        return out[:50]

    def clean_auto_rules(self) -> list[dict]:
        """Очищенный список правил авто-скидок (валидные kind/threshold/percent)."""
        kinds = {k for k, _ in self.AUTO_DISCOUNT_KINDS}
        out = []
        for r in self.auto_discount_rules or []:
            if not isinstance(r, dict) or r.get("kind") not in kinds:
                continue
            try:
                threshold = max(0, int(r.get("threshold", 0)))
                percent = max(0, min(int(r.get("percent", 0)), 90))
            except (TypeError, ValueError):
                continue
            if threshold and percent:
                out.append({"kind": r["kind"], "threshold": threshold, "percent": percent})
        return out

    def clean_occupancy_rules(self) -> list[dict]:
        """PMS-D: очищенные правила «занятость ночи ≥ X % → цена ночи ±Y %».

        Кап 10 правил; occupancy 1..100, percent −50..+50 (0 отбрасываем).
        Применение выбирает правило с МАКСИМАЛЬНЫМ порогом (не суммирует) —
        см. pricing.occupancy_adjust; ручной режим, без автопилота/AI."""
        out = []
        for r in self.occupancy_rules or []:
            if not isinstance(r, dict):
                continue
            try:
                occupancy = int(r.get("occupancy", 0))
                percent = int(r.get("percent", 0))
            except (TypeError, ValueError):
                continue
            if 1 <= occupancy <= 100 and percent and -50 <= percent <= 50:
                out.append({"occupancy": occupancy, "percent": percent})
        return out[:10]

    class Meta:
        verbose_name = "Stay settings"
        verbose_name_plural = "Stay settings"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(checkin_hour__lte=23), name="stay_settings_checkin_hour_lte_23"
            ),
            models.CheckConstraint(
                condition=models.Q(checkout_hour__lte=23),
                name="stay_settings_checkout_hour_lte_23",
            ),
        ]

    def __str__(self):
        return "Stay settings"

    @classmethod
    def load(cls):
        """Единственная строка настроек схемы (создаёт дефолтную при первом обращении).

        2026-11-09: внутри ``StaySettings.memo()`` (расчёт «ab» каталога города по
        десяткам заездов) — одна строка на весь расчёт вместо трёх запросов на заезд.
        Вне контекста — всегда свежее чтение (бронь, кабинет)."""
        memo = _SETTINGS_MEMO.get()
        if memo is not None:
            if "obj" not in memo:
                memo["obj"] = cls._load()
            return memo["obj"]
        return cls._load()

    @classmethod
    @contextlib.contextmanager
    def memo(cls):
        token = _SETTINGS_MEMO.set({})
        try:
            yield
        finally:
            _SETTINGS_MEMO.reset(token)

    @classmethod
    def _load(cls):
        obj = cls.objects.first()
        if obj is None:
            obj = cls.objects.create()
        return obj

    DEFAULT_CHECKIN_HOUR = 15
    DEFAULT_CHECKOUT_HOUR = 14

    @classmethod
    def hours(cls) -> tuple[int, int]:
        """Z-5: (check-in, check-out) ТОЛЬКО чтением — beat не должен создавать
        строку настроек в каждой схеме (``load()`` создаёт)."""
        row = cls.objects.values_list("checkin_hour", "checkout_hour").first()
        return row or (cls.DEFAULT_CHECKIN_HOUR, cls.DEFAULT_CHECKOUT_HOUR)


class GuestRegistration(TimestampedModel):
    """G6: цифровой Meldeschein (Bundesmeldegesetz §29–30) для Online-Checkin.

    Гость заполняет данные ведущего гостя при заезде по подписанной ссылке. По
    закону Meldeschein хранится 1 год после выезда, затем уничтожается — чистит
    beat-задача (tasks.purge_old_registrations). Простая электронная подпись:
    Ф.И.О. печатью + отметка времени и IP (eIDAS «einfache» для онлайн-чек-ина)."""

    booking = models.OneToOneField(
        StayBooking, on_delete=models.CASCADE, related_name="registration"
    )
    last_name = models.CharField(max_length=120)
    first_name = models.CharField(max_length=120)
    birth_date = models.DateField(null=True, blank=True)
    nationality = models.CharField(max_length=80, blank=True)
    street = models.CharField(max_length=200, blank=True)
    postal_code = models.CharField(max_length=20, blank=True)
    city = models.CharField(max_length=120, blank=True)
    country = models.CharField(max_length=80, blank=True)
    # Для иностранных гостей (по §30 BMG) — тип/номер документа, опционально.
    doc_type = models.CharField(max_length=40, blank=True)
    # MT-2: номер документа шифруется в БД (Fernet) — это самая чувствительная
    # строка Meldeschein, и до сих пор она лежала открытым текстом. Поле терпит
    # легаси-плейнтекст (читается как есть, шифруется при следующей записи), но
    # ФИЛЬТРОВАТЬ по нему нельзя — Fernet недетерминирован. Проверено: нигде не
    # фильтруется, только запись во вьюхе чек-ина и вывод в списке заездов.
    doc_number = EncryptedTextField(blank=True)
    accompanying = models.PositiveSmallIntegerField(default=0)  # Mitreisende
    # Простая подпись: печатное Ф.И.О. + подтверждение, отметка времени/IP.
    signed_name = models.CharField(max_length=200)
    signed_at = models.DateTimeField(null=True, blank=True)
    signed_ip = models.GenericIPAddressField(null=True, blank=True)
    # KA-12 Z-6: Meldeschein внесён на стойке (гость подписывает распечатку). Онлайн-подпись
    # гостя (False) стойка не перетирает — признак не зависит от того, был ли известен IP.
    entered_at_desk = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Meldeschein {self.booking.reference_code}"
