"""Каталог: Category и Product (TENANT-схема).

Спецификация: phase1-implementation-guide.md, Часть 2 + дополнения:
- soft-delete (доп. 1.3) — patterns/soft-delete.md
- FileRef-envelope для images (доп. 2.2)
- i18n JSONField + metadata на runtime-моделях
"""

from decimal import Decimal

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.labels import LABELS
from apps.core.models import (
    I18nMixin,
    OwnStructureMixin,
    SoftDeleteMixin,
    TimestampedModel,
    resolve_overlay,
)

# Ф3: переводимые метки бейджа для витрины. BADGE_CHOICES на модели остаётся
# немецким (форма кабинета/БД/миграции не трогаем) — здесь тот же msgid, но
# lazy: на витрине резолвится в язык клиента (переводы в django.po).
# FB-20: общий реестр меток — у акции/услуги/события/номера тот же (apps/core/labels.py).
BADGE_LABELS = LABELS


class Category(SoftDeleteMixin, I18nMixin, OwnStructureMixin):
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        related_name="children",
        on_delete=models.SET_NULL,
    )
    name = models.JSONField(default=dict)  # {"de": "...", "en": "..."}
    # H2-vision «категории с описанием»: i18n-описание, показывается на странице
    # каталога при выбранной категории (как интро раздела). Пусто → ничего.
    description = models.JSONField(default=dict, blank=True)  # {"de": "...", "en": "..."}
    slug = models.SlugField(max_length=100)
    icon = models.CharField(max_length=50, blank=True)
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)
    # FB-6: фото категории/подкатегории (FileRef-конверт, как Product.images) —
    # плитка на витрине (секция «Categories», листинг) + управление в кабинете.
    images = models.JSONField(default=list, blank=True)
    # M2 Boutique: Größentabelle категории — строки «S | 86–90 | 70–74» (первая
    # строка = заголовки, ячейки через «|»); карточка товара показывает модалку
    # «📏 Größentabelle» при непустой таблице категории.
    size_table = models.TextField(blank=True)
    # I18N-10: перевод таблицы (заголовки «Größe/Brust/Taille» осмысленны для
    # покупателя). База — плоское поле; при отсутствии перевода показываем её.
    size_table_i18n = models.JSONField(default=dict, blank=True)
    # KAT-1: шаблон СТРАНИЦЫ категории /sortiment/<slug>/ (реестр
    # category_styles.CATEGORY_PAGE_STYLES). "" = Standard — прежний вид фильтра
    # байт-в-байт; choices живут в форме (прецедент Product.variant_style).
    page_style = models.CharField(max_length=20, blank=True, default="")

    # STU-12j (F9): ФОРМА карточки товаров ЭТОЙ категории (реестр core.card_forms).
    # Пусто = дефолт сайта (site_defaults.card_style). Слой между товаром и сайтом:
    # своё у товара ПОБЕЖДАЕТ категорию, категория побеждает сайт. choices не
    # фиксируем — реестр форм растёт без миграций (прецедент page_style).
    card_style = models.CharField(max_length=16, blank=True, default="")

    # T-8.11: владелец убирает категорию (со всей веткой) из каталога города.
    hide_in_city = models.BooleanField(default=False)
    # M23b.1: ветка не уходит в фид Google Merchant Center (сайт/город — как прежде).
    hide_in_google = models.BooleanField(default=False)

    # T-8.13b: сопоставление со справочником каталога города (core.city_categories).
    # Пусто = как у родителя, у корня — подсказка по названию (catalog/city.py).
    city_category = models.CharField(max_length=40, blank=True, default="")

    class Meta:
        verbose_name_plural = "Categories"
        ordering = ["sort_order", "slug"]
        constraints = [
            # slug уникален среди живых записей (soft-delete не должен мешать
            # переиспользовать slug; см. patterns/soft-delete.md).
            models.UniqueConstraint(
                fields=["slug"],
                condition=models.Q(deleted_at__isnull=True),
                name="uniq_category_slug_alive",
            )
        ]

    def __str__(self):
        return self.get_i18n("name") or self.slug

    @property
    def primary_image(self) -> dict | None:
        imgs = self.images or []
        for img in imgs:
            if img.get("is_primary"):
                return img
        return imgs[0] if imgs else None

    @property
    def image_url(self) -> str:
        """URL главного фото ('' если фото нет) — для плитки категории на витрине."""
        img = self.primary_image
        return img.get("url", "") if img else ""

    @property
    def tile_image_url(self) -> str:
        """SP-15: фото для ПЛИТКИ категории — только настоящее.

        Демо-заглушка (`/medien/demo.svg`) рисует эмодзи и ПОДПИСЬ категории, а
        плитка печатает ту же подпись ниже — имя повторялось дважды на 268 px
        высоты. Без настоящего фото плитка становится текстовой, а список —
        чипами (тот же гейт, что у тенанта без фото)."""
        from apps.tenants.demo_images import is_placeholder

        url = self.image_url
        return "" if is_placeholder(url) else url

    @property
    def landing_ready(self) -> bool:
        """KAT-1: есть ли КОНТЕНТ ШАПКИ страницы категории (описание или фото).

        История: до волны KAT гейтил ссылку на отдельный лендинг /bereich/
        (и требовал корневую категорию — MEN-15). После слияния «категория =
        страница /sortiment/<slug>/» страница есть у ЛЮБОЙ категории, а этот
        флаг решает только «рисовать ли hero-шапку»; ограничение корнем снято —
        подкатегория с заполненным фото/описанием тоже получает шапку.
        """
        return any((self.description or {}).values()) or bool(self.images)

    def description_text(self) -> str:
        """Описание раздела на языке страницы (как `Product.description_text`)."""
        return self.get_i18n("description")

    @property
    def size_table_rows(self) -> list[list[str]]:
        """M2: разобранная Größentabelle — [[ячейки], …]; пусто при отсутствии.

        I18N-10: разбираем ЛОКАЛИЗОВАННЫЙ текст (перевод при наличии, иначе база)
        — таблица целиком показная, в учёте не участвует.
        """
        rows = []
        for line in (resolve_overlay(self.size_table, self.size_table_i18n) or "").splitlines():
            cells = [c.strip() for c in line.split("|")]
            if any(cells):
                rows.append(cells)
        return rows


