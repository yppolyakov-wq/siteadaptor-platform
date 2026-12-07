import secrets
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django_tenants.models import DomainMixin, TenantMixin

#: AIS-W W4-1: типы с zulassungspflichtigem Handwerk (Anlage A HwO) — в Impressum
#: Kammer und Berufsbezeichnung. Блокировки нет (решение владельца: предупреждение).
REGULATED_TRADE_TYPES = ("handwerker", "werkstatt", "friseur")


class Tenant(TenantMixin):
    BUSINESS_TYPES = [
        ("bakery", _("Bakery / Bäckerei")),
        ("butcher", _("Butcher / Metzgerei")),
        ("grocery", _("Grocery / Lebensmittel")),
        ("clothing", _("Clothing / Bekleidung")),
        ("restaurant", _("Restaurant")),
        ("cafe", _("Cafe")),
        ("retail", _("Retail / Einzelhandel")),
        # 2026-07-10 (решение владельца): «просто онлайн-магазин» — продажи с
        # Versand-фокусом, без привязки к оффлайн-точке (retail = «Laden + online»).
        ("online_shop", _("Online-Shop")),
        ("tour_operator", _("Tour Operator")),
        ("hotel", _("Hotel")),
        # S6 (упрощение кабинета): реальные архетипы вместо «other». Добавлены к
        # существующим 10 типам (решение владельца 2026-07-08 — не заменять).
        ("friseur", _("Friseur / Salon")),
        ("handwerker", _("Handwerker")),
        ("werkstatt", _("Werkstatt / KFZ")),
        ("events", _("Veranstalter / Events")),
        # GK-1 (2026-08-11, по gap-анализу goodkarma-catering.de): кейтеринг как
        # ОСНОВНОЙ бизнес (jobs-primary: Anfrage с событийными полями → Angebot),
        # а не побочка ресторана/пекарни.
        ("catering", _("Catering / Partyservice")),
        ("other", _("Other")),
    ]

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=100, unique=True)
    business_type = models.CharField(max_length=50, choices=BUSINESS_TYPES, default="other")

    # Location
    city = models.CharField(max_length=100, blank=True)
    # T-8.17: slug района из справочника apps.core.districts (не свободный текст).
    district = models.CharField(max_length=100, blank=True)
    country = models.CharField(max_length=2, default="DE")
    address = models.TextField(blank=True)
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)

    # T-8.15: демо-бизнес (засеян seed_demo_tenants). Его листинги не попадают в
    # настоящие порталы (AggregatorPortal.show_demo=False) и помечены «Demo».
    is_demo = models.BooleanField(default=False)
    # T-8.5 (Р-3): «Aktion in 3 Klicks» публикует сразу на поддомене, а в городской
    # каталог (агрегатор) — только после подтверждения почты. True = ждём клика по
    # ссылке из письма; все upsert-пути агрегатора листинги такого тенанта удаляют.
    email_pending = models.BooleanField(default=False)
    # T-8.6: согласие владельца «показывать мои предложения в каталоге города».
    # По умолчанию да (живые бизнесы не выпадают молча); действует вместе с
    # подтверждённой почтой — решает aggregator.visibility.listable.
    in_city_catalog = models.BooleanField(default=True)
    # T-8.26 (Р-5): внутренний/тестовый тенант (регистрация команды, пробы) — в каталог
    # города не попадает НИКОГДА; ставится только в админке, владелец его не видит и
    # снять не может (в отличие от согласия `in_city_catalog`).
    is_internal = models.BooleanField(default=False)
    # AIS-W W4-1: момент «Website veröffentlichen». None — сайт ещё не опубликован:
    # витрина гостям 503 «bald online», в каталог города не идёт. Отдельное поле, а не
    # ключ site_config: ~30 писателей пишут site_config целиком из снимка запроса и
    # затёрли бы метку (ревью architect). Новые тенанты по умолчанию опубликованы;
    # «скрыт до публикации» ставит только регистрация при мастере v4 (SETUP_WIZARD_V4).
    published_at = models.DateTimeField(null=True, blank=True, default=timezone.now)
    # T-8.22: основная категория бизнеса в каталоге города (слаг core/city_categories).
    # Пусто = подсказка по типу бизнеса; нужна там, где тип ничего не говорит («Sonstiges»).
    city_category = models.CharField(max_length=40, blank=True, default="")

    # Localization
    default_locale = models.CharField(max_length=10, default="de")
    enabled_locales = models.JSONField(default=list)  # ['de', 'en']
    default_currency = models.CharField(max_length=3, default="EUR")
    timezone = models.CharField(max_length=50, default="Europe/Berlin")

    # Region (multi-region future-proofing)
    data_region = models.CharField(max_length=10, default="EU")

    # Modules (для billing tiers)
    enabled_modules = models.JSONField(default=list)
    # ['catalog', 'promotions', 'publishing', 'aggregator']
    # Выбор владельца (Track D / D0a): какие модули он сам выключил. Храним
    # «выключенное», а не «включённое» — новый модуль реестра появляется у всех
    # без правки каждого тенанта. Формула активности — apps.core.modules.
    disabled_modules = models.JSONField(default=list, blank=True)

    # Branding
    logo_url = models.URLField(blank=True)
    primary_color = models.CharField(max_length=7, default="#000000")

    # Billing (Stripe)
    stripe_customer_id = models.CharField(max_length=100, blank=True)
    subscription_status = models.CharField(max_length=20, default="trial")
    trial_ends_at = models.DateTimeField(null=True, blank=True)
    subscription_ends_at = models.DateTimeField(null=True, blank=True)

    # P2.5 Stripe Connect: connected account бизнеса (Standard, OAuth) для приёма
    # оплаты от его клиентов напрямую. payments_enabled = charges_enabled (ставит
    # вебхук account.updated). application fee — apps.billing.connect (пока 0).
    stripe_connect_id = models.CharField(max_length=100, blank=True)
    payments_enabled = models.BooleanField(default=False)
    # P2.5c: онлайн-предоплата Click&Collect (иначе — оплата при получении).
    orders_prepay = models.BooleanField(default=False)
    # E-7: Vorkasse/Überweisung как способ оплаты заказов + банковские реквизиты
    # бизнеса (для блока «Verwendungszweck: <код заказа>» в письме/подтверждении).
    # Активен только при заполненном IBAN (guard в orders.payments.available_methods).
    vorkasse_enabled = models.BooleanField(default=False)
    bank_holder = models.CharField(max_length=120, blank=True)  # Kontoinhaber
    bank_iban = models.CharField(max_length=34, blank=True)
    bank_bic = models.CharField(max_length=11, blank=True)
    # E-7 (шов E7-3): payment_method_types для Stripe Checkout подключённого
    # аккаунта (["card","paypal","klarna","sepa_debit"]). Пусто = параметр не
    # передаём (дефолт Stripe Dashboard бизнеса — текущее поведение).
    stripe_payment_methods = models.JSONField(default=list, blank=True)
    # SH-23 (решения владельца Р-1..Р-4): счёт юрлицу как способ оплаты.
    # invoice_b2b_enabled — предлагать «Kauf auf Rechnung» ФИРМАМ (частным лицам
    # не предлагается никогда, Р-3); счёт выпускается автоматически на чекауте с
    # письмом и PDF (Р-1). Срок оплаты (Р-2) и удержание места без оплаты (Р-4).
    invoice_b2b_enabled = models.BooleanField(default=False)
    invoice_terms_days = models.PositiveSmallIntegerField(default=14)
    vorkasse_hold_days = models.PositiveSmallIntegerField(default=3)

    # G4: доставка/Versand для заказов (иначе только самовывоз). Плоский тариф +
    # бесплатно-от + Mindestbestellwert + текст зоны.
    delivery_enabled = models.BooleanField(default=False)
    delivery_fee_cents = models.PositiveIntegerField(default=0)  # плоский тариф
    delivery_free_cents = models.PositiveIntegerField(default=0)  # бесплатно от суммы; 0=нет
    delivery_min_cents = models.PositiveIntegerField(default=0)  # мин. сумма заказа; 0=нет
    delivery_area = models.TextField(blank=True)  # зона/PLZ — текст для клиента
    # A2a: зоны по PLZ — переопределяют плоский тариф для совпавшего индекса.
    # [{"plz": "40,41", "fee_cents": int, "free_cents": int, "min_cents": int}]
    delivery_zones = models.JSONField(default=list, blank=True)
    # Доставлять только в перечисленные зоны (иначе зоны лишь уточняют тариф).
    delivery_restrict_to_zones = models.BooleanField(default=False)
    # Отдельный Mindestbestellwert для самовывоза (0=нет).
    pickup_min_cents = models.PositiveIntegerField(default=0)
    # Точки самовывоза (лёгкая версия): [{"name","address"}]. Пусто = один пункт
    # у адреса бизнеса (селектор в корзине не показываем). Полные филиалы — позже.
    pickup_locations = models.JSONField(default=list, blank=True)

    # Owner contact
    owner_email = models.EmailField(blank=True)
    # D3: партнёр-реселлер, приведший бизнес (реф-атрибуция ?ref=<code> при
    # онбординге). SET_NULL: тенант переживает удаление партнёра.
    partner = models.ForeignKey(
        "partners.Partner",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tenants",
    )
    owner_phone = models.CharField(max_length=30, blank=True)
    # C1: утренний дайджест владельцу (email; час — по tenant.timezone).
    owner_digest_enabled = models.BooleanField(default=True)
    # B1.7 (владелец «в»): потолок скидки ПРОМОКОДА в % от чека (0 = без лимита).
    # К проданным Geschenkgutscheine НЕ применяется (Wertgutschein = Zahlungsmittel).
    voucher_max_percent = models.PositiveSmallIntegerField(default=0, blank=True)

    # Публичные контакты для витрины (могут отличаться от контактов владельца)
    contact_email = models.EmailField(blank=True)
    contact_phone = models.CharField(max_length=30, blank=True)
    # LS-1: номер WhatsApp бизнеса (wa.me-линки: Video-Beratung, LS-2 «Jetzt
    # erreichbar»). Пусто = видео-CTA нигде не показывается (opt-in владельца).
    whatsapp_number = models.CharField(max_length=30, blank=True)
    website_url = models.URLField(blank=True)
    # GK-9: соцпрофили бизнеса — «handle или URL» (идиома events.Teacher.instagram;
    # колонки, не site_config — прецедент whatsapp_number: обычный контакт бизнеса).
    # Витрина: иконки-ряд в футере (_social_icons.html) + sameAs в JSON-LD.
    instagram = models.CharField(max_length=120, blank=True, verbose_name="Instagram")
    facebook = models.CharField(max_length=120, blank=True, verbose_name="Facebook")
    linkedin = models.CharField(max_length=120, blank=True, verbose_name="LinkedIn")
    tiktok = models.CharField(max_length=120, blank=True, verbose_name="TikTok")
    youtube = models.CharField(max_length=120, blank=True, verbose_name="YouTube")
    # GK-11: Google-рейтинг бизнеса (Places API). place_id вводит владелец
    # (Einstellungen → Integrationen); rating/count — КЭШ (ToS Google: контент
    # не кэшировать дольше 30 дней → beat refresh_google_ratings, при ошибке
    # API держим последнее значение). updated_at свой — Tenant.updated_at
    # auto_now и не годится как маркер свежести кэша.
    google_place_id = models.CharField(max_length=255, blank=True)
    google_rating = models.DecimalField(max_digits=3, decimal_places=2, null=True, blank=True)
    google_rating_count = models.PositiveIntegerField(default=0)
    google_rating_updated_at = models.DateTimeField(null=True, blank=True)
    opening_hours = models.TextField(blank=True)  # свободный текст / по строкам
    # I18N-12: перевод показных текстов бизнеса (часы работы строкой и заметка о
    # зоне выезда) — на витрине их видит гость на своей локали.
    opening_hours_i18n = models.JSONField(default=dict, blank=True)
    # Структурные часы работы (P1b): {"0":["09:00","18:00"], …} по дням недели
    # (0=Пн … 6=Вс, как date.weekday()); один интервал на день в v1. Источник
    # для live-статуса «Jetzt geöffnet» и JSON-LD openingHoursSpecification.
    opening_hours_structured = models.JSONField(default=dict, blank=True)
    map_url = models.URLField(blank=True)  # ссылка на карту (Google/OSM)
    # A7: зона обслуживания (Handwerker/Werkstatt/мобильные услуги). `service_area_plz`
    # — список PLZ через запятую/пробел («40724, 42697»), `service_area_note` — текст
    # («Hilden, Solingen und Umgebung»). Витрина показывает зону на Anfrage и мягко
    # предупреждает клиента, если его PLZ вне списка. Пусто → блок не показываем.
    service_area_plz = models.CharField(max_length=500, blank=True)
    service_area_note = models.CharField(max_length=200, blank=True)
    service_area_note_i18n = models.JSONField(default=dict, blank=True)  # I18N-12

    # Если включено — залогиненный сотрудник, открыв QR-ссылку погашения,
    # гасит бронь/ваучер сразу (без кнопки подтверждения).
    auto_redeem_on_scan = models.BooleanField(default=False)

    # Конструктор витрины v1 (Track C2): порядок/видимость секций главной +
    # тексты hero/about. Схема и нормализация — apps.tenants.siteconfig.
    site_config = models.JSONField(default=dict, blank=True)

    # Правовые данные (DACH/EU). Свободный текст имеет приоритет; если пусто —
    # генерируем из структурированных полей (см. *_text()).
    vat_id = models.CharField(max_length=30, blank=True)  # USt-IdNr.
    # Light-Finance (D4b): Steuernummer (если нет USt-IdNr.) и режим
    # Kleinunternehmer §19 UStG — счета без НДС, с обязательным Hinweis.
    tax_number = models.CharField(max_length=30, blank=True)
    small_business = models.BooleanField(default=False)
    # KA-12 B2-8a (T-1): когда возникает НДС — при исполнении (Soll, § 13 Abs. 1 Nr. 1a
    # UStG, дефолт) или при поступлении денег (Ist, § 20 UStG). Kleinunternehmer — это
    # `small_business`, он сильнее режима (`apps.finance.ustva.regime_of`).
    TAX_REGIME_SOLL = "soll"
    TAX_REGIME_IST = "ist"
    TAX_REGIMES = [
        (TAX_REGIME_SOLL, _("Sollversteuerung")),
        (TAX_REGIME_IST, _("Istversteuerung")),
    ]
    tax_regime = models.CharField(max_length=4, choices=TAX_REGIMES, default=TAX_REGIME_SOLL)
    # KA-12 E4.1c: снимок Betriebsferien для портала/MCP/поиска «offen» — они читают
    # Tenant в public и в схему бизнеса не ходят. [{"von","bis","reason"}], только
    # текущие и будущие диапазоны; пишет только apps.core.closures.
    closure_ranges = models.JSONField(default=list, blank=True)
    register_entry = models.CharField(max_length=120, blank=True)  # Handelsregister (легаси)
    legal_responsible = models.CharField(max_length=200, blank=True)  # Verantwortlich i.S.d.
    # KA-12 E7.1: структурные данные Impressum (§ 5 DDG) — правовая форма, представитель,
    # реестр (суд + номер), палата и профессия для регулируемых. `legal_responsible` —
    # это V.i.S.d.P. (§ 18 MStV), НЕ представитель; `register_entry` — легаси-фолбэк.
    LEGAL_FORMS = [
        ("einzel", _("Einzelunternehmen")),
        ("freiberuf", _("Freiberufler/in")),
        ("ek", "e. K."),
        ("gbr", "GbR"),
        ("ohg", "OHG"),
        ("kg", "KG"),
        ("ug", "UG (haftungsbeschränkt)"),
        ("gmbh", "GmbH"),
        ("ev", "e. V."),
    ]
    # Формы, у которых по закону есть представитель / запись в реестре.
    LEGAL_FORMS_WITH_REPRESENTATIVE = frozenset({"gbr", "ohg", "kg", "ug", "gmbh", "ev"})
    LEGAL_FORMS_WITH_REGISTER = frozenset({"ek", "ohg", "kg", "ug", "gmbh", "ev"})
    legal_form = models.CharField(max_length=20, choices=LEGAL_FORMS, blank=True, default="")
    legal_representative = models.CharField(max_length=200, blank=True, default="")
    register_court = models.CharField(max_length=80, blank=True, default="")
    register_number = models.CharField(max_length=40, blank=True, default="")
    chamber = models.CharField(max_length=200, blank=True, default="")
    profession = models.CharField(max_length=200, blank=True, default="")
    impressum = models.TextField(blank=True)
    privacy_policy = models.TextField(blank=True)
    withdrawal_policy = models.TextField(blank=True)

    # Фоновый провижининг (создание PG-схемы ~1 мин — выносится в Celery,
    # решение владельца 2026-06-12): pending → ready/failed. Существующие
    # тенанты — ready (default). Витрина/кабинет до ready не работают (схемы
    # ещё нет), страница ожидания — tenants.views.signup_waiting.
    PROVISIONING_PENDING = "pending"
    PROVISIONING_READY = "ready"
    PROVISIONING_FAILED = "failed"
    PROVISIONING_STATUSES = [
        (PROVISIONING_PENDING, _("Pending")),
        (PROVISIONING_READY, _("Ready")),
        (PROVISIONING_FAILED, _("Failed")),
    ]
    provisioning_status = models.CharField(
        max_length=10, choices=PROVISIONING_STATUSES, default=PROVISIONING_READY
    )

    # Meta
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # django-tenants
    auto_create_schema = True
    auto_drop_schema = False  # для безопасности — не удалять автоматически

    class Meta:
        indexes = [
            # Агрегатор: подбор активных арендаторов по городу.
            models.Index(fields=["city", "is_active"], name="tenant_city_active_idx"),
            # Вертикальные порталы (baeckerei.de и т.п.): выборка по типу
            # бизнеса в городе.
            models.Index(fields=["business_type", "city"], name="tenant_btype_city_idx"),
            # Биллинг-cron: «у кого истекает триал / подписка».
            models.Index(
                fields=["subscription_status", "trial_ends_at"],
                name="tenant_substatus_trial_idx",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.schema_name})"

    def delete(self, force_drop=False, *args, **kwargs):
        """Схему-шаблон (T-10) не удаляет ни откат регистрации, ни админка."""
        from . import schema_template

        if force_drop and schema_template.is_reserved(self.schema_name):
            force_drop = False
        return super().delete(*args, force_drop=force_drop, **kwargs)

    def create_schema(self, check_if_exists=False, sync_schema=True, verbosity=1):
        """T-10 D-1: схема копией шаблона (секунды); иначе — миграциями, как раньше.

        Решение и все проверки — `apps.tenants.schema_template`.
        """
        from django_tenants.postgresql_backend.base import _check_schema_name
        from django_tenants.utils import schema_exists

        from . import schema_template

        _check_schema_name(self.schema_name)
        if schema_template.is_reserved(self.schema_name):
            raise ValueError(f"schema {self.schema_name} is the schema template")
        if sync_schema and schema_template.enabled():
            if check_if_exists and schema_exists(self.schema_name):
                return False
            if schema_template.clone_into(self.schema_name):
                return None
        return super().create_schema(
            check_if_exists=check_if_exists, sync_schema=sync_schema, verbosity=verbosity
        )

    # --- модули кабинета (Track D / D0a, реестр — apps.core.modules) ------

    def is_module_active(self, key: str) -> bool:
        from apps.core import modules

        return modules.is_module_active(self, key)

    def active_modules(self) -> list:
        from apps.core import modules

        return modules.active_modules(self)

    # --- локали витрины (Волна L / L1, N-locale) ------------------------

    @property
    def active_locales(self) -> list[str]:
        """Резолвер «какие языки показывает этот тенант» — единый источник для
        витрины, оверлея, переключателя и (позже) кабинета.

        Пересечение включённых владельцем локалей (`enabled_locales`) с системным
        реестром `settings.LANGUAGES` (какие языки в платформе вообще есть) —
        генерик по N локалям, без хардкода DE/EN. Порядок — как во включённых;
        дубли схлопываются. Пустой/битый `enabled_locales` → фолбэк
        `[default_locale]` (текущее поведение для легаси-тенантов, без регресса).
        """
        from django.conf import settings

        registry = {code for code, _label in settings.LANGUAGES}
        seen: set[str] = set()
        out: list[str] = []
        for loc in self.enabled_locales or []:
            if isinstance(loc, str) and loc in registry and loc not in seen:
                seen.add(loc)
                out.append(loc)
        return out or [self.default_locale]

    # --- публичные контакты / право (для витрины) -----------------------

    @property
    def public_email(self) -> str:
        return self.contact_email or self.owner_email

    @property
    def public_phone(self) -> str:
        """Телефон для публики — только свой контактный (FB-33 21p). Телефон владельца —
        данные учётной записи (ПДн, пишет оператор в admin) и наружу не подставляется: нет
        контактного — телефона нет нигде (витрина, портал, JSON-LD, Impressum, Widerruf)."""
        return self.contact_phone

    @property
    def pickup_points(self) -> list[dict]:
        """Нормализованные точки самовывоза [{name,address}] (только с name)."""
        out = []
        for p in self.pickup_locations or []:
            if isinstance(p, dict) and (p.get("name") or "").strip():
                out.append(
                    {
                        "name": (p["name"]).strip()[:120],
                        "address": (p.get("address") or "").strip()[:200],
                    }
                )
        return out

    @property
    def service_area_plz_list(self) -> list[str]:
        """A7: список PLZ зоны обслуживания (5-значные DE-PLZ, uniq, порядок ввода)."""
        import re

        seen, out = set(), []
        for token in re.split(r"[\s,;]+", self.service_area_plz or ""):
            t = token.strip()
            if re.fullmatch(r"\d{5}", t) and t not in seen:
                seen.add(t)
                out.append(t)
        return out

    @property
    def has_service_area(self) -> bool:
        """A7: задана ли зона обслуживания (список PLZ или текстовая пометка)."""
        return bool(self.service_area_plz_list or (self.service_area_note or "").strip())

    def serves_plz(self, plz: str) -> bool:
        """A7: обслуживает ли бизнес данную PLZ. Если список PLZ пуст — считаем, что
        ограничения нет (обслуживает везде); иначе — точное вхождение."""
        plz = (plz or "").strip()
        allowed = self.service_area_plz_list
        return True if not allowed else plz in allowed

    # GK-9: базовые URL соцсетей — handle дописывается справа (URL проходит как есть).
    _SOCIAL_BASES = (
        ("instagram", "Instagram", "https://instagram.com/"),
        ("facebook", "Facebook", "https://facebook.com/"),
        ("linkedin", "LinkedIn", "https://www.linkedin.com/in/"),
        ("tiktok", "TikTok", "https://www.tiktok.com/@"),
        ("youtube", "YouTube", "https://www.youtube.com/@"),
    )

    def social_links(self) -> list:
        """GK-9: [(key, label, url)] заполненных соцпрофилей — «handle или URL»
        (идиома Teacher.instagram_url); пусто → []. Футер/JSON-LD sameAs."""
        out = []
        for key, label, base in self._SOCIAL_BASES:
            raw = (getattr(self, key, "") or "").strip()
            if not raw:
                continue
            url = raw if raw.startswith("http") else base + raw.lstrip("@")
            out.append((key, label, url))
        return out

    #: Поля, которые пишет только свой писатель через .update() — полный save() устаревшего
    #: объекта их не перетирает (KA-12 E4.1c: снимок каникул).
    SELF_MANAGED_FIELDS = ("closure_ranges",)

    def save(self, *args, **kwargs):
        if not self._state.adding and kwargs.get("update_fields") is None:
            kwargs["update_fields"] = [
                f.name
                for f in self._meta.concrete_fields
                if not f.primary_key and f.name not in self.SELF_MANAGED_FIELDS
            ]
        return super().save(*args, **kwargs)

    def open_status(self) -> dict | None:
        """Live-статус «открыто сейчас» из структурных часов (P1b). None — не заданы."""
        from django.utils import timezone

        from apps.core import closures

        from . import openinghours

        now = timezone.localtime()
        rng = closures.closed_range_for(self, now.date())
        if rng:
            # KA-12 E4.1a/c: Betriebsferien — «Jetzt geöffnet» не врёт ни на витрине, ни на
            # портале/в MCP (там — снимок closure_ranges).
            return {
                "open": False,
                "until": None,
                "next": None,
                "holiday": True,
                "holiday_until": rng["bis"],
            }
        return openinghours.open_status(self.opening_hours_structured, now)

    def opening_hours_localized(self, locale: str | None = None) -> str:
        """I18N-12: часы работы строкой на локали гостя (база — плоское поле)."""
        from apps.core.models import resolve_overlay

        return resolve_overlay(self.opening_hours, self.opening_hours_i18n, locale)

    def service_area_note_localized(self, locale: str | None = None) -> str:
        """I18N-12: заметка о зоне выезда на локали гостя."""
        from apps.core.models import resolve_overlay

        return resolve_overlay(self.service_area_note, self.service_area_note_i18n, locale)

    def opening_hours_week(self) -> list[str]:
        """M21.5: часы по неделе строками (сетка часов) — для колонки «Kontakt» подвала."""
        from . import openinghours

        return openinghours.week_lines(self.opening_hours_structured)

    def todays_hours(self) -> str:
        from django.utils import timezone

        from . import openinghours

        return openinghours.today_label(self.opening_hours_structured, timezone.localtime())

    def impressum_text(self) -> str:
        """Свободный Impressum или сгенерированный из структурированных полей."""
        if self.impressum.strip():
            return self.impressum
        from django.utils import translation

        with translation.override("de"):  # правовая форма — немецкое обозначение
            form = str(dict(self.LEGAL_FORMS).get(self.legal_form, ""))
        name = self.name
        if form and form not in name:
            name = f"{name} ({form})"
        lines = [name]
        if self.address:
            lines.append(self.address)
        if self.legal_representative:
            lines.append(f"Vertreten durch: {self.legal_representative}")
        if self.public_email:
            lines.append(f"E-Mail: {self.public_email}")
        if self.public_phone:
            lines.append(f"Telefon: {self.public_phone}")
        if self.register_court or self.register_number:
            reg = ", ".join(p for p in (self.register_court, self.register_number) if p)
            lines.append(f"Registereintrag: {reg}")
        elif self.register_entry:
            lines.append(f"Registereintrag: {self.register_entry}")
        if self.vat_id:
            lines.append(f"USt-IdNr.: {self.vat_id}")
        elif self.tax_number:
            lines.append(f"Steuernummer: {self.tax_number}")
        if self.chamber:
            lines.append(f"Zuständige Kammer: {self.chamber}")
        if self.profession:
            lines.append(f"Berufsbezeichnung: {self.profession}")
        # AIS-W W4-1: zulassungspflichtiges Handwerk — Berufsrecht nennen (§ 5 Abs. 1 Nr. 5 DDG).
        if self.chamber and self.business_type in REGULATED_TRADE_TYPES:
            lines.append("Berufsrechtliche Regelung: Handwerksordnung (HwO)")
        if self.legal_responsible:
            lines.append(f"Verantwortlich i.S.d. § 18 Abs. 2 MStV: {self.legal_responsible}")
        return "\n".join(lines)

    def impressum_missing(self) -> list[str]:
        """KA-12 E7.2: чего не хватает сгенерированному Impressum (ключи) — только по
        полям этой (SHARED) модели. Свой текст в LegalDoc (TENANT) проверяет вызывающий
        в контексте схемы тенанта: `apps.core.lite_cabinet.impressum_missing`."""
        if self.impressum.strip():
            return []
        missing = []
        if not (self.address or "").strip():
            missing.append("address")
        if not (self.contact_email or "").strip():
            missing.append("contact_email")
        if (
            self.legal_form in self.LEGAL_FORMS_WITH_REPRESENTATIVE
            and not self.legal_representative
        ):
            missing.append("representative")
        if self.legal_form in self.LEGAL_FORMS_WITH_REGISTER and not (
            (self.register_court and self.register_number) or self.register_entry
        ):
            missing.append("register")
        if not (self.vat_id or self.tax_number or self.small_business):
            missing.append("tax")
        return missing

    def privacy_text(self) -> str:
        """Свободная политика конфиденциальности или базовый шаблон (DSGVO)."""
        if self.privacy_policy.strip():
            return self.privacy_policy
        contact = self.public_email or self.name
        return (
            "Datenschutzerklärung\n\n"
            "Verantwortlich für die Datenverarbeitung auf dieser Website ist "
            f"{self.name}.\n\n"
            "Wir verarbeiten personenbezogene Daten (Name, E-Mail, Telefon) "
            "ausschließlich zur Bearbeitung Ihrer Reservierung gemäß Art. 6 Abs. 1 "
            "lit. b DSGVO. "
            f"{self._privacy_processors_sentence()}"
            "Die Daten werden nach Ablauf der gesetzlichen Fristen gelöscht bzw. "
            "anonymisiert.\n\n"
            f"{self._privacy_chat_paragraph()}"
            f"{self._privacy_ai_paragraph()}"
            f"{self._privacy_telegram_paragraph()}"
            f"{self._privacy_treatment_paragraph()}"
            f"{self._privacy_no_show_paragraph()}"
            "Sie haben das Recht auf Auskunft, Berichtigung, Löschung und "
            "Widerspruch. Wenden Sie sich dazu an: "
            f"{contact}.\n\n"
            "Hinweis: Bitte passen Sie diesen Text an Ihr Geschäft an."
        )

    def _privacy_processors_sentence(self) -> str:
        """KA-H10 (аудит KA-5g, L5): вместо ложного «nicht an Dritte weitergegeben» —
        честный список обработчиков, которые реально задействованы (каждый пункт
        fail-safe). Текст — заготовка; юридическая вычитка — вопрос владельца В-2."""
        from django.conf import settings

        items = ["Betrieb und Hosting dieser Website: SiteAdaptor"]
        try:
            if "resend" in (getattr(settings, "EMAIL_BACKEND", "") or "").lower():
                items.append("E-Mail-Versand: Resend")
        except Exception:  # noqa: BLE001
            pass
        try:
            if getattr(self, "payments_enabled", False):
                items.append("Zahlungsabwicklung: Stripe")
        except Exception:  # noqa: BLE001
            pass
        return (
            "Zur Erbringung unserer Leistungen setzen wir folgende Dienstleister ein: "
            + "; ".join(items)
            + ". "
        )

    def _privacy_treatment_paragraph(self) -> str:
        """KA-12 E6.4b: внутренние заметки к процедурам (рецептура) — абзац только если
        такие заметки реально ведутся. Ошибка чтения (public-схема, тесты) — пусто."""
        try:
            from apps.crm.models import CustomerNote

            if not CustomerNote.objects.filter(kind=CustomerNote.KIND_SERVICE).exists():
                return ""
        except Exception:  # noqa: BLE001
            return ""
        years = settings.SERVICE_NOTE_RETENTION_DAYS // 365
        return (
            "Zu Ihren Terminen halten wir intern Angaben zur Behandlung fest (z. B. "
            "verwendete Produkte oder Rezepturen), damit wir beim nächsten Besuch daran "
            "anknüpfen können (Art. 6 Abs. 1 lit. b DSGVO). Diese Notizen sind nur für "
            f"unser Team sichtbar und werden spätestens {years} Jahre nach Ihrem letzten "
            "Termin automatisch gelöscht, auf Wunsch oder mit Ihrem Kundenkonto auch "
            "früher (Art. 17 DSGVO).\n\n"
        )

    def _privacy_no_show_paragraph(self) -> str:
        """KA-12 E6.4c: правило «Anzahlung nach Nichterscheinen» использует историю
        неявок по e-mail — абзац только при включённом правиле."""
        site = self.site_config if isinstance(self.site_config, dict) else {}
        if not isinstance(site.get("booking"), dict) or not site["booking"].get("no_show_deposit"):
            return ""
        return (
            "Bei Online-Terminbuchungen prüfen wir anhand Ihrer E-Mail-Adresse, ob "
            "frühere Termine ohne Absage nicht wahrgenommen wurden. In diesem Fall "
            "bitten wir um eine Anzahlung oder um eine telefonische Buchung "
            "(Art. 6 Abs. 1 lit. f DSGVO — Schutz vor Terminausfällen). Es findet "
            "keine automatisierte Entscheidung mit rechtlicher Wirkung statt; Sie "
            "können jederzeit telefonisch buchen.\n\n"
        )

    def _privacy_chat_paragraph(self) -> str:
        """Чат-фикс 2026-10-23: функциональная кука `sa_threads` страницы «Frage
        stellen» — только при включённом модуле «Nachrichten»."""
        if not self.is_module_active("inbox"):
            return ""
        return (
            "Wenn Sie uns über „Frage stellen“ schreiben, merkt sich Ihr Browser in "
            "einem technisch notwendigen Cookie („sa_threads“, 30 Tage) Ihre "
            "Unterhaltungen und die von Ihnen eingegebenen Kontaktdaten, damit Sie "
            "die Unterhaltung fortsetzen können, ohne Ihre Daten erneut einzugeben "
            "(§ 25 Abs. 2 Nr. 2 TDDDG). Sie können ihn jederzeit über „Auf diesem "
            "Gerät vergessen“ löschen.\n\n"
        )

    def _privacy_ai_paragraph(self) -> str:
        """T-8.10g (О-2) / AI-2: абзац про ИИ-черновики ответов — только когда они
        реально возможны (задача переписки включена И модуль «Nachrichten» активен).
        Получатель и страна — из настроенного маршрута ИИ (США ↔ ЕС). Иначе пусто:
        текст байт-в-байт прежний. Собственный текст владельца не трогаем."""
        if not self.is_module_active("inbox"):
            return ""
        from apps.ai.disclosure import tenant_paragraph

        return tenant_paragraph()

    def _privacy_telegram_paragraph(self) -> str:
        """T-8.30l: абзац о входе в Kundenkonto через Telegram — только когда он
        возможен (модуль «Kundenkonto» включён И в схеме есть активный бот магазина).
        Иначе пусто, текст прежний байт-в-байт. Ошибка чтения — тоже пусто."""
        if not self.is_module_active("customer_account"):
            return ""
        try:
            from apps.telegram.notify import active_bot

            if active_bot() is None:
                return ""
        except Exception:  # noqa: BLE001 — не та схема/нет таблицы: абзац не нужен
            return ""
        return (
            "In unserer Telegram-Mini-App können Sie sich mit Telegram in Ihrem "
            "Kundenkonto anmelden. Dabei erhalten wir von Telegram Ihre numerische "
            "Telegram-ID und Ihren Vornamen; wir speichern sie, um Ihr Kundenkonto "
            "zuzuordnen (Art. 6 Abs. 1 lit. b DSGVO). Telegram (Telegram FZ-LLC / "
            "Telegram Messenger Inc.) verarbeitet Daten auch außerhalb der EU in "
            "eigener Verantwortung (telegram.org/privacy). Export und Löschung Ihrer "
            "Daten finden Sie im Kundenkonto unter „Profil“.\n\n"
        )

    def withdrawal_text(self) -> str:
        """Свободная инфо об отмене ИЛИ сгенерированный шаблон.

        Для дистанционной продажи товаров (`delivery_enabled` = Versand/Fernabsatz)
        — полноценная **Widerrufsbelehrung für Waren** + Muster-Widerrufsformular
        (14-Tage-Frist, § 355 BGB). Иначе — мягкий текст об отмене брони/услуги.
        Владелец может перекрыть своим `withdrawal_policy`.
        """
        if self.withdrawal_policy.strip():
            return self.withdrawal_policy
        if self.delivery_enabled:
            return self._goods_withdrawal_text()
        return (
            "Stornierung / Widerruf\n\n"
            "Eine Reservierung ist unverbindlich und kann jederzeit storniert "
            "werden. Bei Fragen kontaktieren Sie uns bitte unter "
            f"{self.public_email or self.name}.\n\n"
            "Hinweis: Bitte passen Sie diesen Text an Ihr Geschäft an."
        )

    def _goods_withdrawal_text(self) -> str:
        """Widerrufsbelehrung für Waren (Fernabsatz) + Muster-Widerrufsformular."""
        anbieter = ", ".join(
            p for p in [self.name, (self.address or "").replace("\n", ", ").strip(", ")] if p
        )
        kontakt = self.public_email or self.public_phone or self.name
        return (
            "Widerrufsbelehrung\n\n"
            "Widerrufsrecht\n"
            "Sie haben das Recht, binnen vierzehn Tagen ohne Angabe von Gründen "
            "diesen Vertrag zu widerrufen. Die Widerrufsfrist beträgt vierzehn Tage "
            "ab dem Tag, an dem Sie oder ein von Ihnen benannter Dritter, der nicht "
            "der Beförderer ist, die Waren in Besitz genommen haben bzw. hat.\n\n"
            "Um Ihr Widerrufsrecht auszuüben, müssen Sie uns "
            f"({anbieter}; {kontakt}) mittels einer eindeutigen Erklärung (z. B. ein "
            "mit der Post versandter Brief oder eine E-Mail) über Ihren Entschluss, "
            "diesen Vertrag zu widerrufen, informieren. Sie können dafür das "
            "beigefügte Muster-Widerrufsformular verwenden, das jedoch nicht "
            "vorgeschrieben ist. Zur Wahrung der Widerrufsfrist reicht es aus, dass "
            "Sie die Mitteilung über die Ausübung des Widerrufsrechts vor Ablauf der "
            "Widerrufsfrist absenden.\n\n"
            "Folgen des Widerrufs\n"
            "Wenn Sie diesen Vertrag widerrufen, haben wir Ihnen alle Zahlungen, die "
            "wir von Ihnen erhalten haben, einschließlich der Lieferkosten (mit "
            "Ausnahme der zusätzlichen Kosten, die sich daraus ergeben, dass Sie eine "
            "andere Art der Lieferung als die von uns angebotene, günstigste "
            "Standardlieferung gewählt haben), unverzüglich und spätestens binnen "
            "vierzehn Tagen ab dem Tag zurückzuzahlen, an dem die Mitteilung über "
            "Ihren Widerruf dieses Vertrags bei uns eingegangen ist. Sie tragen die "
            "unmittelbaren Kosten der Rücksendung der Waren.\n\n"
            "Muster-Widerrufsformular\n"
            "(Wenn Sie den Vertrag widerrufen wollen, füllen Sie bitte dieses "
            "Formular aus und senden Sie es zurück.)\n"
            f"— An: {anbieter}; {kontakt}\n"
            "— Hiermit widerrufe(n) ich/wir den von mir/uns abgeschlossenen Vertrag "
            "über den Kauf der folgenden Waren: ____________________\n"
            "— Bestellt am / erhalten am: ____________________\n"
            "— Name des/der Verbraucher(s): ____________________\n"
            "— Anschrift des/der Verbraucher(s): ____________________\n"
            "— Datum: ____________________\n\n"
            "Den Widerruf können Sie auch bequem online erklären: /widerruf-formular/\n\n"
            "Hinweis: Bitte prüfen Sie diesen Text für Ihr Geschäft."
        )


