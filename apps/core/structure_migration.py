"""FB-33 M6b3: перенос старых данных страниц объектов в свою структуру — ядро команды
`migrate_object_structures` (план `docs/fb33-m6-plan-2026-11-27.md` §8.1, откат §8.3).

Одна схема за вызов: схема — сайт соединения (`connection.tenant`), обход схем, аргументы и
вывод — у команды. Поле `structure` пишут только входы писателя `object_structure`
(`write_system`, `mark_inherit_batch`, `unmark_batch`); здесь — что и в каком порядке.

* `migrate_schema` — кандидаты без блокировок → сверка подписи вида → запись короткой
  ВНЕШНЕЙ транзакцией на объект (`atomic(durable=True)`) под блокировкой сайта с
  перепроверкой конфига; объекты без старых данных — массово, пачками ≤ `MIGRATE_BATCH`.
* `undo_schema` — возврат в `{}` только того, что пометил перенос (`src="migrate"`).
* `residue_schema` — остаток: `{}` со старыми данными, правки старого web после переноса,
  мёртвые хосты.

FB-33 стопка 19 M6g1: вид `text` (своя страница, хост `seite:<slug>`) — как прочие `{}`, плюс
страница, рождённая `{"v": 1}` после выката стопки 18, с непустым `seite:<slug>` (E1) — в копию;
системные слаги (`object_structure.not_objects_q`) не выбираются нигде (R11).

Отчёт и журнал — без текстов бизнеса: только схема, вид, pk (у группы — md5 ключа).
"""

from __future__ import annotations

import logging
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

from apps.core import config_migration
from apps.core import object_structure as os_

logger = logging.getLogger(__name__)

#: виды, у которых мягко удалённый объект переносится (восстановится со своей структурой);
#: категория — только живая: слаг мёртвой освобождён (§8.1 №2, D-9)
TRASH_KINDS = frozenset({"product", "promo"})
#: срок памятки «ПРОПУЩЕНО» (§8.1 №11)
SKIPPED_TTL = 30 * 24 * 3600
#: версия кода сверки в штампе памятки: после правки сверки (подпись, рендер) пропуски прошлых
#: версий сверяются заново, а не висят «без изменений» 30 дней (ревью №2). 3 — M6g1: вид
#: `text` и страницы `{"v": 1}` (E1); формула `lh` прежних видов не менялась (К15/К17)
MEMO_VERSION = 3
#: отпечаток «старых данных нет» — `lh` массовой пометки
EMPTY_LH = os_.fingerprint({})
#: виды, чей старый хост переходит к другому объекту (слаг категории и своей страницы
#: освобождается и занимается заново); у остальных хост привязан к pk / ключу и чужим не
#: бывает (ревью №1, M6g1 К18). Выводится из `KINDS` (O2, 19-claim-kinds): хост не
#: `<kind>:<hex>` (`object_page=False`), а по слагу объекта — у модели вида есть поле `slug`
#: (группа акций держит хост по ключу).
CLAIM_KINDS = frozenset(
    code
    for code, spec in os_.KINDS.items()
    if not spec.object_page and any(f.name == "slug" for f in os_.model_of(code)._meta.get_fields())
)
#: M6g1 (E1): виды, у которых объект, рождённый «наследует» (`{"v": 1}` без пометок), может
#: держать старые данные — блоки на хосте по слагу писали вкладка формы и импорт (список —
#: у писателя: его пользовательская запись хранит `lh`, G1)
BORN_KINDS = os_.BORN_KINDS
#: сбой разбора старых данных объекта (мусорный конфиг, чужой тип поля) — «invalid» на объект
_BAD_DATA = (AttributeError, TypeError, ValueError, KeyError)

# причины «ПРОПУЩЕНО»
SKIP_SIGNATURE = "signature"  # подпись вида до и после разошлась
SKIP_RENDER = "render"  # HTML страницы до и после разошёлся (`--verify-render`)
SKIP_RENDER_ERROR = "render_error"  # сверка HTML упала (тип ошибки — в журнале), без памятки
SKIP_INVALID = "invalid"  # кандидат не прошёл проверку писателя / потолок
SKIP_BUSY = "busy"  # сайт занят (lock_timeout) или конфиг менялся дважды
SKIP_CHANGED = "changed"  # объект изменился под блокировкой (своя копия, удалён)
SKIP_UNCHANGED = "unchanged"  # памятка: пропущен раньше, с тех пор без изменений
SKIP_ERROR = "error"  # сбой записи (тип ошибки — в журнале)


class _Stale(Exception):
    """Конфиг сайта под блокировкой не тот, по которому строился кандидат."""


class _Changed(Exception):
    """Старые данные объекта под блокировкой не те, по которым строился кандидат (ревью №7)."""


