"""KA-12 Волна 2 (E8.12): замки структуры кабинета.

План — docs/ka-12-w2-structure-plan-2026-10-23.md, батч 1. Сначала с базовой линией долга:
батчи 2–3 её обнуляют. Новая запись без гейта, раздутое подменю или рабочий экран только в
палитре краснят CI сразу.
"""

from uuid import uuid4

import pytest

from apps.core import modules, nav_registry
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

M6_LEGACY_OBJECTS = True  # FB-33 M6 §4.1: объекты тестов — «не тронуто» (шов, стопка 20)

pytestmark = pytest.mark.django_db

BUSINESS_TYPES = [code for code, _label in Tenant.BUSINESS_TYPES]

# Записи без гейта — долг погашен батчем 2 (пункт «Kunden» снят из подменю продаж).
GATE_DEBT: set[str] = set()

MAX_SUBMENU = 7
# Группа подменю больше семи пунктов — долг батча 3b (группы Marketing, подписи Sortiment).
# KA-12 E8.4: с подзаголовками размер считается ПО ГРУППЕ; пункты без группы — один блок.
SUBMENU_DEBT = {
    "sellable-manage": 9,
    # FB-23c (осознанно, решение владельца 2026-11-09): «Menü» — восьмой пункт Website;
    # M21.6 (запрос владельца 2026-11-10): «Seiten» — свои страницы сайта, девятый.
    # FB-29.2 (решение владельца 2026-11-13): «Banner» — библиотека баннеров, десятый.
    "site-home": 10,
}

# Экраны только в Ctrl+K — с причиной; рабочий экран сюда не попадает без решения.
PALETTE_ONLY_OK = {
    "billing-payments": "секция «Zahlarten»",
    "booking:passes": "абонементы — вход с услуги",
    "crm:company-list": "фирмы — вход из «Kunden»",
    "events:teacher-list": "ведущие — вход с события",
    "gbp-merchant": "вход с экрана каналов",
    "booking:works": "вход с «Leistungen» у салона",  # FB-34.50.31
    "gbp-sync": "вход с экрана каналов",
    "google-reviews-settings": "вход из «Integrationen»",
    "imports:website": "вход с экрана импорта",
    "orders:table-qr": "вход из KDS",
    "promotions:promotion-quick": "ассистент — кнопка «＋»",
    # FB-33 стопка 14 E6 (решение владельца 2026-11-24): якоря заморожены — только палитра
    "site-home?page=%2F&block=gallery": "галерея — Студия на главной; вход из окна «Beispiele»",
    "verkaeufe?tab=reservation": "резервы — вкладка продаж (с первой записи)",
    "verkaeufe-zusatz": "вход из тулбара Verkäufe",
}


def _key(e):
    return e.url_name + (e.query or "")


def test_every_entry_has_gate():
    missing = {_key(e) for e in nav_registry.ENTRIES if not nav_registry.entry_gate(e)}
    assert missing - GATE_DEBT == set(), "запись без гейта и без причины в UNIVERSAL"
    assert GATE_DEBT - missing == set(), "долг погашен — убрать из GATE_DEBT"


def test_no_work_screen_palette_only():
    only = {_key(e) for e in nav_registry.ENTRIES if e.palette_only}
    assert only - set(PALETTE_ONLY_OK) == set()


@pytest.mark.parametrize("business_type", BUSINESS_TYPES)
def test_submenu_size(business_type):
    tenant = TenantFactory(
        slug=f"w2-{business_type[:8]}-{uuid4().hex[:4]}",
        business_type=business_type,
        disabled_modules=modules.default_disabled_for(business_type),
    )
    for item in modules.sidebar_nav(tenant):
        limit = max(MAX_SUBMENU, SUBMENU_DEBT.get(item["url_name"], 0))
        groups: dict[str, int] = {}
        for c in item["children"]:
            if c["url_name"] == item["url_name"] and not c.get("query"):
                continue  # обзор раздела — не пункт группы
            groups[c.get("group") or ""] = groups.get(c.get("group") or "", 0) + 1
        for group, size in groups.items():
            assert size <= limit, (
                f"{business_type}: подменю «{item['url_name']}», группа «{group}» — {size}"
            )


def test_entry_visible_honours_new_gates():
    from types import SimpleNamespace

    hidden = nav_registry.NavEntry("x", "X", "x", "h", modules_any=("nonexistent",))
    tenant = SimpleNamespace(business_type="friseur", disabled_modules=[], site_config={})
    assert nav_registry.entry_visible(hidden, tenant) is False
    waren = nav_registry.NavEntry("x", "X", "x", "h", direction="waren")
    assert nav_registry.entry_visible(waren, SimpleNamespace(business_type="bakery")) is True
    gastro = nav_registry.NavEntry("x", "X", "x", "h", direction="gastro")
    assert nav_registry.entry_visible(gastro, SimpleNamespace(business_type="hotel")) is False


def _tenant_of(business_type):
    return TenantFactory(
        slug=f"w2g-{business_type[:7]}-{uuid4().hex[:4]}",
        business_type=business_type,
        disabled_modules=modules.default_disabled_for(business_type),
    )


def _sortiment(tenant):
    item = next(i for i in modules.sidebar_nav(tenant) if i["url_name"] == "sellable-manage")
    return {c["url_name"] for c in item["children"]}


def test_waren_gate_keeps_parts_and_menu_import():
    """Ревью батча 2: мастерская держит Lager/Einkauf (Teile, S6b); у гастро без
    товаров — Import (путь к первому меню); салон без товаров учёт не видит."""
    werkstatt = _sortiment(_tenant_of("werkstatt"))
    assert {"stock", "purchasing", "catalog:category-list"} <= werkstatt
    cafe = _sortiment(_tenant_of("cafe"))
    assert "imports:start" in cafe and "catalog:combo-list" in cafe
    friseur = _sortiment(_tenant_of("friseur"))
    assert not {"stock", "purchasing", "imports:start"} & friseur


def test_waren_gate_opens_with_first_category():
    from apps.catalog.models import Category

    tenant = _tenant_of("friseur")
    Category.objects.create(name="Pflege", slug="pflege-w2")
    assert "catalog:category-list" in _sortiment(tenant)


def test_palette_reservations_only_with_records():
    """Ревью батча 2: «Reservierungen» в Ctrl+K ведёт на вкладку продаж, а её нет
    без записей — без них вход не показываем (не прыгать на чужую вкладку)."""
    from types import SimpleNamespace

    from django.template import Context, Template

    tenant = _tenant_of("bakery")
    tenant.disabled_modules = [m for m in tenant.disabled_modules if m != "promotions"]

    def _palette():
        tenant.__dict__.pop("_nav_has_reservations", None)
        return Template("{% load cabinet %}{% nav_palette %}").render(
            Context({"request": SimpleNamespace(tenant=tenant, user=None)})
        )

    assert "tab=reservation" not in _palette()
    from apps.promotions.models import Reservation
    from apps.promotions.tests.factories import CustomerFactory, PromotionFactory

    Reservation.objects.create(
        promotion=PromotionFactory(),
        customer=CustomerFactory(),
        reference_code="R-W2RES1",
        status="pending",
    )
    assert "tab=reservation" in _palette()
