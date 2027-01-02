"""Событие/ретрит с платным билетом и ростером участников (A6, TENANT).

Event — мероприятие на дату с вместимостью и ценой за место; Ticket — билет
клиента (несколько мест + анкета). Анти-овердрафт мест — атомарно под блокировкой
строки Event (services.book_ticket, зеркало anti-oversell). Оплата — Stripe
Connect (как P2.5/E4, A6c), выручка — в finance. Переиспуем Customer/notifications/
реестр модулей. Покрывает A6: Konzert/Workshop/Yoga/Retreat/Tour с билетами.
"""

from datetime import date
from decimal import Decimal

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core import payment_methods
from apps.core.models import I18nMixin, OwnStructureMixin, TimestampedModel
from apps.promotions.models import Customer
from apps.secrets.fields import EncryptedJSONField

# R8: дефолтный текст отказа от ответственности (если организатор не задал свой).
DEFAULT_WAIVER_TEXT = (
    "Ich nehme freiwillig und auf eigene Verantwortung teil. Mir ist bewusst, dass "
    "Yoga, Meditation und körperliche Übungen Risiken bergen. Ich bestätige, "
    "gesundheitlich zur Teilnahme in der Lage zu sein, und habe relevante "
    "Einschränkungen mitgeteilt. Der Veranstalter haftet nicht für Schäden, die "
    "nicht auf grobe Fahrlässigkeit oder Vorsatz zurückzuführen sind."
)


class Tour(I18nMixin, TimestampedModel, OwnStructureMixin):
    """Тур-продукт: контент один, дат продажи много (MT-1, закрывает гэп T6).

    Раньше каждый заезд был отдельным `Event` с продублированным описанием. Тур
    держит то, что не меняется от даты к дате (описание, галерея, лендинг-блоки,
    маршрут, гиды), а `Event.tour` делает событие ЗАЕЗДОМ этого тура: даты,
    цены/тиры, вместимость, депозит и весь движок продажи билетов остаются на
    событии и не меняются.

    Маршрут (`itinerary`) — разработка гида: видимость хранится на каждой
    остановке, фильтрует `apps/events/itinerary.py::visible`. Публичные «шапки»
    (`distance_km`, `duration_days`) заданы отдельными полями специально: их
    показывают в рекламе даже когда сам маршрут закрыт.
    """

    DIFFICULTY_EASY = "easy"
    DIFFICULTY_MEDIUM = "medium"
    DIFFICULTY_HARD = "hard"
    DIFFICULTIES = [
        (DIFFICULTY_EASY, _("Leicht")),
        (DIFFICULTY_MEDIUM, _("Mittel")),
        (DIFFICULTY_HARD, _("Anspruchsvoll")),
    ]

    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True)
    # i18n по схеме ОВЕРЛЕЯ Волны L (а НЕ старой схеме Event): базовая локаль —
    # источник правды в плоском поле, переводы прочих локалей — в JSON. Именно
    # эту семантику ждут адаптеры единого слоя (`*_localized`), поэтому новая
    # сущность заводится сразу правильно.
    title_i18n = models.JSONField(default=dict, blank=True)
    summary = models.CharField(max_length=300, blank=True)  # тизер карточки
    summary_i18n = models.JSONField(default=dict, blank=True)
    description = models.TextField(blank=True)
    description_i18n = models.JSONField(default=dict, blank=True)
    # Фото тура: FileRef-список (как Event.images / catalog.Product.images).
    images = models.JSONField(default=list, blank=True)
    # Блоки богатой страницы — та же схема, что у события (apps/events/details.py),
    # чтобы кабинет и шаблоны переиспользовались без развилок.
    details = models.JSONField(default=dict, blank=True)
    # Маршрут по дням с хронометражем и per-остановочной видимостью
    # (схема и фильтры — apps/events/itinerary.py).
    itinerary = models.JSONField(default=list, blank=True)
    # MT-D1: переводы вложенного JSON — той же семантики, что `Event.details_i18n`
    # (I18N-12): база задаёт форму, оверлей заменяет только листья-строки.
    details_i18n = models.JSONField(default=dict, blank=True)
    itinerary_i18n = models.JSONField(default=dict, blank=True)
    teachers = models.ManyToManyField("Teacher", blank=True, related_name="tours")
    region = models.CharField(max_length=120, blank=True)  # «Himalaya, Indien»
    region_i18n = models.JSONField(default=dict, blank=True)
    # MT-D2: страна — ЯВНЫЙ ключ группировки листинга. Не выводим её из `region`
    # (свободный текст владельца): группировка по догадке о формате врала бы.
    # Группируем по БАЗОВОМУ значению, показываем `country_localized`.
    country = models.CharField(max_length=80, blank=True)
    country_i18n = models.JSONField(default=dict, blank=True)
    difficulty = models.CharField(max_length=20, choices=DIFFICULTIES, blank=True)
    # Публичные «шапки» тура. 0 = не задано (витрина блок скрывает); заданы
    # руками, а не выведены из маршрута, — маршрут может быть закрыт целиком.
    # blank=True: в форме это необязательные поля (пусто → 0), владельца не
    # заставляем вбивать нули, чтобы сохранить описание.
    distance_km = models.PositiveIntegerField(default=0, blank=True)
    duration_days = models.PositiveSmallIntegerField(default=0, blank=True)
    is_published = models.BooleanField(default=False)
    sort_order = models.IntegerField(default=0, blank=True)
    #: FB-29 T1: отличия страницы тура от общего вида (читает `core.object_structure`).
    page_override = models.JSONField(default=dict, db_default={}, blank=True)

    class Meta:
        ordering = ["sort_order", "title"]
        indexes = [
            models.Index(fields=["is_published", "sort_order"], name="tour_pub_sort_idx"),
        ]

    def __str__(self):
        return self.title

    def title_localized(self, locale: str | None = None) -> str:
        return self.get_overlay("title", "title_i18n", locale)

    def summary_localized(self, locale: str | None = None) -> str:
        return self.get_overlay("summary", "summary_i18n", locale)

    def description_localized(self, locale: str | None = None) -> str:
        return self.get_overlay("description", "description_i18n", locale)

    def region_localized(self, locale: str | None = None) -> str:
        return self.get_overlay("region", "region_i18n", locale)

    def country_localized(self, locale: str | None = None) -> str:
        return self.get_overlay("country", "country_i18n", locale)

    # Свойства-обёртки для шаблонов (в шаблоне метод с аргументом не вызвать).
    @property
    def title_text(self) -> str:
        return self.title_localized()

    @property
    def summary_text(self) -> str:
        return self.summary_localized()

    @property
    def description_text(self) -> str:
        return self.description_localized()

    @property
    def region_text(self) -> str:
        return self.region_localized()

    @property
    def country_text(self) -> str:
        return self.country_localized()

    @property
    def image_url(self) -> str:
        """URL обложки (primary или первое фото); пусто, если фото нет."""
        if not self.images:
            return ""
        primary = next((i for i in self.images if i.get("is_primary")), self.images[0])
        return primary.get("url", "")

    @property
    def landing(self) -> dict:
        """Нормализованные блоки лендинга (см. apps/events/details.py).

        MT-D1: на неосновной локали поверх базы кладётся `details_i18n` — как у
        `Event.landing` (оверлей строится по НОРМАЛИЗОВАННОЙ форме, иначе
        позиционный мердж списков разъедется).
        """
        from apps.core.i18n_json import overlay_json

        from . import details

        return overlay_json(details.normalize(self.details), self.details_i18n)

    @property
    def difficulty_label(self) -> str:
        return self.get_difficulty_display() if self.difficulty else ""

    # --- маршрут ------------------------------------------------------------
    def route(self, audience: str) -> list[dict]:
        """Остановки маршрута, доступные аудитории (owner/participant/public).

        Порядок операций важен: нормализация → ПЕРЕВОД → фильтр видимости.
        Оверлей мерджит списки позиционно, а фильтр выкидывает закрытые
        остановки — переводить после фильтра значит сажать тексты на чужие
        строки.
        """
        from apps.core.i18n_json import overlay_json

        from . import itinerary

        stops = overlay_json(itinerary.normalize(self.itinerary), self.itinerary_i18n)
        return itinerary.visible(stops, audience)

    def route_hidden_count(self, audience: str) -> int:
        from . import itinerary

        return itinerary.hidden_count(self.itinerary, audience)

    # --- заезды -------------------------------------------------------------
    #: Имя to_attr для Prefetch будущих заездов (листинг туров — без N+1).
    UPCOMING_ATTR = "_upcoming_departures"

    @classmethod
    def upcoming_prefetch(cls):
        """Prefetch будущих заездов: листинг считает «ab X €» без запроса на тур."""
        from django.db.models import Prefetch
        from django.utils import timezone

        return Prefetch(
            "departures",
            queryset=Event.objects.filter(
                status=Event.STATUS_PUBLISHED, starts_at__gte=timezone.now()
            ).order_by("starts_at"),
            to_attr=cls.UPCOMING_ATTR,
        )

    def upcoming_departures(self):
        """Опубликованные будущие заезды (по возрастанию даты).

        Если queryset пришёл с `upcoming_prefetch()`, отдаём предзагруженный
        список — иначе на листинге был бы запрос на каждый тур.
        """
        cached = getattr(self, self.UPCOMING_ATTR, None)
        if cached is not None:
            return cached
        from django.utils import timezone

        return self.departures.filter(
            status=Event.STATUS_PUBLISHED, starts_at__gte=timezone.now()
        ).order_by("starts_at")

    @property
    def from_price_cents(self) -> int:
        """«ab X €» — минимальная цена среди будущих заездов (0 = нет заездов)."""
        prices = [d.from_price_cents for d in self.upcoming_departures()]
        return min(prices) if prices else 0

    @property
    def from_price_eur(self):
        return Decimal(self.from_price_cents) / 100


