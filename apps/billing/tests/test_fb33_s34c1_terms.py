"""FB-33 34c1: оплаченный срок продвижения живёт в своих таблицах.

Платёж учитывается один раз — при любом порядке повторов, двух доставках сразу и убитом процессе;
оплата без листинга не теряется; срок, купленный до 34c1, переходит без потери и без второго счёта.
"""

import ast
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from django.apps import apps as django_apps
from django.conf import settings as django_settings
from django.contrib import admin as django_admin
from django.contrib.admin.sites import AdminSite
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, connection, transaction
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.aggregator.admin import AggregatorListingAdmin
from apps.aggregator.models import AggregatorListing
from apps.audit.models import AuditEvent
from apps.billing import featured_terms, services, webhooks
from apps.billing.models import FeaturedPayment, FeaturedTerm
from apps.billing.tests.killed_process import Killed, Steps
from apps.core.tests.test_fb33_s32abr_race import _env, _race  # noqa: F401 — фикстура
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db
#: Настоящие транзакции — только двум связям и убитому процессу (очистка базы стоит секунду на тест).
real_transactions = pytest.mark.django_db(transaction=True)

SCHEMA = "public"
DAY = timedelta(days=1)
#: Сколько шагов записи заведомо больше, чем у одной оплаты.
MAX_STEPS = 30


@pytest.fixture(autouse=True)
def _contenttypes():
    yield
    ContentType.objects.clear_cache()


@pytest.fixture
def tenant():
    return TenantFactory(schema_name=SCHEMA, slug="s34c1", name="Hofladen")


def _listing(**kw):
    kw = {
        "tenant_schema": SCHEMA,
        "tenant_slug": "s34c1",
        "business_name": "Hofladen",
        "title": {"de": "Zimmer"},
        "detail_url": "https://s34c1.siteadaptor.de/u/1/",
        "listing_kind": "stay",
        "source_ref": "unit-1",
        **kw,
    }
    return AggregatorListing.objects.create(**kw)


def _event(tenant, ref="pi_1", days=7, **meta):
    return {
        "id": "cs_1",
        "payment_intent": ref,
        "payment_status": "paid",
        "amount_total": 900,
        "metadata": {
            "kind": "featured",
            "tenant_id": str(tenant.pk),
            "tenant_schema": tenant.schema_name,
            "listing_kind": "stay",
            "source_ref": "unit-1",
            "days": str(days),
            **meta,
        },
    }


def _pay(tenant, ref="pi_1", days=7, **meta):
    webhooks.handle_event("checkout.session.completed", _event(tenant, ref, days, **meta))


def _days(value) -> float:
    """Сколько дней осталось: у идущего срока — от сейчас, у паузы — сама длительность."""
    left = value if isinstance(value, timedelta) else value - timezone.now()
    return left / DAY


def _term():
    return FeaturedTerm.objects.get()


def _errors(caplog):
    return [r for r in caplog.records if r.levelname == "ERROR"]


# --- один платёж — один раз -------------------------------------------------------------------


def test_replay_of_an_older_payment_is_not_counted_again(tenant, caplog):
    """A, B, повтор A: раньше листинг помнил только B, и A добавлялся второй раз."""
    listing = _listing()
    for ref in ("pi_a", "pi_b", "pi_a", "pi_b", "pi_a"):
        _pay(tenant, ref)
    listing.refresh_from_db()
    assert _days(listing.featured_until) == pytest.approx(14, abs=0.01)
    assert _term().until == listing.featured_until
    assert sorted(FeaturedPayment.objects.values_list("payment_ref", "days")) == [
        ("pi_a", 7),
        ("pi_b", 7),
    ]
    assert not _errors(caplog), "повтор уже учтённого платежа — не потерянные деньги"


def test_replay_is_recognised_after_the_term_moved_to_another_key(tenant):
    """34c2 перенесёт срок на тур: платёж помнит своя таблица, а не строка срока."""
    _listing()
    _pay(tenant, "pi_a")
    FeaturedTerm.objects.update(listing_kind="event", source_ref="tour:9")
    _pay(tenant, "pi_a")
    assert (_term().listing_kind, _term().source_ref) == ("event", "tour:9")
    assert _days(_term().until) == pytest.approx(7, abs=0.01)