@dataclass
class Report:
    """Итог одной схемы. Идентификаторы — `(вид, pk)`; у группы pk — md5 ключа."""

    schema: str
    dry_run: bool = False
    own: Counter = field(default_factory=Counter)
    inherit: Counter = field(default_factory=Counter)
    busy: Counter = field(default_factory=Counter)  # строки, пропущенные `skip_locked`
    skipped: dict = field(default_factory=lambda: defaultdict(list))
    notes: dict = field(default_factory=lambda: defaultdict(list))
    failed: list = field(default_factory=list)  # (вид, pk, тип ошибки)
    undone: Counter = field(default_factory=Counter)
    left: Counter = field(default_factory=Counter)
    residue: list = field(default_factory=list)  # (вид, pk, причина)
    #: (вид, pk) получивших свою копию — строкой вывода на объект (их единицы на схему)
    owned: list = field(default_factory=list)
    bumped: bool = False

    @property
    def written(self) -> int:
        return sum(self.own.values())

    def lines(self) -> list[str]:
        """Строки вывода команды — без текстов бизнеса."""
        out = []
        for kind in os_.KINDS:
            parts = []
            for name in ("own", "inherit", "busy", "undone", "left"):
                if getattr(self, name)[kind]:
                    parts.append(f"{name}={getattr(self, name)[kind]}")
            if parts:
                out.append(f"{self.schema} {kind}: " + " ".join(parts))
        for kind, ident in self.owned:
            out.append(f"{self.schema} OWN {kind} {ident}")
        for reason, items in sorted(self.skipped.items()):
            for kind, ident in items:
                out.append(f"{self.schema} SKIPPED {reason} {kind} {ident}")
        for note, items in sorted(self.notes.items()):
            for item in items:
                text = " ".join(item) if isinstance(item, tuple) else str(item)
                out.append(f"{self.schema} NOTE {note} {text}")
        for kind, ident, why in self.residue:
            out.append(f"{self.schema} RESIDUE {why} {kind} {ident}")
        for kind, ident, err in self.failed:
            out.append(f"{self.schema} FAILED {kind} {ident} {err}")
        return out


# ───────── старые данные ─────────


def _ident(r: os_.Ref) -> str:
    if r.kind == "promo_group":
        return os_.legacy_host(r).split(":", 1)[1]
    return str(r.key)


def _fresh_config(tenant) -> dict:
    from apps.tenants.models import Tenant

    return Tenant.objects.filter(pk=tenant.pk).values_list("site_config", flat=True).first() or {}


def _legacy_data(config, r: os_.Ref, obj) -> dict:
    """Старые данные страницы (сырой конфиг): `page_override`, строки и переводы старого
    хоста, свой код шаблона (у группы — `promo_groups[key].style`, §8.1 №9). Вид типа в той же
    записи (`card`, `layout`) — текущие данные (§4.2, §7.2a №1: их пишут экран типов и охват
    «Den ganzen Typ»), в старые не входит (M6b4.1). Пустые части не входят."""
    cfg = config if isinstance(config, dict) else {}
    host = os_.legacy_host(r, obj)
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


def legacy_hash(config, r: os_.Ref, obj) -> str:
    """`lh` — sha1 старых данных страницы; `EMPTY_LH` — их нет."""
    return os_.fingerprint(_legacy_data(config, r, obj))


# ───────── подпись вида (§8.1 №4) ─────────


def _json(value) -> str:
    import json

    return json.dumps(value, sort_keys=True, default=str)


def _block(row: dict, texts: dict) -> tuple:
    return (row.get("key"), _json(row.get("data")), _json(texts))


def _texts(i18n_by_id: dict, bid) -> dict:
    return {
        lang: per[bid]
        for lang, per in sorted(i18n_by_id.items())
        if isinstance(per, dict) and bid in per
    }


def _sequence(rows: list, host: str, own_host: str, order: list, extra: list, first: bool) -> list:
    """Блоки страницы по правилу показа: у раздела сначала общие, потом свои (`detail_parts`
    якоря); без якорей — свои одним куском впереди (`blocks_first`) или в хвосте."""
    from apps.core import detail_parts

    sa = detail_parts.anchors(rows, host, order) if order else {"placed": False}
    oa = detail_parts.anchors(extra, own_host, order) if (order and extra) else {"placed": False}
    blocks = [x for x in rows if x.get("id")]
    own = [x for x in extra if x.get("id")]
    if not sa["placed"] and not oa["placed"]:
        return own + blocks if first else blocks + own
    by_id = {x["id"]: x for x in blocks + own}

    def part(a, name, key=None, fallback=()):
        if not a.get("placed"):
            return list(fallback) if name == "tail" else []
        ids = a[name] if key is None else a["after"].get(key, [])
        return [by_id[i] for i in ids if i in by_id]

    seq = part(sa, "lead") + part(oa, "lead")
    for key in order:
        seq += part(sa, "after", key) + part(oa, "after", key)
    return seq + part(sa, "tail", fallback=blocks) + part(oa, "tail", fallback=own)


def signature(
    config, kind: str, obj, value: dict | None = None, *, key=None, legacy: bool = False
) -> tuple:
    """Подпись вида страницы: видимые разделы по порядку, вид раскладки, значения настроек,
    последовательность блоков с данными и текстами на каждом языке. `value=None` — как
    страница показывается сейчас (старый путь у `{}`), иначе — страница копии `value`.
    `key` — ключ группы акций без строки `PromoGroupPage` (`obj=None`). `legacy=True` (при
    `value=None`) — как показал бы старый путь, независимо от поля (M6g1: подпись «до» у
    рождённой `{"v": 1}`, E1; общий читатель `_shared_page` в состоянии «не тронуто»)."""
    norm = os_._norm(config)
    r = os_.ref(kind, obj if obj is not None else (key or ""))
    target = r.key if (kind == "promo_group" and obj is None) else obj
    # страница копии — черновиком превью этого же объекта (без записи и без подмены поля)
    # (`value` без строк — «наследует»: сброс черновика)
    draft = None
    if value is not None:
        code = os_.code_of(r, obj)
        draft = {"code": code, "copy": value} if "rows" in value else {"code": code, "reset": True}
    if legacy and value is None:
        page = os_._shared_page(norm, kind, r, os_.STATE_LEGACY, obj)
    else:
        page = os_.page(norm, kind, target, draft=draft)
    order = list(page.order)
    visible = tuple(k for k in order if k not in page.hidden)
    rows = [dict(x) for x in page.rows]
    texts = {lang: dict(per) for lang, per in page.i18n.items()}
    extra: list = []
    own_host = page.shared_host
    first = False
    if page.state == os_.STATE_LEGACY and os_.KINDS[kind].object_page and obj is not None:
        from apps.tenants import siteconfig

        own_host = os_.legacy_host(r, obj)
        raw = (
            siteconfig.page_rows(norm, own_host)
            if own_host in (norm.get("page_blocks") or {})
            else []
        )
        extra = [dict(x) for x in raw if isinstance(x, dict)]
        for lang, per in os_._overlay_by_id(norm, own_host, extra).items():
            texts.setdefault(lang, {}).update(per)
        first = os_.blocks_first(obj, kind)
    flow = list(os_._registry(kind)[1]) if os_.KINDS[kind].object_page else []
    keys = [k for k in order if k in flow]
    seq = _sequence(rows, page.shared_host, own_host, keys, extra, first)
    return (
        visible,
        page.layout,
        tuple(sorted((k, _json(v)) for k, v in page.settings.items())),
        tuple(_block(x, _texts(texts, x["id"])) for x in seq),
    )


