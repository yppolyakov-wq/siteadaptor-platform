"""Onboarding-Wizard (Track D / AB6): состояние пошаговой настройки бизнеса.

Мастер живёт на /dashboard/setup/ (apps.core.views.setup_view — тонкий диспетчер,
слайды — apps.core.setup_steps): одно решение на шаг, каждый можно пропустить,
прогресс резюмируется. Состояние — в Tenant.site_config["onboarding"]
(normalize пропускает ключ verbatim): state v2
{"v": 2, "step": "<key>", "done": [keys], "skipped": [keys], "completed": bool}.
Легаси-формат v1 (int-шаги 1..7 из прода) консервативно мапится в get_state;
completed никогда не понижается.

Порядок и метаданные шагов — ЕДИНЫЙ реестр SETUP_STEPS (AB6.1): он питает рельсу
прогресса мастера (✓/⏭/○ + прыжок ?step=<key> к пропущенному), а далее (AB6.2/AB7)
— чек-лист готовности и бейджи плиток дашборда.
"""

from collections.abc import Callable
from dataclasses import dataclass

# Канонический алиас `_` — только его извлекает makemessages (алиас `_l`/`_t`
# проходил мимо обоих i18n-гейтов: ревью 2026-08-19).
from django.utils.translation import gettext_lazy as _

from apps.core.config_write import SKIP, update_config


@dataclass(frozen=True)
class SetupStep:
    """Шаг мастера: метаданные для рельсы/диспетчера.

    check(tenant) → bool: шаг выполнен по РЕАЛЬНОМУ контенту (авто-✓ в рельсе,
    даже без явного «Weiter»); None = только ручное done. gate(tenant) → bool:
    показывать ли шаг (модули/архетип); скрытый шаг вне рельсы и вне счётчика, но
    достижим прыжком ?step= (escape-hatch). tile_url — плитки AB7 (позже)."""

    key: str
    icon: str
    label: str  # короткая подпись рельсы (DE, язык задач)
    check: Callable | None = None
    gate: Callable | None = None
    tile_url: str = ""


# --- check/gate (AB6.2): «done по реальному контенту» + видимость шага ------------
def _check_start(t) -> bool:
    # AB6.9: слайд «Start» выполнен, когда добавлены демо-примеры (или шаг пройден
    # явно — это учитывает state["done"] в _is_done).
    from . import demo

    return demo.has_demo(t)


def _check_company(t) -> bool:
    return bool(t.public_email or t.public_phone or t.address)


def _check_language(t) -> bool:
    # AB6.2-lang: языки уже настроены (в мастере или кабинете «Sprachen») → авто-✓.
    # Свежий тенант (enabled_locales=[]) — шаг pending, дефолт де-факто немецкий.
    return bool(t.enabled_locales)


def _check_offer(t) -> bool:
    return _has_offering(t)  # определён ниже; резолвится в рантайме


def _check_home(t) -> bool:
    # X2a: галерея тоже считается «главная наполнена» — признак пришёл из
    # readiness-чек-листа (пункт «banner»), который свёрнут в единый список.
    cfg = t.site_config if isinstance(t.site_config, dict) else {}
    return bool(cfg.get("hero_title") or cfg.get("hero_image") or cfg.get("gallery"))


def _check_about(t) -> bool:
    # AB6.10: «Über uns» — свой слайд (страница о компании + шаблоны блоков).
    cfg = t.site_config if isinstance(t.site_config, dict) else {}
    return bool(cfg.get("about_title") or cfg.get("about_text"))


def _check_texts(t) -> bool:
    # AB6.10: about уехал на слайд `about` — texts отвечает только за правовое.
    # AIS-W W4-0: «готово» = Impressum полный (§ 5 DDG), а не «есть хоть какой-то
    # LegalDoc» — один предикат с реестром готовности. Вне схемы тенанта — не ✓.
    from apps.core import readiness

    return readiness.is_done(t, "impressum") is True


_CHECKOUT_MODULES = ("orders", "booking", "stays", "events", "jobs")


def _gate_detail(t) -> bool:
    # AB6.10: настройка страницы товара/услуги/номера/события — только если у
    # архетипа есть детальная страница (jobs/promotions настраивать нечего).
    from apps.core import archetypes

    return archetypes.primary_module(t) in ("catalog", "booking", "stays", "events")


def _gate_business(t) -> bool:
    # Тип бизнеса задаётся при регистрации → слайд скрыт (не сбивать с толку);
    # достижим по «Andere Branche / erweitern» (?step=business) для смежных архетипов.
    return not bool(t.business_type)


def _gate_category(t) -> bool:
    return t.is_module_active("catalog")


def _gate_payment(t) -> bool:
    return any(t.is_module_active(m) for m in _CHECKOUT_MODULES)


# --- AIS-W W4-1: мастер v4 — тот же реестр, другой набор видимых шагов ------------------


def is_v4(t) -> bool:
    """Мастер v4: ставит регистрация при SETUP_WIZARD_V4 (`flow` + неопубликованный сайт).

    Неопубликованный сайт — всегда v4, даже если снимочный писатель уронил ключ
    `onboarding`: опубликовать его можно только шагом «recht»."""
    if getattr(t, "published_at", True) is None:
        return True
    cfg = t.site_config if isinstance(t.site_config, dict) else {}
    raw = cfg.get("onboarding") if isinstance(cfg.get("onboarding"), dict) else {}
    return raw.get("flow") == "v4"