def test_replay_is_recognised_after_the_listing_was_recreated(tenant):
    _listing()
    _pay(tenant, "pi_a")
    AggregatorListing.objects.all().delete()
    _listing()
    _pay(tenant, "pi_a")
    assert FeaturedPayment.objects.count() == 1
    assert _days(_term().until) == pytest.approx(7, abs=0.01)


def test_expired_term_starts_from_today(tenant):
    listing = _listing()
    _pay(tenant, "pi_a")
    past = timezone.now() - 3 * DAY
    FeaturedTerm.objects.update(until=past)
    AggregatorListing.objects.update(featured_until=past)
    _pay(tenant, "pi_b")
    listing.refresh_from_db()
    assert _days(listing.featured_until) == pytest.approx(7, abs=0.01)


@real_transactions
@pytest.mark.parametrize(("second", "days"), [("pi_1", 7), ("pi_2", 14)])
@pytest.mark.parametrize("listed", [True, False])
def test_two_deliveries_at_once(tenant, second, days, listed):
    if listed:
        _listing()
    assert _race(tenant, lambda _cfg: _pay(tenant, "pi_1"), lambda _t: _pay(tenant, second))
    term = _term()
    assert _days(term.until if listed else term.left) == pytest.approx(days, abs=0.01)
    assert FeaturedPayment.objects.count() == days // 7


@real_transactions
@pytest.mark.parametrize("before", ["new", "legacy", "unlisted"])
def test_killed_process_then_replay_counts_the_payment_once(tenant, before):
    """Процесс умирает перед каждой записью; повтор Stripe доводит до 7 дней — не 0 и не 14."""
    expected = 10 if before == "legacy" else 7
    finished = False
    for at in range(1, MAX_STEPS):
        for model in (FeaturedPayment, FeaturedTerm, AggregatorListing):
            model.objects.all().delete()
        if before == "new":
            _listing()
        elif before == "legacy":
            _listing(featured_until=timezone.now() + 3 * DAY, featured_payment_ref="pi_alt")
        steps = Steps(at)
        try:
            with connection.execute_wrapper(steps.sql):
                _pay(tenant)
            finished = True
        except Killed:
            pass
        _pay(tenant)
        _pay(tenant)
        term = _term()
        assert _days(term.left if before == "unlisted" else term.until) == pytest.approx(
            expected, abs=0.01
        ), f"шаг {at}"
        if before != "unlisted":
            assert AggregatorListing.objects.get().featured_until == term.until, f"шаг {at}"
        if finished:
            break
    assert finished and at > 2, "стенд прошёл все шаги, и шаги были"


# --- оплата без листинга ----------------------------------------------------------------------


def test_payment_without_a_listing_is_kept(tenant, caplog):
    _pay(tenant, "pi_a")
    _pay(tenant, "pi_b", days=14)
    term = _term()
    assert (term.until, term.left) == (None, 21 * DAY)
    assert not _errors(caplog), "дни на паузе — платёж учтён"


def test_running_term_whose_listing_vanished_keeps_the_rest(tenant):
    """Листинг пропал, а срок ещё идёт: остаток складывается с новой оплатой, а не сгорает."""
    listing = _listing()
    _pay(tenant, "pi_a")
    listing.delete()
    _pay(tenant, "pi_b")
    assert _term().until is None
    assert _days(_term().left) == pytest.approx(14, abs=0.01)


def test_paused_term_is_not_started_by_a_payment(tenant):
    """Запуск с паузы — только `resume` 34c2 (он смотрит, открыт ли бизнес)."""
    _pay(tenant, "pi_a")
    listing = _listing()
    _pay(tenant, "pi_b")
    listing.refresh_from_db()
    assert (_term().left, listing.featured_until) == (14 * DAY, None)