class Product(SoftDeleteMixin, I18nMixin, OwnStructureMixin):
    sku = models.CharField(max_length=100, blank=True, db_index=True)

    # MX-5 (способ продажи — свойство КАРТОЧКИ, прецедент Service.primary_action):
    # "" = корзина (как всегда); request — «торт на заказ»: вместо корзины CTA
    # заявки (jobs), БЕЗ выключения модуля orders у остальных товаров.
    primary_action = models.CharField(
        max_length=10,
        blank=True,
        default="",
        choices=[("", _("In den Warenkorb")), ("request", _("Nur auf Anfrage"))],
    )
    gtin = models.CharField(max_length=14, blank=True)  # A1: EAN/GTIN (штрихкод) для фидов
    name = models.JSONField(default=dict)
    description = models.JSONField(default=dict)

    # KAT-3: SEO-слаг товара (/sortiment/<категория>/<слаг>/, без категории —
    # /sortiment/p/<слаг>/). Автогенерация в save() при пустом; стабилен после
    # создания (переименование URL не меняет — прецедент Collection). Пустой слаг
    # легален (bulk_create/старые записи) — такие живут на uuid-роуте.
    slug = models.SlugField(max_length=140, blank=True, default="")

    category = models.ForeignKey(
        Category,
        null=True,
        blank=True,
        related_name="products",
        on_delete=models.SET_NULL,
    )

    # FileRef-envelope (доп. 2.2): список dict'ов
    # [{"id","url","alt":{de,en},"mime_type","size","is_primary","sort_order"}]
    images = models.JSONField(default=list, blank=True)

    # M4-B Lookbook (план m4-boutique-plan-2026-07-30 §B): подборки владельца —
    # «Herbst-Looks», «Business». Товар может входить в несколько; на витрине это
    # фасет-чипы каталога (?kollektion=<slug>) и страница образа /lookbook/<slug>/.
    # Тот же M2M-паттерн, что у Service/StayUnit (UB3-2).
    collections = models.ManyToManyField(
        "collections.Collection", blank=True, related_name="products"
    )

    base_price = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default="EUR")
    # SH-4 (решение владельца 2026-08-20): своя ставка НДС у ТОВАРА — в DACH на
    # одном чеке законно соседствуют 19 % (напитки) и 7 % (продукты навынос).
    # Цена в проекте БРУТТО (PAngV «inkl. MwSt.»), поэтому ставка нужна только
    # чтобы разложить итог на нетто/НДС; §19 Kleinunternehmer перебивает её нулём.
    VAT_RATES = [Decimal("19.00"), Decimal("7.00"), Decimal("0.00")]
    vat_rate = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("19.00"))

    # PAngV (R2): Grundpreis (€/kg|l). unit — единица контента, content_amount —
    # количество (250 г, 0.75 л). Stück/пусто → без Grundpreis (несчётные товары).
    UNIT_CHOICES = [
        ("", _("Stück / —")),
        ("g", _("Gramm")),
        ("kg", _("Kilogramm")),
        ("ml", _("Milliliter")),
        ("l", _("Liter")),
        # KA-12 WR-4 (E3.8): Meterware, Fliesen/Laminat, Schüttgut — €/m, €/m², €/m³.
        ("m", _("Meter")),
        ("m2", _("Quadratmeter")),
        ("m3", _("Kubikmeter")),
    ]
    unit = models.CharField(max_length=4, blank=True, choices=UNIT_CHOICES)
    content_amount = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    # SHP-1b: вес и размеры ДЛЯ ОТПРАВКИ (брутто, с упаковкой) — не путать с content_amount
    # (нетто для Grundpreis). Пусто = неизвестно: цену по весу считает «вес по умолчанию»
    # способа доставки, иначе способ не предлагается (никогда 0 €).
    shipping_weight_g = models.PositiveIntegerField(null=True, blank=True)
    length_cm = models.PositiveSmallIntegerField(null=True, blank=True)
    width_cm = models.PositiveSmallIntegerField(null=True, blank=True)
    height_cm = models.PositiveSmallIntegerField(null=True, blank=True)
    # Sperrgut: не влезает в обычную посылку — только способы с `bulky_ok` (Spedition)
    bulky = models.BooleanField(default=False)

    stock_quantity = models.IntegerField(null=True, blank=True)

    # O-1 (Outlet/B-Ware): UVP — unverbindliche Preisempfehlung des Herstellers.
    # Streichpreis OHNE Aktion: `base_price` bleibt der Verkaufspreis, `list_price`
    # ist die Referenz, aus der die Ersparnis gerechnet wird. RECHTLICH getrennt
    # vom §11 PAngV: dort geht es um den EIGENEN niedrigsten Preis der letzten
    # 30 Tage (das rechnet `promotions.lowest_price_30d`), hier um die fremde
    # Herstellerempfehlung — die muss echt sein und wird als «UVP» ausgezeichnet.
    # None = kein Streichpreis (Normalfall bei Ware ohne UVP).
    list_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    # O-1: Zustand der Ware. Für Outlet/Restposten/B-Ware ist das keine Dekoration:
    # bei gebrauchter Ware darf die Gewährleistung auf 12 Monate verkürzt werden
    # (§ 476 Abs. 2 BGB), und ein bekannter Mangel MUSS beschrieben werden —
    # dafür `condition_note`. Leer = KEINE ANGABE (bisheriges Verhalten aller Kits
    # unverändert — die Zustandszeile erscheint dann gar nicht); "neu" ist die
    # ausdrückliche Aussage «neu und originalverpackt», die im Outlet etwas wert ist.
    # schema.org-Abbildung steht in apps/core/seo.py (ITEM_CONDITION).
    #: Formulierungen sind die im deutschen Handel üblichen (und rechtlich
    #: eingeführten) Bezeichnungen — msgid bleibt deutsch wie bei BADGE_CHOICES.
    CONDITION_CHOICES = [
        ("", _("keine Angabe")),
        ("neu", _("Neu & originalverpackt")),
        ("neu_ohne_ovp", _("Neu ohne OVP")),
        ("ausstellung", _("Ausstellungsstück")),
        ("retoure", _("Retoure – geprüft")),
        ("wie_neu", _("Gebraucht – wie neu")),
        ("gut", _("Gebraucht – gut")),
    ]
    condition = models.CharField(max_length=20, blank=True, default="", choices=CONDITION_CHOICES)
    condition_note = models.CharField(max_length=255, blank=True, default="")
    condition_note_i18n = models.JSONField(default=dict, blank=True)

    # O-1: Marke/Hersteller — eigenes Feld statt `origin` (das ist die HERKUNFT,
    # «Regional/Bio»). Freitext, weil Marken pro Laden verschieden sind; die
    # Facette baut ihre Werte aus den tatsächlich gepflegten Marken.
    brand = models.CharField(max_length=120, blank=True, default="")

    # T5 (R2/R4): Einkauf & Bestellwesen. cost_price — Einkaufspreis netto
    # (Bestandswert/Marge). reorder_point/reorder_target — Meldebestand/Sollbestand
    # des Artikels (Bestellvorschlag; überschreibt den globalen Schwellwert). Alle
    # optional; None = nicht gepflegt (kein Wert/keine Empfehlung).
    cost_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    reorder_point = models.IntegerField(null=True, blank=True)
    reorder_target = models.IntegerField(null=True, blank=True)

    is_active = models.BooleanField(default=True)
    is_featured = models.BooleanField(default=False)

    # Вид выбора вариантов на витрине (реестр option_styles.VARIANT_STYLES):
    # список / кнопки / цветные кружки / фото-плитки / строки / две оси.
    # Пусто = дефолт магазина (site_defaults.variant_style), а он пуст = список.
    variant_style = models.CharField(max_length=12, blank=True, default="")
    # FB-24: оси вариантов этого товара — коды типов опций магазина (`OptionType.code`)
    # по порядку, ≤ 3. Пусто = прежние оси «размер/цвет» (поведение байт-в-байт).
    option_axes = models.JSONField(default=list, blank=True)

    # DL-19: ФОРМА карточки этого товара на витрине (реестр core.card_forms).
    # Пусто = форма из настроек сайта (site_defaults.card_style). Своё значение
    # ПОБЕЖДАЕТ общее (решение владельца 2026-09-03); choices — в форме кабинета,
    # чтобы реестр рос без миграций (прецедент variant_style / Category.page_style).
    card_style = models.CharField(max_length=16, blank=True, default="")
    # FB-29.4b: своя структура страницы товара поверх общей — {hidden, shown, layout}
    # (чистит и читает `apps.core.object_structure`). Пусто = как у всех товаров.
    # `db_default`: во время деплоя старые контейнеры ещё пишут строки без этого поля.
    page_override = models.JSONField(default=dict, db_default={}, blank=True)
    # FB-33 M2b-2b: свои вопросы FAQ товара [{q, a}] и их переводы {locale: [{q?, a?}]} по
    # позиции (пишет только `apps.core.object_faq`). `db_default` — как у `page_override`.
    faq = models.JSONField(default=list, db_default=[], blank=True)
    faq_i18n = models.JSONField(default=dict, db_default={}, blank=True)
    # T-8.11: владелец не хочет этот товар в каталоге города (сайт — как прежде).
    hide_in_city = models.BooleanField(default=False)
    # M23b.1: товар не уходит в фид Google Merchant Center.
    hide_in_google = models.BooleanField(default=False)
    # KA-12 E3.4: «Heute ausverkauft» — до этой даты включительно товар не продаётся;
    # на следующий день снова доступен без записи (ленивый сброс через in_stock).
    sold_out_until = models.DateField(null=True, blank=True)
    # KA-12 GA-9: Tageskarte — дни недели (0=Mo…6=So), когда блюдо есть; [] = каждый день.
    available_weekdays = models.JSONField(default=list, blank=True)
    # FB-34.12: срок заказа (0 — нет) и горизонт заказа в днях (пусто — как у магазина);
    # расчёт — `apps/orders/preorder.py`.
    order_lead_days = models.PositiveSmallIntegerField(default=0, db_default=0)
    order_ahead_days = models.PositiveSmallIntegerField(null=True, blank=True)
    # FB-34.14: сколько знаков может быть в надписи покупателя («Alles Gute» на торте); 0 — нет
    inscription_max = models.PositiveSmallIntegerField(default=0, db_default=0)
    # T-8.27: адрес позиции на сайте владельца (импорт с сайта). У визитки «eintrag»
    # листинг каталога города ведёт сюда; иначе — справка «Original».
    external_url = models.URLField(max_length=500, blank=True, default="")
    # Г3: последнее явное подтверждение владельца (не updated_at — его сдвигают продажи
    # и фоновые записи). default=now: при миграции все позиции получают полный срок.
    confirmed_at = models.DateTimeField(default=timezone.now)

    # Маркетинговый бейдж на витрине (T1): «Tagesgericht», «Neu», «Beliebt».
    # Пусто = без бейджа. is_featured (популярные на главной) — отдельно.
    BADGE_CHOICES = [
        ("", "—"),
        ("tagesgericht", _("Tagesgericht")),
        ("neu", _("Neu")),
        ("beliebt", _("Beliebt")),
        ("empfehlung", _("Empfehlung")),
    ]
    badge = models.CharField(max_length=20, blank=True, choices=BADGE_CHOICES)

    # Lebensmittel-Kennzeichnung (LMIV, R4): аллергены (коды из apps.catalog.food),
    # происхождение и список ингредиентов. Заполняется для еды; на витрине
    # показывается только при наличии.
    allergens = models.JSONField(default=list, blank=True)
    # E-2/LMZDV: kennzeichnungspflichtige Zusatzstoffe (коды из catalog.food.ADDITIVES).
    additives = models.JSONField(default=list, blank=True)
    # A4: диет-теги (vegan/vegetarisch/glutenfrei/…) — иконки на карточке + фильтр меню.
    # Коды из catalog.food.DIETS; на витрине показываются только при наличии.
    diets = models.JSONField(default=list, blank=True)
    # MEN-2: тип подачи (Gang) — коды из catalog.food.COURSES ("" = не задан).
    # Группирует блюда в «свободной сборке» меню и в PDF-Speisekarte.
    course = models.CharField(max_length=20, blank=True, default="")
    origin = models.CharField(max_length=120, blank=True)
    ingredients = models.TextField(blank=True)
    # Ф2 (per-language): переводы неосновных локалей для origin/ingredients (overlay —
    # база в плоском поле = LANGUAGE_CODE, переводы тут). Как name_i18n у Service/Combo.
    origin_i18n = models.JSONField(default=dict, blank=True)
    ingredients_i18n = models.JSONField(default=dict, blank=True)

    # M1 Boutique (Textilkennzeichnung EU 1007/2011, план mode-boutique-plan §3):
    # состав материала («95 % Baumwolle, 5 % Elasthan») — у одежды ОБЯЗАН стоять
    # на карточке до кнопки заказа (официальные названия волокон); care —
    # Pflegehinweise. Витрина показывает только при наличии; overlay-i18n как у
    # origin/ingredients (Ф2).
    material = models.CharField(max_length=255, blank=True)
    care = models.CharField(max_length=255, blank=True)
    material_i18n = models.JSONField(default=dict, blank=True)
    care_i18n = models.JSONField(default=dict, blank=True)
    # FB-34 D4: цифры о товаре плитками — строка «Wert | Erklärung» (как таблица размеров
    # категории); переводы — тем же оверлеем. `db_default` — строки старых контейнеров.
    facts = models.TextField(blank=True, default="", db_default="")
    facts_i18n = models.JSONField(default=dict, db_default={}, blank=True)
    # FB-34 D6: скидка от количества — [{"n": 4, "pct": 10}]; читать через `quantity_price.tiers`.
    quantity_discounts = models.JSONField(default=list, db_default=[], blank=True)

    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["is_active"], name="product_active_idx"),
            models.Index(fields=["category"], name="product_category_idx"),
            models.Index(fields=["sku"], name="product_sku_idx"),
        ]
        constraints = [
            # KAT-3: слаг уникален среди ЖИВЫХ записей с непустым слагом
            # (soft-delete освобождает адрес; пустые не конфликтуют).
            models.UniqueConstraint(
                fields=["slug"],
                condition=models.Q(deleted_at__isnull=True) & ~models.Q(slug=""),
                name="uniq_product_slug_alive",
            )
        ]

    def save(self, *args, **kwargs):
        """KAT-3: авто-слаг при пустом — единая точка (форма/импорт/демо/мастер
        идут через create/save). update_fields без slug не трогаем — targeted-write
        существующих вьюх не должен внезапно писать новую колонку."""
        if not self.slug:
            update_fields = kwargs.get("update_fields")
            if update_fields is None or "slug" in update_fields:
                from .slugs import unique_slug

                self.slug = unique_slug(
                    Product, self.get_i18n("name") or self.sku, exclude_pk=self.pk
                )
        super().save(*args, **kwargs)

    def get_absolute_url(self) -> str:
        """KAT-3: SEO-адрес товара. С категорией — /sortiment/<cat>/<slug>/,
        без — /sortiment/p/<slug>/; без слага — прежний uuid-роут (fail-safe)."""
        from django.urls import reverse

        if self.slug:
            if self.category_id:
                return reverse("storefront-product-seo", args=[self.category.slug, self.slug])
            return reverse("storefront-product-slug", args=[self.slug])
        return reverse("storefront-product", args=[self.pk])

    def __str__(self):
        return self.get_i18n("name") or self.sku or str(self.pk)

    @property
    def faq_list(self) -> list:
        """FB-33 M2b-2b: свои вопросы FAQ [{q, a}] (мусор → [], без краша)."""
        from apps.core import object_faq

        return object_faq.items(self, "product")

    def faq_localized(self, locale: str | None = None) -> list:
        """FB-33 M2b-2b: свои вопросы на языке витрины (перевод поэлементно, иначе база)."""
        from apps.core import object_faq

        return object_faq.localized(self, "product", locale)

    @property
    def badge_label(self) -> str:
        """Человекочитаемый бейдж («Tagesgericht») или '' если не задан. Ф3:
        переводимая метка (BADGE_LABELS, lazy) — на витрине в языке клиента."""
        return BADGE_LABELS.get(self.badge, "") if self.badge else ""

    @property
    def name_text(self) -> str:
        return self.get_i18n("name")

    @property
    def description_text(self) -> str:
        return self.get_i18n("description")

    def origin_localized(self, locale: str | None = None) -> str:
        """Ф2: Herkunft на локали (перевод из origin_i18n, иначе базовое origin)."""
        return self.get_overlay("origin", "origin_i18n", locale)

    def ingredients_localized(self, locale: str | None = None) -> str:
        """Ф2: Zutaten на локали (перевод из ingredients_i18n, иначе базовое ingredients)."""
        return self.get_overlay("ingredients", "ingredients_i18n", locale)

    def material_localized(self, locale: str | None = None) -> str:
        """M1: состав материала на локали (Textilkennzeichnung)."""
        return self.get_overlay("material", "material_i18n", locale)

    def care_localized(self, locale: str | None = None) -> str:
        """M1: Pflegehinweise на локали."""
        return self.get_overlay("care", "care_i18n", locale)

    def condition_note_localized(self, locale: str | None = None) -> str:
        """O-1: описание состояния («Karton geöffnet») на локали."""
        return self.get_overlay("condition_note", "condition_note_i18n", locale)

    @property
    def condition_label(self):
        """O-1: переводимая метка состояния; '' у новой ware (пустое значение)."""
        return dict(self.CONDITION_CHOICES).get(self.condition, "") if self.condition else ""

    @property
    def is_used(self) -> bool:
        """Товар, который НЕ является новым в смысле § 476 BGB (Gewährleistung
        darf auf 12 Monate verkürzt werden). Витрина по этому флагу пишет срок."""
        return self.condition in ("wie_neu", "gut")

    @property
    def savings(self) -> Decimal | None:
        """O-1: экономия против UVP («Sie sparen X €»). None, если UVP не задан
        или не выше цены — врать «скидкой» на равном/меньшем UVP нельзя (UWG)."""
        if self.list_price is None:
            return None
        diff = Decimal(str(self.list_price)) - Decimal(str(self.base_price))
        return diff if diff > 0 else None

    @property
    def savings_percent(self) -> int | None:
        """Округлённый процент экономии против UVP (для бейджа «−45 %»)."""
        saved = self.savings
        if saved is None or not self.list_price:
            return None
        return int((saved / Decimal(str(self.list_price)) * 100).quantize(Decimal("1")))

    @property
    def primary_image(self) -> dict | None:
        imgs = self.images or []
        for img in imgs:
            if img.get("is_primary"):
                return img
        return imgs[0] if imgs else None

    @property
    def active_variants(self):
        # KA-12 E10: списки (карточки витрины, «Sortiment») предзагружают варианты
        # одним запросом (`catalog.prefetch.prefetch_cards`) — тогда список; иначе
        # прежний queryset (вызывающие без предзагрузки могут уточнять его дальше).
        cached = self.__dict__.get("_pf_active_variants")
        if cached is not None:
            return cached
        return self.variants.filter(is_active=True)

    @property
    def has_variants(self) -> bool:
        cached = self.__dict__.get("_pf_active_variants")
        if cached is not None:
            return bool(cached)
        return self.active_variants.exists()

    @property
    def is_sold_out_today(self) -> bool:
        """KA-12 E3.4: владелец отметил «Heute ausverkauft» (на сегодня или дольше)."""
        if not self.sold_out_until:
            return False
        from django.utils import timezone

        return self.sold_out_until >= timezone.localdate()

    @property
    def is_sold_out(self) -> bool:
        """FB-34.27: отметка закрывает товар целиком — только там, где день не выбирают."""
        from apps.orders.preorder import day_is_chosen

        return self.is_sold_out_today and not day_is_chosen()

    def available_on(self, day) -> bool:
        """KA-12 GA-9: есть ли блюдо в этот день (Tageskarte). [] — каждый день; мусор в
        списке игнорируется (не делает блюдо недоступным навсегда)."""
        days = self._menu_days()
        return not days or day.weekday() in days

    def _menu_days(self) -> set:
        """Чистые дни Tageskarte: только int 0..6 (bool/строки из импорта — мусор)."""
        return {d for d in (self.available_weekdays or []) if type(d) is int and 0 <= d <= 6}

    @property
    def is_on_menu_today(self) -> bool:
        from django.utils import timezone

        return self.available_on(timezone.localdate())

    @property
    def weekdays_label(self) -> str:
        """«Mo · Mi» — подпись дней Tageskarte ("" — каждый день)."""
        from django.utils.dates import WEEKDAYS_ABBR

        days = sorted(self._menu_days())
        if not days or len(days) == 7:
            return ""
        return " · ".join(str(WEEKDAYS_ABBR[d]) for d in days)

    @property
    def in_stock(self) -> bool:
        """Доступен ли к заказу (R3). Untracked (null) → всегда True. С вариантами
        — есть ли хоть один доступный вариант."""
        if self.is_sold_out:
            return False
        if self.has_variants:
            return any(v.in_stock for v in self.active_variants)
        return self.stock_quantity is None or self.stock_quantity > 0

    @property
    def price_on_request(self) -> bool:
        """W4-6b: «Preis auf Anfrage» — товар «nur auf Anfrage» без положительной цены.

        Цена 0 означает «нет цены» ТОЛЬКО вместе с `primary_action="request"` (так его создают
        импорт с сайта клиента и мастер v4); обычный товар за 0 € остаётся «0,00 €».
        Варианты берутся из предзагрузки карточек, если она есть (без N+1)."""
        if self.primary_action != "request":
            return False
        if self.has_variants:
            return not any((v.price_value or 0) > 0 for v in self.active_variants)
        return not (self.base_price or 0) > 0

    @property
    def price_from(self):
        """Минимальная цена среди активных вариантов («ab X €») или base_price."""
        prices = [v.price_value for v in self.active_variants]
        return min(prices) if prices else self.base_price

    #: FB-34 D4: сколько плиток с цифрами показывает страница товара
    FACTS_MAX = 4

    @property
    def fact_tiles(self) -> list[dict]:
        """[{value, text}] из `facts` на языке витрины; строка без «|» — одно значение.

        Строк больше четырёх — среди них шкалы или совет дизайна «Berater» (`advisor.parts`):
        плитками остаются обычные строки."""
        tiles = []
        for line in (resolve_overlay(self.facts, self.facts_i18n) or "").splitlines():
            value, _sep, text = line.partition("|")
            if value.strip():
                tiles.append({"value": value.strip(), "text": text.strip()})
        if len(tiles) > self.FACTS_MAX:
            from . import advisor

            tiles = advisor.of(self)["plain"]
        return tiles[: self.FACTS_MAX]

    @property
    def quantity_offers(self) -> list[dict]:
        """FB-34 D6: ступени для страницы товара — [{label, price}]; у разных цен вариантов
        цены штуки нет: какая подойдёт, решает выбор."""
        from . import quantity_price
        from .pricing import grundpreis

        promo_price = getattr(self, "promo_price", None)  # навешивает `attach_promos`
        out = []
        for tier in quantity_price.tiers(self):
            price = quantity_price.reduced(self.base_price, tier)
            if promo_price is not None and price >= Decimal(str(promo_price)):
                continue  # идущая акция выгоднее — корзина посчитает её
            varied = self.has_variants
            out.append(
                {
                    "label": quantity_price.label(tier),
                    "price": None if varied else price,
                    # цена за кг/л от сниженной цены — как у акции (PAngV)
                    "grundpreis": None
                    if varied
                    else grundpreis(price, self.unit, self.content_amount),
                }
            )
        return out

    @property
    def price_varies(self) -> bool:
        """Цены активных вариантов разные — тогда у цены стоит «ab», у одинаковых его нет."""
        return len({v.price_value for v in self.active_variants}) > 1

    @property
    def card_colors(self) -> list[dict]:
        """FB-34 D2: цвета вариантов для кружков на карточке — [{name, hex}] без повторов.

        Только цвета из словаря `option_styles` (угадывать нельзя); варианты — из предзагрузки."""
        from .option_styles import color_hex

        out, seen = [], set()
        for v in self.active_variants:
            hexa, key = color_hex(v.color), (v.color or "").strip().lower()
            if hexa and key not in seen:
                seen.add(key)
                out.append({"name": v.color_localized, "hex": hexa})
        return out

    @property
    def card_sizes(self) -> str:
        """FB-34 (дизайн «Lookbook»): размеры вариантов для карточки — «XS–XL»; один — сам по себе.

        Порядок — владельца (`ProductVariant.sort_order`), варианты — из предзагрузки."""
        sizes = list(dict.fromkeys(v.size_localized for v in self.active_variants if v.size))
        return sizes[0] if len(sizes) == 1 else f"{sizes[0]}–{sizes[-1]}" if sizes else ""

    @property
    def stock_value(self):
        """T5: Bestandswert (Bestand × EK) товара без вариантов, или None
        (не учитывается / EK не задан). Вариантные товары считают Wert на вариантах."""
        if self.stock_quantity is None or self.cost_price is None:
            return None
        return self.cost_price * self.stock_quantity

    @property
    def margin_pct(self):
        """T5: Marge % = (VK − EK)/VK по base_price. None если нет EK или VK ≤ 0."""
        from .pricing import margin_pct

        return margin_pct(self.base_price, self.cost_price)

    def effective_reorder_point(self, global_threshold):
        """T5: Meldebestand артикула (reorder_point) или глобальный порог кабинета."""
        return self.reorder_point if self.reorder_point is not None else global_threshold

    @property
    def grundpreis(self):
        """PAngV (value, ref) или None — для товара без вариантов; от цены, что показана: с
        навешенной акцией (`attach_promos`) — от цены акции."""
        from .pricing import grundpreis

        promo = getattr(self, "promo_price", None)
        return grundpreis(
            self.base_price if promo is None else promo, self.unit, self.content_amount
        )

    @property
    def modifier_groups_active(self):
        """Активные группы модификаторов (Gastro-Extras, A4) с активными опциями."""
        cached = self.__dict__.get("_pf_modifier_groups")  # KA-12 E10: предзагрузка списка
        if cached is not None:
            return cached
        return self.modifier_groups.filter(is_active=True)

    @property
    def has_modifiers(self) -> bool:
        return any(g.active_options for g in self.modifier_groups_active)

    @property
    def allergen_labels(self) -> list[str]:
        """Подписи аллергенов (DE) для витрины — из кодов self.allergens."""
        from .food import allergen_labels

        return allergen_labels(self.allergens)

    @property
    def additive_labels(self) -> list[str]:
        """Подписи Zusatzstoffe (DE) для витрины — из кодов self.additives."""
        from .food import additive_labels

        return additive_labels(self.additives)

    @property
    def diet_badges(self) -> list[dict]:
        """A4: диет-теги [{code, label, icon}] для витрины — из кодов self.diets."""
        from .food import diet_badges

        return diet_badges(self.diets)

    @property
    def allergen_letters_str(self) -> str:
        """MEN-24a: буквенная сноска аллергенов («acg») — та же схема, что в
        PDF-Speisekarte; для компактных прайс-строк витрины."""
        from .food import allergen_letter_str

        return allergen_letter_str(self.allergens)

    @property
    def additive_numbers_str(self) -> str:
        """KA-12 WR-2 (E3.12): номера Zusatzstoffe («2,4») — тот же источник, что у
        PDF-Speisekarte (`food.additive_number_str`): номер у блюда = номер в легенде."""
        from .food import additive_number_str

        return additive_number_str(self.additives)