class Event(I18nMixin, TimestampedModel, OwnStructureMixin):
    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_CANCELLED = "cancelled"
    STATUSES = [
        (STATUS_DRAFT, _("Draft")),
        (STATUS_PUBLISHED, _("Published")),
        (STATUS_CANCELLED, _("Cancelled")),
    ]

    # FB-20: метка на карточке («Neu», «Beliebt») — реестр apps/core/labels.py.
    badge = models.CharField(max_length=20, blank=True, default="")

    @property
    def badge_label(self) -> str:
        """FB-20: переводимая подпись метки (на витрине — язык клиента)."""
        from apps.core.labels import label_for

        return label_for(self.badge)

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    # i18n (двуязычная витрина): переводы заголовка/описания {"de":..,"en":..}.
    # Пусто = одноязычно (фолбэк на плоские title/description). Витрина читает
    # title_text/description_text; кабинет/админка правят плоские поля.
    title_i18n = models.JSONField(default=dict, blank=True)
    description_i18n = models.JSONField(default=dict, blank=True)
    location = models.CharField(max_length=200, blank=True)
    # RT2: онлайн/Zoom-событие. is_online → витрина показывает «Online», скрывает карту/
    # адрес; online_url (ссылка на Zoom/Meet/видео) показывается участнику ПОСЛЕ брони
    # (на странице подтверждения + в письме), не публично — чтобы не утекал доступ.
    is_online = models.BooleanField(default=False)
    online_url = models.URLField(blank=True)
    # R2 таксономия для каталога/фильтров/агрегатора (пресеты — apps/events/taxonomy.py).
    city = models.CharField(max_length=100, blank=True)  # для фильтра «Stadt» + гео-агрегатор
    # R6: координаты места (для карты на витрине; пусто = фолбэк на гео тенанта).
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    category = models.CharField(max_length=30, blank=True)  # направление/тема (yoga/meditation…)
    level = models.CharField(max_length=20, blank=True)  # требуемый уровень подготовки
    language = models.CharField(max_length=10, blank=True)  # язык проведения (контент-тег)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    # 0 = без лимита мест; иначе анти-овердрафт пускает, пока продано < capacity.
    capacity = models.PositiveIntegerField(default=0)
    price_cents = models.PositiveIntegerField(default=0)  # за одно место (брутто)
    # DC-8: ставка НДС билета (DE — обычно 19 %; культурные мероприятия бывают
    # 7 %, поэтому настраивается, а не зашита). Снимком уходит в билет.
    vat_rate = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("19.00"))
    # Анкета участника: список вопросов (метки). Ответы — в Ticket.answers.
    questions = models.JSONField(default=list, blank=True)
    # A6: программа ретрита/мероприятия — список строк-пунктов (агенда). Показ
    # на странице события; пусто = блок скрыт.
    program = models.JSONField(default=list, blank=True)
    # FB-29 R5: своя структура страницы поверх общей — {hidden, shown, layout, blocks_first}
    # (`apps.core.object_structure`). `db_default`: во время деплоя старые контейнеры ещё
    # пишут строки без этого поля.
    page_override = models.JSONField(default=dict, db_default={}, blank=True)
    status = models.CharField(max_length=20, choices=STATUSES, default=STATUS_DRAFT)
    # Даже после оплаты держать билет pending до ручного подтверждения.
    require_manual_confirm = models.BooleanField(default=False)
    # R4: онлайн-предоплата в % от суммы (0 = оплата полностью; 1..99 = депозит,
    # остаток на месте/по счёту; 100 = полная). Дорогой ретрит — бронь депозитом.
    deposit_percent = models.PositiveSmallIntegerField(default=0)
    # R8: требовать подпись отказа от ответственности (Waiver) при брони + текст
    # условий (пусто = дефолтный шаблон). Снимок текста — в TicketWaiver.
    waiver_required = models.BooleanField(default=False)
    waiver_text = models.TextField(blank=True)
    # R12: политика отмены билета (зеркало stays.RatePlan). flexible — бесплатная
    # самоотмена гостем до `free_cancel_days` дней до начала (возврат онлайн-оплаты
    # через Stripe Connect); non_refundable — отмена без возврата.
    CANCEL_FLEXIBLE = "flexible"
    CANCEL_NONREF = "non_refundable"
    CANCELLATIONS = [
        (CANCEL_FLEXIBLE, _("Kostenlose Stornierung")),
        (CANCEL_NONREF, _("Nicht erstattbar")),
    ]
    cancellation = models.CharField(max_length=20, choices=CANCELLATIONS, default=CANCEL_FLEXIBLE)
    # Бесплатная отмена до N дней до начала (для flexible; 0 = до дня начала).
    free_cancel_days = models.PositiveSmallIntegerField(default=0)
    # KA-12 T-4 (EV-3): шкала Stornogebühr [{days, percent}] — «ab N Tagen vor Beginn
    # behalten wir P %». Пусто = прежнее правило `free_cancel_days` (решение О-2).
    cancel_fee_steps = models.JSONField(default=list, blank=True)
    # KA-12 T-3 (EV-6): минимум участников. 0 = без минимума. За `min_deadline_days`
    # до старта владелец получает письмо «Mindestteilnehmerzahl nicht erreicht» —
    # отменяет сам (массовая отмена с возвратами), автоматически деньги не двигаем (О-1).
    min_participants = models.PositiveSmallIntegerField(default=0)
    min_deadline_days = models.PositiveSmallIntegerField(default=7)
    # R10: рассрочка (Ratenzahlung) — гость платит билет частями (Stripe мандат).
    INSTALLMENT_UNTIL_EVENT = "until_event"
    INSTALLMENT_FIXED = "fixed"
    INSTALLMENT_MODES = [
        (INSTALLMENT_UNTIL_EVENT, _("Bis zur Veranstaltung")),  # депозит + равные до старта
        (INSTALLMENT_FIXED, _("Feste Monatsraten")),  # фикс. число помесячно
    ]
    allow_installments = models.BooleanField(default=False)
    installment_mode = models.CharField(
        max_length=20, choices=INSTALLMENT_MODES, default=INSTALLMENT_UNTIL_EVENT
    )
    installment_count = models.PositiveSmallIntegerField(default=3)  # всего долей (вкл. первую)
    installment_min_cents = models.PositiveIntegerField(default=0)  # мин. сумма к рассрочке
    installment_lead_days = models.PositiveSmallIntegerField(default=14)  # послед. доля до старта
    # Фото места/мероприятия: FileRef-список (как catalog.Product.images).
    images = models.JSONField(default=list, blank=True)
    # A6 ценовые тиры билета: [{label, price_cents}] (Frühbucher/Standard/Kind).
    # Пусто = единая цена price_cents. Вместимость общая (per-tier — позже).
    tiers = models.JSONField(default=list, blank=True)
    # R1 структурированная анкета: список включённых пресет-полей (см.
    # apps/events/registration.py) — страна/ДР/экстренный контакт/питание/опыт…
    # Ответы — в Ticket.answers по ключу поля. Пусто = только свободные questions.
    registration_fields = models.JSONField(default=list, blank=True)
    # Развёрнутый «ретрит-лендинг»: опциональные блоки (для кого, идея, что
    # входит, проживание, питание, ведущие, что взять, отзывы …). Схема и
    # санитайз — apps/events/details.py. Пусто = старая короткая страница.
    details = models.JSONField(default=dict, blank=True)
    # I18N-12: переводы лендинга/программы/анкеты. Оверлеи повторяют форму базы
    # (см. `core.i18n_json`): база владельца — источник правды, перевод заменяет
    # только листья-строки. Заполняются демо-сидером; у реального тенанта пусто,
    # пока переводы не заведены в кабинете.
    details_i18n = models.JSONField(default=dict, blank=True)
    program_i18n = models.JSONField(default=dict, blank=True)
    questions_i18n = models.JSONField(default=dict, blank=True)
    # R5 проживание: многодневный ретрит может предлагать выбор номера через
    # архетип «Отель» (apps.stays). offers_accommodation включает шаг выбора;
    # accommodation_units — курируемый набор типов номеров на даты ретрита
    # [starts_at; ends_at). Бронь номера привязывается к билету (Ticket.stay_booking),
    # оплачивается вместе с билетом (StayBooking.payment_state=none), инвентарь —
    # реальный анти-овербукинг stays.
    offers_accommodation = models.BooleanField(default=False)
    accommodation_units = models.ManyToManyField(
        "stays.StayUnit", blank=True, related_name="retreat_events"
    )
    # R3: ведущие/преподаватели (структурная сущность) — курируемый набор. Дополняет
    # свободные hosts в details-лендинге; даёт фильтр каталога и страницы учителей.
    teachers = models.ManyToManyField("Teacher", blank=True, related_name="events")
    # RT3: recurring-серия — общий id у всех повторов (еженедельно/раз в 2 недели/
    # ежемесячно). Пусто = одиночное событие. Группирует копии для управления.
    series_id = models.UUIDField(null=True, blank=True, db_index=True)
    # MT-1: событие как ЗАЕЗД тур-продукта. Пусто = самостоятельное событие
    # (весь существующий движок событий работает как раньше). Заполнено — контент
    # (описание/галерея/маршрут) берётся со страницы тура, здесь остаются даты и
    # деньги. SET_NULL: удаление тура не должно уносить проданные билеты.
    tour = models.ForeignKey(
        "Tour",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="departures",
    )

    class Meta:
        ordering = ["starts_at"]
        indexes = [
            models.Index(fields=["status", "starts_at"], name="event_status_starts_idx"),
        ]

    def __str__(self):
        return self.title

    @property
    def title_text(self) -> str:
        """i18n-заголовок для витрины: перевод текущей локали, фолбэк на плоский title."""
        # База (de) — плоское `title`: оверлей без ключа de иначе отдавал английский
        # перевод на немецкой витрине/в кабинете (`get_i18n` падал на «en»).
        return self.get_overlay("title", "title_i18n") or self.get_i18n("title_i18n")

    @property
    def description_text(self) -> str:
        """i18n-описание для витрины: перевод текущей локали, фолбэк на плоское описание."""
        return self.get_overlay("description", "description_i18n") or self.get_i18n(
            "description_i18n"
        )

    @property
    def is_published(self) -> bool:
        return self.status == self.STATUS_PUBLISHED

    @property
    def image_url(self) -> str:
        """URL обложки (primary или первое фото); пусто, если фото нет."""
        if not self.images:
            return ""
        primary = next((i for i in self.images if i.get("is_primary")), self.images[0])
        return primary.get("url", "")

    @property
    def landing(self) -> dict:
        """Нормализованные блоки ретрит-лендинга (см. apps/events/details.py).

        I18N-12: на неосновной локали поверх базы кладётся `details_i18n` — та же
        форма, переведены только листья-строки (фото/ссылки базовые). Оверлей
        мерджится ПО ИНДЕКСУ, поэтому и строится он по нормализованной форме.
        """
        from apps.core.i18n_json import overlay_json

        from . import details

        return overlay_json(details.normalize(self.details), self.details_i18n)

    def program_localized(self, locale: str | None = None) -> list:
        """I18N-12: пункты программы на локали (список строк; база — `program`)."""
        from apps.core.i18n_seq import overlay_seq

        return overlay_seq(list(self.program or []), self.program_i18n, locale)

    def questions_localized(self, locale: str | None = None) -> list:
        """I18N-12: ПОКАЗ вопросов анкеты на локали.

        Ключом ответа (`Ticket.answers`) остаётся базовый немецкий вопрос — вьюха
        собирает ответы по `event.questions`, как `Job.event_type` в I18N-11.
        """
        from apps.core.i18n_seq import overlay_seq

        return overlay_seq(list(self.questions or []), self.questions_i18n, locale)

    @property
    def landing_testimonials(self) -> list:
        """R13: отзывы лендинга для шаблона — с фото и звёздами рейтинга.

        К каждому отзыву добавляет `stars` (★…☆ по rating 1..5, 0 = без оценки)."""
        out = []
        for t in self.landing.get("testimonials", []):
            try:
                rating = max(0, min(5, int(t.get("rating") or 0)))
            except (TypeError, ValueError):
                rating = 0
            out.append({**t, "rating": rating, "stars": "★" * rating + "☆" * (5 - rating)})
        return out

    @property
    def tier_list(self) -> list:
        """Нормализованные тиры [{label, price_cents}] (см. details.normalize_tiers)."""
        from . import details

        return details.normalize_tiers(self.tiers)

    @property
    def has_tiers(self) -> bool:
        return bool(self.tier_list)

    def tier_sold_map(self) -> dict:
        """{tier_label: проданных мест} активных билетов (R11, один запрос).

        SM-3: «активные» — через реестр (built-in ∪ кастом-active тенанта), иначе
        билет в кастом-статусе владельца выпадал бы из занятости.

        LB-3d: подсказка `_tier_sold_hint` — те же числа, посчитанные одним запросом
        на всю выдачу витрины (`events.listing.attach_seat_counts`)."""
        hint = getattr(self, "_tier_sold_hint", None)
        if hint is not None:
            return dict(hint)
        from apps.core import status_registry

        from . import ticket_lines

        active = self.tickets.filter(status__in=status_registry.active_statuses_for("ticket"))
        return ticket_lines.sold(active).get(self.pk, {})

    def tier_seats_left(self, label, sold_map=None):
        """Свободные места тира или None при безлимите (capacity тира = 0, R11)."""
        tier = next((t for t in self.tier_list if t["label"] == label), None)
        cap = (tier or {}).get("capacity") or 0
        if not cap:
            return None
        sold = (sold_map if sold_map is not None else self.tier_sold_map()).get(label, 0)
        return max(cap - sold, 0)

    @property
    def tiers_display(self) -> list:
        """Тиры для шаблона: [{label, price_cents, price_eur, capacity, seats_left,
        sold_out, is_default}]. seats_left=None при безлимите тира; is_default —
        первый доступный тир (для предвыбора в форме, R11)."""
        from .details import tier_open

        sold_map = self.tier_sold_map() if any(t.get("capacity") for t in self.tier_list) else {}
        out = []
        default_set = False
        for t in self.tier_list:
            left = self.tier_seats_left(t["label"], sold_map)
            # KA-12 T-3: ранняя цена после своей даты не продаётся (как распродано).
            closed = not tier_open(t)
            sold_out = closed or (left is not None and left <= 0)
            is_default = not sold_out and not default_set
            if is_default:
                default_set = True
            out.append(
                {
                    **t,
                    "price_eur": Decimal(t["price_cents"]) / 100,
                    "seats_left": left,
                    "sold_out": sold_out,
                    "closed": closed,
                    "until_date": date.fromisoformat(t["until"]) if t.get("until") else None,
                    "is_default": is_default,
                }
            )
        return out

    def price_for_tier(self, label):
        """Цена выбранного тира (центы); без тиров / без совпадения → price_cents."""
        if label:
            from . import ticket_lines

            if tier := ticket_lines.kind(self, label):
                return tier["price_cents"]
        return self.price_cents

    def _ticket_prices(self) -> list[int]:
        """Цены, по которым билет продаётся: виды билета, без них — основная цена."""
        from .details import tier_open

        # KA-12 T-3: «ab X €» — по тирам, которые ещё продаются (не прошедшая ранняя цена).
        tiers = self.tier_list
        prices = [t["price_cents"] for t in tiers if tier_open(t)]
        return prices or [t["price_cents"] for t in tiers] or [self.price_cents]

    @property
    def from_price_cents(self) -> int:
        """Минимальная цена (для «ab X €» на витрине): мин. тир или price_cents."""
        return min(self._ticket_prices())

    def prices_on_sale(self) -> set[int]:
        """FB-34.70.0: цены, по которым билет можно купить сейчас, — для портала. Раскупленный
        вид не в счёт («ab 9 €» без мест по 9 € — приманка); раскуплено всё — цены всех видов."""
        on_sale = {t["price_cents"] for t in self.tiers_display if not t["sold_out"]}
        return on_sale or set(self._ticket_prices())

    @property
    def from_price_eur(self):
        return Decimal(self.from_price_cents) / 100

    @property
    def price_eur(self):
        return Decimal(self.price_cents) / 100

    @property
    def seats_sold(self) -> int:
        # SM-3: как tier_sold_map — кастом-active статусы тоже держат места.
        # LB-3d: подсказка выдачи витрины (`listing.attach_seat_counts`), без неё —
        # агрегат на каждый вызов (карточка зовёт его 3–5 раз).
        hint = getattr(self, "_seats_sold_hint", None)
        if hint is not None:
            return hint
        from apps.core import status_registry

        agg = self.tickets.filter(
            status__in=status_registry.active_statuses_for("ticket")
        ).aggregate(n=models.Sum("quantity"))
        return agg["n"] or 0

    @property
    def seats_left(self):
        """Свободные места или None при безлимите (capacity=0)."""
        if not self.capacity:
            return None
        return max(self.capacity - self.seats_sold, 0)

    @property
    def is_sold_out(self) -> bool:
        left = self.seats_left
        if left is not None and left <= 0:
            return True
        # R11: все ценовые тиры с лимитом распроданы (а безлимитных тиров нет) →
        # купить нечего, показываем лист ожидания.
        from .details import tier_open

        tiers = self.tier_list
        if tiers:
            # KA-12 T-3: тиры с прошедшей ранней ценой купить нельзя.
            tiers = [t for t in tiers if tier_open(t)]
            if not tiers:
                return True
        if tiers and all(t.get("capacity") for t in tiers):
            sold_map = self.tier_sold_map()
            return all((self.tier_seats_left(t["label"], sold_map) or 0) <= 0 for t in tiers)
        return False

    @property
    def min_missing(self) -> int:
        """KA-12 T-3: сколько мест не хватает до минимума (0 — достигнут или минимума нет)."""
        if not self.min_participants:
            return 0
        return max(self.min_participants - self.seats_sold, 0)

    @property
    def reg_fields(self) -> list:
        """Включённые пресет-поля анкеты (см. apps/events/registration.py)."""
        from . import registration

        return registration.active(self.registration_fields)

    @property
    def category_label(self) -> str:
        from . import taxonomy

        return taxonomy.category_label(self.category)

    @property
    def level_label(self) -> str:
        from . import taxonomy

        return taxonomy.level_label(self.level)

    @property
    def language_label(self) -> str:
        from . import taxonomy

        return taxonomy.language_label(self.language)

    @property
    def duration_kind(self) -> str:
        from . import taxonomy

        return taxonomy.duration_kind(self.starts_at, self.ends_at)

    @property
    def duration_label(self) -> str:
        from . import taxonomy

        return taxonomy.duration_label(self.duration_kind)

    @property
    def cancellation_label(self) -> str:
        return self.get_cancellation_display()

    @property
    def cancel_fee_lines(self) -> list[dict]:
        """KA-12 T-4: шкала Stornogebühr для витрины (по убыванию дней)."""
        from .details import normalize_fee_steps

        if self.cancellation != self.CANCEL_FLEXIBLE:
            return []
        return normalize_fee_steps(self.cancel_fee_steps or [])

    @property
    def is_refundable(self) -> bool:
        """R12: тариф допускает возврат при своевременной отмене (flexible)."""
        return self.cancellation == self.CANCEL_FLEXIBLE

    @property
    def effective_waiver_text(self) -> str:
        """Текст waiver: заданный организатором, иначе дефолтный шаблон (R8)."""
        return (self.waiver_text or "").strip() or DEFAULT_WAIVER_TEXT

    @property
    def waitlist_pending_count(self) -> int:
        """Сколько в листе ожидания ещё не уведомлены (для кабинета)."""
        return self.waitlist.filter(notified=False).count()