# --- чей платёж -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "broken",
    [
        {"tenant_schema": "fremd"},
        {"tenant_id": "0"},
        {"tenant_id": ""},
        {"tenant_id": "abc"},
        {"listing_kind": "", "source_ref": ""},
        {"listing_kind": "quatsch"},
        {"source_ref": "x" * 65},
        {"listing_kind": "", "source_ref": "", "promo_uuid": "kein-uuid"},
    ],
)
def test_payment_that_names_no_business_or_listing_is_reported(tenant, caplog, broken):
    _listing()
    _pay(tenant, **broken)
    assert not FeaturedTerm.objects.exists() and not FeaturedPayment.objects.exists()
    assert not AggregatorListing.objects.filter(featured_until__isnull=False).exists()
    [record] = _errors(caplog)
    assert "payment NOT booked" in record.getMessage()


def test_payment_without_any_number_is_reported(tenant, caplog):
    """Без номера повтор не узнать — дни не ставим, а сообщаем."""
    _listing()
    webhooks.handle_event(
        "checkout.session.completed", {**_event(tenant), "payment_intent": None, "id": ""}
    )
    assert not FeaturedPayment.objects.exists()
    assert len(_errors(caplog)) == 1


def test_promotion_key_is_the_same_for_old_and_new_address(tenant):
    """Акции платят через `promo_uuid`, номера — через (вид, ссылка): срок акции один."""
    promo = uuid.uuid4()
    _listing(listing_kind="promotion", source_ref="", promo_uuid=promo)
    _pay(tenant, "pi_a", listing_kind="", source_ref="", promo_uuid=str(promo).upper())
    _pay(tenant, "pi_b", listing_kind="promotion", source_ref=str(promo))
    assert (_term().listing_kind, _term().source_ref) == ("promotion", str(promo))
    assert _days(AggregatorListing.objects.get().featured_until) == pytest.approx(14, abs=0.01)


# --- сроки, купленные до 34c1 -----------------------------------------------------------------


def test_running_term_bought_before_is_taken_over(tenant):
    until = timezone.now() + 3 * DAY
    listing = _listing(featured_until=until, featured_payment_ref="pi_alt")
    _pay(tenant, "pi_neu")
    listing.refresh_from_db()
    assert listing.featured_until == _term().until == until + 7 * DAY
    assert listing.featured_payment_ref == "pi_neu", (
        "прежний релиз при откате узнаёт повтор по листингу"
    )
    assert dict(FeaturedPayment.objects.values_list("payment_ref", "days")) == {
        "pi_alt": None,
        "pi_neu": 7,
    }


@pytest.mark.parametrize("ends_in", [3, -3])
def test_replay_of_a_payment_booked_before_adds_nothing(tenant, ends_in, caplog):
    until = timezone.now() + ends_in * DAY
    listing = _listing(featured_until=until, featured_payment_ref="pi_alt")
    _pay(tenant, "pi_alt")
    _pay(tenant, "pi_alt")
    listing.refresh_from_db()
    assert listing.featured_until == _term().until == until
    assert not _errors(caplog)


def test_previous_payment_is_remembered_when_the_listing_moves_on(tenant):
    """Прежний pi_alt, новый pi_neu, повтор pi_alt — после перезаписи ссылки на листинге."""
    _listing(featured_until=timezone.now() + 3 * DAY, featured_payment_ref="pi_alt")
    _pay(tenant, "pi_neu")
    _pay(tenant, "pi_alt")
    assert _days(_term().until) == pytest.approx(10, abs=0.01)


def test_term_set_by_hand_before_is_taken_over(tenant):
    _listing(featured_until=timezone.now() + 5 * DAY)
    _pay(tenant)
    assert _days(_term().until) == pytest.approx(12, abs=0.01)


def test_payment_booked_by_the_previous_release_is_not_lost(tenant):
    """Откат кода или старый процесс во время выката пишут прямо в листинг: следующая оплата берёт
    их срок и помнит их платёж."""
    listing = _listing()
    _pay(tenant, "pi_a")
    listing.refresh_from_db()
    AggregatorListing.objects.update(
        featured_until=listing.featured_until + 7 * DAY, featured_payment_ref="pi_alter_code"
    )
    _pay(tenant, "pi_b")
    assert _days(_term().until) == pytest.approx(21, abs=0.01), "дни прежнего релиза взяты сразу"
    _pay(tenant, "pi_alter_code")
    assert _days(_term().until) == pytest.approx(21, abs=0.01)


