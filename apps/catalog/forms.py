"""Формы каталога. i18n-поля (name/description) редактируются отдельными
полями de/en и собираются в JSONField.
"""

from decimal import Decimal

from django import forms
from django.db import transaction
from django.utils.dates import WEEKDAYS_ABBR
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from apps.core import card_forms
from apps.core.archetypes import FOOD_BUSINESS_TYPES
from apps.core.form_fields import MoneyField, SharedFieldsMixin
from apps.core.i18n_input import DynamicI18nFormMixin, OverlayI18nFormMixin
from apps.orders.inscription import MAX_LENGTH as INSCRIPTION_LENGTH
from apps.orders.preorder import MAX_AHEAD_DAYS, MAX_LEAD_DAYS

from . import advisor, quantity_price
from .food import ADDITIVES, ALLERGENS, COURSES, DIETS
from .models import Category, Product
from .option_styles import VARIANT_STYLES

#: FB-34 D4: длина строки плитки «Zahlen zum Produkt».
FACT_LINE_MAX = 120


class CategoryForm(OverlayI18nFormMixin, DynamicI18nFormMixin, forms.ModelForm):
    overlay_i18n_fields = ("size_table",)  # E9.10
    # L3d.5: база (de) статическая, поля прочих локалей — динамически по
    # active_locales тенанта (без тенанта — весь реестр, паритет).
    name_de = forms.CharField(label=_("Name (DE)"), max_length=200)
    description_de = forms.CharField(
        label=_("Description (DE)"),
        widget=forms.Textarea(attrs={"rows": 3, "data-rte": "text"}),
        required=False,
    )
    i18n_fields = (
        ("name", {"label": _("Name"), "max_length": 200}),
        ("description", {"label": _("Beschreibung"), "textarea": True, "rich": True}),
    )

    # FB-31.7 B1b-2: шаблон страницы категории — строками «Seitenaufbau» (ссылка в форме);
    # поле `Category.page_style` остаётся в модели до B3 (старые коды читаются под строками).
    # STU-12j (F9): форма карточек ТОВАРОВ этой категории (реестр core.card_forms;
    # "" = как на сайте). Слой между товаром и сайтом.
    card_style = forms.ChoiceField(label=_("Kartenform"), required=False)

    class Meta:
        model = Category
        fields = [
            "parent",
            "slug",
            "card_style",
            "city_category",
            "hide_in_city",
            "hide_in_google",
            "icon",
            "sort_order",
            "is_active",
            "size_table",
        ]
        labels = {
            "size_table": _("Größentabelle"),
            # I18N-13: иначе Django печатает «Parent»/«Sort order» на всех языках.
            "parent": _("Übergeordnete Kategorie"),
            "slug": _("Slug"),
            "icon": _("Symbol"),
            "sort_order": _("Sortierung"),
            "is_active": _("Active"),
            "hide_in_city": _("Nicht im Stadtkatalog zeigen"),
            "hide_in_google": _("Nicht an Google senden"),
        }
        help_texts = {
            "size_table": _(
                "Optional (Mode/Schuhe): eine Zeile pro Größe, Spalten mit „|“ — "
                "erste Zeile = Überschriften. Beispiel: „Größe | Brust (cm)“."
            )
        }
        widgets = {"size_table": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["slug"].required = False
        self.fields["slug"].help_text = _("Leave blank to generate from the German name.")
        self.fields["parent"].required = False
        from apps.core import card_forms as _cf

        self.fields["card_style"].choices = [
            (key, label if key else _("Wie auf der Website"))
            for key, label, _hint in _cf.forms_for(_cf.PRODUCT)
        ]
        self.fields["card_style"].help_text = _(
            "Gilt für die Produkte dieser Kategorie. Eigene Wahl am Produkt gewinnt."
        )
        # T-8.13b: сопоставление со справочником каталога города. Пусто = автоматически
        # (родитель → название); подпись показывает, что выйдет без своего выбора.
        from apps.catalog import city
        from apps.core import city_categories as cc

        auto = city.auto_for(self.instance) if self.instance.pk else ""
        auto_label = cc.label(auto) if auto else _("ohne Zuordnung")
        self.fields["city_category"] = forms.ChoiceField(
            label=_("Kategorie im Stadtkatalog"),
            required=False,
            choices=[
                ("", _("Automatisch: %(cat)s") % {"cat": auto_label}),
                *cc.grouped_choices(
                    getattr(tenant, "business_type", None) if tenant else None,
                    keep=self.instance.city_category or "",
                ),
            ],
            help_text=_(
                "Unter dieser Rubrik erscheinen Angebote mit Produkten dieser Kategorie "
                "im Stadtportal. Ihre eigene Navigation bleibt unverändert."
            ),
        )
        self.init_i18n_fields(tenant)  # L3d.5: динамика + initial всех локалей
        self.init_overlay_i18n(tenant)  # E9.10: перевод размерной таблицы

        qs = Category.objects.all()
        if self.instance and self.instance.pk:
            # нельзя выбрать родителем саму категорию или её потомка (цикл)
            qs = qs.exclude(pk__in=self._descendant_ids(self.instance))
        self.fields["parent"].queryset = qs

    @staticmethod
    def _descendant_ids(category) -> list:
        """id самой категории + всех её потомков (обход вниз по parent)."""
        ids = [category.pk]
        stack = list(Category.objects.filter(parent=category))
        while stack:
            node = stack.pop()
            ids.append(node.pk)
            stack.extend(Category.objects.filter(parent=node))
        return ids

    def clean_parent(self):
        parent = self.cleaned_data.get("parent")
        if parent and self.instance.pk:
            if parent.pk == self.instance.pk:
                raise forms.ValidationError(_("A category cannot be its own parent."))
            if parent.pk in self._descendant_ids(self.instance):
                raise forms.ValidationError(_("Cannot move a category under its own descendant."))
        return parent

    def _unique_slug(self, base: str) -> str:
        """KAT-6: общая утилита slugs.unique_slug (сидер и товары — тот же код)."""
        from apps.catalog.slugs import unique_slug

        return unique_slug(
            Category, base, exclude_pk=self.instance.pk if self.instance.pk else None
        )

    def clean(self):
        cleaned = super().clean()
        raw_slug = (cleaned.get("slug") or "").strip()
        if raw_slug:
            # slug задан явно — не подменяем, но проверяем уникальность
            qs = Category.objects.filter(slug=raw_slug)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                self.add_error("slug", _("This slug is already in use."))
            cleaned["slug"] = raw_slug
        else:
            base = slugify(cleaned.get("name_de") or "") or "category"
            cleaned["slug"] = self._unique_slug(base)
        return cleaned

    def save(self, commit=True):
        category = super().save(commit=False)
        category.name = self.collect_i18n("name")
        category.description = self.collect_i18n("description")
        category.slug = self.cleaned_data["slug"]
        old_slug = (
            Category.objects.filter(pk=category.pk).values_list("slug", flat=True).first()
            if category.pk
            else None
        )
        if commit:
            from .images import fresh_photos

            with transaction.atomic():
                fresh_photos(category)  # 33e3: `save` пишет все столбцы, фото — из свежей строки
                category.save()
            if old_slug and old_slug != category.slug:
                move_category_blocks(old_slug, category.slug)
        return category


def move_category_blocks(old_slug: str, new_slug: str | None) -> bool:
    """FB-27 R7: своя схема категории (блоки хоста ``catalog:<slug>``) переезжает вместе
    с адресом; удалённая категория хост освобождает. Адрес, который хостом быть не может
    (длиннее 60 знаков), схему не уносит — она убирается."""
    # FB-29.2c: места показа баннеров («Wo zeigen») переезжают вместе с адресом.
    from apps.core import banners, content_pages
    from apps.core.page_axes_objects import touched_q
    from apps.tenants import siteconfig

    banners.rename_place(f"category:{old_slug}", f"category:{new_slug}" if new_slug else "")
    if new_slug and not siteconfig.category_host(new_slug):
        new_slug = None
    if new_slug and Category.objects.filter(touched_q(), slug=new_slug).exists():
        # FB-33 M6b2 (§5.5, §4.4 №1): своя структура едет со строкой категории; старый хост
        # помеченной категории — мёртвые данные: за слагом не едет (новых старых хостов нет)
        # и снимается (новая категория со старым слагом его не подхватит, A-12)
        return _drop_dead_category_host(old_slug, new_slug)
    return content_pages.move_page_blocks(old_slug, new_slug, prefix="catalog:")


def _drop_dead_category_host(old_slug: str, new_slug: str) -> bool:
    """Смена слага категории с `v`: SEO страницы едет за адресом (как у `move_page_blocks`),
    мёртвый хост `catalog:<старый>` и его переводы снимаются. Одна запись под блокировкой.

    Ревью DR-M7: пока у категории `src == "migrate"`, старый хост — источник
    `migrate_object_structures --undo`: его не снимаем (за слагом он не едет и не читается —
    объект с `v` старое хранилище не видит)."""
    import copy
    import logging

    from django.db import connection

    from apps.core import content_pages
    from apps.tenants import siteconfig
    from apps.tenants.models import Tenant

    tenant = getattr(connection, "tenant", None)
    if tenant is None or not getattr(tenant, "pk", None) or not old_slug:
        return False
    src = f"{siteconfig.CATEGORY_HOST_PREFIX}{old_slug}"
    dst = f"{siteconfig.CATEGORY_HOST_PREFIX}{new_slug}"
    structure = Category.objects.filter(slug=new_slug).values_list("structure", flat=True).first()
    keep = isinstance(structure, dict) and structure.get("src") == "migrate"
    dropped = 0
    with transaction.atomic():
        fresh = Tenant.objects.select_for_update().filter(pk=tenant.pk).first()
        if fresh is None:
            return False
        config = copy.deepcopy(fresh.site_config or {})
        changed = content_pages._move_seo(config, src, dst)
        nodes = [] if keep else [config, *content_pages._i18n_nodes(config)]
        for node in nodes:
            pb = node.get("page_blocks")
            if isinstance(pb, dict) and src in pb:
                pb.pop(src)
                dropped += 1
        if not (changed or dropped):
            return False
        fresh.site_config = config
        fresh.save(update_fields=["site_config"])
        tenant.site_config = config
    logging.getLogger(__name__).info(
        "move_category_blocks: dead category host dropped in %d node(s)%s",
        dropped,
        " (kept: migrate source)" if keep else "",
    )
    return True


class ProductForm(SharedFieldsMixin, OverlayI18nFormMixin, DynamicI18nFormMixin, forms.ModelForm):
    overlay_i18n_fields = ("material", "care", "condition_note", "facts")  # E9.10
    SHARED_FIELDS = ("stock_quantity",)  # FB-33 33h2: остаток пишут ещё продажи и склад
    # SR-2 (фидбэк владельца 2026-08-24): «если нет категории — добавить прямо
    # с карточки товара». Не модельное поле: создаётся при Save и назначается.
    new_category = forms.CharField(
        required=False,
        max_length=120,
        label=_("New category"),
        help_text=_("Wird beim Speichern angelegt und diesem Produkt zugewiesen."),
    )
    # L3d.5: см. CategoryForm — динамические per-locale поля.
    name_de = forms.CharField(label=_("Name (DE)"), max_length=200)
    description_de = forms.CharField(
        label=_("Description (DE)"),
        widget=forms.Textarea(attrs={"rows": 3, "data-rte": "text"}),
        required=False,
    )
    i18n_fields = (
        ("name", {"label": _("Name"), "max_length": 200}),
        ("description", {"label": _("Beschreibung"), "textarea": True, "rich": True}),
    )
    # Lebensmittel-Kennzeichnung (LMIV, R4): аллергены чекбоксами (JSONField на модели).
    allergens = forms.MultipleChoiceField(
        label=_("Allergens"),
        choices=ALLERGENS,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    # E-2/LMZDV: kennzeichnungspflichtige Zusatzstoffe чекбоксами (JSONField).
    additives = forms.MultipleChoiceField(
        label=_("Additives"),
        choices=ADDITIVES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    # FB-34 D6: скидка от количества — строка на ступень («4 | 10»), хранится списком.
    quantity_rules = forms.CharField(
        label=_("Mengenrabatt"),
        required=False,
        max_length=60,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "4 | 10"}),
        help_text=_(
            "Je Zeile: Stückzahl, Strich, Rabatt in Prozent – z. B. „4 | 10“ heißt: ab 4 Stück "
            "10 Prozent. Varianten zählen zusammen. Läuft eine Aktion, gilt der bessere Preis."
        ),
    )
    # SH-4: ставка НДС — выбор из трёх законных ставок DACH, а не свободное число
    # (опечатка «1,9» стоила бы владельцу неверного счёта). Модельное поле
    # остаётся Decimal — choices живут в форме, миграции не требуют.
    vat_rate = forms.TypedChoiceField(
        label=_("MwSt.-Satz"),
        choices=[("19.00", "19 %"), ("7.00", "7 %"), ("0.00", "0 %")],
        coerce=Decimal,
        initial="19.00",
        # НЕ обязательное: форму товара постят и другие поверхности (мастер,
        # импорт, тесты) — отсутствие поля не должно ронять сохранение товара.
        required=False,
    )
    # A4: диет-теги (vegan/vegetarisch/…) чекбоксами (JSONField на модели).
    diets = forms.MultipleChoiceField(
        label=_("Diets"),
        choices=[(code, f"{icon} {label}") for code, label, icon in DIETS],
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    # KA-12 GA-9: Tageskarte — дни, когда блюдо есть (ничего / все 7 = каждый день).
    available_weekdays = forms.MultipleChoiceField(
        label=_("Nur an diesen Tagen"),
        choices=[(str(i), WEEKDAYS_ABBR[i]) for i in range(7)],
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_("Leer lassen = jeden Tag auf der Karte."),
    )
    # FB-34.12: срок заказа и горизонт — `apps/orders/preorder.py`. Поля не модельные: пишет
    # их `save` по сентинелу, форма без блока «Vorbestellung» срок не стирает
    order_lead_days = forms.IntegerField(
        label=_("Vorlauf in Tagen"),
        required=False,
        min_value=0,
        max_value=MAX_LEAD_DAYS,
        widget=forms.TextInput(attrs={"inputmode": "numeric"}),
        help_text=_("So viele Tage vor der Abholung muss bestellt werden. Leer = kein Vorlauf."),
    )
    order_ahead_days = forms.IntegerField(
        label=_("Vorbestellbar bis zu … Tagen"),
        required=False,
        min_value=1,
        max_value=MAX_AHEAD_DAYS,
        widget=forms.TextInput(attrs={"inputmode": "numeric"}),
        help_text=_("Der späteste Abholtag, gezählt ab heute. Leer = wie im Geschäft eingestellt."),
    )
    # FB-34.14: надпись покупателя — тот же блок и тот же сентинел
    inscription_max = forms.IntegerField(
        label=_("Aufschrift: höchstens … Zeichen"),
        required=False,
        min_value=0,
        max_value=INSCRIPTION_LENGTH,
        widget=forms.TextInput(attrs={"inputmode": "numeric"}),
        help_text=_(
            "Z. B. für Torten: Der Kunde schreibt den Text bei der Bestellung dazu. Höchstens 80, leer = ohne Aufschrift."
        ),
    )

    class Meta:
        model = Product
        # KA-M2: цены принимают «12,50» (поле текстовое, разбор на сервере).
        field_classes = {
            "base_price": MoneyField,
            "list_price": MoneyField,
            "cost_price": MoneyField,
        }
        fields = [
            "category",
            "base_price",
            "primary_action",
            "vat_rate",
            "currency",
            "unit",
            "content_amount",
            "sku",
            "gtin",
            "stock_quantity",
            "cost_price",
            "reorder_point",
            "reorder_target",
            # SHP-1b: вес/размеры для отправки + Sperrgut
            "shipping_weight_g",
            "length_cm",
            "width_cm",
            "height_cm",
            "bulky",
            "origin",
            "ingredients",
            "material",
            "care",
            "facts",
            "course",
            # O-1 (Outlet/B-Ware): состояние, описание дефекта, марка, UVP.
            "condition",
            "condition_note",
            "brand",
            "list_price",
            "is_active",
            "is_featured",
            "hide_in_city",
            "hide_in_google",
            "badge",
            "variant_style",
            "card_style",
        ]
        labels = {
            # I18N-13: без явной подписи Django выводит машинное имя поля
            # («Base price», «Is featured») — оно не переводится НИ на один язык,
            # включая немецкий. msgid переиспользуем существующие.
            "category": _("Category"),
            "base_price": _("Price"),
            "currency": _("Currency"),
            "unit": _("Unit"),
            "content_amount": _("Content"),
            "sku": _("SKU"),
            "stock_quantity": _("Stock"),
            "origin": _("Origin"),
            "ingredients": _("Ingredients"),
            "is_active": _("Active"),
            "is_featured": _("Recommended"),
            "hide_in_city": _("Nicht im Stadtkatalog zeigen"),
            "hide_in_google": _("Nicht an Google senden"),
            "primary_action": _("Kauf oder Anfrage"),
            # M1 Boutique: Textilkennzeichnung (EU 1007/2011) + Pflegehinweise.
            "material": _("Material / Zusammensetzung"),
            "care": _("Pflegehinweise"),
            "facts": _("Zahlen zum Produkt"),
            "gtin": _("EAN / GTIN (barcode)"),
            "badge": _("Badge"),
            "variant_style": _("How to show the options"),
            "cost_price": _("Einkaufspreis (netto)"),
            "vat_rate": _("MwSt.-Satz"),
            "reorder_point": _("Meldebestand"),
            "reorder_target": _("Sollbestand"),
            "condition": _("Zustand"),
            "condition_note": _("Hinweis zum Zustand"),
            "brand": _("Marke"),
            "list_price": _("UVP"),
            "shipping_weight_g": _("Versandgewicht (g)"),
            "length_cm": _("Länge (cm)"),
            "width_cm": _("Breite (cm)"),
            "height_cm": _("Höhe (cm)"),
            "bulky": _("Sperrgut"),
        }
        # W2: подсказки под полями (шаблон теперь их выводит) — снимают непонятность.
        help_texts = {
            "unit": _("Für den Grundpreis (z. B. €/kg). Zusammen mit der Menge."),
            "content_amount": _("Inhalt je Packung — z. B. 500 (bei Einheit „g“ → €/kg)."),
            "currency": _("Standard: EUR."),
            # SH-4: ставка нужна для разбивки итога — цена остаётся брутто (PAngV).
            # Без литерального «%»: xgettext помечает такую строку python-format,
            # и голый процент ломает извлечение (тот же класс, что уже правили
            # в форме раньше — см. build-log 2026-07-11).
            "vat_rate": _(
                "Im Preis enthalten (Bruttopreis). Lebensmittel meist 7, "
                "Standard 19 (Angabe in Prozent). Bei Kleinunternehmerregelung "
                "nach § 19 UStG ohne Wirkung."
            ),
            "cost_price": _("Nur intern — für die Margen-Anzeige, nicht öffentlich."),
            "reorder_point": _("Ab diesem Bestand meldet der Shop „nachbestellen“."),
            "stock_quantity": _("Leer = unbegrenzt (kein Bestandslimit)."),
            "gtin": _("Barcode für Preisportale/Feeds — optional."),
            "badge": _("Kleiner Aufkleber auf der Karte (z. B. „Neu“, „Beliebt“)."),
            "variant_style": _("Leer = wie in den Website-Einstellungen eingestellt."),
            "material": _(
                "Textilkennzeichnung: offizielle Fasernamen, z. B. „95 % Baumwolle, "
                "5 % Elasthan“ — Pflichtangabe bei Kleidung."
            ),
            "care": _("z. B. „30 °C Schonwäsche, nicht trocknergeeignet“ — optional."),
            "facts": _(
                "Eine Zeile je Kachel: „320 ml | genug für einen großen Kaffee“. "
                "Höchstens vier. Leer = keine Kacheln. "
                "Im Design „Berater“ zusätzlich: „2 von 5 | Kräftig“ zeigt eine Skala (bis zu "
                "drei), „Tipp | …“ steht im Warenkorb."
            ),
            # O-1: § 476 Abs. 2 BGB — bekannter Mangel MUSS benannt werden.
            "condition": _("Nur für Outlet-, Retouren- und Restposten-Ware. Leer = Neuware."),
            "condition_note": _(
                "Bekannte Gebrauchsspuren MÜSSEN benannt werden, z. B. "
                "„Karton geöffnet, Gerät neu“ oder „Kratzer am Standfuß“."
            ),
            "brand": _("Hersteller/Marke — wird als Filter auf der Website angeboten."),
            "shipping_weight_g": _(
                "Mit Verpackung, für die Versandkosten nach Gewicht. Leer = Standardgewicht "
                "der Versandart."
            ),
            "length_cm": _("Optional — nur um zu prüfen, ob das Paket passt."),
            "bulky": _("Passt in kein normales Paket — nur Versandarten für Sperrgut."),
            "list_price": _(
                "Unverbindliche Preisempfehlung des Herstellers. Wird durchgestrichen "
                "neben dem Preis gezeigt; nur eintragen, wenn sie echt ist."
            ),
        }

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial.setdefault(
            "quantity_rules", quantity_price.to_text(self.instance.quantity_discounts)
        )
        # живые категории в выпадашке
        self.fields["category"].queryset = Category.objects.all()
        # E9.5: штрихкод — цифровая клавиатура на телефоне (поле остаётся текстом:
        # ведущие нули и длина 8/12/13/14 не должны теряться в number-поле).
        if "gtin" in self.fields:
            self.fields["gtin"].widget.attrs.update(inputmode="numeric", autocomplete="off")
        # SR-2b (фидбэк «пустота внутри»): правая колонка живёт ВНЕ <form>
        # (панель вариантов с мини-формами должна стоять сразу под main-картой,
        # вложенные <form> недопустимы) — поля рейла привязаны атрибутом form=.
        for name in (
            "category",
            "new_category",
            "base_price",
            "vat_rate",
            "stock_quantity",
            "reorder_point",
            "unit",
            "content_amount",
            "currency",
            "sku",
            "gtin",
            "cost_price",
            "reorder_target",
            "primary_action",
            "is_active",
            "list_price",  # O-1: UVP стоит рядом с ценой → тоже в рейле
            "shipping_weight_g",  # SHP-1b: карточка «Versand» в рейле
            "length_cm",
            "width_cm",
            "height_cm",
            "bulky",
        ):
            if name in self.fields:
                self.fields[name].widget.attrs["form"] = "product-form"
        self.fields["category"].required = False
        # KA-12 E3.3: у пищевых типов новый товар по умолчанию 7 % (Lebensmittel,
        # Click & Collect «zum Mitnehmen»); у существующего ставка не трогается.
        self._default_vat = Decimal("19.00")
        adding = self.instance._state.adding  # pk — UUID с дефолтом, есть и у нового
        if adding and getattr(tenant, "business_type", "") in FOOD_BUSINESS_TYPES:
            self._default_vat = Decimal("7.00")
            self.fields["vat_rate"].initial = "7.00"
            self.initial["vat_rate"] = "7.00"  # модельный дефолт 19 перебил бы field.initial
        self.init_i18n_fields(tenant)  # L3d.5
        self.init_overlay_i18n(tenant)  # E9.10: материал/уход/состояние
        # O-2: вид выбора вариантов — из реестра, с подсказками «когда уместно».
        # Пустой пункт = «как в настройках сайта» (дефолт магазина).
        self.fields["variant_style"] = forms.ChoiceField(
            label=_("How to show the options"),
            required=False,
            choices=[(key, label) for key, label, _hint in VARIANT_STYLES],
            help_text=_("Leer = wie in den Website-Einstellungen eingestellt."),
        )
        # DL-19: ФОРМА карточки этого товара — из реестра card_forms, с подсказками
        # «когда уместно». Пустой пункт = «как в настройках сайта» (дефолт магазина);
        # заданное значение ПОБЕЖДАЕТ общий выбор владельца.
        self.fields["card_style"] = forms.ChoiceField(
            label=_("Card form"),
            required=False,
            choices=[
                (key, f"{label} — {hint}" if hint else label)
                for key, label, hint in card_forms.forms_for(card_forms.PRODUCT)
            ],
            help_text=_("Leer = wie in den Website-Einstellungen eingestellt."),
        )
        # MEN-2: тип подачи (Gang) — реестр food.COURSES; ChoiceField валидирует код.
        self.fields["course"] = forms.ChoiceField(
            label=_("Gang"),
            required=False,
            choices=[("", _("— kein Gang —"))] + list(COURSES),
            help_text=_("Für Menü-Baukasten und Speisekarte: Vorspeise, Hauptgericht …"),
        )
        self.fields["order_lead_days"].initial = self.instance.order_lead_days or None
        self.fields["order_ahead_days"].initial = self.instance.order_ahead_days
        self.fields["inscription_max"].initial = self.instance.inscription_max or None
        if self.instance and self.instance.pk:
            self.fields["allergens"].initial = list(self.instance.allergens or [])
            self.fields["additives"].initial = list(self.instance.additives or [])
            self.fields["diets"].initial = list(self.instance.diets or [])
            self.fields["available_weekdays"].initial = [
                str(d) for d in (self.instance.available_weekdays or [])
            ]
        # W2: порядок полей — название/описание ПЕРВЫМИ (прежде name_de рендерился 17-м).
        # Динамические per-locale name_<loc>/description_<loc> ловим по префиксу. Секции
        # шаблона роутят по имени; порядок внутри секции = этот. Неупомянутые (если появятся)
        # order_fields допишет в конец — но здесь перечислены все.
        names = [f for f in self.fields if f.startswith("name")]
        descs = [f for f in self.fields if f.startswith("description")]
        self.order_fields(
            [
                *names,
                *descs,
                "category",
                "base_price",
                "vat_rate",
                "is_active",
                "unit",
                "content_amount",
                "currency",
                "stock_quantity",
                "cost_price",
                "reorder_point",
                "reorder_target",
                "sku",
                "gtin",
                "course",
                "allergens",
                "additives",
                "diets",
                "available_weekdays",
                "order_lead_days",
                "order_ahead_days",
                "inscription_max",
                "origin",
                "ingredients",
                "material",
                "care",
                "facts",
                "brand",
                "condition",
                "condition_note",
                "list_price",
                "is_featured",
                "hide_in_city",
                "hide_in_google",
                "badge",
                "card_style",
            ]
        )

    def _check_facts(self, cleaned):
        """FB-34 D4: не больше `Product.FACTS_MAX` строк — лишние страница бы молча не показала.

        Ошибка перевода — у основного поля: поле перевода скрыто, пока его язык не выбран."""
        for name in ["facts", *getattr(self.fields.get("facts"), "i18n_siblings", [])]:
            rows = [r.strip() for r in (cleaned.get(name) or "").splitlines() if r.strip()]
            cleaned[name] = "\n".join(rows)
            loc = name.removeprefix("facts").strip("_").upper()
            kinds = advisor.parts(cleaned[name])
            many = len(kinds["scales"]) > advisor.SCALES_MAX or kinds["tips"] > 1
            if len(kinds["plain"]) > Product.FACTS_MAX:
                self.add_error("facts", _("Höchstens vier Zeilen.") + (f" ({loc})" if loc else ""))
            elif many:
                text = _("Höchstens drei Skalen und ein Tipp.")
                self.add_error("facts", text + (f" ({loc})" if loc else ""))
            elif any(not r.partition("|")[0].strip() or len(r) > FACT_LINE_MAX for r in rows):
                text = _("Je Zeile: Zahl, Strich, kurzer Text – höchstens 120 Zeichen.")
                self.add_error("facts", text + (f" ({loc})" if loc else ""))

    def clean_quantity_rules(self):
        rules = quantity_price.parse(self.cleaned_data.get("quantity_rules"))
        if rules is None:
            raise forms.ValidationError(
                _(
                    "Bitte je Zeile „Stückzahl | Prozent“ angeben: ab 2 Stück, höchstens drei "
                    "Zeilen, der Rabatt steigt mit der Menge."
                )
            )
        return rules

    def clean_vat_rate(self):
        """Пустое поле = не менять: ставка остаётся у товара (или дефолт 19 %)."""
        value = self.cleaned_data.get("vat_rate")
        if value in (None, ""):
            if not self.instance._state.adding:
                return getattr(self.instance, "vat_rate", None) or Decimal("19.00")
            return getattr(self, "_default_vat", Decimal("19.00"))
        return value

    def clean(self):
        cleaned = super().clean()
        self.keep_fresh(cleaned)
        # KA-12 WR-4 (E3.8, PAngV): единица без количества даёт «Grundpreis» без числа —
        # владелец думает, что базовая цена указана, а витрина её не покажет.
        if cleaned.get("unit") and cleaned.get("content_amount") in (None, ""):
            self.add_error(
                "content_amount",
                _("Bitte die Menge angeben (z. B. 250 bei 250 g) – sonst fehlt der Grundpreis."),
            )
        self._check_facts(cleaned)
        lead, ahead = cleaned.get("order_lead_days") or 0, cleaned.get("order_ahead_days")
        if ahead and ahead < lead:  # FB-34.12: такой товар нельзя было бы забрать ни в один день
            self.add_error("order_ahead_days", _("Muss mindestens so groß sein wie der Vorlauf."))
        return cleaned

    def clean_base_price(self):
        price = self.cleaned_data["base_price"]
        if price is not None and price < 0:
            raise forms.ValidationError(_("Price must be ≥ 0."))
        return price

    def clean_list_price(self):
        price = self.cleaned_data.get("list_price")
        if price is not None and price < 0:
            raise forms.ValidationError(_("Price must be ≥ 0."))
        return price

    def clean_cost_price(self):
        cost = self.cleaned_data.get("cost_price")
        if cost is not None and cost < 0:
            raise forms.ValidationError(_("Einkaufspreis muss ≥ 0 sein."))
        return cost

    def clean_reorder_point(self):
        val = self.cleaned_data.get("reorder_point")
        if val is not None and val < 0:
            raise forms.ValidationError(_("Meldebestand muss ≥ 0 sein."))
        return val

    def clean_reorder_target(self):
        val = self.cleaned_data.get("reorder_target")
        if val is not None and val < 0:
            raise forms.ValidationError(_("Sollbestand muss ≥ 0 sein."))
        return val

    def save(self, commit=True):
        product = super().save(commit=False)
        product.name = self.collect_i18n("name")
        # SR-3: визуальный редактор шлёт ограниченный HTML — санитайз при
        # сохранении (второй рубеж — фильтр rich_text на рендере).
        from apps.core import richtext

        product.description = {
            k: richtext.sanitize(v) if richtext.is_rich(v) else v
            for k, v in self.collect_i18n("description").items()
        }
        # SR-2: новая категория с карточки товара — сильнее выбора в селекте
        # (владелец заполнил имя = хочет именно её; пустое поле = ничего).
        new_cat = (self.cleaned_data.get("new_category") or "").strip()
        if new_cat:
            from apps.catalog.slugs import unique_slug

            product.category = Category.objects.create(
                name={"de": new_cat},
                slug=unique_slug(Category, new_cat, fallback="kategorie"),
            )
        product.allergens = self.cleaned_data.get("allergens", [])
        product.additives = self.cleaned_data.get("additives", [])
        product.diets = self.cleaned_data.get("diets", [])
        # KA-12 GA-9: сентинел — форма без поля (мастер, импорт) не стирает расписание.
        if "quantity_rules" in self.data:  # форма без поля (мастер, импорт) правило не стирает
            product.quantity_discounts = self.cleaned_data.get("quantity_rules") or []
        if "weekdays_present" in self.data:
            days = sorted({int(d) for d in self.cleaned_data.get("available_weekdays") or []})
            product.available_weekdays = days if len(days) < 7 else []
        if "preorder_present" in self.data:
            product.order_lead_days = self.cleaned_data.get("order_lead_days") or 0
            product.order_ahead_days = self.cleaned_data.get("order_ahead_days")
            product.inscription_max = self.cleaned_data.get("inscription_max") or 0
        if commit:
            product.save()
        return product
