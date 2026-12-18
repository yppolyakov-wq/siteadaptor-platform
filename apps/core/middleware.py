"""Гейтинг модулей кабинета (Track D / D0a): неактивный модуль → 404.

Зеркало apps.billing.middleware.SubscriptionGatingMiddleware, но по реестру
apps.core.modules: путь матчится на модуль по самому длинному url-префиксу;
если модуль для тенанта неактивен (выключен владельцем / не входит в тариф) —
404, как будто раздела нет. Core-модули активны всегда. Публичную витрину,
public-схему и пути вне реестра не трогаем.
"""

import secrets

from django.http import Http404, HttpResponseForbidden
from django.utils.cache import patch_vary_headers
from django.utils.translation import gettext as _

from . import modules, personal_pages
from .i18n_cabinet import CABINET_PREFIXES, resolve_cabinet_locale
from .roles import (
    OWNER_FLOOR_PREFIXES,
    has_cabinet_access,
    is_owner,
)
from .session_schema import SESSION_SCHEMA_KEY

#: имя маршрута страницы витрины `<slug>/` (config/urls_tenant.py) — на кабинетном префиксе 404
STOREFRONT_CONTENT_PAGE = "storefront-content-page"


class SessionSchemaGuardMiddleware:
    """HIGH-10: сбросить сессию, пришедшую на схему ≠ схеме её логина.

    Django-сессия штампуется схемой на логине (apps.core.session_schema). Если
    кука пришла на другую схему (например при ошибочно расширенном
    SESSION_COOKIE_DOMAIN), `_auth_user_id` совпал бы с чужим владельцем
    (pk-коллизия auth_user) — поэтому разлогиниваем. Легаси-сессии без штампа не
    трогаем (host-only cookie их и так изолирует; штамп появится при след. логине).
    Должен стоять ПОСЛЕ AuthenticationMiddleware (нужен request.user/сессия).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_authenticated", False):
            from django.db import connection

            stamped = request.session.get(SESSION_SCHEMA_KEY)
            if stamped is not None and stamped != connection.schema_name:
                from django.contrib.auth import logout

                logout(request)  # сессия из другой схемы → сброс (далее @login_required)
        return self.get_response(request)


class PendingStorefrontMiddleware:
    """KA-D4 (решение владельца 2026-10-23): витрина бизнеса с неподтверждённой почтой
    (`Tenant.email_pending`, быстрая регистрация / бот) посетителям не показывается —
    503 «bald online» + noindex. Пропускаем: кабинет, вход по ссылке, Mini App и
    вебхуки Telegram, служебные пути, любые POST (вебхуки платёжки), и самого владельца
    / сотрудника (превью своей витрины). Каталог города такие бизнесы и так скрывает
    (`aggregator.visibility`)."""

    OPEN_PREFIXES = (
        *CABINET_PREFIXES,
        "/accounts/",
        "/anmelden/",
        "/start/",
        "/tg/",
        "/health",
        "/media/",
        "/static/",
        "/robots.txt",
        "/lang/",
        "/stays/ical/",  # календарь для OTA-каналов (не фид цен — тот скрыт)
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tenant = getattr(request, "tenant", None)
        # AIS-W W4-1: сайт ещё не опубликован (мастер v4). Закрыт для гостей ЦЕЛИКОМ, и
        # POST тоже (иначе по известному адресу можно оформить заказ на сайте, который
        # владелец ещё не готовил; ревью security-reviewer). Вебхуки Telegram и кабинет
        # идут по OPEN_PREFIXES, Stripe — на публичный хост.
        from apps.core.storefront_state import hidden_reasons

        reasons = hidden_reasons(tenant)
        unpublished = "unpublished" in reasons
        if (
            not reasons
            or (request.method not in ("GET", "HEAD") and not unpublished)
            or request.path.startswith(self.OPEN_PREFIXES)
            or has_cabinet_access(getattr(request, "user", None))
        ):
            return self.get_response(request)
        from django.shortcuts import render

        response = render(request, "storefront/coming_soon.html", status=503)
        response["X-Robots-Tag"] = "noindex, nofollow"
        response["Retry-After"] = "3600"
        # Ни прокси, ни браузер не кэшируют «bald online»: после публикации — сразу сайт.
        response["Cache-Control"] = "no-store"
        return response


class StorefrontLocaleClampMiddleware:
    """SF-1.8: кламп языка ВИТРИНЫ к локалям тенанта.

    LocaleMiddleware негоциирует по ВСЕМУ settings.LANGUAGES: браузер с pl/fr/…
    (в реестре есть, у тенанта не включён, каталога locale/ нет) получал витрину
    из сырых msgid — гарантированный языковой салат; Accept-Language: en давал
    английскую витрину немецкому бизнесу, включившему только de. Правило: язык
    вне `tenant.active_locales` → `default_locale` тенанта. Явный выбор
    посетителя (cookie переключателя, L1 валидирует по active_locales) в
    список входит и клампом не трогается. Кабинет-пути правит
    CabinetLocaleMiddleware (стоит следом), public-схема (платформа/порталы) —
    не наша: не трогаем.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tenant = getattr(request, "tenant", None)
        if (
            tenant is not None
            and getattr(tenant, "schema_name", "public") != "public"
            and not request.path.startswith(CABINET_PREFIXES)
        ):
            from django.utils import translation

            allowed = list(getattr(tenant, "active_locales", None) or [])
            # Блок Б4: язык, переданный порталом города (`?hl=`), — только из включённых
            # у бизнеса; запоминаем его кукой переключателя (следующие страницы — на нём).
            hl = request.GET.get("hl", "")
            if hl and hl in allowed:
                translation.activate(hl)
                request.LANGUAGE_CODE = hl
                response = self.get_response(request)
                if request.method != "GET" or response.status_code != 200:
                    return response  # 404/ошибки/POST языковую куку не ставят
                from django.conf import settings

                response.set_cookie(
                    settings.LANGUAGE_COOKIE_NAME,
                    hl,
                    max_age=settings.LANGUAGE_COOKIE_AGE,
                    path=settings.LANGUAGE_COOKIE_PATH,
                    domain=settings.LANGUAGE_COOKIE_DOMAIN,
                    secure=settings.LANGUAGE_COOKIE_SECURE,
                    httponly=settings.LANGUAGE_COOKIE_HTTPONLY,
                    samesite=settings.LANGUAGE_COOKIE_SAMESITE,
                )
                return response
            active = translation.get_language() or ""
            if allowed and active not in allowed:
                default = getattr(tenant, "default_locale", "") or ""
                loc = default if default in allowed else allowed[0]
                translation.activate(loc)
                request.LANGUAGE_CODE = loc
        return self.get_response(request)