# ───────── кандидаты ─────────


def _manager(kind: str):
    """Строки вида, которые объекты своей структуры: у `TRASH_KINDS` — с корзиной; системные
    страницы вида `text` — не объекты (R11, `not_objects_q`)."""
    model = os_.model_of(kind)
    rows = model.all_objects if kind in TRASH_KINDS else model.objects
    return rows.exclude(os_.not_objects_q(kind))


def _objects(kind: str):
    """`(Ref, объект | None)` вида со `structure == {}` — без блокировок, одним запросом
    кусками (`iterator`, ревью №15; у группы — живые ключи и их строки `PromoGroupPage`)."""
    if kind != "promo_group":
        rows = _manager(kind).filter(structure={}).order_by("pk")
        for o in rows.iterator(chunk_size=os_.MIGRATE_BATCH):
            yield os_.Ref(kind, o.pk), o
        return
    pages = {p.key: p for p in os_.model_of(kind).objects.all()}
    for key in sorted({k for k, _label in os_._live_groups()}):
        page = pages.get(key)
        if page is None or page.structure == {}:
            yield os_.Ref(kind, key), page


def live_groups() -> list:
    """Живые группы акций схемы соединения `(ключ, подпись)` — строго: сбой БД наверх, а не
    «групп нет» (ревью O2 №1; сидер помечает по ним группы кита — пустой список молча
    оставил бы их непомеченными при «ok» и отпечатке)."""
    return os_._live_groups()


def _out_of_time(state: dict) -> bool:
    """Срок шага (`--max-seconds`) вышел — объект не начинается (ревью O2 №3)."""
    deadline = state.get("deadline")
    return deadline is not None and time.monotonic() >= deadline


def _born(kind: str, config):
    """M6g1 (E1): `(Ref, объект)` вида `BORN_KINDS`, рождённые «наследует» (`{"v": 1}` ровно,
    без `src`/`lh`/строк: сброс владельцем хранит `lh`, G1), у которых в конфиге есть свой хост
    по слагу (`seite:<slug>`, в `page_blocks` или в переводах). Системные слаги не выбираются
    (`_manager`). Конфиг разбирается при вызове: битый (`page_blocks`/`i18n` не словари) —
    `TypeError` сразу, а не на середине обхода (G7)."""
    from apps.tenants import siteconfig

    if kind not in BORN_KINDS:
        return iter(())
    cfg = config if isinstance(config, dict) else {}
    i18n = cfg.get("i18n") or {}
    if not isinstance(i18n, dict):
        raise TypeError("i18n")
    hosts = [cfg.get("page_blocks") or {}]
    hosts += [x.get("page_blocks") or {} for x in i18n.values() if isinstance(x, dict)]
    if not all(isinstance(x, dict) for x in hosts):
        raise TypeError("page_blocks")
    prefix = os_.KINDS[kind].prefix
    slugs = sorted(
        {h[len(prefix) :] for x in hosts for h in x if siteconfig.is_content_page_host(h)}
    )
    if not slugs:
        return iter(())
    rows = _manager(kind).filter(structure={"v": os_.VERSION}, slug__in=slugs).order_by("pk")
    return ((os_.Ref(kind, o.pk), o) for o in rows.iterator(chunk_size=os_.MIGRATE_BATCH))


def _is_born(obj) -> bool:
    """Объект уже с отметкой (`v`) — рождён «наследует» (выбран `_born`)."""
    return isinstance(getattr(obj, "structure", None), dict) and "v" in obj.structure


