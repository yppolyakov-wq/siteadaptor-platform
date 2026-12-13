"""FB-29.4b → FB-33 M6: своя структура страницы объекта — единственный писатель и читатель.

**Старое хранилище (до стопки 20, только у объектов `structure == {}`).** Общий вид страницы
задаёт «Website › Seitenaufbau» (`site_config["<kind>_detail"]`: скрытые разделы и шаблон).
Объект хранит только ОТЛИЧИЯ — поле `page_override`:

    {"hidden": [...], "shown": [...], "layout": "tabs" | "breit" | "standard"}

`hidden` — раздел скрыт только у этого объекта; `shown` — показан, хотя у всех скрыт;
`layout` — свой шаблон страницы (`standard` — обычный вид, даже если у сайта другой);
свои блоки — хост `<kind>:<hex>` в `site_config["page_blocks"]`.

**Своя структура (FB-33 M6, план `docs/fb33-m6-plan-2026-11-27.md` §4–§7).** Поле `structure`
(`apps.core.models.OwnStructureMixin`): `{}` — не тронуто (читается старое хранилище),
`{"v": 1}` — наследует общую, `{"v": 1, "rows": …}` — своя отвязанная копия (формат v1, §4.2).
Пишет поле только этот модуль (`QuerySet.update`); читает — `page()`. Объект с `v` старое
хранилище не видит нигде: `_raw`, `own_blocks`, `blocks_first` для него пусты.
"""

from __future__ import annotations

import copy as _copy
import functools
import hashlib
import json
import logging
import threading
import unicodedata
import uuid
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import NamedTuple

from django.db.models import Q
from django.utils.translation import gettext_lazy

from apps.core import detail_sections

logger = logging.getLogger(__name__)

#: Свой выбор «обычный вид» (у общих настроек обычный вид — пустая строка).
LAYOUT_STANDARD = "standard"


# ───────── FB-33 M6: единый реестр видов (§5.1, Р1-4) ─────────


@dataclass(frozen=True)
class Kind:
    """Вид страницы со своей структурой. Шесть прежних списков видов выводятся отсюда
    (`object_kinds`, `object_models`, `object_shared`, `modules`, `layout_kinds`,
    `object_edit_views`, `object_host_kinds`) с прежним составом поимённо."""

    code: str
    model: str  # путь модели одной строкой
    module: str  # модуль разделов старого хранилища (`MODULES`; у акции — "")
    shared: str  # общий хост типа ("" — по конфигу: категория, группа)
    page_type: str  # тип страницы настроек (`page_settings.cabinet_settings`)
    prefix: str  # префикс виртуального (старого) хоста
    edit_route: str  # право записи — маршрут формы объекта
    list_route: str  # право просмотра имён — маршрут списка вида
    objects: object  # подпись вида во множественном числе (`gettext_lazy`)
    for_all: object  # «Für alle …» (`gettext_lazy`)
    like_all: object = (
        ""  # M6c4: «Wie alle …» строки «Seite im Shop» формы объекта (`gettext_lazy`)
    )
    object_page: bool = True  # хост `<kind>:<hex>` (`OBJECT_KINDS`, `OBJECT_HOST_KINDS`)
    shares_sections: bool = True  # `detail_parts.OBJECT_SHARED`, `object_edit_views`
    has_layout: bool = True  # `LAYOUT_KINDS`
    orderable: bool = False  # свой порядок разделов в копии
    fixed_order: bool = False  # порядок разделов закреплён (`detail_parts.FIXED_ORDER`)
    #: `BORN_KINDS`: рождённая «наследует» страница может держать старые данные — блоки на
    #: хосте по слагу ещё пишут вкладка формы и импорт (M6g1 E1, G1)
    born_legacy: bool = False


KINDS: dict[str, Kind] = {
    k.code: k
    for k in (
        Kind(
            "product",
            "apps.catalog.models.Product",
            "catalog",
            "product_detail",
            "product",
            "product:",
            "catalog:product-edit",
            "catalog:product-list",
            gettext_lazy("Produkte"),
            gettext_lazy("Für alle Produkte"),
            like_all=gettext_lazy("Wie alle Produktseiten"),
            fixed_order=True,
        ),
        Kind(
            "service",
            "apps.booking.models.Service",
            "booking",
            "service_detail",
            "service",
            "service:",
            "booking:service-edit",
            "booking:services",
            gettext_lazy("Leistungen"),
            gettext_lazy("Für alle Leistungen"),
            like_all=gettext_lazy("Wie alle Leistungsseiten"),
            orderable=True,
        ),
        Kind(
            "stay",
            "apps.stays.models.StayUnit",
            "stays",
            "stay_detail",
            "stay",
            "stay:",
            "stays:unit-edit",
            "stays:units",
            gettext_lazy("Zimmer"),
            gettext_lazy("Für alle Zimmer"),
            like_all=gettext_lazy("Wie alle Zimmerseiten"),
            fixed_order=True,
        ),
        Kind(
            "event",
            "apps.events.models.Event",
            "events",
            "event_detail",
            "event",
            "event:",
            "events:edit",
            "events:list",
            gettext_lazy("Veranstaltungen"),
            gettext_lazy("Für alle Veranstaltungen"),
            like_all=gettext_lazy("Wie alle Veranstaltungsseiten"),
            orderable=True,
        ),
        Kind(
            "promo",
            "apps.promotions.models.Promotion",
            "",
            "promo_detail",
            "promo",
            "promo:",
            "promotions:promotion-edit",
            "promotions:promotion-list",
            gettext_lazy("Aktionen"),
            gettext_lazy("Für alle Aktionen"),
            like_all=gettext_lazy("Wie alle Aktionsseiten"),
            shares_sections=False,
            has_layout=False,
            fixed_order=True,
        ),
        # T1: тур делит реестр разделов и тип страницы с событием (R9 — и шаблон страницы)
        Kind(
            "tour",
            "apps.events.models.Tour",
            "events",
            "event_detail",
            "event",
            "tour:",
            "events:tour-edit",
            "events:tour-list",
            gettext_lazy("Touren"),
            gettext_lazy("Für alle Touren"),
            like_all=gettext_lazy("Wie alle Tourseiten"),
            orderable=True,
        ),
        Kind(
            "category",
            "apps.catalog.models.Category",
            "",
            "",
            "category",
            "catalog:",
            "catalog:category-edit",
            "catalog:category-list",
            gettext_lazy("Kategorien"),
            gettext_lazy("Für alle Kategorien"),
            like_all=gettext_lazy("Wie alle Kategorieseiten"),
            object_page=False,
            shares_sections=False,
            has_layout=False,
        ),
        Kind(
            "promo_group",
            "apps.promotions.models.PromoGroupPage",
            "",
            "",
            "promo_group",
            "promo_group:",
            "promotions:promotion-edit",
            "promotions:promotion-list",
            gettext_lazy("Aktionsgruppen"),
            gettext_lazy("Für alle Aktionsgruppen"),
            like_all=gettext_lazy("Wie alle Aktionsgruppen"),
            object_page=False,
            shares_sections=False,
            has_layout=False,
        ),
        # FB-33 стопка 19 M6d1 (решения 4, 6, 14): старого хранилища у четырёх видов нет
        # (`module` пуст: ни `page_override`, ни своих хостов до M6) — кроме `seite:<slug>`
        # своей страницы (переносит M6g1). Порядок разделов Kombi и «Textseite» двигается.
        Kind(
            "combo",
            "apps.catalog.models.Combo",
            "",
            "combo_detail",
            "combo",
            "combo:",
            "catalog:combo-edit",
            "catalog:combo-list",
            gettext_lazy("Kombis"),
            gettext_lazy("Für alle Kombis"),
            like_all=gettext_lazy("Wie alle Kombiseiten"),
            has_layout=False,
            orderable=True,
        ),
        Kind(
            "blog_post",
            "apps.events.models.BlogPost",
            "",
            "blog_post",
            "blog_post",
            "blog_post:",
            "blog-edit",
            "blog-list",
            gettext_lazy("Blogbeiträge"),
            gettext_lazy("Für alle Blogbeiträge"),
            like_all=gettext_lazy("Wie alle Blogbeiträge"),
            has_layout=False,
            fixed_order=True,
        ),
        # у учителя разделов нет — только блоки общего типа «Lehrerseite»
        Kind(
            "teacher",
            "apps.events.models.Teacher",
            "",
            "teacher_detail",
            "teacher",
            "teacher:",
            "events:teacher-edit",
            "events:teacher-list",
            gettext_lazy("Lehrer"),
            gettext_lazy("Für alle Lehrer"),
            like_all=gettext_lazy("Wie alle Lehrerseiten"),
            has_layout=False,
        ),
        # решение 5: своя страница — адрес по слагу (`seite:<slug>`, код `text@seite:<slug>`
        # — тот же, что у строки экрана), не `<kind>:<hex>`; «Über uns» (`info`) и «Versand»
        # (`versand`) — хосты типа в конфиге, не вид; правовые (`LegalDoc`) — без блоков
        Kind(
            "text",
            "apps.core.models.ContentPage",
            "",
            "textseite",
            "text",
            "seite:",
            "content-page-edit",
            "content-pages",
            gettext_lazy("Textseiten"),
            gettext_lazy("Für alle Textseiten"),
            like_all=gettext_lazy("Wie alle Textseiten"),
            object_page=False,
            has_layout=False,
            orderable=True,
            born_legacy=True,
        ),
    )
}
#: решение 23: общий тип событий и туров в счётных фразах
SHARED_OBJECTS = {"event_detail": gettext_lazy("Veranstaltungen und Touren")}


def object_kinds() -> tuple[str, ...]:
    """`site_schema.OBJECT_KINDS` и `siteconfig.OBJECT_HOST_KINDS`: виды с хостом `<kind>:<hex>`."""
    return tuple(c for c, k in KINDS.items() if k.object_page)


object_host_kinds = object_kinds


def object_models() -> dict[str, str]:
    """`site_schema._OBJECT_MODELS`."""
    return {c: KINDS[c].model for c in object_kinds()}


def object_shared() -> dict[str, str]:
    """`detail_parts.OBJECT_SHARED` (без акции)."""
    return {c: k.shared for c, k in KINDS.items() if k.shares_sections}


def modules() -> dict[str, str]:
    """`MODULES` старого хранилища."""
    return {c: KINDS[c].module for c in object_kinds()}


def layout_kinds() -> tuple[str, ...]:
    """`LAYOUT_KINDS`."""
    return tuple(c for c, k in KINDS.items() if k.has_layout)


def object_edit_views() -> dict[str, str]:
    """Маршрут формы объекта по виду (без акции) — у видов с разделами страницы."""
    return {c: k.edit_route for c, k in KINDS.items() if k.shares_sections}


#: Вид сущности → модуль реестра разделов (`detail_sections`) — вывод из `KINDS`.
#: R5: номер и событие — свои реестры разделов; у акции разделов нет (только свои блоки).
MODULES = modules()
#: FB-31 P5 R8: модули, у которых объект может хранить свой порядок разделов (решение
#: владельца — событие, тур, услуга; у товара и номера порядок постоянный)
ORDERABLE_MODULES = frozenset({"events", "booking", "combo", "page"})  # M6d1: решение 14

#: Виды, у которых есть ось «шаблон страницы» (`siteconfig.detail_layout`) — вывод из `KINDS`.
#: FB-31 P5 R9: тур — с общей раскладкой «Veranstaltungsseite».
LAYOUT_KINDS = layout_kinds()


def _peek(obj):
    """Значение `structure` без запроса (отложенное поле — как «не тронуто»: старые функции
    чтения не делают скрытых запросов; строгая проверка — `state_of`)."""
    value = getattr(obj, "__dict__", {}).get("structure", {})
    return value


def _marked(obj) -> bool:
    """FB-33 M6 (A-4): объект не «не тронут» (`{}`) — старое хранилище не читает нигде.
    Одно правило с `_state_value` и `states` (мусор — как «наследует»)."""
    return _state_value(_peek(obj)) != STATE_LEGACY


def _raw(obj) -> dict:
    if _marked(obj):
        return {}
    value = getattr(obj, "page_override", None)
    return value if isinstance(value, dict) else {}


#: R8: черновик схемы объекта в превью — состояние разделов поверх сохранённого (только в
#: конфиге превью: `normalize` ключ не хранит, на сайт он не попадает)
DRAFT_KEY = "_object_override"


def _state(config, obj) -> dict:
    """Отличия объекта: черновик «Seitenaufbau» (превью) либо сохранённые."""
    drafts = (config or {}).get(DRAFT_KEY) if isinstance(config, dict) else None
    hexed = getattr(getattr(obj, "pk", None), "hex", "")
    if _marked(obj):
        return {}  # M6: черновик старой формы объекта с `v` не читается
    if isinstance(drafts, dict) and isinstance(drafts.get(hexed), dict):
        return drafts[hexed]
    return _raw(obj)


def schema_value(obj, module: str, state: dict) -> dict:
    """R8: отличия объекта после правки схемы — разделы (hidden/shown/order) из схемы,
    остальное (шаблон страницы, прежняя галочка) — как было. Единственный писатель —
    `clean`."""
    base = {k: v for k, v in _raw(obj).items() if k not in ("hidden", "shown", "order")}
    return clean({**base, **(state or {})}, module)


def _keys(value, known) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    seen: list[str] = []
    for key in value:
        if isinstance(key, str) and key in known and key not in seen:
            seen.append(key)
    return seen


def clean(raw, module: str) -> dict:
    """Сырое значение → то, что хранится: только известные разделы модуля, раздел не
    может быть и показан, и скрыт (скрытие главнее), ключи — только с содержимым."""
    from apps.tenants import siteconfig

    raw = raw if isinstance(raw, dict) else {}
    known = detail_sections.section_keys(module)
    hidden = _keys(raw.get("hidden"), known)
    shown = [k for k in _keys(raw.get("shown"), known) if k not in hidden]
    out: dict = {}
    if hidden:
        out["hidden"] = hidden
    if shown:
        out["shown"] = shown
    layout = raw.get("layout")
    if layout == LAYOUT_STANDARD or layout in siteconfig.DETAIL_LAYOUTS:
        out["layout"] = layout
    # R8: свой порядок разделов «nur hier» (только где порядок двигается)
    order = _keys(raw.get("order"), known) if module in ORDERABLE_MODULES else []
    if order:
        out["order"] = order
    # R3: свои блоки объекта — над общими блоками страницы (по умолчанию под ними)
    if raw.get("blocks_first") and str(raw.get("blocks_first")).strip().lower() not in (
        "0",
        "false",
        "off",
    ):
        out["blocks_first"] = True
    return out


def effective_hidden(config, module: str, obj) -> set:
    """Скрытые разделы страницы объекта: общие, минус показанные у него, плюс его скрытые."""
    from apps.core import detail_parts
    from apps.tenants import siteconfig

    own = clean(_state(config, obj), module)
    shared = siteconfig.detail_section_hidden(config, module)
    hidden = (shared - set(own.get("shown", []))) | set(own.get("hidden", []))
    return hidden - detail_parts.food_locked(module, None)  # FB-33 M2f: LMIV у еды


def effective_layout(config, kind: str, obj) -> str:
    """Шаблон страницы объекта: свой, иначе общий ("" | "tabs" | "breit")."""
    from apps.tenants import siteconfig

    own = clean(_state(config, obj), MODULES.get(kind, "")).get("layout")
    if own == LAYOUT_STANDARD:
        return ""
    return own or siteconfig.detail_layout(config, kind)


def effective_full_order(config, module: str, obj) -> list[str]:
    """R8: полный порядок разделов страницы объекта (со скрытыми): свой «nur hier», затем
    остальные разделы в общем порядке (новые разделы реестра — в конец)."""
    from apps.core import detail_parts

    shared = detail_parts.full_order(config, module)
    # FB-33 M2g: разделы «на месте» в порядок не входят (и устаревшим своим порядком)
    own = [k for k in clean(_state(config, obj), module).get("order", []) if k in shared]
    return own + [k for k in shared if k not in own]


def effective_order(config, module: str, obj) -> list[str]:
    """R5 (событие): порядок ВИДИМЫХ разделов страницы объекта — общий (R8: или свой),
    видимость — общая с отличиями объекта."""
    hidden = effective_hidden(config, module, obj)
    return [k for k in effective_full_order(config, module, obj) if k not in hidden]


# ───────── свои блоки объекта (только на его странице) ─────────


def object_host(kind: str, obj) -> str:
    """Хост своих блоков объекта в `site_config["page_blocks"]` ("" — нет такого)."""
    pk = getattr(obj, "pk", None)
    hexed = getattr(pk, "hex", "")
    return f"{kind}:{hexed}" if kind in MODULES and hexed else ""


def schema_code(kind: str, obj) -> str:
    """Код строки экрана «Seitenaufbau» для своих блоков объекта."""
    host = object_host(kind, obj)
    return f"{kind}@{host}" if host else ""


def own_blocks(config, kind: str, obj) -> list:
    if _marked(obj):
        return []  # M6: мёртвый хост объекта с `v` не показывается
    host = object_host(kind, obj)
    blocks = ((config or {}).get("page_blocks") or {}).get(host) if host else None
    return [b for b in blocks or [] if isinstance(b, dict) and b.get("id")]


def drop_blocks(kind: str, obj) -> bool:
    """Убрать свои блоки объекта вместе с переводами (удаление объекта, сброс)."""
    from apps.core import content_pages

    pk = getattr(obj, "pk", None)
    hexed = getattr(pk, "hex", "")
    if kind not in MODULES or not hexed:
        return False
    return content_pages.move_page_blocks(hexed, None, prefix=f"{kind}:")