def _v3_only(gate=None):
    """Шаг мастера v3: у v4 скрыт (его настройки — по умолчанию по типу или позже)."""

    def check(t) -> bool:
        if is_v4(t):
            return False
        return True if gate is None else gate(t)

    return check


def _gate_v4(t) -> bool:
    return is_v4(t)


#: AIS-3: что у владельца уже есть (порядок = порядок карточек на экране).
HAD_KEYS = ("website", "google", "photo", "none")


def had(t) -> list[str]:
    cfg = t.site_config if isinstance(t.site_config, dict) else {}
    raw = (cfg.get("onboarding") or {}).get("had")
    return [k for k in HAD_KEYS if isinstance(raw, list) and k in raw]


def _check_quelle(t) -> bool:
    return bool(had(t)) or bool(sentence(t))


def _state(t) -> dict:
    cfg = t.site_config if isinstance(t.site_config, dict) else {}
    raw = cfg.get("onboarding")
    return raw if isinstance(raw, dict) else {}


#: AIS-2: фраза «Beschreiben Sie Ihr Geschäft in einem Satz» (≤ setup_assistant.TEXT_MAX).
SENTENCE_MAX = 400


def sentence(t) -> str:
    raw = _state(t).get("sentence")
    return raw if isinstance(raw, str) else ""


def sentence_lines(t) -> list[dict]:
    from apps.core import offer_sentence

    return offer_sentence.clean_lines(_state(t).get("sentence_lines"))


def set_sentence(tenant, text: str, lines) -> None:
    """Единственный писатель `onboarding["sentence"]`/`["sentence_lines"]` (под блокировкой
    строки, без пересборки site_config); пустая фраза оба ключа убирает (presence-minimal)."""
    from django.db import transaction

    from apps.core import offer_sentence
    from apps.tenants.models import Tenant

    text = (text or "").strip()[:SENTENCE_MAX]
    cleaned = offer_sentence.clean_lines(lines) if text else []
    with transaction.atomic():
        locked = Tenant.objects.select_for_update().get(pk=tenant.pk)
        locked.auto_create_schema = False
        cfg = dict(locked.site_config or {})
        state = dict(cfg.get("onboarding") or {})
        if text:
            state["sentence"] = text
        else:
            state.pop("sentence", None)
        if cleaned:
            state["sentence_lines"] = cleaned
        else:
            state.pop("sentence_lines", None)
        cfg["onboarding"] = state
        locked.site_config = cfg
        locked.save(update_fields=["site_config"])
    tenant.site_config = cfg


def clean_had(keys) -> list[str]:
    """Выбор экрана «Was haben Sie schon?»: только известные ключи; «none» снимает остальные."""
    picked = [k for k in HAD_KEYS if k in set(keys or ())]
    return ["none"] if "none" in picked else picked


def import_run_id(t) -> str:
    cfg = t.site_config if isinstance(t.site_config, dict) else {}
    raw = (cfg.get("onboarding") or {}).get("import_run")
    return raw if isinstance(raw, str) else ""


def set_had(tenant, keys, *, import_run=None) -> list[str]:
    """Единственный писатель `onboarding["had"]` (под блокировкой строки, без пересборки
    site_config); пустой выбор ключ убирает (presence-minimal)."""
    from django.db import transaction

    from apps.tenants.models import Tenant

    picked = clean_had(keys)
    with transaction.atomic():
        locked = Tenant.objects.select_for_update().get(pk=tenant.pk)
        locked.auto_create_schema = False
        cfg = dict(locked.site_config or {})
        state = dict(cfg.get("onboarding") or {})
        if picked:
            state["had"] = picked
        else:
            state.pop("had", None)
        if import_run is not None:
            state["import_run"] = str(import_run)
        cfg["onboarding"] = state
        locked.site_config = cfg
        locked.save(update_fields=["site_config"])
    tenant.site_config = cfg
    return picked


def _check_recht(t) -> bool:
    return getattr(t, "published_at", None) is not None


