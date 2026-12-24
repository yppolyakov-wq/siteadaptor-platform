"""FB-31.7: перенос прежних кодов шаблонов страниц в строки-оси схемы «Seitenaufbau»
(`docs/fb31-7-materialize-plan-2026-11-16.md`).

Каждая поверхность переносится независимо и проверяется: вид страницы, вычисленный по
строкам БЕЗ кода, обязан совпасть с прежним видом (код + строки). Не совпал или перенос
невозможен (скрытая строка, которую сейчас заменяет код) — поверхность не трогается и
попадает в отчёт (решение владельца: допуск расхождений — ноль). Старые ключи остаются до
следующего релиза (решение владельца), поэтому витрина до сноса чтения кода видит то же.

Модуль чистый (без БД): на входе сырой `site_config`, на выходе новый и отчёт.
Срез B1a — девять страниц-списков (`page_styles`); остальные поверхности — следующими.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import logging
import re
from dataclasses import dataclass, field

from apps.core import config_migration as _cm

logger = logging.getLogger(__name__)

# FB-31.7 B3b: старые коды шаблонов (ключи `site_config` и поля объектов) больше НЕ читаются —
# вид держат строки «Seitenaufbau». Читает их только перенос/сверка (`legacy_view(True)`) и
# откат без деплоя: переменная окружения `PAGE_LEGACY_READ=1` (настройка `PAGE_LEGACY_READ`).
_LEGACY: contextvars.ContextVar[bool | None] = contextvars.ContextVar(
    "fb317_legacy_read", default=None
)


def legacy_reads() -> bool:
    """Читать ли старые коды шаблонов (B3b: по умолчанию нет)."""
    forced = _LEGACY.get()
    if forced is not None:
        return forced
    from django.conf import settings

    return bool(getattr(settings, "PAGE_LEGACY_READ", False))


@contextlib.contextmanager
def legacy_view(on: bool = True):
    token = _LEGACY.set(bool(on))
    try:
        yield
    finally:
        _LEGACY.reset(token)


def with_legacy(func):
    """Перенос и сверка видят старые коды (вид «до»), даже когда витрина их не читает."""
    import functools

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        with legacy_view(True):
            return func(*args, **kwargs)

    return wrapper


_OBJECTS_BLIND: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "fb317_objects_blind", default=False
)


@contextlib.contextmanager
def objects_blind():
    """Сверка переноса: не видеть кодов ОБЪЕКТОВ (категория, акция, группа) — ключи уровня сайта
    при этом читаются как обычно (ревью B3b: иначе ложный отказ у сайта с пропущенным шаблоном)."""
    token = _OBJECTS_BLIND.set(True)
    try:
        yield
    finally:
        _OBJECTS_BLIND.reset(token)


def is_objects_blind() -> bool:
    """Не читать коды объектов: B3b (коды не читаются вообще) или сверка переноса."""
    return not legacy_reads() or _OBJECTS_BLIND.get()


def read_old(value) -> str:
    """Старый код шаблона, если его ещё читают; иначе "" (вид — только строки)."""
    return value if isinstance(value, str) and legacy_reads() else ""


#: итог одной поверхности
DONE, SAME, SKIP, MISMATCH = "done", "same", "skip", "mismatch"
RENDER_FAILED = "render-failed"
#: B1b-2: своим схемам не хватает места под потолком хостов — сайт не переносится
HOSTS_FULL = "hosts_full"


@dataclass
class Report:
    surfaces: dict[str, str] = field(default_factory=dict)
    #: B1b-2: заметки отчёта (`detached:<хост>`, `orphan:<группа>`, `purged:<n>`)
    notes: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return any(v == DONE for v in self.surfaces.values())

    @property
    def mismatches(self) -> list[str]:
        # ревью B1b-1: сбой рендера сверки — тоже «сайт не перенесён», а не тишина
        return [
            k for k, v in self.surfaces.items() if v in (SKIP, MISMATCH, RENDER_FAILED, HOSTS_FULL)
        ]

    @property
    def busy(self) -> bool:
        return any(v == "busy" for v in self.surfaces.values())


def _listing_code(cfg: dict, surface: str) -> str:
    styles = cfg.get("page_styles") if isinstance(cfg, dict) else None
    code = styles.get(surface, "") if isinstance(styles, dict) else ""
    return code if isinstance(code, str) else ""


def _view(norm: dict, surface: str, host: str) -> tuple:
    """Всё, что видит посетитель от строк хоста листинга (ревью silent-failure B1a): свои
    блоки над и под ★, композиция страницы при всех гейтах данных (есть подразделы / нет,
    есть фото / нет), переводы своих блоков на каждом языке."""
    from apps.core import listing_composition
    from apps.tenants import siteconfig

    rows = (norm.get("page_blocks") or {}).get(host) or []
    above, below = siteconfig.split_at_main(rows)
    own = (
        tuple(r.get("id") for r in above if isinstance(r, dict) and r.get("id")),
        tuple(r.get("id") for r in below if isinstance(r, dict) and r.get("id")),
    )
    entry = [{"label": "x", "url": "?k=x", "active": False, "count": 1}]
    shelf = [{"label": "x", "slug": "x", "url": "?k=x", "total": 1, "items": []}]
    comps = []
    for entries in ([], entry):
        for photo in ("/media/x.jpg", ""):
            comps.append(
                listing_composition.context(
                    norm,
                    surface,
                    entries=entries,
                    shelves=shelf,
                    hero={"eyebrow": "", "text": "", "photo": photo},
                    carry="k",
                    kind="service",
                )
            )
    langs = []
    for loc in sorted((norm.get("i18n") or {}) if isinstance(norm.get("i18n"), dict) else {}):
        loc_rows = (siteconfig.localize(norm, loc).get("page_blocks") or {}).get(host) or []
        langs.append(
            (loc, tuple((r.get("id"), repr(r.get("data"))) for r in loc_rows if r.get("id")))
        )
    return own, repr(comps), tuple(langs)


def _with_host_rows(raw: dict, norm: dict, host: str, new_rows: list) -> dict:
    """Сырые настройки с новыми строками хоста `host` и переводами его блоков, выровненными по
    позициям (как в «Seitenaufbau»); остальные хосты и языки — байт-в-байт как были."""
    from apps.tenants import siteconfig

    out = raw
    blocks = copy.deepcopy(norm.get("page_blocks") or {})
    blocks[host] = new_rows
    # переводы блоков лежат по позициям — едут за своими блоками (как в «Seitenaufbau»)
    aligned = copy.deepcopy(norm)
    siteconfig.realign_block_overlays(aligned, new_page_blocks=blocks)
    # в сырые настройки — только этот хост и его переводы (ревью: остальные хосты и
    # языки остаются байт-в-байт как были, нормализация их не переписывает)
    candidate = copy.deepcopy(out)
    raw_blocks = candidate.get("page_blocks")
    raw_blocks = dict(raw_blocks) if isinstance(raw_blocks, dict) else {}
    raw_blocks[host] = new_rows
    candidate["page_blocks"] = raw_blocks
    for loc, layer in (aligned.get("i18n") or {}).items():
        moved = ((layer or {}).get("page_blocks") or {}).get(host)
        if moved is None:
            continue
        raw_i18n = candidate.setdefault("i18n", {})
        raw_layer = dict(raw_i18n.get(loc) or {})
        raw_pb = dict(raw_layer.get("page_blocks") or {})
        raw_pb[host] = moved
        raw_layer["page_blocks"] = raw_pb
        raw_i18n[loc] = raw_layer
    return candidate


@with_legacy
def migrate_listings(raw: dict) -> tuple[dict, Report]:
    """Коды девяти листингов (`page_styles[surface]`) → строки хоста листинга. Сайт
    переносится целиком или не трогается (решение владельца: при любом расхождении)."""
    from apps.core import listing_parts
    from apps.core import page_parts as pp
    from apps.tenants import siteconfig

    report = Report()
    src = raw if isinstance(raw, dict) else {}
    out = copy.deepcopy(src)
    for surface in sorted(listing_parts.LISTINGS):
        norm = siteconfig.normalize(out)
        code = _listing_code(norm, surface)
        if not code:
            continue
        s = listing_parts.LISTINGS[surface]
        host = listing_parts.HOST_OF[surface]
        before = listing_parts.effective(norm, surface)
        rows = (norm.get("page_blocks") or {}).get(host) or []
        if pp.effective(s, norm, host) == before:
            report.surfaces[surface] = SAME  # строки уже задают тот же вид
            continue
        new_rows = pp.materialize_rows(s, rows, code)
        if new_rows is None:
            report.surfaces[surface] = SKIP
            continue
        candidate = _with_host_rows(out, norm, host, new_rows)
        after = siteconfig.normalize(candidate)
        no_code = copy.deepcopy(after)
        styles = dict(no_code.get("page_styles") or {})
        styles.pop(surface, None)
        no_code["page_styles"] = styles
        if (
            pp.effective(s, after, host) != before
            or listing_parts.effective(after, surface) != before
            or _view(no_code, surface, host) != _view(norm, surface, host)
            or _view(after, surface, host) != _view(norm, surface, host)
        ):
            report.surfaces[surface] = MISMATCH
            continue
        out = candidate
        report.surfaces[surface] = DONE
    if report.mismatches:
        return copy.deepcopy(src), report  # сайт не трогается целиком
    return out, report


# ───────── B1b-1: шаблоны страниц уровня сайта ─────────


def _old_code(cfg: dict, key: str) -> str:
    from apps.tenants import siteconfig

    _host, path = siteconfig.PAGE_TEMPLATE_HOSTS[key]
    node = cfg
    for part in path:
        node = node.get(part) if isinstance(node, dict) else None
    return node if isinstance(node, str) else ""


def _without_key(cfg: dict, key: str) -> dict:
    """Копия настроек без старого ключа шаблона (так их увидит витрина после B3)."""
    from apps.tenants import siteconfig

    _host, path = siteconfig.PAGE_TEMPLATE_HOSTS[key]
    out = copy.deepcopy(cfg)
    if len(path) == 1:
        out.pop(path[0], None)
    elif isinstance(out.get(path[0]), dict):
        out[path[0]].pop(path[1], None)
    return out


@with_legacy
def template_rows(norm: dict, key: str) -> list | None:
    """Строки хоста шаблона `key`, которые без кода дают тот же вид, что код + строки; None —
    перенос невозможен без смены вида (скрытая строка «Kategorien», которую заменяет код)."""
    from apps.catalog import catalog_parts
    from apps.core import page_parts as pp
    from apps.tenants import siteconfig

    host, _path = siteconfig.PAGE_TEMPLATE_HOSTS[key]
    code = _old_code(norm, key)
    rows = siteconfig.page_rows(norm, host)
    if host == "promos":
        # FB-33 стопка 21 (21d2, ревью M5): умолчание строк полос (и ★ при нём) считает
        # `page_rows` на лету — это не перенос; шаг берёт только сохранённые строки, иначе
        # каждый деплой переписывал бы конфиг акций у сайтов со старым `promo_page_style`
        rows = list((norm.get("page_blocks") or {}).get(host) or [])
    if host in ("catalog", "category"):
        target = catalog_parts.effective(norm, host, code=code)
        cat = next((r for r in rows if r.get("key") == "categories" and not r.get("id")), None)
        if cat is not None and cat.get("enabled") is False:
            return None  # скрытую строку сейчас заменяет код — перенос сменил бы вид
        return catalog_parts.write_rows(rows, target, root=host == "catalog")
    return pp.materialize_rows(siteconfig._pp_surface(host), rows, code)


@with_legacy
def migrate_templates(raw: dict, render=None) -> tuple[dict, Report]:
    """Шаблоны уровня сайта (`siteconfig.PAGE_TEMPLATE_HOSTS`) → строки их хостов. Старый ключ
    остаётся (решение владельца 4). Проверка: шаблон по строкам (со старым ключом и без него)
    тот же; `render(cfg, key) -> html | None` — та же отрисованная страница (None — страницы
    для сверки нет). Сайт переносится целиком или не трогается."""
    from apps.tenants import siteconfig

    report = Report()
    src = raw if isinstance(raw, dict) else {}
    out = copy.deepcopy(src)
    for key in sorted(siteconfig.PAGE_TEMPLATE_HOSTS):
        if key in siteconfig.OBJECT_BOUND_TEMPLATE_KEYS:
            continue  # B1b-2: переносится единицей вместе со своими кодами объектов
        norm = siteconfig.normalize(out)
        if not _old_code(norm, key):
            continue
        host, _path = siteconfig.PAGE_TEMPLATE_HOSTS[key]
        want = siteconfig.page_template_parts(norm, key)
        rows = template_rows(norm, key)
        if rows is None:
            report.surfaces[key] = SKIP
            continue
        candidate = _with_host_rows(out, norm, host, rows)
        after = siteconfig.normalize(candidate)
        stored = norm.get("page_blocks") or {}
        if host in stored and (after.get("page_blocks") or {}).get(host) == stored[host]:
            report.surfaces[key] = SAME  # строки уже задают этот вид
            continue
        bare = siteconfig.normalize(_without_key(candidate, key))
        # ревью B1b-1: сверка по ОСЯМ (код — лишь ближайшее имя набора осей)
        same = (
            siteconfig.page_template_parts(after, key) == want
            and siteconfig.page_template_parts(bare, key) == want
        )
        if same and render is not None:
            try:
                before_html = render(out, key)
                if before_html is not None:
                    same = (
                        render(candidate, key) == before_html
                        and render(_without_key(candidate, key), key) == before_html
                    )
            except Exception:  # noqa: BLE001 — сайт не переносится, отчёт говорит почему
                logger.exception("materialize_page_axes: render %s failed", key)
                report.surfaces[key] = RENDER_FAILED
                continue
        if not same:
            report.surfaces[key] = MISMATCH
            continue
        out = candidate
        report.surfaces[key] = DONE
    if report.mismatches:
        return copy.deepcopy(src), report
    return out, report


@with_legacy
def migrate(raw: dict, render=None, objects=None) -> tuple[dict, Report]:
    """Все перенесённые поверхности: листинги (B1a), шаблоны уровня сайта (B1b-1) и свои
    шаблоны объектов (B1b-2, если передан `objects` — `page_axes_objects.ObjectIndex`). Сайт
    переносится целиком или не трогается."""
    src = copy.deepcopy(raw if isinstance(raw, dict) else {})
    out, report = migrate_listings(raw)
    if report.mismatches:
        return out, report
    out2, report2 = migrate_templates(out, render)
    report.surfaces.update(report2.surfaces)
    if report2.mismatches:
        return src, report
    if objects is not None:
        out3, report3 = migrate_objects(out2, objects, getattr(render, "at", None))
        report.surfaces.update(report3.surfaces)
        report.notes += report3.notes
        if report3.mismatches:
            return src, report
        return out3, report
    return out2, report


@with_legacy
def migrate_objects(raw: dict, objects, render_at=None) -> tuple[dict, Report]:
    """B1b-2: единицы `page_axes_objects.UNITS` по очереди; каждая сверяется по осям (внутри
    единицы) и по отрисованным страницам: до == после == после без кодов объектов и без ключа
    «Alle Kategorien» (`objects_blind`). `render_at(cfg, path) -> html | None`."""
    from apps.core import page_axes_objects as pao

    report = Report()
    src = raw if isinstance(raw, dict) else {}
    out = copy.deepcopy(src)
    for name, unit in pao.UNITS:
        candidate, res = unit(out, objects)
        report.notes += [f"{name}:{n}" for n in res.notes]
        if not res.status:
            continue
        report.surfaces[name] = res.status
        if res.status != DONE:
            if res.status == SAME:
                continue
            return copy.deepcopy(src), report
        if render_at is not None:
            bare = _without_key(candidate, "category_page_style")
            try:
                if len(res.pages) > pao.MAX_RENDER_PAGES:
                    # ревью 2b (H2): не сверять молча часть — сайт пропускается с причиной
                    report.surfaces[name] = SKIP
                    report.notes.append(f"{name}:render_capped:{len(res.pages)}")
                    return copy.deepcopy(src), report
                checked = 0
                for page in res.pages:
                    path = pao.page_url(name, page)
                    before_html = render_at(out, path)
                    if before_html is None:
                        report.notes.append(f"{name}:render_none:{path}")
                        continue
                    checked += 1
                    with objects_blind():
                        blind_html = render_at(bare, path)
                    if render_at(candidate, path) != before_html or blind_html != before_html:
                        report.surfaces[name] = MISMATCH
                        report.notes.append(f"{name}:render:{path}")
                        return copy.deepcopy(src), report
                if res.pages and not checked:
                    # ни одной страницы для сверки — по одним осям перенос не годится
                    report.surfaces[name] = RENDER_FAILED
                    return copy.deepcopy(src), report
            except Exception:  # noqa: BLE001 — сайт не переносится, отчёт говорит почему
                logger.exception("materialize_page_axes: render %s failed", name)
                report.surfaces[name] = RENDER_FAILED
                return copy.deepcopy(src), report
        out = candidate
    return out, report


@with_legacy
def templates_to_rows(raw: dict) -> dict:
    """FB-31.7 B1b (демо-киты и прочие сборщики конфига): старые ключи шаблонов уровня сайта
    → строки их хостов, ключ снимается. Вид тот же (строки = код + прежние строки); шаблон,
    который строками не выразить (скрытая строка «Kategorien»), остаётся ключом."""
    from apps.tenants import siteconfig

    out = copy.deepcopy(raw if isinstance(raw, dict) else {})
    for key in sorted(siteconfig.PAGE_TEMPLATE_HOSTS):
        if key in siteconfig.OBJECT_BOUND_TEMPLATE_KEYS:
            continue  # B1b-2: переносится единицей вместе со своими кодами объектов
        norm = siteconfig.normalize(out)
        if not _old_code(norm, key):
            continue
        host, _path = siteconfig.PAGE_TEMPLATE_HOSTS[key]
        rows = template_rows(norm, key)
        if rows is None:
            continue
        out = _without_key(_with_host_rows(out, norm, host, rows), key)
    return out


# ───────── сверка по отрисованной странице (B1b-1) ─────────

_CSRF = re.compile(r'(name="csrfmiddlewaretoken" value=")[^"]+')
_NONCE = re.compile(r'(nonce=")[^"]+')
#: одноразовые токены форм (`form_token`, `review_form_token`) — uuid4().hex на каждый показ
_TOKEN = re.compile(r"\b[0-9a-f]{32}\b")
#: B1b-2: метка редактора «чей хост держит блоки» — у отвязанной копии (D1) другая, посетитель
#: её не видит (только предпросмотр «Seitenaufbau»)
_PB_HOST = re.compile(r'(data-pb-host=")[^"]*')


def _page_path(cfg: dict, key: str) -> str:
    """Адрес страницы, по которой сверяется шаблон `key` (в схеме тенанта); "" — сверять
    нечего (нет записей). Берётся запись БЕЗ своего шаблона — её вид задаёт перенос."""
    from django.urls import reverse

    if key == "catalog_page_style":
        return reverse("storefront-products", urlconf="config.urls_tenant")
    if key == "promo_page_style":
        return reverse("storefront-aktionen", urlconf="config.urls_tenant")
    if key == "category_page_style":
        from apps.catalog.models import Category
        from apps.tenants import siteconfig

        own = {
            h
            for h in ((cfg.get("page_blocks") or {}) if isinstance(cfg, dict) else {})
            if str(h).startswith(siteconfig.CATEGORY_HOST_PREFIX)
        }
        for cat in Category.objects.filter(is_active=True, page_style="").order_by("pk")[:20]:
            if siteconfig.category_host(cat.slug) not in own:
                return reverse("storefront-category", args=[cat.slug], urlconf="config.urls_tenant")
        return ""
    from apps.promotions.models import Promotion

    live = Promotion.objects.filter(Promotion.on_sale_q())
    from apps.tenants import siteconfig

    blocks = (cfg.get("page_blocks") or {}) if isinstance(cfg, dict) else {}
    if key == "promo_detail_style":
        # ревью B1b-1: образец без своего шаблона И без своих строк — его вид задаёт перенос
        for promo in live.filter(page_style="").order_by("pk")[:20]:
            if not blocks.get(f"promo:{promo.pk.hex}"):
                return reverse(
                    "storefront-promotion", args=[promo.pk], urlconf="config.urls_tenant"
                )
        return ""
    if key == "promo_group_style":
        own = siteconfig.normalize_promo_groups((cfg or {}).get("promo_groups"))
        group = None
        for name in live.exclude(group="").order_by("group").values_list("group", flat=True):
            spec = own.get(name)
            has_style = (spec.get("style") if isinstance(spec, dict) else spec) or ""
            if not has_style and not blocks.get(siteconfig.promo_group_host(name)):
                group = name
                break
        if not group:
            return ""
        from urllib.parse import urlencode

        base = reverse("storefront-aktionen", urlconf="config.urls_tenant")
        return f"{base}?{urlencode({'gruppe': group})}"
    return ""


def _render_host(tenant) -> str:
    """Хост запроса сверки — домен самого сайта (он в ALLOWED_HOSTS прода; `testserver`
    там дал бы DisallowedHost на `build_absolute_uri`, ревью B1b-2)."""
    try:
        domain = tenant.get_primary_domain()
    except Exception:  # noqa: BLE001 — нет домена: тестовый хост (локально и в тестах)
        logger.warning("materialize_page_axes: primary domain of %s", tenant.schema_name)
        domain = None
    return getattr(domain, "domain", "") or "testserver"


def renderer(tenant):
    """`render(cfg, key) -> html | None` для `migrate`: страница шаблона `key`, отрисованная
    витриной с настройками `cfg` (без записи в базу) в схеме тенанта."""
    import copy as _copy

    from django.contrib.auth.models import AnonymousUser
    from django.contrib.messages.middleware import MessageMiddleware
    from django.contrib.sessions.middleware import SessionMiddleware
    from django.test import RequestFactory
    from django.urls import resolve
    from django_tenants.utils import schema_context

    def render(cfg, key):
        with schema_context(tenant.schema_name):
            path = _page_path(cfg, key)
        return at(cfg, path) if path else None

    host = _render_host(tenant)

    def at(cfg, path):
        with schema_context(tenant.schema_name):
            fake = _copy.copy(tenant)
            fake.site_config = cfg
            request = RequestFactory().get(path, HTTP_HOST=host)
            SessionMiddleware(lambda r: None).process_request(request)
            # ревью B1b-2 (H1): непустая сессия — мимо кэша страниц витрины (ключ кэша не
            # зависит от `site_config`: «после» отдал бы закэшированное «до» — сверка пустая)
            request.session["fb317_render"] = 1
            MessageMiddleware(lambda r: None).process_request(request)
            request.user = AnonymousUser()
            request.tenant = fake
            match = resolve(path.split("?")[0], urlconf="config.urls_tenant")
            response = match.func(request, *match.args, **match.kwargs)
            if hasattr(response, "render"):
                response.render()
            if response.status_code != 200:
                # ревью B1b-1: «404 до и 404 после» — не совпадение, а нечего сверять
                return None
            html = response.content.decode()
            html = _CSRF.sub(r"\1X", html)
            html = _NONCE.sub(r"\1X", html)
            html = _PB_HOST.sub(r"\1X", html)
            return _TOKEN.sub("TOKEN", html)

    render.at = at  # B1b-2: сверка страниц объектов по адресу
    return render


# ───────── запись в базу (команда `materialize_page_axes`) ─────────

REASON = "fb31.7-page-axes"
#: ключи настроек, которые меняет перенос (их и хранит снимок)
_TOUCHED = ("page_blocks", "i18n")


#: FB-33 M2c: механика записи — общая (`apps.core.config_migration`); здесь прежние имена
config_hash = _cm.config_hash


#: откаченный владельцем сайт — тихо, без «ПРОПУЩЕНО» на каждом деплое
ROLLED_BACK = "rolled_back"
#: строка сайта занята дольше `LOCK_TIMEOUT` или менялась во время переноса — повтор на
#: следующем деплое
BUSY = "busy"
LOCK_TIMEOUT = _cm.LOCK_TIMEOUT
#: SQLSTATE «deadlock_detected»
DEADLOCK_DETECTED = "40P01"
_ATTEMPTS = 3


def _lock(model, pk):
    """Строка под блокировкой — `config_migration.lock` (имя здесь: тесты подменяют его)."""
    return _cm.lock(model, pk)


def _is_busy(exc) -> bool:
    """33g: сайт занят — строка ждала дольше `LOCK_TIMEOUT` или блокировки встретились;
    повтор на следующем деплое. Прочие ошибки базы сюда не входят."""
    cause = getattr(exc, "__cause__", None)
    return _cm.is_lock_timeout(exc) or getattr(cause, "sqlstate", None) == DEADLOCK_DETECTED


def _object_index(tenant):
    from django_tenants.utils import schema_context

    from apps.core import page_axes_objects

    with schema_context(tenant.schema_name):
        return page_axes_objects.build_index()


def apply_tenant(tenant, *, dry_run: bool = False) -> Report:
    """Перенести коды одного сайта. Перенос считается БЕЗ блокировки; под блокировкой —
    только сверка «настройки не менялись» (иначе — заново) и одна запись со снимком."""
    from django.db import OperationalError, transaction

    from apps.tenants.models import Tenant

    if _cm.rolled_back(tenant.pk, REASON):
        return Report(surfaces={"*": ROLLED_BACK})  # владелец откатил — не повторяем

    for _attempt in range(_ATTEMPTS):
        row = Tenant.objects.filter(pk=tenant.pk).values_list("site_config", flat=True).first()
        if row is None and not Tenant.objects.filter(pk=tenant.pk).exists():
            return Report()  # сайт удалили во время прогона
        before = row or {}
        try:
            render = renderer(tenant)
        except Exception:  # noqa: BLE001 — без рендера сверка только по осям не годится
            logger.exception("materialize_page_axes: renderer for %s", tenant.schema_name)
            return Report(surfaces={"*": "render-failed"})
        try:
            objects = _object_index(tenant)
        except Exception:  # noqa: BLE001 — без данных объектов перенос объектов не годится
            logger.exception("materialize_page_axes: objects for %s", tenant.schema_name)
            return Report(surfaces={"*": "render-failed"})
        new, report = migrate(before, render=render, objects=objects)
        if not report.changed or dry_run:
            return report
        try:
            with transaction.atomic():
                written = _write(tenant, before, new, objects=objects)
                if transaction.get_rollback():  # ошибка БД внутри, пойманная ниже (32-ER)
                    raise DropRolledBack("транзакция помечена к откату")
        except OperationalError as exc:
            if not _is_busy(exc):  # 33g: обрыв, диск, … — «ОШИБКА» и журнал команды
                raise
            return Report(surfaces={"*": BUSY})
        if written is None:
            continue  # кабинет успел сохранить — считаем заново
        transaction.on_commit(lambda s=written: _bump(s), robust=True)
        return report
    return Report(surfaces={"*": BUSY})


def _bump(schema: str) -> None:
    """Сброс кэша витрины после переноса; сбой — в лог, не сбой переноса (данные записаны)."""
    _cm.bump(schema, label="materialize_page_axes")


def _write(tenant, before: dict, new: dict, objects=None) -> str | None:
    """Под блокировкой (внутри транзакции): настройки не менялись — записать и снять снимок,
    вернуть схему; менялись — None (перенос считается заново).

    Ревью 2b (M1): категории и акции (свои коды, удаления) не менялись с расчёта переноса —
    иначе строки записали бы устаревший вид, а повтор счёл бы их намеренными. `_lock` и
    `_object_index` — через позднее связывание (тесты подменяют их в этом модуле)."""
    guard = (lambda: _object_index(tenant) == objects) if objects is not None else None
    return _cm.write_with_snapshot(
        tenant.pk,
        before,
        new,
        reason=REASON,
        # меняются только `page_blocks` и `i18n` — их и храним (снимок не раздувается)
        touched=_TOUCHED,
        lock_row=lambda model, pk: _lock(model, pk),
        guard=guard,
    )


def undo_tenant(tenant) -> str:
    """Откат последнего переноса: "undone" | "none" (нечего) | "changed" (настройки с тех пор
    меняли — не трогаем, решает владелец)."""
    return _cm.undo(
        tenant.pk,
        reason=REASON,
        touched=_TOUCHED,
        label="materialize_page_axes",
        lock_row=lambda model, pk: _lock(model, pk),
    )


# ───────── B4: снятие старых ключей (команда `drop_legacy_page_keys`, ops владельца) ─────────

DROP_REASON = "fb31.7-drop-legacy-keys"
#: старые ключи шаблонов уровня сайта — ОДНО определение (ревью M7e №8): снятие B4 и сверка
#: остатка B3a (`page_axes_residue`) берут их отсюда
SITE_KEYS = ("page_styles", "catalog_page_style", "promo_page_style")
SITE_DEFAULT_KEYS = ("category_page_style", "promo_group_style", "promo_detail_style")
#: ключи верхнего уровня, внутри которых лежат старые коды (их и хранит снимок): ключи сайта,
#: раздел `site_defaults` (три ключа выше) и `promo_groups` (шаблоны типов акций)
DROP_TOUCHED = (*SITE_KEYS, "site_defaults", "promo_groups")
DROP_LABEL = "drop_legacy_page_keys"
DROP_AUDIT_ACTION = "tenant.site_config_cleanup"
#: итог сайта у снятия; RACED — настройки или объекты менялись все `_ATTEMPTS` раз
DROP_NONE, DROP_WOULD, DROPPED, DROP_GONE = "none", "would-drop", "dropped", "gone"
RACED = "raced"


class BrokenConfig(ValueError):
    """Настройки сайта не той формы, чтобы понять, где в них старые коды: сайт не трогаем."""


class DropRolledBack(RuntimeError):
    """Запись снятия или переноса не дошла до коммита (транзакция помечена к откату или коммита не было):
    ключи целы, но и «снято» сказать нельзя."""


def _is_code(value, where: str) -> bool:
    """Лежит ли по адресу `where` код шаблона: пусто — нет; строка — да; иное — запись битая."""
    if not value:
        return False
    if not isinstance(value, str):
        raise BrokenConfig(f"{where}: ожидалась строка, а там {type(value).__name__}")
    return True


def _section(cfg: dict, key: str) -> dict:
    node = cfg.get(key)
    if not node:  # ревью M7e №12: пустая запись любой формы (`[]`, `""`) — пусто, не битая
        return {}
    if not isinstance(node, dict):
        raise BrokenConfig(f"{key}: ожидался словарь, а там {type(node).__name__}")
    return node


def legacy_keys(cfg) -> list[tuple[str, ...]]:
    """Адреса старых кодов шаблонов страниц в сырых настройках (без БД): `page_styles.<список>`,
    `catalog_page_style`, `promo_page_style`, `site_defaults.<три ключа>`, `promo_groups.<тип>`
    (значение-строка — только шаблон) и `promo_groups.<тип>.style`. Пустые значения — не данные.
    Форма не та — `BrokenConfig`: непонятное не снимаем."""
    if cfg is None:
        return []
    if not isinstance(cfg, dict):
        raise BrokenConfig(f"site_config: ожидался словарь, а там {type(cfg).__name__}")
    out: list[tuple[str, ...]] = []
    for surface, code in sorted(_section(cfg, "page_styles").items()):
        if _is_code(code, f"page_styles.{surface}"):
            out.append(("page_styles", surface))
    for key in SITE_KEYS:
        if key != "page_styles" and _is_code(cfg.get(key), key):
            out.append((key,))
    defaults = _section(cfg, "site_defaults")
    for key in SITE_DEFAULT_KEYS:
        if _is_code(defaults.get(key), f"site_defaults.{key}"):
            out.append(("site_defaults", key))
    for name, spec in sorted(_section(cfg, "promo_groups").items()):
        if isinstance(spec, dict):
            if _is_code(spec.get("style"), f"promo_groups.{name}.style"):
                out.append(("promo_groups", name, "style"))
        elif _is_code(spec, f"promo_groups.{name}"):
            out.append(("promo_groups", name))
    return out


def key_label(path: tuple[str, ...]) -> str:
    return ".".join(path)


def without_legacy_key(cfg: dict, path: tuple[str, ...]) -> dict:
    """Копия настроек без одного старого кода `path` (адрес из `legacy_keys`); остальные байты
    не меняются. Опустевший `page_styles` и опустевшая запись типа акций снимаются целиком."""
    out = copy.deepcopy(cfg)
    if len(path) == 1:
        out.pop(path[0], None)
        return out
    node = out[path[0]]
    if len(path) == 3:  # promo_groups.<тип>.style — остальные оси типа остаются
        node[path[1]].pop(path[2], None)
        if not node[path[1]]:
            node.pop(path[1])
        return out
    node.pop(path[1], None)
    if path[0] == "page_styles" and not node:
        out.pop("page_styles")
    return out


@with_legacy
def drop_plan(raw: dict, views) -> tuple[dict, list[tuple], list[tuple]]:
    """Какие старые коды можно снять: по одному, и только если вид всех поверхностей
    (`views(cfg)` — оси при ЧТЕНИИ старых кодов, как при откате `PAGE_LEGACY_READ=1`) без
    ключа тот же, что с ним, — значит, вид уже держат строки (данные перенесены). Иначе ключ
    остаётся («не перенесено»).
    → (новые настройки, снятые адреса, оставленные адреса)."""
    out = copy.deepcopy(raw)
    want = views(out)
    dropped, kept = [], []
    for path in legacy_keys(raw):
        candidate = without_legacy_key(out, path)
        if views(candidate) == want:
            out = candidate
            dropped.append(path)
        else:
            kept.append(path)
    return out, dropped, kept


def unread_keys(raw: dict, paths) -> list[tuple]:
    """Из снятых адресов — те, что вид не задавали вовсе: нормализация настроек их не читает
    (недопустимый код, группа сверх потолка записей) — в отчёте «снято (не читалось)»."""
    from apps.tenants import siteconfig

    norm = siteconfig.normalize(raw)
    return [p for p in paths if siteconfig.normalize(without_legacy_key(raw, p)) == norm]


#: пометка битой вложенной копии в отчёте (её и считает итог команды)
NESTED_BROKEN = "битая запись"


def nested_legacy(cfg: dict) -> list[str]:
    """Старые коды во вложенных копиях настроек — черновике, истории версий, слоях переводов.
    Команда их НЕ трогает (неопубликованное и прошлые версии — правка владельца), только
    называет в отчёте: «черновик: N», «история: N» (версий), «переводы <язык>: N»."""

    def count(node) -> int | None:
        try:
            return len(legacy_keys(node)) if isinstance(node, dict) else 0
        except BrokenConfig:
            return None

    def note(label: str, n: int | None) -> str:
        return f"{label}: {NESTED_BROKEN if n is None else n}"

    notes = []
    n = count(cfg.get("_draft"))
    if n is None or n:
        notes.append(note("черновик", n))
    history = cfg.get("history") if isinstance(cfg.get("history"), list) else []
    counts = [count(h.get("config")) for h in history if isinstance(h, dict)]
    if any(c is None for c in counts):
        notes.append(note("история", None))
    elif any(counts):
        notes.append(note("история", sum(1 for c in counts if c)))
    layers = cfg.get("i18n") if isinstance(cfg.get("i18n"), dict) else {}
    for loc in sorted(layers):
        n = count(layers[loc])
        if n is None or n:
            notes.append(note(f"переводы {loc}", n))
    return notes


@dataclass
class DropOutcome:
    status: str = DROP_NONE
    dropped: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    nested: list[str] = field(default_factory=list)
    #: итоги сброса кэша витрины после коммита (`False` — не сброшен)
    cache: list[bool] = field(default_factory=list)
    #: ключи групп без акций — перенос их не переносит (`orphan:`), решает владелец
    orphans: list[str] = field(default_factory=list)
    #: ключи встроенных типов с акциями — перенос их не поддерживает (B3, roadmap
    #: `20-m7e-sys-style`), ключ цел
    builtin: list[str] = field(default_factory=list)
    #: снятые с `drop_orphans` ключи групп без акций («снято (группа без акций)»)
    dropped_orphans: list[str] = field(default_factory=list)
    #: снятые ключи, которые вид не задавали («снято (не читалось)»)
    unread: list[str] = field(default_factory=list)
    #: запись внутри чужой внешней транзакции: коммит решает она, сброс кэша отложен до него
    #: (пустой `cache` при `DROPPED` тогда — не сбой)
    deferred: bool = False
    #: ключи групп со своей структурой, чей код шаблона в строки страницы не записан (отметка
    #: старше 18d-1): вид страницы не тот, что показывал код, — ключ цел, решает владелец
    not_in_rows: list[str] = field(default_factory=list)
    #: снятые с `drop_marked` ключи таких групп («снято (шаблон группы не в строках — решено)»)
    dropped_marked: list[str] = field(default_factory=list)


def _drop_objects(tenant):
    """Объекты сайта, от которых зависит вид (как у сверки остатка `tenant_residue`)."""
    from django_tenants.utils import schema_context

    from apps.core import page_axes_objects

    with schema_context(tenant.schema_name):
        from apps.promotions.models import Promotion

        idx = page_axes_objects.build_index()
        promos = [
            (pk.hex, style)
            for pk, style in Promotion.objects.exclude(page_style="")
            .order_by("pk")
            .values_list("pk", "page_style")
        ]
    return idx, promos


def _group_pages(tenant, keys) -> list:
    """Строки `PromoGroupPage` групп `keys` — одним запросом на схему (без ключей — без
    запроса)."""
    keys = sorted(keys)
    if not keys:
        return []
    from django_tenants.utils import schema_context

    with schema_context(tenant.schema_name):
        from apps.promotions.models import PromoGroupPage

        return list(PromoGroupPage.objects.filter(key__in=keys).order_by("key"))


def _page_marks(pages) -> list:
    """Что сверяет охрана записи: структуры страниц групп, по которым считался вид."""
    return [(page.key, page.structure) for page in pages]


def _groups_not_in_rows(before: dict, new: dict, pages) -> set:
    """Ревью 23d HIGH-1: группы со своей структурой, у которых вид страницы без ключа
    (`new`, только из строк — `legacy_view(False)`: исход не зависит от `PAGE_LEGACY_READ`,
    ревью-2 MEDIUM-1) не тот, что показывал старый путь с кодом шаблона
    (`before` при чтении кодов, без отметки). Группа с отметкой свой код не читает
    (`promo_parts.group_parts`), поэтому общая сверка `drop_plan` о ней ничего не говорит:
    отметку мог поставить перенос до 18d-1, который код в строки не записывал."""
    from apps.core import detail_parts, object_structure
    from apps.promotions import promo_parts
    from apps.tenants import siteconfig

    if not pages:
        return set()
    old_cfg, new_cfg = siteconfig.normalize(before), siteconfig.normalize(new)
    out = set()
    for page in pages:
        with legacy_view(True):
            old = promo_parts.group_parts(old_cfg, page.key)
        with legacy_view(False):
            own_page = object_structure.page(new_cfg, "promo_group", page)
            shown = promo_parts.group_parts(
                detail_parts.page_config(new_cfg, own_page), page.key, own_page
            )
        if shown != old:
            out.add(page.key)
    return out


def _groups_with_promos(tenant, keys) -> frozenset:
    """Какие из групп `keys` несут акции (любого статуса, как `ObjectIndex.groups`) — одним
    запросом на схему (без ключей — без запроса). Индекс объектов помеченные группы в
    `groups` не включает, поэтому у них акции спрашиваются отдельно (ревью-2 23d MEDIUM-2)."""
    keys = sorted(keys)
    if not keys:
        return frozenset()
    from django_tenants.utils import schema_context

    with schema_context(tenant.schema_name):
        from apps.promotions.models import Promotion

        return frozenset(
            Promotion.objects.filter(group__in=keys).values_list("group", flat=True).distinct()
        )


def _live_builtins(tenant) -> frozenset:
    """Встроенные типы (`sys:*`), у которых есть акции (любого статуса). Перенос встроенные типы
    не переносит (`migrate_groups` берёт группы из `Promotion.group`): стиль типа без своих акций
    у него — `orphan:`, с акциями — «перенос не поддерживает» (B3, `20-m7e-sys-style`, ревью-3 №2)."""
    from django_tenants.utils import schema_context

    from apps.promotions import promo_types

    with schema_context(tenant.schema_name):
        from apps.promotions.models import Promotion

        return frozenset(promo_types.live_builtin_keys(Promotion.objects.all()))


def _committed(flag: list) -> bool:
    """Дошла ли запись до коммита: колбэк `on_commit` поставил флаг. Внутри чужой внешней
    транзакции (тесты, вызов из `atomic`) коммит решает она — считаем записанным."""
    from django.db import connection

    return bool(flag) or connection.in_atomic_block


def drop_tenant(
    tenant, *, apply: bool = False, drop_orphans: bool = False, drop_marked: bool = False
) -> DropOutcome:
    """B4: снять перенесённые старые коды одного сайта. Расчёт — без блокировки; запись —
    одна транзакция общим писателем переносов (`config_migration.write_with_snapshot`): строка
    сайта под блокировкой, сверка «настройки и объекты не менялись» (иначе — заново), снимок
    тронутых ключей (`drop_undo_tenant`), событие аудита — обязательное (сбой — откат всей
    схемы, а не тихий ROLLBACK). Без `apply` — только отчёт. Битые настройки —
    `BrokenConfig` (сайт не тронут). Ключ группы со своей структурой (18d-1, стопка 23)
    снимается, если вид её страницы уже совпадает со старым — тем, что показывал код шаблона
    (`_groups_not_in_rows`: группа с отметкой свой код не читает, общая сверка о ней молчит);
    иначе ключ цел — `not_in_rows` (отметка старше 18d-1, код в строки не записан; строка
    отчёта, код ≠ 0, решает владелец), а у такой группы без акций — `orphans` (ревью-2
    MEDIUM-2). С `drop_marked` (23q, решение владельца: страница — как в строках) ключи
    `not_in_rows` снимаются вместе с перенесёнными под тем же снимком (`dropped_marked`); группа
    «не в строках» без акций этим флагом не снимается — она сирота (`drop_orphans`). Встроенный
    тип с отметкой и акциями флаг снимает тоже: свой `style` он не читает (правило B3 «ключ цел»
    — про группы без отметки), `--undo` возвращает (ревью 23q LOW). Вид
    страницы без ключа считается только из строк — исход не зависит от
    `PAGE_LEGACY_READ`. Структуры этих страниц и наличие акций у групп «не в строках» входят в
    сверку под блокировкой. Ключи групп без акций (как у
    переноса — `orphan:`, в т.ч. встроенный тип без своих акций) не снимаются (решает
    владелец), а с `drop_orphans` снимаются вместе с перенесёнными под тем же
    снимком (экран типов акций такие группы не показывает, при `PAGE_LEGACY_READ=0` их стиль
    посетитель уже не видит). Встроенный тип с акциями перенос не поддерживает — ключ цел
    (`builtin`, B3, roadmap `20-m7e-sys-style`).

    Внутри чужой внешней транзакции (`atomic` вокруг вызова) итог — DROPPED до её коммита:
    коммит и откат решает она, сброс кэша отложен (`deferred`, `cache` пуст)."""
    from django.db import OperationalError, transaction
    from django_tenants.utils import schema_context

    from apps.audit.services import audit_event
    from apps.core import page_axes_residue
    from apps.tenants.models import Tenant

    outcome = DropOutcome()
    for _attempt in range(_ATTEMPTS):
        row = Tenant.objects.filter(pk=tenant.pk).values_list("site_config", flat=True).first()
        if row is None and not Tenant.objects.filter(pk=tenant.pk).exists():
            return DropOutcome(DROP_GONE)  # сайт удалили во время прогона
        paths = legacy_keys(row)
        before = row or {}
        outcome = DropOutcome(nested=nested_legacy(before))
        if not paths:
            return outcome
        objects = _drop_objects(tenant)
        idx, promos = objects
        groups = page_axes_residue.view_groups(before, idx)  # набор — по исходным настройкам
        new, dropped, kept = drop_plan(
            before,
            lambda cfg, i=idx, p=promos, g=groups: page_axes_residue.views(cfg, i, p, g),
        )
        # ревью 23d HIGH-1: ключ группы с отметкой — только когда вид кода уже в строках
        marked = [p for p in dropped if p[0] == "promo_groups" and p[1] in idx.marked_groups]
        pages = _group_pages(tenant, {p[1] for p in marked})
        not_in_rows = []
        if marked:
            with schema_context(tenant.schema_name):
                missing = _groups_not_in_rows(before, new, pages)
            not_in_rows = [p for p in marked if p[1] in missing]
            if not_in_rows:
                dropped = [p for p in dropped if p not in not_in_rows]
                new = copy.deepcopy(before)
                for path in dropped:
                    new = without_legacy_key(new, path)
        # ревью-3 №2: «сирота» — как у переноса (`orphan:`): группа не из `Promotion.group`, в
        # т.ч. встроенный тип без своих акций; встроенный тип с акциями — отдельная строка
        builtins = _live_builtins(tenant)
        # ревью-2 23d MEDIUM-2: помеченная группа «не в строках» без акций — тоже сирота (экран
        # типов её не показывает, «перенести в Seitenaufbau» нечем); её акции индекс не несёт
        row_keys = sorted({p[1] for p in not_in_rows})
        row_live = _groups_with_promos(tenant, row_keys)
        row_orphans = [p for p in not_in_rows if p[1] not in row_live and p[1] not in builtins]
        not_in_rows = [p for p in not_in_rows if p not in row_orphans]
        if drop_marked:  # 23q: решено владельцем — страница остаётся такой, как в строках
            for path in not_in_rows:
                new = without_legacy_key(new, path)
            dropped = [*dropped, *not_in_rows]
            outcome.dropped_marked = [key_label(p) for p in not_in_rows]
            not_in_rows = []
        outcome.not_in_rows = [key_label(p) for p in not_in_rows]
        live = {*idx.groups, *builtins}
        groups_kept = [p for p in kept if p[0] == "promo_groups"]
        orphans = [*(p for p in groups_kept if p[1] not in live), *row_orphans]
        builtin = [p for p in groups_kept if p[1] in builtins and p[1] not in idx.groups]
        outcome.kept = [key_label(p) for p in kept if p not in orphans and p not in builtin]
        outcome.builtin = [key_label(p) for p in builtin]
        if drop_orphans:  # ревью-2 №3: решение владельца — снять вместе с перенесённым
            for path in orphans:
                new = without_legacy_key(new, path)
            dropped = [*dropped, *orphans]
            outcome.dropped_orphans = [key_label(p) for p in orphans]
            orphans = []
        outcome.orphans = [key_label(p) for p in orphans]
        outcome.dropped = [key_label(p) for p in dropped]
        if not dropped:
            return outcome
        outcome.unread = [key_label(p) for p in unread_keys(before, dropped)]
        outcome.status = DROP_WOULD
        if not apply:
            return outcome
        committed: list[bool] = []
        marks = _page_marks(pages)  # структуры страниц групп читались вне блокировки
        try:
            with transaction.atomic():
                written = _cm.write_with_snapshot(
                    tenant.pk,
                    before,
                    new,
                    reason=DROP_REASON,
                    touched=DROP_TOUCHED,
                    lock_row=lambda model, pk: _lock(model, pk),
                    guard=lambda t=tenant, o=objects, b=builtins, m=marks, rk=row_keys, rl=row_live: (
                        _drop_objects(t) == o
                        and _live_builtins(t) == b
                        and _page_marks(_group_pages(t, [key for key, _s in m])) == m
                        and _groups_with_promos(t, rk) == rl
                    ),
                    # мимо save(): кэш сбрасываем сами после коммита, событие аудита — своё
                    send_signals=False,
                )
                if written is not None:
                    # ревью M7e №1: без записи в журнал удаление не проводится (strict)
                    audit_event(
                        action=DROP_AUDIT_ACTION,
                        resource_type="tenant",
                        resource_id=tenant.pk,
                        tenant_schema=written,
                        context={"reason": DROP_REASON, "keys": outcome.dropped},
                        strict=True,
                    )
                    if transaction.get_rollback():  # ошибка БД внутри, пойманная ниже
                        raise DropRolledBack("транзакция помечена к откату")
                    transaction.on_commit(lambda flag=committed: flag.append(True), robust=True)
                    transaction.on_commit(
                        lambda schema=written, sink=outcome.cache: sink.append(
                            _cm.bump(schema, label=DROP_LABEL)
                        ),
                        robust=True,
                    )
        except Tenant.DoesNotExist:
            return DropOutcome(DROP_GONE)
        except OperationalError as exc:
            if not _cm.is_lock_timeout(exc):
                raise
            outcome.status = BUSY
            return outcome
        if written is None:
            continue  # кабинет успел сохранить — считаем заново
        if not _committed(committed):
            raise DropRolledBack("коммита не было")
        outcome.deferred = not committed  # внешняя транзакция ещё не закоммичена
        outcome.status = DROPPED
        return outcome
    outcome.status = RACED
    return outcome


def drop_undo_tenant(tenant) -> str:
    """Откат последнего снятия: "undone" | "none" | "changed" (настройки с тех пор меняли).
    Окно отката — до первого сохранения сайта: после него — "changed", восстановление вручную
    из снимка (`drop_snapshot_id`) или из бэкапа."""
    return _cm.undo(
        tenant.pk,
        reason=DROP_REASON,
        touched=DROP_TOUCHED,
        label=DROP_LABEL,
        lock_row=lambda model, pk: _lock(model, pk),
    )


def drop_snapshot_id(tenant) -> int | None:
    """Id последнего не откаченного снимка снятия (для ручного восстановления)."""
    from apps.tenants.models import SiteConfigSnapshot

    return (
        SiteConfigSnapshot.objects.filter(
            tenant_id=tenant.pk, reason=DROP_REASON, undone_at__isnull=True
        )
        .order_by("-created_at", "-id")
        .values_list("pk", flat=True)
        .first()
    )