def _marked_lh(kind: str, config) -> set:
    """`lh` старых хостов, которые помеченные переносом объекты вида уже ПОКИНУЛИ (§8.1 №10,
    Р3-A8): слаг сменился — их прежний хост теперь читает новичок со старым слагом, и копировать
    ему эти данные нельзя. Объект, всё ещё сидящий на своих данных, хост не держит: тот же `lh`
    у другого объекта — просто одинаковые данные (ревью №1). У `BORN_KINDS` хост держит и
    запись с `lh` без `src` — владельца (G1) и пометка рождённой (G12): M6g1 G15. Только
    `CLAIM_KINDS`, один запрос."""
    from django.db.models import Q

    if kind not in CLAIM_KINDS:
        return set()
    owners = Q(structure__src="migrate")
    if kind in BORN_KINDS:
        owners |= ~Q(structure__has_key="src")
    marked = (
        os_.model_of(kind)
        ._base_manager.filter(owners, structure__has_key="lh")
        .exclude(structure__lh=EMPTY_LH)
        .exclude(os_.not_objects_q(kind))
    )
    out: set = set()
    for obj in marked.iterator(chunk_size=os_.MIGRATE_BATCH):
        lh = obj.structure.get("lh") if isinstance(obj.structure, dict) else None
        if not isinstance(lh, str):
            continue
        try:
            now = legacy_hash(config, os_.ref(kind, obj), obj)
        except _BAD_DATA as exc:
            # G7: хост не считается занятым — сказать в журнал (только тип и pk)
            logger.warning(
                "m6 migrate: claimed lh unreadable %s kind=%s pk=%s",
                type(exc).__name__,
                kind,
                obj.pk,
            )
            continue
        if now != lh:
            out.add(lh)
    return out


def _scan_hosts(raw: dict, norm: dict, report: Report) -> None:
    """Хосты конфига без живого владельца, сверх потолка, группы без известного ключа, мёртвые
    категории — в отчёт (по одному запросу на вид)."""
    import uuid

    from apps.tenants import siteconfig

    hosts = [h for h in (raw.get("page_blocks") or {}) if os_.is_structure_host(h)]
    kept = set(norm.get("page_blocks") or {})
    objects: dict = defaultdict(dict)
    slugs: dict = {}
    groups = {siteconfig.promo_group_host(k) for k, _label in os_._live_groups()}
    for host in hosts:
        if siteconfig.is_promo_group_host(host):
            if host not in groups:
                report.notes["group_unknown"].append(host.split(":", 1)[1])
        elif siteconfig.is_object_host(host):
            kind, hexed = host.split(":", 1)
            objects[kind][uuid.UUID(hexed)] = host
        else:
            slugs[host.split(":", 1)[1]] = host
    for kind, by_pk in objects.items():
        found = set(_manager(kind).filter(pk__in=list(by_pk)).values_list("pk", flat=True))
        for pk, host in sorted(by_pk.items(), key=lambda x: str(x[0])):
            if pk not in found:
                report.notes["ghost"].append(host.split(":", 1)[1])
            elif host not in kept:
                report.notes["overcap"].append((kind, str(pk)))
    if slugs:
        model = os_.model_of("category")
        alive = set(model.objects.filter(slug__in=list(slugs)).values_list("slug", flat=True))
        dead = model.all_objects.filter(slug__in=list(slugs), deleted_at__isnull=False)
        for pk in dead.values_list("pk", flat=True):
            report.notes["dead_category"].append(("category", str(pk)))
        for slug, host in sorted(slugs.items()):
            if slug not in alive:
                report.notes["ghost"].append(f"catalog:{os_.fingerprint(slug)[:12]}")
            elif host not in kept:
                report.notes["overcap"].append(("category", os_.fingerprint(slug)[:12]))
    _scan_text_hosts(raw, kept, report)


def _scan_text_hosts(raw: dict, kept: set, report: Report) -> None:
    """M6g1 G5: хосты своих страниц `seite:<slug>` — без страницы (`ghost`, md5 слага) и
    срезанные потолком нормализации (`overcap`, pk). Системные слаги — хосты типа, живые
    (R11); какие слаги системные — по модулям сайта (`text_system_slugs`, как `not_objects_q`:
    «Versand» без заказов — обычная страница, G14). `object_structure.is_structure_host` их не
    видит намеренно (его зовёт Студия)."""
    from apps.tenants import siteconfig

    prefix = os_.KINDS["text"].prefix
    system = os_.text_system_slugs()
    slugs = {
        h[len(prefix) :]: h
        for h in (raw.get("page_blocks") or {})
        if siteconfig.is_content_page_host(h) and h[len(prefix) :] not in system
    }
    if not slugs:
        return
    model = os_.model_of("text")
    found = dict(model.objects.filter(slug__in=list(slugs)).values_list("slug", "pk"))
    for slug, host in sorted(slugs.items()):
        if slug not in found:
            report.notes["ghost"].append(f"{prefix}{os_.fingerprint(slug)[:12]}")
        elif host not in kept:
            report.notes["overcap"].append(("text", str(found[slug])))


def _unknown_versions(report: Report) -> None:
    for kind in os_.KINDS:
        manager = os_.model_of(kind)._base_manager
        name = "key" if kind == "promo_group" else "pk"
        odd = (
            manager.filter(structure__has_key="v")
            .exclude(structure__v=os_.VERSION)
            .exclude(os_.not_objects_q(kind))
            .values_list(name, flat=True)
        )
        for key in odd:
            report.notes["version"].append((kind, _ident(os_.Ref(kind, key))))


# ───────── памятка «ПРОПУЩЕНО» (§8.1 №11) ─────────


def _memo_key(schema: str) -> str:
    return os_.SKIPPED_CACHE.format(schema=schema)


def _memo_get(schema: str) -> dict:
    from django.core.cache import cache

    try:
        memo = cache.get(_memo_key(schema))
    except Exception:  # noqa: BLE001 — памятка только ускорение
        logger.warning("m6 migrate: skipped memo unavailable schema=%s", schema)
        return {}
    return memo if isinstance(memo, dict) else {}


def _memo_set(schema: str, memo: dict) -> None:
    from django.core.cache import cache

    try:
        if memo:
            cache.set(_memo_key(schema), memo, SKIPPED_TTL)
        else:
            cache.delete(_memo_key(schema))
    except Exception:  # noqa: BLE001
        logger.warning("m6 migrate: skipped memo not saved schema=%s", schema)