class Ticket(TimestampedModel):
    STATUS_PENDING = "pending"
    STATUS_CONFIRMED = "confirmed"
    STATUS_ATTENDED = "attended"
    STATUS_CANCELLED = "cancelled"
    STATUSES = [
        (STATUS_PENDING, _("Pending")),
        (STATUS_CONFIRMED, _("Confirmed")),
        (STATUS_ATTENDED, _("Attended")),
        (STATUS_CANCELLED, _("Cancelled")),
    ]
    # Занимают места (для анти-овердрафта). Отмена освобождает.
    ACTIVE_STATUSES = (STATUS_PENDING, STATUS_CONFIRMED, STATUS_ATTENDED)

    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="tickets")
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="event_tickets")
    reference_code = models.CharField(max_length=12, unique=True)  # "E-XXXXXX"
    quantity = models.PositiveSmallIntegerField(default=1)  # мест в билете
    price_cents = models.PositiveIntegerField(default=0)  # снимок цены за место
    tier_label = models.CharField(max_length=120, blank=True)  # A6: снимок тира
    # FB-34.70.21: виды билета в одном заказе [{label, price_cents, quantity}]; пусто — один вид,
    # поля выше. Читать только через `events/ticket_lines.py`.
    lines = models.JSONField(default=list, db_default=[], blank=True, editable=False)
    # DC-8: СНИМОК ставки НДС билета на момент покупки.
    vat_rate = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("19.00"))
    # DC-9: область действия скидки владельца.
    DISCOUNT_SCOPES = [("deal", _("Ganzes Ticket")), ("position", _("Tarif"))]
    discount_scope = models.CharField(max_length=12, choices=DISCOUNT_SCOPES, default="deal")
    status = models.CharField(max_length=20, choices=STATUSES, default=STATUS_PENDING)
    # SEC-G3: ответы анкеты (аллергии, медпоказания — Art. 9 DSGVO) — зашифрованы.
    answers = EncryptedJSONField(default=dict, blank=True)  # ответы на анкету события
    # #7: снимок выбранных Extras [{label, price_cents}] — разово на билет, сумма
    # входит в total_cents (выручку).
    extras = models.JSONField(default=list, blank=True)
    # R5: привязанная бронь проживания (выбранный тип номера на даты ретрита).
    # SET_NULL — бронь можно удалить; accommodation_cents — снимок цены номера
    # (входит в total_cents, оплачивается вместе с билетом).
    stay_booking = models.ForeignKey(
        "stays.StayBooking",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="event_tickets",
    )
    accommodation_cents = models.PositiveIntegerField(default=0)
    # R4: применённый подарочный/промо-код (Voucher) — снимок кода и скидки (центы).
    # Скидка вычитается из суммы к оплате (payable_cents); снимок переживает ваучер.
    voucher_code = models.CharField(max_length=12, blank=True)
    discount_cents = models.PositiveIntegerField(default=0)
    # KA-12 B2-1: сколько из скидки оплачено сертификатом с остатком (Wertgutschein —
    # средство платежа, не Rabatt). Пишется при списании; 0 у легаси-сделок (там
    # действует признак «код = сертификат», `finance.certificate_cents`).
    voucher_paid_cents = models.PositiveIntegerField(default=0)
    # R4: снимок онлайн-депозита (центы) при частичной оплате (Event.deposit_percent);
    # 0 = оплата полностью. Остаток (payable − deposit) — на месте/по счёту.
    deposit_cents = models.PositiveIntegerField(default=0)
    note = models.TextField(blank=True)
    source_channel = models.CharField(max_length=50, blank=True)
    # R9: drip-письма — по одному на билет (idempotent + БД-дедуп Notification).
    reminder_sent_at = models.DateTimeField(null=True, blank=True)  # за N дней до события
    post_event_sent_at = models.DateTimeField(null=True, blank=True)  # после события
    # RT1: Check-in по QR — момент входа гостя (статус → attended). Пусто = не пришёл.
    checked_in_at = models.DateTimeField(null=True, blank=True)

    PAYMENT_NONE = "none"
    PAYMENT_PENDING = "pending"
    PAYMENT_PAID = "paid"
    PAYMENT_DEPOSIT = "deposit"  # R4: депозит оплачен, остаток на месте
    PAYMENT_INSTALLMENT = "installment"  # R10: рассрочка активна (часть долей оплачена)
    PAYMENT_REFUNDED = "refunded"
    PAYMENT_STATES = [
        (PAYMENT_NONE, _("None")),
        (PAYMENT_PENDING, _("Pending")),
        (PAYMENT_PAID, _("Paid")),
        (PAYMENT_DEPOSIT, _("Deposit paid")),
        (PAYMENT_INSTALLMENT, _("Installment plan")),
        (PAYMENT_REFUNDED, _("Refunded")),
    ]
    payment_state = models.CharField(max_length=12, choices=PAYMENT_STATES, default=PAYMENT_NONE)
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
    payment_due_at = models.DateTimeField(null=True, blank=True)
    # B2.3: напоминание о незавершённой оплате билета — дедуп «одно на билет».
    payment_reminder_sent_at = models.DateTimeField(null=True, blank=True)
    stripe_payment_intent = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["event", "status"], name="ticket_event_status_idx"),
            # KA-12 E10.4: hot lists/search (payments, Offene Posten, sales lists, CRM, inbox)
            models.Index(
                fields=["payment_state", "created_at"], name="ticket_paystate_created_idx"
            ),
            models.Index(fields=["status", "created_at"], name="ticket_status_created_idx"),
        ]

    def __str__(self):
        return f"{self.reference_code} ×{self.quantity}"

    @property
    def extras_cents(self) -> int:
        """Сумма выбранных Extras (#7), центы (разово на билет)."""
        return sum(int(e.get("price_cents", 0)) for e in (self.extras or []))

    @property
    def line_rows(self) -> list[dict]:
        """Виды билета строками (FB-34.70.21); у билета одного вида — одна строка."""
        from . import ticket_lines

        return ticket_lines.rows(self)

    @property
    def total_cents(self) -> int:
        from . import ticket_lines

        return ticket_lines.seats_cents(self) + self.extras_cents + self.accommodation_cents

    @property
    def payable_cents(self) -> int:
        """К оплате итого (R4): брутто минус скидка ваучера (не уходит в минус)."""
        return max(0, self.total_cents - self.discount_cents)

    @property
    def amount_due_now_cents(self) -> int:
        """Сумма онлайн-оплаты сейчас (R4): депозит, если задан, иначе вся payable."""
        return self.deposit_cents if self.deposit_cents else self.payable_cents

    @property
    def balance_cents(self) -> int:
        """Остаток после онлайн-депозита (на месте); 0 при полной оплате."""
        return max(0, self.payable_cents - self.deposit_cents) if self.deposit_cents else 0

    @property
    def total_eur(self):
        return Decimal(self.total_cents) / 100

    @property
    def payable_eur(self):
        return Decimal(self.payable_cents) / 100

    @property
    def discount_eur(self):
        return Decimal(self.discount_cents) / 100

    @property
    def amount_due_now_eur(self):
        return Decimal(self.amount_due_now_cents) / 100

    @property
    def balance_eur(self):
        return Decimal(self.balance_cents) / 100


