"""Форма события для кабинета (A6b). Цена — в евро (→ cents), анкета — построчно.

Развёрнутый «ретрит-лендинг» (Event.details) редактируется построчно: списки —
одна позиция на строку; карточки/отзывы/ведущие — «A | B [| C]» на строку.
"""

from decimal import Decimal, InvalidOperation

from django import forms
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from apps.core import labels, vat
from apps.core.form_fields import MoneyField
from apps.core.i18n_input import OverlayI18nFormMixin

from . import details as details_mod
from . import landing, registration, taxonomy
from .models import Event, Teacher, Tour


def _ta(rows=3, ph=""):
    return forms.Textarea(attrs={"rows": rows, "placeholder": ph})


class EventForm(OverlayI18nFormMixin, forms.ModelForm):
    # E9.10: переводы заголовка/описания — выпадашкой языка у заголовка страницы.
    overlay_i18n_fields = ("title", "summary", "description")

    price_eur = MoneyField(
        min_value=0, max_digits=8, decimal_places=2, required=False, label=_("Preis je Platz (€)")
    )
    questions_text = forms.CharField(
        required=False, widget=_ta(3), label=_("Anmelde-Fragen (eine pro Zeile)")
    )
    program_text = forms.CharField(
        required=False, widget=_ta(4), label=_("Ablauf / Programm (ein Punkt pro Zeile)")
    )
    tiers_text = forms.CharField(
        required=False,
        widget=_ta(3, _("Frühbucher | 79 | 10 | bis 30.11.2026\nStandard | 99\nKind | 0")),
        label=(
            _(
                "Preiskategorien (Label | Preis € | Kontingent | bis Datum, eine pro Zeile; "
                "Kontingent und Datum optional — nach dem Datum wird die Kategorie nicht "
                "mehr verkauft; leer = einheitlicher Preis)"
            )
        ),
    )
    # KA-12 T-4: шкала Stornogebühr «Tage vor Beginn | % behalten».
    cancel_fee_text = forms.CharField(
        required=False,
        widget=_ta(3, "30 | 0\n14 | 50\n0 | 100"),
        label=_(
            "Stornogebühren (Tage vor Beginn | Prozent, eine Stufe pro Zeile; "
            "leer = kostenlose Stornierung bis zur Frist oben)"
        ),
    )
    # R2: таксономия (направление/уровень/язык) — для каталога и фильтров.
    # MX-6: владелец может завести СВОЮ категорию (пресет из 9 wellness-тем
    # душил тур-оператора/мастерские) — свободный ввод с datalist-подсказками.
    category = forms.CharField(
        required=False,
        max_length=30,
        label=_("Richtung / Thema"),
        widget=forms.TextInput(attrs={"list": "event-category-presets"}),
    )
    level = forms.ChoiceField(
        required=False, choices=[("", "—")] + taxonomy.LEVELS, label=_("Level")
    )
    language = forms.ChoiceField(
        required=False, choices=[("", "—")] + taxonomy.LANGUAGES, label=_("Sprache")
    )
    # DC-8: ставка НДС события — три законные ставки DACH, не свободное число
    # (единый источник списка — apps/core/vat.py; прецедент формы товара SH-4).
    vat_rate = forms.TypedChoiceField(
        label=_("MwSt.-Satz"),
        choices=[(f"{r:.2f}", f"{r.normalize():f} %") for r in vat.RATE_CHOICES],
        coerce=Decimal,
        initial="19.00",
        # Необязательное: событие постят и другие поверхности (мастер, демо) —
        # отсутствие поля не должно ронять сохранение.
        required=False,
    )
    # R4: онлайн-предоплата %, 0 = полная оплата (1..99 = депозит, остаток на месте).
    deposit_percent = forms.IntegerField(
        required=False, min_value=0, max_value=100, label=_("Anzahlung online (%, 0 = voll)")
    )
    # R1: какие пресет-поля анкеты показывать на витрине (страна/ДР/питание…).
    registration_fields = forms.MultipleChoiceField(
        required=False,
        choices=registration.choices,
        widget=forms.CheckboxSelectMultiple,
        label=_("Anmelde-Felder (Vorlagen — zusätzlich zu freien Fragen)"),
    )

    # FB-20: метка на карточке — общий реестр меток (как у товара).
    badge = forms.ChoiceField(
        required=False,
        choices=labels.CHOICES,
        label=_("Badge"),
        help_text=_("Kleiner Aufkleber auf der Karte (z. B. „Neu“, „Beliebt“)."),
    )

    class Meta:
        model = Event
        fields = (
            "title",
            "badge",
            # MT-1: событие как заезд тур-продукта (пусто = самостоятельное событие).
            "tour",
            "description",
            "location",
            "city",
            "latitude",
            "longitude",
            "is_online",  # RT2: онлайн/Zoom-событие
            "online_url",
            "starts_at",
            "ends_at",
            "capacity",
            "vat_rate",
            "require_manual_confirm",
            "offers_accommodation",
            "accommodation_units",
            "teachers",
            "waiver_required",
            "waiver_text",
            "cancellation",
            "free_cancel_days",
            "min_participants",
            "min_deadline_days",
        )
        labels = {
            # I18N-13: без явной подписи Django печатает машинное имя поля
            # («Starts at», «Is online») — оно не переводится ни на один язык.
            "title": _("Title"),
            "description": _("Description"),
            "location": _("Location"),
            "city": _("City"),
            "latitude": _("Latitude"),
            "longitude": _("Longitude"),
            "is_online": _("Online"),
            "online_url": _("Link"),
            "starts_at": _("Starts at"),
            "ends_at": _("Ends at"),
            "capacity": _("Capacity"),
            "require_manual_confirm": _("Manuell bestätigen"),
            "offers_accommodation": _("Unterkunft anbieten"),
            "accommodation_units": _("Unterkunft (Zimmertypen)"),
            "teachers": _("Teachers"),
            "waiver_required": _("Haftungserklärung nötig"),
            "waiver_text": _("Text der Haftungserklärung"),
            "cancellation": _("Stornierung"),
            "free_cancel_days": _("Kostenlose Stornierung bis (Tage vor Beginn)"),
            "min_participants": _("Mindestteilnehmerzahl (0 = keine)"),
            "min_deadline_days": _("Prüfen … Tage vor Beginn"),
            "tour": _("Gehört zur Reise (optional)"),
        }
        widgets = {
            "starts_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"
            ),
            "ends_at": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"
            ),
            "waiver_text": forms.Textarea(
                attrs={"rows": 4, "placeholder": _("leer = Standardtext")}
            ),
            "description": forms.Textarea(attrs={"rows": 3, "data-rte": "text"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Блоки богатой страницы — общий редактор с туром (apps/events/landing.py).
        self.fields.update(landing.form_fields())
        self.fields["starts_at"].input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"]
        self.fields["ends_at"].input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"]
        # R5: выбор типов номеров для проживания — только активные юниты stays.
        from apps.stays.models import StayUnit

        self.fields["accommodation_units"].queryset = StayUnit.objects.filter(is_active=True)
        self.fields["accommodation_units"].required = False
        # R3: ведущие — только активные.
        self.fields["teachers"].queryset = Teacher.objects.filter(is_active=True)
        self.fields["teachers"].required = False
        # R12: политика отмены — необязательна в форме (фолбэк на дефолт модели).
        self.fields["cancellation"].required = False
        self.fields["free_cancel_days"].required = False
        self.fields["min_participants"].required = False
        self.fields["min_deadline_days"].required = False
        if self.instance and self.instance.pk:
            self.fields["price_eur"].initial = self.instance.price_eur
            self.fields["questions_text"].initial = "\n".join(self.instance.questions or [])
            self.fields["program_text"].initial = "\n".join(self.instance.program or [])
            self.fields["tiers_text"].initial = details_mod.tiers_to_text(self.instance.tiers)
            self.fields["cancel_fee_text"].initial = details_mod.fee_steps_to_text(
                self.instance.cancel_fee_steps
            )
            self.fields["registration_fields"].initial = self.instance.registration_fields or []
            for f in ("category", "level", "language"):
                self.fields[f].initial = getattr(self.instance, f, "")
            self.fields["deposit_percent"].initial = self.instance.deposit_percent
            self.fields["vat_rate"].initial = f"{self.instance.vat_rate:.2f}"
            landing.fill_initial(self, self.instance)

    def clean(self):
        cleaned = super().clean()
        landing.check_photos(self)  # FB-33 31h: новый внешний адрес фото — ошибка поля
        return cleaned

    def clean_vat_rate(self):
        """Пустое поле = не менять: ставка остаётся у события (или дефолт 19 %)."""
        value = self.cleaned_data.get("vat_rate")
        if value in (None, ""):
            return getattr(self.instance, "vat_rate", None) or Decimal("19.00")
        return value

    def save(self, commit=True):
        event = super().save(commit=False)
        try:
            event.price_cents = int(Decimal(self.cleaned_data.get("price_eur") or 0) * 100)
        except (InvalidOperation, TypeError):
            event.price_cents = 0
        event.questions = [
            q.strip()
            for q in (self.cleaned_data.get("questions_text") or "").splitlines()
            if q.strip()
        ]
        event.program = [
            p.strip()
            for p in (self.cleaned_data.get("program_text") or "").splitlines()
            if p.strip()
        ]
        landing.apply(event, "event", self.cleaned_data)  # FB-33 M2b-2b: FAQ — `object_faq.put`
        event.tiers = details_mod.normalize_tiers(
            (self.cleaned_data.get("tiers_text") or "").splitlines()
        )
        # KA-12 T-4: шкалу пишем, только если поле пришло (мастер/демо его не шлют — W0).
        if "cancel_fee_text" in self.data:
            event.cancel_fee_steps = details_mod.normalize_fee_steps(
                (self.cleaned_data.get("cancel_fee_text") or "").splitlines()
            )
        # сохраняем включённые пресет-поля в порядке каталога (стабильно)
        chosen = set(self.cleaned_data.get("registration_fields") or [])
        event.registration_fields = [k for k in registration.VALID_KEYS if k in chosen]
        # R2 таксономия (explicit-поля, не в Meta.fields → присваиваем вручную)
        event.category = self.cleaned_data.get("category") or ""
        event.level = self.cleaned_data.get("level") or ""
        event.language = self.cleaned_data.get("language") or ""
        event.deposit_percent = self.cleaned_data.get("deposit_percent") or 0
        if commit:
            event.save()
            self.save_m2m()  # R5/R3: accommodation_units + teachers (M2M)
        return event

    def clean_tiers_text(self):
        """FB-34.70.21: имя вида — его ключ (места, цена, строка билета); два одинаковых не различить."""
        text = self.cleaned_data.get("tiers_text") or ""
        labels = [t["label"] for t in details_mod.normalize_tiers(text.splitlines())]
        if twice := next((n for n in labels if labels.count(n) > 1), ""):
            raise forms.ValidationError(
                _(
                    "Die Kartenart „%(name)s“ steht zweimal da. Bitte geben Sie jeder Art einen eigenen Namen."
                )
                % {"name": twice}
            )
        return text

    def clean_cancellation(self):
        # R12: пусто → дефолт модели (flexible), чтобы поле было необязательным.
        return self.cleaned_data.get("cancellation") or Event.CANCEL_FLEXIBLE

    def clean_free_cancel_days(self):
        return self.cleaned_data.get("free_cancel_days") or 0

    def clean_min_participants(self):
        return self.cleaned_data.get("min_participants") or 0

    def clean_min_deadline_days(self):
        value = self.cleaned_data.get("min_deadline_days")
        return 7 if value in (None, "") else value


class TourForm(OverlayI18nFormMixin, forms.ModelForm):
    """MT-1: форма тур-продукта. Блоки богатой страницы — тот же редактор, что
    у события (apps/events/landing.py); маршрут редактируется отдельно (строки
    таблицы, парсит `itinerary.from_post`)."""

    # E9.10: переводы текстов тура — выпадашкой языка у заголовка страницы.
    overlay_i18n_fields = ("title", "summary", "description")

    class Meta:
        model = Tour
        fields = (
            "title",
            "summary",
            "description",
            "country",
            "region",
            "difficulty",
            "duration_days",
            "distance_km",
            "teachers",
            "is_published",
            "sort_order",
        )
        labels = {
            "title": _("Titel"),
            "summary": _("Kurzbeschreibung (Karte)"),
            "description": _("Beschreibung"),
            "country": _("Land (gruppiert die Reise-Übersicht)"),
            "region": _("Region (z. B. Himalaya, Indien)"),
            "difficulty": _("Schwierigkeit"),
            "duration_days": _("Dauer (Tage, 0 = ausblenden)"),
            "distance_km": _("Distanz (km, 0 = ausblenden)"),
            "teachers": _("Guides"),
            "is_published": _("Veröffentlicht"),
            "sort_order": _("Sortierung"),
        }
        widgets = {
            "summary": forms.Textarea(attrs={"rows": 2}),
            "description": forms.Textarea(attrs={"rows": 5, "data-rte": "text"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.update(landing.form_fields())
        self.fields["teachers"].queryset = Teacher.objects.filter(is_active=True)
        self.fields["teachers"].required = False
        if self.instance and self.instance.pk:
            landing.fill_initial(self, self.instance)

    def clean(self):
        cleaned = super().clean()
        landing.check_photos(self)  # FB-33 31h: новый внешний адрес фото — ошибка поля
        return cleaned

    # Числовые «шапки» необязательны: пустое поле = 0, а не ошибка формы
    # (иначе пустая «Дистанция» роняла бы сохранение описания целиком).
    def clean_duration_days(self):
        return self.cleaned_data.get("duration_days") or 0

    def clean_distance_km(self):
        return self.cleaned_data.get("distance_km") or 0

    def clean_sort_order(self):
        return self.cleaned_data.get("sort_order") or 0

    def save(self, commit=True):
        tour = super().save(commit=False)
        landing.apply(tour, "tour", self.cleaned_data)
        if not tour.slug:
            tour.slug = unique_tour_slug(tour.title)
        if commit:
            tour.save()
            self.save_m2m()
        return tour


def unique_tour_slug(title: str, *, exclude_pk=None) -> str:
    """Свободный slug из заголовка (как у записей блога): «tour», «tour-2», …"""
    base = slugify(title or "")[:200] or "tour"
    qs = Tour.objects.exclude(pk=exclude_pk) if exclude_pk else Tour.objects.all()
    slug, n = base, 1
    while qs.filter(slug=slug).exists():
        n += 1
        slug = f"{base[:196]}-{n}"
    return slug


class TeacherForm(OverlayI18nFormMixin, forms.ModelForm):
    """R3: кабинетная форма преподавателя/ведущего."""

    # E9.10: роль и био переводимы (имя — нет, это имя человека).
    overlay_i18n_fields = ("title", "bio")

    # FB-33 31h: свой путь `/media/…` — не URL для `URLField` модели (и формы), поэтому поле
    # объявлено строкой, валидатор модели исключён, правило адреса — `clean_photo_url`.
    photo_url = forms.CharField(
        max_length=Teacher._meta.get_field("photo_url").max_length,
        required=False,
        label=_("Foto-URL"),
        widget=forms.TextInput(attrs={"placeholder": "/media/…"}),
    )

    class Meta:
        model = Teacher
        fields = ("name", "title", "bio", "photo_url", "website", "instagram", "is_active")
        widgets = {"bio": forms.Textarea(attrs={"rows": 4, "data-rte": "text"})}
        labels = {
            "name": _("Name"),
            "title": _("Title"),
            "bio": _("Bio"),
            "website": _("Website"),
            "is_active": _("Active"),
        }

    def _get_validation_exclusions(self):
        return {*super()._get_validation_exclusions(), "photo_url"}

    def clean_photo_url(self):
        """Новый внешний адрес — ошибка поля; сохранённый раньше — без изменений."""
        from apps.tenants import siteconfig

        url, refused = siteconfig.keep_photo_url(
            self.cleaned_data.get("photo_url"), self.instance.photo_url
        )
        if refused:
            raise forms.ValidationError(siteconfig.photo_url_note())
        return url
