"""FB-33 32e (остатки 31-CD-low): реестр файлов, запись баннера, админка бизнеса, образец адреса фото.

Общий принцип: сбой виден в журнале, а файл, на который ещё может быть ссылка, не удаляется."""

import json
import logging
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest
from django.contrib.admin.models import LogEntry
from django.contrib.admin.sites import AdminSite
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.aggregator import visibility
from apps.catalog import images
from apps.core import banner_views, banners, pagecache
from apps.core.models import Banner, MediaAsset
from apps.core.tests.test_fb30_banner_form import _tenant
from apps.core.tests.test_fb33_s30e_banner_slide_url import (
    _back_request,
    _files,
    _form,
    _png,
    _post,
    _saved_photo,
    media,
)
from apps.events.forms import TeacherForm
from apps.tenants import siteconfig
from apps.tenants.admin import TenantAdmin
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import DomainFactory, TenantFactory

__all__ = ["media"]  # фикстура: своё хранилище на тест

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _errors(caplog, logger):
    return [r for r in caplog.records if r.name == logger and r.levelno == logging.ERROR]


# --- 1. реестр файлов: `catalog/images.py` ---------------------------------------------------


def _broken_sql(*args, **kwargs):
    """Настоящая ошибка базы: без точки сохранения она ломает внешнюю транзакцию."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM es_gibt_diese_tabelle_nicht")


def test_failed_registry_row_on_upload_is_logged_and_keeps_the_outer_transaction(
    media, monkeypatch, caplog
):
    monkeypatch.setattr(MediaAsset.objects, "get_or_create", _broken_sql)
    with caplog.at_level(logging.INFO, logger="apps.catalog.images"), transaction.atomic():
        ref = images.save_product_image(_png(), folder="hero")
        assert MediaAsset.objects.count() == 0, "внешняя транзакция жива"
    assert _files(media) == [ref["path"]], "загрузка не сорвалась"
    [record] = _errors(caplog, "apps.catalog.images")
    assert ref["path"] in record.getMessage() and record.exc_info


def test_failed_registry_row_on_delete_keeps_the_file_and_is_logged(media, monkeypatch, caplog):
    _saved_photo(media)
    monkeypatch.setattr(MediaAsset.objects, "filter", _broken_sql)
    with caplog.at_level(logging.INFO, logger="apps.catalog.images"), transaction.atomic():
        images.delete_stored_image({"path": "hero/alt.png"})
        assert MediaAsset.objects.count() == 1, "внешняя транзакция жива"
    assert _files(media) == ["hero/alt.png"], "строка не удалилась — файл цел"
    [record] = _errors(caplog, "apps.catalog.images")
    assert "hero/alt.png" in record.getMessage() and record.exc_info


def test_registry_row_goes_before_the_file(media, monkeypatch):
    _saved_photo(media)
    seen = []
    monkeypatch.setattr(
        default_storage, "delete", lambda path: seen.append((path, MediaAsset.objects.count()))
    )
    images.delete_stored_image({"path": "hero/alt.png"})
    assert seen == [("hero/alt.png", 0)]


def test_delete_removes_row_and_file_and_a_row_without_a_file(media):
    _saved_photo(media)
    images.delete_stored_image({"path": "hero/alt.png"})
    MediaAsset.objects.create(path="hero/weg.png", url="/media/hero/weg.png", folder="hero")
    images.delete_stored_image({"path": "hero/weg.png"})
    images.delete_stored_image({"url": "/media/hero/ohne-pfad.png"})
    assert _files(media) == [] and not MediaAsset.objects.exists()


# --- 2. запись баннера: `core/banner_views.py` ------------------------------------------------


def _edit(banner, **extra):
    return _post(banner_views.banner_edit, _tenant(), _form(**extra), pk=banner.pk)


def _refused_records(caplog):
    return [r for r in caplog.records if "photo url refused" in r.getMessage()]


def test_refused_own_upload_is_an_error_and_a_foreign_address_is_info(media, monkeypatch, caplog):
    """Адрес своего хранилища не прошёл проверку — расходятся настройки, а не ввод владельца."""
    with caplog.at_level(logging.INFO, logger="apps.core.banner_views"):
        _post(banner_views.banner_new, _tenant(), _form(b_image_url="https://evil.test/a.png"))
        [foreign] = _refused_records(caplog)
        assert foreign.levelno == logging.INFO
        caplog.clear()
        monkeypatch.setattr(siteconfig, "keep_photo_url", lambda new, saved="": ("", True))
        _post(banner_views.banner_new, _tenant(), _form(b_image=_png()))
    [own] = _refused_records(caplog)
    assert own.levelno == logging.ERROR
    assert not Banner.objects.exists()


@pytest.mark.parametrize("new", [True, False])
def test_failed_banner_write_removes_the_new_upload_only(media, monkeypatch, new):
    saved = _saved_photo(media)
    b = banners.create({"title": "H", "image": {"url": saved, "path": "hero/alt.png"}})
    monkeypatch.setattr(Banner, "save", _broken_sql)
    with pytest.raises(DatabaseError):
        if new:
            _post(banner_views.banner_new, _tenant(), _form(b_image=_png()))
        else:
            _edit(b, b_image=_png())
    assert _files(media) == ["hero/alt.png"], "новый файл убран, старый цел"
    assert list(MediaAsset.objects.values_list("path", flat=True)) == ["hero/alt.png"]
    assert Banner.objects.get().image["path"] == "hero/alt.png"


def _broken_home_check(*args):
    raise RuntimeError("home")


def test_failed_home_check_before_the_write_removes_the_upload(media, monkeypatch):
    monkeypatch.setattr(banners, "home_full", _broken_home_check)
    with pytest.raises(RuntimeError):
        _post(
            banner_views.banner_new,
            _tenant(),
            _form(b_image=_png(), b_home_present="1", b_home="1"),
        )
    assert _files(media) == [] and not MediaAsset.objects.exists()


def test_unknown_link_state_keeps_the_upload(media, monkeypatch, caplog):
    """База не ответила, показывает ли баннер этот файл, — файл остаётся, причина в журнале,
    наружу идёт исходная ошибка."""
    monkeypatch.setattr(Banner, "save", _broken_sql)
    monkeypatch.setattr(Banner.objects, "filter", _broken_sql)
    with caplog.at_level(logging.ERROR, logger="apps.core.banner_views"):
        with pytest.raises(DatabaseError), transaction.atomic():
            _post(banner_views.banner_new, _tenant(), _form(b_image=_png()))
    assert len(_files(media)) == 1
    assert [r for r in caplog.records if "refused upload" in r.getMessage() and r.exc_info]


def test_failed_banner_write_without_an_upload_removes_nothing(media, monkeypatch):
    saved = _saved_photo(media)
    monkeypatch.setattr(Banner, "save", _broken_sql)
    with pytest.raises(DatabaseError):
        _post(banner_views.banner_new, _tenant(), _form(b_image_url=saved))
    assert _files(media) == ["hero/alt.png"]


@pytest.mark.parametrize("step", ["set_show_on", "set_home"])
def test_failure_after_the_banner_is_written_keeps_its_photo(media, monkeypatch, step):
    """Баннер уже записан и показывает новый файл — убрать его значило бы битое фото."""

    def broken(*args, **kwargs):
        raise RuntimeError("place")

    monkeypatch.setattr(banners, step, broken)
    with pytest.raises(RuntimeError):
        _post(
            banner_views.banner_new,
            _tenant(),
            _form(b_image=_png(), b_show_present="1", b_home_present="1"),
        )
    assert _files(media) == [Banner.objects.get().image["path"]]


def test_error_raised_after_the_row_is_saved_never_leaves_a_link_without_a_file(media, monkeypatch):
    """Исключение ПОСЛЕ записи строки (сигнал): строка откатывается вместе с файлом."""
    real = banners.create

    def create_then_fail(raw, **kwargs):
        real(raw, **kwargs)
        raise RuntimeError("signal")

    monkeypatch.setattr(banners, "create", create_then_fail)
    with pytest.raises(RuntimeError):
        _post(banner_views.banner_new, _tenant(), _form(b_image=_png()))
    linked = [b.image.get("path") for b in Banner.objects.all()]
    assert _files(media) == linked


def test_upload_that_a_banner_already_shows_is_never_removed(media):
    """Рубеж в самой уборке: ссылка из базы важнее решения вызывающего."""
    saved = _saved_photo(media)
    banners.create({"title": "H", "image": {"url": saved, "path": "hero/alt.png"}})
    req = _back_request(_tenant(), b_image=_png())
    banner_views._drop_refused_upload(req, {"image": {"url": saved, "path": "hero/alt.png"}})
    assert _files(media) == ["hero/alt.png"]


# --- 3. админка бизнеса: `tenants/admin.py` ---------------------------------------------------


def _admin():
    return TenantAdmin(Tenant, AdminSite())


def _request():
    return RequestFactory().post("/admin/")


def _changed(*names):
    return SimpleNamespace(changed_data=list(names))


@pytest.fixture
def bumps(monkeypatch):
    calls = []
    monkeypatch.setattr(pagecache, "bump_storefront_cache", lambda s: calls.append(s) or True)
    return calls


def _open_and_overtake(**extra):
    """Запрос админки прочитал бизнес, и до записи владелец меняет сайт и телефон (гонка внутри POST;
    форма, открытая давно, — roadmap `32-E-review-medium`)."""
    biz = TenantFactory(
        slug="s32e", name="Alt", site_config={"about_text": "alt"}, owner_phone="1", **extra
    )
    opened = Tenant.objects.get(pk=biz.pk)
    Tenant.objects.filter(pk=biz.pk).update(site_config={"about_text": "neu"}, owner_phone="2")
    return opened


def test_admin_edit_writes_only_the_changed_fields(bumps, django_capture_on_commit_callbacks):
    biz = _open_and_overtake()
    bumps.clear()  # создание бизнеса сбрасывает кэш само
    stamp = biz.updated_at
    biz.name = "Neu"
    with django_capture_on_commit_callbacks(execute=True):
        _admin().save_model(_request(), biz, _changed("name"), change=True)
        assert bumps == [biz.schema_name], "сброс сразу"
    row = Tenant.objects.get(pk=biz.pk)
    assert (row.name, row.owner_phone, row.site_config) == ("Neu", "2", {"about_text": "neu"})
    assert row.updated_at > stamp
    # запрос рядом мог закэшировать старое имя до коммита — второй сброс после него
    assert bumps == [biz.schema_name] * 2


def test_admin_edit_through_the_real_form_keeps_the_owner_changes(bumps):
    """`changed_data` настоящей формы админки, а не подставленный список."""
    biz = _open_and_overtake()
    admin_view = _admin()
    form_class = admin_view.get_form(_request(), biz, change=True)
    data = {}
    for name, value in form_class(instance=biz).initial.items():
        if name in form_class.base_fields and value is not None and value is not False:
            widget = form_class.base_fields[name].widget
            data[name] = form_class.base_fields[name].prepare_value(value)
            if hasattr(widget, "decompress"):
                for i, part in enumerate(widget.decompress(value)):
                    data[f"{name}_{i}"] = part
    # страница несёт рядом со значением и то, что было при открытии (33d)
    data.update({f"initial-{name}": value for name, value in data.items()})
    data.update({f"initial-{name}": "" for name in form_class.base_fields if name not in data})
    data["initial-subscription_ends_at_0"] = data["initial-subscription_ends_at_1"] = ""
    data["initial-trial_ends_at_0"] = data["initial-trial_ends_at_1"] = ""
    form = form_class({**data, "name": "Neu"}, instance=biz)
    assert form.is_valid(), form.errors
    admin_view.save_model(_request(), form.save(commit=False), form, change=True)
    row = Tenant.objects.get(pk=biz.pk)
    assert (row.name, row.owner_phone, row.site_config) == ("Neu", "2", {"about_text": "neu"})


def test_admin_edit_of_the_config_itself_is_written(bumps):
    biz = _open_and_overtake()
    bumps.clear()
    biz.site_config = {"about_text": "admin"}
    _admin().save_model(_request(), biz, _changed("site_config"), change=True)
    row = Tenant.objects.get(pk=biz.pk)
    assert row.site_config == {"about_text": "admin"} and row.owner_phone == "2"
    assert bumps


@pytest.mark.parametrize("names", [(), ("kein_feld", "id"), None])
def test_admin_edit_without_model_fields_does_not_fail(bumps, names):
    biz = _open_and_overtake()
    form = SimpleNamespace() if names is None else _changed(*names)
    _admin().save_model(_request(), biz, form, change=True)
    row = Tenant.objects.get(pk=biz.pk)
    assert row.owner_phone == "2" and row.site_config == {"about_text": "neu"}


def test_admin_create_writes_the_whole_row(monkeypatch):
    monkeypatch.setattr(Tenant, "auto_create_schema", False)
    biz = Tenant(
        schema_name="s32e_neu", slug="s32e-neu", name="Neu", site_config={"about_text": "x"}
    )
    _admin().save_model(_request(), biz, _changed("name"), change=False)
    assert Tenant.objects.get(slug="s32e-neu").site_config == {"about_text": "x"}


def test_admin_visibility_is_decided_by_the_fresh_row(monkeypatch, bumps):
    """Несохранённые поля формы устарели: снимки каталога города решает строка базы."""
    biz = _open_and_overtake(is_internal=True)
    Tenant.objects.filter(pk=biz.pk).update(is_internal=False)
    seen = []
    monkeypatch.setattr(visibility, "apply_visibility", lambda t: seen.append(t.is_internal))
    biz.in_city_catalog = True
    _admin().save_model(_request(), biz, _changed("in_city_catalog"), change=True)
    assert seen == [False]


# --- 33d: форма, открытая до оплаты, не откатывает её -----------------------------------------


class _PageFields(HTMLParser):
    """Что отправил бы браузер: имя → значение всех полей страницы (без кнопок)."""

    def __init__(self):
        super().__init__()
        self.data, self._area, self._select = {}, None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "input" and a.get("name"):
            kind = a.get("type", "text")
            if kind in ("checkbox", "radio"):
                if "checked" in a:
                    self.data[a["name"]] = a.get("value") or "on"
            elif kind not in ("submit", "button", "file", "image"):
                self.data[a["name"]] = a.get("value") or ""
        elif tag == "textarea":
            self._area, self.data[a["name"]] = a["name"], ""
        elif tag == "select":
            self._select = a.get("name")
        elif tag == "option" and self._select and "selected" in a:
            self.data[self._select] = a.get("value") or ""

    def handle_endtag(self, tag):
        if tag == "textarea":
            value = self.data[self._area].replace("\r\n", "\n").removeprefix("\n")
            self.data[self._area], self._area = value, None
        elif tag == "select":
            self._select = None

    def handle_data(self, text):
        if self._area:
            self.data[self._area] += text


def _fields(response):
    assert response.status_code == 200
    page = _PageFields()
    page.feed(response.content.decode())
    # перевод строки браузер отправляет как CRLF у любого поля, в том числе скрытого
    return {k: v.replace("\r\n", "\n").replace("\n", "\r\n") for k, v in page.data.items()}


PAID_UNTIL = datetime(2027, 7, 1, 10, 30, 15, 123456, tzinfo=UTC)
TRIAL_END = datetime(2027, 1, 5, 23, 45, 7, 654321, tzinfo=UTC)  # в Берлине уже 6-е
RELOAD = (
    "Die Änderung wurde nicht gespeichert. Bitte die Seite neu laden und noch einmal versuchen."
)


@pytest.fixture
def page(admin_client, settings):
    """Настоящая страница бизнеса в админке: `open()` → поля, `send(поля)` → ответ."""
    settings.ROOT_URLCONF = "config.urls_public"
    platform = Tenant.objects.filter(schema_name="public").first()
    platform = platform or TenantFactory(schema_name="public", slug="public")
    DomainFactory(domain="testserver", tenant=platform)
    biz = TenantFactory(
        slug="s33d",
        name="Alt",
        address="Weg 1\nHinterhof",
        latitude="51.1700000",
        trial_ends_at=TRIAL_END,
        enabled_modules=["catalog"],
        enabled_locales=["de"],
    )
    url = reverse("admin:tenants_tenant_change", args=[biz.pk])
    before = getattr(connection, "tenant", None)
    yield SimpleNamespace(
        biz=biz,
        open=lambda: _fields(admin_client.get(url)),
        send=lambda data: admin_client.post(url, data),
        row=lambda: Tenant.objects.get(pk=biz.pk),
    )
    # 33-BR: запрос через middleware оставляет бизнес соединению, а строка откатится — чужие тесты падали
    connection.tenant = before


def _pay(biz, **extra):
    """Что пишет вебхук Stripe, пока форма открыта."""
    values = {
        "stripe_customer_id": "cus_1",
        "subscription_status": "active",
        "trial_ends_at": None,
        "subscription_ends_at": PAID_UNTIL,
        **extra,
    }
    Tenant.objects.filter(pk=biz.pk).update(**values)


def _billing(row):
    return (
        row.stripe_customer_id,
        row.subscription_status,
        row.trial_ends_at,
        row.subscription_ends_at,
    )


PAID = ("cus_1", "active", None, PAID_UNTIL)


def _refused(response):
    """Поля с ошибкой у отклонённой формы (`__all__` — у формы целиком); просьба видна на странице."""
    assert response.status_code == 200, "ничего не сохранено, форма показана снова"
    assert RELOAD in response.content.decode()
    assert not LogEntry.objects.exists()
    return set(response.context["adminform"].form.errors)


def test_old_admin_page_keeps_the_payment_that_came_in_between(page):
    data = page.open()
    _pay(page.biz, is_active=False, enabled_modules=["catalog", "orders"])
    assert page.send({**data, "name": "Neu"}).status_code == 302
    row = page.row()
    assert row.name == "Neu", "форма сохранилась — замок не пустой"
    assert _billing(row) == PAID
    assert row.is_active is False and row.enabled_modules == ["catalog", "orders"]


def test_admin_page_sent_as_opened_changes_nothing(page):
    """Даты с микросекундами и другим днём в UTC, JSON, флажки, пустое и адрес в две строки."""
    data, before = page.open(), page.row()
    assert page.send(data).status_code == 302
    assert LogEntry.objects.get().get_change_message() == "Keine Felder geändert."
    after = page.row()
    for field in Tenant._meta.concrete_fields:
        if field.name != "updated_at":
            assert getattr(after, field.name) == getattr(before, field.name), field.name


@pytest.mark.parametrize(
    ("typed", "field", "stored"),
    [
        ({"subscription_status": "active"}, "subscription_status", "active"),
        ({"stripe_customer_id": "cus_2"}, "stripe_customer_id", "cus_2"),
        (
            {"trial_ends_at_0": "01.07.2027", "trial_ends_at_1": "12:30:15"},
            "trial_ends_at",
            PAID_UNTIL.replace(microsecond=0),
        ),
        ({"is_active": None}, "is_active", False),
        ({"enabled_modules": '["orders", "catalog"]'}, "enabled_modules", ["orders", "catalog"]),
    ],
)
def test_operator_edit_of_a_payment_field_is_written(page, typed, field, stored):
    data = {**page.open(), **typed}
    assert page.send({k: v for k, v in data.items() if v is not None}).status_code == 302
    assert getattr(page.row(), field) == stored


@pytest.mark.parametrize(
    ("typed", "field"),
    [
        ({"subscription_status": "suspended"}, "subscription_status"),
        # оператор ввёл то же, что пришло от Stripe: страница всё равно старая
        ({"subscription_status": "active"}, "subscription_status"),
        ({"stripe_customer_id": "cus_2"}, "stripe_customer_id"),
        ({"trial_ends_at_0": "01.08.2027"}, "trial_ends_at"),
        (
            {"subscription_ends_at_0": "01.08.2027", "subscription_ends_at_1": "10:00:00"},
            "subscription_ends_at",
        ),
        ({"is_active": "on"}, "is_active"),
    ],
)
def test_payment_field_changed_on_both_sides_is_refused(page, typed, field):
    if field == "is_active":  # выключен; включают и Stripe, и оператор
        Tenant.objects.filter(pk=page.biz.pk).update(is_active=False)
    data = page.open()
    _pay(page.biz, is_active=True)
    assert _refused(page.send({**data, "name": "Neu", **typed})) == {field}
    assert page.row().name == "Alt" and _billing(page.row()) == PAID


@pytest.mark.parametrize(
    ("before", "came", "typed", "field"),
    [
        # продление: у платящего меняется только дата, статус прежний
        (
            {"subscription_status": "active", "trial_ends_at": None},
            {"subscription_ends_at": PAID_UNTIL},
            {"subscription_status": "suspended"},
            "subscription_status",
        ),
        # суточный проход закрыл пробный период, а оператор его продлевает
        (
            {"subscription_status": "trial"},
            {"subscription_status": "trial_expired"},
            {"trial_ends_at_0": "01.08.2027"},
            "trial_ends_at",
        ),
    ],
)
def test_payment_change_in_a_neighbour_field_is_refused_too(page, before, came, typed, field):
    """33-BR: оператор решал по старой странице, даже если задето другое поле оплаты (ответ владельца 2)."""
    Tenant.objects.filter(pk=page.biz.pk).update(**before)
    data = page.open()
    Tenant.objects.filter(pk=page.biz.pk).update(**came)
    expected = _billing(page.row())
    assert _refused(page.send({**data, "name": "Neu", **typed})) == {field}
    assert page.row().name == "Alt" and _billing(page.row()) == expected


FULL = ["catalog", "orders", "promotions"]


@pytest.mark.parametrize(
    ("before", "came", "typed", "field"),
    [
        # оплата записала полный набор, оператор правит старый
        (["catalog"], {"enabled_modules": FULL}, {"enabled_modules": '["orders"]'}, "modules"),
        # набор прежний, а статус уже другой — и наоборот
        (
            ["catalog"],
            {"subscription_status": "active"},
            {"enabled_modules": '["orders"]'},
            "modules",
        ),
        (
            ["catalog"],
            {"enabled_modules": FULL},
            {"subscription_status": "suspended"},
            "subscription_status",
        ),
        (["catalog"], {"enabled_modules": []}, {"enabled_modules": '["orders"]'}, "modules"),
        ([], {"enabled_modules": FULL}, {"enabled_modules": '["orders"]'}, "modules"),
    ],
)
def test_modules_are_guarded_like_the_payment_fields(page, before, came, typed, field):
    """Решение владельца 2026-12-23: набор модулей защищён так же, как поля оплаты."""
    Tenant.objects.filter(pk=page.biz.pk).update(enabled_modules=before)
    data = page.open()
    Tenant.objects.filter(pk=page.biz.pk).update(**came)
    expected = page.row()
    first = page.send({**data, "name": "Neu", **typed})
    errors = _refused(first)
    assert errors == {"enabled_modules" if field == "modules" else field}
    assert _refused(page.send(_fields(first))) == errors, "повтор без обновления — снова отказ"
    row = page.row()
    assert row.name == "Alt" and row.enabled_modules == expected.enabled_modules
    assert row.subscription_status == expected.subscription_status


@pytest.mark.parametrize(
    ("before", "came"),
    [
        (["orders", "catalog"], ["catalog", "orders"]),  # тот же набор в другом порядке
        ([], []),
        (["catalog"], ["catalog"]),
    ],
)
@pytest.mark.parametrize(
    "typed", [{"enabled_modules": '["promotions"]'}, {"subscription_status": "active"}]
)
def test_same_modules_are_no_reason_to_refuse(page, before, came, typed):
    Tenant.objects.filter(pk=page.biz.pk).update(enabled_modules=before)
    data = page.open()
    Tenant.objects.filter(pk=page.biz.pk).update(enabled_modules=came)
    if not came:  # пустой набор админка не принимает («Pflichtfeld») — его заполняют
        typed = {"enabled_modules": '["catalog"]', **typed}
    assert page.send({**data, **typed}).status_code == 302
    row = page.row()
    assert row.enabled_modules == json.loads(typed.get("enabled_modules", json.dumps(came)))
    assert row.subscription_status == typed.get("subscription_status", "trial")


def test_modules_typed_next_to_an_input_error_are_written_after_the_fix(page):
    typed = {"enabled_modules": '["orders", "catalog"]'}
    first = page.send({**page.open(), "name": "", **typed})
    assert set(first.context["adminform"].form.errors) == {"name"}
    assert page.send({**_fields(first), "name": "Neu"}).status_code == 302
    assert page.row().enabled_modules == ["orders", "catalog"]


def test_broken_opening_value_of_modules_is_refused(page):
    data = {**page.open(), "initial-enabled_modules": "[kaputt"}
    assert _refused(page.send({**data, "enabled_modules": '["orders"]'})) == {"enabled_modules"}
    assert page.row().enabled_modules == ["catalog"]


def test_payment_between_reading_and_checking_is_seen(page, monkeypatch):
    """Оплата пришла уже внутри POST, после чтения бизнеса админкой: решает строка под блокировкой."""
    data = page.open()
    real = TenantAdmin.get_object

    def read_then_pay(self, *args, **kwargs):
        obj = real(self, *args, **kwargs)
        _pay(page.biz)
        return obj

    monkeypatch.setattr(TenantAdmin, "get_object", read_then_pay)
    sent = page.send({**data, "subscription_status": "suspended"})
    assert _refused(sent) == {"subscription_status"}
    assert _billing(page.row()) == PAID


def test_fresh_row_is_locked_before_the_write(page):
    data = page.open()
    with CaptureQueriesContext(connection) as queries:
        page.send({**data, "subscription_status": "active"})
    sql = [q["sql"] for q in queries if '"tenants_tenant"' in q["sql"]]
    [lock] = [i for i, q in enumerate(sql) if "FOR UPDATE" in q]
    [write] = [i for i, q in enumerate(sql) if q.startswith("UPDATE")]
    assert lock < write


def _drop(data, *names):
    return {k: v for k, v in data.items() if k not in names}


def test_page_opened_before_the_deploy_writes_nothing(page):
    """Скрытых `initial-*` нет: Django счёл бы изменёнными все поля и записал старые."""
    data = page.open()
    _pay(page.biz)
    old = {k: v for k, v in data.items() if not k.startswith("initial-")}
    assert _refused(page.send({**old, "name": "Neu"})) == {"__all__"}
    assert page.row().name == "Alt" and _billing(page.row()) == PAID


@pytest.mark.parametrize(
    "names",
    [
        ("initial-city",),
        ("initial-is_active",),
        ("initial-trial_ends_at_0", "initial-trial_ends_at_1"),
        ("initial-trial_ends_at_1",),
    ],
)
def test_one_missing_opening_value_is_enough_to_refuse(page, names):
    data = page.open()
    assert set(names) <= set(data)
    assert _refused(page.send({**_drop(data, *names), "name": "Neu"})) == {"__all__"}
    assert page.row().name == "Alt"


@pytest.mark.parametrize("case", ["both", "old_page"])
def test_refused_page_sent_again_without_reload_is_refused_again(page, case):
    """Показанная после отказа форма не выдаёт введённое за «было при открытии»: иначе второй
    «Speichern» ответил бы «gespeichert», не записав ничего."""
    data = page.open()
    _pay(page.biz, trial_ends_at=PAID_UNTIL)
    sent = {**data, "name": "Neu", "trial_ends_at_0": "01.08.2027"}
    if case == "old_page":
        sent = {k: v for k, v in sent.items() if not k.startswith("initial-")}
    first = page.send(sent)
    errors = _refused(first)
    assert _refused(page.send(_fields(first))) == errors
    assert page.row().name == "Alt" and page.row().trial_ends_at == PAID_UNTIL


def test_date_typed_next_to_an_input_error_is_written_after_the_fix(page):
    first = page.send({**page.open(), "name": "", "trial_ends_at_0": "01.08.2027"})
    assert set(first.context["adminform"].form.errors) == {"name"}
    assert page.send({**_fields(first), "name": "Neu"}).status_code == 302
    row = page.row()
    assert row.name == "Neu"
    assert row.trial_ends_at - TRIAL_END.replace(microsecond=0) == timedelta(days=207, hours=-1)


def test_admin_adds_a_business_without_opening_values(page, admin_client, monkeypatch):
    monkeypatch.setattr(Tenant, "auto_create_schema", False)
    url = reverse("admin:tenants_tenant_add")
    data = _fields(admin_client.get(url))
    data = {k: v for k, v in data.items() if not k.startswith("initial-")}
    data |= {"name": "Neu", "slug": "s33d-neu", "enabled_modules": '["catalog"]'}
    data |= {"enabled_locales": '["de"]', "subscription_status": "active"}
    response = admin_client.post(url, data)
    assert response.status_code == 302, response.context["adminform"].form.errors
    assert Tenant.objects.get(slug="s33d-neu").subscription_status == "active"


# --- 4. образец адреса фото преподавателя -----------------------------------------------------


def test_teacher_photo_field_shows_the_expected_kind_of_address():
    assert 'placeholder="/media/…"' in str(TeacherForm()["photo_url"])


# --- 32-ER: публичный хост без реестра и сбой хранилища ---------------------------------------


@pytest.fixture
def no_registry_table():
    """Как в проде в схеме `public`: `core` — только TENANT_APPS, таблицы реестра нет (тестовые
    настройки держат все приложения в одной схеме и этого не видят). DDL откатит тест."""
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE core_mediaasset RENAME TO core_mediaasset_off")


def test_public_host_without_registry_still_deletes_the_file(media, no_registry_table, caplog):
    """HIGH 32-ER: быстрая регистрация на публичном хосте — фото отказанного человека удаляется,
    обычная загрузка не пишет ERROR."""
    path = default_storage.save("promotions/s32er.jpg", ContentFile(b"x"))
    images._register_asset({"path": path, "url": "/x", "mime_type": "image/jpeg", "size": 1}, "p")
    images.delete_stored_image({"path": path})
    assert not default_storage.exists(path)
    assert not caplog.records


def test_missing_registry_in_a_business_schema_is_a_failure(
    media, no_registry_table, caplog, monkeypatch
):
    path = default_storage.save("promotions/s32er2.jpg", ContentFile(b"x"))
    monkeypatch.setattr(images, "_schema_name", lambda: "shop")
    images.delete_stored_image({"path": path})
    assert default_storage.exists(path) and path in caplog.text
    default_storage.delete(path)


def test_storage_failure_keeps_the_registry_row(media, monkeypatch):
    """Файл не удалился — строка остаётся: его видно в «Medien», удаление можно повторить."""
    path = default_storage.save("promotions/s32er3.jpg", ContentFile(b"x"))
    MediaAsset.objects.create(path=path, url="/x", folder="promotions")

    def broken(_path):
        raise OSError("storage")

    with monkeypatch.context() as m:
        m.setattr(default_storage, "delete", broken)
        with pytest.raises(OSError):
            images.delete_stored_image({"path": path})
    assert MediaAsset.objects.filter(path=path).exists()
    images.delete_stored_image({"path": path})
    assert not MediaAsset.objects.filter(path=path).exists() and not default_storage.exists(path)
