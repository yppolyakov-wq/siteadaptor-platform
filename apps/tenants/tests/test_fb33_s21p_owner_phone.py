"""FB-33 стопка 21, срез 21p — телефон владельца (`owner_phone`) не публикуется.

План — `docs/fb33-stack21-plan-2026-12-07.md` §5 «21p», ответы владельца №3 и №21; разведка —
`docs/fb33-stack21-recon-21-2-2026-12-07.md` «TASK B». `owner_phone` — данные учётной записи
(пишет только оператор в admin), ПДн: `Tenant.public_phone` — только `contact_phone`. Правило
«нет `contact_phone` — нет телефона» действует на всех поверхностях, включая сгенерированные
Impressum и Widerruf (там остаётся e-mail), портал, JSON-LD (и MCP через него), онбординг и
пробу окна. Все читают свойство — правка одна; замок по исходникам держит это и дальше.
"""

import re
from pathlib import Path

import pytest
from django.contrib.sessions.middleware import SessionMiddleware
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import RequestFactory, override_settings
from django.utils import translation

from apps.core import business_card, seo, window_parts
from apps.core.context import _storefront_bottom_nav
from apps.tenants import menu as menu_mod
from apps.tenants import onboarding
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[3]
#: замок до правки (первый коммит среза): поведения ещё нет
RED = pytest.mark.xfail(strict=True, reason="21p: public_phone ещё подставляет owner_phone")
OWNER = "+49 212 555 0199"
CONTACT = "+49 212 777 0111"


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


#: ссылка звонка в разметке (`href="tel:…"`) и в данных меню и панели (`'tel:…'`)
_TEL_LINK = re.compile(r"""["']tel:""")


def _digits(text: str) -> str:
    return re.sub(r"[^\d+]", "", text)


def _has(phone: str, out: str) -> bool:
    """Номер в выводе — как записан или без разделителей (`tel:` у меню чистит номер)."""
    return phone in out or _digits(phone) in out


def _request(tenant):
    request = RequestFactory().get("/")
    SessionMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant
    return request


# ───────────── поверхности: бизнес → публичный вывод ─────────────


def _footer(tenant) -> str:
    from apps.promotions import public_views

    with translation.override("de"):
        return public_views.storefront_home(_request(tenant)).content.decode()


def _contact_section(tenant) -> str:
    with translation.override("de"):
        return render_to_string(
            "storefront/sections/_contact.html",
            {"section_row": {"style": ""}, "request": _request(tenant)},
        )


def _contact_compact(tenant) -> str:
    with translation.override("de"):
        return render_to_string(
            "storefront/sections/_contact.html",
            {"section_row": {"style": "compact"}, "request": _request(tenant)},
        )


def _booking_info(tenant) -> str:
    tpl = Template("{% load siteui %}{% booking_info %}")
    with translation.override("de"):
        return tpl.render(Context({"request": _request(tenant)}))


def _booking_index(tenant) -> str:
    with translation.override("de"):
        return render_to_string(
            "storefront/booking_index.html",
            {"request": _request(tenant), "resources": [], "embed": False},
        )


def _card(tenant) -> str:
    return repr(business_card.card_context(tenant))


def _json_ld(tenant) -> str:
    return repr(seo.localbusiness_data(tenant, url="https://x.example/"))


def _impressum(tenant) -> str:
    return tenant.impressum_text()


def _widerruf(tenant) -> str:
    tenant.delivery_enabled = True  # Fernabsatz: «Widerrufsbelehrung für Waren» с контактом
    return tenant.withdrawal_text()


def _portal(tenant) -> str:
    with override_settings(ROOT_URLCONF="config.urls_public"), translation.override("de"):
        return render_to_string(
            "aggregator/portal_business.html",
            {
                "request": _request(tenant),
                "business": tenant,
                "base_template": "aggregator/_base.html",
                "listings": [],
                "reviews": [],
            },
        )


def _menu_call(tenant) -> str:
    tenant.site_config = {
        "menus": {
            "top": {"items": []},
            "bottom": {
                "enabled": True,
                "items": [{"label": "Ruf", "type": "action", "target": "call"}],
            },
        }
    }
    return repr(menu_mod.resolve_menu(tenant, "bottom"))


def _action_bar(tenant) -> str:
    return repr(_storefront_bottom_nav(_request(tenant), tenant))


SURFACES = {
    "footer": _footer,
    "contact": _contact_section,
    "contact-compact": _contact_compact,
    "booking-info": _booking_info,
    "booking-index": _booking_index,
    "business-card": _card,
    "json-ld": _json_ld,
    "impressum": _impressum,
    "widerruf": _widerruf,
    "portal": _portal,
    "menu-call": _menu_call,
    "action-bar": _action_bar,
}


def _tenant(**kw):
    """Бизнес без публичных контактов: ни своей почты, ни почты входа (у Widerruf телефон —
    запасной контакт после почты), модули по умолчанию включены."""
    base = {"contact_email": "", "owner_email": "", "address": "", "disabled_modules": []}
    return TenantFactory(**{**base, **kw})


@RED
@pytest.mark.parametrize("surface", sorted(SURFACES))
def test_owner_phone_is_never_published(surface):
    """Ответы №3 и №21: при пустом `contact_phone` телефона владельца нет ни на одной
    публичной поверхности — и текст, и `tel:`-ссылка (с разделителями и без)."""
    out = SURFACES[surface](_tenant(contact_phone="", owner_phone=OWNER))
    assert not _has(OWNER, out), surface
    assert not _TEL_LINK.search(out), surface


