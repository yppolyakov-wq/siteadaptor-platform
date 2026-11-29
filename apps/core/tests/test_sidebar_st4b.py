"""ST-4b (одобрено 2026-07-19): компактный сайдбар «хабы + Website».

Замки: состав/гейты якорей
(легаси-разметка цела), мобильный таб-бар = первая четвёрка, все url резолвятся.
"""

from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.urls import reverse

from apps.core import modules
from apps.core import views as core_views
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

M6_LEGACY_OBJECTS = True  # FB-33 M6 §4.1: объекты тестов — «не тронуто» (шов, стопка 20)

pytestmark = pytest.mark.django_db

_TOUCHED = {"v": 2, "step": "language", "done": ["start"], "skipped": [], "completed": False}


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _req(tenant, path="/dashboard/"):
    request = RequestFactory().get(path)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant
    o = uuid4().hex[:8]
    request.user = get_user_model().objects.create_user(
        username=f"o-{o}", email=f"o-{o}@t.de", password="pw12345678"
    )
    return request


def test_sidebar_nav_composition_and_urls():
    t = TenantFactory(slug="sb1", name="Sb1", business_type="bakery")
    keys = [it["url_name"] for it in modules.sidebar_nav(t)]
    # V4 (2026-08-03): якорь «Verkäufe» ведёт на единую страницу продаж.
    # W9-9 (Р-3): «Integrationen» ушёл из сайдбара — вкладка Einstellungen.
    # W11-5: якорь «Website» ведёт прямо в Studio (site-home) — страница-лендинг
    # «Site» умерла и осталась только редиректом (nav_key "site" при этом цел).
    assert keys == [
        "dashboard",
        "verkaeufe",
        "sellable-manage",
        "marketing-home",
        "site-home",
        # KA-12 E8.3: «Finanzen» — у тенанта без disabled_modules активны все модули
        "finance:journal",
        "einstellungen-home",
    ]
    for it in modules.sidebar_nav(t):
        reverse(it["url_name"])  # каждый якорь резолвится


def test_sidebar_nav_gates():
    # X0 (cabinet-cleanup-2026-08-19, осознанная переписка): promotions выключен,
    # но живы другие модули хаба (inbox/reviews/…) → якорь Marketing ОСТАЁТСЯ —
    # иначе отель терял единственный вход к сообщениям клиентов (гейт-баг
    # исследования 2026-08-18 §3). «Angebote» остаётся всегда (catalog — core).
    t = TenantFactory(
        slug="sb2",
        name="Sb2",
        disabled_modules=["catalog", "booking", "stays", "events", "promotions"],
    )
    keys = [it["url_name"] for it in modules.sidebar_nav(t)]
    assert "marketing-home" in keys
    assert "verkaeufe" in keys and "einstellungen-home" in keys and "sellable-manage" in keys


def test_sidebar_marketing_hidden_only_without_any_hub_module():
    # Якорь Marketing гаснет, только когда выключены ВСЕ модули его хаба.
    t = TenantFactory(
        slug="sb2b",
        name="Sb2b",
        disabled_modules=[
            "promotions",
            "reviews",
            "crm",
            "loyalty",
            "inbox",
            "telegram",
            "publishing",
            "blog",
        ],
    )
    keys = [it["url_name"] for it in modules.sidebar_nav(t)]
    assert "marketing-home" not in keys


def test_sidebar_hotel_default_sees_marketing_and_messages():
    # Гейт-баг исследования 2026-08-18: у отеля promotions выключен по умолчанию,
    # но inbox/reviews активны — вход к сообщениям обязан быть; «Nachrichten» —
    # первый подпункт якоря со своим бейджем.
    from apps.core.modules import default_disabled_for

    t = TenantFactory(
        slug="sbh",
        name="SbH",
        business_type="hotel",
        disabled_modules=default_disabled_for("hotel"),
    )
    nav = {it["url_name"]: it for it in modules.sidebar_nav(t)}
    assert "marketing-home" in nav
    children = nav["marketing-home"]["children"]
    # R7-1 (осознанная переписка): первым подпунктом идёт ОБЗОР раздела —
    # клик по разделу раскрывает меню, а не уводит на страницу. Вход к
    # сообщениям и бейдж остаются (смысл прежнего замка).
    # KA-12 E8.6 (осознанная переписка R7-1): лендинга больше нет — раздел ведёт
    # на свой первый активный экран, «Nachrichten» с бейджем стоит первой.
    assert nav["marketing-home"]["target"] == "inbox:list"
    assert children[0]["url_name"] == "inbox:list"
    assert children[0].get("badge") == "inbox"