def test_listing_without_a_term_gets_no_row(tenant):
    listing = _listing()
    featured_terms.set_until(listing, None)
    _listing(source_ref="unit-2")
    assert not FeaturedTerm.objects.exists() and not FeaturedPayment.objects.exists()


# --- блокировки -------------------------------------------------------------------------------


def test_locks_go_business_term_listing(tenant):
    listing = _listing()
    for run in (
        lambda: _pay(tenant),
        lambda: featured_terms.set_until(listing, timezone.now() + DAY),
    ):
        with CaptureQueriesContext(
            connection,
        ) as queries:
            run()
        locked = [
            next(t for t in ("tenants_tenant", "featuredterm", "aggregatorlisting") if t in q)
            for q in (
                q["sql"].split(" WHERE ")[0].lower() for q in queries if "FOR NO KEY" in q["sql"]
            )
        ]
        assert locked == ["tenants_tenant", "featuredterm", "aggregatorlisting"]


# --- админка листингов ------------------------------------------------------------------------


@pytest.fixture
def admin(admin_user):
    model_admin = AggregatorListingAdmin(AggregatorListing, AdminSite())

    def page(listing):
        """Поля страницы такими, какими их видит оператор, вместе со скрытым «что было»."""
        request = RequestFactory().get("/")
        request.user = admin_user
        form = model_admin.get_form(request, listing)(instance=listing)
        data = {}
        for bound in form:
            value = bound.value()
            parts = [value]
            if name_parts := getattr(bound.field.widget, "widgets_names", None):
                parts = bound.field.widget.decompress(value)
                parts = ["" if p is None else str(p) for p in parts]
                for suffix, part in zip(name_parts, parts, strict=True):
                    data[f"{bound.html_name}{suffix}"] = part
                    data[f"{bound.html_initial_name}{suffix}"] = part
                continue
            data[bound.html_name] = data[bound.html_initial_name] = value or ""
        return data

    def post(listing, data):
        from django.contrib.messages.storage.fallback import FallbackStorage

        request = RequestFactory().post("/", data)
        request.user = admin_user
        request.session = {}
        request._messages = FallbackStorage(request)
        request._dont_enforce_csrf_checks = True
        with transaction.atomic():  # как `changeform_view`: сверка и запись — одной транзакцией
            obj = AggregatorListing.objects.get(pk=listing.pk)
            form = model_admin.get_form(request, obj, change=True)(data, instance=obj)
            if not form.is_valid():
                return form.errors
            model_admin.save_model(request, form.save(commit=False), form, True)
        return {}

    return page, post


def _enter(data, value):
    local = timezone.localtime(value) if value else None
    data["featured_until_0"] = f"{local:%Y-%m-%d}" if local else ""
    data["featured_until_1"] = f"{local:%H:%M:%S}" if local else ""


def test_admin_writes_through_the_term(admin, tenant, admin_user):
    page, post = admin
    listing = _listing()
    data = page(listing)
    until = (timezone.now() + 4 * DAY).replace(microsecond=0)
    _enter(data, until)
    assert post(listing, data) == {}
    listing.refresh_from_db()
    assert listing.featured_until == _term().until == until
    event = AuditEvent.objects.get(action="featured.set")
    assert (event.tenant_schema, event.actor_id) == ("", str(admin_user.pk))
    assert event.changes["until"] == [None, until.isoformat()]


def test_admin_page_opened_before_a_payment_does_not_return_the_old_term(admin, tenant):
    page, post = admin
    listing = _listing(featured_until=timezone.now() + 2 * DAY)
    data = page(listing)
    _pay(tenant)
    data["hidden_reason"] = "geprüft"
    assert post(listing, data) == {}, "срок не трогали — сохраняется только причина"
    listing.refresh_from_db()
    assert listing.hidden_reason == "geprüft"
    assert _days(listing.featured_until) == pytest.approx(9, abs=0.01)
    _enter(data, None)
    assert "featured_until" in post(listing, data), "срок решали по странице без оплаты — отказ"
    listing.refresh_from_db()
    assert _days(listing.featured_until) == pytest.approx(9, abs=0.01)


