"""FB-33 33h: форма акции, открытая до продажи или конца акции, не откатывает их."""

import re
from datetime import timedelta
from html import unescape
from types import SimpleNamespace

import pytest
from django.contrib.messages.storage.fallback import FallbackStorage
from django.db import connection
from django.test import RequestFactory
from django.utils import timezone

from apps.catalog import writers
from apps.core.fsm import IllegalTransition
from apps.imports.processors.promotion import PromotionProcessor
from apps.promotions import views
from apps.promotions.models import Promotion
from apps.promotions.price_layer import claim_units
from apps.promotions.state_machine import PromotionSM

from .factories import PromotionFactory

pytestmark = pytest.mark.django_db


def _request(data=None):
    rf = RequestFactory()
    req = rf.get("/x/") if data is None else rf.post("/x/", data)
    req.user = SimpleNamespace(is_authenticated=True, username="o")
    req.tenant, req.session = None, {}
    req._messages = FallbackStorage(req)
    return req


def _marks(html):
    """Скрытые отметки «что было при открытии» — ровно те, что пришлёт браузер."""
    found = {}
    for tag in re.findall(r"<input[^>]*name=\"opened_[^>]*>", html):
        name = re.search(r'name="([^"]+)"', tag)[1]
        value = re.search(r'value="([^"]*)"', tag)
        found[name] = unescape(value[1]) if value else ""
    return found


def _open(promo):
    """GET страницы → то, что отправит её Save без правок."""
    from apps.promotions.forms import PromotionForm

    html = views.promotion_edit(_request(), pk=promo.pk).content.decode()
    data = writers.blank_data(PromotionForm(instance=Promotion.objects.get(pk=promo.pk)))
    return {**data.dict(), **_marks(html)}


def _save(promo, data):
    return views.promotion_edit(_request(data), pk=promo.pk)


def _row(promo):
    return Promotion.objects.get(pk=promo.pk)


@pytest.fixture
def promo():
    return PromotionFactory(
        status="active",
        available_quantity=10,
        starts_at=timezone.now() - timedelta(days=2),
        ends_at=timezone.now() + timedelta(days=2),
    )


def test_sales_while_the_page_was_open_stay_sold(promo):
    data = _open(promo)
    claim_units(promo, 3)
    data["title_de"] = "Neu"
    assert _save(promo, data).status_code == 302
    row = _row(promo)
    assert (row.available_quantity, row.title["de"]) == (7, "Neu")


def test_new_quantity_without_sales_is_saved(promo):
    data = {**_open(promo), "available_quantity": "25"}
    assert _save(promo, data).status_code == 302
    assert _row(promo).available_quantity == 25


def test_new_quantity_against_sales_is_refused_then_accepted(promo):
    data = {**_open(promo), "available_quantity": "25", "title_de": "Neu"}
    claim_units(promo, 3)
    response = _save(promo, data)
    html = response.content.decode()
    assert response.status_code == 200 and "data-field-error" in html
    row = _row(promo)
    assert row.available_quantity == 7 and row.title["de"] != "Neu"
    # показан свежий остаток; осознанный повтор проходит
    field = re.search(r'<input[^>]*name="available_quantity"[^>]*>', html)[0]
    assert 'value="7"' in field and _marks(html)["opened_available_quantity"] == "7"
    assert _save(promo, {**data, **_marks(html)}).status_code == 302
    assert _row(promo).available_quantity == 25


def test_page_without_marks_cannot_return_sold_units(promo):
    data = {k: v for k, v in _open(promo).items() if not k.startswith("opened_")}
    claim_units(promo, 3)
    assert _save(promo, data).status_code == 200
    assert _row(promo).available_quantity == 7


def test_sold_out_promotion_is_refilled(promo):
    Promotion.objects.filter(pk=promo.pk).update(available_quantity=0)
    assert _save(promo, {**_open(promo), "available_quantity": "5"}).status_code == 302
    row = _row(promo)
    assert (row.available_quantity, row.status) == (5, "active")


def test_ended_series_is_not_restarted(promo):
    """Планировщик завершил акцию и передал повтор наследнику — старая страница его не вернёт."""
    Promotion.objects.filter(pk=promo.pk).update(recurrence="daily")
    data = _open(promo)
    PromotionSM().apply(_row(promo), "ended")
    Promotion.objects.filter(pk=promo.pk).update(recurrence="")
    assert _save(promo, data).status_code == 302
    row = _row(promo)
    assert (row.status, row.recurrence) == ("ended", "")


def test_start_set_by_activation_survives_exactly():
    promo = PromotionFactory(status="draft", starts_at=None, ends_at=None)
    data = _open(promo)
    PromotionSM().apply(_row(promo), "active")
    started = _row(promo).starts_at
    assert started and _save(promo, data).status_code == 302
    assert _row(promo).starts_at == started


def test_end_during_the_save_is_kept(promo):
    """Акция кончилась, пока запрос шёл к блокировке: статус, просмотры и остаток — из базы."""
    data, done = _open(promo), []

    def wrapper(execute, sql, params, many, context):
        if "FOR NO KEY UPDATE" in sql and "promotions_promotion" in sql and not done:
            done.append(sql)
            Promotion.objects.filter(pk=promo.pk).update(
                status="ended", views=9, available_quantity=4
            )
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrapper):
        assert _save(promo, data).status_code == 302
    row = _row(promo)
    assert done, "строка читается без блокировки"
    assert (row.status, row.views, row.available_quantity) == ("ended", 9, 4)


def test_form_never_writes_foreign_columns(promo):
    """Форма от старого объекта (без вьюхи) не пишет чужие столбцы."""
    from apps.promotions.forms import PromotionForm

    form = PromotionForm(_open(promo), instance=_row(promo))
    assert form.is_valid(), form.errors
    PromotionSM().apply(_row(promo), "ended")
    form.save()
    assert _row(promo).status == "ended"
    with pytest.raises(IllegalTransition):
        PromotionSM().apply(_row(promo), "active")


def test_import_update_keeps_a_concurrent_end(promo):
    done = []

    def wrapper(execute, sql, params, many, context):
        if sql.startswith('UPDATE "promotions_promotion"') and not done:
            done.append(sql)
            Promotion.objects.filter(pk=promo.pk).update(status="ended", views=9)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(wrapper):
        PromotionProcessor().create_or_update(
            {"title_de": promo.title["de"], "available_quantity": "4"},
            update_existing=True,
            match_field="title_de",
        )
    row = _row(promo)
    assert done and (row.status, row.views, row.available_quantity) == ("ended", 9, 4)


@pytest.mark.parametrize(("percent", "status"), [("101", 200), ("100", 302)])
def test_a_discount_above_100_percent_is_refused(percent, status):
    """34-CR: 150 % делали цену отрицательной."""
    promo = PromotionFactory(discount_percent=20, price_override=None)
    assert _save(promo, {**_open(promo), "discount_percent": percent}).status_code == status
    assert _row(promo).discount_percent == (100 if status == 302 else 20)
