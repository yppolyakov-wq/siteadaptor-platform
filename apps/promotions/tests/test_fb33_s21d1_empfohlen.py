"""FB-33 стопка 21, срез 21d1: поле «empfohlen» у акции.

План — docs/fb33-stack21-plan-2026-12-07.md §5 (21d1), ревью №9 и №20. Владелец отмечает
акцию для блока «Empfohlen» страницы акций (сам блок — срез 21d2). Это не платное
продвижение портала (`promotion_feature`): своя подпись, свой флаг."""

from __future__ import annotations

import importlib
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection, migrations, models
from django.test import RequestFactory
from django.utils import timezone, translation

from apps.promotions import views
from apps.promotions.forms import PromotionForm
from apps.promotions.models import Promotion
from apps.promotions.tests.factories import PromotionFactory
from apps.promotions.tests.test_telegram_promo import tg  # noqa: F401
from apps.tenants.tests.factories import TenantFactory

pytestmark = [pytest.mark.django_db, pytest.mark.urls("config.urls_tenant")]

LABEL = "Auf der Aktionsseite empfehlen"
HELP = "Die Aktion erscheint im Block „Empfohlen“ der Aktionsseite."
SENTINEL = "empfohlen_present"


@pytest.fixture
def user(db):
    return get_user_model().objects.create_user(username="e1", password="pw12345678")


@pytest.fixture
def tenant(db):
    return TenantFactory.build(business_type="bakery")


def _req(method, path, user, tenant, data=None):
    rf = RequestFactory()
    request = rf.post(path, data or {}) if method == "post" else rf.get(path)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = user
    request.tenant = tenant
    return request


def _data(**extra):
    data = {
        "title_de": "Brot des Tages",
        "promo_type": "reservation",
        "max_per_customer": "1",
        "reservation_ttl_hours": "24",
    }
    data.update(extra)
    return data


def _save(promo, tenant, **extra):
    form = PromotionForm(_data(**extra), instance=promo, tenant=tenant)
    assert form.is_valid(), form.errors
    saved = form.save()
    saved.refresh_from_db()
    return saved


# ── поле и миграция ────────────────────────────────────────────────────────────────


def test_field_has_default_and_db_default():
    """Окно деплоя: старый код пишет строку без поля — её закрывает `db_default`."""
    field = Promotion._meta.get_field("empfohlen")
    assert isinstance(field, models.BooleanField)
    assert field.default is False
    assert field.db_default is False
    assert PromotionFactory().empfohlen is False