# AB6.2/AB6.10: целевая карта слайдов (планы master-slides-v3 §0d +
# signup-confirm-wizard-plan-2026-07-17 §2, порядок владельца: язык → товар →
# страница товара → категория → главная → о компании → тексты → оплата в конце).
# business — escape-hatch (gate скрывает, тип уже выбран при регистрации);
# detail/category/payment — гейт по архетипу/модулям. Порядок = порядок рельсы.
SETUP_STEPS = (
    SetupStep("business", "🏪", _("Branche"), gate=_gate_business),
    SetupStep("start", "🚀", _("Start"), check=_check_start, gate=_v3_only()),
    # AB6.10: языки СРАЗУ после старта (порядок владельца 2026-07-17) — контент
    # дальнейших шагов заполняется на каждом включённом языке.
    SetupStep(
        "language",
        "🌐",
        _("Sprachen"),
        check=_check_language,
        tile_url="languages",
        gate=_v3_only(),
    ),
    # AIS-3: мастер v4 начинается с «Was haben Sie schon?» — только выбор и маршрут.
    SetupStep("quelle", "🧭", _("Was haben Sie schon?"), check=_check_quelle, gate=_gate_v4),
    SetupStep("company", "🏠", _("Firma & Logo"), check=_check_company),
    SetupStep("stil", "🎨", _("Stil"), tile_url="site-home", gate=_v3_only()),
    SetupStep("menu", "🧭", _("Menü"), tile_url="site-menu", gate=_v3_only()),
    SetupStep("offer", "🛍️", _("Angebot"), check=_check_offer, gate=_v3_only()),
    # AIS-W W4-2: у v4 — строки «Name — Preis» → проверка → пачка (без ИИ).
    SetupStep("pruefen", "🛍️", _("Angebot"), check=_check_offer, gate=_gate_v4),
    # AB6.10: вид страницы товара/услуги/номера (стиль карточек + секции детали).
    SetupStep("detail", "🧾", _("Produktseite"), gate=_v3_only(_gate_detail)),
    SetupStep(
        "category",
        "📁",
        _("Kategorien"),
        gate=_v3_only(_gate_category),
        tile_url="catalog:category-list",
    ),
    SetupStep(
        "home", "🖼️", _("Startseite"), check=_check_home, tile_url="site-home", gate=_v3_only()
    ),
    # AB6.10: «О компании» — свой слайд с шаблонами страницы (page_blocks["info"]).
    SetupStep("about", "🏢", _("Über uns"), check=_check_about, gate=_v3_only()),
    SetupStep(
        "texts", "📄", _("Recht"), check=_check_texts, tile_url="legal-docs", gate=_v3_only()
    ),
    # AB6.10: оплата/доставка — в конец («если есть» — гейт по чекаут-модулям).
    SetupStep(
        "payment",
        "💳",
        _("Zahlung"),
        gate=_v3_only(_gate_payment),
        tile_url="payment-settings",
    ),
    # AIS-W W4-1: мастер v4 — право и публикация (последний шаг перед «Fertig»).
    SetupStep(
        "recht",
        "🚀",
        _("Veröffentlichen"),
        check=_check_recht,
        gate=_gate_v4,
        tile_url="setup",
    ),
    SetupStep("done", "🎉", _("Fertig")),
)
STEP_KEYS = tuple(s.key for s in SETUP_STEPS)
_STEP_BY_KEY = {s.key: s for s in SETUP_STEPS}
_FINAL = STEP_KEYS[-1]
TOTAL_STEPS = len(SETUP_STEPS)

# Легаси-ремап на новую карту. v1-int (прод до AB6.1) → старый слаг → новый ключ;
# v2-AB6.1-слаги (business/template/modules/basics/hero/content/done) → новые ключи.
# Дропнутые слайды (modules) приземляются на company; новые ключи маппятся сами
# (_REMAP.get(k, k)). completed никогда не понижается.
_LEGACY_INT_TO_OLD = {
    1: "business",
    2: "template",
    3: "modules",
    4: "basics",
    5: "hero",
    6: "content",
    7: "done",
}
_REMAP = {
    "template": "stil",
    "modules": "company",
    "basics": "company",
    "hero": "home",
    "content": "offer",
}

# AB3 (анти-Битрикс): визуальные карточки типов бизнеса для шага 1 мастера и
# визуализации при регистрации — эмодзи + короткое «что это даёт» на ЯЗЫКЕ ЗАДАЧ
# (не сущностей). Ключи — Tenant.BUSINESS_TYPES; неизвестный → нейтральная иконка.
BUSINESS_TYPE_META = {
    "bakery": ("🥐", _("Brot, Brötchen & Kuchen — Vorbestellung & Abholung")),
    "butcher": ("🥩", _("Fleisch & Wurst — Vorbestellung, Partyservice")),
    "grocery": ("🛒", _("Lebensmittel — Sortiment, Aktionen & Treue")),
    "clothing": ("👗", _("Mode — Online-Shop mit Größen & Versand")),
    "restaurant": ("🍽️", _("Speisekarte, Tischreservierung & Lieferung")),
    "cafe": ("☕", _("Karte, Reservierung & Treuekarte")),
    "retail": ("🛍️", _("Einzelhandel — Online-Shop, Versand & Abholung")),
    "online_shop": ("📦", _("Online-Shop — verkaufen & versenden, ohne Ladengeschäft")),
    "tour_operator": ("🧭", _("Touren & Events — Tickets und Termine")),
    "hotel": ("🛏️", _("Zimmer & Ferienwohnungen — Buchung nach Datum")),
    # S6: реальные архетипы (язык задач, как остальные карточки).
    "friseur": ("💇", _("Salon — Termine online, Bewertungen & Treuekarte")),
    "handwerker": ("🔧", _("Handwerk — Anfragen, Angebote & Kostenvoranschläge")),
    "werkstatt": ("🚗", _("KFZ-Werkstatt — Termine & Kostenvoranschläge")),
    "events": ("🎟️", _("Veranstalter — Tickets, Termine & Teilnehmerlisten")),
    # GK-1: кейтеринг как основной бизнес (Anfrage → Angebot → Event).
    "catering": ("🍽️", _("Catering & Partyservice — Anfragen, Angebote & Event-Planung")),
    "other": ("✨", _("Etwas anderes — frei konfigurierbar")),
}


