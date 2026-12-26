"""Настройки для тестов (pytest).

Базируемся на base (НЕ development): development добавляет debug_toolbar,
который при рендере вьюх в тестах падает (его модель не в INSTALLED_APPS после
нашей пересборки). Тестам toolbar не нужен.

django-tenants держит TENANT_APPS только в схемах арендаторов, а pytest-django
мигрирует public-БД → таблиц TENANT-приложений в тестах нет. Поэтому объявляем
ВСЕ приложения как SHARED: стандартный migrate создаёт все таблицы в public,
роутер остаётся на месте (django-tenants требует его на старте).
"""

import os as _os

from ._xdist import worker_cache as _worker_cache
from .base import *  # noqa: F401, F403
from .base import BASE_DIR, SHARED_APPS, STORAGES, TENANT_APPS

DEBUG = False
PERMS_STRICT = True  # KA-12 E6.7: опечатка в ключе права — ошибка, а не тихий False
ALLOWED_HOSTS = ["*"]
TENANT_DOMAIN_BASE = "siteadaptor.de"

# T-10 D-1: тесты создают схемы миграциями; копирование включают сами тесты шаблона.
TENANT_TEMPLATE_SCHEMA = ""
# Кэш публичной выдачи выключен: тесты вьюх иначе перекрёстно загрязняются
# отрендеренным HTML (общий Redis). Сам кэш тестируется с override_settings.
PUBLIC_PAGE_CACHE_TTL = 0
NEXT_FREE_CACHE_TTL = 0

# Все tenant-приложения видны и как shared → их таблицы создаются в public.
SHARED_APPS = list(SHARED_APPS) + [a for a in TENANT_APPS if a not in SHARED_APPS]
INSTALLED_APPS = list(SHARED_APPS)

# Почта в память, без внешних провайдеров.
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
ACCOUNT_EMAIL_VERIFICATION = "optional"

# Локальное файловое хранилище вместо S3.
STORAGES["default"] = {
    "BACKEND": "django.core.files.storage.FileSystemStorage",
    "OPTIONS": {"location": str(BASE_DIR / "media")},
}
# Статика без манифеста: тесты рендерят {% static 'css/app.css' %} без
# collectstatic — ManifestStaticFilesStorage иначе требует манифест и падает.
STORAGES["staticfiles"] = {
    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
}
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
# P0-2: маршрут /media/ строится в urlconf при импорте по этому флагу. В base.py
# он зависит от окружения (AWS_ACCESS_KEY_ID в env → S3 → False), и тогда гейт
# `core.media_views.serve_media` в тестах не резолвится вовсе. Хранилище выше
# уже файловое — держим и раздачу детерминированно включённой.
SERVE_MEDIA = True

# AI-0: тесты без сети и без ключей из окружения — только фейковый провайдер.
AI_ENABLED = False
AI_REQUIRE_EU = False
AI_ROUTE_FAST = ["fake"]
AI_ROUTE_STRONG = ["fake"]
AI_FAKE_MODE = "ok"
AI_PRICES = {}
ANTHROPIC_API_KEY = OPENAI_API_KEY = AZURE_OPENAI_API_KEY = MISTRAL_API_KEY = ""
AWS_BEDROCK_ACCESS_KEY_ID = AWS_BEDROCK_SECRET_ACCESS_KEY = ""

# SEC-D2: вебхук без секрета отвечает 503 — тесты вьюхи подменяют construct_event и
# ждут обработку, поэтому секрет задан (тест на 503 ставит "" сам).
STRIPE_WEBHOOK_SECRET = "whsec_test"

# PH-12a: под pytest-xdist — своя база Redis на воркер (общий FLUSHDB давал флаки).
CACHES = {**CACHES}  # noqa: F405
CACHES["default"] = {**CACHES["default"]}
_loc, _prefix = _worker_cache(
    CACHES["default"]["LOCATION"], _os.environ.get("PYTEST_XDIST_WORKER", "")
)
CACHES["default"]["LOCATION"] = _loc
if _prefix:
    CACHES["default"]["KEY_PREFIX"] = _prefix