class TicketParticipant(TimestampedModel):
    """KA-12 T-5 (EV-2): данные КАЖДОГО участника групповой брони.

    Билет на N мест несёт одно имя покупателя; организатору нужны имена и анкета
    каждого. Строка на место (`position` 1..quantity): имя + ответы на пресет-поля
    события (`registration_fields`, те же ключи, что у `Ticket.answers`). Заполняет
    покупатель по подписанной ссылке или владелец в кабинете (смена имени = правка
    здесь). Удаляется вместе с билетом; DSGVO-удаление клиента стирает строки."""

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="participants")
    position = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=200, blank=True)
    answers = EncryptedJSONField(default=dict, blank=True)  # SEC-G3: зашифрованы

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(
                fields=["ticket", "position"], name="uniq_ticket_participant_pos"
            )
        ]

    def __str__(self):
        return f"{self.ticket_id} #{self.position}"


class EventWaitlistEntry(TimestampedModel):
    """Лист ожидания на распроданное событие (R1, зеркало promotions.WaitlistEntry).

    Контакт берём с согласия для одного уведомления о наличии (DSGVO). Когда
    место освобождается (отмена билета), `notify_event_waitlist` шлёт письмо и
    ставит `notified=True` (одно уведомление на запись).
    """

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="waitlist")
    name = models.CharField(max_length=200, blank=True)
    email = models.EmailField()
    phone = models.CharField(max_length=40, blank=True)
    party_size = models.PositiveSmallIntegerField(default=1)  # сколько мест хотят
    notified = models.BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(fields=["event", "email"], name="uniq_event_waitlist_email")
        ]

    def __str__(self):
        return f"{self.email} → {self.event_id}"