class CabinetLocaleMiddleware:
    """T1 (FB-12): активирует язык КАБИНЕТА для кабинет-путей, независимо от языка
    витрины (её выбирает клиент). Стоит после LocaleMiddleware → перекрывает его выбор
    только в кабинете. Витрину/публичные пути не трогает.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path.startswith(CABINET_PREFIXES):
            return self.get_response(request)
        from django.utils import translation

        loc = resolve_cabinet_locale(request)
        translation.activate(loc)
        request.LANGUAGE_CODE = loc
        response = self.get_response(request)
        # STU-16e: без выбора в сессии язык берётся из `Accept-Language` → ответ
        # зависит от заголовка, и промежуточный кэш обязан это учитывать.
        try:
            patch_vary_headers(response, ("Accept-Language",))
        except Exception:  # noqa: BLE001 — не-HTTP ответы (стримы/заглушки тестов)
            pass
        return response


class ModuleGatingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tenant = getattr(request, "tenant", None)
        if tenant is not None and getattr(tenant, "schema_name", "public") != "public":
            spec = modules.module_for_path(request.path)
            if spec is not None and not modules.is_module_active(tenant, spec.key):
                raise Http404("Module is not active for this business")
        return self.get_response(request)


class CabinetOwnerAccessMiddleware:
    """Гейт кабинета поверх `@login_required`: доступ только членам тенанта.

    `@login_required` пропускает ЛЮБОГО аутентифицированного пользователя схемы, а
    роль во вьюхах не проверяется. Здесь для кабинет-путей на схеме тенанта требуем
    явную `Membership` (fail-closed): аутентифицированный, но не член → 403.
    Аноним не трогаем — его штатно редиректит `@login_required` на логин.

    Закрывает эскалацию: даже если User появится в схеме тенанта иным путём (не
    через `create_business`), без Membership кабинет ему недоступен.
    """

    # Кабинет-пути владельца: CABINET_PREFIXES (dashboard + корневые разделы) плюс
    # алиас мастера онбординга. Витрину/публичные пути/логин НЕ трогаем.
    _PREFIXES = CABINET_PREFIXES
    # KA-12 E6.7c-4: права экранов — в process_view по реестру view_perms; здесь только
    # пол Inhaber-Vorbehalt (Abo/Recht/Geschäft/импорт с сайта) — до разрешения маршрута.
    _OWNER_FLOOR = OWNER_FLOOR_PREFIXES

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tenant = getattr(request, "tenant", None)
        on_tenant = tenant is not None and getattr(tenant, "schema_name", "public") != "public"
        if (
            on_tenant
            and request.path.startswith(self._PREFIXES)
            and getattr(request.user, "is_authenticated", False)
        ):
            if not has_cabinet_access(request.user):
                return HttpResponseForbidden(_("Kein Zugriff auf dieses Konto."))
            if request.path.startswith(self._OWNER_FLOOR) and not is_owner(request.user):
                return HttpResponseForbidden(_("Nur für Inhaber."))
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        """KA-12 E6.7b: право экрана из реестра ``view_perms`` (по имени маршрута —
        значит, и пути с uuid посередине). Чтение — GET/HEAD/OPTIONS, иначе запись."""
        tenant = getattr(request, "tenant", None)
        if (
            tenant is None
            or getattr(tenant, "schema_name", "public") == "public"
            or not request.path.startswith(self._PREFIXES)
            or not getattr(request.user, "is_authenticated", False)
        ):
            return None
        from . import view_perms

        match = getattr(request, "resolver_match", None)
        view_name = getattr(match, "view_name", "") or ""
        if view_name == STOREFRONT_CONTENT_PAGE:
            # FB-33 K0: страница витрины `<slug>/` под кабинетным префиксом — не экран
            # кабинета; без права в реестре она давала 500 (strict) или 403 — честно 404.
            # Запасная ветка: сегодня у каждого префикса есть корень, сюда попадёт только
            # будущий префикс без пути "" (замок — tests/urls_s15_k0_prefix.py).
            raise Http404
        if not view_perms.allowed(request.user, view_name, request.method):
            return HttpResponseForbidden(_("Dafür fehlt Ihnen das Recht."))
        return None


class StorefrontFrameOptionsMiddleware:
    """H1.1: разрешить same-origin кадрирование витрины, чтобы live-preview iframe
    редактора мог переходить по ссылкам между storefront-страницами.

    Прод ставит ``X-Frame-Options: DENY`` глобально (XFrameOptionsMiddleware) — это
    блокирует показ внутренних storefront-страниц в iframe редактора (главная
    декорирована ``@xframe_options_sameorigin`` и грузится, а `/sortiment/`,
    `/termin/`, деталь товара и т.п. — нет → «refused to connect» при клике в
    режиме редактирования). Здесь для storefront-страниц выставляем ``SAMEORIGIN``,
    перебивая ``DENY``: редактор (тот же origin) может их кадрировать, а сторонние
    сайты — нет (защита от клик-джекинга сохраняется).

    Кабинет/логин остаются ``DENY``. Это НЕ только `/dashboard/` — часть разделов
    кабинета владельца смонтирована на корне субдомена ВНЕ `/dashboard/`
    (`config/urls_tenant.py`): `/catalog/` (CRUD товаров), `/imports/` (CSV),
    `/promotions/` (выдача/погашение ваучеров, лояльность), `/crm/` (данные клиентов),
    мастер онбординга. Все под `@login_required`, ни одна не
    участвует в превью редактора (`preview_pages` — только главная + лендинги
    архетипов) → им незачем кадрироваться, оставляем самый строгий ``DENY``.
    Клиентский ЛК `/konto/` (магик-линк) — это витрина (ссылка «Mein Konto» в шапке/
    подвале может кликаться в превью), поэтому он остаётся ``SAMEORIGIN``.

    Вьюхи с ``xframe_options_exempt`` (G10 iframe-виджет для ЧУЖИХ сайтов, `?embed=1`)
    не трогаем — им нужен полностью открытый кадр.

    Размещён ВЫШЕ ``XFrameOptionsMiddleware`` в MIDDLEWARE → его ``process_response``
    отрабатывает ПОСЛЕ → перебивает выставленный ``DENY``.
    """

    _BLOCK_PREFIXES = (
        "/dashboard/",
        "/accounts/",
        "/admin/",
        "/catalog/",
        "/imports/",
        "/promotions/",
        "/crm/",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if getattr(response, "xframe_options_exempt", False):
            return response  # G10 embed-виджет — оставляем открытым для чужих сайтов
        if not request.path.startswith(self._BLOCK_PREFIXES):
            response["X-Frame-Options"] = "SAMEORIGIN"
        return response


class PackageScopeMiddleware:
    """T-8.32b: лёгкий пакет («Aktionen», «Eintrag») видит только свои экраны кабинета.

    Остальное под кабинетными префиксами — страница «In Ihrem Paket nicht enthalten» (403):
    не 404 (тот значит «модуль выключен»), не молчаливый 302 (закладка ломалась бы без
    объяснения). Fetch/POST — JSON 403. Витрину и вход не трогаем; аноним получает свой
    редирект на логин от вьюхи. Пакет Laden — без изменений (белого списка нет)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        from . import packages

        tenant = getattr(request, "tenant", None)
        if tenant is None or getattr(tenant, "schema_name", "public") == "public":
            return None
        if not request.path.startswith(CABINET_PREFIXES):
            return None
        if not getattr(getattr(request, "user", None), "is_authenticated", False):
            return None
        match = getattr(request, "resolver_match", None)
        name = getattr(match, "view_name", "") or ""
        if packages.view_allowed(tenant, name):
            return None
        return self._not_included(request, packages.package_of(tenant))

    @staticmethod
    def _not_included(request, package):
        from django.http import JsonResponse
        from django.shortcuts import render

        accept = request.headers.get("Accept", "")
        fetch = request.headers.get("Sec-Fetch-Mode") not in (None, "navigate", "nested-navigate")
        if (
            request.method != "GET"
            or "application/json" in accept
            or request.headers.get("X-Requested-With")
            or request.headers.get("HX-Request")
            or fetch
        ):
            return JsonResponse({"error": "package"}, status=403)
        return render(
            request,
            "tenant/package_not_included.html",
            {"package_label": package.label},
            status=403,
        )


