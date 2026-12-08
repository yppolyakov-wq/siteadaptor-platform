"""FB-31 P3: три страницы акций — оси блоков вместо кода шаблона (`apps/core/page_parts.py`).

Карта кодов — `docs/fb31-p3-promotions-plan-2026-11-16.md` §1:

* обзор `/aktionen/` (`promo_page_style`): шапка `page_head`, навигация групп `groups`,
  вид ★ (`main.style`) и группировка ★ (`main.grouping` = «ohne» — без тематических секций);
* страница группы (`promo_group_style`): шапка `page_head` (Prospekt-лента, Countdown) и вид ★;
* деталь акции (`promo_detail_style`): вид закреплённой строки «Angebot» (`offer`).
"""

from __future__ import annotations

from apps.core import page_parts as pp
from apps.tenants import siteconfig

HEAD_KEY = "page_head"
GROUPS_KEY = "groups"
OFFER_KEY = "offer"
OFFER_HOST = "promo_detail"  # общая схема страницы акции
#: «как обычно» записано в строке явно (как «aus»/«auto» у каталога)
HEAD_OFF = "aus"
GROUPS_AUTO = "auto"
STANDARD = "standard"
FLAT = "ohne"
#: явное «как обычно» у полей ★ — сильнее кода шаблона (как «Raster» у каталога)
RASTER = "raster"
GROUPED = "auto"

PROMOS = pp.surface(
    "promos",
    axes=(
        pp.Axis("head", HEAD_KEY, ("titelbild",), off=HEAD_OFF),
        pp.Axis("groups", GROUPS_KEY, ("regale", "tabs", "index", "side"), off=GROUPS_AUTO),
        pp.Axis(
            "view", pp.MAIN_KEY, ("preisliste", "schaufenster", "magazin", "prospekt"), off=RASTER
        ),
        pp.Axis("grouping", pp.MAIN_KEY, (FLAT,), off=GROUPED, field="grouping"),
    ),
    codes={
        "": {},
        "kopfbild": {"head": "titelbild"},
        "preisliste": {"view": "preisliste"},
        "regale": {"groups": "regale"},
        "tabs": {"groups": "tabs"},
        "schaufenster": {"view": "schaufenster"},
        "navigator": {"groups": "side", "grouping": FLAT},
        "magazin": {"view": "magazin", "grouping": FLAT},
        "kompakt": {"groups": "index", "view": "prospekt", "grouping": FLAT},
    },
    # навигация первой: колонка «Navigator» держится на CSS по коду (`data-promo-page`)
    priority=("groups", "view", "head"),
)

PROMO_GROUP = pp.surface(
    "promo_group",
    axes=(
        pp.Axis("head", HEAD_KEY, ("prospekt", "countdown"), off=STANDARD),
        pp.Axis(
            "view",
            pp.MAIN_KEY,
            ("schaufenster", "prospekt", "magazin", "vergleich", "countdown"),
            off=RASTER,
        ),
    ),
    codes={
        "": {},
        "schaufenster": {"view": "schaufenster"},
        "prospekt": {"head": "prospekt", "view": "prospekt"},
        "magazin": {"view": "magazin"},
        "countdown": {"head": "countdown", "view": "countdown"},
        "vergleich": {"view": "vergleich"},
    },
    priority=("view", "head"),
)

PROMO_DETAIL = pp.surface(
    "promo",
    axes=(pp.Axis("offer", OFFER_KEY, ("plakat", "prospekt", "kompakt", "magazin"), off=STANDARD),),
    codes={
        "": {},
        "plakat": {"offer": "plakat"},
        "prospekt": {"offer": "prospekt"},
        "kompakt": {"offer": "kompakt"},
        "magazin": {"offer": "magazin"},
    },
    priority=("offer",),
)

SURFACES = {s.name: s for s in (PROMOS, PROMO_GROUP, PROMO_DETAIL)}