class Teacher(I18nMixin, TimestampedModel, OwnStructureMixin):
    """R3: ведущий/преподаватель ретрита (фото, био, соцсети). Связь M2M с Event;
    даёт фильтр каталога по преподавателю и страницы учителей на витрине."""

    name = models.CharField(max_length=120)
    title = models.CharField(max_length=160, blank=True)  # «Yogalehrerin & Coach»
    bio = models.TextField(blank=True)
    # I18N-12: роль и био переводимы (имя — нет, это имя человека).
    title_i18n = models.JSONField(default=dict, blank=True)
    bio_i18n = models.JSONField(default=dict, blank=True)
    photo_url = models.URLField(max_length=500, blank=True)
    website = models.URLField(max_length=500, blank=True)
    instagram = models.CharField(max_length=120, blank=True)  # handle или URL
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name

    def title_localized(self, locale: str | None = None) -> str:
        """I18N-12: роль ведущего на локали (база — плоское `title`)."""
        return self.get_overlay("title", "title_i18n", locale)

    def bio_localized(self, locale: str | None = None) -> str:
        """I18N-12: био ведущего на локали (база — плоское `bio`)."""
        return self.get_overlay("bio", "bio_i18n", locale)

    @property
    def instagram_url(self) -> str:
        """Полный URL Instagram из handle или готовой ссылки (пусто = нет)."""
        ig = (self.instagram or "").strip()
        if not ig:
            return ""
        if ig.startswith("http"):
            return ig
        return f"https://instagram.com/{ig.lstrip('@')}"

    def upcoming_events(self):
        """Опубликованные будущие события этого преподавателя (для страницы)."""
        from django.utils import timezone

        return self.events.filter(
            status=Event.STATUS_PUBLISHED, starts_at__gte=timezone.now()
        ).order_by("starts_at")


