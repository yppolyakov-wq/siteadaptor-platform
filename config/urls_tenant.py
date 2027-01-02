"""URL routes для TENANT schema ({slug}.siteadaptor.de и custom-домены).

Эти урлы видны на субдоменах конкретного бизнеса. Django admin сюда НЕ
включён — он только на public (см. urls_public). Дашборд владельца — это
отдельный HTMX-UI (Sprint 2), а не Django admin.
"""

from django.conf import settings
from django.urls import include, path

from apps.aggregator.owner_views import freshness_confirm as freshness_confirm_view
from apps.aggregator.owner_views import portal_stats as portal_stats_view
from apps.billing import views as billing_views
from apps.booking import public_views as booking_public
from apps.collections import public_views as collections_public
from apps.community import views as community_views
from apps.core import (
    assistant_views,
    banner_views,
    confirmation_views,
    content_page_views,
    extras_pages,
    health,
    lite_cabinet,
    not_found_views,
    owner_login,
    page_templates,
    tg_login,
    translate_views,
)
from apps.core.demo_switch import demo_design_switch
from apps.core.design_page import design_view
from apps.core.media_views import serve_media
from apps.core.redirects_views import (
    redirect_delete,
    redirects_export,
    redirects_import,
    redirects_view,
)
from apps.core.settings_home import einstellungen_home
from apps.core.setup_google import setup_google as setup_google_view
from apps.core.site_schema_views import site_schema_view
from apps.core.storefront_profile import redirect_if_aktionen as _aktionen
from apps.core.team import team_invite, team_join, team_member, team_view
from apps.core.views import (
    ablaeufe_view,
    betriebsferien_view,
    board,
    board_settings,
    dashboard,
    deal_advance_invoice,
    deal_billing_edit,
    deal_customer_edit,
    deal_discount_edit,
    deal_external_edit,
    deal_invoice,
    deal_link_view,
    deal_pay_link,
    deal_refund,
    deal_unlink_view,
    domain_add,
    domain_remove,
    domain_verify,
    domains_view,
    extras_view,
    finder_settings,
    google_reviews_settings,
    home_builder_view,
    integrations_home,
    integrations_telegram_activate,
    kanban_action,
    languages_view,
    legal_docs_view,
    marketing_home,
    media_library,
    menu_builder_view,
    modules_view,
    next_step_hide,
    notifications_settings,
    pages_view,
    palette_search,
    payment_settings,
    payments_page,
    platform_bot_connect,
    platform_bot_disconnect,
    sales_bulk_action,
    sales_export_csv,
    sections_view,
    sellable_manage,
    sellable_sold_out,
    sellable_visibility,
    seo_settings_view,
    set_cabinet_lang_view,
    set_presence_view,
    settings_view,
    setup_offer_photo_state,
    setup_view,
    share_preview_issue,
    site_cblock_photo_edit,
    site_inline_edit,
    site_preview,
    site_preview_draft,
    site_view,
    sortiment_view_set,
    status_labels_save,
    status_manager,
    status_manager_save,
    transitions_save,
    verkaeufe,
    verkaeufe_view_set,
    verkauf_oeffnen,
    zusatzverkaeufe,
)
from apps.core.window_link_views import site_schema_open
from apps.events import public_views as events_public
from apps.events import views as events_views
from apps.inbox import public_views as inbox_public
from apps.inventory.book_views import stock_book as stock_book_view
from apps.inventory.views import stock as stock_view
from apps.inventory.views import stock_settings as stock_settings_view
from apps.inventory.views_purchasing import maengel_pdf, purchasing_view
from apps.jobs import public_views as jobs_public
from apps.loyalty import public_views as loyalty_public
from apps.orders import public_views as orders_public
from apps.orders import shipping_views  # SHP-3
from apps.promotions import assistant_views as promotions_assistant
from apps.promotions import public_views
from apps.publishing import views as publishing_views
from apps.stays import public_views as stays_public
from apps.telegram import public_views as telegram_public
from apps.telegram import views as telegram_views
from apps.tenants.demo_images import demo_image_view