class ProductVariant(TimestampedModel):
    """Вариант товара (R1): чай 100/250 г, размер одежды, фасовка.

    Один уровень (label) — мульти-измерения (цвет×размер) в v1 не делаем. Цена
    пустая → берётся Product.base_price. stock_quantity — на варианте (atomic-
    списание при заказе — R3). label уникален в пределах товара.
    """

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="variants")
    label = models.CharField(max_length=100)  # «100 g», «M», «6er-Pack», «S · Blau»
    # M4-A (план m4a-variant-axes-plan-2026-07-31): ОСИ варианта. Добавлены РЯДОМ
    # с label, а не вместо него: на label держатся склад-леджер, позиции заказа,
    # PDF, фид и CSV-импорт (match по (product,label)) — замена ключа переписала бы
    # пять подсистем. Обе оси пусты = поведение ровно как раньше.
    size = models.CharField(max_length=40, blank=True)  # «S», «38», «100 g»
    color = models.CharField(max_length=40, blank=True)  # «Blau», «Anthrazit»
    # I18N-10: переводы МЕТОК для показа на витрине (overlay-семантика L3: база —
    # в плоском поле, переводы неосновных локалей — здесь). Плоские поля остаются
    # ключами учёта: склад-леджер, позиции заказа, CSV-импорт (match по label /
    # (size,color)) и оси фасета читают ИХ, поэтому перевод не рвёт подсистемы.
    label_i18n = models.JSONField(default=dict, blank=True)
    size_i18n = models.JSONField(default=dict, blank=True)
    color_i18n = models.JSONField(default=dict, blank=True)
    # Фото варианта (FileRef-конверт как Product.images): при выборе подменяет
    # главное фото на витрине; галерея товара не трогается.
    images = models.JSONField(default=list, blank=True)
    sku = models.CharField(max_length=100, blank=True)
    gtin = models.CharField(max_length=14, blank=True)  # A1: EAN/GTIN варианта
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    # PAngV (R2): контент варианта для Grundpreis (чай 100 г vs 250 г); пусто →
    # берётся Product.content_amount. Единица (unit) — на товаре.
    content_amount = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    # SHP-1b: вес варианта для отправки (XL тяжелее S); пусто = вес товара
    shipping_weight_g = models.PositiveIntegerField(null=True, blank=True)
    stock_quantity = models.IntegerField(null=True, blank=True)
    # T5 (R2/R4): Einkaufspreis (Fallback → Product.cost_price) + Meldebestand/
    # Sollbestand des Varianten-Bestands.
    cost_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    reorder_point = models.IntegerField(null=True, blank=True)
    reorder_target = models.IntegerField(null=True, blank=True)
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "created_at"]
        constraints = [
            models.UniqueConstraint(fields=["product", "label"], name="variant_product_label_uniq"),
        ]

    def __str__(self):
        return f"{self.product} · {self.label}"

    def axis_label(self) -> str:
        """Подпись из осей («S · Blau»); пусто, если ни одна ось не задана."""
        return " · ".join(p for p in (self.size, self.color) if p)

    # I18N-10: показ на языке посетителя. Учёт (склад/заказ/импорт/фасет) читает
    # ПЛОСКИЕ поля — эти свойства только для рендера витрины.
    @property
    def label_localized(self) -> str:
        """Метка на языке посетителя.

        Порядок: свой перевод метки → сборка из ПЕРЕВЕДЁННЫХ осей → плоский label.
        Второй шаг важен для одежды: метка «S · Blau» производна от осей (save()
        собирает её), отдельного перевода у неё нет — иначе на любой локали
        оставалось бы немецкое «Blau».
        """
        own = resolve_overlay(self.label, self.label_i18n)
        if own != self.label:
            return own
        if self.label and self.label != self.axis_label():
            # FB-24: метка с осями опций магазина («S · Blau · Leinen») — собираем из
            # переведённых значений ВСЕХ осей, иначе свои оси выпадали бы из подписи.
            from_options = self.options_label_localized()
            if from_options:
                return from_options
        from_axes = self.axis_label_localized
        if from_axes and from_axes != self.axis_label():
            return from_axes
        return self.label or ""

    @property
    def size_localized(self) -> str:
        return resolve_overlay(self.size, self.size_i18n)

    @property
    def color_localized(self) -> str:
        return resolve_overlay(self.color, self.color_i18n)

    def options_label_localized(self) -> str:
        """Подпись из переведённых осей товара (размер, цвет и опции магазина) в порядке
        осей товара — ровно так, как генератор собирал плоскую метку. Пусто, если у
        варианта нет значений опций магазина (тогда работает прежняя логика)."""
        links = {
            link.option_type.code: (link.value.value, link.value.value_localized)
            for link in self.option_links.all()
        }
        if not links:
            return ""
        values = {
            "size": (self.size or "", self.size_localized),
            "color": (self.color or "", self.color_localized),
            **links,
        }
        from apps.catalog import option_types

        codes = option_types.clean_axes(
            getattr(self.product, "option_axes", None) or [], set(values)
        ) or [*option_types.FIELD_BACKED, *links]
        base = " · ".join(values[c][0] for c in codes if values.get(c, ("", ""))[0])
        if base != self.label:
            return ""  # метку правили руками — она важнее сборки
        return " · ".join(values[c][1] for c in codes if values.get(c, ("", ""))[0])

    @property
    def axis_label_localized(self) -> str:
        """Подпись из ПЕРЕВЕДЁННЫХ осей — для показа рядом с фото/в списке."""
        return " · ".join(p for p in (self.size_localized, self.color_localized) if p)

    def save(self, *args, **kwargs):
        """label — производный ключ: заполняем из осей ТОЛЬКО когда он пуст.
        Ручной label и старые варианты остаются как есть (их держат заказы/склад)."""
        if not (self.label or "").strip():
            self.label = self.axis_label()
        super().save(*args, **kwargs)

    @property
    def primary_image(self) -> dict | None:
        imgs = self.images or []
        for img in imgs:
            if img.get("is_primary"):
                return img
        return imgs[0] if imgs else None

    @property
    def image_url(self) -> str:
        """URL фото варианта ('' если нет) — подмена главного фото на витрине."""
        img = self.primary_image
        return img.get("url", "") if img else ""

    @property
    def price_value(self):
        """Цена варианта: своя или фолбэк на base_price товара."""
        return self.price if self.price is not None else self.product.base_price

    @property
    def cost_value(self):
        """T5: Einkaufspreis варианта — свой или фолбэк на Product.cost_price."""
        return self.cost_price if self.cost_price is not None else self.product.cost_price

    @property
    def stock_value(self):
        """T5: Bestandswert варианта (Bestand × EK) или None."""
        cost = self.cost_value
        if self.stock_quantity is None or cost is None:
            return None
        return cost * self.stock_quantity

    @property
    def margin_pct(self):
        """T5: Marge % = (VK − EK)/VK по price_value/cost_value. None если нет EK/VK≤0."""
        from .pricing import margin_pct

        return margin_pct(self.price_value, self.cost_value)

    def effective_reorder_point(self, global_threshold):
        """T5: Meldebestand варианта или глобальный порог кабинета."""
        return self.reorder_point if self.reorder_point is not None else global_threshold

    @property
    def in_stock(self) -> bool:
        if self.product.is_sold_out:  # KA-12 E3.4: «Heute ausverkauft» у товара
            return False
        return self.stock_quantity is None or self.stock_quantity > 0

    @property
    def grundpreis(self):
        """PAngV (value, ref) или None: своя content_amount или товара; unit товара."""
        from .pricing import grundpreis

        content = (
            self.content_amount if self.content_amount is not None else self.product.content_amount
        )
        return grundpreis(self.shown_price, self.product.unit, content)

    @property
    def shown_price(self):
        """Цена для покупателя: у варианта без своей цены — акция товара, если витрина её
        навесила (`product.promo`); считает та же функция, что у корзины."""
        promo = getattr(self.product, "promo", None)
        if promo is None:
            return self.price_value
        from apps.promotions.price_layer import promo_line_price

        paid = promo_line_price(promo, self.product, self)
        return self.price_value if paid is None else paid