def test_compact_sidebar_renders_on_dashboard():
    t = TenantFactory(
        schema_name="tenant_sb4",
        slug="sb4",
        name="Sb4",
        business_type="bakery",
        site_config={"onboarding": dict(_TOUCHED)},
    )
    html = core_views.dashboard(_req(t, "/dashboard/")).content.decode()
    # AB1-групп больше нет; R7-1: «Mein Geschäft» — законный подпункт раздела
    # «Einstellungen», проверяем отсутствие ГРУППОВЫХ ЗАГОЛОВКОВ классик-меню.
    assert "nav-group" not in html
    # KA-12 E8.6: лендинга Marketing нет — раздел открывается подменю, первым
    # пунктом «Nachrichten» (адрес /dashboard/marketing/ остаётся 302 на него).
    assert 'href="/dashboard/inbox/"' in html
    # KA-12 E8.6: «Integrationen» — секция страницы каналов, не пункт меню.
    assert 'href="/dashboard/integrationen/"' not in html
    assert "data-inbox-badge" in html  # бейдж переехал на Marketing-якорь


def test_sales_anchor_respects_orders_view_default():
    """V4 (2026-08-03): якорь «Verkäufe» сайдбара ведёт на единую страницу
    продаж для ЛЮБОГО архетипа; легаси-маппинг (отель→Belegungsplan, магазин→
    список) закреплён в test_orders_view. Сайдбар
    рендерится легаси-веткой AB1 и якоря verkaeufe не несёт."""
    hotel = TenantFactory(
        slug="sbho", name="SbHo", business_type="hotel", disabled_modules=["events", "booking"]
    )
    item = next(it for it in modules.sidebar_nav(hotel) if it["url_name"] == "verkaeufe")
    assert item["nav_key"] == "board"  # общий якорь «Verkäufe» единой страницы

    shop = TenantFactory(
        slug="sbsh",
        name="SbSh",
        business_type="shop",
        disabled_modules=["events", "booking", "stays", "jobs"],
    )
    item = next(it for it in modules.sidebar_nav(shop) if it["url_name"] == "verkaeufe")
    assert item["nav_key"] == "board"


# --- SM-4 (решение владельца 2026-08-11): подпункты разделов «слайдером» -------


