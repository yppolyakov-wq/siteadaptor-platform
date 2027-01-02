"""Aufträge & Angebote / смета для Handwerker (G6, TENANT).

Цикл ремесленника (выездной сервис) принципиально иной, чем розница/бронь:
**Anfrage → Angebot (Kostenvoranschlag) → Auftrag → Rechnung.** Одна модель Job
ведёт заявку через весь жизненный цикл (как Order/StayBooking); смета = позиции
JobLine. Переиспользуем Customer (CRM), PDF + Invoice из apps.finance,
notifications, реестр модулей. Без онлайн-оплаты (Handwerker платят по счёту).
"""

import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _

from apps.core import payment_methods
from apps.core.models import I18nMixin, TimestampedModel
from apps.promotions.models import Customer
from apps.secrets.fields import EncryptedJSONField


class Job(I18nMixin, TimestampedModel):
    STATUS_NEW = "new"  # Anfrage eingegangen
    STATUS_QUOTED = "quoted"  # Angebot gesendet
    STATUS_ACCEPTED = "accepted"  # beauftragt / angenommen
    STATUS_DONE = "done"  # erledigt
    STATUS_INVOICED = "invoiced"  # abgerechnet
    STATUS_DECLINED = "declined"  # abgelehnt
    STATUS_CANCELLED = "cancelled"
    STATUSES = [
        (STATUS_NEW, _("Anfrage")),
        (STATUS_QUOTED, _("Angebot gesendet")),
        (STATUS_ACCEPTED, _("Beauftragt")),
        (STATUS_DONE, _("Erledigt")),
        (STATUS_INVOICED, _("Abgerechnet")),
        (STATUS_DECLINED, _("Abgelehnt")),
        (STATUS_CANCELLED, _("Storniert")),
    ]

    # PROTECT, как у Reservation/Order: клиента с заявками не удалить молча
    # (DSGVO-стирание анонимизирует Customer, не удаляя записи).
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="jobs")
    reference_code = models.CharField(max_length=12, unique=True)  # "A-XXXXXX"
    # DC-4 (ТЗ владельца 2026-08-25): внешний номер сделки — номер кассы, портала
    # или бумажной книги; вводится вручную и ищется поиском сделок. Машинные
    # ключи импорта (external_ref у брони номера) этим полем НЕ подменяются.
    external_code = models.CharField(max_length=50, blank=True, db_index=True)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    # I18N-12: перевод ПОКАЗА демо-заявок в кабинете (реальные заявки клиентов
    # остаются как есть — оверлей заполняет только демо-сидер).
    title_i18n = models.JSONField(default=dict, blank=True)
    description_i18n = models.JSONField(default=dict, blank=True)
    site_address = models.TextField(blank=True)  # адрес работ (может ≠ адрес клиента)
    site_plz = models.CharField(max_length=10, blank=True)  # A7: PLZ объекта (Einzugsgebiet-чек)
    # A9 Werkstatt: автомобиль клиента — свободный текст марки/модели («VW Golf 1.6 TDI»).
    vehicle = models.CharField(max_length=120, blank=True)
    # A9 Werkstatt: структурные данные авто — Kennzeichen + HSN/TSN (Schlüsselnummern
    # из Zulassungsbescheinigung). Помогают мастерской точно определить запчасти.
    vehicle_plate = models.CharField(max_length=15, blank=True)  # Kennzeichen «M-AB 1234»
    vehicle_hsn = models.CharField(max_length=4, blank=True)  # Herstellerschlüsselnummer
    vehicle_tsn = models.CharField(max_length=3, blank=True)  # Typschlüsselnummer
    # KA-12 A-6: карточка машины клиента (VIN/HU/пробег/история). Плоские поля выше —
    # снимок заявки (смета/PDF/письма читают их); связь ставит vehicles.ensure_vehicle.
    vehicle_ref = models.ForeignKey(
        "jobs.Vehicle", on_delete=models.SET_NULL, null=True, blank=True, related_name="jobs"
    )
    mileage_km = models.PositiveIntegerField(null=True, blank=True)  # пробег этого визита
    # AF-1: событийная заявка (Catering/Partyservice) — поля видны на форме только
    # при site_config["anfrage"] (per-tenant, presence-minimal); event_type хранит
    # значение из настроенного владельцем списка (валидация fail-closed во вьюхе).
    event_date = models.DateField(null=True, blank=True)  # Wunschdatum
    guest_count = models.PositiveIntegerField(null=True, blank=True)  # Anzahl Personen
    event_type = models.CharField(max_length=100, blank=True)  # Art der Veranstaltung
    # SH-24 (фидбэк «нужна опция доставки»): кейтеринг привозит еду или клиент
    # забирает сам. Поле видно на форме заявки только при включённой доставке
    # у бизнеса; пусто = вопрос не задавался (легаси-заявки и архетипы без доставки).
    FULFILLMENT_PICKUP = "pickup"
    FULFILLMENT_DELIVERY = "delivery"
    FULFILLMENTS = [
        (FULFILLMENT_PICKUP, _("Pickup")),
        (FULFILLMENT_DELIVERY, _("Delivery")),
    ]
    fulfillment = models.CharField(max_length=10, choices=FULFILLMENTS, blank=True)
    # FB-33 M2i-2: ответы на свои вопросы формы — снимок {id: {label, value}} (подпись на
    # момент ответа); ПДн клиента — зашифровано, стирается по DSGVO вместе со сделкой
    custom_answers = EncryptedJSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=STATUSES, default=STATUS_NEW)
    source_channel = models.CharField(max_length=50, blank=True)
    # Публичная Angebot-страница: клиент принимает/отклоняет смету онлайн (F3).
    public_token = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    valid_until = models.DateField(null=True, blank=True)  # Angebot gültig bis
    # I18N-7b/2: язык сметы (Angebot) — выбирается владельцем и хранится, чтобы
    # клиент повторно скачал ТОТ ЖЕ документ. Пусто = язык бизнеса.
    language = models.CharField(max_length=10, blank=True)
    # A9: следующий TÜV/Service — дата, когда напомнить клиенту (Werkstatt-ретеншн).
    # Beat шлёт письмо за SERVICE_REMINDER_LEAD_DAYS до даты; sent_at — дедуп (одно
    # напоминание на дату; смена даты в кабинете сбрасывает sent_at → новое напоминание).
    service_due_date = models.DateField(null=True, blank=True)
    service_reminder_sent_at = models.DateTimeField(null=True, blank=True)

    # Снимок сумм сметы (брутто-расчёт из JobLine; §19 Kleinunternehmer → vat 0).
    vat_rate = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("19.00"))
    net = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    vat_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    gross = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, default="EUR")

    # B1.6: Gutschein/промокод при принятии Angebot — Wertgutschein юридически
    # Zahlungsmittel: gross/счёт НЕ меняем, скидка уменьшает «zu zahlen».
    # Списание — spend_voucher при accept; отмена возвращает (хук JobSM).
    voucher_code = models.CharField(max_length=40, blank=True)
    discount_cents = models.PositiveIntegerField(default=0)
    # KA-H5: сколько из скидки оплачено Wertgutschein (средство платежа, не Rabatt).
    # Пишется при принятии сметы; счёт отделяет оплату сертификатом от скидки
    # владельца (DC-5 пишет в voucher_code заметку, по коду их не различить).
    voucher_paid_cents = models.PositiveIntegerField(default=0)

    quoted_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    # KA-12 A-7 (§ 312g/§ 356/§ 356a BGB): потребителю при принятии сметы показана
    # Widerrufsbelehrung (когда и ЧТО — sha256 текста), просил ли он начать до конца
    # срока, и когда отказался. Пишется только при включённом QUOTE_WITHDRAWAL_ENABLED.
    withdrawal_info_at = models.DateTimeField(null=True, blank=True)
    withdrawal_text_hash = models.CharField(max_length=64, blank=True, default="")
    early_start_requested_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    # Связанный счёт (apps.finance.Invoice в той же схеме) — без жёсткого FK.
    invoice_id = models.UUIDField(null=True, blank=True)
    # G11: остаток за расходники (Teile из каталога) списан — один раз, при
    # переходе в done (erledigt). Гард идемпотентности (как у заказов R3).
    stock_committed = models.BooleanField(default=False)

    # A7c: онлайн-Anzahlung за смету (Stripe Connect, зеркало P2.5b booking).
    PAYMENT_UNPAID = "unpaid"
    PAYMENT_PAID = "paid"
    PAYMENT_REFUNDED = "refunded"
    PAYMENT_STATES = [
        (PAYMENT_UNPAID, _("Unpaid")),
        (PAYMENT_PAID, _("Paid")),
        (PAYMENT_REFUNDED, _("Refunded")),
    ]
    deposit_cents = models.PositiveIntegerField(default=0)  # 0 = без Anzahlung
    payment_state = models.CharField(max_length=10, choices=PAYMENT_STATES, default=PAYMENT_UNPAID)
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
    stripe_payment_intent = models.CharField(max_length=64, blank=True)

    # A7d: выездной Termin (apps.booking) для заявки — мастер видит запись из сметы.
    # SET_NULL: удаление брони не трогает заявку.
    booking = models.ForeignKey(
        "booking.Booking",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="jobs",
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "created_at"], name="job_status_created_idx"),
            # KA-12 E10.4: hot lists/search (payments, Offene Posten, sales lists, CRM, inbox)
            models.Index(fields=["payment_state", "created_at"], name="job_paystate_created_idx"),
            models.Index(fields=["created_at"], name="job_created_idx"),
        ]

    def __str__(self):
        return f"{self.reference_code} {self.title}"

    def title_localized(self, locale: str | None = None) -> str:
        """I18N-12: показ темы заявки на локали (демо-записи кабинета)."""
        return self.get_overlay("title", "title_i18n", locale)

    def description_localized(self, locale: str | None = None) -> str:
        """I18N-12: показ описания заявки на локали."""
        return self.get_overlay("description", "description_i18n", locale)

    @property
    def lines_locked(self) -> bool:
        """KA-H10: смета заперта после принятия — клиент принял ИМЕННО эти позиции,
        цену, предоплату и скидку. Открыта только заявка и отправленная смета (и свои
        статусы ранних стадий); принята/выполнена/выставлена/отклонена/отменена — заперта."""
        if (
            self.accepted_at is not None
        ):  # однажды принятая смета — договор (и после своих статусов)
            return True
        if self.status in (self.STATUS_NEW, self.STATUS_QUOTED):
            return False
        if self.status in (
            self.STATUS_ACCEPTED,
            self.STATUS_DONE,
            self.STATUS_INVOICED,
            self.STATUS_DECLINED,
            self.STATUS_CANCELLED,
        ):
            return True
        from apps.core import status_registry

        # Свой статус (SM-3): открыт только на стадии заявки; «in Arbeit» и т.п. —
        # уже после принятия, значит заперт.
        desc = status_registry.resolve("job", self.status)
        return not (desc is not None and desc.role == "intake")

    @property
    def discount_eur(self):
        """B1.6: скидка Gutschein в евро (Decimal)."""
        from decimal import Decimal

        return Decimal(self.discount_cents) / 100

    @property
    def payable_gross(self):
        """B1.6: «zu zahlen» = брутто − Gutschein (счёт остаётся на gross)."""
        return max(self.gross - self.discount_eur, 0)

    def plan_calc(self):
        """ERP-6: плановая калькуляция сметы (ТОЛЬКО кабинет).

        {cost, margin, pct, partial} по строкам с известной ставкой
        (cost = Σ qty × cost_rate; margin = netto − cost; partial = есть
        строки без ставки, т.е. итог занижает себестоимость). None, если
        ставка не задана ни у одной строки — блок не показывается."""
        from decimal import Decimal

        lines = list(self.lines.all())
        priced = [ln for ln in lines if ln.cost_rate is not None]
        if not priced:
            return None
        cost = sum((ln.qty * ln.cost_rate for ln in priced), Decimal("0"))
        margin = self.net - cost
        pct = (margin / self.net * 100) if self.net else None
        return {
            "cost": cost,
            "margin": margin,
            "pct": pct,
            "partial": len(priced) < len(lines),
        }