class OptionType(TimestampedModel):
    """FB-24: тип опции МАГАЗИНА («Material», «Geschmack», свой «Stoffart»).

    `standard` — код из реестра `catalog.option_types.STANDARD` (сопоставлен с фильтрами
    портала и атрибутами Google) или пусто — свой тип владельца. Значения `size`/`color`
    стандартных «Größe»/«Farbe» живут в полях варианта, здесь хранится только их порядок,
    подпись и вид выбора."""

    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=60, blank=True)
    name_i18n = models.JSONField(default=dict, blank=True)
    standard = models.CharField(max_length=20, blank=True)
    # вид выбора на витрине (реестр option_styles.VARIANT_STYLES); пусто = как у товара
    display = models.CharField(max_length=12, blank=True)
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        from apps.catalog.option_types import type_label

        return type_label(self)


class OptionValue(TimestampedModel):
    """FB-24: значение типа опции («Baumwolle», «Leinen»). `value` — ключ учёта (базовый
    язык), перевод — только для показа (инвариант I18N-10)."""

    option_type = models.ForeignKey(OptionType, on_delete=models.CASCADE, related_name="values")
    value = models.CharField(max_length=60)
    value_i18n = models.JSONField(default=dict, blank=True)
    hex = models.CharField(max_length=7, blank=True)
    sort_order = models.IntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]
        constraints = [
            models.UniqueConstraint(fields=["option_type", "value"], name="option_value_uniq"),
        ]

    def __str__(self):
        return self.value

    @property
    def value_localized(self) -> str:
        return resolve_overlay(self.value, self.value_i18n)


