"""FB-33 34f: отказ сохранить не советует перезагрузить страницу там, где свежее значение уже в поле.

Перезагрузка после отказа шлёт прежний POST ещё раз. Там, где свежего значения на странице нет
(админка бизнеса, схема страницы), прежний совет верен."""

from pathlib import Path

from django.conf import settings
from django.utils import translation

from apps.aggregator import admin as aggregator_admin
from apps.catalog import views as catalog_views
from apps.catalog.forms import ProductForm
from apps.core import form_fields
from apps.promotions.forms import PromotionForm
from apps.tenants.admin import TenantAdminForm

VALUE = "Die Änderung wurde nicht gespeichert. Bitte den Wert prüfen und noch einmal speichern."
PAGE = "Die Änderung wurde nicht gespeichert. Bitte die Seite neu laden und noch einmal versuchen."


def test_field_refusal_asks_to_check_the_value():
    with translation.override("de"):
        for text in (
            form_fields.RELOAD,
            catalog_views.RELOAD,
            ProductForm.RELOAD,
            PromotionForm.RELOAD,
        ):
            assert str(text) == VALUE
    with translation.override("ru"):
        assert "перезагруз" not in str(form_fields.RELOAD).lower()


def test_pages_that_need_a_reload_still_say_so():
    with translation.override("de"):
        assert str(TenantAdminForm.RELOAD) == PAGE
    assert aggregator_admin.TenantAdminForm is TenantAdminForm
    schema = Path(settings.BASE_DIR) / "templates/tenant/site_schema.html"
    assert PAGE in schema.read_text(encoding="utf-8")
