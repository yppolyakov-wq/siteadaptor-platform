from django import forms
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin

from .models import Domain, SignupRequest, Tenant


class _OpenedBoundField(forms.BoundField):
    """Скрытое `initial-*` («что было при открытии») переживает повторный показ формы.

    Django у поля из двух частей (дата и время), а у пропавшего скрытого — у любого, подставил бы туда
    ВВЕДЁННОЕ: вторая отправка увидела бы «ничего не изменено» и молча потеряла правку."""

    def hidden_parts(self) -> list[str]:
        names = getattr(self.field.hidden_widget(), "widgets_names", [""])
        return [f"{self.html_initial_name}{suffix}" for suffix in names]

    def opening_value(self):
        return self.form._widget_data_value(self.field.hidden_widget(), self.html_initial_name)

    def as_widget(self, widget=None, attrs=None, only_initial=False):
        if not (only_initial and self.form.is_bound):
            return super().as_widget(widget, attrs, only_initial)
        if any(name not in self.form.data for name in self.hidden_parts()):
            return mark_safe("")
        return self.field.hidden_widget().render(
            name=self.html_initial_name,
            value=self.opening_value(),
            attrs={"id": self.html_initial_id},
            renderer=self.form.renderer,
        )


class TenantAdminForm(forms.ModelForm):
    """FB-33 33d: страница бизнеса, открытая до оплаты, не откатывает её.

    Изменённым считается то, что оператор поменял относительно ОТКРЫТОЙ страницы (`show_hidden_initial`),
    а не относительно строки базы: `save_model` пишет только `changed_data`."""

    #: Поля, которые рядом пишут Stripe и суточный проход: встречная правка — отказ, а не перезапись.
    #: `enabled_modules` — решение владельца 2026-12-23: оплата записывает полный набор модулей.
    PAYMENT_FIELDS = (
        "stripe_customer_id",
        "subscription_status",
        "trial_ends_at",
        "subscription_ends_at",
        "is_active",
        "enabled_modules",
    )
    RELOAD = _(
        "Die Änderung wurde nicht gespeichert. Bitte die Seite neu laden und noch einmal versuchen."
    )

    bound_field_class = _OpenedBoundField

    def clean(self):
        cleaned = super().clean()
        if self.instance._state.adding:
            return cleaned
        if any(part not in self.data for name in self.fields for part in self[name].hidden_parts()):
            # страница открыта до выкладки 33d: изменёнными выглядели бы все поля
            raise ValidationError(self.RELOAD)
        for name in self._overtaken():
            self.add_error(name, self.RELOAD)
        return cleaned

    def _overtaken(self) -> list[str]:
        """Поля оплаты, которые изменил оператор, если оплата в строке базы с открытия страницы уже другая.

        Строка читается под блокировкой: админка держит POST одной транзакцией, и вебхук ждёт её
        конца — между сверкой и записью оплата не проходит."""
        touched = [n for n in self.PAYMENT_FIELDS if n in self.fields and n in self.changed_data]
        if not touched:
            return []
        row = Tenant.objects.select_for_update().filter(pk=self.instance.pk).first()
        if row is None:
            return touched
        # `initial` новой формы — ровно то, что страница показала бы сейчас (без микросекунд)
        fresh = type(self)(instance=row)
        # 33-BR: сверяются все поля оплаты, а не только тронутые: продление меняет одну дату, а решение
        # оператора о статусе принято по странице без него
        moved = any(
            self._differs(n, fresh[n].initial, self[n].opening_value())
            for n in self.PAYMENT_FIELDS
            if n in self.fields
        )
        return touched if moved else []

    def _differs(self, name, now, opened) -> bool:
        field = self.fields[name]
        if name == "enabled_modules" and isinstance(now, list):
            try:
                opened = field.to_python(opened)
            except ValidationError:
                return True
            # набор, а не список: другой порядок тех же модулей — не встречная правка
            return not isinstance(opened, list) or sorted(now, key=str) != sorted(opened, key=str)
        return field.has_changed(now, opened)