def _stamp(obj, chash: str) -> list:
    return [MEMO_VERSION, chash, str(getattr(obj, "updated_at", "") or "")]


# ───────── запись ─────────


def _locked_config(tenant, chash: str) -> None:
    """Внутри транзакции: строка сайта под блокировкой (`lock_timeout` деплоя) и сверка
    хэша конфига, по которому строился кандидат."""
    from apps.tenants.models import Tenant

    locked = config_migration.lock(Tenant, tenant.pk)
    if config_migration.config_hash(locked.site_config) != chash:
        raise _Stale


def _log_failure(exc, schema: str, kind: str, ident: str) -> None:
    # без `exc_info` и `str(exc)`: DETAIL базы несёт ключи групп и слаги (Р3-S9)
    logger.error(
        "m6 migrate failed: %s schema=%s kind=%s pk=%s", type(exc).__name__, schema, kind, ident
    )


def _write_one(
    tenant,
    config,
    chash: str,
    r: os_.Ref,
    value: dict | None,
    lh: str,
    base: str = EMPTY_LH,
    *,
    born: bool = False,
) -> bool:
    """Одна внешняя транзакция на объект. `value=None` — «наследует» с `lh`. → записано ли
    (False — объект уже не `{}`, удалён или строка занята). Под блокировкой сайта и строки
    объекта старые данные объекта (`page_override`, `page_style`, слаг) перечитываются и
    сверяются с `lh` кандидата: правка владельца между кандидатом и записью — `_Changed`, а не
    копия по старому значению (ревью №7). `base` — отпечаток поля, по которому строился
    кандидат (`{}`; у рождённой `{"v": 1}` — её, M6g1): иначе писатель откажет `DraftConflict`.
    `born` — рождённая «наследует»: пометка `{"v": 1, "lh": …}` без `src` входом писателя по
    `base` (M6g1 G3, G12: та же форма, что запись владельца — откат и `_born` её не берут, иначе
    `--undo` вернул бы `{}` и витрина показала бы мёртвые блоки чужой/старой страницы; пачка
    `mark_inherit_batch` берёт только `{}`)."""
    from django.db import transaction

    with transaction.atomic(durable=True):
        _locked_config(tenant, chash)
        group = r.kind == "promo_group"
        # группа без строки `PromoGroupPage` и «наследует»: строка `{}` создаётся здесь, чтобы
        # пометка легла общим входом с `lh` (ревью №5; иначе вечный остаток `no_lh`)
        obj = os_._lock_object(r, create=group and value is None, trash=True)
        if obj is None and not group:
            return False
        if legacy_hash(config, r, obj) != lh:
            raise _Changed
        if value is None and born:
            os_.write_system(r, None, caller="migrate", base=base, lh=lh)
            return True
        if value is None:
            return bool(os_.mark_inherit_batch(r.kind, [obj.pk], config_hash=lh))
        os_.write_system(r, {**value, "lh": lh}, caller="migrate", src="migrate", base=base)
        return True


def _mark_mass(tenant, state: dict, kind: str, items: list, report: Report) -> None:
    """Объекты без старых данных → «наследует» пачками ≤ `MIGRATE_BATCH` по возрастанию pk;
    каждая пачка — своя внешняя транзакция под блокировкой сайта (Р3-D2). Не помеченные
    пачкой перечитываются: всё ещё `{}` — заняты (`busy`, числом), прочие (своя копия,
    удалён, появились старые данные) — SKIP_CHANGED (ревью №8, №16)."""
    from django.db import OperationalError, transaction

    by_pk = {obj.pk: (r, obj) for r, obj in items if obj is not None}
    pks = sorted(by_pk, key=lambda x: (str(type(x)), x))
    size = os_.MIGRATE_BATCH
    for start in range(0, len(pks), size):
        batch = pks[start : start + size]
        if _out_of_time(state):
            report.left[kind] += len(batch)
            continue
        if state["dry_run"]:
            report.inherit[kind] += len(batch)
            continue
        got: list = []
        for attempt in (0, 1):
            try:
                with transaction.atomic(durable=True):
                    _locked_config(tenant, state["hash"])
                    got = os_.mark_inherit_batch(kind, batch, config_hash=EMPTY_LH)
                break
            except _Stale:
                if attempt:
                    report.busy[kind] += len(batch)
                    batch = []
                    break
                _reload(tenant, state)
                still = [pk for pk in batch if _lh_or_none(state["config"], *by_pk[pk]) == EMPTY_LH]
                gone = set(batch) - set(still)
                report.skipped[SKIP_CHANGED] += [(kind, str(pk)) for pk in batch if pk in gone]
                batch = still
            except OperationalError as exc:
                if not config_migration.is_lock_timeout(exc):
                    raise
                report.busy[kind] += len(batch)
                batch = []
                break
        report.inherit[kind] += len(got)
        done = set(got)
        rest = [pk for pk in batch if pk not in done]
        if rest:
            empty = set(
                _manager(kind).filter(pk__in=rest, structure={}).values_list("pk", flat=True)
            )
            report.busy[kind] += len(empty)
            report.skipped[SKIP_CHANGED] += [(kind, str(pk)) for pk in rest if pk not in empty]


def _lh_or_none(config, r: os_.Ref, obj) -> str | None:
    try:
        return legacy_hash(config, r, obj)
    except _BAD_DATA:
        return None