class TelegramLiteScopeMiddleware:
    """T-8.30 (Р-2): сессия из Telegram Mini App видит ТОЛЬКО лёгкие экраны.

    Действует лишь при флаге сессии ``tg_lite`` (``apps.core.tg_login``). На каждый запрос
    проверяет срок (12 ч, абсолютный) и что связь с общим ботом жива, ограничения Art. 18
    нет, пользователь всё ещё владелец — иначе выход и «Mini App neu öffnen». Затем:
    разрешённый экран — пропуск; прочий экран кабинета — страница «в Telegram недоступно»
    (fetch — JSON 403); всё остальное (витрина, служебные экраны) видит анонима —
    deny-by-default для любого входа, о котором этот список не знает.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        from . import tg_login

        if not tg_login.is_tg_session(request):
            return None
        tenant = getattr(request, "tenant", None)
        if tenant is None or getattr(tenant, "schema_name", "public") == "public":
            return None
        match = getattr(request, "resolver_match", None)
        name = getattr(match, "view_name", "") or ""
        if name in ("tg-start", "tg-lite-info"):
            return None
        reason = self._revoked(request, tenant)
        if reason:
            from django.contrib.auth import logout

            logout(request)
            return self._info(request, reason)
        if name in tg_login.TG_LITE_VIEWS:
            return None
        if request.path.startswith(CABINET_PREFIXES):
            return self._info(request, "")
        from django.contrib.auth.models import AnonymousUser

        request.user = AnonymousUser()
        return None

    @staticmethod
    def _revoked(request, tenant) -> str:
        import time

        from . import tg_login

        flag = request.session.get(tg_login.SESSION_KEY) or {}
        try:
            uid = int(flag.get("uid"))
            exp = int(flag.get("exp"))
        except (TypeError, ValueError, AttributeError):
            return "beendet"
        if exp < time.time():
            return "abgelaufen"
        user = getattr(request, "user", None)
        # Пользователь уже загружен и активен — хватает одной проверки роли.
        if not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
            return "beendet"
        from .models import Membership

        if not Membership.objects.filter(user_id=user.pk, role=Membership.ROLE_OWNER).exists():
            return "beendet"
        if not tg_login.telegram_allowed(uid, tenant, user.pk):
            return "beendet"
        return ""

    @staticmethod
    def _info(request, reason: str):
        from django.http import JsonResponse
        from django.shortcuts import redirect
        from django.urls import reverse

        accept = request.headers.get("Accept", "")
        fetch = request.headers.get("Sec-Fetch-Mode") not in (None, "navigate", "nested-navigate")
        if (
            "application/json" in accept
            or request.headers.get("X-Requested-With")
            or request.headers.get("HX-Request")
            or fetch
        ):
            return JsonResponse({"error": "tg_lite"}, status=403)
        url = reverse("tg-lite-info")
        return redirect(f"{url}?grund={reason}" if reason else url)


class LegacyRedirectMiddleware:
    """M21.1: старые адреса после переезда (``core.LegacyRedirect``).

    Смотрит ТОЛЬКО на ответ 404 витрины бизнеса (GET/HEAD): существующие
    страницы перекрыть нельзя, обычные запросы не платят ни одного запроса к
    БД. Найдено правило → 301 на локальный путь или 410 (та же страница 404 со
    статусом «Gone» — поисковик быстрее выбрасывает адрес). Ошибка БД (таблицы
    ещё нет в схеме, сбой) → исходный 404: переадресация не должна ронять сайт.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if response.status_code != 404 or request.method not in ("GET", "HEAD"):
            return response
        from django.db import DatabaseError
        from django_tenants.utils import get_public_schema_name

        tenant = getattr(request, "tenant", None)
        if getattr(tenant, "schema_name", None) in (None, get_public_schema_name()):
            return response
        from django.http import HttpResponsePermanentRedirect

        from . import legacy_redirects

        try:
            rule = legacy_redirects.match(request.path, request.META.get("QUERY_STRING", ""))
            if rule is not None:
                legacy_redirects.record_hit(rule)
        except DatabaseError:
            return response
        if rule is None:
            return response
        if rule.status == rule.STATUS_GONE or not rule.target:
            response.status_code = 410
            return response
        return HttpResponsePermanentRedirect(rule.target)