urlpatterns = [
    path("accounts/", include("allauth.urls")),
    # PR-IMG: локальные демо-фото (тематические SVG) — самодостаточно, без внешних
    # сервисов (GDPR-чисто). Демо-киты ссылаются сюда вместо loremflickr.
    path("medien/demo.svg", demo_image_view, name="demo-image"),
    path("health/", health.liveness, name="health"),
    path("health/ready/", health.readiness, name="health-ready"),
    # --- Кабинет владельца (под логином) ---
    path("dashboard/", dashboard, name="dashboard"),
    # Onboarding-Wizard (Track D / D0c; B.4 линейный ≤10): пошаговая настройка после
    # регистрации. X2a: алиас `/willkommen/` удалён — на него не вело ни одной
    # ссылки, а строковые префиксы в middleware приходилось поддерживать вручную.
    path("dashboard/setup/", setup_view, name="setup"),
    # AIS-W W4-4: опрос «Foto der Speisekarte wird gelesen» (JSON, без строк)
    path(
        "dashboard/setup/foto/",
        setup_offer_photo_state,
        name="setup-offer-scan",
    ),
    # AIS W4-3: «Bei Google suchen» в шаге «Firma» (поиск/выбор/применение, PRG)
    path("dashboard/setup/google/", setup_google_view, name="setup-google"),
    path("dashboard/settings/", settings_view, name="settings"),
    # T-8.23c: лёгкий кабинет «Nur Aktionen»
    path("dashboard/geschaeft/", lite_cabinet.lite_business, name="lite-business"),
    path("dashboard/teilen/", lite_cabinet.lite_share, name="lite-share"),
    path("dashboard/sichtbarkeit/", lite_cabinet.lite_visibility, name="lite-visibility"),
    path("dashboard/anfragen/", lite_cabinet.lite_requests, name="lite-requests"),
    # STU-19i: the setup helper on its own screen (lite cabinet + Telegram Mini App)
    path("dashboard/anlegen/", lite_cabinet.setup_ask, name="setup-ask"),
    path("dashboard/assistent/", assistant_views.assistant_view, name="assistant"),  # AIS A-0
    # AIS A-2: «✨ KI fragen» (POST) и опрос ответа (GET, фрагмент)
    path("dashboard/assistent/frage/", assistant_views.assistant_ask, name="assistant-ask"),
    # AIS-5: «🌐 Übersetzen» в переключателе языка ввода (JSON, ничего не пишет)
    path("dashboard/uebersetzen/", translate_views.i18n_translate_start, name="i18n-translate"),
    path(
        "dashboard/uebersetzen/<str:job>/",
        translate_views.i18n_translate_result,
        name="i18n-translate-result",
    ),
    # AIS-7: «✨ Text vorschlagen» из сохранённых фактов (JSON, ничего не пишет)
    path("dashboard/text-vorschlagen/", translate_views.text_draft_start, name="text-draft"),
    path(
        "dashboard/text-vorschlagen/<str:job>/",
        translate_views.text_draft_result,
        name="text-draft-result",
    ),
    path(
        "dashboard/assistent/frage/<str:job>/",
        assistant_views.assistant_answer,
        name="assistant-answer",
    ),
    # AIS A-4a: «Alles übernehmen» / «Rückgängig» пакета помощника (POST)
    path(
        "dashboard/assistent/frage/<str:job>/uebernehmen/",
        assistant_views.assistant_apply,
        name="assistant-apply",
    ),
    # AIS A-5b: ответ на уточняющий вопрос помощника (кнопка-вариант, POST)
    path(
        "dashboard/assistent/frage/<str:job>/antwort/",
        assistant_views.assistant_reply,
        name="assistant-reply",
    ),
    # AIS A-5d: «An den Support senden» из поля помощника (POST)
    path(
        "dashboard/assistent/frage/<str:job>/support/",
        assistant_views.assistant_escalate,
        name="assistant-escalate",
    ),
    path(
        "dashboard/assistent/frage/<str:job>/rueckgaengig/",
        assistant_views.assistant_undo,
        name="assistant-undo",
    ),
    # AIS A-3d: «Verlauf löschen» (POST, только свои строки)
    path(
        "dashboard/assistent/verlauf/loeschen/",
        assistant_views.assistant_history_clear,
        name="assistant-history-clear",
    ),
    # UD4-2: кабинет «Benachrichtigungen» — каналы email/Telegram per-событие.
    path(
        "dashboard/settings/notifications/",
        notifications_settings,
        name="notifications-settings",
    ),
    path(
        "dashboard/settings/notifications/telegram/connect/",
        platform_bot_connect,
        name="platform-bot-connect",
    ),
    path(
        "dashboard/settings/notifications/telegram/disconnect/",
        platform_bot_disconnect,
        name="platform-bot-disconnect",
    ),
    # L2 (Волна L): кабинет «Sprachen» — включение языков витрины + дефолт.
    path("dashboard/settings/languages/", languages_view, name="languages"),
    path(
        "dashboard/settings/betriebsferien/",
        betriebsferien_view,
        name="betriebsferien",
    ),
    # FD-3-lite: тумблер+превью Finder (вкладка Marketing-хаба «Erweitert»).
    path("dashboard/finder/", finder_settings, name="finder-settings"),
    # W4-3: единый экран «Zahlung & Versand» (свод оплаты/доставки).
    path("dashboard/settings/payments/", payment_settings, name="payment-settings"),
    # SHP-3: способы доставки — форма (шторка), включение, порядок
    path(
        "dashboard/settings/versand/neu/",
        shipping_views.shipping_method_new,
        name="shipping-method-new",
    ),
    path(
        "dashboard/settings/versand/<uuid:pk>/",
        shipping_views.shipping_method_edit,
        name="shipping-method-edit",
    ),
    path(
        "dashboard/settings/versand/<uuid:pk>/aktiv/",
        shipping_views.shipping_method_toggle,
        name="shipping-method-toggle",
    ),
    path(
        "dashboard/settings/versand/<uuid:pk>/reihenfolge/",
        shipping_views.shipping_method_move,
        name="shipping-method-move",
    ),
    path(
        "dashboard/settings/versand/bisher/<str:kind>/",
        shipping_views.shipping_legacy_toggle,
        name="shipping-legacy",
    ),
    # AIS W4-5a: «Verkauf öffnen» — вопросы по направлению вместо форм
    path("dashboard/verkauf-oeffnen/", verkauf_oeffnen, name="verkauf-oeffnen"),
    path("dashboard/naechster-schritt/spaeter/", next_step_hide, name="next-step-hide"),
    # GK-11: Place ID + кэш Google-рейтинга (карточка Integrationen).
    path(
        "dashboard/settings/google-bewertungen/",
        google_reviews_settings,
        name="google-reviews-settings",
    ),
    # L5/E-2: кабинет «Recht» — правовые тексты per-locale (LegalDoc) + AGB.
    path("dashboard/recht/", legal_docs_view, name="legal-docs"),
    # W9-8: «Abläufe» — имена статусов/переходы/колонки доски в одном месте.
    path("dashboard/ablaeufe/", ablaeufe_view, name="ablaeufe"),
    # W12-1: «Ansicht» — режим кабинета (Einfach/Experte + что скрыто).
    # W9-10: «Team & Zugriff» (owner-only через middleware) + публичное принятие инвайта.
    path("dashboard/settings/team/", team_view, name="team"),
    path("dashboard/settings/team/einladen/", team_invite, name="team-invite"),  # UX-D D6.6
    path("dashboard/settings/team/<uuid:pk>/", team_member, name="team-member"),
    path("team/beitreten/<str:token>/", team_join, name="team-join"),
    # T-8.5: вход владельца без пароля + подтверждение почты «Aktion in 3 Klicks».
    path(
        "start/bestaetigen/<str:signed>/",
        owner_login.owner_confirm_email,
        name="owner-confirm-email",
    ),
    path(
        "start/bestaetigung-senden/", owner_login.owner_confirm_resend, name="owner-confirm-resend"
    ),
    # T-8.30: вход из Telegram Mini App (только лёгкие экраны, 12 ч).
    path("tg/start/<str:token>/", tg_login.tg_start, name="tg-start"),
    path("tg/nur-in-der-app/", tg_login.tg_lite_info, name="tg-lite-info"),
    path("start/<str:token>/", owner_login.owner_start, name="owner-start"),
    path("anmelden/link/", owner_login.owner_link_request, name="owner-login-link"),
    path("dashboard/extras/", extras_view, name="extras"),
    path("dashboard/extras/neu/", extras_pages.extra_new, name="extra-new"),  # UX-D D6.1
    path("dashboard/extras/<uuid:pk>/", extras_pages.extra_edit, name="extra-edit"),
    # Конструктор витрины v1 (Track C2).
    path("dashboard/site/", site_view, name="site"),
    # DL-7b: переключатель шаблонов вне Studio (подпункт Website).
    path("dashboard/design/", design_view, name="design"),
    # FB-25: схема блоков всех типов страниц + уменьшенная живая страница
    path("dashboard/site/aufbau/", site_schema_view, name="site-schema"),
    # FB-33 M4: ⚙ Студии — путь канвы и ключ секции → окно блока (GET, только 302)
    path("dashboard/site/aufbau/oeffnen/", site_schema_open, name="site-schema-open"),
    # STU-19b: page settings of a section in the cabinet (one writer: page_settings).
    path(
        "dashboard/seitenvorlagen/sortiment/",
        page_templates.page_templates_sortiment,
        name="page-templates-sortiment",
    ),
    # STU-19d: the same tab for offers, and one screen for every page of the site.
    path(
        "dashboard/seitenvorlagen/aktionen/",
        page_templates.page_templates_aktionen,
        name="page-templates-aktionen",
    ),
    path(
        "dashboard/seitenvorlagen/",
        page_templates.page_templates_website,
        name="page-templates-website",
    ),
    path("dashboard/site/home/", home_builder_view, name="site-home"),
    # STU-3: точечные чтение/запись объектного уровня настройки (охват «только здесь»)
    # — мимо большой формы билдера, чтобы промах в её контролах не трогал чужие модели.
    path("dashboard/site/menu/", menu_builder_view, name="site-menu"),
    path("dashboard/site/seo/", seo_settings_view, name="site-seo"),
    # M21.1: старые адреса после переезда (301/410 на 404 витрины).
    # M21.6: свои страницы сайта (создать · изменить · удалить).
    # FB-29.2: библиотека баннеров (список · новый · изменить · удалить с вопросом).
    path("dashboard/site/banner/", banner_views.banner_list, name="site-banners"),
    path("dashboard/site/banner/neu/", banner_views.banner_new, name="site-banner-new"),
    path("dashboard/site/banner/<uuid:pk>/", banner_views.banner_edit, name="site-banner-edit"),
    path(
        "dashboard/site/banner/<uuid:pk>/loeschen/",
        banner_views.banner_delete,
        name="site-banner-delete",
    ),
    path("dashboard/site/seiten/", content_page_views.pages_list, name="content-pages"),
    path("dashboard/site/seiten/neu/", content_page_views.page_new, name="content-page-new"),
    path(
        "dashboard/site/seiten/bild/",
        content_page_views.page_image_upload,
        name="content-page-image",
    ),
    path(
        "dashboard/site/seiten/bild/zuschneiden/",
        content_page_views.page_image_crop,
        name="content-page-image-crop",
    ),
    path(
        "dashboard/site/seiten/medien/",
        content_page_views.page_media_list,
        name="content-page-media",
    ),
    path(
        "dashboard/site/seiten/<uuid:pk>/", content_page_views.page_edit, name="content-page-edit"
    ),
    # M21.10: системные страницы (Über uns, Versand) и правовые тексты — тоже в «Seiten».
    path(
        "dashboard/site/seiten/system/<slug:slug>/",
        content_page_views.page_system,
        name="content-page-system",
    ),
    path(
        "dashboard/site/seiten/recht/<slug:kind>/",
        content_page_views.legal_page_edit,
        name="legal-page-edit",
    ),
    path(
        "dashboard/site/seiten/<uuid:pk>/loeschen/",
        content_page_views.page_delete,
        name="content-page-delete",
    ),
    path("dashboard/site/weiterleitungen/", redirects_view, name="site-redirects"),
    path("dashboard/site/weiterleitungen/import/", redirects_import, name="site-redirects-import"),
    path(
        "dashboard/site/weiterleitungen/export.csv",
        redirects_export,
        name="site-redirects-export",
    ),
    path(
        "dashboard/site/weiterleitungen/<uuid:pk>/loeschen/",
        redirect_delete,
        name="site-redirect-delete",
    ),
    path("dashboard/site/sections/", sections_view, name="site-sections"),
    path("dashboard/site/pages/", pages_view, name="site-pages"),
    path("dashboard/site/preview/", site_preview, name="site-preview"),
    path("dashboard/site/preview/draft/", site_preview_draft, name="site-preview-draft"),
    # A4: выпуск share-ссылки на снапшот черновика (read-only превью).
    path("dashboard/site/share-preview/", share_preview_issue, name="site-share-preview"),
    path("dashboard/site/preview/edit/", site_inline_edit, name="site-inline-edit"),
    # UC6-4: замена фото C-блока прямо на канве превью (multipart).
    path("dashboard/site/cblock-photo/", site_cblock_photo_edit, name="site-cblock-photo-edit"),
    # Модули кабинета (Track D / D0b): тумблеры опциональных блоков.
    path("dashboard/modules/", modules_view, name="modules"),
    # W3-fix: переключатель Einfach/Experte из шапки (работает с любой страницы).
    # Страховка редизайна (трек ST): тумблер «Klassische Ansicht» (на «Funktionen»).
    # LS-2: режим присутствия «Jetzt erreichbar» (auto/on/off, targeted-write).
    path("dashboard/presence/", set_presence_view, name="set-presence"),
    # ST-4a: лендинг «Integrationen» (карточки-входы; хаб-плитка главной).
    path("dashboard/integrationen/", integrations_home, name="integrations-home"),
    # T-8.29: путь НЕ под /dashboard/telegram/ — тот гейтит модуль и отдал бы 404.
    path(
        "dashboard/integrationen/telegram-aktivieren/",
        integrations_telegram_activate,
        name="integrations-telegram-activate",
    ),
    # X8: поиск по данным для палитры Ctrl+K (JSON; login_required во вьюхе).
    path("dashboard/palette-search/", palette_search, name="palette-search"),
    # ST-6a: Marketing-центр (лендинг: карточки ROI-порядка + обзор напоминаний
    # + панель результатов).
    path("dashboard/marketing/", marketing_home, name="marketing-home"),
    # В5 V5-3: результаты каталога города для владельца.
    path("dashboard/stadtportal/", portal_stats_view, name="portal-stats"),
    # Г3: «Alles noch aktuell» — НЕ под /stadtportal/ (owner-only): подтверждать могут
    # и сотрудники.
    path(
        "dashboard/stadtkatalog-aktuell/",
        freshness_confirm_view,
        name="city-freshness-confirm",
    ),
    # R7-3: оплаты отдельной поверхностью (фидбэк владельца 2026-08-24)
    path("dashboard/zahlungen/", payments_page, name="payments-page"),
    path("dashboard/cabinet-lang/", set_cabinet_lang_view, name="set-cabinet-lang"),
    # Self-service custom-домены бизнеса (P2): заявка + DNS-подтверждение.
    path("dashboard/domains/", domains_view, name="domains"),
    path("dashboard/domains/add/", domain_add, name="domain-add"),
    path("dashboard/domains/<int:pk>/verify/", domain_verify, name="domain-verify"),
    path("dashboard/domains/<int:pk>/remove/", domain_remove, name="domain-remove"),
    # Биллинг/подписка (Sprint 5).
    path("dashboard/billing/", billing_views.billing, name="billing"),
    path("dashboard/billing/checkout/", billing_views.checkout, name="billing-checkout"),
    path("dashboard/billing/portal/", billing_views.portal, name="billing-portal"),
    # Приём оплаты от клиентов через Stripe Connect (P2.5a).
    path("dashboard/billing/payments/", billing_views.payments, name="billing-payments"),
    path(
        "dashboard/billing/payments/connect/",
        billing_views.payments_connect,
        name="billing-payments-connect",
    ),
    path(
        "dashboard/billing/payments/callback/",
        billing_views.payments_callback,
        name="billing-payments-callback",
    ),
    # E7-3: способы оплаты Stripe Checkout (payment_method_types).
    path(
        "dashboard/billing/payments/methods/",
        billing_views.payments_methods,
        name="billing-payments-methods",
    ),
    # U-D3: кабинет склада (приёмки/корректировки/инвентаризация/реконсиляция).
    path("dashboard/stock/", stock_view, name="stock"),
    path("dashboard/stock/buchen/", stock_book_view, name="stock-book"),  # UX-D D6.2a
    path("dashboard/stock/einstellungen/", stock_settings_view, name="stock-settings"),
    # Склад-2 E3: закупки (Lieferanten/Bestellungen/Wareneingang).
    path("dashboard/purchasing/", purchasing_view, name="purchasing"),
    # ERP-8: PDF-бланк рекламации поставщику (Mängelanzeige)
    path(
        "dashboard/purchasing/maengel/<uuid:pk>.pdf",
        maengel_pdf,
        name="purchasing-maengel-pdf",
    ),
    # Единая страница продаж (2026-08-03): вкладки по kind + виды на вкладку.
    path("dashboard/verkaeufe/", verkaeufe, name="verkaeufe"),
    path("dashboard/verkaeufe/view/", verkaeufe_view_set, name="verkaeufe-view"),
    path("dashboard/verkaeufe/bulk/", sales_bulk_action, name="verkaeufe-bulk"),
    path("dashboard/verkaeufe/export.csv", sales_export_csv, name="verkaeufe-export"),
    # MX-2c: сводный учёт доп-продаж (все проданные опции по направлениям).
    path("dashboard/verkaeufe/zusatz/", zusatzverkaeufe, name="verkaeufe-zusatz"),
    # U-D2: единая Kanban-доска транзакций (заказы/брони/…) + generic FSM-action.
    path("dashboard/board/", board, name="board"),
    # W5: настройки колонок доски (переименование/порядок/скрытие).
    path("dashboard/board/settings/", board_settings, name="board-settings"),
    path(
        "dashboard/board/<str:kind>/<uuid:pk>/action/",
        kanban_action,
        name="board-action",
    ),
    # FB-4a/b: свои имена статусов (order/booking/stay) — кабинет-отображение.
    path(
        "dashboard/status-labels/<str:kind>/",
        status_labels_save,
        name="status-labels-save",
    ),
    # FB-3: правила переходов статусов (скрыть не-danger переходы) — кабинет.
    path(
        "dashboard/status-transitions/<str:kind>/",
        transitions_save,
        name="transitions-save",
    ),
    # FB-3 Вариант B: редактор своих статусов + переходов (order/booking/stay).
    # VS-3: привязка сделки к «якорю» (кабинет; план vs3-deal-links-plan-2026-08-20)
    path(
        "dashboard/verknuepfen/<str:kind>/<uuid:pk>/",
        deal_link_view,
        name="deal-link",
    ),
    path(
        "dashboard/verknuepfen/<str:kind>/<uuid:pk>/loesen/",
        deal_unlink_view,
        name="deal-unlink",
    ),
    # SH-5: правка контакта клиента с карточки ЛЮБОЙ сделки (kind-агностично).
    path(
        "dashboard/kunde/<str:kind>/<uuid:pk>/",
        deal_customer_edit,
        name="deal-customer-edit",
    ),
    # CO-2b: получатель счёта сделки (Privat/Firma, справочник компаний).
    path(
        "dashboard/rechnungsempfaenger/<str:kind>/<uuid:pk>/",
        deal_billing_edit,
        name="deal-billing-edit",
    ),
    # DC-6: счёт из сделки (заказ/бронь/запись) — общий приёмник, черновик реюзится.
    path(
        "dashboard/rechnung/<str:kind>/<uuid:pk>/",
        deal_invoice,
        name="deal-invoice",
    ),
    # KA-12 B2-8b: счёт на предоплату (stay/booking/job), владелец/админ.
    path(
        "dashboard/anzahlungsrechnung/<str:kind>/<uuid:pk>/",
        deal_advance_invoice,
        name="deal-advance-invoice",
    ),
    # DC-5: скидка владельца с карточки любой сделки (пересчёт итога — в домене).
    path(
        "dashboard/rabatt/<str:kind>/<uuid:pk>/",
        deal_discount_edit,
        name="deal-discount-edit",
    ),
    # DC-4: внешний номер сделки (kind-агностичный приёмник, как контакт клиента).
    path(
        "dashboard/externe-nummer/<str:kind>/<uuid:pk>/",
        deal_external_edit,
        name="deal-external-edit",
    ),
    # KA-12 B2-5: письмо клиенту со ссылкой на онлайн-оплату остатка.
    path(
        "dashboard/zahlungslink/<str:kind>/<uuid:pk>/",
        deal_pay_link,
        name="deal-pay-link",
    ),
    # KA-12 B2-4: частичный возврат с карточки сделки (только владелец).
    path(
        "dashboard/erstattung/<str:kind>/<uuid:pk>/",
        deal_refund,
        name="deal-refund",
    ),
    path("dashboard/status-manager/<str:kind>/", status_manager, name="status-manager"),
    path(
        "dashboard/status-manager/<str:kind>/save/",
        status_manager_save,
        name="status-manager-save",
    ),
    # FB-8: единый обзор продаваемых сущностей + тумблер видимости.
    path("dashboard/angebote/", sellable_manage, name="sellable-manage"),
    path(
        "dashboard/angebote/<str:kind>/<uuid:pk>/sichtbar/",
        sellable_visibility,
        name="sellable-visibility",
    ),
    # KA-12 E3.4: «Heute ausverkauft» одним тапом.
    path(
        "dashboard/angebote/product/<uuid:pk>/ausverkauft/",
        sellable_sold_out,
        name="sellable-sold-out",
    ),
    # SR-1: персист вида Kacheln ↔ Liste (POST, targeted-write).
    path("dashboard/angebote/ansicht/", sortiment_view_set, name="sortiment-view"),
    # SR-5 (вариант Б): обзор настроек с живыми подписями — цель якоря
    # «Einstellungen» (прецедент W11-5 site-home).
    path("dashboard/einstellungen/", einstellungen_home, name="einstellungen-home"),
    # Кабинет заказов Click & Collect (Track D / D2b).
    path("dashboard/orders/", include("apps.orders.urls")),
    # Кабинет записи по времени (Track D / D3c).
    path("dashboard/booking/", include("apps.booking.urls")),
    # Кабинет date-range-броней / Übernachtung (Track E / E2).
    path("dashboard/stays/", include("apps.stays.urls")),
    # Подборки (коллекции) услуг/номеров — чипы-фасет витрины (UB3-2).
    path("dashboard/collections/", include("apps.collections.urls")),
    # Кабинет событий/билетов (A6).
    path("dashboard/events/", include("apps.events.urls")),
    # MT-3: пространство поездки в кабинете (по заезду).
    path("dashboard/reisegruppe/", include("apps.community.urls")),
    # CM-1: блог — свой модуль (не events): кабинет на /dashboard/blog/,
    # вьюхи организационно остаются в apps/events (модель самостоятельна).
    path("dashboard/blog/", events_views.blog_list, name="blog-list"),
    path("dashboard/blog/neu/", events_views.blog_new, name="blog-new"),  # UX-D D7.4
    path("dashboard/blog/<uuid:pk>/", events_views.blog_edit, name="blog-edit"),
    # Кабинет Aufträge/Angebote / смета Handwerker (G6 / F2).
    path("dashboard/auftraege/", include("apps.jobs.urls")),
    # Журнал выручки Light-Finance (Track D / D4a).
    path("dashboard/finance/", include("apps.finance.urls")),
    # Inbox: чат/поддержка/тикеты клиент↔бизнес (M22a).
    path("dashboard/inbox/", include("apps.inbox.urls")),
    # Hilfe: платформенная техподдержка тенант↔SiteAdaptor (M22c).
    path("dashboard/help/", include("apps.support.urls")),
    # Каналы публикации (Sprint 4).
    path("dashboard/channels/", publishing_views.channels, name="channels"),
    # CM-2: контент-календарь (посты в каналы; отложенная отправка — beat).
    path("dashboard/posts/", publishing_views.posts, name="publishing-posts"),
    # CM-4: медиа-библиотека тенанта (реестр MediaAsset поверх FileRef-копий).
    path("dashboard/medien/", media_library, name="media-library"),
    # CM-6: кабинет «Bewertungen» — модерация/ответы на отзывы.
    path("dashboard/reviews/", include("apps.reviews.urls")),
    path("dashboard/channels/toggle/", publishing_views.channel_toggle, name="channel-toggle"),
    path("dashboard/channels/config/", publishing_views.channel_config, name="channel-config"),
    path(
        "dashboard/channels/trennen/",
        publishing_views.channel_disconnect,
        name="channel-disconnect",
    ),  # UX-D D6.6
    # Д3: Google-Profil — Standort, Öffnungszeiten, Angebote (Owner-only).
    path("dashboard/channels/google/", publishing_views.gbp_sync, name="gbp-sync"),
    path(
        "dashboard/channels/google/merchant/",
        publishing_views.merchant_feed,
        name="gbp-merchant",
    ),
    path("dashboard/channels/google/zeiten/", publishing_views.gbp_hours, name="gbp-hours"),
    path(
        "dashboard/channels/google/standort/",
        publishing_views.gbp_location,
        name="gbp-location",
    ),
    # In-app OAuth (OAuth-A): старт из кабинета → провайдер → callback на public.
    path(
        "dashboard/channels/connect/<str:provider>/",
        publishing_views.oauth_start,
        name="channel-oauth-start",
    ),
    path(
        "dashboard/channels/connect/<str:provider>/finish/",
        publishing_views.oauth_finish,
        name="channel-oauth-finish",
    ),
    # Каталог в кабинете владельца.
    path("catalog/", include("apps.catalog.urls")),
    # CSV-импорт товаров.
    path("imports/", include("apps.imports.urls")),
    # Акции и брони в кабинете владельца.
    path("promotions/", include("apps.promotions.urls")),
    # CRM-минимум «Клиенты» (Track C3).
    path("crm/", include("apps.crm.urls")),
    # ЛК клиента на витрине (CA1): magic-link вход (гейтинг модуля во вьюхах).
    path("konto/", include("apps.account.urls")),
    # --- Публичная витрина (без логина), на корне субдомена ---
    path("", public_views.storefront_home, name="storefront-home"),
    path("aktionen/", public_views.promotion_list, name="storefront-aktionen"),
    path("treue/", public_views.loyalty_page, name="storefront-loyalty"),
    path("ueber-uns/", public_views.about_page, name="storefront-about"),
    # M21.11 (решение владельца): короткий адрес своей страницы — /zahlung/ (маршрут
    # «storefront-content-page» стоит ПОСЛЕДНИМ в списке). Старый /seite/<slug>/ →
    # 301 на короткий; если короткий занят системной страницей — отдаёт саму страницу.
    path(
        "seite/<slug:slug>/",
        content_page_views.storefront_page_legacy,
        name="storefront-content-page-legacy",
    ),
    # ST-8: отдельные страницы (запрос владельца «не разделы на главной»).
    # Гейт — наличие контента: пусто → 404, пункт меню гаснет сам.
    path("galerie/", public_views.gallery_page, name="storefront-gallery"),
    # GK-13: печатная Speisekarte из живого каталога (404 без товаров).
    path(
        "speisekarte.pdf",
        _aktionen(public_views.speisekarte_pdf),
        name="storefront-speisekarte-pdf",
    ),
    path("team/", public_views.team_page, name="storefront-team"),
    path("team/<uuid:pk>/", booking_public.team_member, name="storefront-team-member"),
    path("arbeiten/", booking_public.arbeiten, name="storefront-arbeiten"),  # FB-34.50.13
    path("arbeiten/<uuid:pk>/", booking_public.arbeit, name="storefront-arbeit"),
    path("bewertungen/", public_views.reviews_page, name="storefront-reviews"),
    # FD-1: Finder «вопросы → 3 предложения» (опция; 404 пока не включён).
    path("finder/", public_views.finder_page, name="storefront-finder"),
    path("lang/", public_views.set_language, name="storefront-set-language"),
    # DL-8e: смена шаблона на ДЕМО-витрине (сессия посетителя, 404 вне демо).
    path("design-testen/", demo_design_switch, name="storefront-design-testen"),
    # Каталог товаров на витрине (Track C1).
    path("sortiment/", _aktionen(public_views.product_list), name="storefront-products"),
    # M4-B Lookbook: страница образа (подборка товаров с фото).
    path(
        "lookbook/<slug:slug>/", _aktionen(collections_public.lookbook), name="storefront-lookbook"
    ),
    path("sortiment/<uuid:pk>/", _aktionen(public_views.product_detail), name="storefront-product"),
    # DL-16.6 (D4): фрагмент «Zuletzt angesehen» — ДО <slug>-роутов (слаг «zuletzt» зарезервирован).
    # Фрагмент без профильного редиректа: его зовёт только деталь товара, а та при
    # «Nur Aktionen» уже уводит на главную (и замок DL-16 сверяет вьюху по identity).
    path(
        "sortiment/zuletzt/",
        public_views.products_recent,
        name="storefront-products-recent",
    ),
    # M2 Boutique: Warteliste товара/размера («ausverkauft → benachrichtigen»).
    path(
        "sortiment/<uuid:pk>/warteliste/",
        public_views.product_waitlist_join,
        name="storefront-product-waitlist",
    ),
    # M3 Boutique: Click&Reserve — «In der Anprobe zurücklegen» (48 ч, без оплаты).
    path(
        "sortiment/<uuid:pk>/anprobe/",
        public_views.product_anprobe_reserve,
        name="storefront-product-anprobe",
    ),
    # A1/A2: отзыв о товаре (только верифицированный покупатель).
    path(
        "sortiment/<uuid:pk>/bewerten/",
        public_views.product_review_submit,
        name="storefront-product-review",
    ),
    # KAT-1: СТРАНИЦА КАТЕГОРИИ (слияние лендинга /bereich/ и фильтра ?kategorie=).
    # После всех <uuid:…>-роутов: uuid-конвертер строгий — товар по UUID выигрывает,
    # остальное падает в категорию (неизвестный slug → 404 во вьюхе).
    path(
        "sortiment/<slug:slug>/", _aktionen(public_views.product_list), name="storefront-category"
    ),
    # KAT-3: SEO-адреса товара. p/ — товар без категории (слаг "p" зарезервирован
    # в catalog.slugs.RESERVED_SLUGS, категория его занять не может); двухсегментный
    # <категория>/<товар> — после uuid-подпутей (uuid-строка матчит slug-паттерн,
    # но uuid-роуты выше выигрывают). POST-подпути (warteliste/bewerten/…) остаются
    # на uuid. Пустой слаг товара → живёт только на uuid-роуте.
    path(
        "sortiment/p/<slug:pslug>/",
        _aktionen(public_views.product_detail),
        name="storefront-product-slug",
    ),
    path(
        "sortiment/<slug:cslug>/<slug:pslug>/",
        _aktionen(public_views.product_detail),
        name="storefront-product-seo",
    ),
    # Click & Collect (Track D / D2a): корзина-сессия + оформление самовывоза.
    path("warenkorb/", _aktionen(orders_public.cart_view), name="storefront-cart"),
    path("warenkorb/add/", orders_public.cart_add, name="storefront-cart-add"),
    path("warenkorb/zusammen/", orders_public.cart_add_many, name="storefront-cart-add-many"),
    path("warenkorb/quick/<uuid:pk>/", orders_public.quick_add_form, name="storefront-quick-add"),
    # M4-C: список отложенного (сессия, без аккаунта).
    path("merkzettel/", orders_public.wishlist_view, name="storefront-wishlist"),
    path("merkzettel/<uuid:pk>/", orders_public.wishlist_toggle, name="storefront-wishlist-toggle"),
    path(
        "merkzettel/aktion/<uuid:pk>/",
        orders_public.wishlist_toggle,
        {"kind": "promotion"},
        name="storefront-wishlist-toggle-promo",
    ),
    path("warenkorb/preis/", orders_public.cart_price, name="storefront-cart-price"),
    path("warenkorb/menge/", orders_public.cart_qty, name="storefront-cart-qty"),
    path("warenkorb/geschenk/", orders_public.cart_gift_wrap, name="storefront-cart-gift-wrap"),
    path("warenkorb/tuete/", orders_public.cart_bag, name="storefront-cart-bag"),
    path("warenkorb/tuete/<slug:slug>/", orders_public.cart_menu, name="storefront-cart-menu"),
    path("warenkorb/zeit/", orders_public.pickup_choice_set, name="storefront-pickup-choice"),
    path("warenkorb/remove/", orders_public.cart_remove, name="storefront-cart-remove"),
    path("warenkorb/combo-remove/", orders_public.combo_remove, name="storefront-combo-remove"),
    path("warenkorb/nochmal/<str:code>/", orders_public.reorder, name="storefront-reorder"),
    path("warenkorb/code/", orders_public.cart_apply_code, name="storefront-cart-code"),
    path(
        "warenkorb/code-remove/", orders_public.cart_remove_code, name="storefront-cart-code-remove"
    ),
    # Комбо-наборы (A4): витрина + конфигуратор → корзина.
    path("kombi/", _aktionen(orders_public.combo_list_public), name="storefront-combos"),
    path("kombi/add/", orders_public.combo_add, name="storefront-combo-add"),
    path("kombi/<uuid:pk>/", _aktionen(orders_public.combo_detail_public), name="storefront-combo"),
    # MEN-21: отзыв о наборе (generic reviews, kind="combo") — образец product_review_submit.
    path(
        "kombi/<uuid:pk>/bewerten/",
        orders_public.combo_review_submit,
        name="storefront-combo-review",
    ),
    # MEN-3: попап блюда (состав набора → крупное фото/описание/аллергены)
    path("gericht/<uuid:pk>/info/", orders_public.dish_info, name="storefront-dish-info"),
    path("warenkorb/bestellen/", orders_public.checkout, name="storefront-checkout"),
    path("bestellung/<str:code>/", orders_public.order_confirmation, name="storefront-order"),
    # B2.1: повторная Stripe-оплата неоплаченного заказа (Checkout на лету).
    path("bestellung/<str:code>/bezahlen/", orders_public.order_pay, name="storefront-order-pay"),
    # LS-3: персональное предложение из чата (Sofort-Angebot) — короткий
    # префикс /o/ (хаус-стиль /r/ /t/ /s/; /angebot/ занят сметой jobs).
    path("o/<uuid:token>/", orders_public.offer_page, name="storefront-offer"),
    # Запись по времени (Track D / D3b): ресурс → день → слот → форма.
    path("termin/", booking_public.termin_index, name="storefront-termin"),
    path("termin/tisch/", booking_public.tisch_slots, name="storefront-tisch"),
    path("termin/frei/", booking_public.wer_frei, name="storefront-wer-frei"),
    path("termin/heute/", booking_public.heute_frei, name="storefront-heute-frei"),
    path("termin/tisch/heute/", booking_public.tisch_heute, name="storefront-tisch-heute"),
    path("termin/tisch/buchen/", booking_public.tisch_book, name="storefront-tisch-book"),
    path("termin/<uuid:pk>/", booking_public.termin_slots, name="storefront-termin-slots"),
    path("termin/<uuid:pk>/buchen/", booking_public.termin_book, name="storefront-termin-book"),
    # Запись на услугу (G10): услуга → слот (по всем ресурсам) → форма.
    path(
        "termin/leistung/<uuid:pk>/", booking_public.service_slots, name="storefront-service-slots"
    ),
    path(
        "termin/leistung/<uuid:pk>/buchen/",
        booking_public.service_book,
        name="storefront-service-book",
    ),
    # UA1-1 (E-1): SEO/деталь услуги (описание) → CTA ведёт на слот-пикер выше.
    path("leistung/<uuid:pk>/", booking_public.service_detail, name="storefront-service-detail"),
    # UA4-4b: приём отзыва об услуге (verified customer).
    path(
        "leistung/<uuid:pk>/bewerten/",
        booking_public.service_review_submit,
        name="storefront-service-review",
    ),
    path("t/<str:code>/", booking_public.termin_confirmation, name="storefront-termin-ok"),
    path("t/<str:code>/termin.ics", booking_public.termin_ics, name="storefront-termin-ics"),
    # KA-12 B6: гостевая ссылка «Termin verwalten» (подписанный токен) — отмена/перенос.
    path(
        "termin/verwalten/<str:token>/",
        booking_public.termin_manage,
        name="storefront-termin-manage",
    ),
    # B2.2: повторная оплата депозита (Checkout на лету).
    path("t/<str:code>/bezahlen/", booking_public.termin_pay, name="storefront-termin-pay"),
    # A3: онлайн-продажа Mehrfachkarte.
    path("karten/", booking_public.karten, name="storefront-karten"),
    path("karten/<uuid:pk>/kaufen/", booking_public.karte_kaufen, name="storefront-karte-kaufen"),
    # Übernachtung / date-range-бронь (Track E / E3): юнит → даты → форма.
    path("unterkunft/", stays_public.unterkunft_index, name="storefront-unterkunft"),
    path("unterkunft/tage/", stays_public.unterkunft_tage, name="storefront-unterkunft-tage"),
    path("unterkunft/<uuid:pk>/", stays_public.unterkunft_unit, name="storefront-unterkunft-unit"),
    # UA4-4b: приём отзыва о номере (verified guest).
    path(
        "unterkunft/<uuid:pk>/bewerten/",
        stays_public.stay_review_submit,
        name="storefront-stay-review",
    ),
    path(
        "unterkunft/<uuid:pk>/kalender/",
        stays_public.unterkunft_unit_calendar,
        name="storefront-unterkunft-calendar",
    ),
    path(
        "unterkunft/<uuid:pk>/buchen/",
        stays_public.unterkunft_book,
        name="storefront-unterkunft-book",
    ),
    path("s/<str:code>/", stays_public.unterkunft_confirmation, name="storefront-stay-ok"),
    # B2.3: повторная оплата предоплаты (Checkout на лету).
    path("s/<str:code>/bezahlen/", stays_public.stay_pay, name="storefront-stay-pay"),
    # H4b: самостоятельная отмена брони гостем по подписанной ссылке.
    path("stornieren/<str:token>/", stays_public.unterkunft_cancel, name="storefront-stay-cancel"),
    # G6: Online-Checkin / цифровой Meldeschein по подписанной ссылке.
    path("checkin/<str:token>/", stays_public.unterkunft_checkin, name="storefront-stay-checkin"),
    # H6: Hausordnung / правила проживания.
    path("hausordnung/", stays_public.hausordnung, name="storefront-hausordnung"),
    # G1→B1.1: Geschenkgutscheine — нейтральные вьюхи (все архетипы, модуль gift).
    path("gutschein/", loyalty_public.gutschein_index, name="storefront-gutschein"),
    path("gutschein/kaufen/", loyalty_public.gutschein_buy, name="storefront-gutschein-buy"),
    path("gutschein/danke/", loyalty_public.gutschein_confirmation, name="storefront-gutschein-ok"),
    # iCal-фид занятости юнита (A5b): Booking.com/Airbnb/Google подписываются.
    path("stays/ical/<str:token>.ics", stays_public.unterkunft_ical, name="storefront-stay-ical"),
    # G8: фид цен/наличия для метапоиска (Google Hotel Center / channel).
    path("stays/feed.json", stays_public.stays_feed, name="storefront-stay-feed"),
    # MT-3: пространство поездки (лента + чат группы заезда). Доступ решает
    # apps/community/access.py; посторонний получает 404.
    path("reisegruppe/<uuid:pk>/", community_views.space_view, name="community-space"),
    path(
        "reisegruppe/<uuid:pk>/beitrag/",
        community_views.space_post,
        name="community-space-post",
    ),
    path(
        "reisegruppe/<uuid:pk>/poll/",
        community_views.space_poll,
        name="community-space-poll",
    ),
    path(
        "reisegruppe/<uuid:pk>/<uuid:post_id>/kommentar/",
        community_views.space_comment,
        name="community-space-comment",
    ),
    path(
        "reisegruppe/<uuid:pk>/<uuid:post_id>/ausblenden/",
        community_views.post_toggle,
        name="community-post-toggle",
    ),
    path(
        "reisegruppe/einladung/<uuid:token>/",
        community_views.space_join,
        name="community-space-join",
    ),
    # MT-1: тур-продукт (контент + заезды). Продажа остаётся на событии-заезде,
    # поэтому маршруты живут рядом с событиями и гейтятся тем же модулем.
    path("touren/", events_public.touren_index, name="storefront-tours"),
    path("tour/<slug:slug>/", events_public.tour_detail, name="storefront-tour"),
    # События/билеты (A6c): список → событие → покупка → подтверждение.
    path("veranstaltung/", events_public.veranstaltung_index, name="storefront-events"),
    # R3b: календарь ретритов + iCal-фид (до <uuid:pk>, чтобы не перехватывались).
    path(
        "veranstaltung/kalender/",
        events_public.veranstaltung_calendar,
        name="storefront-events-calendar",
    ),
    path(
        "veranstaltung/feed.ics",
        events_public.veranstaltung_ical_feed,
        name="storefront-events-ical-feed",
    ),
    path("veranstaltung/<uuid:pk>/", events_public.veranstaltung_detail, name="storefront-event"),
    # UA4-4b: приём отзыва о событии (verified attendee).
    path(
        "veranstaltung/<uuid:pk>/bewerten/",
        events_public.event_review_submit,
        name="storefront-event-review",
    ),
    path(
        "veranstaltung/<uuid:pk>/ical",
        events_public.veranstaltung_ical,
        name="storefront-event-ical",
    ),
    path(
        "veranstaltung/<uuid:pk>/buchen/",
        events_public.veranstaltung_book,
        name="storefront-event-book",
    ),
    path(
        "veranstaltung/<uuid:pk>/warteliste/",
        events_public.veranstaltung_waitlist,
        name="storefront-event-waitlist",
    ),
    path("e/<str:code>/", events_public.veranstaltung_confirmation, name="storefront-ticket-ok"),
    # B2.3: повторная оплата билета (Checkout на лету).
    path("e/<str:code>/bezahlen/", events_public.ticket_pay, name="storefront-ticket-pay"),
    path("e/<str:code>/qr.svg", events_public.ticket_qr, name="storefront-ticket-qr"),  # RT1
    # RT4: публичный блог/новости.
    path("blog/", events_public.blog_index, name="storefront-blog"),
    path("blog/<slug:slug>/", events_public.blog_detail, name="storefront-blog-post"),
    path("e/<str:code>/memo.pdf", events_public.veranstaltung_memo, name="storefront-ticket-memo"),
    # R12: самостоятельная отмена билета гостем по подписанной ссылке.
    path(
        "e/storno/<str:token>/",
        events_public.veranstaltung_cancel,
        name="storefront-ticket-cancel",
    ),
    # KA-12 T-5: данные участников группы по подписанной ссылке.
    path(
        "e/teilnehmer/<str:token>/",
        events_public.veranstaltung_participants,
        name="storefront-ticket-participants",
    ),
    # R3: преподаватели/ведущие — список + страница учителя.
    path("lehrer/", events_public.lehrer_index, name="storefront-teachers"),
    path("lehrer/<uuid:pk>/", events_public.lehrer_detail, name="storefront-teacher"),
    # Handwerker: заявка + публичное Angebot (G6 / F3).
    path("anfrage/", jobs_public.anfrage, name="storefront-anfrage"),
    # MEN-11: та же форма фрагментом для попапа (generic #quick-modal)
    path("anfrage/formular/", jobs_public.anfrage_modal, name="storefront-anfrage-modal"),
    path("rueckruf/", jobs_public.rueckruf, name="storefront-rueckruf"),
    path("auftrag/<uuid:token>/", jobs_public.auftrag_status, name="storefront-auftrag"),
    path("angebot/<uuid:token>/", jobs_public.angebot, name="storefront-angebot"),
    # Чат/вопрос клиента (M22b): форма «Frage stellen» + публичный тред по токену.
    path("nachricht/", inbox_public.contact, name="storefront-message"),
    path("nachricht/<uuid:token>/", inbox_public.thread, name="storefront-message-thread"),
    path(
        "nachricht/<uuid:token>/poll/",
        inbox_public.thread_poll,
        name="storefront-message-thread-poll",
    ),
    path(
        "nachricht/<uuid:token>/typing/",
        inbox_public.thread_typing,
        name="storefront-message-thread-typing",
    ),
    path("p/<uuid:pk>/", public_views.promotion_detail, name="storefront-promotion"),
    path(
        "p/<uuid:pk>/kaufen/",
        public_views.promotion_purchase,
        name="storefront-promo-kaufen",
    ),
    path("p/<uuid:pk>/reserve/", public_views.reservation_create, name="storefront-reserve"),
    path("p/<uuid:pk>/waitlist/", public_views.waitlist_join, name="storefront-waitlist"),
    # T-8.3: «Coupon holen» — выдача, страница купона, QR для кассы.
    path("p/<uuid:pk>/coupon/", public_views.coupon_create, name="storefront-coupon-create"),
    # T-8.10f F-4: подтверждение действия из ассистента (ссылка из письма)
    path(
        "p/<uuid:pk>/ki-bestaetigen/<str:token>/",
        promotions_assistant.assistant_confirm,
        name="storefront-assistant-confirm",
    ),
    path(
        "p/<uuid:pk>/ki-bestaetigen/<str:token>/decline/",
        promotions_assistant.assistant_decline,
        name="storefront-assistant-decline",
    ),
    path("coupon/<str:code>/", public_views.coupon_page, name="storefront-coupon"),
    path("coupon/<str:code>/qr.svg", public_views.coupon_qr, name="storefront-coupon-qr"),
    path("p/<uuid:pk>/qr.svg", public_views.promotion_qr, name="storefront-promotion-qr"),
    path("r/<str:code>/", public_views.reservation_confirmation, name="storefront-confirmation"),
    # FB-33 M2h-5: превью подтверждения для «Seitenaufbau» (пример без сделки, только команде)
    path(
        "bestaetigung/vorschau/",
        confirmation_views.confirmation_preview,
        name="storefront-bestaetigung-vorschau",
    ),
    # FB-33 M5a: превью страницы 404 для «Seitenaufbau» (код 200, только команде)
    path(
        "seite-nicht-gefunden/vorschau/",
        not_found_views.not_found_preview,
        name="storefront-404-vorschau",
    ),
    path("r/<str:code>/qr.svg", public_views.reservation_qr, name="storefront-reservation-qr"),
    path("v/<str:code>/qr.svg", public_views.voucher_qr, name="storefront-voucher-qr"),
    path("c/<uuid:token>/qr.svg", public_views.loyalty_card_qr, name="storefront-loyalty-qr"),
    path("impressum/", public_views.impressum, name="storefront-impressum"),
    path("datenschutz/", public_views.privacy, name="storefront-privacy"),
    path("widerruf/", public_views.withdrawal, name="storefront-withdrawal"),
    # E-2/L5: AGB — страница есть только при заданном тексте (LegalDoc).
    path("agb/", public_views.agb, name="storefront-agb"),
    # SHP-5: Versand & Lieferung — суммы доставки для приписки «zzgl. Versandkosten» (PAngV)
    path("versand/", orders_public.shipping_info, name="storefront-shipping"),
    # A4: анонимное read-only превью черновика по share-токену.
    path("vorschau/<str:token>/", public_views.shared_preview, name="shared-preview"),
    # C.1: онлайн-форма Widerruf (заявление уходит продавцу).
    path("widerruf-formular/", public_views.withdrawal_form, name="storefront-withdrawal-form"),
    path("u/<uuid:token>/", public_views.unsubscribe, name="storefront-unsubscribe"),
    # NT-B3: темы рассылки по ссылке из письма — сузить или отписаться от всех.
    path(
        "newsletter/einstellungen/<uuid:token>/",
        public_views.newsletter_preferences,
        name="storefront-newsletter-preferences",
    ),
    # G3: подписка на рассылку (Double-Opt-In) + подтверждение по ссылке.
    path("newsletter/", public_views.newsletter_signup, name="storefront-newsletter"),
    path(
        "newsletter/bestaetigen/<str:token>/",
        public_views.newsletter_confirm,
        name="storefront-newsletter-confirm",
    ),
    # Local SEO (Track B5): sitemap + robots на корне витрины.
    path("sitemap.xml", public_views.sitemap_xml, name="storefront-sitemap"),
    path("robots.txt", public_views.robots_txt, name="storefront-robots"),
    # SEO-3c (AI-SEO/GEO): llms.txt — краткое описание бизнеса для AI-ассистентов.
    path("llms.txt", public_views.llms_txt, name="storefront-llms"),
    # Каталог-фид (M23b): Google Merchant / Meta Commerce — загрузка по URL.
    path("feed/google.xml", public_views.product_feed_xml, name="storefront-product-feed"),
    path(
        "feed/merchant/<str:token>/products.xml",
        public_views.merchant_feed_xml,
        name="storefront-merchant-feed",
    ),
    path(
        "feed/merchant/<str:token>/local.xml",
        public_views.merchant_local_xml,
        name="storefront-merchant-local-feed",
    ),
    # Telegram-бот (M23/TG1): кабинет + публичный webhook на домене арендатора.
    path("dashboard/telegram/", telegram_views.settings_view, name="telegram-settings"),
    path("dashboard/telegram/connect/", telegram_views.connect, name="telegram-connect"),
    path("dashboard/telegram/disconnect/", telegram_views.disconnect, name="telegram-disconnect"),
    path("tg/<str:secret>/", telegram_public.webhook, name="telegram-webhook"),
    # M21.11: своя страница по короткому адресу — ВСЕГДА последней: любой другой
    # маршрут из одного сегмента важнее. Нет страницы → 404 (дальше LegacyRedirect).
    path("<slug:slug>/", content_page_views.storefront_page, name="storefront-content-page"),
]

# Раздача загруженных медиа Django, когда нет S3 (single-сервер).
if getattr(settings, "SERVE_MEDIA", False):
    urlpatterns += [
        path("media/<path:path>", serve_media),  # корень читает гейт при запросе
    ]

# FB-33 M5a: страница 404 витрины с блоками владельца. Django берёт обработчик из текущего
# urlconf, а до разбора адреса это ROOT_URLCONF — этот модуль: `Http404` из middleware на
# платформе и портале тоже попадёт сюда, поэтому обработчик сам решает, кому отдать страницу
# с блоками, а кому прежнюю (`not_found_views.storefront_404`).
handler404 = "apps.core.not_found_views.storefront_404"