def _reload(tenant, state: dict) -> None:
    state["config"] = _fresh_config(tenant)
    state["hash"] = config_migration.config_hash(state["config"])
    os_._NORM.__dict__.clear()


def _prepare(state: dict, r: os_.Ref, obj) -> tuple:
    """Кандидат и его запись писателем (вне транзакции). → (значение | None — «наследует»,
    lh) либо исключение проверки."""
    config = state["config"]
    lh = legacy_hash(config, r, obj)
    body = os_.candidate(config, r, obj, legacy=True)
    norm = os_._norm(config)
    value = os_._check(
        r, os_.materialize(r.kind, {**body, "src": "migrate"}), system=True, config=norm
    )
    shared = os_._check(
        r, os_.materialize(r.kind, os_.inherit_body(config, r)), system=True, config=norm
    )
    plain = {k: v for k, v in value.items() if k not in os_.SYSTEM_KEYS}
    if plain == {k: v for k, v in shared.items() if k not in os_.SYSTEM_KEYS}:
        return None, lh
    return plain, lh


def _invalid(state, kind: str, ident: str, exc: Exception, report: Report) -> None:
    report.skipped[SKIP_INVALID].append((kind, ident))
    # только тип: текст SchemaError несёт id блоков, текст прочих — куски конфига (ревью №13)
    logger.warning(
        "m6 migrate skipped: invalid %s schema=%s kind=%s pk=%s",
        type(exc).__name__,
        state["schema"],
        kind,
        ident,
    )


def _render(state, r, obj, shown, report, render_check, verified, born=False) -> str | None:
    """Сверка HTML (`--verify-render`). → причина пропуска, "" — совпало или не сверялось,
    None — пропуск без памятки (занято / сбой рендера, ревью №2). Пара без HTML (страницы
    нет ни до, ни после) — «не сверено» в `notes`, квоту не тратит (ревью №4). У рождённой
    (`born`) HTML «до» — без её старых блоков: сверка — `render_check(..., born=True)`,
    страница с копией отдаётся и несёт блоки копии; иначе — сбой (`render_error`, G6)."""
    from django.db import OperationalError

    kind, ident = r.kind, _ident(r)
    limit = state["verify_render"]
    if render_check is None or (limit is not None and verified[kind] >= limit):
        return ""
    try:
        same = render_check(r, obj, shown, born=True) if born else render_check(r, obj, shown)
    except OperationalError as exc:
        if config_migration.is_lock_timeout(exc):
            report.skipped[SKIP_BUSY].append((kind, ident))
            return None
        _log_failure(exc, state["schema"], kind, ident)
        report.skipped[SKIP_RENDER_ERROR].append((kind, ident))
        return None
    except Exception as exc:  # noqa: BLE001 — сбой рендера не «расхождение»: без памятки
        _log_failure(exc, state["schema"], kind, ident)
        report.skipped[SKIP_RENDER_ERROR].append((kind, ident))
        return None
    if same is None:
        report.notes["render_unverified"].append((kind, ident))
        return ""
    verified[kind] += 1
    return "" if same else SKIP_RENDER


def _one(tenant, state, r, obj, lh, report, render_check, verified) -> None:
    from django.db import OperationalError

    from apps.core.aufbau_draft import DraftConflict
    from apps.core.site_schema import SchemaError

    kind, ident = r.kind, _ident(r)
    born = _is_born(obj)
    memo_key = f"{kind}:{r.key}"
    old = state["memo"].get(memo_key)
    if old is not None and old == _stamp(obj, state["hash"]):
        report.skipped[SKIP_UNCHANGED].append((kind, ident))
        state["new_memo"][memo_key] = old
        return
    if lh in state["claimed"][kind]:
        # хост уже отдан помеченному владельцу (Р3-A8): его мёртвые данные не копируем; и
        # рождённая «наследует» — пометкой с `lh` (G3: иначе вечный остаток `no_lh`)
        report.notes["claimed"].append((kind, ident))
        _commit(tenant, state, r, obj, None, lh, report)
        return
    for attempt in (0, 1):
        try:
            value, lh = _prepare(state, r, obj)
        except (SchemaError, *_BAD_DATA) as exc:
            _invalid(state, kind, ident, exc, report)
            return
        # сверка «до = после» — и у «наследует»: кандидат, потерявший отличие, совпал бы
        # с общей, и пометка молча сменила бы вид страницы. У рождённой «до» — как показал бы
        # старый путь (её старые блоки сейчас не видны — их и возвращает перенос, E1); её
        # старые данные, совпавшие с общей, — пометка с `lh` (G3)
        shown = {"v": os_.VERSION, **(value or {})}
        key = r.key if r.kind == "promo_group" else None
        before = signature(state["config"], kind, obj, key=key, legacy=born)
        after = signature(state["config"], kind, obj, shown, key=key)
        reason = SKIP_SIGNATURE if before != after else ""
        if not reason and value is not None:
            reason = _render(state, r, obj, shown, report, render_check, verified, born)
            if reason is None:
                return
        if reason:
            report.skipped[reason].append((kind, ident))
            state["new_memo"][memo_key] = _stamp(obj, state["hash"])
            return
        if value is not None and kind == "event" and getattr(obj, "series_id", None):
            state["series"][(obj.series_id, os_.fingerprint(value))].append((kind, ident))
        try:
            done = _commit(tenant, state, r, obj, value, lh, report)
        except _Stale:
            if attempt:
                report.skipped[SKIP_BUSY].append((kind, ident))
                return
            _reload(tenant, state)
            continue
        except (_Changed, DraftConflict):
            report.skipped[SKIP_CHANGED].append((kind, ident))
            return
        except SchemaError as exc:
            reason = SKIP_CHANGED if str(exc) == "gone" else SKIP_INVALID
            report.skipped[reason].append((kind, ident))
            return
        except OperationalError as exc:
            if not config_migration.is_lock_timeout(exc):
                raise
            report.skipped[SKIP_BUSY].append((kind, ident))
            return
        if born and done:
            # имя рождённой — в отчёт после записи (G7): копия — «born», пометка — «born_same»
            report.notes["born" if value is not None else "born_same"].append((kind, ident))
        return