def detail_parts(cfg, own_style: str, site_default: str, host: str = "") -> pp.Parts:
    """Вид строки «Angebot» детали акции (витрина и панель читают одно правило, план P3
    §4.3): свои блоки акции `host` («nur diese») → свой шаблон акции → строка общей схемы
    страницы акции → дефолт сайта. Без БД: объект передаёт свой `page_style`."""
    from . import group_styles

    blocks = (cfg.get("page_blocks") or {}) if isinstance(cfg, dict) else {}
    if not isinstance(blocks, dict):  # сырой конфиг черновика может быть битым
        blocks = {}
    from apps.core.page_axes_migration import is_objects_blind, read_old

    # FB-31.7 B1b-2: сверка переноса смотрит вид без своего кода акции (как после B3)
    own = "" if is_objects_blind() else group_styles.promotion_detail_style(own_style, "")
    if own:
        parts = pp.from_code(PROMO_DETAIL, own)
    else:
        # FB-31.7 B3b: дефолт сайта (старый ключ) не читается — вид держит строка «Angebot»
        site_code = group_styles.promotion_detail_style("", read_old(site_default))
        parts = pp.effective_rows(PROMO_DETAIL, blocks.get(OFFER_HOST), code=site_code)
    if host and blocks.get(host):
        parts = pp.effective_rows(
            PROMO_DETAIL, blocks[host], code=pp.legacy_code(PROMO_DETAIL, parts)
        )
    return parts


def promo_detail_parts(cfg, promo, site_default: str, own_page=None) -> pp.Parts:
    """FB-33 M6b1a: вид «Angebot» страницы акции `promo` по её эффективной странице (§6.1).
    Свой хост («nur diese») — только у не тронутой (`{}`); у своей `cfg` уже несёт строки копии
    (`detail_parts.page_config`). Код шаблона акции (`page_style`, читается лишь при
    `PAGE_LEGACY_READ=1`) — тоже только у не тронутой (Р3-A11: `object_structure.page_style`)."""
    from apps.core import object_structure

    if own_page is None:
        own_page = object_structure.page(cfg, "promo", promo)
    style = object_structure.page_style(promo)
    return detail_parts(cfg, style, site_default, own_page.legacy_host)


def group_parts(cfg, key: str, own_page=None) -> pp.Parts:
    """FB-31 P3 R6: вид страницы группы акций `key` — тем же правилом, что деталь акции:
    свои блоки группы («nur diese») → свой шаблон группы (`promo_groups[key].style`) →
    строки «Alle Angebotsgruppen» → дефолт сайта (`site_defaults.promo_group_style`).
    FB-33 M6b1b: `own_page` — эффективная страница группы (§6.1). Свой хост и свой шаблон —
    только у не тронутой; у своей строки копии лежат под `promo_group` конфига страницы
    (`detail_parts.page_config`), у наследующей — общие."""
    from apps.core import object_structure

    marked = own_page is not None and own_page.state != object_structure.STATE_LEGACY
    from apps.tenants import siteconfig

    from . import group_styles

    cfg = cfg if isinstance(cfg, dict) else {}
    blocks = cfg.get("page_blocks") or {}
    if not isinstance(blocks, dict):
        blocks = {}
    sd = cfg.get("site_defaults") or {}
    from apps.core.page_axes_migration import is_objects_blind, read_old

    own = ""
    if not (is_objects_blind() or marked):
        own = group_styles.group_style(key, cfg.get("promo_groups"), "")
    if own:
        parts = pp.from_code(PROMO_GROUP, own)
    else:
        site_code = group_styles.group_style("", None, read_old(sd.get("promo_group_style", "")))
        parts = pp.effective_rows(PROMO_GROUP, blocks.get("promo_group"), code=site_code)
    host = "" if marked else siteconfig.promo_group_host(key)
    if host and blocks.get(host):
        parts = pp.effective_rows(
            PROMO_GROUP, blocks[host], code=pp.legacy_code(PROMO_GROUP, parts)
        )
    return parts