class AdminGuardMiddleware:
    """SEC-C-M4 (аудит 2026-11-01): админка платформы `/admin/`.

    - Лимит попыток входа по сети клиента (IPv6 — /64): `ADMIN_LOGIN_RATE` (10 за 15 мин).
    - Опционально — только из своих сетей: `ADMIN_ALLOWED_NETWORKS` (CIDR через запятую).
      Вне списка — 404, как будто админки нет. Пусто — без ограничения по сети.
    Работает только на public-схеме: у бизнесов `/admin/` нет вовсе.
    """

    LOGIN_PATH = "/admin/login/"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith("/admin/") and _is_public(request):
            blocked = self._blocked(request)
            if blocked is not None:
                return blocked
        return self.get_response(request)

    def _blocked(self, request):
        from django.conf import settings
        from django.http import Http404, HttpResponse

        from apps.core import ratelimit

        if not _ip_allowed(ratelimit.client_ip(request), settings.ADMIN_ALLOWED_NETWORKS):
            raise Http404
        if request.method == "POST" and request.path == self.LOGIN_PATH:
            limit, window = settings.ADMIN_LOGIN_RATE
            if ratelimit.hit(
                "admin-login", ratelimit.client_net(request), limit=limit, window=window
            ):
                return HttpResponse("Too many attempts", status=429)
        return None