def _commit(tenant, state, r, obj, value, lh, report) -> bool:
    """Запись кандидата (`_write_one`). → записано ли (False — SKIP_CHANGED уже в отчёте)."""
    kind, ident = r.kind, _ident(r)
    born = _is_born(obj)
    base = os_.fingerprint(obj.structure) if born else EMPTY_LH
    if not state["dry_run"] and not _write_one(
        tenant, state["config"], state["hash"], r, value, lh, base, born=born
    ):
        report.skipped[SKIP_CHANGED].append((kind, ident))
        return False
    (report.own if value is not None else report.inherit)[kind] += 1
    if value is not None:
        report.owned.append((kind, ident))
    return True


def _step(tenant, state, kind, r, obj, report, render_check, verified, mass: list) -> None:
    """Один объект прохода: старые данные → пустые в массовую пометку, иначе `_one`."""
    from apps.core.aufbau_draft import DraftConflict

    if _out_of_time(state):
        report.left[kind] += 1  # не дошли: повтор шага возьмёт
        return
    ident = _ident(r)
    try:
        lh = legacy_hash(state["config"], r, obj)
    except _BAD_DATA as exc:
        _invalid(state, kind, ident, exc, report)
        return
    if lh == EMPTY_LH:
        if not _is_born(obj):  # рождённая без старых данных уже наследует
            mass.append((r, obj))
        return
    try:
        _one(tenant, state, r, obj, lh, report, render_check, verified)
    except (_Changed, DraftConflict):
        report.skipped[SKIP_CHANGED].append((kind, ident))
    except Exception as exc:  # noqa: BLE001 — сбой объекта не роняет схему (S-9)
        _log_failure(exc, state["schema"], kind, ident)
        report.failed.append((kind, ident, type(exc).__name__))


def _migrate_kind(tenant, state, kind: str, report: Report, render_check, verified) -> None:
    state["claimed"][kind] = _marked_lh(kind, state["config"])
    mass: list = []
    args = (report, render_check, verified, mass)
    for r, obj in _objects(kind):
        _step(tenant, state, kind, r, obj, *args)
    # G7: рождённые — отдельным проходом по конфигу после возможного `_reload` первого;
    # битый конфиг — пропуск «invalid» на вид, массовая пометка `{}` идёт
    try:
        born = _born(kind, state["config"])
    except _BAD_DATA as exc:
        _invalid(state, kind, "-", exc, report)
        born = ()
    for r, obj in born:
        _step(tenant, state, kind, r, obj, *args)
    _mark_mass(tenant, state, kind, mass, report)


def migrate_schema(
    tenant,
    *,
    dry_run: bool = False,
    render_check: Callable | None = None,
    verify_render: int | None = 3,
    deadline: float | None = None,
) -> Report:
    """Перенос одной схемы (сайт соединения). `render_check(ref, obj, value) -> bool | None`
    — сверка HTML до и после (команда даёт помощник рендера; None — страницы нет, не
    сверено), не больше `verify_render` сверенных объектов на вид (None — все). Транзакцию не
    открывает: каждая запись — своя внешняя (`durable`), вызов внутри чужой транзакции —
    `RuntimeError` (Р3-D3). Сбой вида не останавливает остальные; памятка и сброс кэша —
    в `finally`: записанные копии без сброса не остаются (ревью №6). `deadline` — момент
    `time.monotonic()`, после которого объекты не начинаются: начатый доигрывает, прочие —
    `left` (ревью O2 №3: схема не держит ops-блокировку дольше срока шага); их записи
    памятки пропусков теряются — повтор пересверит их заново (лишняя работа, не «Готово»)."""
    _assert_outermost()
    schema = getattr(tenant, "schema_name", "") or ""
    report = Report(schema=schema, dry_run=dry_run)
    state = {
        "schema": schema,
        "dry_run": dry_run,
        "verify_render": verify_render,
        "memo": _memo_get(schema),
        "new_memo": {},
        "series": defaultdict(list),
        "claimed": {},
        "deadline": deadline,
    }
    _reload(tenant, state)
    try:
        try:
            _scan_hosts(state["config"], os_._norm(state["config"]), report)
            _unknown_versions(report)
        except Exception as exc:  # noqa: BLE001 — отчёт о хостах не останавливает перенос
            _log_failure(exc, schema, "-", "-")
            report.failed.append(("-", "-", type(exc).__name__))
        verified: Counter = Counter()
        for kind in os_.KINDS:
            try:
                _migrate_kind(tenant, state, kind, report, render_check, verified)
            except Exception as exc:  # noqa: BLE001 — сбой вида не роняет остальные виды
                _log_failure(exc, schema, kind, "-")
                report.failed.append((kind, "-", type(exc).__name__))
        for (_series, _fp), items in state["series"].items():
            if len(items) > 1:
                report.notes["series"] += items
    finally:
        if not dry_run:
            _memo_set(schema, state["new_memo"])
            if report.written:
                report.bumped = bool(
                    config_migration.bump(schema, label="migrate_object_structures")
                )
    return report