def test_sidebar_children_composition():
    """Подпункты якоря = advanced-состав его хабов (единый реестр W8).

    R2 (редизайн B, осознанная переписка): ящик «Erweitert» снят со страниц —
    складская группа ВЕРНУЛАСЬ подпунктами «Sortiment» (утверждённая структура:
    каждая страница живёт ровно в одном месте, вход — сайдбар/палитра).
    «Verkäufe» держит рабочие входы дня ПЕРЕД отчётной группой.
    """
    t = TenantFactory(slug="sbc1", name="SbC", business_type="restaurant", disabled_modules=[])
    by_anchor = {it["url_name"]: it["children"] for it in modules.sidebar_nav(t)}

    assert by_anchor["dashboard"] == []
    # SH-14/15 (фидбэк владельца 2026-08-20, осознанное дополнение состава):
    # «Kunden» и «Lieferungen» — подпункты продаж; оба ведут на страницу продаж
    # (разные вкладка/фильтр), поэтому дедуп подпунктов — по (url_name, query).
    assert [(c["url_name"], c["query"]) for c in by_anchor["verkaeufe"]] == [
        # R7-1: первым — обзор раздела, затем ВЕСЬ состав хаба (main+advanced)
        ("verkaeufe", ""),
        # VF-10: «Aufträge» — прямая ссылка на вкладку (был jobs:list → 302; у
        # архетипов с одним направлением клик выглядел мёртвым)
        ("verkaeufe", "?tab=job"),
        # KA-12 E8.2 (осознанная переписка): настройки записи и дубль «Abläufe»
        # переехали в Einstellungen, «Kunden» — вкладка страницы продаж.
        ("stays:checkins", ""),
        ("orders:kitchen", ""),  # гастро-тип: гейт business_types пропускает
        # KA-12 WR-7 (осознанное дополнение): «Produktion» — продуктовый тип (пекарня/кафе…)
        ("orders:production", ""),
        # KA-12 GA-6 (осознанное дополнение): «Tischplan» зала — гастро-тип со столами
        ("booking:tischplan", ""),
        # R7-3: доставка и оплаты — свои страницы (были фильтром/столбцом)
        ("orders:deliveries", ""),
        # KA-12 E8.3: оплаты и отчёты переехали в раздел «Finanzen» (замок ниже).
    ]
    assert [c["url_name"] for c in by_anchor["finance:journal"]] == [
        "payments-page",
        "promotions:analytics",
        "stays:reports",
        "stays:kurtaxe",  # KA-12 Z-6
        "finance:journal",
        "finance:invoices",
        "finance:expenses",
        "finance:ergebnis",
        "finance:offene",
        "finance:bank",
    ]
    site = [c["url_name"] for c in by_anchor["site-home"]]
    # DL-7b (осознанное дополнение): «Design» — переключатель шаблонов вне Studio.
    # M21.1: «Weiterleitungen» — подпункт Website сразу после SEO.
    # STU-19d (осознанно): «Seitenvorlagen» — шаблоны всех страниц, рядом с «Design».
    # FB-27 R8c (решение владельца 2026-11-11, осознанная переписка): пункта «Studio» в
    # меню нет — раздел открывает «Design», Студия открывается кнопкой «Auf der Seite
    # bearbeiten» из «Seitenaufbau» и с витрины.
    assert site == [
        "design",
        # FB-23c (осознанное дополнение): меню сайта — вход из сайдбара, не только из Studio
        "site-menu",
        # FB-27 R4 (решение владельца): «Seitenvorlagen» снесены — настройки типа
        # страницы живут в «Seitenaufbau»
        "site-schema",
        "site-seo",
        # FB-29.2 (решение владельца 2026-11-13, осознанное дополнение): библиотека баннеров
        "site-banners",
        # M21.6 (осознанное дополнение): свои страницы сайта — перед переадресациями
        "content-pages",
        "site-redirects",
        "domains",
        "media-library",
    ]
    ang = [c["url_name"] for c in by_anchor["sellable-manage"]]
    assert ang == [
        "sellable-manage",  # R7-1: обзор раздела первым (SR-1: «Produkte» умер)
        "booking:services",
        "stays:units",
        # KA-12 Z-3 (О-9, осознанное дополнение): цены и ограничения по дням
        "stays:price-calendar",
        # UX-D D4.1 (осознанное дополнение): тарифы — свой экран
        "stays:rate-plans",
        "events:list",
        "events:tour-list",
        "catalog:category-list",
        # FB-24b (осознанное дополнение): типы опций магазина — рядом с категориями
        "catalog:option-list",
        # FB-16 (осознанно снято): шаблоны страниц — только в Website
        "collections:list",
        # R2: складская группа — подпункты Sortiment (ящика на страницах нет)
        "stock",
        "purchasing",
        "catalog:combo-list",
        "imports:start",
    ]
    sett = [c["url_name"] for c in by_anchor["einstellungen-home"]]
    # X2a: «Integrationen» стал подпунктом (был доступен с первого экрана только
    # хаб-плиткой главной, которую X2a удалил как дубль сайдбара).
    # R7-1: подменю несёт ВЕСЬ состав настроек — прежде main-часть жила
    # таб-баром на странице (дубль меню, фидбэк владельца 2026-08-24).
    # KA-12 E8.4: подменю идёт группами (Geschäft · Verkauf · Termine · Zimmer ·
    # Kanäle · System) — порядок задаёт SUBMENU_GROUPS, внутри группы — реестр.
    assert sett == [
        "einstellungen-home",  # SR-5: обзор раздела первым (авто-вставка якоря)
        "settings",
        "languages",
        "betriebsferien",  # KA-12 E4.1a: закрытие бизнеса — у каждого
        "legal-docs",
        "team",
        "stock-settings",  # UX-D D6.2b (осознанное дополнение): настройки склада
        "verkauf-oeffnen",  # AIS W4-5a: вопросы перед полным экраном оплаты
        "payment-settings",
        "ablaeufe",
        "extras",
        "booking:resources",
        "booking:booking-rules",  # UX-D D2.1 (осознанное дополнение): правила записи
        "booking:availability",
        "stays:price-rules",  # UX-D D4.2 (осознанное дополнение): правила цены номеров
        "stays:stay-settings",  # UX-D D4.3 (осознанное дополнение): «Unterkunft»
        "stays:channels",
        "notifications-settings",
        # KA-12 E8.4/E8.6: свой бот — канал; «Integrationen» — секция страницы каналов
        "telegram-settings",
        "promotions:campaign-automation",  # UX-D D8.2 (осознанное дополнение): авто-рассылки
        "billing",
        "modules",
        "finder-settings",
        "support:help",
    ]
    # каждый подпункт резолвится (инвариант W8 держит и это, но локально быстрее)
    for children in by_anchor.values():
        for c in children:
            reverse(c["url_name"])