class VariantOption(models.Model):
    """FB-24: значение типа опции у варианта (кроме размера/цвета — они в полях варианта).
    Один тип — одно значение на вариант."""

    variant = models.ForeignKey(
        ProductVariant, on_delete=models.CASCADE, related_name="option_links"
    )
    option_type = models.ForeignKey(OptionType, on_delete=models.CASCADE, related_name="+")
    value = models.ForeignKey(OptionValue, on_delete=models.CASCADE, related_name="links")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["variant", "option_type"], name="variant_option_uniq"),
        ]

    def __str__(self):
        return f"{self.variant_id}: {self.value_id}"


class ModifierGroup(TimestampedModel):
    """Группа модификаторов блюда (A4 Gastro): «Größe», «Beilage», «Extras».

    Привязана к товару (блюду). min_select/max_select задают правило выбора:
    min>=1 — обязательная; max==1 — одиночный выбор (radio); max>1 — до N
    (checkbox); max==0 — без верхнего предела. Валидируется на витрине при заказе
    (A4b). Цена опций — надбавка к цене позиции.
    """

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="modifier_groups")
    name = models.CharField(max_length=100)  # «Größe», «Extras»
    # I18N-10: перевод названия группы для витрины (база — в плоском `name`).
    name_i18n = models.JSONField(default=dict, blank=True)
    # Вид выбора на витрине (реестр option_styles.MODIFIER_STYLES). Per-группа,
    # потому что «Größe» и «Beilage» просят разного; "" = как раньше.
    display_style = models.CharField(max_length=12, blank=True, default="")
    min_select = models.PositiveIntegerField(default=0)
    max_select = models.PositiveIntegerField(default=1)  # 0 = без предела
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "created_at"]

    def __str__(self):
        return f"{self.product} · {self.name}"

    @property
    def name_localized(self) -> str:
        """I18N-10: название группы на языке посетителя (показ, не учёт)."""
        return resolve_overlay(self.name, self.name_i18n)

    @property
    def active_options(self):
        cached = self.__dict__.get("_pf_active_options")  # KA-12 E10: предзагрузка списка
        if cached is not None:
            return list(cached)
        return list(self.options.filter(is_active=True))

    @property
    def is_required(self) -> bool:
        return self.min_select >= 1

    @property
    def is_multi(self) -> bool:
        """Множественный выбор (checkbox) против одиночного (radio)."""
        return self.max_select != 1