class JobLine(I18nMixin, TimestampedModel):
    """Позиция сметы (Angebot): текст, количество, цена за единицу нетто.

    qty — Decimal (A7a): дробные часы/единицы Handwerker (3,5 Std). Суммы сметы и
    Rechnung считаются одним finance.compute_totals (qty как Decimal) — совпадают."""

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveSmallIntegerField(default=0)  # порядок отображения
    text = models.CharField(max_length=300)
    text_i18n = models.JSONField(default=dict, blank=True)  # I18N-12 (демо-сметы)
    # SH-20: СНИМОК Art.-Nr. детали (вариант сильнее товара). FK product/variant —
    # SET_NULL, живое поле нарушило бы контракт снимка: удалённая деталь стёрла бы
    # артикул из уже отправленной сметы.
    sku = models.CharField(max_length=100, blank=True, default="")
    qty = models.DecimalField(max_digits=7, decimal_places=2, default=1)  # дробное (A7a)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)  # нетто за ед.
    # ERP-6: ПЛАНОВАЯ себестоимость за единицу строки (интерн, в публичную смету
    # и PDF не попадает): для работ — ставка €/Std., для Teile — снимок EK детали
    # на момент составления (философия снимков ERP-1). None = ставка неизвестна.
    cost_rate = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    # VAT-1 (2026-08-26): своя ставка НДС позиции. NULL = ставка документа
    # (Job.vat_rate) — так существующие сметы считаются байт-в-байт как раньше и
    # бэкфилл не нужен. Ставка — СНИМОК: правка каталога не переписывает смету,
    # которую клиент уже видел (та же семантика, что у OrderItem.vat_rate).
    vat_rate = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True)

    # G11: расходник (Teile) из каталога — null = свободная строка (Arbeit/работа).
    # SET_NULL: удаление товара не трогает смету (text/unit_price — снимок). При
    # erledigt списывается остаток только по строкам с привязкой и учётом склада.
    product = models.ForeignKey(
        "catalog.Product",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="job_lines",
    )
    variant = models.ForeignKey(
        "catalog.ProductVariant",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="job_lines",
    )

    class Meta:
        ordering = ["position", "created_at"]

    def __str__(self):
        return f"{self.text} ×{self.qty}"

    def text_localized(self, locale: str | None = None) -> str:
        """I18N-12: показ строки сметы на локали (демо)."""
        return self.get_overlay("text", "text_i18n", locale)

    @property
    def text_lang(self) -> str:
        """Язык показанной строки, если он не язык страницы (перевода нет) — для чтения вслух."""
        base, now = settings.LANGUAGE_CODE, get_language() or settings.LANGUAGE_CODE
        return "" if now == base or (self.text_i18n or {}).get(now) else base

    @property
    def line_total(self) -> Decimal:
        return self.unit_price * self.qty

    @property
    def image_url(self) -> str:
        """SH-21: фото детали в строке сметы (вариант → товар; свободная строка — пусто)."""
        if self.variant_id and self.variant.image_url:
            return self.variant.image_url
        if self.product_id:
            img = self.product.primary_image
            if isinstance(img, dict):
                return img.get("url", "") or ""
        return ""

    def effective_vat_rate(self, document_rate=None) -> Decimal:
        """Ставка, по которой считается эта строка: своя, иначе ставка документа."""
        if self.vat_rate is not None:
            return Decimal(self.vat_rate)
        if document_rate is not None:
            return Decimal(document_rate)
        return Decimal(self.job.vat_rate)