def _is_public(request) -> bool:
    tenant = getattr(request, "tenant", None)
    return getattr(tenant, "schema_name", "public") == "public"


def _ip_allowed(raw: str, networks) -> bool:
    import ipaddress

    nets = [n.strip() for n in (networks or []) if n and n.strip()]
    if not nets:
        return True
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return False
    for net in nets:
        try:
            if addr in ipaddress.ip_network(net, strict=False):
                return True
        except ValueError:
            continue
    return False


class SuspendedTenantMiddleware:
    """SEC-C-M3 (аудит 2026-11-01): `Tenant.is_active=False` (приостановка подписки,
    блокировка оператором) выключает ВИТРИНУ — 410 «vorübergehend nicht verfügbar».

    Кабинет, вход, оплата подписки, вебхуки и служебные пути работают: владелец должен
    иметь возможность войти и оплатить (SubscriptionSM: «дашборд read-only»). Члены
    команды витрину видят (предпросмотр)."""

    EXEMPT = (
        "/accounts/",
        "/static/",
        "/media/",
        "/health/",
        "/internal/",
        "/tg/",
        "/start/",
        "/anmelden/",
        "/team/beitreten/",
        "/stripe/",
        "/webhooks/",
        "/billing/",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tenant = getattr(request, "tenant", None)
        if (
            tenant is not None
            and getattr(tenant, "schema_name", "public") != "public"
            and not getattr(tenant, "is_active", True)
            and not request.path.startswith(CABINET_PREFIXES + self.EXEMPT)
            and not getattr(getattr(request, "user", None), "is_authenticated", False)
        ):
            from django.http import HttpResponse
            from django.template.loader import render_to_string

            # Без контекст-процессоров: у приостановленного бизнеса витринные данные
            # (меню, контакты, тема) не показываем вовсе.
            body = render_to_string("storefront_suspended.html", {"request": request})
            return HttpResponse(body, status=410)
        return self.get_response(request)


#: FB-33 E1 (ревью): nonce в заголовок CSP — только когда nonce несут ВСЕ инлайн-скрипты
#: страницы. С nonce в `script-src` браузер перестаёт верить `'unsafe-inline'`, и скрипты
#: без nonce уходят в отчёты нарушений (в блокирующем режиме — ломаются). Заголовок с nonce
#: идёт на ЛЮБОЙ странице, где шаблон вывел nonce (на витрине — всегда, через `_base.html`).
#: Nonce несут: `event_detail.html` (с E1), `_base.html`, `_media_gallery.html`,
#: `_point_map.html`, `_action_bar.html`, `_grid_view_script.html`,
#: `_option_picker_script.html`, `_slider_script.html` (A1b, 20-e1-csp). У ≈30 других
#: частичных шаблонов витрины nonce нет — до блокирующего режима (roadmap `20-csp-rest`).
CSP_NONCE_IN_HEADER = True


class CSPNonce:
    """FB-33 E1: nonce инлайн-скриптов одного ответа (`request.csp_nonce`).

    Ленивый по смыслу: в заголовок CSP попадает, только если шаблон его вывел
    (`nonce="{{ request.csp_nonce }}"`) и включён `CSP_NONCE_IN_HEADER`. Иначе политика прежняя — с nonce в `script-src`
    браузер перестаёт верить `'unsafe-inline'`, и скрипты без nonce на остальных
    страницах ушли бы в отчёты нарушений."""

    __slots__ = ("value", "used")

    def __init__(self):
        self.value = secrets.token_urlsafe(16)
        self.used = False

    def __str__(self):
        self.used = True
        return self.value


#: Директивы, где `<script>` сверяется с nonce (29f: `script-src-elem` сильнее `script-src` для элементов).
#: `script-src-attr` nonce не принимает (обработчики в атрибутах) — туда не пишем.
_NONCE_DIRECTIVES = ("script-src", "script-src-elem")
#: Директивы, откуда блокирующий режим снимает `'unsafe-inline'` (29f: и `-elem`, и `-attr`).
_SCRIPT_DIRECTIVES = ("script-src", "script-src-elem", "script-src-attr")


def _policy_with_nonce(policy: str, nonce: str) -> str:
    """`'nonce-…'` в каждую `script-src` и `script-src-elem`; без таких директив политика как была."""
    parts = [p.strip() for p in policy.split(";")]
    changed = False
    for i, part in enumerate(parts):
        # 29-DR: имя директивы — как у браузера: до любого пробела, без учёта регистра
        if (part.split() or [""])[0].lower() in _NONCE_DIRECTIVES:
            parts[i] = f"{part} 'nonce-{nonce}'"
            changed = True
    return "; ".join(parts) if changed else policy


#: FB-33 28c: где блокирующий CSP витрины НЕ ставится (только Report-Only), даже при флаге:
#: кабинет (и разделы на корне субдомена), вход и токен-входы владельца (`/start/<token>/`,
#: `/tg/start/<token>/` — автоотправка формы скриптом), Mini App, приглашение в команду,
#: превью Студии и черновика. Признак витрины — `nonce.used` (`_base.html` витрины выводит
#: nonce всегда) ∧ схема бизнеса ∧ путь не здесь ∧ нет параметров превью.
CSP_ENFORCE_SKIP_PREFIXES = (
    "/dashboard/",
    "/catalog/",
    "/promotions/",
    "/imports/",
    "/crm/",
    "/accounts/",
    "/admin/",
    "/anmelden/",
    "/start/",
    "/tg/",
    "/team/beitreten/",
    "/vorschau/",
    "/design-testen/",
)
#: Параметры превью Студии/дизайна (`?preview=1`, `?tpl=`, `?look=`, `?bundle=`): кадр редактора
#: несёт свои скрипты инспектора — только Report-Only.
CSP_ENFORCE_SKIP_PARAMS = ("preview", "tpl", "look", "bundle", "embed")


def _strip_unsafe_inline_script(policy: str) -> str:
    """`'unsafe-inline'` снимается только из `script-src*`; остальные директивы (`style-src`) как были."""
    parts = [p.strip() for p in policy.split(";")]
    for i, part in enumerate(parts):
        words = part.split()
        if words and words[0].lower() in _SCRIPT_DIRECTIVES:
            parts[i] = " ".join(w for w in words if w.lower() != "'unsafe-inline'")
    return "; ".join(parts)


def _enforce_storefront_csp(request, nonce: CSPNonce) -> bool:
    """FB-33 28c: блокирующий CSP — флаг ∧ nonce выведен ∧ схема бизнеса ∧ не кабинет/вход/превью."""
    from django.conf import settings
    from django_tenants.utils import get_public_schema_name

    # без nonce в заголовке блокирующая политика без 'unsafe-inline' сломала бы все инлайн-скрипты (ревью 28c)
    if (
        not CSP_NONCE_IN_HEADER
        or not getattr(settings, "CSP_ENFORCE_STOREFRONT", False)
        or not nonce.used
    ):
        return False
    schema = getattr(getattr(request, "tenant", None), "schema_name", "") or ""
    if not schema or schema == get_public_schema_name():
        return False
    if request.path.startswith(CSP_ENFORCE_SKIP_PREFIXES):
        return False
    return not any(key in request.GET for key in CSP_ENFORCE_SKIP_PARAMS)


class CSPReportOnlyMiddleware:
    """SEC-E-M3 (аудит 2026-11-01): Content-Security-Policy в режиме ОТЧЁТА.

    Ничего не блокирует: браузер шлёт нарушения на `CSP_REPORT_URI` (например, адрес
    security-отчётов Sentry). Месяц сбора → разбор → включение блокирующего режима.
    Пустой `CSP_REPORT_ONLY` выключает заголовок. FB-33 E1: у запроса — свой nonce
    (`request.csp_nonce`, см. `CSPNonce`)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.conf import settings

        nonce = request.csp_nonce = CSPNonce()
        response = self.get_response(request)
        policy = getattr(settings, "CSP_REPORT_ONLY", "") or ""
        if (
            policy
            and "Content-Security-Policy-Report-Only" not in response
            and response.get("Content-Type", "").startswith("text/html")
        ):
            if CSP_NONCE_IN_HEADER and nonce.used:
                policy = _policy_with_nonce(policy, nonce.value)
            uri = getattr(settings, "CSP_REPORT_URI", "") or ""
            header = "Content-Security-Policy-Report-Only"
            if (
                "Content-Security-Policy" not in response
                # G10 iframe-виджет для чужих сайтов: блокирующий frame-ancestors 'self' его сломал бы
                and not getattr(response, "xframe_options_exempt", False)
                # без script-src nonce некуда поставить — блокирующий default-src резал бы и скрипты с nonce
                and f"'nonce-{nonce.value}'" in policy
                and _enforce_storefront_csp(request, nonce)
            ):
                # 28c: та же политика без 'unsafe-inline' в script-src; отчёты идут и дальше.
                header = "Content-Security-Policy"
                policy = _strip_unsafe_inline_script(policy)
            response[header] = f"{policy}; report-uri {uri}" if uri else policy
        return response


class PersonalPageHeadersMiddleware:
    """FB-33 D8: личная страница по коду/токену (`personal_pages.PERSONAL_ROUTES`) —
    `X-Robots-Tag: noindex, nofollow` и `Referrer-Policy: same-origin` у любого ответа
    (HTML, SVG, PDF, ICS): адрес с токеном — ключ к данным клиента. Обычные страницы — как
    были. Стоит после SecurityMiddleware: ответ идёт снизу вверх, её `setdefault` не
    перебивает наш Referrer-Policy."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if personal_pages.is_personal(request):
            response["X-Robots-Tag"] = personal_pages.ROBOTS
            response["Referrer-Policy"] = personal_pages.REFERRER_POLICY
        return response