def test_column_has_a_database_default():
    """Строка, записанная мимо поля (старый контейнер во время деплоя), получает False от
    самой базы: умолчание стоит в колонке, а не только в Python."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_default, is_nullable FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = %s AND column_name = %s",
            [Promotion._meta.db_table, "empfohlen"],
        )
        assert cursor.fetchone() == ("false", "NO")


def test_migration_is_one_add_field_without_data_step():
    module = importlib.import_module("apps.promotions.migrations.0040_promotion_empfohlen")
    ops = module.Migration.operations
    assert len(ops) == 1
    assert isinstance(ops[0], migrations.AddField)
    assert (ops[0].model_name, ops[0].name) == ("promotion", "empfohlen")
    assert module.Migration.dependencies == [("promotions", "0039_fb33_m6_promo_group_page")]


# ── форма: чекбокс с сентинелом ────────────────────────────────────────────────────


def test_form_field_texts_are_the_planned_ones(tenant):
    with translation.override("de"):
        field = PromotionForm(tenant=tenant).fields["empfohlen"]
        assert str(field.label) == LABEL
        assert str(field.help_text) == HELP
    assert field.required is False


def test_checked_box_sets_the_flag(tenant):
    promo = _save(PromotionFactory(), tenant, **{SENTINEL: "1", "empfohlen": "on"})
    assert promo.empfohlen is True


def test_unchecked_box_with_sentinel_clears_the_flag(tenant):
    promo = _save(PromotionFactory(empfohlen=True), tenant, **{SENTINEL: "1"})
    assert promo.empfohlen is False


def test_post_without_sentinel_keeps_the_flag(tenant):
    """Чужой POST (форма без этого чекбокса) флаг не стирает и не ставит."""
    assert _save(PromotionFactory(empfohlen=True), tenant).empfohlen is True
    assert _save(PromotionFactory(), tenant, empfohlen="on").empfohlen is False


def test_initial_follows_the_instance(tenant):
    marked = PromotionForm(instance=PromotionFactory(empfohlen=True), tenant=tenant)
    assert marked["empfohlen"].value()
    assert not PromotionForm(instance=PromotionFactory(), tenant=tenant)["empfohlen"].value()
    assert not PromotionForm(tenant=tenant)["empfohlen"].value()


def test_new_promotion_takes_the_flag(tenant):
    form = PromotionForm(_data(**{SENTINEL: "1", "empfohlen": "on"}), tenant=tenant)
    assert form.is_valid(), form.errors
    assert Promotion.objects.get(pk=form.save().pk).empfohlen is True


# ── экран: чекбокс, подпись, сентинел ──────────────────────────────────────────────


def _around(html, needle='name="empfohlen"'):
    """Тег поля целиком: от `<input` до `>` вокруг найденного атрибута."""
    at = html.index(needle)
    return html[html.rindex("<input", 0, at) : html.index(">", at) + 1]


def test_edit_screen_draws_checkbox_with_sentinel_and_help(user, tenant):
    promo = PromotionFactory(empfohlen=True)
    request = _req("get", f"/promotions/{promo.pk}/edit/", user, tenant)
    with translation.override("de"):
        html = views.promotion_edit(request, promo.pk).content.decode()
    assert html.count('name="empfohlen"') == 1
    assert html.count(f'name="{SENTINEL}"') == 1
    box = _around(html)
    assert 'type="checkbox"' in box and "checked" in box
    # подпись связана с полем (for=id), подсказка — через aria-describedby
    assert 'for="id_empfohlen"' in html
    assert LABEL in html and HELP in html
    assert 'id="id_empfohlen_helptext"' in html
    assert 'aria-describedby="id_empfohlen_helptext"' in box


def test_create_screen_draws_checkbox_with_sentinel(user, tenant):
    request = _req("get", "/promotions/new/", user, tenant)
    with translation.override("de"):
        html = views.promotion_create(request).content.decode()
    assert html.count('name="empfohlen"') == 1
    assert html.count(f'name="{SENTINEL}"') == 1
    assert "checked" not in _around(html)


# ── вьюха: права и кэш витрины ─────────────────────────────────────────────────────


def test_anonymous_post_changes_nothing(tenant):
    promo = PromotionFactory()
    request = _req(
        "post",
        f"/promotions/{promo.pk}/edit/",
        AnonymousUser(),
        tenant,
        _data(**{SENTINEL: "1", "empfohlen": "on"}),
    )
    assert views.promotion_edit(request, promo.pk).status_code == 302
    promo.refresh_from_db()
    assert promo.empfohlen is False


def test_edit_bumps_storefront_cache_on_commit(
    user, tenant, monkeypatch, django_capture_on_commit_callbacks
):
    bumped = []
    monkeypatch.setattr("apps.core.pagecache.bump_storefront_cache", bumped.append)
    promo = PromotionFactory()
    request = _req(
        "post",
        f"/promotions/{promo.pk}/edit/",
        user,
        tenant,
        _data(**{SENTINEL: "1", "empfohlen": "on"}),
    )
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        assert views.promotion_edit(request, promo.pk).status_code == 302
        assert bumped == []  # сброс — только после фиксации, не раньше записи
    assert callbacks
    assert bumped == [tenant.schema_name]
    promo.refresh_from_db()
    assert promo.empfohlen is True


def test_invalid_edit_does_not_bump_cache(
    user, tenant, monkeypatch, django_capture_on_commit_callbacks
):
    bumped = []
    monkeypatch.setattr("apps.core.pagecache.bump_storefront_cache", bumped.append)
    promo = PromotionFactory(empfohlen=True)
    request = _req(
        "post",
        f"/promotions/{promo.pk}/edit/",
        user,
        tenant,
        _data(title_de="", **{SENTINEL: "1"}),
    )
    with django_capture_on_commit_callbacks(execute=True):
        assert views.promotion_edit(request, promo.pk).status_code == 200
    assert bumped == []
    promo.refresh_from_db()
    assert promo.empfohlen is True  # форма с ошибкой флаг не снимает


# ── авто-повтор ────────────────────────────────────────────────────────────────────


def _ended_recurring(**extra):
    ends = timezone.now() - timedelta(hours=1)
    return PromotionFactory(
        status="ended",
        recurrence="daily",
        starts_at=ends - timedelta(hours=1),
        ends_at=ends,
        **extra,
    )


def test_recurring_heir_carries_the_flag():
    from apps.promotions.tasks import _RECUR_CLONE_FIELDS, roll_due_recurring

    assert "empfohlen" in _RECUR_CLONE_FIELDS
    _ended_recurring(empfohlen=True)
    roll_due_recurring()
    assert Promotion.objects.get(status="scheduled").empfohlen is True


def test_recurring_heir_of_plain_promotion_stays_plain():
    from apps.promotions.tasks import roll_due_recurring

    _ended_recurring()
    roll_due_recurring()
    assert Promotion.objects.get(status="scheduled").empfohlen is False


# ── ручной повтор «↻ Wiederholen» (веб и Telegram) ─────────────────────────────────


def _quick_post(promo, tenant, user):
    """Веб: GET «?von=» рисует скрытое поле; POST с его значением → копия."""
    from apps.promotions import quick

    request = _req("get", f"/promotions/schnell/?von={promo.pk}", user, tenant)
    body = views.promotion_quick(request).content.decode()
    assert 'name="empfohlen"' in body
    data = {"title": "Brot des Tages", "new_price": "2.50", "term": "week"}
    data["customer_response"] = "show"
    data.update({k: str(v) for k, v in quick.initial_from(promo).items() if k == "empfohlen"})
    views.promotion_quick(_req("post", "/promotions/schnell/", user, tenant, data))
    return Promotion.objects.exclude(pk=promo.pk).get()


def test_manual_repeat_initial_carries_the_flag():
    from apps.promotions import quick

    assert quick.initial_from(PromotionFactory(empfohlen=True))["empfohlen"] is True
    assert "empfohlen" not in quick.initial_from(PromotionFactory())


def test_web_repeat_copy_keeps_the_flag(user, tenant):
    old = PromotionFactory(status="ended", empfohlen=True, price_override="2.50")
    assert _quick_post(old, tenant, user).empfohlen is True


def test_web_repeat_copy_of_plain_promotion_stays_plain(user, tenant):
    old = PromotionFactory(status="ended", price_override="2.50")
    assert _quick_post(old, tenant, user).empfohlen is False


def test_quick_form_without_flag_builds_plain_promotion(tenant):
    from apps.promotions import quick

    form = quick.QuickPromotionForm(
        data={"title": "X", "new_price": "1", "term": "week", "customer_response": "show"},
        tenant=tenant,
    )
    form.is_valid()
    assert form.build().empfohlen is False


def _tg_repeat(tg, old):  # noqa: F811
    from apps.promotions.tests.test_telegram_promo import _cb

    assert _cb(tg, f"tp:rp:{old.pk}") == "preview"
    preview = tg["sent"][-1]
    ok = next(
        b
        for b in preview["markup"]["inline_keyboard"][0]
        if b.get("callback_data", "")[:6] == "tp:ok:"
    )
    assert _cb(tg, ok["callback_data"]) == "published"
    return Promotion.objects.exclude(pk=old.pk).get()


def test_telegram_repeat_copy_keeps_the_flag(tg):  # noqa: F811
    old = PromotionFactory(status="ended", empfohlen=True, price_override="2.50")
    assert _tg_repeat(tg, old).empfohlen is True


def test_telegram_repeat_copy_of_plain_promotion_stays_plain(tg):  # noqa: F811
    old = PromotionFactory(status="ended", price_override="2.50")
    assert _tg_repeat(tg, old).empfohlen is False


# ── создание: кэш витрины ──────────────────────────────────────────────────────────


def test_create_bumps_storefront_cache_on_commit(
    user, tenant, monkeypatch, django_capture_on_commit_callbacks
):
    bumped = []
    monkeypatch.setattr("apps.core.pagecache.bump_storefront_cache", bumped.append)
    request = _req(
        "post", "/promotions/new/", user, tenant, _data(**{SENTINEL: "1", "empfohlen": "on"})
    )
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        assert views.promotion_create(request).status_code == 302
        assert bumped == []
    assert callbacks
    assert bumped == [tenant.schema_name]
    assert Promotion.objects.get().empfohlen is True


def test_invalid_create_does_not_bump_cache(
    user, tenant, monkeypatch, django_capture_on_commit_callbacks
):
    bumped = []
    monkeypatch.setattr("apps.core.pagecache.bump_storefront_cache", bumped.append)
    request = _req("post", "/promotions/new/", user, tenant, _data(title_de=""))
    with django_capture_on_commit_callbacks(execute=True):
        assert views.promotion_create(request).status_code == 200
    assert bumped == []