class TicketWaiver(TimestampedModel):
    """R8: подписанный отказ от ответственности + Gesundheits-Selbstauskunft к билету.

    Простая e-подпись (eIDAS «einfache», как stays.GuestRegistration): печатное
    Ф.И.О. + отметка времени и IP. `waiver_text_snapshot` — снимок условий на момент
    подписи (юридический след, переживает правку шаблона события). Не авто-чистится
    (срок исковой давности), в отличие от BMG-Meldeschein."""

    ticket = models.OneToOneField(Ticket, on_delete=models.CASCADE, related_name="waiver")
    waiver_text_snapshot = models.TextField()
    health_confirmed = models.BooleanField(default=False)  # «здоров/раскрыл противопоказания»
    signed_name = models.CharField(max_length=200)
    signed_at = models.DateTimeField(null=True, blank=True)
    signed_ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Waiver {self.ticket.reference_code}"


class InstallmentPlan(TimestampedModel):
    """R10: план рассрочки билета — гость платит частями (Stripe мандат).

    Первая доля списывается при оформлении (on-session, сохраняет PaymentMethod),
    остальные — off-session по графику (beat). Деньги идут бизнесу (Connect, как
    остальные платежи событий). status: active → completed (всё оплачено) |
    failed (исчерпаны попытки списания) | cancelled (билет отменён → стоп списаний).
    """

    STATUS_ACTIVE = "active"
    STATUS_COMPLETED = "completed"
    STATUS_FAILED = "failed"
    STATUS_CANCELLED = "cancelled"
    STATUSES = [
        (STATUS_ACTIVE, _("Active")),
        (STATUS_COMPLETED, _("Completed")),
        (STATUS_FAILED, _("Failed")),
        (STATUS_CANCELLED, _("Cancelled")),
    ]

    ticket = models.OneToOneField(Ticket, on_delete=models.CASCADE, related_name="installment_plan")
    total_cents = models.PositiveIntegerField(default=0)  # сумма к рассрочке (снимок)
    count = models.PositiveSmallIntegerField(default=0)  # число долей
    status = models.CharField(max_length=12, choices=STATUSES, default=STATUS_ACTIVE)
    # Сохранённый мандат для off-session списаний (заполняется в R10b).
    stripe_customer_id = models.CharField(max_length=120, blank=True)
    stripe_payment_method_id = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Plan {self.ticket.reference_code} ×{self.count}"

    @property
    def paid_cents(self) -> int:
        return sum(
            c.amount_cents for c in self.charges.all() if c.status == InstallmentCharge.STATUS_PAID
        )

    @property
    def remaining_cents(self) -> int:
        return max(0, self.total_cents - self.paid_cents)

    @property
    def paid_count(self) -> int:
        return sum(1 for c in self.charges.all() if c.status == InstallmentCharge.STATUS_PAID)

    @property
    def no_mandate(self) -> bool:
        """FB-33 26b: отметка «мандата нет» на первой доле (`installments.mark_no_mandate`)."""
        from .installments import NO_MANDATE

        return any(c.sequence == 1 and c.last_error == NO_MANDATE for c in self.charges.all())