def purge_ghost_hosts(tenant) -> int:
    """Убрать свои блоки объектов, которых больше нет (удалены, в том числе в корзину) —
    их хосты занимали бы место в потолке. Зовётся, когда места не хватает: до этого блоки
    удалённого в корзину товара целы и возвращаются вместе с ним. Один проход, одна
    запись настроек (с переводами блоков)."""
    import copy
    import uuid

    from django.db import transaction

    from apps.core import site_schema
    from apps.tenants import siteconfig
    from apps.tenants.models import Tenant

    models = site_schema._OBJECT_MODELS
    with transaction.atomic():
        fresh = Tenant.objects.select_for_update().filter(pk=getattr(tenant, "pk", None)).first()
        if fresh is None:
            return 0
        config = copy.deepcopy(fresh.site_config or {})
        blocks = config.get("page_blocks") if isinstance(config.get("page_blocks"), dict) else {}
        ghosts = []
        for kind in models:
            mine = {
                h.split(":", 1)[1]: h
                for h in blocks
                if siteconfig.is_object_host(h) and h.startswith(f"{kind}:")
            }
            if not mine:
                continue
            model = site_schema.object_model(kind)
            alive = {
                pk.hex
                for pk in model.objects.filter(pk__in=[uuid.UUID(x) for x in mine]).values_list(
                    "pk", flat=True
                )
            }
            ghosts += [host for hexed, host in mine.items() if hexed not in alive]
        if not ghosts:
            return 0
        for host in ghosts:
            blocks.pop(host, None)
            for layer in (config.get("i18n") or {}).values():
                over = layer.get("page_blocks") if isinstance(layer, dict) else None
                if isinstance(over, dict):
                    over.pop(host, None)
        fresh.site_config = config
        fresh.save(update_fields=["site_config"])
        tenant.site_config = config
    return len(ghosts)


def blocks_first(obj, kind: str) -> bool:
    """R3: стоят ли свои блоки объекта над общими блоками страницы."""
    return bool(clean(_raw(obj), MODULES.get(kind, "")).get("blocks_first"))


def copy_blocks(kind: str, old, new) -> bool:
    """FB-31.7 B1b-2: своя схема объекта `old` (строки и переводы) — копией у `new` (наследник
    повторяющейся акции). Под блокировкой строки сайта; места под своими схемами нет —
    предупреждение в лог, наследник живёт с общей схемой (вид шаблона держит его код до B3)."""
    import copy
    import logging

    from django.db import connection, transaction

    from apps.tenants import siteconfig
    from apps.tenants.models import Tenant

    src, dst = object_host(kind, old), object_host(kind, new)
    tenant = getattr(connection, "tenant", None)
    if not src or not dst or tenant is None or not getattr(tenant, "pk", None):
        return False
    with transaction.atomic():
        fresh = Tenant.objects.select_for_update().filter(pk=tenant.pk).first()
        if fresh is None:
            return False
        config = copy.deepcopy(fresh.site_config or {})
        blocks = config.get("page_blocks") if isinstance(config.get("page_blocks"), dict) else {}
        if not blocks.get(src) or dst in blocks:
            return False
        if siteconfig.object_hosts_full(config, dst):
            logging.getLogger(__name__).warning(
                "copy_blocks: no room for %s in %s", dst, getattr(fresh, "schema_name", "")
            )
            return False
        blocks[dst] = copy.deepcopy(blocks[src])
        config["page_blocks"] = blocks
        for layer in (config.get("i18n") or {}).values():
            pb = layer.get("page_blocks") if isinstance(layer, dict) else None
            if isinstance(pb, dict) and src in pb:
                pb[dst] = copy.deepcopy(pb[src])
        fresh.site_config = config
        fresh.save(update_fields=["site_config"])
        tenant.site_config = config
    return True


def page_style(obj) -> str:
    """Р3-A11: старый код шаблона страницы объекта (`Category.page_style`,
    `Promotion.page_style`) — только у не тронутых (`{}`); у объекта с `v` его нет и при
    `PAGE_LEGACY_READ=1`."""
    if _marked(obj):
        return ""
    return str(getattr(obj, "page_style", "") or "")


# ═════════ FB-33 M6: своя структура — формат v1, писатель, чтение ═════════

VERSION = 1
STATE_LEGACY, STATE_INHERIT, STATE_OWN = "legacy", "inherit", "own"

#: потолки копии (§4.4) — отказ, не обрезка
MAX_BLOCKS = 30  # = siteconfig._MAX_CBLOCKS
STRUCTURE_MAX_BYTES = 262_144
DRAFT_MAX_BYTES = 524_288
DRAFTS_TOTAL_MAX_BYTES = 1_048_576
#: 7: перевод строк «Zahlen» — `i18n.<язык>.<id>.data.rows[].{value,label}` (M6c2b, ревью)
MAX_DEPTH = 7
#: строк копии всего (блоки + якоря разделов + строки осей); блоков — `MAX_BLOCKS`
MAX_ROWS = 80
OWN_NAMES_MAX = 20
MIGRATE_BATCH = 500
PATCH_WEB_MAX = 50

#: системные целые записи (§5.1): все четыре вне веба; белый список не расширяется (Р3-S1)
SYSTEM_CALLERS = ("migrate", "undo", "seed", "clone")
#: узкий вход обходчиков (§5.2a): caller → достижим ли из веба
PATCH_CALLERS = {
    "banner_delete": True,
    "type_scope": True,
    "quick_links": False,
    "site_search": False,
}
SOURCES = ("migrate", "seed")
#: системные вызывающие, которые пишут по кандидату — без отпечатка `base` отказ
BASE_REQUIRED = ("migrate", "seed", "undo")
#: §8.1 №2 (находка M6b3): перенос и его откат видят мягко удалённые товары и акции
#: (`all_objects` — восстановленный объект не теряет вид); категории — только живые; прочие
#: вызывающие корзину не трогают (§5.2 №3)
TRASH_CALLERS = ("migrate", "undo")
#: команды деплоя: строка сайта — с `lock_timeout` переноса (`config_migration.lock`), занято
#: дольше — `OperationalError` 55P03, а не ожидание без срока (стопка 20 M7a: и откат). Сидер
#: ставит свой `lock_timeout` сам (`demo_kits._seed_write`)
LOCK_TIMEOUT_CALLERS = ("migrate", "undo")
TRASH_KINDS = ("product", "promo")
USER_KEYS = frozenset({"rows", "sections", "settings", "i18n"})
SYSTEM_KEYS = frozenset({"v", "src", "lh"})
#: M6g1 (E1, G1): виды, у которых страница, рождённая «наследует» (`{"v": 1}`), может держать
#: старые данные — блоки на хосте по слагу (`seite:<slug>`) пишут вкладка формы и импорт.
#: Пользовательская запись такого вида хранит `lh` старых данных (перенос её не отменяет)
BORN_KINDS = frozenset(c for c, k in KINDS.items() if k.born_legacy)  # признак — в `KINDS`
SECTION_KEYS = ("hidden", "order", "seen", "layout")
#: FB-33 стопка 21 (21a2): НЕОБЯЗАТЕЛЬНЫЙ ключ раздела — явный вид «Weitere Termine» копии
#: события (`detail_parts.section_views()`: и «Zeilen»); нет ключа — общий вид сайта. В
#: `SECTION_KEYS` не входит: точный набор ключей сделал бы копии без него битыми (формат v1)
SECTION_VIEW_KEY = "dates_view"
SECTION_VIEW_KINDS = frozenset({"event"})  # тур делит хост события, но раздела у него нет
LAYOUTS = (LAYOUT_STANDARD, "tabs", "breit")
GROUP_KEY_MAX = 64
_SCALARS = (str, int, float, bool, type(None))
#: «один раз на объект на процесс» для предупреждений чтения
_WARNED: set = set()


class StructureDeferred(Exception):
    """`state_of` на экземпляре с отложенным `structure` — скрытый N+1 (Р3-D10)."""


class Ref(NamedTuple):
    """Адрес страницы: вид и pk объекта (у группы акций — точный ключ группы)."""

    kind: str
    key: object


def _error(code: str):
    from apps.core.site_schema import SchemaError

    return SchemaError(code)


def _conflict():
    from apps.core.aufbau_draft import DraftConflict

    return DraftConflict()


def _kind(kind: str) -> Kind:
    found = KINDS.get(kind) if isinstance(kind, str) else None
    if found is None:
        raise _error("kind")
    return found


def model_of(kind: str):
    import importlib

    module, _dot, name = _kind(kind).model.rpartition(".")
    return getattr(importlib.import_module(module), name)


def _tenant():
    from django.db import connection

    return getattr(connection, "tenant", None)


def _schema() -> str:
    return str(getattr(_tenant(), "schema_name", "") or "")


def _warn_once(
    kind: str, key, message: str, *, level: int = logging.WARNING, exc_info: bool = False
) -> None:
    """Запись в журнал один раз на объект (схема, вид, ключ); `level` ERROR — событие Sentry."""
    mark = (_schema(), kind, str(key))
    if mark in _WARNED:
        return
    _WARNED.add(mark)
    logger.log(
        level, "object_structure: %s (%s %s %s)", message, mark[0], kind, key, exc_info=exc_info
    )


# ───────── адрес страницы ─────────


def ref(kind: str, obj) -> Ref:
    """Адрес страницы объекта; у группы акций `obj` — строка `PromoGroupPage` или ключ."""
    _kind(kind)
    if kind == "promo_group":
        key = obj if isinstance(obj, str) else getattr(obj, "key", "")
        return Ref(kind, key)
    return Ref(kind, getattr(obj, "pk", None))


def legacy_host(r: Ref, obj=None) -> str:
    """Старый виртуальный хост страницы (`<kind>:<hex>`, `catalog:<slug>`, `promo_group:<md5>`)."""
    from apps.tenants import siteconfig

    if r.kind == "promo_group":
        return siteconfig.promo_group_host(r.key)
    if r.kind == "category":
        return siteconfig.category_host(getattr(obj, "slug", "")) if obj is not None else ""
    if r.kind == "text":
        return text_host(getattr(obj, "slug", "")) if obj is not None else ""
    hexed = getattr(r.key, "hex", "")
    return f"{KINDS[r.kind].prefix}{hexed}" if hexed else ""


def text_system_slugs(tenant=None) -> frozenset:
    """M6d1 (ревью R3): слаги системных страниц, у которых своя системная страница есть
    (`content_pages.schema_ref` — не `seite:`: «Über uns» всегда, «Versand» при заказах) — не
    объекты вида `text`. `tenant` — по умолчанию сайт соединения."""
    from apps.core import content_pages

    prefix = KINDS["text"].prefix
    return frozenset(
        s
        for s in content_pages.SYSTEM_PAGES
        if not content_pages.schema_ref(s, tenant)[0].startswith(prefix)
    )


def text_host(slug, tenant=None) -> str:
    """M6d1: хост своей страницы по слагу (`seite:<slug>`; "" — слаг не годится в хост или
    это системная страница, `text_system_slugs`)."""
    from apps.tenants import siteconfig

    host = f"{KINDS['text'].prefix}{slug}" if isinstance(slug, str) else ""
    if not siteconfig.is_content_page_host(host):
        return ""
    return "" if slug in text_system_slugs(tenant) else host


def code_of(r: Ref, obj=None) -> str:
    """Код строки экрана «Seitenaufbau» (`<kind>@<хост>`)."""
    host = legacy_host(r, obj)
    return f"{r.kind}@{host}" if host else ""


def is_structure_host(host) -> bool:
    """Виртуальный хост своей структуры: объект, категория, группа акций (§5.1)."""
    from apps.tenants import siteconfig

    if not isinstance(host, str):
        return False
    return (
        siteconfig.is_object_host(host)
        or bool(siteconfig._CATEGORY_HOST_RE.match(host))
        or siteconfig.is_promo_group_host(host)
    )


def group_page(key):
    """Строка `PromoGroupPage` группы или None — без создания."""
    from apps.promotions.models import PromoGroupPage

    if not isinstance(key, str) or not key:
        return None
    return PromoGroupPage.objects.filter(key=key).first()


def group_page_for_host(host):
    from apps.promotions.models import PromoGroupPage
    from apps.tenants import siteconfig

    if not siteconfig.is_promo_group_host(host):
        return None
    return PromoGroupPage.objects.filter(host=host).first()


def live_group_key(host: str) -> str:
    from apps.core import site_schema
    from apps.tenants import siteconfig

    try:
        groups = site_schema._live_promo_groups()
    except Exception:  # noqa: BLE001 — сбой чтения групп: страницы нет, не 500
        logger.warning("object_structure: live groups lookup failed", exc_info=True)
        return ""
    return next((k for k, _l in groups if siteconfig.promo_group_host(k) == host), "")


def ref_for_code(code, tenant=None) -> Ref | None:
    """Единственный разбор кода страницы `<kind>@<хост>`: точный префикс, объект найден и
    жив, тип страницы у бизнеса есть — иначе None (§8.5). `tenant` — сайт запроса (по
    умолчанию — сайт соединения)."""
    from apps.core import site_schema
    from apps.tenants import siteconfig

    if not isinstance(code, str) or code.count("@") != 1:
        return None
    kind, host = code.split("@", 1)
    spec = KINDS.get(kind)
    if spec is None or not host.startswith(spec.prefix):
        return None
    pt = site_schema._page_type(code)
    if pt is None or not _type_active(pt.code, tenant):
        return None
    if kind == "promo_group":
        if not siteconfig.is_promo_group_host(host):
            return None
        row = group_page_for_host(host)
        key = row.key if row is not None else live_group_key(host)
        return Ref(kind, key) if key else None
    model = model_of(kind)
    if kind == "category":
        slug = host[len(spec.prefix) :]
        if siteconfig.category_host(slug) != host:
            return None
        pk = model.objects.filter(slug=slug).order_by("pk").values_list("pk", flat=True).first()
        return Ref(kind, pk) if pk is not None else None
    if kind == "text":
        # M6d1: своя страница — по слагу (`seite:<slug>`; слаг уникален), «Über uns» и
        # «Versand» (`text`, `text@versand`) — хосты типа, не страница объекта
        slug = host[len(spec.prefix) :]
        if text_host(slug, tenant) != host:
            return None
        pk = model.objects.filter(slug=slug).values_list("pk", flat=True).first()
        return Ref(kind, pk) if pk is not None else None
    if not siteconfig.is_object_host(host):
        return None
    try:
        pk = uuid.UUID(host[len(spec.prefix) :])
    except ValueError:
        return None
    if pk.hex != host[len(spec.prefix) :]:
        return None
    return Ref(kind, pk) if model.objects.filter(pk=pk).exists() else None


def _type_active(type_code: str, tenant=None) -> bool:
    """Тип страницы у бизнеса есть (модуль включён, витрина его показывает, §8.5)."""
    from apps.core import page_settings

    tenant = tenant if tenant is not None else _tenant()
    if tenant is None or not hasattr(tenant, "is_module_active"):
        return False
    return page_settings.type_active(tenant, type_code)


# ───────── состояние ─────────


def _state_value(value) -> str:
    if isinstance(value, dict) and not value:
        return STATE_LEGACY
    if not isinstance(value, dict) or value.get("v") != VERSION:
        return STATE_INHERIT  # битая или незнакомая версия — как «наследует» (Р1-10)
    return STATE_OWN if "rows" in value else STATE_INHERIT


def state_of(obj) -> str:
    """`legacy / inherit / own` с загруженного экземпляра, без запроса. Отложенное поле —
    `StructureDeferred` (Р3-D10). `None` (группа без строки `PromoGroupPage`) — `legacy`."""
    if obj is None:
        return STATE_LEGACY
    if "structure" in obj.get_deferred_fields():
        raise StructureDeferred(f"{type(obj).__name__}.structure is deferred")
    value = obj.structure
    if isinstance(value, dict) and "v" in value and value.get("v") != VERSION:
        _warn_once(type(obj).__name__, obj.pk, f"unknown structure version {value.get('v')!r}")
    return _state_value(value)


def reads_old_host(config, host: str, state: str | None) -> bool:
    """Своя страница рисует блоки старого хоста `seite:<slug>`: системный слаг (`state` None —
    не объект своей структуры) или «не тронута» (`legacy`) со своими блоками там (перенос —
    M6g1). Иначе — путь своей структуры (общий хост «Textseite» или копия). Одно правило для
    витрины, вкладки «Blöcke» и экрана «Seitenaufbau» (ревью M6g2 H1)."""
    if state is None:
        return True
    return state == STATE_LEGACY and bool(((config or {}).get("page_blocks") or {}).get(host))


def text_reads_old_host(config, host: str, obj, tenant) -> bool:
    """`reads_old_host` для своей страницы `seite:<slug>` (`obj` — её объект): системный слаг
    сайта `tenant` — не объект своей структуры. Одно место для экрана без черновика
    (`aufbau_draft.own_saved`) и общих строк R8 (`site_schema._with_shared_rows`), ревью 23o3."""
    own = text_host(host[len(KINDS["text"].prefix) :], tenant)
    return reads_old_host(config, host, state_of(obj) if own else None)