@pytest.mark.parametrize("surface", sorted(SURFACES))
def test_contact_phone_is_published_as_before(surface):
    """Контроль поверхности: свой `contact_phone` показывается как раньше, телефон владельца
    рядом с ним не появляется (у Widerruf телефон — запасной контакт: почты здесь нет)."""
    out = SURFACES[surface](_tenant(contact_phone=CONTACT, owner_phone=OWNER))
    assert _has(CONTACT, out), surface
    assert not _has(OWNER, out), surface


@RED
def test_public_phone_is_contact_phone_only():
    """Единая точка: свойство не подставляет телефон владельца; пробелы вокруг — не номер."""
    build = TenantFactory.build
    assert build(contact_phone="", owner_phone=OWNER).public_phone == ""
    assert build(contact_phone=CONTACT, owner_phone=OWNER).public_phone == CONTACT
    assert build(contact_phone=CONTACT, owner_phone="").public_phone == CONTACT
    assert build(contact_phone="", owner_phone="").public_phone == ""


@RED
def test_generated_legal_texts_keep_email_without_phone():
    """Ответ №21: в сгенерированных Impressum и Widerruf без `contact_phone` остаётся e-mail,
    строки «Telefon:» нет; свой текст владельца (свободный Impressum) не трогаем."""
    tenant = TenantFactory.build(
        name="Krume",
        contact_email="info@krume.example.com",
        contact_phone="",
        owner_phone=OWNER,
        delivery_enabled=True,
    )
    impressum = tenant.impressum_text()
    assert "E-Mail: info@krume.example.com" in impressum and "Telefon:" not in impressum
    assert "info@krume.example.com" in tenant.withdrawal_text()
    assert not _has(OWNER, impressum + tenant.withdrawal_text())
    # без почты и телефона Widerruf называет бизнес по имени — текст остаётся цельным
    bare = TenantFactory.build(
        name="Krume",
        contact_email="",
        owner_email="",
        contact_phone="",
        owner_phone=OWNER,
        delivery_enabled=True,
    )
    assert "— An: Krume; Krume\n" in bare.withdrawal_text()
    own = TenantFactory.build(impressum=f"Eigener Text, Tel. {OWNER}", owner_phone=OWNER)
    assert OWNER in own.impressum_text(), "свободный текст владельца — его решение"


@RED
def test_onboarding_contact_step_follows_public_contacts():
    """Шаг «контакты» не «готов» по телефону, которого сайт не показывает (обе точки)."""
    only_owner = _tenant(contact_phone="", owner_phone=OWNER)
    assert onboarding._check_company(only_owner) is False
    with_contact = _tenant(contact_phone=CONTACT, owner_phone="")
    assert onboarding._check_company(with_contact) is True


@RED
def test_window_probe_follows_public_phone():
    """Проба окна «Telefon — ausgefüllt» = гейт витрины: телефон владельца — «leer»."""
    build = TenantFactory.build
    assert window_parts.contact_phone(build(contact_phone="", owner_phone=OWNER)) is False
    assert window_parts.contact_phone(build(contact_phone=CONTACT, owner_phone="")) is True


@RED
def test_booking_info_contact_card_gate():
    """`has_contact_card` у инфо-блока записи не открывается телефоном владельца."""
    from apps.tenants.templatetags import siteui

    tenant = _tenant(contact_phone="", owner_phone=OWNER, whatsapp_number="")
    assert siteui.booking_info({"request": _request(tenant)})["has_contact_card"] is False


# ───────────── замок по исходникам: `owner_phone` читают только модель и admin ─────────────

#: где имя колонки законно: сама модель и её admin (оператор); миграции и тесты не считаем
OWNER_PHONE_READERS = {"apps/tenants/models.py", "apps/tenants/admin.py"}


def _sources():
    for base, patterns in (
        ("apps", ("*.py", "*.html", "*.txt")),
        ("templates", ("*.html", "*.txt", "*.xml", "*.json")),
    ):
        for pattern in patterns:
            for path in (ROOT / base).rglob(pattern):
                rel = path.relative_to(ROOT).as_posix()
                if "/migrations/" in rel or "/tests/" in rel:
                    continue
                yield rel, path


def test_only_model_and_admin_name_owner_phone():
    """grep-замок (ПДн): ни один модуль `apps/**` и ни один шаблон, кроме модели и admin, не
    называет `owner_phone` — публичный вывод идёт только через `Tenant.public_phone`."""
    hits = sorted(
        rel for rel, path in _sources() if "owner_phone" in path.read_text(encoding="utf-8")
    )
    assert set(hits) <= OWNER_PHONE_READERS, hits
    assert "apps/tenants/models.py" in hits, "сканер ничего не нашёл — проверь корень"


@RED
def test_public_phone_property_does_not_read_owner_phone():
    """Свойство модели — единственное место, где телефон владельца мог утечь: в его теле
    колонки `owner_phone` нет."""
    source = (ROOT / "apps/tenants/models.py").read_text(encoding="utf-8")
    body = source.split("def public_phone(self)", 1)[1].split("\n    @property", 1)[0]
    assert "owner_phone" not in body, body
    assert source.count("owner_phone") == 1, "колонка объявлена один раз и нигде не читается"