# #3/#5 (фидбэк владельца): «Demo ansehen» на карточках типов бизнеса → открыть
# ЖИВУЮ демо-витрину этого архетипа. Демо-тенанты создаёт `seed_demo_tenants`; они
# живут на стабильных поддоменах (kit.subdomain или «<kit>-demo»). Тип бизнеса → kit-
# поддомен ближайшего демо. Идёт волновой развод общих демо на dedicated-киты
# (план docs/demo-kits-per-type-plan-2026-07-10.md): волны 1–3 — bakery/butcher/cafe/
# clothing/tour_operator ✅; O-6: online_shop → dedicated «Zweitgut Outlet»;
# пока делят: ритейл → магазин; события → retreat.
DEMO_KIT_HOST = {
    "bakery": "baeckerei",  # dedicated «Backhaus Krume» (волна 1)
    "butcher": "metzgerei",  # dedicated «Metzgerei Bergmann» (волна 1)
    "grocery": "aktionsmarkt",
    "clothing": "mode",  # dedicated «Studio Nordwind» (волна 2)
    # Кнопку «Demo ansehen» типа держит бутик «Weitwerk» (2026-09-03). Аутлет
    # «Zweitgut Outlet» (O-3) — второе демо того же типа, другого жанра: он
    # доступен по своему поддомену и заведён в feature_demos как живой пример
    # B-Ware/UVP и фильтров состояния (карта типа отдаёт ОДИН адрес).
    "online_shop": "onlineshop",
    "restaurant": "restaurant-demo",
    "cafe": "cafe",  # dedicated «Café Morgenrot» (волна 2)
    "retail": "shop",
    "tour_operator": "touren",  # dedicated «Stadtgold Touren» (волна 3)
    "hotel": "hotel",
    "friseur": "friseur",
    "handwerker": "handwerker",
    "werkstatt": "werkstatt",
    "events": "retreat",
    "catering": "catering",  # GK-1: dedicated «Grüne Tafel» (кейтеринг)
    # other → без демо (нейтральный тип)
}


def _seeded_demo_hosts() -> set[str]:
    """Поддомены демо, реально созданные на сервере (есть Domain) — чтобы не показывать
    мёртвые ссылки, если `seed_demo_tenants` ещё не прогнан. Пусто при любой ошибке."""
    from django.conf import settings

    from apps.tenants.models import Domain

    base = getattr(settings, "TENANT_DOMAIN_BASE", "siteadaptor.de").split(":")[0]
    wanted = {f"{sub}.{base}" for sub in set(DEMO_KIT_HOST.values())}
    try:
        return set(Domain.objects.filter(domain__in=wanted).values_list("domain", flat=True))
    except Exception:  # noqa: BLE001 — нет таблицы/схемы → без демо-кнопок
        return set()


def business_type_cards(request=None) -> list[dict]:
    """AB3: типы бизнеса как визуальные карточки ({value, label, icon, blurb, demo_url})
    в порядке модели. Для шага 1 мастера онбординга и визуализации архетипов при
    регистрации. `demo_url` — ссылка на живую демо-витрину архетипа (пусто, если демо
    для этого типа не засеяно; #3/#5)."""
    from django.conf import settings

    from apps.tenants import signup_directions
    from apps.tenants.models import Tenant

    base = getattr(settings, "TENANT_DOMAIN_BASE", "siteadaptor.de")  # с портом (dev)
    base_host = base.split(":")[0]
    scheme = getattr(request, "scheme", "https") if request is not None else "https"
    seeded = _seeded_demo_hosts()

    cards = []
    for value, label in Tenant.BUSINESS_TYPES:
        icon, blurb = BUSINESS_TYPE_META.get(value, ("✨", ""))
        sub = DEMO_KIT_HOST.get(value)
        demo_url = f"{scheme}://{sub}.{base}/" if sub and f"{sub}.{base_host}" in seeded else ""
        cards.append(
            {
                "value": value,
                "label": str(label),
                "icon": icon,
                "blurb": blurb,
                "demo_url": demo_url,
                # FB-26: какие чипы «Was verkaufen Sie?» подходят нише (фильтр на странице).
                "chips": signup_directions.niche_chips(value),
                "terms": signup_directions.search_terms(value),  # FB-26b: поиск ниши
            }
        )
    return cards


def _ordered(keys) -> list[str]:
    """Список ключей шагов в порядке реестра (стабильный state без дублей)."""
    wanted = set(keys)
    return [k for k in STEP_KEYS if k in wanted]


def _remap_key(key: str) -> str | None:
    """Легаси-слаг/новый ключ → актуальный ключ реестра (или None, если неведом)."""
    new = _REMAP.get(key, key)
    return new if new in _STEP_BY_KEY else None


