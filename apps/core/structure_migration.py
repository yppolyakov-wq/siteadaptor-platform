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

Отчёт и журнал — без текстов бизнеса: только схема, вид, pk (у группы — md5 ключа).
"""

from __future__ import annotations

import logging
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
#: отпечаток «старых данных нет» — `lh` массовой пометки
EMPTY_LH = os_.fingerprint({})

# причины «ПРОПУЩЕНО»
SKIP_SIGNATURE = "signature"  # подпись вида до и после разошлась
SKIP_RENDER = "render"  # HTML страницы до и после разошёлся (`--verify-render`)
SKIP_INVALID = "invalid"  # кандидат не прошёл проверку писателя / потолок
SKIP_BUSY = "busy"  # сайт занят (lock_timeout) или конфиг менялся дважды
SKIP_CHANGED = "changed"  # объект изменился под блокировкой (своя копия, удалён)
SKIP_UNCHANGED = "unchanged"  # памятка: пропущен раньше, с тех пор без изменений
SKIP_ERROR = "error"  # сбой записи (тип ошибки — в журнале)


class _Stale(Exception):
    """Конфиг сайта под блокировкой не тот, по которому строился кандидат."""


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
    хоста, свой код шаблона, запись группы в `promo_groups`. Пустые части не входят."""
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
        groups = cfg.get("promo_groups")
        entry = groups.get(r.key) if isinstance(groups, dict) else None
        if entry:
            data["group"] = entry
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


def signature(config, kind: str, obj, value: dict | None = None, *, key=None) -> tuple:
    """Подпись вида страницы: видимые разделы по порядку, вид раскладки, значения настроек,
    последовательность блоков с данными и текстами на каждом языке. `value=None` — как
    страница показывается сейчас (старый путь у `{}`), иначе — страница копии `value`.
    `key` — ключ группы акций без строки `PromoGroupPage` (`obj=None`)."""
    norm = os_._norm(config)
    r = os_.ref(kind, obj if obj is not None else (key or ""))
    target = r.key if (kind == "promo_group" and obj is None) else obj
    # страница копии — черновиком превью этого же объекта (без записи и без подмены поля)
    # (`value` без строк — «наследует»: сброс черновика)
    draft = None
    if value is not None:
        code = os_.code_of(r, obj)
        draft = {"code": code, "copy": value} if "rows" in value else {"code": code, "reset": True}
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
    model = os_.model_of(kind)
    if kind in TRASH_KINDS:
        return model.all_objects
    return model.objects


def _objects(kind: str) -> list:
    """`(Ref, объект | None)` вида со `structure == {}` — без блокировок, одним запросом
    (у группы — живые ключи и их строки `PromoGroupPage`)."""
    if kind != "promo_group":
        rows = _manager(kind).filter(structure={}).order_by("pk")
        return [(os_.Ref(kind, o.pk), o) for o in rows]
    pages = {p.key: p for p in os_.model_of(kind).objects.all()}
    out = []
    for key in sorted({k for k, _label in os_._live_groups()}):
        page = pages.get(key)
        if page is None or page.structure == {}:
            out.append((os_.Ref(kind, key), page))
    return out


def _marked_lh(kind: str) -> set:
    """`lh` объектов вида, уже помеченных переносом (§8.1 №10) — один запрос."""
    manager = os_.model_of(kind)._base_manager
    found = manager.filter(structure__src="migrate", structure__has_key="lh").values_list(
        "structure__lh", flat=True
    )
    return {x for x in found if isinstance(x, str) and x != EMPTY_LH}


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