class InstallmentCharge(TimestampedModel):
    """R10: одна доля графика рассрочки (идемпотентное off-session списание).

    sequence 1 = первая доля (on-session при оформлении), далее — по `due_date`
    через beat. attempts/last_error — для ретраев и эскалации (без авто-отмены)."""

    STATUS_SCHEDULED = "scheduled"
    STATUS_PAID = "paid"
    STATUS_FAILED = "failed"
    STATUS_REFUNDED = "refunded"
    STATUSES = [
        (STATUS_SCHEDULED, _("Scheduled")),
        (STATUS_PAID, _("Paid")),
        (STATUS_FAILED, _("Failed")),
        (STATUS_REFUNDED, _("Refunded")),
    ]

    plan = models.ForeignKey(InstallmentPlan, on_delete=models.CASCADE, related_name="charges")
    sequence = models.PositiveSmallIntegerField()  # 1..count
    due_date = models.DateField()
    amount_cents = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=12, choices=STATUSES, default=STATUS_SCHEDULED)
    stripe_payment_intent = models.CharField(max_length=200, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["sequence"]
        constraints = [
            models.UniqueConstraint(fields=["plan", "sequence"], name="uniq_plan_sequence")
        ]

    def __str__(self):
        return f"Charge {self.plan_id} #{self.sequence} ({self.status})"


class BlogPost(I18nMixin, TimestampedModel, OwnStructureMixin):
    """RT4: запись блога/новостей бизнеса (TENANT). Лёгкий контент-тип: новости
    ретрита, статьи, анонсы. Публичный список /blog/ + детальная /blog/<slug>/."""

    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True)
    excerpt = models.CharField(max_length=300, blank=True)  # короткий анонс (в списке)
    body = models.TextField(blank=True)  # текст (line-breaks → абзацы на витрине)
    # I18N-12: переводы записи (slug остаётся базовым — это адрес страницы).
    title_i18n = models.JSONField(default=dict, blank=True)
    excerpt_i18n = models.JSONField(default=dict, blank=True)
    body_i18n = models.JSONField(default=dict, blank=True)
    cover = models.JSONField(default=dict, blank=True)  # FileRef-конверт обложки
    is_published = models.BooleanField(default=False)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-published_at", "-created_at"]
        indexes = [models.Index(fields=["is_published", "published_at"], name="blogpost_pub_idx")]

    def __str__(self):
        return self.title

    def title_localized(self, locale: str | None = None) -> str:
        """I18N-12: заголовок записи на локали (slug остаётся базовым — это адрес)."""
        return self.get_overlay("title", "title_i18n", locale)

    def excerpt_localized(self, locale: str | None = None) -> str:
        """I18N-12: анонс записи на локали."""
        return self.get_overlay("excerpt", "excerpt_i18n", locale)

    def body_localized(self, locale: str | None = None) -> str:
        """I18N-12: текст записи на локали."""
        return self.get_overlay("body", "body_i18n", locale)

    @property
    def cover_url(self) -> str:
        return self.cover.get("url", "") if isinstance(self.cover, dict) else ""


# MT-4: закупка услуг по точкам маршрута живёт в отдельном модуле (models.py и так
# большой), но должна импортироваться отсюда — иначе Django не зарегистрирует модель.
from .logistics import SupplierBooking, TourTask  # noqa: E402,F401