def get_state(tenant) -> dict:
    """Валидное состояние мастера из site_config (мусор → дефолты).

    Ремапит на текущую карту (AB6.2): v2-слаги старой карты AB6.1 и v1-int из прода
    приводятся к новым ключам через `_REMAP`; шаги без соответствия отбрасываются,
    дропнутые (modules) приземляются на company. completed не понижается.
    """
    config = tenant.site_config if isinstance(tenant.site_config, dict) else {}
    raw = config.get("onboarding")
    raw = raw if isinstance(raw, dict) else {}
    non_final = set(STEP_KEYS[:-1])
    completed = bool(raw.get("completed"))
    if raw.get("v") == 2:
        step = _remap_key(raw.get("step")) or STEP_KEYS[0]
        raw_skipped = raw.get("skipped") if isinstance(raw.get("skipped"), list) else []
        raw_done = raw.get("done") if isinstance(raw.get("done"), list) else []
        skipped_keys = {_remap_key(k) for k in raw_skipped} & non_final
        done_keys = ({_remap_key(k) for k in raw_done} & non_final) - skipped_keys
    else:
        num = raw.get("step")
        num = num if isinstance(num, int) and 1 <= num <= len(_LEGACY_INT_TO_OLD) else 1
        step = _remap_key(_LEGACY_INT_TO_OLD[num]) or STEP_KEYS[0]
        skipped_nums = {
            s for s in raw.get("skipped", []) if isinstance(s, int) and s in _LEGACY_INT_TO_OLD
        }
        skipped_keys = {_remap_key(_LEGACY_INT_TO_OLD[n]) for n in skipped_nums} & non_final
        # v1 не хранил done-список: шаги ДО текущего int и не пропущенные — выполнены.
        passed_olds = [_LEGACY_INT_TO_OLD[n] for n in range(1, num)]
        done_keys = ({_remap_key(o) for o in passed_olds} & non_final) - skipped_keys
    state = {
        "v": 2,
        "step": step,
        "done": _ordered(done_keys),
        "skipped": _ordered(skipped_keys),
        "completed": completed,
    }
    # AIS-0: метки времени и источник — только для замера, на поведение не влияют.
    times = _clean_times(raw.get("times"))
    if times:
        state["times"] = times
    if raw.get("source") in SOURCES:
        state["source"] = raw["source"]
    if raw.get("flow") == "v4":  # AIS-W W4-1: мастер v4 (ставит регистрация)
        state["flow"] = "v4"
    batches = raw.get("offer_batches")  # AIS-W W4-2: кольцо идемпотентности «Übernehmen»
    if isinstance(batches, list):
        state["offer_batches"] = [b for b in batches if isinstance(b, dict)][-10:]
    run = raw.get("import_run")  # AIS-3: прогон импорта сайта, запущенный из мастера
    if isinstance(run, str) and len(run) <= 40:
        state["import_run"] = run
    said = raw.get("sentence")  # AIS-2: фраза владельца и строки из неё (presence-minimal)
    if isinstance(said, str) and said.strip():
        state["sentence"] = said.strip()[:SENTENCE_MAX]
        from apps.core import offer_sentence

        said_lines = offer_sentence.clean_lines(raw.get("sentence_lines"))
        if said_lines:
            state["sentence_lines"] = said_lines
    have = clean_had(raw.get("had") if isinstance(raw.get("had"), list) else [])
    if have:  # AIS-3: ответ «Was haben Sie schon?» (presence-minimal)
        state["had"] = have
    chosen = raw.get("directions")  # AIS-W W4-2: ответ «Wie verkaufen Sie?»
    if isinstance(chosen, list):
        state["directions"] = [k for k in chosen if isinstance(k, str)][:10]
    return state


# --- AIS-0: замер «время до живого сайта» (docs/ais-0-onboarding-metric-plan-2026-11-05.md) ---
#: Откуда пришло «пройдено»: wizard — владелец прошёл мастер сам; остальное — мастер
#: помечен пройденным за него (быстрый старт, демо-кит, импорт) и в замер не идёт.
SOURCES = ("wizard", "quick", "demo", "import")
#: Ключи меток: шаги реестра + «start» (первый показ мастера) + «completed».
_TIME_KEYS = frozenset((*STEP_KEYS, "start", "completed"))


def _clean_times(raw) -> dict:
    """Метки {ключ: ISO-время}; мусор (чужие ключи, не-строки, не-даты) отбрасывается."""
    if not isinstance(raw, dict):
        return {}
    from django.utils.dateparse import parse_datetime

    out = {}
    for key, value in raw.items():
        if key not in _TIME_KEYS or not isinstance(value, str):
            continue
        at = parse_datetime(value)
        # Наивное время (ручная правка) сломало бы вычитание из aware created_at в отчёте.
        if at is not None and at.tzinfo is not None:
            out[key] = value
    return out


def _stamp(state: dict, key: str) -> None:
    """Первая метка ключа (повтор не перезаписывает — нужен ПЕРВЫЙ раз)."""
    from django.utils import timezone

    times = state.setdefault("times", {})
    times.setdefault(key, timezone.now().isoformat())


def touch_start(tenant) -> None:
    """Первый показ мастера: одна запись на тенанта, повторные заходы БД не трогают."""
    state = get_state(tenant)
    # Уже завершённый мастер (легаси, быстрый старт, демо, импорт) в замер не идёт:
    # метка start без completed выглядела бы как «бросил мастер».
    if state["completed"] or "start" in state.get("times", {}):
        return

    def start(fresh, _row):
        if fresh["completed"] or "start" in fresh.get("times", {}):
            return SKIP
        _stamp(fresh, "start")

    change_state(tenant, start)


#: Ключи состояния, которые пишут точечные писатели под блокировкой (offer_batch): общий
#: change_state берёт их из БД, а не из (возможно, устаревшего) тенанта запроса.
_LOCKED_STATE_KEYS = ("offer_batches", "directions")
#: AIS-3: ключи с единственным писателем `set_had` — change_state их только переносит из БД.
_OWNED_STATE_KEYS = ("had", "import_run", "sentence", "sentence_lines")


def change_state(tenant, change) -> dict:
    """Единственный писатель состояния мастера, кроме ключей `_OWNED_STATE_KEYS`: `change(state, row)`
    правит на месте состояние из СВЕЖЕЙ строки (под блокировкой) или возвращает `SKIP` — менять
    нечего. Возвращает итоговое состояние.

    AIS-W W4-2 / AIS-3: кольцо «Übernehmen», ответы и прогон импорта здесь только переносятся как
    лежат в базе — вторая вкладка или live-сохранение их не вернёт и не сотрёт."""
    out = {}

    def mutate(row):
        raw = row.site_config.get("onboarding")
        raw = raw if isinstance(raw, dict) else {}
        state = out["state"] = get_state(row)
        if change(state, row) is SKIP:
            return SKIP
        for key in _LOCKED_STATE_KEYS:
            if isinstance(raw.get(key), list):
                state[key] = raw[key]
        for key in _OWNED_STATE_KEYS:
            if key in raw:
                state[key] = raw[key]
            else:
                state.pop(key, None)
        row.site_config["onboarding"] = state

    update_config(tenant, mutate)
    return out["state"]