def test_sidebar_children_module_gates():
    """Гейты подпунктов: без модуля stays нет «Berichte», без finance —
    «Finanzen», без analytics — «Auswertungen». KA-12 E8.2: «Abläufe» —
    подпункт Einstellungen (в продажах — кнопка тулбара)."""
    t = TenantFactory(
        slug="sbc2",
        name="SbG",
        business_type="bakery",
        disabled_modules=["stays", "finance", "analytics"],
    )
    verk = {
        c["url_name"]
        for it in modules.sidebar_nav(t)
        if it["url_name"] == "verkaeufe"
        for c in it["children"]
    }
    assert "stays:reports" not in verk
    assert "finance:journal" not in verk
    assert "promotions:analytics" not in verk
    assert "ablaeufe" not in verk
    sett = {
        c["url_name"]
        for it in modules.sidebar_nav(t)
        if it["url_name"] == "einstellungen-home"
        for c in it["children"]
    }
    assert "ablaeufe" in sett


def test_sidebar_renders_children_slider():
    """Рендер: блок подпунктов свёрнут (hidden) у неактивного раздела, раскрыт
    у активного; шеврон-кнопка с data-nav-toggle; подпункты несут data-label
    (фильтр поиска меню их находит)."""
    t = TenantFactory(
        slug="sbc3",
        name="SbR",
        business_type="hotel",
        disabled_modules=[],
        site_config={"onboarding": {"step": 7, "skipped": [], "completed": True}},
    )
    html = core_views.dashboard(_req(t)).content.decode()
    # на Übersicht раздел Verkäufe неактивен → его блок подпунктов hidden
    assert 'data-nav-children="board"' in html
    import re as _re

    m = _re.search(r'data-nav-children="board"[^>]*class="([^"]+)"', html)
    assert m and "hidden" in m.group(1)
    assert 'data-nav-toggle="board"' in html
    # подпункт с data-label — участвует в поиске меню
    assert "Auswertungen" in html
    # активный раздел (сама Übersicht подпунктов не имеет — проверяем на
    # странице продаж: её блок раскрыт)
    html2 = core_views.verkaeufe(_req(t, "/dashboard/verkaeufe/")).content.decode()
    m2 = _re.search(r'data-nav-children="board"[^>]*class="([^"]+)"', html2)
    assert m2 and "hidden" not in m2.group(1)


def test_child_highlight_is_url_based_single():
    """VF-7a (фидбэк 2026-08-24 «выбелены оба»): подпункты, делящие nav_key
    (booking:resources + booking:availability; обзор Marketing + Действия),
    подсвечиваются ПО URL — активен ровно один."""
    from django.test import RequestFactory
    from django.urls import reverse

    from apps.core.context import modules_nav

    t = TenantFactory(slug="hlt", name="H", business_type="friseur")

    def _actives(path):
        req = RequestFactory().get(path)
        req.tenant = t
        nav = modules_nav(req)
        out = []
        for it in nav["nav_compact"]:
            out += [c["url_name"] for c in it.get("children", []) if c.get("active")]
        return out

    assert _actives(reverse("booking:availability")) == ["booking:availability"]
    assert _actives(reverse("booking:resources")) == ["booking:resources"]
    acts = _actives(reverse("promotions:promotion-list"))
    assert acts == ["promotions:promotion-list"]