# ───────── FB-33 стопка 21 (21d2): полосы «Empfohlen» · «Endet bald» · «Demnächst» ─────────
#: Ключи строк страницы `/aktionen/` и одноимённых C-блоков других страниц (`siteconfig`).
#: Источник ключей — `siteconfig.PROMO_STRIP_KEYS` (ревью 21d2 M6: один список)
STRIP_KEYS = siteconfig.PROMO_STRIP_KEYS
STRIP_FEATURED, STRIP_ENDING, STRIP_UPCOMING = STRIP_KEYS
#: вид полосы по ключу (партиал `promo_page/_strip.html`, тег `promo_strip`)
STRIP_KIND = {STRIP_FEATURED: "featured", STRIP_ENDING: "ending", STRIP_UPCOMING: "upcoming"}
#: окна и потолки выборок — один источник для страницы, блока и «Liste» (`list_blocks`)
FEATURED_LIMIT = 4
ENDING_DAYS = 3
ENDING_LIMIT = 4
UPCOMING_LIMIT = 8


def strip_plan(rows) -> list[str]:
    """Полосы страницы акций по порядку её строк: только ВКЛЮЧЁННЫЕ, по одной на ключ
    (скрытая строка не рисуется). `rows` — `siteconfig.page_rows(cfg, "promos")` (умолчание
    старого конфига — там же). Порядок строк = порядок полос на странице и чипов
    Sprungleiste (Л19)."""
    seen: set[str] = set()
    plan: list[str] = []
    for row in rows if isinstance(rows, list) else []:
        key = row.get("key") if isinstance(row, dict) else None
        if key in STRIP_KEYS and not row.get("id") and key not in seen:
            seen.add(key)
            if row.get("enabled", True):
                plan.append(STRIP_KIND[key])
    return plan


def strip_sides(rows) -> tuple[list[str], list[str]]:
    """Полосы над основным списком и под ним (ревью 21d2 H1/M4): строки полос до маркера ★ —
    над списком, после — под ним (без маркера всё под списком, как у блоков,
    `siteconfig.split_at_main`); внутри каждой части — порядок строк (`strip_plan`)."""
    from apps.tenants import siteconfig

    above, below = siteconfig.split_at_main(rows if isinstance(rows, list) else [])
    seen = {row.get("key") for row in above if isinstance(row, dict) and not row.get("id")}
    below = [r for r in below if not (isinstance(r, dict) and r.get("key") in seen)]
    return strip_plan(above), strip_plan(below)


def strip_data(kind: str, now=None, exclude=()):
    """Данные полосы — ОДНА функция для страницы акций и C-блока (Л18): та же выборка,
    цена и «низшая цена 30 дней» — карточкой (`price_layer`), mystery не раскрыт.

    featured/ending — список акций; upcoming — бакеты `[(ключ, подпись, акции)]`.
    Пусто — полосы нет (пустой «Empfohlen» не рисуется).

    `exclude` — pk акций, уже показанных выше (герой, «Empfohlen»): вычитаются в SQL ДО LIMIT
    (ревью БД 21d2 M1), иначе полоса недобирает карточки. Срезы добиты по pk (L1)."""
    from datetime import timedelta

    from django.utils import timezone

    from . import public_views
    from .models import Promotion

    now = now or timezone.now()
    live = Promotion.objects.filter(Promotion.on_sale_q()).select_related("product")
    exclude = list(exclude)
    if exclude:
        live = live.exclude(pk__in=exclude)
    if kind == "featured":
        qs = live.filter(empfohlen=True).order_by("-created_at", "pk")[:FEATURED_LIMIT]
        return public_views._attach_lowest_30d(qs)
    if kind == "ending":
        qs = live.filter(ends_at__gt=now, ends_at__lte=now + timedelta(days=ENDING_DAYS))
        return public_views._attach_lowest_30d(qs.order_by("ends_at", "pk")[:ENDING_LIMIT])
    if kind == "upcoming":
        qs = Promotion.objects.filter(status="scheduled", starts_at__gt=now)
        if exclude:
            qs = qs.exclude(pk__in=exclude)
        upcoming = public_views._attach_lowest_30d(
            qs.select_related("product").order_by("starts_at", "pk")[:UPCOMING_LIMIT]
        )
        return public_views._upcoming_buckets(upcoming, now) if upcoming else []
    raise ValueError(kind)


def upcoming_columns(groups) -> int:
    """DL-23: бакетов ≥ 2 и в каждом ≤ 2 карточек → блоки колонками в одном ряду (число
    колонок), иначе 0 — прежние ленты по одной на ряд."""
    return len(groups) if len(groups) >= 2 and all(len(g[2]) <= 2 for g in groups) else 0