def save_state(tenant, state: dict) -> None:
    """Заменить состояние целиком (кроме чужих ключей, см. `change_state`). Правке одного поля —
    `change_state`: снимок, посчитанный снаружи, вернул бы соседние поля к старым значениям."""

    def replace(fresh, _row):
        fresh.clear()
        fresh.update(state)

    change_state(tenant, replace)


def visible_keys(tenant) -> list[str]:
    """AB6.2: ключи шагов, видимых ДЛЯ ЭТОГО тенанта (gate пройден) — рельса,
    навигация и счётчик работают по ним. Скрытые (business/category/payment без
    условий) остаются достижимы прыжком ?step= (escape-hatch)."""
    return [k for k in STEP_KEYS if (_STEP_BY_KEY[k].gate is None or _STEP_BY_KEY[k].gate(tenant))]


def _is_done(spec, tenant, state) -> bool:
    """Шаг «выполнен»: явный done, ИЛИ авто-✓ по контенту (check), ИЛИ мастер
    завершён и шаг не пропущен."""
    if spec.key in state["skipped"]:
        return False
    if spec.key in state["done"]:
        return True
    if spec.check is not None and spec.check(tenant):
        return True
    return state["completed"] and spec.key != _FINAL


def form_step(tenant, posted: str = "") -> str:
    """Шаг, который видел владелец: прислан формой (`setup_step`), иначе — где стоит мастер."""
    return posted if posted in STEP_KEYS else get_state(tenant)["step"]


def advance(tenant, *, skip: bool = False, step: str = "") -> dict:
    """Перейти к следующему ВИДИМОМУ шагу; текущий помечается выполненным (или
    пропущенным при skip=True). Достижение финального шага = мастер завершён."""
    # шаг формы (32-CR): два «Weiter» подряд не перепрыгнут следующий
    cur = form_step(tenant, step)
    vis = visible_keys(tenant)

    def step_on(state, row):
        state["step"] = cur
        if cur != _FINAL:
            _stamp(state, cur)
            if skip:
                state["skipped"] = _ordered({*state["skipped"], cur})
                state["done"] = [k for k in state["done"] if k != cur]
            else:
                state["done"] = _ordered({*state["done"], cur})
                state["skipped"] = [k for k in state["skipped"] if k != cur]
            # Следующий видимый шаг после текущего (текущий мог быть escape-hatch вне vis).
            after = [k for k in vis if STEP_KEYS.index(k) > STEP_KEYS.index(cur)]
            state["step"] = after[0] if after else _FINAL
        # AIS-W W4-1: в v4 мастер завершает ТОЛЬКО «Website veröffentlichen» — дальше
        # шага «recht» без публикации не пройти (ни «Weiter», ни «Überspringen»).
        if state["step"] == _FINAL and _unpublished_v4(row):
            state["step"] = "recht"
            state["skipped"] = [k for k in state["skipped"] if k != "recht"]
            state["done"] = [k for k in state["done"] if k != "recht"]
        if state["step"] == _FINAL:
            if not state["completed"]:
                state.setdefault("source", "wizard")
                _stamp(state, "completed")
            state["completed"] = True

    return change_state(tenant, step_on)


def back(tenant, *, step: str = "") -> dict:
    """Вернуться на предыдущий ВИДИМЫЙ шаг. Возврат не «раз-завершает» мастер:
    completed остаётся, плашка прогресса на дашборде не воскресает."""
    state = get_state(tenant)
    vis = visible_keys(tenant)
    cur = form_step(tenant, step)
    before = [k for k in vis if STEP_KEYS.index(k) < STEP_KEYS.index(cur)]
    if not before:
        return state
    prev = before[-1]

    def step_back(fresh, _row):
        fresh["step"] = prev
        fresh["skipped"] = [k for k in fresh["skipped"] if k != prev]

    return change_state(tenant, step_back)


def leave(tenant) -> dict:
    """AB6.9 «Später fertigstellen»: выйти из мастера в кабинет, пометив его тронутым
    (текущий шаг ⏭) — чтобы AB5-редирект не вернул сразу назад. Позицию не двигаем и
    мастер не завершаем: владелец может вернуться и дозаполнить."""
    cur = get_state(tenant)["step"]

    def touch(state, _row):
        if state["completed"] or cur == _FINAL or cur in state["skipped"]:
            return SKIP
        state["skipped"] = _ordered({*state["skipped"], cur})

    return change_state(tenant, touch)


def mark_complete(tenant, *, source: str = "") -> dict:
    """Пометить мастер ПРОЙДЕННЫМ целиком (решение владельца 2026-08-19: демо-киты
    мастер пропускают).

    Свежезасеянный демо-тенант попадал не в кабинет, а в мастер: AB5-редирект
    срабатывает на «нетронутом» состоянии, а сидер онбординг не трогал. У кита
    сайт уже наполнен (компания, оформление, предложения, тексты, право), поэтому
    честное состояние — завершённый мастер, а не «тронут и брошен» (`leave`):
    иначе на главной висел бы чек-лист готовности с пропущенным первым шагом.
    """
    done = _ordered(set(visible_keys(tenant)) - {_FINAL})

    def finish(state, _row):
        state["step"] = _FINAL
        state["done"] = done
        state["skipped"] = []
        if not state["completed"]:
            # AIS-0: мастер пройден ЗА владельца — помечаем источник, замер такой не считает.
            if source in SOURCES:
                state.setdefault("source", source)
            _stamp(state, "completed")
        state["completed"] = True

    state = change_state(tenant, finish)
    # AIS-W W4-1: мастер пройден за владельца (быстрый старт, демо, импорт) — сайт
    # готов, прятать его до кнопки «Website veröffentlichen» незачем.
    if getattr(tenant, "published_at", True) is None and _set_published(tenant):
        _after_publish(tenant)
    return state