class Domain(DomainMixin):
    pass


def _new_signup_token() -> str:
    return secrets.token_urlsafe(32)


class SignupRequest(models.Model):
    """AB5.1: double-opt-in регистрации бизнеса (SHARED/public).

    Заявка на регистрацию ДО создания Tenant: тенант/домен/схема появляются
    только после клика по ссылке из письма — бот без работающей почты не может
    плодить тенанты и Domain-записи (тот же класс риска, что T-5 с LE-квотой).
    Пароль храним только хэшем; токен в URL — случайный (signed-payload был бы
    читаемым base64). Slug заявкой НЕ резервируется — гонка решается при
    подтверждении (занят → страница ошибки).
    """

    CONFIRM_TTL = timedelta(hours=72)

    token = models.CharField(max_length=64, unique=True, default=_new_signup_token)
    email = models.EmailField()
    password_hash = models.CharField(max_length=128)
    business_name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=100)
    business_type = models.CharField(max_length=40)
    #: FB-26: чипы «Was verkaufen Sie?» (signup_directions.KEYS).
    directions = models.JSONField(default=list, blank=True)
    city = models.CharField(max_length=100)
    partner_code = models.CharField(max_length=40, blank=True)
    locale = models.CharField(max_length=8, default="de")
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    tenant = models.ForeignKey(
        Tenant, null=True, blank=True, on_delete=models.SET_NULL, related_name="signup_requests"
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        state = "confirmed" if self.confirmed_at else "pending"
        return f"{self.email} → {self.slug} ({state})"

    @property
    def is_confirmed(self) -> bool:
        return self.confirmed_at is not None

    @property
    def is_expired(self) -> bool:
        return not self.is_confirmed and timezone.now() - self.created_at > self.CONFIRM_TTL


class CustomDomain(models.Model):
    """Заявка бизнеса на собственный домен (self-service, SHARED/public).

    Жизненный цикл заявки отдельно от django-tenants `Domain`: `Domain` = живой
    роутинг + авторизация TLS (Caddy on-demand), поэтому его строку создаём
    только ПОСЛЕ подтверждения владения (A-запись домена указывает на наш IP —
    см. apps.tenants.domains.verify). Пока pending — домен никуда не маршрутизи-
    руется и сертификат не выпускается, так что чужой домен «занять» нельзя.
    """

    PENDING = "pending"
    ACTIVE = "active"
    FAILED = "failed"
    STATUSES = [(PENDING, _("Pending")), (ACTIVE, _("Active")), (FAILED, _("Failed"))]

    domain = models.CharField(max_length=253, unique=True)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="custom_domains")
    status = models.CharField(max_length=20, choices=STATUSES, default=PENDING)
    last_check_error = models.CharField(max_length=255, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.domain} → {self.tenant.schema_name} ({self.status})"

    @property
    def is_active(self) -> bool:
        return self.status == self.ACTIVE


class SiteConfigSnapshot(models.Model):
    """FB-31.7: снимок изменённой части `Tenant.site_config` до автоматической правки
    (перенос старых кодов шаблонов в строки схемы — шаг `deploy.sh`). Откат — тем же
    снимком, если настройки с тех пор не менялись (`after_hash`). В базе, а не файлом: на
    сервере между деплоями живёт только веб-раздаваемый том медиа (SHARED/public)."""

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="config_snapshots")
    #: что сделало правку (команда), чтобы откат брал только свои снимки
    reason = models.CharField(max_length=60)
    before = models.JSONField()
    #: хэш настроек сразу после правки — откат только если с тех пор их никто не менял
    after_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    undone_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["tenant", "reason", "-created_at"])]

    def __str__(self):
        return f"{self.tenant_id} · {self.reason} · {self.created_at:%Y-%m-%d %H:%M}"