class ModifierOption(TimestampedModel):
    """Опция группы модификаторов: «Pommes (+2,50)», «Groß (+1,00)».

    price_delta — надбавка к цене позиции (Decimal евро, как остальной каталог);
    0 = без надбавки. Снимок (label + delta) уходит в заказ при оформлении (A4b).
    """

    group = models.ForeignKey(ModifierGroup, on_delete=models.CASCADE, related_name="options")
    label = models.CharField(max_length=100)
    # I18N-10: перевод метки опции. В ЗАКАЗ уходит снимок плоского `label`
    # (что заказано — то и зафиксировано), переводится только показ на витрине.
    label_i18n = models.JSONField(default=dict, blank=True)
    # Фидбэк 2026-08-04: артикул опции — справочный (у опций нет складского
    # остатка); печатается в заказе/документах рядом с меткой.
    sku = models.CharField(max_length=100, blank=True)
    # Фото опции (FileRef-конверт, как у core.Extra.image). Пусто = без фото —
    # прежний текстовый вид. Нужно для видов «плитки»/«список с фото».
    image = models.JSONField(default=dict, blank=True)
    price_delta = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "created_at"]

    def __str__(self):
        return f"{self.label} (+{self.price_delta})"

    @property
    def label_localized(self) -> str:
        """I18N-10: метка опции на языке посетителя (в заказ уходит плоская)."""
        return resolve_overlay(self.label, self.label_i18n)

    @property
    def image_url(self) -> str:
        """URL фото опции ('' если нет) — как у core.Extra."""
        img = self.image if isinstance(self.image, dict) else {}
        return img.get("url", "")