# --- AIS-W W4-1: «Website veröffentlichen» --------------------------------------------------

#: Без этого сайт не публикуется (базовые «обязательно» реестра готовности).
PUBLISH_REQUIRED = ("contact", "impressum", "email")


def _set_published(tenant) -> bool:
    """Поставить время публикации. True — опубликовали СЕЙЧАС (не раньше, не другой запрос)."""
    from django.utils import timezone

    from apps.tenants.models import Tenant

    now = timezone.now()
    # Одно поле одним UPDATE: чужие снимки site_config его не затрут; повтор — no-op.
    changed = Tenant.objects.filter(pk=tenant.pk, published_at__isnull=True).update(
        published_at=now
    )
    tenant.published_at = Tenant.objects.values_list("published_at", flat=True).get(pk=tenant.pk)
    return bool(changed)


def _after_publish(tenant) -> None:
    """Каталог города (как при подтверждении почты, T-8.6) и сброс кэша витрины."""
    from apps.aggregator.visibility import apply_visibility
    from apps.core.pagecache import bump_storefront_cache

    apply_visibility(tenant)
    bump_storefront_cache(tenant.schema_name)


def publish_blockers(tenant, *, fresh: bool = True) -> list[dict]:
    """Чего не хватает для публикации. Fail-closed: «не можем проверить» = не хватает.

    `fresh=False` — читает уже собранные за запрос факты (помощник A-0 не сбрасывает
    мемо чужого рендера)."""
    from apps.core import readiness

    if fresh:
        readiness.invalidate(tenant)
    return [
        row
        for row in readiness.items_for(tenant, direction="")
        if row["key"] in PUBLISH_REQUIRED and row["done"] is not True
    ]


def publish(tenant) -> list[dict]:
    """Опубликовать сайт. Возвращает недостающее (пусто — опубликовано).

    Идемпотентно: повтор время публикации не меняет. После публикации — каталог города
    (`apply_visibility`, как при подтверждении почты) и сброс кэша витрины."""
    if tenant.published_at is not None:
        return []  # уже опубликован — снова не проверяем и не перезапускаем эффекты
    blockers = publish_blockers(tenant)
    if blockers:
        return blockers
    if not _set_published(tenant):
        return []  # параллельный запрос успел раньше — эффекты на нём

    def finish(state, _row):
        if state["completed"]:
            return SKIP
        state["completed"] = True
        state.setdefault("source", "wizard")
        _stamp(state, "completed")  # финиш замера AIS-0 = публикация

    change_state(tenant, finish)
    _after_publish(tenant)
    return []


def _unpublished_v4(tenant) -> bool:
    return is_v4(tenant) and getattr(tenant, "published_at", None) is None


def goto(tenant, key: str) -> dict:
    """Прыжок к произвольному шагу (?step=<key> из рельсы) — дозаполнить пропущенное
    или escape-hatch к скрытому шагу (business «erweitern»). Любой валидный ключ
    реестра (даже гейченный); done/skipped/completed не трогаются (это позиция)."""
    if key not in _STEP_BY_KEY:
        return get_state(tenant)

    def jump(state, row):
        # «Fertig» только после публикации
        to = "recht" if key == _FINAL and _unpublished_v4(row) else key
        if to == state["step"]:
            return SKIP
        state["step"] = to

    return change_state(tenant, jump)


def progress(tenant) -> tuple[int, int]:
    """(пройдено, всего) для плашки «Setup-Fortschritt N/M» на дашборде. Всего =
    видимые шаги; пройдено = выполненные+пропущенные среди видимых (позиция step на
    счёт не влияет — прыжки прогресс не искажают)."""
    state = get_state(tenant)
    vis = visible_keys(tenant)
    total = len(vis)
    if state["completed"]:
        return total, total
    done = sum(1 for k in vis if _is_done(_STEP_BY_KEY[k], tenant, state) or k in state["skipped"])
    return done, total


def steps_with_status(tenant) -> list[dict]:
    """Шаги рельсы прогресса (только видимые) — {key, icon, label, num, status:
    done|skipped|pending}; подсветка активного — по state["step"] в шаблоне.
    done учитывает авто-✓ по реальному контенту (SetupStep.check)."""
    state = get_state(tenant)
    rows = []
    for i, key in enumerate(visible_keys(tenant)):
        spec = _STEP_BY_KEY[key]
        if key in state["skipped"]:
            status = "skipped"
        elif _is_done(spec, tenant, state):
            status = "done"
        else:
            status = "pending"
        rows.append(
            {"key": key, "icon": spec.icon, "label": spec.label, "num": i + 1, "status": status}
        )
    return rows


# --- AB4: чек-лист готовности сайта (из реального наполнения, не из шагов мастера) ---
def _has_offering(tenant) -> bool:
    """Есть ли что продавать: товар / акция / услуга / событие / номер. Безопасно к
    выключенным модулям и отсутствию таблиц (любая ошибка → этот источник False)."""
    checks = (
        ("apps.catalog.models", "Product", {"is_active": True}),
        ("apps.promotions.models", "Promotion", {"status": "active"}),
        ("apps.booking.models", "Service", {"is_active": True}),
        ("apps.events.models", "Event", {}),
        ("apps.stays.models", "StayUnit", {"is_active": True}),
    )
    import importlib

    for mod_path, cls_name, flt in checks:
        try:
            model = getattr(importlib.import_module(mod_path), cls_name)
            if model.objects.filter(**flt).exists():
                return True
        except Exception:  # noqa: BLE001 — модуль выключен / нет таблицы
            continue
    return False


