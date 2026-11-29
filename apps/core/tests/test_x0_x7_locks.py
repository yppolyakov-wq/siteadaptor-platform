"""X0+X7 (план cabinet-cleanup-2026-08-19): хотфиксы навигации + предохранители.

X0: owner-only табы прячутся у сотрудников · «Full view» → Verkäufe · карточка
непрочитанных на marketing-home · гейт якоря Marketing (замки в test_sidebar_st4b).

X7: два инвариант-замка против возврата «каши»:
- состав якорей сайдбара ЗАМОРОЖЕН (мораторий владельца, минимум квартал) —
  менять только осознанной правкой этого теста с записью в build-log;
- каждый новый беспараметрный экран кабинета обязан попасть в реестр
  навигации/палитру ЛИБО быть осознанно внесён в EXPECTED_UNLISTED ниже.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.template import Context, Template

from apps.core import nav_registry
from apps.core.models import Membership
from apps.tenants.tests.factories import TenantFactory

M6_LEGACY_OBJECTS = True  # FB-33 M6 §4.1: объекты тестов — «не тронуто» (шов, стопка 20)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


# --- X7.1: замок состава якорей (мораторий) ----------------------------------


def test_sidebar_anchor_composition_is_frozen():
    """Состав/порядок якорей — под мораторием (решение владельца 2026-08-19,
    план cabinet-cleanup §0.4): рынок держит 6–9 фиксированных пунктов, наши
    9 перекроек за 7 недель — главный источник «каши». Изменение якорей =
    осознанная правка ЭТОГО замка + запись в build-log."""
    assert [(a.url_name, a.nav_key, a.icon) for a in nav_registry.ANCHORS] == [
        ("dashboard", "dashboard", "🏠"),
        ("verkaeufe", "board", "🗂️"),
        ("sellable-manage", "sellables", "📦"),
        ("marketing-home", "promotions", "📣"),
        ("site-home", "site", "✏️"),
        # KA-12 E8.3 (решение владельца KA-4 В-1…В-6): мораторий X7 снят РОВНО для
        # седьмого якоря «Finanzen» — он виден только при finance|analytics.
        ("finance:journal", "finance", "💶"),
        # SR-5: якорь ведёт на обзор (nav_key прежний — подсветка цела)
        ("einstellungen-home", "settings", "⚙️"),
    ]


# --- X7.3: замок «новый экран обязан быть в навигации» ------------------------

# Беспараметрные url кабинета, ОСОЗНАННО отсутствующие в реестре/палитре.
# Категории: [POST] — приёмники форм/действий, не страницы; [302] — легаси-
# редиректы (W10-6/W11-5); [X2] — легаси-поверхности, план X2 (снос);
# [X4] — экраны-сироты, план X4 (получат вход в навигацию/палитру);
# [OK] — самостоятельный хром (мастер) или служебные JSON.
EXPECTED_UNLISTED = frozenset(
    {
        # [OK] T-8.23c: экраны лёгкого кабинета — вход из ЕГО меню (lite_cabinet.LITE_NAV)
        "lite-business",
        "lite-share",
        "lite-visibility",  # T-8.31c: «Sichtbar» — из LITE_NAV
        "lite-requests",  # KA-12 E8.9: «Anfragen» — из LITE_NAV
        # [302] FB-27 R4: «Seitenvorlagen» снесены — настройки типа в «Seitenaufbau»
        "page-templates-sortiment",
        "page-templates-aktionen",
        "page-templates-website",
        # [OK] SHP-3: «＋ Versandart» — вход из списка на вкладке «Lieferung & Abholung»
        "shipping-method-new",
        # [302] FB-33 M4: ⚙ Студии → окно блока «Seitenaufbau» (только переход)
        "site-schema-open",
        # [302] FB-33 K0: корни /catalog/ и /imports/ — редирект на экран пункта меню
        "catalog:index",
        "imports:index",
        # [POST] приёмники и action-роуты
        "billing-checkout",
        "integrations-telegram-activate",  # T-8.29: POST с карточки «Integrationen»
        "billing-payments-callback",
        "billing-payments-connect",
        "billing-payments-methods",
        "booking:booking-create",
        "booking:no-show-rule",  # KA-12 E6.4c: POST карточки на экране «Buchungsregeln» (D2.1)
        "booking:table-rules",  # KA-12 GA-1: POST карточки «Online-Tischreservierung» на ресурсах
        "stays:price-calendar-apply",  # KA-12 Z-3: POST «Übernehmen» массовой правки
        "booking:service-new",  # UX-D D2.2: «＋ Leistung» (кнопка списка, шторка)
        "stays:rate-plan-new",  # UX-D D4.1: «＋ Neuer Tarif» (кнопка списка, шторка)
        "stays:unit-new",  # UX-D D4.5: «＋ Neues Zimmer» (кнопка списка, шторка)
        "booking:resource-new",  # UX-D D3.2: «＋ Ressource» (кнопка списка, шторка)
        "booking:booking-new",  # UX-D D5.0: «＋ Neuer Termin» (кнопка Tagesplan, шторка)
        "extra-new",  # UX-D D6.1: «＋ Zusatzleistung» (кнопка списка, шторка)
        "stock-book",  # UX-D D6.2a: «Buchen» (кнопки таблицы склада, шторка)
        "promotions:voucher-new",  # UX-D D6.4: «＋ Gutscheine erzeugen» (кнопка списка, шторка)
        "promotions:loyalty-new",  # UX-D D6.4: «＋ Neues Programm» (кнопка списка, шторка)
        "finance:journal-new",  # UX-D D6.5: «＋ Buchung» (кнопка журнала, шторка)
        "finance:expense-new",  # UX-D D6.5: «＋ Ausgabe» (кнопка расходов, шторка)
        "finance:invoice-new",  # UX-D D6.5: «＋ Neue Rechnung» (кнопка списка счетов)
        "collections:new",  # UX-D D6.3: «＋ Kollektion» (кнопка списка, шторка)
        "content-page-new",  # M21.6: «＋ Neue Seite» — кнопка списка «Seiten»
        "site-banner-new",  # FB-29.2: «＋ Neuer Banner» — кнопка списка «Banner»
        "content-page-image",  # [POST] M21.8 B4: «🖼 Bild» редактора страницы
        "content-page-media",  # [JSON] M21.11 P5: «🗂 Aus der Mediathek» редактора страницы
        "content-page-image-crop",  # [POST] M21.11: «✂ Zuschneiden» в окне фото
        "team-invite",  # UX-D D6.6: «＋ Mitarbeiter einladen» (кнопка списка Team)
        "channel-disconnect",  # UX-D D6.6: POST «Trennen» на странице каналов
        "blog-new",  # UX-D D7.4: «＋ Neuer Beitrag» (кнопка списка блога)
        "promotions:campaign-new",  # UX-D D8.2: «＋ New campaign» (кнопка списка кампаний)
        "catalog:category-city-map",  # UX-D D8.3: карточка «Stadtkatalog» на списке категорий
        "booking:service-inline-edit",
        "booking:service-photo-edit",
        "catalog:category-create",
        "catalog:category-inline-edit",
        "catalog:combo-create",
        "catalog:product-create",
        "catalog:product-inline-edit",
        "catalog:product-photo-edit",
        "catalog:products-merge",
        # KA-12 WR-6: POST-действия и выгрузка из списка «Sortiment» (вход — кнопки списка).
        "catalog:products-bulk-visibility",
        "catalog:products-bulk-price",
        "catalog:products-bulk-delete",  # M21.5: кнопка «🗑 Löschen» списка
        "catalog:products-export-csv",
        "channel-config",
        # POST-only приёмник панели «Anfrage-Formular» (её UI живёт на «Abläufe»
        # с X2c). Был ошибочно классифицирован как экран и попал в палитру —
        # серверный обход вскрыл 405 при клике из Ctrl+K.
        "jobs:anfrage-form-settings",
        "channel-toggle",
        # T-8.10h H-3: POST-кнопки «Mit Telegram verbinden»/«Trennen» на «Benachrichtigungen»
        "platform-bot-connect",
        "platform-bot-disconnect",
        "gbp-location",
        "gbp-hours",
        "crm:company-create",
        "crm:customer-create",
        "crm:customer-export",
        "domain-add",
        "events:create",
        "events:event-inline-edit",
        "events:event-photo-edit",
        "events:teacher-create",
        # ERP-4: DATEV-выгрузка расходов — CSV-скачивание, вход кнопкой на Ausgaben.
        "finance:expenses-datev",
        # KA-P4b: JSON-поиск клиента для поля «Kunde» формы счёта.
        "finance:customer-search",
        "finance:export-csv",
        "finance:export-datev",
        # M21.1: CSV-приёмник и выгрузка экрана «Weiterleitungen» — кнопки на нём.
        "site-redirects-export",
        "site-redirects-import",
        "promotions:promotion-create",
        "promotions:promotion-inline-edit",
        "promotions:promotion-photo-edit",
        "promotions:voucher-redeem",
        # KA-12 E8.1: резервы в полном кабинете — вкладка Verkäufe (палитра ведёт
        # туда); сам список — экран лёгкого кабинета и Mini App.
        "promotions:reservation-list",
        # [302] KA-12 E8.6: лендинг Integrationen — переадресация на
        # «Kanäle & Benachrichtigungen» (marketing-home — url якоря, 302 на его цель).
        "integrations-home",
        "set-cabinet-lang",
        "set-presence",
        # [POST] AIS W4-5c: «Später» у карточки «Nächster Schritt» — приёмник, не экран.
        "next-step-hide",
        # [POST] AIS W4-3: «Bei Google suchen» шага «Firma» — приёмник, не экран.
        "setup-google",
        # [POST] Г3: «Alles noch aktuell» — приёмник плашки, не экран.
        "city-freshness-confirm",
        # DL-13 C3: POST-only targeted-write режима страницы акций (панель в списке акций).
        "promotions:promotion-page-mode",
        # PT-5: POST-only приёмник экрана «Aktionstypen» (сам экран в реестре есть).
        "promotions:promo-type-save",
        # [POST] Д1: старт «Vorschlag aus dem Foto» — JSON-приёмник кнопки ассистента.
        "promotions:promotion-quick-ai",
        # [POST] Д1: «Nicht jetzt» у подсказки «Was heute starten?».
        "promotions:today-dismiss",
        # [POST] D2a-2: «Text prüfen» — HTML-фрагмент подсказок внутри формы акции.
        "promotions:promotion-text-check",
        # [POST] D2a-3: «Text prüfen lassen» — JSON-приёмник кнопки ИИ.
        "promotions:promotion-text-check-ai",
        "site-cblock-photo-edit",
        "site-inline-edit",
        "site-preview-draft",
        "site-share-preview",
        "stays:reports-export",
        "stays:meldescheine-export",  # KA-12 Z-6: CSV-выгрузка, вход — со страницы Kurtaxe
        "stays:stay-create",
        "stays:stay-inline-edit",
        "stays:stay-photo-edit",
        "telegram-connect",
        "telegram-disconnect",
        "verkaeufe-view",
        # KA-12 E2.1: POST-приёмники панели массовых действий списка продаж.
        "verkaeufe-bulk",
        "orders:delivery-notes",
        "verkaeufe-export",  # E2.2: CSV текущего списка (кнопка в тулбаре, только владельцу)
        "sortiment-view",  # SR-1: POST-сеттер вида Kacheln/Liste (кнопки на Sortiment)
        # [302] легаси-редиректы с GET-carry
        "booking:calendar",
        "catalog:product-list",  # SR-1: страница товаров умерла → 302 на Sortiment
        "orders:order-list",
        "site",
        "stays:calendar",
        "stays:today",
        "board",  # X2b: легаси-доска снесена → 302 на Verkäufe
        "jobs:list",  # VF-10: пункт «Aufträge» ведёт прямо на verkaeufe?tab=job;
        # сам URL остался легаси-редиректом X2c для старых ссылок
        "billing-portal",  # редирект в Stripe-портал, не экран
        # [POST] приёмник панели колонок (её UI живёт на «Abläufe»)
        "board-settings",
        "orders:kitchen-board",  # HTMX-партиал поллинга KDS
        # [DOC] генераторы печатных документов (вход — кнопка родного экрана)
        "promotions:shop-poster",
        # [＋] формы создания: вход — кнопка «＋» поверхности продаж
        "stays:stay-new",
        "jobs:new",  # X2c: ручная заявка (приёмник POST схлопнутого списка)
        # [OK] служебное
        "inbox:unread-count",  # JSON-счётчик бейджа
        "palette-search",  # X8: JSON-поиск палитры (не страница)
        "assistant",  # AIS A-0: вход — кнопка «✨» в шапке, главная лёгкого кабинета, мастер
        "assistant-ask",  # AIS A-2: приёмник вопроса шторки (POST, не экран)
        "i18n-translate",  # AIS-5: приёмник «Übersetzen» (POST, не экран)
        "text-draft",  # AIS-7: приёмник «Text vorschlagen» (POST, не экран)
        "assistant-history-clear",  # AIS A-3d: POST «Verlauf löschen», не экран
        "setup-ask",  # STU-19i: вход — плитка главной лёгкого кабинета/Mini App и Ctrl+K
        "setup",  # мастер — собственный хром (_base_setup)
        "setup-offer-scan",  # W4-4: JSON-опрос «Foto lesen» шага мастера (не экран)
        "site-pages",
        "site-preview",
        "site-sections",
    }
)

# X2a: «willkommen/» жил ВНЕ этих префиксов — замок его не видел, и удаление
# маршрута прошло бы мимо инварианта. Добавлен, чтобы класс ловился впредь.
_CABINET_PREFIXES = ("dashboard/", "catalog/", "promotions/", "imports/", "crm/", "willkommen/")


def _cabinet_screen_names():
    from django.urls import get_resolver
    from django.urls.resolvers import URLPattern, URLResolver

    def walk(resolver, prefix="", ns=""):
        for p in resolver.url_patterns:
            if isinstance(p, URLResolver):
                yield from walk(
                    p, prefix + str(p.pattern), ns + (p.namespace + ":" if p.namespace else "")
                )
            elif isinstance(p, URLPattern) and p.name:
                full = prefix + str(p.pattern)
                if not full.startswith(_CABINET_PREFIXES):
                    continue
                if p.pattern.converters or "(" in full or "<" in full:
                    continue
                yield ns + p.name

    return set(walk(get_resolver("config.urls_tenant")))


def test_every_cabinet_screen_listed_or_consciously_excluded():
    """Инвариант X7.3 (принцип §5.5 исследования 2026-08-18): экран без входа из
    навигации = класс дефектов «сирота», с которого начинается Битрикс-каша.
    Новый беспараметрный url кабинета обязан либо попасть в nav_registry
    (палитра/табы), либо быть ОСОЗНАННО добавлен в EXPECTED_UNLISTED с
    категорией. Экраны категории [X4] уходят из списка волной X4."""
    inventory = _cabinet_screen_names()
    listed = {e["url_name"] for e in nav_registry.palette_entries()} | {
        a.url_name for a in nav_registry.ANCHORS
    }
    unlisted = inventory - listed
    assert unlisted == set(EXPECTED_UNLISTED), (
        f"новые не в реестре: {sorted(unlisted - EXPECTED_UNLISTED)}; "
        f"устарели в EXPECTED_UNLISTED: {sorted(EXPECTED_UNLISTED - unlisted)}"
    )


# --- X0: owner-only табы прячутся у сотрудников -------------------------------


def _req_with_role(tenant, role):
    user = get_user_model().objects.create_user(
        username=f"u-{uuid4().hex[:8]}", email=f"{uuid4().hex[:8]}@t.de", password="pw12345678"
    )
    Membership.objects.create(user=user, role=role)
    return SimpleNamespace(tenant=tenant, user=user)


def _settings_menu(tenant, user):
    """R7-1: состав раздела «Einstellungen» так, как его видит этот пользователь
    (таб-бары сняты — единственная поверхность меню)."""
    from apps.core import modules

    section = next(it for it in modules.sidebar_nav(tenant, user) if it["nav_key"] == "settings")
    return [str(c["label"]) for c in section["children"]]


def test_owner_only_entries_hidden_for_staff():
    """X0 (переписан под R7-1): owner-гейт переехал из снесённого тега в
    подменю сайдбара — сотруднику мёртвые экраны (403) не показываем."""
    t = TenantFactory(slug=f"x0-{uuid4().hex[:6]}", name="X0")
    req = _req_with_role(t, Membership.ROLE_STAFF)
    kids = _settings_menu(t, req.user)
    for lbl in ("Team & Zugriff", "Abo & Rechnung", "Recht & Steuern"):
        assert lbl not in kids, lbl
    assert "Mein Geschäft" in kids


def test_owner_only_entries_visible_for_owner_and_failopen_without_user():
    t = TenantFactory(slug=f"x0o-{uuid4().hex[:6]}", name="X0o")
    req = _req_with_role(t, Membership.ROLE_OWNER)
    kids = _settings_menu(t, req.user)
    assert "Team & Zugriff" in kids and "Abo & Rechnung" in kids
    # fail-open: без user (простые рендеры/тесты) показываем всё — доступ
    # держит middleware, скрытие остаётся чистым UX-слоем.
    assert "Team & Zugriff" in _settings_menu(t, None)


def test_owner_only_hidden_in_palette_for_staff():
    t = TenantFactory(slug=f"x0p-{uuid4().hex[:6]}", name="X0p")
    html = Template("{% load cabinet %}{% nav_palette %}").render(
        Context({"request": _req_with_role(t, Membership.ROLE_STAFF)})
    )
    assert "Team &amp; Zugriff" not in html
    # «Sprachen» — не-owner запись settings-хаба, остаётся видимой
    # (якорь «Einstellungen» дедупит запись «Mein Geschäft» по url_name).
    assert "Sprachen" in html


# --- X0: карточка непрочитанных на marketing-home -----------------------------


def test_marketing_home_shows_unread_card():
    from django.contrib.messages.middleware import MessageMiddleware
    from django.contrib.sessions.middleware import SessionMiddleware
    from django.test import RequestFactory

    from apps.core import views as core_views
    from apps.inbox.models import Conversation

    t = TenantFactory(slug=f"x0m-{uuid4().hex[:6]}", name="X0m", business_type="friseur")
    Conversation.objects.create(subject="Frage", unread_for_staff=True)
    req = RequestFactory().get("/dashboard/marketing/")
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.tenant = t
    req.user = get_user_model().objects.create_user(
        username=f"m-{uuid4().hex[:8]}", email=f"m-{uuid4().hex[:8]}@t.de", password="pw12345678"
    )
    # KA-12 E8.6 (осознанная переписка X0): лендинга нет — раздел ведёт прямо в
    # «Nachrichten», где непрочитанное и видно (бейдж — у пункта меню).
    resp = core_views.marketing_home(req)
    assert resp.status_code == 302
    assert resp["Location"] == "/dashboard/inbox/"


# --- X2b: снос легаси-доски не ломает главную у events/jobs-архетипов ---------


def test_home_entry_never_points_to_removed_board():
    """Риск №1 разведки X2: `orders_view._view_url` звался С ГЛАВНОЙ и возвращал
    reverse("board"); после сноса маршрута это дало бы 500 у архетипов, чей
    primary-модуль не booking/stays/catalog (события/заявки/туры). Замок держит
    инвариант: вход всегда резолвится и ведёт на единую страницу продаж."""
    from django.urls import reverse

    from apps.core import orders_view as ov

    for bt in ("events", "handwerker", "tour_operator", "werkstatt", "other"):
        t = TenantFactory(slug=f"x2b-{bt[:6]}-{uuid4().hex[:4]}", name="X2b", business_type=bt)
        assert ov.entry_url_name(t) == "verkaeufe"
        assert reverse(ov.entry_url_name(t)) == "/dashboard/verkaeufe/"