def test_admin_form_without_opening_marks_is_refused(admin, tenant):
    """Страница открыта до выката: изменёнными выглядели бы все поля, и старая причина вернулась бы."""
    page, post = admin
    listing = _listing(hidden_reason="alt")
    data = {k: v for k, v in page(listing).items() if not k.startswith("initial-")}
    assert post(listing, data)


def test_admin_page_carries_the_opening_marks(tenant, admin_user, settings):
    """Настоящая страница Unfold несёт скрытое «что было»; без него отказ получал бы каждый Save."""
    settings.ROOT_URLCONF = "config.urls_public"
    listing = _listing(featured_until=timezone.now() + 2 * DAY)
    request = RequestFactory().get("/")
    request.user = admin_user
    model_admin = django_admin.site.get_model_admin(AggregatorListing)
    page = model_admin.change_view(request, str(listing.pk)).render().content.decode()
    for name in ("featured_until_0", "featured_until_1", "hidden_reason"):
        assert f'name="initial-{name}"' in page
        assert f'name="{name}"' in page


def test_admin_can_end_a_term(admin, tenant):
    page, post = admin
    listing = _listing(featured_until=timezone.now() + 2 * DAY, featured_payment_ref="pi_alt")
    data = page(listing)
    _enter(data, None)
    assert post(listing, data) == {}
    listing.refresh_from_db()
    assert (listing.featured_until, _term().until, _term().left) == (None, None, None)
    _pay(tenant, "pi_alt")
    listing.refresh_from_db()
    assert listing.featured_until is None, "повтор прежнего платежа срок не возвращает"


def test_admin_save_does_not_overwrite_what_the_portal_wrote(admin, tenant, monkeypatch):
    """`save_model` пишет свои поля: счётчики и срок, записанные рядом, остаются."""
    page, post = admin
    listing = _listing()
    data = page(listing)
    data["hidden_reason"] = "geprüft"
    save = AggregatorListingAdmin.save_model

    def late(self, request, obj, form, change):
        _pay(tenant)
        AggregatorListing.objects.update(featured_clicks=5)
        save(self, request, obj, form, change)

    monkeypatch.setattr(AggregatorListingAdmin, "save_model", late)
    assert post(listing, data) == {}
    listing.refresh_from_db()
    assert (listing.featured_clicks, listing.hidden_reason) == (5, "geprüft")
    assert _days(listing.featured_until) == pytest.approx(7, abs=0.01)


def test_admin_edits_a_listing_whose_business_is_gone():
    listing = _listing()
    until = timezone.now() + DAY
    featured_terms.set_until(listing, until)
    listing.refresh_from_db()
    assert listing.featured_until == until
    assert not FeaturedTerm.objects.exists()


# --- таблицы ----------------------------------------------------------------------------------


def test_deleted_business_takes_its_rows_along(tenant):
    _pay(tenant)
    _pay(tenant, "pi_b")
    tenant.delete()
    assert not FeaturedTerm.objects.exists() and not FeaturedPayment.objects.exists()
    again = TenantFactory(schema_name=SCHEMA, slug="neu", name="Neu")
    _listing()
    _pay(again, "pi_c")
    assert _days(_term().until) == pytest.approx(7, abs=0.01), "чужих дней новый бизнес не получил"


def test_tables_hold_no_personal_data_and_live_in_public():
    names = {m: {f.name for f in m._meta.get_fields()} for m in (FeaturedPayment, FeaturedTerm)}
    assert names[FeaturedPayment] == {
        "id", "tenant", "payment_ref", "days", "listing_kind", "source_ref", "created_at",
    }  # fmt: skip
    assert names[FeaturedTerm] == {
        "id", "tenant", "listing_kind", "source_ref", "until", "left", "updated_at",
    }  # fmt: skip
    assert "apps.billing" in django_settings.SHARED_APPS
    from config.settings import base

    assert "apps.billing" in base.SHARED_APPS and "apps.billing" not in base.TENANT_APPS