def states(kind: str, pks) -> dict:
    """То же пачкой: один запрос на вид, без выборки значения (D-10, Р3-D6). У группы акций
    `pks` — ключи; ключ без строки — `legacy`."""
    from django.db.models import BooleanField, ExpressionWrapper, Q

    keys = [k for k in dict.fromkeys(pks or ()) if k is not None]
    if not keys:
        return {}
    model = model_of(kind)
    field_name = "key" if kind == "promo_group" else "pk"
    flag = lambda q: ExpressionWrapper(q, output_field=BooleanField())  # noqa: E731
    rows = (
        model._base_manager.filter(**{f"{field_name}__in": keys})
        .annotate(
            has_rows=flag(own_q()),
            v1=flag(Q(structure__v=VERSION)),
            empty=flag(Q(structure={})),
        )
        .values_list(field_name, "has_rows", "v1", "empty")
    )
    out = {}
    # то же правило, что `_state_value`: только `{}` — «не тронуто», мусор — «наследует»
    for key, has_rows, v1, empty in rows:
        out[key] = STATE_LEGACY if empty else STATE_OWN if has_rows and v1 else STATE_INHERIT
    if kind == "promo_group":
        for key in keys:
            out.setdefault(key, STATE_LEGACY)
    return out


def fingerprint(value) -> str:
    """Отпечаток сохранённого значения поля (`base` черновика)."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()


# ───────── общая структура типа ─────────


def section_module(kind: str) -> str:
    """Модуль разделов страницы вида (у акции — `promo`; у категории и группы разделов нет)."""
    from apps.core import detail_parts

    shared = _kind(kind).shared
    return detail_parts.module_of(shared) if shared else ""


def shared_host(config, kind: str) -> str:
    """Общий хост строк вида (категория — «Alle Kategorien» либо каталог)."""
    from apps.tenants import siteconfig

    spec = _kind(kind)
    if kind == "category":
        return siteconfig.shared_category_host(config)
    if kind == "promo_group":
        return "promo_group"
    return spec.shared


_NORM = threading.local()


def _norm(config) -> dict:
    """`siteconfig.normalize` один раз на конфиг: однослотная памятка потока по самому
    объекту (ссылка держится — `id` не переиспользуется) и снимку его верхних ключей
    (переприсвоенный ключ — нормализуем заново). Результат не мутировать."""
    from apps.tenants import siteconfig

    if not isinstance(config, dict):
        return siteconfig.normalize({})
    stamp = tuple((k, id(v)) for k, v in config.items())
    slot = getattr(_NORM, "slot", None)
    if slot is not None and slot[0] is config and slot[1] == stamp:
        return slot[2]
    out = siteconfig.normalize(config)
    _NORM.slot = (config, stamp, out)
    return out


def canonical_rows(host: str, rows) -> list:
    """Каноническая форма строк = `normalize_page_blocks` под ключом общего хоста (Р3-A3)."""
    from apps.tenants import siteconfig

    items = [r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)]
    return siteconfig.normalize_page_blocks({host: _copy.deepcopy(items)}).get(host, [])


def _shared_rows(norm: dict, kind: str) -> list:
    from apps.tenants import siteconfig

    host = shared_host(norm, kind)
    return canonical_rows(host, siteconfig.page_rows(norm, host))


def _registry(kind: str) -> tuple[tuple, tuple]:
    """(все разделы реестра модуля, двигаемые разделы)."""
    module = section_module(kind)
    if not module:
        return (), ()
    return detail_sections.section_keys(module), detail_sections.flow_keys(module)


def mandatory_sections(kind: str) -> frozenset:
    """Разделы, которые копия получает всегда и скрыть не может (LMIV, `hideable=False`)."""
    from apps.core import detail_parts

    host = _kind(kind).shared
    keys, _flow = _registry(kind)
    return frozenset(k for k in keys if host and not detail_parts.hideable(host, k))


def _shared_sections(norm: dict, kind: str) -> dict:
    from apps.core import detail_parts
    from apps.tenants import siteconfig

    keys, flow = _registry(kind)
    module = section_module(kind)
    spec = _kind(kind)
    layout = LAYOUT_STANDARD
    if spec.has_layout:
        layout = siteconfig.detail_layout(norm, kind) or LAYOUT_STANDARD
    if not module:
        return {"hidden": [], "order": [], "seen": [], "layout": layout}
    hidden = siteconfig.detail_section_hidden(norm, module)
    order = list(flow) if spec.fixed_order else detail_parts.full_order(norm, module)
    return {
        "hidden": [k for k in keys if k in hidden],
        "order": [k for k in order if k in flow],
        "seen": list(keys),
        "layout": layout,
    }


def _layout_code(kind: str) -> str:
    return f"{_kind(kind).page_type}_detail_layout" if _kind(kind).has_layout else ""


#: коды шаблонов, которые после FB-31.7 — строки осей в `rows` (§6.3)
_TEMPLATE_CODES = frozenset({"promo_detail_style", "category_page_style", "promo_group_style"})


def page_setting_codes(kind: str) -> tuple[str, ...]:
    """Все коды настроек типа, входящие в копию (13 на стопку 18, §3 №5): реестр
    `page_settings.cabinet_settings(<тип>)` минус «Design» плюс строки `SETTING_ROWS`."""
    from apps.core import page_settings, site_schema

    spec = _kind(kind)
    out = [
        s.code
        for s in page_settings.cabinet_settings(spec.page_type)
        if s.code not in page_settings.DESIGN_SETTINGS
    ]
    out += [c for c in site_schema.SETTING_ROWS.get(spec.page_type, {}) if c not in out]
    return tuple(out)


def stored_setting_codes(kind: str) -> tuple[str, ...]:
    """Коды, которые копия хранит в `settings`: без шаблона страницы (`sections.layout`) и
    без кодов шаблонов (строки осей в `rows`)."""
    skip = {_layout_code(kind)} | _TEMPLATE_CODES
    return tuple(c for c in page_setting_codes(kind) if c not in skip)


def config_key(code: str) -> str:
    """Ключ конфига настройки (`page_settings._LAYOUT_KEYS`, иначе первый шаг `site_key`)."""
    from apps.core import page_settings, studio_pages

    setting = studio_pages.SETTINGS[code]
    if page_settings.kind_of(setting) == page_settings.KIND_LAYOUT:
        return page_settings._LAYOUT_KEYS[code]
    return setting.site_key[0]


def _shared_settings(norm: dict, kind: str) -> dict:
    return {c: _copy.deepcopy(norm.get(config_key(c))) for c in stored_setting_codes(kind)}


def _overlay_by_id(norm: dict, host: str, rows: list) -> dict:
    """Позиционный оверлей переводов хоста → `{язык: {id: {"data": …}}}` (A-9)."""
    out: dict = {}
    for lang, layer in (norm.get("i18n") or {}).items():
        over = (layer.get("page_blocks") or {}).get(host) if isinstance(layer, dict) else None
        if not isinstance(over, list):
            continue
        for i, item in enumerate(over):
            if i >= len(rows) or not rows[i].get("id") or not isinstance(item, dict):
                continue
            data = item.get("data")
            if isinstance(data, dict) and data:
                out.setdefault(lang, {})[rows[i]["id"]] = {"data": _copy.deepcopy(data)}
    return out


def _merge_i18n(base: dict, extra: dict) -> dict:
    out = _copy.deepcopy(base)
    for lang, per in extra.items():
        for bid, entry in per.items():
            out.setdefault(lang, {})[bid] = _copy.deepcopy(entry)
    return out


def shared_fingerprint(config, kind: str) -> str:
    """Отпечаток общей структуры (строки + разделы + настройки + переводы общего хоста) —
    `shared_base` первой копии (Р1-9)."""
    norm = _norm(config)
    rows = _shared_rows(norm, kind)
    return fingerprint(
        {
            "rows": rows,
            "sections": _shared_sections(norm, kind),
            "settings": _shared_settings(norm, kind),
            "i18n": _overlay_by_id(norm, shared_host(norm, kind), rows),
        }
    )


# ───────── строки редактора ↔ каноническая форма ─────────


def from_editor_rows(kind: str, items) -> tuple[list, list]:
    """Строки редактора (все якоря разделов, `detail_parts.edit_rows`) → (`rows` в
    канонической форме, `sections.order`). Единственное место, где порядок разделов
    выводится из строк (§4.2)."""
    from apps.core import detail_parts

    spec = _kind(kind)
    _keys, flow = _registry(kind)
    in_place = set(detail_sections.in_place_keys(section_module(kind))) if flow else set()
    rows, order = [], []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        if not item.get("id") and key in flow:
            if key not in order:
                order.append(key)
            axis = detail_parts.AXIS_SECTIONS.get(spec.shared, frozenset())
            row = {k: v for k, v in item.items() if k != "enabled"} if key in axis else {"key": key}
            rows.append(row)
            continue
        if not item.get("id") and key in in_place:
            continue  # FB-33 M2g: разделы «на месте» не хранятся
        rows.append(_copy.deepcopy(item))
    order += [k for k in flow if k not in order]
    if spec.fixed_order:
        order = list(flow)
    return canonical_rows(shared_host({}, kind), rows), order


# ───────── проверка копии (§5.4) ─────────


def _shape(value) -> None:
    """Форма и типы узлов, глубина ≤ `MAX_DEPTH` — без рекурсии (Р3-S8)."""
    if not isinstance(value, dict):
        raise _error("shape")
    stack = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise _error("shape")
        if isinstance(node, dict):
            for key, child in node.items():
                if not isinstance(key, str):
                    raise _error("shape")
                if isinstance(child, (dict, list)):
                    stack.append((child, depth + 1))
                elif not isinstance(child, _SCALARS):
                    raise _error("shape")
        else:
            for child in node:
                if isinstance(child, (dict, list)):
                    stack.append((child, depth + 1))
                elif not isinstance(child, _SCALARS):
                    raise _error("shape")


def _str_list(value) -> list:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise _error("sections")
    if len(set(value)) != len(value):
        raise _error("sections")
    return value


def _check_rows(kind: str, host: str, rows, order: list) -> list:
    from apps.core import detail_parts
    from apps.tenants import siteconfig

    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise _error("rows")
    if len(rows) > MAX_ROWS:
        raise _error("too_many")
    given = [r["id"] for r in rows if r.get("id")]
    if len(set(given)) != len(given):
        raise _error("rows")
    if len(given) > MAX_BLOCKS:
        raise _error("too_many")
    out = canonical_rows(host, rows)
    before = {r["id"]: r for r in rows if r.get("id")}
    after = {r["id"]: r for r in out if r.get("id")}
    # потеря — пропал блок, у блока сменились данные или нормализация дала блоку новый id
    # (блок без id); якоря, голые оси и маркер списка законно каноникализируются (Р3-A3)
    if set(before) != set(after):
        raise _error("rows")
    for bid, row in after.items():
        # нормализация законно дописывает поля по умолчанию; потеря — изменённое или
        # снятое поле, которое пришло (обрезка текста, чужое поле)
        sent = before[bid].get("data") or {}
        kept = row.get("data") or {}
        if not isinstance(sent, dict) or any(kept.get(k) != v for k, v in sent.items()):
            raise _error("rows")
        sent_key = before[bid].get("key")
        if row.get("key") != (siteconfig.cblock_type(sent_key) or sent_key):
            raise _error("rows")
        # прочие поля присланной строки (ширина, видимость, шрифт) — без подмены
        for name, value in before[bid].items():
            if name not in ("id", "key", "data") and row.get(name) != value:
                raise _error("rows")
    # строки без `id` с содержимым (вид оси, поля маркера) — те же, в том же порядке, без
    # дублей; голые якоря, оси и маркер законно сжимаются (Р3-A3)
    sent_plain = [x for x in rows if not x.get("id") and set(x) - {"key", "enabled"}]
    kept_plain = [x for x in out if not x.get("id") and set(x) - {"key"}]
    if [x.get("key") for x in sent_plain] != [x.get("key") for x in kept_plain]:
        raise _error("rows")
    for sent, kept in zip(sent_plain, kept_plain, strict=True):
        if "style" in sent and kept.get("style") != sent["style"]:
            raise _error("rows")
    pure = detail_parts.anchor_keys(host)
    anchors = [r["key"] for r in out if not r.get("id") and r.get("key") in pure]
    it = iter(order)
    if not all(k in it for k in anchors):
        raise _error("order")
    return out


def _section_view(kind: str, raw: dict, *, strict: bool, key=None) -> str:
    """21a2: явный вид раздела копии либо "" (ключа нет). Строгая проверка (запись): ключ
    не у события или мусор — отказ; мягкая (чтение) — отбрасывается, копия не «битая»;
    ревью MEDIUM-3: отброшенный ключ — предупреждение с адресом копии `key` (без значения,
    раз на копию)."""
    from apps.core import detail_parts

    if SECTION_VIEW_KEY not in raw:
        return ""
    value = detail_parts.clean_view(raw[SECTION_VIEW_KEY]) if kind in SECTION_VIEW_KINDS else ""
    if not value and strict:
        raise _error("sections")
    if not value:
        _warn_once(kind, f"{key}/{SECTION_VIEW_KEY}", "invalid section view dropped")
    return value


def _check_sections(kind: str, raw, *, strict: bool = True, key=None) -> dict:
    spec = _kind(kind)
    if not isinstance(raw, dict) or set(raw) - {SECTION_VIEW_KEY} != set(SECTION_KEYS):
        raise _error("sections")
    view = _section_view(kind, raw, strict=strict, key=key)
    keys, flow = _registry(kind)
    hidden, order, seen = (_str_list(raw.get(k)) for k in ("hidden", "order", "seen"))
    layout = raw.get("layout")
    allowed_layouts = LAYOUTS if spec.has_layout else (LAYOUT_STANDARD,)
    if layout not in allowed_layouts:
        raise _error("sections")
    if not set(seen) <= set(keys) or not set(order) | set(hidden) <= set(seen):
        raise _error("sections")
    if not set(order) <= set(flow) or set(order) != set(flow) & set(seen):
        raise _error("sections")
    if spec.fixed_order and order != [k for k in flow if k in seen]:
        raise _error("fixed_order")
    if set(hidden) & mandatory_sections(kind):
        raise _error("locked")
    out = {"hidden": list(hidden), "order": list(order), "seen": list(seen), "layout": layout}
    if view:
        out[SECTION_VIEW_KEY] = view
    return out


def _check_settings(kind: str, raw, tenant, *, strict: bool) -> dict:
    from apps.core import page_settings, studio_pages
    from apps.tenants import siteconfig

    codes = stored_setting_codes(kind)
    if not isinstance(raw, dict) or set(raw) != set(codes):
        raise _error("settings")
    out = {}
    for code in codes:
        value = raw[code]
        key = config_key(code)
        if strict and value is not None and siteconfig.normalize({key: value}).get(key) != value:
            raise _error("settings")
        setting = studio_pages.SETTINGS[code]
        probe = value.get("preset", "") if isinstance(value, dict) else value
        if strict and value is not None and tenant is not None:
            try:
                page_settings.validate(tenant, code, probe)
            except page_settings.PageSettingError as exc:
                raise _error("settings") from exc
        elif page_settings.kind_of(setting) == page_settings.KIND_BOOL and not isinstance(
            value, (bool, type(None))
        ):
            raise _error("settings")
        out[code] = _copy.deepcopy(value)
    return out


def _tr_cap(row: dict, name: str) -> int:
    from apps.core import block_i18n, hero_tiles
    from apps.tenants import siteconfig

    btype = siteconfig.cblock_type(row.get("key") or "") or row.get("key") or ""
    if name == "labels":
        return hero_tiles.LABEL_MAX
    if btype in block_i18n.TEXT_FIELDS:
        if name == "rows":
            return block_i18n._ROWS_MAX
        return siteconfig.CBLOCK_INPUT_CAPS.get(btype, {}).get(name, 200)
    return siteconfig.CBLOCK_TEXT_CAPS["body"]  # прочие блоки: потолок длинного текста


def _tr_strings(text) -> list | None:
    """Строки перевода поля: текст, словарь подписей (`labels`) или — у «Zahlen» (`rows`) —
    список пар `{value, label}` той же формы, что перевод общего хоста в `site_config.i18n`
    (`block_i18n._rows_list`; витрина накладывает его тем же `localize`). Иное — None."""
    if isinstance(text, dict):
        return list(text.values())
    if isinstance(text, list):
        if len(text) > MAX_ROWS:
            return None
        out = []
        for item in text:
            if not isinstance(item, dict) or not set(item) <= {"value", "label"}:
                return None
            out += list(item.values())
        return out
    return [text]


def _check_i18n(raw, rows: list, tenant, *, strict: bool = True) -> dict:
    from django.conf import settings as dj_settings

    from apps.tenants import siteconfig

    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict):
        raise _error("i18n")
    langs = set(getattr(tenant, "active_locales", None) or []) - {dj_settings.LANGUAGE_CODE}
    by_id = {r["id"]: r for r in rows if r.get("id")}
    out: dict = {}
    for lang, per in raw.items():
        if lang not in langs and not strict and isinstance(lang, str):
            continue  # чтение: язык, снятый с сайта позже, копию не «ломает»
        if lang not in langs or not isinstance(per, dict):
            raise _error("i18n")
        for bid, entry in per.items():
            row = by_id.get(bid)
            if row is None or not isinstance(entry, dict) or set(entry) != {"data"}:
                raise _error("i18n")
            data = entry["data"]
            if not isinstance(data, dict):
                raise _error("i18n")
            for name, text in data.items():
                if name not in (row.get("data") or {}) or not siteconfig._is_translatable_field(
                    name
                ):
                    raise _error("i18n")
                cap = _tr_cap(row, name)
                values = _tr_strings(text)
                if values is None or not all(isinstance(t, str) and len(t) <= cap for t in values):
                    raise _error("i18n")
            if data:
                out.setdefault(lang, {})[bid] = {"data": _copy.deepcopy(data)}
    return out


def _head(structure, *, system: bool) -> None:
    """Голова проверки копии — размер входа, форма и глубина, белый список ключей верхнего
    уровня (у системной записи — и маркеры `src`/`lh`). Общая для `_check` и сырого чтения
    копии обходчиками (`_raw_copy`)."""
    precheck(structure)
    try:
        _shape(structure)
    except RecursionError as exc:
        raise _error("shape") from exc
    allowed = USER_KEYS | (SYSTEM_KEYS if system else frozenset())
    if not set(structure) <= allowed or not {"rows", "sections", "settings"} <= set(structure):
        raise _error("keys")


def _check(
    r: Ref, structure, *, tenant=None, system: bool = False, strict: bool = True, config=None
) -> dict:
    _kind(r.kind)
    _head(structure, system=system)
    if system:
        if "v" in structure and structure["v"] != VERSION:
            raise _error("version")
        src = structure.get("src")
        if src is not None and src not in SOURCES:
            raise _error("keys")
        # `lh` без `src` — запись владельца или пометка рождённой вида `BORN_KINDS` (M6g1 G1,
        # G12); у прочих видов — только при `src="migrate"` (G13)
        lh_ok = _lh_allowed(r.kind, src, structure.get("lh"))
        if "lh" in structure and not lh_ok:
            raise _error("keys")
    tenant = tenant if tenant is not None else _tenant()
    sections = _check_sections(r.kind, structure["sections"], strict=strict, key=r.key)
    if config is None:
        config = getattr(tenant, "site_config", None) or {}
    host = shared_host(config, r.kind)
    rows = _check_rows(r.kind, host, structure["rows"], sections["order"])
    out = {"v": VERSION, "rows": rows, "sections": sections}
    out["settings"] = _check_settings(r.kind, structure["settings"], tenant, strict=strict)
    out["i18n"] = _check_i18n(structure.get("i18n"), rows, tenant, strict=strict)
    if system:
        for key in ("src", "lh"):
            if key in structure:
                out[key] = structure[key]
    if len(json.dumps(out, ensure_ascii=False).encode()) > STRUCTURE_MAX_BYTES:
        raise _error("too_big")
    return out


def precheck(structure) -> None:
    """Размер входа ДО разбора (`DRAFT_MAX_BYTES`): огромное тело не доходит до
    `materialize` и нормализации. Несериализуемое и слишком глубокое — `shape`."""
    try:
        size = len(json.dumps(structure, ensure_ascii=False).encode())
    except (TypeError, ValueError, RecursionError) as exc:
        raise _error("shape") from exc
    if size > DRAFT_MAX_BYTES:
        raise _error("too_big")


def validate(r: Ref, structure, *, tenant=None, config=None) -> dict:
    """Проверка пользовательской копии (§5.4): форма, глубина, белый список ключей, строки
    под ключом общего хоста (потеря — отказ), разделы, настройки, переводы, размер по
    нормализованному. Возвращает то, что будет записано. Чистая (без записи)."""
    return _check(r, structure, tenant=tenant, config=config)


def materialize(kind: str, structure: dict) -> dict:
    """Решение 25: записываемая копия знает все разделы реестра — новые необязательные
    скрыты (и стоят в `order` по реестру), обязательные видны; разделы, убранные из реестра,
    снимаются. Остальное не трогается."""
    if not isinstance(structure, dict) or not isinstance(structure.get("sections"), dict):
        return structure
    keys, flow = _registry(kind)
    raw = structure["sections"]
    lists = [raw.get(k) for k in ("hidden", "order", "seen")]
    if not all(isinstance(x, list) and all(isinstance(v, str) for v in x) for x in lists):
        return structure  # мусор — как есть: откажет проверка (не 500)
    seen = raw["seen"]
    gone = {k for k in seen if isinstance(k, str) and k not in keys}
    out = dict(structure)
    sec = {
        **raw,  # лишние ключи остаются — их отклонит проверка
        "hidden": [k for k in raw.get("hidden") or [] if k not in gone],
        "order": [k for k in raw.get("order") or [] if k not in gone],
        "seen": [k for k in seen if k not in gone],
        "layout": raw.get("layout"),
    }
    must = mandatory_sections(kind)
    for key in keys:
        if key in sec["seen"]:
            continue
        sec["seen"].append(key)
        if key in flow and key not in sec["order"]:
            _insert_by_registry(sec["order"], key, flow)
        if key not in must and key not in sec["hidden"]:
            sec["hidden"].append(key)
    out["sections"] = sec
    return out


def _insert_by_registry(order: list, key: str, registry) -> None:
    """После ближайшего предыдущего раздела реестра, который в `order` есть; иначе в конец."""
    reg = list(registry)
    prev = [k for k in reg[: reg.index(key)] if k in order]
    if prev:
        order.insert(order.index(prev[-1]) + 1, key)
    else:
        order.append(key)


# ───────── права (§5.2 №1, §8.5) ─────────


def require(user, r) -> None:
    """Оба права: `website.edit` и право формы объекта из `KINDS`. `user is None`, вид без
    маршрута права, неизвестный вид — `SchemaError("rights")`."""
    from apps.core import view_perms

    spec = KINDS.get(getattr(r, "kind", None)) if r is not None else None
    if user is None or spec is None or not spec.edit_route:
        raise _error("rights")
    if not view_perms.allowed(user, "site-schema", "POST"):
        raise _error("rights")
    if not view_perms.allowed(user, spec.edit_route, "POST"):
        raise _error("rights")


def may_view(user, kind: str) -> bool:
    """Право видеть имена объектов вида (маршрут списка, решение 11)."""
    from apps.core import view_perms

    spec = KINDS.get(kind)
    if user is None or spec is None or not spec.list_route:
        return False
    return view_perms.allowed(user, spec.list_route, "GET")


# ───────── запись (§5.2) ─────────


def _check_group_key(key) -> str:
    """Точный ключ группы: NFC, без управляющих символов, 1…64, без обрезки (§8.5)."""
    if not isinstance(key, str) or not key.strip() or not 1 <= len(key) <= GROUP_KEY_MAX:
        raise _error("gone")
    if unicodedata.normalize("NFC", key) != key:
        raise _error("gone")
    if any(unicodedata.category(ch)[0] == "C" for ch in key):
        raise _error("gone")
    return key


def _lock_tenant(*, migrate: bool = False, tenant=None):
    from apps.tenants.models import Tenant

    tenant = tenant if tenant is not None else _tenant()
    pk = getattr(tenant, "pk", None)
    if pk is None:
        raise _error("gone")
    if migrate:
        from apps.core import config_migration

        return config_migration.lock(Tenant, pk)
    return Tenant.objects.select_for_update().get(pk=pk)


def _rows_of(kind: str, *, trash: bool = False):
    """Менеджер строк вида: живые; `trash` (перенос, `TRASH_CALLERS`) — у `TRASH_KINDS`
    вместе с корзиной."""
    model = model_of(kind)
    return model.all_objects if trash and kind in TRASH_KINDS else model.objects


def _lock_object(r: Ref, *, create: bool = False, skip_locked: bool = False, trash: bool = False):
    """Строка объекта под блокировкой `FOR NO KEY UPDATE` (Р3-D5); вызывается только после
    `_lock_tenant` (порядок Tenant → объект). Группа: строка создаётся только при `create`.
    `skip_locked` — команды деплоя (`patch_system`): занятая строка — None, как исчезнувшая
    (отличает их вызывающий). `trash` — перенос: товары и акции и из корзины (`_rows_of`)."""
    from django.db import IntegrityError, transaction

    model = model_of(r.kind)
    if r.kind != "promo_group":
        try:
            pk = r.key if isinstance(r.key, uuid.UUID) else uuid.UUID(str(r.key))
        except (TypeError, ValueError, AttributeError) as exc:
            raise _error("gone") from exc
        return (
            _rows_of(r.kind, trash=trash)
            .select_for_update(no_key=True, skip_locked=skip_locked)
            .filter(pk=pk)
            .first()
        )
    row = (
        model.objects.select_for_update(no_key=True, skip_locked=skip_locked)
        .filter(key=r.key)
        .first()
    )
    if row is not None or not create:
        return row
    from apps.tenants import siteconfig

    key = _check_group_key(r.key)
    if key not in {k for k, _l in live_groups()}:
        raise _error("gone")
    try:
        with transaction.atomic():
            model.objects.create(key=key, host=siteconfig.promo_group_host(key), structure={})
    except IntegrityError:
        pass  # гонка: строку создал соседний запрос — берём её
    return model.objects.select_for_update(no_key=True).filter(key=key).first()


def _system_text(r: Ref, obj, tenant) -> bool:
    """M6d1 R11: страница с системным слагом (`text_system_slugs`: «Über uns», «Versand» при
    заказах) — не объект вида `text`; запись копии на неё (перенос, сидер, клон, веб) —
    отказ `gone`, как у исчезнувшего объекта. Проверка — под блокировкой сайта `tenant`."""
    return r.kind == "text" and getattr(obj, "slug", None) in text_system_slugs(tenant)


def live_groups() -> list:
    """Живые группы акций схемы соединения `(ключ, подпись)` — строго: сбой БД наверх, а не
    «групп нет» (ревью O2 №1: перенос и сидер помечают по ним группы; пустой список молча
    оставил бы их непомеченными). Единственный вход — для ядра, переноса и сидера."""
    from apps.core import site_schema

    return site_schema._live_promo_groups()


def _bump_on_commit(schema: str) -> None:
    from django.db import transaction

    if schema:
        transaction.on_commit(lambda: _bump(schema))


def _bump(schema: str) -> None:
    """Сброс кэша витрины ПОСЛЕ коммита: копия уже записана — сбой кэша не превращает
    успешную запись в ошибку запроса (M6c2b, отложенное 18b2), а виден в журнале."""
    from apps.core.pagecache import bump_storefront_cache

    try:
        ok = bump_storefront_cache(schema)
    except Exception:  # noqa: BLE001 — запись состоялась; кэш догонит срок жизни
        logger.exception("object_structure: storefront cache not bumped (%s)", schema)
        return
    if ok is False:  # сбой кэша без исключения (`bump_storefront_cache` fail-open)
        logger.warning("object_structure: storefront cache not bumped (%s)", schema)


#: потолок ожидания блокировки веб-писателем (ревью M6c2b db-4): строка `Tenant` уже
#: держится, объект или баннер заняты — отказ, а не зависший запрос (у деплоя —
#: `config_migration.LOCK_TIMEOUT`)
WEB_LOCK_TIMEOUT = "3s"


def web_lock_timeout() -> None:
    """`SET LOCAL lock_timeout` веб-записи (до первой блокировки, внутри транзакции); занято
    дольше — `OperationalError` с SQLSTATE 55P03 (`config_migration.is_lock_timeout`)."""
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute(f"SET LOCAL lock_timeout = '{WEB_LOCK_TIMEOUT}'")


def _store(r: Ref, value: dict, *, touch: bool) -> int:
    from django.utils import timezone

    model = model_of(r.kind)
    field_name = "key" if r.kind == "promo_group" else "pk"
    fields = {"structure": value}
    if touch:
        fields["updated_at"] = timezone.now()
    return model._base_manager.filter(**{field_name: r.key}).update(**fields)


def write(
    r: Ref, structure, *, user, base, shared_base=None, force: bool = False, tenant=None
) -> dict:
    """Пользовательский вход: права → проверка → блокировки Tenant → объект → сверки под
    блокировкой → `QuerySet.update` (§5.2). `structure=None` — сброс в `{"v": 1}`. `force`
    снимает только конфликт отпечатка, не права и не проверку (S-2). `tenant` — сайт запроса
    (по умолчанию — сайт соединения)."""
    from django.db import transaction

    _kind(getattr(r, "kind", None))
    require(user, r)
    if structure is not None:
        precheck(structure)
        # ранний отказ — до блокировок
        validate(r, materialize(r.kind, structure), tenant=tenant)
    value = None
    with transaction.atomic():
        web_lock_timeout()
        locked = _lock_tenant(tenant=tenant)
        # M6c2b-2: тип страницы — ещё раз по сайту под блокировкой (модуль выключили между
        # разбором кода и записью); отказ — как у `ref_for_code` на неактивном типе
        if not _type_active(KINDS[r.kind].page_type, locked):
            raise _error("page")
        if structure is not None:
            # ещё раз — по сайту под блокировкой (языки, общий хост, настройки), security LOW 6
            value = validate(
                r, materialize(r.kind, structure), tenant=locked, config=locked.site_config
            )
        obj = _lock_object(r, create=True)
        if obj is None or _system_text(r, obj, locked):
            raise _error("gone")
        current = obj.structure
        if isinstance(current, dict) and "v" in current and current.get("v") != VERSION:
            raise _error("version")
        if not force and base != fingerprint(current):
            raise _conflict()
        if (
            value is not None
            and shared_base is not None
            and not force
            and _state_value(current) != STATE_OWN
            and shared_base != shared_fingerprint(locked.site_config or {}, r.kind)
        ):
            raise _conflict()
        final = {"v": VERSION} if value is None else value  # пользователь снимает src и lh
        lh = _user_lh(locked.site_config, r, obj)
        if lh:
            # M6g1 G1: выбор владельца (сброс, своя копия) перенос не отменяет — `lh` ставит
            # сервер (пользователь его не присылает)
            final = {**final, "lh": lh}
        _store(r, final, touch=True)
        _bump_on_commit(locked.schema_name)
    return final


def _user_lh(config, r: Ref, obj) -> str:
    """M6g1 G1: `lh` старых данных страницы вида `BORN_KINDS` на момент пользовательской
    записи (формула переноса `structure_migration.legacy_hash`); "" — не тот вид или старых
    данных нет (тогда позже записанные блоки забирает перенос, E1)."""
    if r.kind not in BORN_KINDS:
        return ""
    from apps.core import structure_migration

    try:
        lh = structure_migration.legacy_hash(config, r, obj)
    except (AttributeError, TypeError, ValueError, KeyError) as exc:
        logger.warning("own structure: legacy hash failed %s kind=%s", type(exc).__name__, r.kind)
        return ""
    return "" if lh == structure_migration.EMPTY_LH else lh


def write_system(r: Ref, structure, *, caller, src=None, base=None, lh=None) -> dict:
    """Системный вход, целая запись значения: только `SYSTEM_CALLERS` (вне веба). Те же
    проверка и блокировки, без прав; `updated_at` не трогает; кэш — кроме переноса.

    `base` — отпечаток значения поля, по которому вызывающий строил кандидата: под
    блокировкой значение обязано быть тем же (иначе `DraftConflict` — пользователь успел
    сохранить свою копию). У `BASE_REQUIRED` он обязателен; без него (клон) запись не идёт
    поверх «своей» копии. `lh` — только «наследует» переноса (`caller="migrate"`,
    `structure=None`, без `src`) у вида `BORN_KINDS`: пометка рождённой страницы с `lh` её
    старых данных `{"v": 1, "lh": …}` — та же форма, что запись владельца (M6g1 G3, G12, G13)."""
    from django.db import transaction

    if caller not in SYSTEM_CALLERS:
        raise _error("caller")
    _kind(getattr(r, "kind", None))
    if base is None and caller in BASE_REQUIRED:
        raise _error("base")
    if src is not None and src not in SOURCES:
        raise _error("keys")
    if lh is not None and (
        caller != "migrate"
        or structure is not None
        or src is not None
        or r.kind not in BORN_KINDS
        or not isinstance(lh, str)
    ):
        raise _error("keys")
    if structure is None:
        value = {"v": VERSION, **({"src": src} if src else {})}
        if lh is not None:
            value["lh"] = lh
    else:
        payload = dict(structure) if isinstance(structure, dict) else structure
        if isinstance(payload, dict) and caller == "clone":
            payload.pop("src", None)  # клон и вставка маркеры срезают (D-5)
            payload.pop("lh", None)
        if isinstance(payload, dict) and src is not None:
            payload["src"] = src
        value = _check(r, materialize(r.kind, payload), system=True)
    with transaction.atomic():
        locked = _lock_tenant(migrate=caller in LOCK_TIMEOUT_CALLERS)
        obj = _lock_object(r, create=True, trash=caller in TRASH_CALLERS)
        if obj is None or _system_text(r, obj, locked):
            raise _error("gone")
        if base is not None and base != fingerprint(obj.structure):
            raise _conflict()
        if base is None and _state_value(obj.structure) == STATE_OWN:
            raise _conflict()
        _store(r, value, touch=False)
        if caller != "migrate":
            _bump_on_commit(locked.schema_name)
    return value


def _sub(new, old) -> bool:
    """`new` — сужение `old` по структуре: у словаря — только прежние ключи с суженными
    значениями, у списка — только прежние элементы, скаляр — тот же."""
    if isinstance(new, dict):
        return isinstance(old, dict) and all(k in old and _sub(v, old[k]) for k, v in new.items())
    if isinstance(new, list):
        return isinstance(old, list) and all(any(_sub(x, y) for y in old) for x in new)
    return new == old


def _narrows(old: dict, new: dict) -> bool:
    """§5.2a №4: только сужение — блоков, текстов и переводов не прибавилось (данные блока
    сравниваются по структуре: текст другого поля — не сужение), разделы и настройки те же."""
    old_blocks = {r["id"]: r for r in old.get("rows", []) if r.get("id")}
    new_blocks = {r["id"]: r for r in new.get("rows", []) if r.get("id")}
    if not set(new_blocks) <= set(old_blocks):
        return False
    for bid, row in new_blocks.items():
        if row.get("key") != old_blocks[bid].get("key"):
            return False
        if not _sub(row.get("data") or {}, old_blocks[bid].get("data") or {}):
            return False
    plain = lambda rows: [  # noqa: E731
        json.dumps(r, sort_keys=True) for r in rows if not r.get("id")
    ]
    if not set(plain(new.get("rows", []))) <= set(plain(old.get("rows", []))):
        return False
    if new.get("sections") != old.get("sections") or new.get("settings") != old.get("settings"):
        return False
    return _sub(new.get("i18n") or {}, old.get("i18n") or {})


class Patched(NamedTuple):
    """Итог `patch_system`: записано; пропущено (битая копия, сбой `transform` или результат,
    не прошедший проверку); не обработано (`remaining`: потолок вызывающего из веба, у команд
    деплоя — строки, занятые соседней транзакцией, и пачка целиком, если строка `Tenant`
    занята дольше `lock_timeout`); исчезло (`gone`: объект удалён, мягко удалён или копия к
    блокировке перестала быть «своей» — блокируются только живые, §5.2 №3; не пишется и
    битой копией не считается). `written` — адреса записанных копий, `skipped_refs` —
    пропущенных (по порядку вызова; поля с умолчанием — старые вызывающие не ломаются)."""

    done: int
    skipped: int
    remaining: list
    gone: int = 0
    written: tuple = ()
    skipped_refs: tuple = ()


#: сколько адресов пропущенных копий печатают команды деплоя
REFS_SHOWN_MAX = 20


def describe_refs(refs, limit: int = REFS_SHOWN_MAX) -> str:
    """`вид:ключ` через запятую, не больше `limit`, затем «и ещё N» — вывод команд деплоя
    (адрес копии, без её содержимого)."""
    keys = [f"{r.kind}:{r.key}" for r in refs]
    rest = len(keys) - limit
    return ", ".join(keys[:limit]) + (f" и ещё {rest}" if rest > 0 else "")


def _soft(r: Ref, value: dict, *, tenant, config) -> dict:
    """Мягкое чтение копии — то же, что у `page()`: разделы, убранные из реестра, сняты,
    новые — скрыты; перевод на снятый с сайта язык отброшен; маркеры `src`/`lh` — как были."""
    body = {k: v for k, v in value.items() if k not in SYSTEM_KEYS}
    out = _check(r, materialize(r.kind, body), strict=False, tenant=tenant, config=config)
    for key in ("src", "lh"):
        if key in value:
            out[key] = value[key]
    return out


def _raw_copy(value) -> dict:
    """M6c2a: сырое чтение копии для чисток — голова проверки (`_head`) и строки — словари,
    без нормализации строк: то, что снимают обходчики (блок «Suche», служебный `scope`,
    старый ключ баннера), остаётся на месте, иначе копия читалась бы «битой» именно тогда,
    когда её надо чистить. Результат `transform` проверяет писатель (`_check`)."""
    _head(value, system=True)
    rows = value["rows"]
    if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
        raise _error("rows")
    if not isinstance(value["sections"], dict) or not isinstance(value["settings"], dict):
        raise _error("sections")
    if not isinstance(value.get("i18n") or {}, dict):
        raise _error("i18n")
    return _copy.deepcopy(value)


#: служебные ключи обходчиков формата блоков (§6.2 Б), которые нормализация читателя
#: срезает: строка блока «Suche» и ключи данных блока (`WALKER_DATA`: охват «Den ganzen
#: Typ», старый виджет баннера). Проход любого обходчика снимает их все — копия с грязью
#: двух обходчиков сходится за один проход (ревью M6c2a)
WALKER_ROWS = frozenset({"site_search"})
#: литерал `hero_widget` здесь, а не ссылка на константу команды — ядро не импортирует
#: модуль команды, место видно сторожу M2c (решение владельца, M6c2a)
WALKER_DATA = frozenset({"scope", "hero_widget"})


def _scrub(host: str, rows):
    """Строки копии без служебных ключей обходчиков — ровно того из `WALKER_ROWS` /
    `WALKER_DATA`, что срезает каноническая форма (`canonical_rows`). Чужая грязь остаётся:
    её отклонит проверка писателя (копия — `skipped`, а не тихая чистка)."""
    from apps.tenants import siteconfig

    if not isinstance(rows, list):
        return rows
    canon = canonical_rows(host, rows)
    by_id = {x["id"]: x for x in canon if x.get("id")}
    plain = {x.get("key") for x in canon if not x.get("id")}
    out = []
    for row in rows:
        if not isinstance(row, dict):
            out.append(row)
            continue
        bid = row.get("id")
        btype = siteconfig.cblock_type(row.get("key")) or row.get("key")
        if btype in WALKER_ROWS and (bid not in by_id if bid else row.get("key") not in plain):
            continue
        data = row.get("data")
        if bid in by_id and isinstance(data, dict):
            kept = by_id[bid].get("data") or {}
            drop = {k for k in WALKER_DATA if k in data and k not in kept}
            if drop:
                row = {**row, "data": {k: v for k, v in data.items() if k not in drop}}
        out.append(row)
    return out


def _lh_allowed(kind: str, src, lh) -> bool:
    """Правило маркера `lh` системной записи: строка при `src="migrate"`; без `src` — только у
    `BORN_KINDS` (запись владельца G1, пометка рождённой G12; M6g1 G13)."""
    if not isinstance(lh, str):
        return False
    return src == "migrate" or (src is None and kind in BORN_KINDS)


def _markers(value: dict, kind: str) -> dict:
    """Маркеры `src`/`lh` копии в допустимой форме — правило системной записи (`_check`):
    `src` из `SOURCES`, `lh` — `_lh_allowed`; иное снимается."""
    src = value.get("src")
    if src is not None and (not isinstance(src, str) or src not in SOURCES):
        return {}
    out = {"src": src} if src is not None else {}
    if _lh_allowed(kind, src, value.get("lh")):
        out["lh"] = value["lh"]
    return out


def _canon(r: Ref, value: dict, config) -> dict:
    """Сторона «было» для проверки сужения — тем же путём, что записываемое значение:
    строки без служебных ключей обходчиков в канонической форме, разделы — с разделами,
    которые реестр добавил после записи копии (`materialize` — явно разрешённое
    расширение, решение 25); настройки и переводы — как есть (проверка их только сужает)."""
    host = shared_host(config, r.kind)
    sections = materialize(r.kind, {"sections": value["sections"]})["sections"]
    return {
        "rows": canonical_rows(host, _scrub(host, value["rows"])),
        "sections": _soft_view(r, sections),
        "settings": value["settings"],
        "i18n": value.get("i18n") or {},
    }


def _soft_view(r: Ref, sections):
    """21a2 (ревью HIGH-2): ключ вида раздела — в той же мягкой форме, что `_check(strict=
    False)`: мусор и ключ не у события сняты (иначе битый ключ выглядел бы расширением и
    откатывал пачку обходчика)."""
    if not isinstance(sections, dict) or SECTION_VIEW_KEY not in sections:
        return sections
    view = _section_view(r.kind, sections, strict=False, key=r.key)
    out = {k: v for k, v in sections.items() if k != SECTION_VIEW_KEY}
    if view:
        out[SECTION_VIEW_KEY] = view
    return out


def _data_errors() -> tuple:
    from django.core.exceptions import ValidationError

    return (ValueError, ValidationError)  # SchemaError — подкласс ValueError


def _skip(caller: str, r: Ref, exc: Exception, *, bug: bool) -> None:
    """Журнал пропуска копии: вызывающий и адрес копии; у ошибки данных — код отказа (текст
    `SchemaError` — код; у прочих — имя типа: текст исключения может нести содержимое копии),
    у ошибки кода — стек (`logger.exception`)."""
    from apps.core.site_schema import SchemaError

    if bug:
        logger.exception(
            "object_structure: patch %s skipped %s:%s — error in code", caller, r.kind, r.key
        )
        return
    code = str(exc) if isinstance(exc, SchemaError) else type(exc).__name__
    logger.warning("object_structure: patch %s skipped %s:%s (%s)", caller, r.kind, r.key, code)


def patch_system(refs, transform, *, caller, with_ref: bool = False) -> Patched:
    """Узкий системный вход обходчиков (§5.2a): перечитать копию под блокировкой (сырой, с
    проверкой формы — `_raw_copy`); `transform(copy) -> copy | None` (`with_ref` —
    `transform(copy, ref)`: вызывающий копит своё по адресу и применяет только за
    `written`); результат — «только сужение» и обычная проверка писателя.

    Перед проверкой результат теряет служебные ключи обходчиков (`_scrub`): пишется то, что
    оставляет нормализация читателя, — копия с грязью двух обходчиков чистится за проход.
    «Только сужение» проверяется дважды: по результату `transform` (сырое к сырому) и по
    записываемому значению против той же канонизации старой копии (`_canon`); разделы,
    добавленные реестром (`materialize`), — разрешённое расширение. Нарушение — ошибка кода
    вызывающего: `SchemaError("widen")`, вызов откатывается (у команд деплоя — текущая
    пачка; прежние пачки записаны).

    Битая копия, ошибка данных в `transform` и результат, не прошедший проверку, — `skipped`
    на копию (`logger.warning` с адресом и кодом); ошибка кода на копии — тоже `skipped`, но
    `logger.exception` со стеком. Удалённый, мягко удалённый объект и копия, переставшая
    быть «своей», — `gone`. Ошибка блокировки строки объекта (кроме битого ключа) — не
    `gone`: исключение вызывающему.

    Вызывающий из веба правит не больше `PATCH_WEB_MAX` объектов за вызов одной транзакцией:
    необработанные — в `remaining` (мёртвая ссылка в копии безвредна). Команды деплоя —
    пачками по `MIGRATE_BATCH` (≤ 0 — `ValueError`), транзакция на пачку, `Tenant` — под
    `lock_timeout` (занят — пачка целиком в `remaining`), строки объектов — `SKIP LOCKED`:
    занятые — в `remaining` (повтор команды). Маркеры `src`/`lh` — только допустимые
    (`_markers`), `updated_at` не трогает; кэш — сброс на транзакцию с записью."""
    if caller not in PATCH_CALLERS:
        raise _error("caller")
    web = PATCH_CALLERS[caller]
    if not web and MIGRATE_BATCH <= 0:
        raise ValueError("MIGRATE_BATCH must be positive")
    items = [refs] if isinstance(refs, Ref) else list(refs or ())
    remaining: list = []
    if web and len(items) > PATCH_WEB_MAX:
        items, remaining = items[:PATCH_WEB_MAX], items[PATCH_WEB_MAX:]
        logger.warning(
            "object_structure: patch %s capped in %s: %d left",
            caller,
            _schema(),
            len(remaining),
        )
    if not items:
        return Patched(0, 0, remaining, 0)
    size = len(items) if web else MIGRATE_BATCH
    total = [0, 0, 0]  # done, skipped, gone
    busy: list = []
    written: list = []
    skipped_refs: list = []
    for start in range(0, len(items), size):
        got = _patch_batch(
            items[start : start + size], transform, caller, deploy=not web, with_ref=with_ref
        )
        for i in range(3):
            total[i] += got[i]
        busy += got[3]
        written += got[4]
        skipped_refs += got[5]
    if busy:
        logger.warning(
            "object_structure: patch %s in %s: %d busy left", caller, _schema(), len(busy)
        )
    return Patched(
        total[0], total[1], busy + remaining, total[2], tuple(written), tuple(skipped_refs)
    )


def _patch_batch(batch: list, transform, caller: str, *, deploy: bool, with_ref: bool) -> tuple:
    """Одна транзакция `patch_system`: Tenant → объекты пачки. Строка `Tenant` команды деплоя
    занята дольше `lock_timeout` — пачка целиком в `busy`, не исключение.
    → (done, skipped, gone, busy, written, skipped_refs)."""
    from django.db import OperationalError, transaction

    from apps.core import config_migration

    try:
        with transaction.atomic():
            return _patch_locked(batch, transform, caller, deploy=deploy, with_ref=with_ref)
    except OperationalError as exc:
        if not deploy or not config_migration.is_lock_timeout(exc):
            raise
        logger.warning(
            "object_structure: patch %s in %s: site busy, %d left", caller, _schema(), len(batch)
        )
        return 0, 0, 0, list(batch), [], []


def _patch_locked(batch: list, transform, caller: str, *, deploy: bool, with_ref: bool) -> tuple:
    """Тело транзакции `_patch_batch` (Tenant уже не взят: берётся здесь первым)."""
    from django.db import DatabaseError

    from apps.core.site_schema import SchemaError

    data_errors = _data_errors()
    gone = 0
    written: list = []
    skipped: list = []
    missing: list = []
    # деплой — под `lock_timeout` (как перенос): занятый сайт не вешает `deploy.sh`; веб —
    # под своим потолком (ревью M6c2b db-4)
    if not deploy:
        web_lock_timeout()
    locked = _lock_tenant(migrate=deploy)
    config = locked.site_config or {}
    for r in batch:
        try:
            obj = _lock_object(r, skip_locked=deploy)
        except SchemaError as exc:
            if str(exc) != "gone":
                raise
            gone += 1  # битый ключ ссылки — объекта нет
            continue
        if obj is None:
            missing.append(r)
            continue
        if _state_value(obj.structure) != STATE_OWN:
            gone += 1  # копию сбросили между обходом и блокировкой
            continue
        try:
            old = _raw_copy(obj.structure)
            work = _copy.deepcopy(old)
            new = transform(work, r) if with_ref else transform(work)
        except data_errors as exc:
            _skip(caller, r, exc, bug=False)
            skipped.append(r)
            continue
        except DatabaseError:
            raise
        except Exception as exc:  # noqa: BLE001 — ошибка кода на копии: стек в журнал
            _skip(caller, r, exc, bug=True)
            skipped.append(r)
            continue
        if new is None:
            continue
        try:
            narrow = isinstance(new, dict) and _narrows(old, new)
        except (TypeError, KeyError, AttributeError):
            narrow = False
        if not narrow:
            raise _error("widen")
        try:
            body = {k: v for k, v in new.items() if k not in SYSTEM_KEYS}
            body["rows"] = _scrub(shared_host(config, r.kind), body.get("rows"))
            value = _check(
                r,
                materialize(r.kind, {**body, **_markers(old, r.kind)}),
                system=True,
                strict=False,
                tenant=locked,
                config=config,
            )
            base = _canon(r, old, config)
        except data_errors as exc:
            _skip(caller, r, exc, bug=False)
            skipped.append(r)
            continue
        except DatabaseError:
            raise
        except Exception as exc:  # noqa: BLE001 — ошибка кода на копии: стек в журнал
            _skip(caller, r, exc, bug=True)
            skipped.append(r)
            continue
        if not _narrows(base, value):
            raise _error("widen")
        if value != obj.structure:
            _store(r, value, touch=False)
            written.append(r)
            _note_dropped_view(caller, r, new, value)
    busy: list = []
    if missing:
        alive = _alive(missing) if deploy else set()
        busy = [r for r in missing if r in alive]
        gone += len(missing) - len(busy)
    if written:
        _bump_on_commit(locked.schema_name)
    return len(written), len(skipped), gone, busy, written, skipped


def _note_dropped_view(caller: str, r: Ref, new, value: dict) -> None:
    """21a2 (ревью LOW-1): ключ вида раздела, вычищенный при записи обходчиком (мусор или не
    у события), — отдельное предупреждение с `caller` и адресом копии, без значения и без
    дедупа предупреждений чтения (`_WARNED`): запись меняет данные, след нужен каждый раз."""
    sections = new.get("sections") if isinstance(new, dict) else None
    if not isinstance(sections, dict) or SECTION_VIEW_KEY not in sections:
        return
    if SECTION_VIEW_KEY in (value.get("sections") or {}):
        return
    logger.warning(
        "object_structure: patch %s %s:%s — invalid %s dropped on write",
        caller,
        r.kind,
        r.key,
        SECTION_VIEW_KEY,
    )


def _alive(refs) -> set:
    """Живые (не удалены и не мягко удалены) среди `refs` — без блокировки, один запрос на
    вид пачки. Ключ, который база не принимает, — не живой."""
    from django.core.exceptions import ValidationError

    by_kind: dict = {}
    for r in refs:
        by_kind.setdefault(r.kind, []).append(r)
    out: set = set()
    for kind, rs in by_kind.items():
        field_name = "key" if kind == "promo_group" else "pk"
        keys: dict = {}
        for r in rs:
            try:
                key = r.key if kind == "promo_group" else uuid.UUID(str(r.key))
            except (TypeError, ValueError, AttributeError):
                continue
            keys[key] = r
        try:
            found = list(
                model_of(kind)
                .objects.filter(**{f"{field_name}__in": list(keys)})
                .values_list(field_name, flat=True)
            )
        except (ValidationError, ValueError, TypeError):
            continue
        out |= {keys[k] for k in found if k in keys}
    return out


def mark_inherit_batch(kind: str, pks, *, config_hash: str) -> list:
    """Перенос (§8.1 №1): объекты `{}` из `pks` → «наследует от переноса»
    (`{"v": 1, "src": "migrate", "lh": …}`), пачками ≤ `MIGRATE_BATCH`, занятые строки
    пропускаются (`skip_locked`), под блокировкой конфига. Возвращает помеченные pk."""
    from django.db import transaction

    model = model_of(kind)
    keys = list(dict.fromkeys(pks or ()))
    value = {"v": VERSION, "src": "migrate", "lh": str(config_hash)}
    done: list = []
    for start in range(0, len(keys), MIGRATE_BATCH):
        batch = keys[start : start + MIGRATE_BATCH]
        with transaction.atomic():
            _lock_tenant(migrate=True)
            got = list(
                _rows_of(kind, trash=True)
                .select_for_update(no_key=True, skip_locked=True)
                .filter(pk__in=batch, structure={})
                .values_list("pk", flat=True)
            )
            if got:
                model._base_manager.filter(pk__in=got).update(structure=value)
            done += got
    return done


def unmark_batch(kind: str, pks) -> int:
    """`--undo` переноса: «наследует от переноса» без правок → снова `{}`."""
    from django.db import transaction

    model = model_of(kind)
    keys = list(dict.fromkeys(pks or ()))
    done = 0
    for start in range(0, len(keys), MIGRATE_BATCH):
        batch = keys[start : start + MIGRATE_BATCH]
        with transaction.atomic():
            _lock_tenant(migrate=True)
            rows = list(
                _rows_of(kind, trash=True)
                .select_for_update(no_key=True, skip_locked=True)
                .filter(pk__in=batch, structure__src="migrate")
                .exclude(structure__has_key="rows")
                .values_list("pk", flat=True)
            )
            if rows:
                done += model._base_manager.filter(pk__in=rows).update(structure={})
    return done


# ───────── копия-кандидат (§7.1) ─────────


def _legacy_object_rows(norm: dict, r: Ref, obj, shared: list) -> tuple[list, list, dict]:
    """Строки объекта `{}` по сегодняшнему правилу показа: у раздела сначала общие блоки,
    потом свои (`detail_parts.flow`); `blocks_first` — местом своих. → (строки, свои id,
    переводы своего хоста по новым id)."""
    from apps.core import detail_parts

    host = legacy_host(r, obj)
    raw_own = (norm.get("page_blocks") or {}).get(host) or []
    own_rows = [dict(x) for x in raw_own if isinstance(x, dict)]
    shared_ids = {x["id"] for x in shared if x.get("id")}
    tr_own = _overlay_by_id(norm, host, own_rows)
    renamed = {}
    issued = shared_ids | {x["id"] for x in own_rows if x.get("id")}
    seen: dict[str, int] = {}
    for row in own_rows:
        if row.get("id") in shared_ids:  # Л9: коллизия id своего и общего блока
            # стабильный id от исходного (ревью 23o3): экран A и черновик первой правки читают
            # кандидат по отдельности — случайный id давал разные строки и промах операции.
            # Порядковый номер коллизии (круг 2): два своих с одним id — разные id
            old_id = row["id"]
            n = seen.get(old_id, 0)
            while True:
                seed = f"{host}\x00{old_id}" + (f"\x00{n}" if n else "")
                digest = hashlib.sha1(seed.encode(), usedforsecurity=False).hexdigest()
                new_id = f"own-{digest[:10]}"
                if new_id not in issued:
                    break
                n += 1
            seen[old_id] = n + 1
            issued.add(new_id)
            renamed.setdefault(old_id, new_id)
            row["id"] = new_id
    for lang in tr_own:
        tr_own[lang] = {renamed.get(k, k): v for k, v in tr_own[lang].items()}
    own_ids = [x["id"] for x in own_rows if x.get("id")]
    spec = KINDS[r.kind]
    # M6b1b: строки осей своего хоста (вид «Angebot» акции после шага FB-31.7 из её кода
    # шаблона) сильнее общих того же ключа — как `promo_parts.detail_parts` поверх хоста.
    # Только оси (`AXIS_SECTIONS`): голые якоря разделов своего хоста — места своих блоков,
    # в общие строки они не переходят (иначе общий блок встаёт после чужого якоря)
    axis_keys = detail_parts.AXIS_SECTIONS.get(spec.shared, frozenset())
    shared = _with_own_axes(
        shared, [x for x in own_rows if not x.get("id") and x.get("key") in axis_keys]
    )
    keys, flow = _registry(r.kind)
    order = (
        list(flow)
        if spec.fixed_order or not flow
        else effective_full_order(norm, section_module(r.kind), obj)
    )
    # находка M6b3: свой порядок разделов без своих блоков — якоря общих строк встают по
    # порядку объекта (иначе копия не проходит проверку порядка и перенос её пропускает)
    if not own_ids and (
        spec.fixed_order
        or not flow
        or order == detail_parts.full_order(norm, section_module(r.kind))
    ):
        return shared, [], {}
    sa = detail_parts.anchors(shared, spec.shared, order) if flow else {"placed": False}
    oa = detail_parts.anchors(own_rows, host, order) if flow else {"placed": False}
    if not sa["placed"] and not oa["placed"]:
        # M6b1b: «свои блоки впереди» (R3) — у любого вида: тег `object_blocks` рисует их
        # частью `before` прямо над общими блоками хвоста
        first = blocks_first(obj, r.kind)
        own_blocks_ = [x for x in own_rows if x.get("id")]
        return (own_blocks_ + shared if first else shared + own_blocks_), own_ids, tr_own
    by_id = {x["id"]: x for x in shared + own_rows if x.get("id")}
    extra = [x for x in shared if not x.get("id") and x.get("key") not in flow]

    def part(a, name, key=None):
        if not a.get("placed"):
            return []
        ids = a[name] if key is None else a["after"].get(key, [])
        return [by_id[i] for i in ids if i in by_id]

    tail_shared = [x for x in shared if x.get("id")] if not sa["placed"] else part(sa, "tail")
    tail_own = [x for x in own_rows if x.get("id")] if not oa["placed"] else part(oa, "tail")
    seq = extra + part(sa, "lead") + part(oa, "lead")
    stored_axis = {x["key"]: x for x in shared if not x.get("id") and x.get("key") in axis_keys}
    for key in order:
        seq.append(stored_axis.get(key, {"key": key}))
        seq += part(sa, "after", key) + part(oa, "after", key)
    seq += tail_shared + tail_own
    return seq, own_ids, tr_own


def _with_own_axes(rows: list, axes: list) -> list:
    """Строки `rows`, где строка оси (без `id`) того же ключа заменена своей из `axes`; ось,
    которой в `rows` нет, встаёт на своё место по порядку `axes` (как у категории, Л4)."""
    if not axes:
        return rows
    out = [dict(x) for x in rows]
    for i, axis in enumerate(axes):
        at = next(
            (n for n, x in enumerate(out) if not x.get("id") and x.get("key") == axis["key"]),
            None,
        )
        if at is None:
            out.insert(min(i, len(out)), dict(axis))
        else:
            out[at] = dict(axis)
    return out


#: поля строк осей страницы каталога (`catalog_parts.from_rows`) — вид, а не место блоков
_CATEGORY_AXIS_FIELDS = ("style", "grid", "focus")


def _category_shared(norm: dict, shared: list) -> list:
    """Общие строки страницы категории `{}` без своей схемы, как их видит посетитель: блоки —
    общего хоста (`shared_category_host`: «Alle Kategorien» или каталог), оси — только хоста
    «Alle Kategorien» (`catalog_parts.category_host`). Пока его нет, блоки берутся у корня
    каталога, а его оси (вид «Regale», шапка, сетка ★) на категорию не переходят — строки
    осей остаются местами (маркер списка `main`), без полей вида."""
    from apps.tenants import siteconfig

    if siteconfig.shared_category_host(norm) == "category":
        return shared
    out = []
    for row in shared:
        if row.get("id"):
            out.append(row)
            continue
        out.append({k: v for k, v in row.items() if k not in _CATEGORY_AXIS_FIELDS})
    return canonical_rows("catalog", out)


def _legacy_category_rows(norm: dict, r: Ref, obj, shared: list) -> tuple[list, list, dict]:
    """Категория `{}` (Л4; `shared` — уже `_category_shared`): блоки — свои, если `has_own_schema`, иначе общие; оси — свои,
    если у хоста категории есть строки осей, иначе общие. Совпавшие с общими блоки
    (копии прежнего `adopt`) получают id общего (`siteconfig._match_items`)."""
    from apps.tenants import siteconfig

    host = legacy_host(r, obj)
    own = [dict(x) for x in (norm.get("page_blocks") or {}).get(host) or [] if isinstance(x, dict)]
    if not own:
        return shared, [], {}
    tr_own = _overlay_by_id(norm, host, own)
    has_blocks = siteconfig.has_own_schema(norm, host)
    from apps.catalog import catalog_parts

    # оси хоста категории читаются витриной, только если вид записан явно (правило R5,
    # `catalog_parts.category_host`): голый ★ или «Kategorien» среди своих блоков — не оси
    has_axes = catalog_parts.has_parts(own)
    base = own if has_blocks else shared
    if has_axes != has_blocks:
        # M6b3.1 R1: старая витрина делит блоки источника его ★ (`siteui.category_blocks` →
        # `split_at_main`): над ★ — прямо перед ★ осей, под ★ — после осей. У источника без ★
        # все блоки под списком; у осей без ★ при ★ источника — голый ★ после осей (место
        # списка без полей вида, как маркер общего хоста)
        axes = [y for y in (own if has_axes else shared) if not y.get("id")]
        above, below = siteconfig.split_at_main(base)
        above = [x for x in above if x.get("id")]
        below = [x for x in below if x.get("id")]
        at = next((n for n, x in enumerate(axes) if siteconfig.is_main_marker(x)), None)
        if at is None and any(siteconfig.is_main_marker(x) for x in base):
            axes, at = [*axes, {"key": siteconfig.MAIN_LIST_KEY}], len(axes)
        if at is None:
            base = axes + above + below
        else:
            base = axes[:at] + above + axes[at:] + below
    if has_blocks:
        ident = lambda x: [json.dumps([x.get("key"), x.get("data")], sort_keys=True)]  # noqa: E731
        shared_blocks = [x for x in shared if x.get("id")]
        mine = [x for x in base if x.get("id")]
        match = siteconfig._match_items(
            [ident(x)[0] for x in mine], [ident(x) for x in shared_blocks]
        )
        renamed = {}
        taken = {x["id"] for x in mine}
        for row, idx in zip(mine, match, strict=True):
            if idx is not None and shared_blocks[idx]["id"] not in taken - {row["id"]}:
                renamed[row["id"]] = shared_blocks[idx]["id"]
                row["id"] = shared_blocks[idx]["id"]
        for lang in tr_own:
            tr_own[lang] = {renamed.get(k, k): v for k, v in tr_own[lang].items()}
    shared_ids = {x["id"] for x in shared if x.get("id")}
    own_ids = [x["id"] for x in base if x.get("id") and x["id"] not in shared_ids]
    return base, own_ids, tr_own


def candidate(config, r: Ref, obj, *, legacy: bool = False) -> dict:
    """Копия-кандидат v1 (тело без `v`/`src`/`lh` — их ставит писатель): то, что страница показывает СЕЙЧАС (A2, перенос, сидер, клон —
    одна функция, §7.1). `legacy=True` — как показал бы старый путь, независимо от поля
    (только системные вызывающие и сторожа «born»)."""
    from apps.tenants import siteconfig

    norm = _norm(config)
    state = state_of(obj) if obj is not None else STATE_LEGACY
    if state == STATE_OWN and not legacy:
        try:  # мягкое чтение, как `page()`: снятый язык или раздел записи не ломают
            soft = _soft(r, obj.structure, tenant=None, config=norm)
            return _copy.deepcopy({k: v for k, v in soft.items() if k not in SYSTEM_KEYS})
        except (ValueError, TypeError, KeyError, AttributeError):
            _warn_once(r.kind, r.key, "broken structure — candidate from shared")
    base = inherit_body(norm, r)
    shared, sections, i18n = base["rows"], base["sections"], base["i18n"]
    rows = shared
    if legacy or state == STATE_LEGACY:
        if r.kind == "category":
            rows, _ids, tr = _legacy_category_rows(norm, r, obj, shared)
        elif r.kind in ("promo_group", "text"):
            own_host = legacy_host(r, obj)
            if own_host in (norm.get("page_blocks") or {}):
                host_key = "promo_group" if r.kind == "promo_group" else KINDS[r.kind].shared
                rows = canonical_rows(host_key, siteconfig.page_rows(norm, own_host))
                tr = _overlay_by_id(norm, own_host, rows)
            else:
                tr = {}
        else:
            rows, _ids, tr = _legacy_object_rows(norm, r, obj, shared)
            module = section_module(r.kind)
            if module and KINDS[r.kind].module:
                _keys, flow = _registry(r.kind)
                hidden = effective_hidden(norm, module, obj)
                sections["hidden"] = [k for k in sections["seen"] if k in hidden]
                if not KINDS[r.kind].fixed_order:
                    sections["order"] = effective_full_order(norm, module, obj)
            if KINDS[r.kind].has_layout:
                sections["layout"] = effective_layout(norm, r.kind, obj) or LAYOUT_STANDARD
        i18n = _merge_i18n(i18n, tr)
        host_key = shared_host(norm, r.kind) if r.kind != "promo_group" else "promo_group"
        rows = canonical_rows(host_key, rows)
        if r.kind == "promo_group":
            rows = _with_group_code(norm, r, rows, legacy)
        ids = {x["id"] for x in rows if x.get("id")}
        i18n = {
            lang: {k: v for k, v in per.items() if k in ids}
            for lang, per in i18n.items()
            if any(k in ids for k in per)
        }
    return {
        "rows": rows,
        "sections": sections,
        "settings": _shared_settings(norm, r.kind),
        "i18n": i18n,
    }


class GroupCodeUnfit(ValueError):
    """Код шаблона группы акций строками страницы не записать (`_with_group_code`)."""


def _with_group_code(norm: dict, r: Ref, rows: list, legacy: bool) -> list:
    """18d-1 (стопка 23, решение №13 A): строки копии группы акций несут её вид. Свой код
    шаблона группы (`promo_groups[key].style`) у страницы с отметкой не читается
    (`promo_parts.group_parts`), поэтому кандидат записывает оси строками — каждую
    (`explicit`: копия лежит вместо общих строк, образец — `page_axes_objects.migrate_groups`).
    `legacy=True` — вид старого пути (код читается, даже когда витрина его уже не читает);
    иначе — текущий режим чтения (`PAGE_LEGACY_READ=0`: кода страница не показывает, строки
    прежние). Без своего действующего кода строки не меняются. Вид строками не записать:
    переносу — `ValueError` (объект пропускается как `invalid`), «своей копии» — строки без
    кода и запись в журнал."""
    import contextlib

    from apps.core import page_axes_migration as pam
    from apps.core import page_parts as pp
    from apps.promotions import group_styles, promo_parts

    with pam.legacy_view(True) if legacy else contextlib.nullcontext():
        if pam.is_objects_blind():
            return rows
        if not group_styles.group_style(r.key, norm.get("promo_groups"), ""):
            return rows
        target = promo_parts.group_parts(norm, r.key)
    out = pp.rows_with(promo_parts.PROMO_GROUP, rows, target, explicit=True)
    if out is not None:
        out = canonical_rows("promo_group", out)
        if pp.effective_rows(promo_parts.PROMO_GROUP, out) != target:
            out = None  # каноническая форма сняла строку оси — вид не тот
    if out is None:
        if legacy:
            raise GroupCodeUnfit("promo_group: group template code does not fit into rows")
        _warn_once(
            f"{r.kind}/group-code",  # своя отметка: не гасится другими предупреждениями группы
            repr(r.key),
            "group template code does not fit into rows — copy without it",
        )
        return rows
    return out


def inherit_body(config, r: Ref) -> dict:
    """Тело страницы, которая наследует: общая структура вида сейчас (строки, разделы,
    настройки, переводы общего хоста по `id`). Основа кандидата и сброс черновика (§7.3)."""
    norm = _norm(config)
    shared = _shared_rows(norm, r.kind)
    if r.kind == "category":
        # M6b1b: оси корня каталога на категорию не переходят — в любой ветке (и «своя»
        # копия наследующей категории, пока нет «Alle Kategorien»)
        shared = _category_shared(norm, shared)
    return {
        "rows": shared,
        "sections": _shared_sections(norm, r.kind),
        "settings": _shared_settings(norm, r.kind),
        "i18n": _overlay_by_id(norm, shared_host(norm, r.kind), shared),
    }


#: памятка переноса «ПРОПУЩЕНО» (§8.1 №11): ключ кэша схемы, значение `{"<вид>:<pk>": …}`
SKIPPED_CACHE = "m6:skipped:{schema}"


def was_skipped(r: Ref) -> bool:
    """Объект в памятке пропущенных переносом (§7.2, решение 26). Кэш недоступен — «нет»:
    памятка только подсказка, не основание записи."""
    from django.core.cache import cache

    try:
        memo = cache.get(SKIPPED_CACHE.format(schema=_schema()))
    except Exception:  # noqa: BLE001 — сбой кэша не ломает правку страницы
        logger.warning("object_structure: skipped memo unavailable", exc_info=True)
        return False
    return isinstance(memo, dict) and skipped_key(r) in memo


def skipped_key(r: Ref) -> str:
    """Ключ объекта в памятке пропущенных (`SKIPPED_CACHE`): `<вид>:<pk>`, у группы акций —
    её старый хост (md5 ключа): текст ключа группы в кэш не уходит (18c-5, стопка 20 M7a)."""
    if r.kind == "promo_group":
        return legacy_host(r)
    return f"{r.kind}:{r.key}"


def legacy_data(config, r: Ref, obj) -> dict:
    """Старые данные страницы (сырой конфиг): `page_override`, строки и переводы старого
    хоста, свой код шаблона (у группы — `promo_groups[key].style`, §8.1 №9). Вид типа в той же
    записи (`card`, `layout`) — текущие данные (§4.2, §7.2a №1: их пишут экран типов и охват
    «Den ganzen Typ»), в старые не входит (M6b4.1). Пустые части не входят. Одно определение
    «старых данных» (стопка 20 M7a, 18d-2): `lh` переноса, строка «Seite im Shop», клон."""
    cfg = config if isinstance(config, dict) else {}
    host = legacy_host(r, obj)
    data: dict = {}
    override = getattr(obj, "page_override", None) if obj is not None else None
    if override:
        data["override"] = override
    rows = (cfg.get("page_blocks") or {}).get(host) if host else None
    if rows:
        data["host"] = rows
    tr = {}
    for lang, layer in (cfg.get("i18n") or {}).items():
        over = (layer.get("page_blocks") or {}).get(host) if isinstance(layer, dict) else None
        if over:
            tr[lang] = over
    if tr:
        data["i18n"] = tr
    style = getattr(obj, "page_style", "") if obj is not None else ""
    if style:
        data["style"] = style
    if r.kind == "promo_group":
        from apps.promotions import promo_types

        code = promo_types.settings_for(cfg.get("promo_groups"), r.key).get("style")
        if code:
            data["group_style"] = code
    return data


def has_legacy_data(config, r: Ref, obj) -> bool:
    """Есть ли у объекта `{}` старые данные страницы (`legacy_data`) — для отпечатка и сброса;
    «выглядит ли страница своей» решает `looks_own`."""
    return bool(legacy_data(config, r, obj))


def legacy_body(config, r: Ref, obj) -> dict | None:
    """Копия, которую перенос запишет объекту `{}`: кандидат старого пути (`legacy=True`),
    проверенный писателем, без системных ключей; None — она та же, что общая («наследует»).
    Ошибки проверки — наверх (перенос пропускает объект как `invalid`)."""
    norm = _norm(config)
    value = _check(
        r,
        materialize(r.kind, {**candidate(config, r, obj, legacy=True), "src": "migrate"}),
        system=True,
        config=norm,
    )
    shared = _check(r, materialize(r.kind, inherit_body(config, r)), system=True, config=norm)
    plain = {k: v for k, v in value.items() if k not in SYSTEM_KEYS}
    if plain == {k: v for k, v in shared.items() if k not in SYSTEM_KEYS}:
        return None
    return plain


def looks_own(config, r: Ref, obj) -> bool:
    """Страница объекта выглядит своей (строка «Seite im Shop», клон серии) — одно правило с
    переносом (`legacy_body`, ревью M7a №1): своя копия; у `{}` — если перенос запишет ей
    копию, а не «наследует». Код шаблона и переводы без строк страницу своей не делают
    (витрина их не читает, B3b) — кроме группы акций (18d-1, стопка 23): её действующий код
    шаблона (`promo_groups[key].style`, при чтении старых кодов) перенос записывает строками
    копии, поэтому группа `{}` с таким кодом выглядит своей и без своего хоста. Битые старые
    данные (перенос их пропустит), в т.ч. код группы, который строками не записать, — по
    строкам хоста и `page_override`, как счёт `counts`."""
    state = state_of(obj) if obj is not None else STATE_LEGACY
    if state != STATE_LEGACY:
        return state == STATE_OWN
    if not legacy_data(config, r, obj):
        # первый шаг переноса (`_step`: `lh == EMPTY_LH` → «наследует» массово), без сборки
        # кандидата (ревью M7a круг 2 №2)
        return False
    try:
        return legacy_body(config, r, obj) is not None
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        if isinstance(exc, GroupCodeUnfit):
            _warn_once(
                f"{r.kind}/group-code",
                repr(r.key),
                "group template code does not fit into rows — looks_own by host rows",
            )
        else:
            _warn_once(r.kind, r.key, "broken legacy data — looks_own by host rows")
        data = legacy_data(config, r, obj)
        return bool(data.get("override") or data.get("host"))


def legacy_blocks(config) -> dict:
    """Хосты старых блоков со строками — по нормализованному конфигу, как кандидат (ревью M7a
    круг 2 №4): пустой список и хост из одних блоков, которые `normalize` выбрасывает,
    страницу своей не делают (перенос — «наследует», `legacy_body`). Основа счёта `counts` и
    выбора `site_schema.own_filter`. Расхождение с переносом остаётся (ловушка 20 карты):
    хост, равный копии общих блоков, и no-op `page_override` счёт запросом считает «своими»."""
    blocks = _norm(config).get("page_blocks")
    return {h: v for h, v in blocks.items() if v} if isinstance(blocks, dict) else {}


# ───────── чтение (§6.1) ─────────


@dataclass(frozen=True)
class OwnPage:
    """Эффективная страница объекта (неизменяемая)."""

    state: str
    ref: Ref
    shared_host: str
    rows: tuple
    hidden: frozenset
    order: tuple
    layout: str  # "" | "tabs" | "breit" — как `siteconfig.detail_layout`
    settings: MappingProxyType
    own_ids: frozenset
    legacy_host: str = ""
    i18n: MappingProxyType = field(default_factory=lambda: MappingProxyType({}))
    #: 21a2: явный вид «Weitere Termine» копии события — "" («Zeilen»), "kacheln", "kalender";
    #: None — не выбирали: общий вид сайта (`detail_parts.page_config`)
    dates_view: str | None = None

    def overlay(self, locale) -> list:
        """Позиционный оверлей переводов строк страницы (для `siteconfig.localize`)."""
        per = self.i18n.get(locale) or {}
        return [_copy.deepcopy(per.get(r.get("id"), {})) if r.get("id") else {} for r in self.rows]


def _frozen(rows) -> tuple:
    return tuple(_copy.deepcopy(r) for r in rows)


def _shared_page(norm, kind, r, state, obj=None) -> OwnPage:
    host = shared_host(norm, kind)
    rows = _shared_rows(norm, kind)
    sec = _shared_sections(norm, kind)
    hidden, order, layout = frozenset(sec["hidden"]), tuple(sec["order"]), sec["layout"]
    own_ids: frozenset = frozenset()
    old_host = ""
    # переводы — с хоста, чьи строки показаны: витрина не тронутой страницы со своими строками
    # читает старый хост и его переводы (M6g1 G2: `siteui.category_blocks`, `promo_blocks`,
    # своя страница `seite:<slug>`)
    tr_host = host
    if state == STATE_LEGACY:
        from apps.tenants import siteconfig

        old_host = legacy_host(r, obj) if (obj is not None or kind == "promo_group") else ""
        module = section_module(kind)
        if obj is not None and KINDS[kind].module:
            hidden = frozenset(effective_hidden(norm, module, obj))
            order = tuple(effective_full_order(norm, module, obj))
            if KINDS[kind].fixed_order:
                order = tuple(sec["order"])
            own_ids = frozenset(b["id"] for b in own_blocks(norm, kind, obj))
        if KINDS[kind].has_layout and obj is not None:
            layout = effective_layout(norm, kind, obj) or LAYOUT_STANDARD
        if kind == "category" and siteconfig.has_own_schema(norm, old_host):
            rows = canonical_rows(host, siteconfig.page_rows(norm, old_host))
            tr_host = old_host
        elif kind == "promo_group" and old_host in (norm.get("page_blocks") or {}):
            rows = canonical_rows("promo_group", siteconfig.page_rows(norm, old_host))
            tr_host = old_host
        elif kind == "text" and old_host in (norm.get("page_blocks") or {}):
            # M6d1 (решение 5): страница с блоками — свои строки старого хоста `seite:<slug>`
            rows = canonical_rows(host, siteconfig.page_rows(norm, old_host))
            tr_host = old_host
        elif kind == "promo" and obj is not None:
            own_ids = frozenset(b["id"] for b in own_blocks(norm, kind, obj))
    return OwnPage(
        state=state,
        ref=r,
        shared_host=host,
        rows=_frozen(rows),
        hidden=hidden,
        order=order,
        layout="" if layout == LAYOUT_STANDARD else layout,
        settings=MappingProxyType(_shared_settings(norm, kind)),
        own_ids=own_ids,
        legacy_host=old_host,
        i18n=MappingProxyType(_overlay_by_id(norm, tr_host, rows)),
    )


def _own_page(norm, kind, r, value) -> OwnPage:
    """Копия → страница: строки под ключом общего хоста, обязательные разделы из реестра,
    новые необязательные — скрыты (решение 25), недостающие настройки — общие."""
    host = shared_host(norm, kind)
    keys, flow = _registry(kind)
    sec = value["sections"]
    seen = set(sec["seen"])
    must = mandatory_sections(kind)
    order = [k for k in sec["order"] if k in flow]
    hidden = {k for k in sec["hidden"] if k in keys} - must
    for key in keys:
        if key in seen:
            continue
        if key in flow and key not in order:
            _insert_by_registry(order, key, flow)
        if key not in must:
            hidden.add(key)
    for key in must:
        if key in flow and key not in order:
            _insert_by_registry(order, key, flow)
    if KINDS[kind].fixed_order:
        order = [k for k in flow if k in order]
    settings = _shared_settings(norm, kind)
    settings.update({k: v for k, v in (value.get("settings") or {}).items() if k in settings})
    shared_ids = {x["id"] for x in _shared_rows(norm, kind) if x.get("id")}
    rows = list(value["rows"])
    return OwnPage(
        state=STATE_OWN,
        ref=r,
        shared_host=host,
        rows=_frozen(rows),
        hidden=frozenset(hidden),
        order=tuple(order),
        layout="" if sec["layout"] == LAYOUT_STANDARD else sec["layout"],
        settings=MappingProxyType(settings),
        own_ids=frozenset(x["id"] for x in rows if x.get("id") and x["id"] not in shared_ids),
        i18n=MappingProxyType(_copy.deepcopy(value.get("i18n") or {})),
        dates_view=_page_view(kind, sec, r.key),
    )


def _page_view(kind: str, sec: dict, key=None) -> str | None:
    """21a2: вид раздела копии для витрины ("" — «Zeilen»); None — ключа нет."""
    from apps.core import detail_parts

    view = _section_view(kind, sec, strict=False, key=key)
    if not view:
        return None
    return "" if view == detail_parts.VIEW_ROWS else view


def applies_draft(draft, r: Ref, obj) -> bool:
    """Черновик превью применится к странице этого объекта (`page`): код — этот объект (S-3;
    сравнение кодов без запросов — N+1 в листинге) и несёт сброс или копию-словарь (E9: без
    них страница — сохранённая). Одно правило для `page` и `detail_parts.draft_applies`
    (стопка 20 M7a, E12)."""
    if not isinstance(draft, dict) or not draft.get("code"):
        return False
    if not (draft.get("reset") or isinstance(draft.get("copy"), dict)):
        return False
    return draft["code"] == code_of(r, obj)


def page(config, kind: str, obj, *, draft=None) -> OwnPage:
    """Единственная точка чтения — «эффективная страница объекта» (§6.1). Состояние — с
    загруженного экземпляра (запросов нет; у группы `obj` — строка `PromoGroupPage`, None
    или ключ — тогда один запрос). `draft` — `{"code", "copy", "reset"}` черновика превью:
    применяется, только если его код — этот объект (S-3); право на превью проверяет вызывающий
    (`page_settings._may_preview`). Битая копия — как «наследует», 200, предупреждение."""
    _kind(kind)
    key_or_obj = obj
    if kind == "promo_group" and isinstance(obj, str):
        obj = group_page(obj)
    r = ref(kind, obj if obj is not None else key_or_obj)
    # памятка на экземпляре на время запроса: ссылки на конфиг и значение поля держатся в
    # ней же — совпадение `id` у нового словаря после `refresh_from_db` невозможно
    structure = getattr(obj, "structure", None)
    memo_key = (id(config), id(structure), id(draft))
    memo = getattr(obj, "_own_page", None) if obj is not None else None
    hit = memo.get(memo_key) if isinstance(memo, dict) else None
    if hit is not None and hit[0] is config and hit[1] is structure and hit[2] is draft:
        return _detached(hit[3])
    norm = _norm(config)
    state = state_of(obj)
    value = obj.structure if state == STATE_OWN else None
    if applies_draft(draft, r, obj):
        if draft.get("reset"):
            state, value = STATE_INHERIT, None
        elif isinstance(draft.get("copy"), dict):
            state, value = STATE_OWN, draft["copy"]
    result = None
    if state == STATE_OWN:
        try:
            body = {k: v for k, v in value.items() if k not in SYSTEM_KEYS}
            # раздел, убранный из реестра релизом, читатель пропускает (не «битая копия»)
            checked = _check(r, materialize(kind, body), strict=False, config=norm)
            result = _own_page(norm, kind, r, checked)
        except (ValueError, TypeError, KeyError, AttributeError):
            _warn_once(kind, r.key, "broken structure — rendered as inherit")
            value = None
            state = STATE_INHERIT
    if result is None:
        drafts = config.get(DRAFT_KEY) if isinstance(config, dict) else None
        if state == STATE_LEGACY and isinstance(drafts, dict):
            # M6c2a (§19.11 M6b1a-7): черновик старой формы превью (`normalize` его не
            # хранит) — тем же путём, что прямые `effective_*` читателей
            norm = {**norm, DRAFT_KEY: drafts}
        result = _shared_page(norm, kind, r, state, obj)
    if obj is not None:
        memo = memo if isinstance(memo, dict) else {}
        memo[memo_key] = (config, structure, draft, result)
        obj._own_page = memo
    return _detached(result)


def _detached(own_page: OwnPage) -> OwnPage:
    """Копия страницы из памятки: мутация строк или настроек вызывающим памятку не портит."""
    import dataclasses

    return dataclasses.replace(
        own_page,
        rows=_frozen(own_page.rows),
        settings=MappingProxyType(_copy.deepcopy(dict(own_page.settings))),
        i18n=MappingProxyType(_copy.deepcopy(dict(own_page.i18n))),
    )


def setting(own_page: OwnPage, config, code: str):
    """Значение настройки типа для этой страницы (форма — как в нормализованном конфиге под
    `config_key(code)`): из копии или общее (§6.3)."""
    from apps.core import page_settings, studio_pages

    kind = own_page.ref.kind
    if code == _layout_code(kind):
        return own_page.layout
    if code in _TEMPLATE_CODES:
        norm = _norm(config)
        if own_page.state == STATE_OWN:
            blocks = dict(norm.get("page_blocks") or {})
            blocks[own_page.shared_host] = [dict(x) for x in own_page.rows]
            norm = _norm({**norm, "page_blocks": blocks})
        return page_settings.current_value(norm, studio_pages.SETTINGS[code], norm)[0]
    if code in own_page.settings:
        return _copy.deepcopy(own_page.settings[code])
    return _copy.deepcopy(_norm(config).get(config_key(code)))


# ───────── счёт «Gilt für …» (§6.5) ─────────


def own_q():
    """Условие запроса «своя копия» (`rows` и версия формата); решает `state_of`."""
    from django.db.models import Q

    return Q(structure__has_key="rows", structure__v=VERSION)


def _name_field(kind: str) -> str:
    return {
        "event": "title",
        "tour": "title",
        "promo": "title",
        "promo_group": "key",
        "blog_post": "title",
        "text": "title",
    }.get(kind, "name")


@functools.cache
def _has_override(kind: str) -> bool:
    """У модели вида есть старое поле `page_override` (у Kombi, блога, учителя — нет)."""
    return any(f.name == "page_override" for f in model_of(kind)._meta.get_fields())


def legacy_q(kind: str, hexes) -> Q:
    """M6d1 (ревью R5): «старые свои» объекты вида с хостом `<вид>:<hex>` — непустой
    `page_override` или хост блоков со строками (`hexes` — из `legacy_blocks`); одно условие
    счёта `counts` и выбора `site_schema.own_filter` (вместе с `Q(structure={})`)."""
    olds = Q(pk__in=[uuid.UUID(x) for x in hexes])
    return (~Q(page_override={}) | olds) if _has_override(kind) else olds


def not_objects_q(kind: str) -> Q:
    """M6d1 (ревью R3): строки модели вида, которые не объекты своей структуры (системные
    слаги у `text`, `text_system_slugs`); пустой Q — таких нет."""
    return Q(slug__in=text_system_slugs()) if kind == "text" else Q()


def counts(config, kind: str, user, *, delta: int = 0) -> dict:
    """«Gilt für N von M …» по общему хосту (события и туры вместе): два запроса на модель
    (всего, свои — копии плюс объекты `{}` со старыми отличиями), имена — отдельным запросом
    с потолком и только при праве просмотра. `delta` — поправка черновика этой страницы.
    Счёт запросом, без сборки кандидата: объект `{}` с no-op `page_override` или с хостом,
    равным копии общих блоков, — «свой», хотя перенос, строка «Seite im Shop» и клон
    (`looks_own`) назовут его «наследует» (ловушка 20 карты своей структуры)."""
    from django.db.models import Q

    from apps.core import site_schema
    from apps.tenants import siteconfig

    spec = _kind(kind)
    kinds = [c for c, k in KINDS.items() if k.shared and k.shared == spec.shared] or [kind]
    blocks = legacy_blocks(config)
    total = own = 0
    names: list = []
    may = all(may_view(user, k) for k in kinds)
    for k in kinds:
        model = model_of(k)
        if k == "promo_group":
            live = [g for g, _l in site_schema._live_promo_groups()]
            total += len(live)
            mine = own_q()
            olds = [g for g in live if siteconfig.promo_group_host(g) in blocks]
            qs = model.objects.filter(mine | Q(structure={}, key__in=olds))
            own += qs.count() + len(
                set(olds) - set(model.objects.filter(key__in=olds).values_list("key", flat=True))
            )
            if may and len(names) < OWN_NAMES_MAX:
                names += list(
                    qs.order_by("key", "pk").values_list("key", flat=True)[:OWN_NAMES_MAX]
                )
            continue
        base = model.objects.exclude(not_objects_q(k))
        total += base.count()
        legacy = Q(structure={})
        if k == "category":
            slugs = [h[len("catalog:") :] for h in blocks if siteconfig._CATEGORY_HOST_RE.match(h)]
            legacy &= Q(slug__in=slugs)
        elif k == "text":
            slugs = [h[len("seite:") :] for h in blocks if siteconfig.is_content_page_host(h)]
            legacy &= Q(slug__in=slugs)
        else:
            hexes = [
                h.split(":", 1)[1]
                for h in blocks
                if siteconfig.is_object_host(h) and h.startswith(KINDS[k].prefix)
            ]
            legacy &= legacy_q(k, hexes)
        qs = base.filter(own_q() | legacy)
        own += qs.count()
        if may and len(names) < OWN_NAMES_MAX:
            room = OWN_NAMES_MAX - len(names)
            names += [
                site_schema._object_label(o) for o in qs.order_by(_name_field(k), "pk")[:room]
            ]
    own = max(0, own - delta)
    return {
        "shared_host": spec.shared or shared_host(config, kind),
        "kinds": tuple(kinds),
        "objects": SHARED_OBJECTS.get(spec.shared, spec.objects),
        "total": total,
        "own": own,
        "inherit": max(0, total - own),
        "names": names if may else None,
        "more": max(0, own - len(names)) if may else 0,
    }


# ───────── список потерь сброса (§7.3) ─────────


def _block_title(row: dict) -> tuple[str, bool]:
    """Имя блока в потерях и признак «текст бизнеса» (заголовок; название вида — текст кабинета,
    `lang` имён ему не положен — 23o4)."""
    from apps.core import block_catalog

    title = (row.get("data") or {}).get("title")
    if isinstance(title, str) and title.strip():
        return title.strip(), True
    return str(block_catalog.menu_label(row.get("key") or "") or row.get("key") or ""), False


# 23o4 (Y-8): перечень длиннее — `<li>` на имя
NAMES_INLINE_MAX = 3
_NAMES_SLOT = "\x00names\x00"


def _names_line(kind: str, rows: list, template) -> dict:
    """Строка потерь блоков: готовый `text` (прежний) и структура для шаблона (23o4, Y-8) —
    начало и хвост фразы из того же перевода (`template(names)` — ngettext с подстановкой),
    имена с признаком «текст бизнеса», хвост «und %(n)s weitere», `list` при перечне длиннее
    `NAMES_INLINE_MAX` (тогда шаблон пишет `lead` — начало и хвост — до списка имён). Перевод без `%(names)s` — только `text`."""
    from django.utils.translation import gettext

    pairs = [_block_title(x) for x in rows]
    names = [n for n, _ in pairs]
    out = {"kind": kind, "n": len(rows), "text": template(names_text(names))}
    parts = template(_NAMES_SLOT).split(_NAMES_SLOT)
    if len(parts) != 2:
        return out
    shown = pairs[:OWN_NAMES_MAX]
    rest = len(pairs) - len(shown)
    # ревью a11y 23o4 (MEDIUM): при перечне вся фраза — до вложенного списка, без «:» перед хвостом
    lead = " ".join(x for x in (parts[0].strip().rstrip(":").rstrip(), parts[1].strip()) if x)
    out.update(
        head=parts[0],
        tail=parts[1],
        lead=lead,
        names=[{"text": n, "own": own} for n, own in shown],
        rest_text=gettext("und %(n)s weitere") % {"n": rest} if rest > 0 else "",
        list=len(pairs) > NAMES_INLINE_MAX,
    )
    return out


def names_text(names: list) -> str:
    """Имена через запятую; больше `OWN_NAMES_MAX` — хвост «und %(n)s weitere» (решение 26)."""
    from django.utils.translation import gettext

    shown = [f"„{n}“" for n in names[:OWN_NAMES_MAX]]
    text = ", ".join(shown)
    rest = len(names) - len(shown)
    if rest > 0:
        text = f"{text} {gettext('und %(n)s weitere') % {'n': rest}}"
    return text


def losses(config, r: Ref, obj, copy) -> list:
    """Что пропадёт при сбросе (по порядку §7.3): блоки «nur hier», правленые блоки из общей,
    отличия разделов и настроек, блок «Banner». Пусто — `[nothing]` с принятой фразой."""
    from django.utils.translation import gettext, ngettext

    norm = _norm(config)
    copy = copy if isinstance(copy, dict) else {}
    shared = _shared_rows(norm, r.kind)
    shared_by_id = {x["id"]: x for x in shared if x.get("id")}
    shared_tr = _overlay_by_id(norm, shared_host(norm, r.kind), shared)
    rows = [x for x in copy.get("rows") or [] if isinstance(x, dict)]
    own = [x for x in rows if x.get("id") and x["id"] not in shared_by_id]
    edited = []
    for x in rows:
        base = shared_by_id.get(x.get("id"))
        if base is None:
            continue
        tr_new = {lang: (per.get(x["id"]) or {}) for lang, per in (copy.get("i18n") or {}).items()}
        tr_old = {lang: (per.get(x["id"]) or {}) for lang, per in shared_tr.items()}
        strip = lambda d: {k: v for k, v in d.items() if v}  # noqa: E731
        if x.get("data") != base.get("data") or strip(tr_new) != strip(tr_old):
            edited.append(x)
    out = []
    if own:
        out.append(
            _names_line(
                "own_blocks",
                own,
                lambda names: (
                    ngettext(
                        "%(n)s Block nur für diese Seite: %(names)s – mit Texten und Übersetzungen",
                        "%(n)s Blöcke nur für diese Seite: %(names)s – mit Texten und Übersetzungen",
                        len(own),
                    )
                    % {"n": len(own), "names": names}
                ),
            )
        )
    if edited:
        out.append(
            _names_line(
                "edited_blocks",
                edited,
                lambda names: (
                    ngettext(
                        "%(n)s geänderter Block: %(names)s – mit Texten und Übersetzungen",
                        "%(n)s geänderte Blöcke: %(names)s – mit Texten und Übersetzungen",
                        len(edited),
                    )
                    % {"n": len(edited), "names": names}
                ),
            )
        )
    sec = copy.get("sections") or {}
    shared_sec = _shared_sections(norm, r.kind)
    module = section_module(r.kind)
    labels = detail_sections.section_labels(module) if module else {}
    diffs = []
    for key in sec.get("hidden") or []:
        if key not in shared_sec["hidden"]:
            diffs.append(gettext("„%(name)s“ ausgeblendet") % {"name": labels.get(key, key)})
    # ревью M6c4 (A2a, Y-8): раздел, скрытый в общей, показан здесь (копия его видела — `seen`;
    # раздел новее копии следует общей и не теряется)
    own_hidden, own_seen = set(sec.get("hidden") or []), set(sec.get("seen") or [])
    for key in shared_sec["hidden"]:
        if key in own_seen and key not in own_hidden:
            diffs.append(gettext("„%(name)s“ eingeblendet") % {"name": labels.get(key, key)})
    # свой порядок разделов: общие ключи в другом порядке (новые/ушедшие разделы — не отличие)
    own_order = [k for k in sec.get("order") or [] if k in shared_sec["order"]]
    if own_order != [k for k in shared_sec["order"] if k in own_order]:
        diffs.append(gettext("Eigene Reihenfolge der Abschnitte"))
    shared_set = _shared_settings(norm, r.kind)
    for code, value in (copy.get("settings") or {}).items():
        if shared_set.get(code) != value:
            view = value.get("preset", "") if isinstance(value, dict) else value
            diffs.append(
                gettext("„%(name)s“ als %(view)s") % {"name": _setting_label(code), "view": view}
            )
    view = _section_view(r.kind, sec, strict=False, key=r.key) if isinstance(sec, dict) else ""
    if view and module:
        from apps.core import detail_parts, site_schema

        if view != detail_parts.shared_view(norm):  # 21a2: свой вид «Weitere Termine»
            name = next(
                (
                    labels.get(s.key, s.key)
                    for s in detail_sections.sections_for(module)
                    if s.view_field == SECTION_VIEW_KEY
                ),
                SECTION_VIEW_KEY,
            )
            diffs.append(
                gettext("„%(name)s“ als %(view)s")
                % {"name": name, "view": dict(site_schema.section_view_options())[view]}
            )
    if sec.get("layout") and sec.get("layout") != shared_sec["layout"]:
        diffs.append(
            gettext("„%(name)s“ als %(view)s")
            % {"name": _setting_label(_layout_code(r.kind)), "view": sec["layout"]}
        )
    if diffs:
        out.append(
            {
                "kind": "settings",
                "n": len(diffs),
                "text": gettext("eigene Einstellungen: %(list)s") % {"list": ", ".join(diffs)},
            }
        )
    if any(x.get("key") == "banner" and (x.get("data") or {}).get("from_page") for x in rows):
        out.append(
            {
                "kind": "banner",
                "n": 1,
                "text": gettext(
                    "Block „Banner“: Banner dieser Seite stehen danach dort, wo die gemeinsame "
                    "Struktur sie zeigt."
                ),
            }
        )
    if not out:
        out.append({"kind": "nothing", "n": 0, "text": gettext("Dabei geht nichts verloren.")})
    return out


def _setting_label(code: str) -> str:
    from apps.core import studio_pages

    setting = studio_pages.SETTINGS.get(code)
    return str(getattr(setting, "label", "") or code)


# ───────── обход, клоны, Студия, остаток ─────────


def walk(kinds=None, *, live: bool = False):
    """Все своих структуры схемы: `(Ref, копия)` — для обходчиков формата блоков (§6.2 Б).
    `live` — только живые объекты (без мягко удалённых): обходчики чистят и считают остаток
    только по ним (ревью M6c2a); восстановленный объект с грязью витрина читает «битой» —
    как «наследует», — следующий проход дочистит."""
    for kind in kinds or tuple(KINDS):
        model = model_of(kind)
        name = "key" if kind == "promo_group" else "pk"
        manager = model.objects if live else model._base_manager
        rows = manager.filter(structure__has_key="rows").values_list(name, "structure")
        for key, value in rows.iterator():
            if _state_value(value) == STATE_OWN:
                yield Ref(kind, key), value


def _clone_value(config, kind: str, source) -> dict:
    state = state_of(source)
    if state == STATE_OWN:
        body = {k: _copy.deepcopy(v) for k, v in source.structure.items() if k not in SYSTEM_KEYS}
        return {"v": VERSION, **body}
    r = ref(kind, source)
    if state == STATE_LEGACY and legacy_data(config, r, source):
        # то же значение, что пишет перенос (`legacy_body`), и кандидат собирается один раз
        # (замок `test_m6r_series_candidate_once_and_fresh_config`); битые данные — как
        # `looks_own`: по строкам хоста и `page_override`
        try:
            body = legacy_body(config, r, source)
        except (ValueError, TypeError, KeyError, AttributeError):
            body = (
                candidate(config, r, source, legacy=True) if looks_own(config, r, source) else None
            )
        if body is not None:
            return {"v": VERSION, **body}
    return {"v": VERSION}


def prepare_clone(config, kind: str, source, clone) -> None:
    """Повтор серии (решение 21): клон до `save()` получает копию исходного без `src`/`lh`;
    исходный `{}` со старыми отличиями — кандидата; иначе «наследует»."""
    clone.structure = _clone_value(config, kind, source)


def clone(config, kind: str, source, heir) -> dict:
    """Наследник повторяющейся акции (после `save()`): та же копия — `write_system("clone")`."""
    value = _clone_value(config, kind, source)
    body = {k: v for k, v in value.items() if k != "v"} if "rows" in value else None
    return write_system(ref(kind, heir), body, caller="clone")


def keep_structure_hosts(target, current) -> dict:
    """Поддерево хостов своих структур (блоки и оверлеи `i18n.<язык>.page_blocks.<хост>`) —
    из `current`, а не из `target` (откат версии, автосейв и превью Студии, §5.5)."""
    out = _copy.deepcopy(target if isinstance(target, dict) else {})
    current = current if isinstance(current, dict) else {}

    def graft(dst: dict, src: dict) -> None:
        for host in [h for h in dst if is_structure_host(h)]:
            dst.pop(host)
        for host, rows in src.items():
            if is_structure_host(host):
                dst[host] = _copy.deepcopy(rows)

    blocks = out.get("page_blocks") if isinstance(out.get("page_blocks"), dict) else None
    cur_blocks = current.get("page_blocks") if isinstance(current.get("page_blocks"), dict) else {}
    if blocks is not None or any(is_structure_host(h) for h in cur_blocks):
        blocks = dict(blocks or {})
        graft(blocks, cur_blocks)
        out["page_blocks"] = blocks
    cur_i18n = current.get("i18n") if isinstance(current.get("i18n"), dict) else {}
    langs = set(out.get("i18n") or {}) | set(cur_i18n)
    for lang in langs:
        layer = (out.get("i18n") or {}).get(lang)
        cur_layer = cur_i18n.get(lang) if isinstance(cur_i18n.get(lang), dict) else {}
        cur_pb = (
            cur_layer.get("page_blocks") if isinstance(cur_layer.get("page_blocks"), dict) else {}
        )
        pb = layer.get("page_blocks") if isinstance(layer, dict) else None
        if not isinstance(pb, dict) and not any(is_structure_host(h) for h in cur_pb):
            continue
        layer = dict(layer) if isinstance(layer, dict) else {}
        pb = dict(pb) if isinstance(pb, dict) else {}
        graft(pb, cur_pb)
        layer["page_blocks"] = pb
        out.setdefault("i18n", {})[lang] = layer
    return out


def dead_hosts(config) -> list:
    """Старые хосты объектов, категорий и групп с `v` — только для отчёта `--residue`. От
    хостов конфига: один запрос на вид по `pk__in` / `slug__in` / `host__in` (Р3-D6)."""
    from django.db.models import Q

    from apps.tenants import siteconfig

    hosts = [h for h in ((config or {}).get("page_blocks") or {}) if is_structure_host(h)]
    groups: dict = {}
    for host in hosts:
        if siteconfig.is_promo_group_host(host):
            groups.setdefault("promo_group", {})[host] = host
        elif siteconfig.is_object_host(host):
            kind, hexed = host.split(":", 1)
            groups.setdefault(kind, {})[uuid.UUID(hexed)] = host
        else:
            groups.setdefault("category", {})[host[len("catalog:") :]] = host
    dead = []
    for kind, by_key in groups.items():
        model = model_of(kind)
        name = {"promo_group": "host", "category": "slug"}.get(kind, "pk")
        found = (
            model._base_manager.filter(**{f"{name}__in": list(by_key)})
            .filter(Q(structure__has_key="v"))
            .values_list(name, flat=True)
        )
        dead += [by_key[k] for k in found if k in by_key]
    return sorted(set(dead))


def shop_state(obj, kind: str) -> dict:
    """Строка «Seite im Shop» формы объекта: состояние и код страницы в «Seitenaufbau»."""
    r = ref(kind, obj)
    return {"state": state_of(obj), "code": code_of(r, obj)}


def page_row(request, kind: str, obj) -> dict:
    """FB-33 M6c4 (§9.3): строка «Seite im Shop» формы объекта (`tenant/_object_page_row.html`) —
    состояние страницы и ссылка на неё в «Seitenaufbau»; одна точка для всех форм объектов.
    Форма структуру не пишет; у нового объекта строки нет (Y-21) — пустой словарь. Ссылки нет
    без права и без типа страницы у бизнеса (`ref_for_code`); `bound` — форма по POST."""
    from urllib.parse import urlencode

    from django.urls import reverse

    if obj is None or getattr(obj, "pk", None) is None:
        return {}
    config = getattr(getattr(request, "tenant", None), "site_config", None) or {}
    shop = shop_state(obj, kind)
    own = looks_own(config, ref(kind, obj), obj)
    code = shop["code"]
    url = f"{reverse('site-schema')}?{urlencode({'seite': code})}" if code else ""
    if url and not _may_open_page(getattr(request, "user", None), kind, url):
        url = ""  # ревью M6c4 sec M1: без права — состояние без ссылки
    if url and ref_for_code(code, getattr(request, "tenant", None)) is None:
        # ревью M6f1 (MEDIUM-2): типа страницы у бизнеса нет (выключен единственный Kombi) —
        # экран открыл бы страницу объекта группой «Nur diese Seite» (`site_schema.object_row`
        # тип не проверяет), но сохранить её нельзя: `aufbau_draft._own_target` →
        # `ref_for_code` → `SchemaError("page")`; правило то же, что у записи (`ref_for_code`)
        url = ""
    return {
        "own": own,
        "n": len(page(config, kind, obj).own_ids) if own else 0,
        "url": url,
        # ревью M6c4 (LOW): у страницы нет кода (слишком длинный слаг категории) — подсказка
        "no_page": not code,
        "like_all": _kind(kind).like_all,
        # ревью M6f1 (a11y MEDIUM-1): форма перерисована по POST (ошибка) — в полях
        # несохранённый ввод, уход по ссылке спросит подтверждение (`data-ps-dirty`)
        "bound": getattr(request, "method", "") == "POST",
    }


def _may_open_page(user, kind: str, url: str) -> bool:
    """Ссылка строки «Seite im Shop» ведёт туда, куда сотрудник войдёт: экран «Seitenaufbau»
    (W/WE, `view_perms.url_allowed`) и страница своей структуры вида (`may_view` — тот же
    гейт, что у GET экрана, `site_schema_views`). Не член команды — как хром (fail-open:
    в кабинет его не пускает middleware)."""
    from apps.core import permissions, view_perms

    if not view_perms.url_allowed(user, url):
        return False
    return not permissions.is_member(user) or may_view(user, kind)