class Vehicle(TimestampedModel):
    """KA-12 A-6 (Werkstatt): машина клиента. Одна на (клиент, номер); номер хранится
    нормализованным (`vehicles.normalize_plate`)."""

    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name="vehicles")
    plate = models.CharField(max_length=15, blank=True)  # Kennzeichen
    vin = models.CharField(max_length=17, blank=True)  # FIN, ISO 3779
    hsn = models.CharField(max_length=4, blank=True)
    tsn = models.CharField(max_length=3, blank=True)
    make_model = models.CharField(max_length=120, blank=True)
    first_registration = models.DateField(null=True, blank=True)  # Erstzulassung
    mileage_km = models.PositiveIntegerField(null=True, blank=True)  # последний известный
    hu_due = models.DateField(null=True, blank=True)  # nächste HU/AU
    #: A-6b: дедуп напоминания — одно письмо на дату HU (смена даты → новое письмо).
    hu_reminder_sent_for = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["plate"]
        constraints = [
            models.UniqueConstraint(
                fields=["customer", "plate"],
                condition=~models.Q(plate=""),
                name="jobs_vehicle_customer_plate_uniq",
            ),
        ]

    def __str__(self):
        return self.plate or self.make_model or f"Vehicle {self.pk}"


class JobPhoto(TimestampedModel):
    """Фото к заявке (A7b): клиент прикладывает на /anfrage/, мастер видит их в
    кабинете при подготовке сметы (повреждение/объём работ)."""

    KIND_CUSTOMER = "customer"
    #: KA-12 A-5: фото клиента (публичная форма) и фото мастера (до/после, приёмка/сдача).
    KINDS = [
        (KIND_CUSTOMER, _("Kunde")),
        ("before", _("Vorher")),
        ("after", _("Nachher")),
        ("intake", _("Annahme")),
        ("handover", _("Übergabe")),
    ]
    MASTER_KINDS = ("before", "after", "intake", "handover")

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="photos")
    image = models.ImageField(upload_to="job_photos/%Y/%m/")
    kind = models.CharField(
        max_length=16, choices=KINDS, default=KIND_CUSTOMER, db_default=KIND_CUSTOMER
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Photo {self.pk} for {self.job_id}"


class JobProtocol(TimestampedModel):
    """KA-12 A-5: акт приёмки (intake) или сдачи-приёмки (handover, Abnahmeprotokoll).

    Один акт каждого вида на заявку. Клиент подтверждает handover онлайн один раз;
    статус заявки это НЕ меняет (О-3). После подтверждения акт не правится."""

    KIND_INTAKE = "intake"
    KIND_HANDOVER = "handover"
    KINDS = [(KIND_INTAKE, _("Annahmeprotokoll")), (KIND_HANDOVER, _("Abnahmeprotokoll"))]

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="protocols")
    kind = models.CharField(max_length=16, choices=KINDS)
    date = models.DateField(default=timezone.localdate)
    notes = models.TextField(blank=True)
    #: [{"label": str, "ok": bool}] — пункт проверки; ok=False = Mangel.
    items = models.JSONField(default=list, blank=True)
    mileage_km = models.PositiveIntegerField(null=True, blank=True)
    signed_name = models.CharField(max_length=120, blank=True)
    signed_at = models.DateTimeField(null=True, blank=True)
    #: Владелец открыл акт клиенту для онлайн-подтверждения (до этого — черновик).
    released_at = models.DateTimeField(null=True, blank=True)
    confirmed_online_at = models.DateTimeField(null=True, blank=True)
    confirmed_name = models.CharField(max_length=120, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["kind"]
        constraints = [
            models.UniqueConstraint(fields=["job", "kind"], name="jobs_protocol_job_kind_uniq"),
            models.CheckConstraint(
                condition=models.Q(kind__in=["intake", "handover"]),
                name="jobs_protocol_kind_valid",
            ),
        ]

    def __str__(self):
        return f"{self.kind} protocol for {self.job_id}"

    @property
    def defects(self):
        return [i for i in self.items if not i.get("ok", True)]