def test_child_highlight_query_beats_plain_path():
    """VF-10 (фидбэк 2026-08-25 «Заявки не нажимается»): на вкладке
    /verkaeufe/?tab=job горит «Aufträge» (query-совпадение), а НЕ обзорный
    «Verkäufe» вместе с ним; без query — наоборот, только обзор. Иначе клик
    по «Заявкам» не давал видимого отклика (подсветка не переезжала).
    Тип — werkstatt: направлений два (Termine + Aufträge), пункт-вкладка
    виден (у одно-направленных его прячет VF-11)."""
    from django.test import RequestFactory

    from apps.core.context import modules_nav

    t = TenantFactory(slug="hlq", name="Hq", business_type="werkstatt")

    def _lit(path):
        req = RequestFactory().get(path)
        req.tenant = t
        out = []
        for it in modules_nav(req)["nav_compact"]:
            out += [
                (c["url_name"], c.get("query") or "")
                for c in it.get("children", [])
                if c.get("active")
            ]
        return out

    assert _lit("/dashboard/verkaeufe/?tab=job") == [("verkaeufe", "?tab=job")]
    assert _lit("/dashboard/verkaeufe/") == [("verkaeufe", "")]


def test_solo_direction_tab_child_hidden():
    """VF-11 (фидбэк 2026-08-25 «внутри одно и то же»): у бизнеса с ОДНИМ
    направлением продаж (catering — только заявки) подпункт «Aufträge»
    (?tab=job) — дубль обзора «Verkäufe» и не показывается; у бизнеса с
    несколькими (werkstatt: Termine + Aufträge) — остаётся прямым входом
    во вкладку. «?tab=kunden» — не направление, живёт у всех."""
    from apps.core.modules import default_disabled_for

    def _tabs(business_type):
        t = TenantFactory(
            slug=f"solo-{business_type[:6]}",
            name="S",
            business_type=business_type,
            disabled_modules=list(default_disabled_for(business_type)),
        )
        by_anchor = {it["url_name"]: it.get("children", []) for it in modules.sidebar_nav(t)}
        return [(c["url_name"], c.get("query") or "") for c in by_anchor.get("verkaeufe", [])]

    catering = _tabs("catering")
    assert ("verkaeufe", "?tab=job") not in catering  # дубль спрятан
    # KA-12 E8.2: «Kunden» — не пункт меню продаж (вкладка страницы осталась).
    assert ("verkaeufe", "?tab=kunden") not in catering
    werkstatt = _tabs("werkstatt")
    assert ("verkaeufe", "?tab=job") in werkstatt  # два направления → вход нужен


@pytest.mark.parametrize(
    "business_type",
    [c[0] for c in Tenant.BUSINESS_TYPES],
)
def test_verkaeufe_children_no_duplicate_targets(business_type):
    """VF-11-свод (запрос владельца «проверь остальные архетипы»): у КАЖДОГО из
    16 типов на честном пресете подпункты якоря «Verkäufe» ведут на РАЗНЫЕ
    адреса (никакие два не открывают одну страницу), а подпункт-вкладка
    направления (?tab=<kind>) существует только при ≥2 направлениях продаж."""
    from apps.core import sales_page, transactions
    from apps.core.modules import default_disabled_for

    t = TenantFactory(
        slug=f"vd-{business_type[:8]}-{uuid4().hex[:4]}",
        name="VD",
        business_type=business_type,
        disabled_modules=list(default_disabled_for(business_type)),
    )
    kinds = sales_page.visible_kinds(t)
    by_anchor = {it["url_name"]: it.get("children", []) for it in modules.sidebar_nav(t)}
    targets = []
    for c in by_anchor.get("verkaeufe", []):
        targets.append((reverse(c["url_name"]), c.get("query") or ""))
    assert len(targets) == len(set(targets)), f"{business_type}: дубли целей {targets}"
    for _url, q in targets:
        if q.startswith("?tab=") and q[5:] in transactions.KIND_MODULE:
            assert len(kinds) >= 2, f"{business_type}: вкладка {q} при одном направлении"