@pytest.mark.parametrize(
    "bad",
    [
        {"until": True, "left": DAY},
        {"left": -DAY},
        {"until": None, "left": None, "twice": True},
    ],
)
def test_database_refuses_an_impossible_term(tenant, bad):
    twice = bad.pop("twice", False)
    if bad.get("until"):
        bad["until"] = timezone.now()
    rows = [
        FeaturedTerm(tenant=tenant, listing_kind="stay", source_ref="unit-1", **bad)
        for _ in range(2 if twice else 1)
    ]
    with pytest.raises(IntegrityError), transaction.atomic():
        FeaturedTerm.objects.bulk_create(rows)


def test_migration_only_adds():
    from django.db.migrations.loader import MigrationLoader

    migration = MigrationLoader(None).disk_migrations[("billing", "0002_featured_term")]
    assert {type(op).__name__ for op in migration.operations} <= {
        "CreateModel",
        "AddConstraint",
        "AddIndex",
    }
    assert {op.name for op in migration.operations if type(op).__name__ == "CreateModel"} == {
        "FeaturedPayment",
        "FeaturedTerm",
    }


# --- единственный писатель --------------------------------------------------------------------

_FIELDS = {"featured_until", "featured_payment_ref"}
#: Превью акции: листинг не из базы и не сохраняется.
_UNSAVED = {"apps/promotions/lite_views.py"}
_WRITES = {
    "create", "update", "get_or_create", "update_or_create", "bulk_create", "bulk_update", "save",
}  # fmt: skip


def _foreign_writes(source: str) -> list[int]:
    found = []
    for node in ast.walk(ast.parse(source)):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AugAssign | ast.AnnAssign):
            targets = [node.target]
        if any(isinstance(t, ast.Attribute) and t.attr in _FIELDS for t in targets):
            found.append(node.lineno)
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        owner = ast.unparse(node.func.value)
        if node.func.attr in _WRITES and (
            any(k.arg in _FIELDS for k in node.keywords)
            or any(m in owner for m in ("FeaturedTerm", "FeaturedPayment"))
        ):
            found.append(node.lineno)
    return found


def test_only_featured_terms_writes_the_term():
    root = Path(django_apps.get_app_config("billing").path).parents[1]
    offenders = {}
    for path in (root / "apps").rglob("*.py"):
        name = path.relative_to(root).as_posix()
        if "/tests/" in name or "/migrations/" in name or name in _UNSAVED:
            continue
        if name == "apps/billing/featured_terms.py":
            continue
        if lines := _foreign_writes(path.read_text(encoding="utf-8")):
            offenders[name] = lines
    assert offenders == {}


@pytest.mark.parametrize(
    "line",
    [
        "x.featured_until = 1",
        "Q.objects.filter(pk=1).update(featured_until=None)",
        "FeaturedTerm.objects.update(left=None)",
        "FeaturedPayment.objects.get_or_create(payment_ref='a')",
    ],
)
def test_writer_scan_sees(line):
    assert _foreign_writes(line)


def test_services_is_a_thin_address(tenant):
    """`apply_featured_purchase` — адрес и вызов единственного писателя."""
    _listing()
    kw = {
        "tenant_id": tenant.pk,
        "tenant_schema": SCHEMA,
        "listing_kind": "stay",
        "source_ref": "unit-1",
        "days": 7,
        "payment_ref": "pi_1",
    }
    assert services.apply_featured_purchase(**kw) == featured_terms.BOOKED
    assert services.apply_featured_purchase(**kw) == featured_terms.DUPLICATE
    assert Tenant.objects.get(pk=tenant.pk).updated_at == tenant.updated_at


def test_payment_with_an_unknown_plan_can_be_found_by_the_log(tenant, caplog):
    """34-BR: тариф сменили, пока шёл SEPA, — дней нет, но бизнес и платёж в журнале есть."""
    webhooks.handle_event("checkout.session.completed", _event(tenant, days=8))
    assert "payment NOT booked" in caplog.text
    assert tenant.schema_name in caplog.text and "pi_1" in caplog.text