# AB4: пункт «первый товар» — на ЯЗЫКЕ архетипа + ссылка на нужный список кабинета
# (отель → номер, события → событие, услуги → услуга), а не всегда «товар/каталог».
# url_name'ы смонтированы в urls_tenant безусловно → reverse не падает даже при
# выключенном модуле. Неизвестный/без архетипа → нейтральный фолбэк (каталог).
_OFFER_CTA = {
    # SR-1: страница товаров умерла (302 на Sortiment) — CTA ведёт сразу в
    # форму создания (X6-1: «первое действие» открывает форму).
    "catalog": (_("Add your first product"), "catalog:product-create"),
    "stays": (_("Add your first room"), "stays:unit-new"),  # UX-D D4.5
    "events": (_("Add your first event"), "events:list"),
    "booking": (_("Add your first service"), "booking:services"),
    # W7b: Handwerker (primary=jobs) вёл в чужой каталог товаров — фолбэк
    # срабатывал из-за отсутствия ключа.
    # X2c: список заявок схлопнут в поверхность продаж — CTA ведёт туда,
    # где создание ВОЗМОЖНО (правило плана §4: перецелить _OFFER_CTA).
    "jobs": (_("Describe your first service offer"), "jobs:new"),
    "promotions": (_("Create your first offer"), "promotions:promotion-list"),
}


def offer_cta(tenant):
    """W3: архетип-осознанный CTA «добавь первое X» — (label, url_name) по primary-архетипу
    тенанта. Friseur/Werkstatt → услуга, events → событие, каталог → товар (фолбэк)."""

    from apps.core import archetypes

    return _OFFER_CTA.get(
        archetypes.primary_module(tenant),
        (_("Add your first item to sell"), "catalog:product-create"),
    )


def setup_checklist(tenant) -> dict:
    """X2a: ЕДИНЫЙ чек-лист главной вместо двух конкурирующих механизмов
    (плашка «Setup-Fortschritt N/M» + отдельный readiness-список AB4).

    Источник — реестр шагов мастера (`steps_with_status`), поэтому «выполнено»
    считается ОДИН раз и одинаково везде. Плюс пункты, которых в мастере нет
    слайдом, но которые были в readiness: часы работы. Признак «фото/галерея»
    перенесён внутрь `_check_home`.

    → {percent, done, total, completed, items:[{key,label,status,url,step}]}
    status ∈ done|skipped|pending; url — куда вести (слайд мастера или экран).
    """
    from django.urls import reverse

    rows = []
    for row in steps_with_status(tenant):
        if row["key"] in ("done", "business"):  # финал и escape-hatch не показываем
            continue
        rows.append(
            {
                "key": row["key"],
                "icon": row["icon"],
                "label": row["label"],
                "status": row["status"],
                "url": f"{reverse('setup')}?step={row['key']}",
            }
        )
    # Часы работы: слайда мастера нет, но пункт был в readiness — не теряем.
    rows.append(
        {
            "key": "hours",
            "icon": "🕒",
            "label": _("Öffnungszeiten eintragen"),
            "status": "done"
            if bool(tenant.opening_hours or tenant.opening_hours_structured)
            else "pending",
            "url": reverse("settings"),
        }
    )
    done = sum(1 for r in rows if r["status"] in ("done", "skipped"))
    total = len(rows)
    return {
        "percent": round(100 * done / total) if total else 100,
        "done": done,
        "total": total,
        "completed": done >= total,
        "items": rows,
    }


def completeness(tenant) -> dict:
    """AB4: «Dein Site ist zu X% fertig» — пункты готовности из реального наполнения.

    → {percent, done, total, items:[{key,label,done,url_name}]}. Считается по факту
    (фото/часы/контакты/первый товар/Impressum), а не по шагам мастера — мотивирует
    допилить сайт и даёт прямой путь к действию (анти-«пустой кабинет»)."""

    from . import siteconfig

    cfg = siteconfig.normalize(tenant.site_config)
    has_photo = bool(cfg.get("hero_image")) or bool(cfg.get("gallery"))
    # Пункт «первый товар» — по главному архетипу тенанта (язык задач + верная ссылка).
    _offer_label, _offer_url = offer_cta(tenant)
    items = [
        {
            "key": "banner",
            "label": _("Add a banner or photo"),
            "done": has_photo,
            "url_name": "site-home",  # W11-5: Studio (страница «Site» умерла)
        },
        {
            "key": "hours",
            "label": _("Set your opening hours"),
            "done": bool(tenant.opening_hours or tenant.opening_hours_structured),
            "url_name": "settings",
        },
        {
            "key": "contact",
            "label": _("Add contact details"),
            "done": bool(tenant.public_email or tenant.public_phone or tenant.address),
            "url_name": "settings",
        },
        {
            "key": "offer",
            "label": _offer_label,
            "done": _has_offering(tenant),
            "url_name": _offer_url,
        },
        {
            "key": "legal",
            "label": _("Complete legal info (Impressum)"),
            "done": bool(tenant.address),
            "url_name": "settings",
        },
    ]
    done = sum(1 for i in items if i["done"])
    total = len(items)
    return {
        "percent": round(100 * done / total) if total else 100,
        "done": done,
        "total": total,
        "items": items,
    }