def _unknown_versions(report: Report) -> None:
    for kind in os_.KINDS:
        manager = os_.model_of(kind)._base_manager
        name = "key" if kind == "promo_group" else "pk"
        odd = (
            manager.filter(structure__has_key="v")
            .exclude(structure__v=os_.VERSION)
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
    return [chash, str(getattr(obj, "updated_at", "") or "")]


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


def _write_one(tenant, chash: str, r: os_.Ref, value: dict | None, lh: str) -> bool:
    """Одна внешняя транзакция на объект. `value=None` — «наследует» с `lh`. → записано ли
    (False — объект уже не `{}` или строка занята)."""
    from django.db import transaction

    with transaction.atomic(durable=True):
        _locked_config(tenant, chash)
        if value is None:
            if r.kind == "promo_group" and os_.group_page(r.key) is None:
                os_.write_system(r, None, caller="migrate", src="migrate", base=EMPTY_LH)
                return True
            pk = r.key if r.kind != "promo_group" else os_.group_page(r.key).pk
            return bool(os_.mark_inherit_batch(r.kind, [pk], config_hash=lh))
        os_.write_system(r, {**value, "lh": lh}, caller="migrate", src="migrate", base=EMPTY_LH)
        return True


def _mark_mass(tenant, state: dict, kind: str, items: list, report: Report) -> None:
    """Объекты без старых данных → «наследует» пачками ≤ `MIGRATE_BATCH` по возрастанию pk;
    каждая пачка — своя внешняя транзакция под блокировкой сайта (Р3-D2)."""
    from django.db import OperationalError, transaction

    pks = sorted((obj.pk for _r, obj in items if obj is not None), key=lambda x: (str(type(x)), x))
    size = os_.MIGRATE_BATCH
    for start in range(0, len(pks), size):
        batch = pks[start : start + size]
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
                    report.skipped[SKIP_BUSY] += [(kind, str(pk)) for pk in batch]
                    batch = []
                    break
                _reload(tenant, state)
                by_pk = {obj.pk: (r, obj) for r, obj in items if obj is not None}
                batch = [pk for pk in batch if legacy_hash(state["config"], *by_pk[pk]) == EMPTY_LH]
            except OperationalError as exc:
                if not config_migration.is_lock_timeout(exc):
                    raise
                report.skipped[SKIP_BUSY] += [(kind, str(pk)) for pk in batch]
                batch = []
                break
        if got:
            report.inherit[kind] += len(got)
        if len(batch) > len(got):
            report.busy[kind] += len(batch) - len(got)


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


def _one(tenant, state, r, obj, report, render_check, verified: Counter) -> None:
    from django.db import OperationalError

    from apps.core.aufbau_draft import DraftConflict
    from apps.core.site_schema import SchemaError

    kind, ident = r.kind, _ident(r)
    memo_key = f"{kind}:{r.key}"
    old = state["memo"].get(memo_key)
    if old is not None and old == _stamp(obj, state["hash"]):
        report.skipped[SKIP_UNCHANGED].append((kind, ident))
        state["new_memo"][memo_key] = old
        return
    lh = legacy_hash(state["config"], r, obj)
    if lh != EMPTY_LH and lh in state["claimed"][kind]:
        # хост уже отдан помеченному владельцу (Р3-A8): его мёртвые данные не копируем
        report.notes["claimed"].append((kind, ident))
        _commit(tenant, state, r, obj, None, lh, report)
        return
    for attempt in (0, 1):
        try:
            value, lh = _prepare(state, r, obj)
        except (SchemaError, ValueError, TypeError, KeyError) as exc:
            report.skipped[SKIP_INVALID].append((kind, ident))
            logger.warning(
                "m6 migrate skipped: invalid %s(%s) schema=%s kind=%s pk=%s",
                type(exc).__name__,
                exc if isinstance(exc, SchemaError) else "",
                state["schema"],
                kind,
                ident,
            )
            return
        # сверка «до = после» — и у «наследует»: кандидат, потерявший отличие, совпал бы
        # с общей, и пометка молча сменила бы вид страницы
        shown = {"v": os_.VERSION, **(value or {})}
        key = r.key if r.kind == "promo_group" else None
        before = signature(state["config"], kind, obj, key=key)
        after = signature(state["config"], kind, obj, shown, key=key)
        reason = SKIP_SIGNATURE if before != after else ""
        limit = state["verify_render"]
        if (
            not reason
            and value is not None
            and render_check is not None
            and (limit is None or verified[kind] < limit)
        ):
            verified[kind] += 1
            if not render_check(r, obj, shown):
                reason = SKIP_RENDER
        if reason:
            report.skipped[reason].append((kind, ident))
            state["new_memo"][memo_key] = _stamp(obj, state["hash"])
            return
        if value is not None and kind == "event" and getattr(obj, "series_id", None):
            state["series"][(obj.series_id, os_.fingerprint(value))].append((kind, ident))
        try:
            _commit(tenant, state, r, obj, value, lh, report)
            return
        except _Stale:
            if attempt:
                report.skipped[SKIP_BUSY].append((kind, ident))
                return
            _reload(tenant, state)
        except DraftConflict:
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


def _commit(tenant, state, r, obj, value, lh, report) -> None:
    kind, ident = r.kind, _ident(r)
    if not state["dry_run"] and not _write_one(tenant, state["hash"], r, value, lh):
        report.skipped[SKIP_CHANGED].append((kind, ident))
        return
    (report.own if value is not None else report.inherit)[kind] += 1
    if value is not None:
        report.owned.append((kind, ident))


def migrate_schema(
    tenant,
    *,
    dry_run: bool = False,
    render_check: Callable | None = None,
    verify_render: int | None = 3,
) -> Report:
    """Перенос одной схемы (сайт соединения). `render_check(ref, obj, value) -> bool` — сверка
    HTML до и после (команда даёт помощник рендера), не больше `verify_render` объектов на
    вид (None — все). Транзакцию не открывает: каждая запись — своя внешняя (`durable`),
    вызов внутри чужой транзакции — `RuntimeError` (Р3-D3)."""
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
    }
    _reload(tenant, state)
    _scan_hosts(state["config"], os_._norm(state["config"]), report)
    _unknown_versions(report)
    verified: Counter = Counter()
    for kind in os_.KINDS:
        state["claimed"][kind] = _marked_lh(kind)
        mass = []
        for r, obj in _objects(kind):
            if legacy_hash(state["config"], r, obj) == EMPTY_LH:
                mass.append((r, obj))
                continue
            try:
                _one(tenant, state, r, obj, report, render_check, verified)
            except Exception as exc:  # noqa: BLE001 — сбой объекта не роняет схему (S-9)
                _log_failure(exc, schema, kind, _ident(r))
                report.failed.append((kind, _ident(r), type(exc).__name__))
        _mark_mass(tenant, state, kind, mass, report)
    for (_series, _fp), items in state["series"].items():
        if len(items) > 1:
            report.notes["series"] += items
    if not dry_run:
        _memo_set(schema, state["new_memo"])
        if report.written:
            report.bumped = True
            config_migration.bump(schema, label="migrate_object_structures")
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
    from django.db import transaction

    from apps.audit.services import audit_event
    from apps.core.aufbau_draft import DraftConflict
    from apps.core.site_schema import SchemaError

    schema = getattr(tenant, "schema_name", "") or ""
    report = Report(schema=schema)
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
        for obj in marked.filter(structure__has_key="rows").order_by("pk"):
            r = os_.ref(kind, obj)
            ident = _ident(r)
            if legacy_hash(config, r, obj) != obj.structure.get("lh"):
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
    return report


def residue_schema(tenant) -> Report:
    """`--residue`: объекты `{}` со старыми данными; помеченные, у которых старые данные
    есть и их отпечаток не `lh` (нет `lh` — любые старые данные — остаток, Р3-D8);
    мёртвые хосты — числом (`dead_hosts`)."""
    schema = getattr(tenant, "schema_name", "") or ""
    report = Report(schema=schema)
    config = _fresh_config(tenant)
    for kind in os_.KINDS:
        for r, obj in _objects(kind):
            if legacy_hash(config, r, obj) != EMPTY_LH:
                report.residue.append((kind, _ident(r), "legacy"))
        if kind == "promo_group":
            rows = os_.model_of(kind).objects.filter(structure__has_key="v")
        else:
            rows = _manager(kind).filter(structure__has_key="v")
        for obj in rows.order_by("pk"):
            r = os_.ref(kind, obj)
            now = legacy_hash(config, r, obj)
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