class Combo(I18nMixin, SoftDeleteMixin, OwnStructureMixin):
    """Комбо-набор (A4 Gastro): несколько позиций по фикс-цене (Menü/Deal).

    Состав — группы выбора (ComboGroup): фиксированная позиция = группа с одной
    опцией; выбор = группа с несколькими («выбери напиток/гарнир»). Итоговая
    цена = price + Σ надбавок выбранных опций (ComboOption.price_delta).
    """

    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    # L3 (Волна L): переводы имени/описания на НЕОСНОВНЫЕ локали (оверлей
    # {locale: str}). Базовая локаль — в плоских name/description (source of
    # truth, без дрейфа) — как у booking.Service/stays.StayUnit.
    name_i18n = models.JSONField(default=dict, blank=True)
    description_i18n = models.JSONField(default=dict, blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default="EUR")
    # VAT-2 (2026-08-26): своя ставка НДС набора. Без неё позиция заказа с комбо
    # всегда уезжала в документ по 19 %, хотя меню-сет гастро — это еда по 7 %.
    # Дефолт 19: угадывать ставку за владельца по типу бизнеса нельзя, поэтому в
    # форме стоит подсказка «Speisen meist 7 %».
    vat_rate = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal("19.00"))
    # MEN-2 (волна Menü-Sets): галерея набора — FileRef-конверты, как Product.images.
    images = models.JSONField(default=list, blank=True)
    # Привязка к направлению (категории): блок «Menü-Pakete» на лендинге DS-7 и
    # пул блюд режима «свободная сборка». SET_NULL — набор переживает категорию.
    category = models.ForeignKey(
        Category, on_delete=models.SET_NULL, null=True, blank=True, related_name="combos"
    )
    # Кейтеринг: цена «pro Person» — qty в корзине трактуется как число персон.
    price_per_person = models.BooleanField(default=False)
    # Минимальный заказ в персонах (0 = без минимума); показывается в карточке,
    # детали и агрегаторе, валидируется на сервере (combo_add/checkout).
    min_persons = models.PositiveSmallIntegerField(default=0)
    # Поводы («Hochzeit», «Firmenfeier»…): свободные строки владельца — один
    # словарь с формой заявки AF-1 (site_config["anfrage"]["event_types"]).
    event_types = models.JSONField(default=list, blank=True)
    # Режим «свободная сборка»: состав = все активные блюда category по Gang'ам,
    # группы игнорируются, цены à la carte (Product.base_price). Витрина — MEN-4.
    free_pool = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    sort_order = models.IntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "created_at"]

    def __str__(self):
        return self.name

    @property
    def primary_image_url(self) -> str:
        """URL главного фото галереи ('' если фото нет) — карточки/адаптер."""
        imgs = self.images if isinstance(self.images, list) else []
        for img in imgs:
            if isinstance(img, dict) and img.get("is_primary") and img.get("url"):
                return img["url"]
        for img in imgs:
            if isinstance(img, dict) and img.get("url"):
                return img["url"]
        return ""

    def name_localized(self, locale: str | None = None) -> str:
        """L3: имя комбо на локали (перевод из name_i18n, иначе базовое name)."""
        return self.get_overlay("name", "name_i18n", locale)

    def description_localized(self, locale: str | None = None) -> str:
        """L3: описание комбо на локали (перевод из description_i18n, иначе базовое)."""
        return self.get_overlay("description", "description_i18n", locale)

    @property
    def groups_active(self):
        return [g for g in self.groups.all() if g.is_active]