@admin.register(Tenant)
class TenantAdmin(ModelAdmin):
    form = TenantAdminForm
    list_display = (
        "name",
        "schema_name",
        "business_type",
        "city",
        "subscription_status",
        "created_at",
    )
    search_fields = ("name", "slug", "schema_name")
    list_filter = ("business_type", "subscription_status", "country", "is_demo", "is_internal")
    actions = ("mark_internal",)
    # T-8.26: поля, от которых зависит присутствие в каталоге города — правка в админке
    # действует сразу (снимки удаляются / реконсилируются), без ресинка.
    VISIBILITY_FIELDS = (
        "is_active",
        "is_demo",
        "is_internal",
        "in_city_catalog",
        "email_pending",
        "published_at",  # AIS-W W4-1: публикация из админки → каталог города сразу
    )
    readonly_fields = ("schema_name", "created_at", "updated_at")
    ordering = ("-created_at",)

    fieldsets = (
        (
            None,
            {"fields": ("name", "slug", "schema_name", "business_type", "is_active", "is_demo")},
        ),
        (
            _("Stadtkatalog"),
            {
                "fields": ("is_internal", "in_city_catalog", "email_pending"),
                "description": _(
                    "Intern = Test-/Teamregistrierung: erscheint nie im Stadtkatalog. "
                    "Zustimmung und E-Mail-Status setzt sonst der Betrieb selbst."
                ),
            },
        ),
        (
            "Location",
            {"fields": ("country", "city", "district", "address", "latitude", "longitude")},
        ),
        (
            "Localization",
            {"fields": ("default_locale", "enabled_locales", "default_currency", "timezone")},
        ),
        ("Region / Modules", {"fields": ("data_region", "enabled_modules")}),
        ("Branding", {"fields": ("logo_url", "primary_color")}),
        (
            "Billing",
            {
                "fields": (
                    "stripe_customer_id",
                    "subscription_status",
                    "trial_ends_at",
                    "subscription_ends_at",
                )
            },
        ),
        ("Owner contact", {"fields": ("owner_email", "owner_phone")}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if field is not None:
            field.show_hidden_initial = True
        return field

    def save_model(self, request, obj, form, change):
        if not change:
            super().save_model(request, obj, form, change)
            return
        # FB-33 32e: `obj` прочитан, когда форму отправили; полный `save()` вернул бы бизнесу старый
        # `site_config` и всё, что владелец записал рядом, — пишутся только изменённые поля формы
        changed = set(getattr(form, "changed_data", None) or ())
        fields = [
            f.name for f in obj._meta.concrete_fields if f.name in changed and not f.primary_key
        ]
        obj.save(update_fields=list(dict.fromkeys([*fields, "updated_at"])))
        self._bump_storefront(obj.schema_name)
        if obj.schema_name != "public" and changed & set(self.VISIBILITY_FIELDS):
            from apps.aggregator.visibility import apply_visibility

            # решает строка базы: остальные поля `obj` могли устареть
            apply_visibility(Tenant.objects.get(pk=obj.pk))

    @staticmethod
    def _bump_storefront(schema: str) -> None:
        """Сброс кэша витрины явно: без `site_config` в `update_fields` сигнал `tenants/apps.py` выходит,
        а имя и логотип витрина держала бы старые. Сразу и после коммита — как у сигнала."""
        from django.db import transaction

        from apps.core import pagecache

        from .apps import _bump_after_commit

        pagecache.bump_storefront_cache(schema)
        transaction.on_commit(lambda: _bump_after_commit(schema), robust=True)

    @admin.action(
        description=_("Als intern markieren (nie im Stadtkatalog)"), permissions=["change"]
    )
    def mark_internal(self, request, queryset):
        from apps.aggregator.visibility import apply_visibility

        for tenant in queryset.exclude(schema_name="public"):
            tenant.is_internal = True
            tenant.save(update_fields=["is_internal"])
            apply_visibility(tenant)


@admin.register(Domain)
class DomainAdmin(ModelAdmin):
    list_display = ("domain", "tenant", "is_primary")
    search_fields = ("domain", "tenant__name", "tenant__schema_name")
    list_filter = ("is_primary",)
    autocomplete_fields = ("tenant",)


@admin.register(SignupRequest)
class SignupRequestAdmin(ModelAdmin):
    """AB5.1: диагностика double-opt-in регистраций (дошло ли письмо, кто завис)."""

    list_display = ("email", "slug", "business_type", "created_at", "confirmed_at", "tenant")
    search_fields = ("email", "slug", "business_name")
    list_filter = ("business_type",)
    ordering = ("-created_at",)
    # Заявка создаётся только формой регистрации; хэш/токен в админке не правим.
    readonly_fields = ("token", "password_hash", "created_at", "confirmed_at", "tenant")

    def has_add_permission(self, request):
        return False