def _assert_outermost() -> None:
    """Ранний отказ внутри чужой транзакции — до любых чтений (запись всё равно откажет
    на `atomic(durable=True)`)."""
    from django.db import transaction

    with transaction.atomic(durable=True):
        pass


# ───────── откат (§8.3) и остаток ─────────


def undo_schema(tenant) -> Report:
    """`--undo`: «наследует от переноса» — пачками (`unmark_batch`), одна строка аудита на
    схему и вид; копии от переноса — по одной, только при совпавшем `lh`."""
    schema = getattr(tenant, "schema_name", "") or ""
    report = Report(schema=schema)
    # M6b3.1 R2: памятка пропусков снимается с откатом — повторный перенос сверяет заново, а не
    # пишет «SKIPPED unchanged» по отметке, поставленной до отката
    _memo_set(schema, {})
    try:
        _undo_objects(tenant, schema, report)
    finally:
        # M6b3.1 L1: перенос без `run_locked`, шедший параллельно, мог записать памятку уже
        # после очистки — снимается и после прохода
        _memo_set(schema, {})
    return report


def _undo_objects(tenant, schema: str, report: Report) -> None:
    from django.db import transaction

    from apps.audit.services import audit_event
    from apps.core.aufbau_draft import DraftConflict
    from apps.core.site_schema import SchemaError

    config = _fresh_config(tenant)
    for kind in os_.KINDS:
        manager = os_.model_of(kind)._base_manager
        marked = manager.filter(structure__src="migrate")
        plain = list(
            marked.exclude(structure__has_key="rows").order_by("pk").values_list("pk", flat=True)
        )
        if plain:
            done = os_.unmark_batch(kind, plain)
            if done:
                report.undone[kind] += done
            if len(plain) > done:
                report.left[kind] += len(plain) - done
            audit_event(
                action="m6_migrate_undo",
                resource_type=kind,
                resource_id=schema,
                actor="migrate_object_structures",
                context={"rows": done},
                tenant_schema=schema,
            )
        # O2 (19-claim-kinds): строка, ставшая системной страницей (`text_system_slugs`), —
        # не объект своей структуры: писатель откажет `gone`, копия висела бы в `left`; её
        # копия остаётся — заметкой-сведением в выводе (ревью O2 №5), код выхода не меняет
        system = os_.not_objects_q(kind)
        copies = marked.filter(structure__has_key="rows")
        if system:
            report.notes["system"] += [
                (kind, str(pk))
                for pk in copies.filter(system).order_by("pk").values_list("pk", flat=True)
            ]
        copies = copies.exclude(system).order_by("pk")
        for obj in copies.iterator(chunk_size=os_.MIGRATE_BATCH):
            r = os_.ref(kind, obj)
            ident = _ident(r)
            now = _lh_or_none(config, r, obj)
            if now is None:
                report.notes["invalid"].append((kind, ident))
                report.left[kind] += 1
                continue
            if now != obj.structure.get("lh"):
                report.notes["lh_mismatch"].append((kind, ident))
                report.left[kind] += 1
                continue
            try:
                with transaction.atomic(durable=True):
                    base = os_.fingerprint(obj.structure)
                    os_.write_system(r, None, caller="undo", src="migrate", base=base)
                    back = os_.unmark_batch(kind, [obj.pk])
                    if not back:
                        raise DraftConflict()
            except (DraftConflict, SchemaError):
                report.left[kind] += 1
                continue
            except Exception as exc:  # noqa: BLE001 — сбой объекта не роняет схему
                _log_failure(exc, schema, kind, ident)
                report.failed.append((kind, ident, type(exc).__name__))
                report.left[kind] += 1
                continue
            report.undone[kind] += 1
            audit_event(
                action="m6_migrate_undo",
                resource_type=kind,
                resource_id=f"{schema}:{ident}",
                actor="migrate_object_structures",
                tenant_schema=schema,
            )


def residue_schema(tenant) -> Report:
    """`--residue`: объекты `{}` со старыми данными; помеченные, у которых старые данные
    есть и их отпечаток не `lh` (нет `lh` — любые старые данные — остаток, Р3-D8);
    мёртвые хосты — числом (`dead_hosts`)."""
    schema = getattr(tenant, "schema_name", "") or ""
    report = Report(schema=schema)
    config = _fresh_config(tenant)
    for kind in os_.KINDS:
        for r, obj in _objects(kind):
            now = _lh_or_none(config, r, obj)
            if now != EMPTY_LH:
                report.residue.append((kind, _ident(r), "legacy" if now else "invalid"))
        if kind == "promo_group":
            rows = os_.model_of(kind).objects.filter(structure__has_key="v")
        else:
            rows = _manager(kind).filter(structure__has_key="v")  # без системных (R11)
        for obj in rows.order_by("pk").iterator(chunk_size=os_.MIGRATE_BATCH):
            r = os_.ref(kind, obj)
            now = _lh_or_none(config, r, obj)
            if now is None:
                report.residue.append((kind, _ident(r), "invalid"))
                continue
            if now == EMPTY_LH:
                continue
            lh = obj.structure.get("lh") if isinstance(obj.structure, dict) else None
            if not isinstance(lh, str):
                report.residue.append((kind, _ident(r), "no_lh"))
            elif lh != now:
                report.residue.append((kind, _ident(r), "lh"))
    dead = os_.dead_hosts(config)
    if dead:
        report.notes["dead_host"].append(str(len(dead)))
    return report