class ComboGroup(I18nMixin, TimestampedModel):
    """Группа выбора внутри комбо: «Getränk» (выбери 1), «Hauptgericht» (фикс)."""

    combo = models.ForeignKey(Combo, on_delete=models.CASCADE, related_name="groups")
    label = models.CharField(max_length=100)
    label_i18n = models.JSONField(default=dict, blank=True)  # I18N-12: заголовок шага
    # MEN-2: «Im Set enthalten» — фикс-состав (режим 1): опции рендерятся
    # плитками без выбора и в валидации/цене НЕ участвуют (их стоимость уже
    # заложена в Combo.price). Гость их не отправляет.
    included = models.BooleanField(default=False)
    min_select = models.PositiveSmallIntegerField(default=1)
    max_select = models.PositiveSmallIntegerField(default=1)
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "created_at"]

    def __str__(self):
        return self.label

    def label_localized(self, locale: str | None = None) -> str:
        """I18N-12: заголовок шага конфигуратора набора на локали."""
        return self.get_overlay("label", "label_i18n", locale)

    @property
    def is_required(self) -> bool:
        return self.min_select >= 1

    @property
    def is_multi(self) -> bool:
        return self.max_select != 1

    @property
    def options_active(self):
        return [
            o for o in self.options.all() if o.is_active and o.product_id and o.product.is_active
        ]


class ComboOption(TimestampedModel):
    """Опция группы комбо: товар-выбор + опц. надбавка («Groß +1,00»)."""

    group = models.ForeignKey(ComboGroup, on_delete=models.CASCADE, related_name="options")
    # SET_NULL: комбо переживает удаление товара (мёртвая опция отфильтровывается).
    product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    price_delta = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sort_order", "created_at"]

    def __str__(self):
        return f"{self.product} (+{self.price_delta})"


class ProductReview(TimestampedModel):
    """A1/A2: отзыв о товаре (TENANT-схема). Оставлять может только верифицированный
    покупатель — проверка наличия заказа с этим товаром по email (apps.catalog.reviews).
    Один отзыв на (товар, email); повторная отправка обновляет. Владелец может скрыть
    (is_published=False) — лёгкая модерация. Агрегат avg/count — apps.catalog.reviews.
    """

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="reviews")
    rating = models.PositiveSmallIntegerField()  # 1..5 (валидируется во вьюхе)
    author_name = models.CharField(max_length=120)
    email = models.EmailField()
    comment = models.TextField(blank=True)
    is_published = models.BooleanField(default=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["product", "email"], name="product_review_product_email_uniq"
            ),
        ]
        indexes = [
            models.Index(fields=["product", "is_published"], name="product_review_pub_idx"),
        ]

    def __str__(self):
        return f"{self.product_id}: {self.rating}★ ({self.author_name})"

    @property
    def stars(self) -> str:
        return "★" * self.rating + "☆" * (5 - self.rating)


class PriceLog(TimestampedModel):
    """§11 PAngV (M1 Boutique, план mode-boutique-plan-2026-07-30): append-only
    журнал цен товара/варианта. Пишется сигналом при ИЗМЕНЕНИИ цены (первая
    запись — при создании); 30-дневный минимум питает строку «Niedrigster
    Preis der letzten 30 Tage» у зачёркнутой Sale-цены (без данных — честно
    молчим). Не редактируется и не чистится (лог)."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="price_logs")
    variant = models.ForeignKey(
        ProductVariant,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="price_logs",
    )
    price = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["product", "created_at"], name="pricelog_product_idx"),
        ]

    def __str__(self):
        return f"{self.product_id}: {self.price} ({self.created_at:%Y-%m-%d})"


class ProductWaitlist(TimestampedModel):
    """M2 Boutique (план mode-boutique-plan-2026-07-30): лист ожидания товара/
    размера («Größe M ausverkauft → benachrichtigen»). Уведомление уходит при
    приёмке склада (inventory.apply_manual_movement, change>0, on_commit);
    notified=True защищает от повторов, уникальность — на ЖИВУЮ подписку."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="waitlist_entries")
    variant = models.ForeignKey(
        ProductVariant,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="waitlist_entries",
    )
    email = models.EmailField()
    notified = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["product", "variant", "email"],
                condition=models.Q(notified=False),
                name="uniq_product_waitlist_pending",
            )
        ]

    def __str__(self):
        return f"{self.product_id}/{self.variant_id or '-'}: {self.email}"
