# FB-33 32b1 — передача: замки и точка записи спроектированы, код писателей не начат (2026-12-22)

Сессия дошла до потолка контекста (T-68). **В ветке нет ни кода 32b1, ни замков:** замки красные, по заданию пушатся вместе с правкой, поэтому
лежат здесь. Файл удалить коммитом закрытия 32b1.

## Сделано / осталось
- Сделано: документы «этап D отложен» (`e9beece`); разведка всех писателей 32b1; замки написаны и прогнаны — 38 красных, 28 зелёных
  (красные — из-за отсутствия `config_write` и нынешнего поведения писателей); проект модуля (ниже) — **ни разу не запускался**.
- Осталось: внести файлы ниже, сканер 31d, писателей, `codemap.py --core-index`, строку `docs/project-memory.md` §3 рядом с `status_labels.py`,
  статус в `task-catalog.md`, `preflight.py --slice`, коммиты (замки отдельно), пуш.

## Находка, которой нет в плане
`seo_settings_view` **и без гонки** стирает `seo.pages`: узел `seo` собирается из формы целиком, а заголовки текстовых страниц пишет экран «Seiten»
(`content_pages.py::save_page_seo`). Любое сохранение экрана SEO теряет их. Правка — в 32b1 (замок `test_s32b1_seo_save_keeps_page_titles_without_any_race`).
Установлено чтением кода; прогон красный, но причина падения именно этого замка по тексту ошибки не просмотрена.

## `apps/core/config_write.py` (новый)
```python
"""FB-33 32b1: одна точка точечной записи `Tenant.site_config` — под блокировкой строки.

Зачем: `request.tenant` прочитан в начале запроса. Писатель, который меняет в нём свой ключ и кладёт
конфиг целиком, молча отменяет всё, что за это время записала соседняя вкладка (или бот, или Celery).
Здесь конфиг читается ПОСЛЕ блокировки, поэтому теряться нечему.

    def mutate(row):
        put(row.site_config, view, "sales_views", kind)

    update_config(request.tenant, mutate)

Правила для `mutate(row)`:
- `row` — свежая строка бизнеса; `row.site_config` — всегда свой dict, его можно менять на месте.
  Можно менять и другие столбцы `row` — запишутся только изменённые;
- узел считать ТОЛЬКО из `row`: посчитанный снаружи теряет соседа внутри того же ключа;
- без загрузки файлов, сети и `messages` — строка заблокирована; старый файл удалять в
  `transaction.on_commit` (внутри `mutate` он сработает после записи);
- вернуть `SKIP` — менять нечего, записи нет;
- не звать других писателей `site_config` этого бизнеса: внешняя копия затрёт их запись. Вложенный
  `update_config` — исключение `NestedConfigWrite`, прямую запись отсюда не видно.

Порядок блокировок: строка бизнеса — первой, прочие строки — после неё (`platform_bot/links.py`).
Внутри чужой блокировки той же строки безопасно (одна транзакция), но объект, прочитанный снаружи до
вызова, после него сохранять нельзя.
"""

from contextvars import ContextVar
from copy import deepcopy

from django.db import transaction

#: `mutate` вернул это — записи нет
SKIP = object()

_active: ContextVar[frozenset] = ContextVar("config_write_active", default=frozenset())


class NestedConfigWrite(RuntimeError):
    """`update_config` внутри `mutate` того же бизнеса — ошибка в коде, а не в данных."""


def update_config(tenant, mutate) -> bool:
    """Применить `mutate` к свежей строке бизнеса и записать; True — запись была.

    После успешной записи изменённые столбцы переносятся в `tenant` (обычно `request.tenant`); сбой или
    `SKIP` оставляют его прежним. `normalize` не навязывается: конфиг пишется как есть. Запись — `save`,
    не `.update()`: на `post_save` держится сброс кэша витрины.

    Объект без `pk` (панель дизайна, несохранённый бизнес) — `mutate` на нём самом, без базы."""
    pk = getattr(tenant, "pk", None)
    key = ("obj", id(tenant)) if pk is None else ("pk", pk)
    if key in _active.get():
        raise NestedConfigWrite(f"update_config внутри mutate того же бизнеса: {key[1]}")
    token = _active.set(_active.get() | {key})
    try:
        if pk is None:
            tenant.site_config = _own_dict(tenant.site_config)
            return mutate(tenant) is not SKIP
        row, columns = _write(pk, mutate)
    finally:
        _active.reset(token)
    for column in columns:
        setattr(tenant, column, getattr(row, column))
    return bool(columns)


def _write(pk, mutate):
    from apps.tenants.models import Tenant

    with transaction.atomic():
        row = Tenant.objects.select_for_update().get(pk=pk)
        row.site_config = _own_dict(row.site_config)
        others = [
            f.attname
            for f in Tenant._meta.concrete_fields
            if not f.primary_key and f.attname not in ("site_config", "updated_at")
        ]
        # repr, а не ==: в JSON-столбцах `1` и `True` — разные значения, и правка на месте видна
        before = {name: repr(getattr(row, name)) for name in others}
        if mutate(row) is SKIP:
            return row, []
        changed = [name for name in others if repr(getattr(row, name)) != before[name]]
        columns = ["site_config", *changed, "updated_at"]
        row.save(update_fields=columns)
    return row, columns


def _own_dict(raw) -> dict:
    return deepcopy(raw) if isinstance(raw, dict) else {}


def put(config: dict, value, *path: str) -> None:
    """Записать `value` по пути ключей; пустое снимает ключ, а за ним и опустевшие узлы.

    Узлы по пути копируются, соседи внутри них целы; узел не-словарь считается пустым."""
    key, *rest = path
    if rest:
        node = config.get(key)
        node = dict(node) if isinstance(node, dict) else {}
        put(node, value, *rest)
        value = node
    if value:
        config[key] = value
    else:
        config.pop(key, None)
```
Проверить: `save(update_fields=[…"partner_id"…])` — Django ждёт имя поля `partner`; для `ForeignKey` в `update_fields` класть `f.name`, а переносить в
`tenant` — `f.attname` (32b1 `partner` не меняет, но интерфейс общий).

## Писатели (номера строк — `e9beece`, `apps/core/views.py`)
`messages` — после `update_config`, не внутри.
- `finder_settings` (1686): `questions` из POST — снаружи; `fnd` — из `row.site_config["finder"]`; `preset_tree(row)`; `normalize_finder(fnd)` → `put(…, "finder")`.
- `seo_settings_view` (4933): `templates` и `allow_ai` из POST; узел = свежий `seo` + они (снять `allow_ai`, если разрешено) → `normalize_seo` сохранит `pages`.
- `set_presence_view` (5058): `put(row.site_config, {"mode": …} | None, "presence")`.
- `verkaeufe_view_set` (5359): `put(…, view, "sales_views", kind)`. `board_settings` (5678): `put(…, board, "board")`.
- `status_manager_save` (6345, 6423): шаблон — `status_presets.merge(row.site_config, row.business_type)`, не изменилось → `SKIP` и `messages.info`; основная ветка —
  `stored` и весь расчёт `defs`/`edges` от `row`; `owner` (`has_perm`) — снаружи. `_set_status_config` (6288) заменить на `put` и удалить.
- `sortiment_view_set` (6599): `put(…, "liste" | None, "sortiment_view")`.
- `status_labels.save_labels`: `put(…, node, "status_labels", kind)`; `transition_rules.save`: `put(…, rules, "transitions", kind)`.
- `_save_notify_matrix` — сверено по коду: конфиг читается после `select_for_update` в `notifications_settings`, исключение верно.

## Сканер 31d (`test_fb33_s31d_config_writers.py`)
- Запись — вызов `update_config(…)` голым именем или `config_write.update_config(…)`; `Channel.update_config` (публикации) — НЕ запись.
- Вложенная функция, имя которой передано в `update_config` тем же писателем, — часть писателя: её записи и вызовы правил фото относить к нему.
- `_writers()`: фильтр по тексту файла + `update_config`. `ALLOWED` + `apps/core/config_write.py::_write` («сама точка записи; зовущих проверяет сканер»).
- В `test_s31d_scanner_sees_every_write_form` добавить строки `"update_config(t, mutate)"` и `"config_write.update_config(t, mutate)"`; новый замок:
```python
def test_s32b1_mutate_belongs_to_the_writer_and_other_update_config_is_ignored():
    """`mutate` внутри писателя — та же запись, а не второй писатель; правило фото в нём считается.
    `Channel.update_config` (публикации) — про другой конфиг."""
    src = (
        "def f(t):\n"
        "    def mutate(row):\n        row.site_config['a'] = keep_photo_url(1, 2)\n"
        "    def other(row):\n        row.site_config['a'] = 1\n"
        "    update_config(t, mutate)\n"
        "def g(c):\n    Channel.update_config(c.pk, lambda x: x.update(a=1))\n"
    )
    got = {name: guarded for name, (_line, guarded) in _scan(ast.parse(src)).items()}
    assert got == {"f": True, "f.other": False}
```

## `apps/core/tests/test_fb33_s32b_config_write.py` (новый)
Против прогнанной версии исправлена стадия доски: было `label_new`, стадии — `intake`, `in_progress`, `done`, `terminal` (поэтому `board` в замке сбоя был зелёным зря).
```python
"""FB-33 32b1: одна точка точечной записи `site_config` — `core/config_write.py::update_config`.

Дефект класса `31-config-stale-writers`: писатель брал конфиг из `request.tenant` (начало запроса)
и клал его целиком — правка соседней вкладки терялась, в том числе внутри того же ключа (H4).
"""

import json
from types import SimpleNamespace
from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.core.tests.test_fb33_s30d_photo_writers import _req
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _raw(tenant) -> dict:
    return Tenant.objects.get(pk=tenant.pk).site_config


def _stale(old: dict, fresh: dict, **kw) -> Tenant:
    """Бизнес, каким его держит запрос: в базе уже лежит `fresh` из другой вкладки."""
    tenant = TenantFactory(schema_name="public", slug="s32b", name="C", site_config=old, **kw)
    Tenant.objects.filter(pk=tenant.pk).update(site_config=fresh)
    return tenant


# --- писатели среза -------------------------------------------------------------------------


def _view(name, path, data, *args):
    def run(tenant):
        from apps.core import views

        req = _req(path, data, tenant)
        resp = getattr(views, name)(req, *args)
        assert resp.status_code == 302
        return req

    return run


def _labels(tenant):
    from apps.core import status_labels

    status_labels.save_labels(tenant, "order", ["new"], _req("/x", {"label_new": "Neu!"}, tenant))


def _rules(tenant):
    from apps.core import transition_rules

    transition_rules.save(tenant, "order", _req("/x", {}, tenant))  # все не-danger сняты


QUESTIONS = [
    {"key": "q1", "label": "Wofür?", "chips": [{"key": "c1", "label": "Fest", "match": {}}]}
]
OWN_DEF = {
    "code": "packen",
    "label": "Packen",
    "role": "active",
    "stage": "in_progress",
    "blocks_capacity": True,
    "counts_in_reports": True,  # флаг выставлен через конфиг, роль его не даёт
    "revenue_recognized": True,
}
EDGE = {"src": "packen", "dst": "done"}

#: имя → (писатель, свежие соседи ВНУТРИ того же ключа, что писатель обязан записать)
#: «соседи» и «записано» — {путь через точку: значение}
WRITERS = {
    "finder-toggle": (
        _view("finder_settings", "/f/", {"enabled": "1"}),
        {"finder.questions": QUESTIONS},
        {"finder.enabled": True},
    ),
    "finder-questions": (
        _view("finder_settings", "/f/", {"action": "load_preset"}),
        {"finder.enabled": True},
        {},
    ),
    "seo": (
        _view("seo_settings_view", "/s/", {"title_home": "Titel", "allow_ai": "on"}),
        {"seo.pages": {"info": {"title": "Über uns"}}},
        {"seo.templates": {"home": {"title": "Titel"}}},
    ),
    "presence": (
        _view("set_presence_view", "/p/", {"mode": "on"}),
        {},
        {"presence": {"mode": "on"}},
    ),
    "sales-view": (
        _view("verkaeufe_view_set", "/v/", {"kind": "order", "view": "liste"}),
        {"sales_views.booking": "board"},
        {"sales_views.order": "liste"},
    ),
    "board": (
        _view("board_settings", "/b/", {"label_intake": "Eingang"}),
        {},
        {"board.labels": {"intake": "Eingang"}},
    ),
    "status-manager": (
        _view("status_manager_save", "/m/", {"new_label": "Wartet"}, "order"),
        {"status_defs.booking": [OWN_DEF], "status_edges.booking": [EDGE]},
        {},
    ),
    "status-preset": (
        _view("status_manager_save", "/m/", {"load_preset": "1"}, "job"),
        {"status_defs.booking": [OWN_DEF]},
        {},
    ),
    "sortiment-view": (
        _view("sortiment_view_set", "/o/", {"view": "liste"}),
        {},
        {"sortiment_view": "liste"},
    ),
    "status-labels": (
        _labels,
        {"status_labels.booking": {"pending": "Angefragt"}},
        {"status_labels.order": {"new": "Neu!"}},
    ),
    "transitions": (_rules, {"transitions.booking": {"pending": []}}, {}),
}


def _at(cfg, path):
    for key in path.split("."):
        cfg = cfg[key]
    return cfg


def _tree(pairs: dict) -> dict:
    out = {}
    for path, value in pairs.items():
        *parents, last = path.split(".")
        node = out
        for key in parents:
            node = node.setdefault(key, {})
        node[last] = value
    return out


@pytest.mark.parametrize("name", WRITERS)
def test_s32b1_writer_keeps_a_parallel_write(name):
    run, neighbours, written = WRITERS[name]
    fresh = {"about_text": "Neu", **_tree(neighbours)}
    tenant = _stale({"about_text": "Alt"}, fresh, business_type="werkstatt")
    with CaptureQueriesContext(connection) as ctx:
        run(tenant)
    cfg = _raw(tenant)
    assert cfg["about_text"] == "Neu", "чужой ключ"
    for path, value in neighbours.items():
        assert _at(cfg, path) == value, f"свежий сосед {path}"
    for path, value in written.items():
        assert _at(cfg, path) == value, path
    assert cfg != fresh, "писатель ничего не записал"
    # тот же запрос дальше видит записанное
    assert tenant.site_config == cfg
    reads = [
        q["sql"]
        for q in ctx.captured_queries
        if "site_config" in q["sql"] and q["sql"].startswith("SELECT")
    ]
    assert reads and "FOR UPDATE" in reads[0], "конфиг читается под блокировкой строки"


@pytest.mark.parametrize("name", WRITERS)
def test_s32b1_failed_write_leaves_the_request_config(name):
    run = WRITERS[name][0]
    tenant = _stale({"about_text": "Alt"}, {"about_text": "Neu"}, business_type="werkstatt")
    with mock.patch.object(Tenant, "save", side_effect=RuntimeError("db")):
        with pytest.raises(RuntimeError):
            run(tenant)
    assert tenant.site_config == {"about_text": "Alt"}
    assert _raw(tenant) == {"about_text": "Neu"}


def test_s32b1_seo_save_keeps_page_titles_without_any_race():
    """`seo.pages` пишет экран «Seiten»; форма SEO его не показывает и не должна стирать."""
    cfg = {"seo": {"pages": {"info": {"title": "Über uns"}}, "allow_ai": False}}
    tenant = _stale(cfg, cfg)
    WRITERS["seo"][0](tenant)
    assert _raw(tenant)["seo"] == {
        "templates": {"home": {"title": "Titel"}},
        "pages": {"info": {"title": "Über uns"}},
    }


def test_s32b1_status_flags_come_from_the_fresh_row():
    """Прежний деф при неизменной роли — из свежей строки, а не из начала запроса."""
    old = {"status_defs": {"order": [{**OWN_DEF, "counts_in_reports": False}]}}
    tenant = _stale(old, {"status_defs": {"order": [OWN_DEF]}})
    data = {"custom_code": "packen", "label_packen": "Einpacken", "role_packen": "active"}
    _view("status_manager_save", "/m/", data, "order")(tenant)
    assert _raw(tenant)["status_defs"]["order"] == [{**OWN_DEF, "label": "Einpacken"}]


def test_s32b1_complete_preset_writes_nothing():
    from apps.jobs import status_presets

    done, _changed = status_presets.merge({}, "werkstatt")
    tenant = _stale({}, done, business_type="werkstatt")
    with CaptureQueriesContext(connection) as ctx:
        WRITERS["status-preset"][0](tenant)
    assert not [q for q in ctx.captured_queries if q["sql"].startswith("UPDATE")]


# --- общая точка ----------------------------------------------------------------------------


def _set(key, value):
    def mutate(row):
        row.site_config[key] = value

    return mutate


def test_s32b1_update_config_writes_only_changed_columns():
    from apps.core.config_write import update_config

    tenant = _stale({}, {"a": 1})
    Tenant.objects.filter(pk=tenant.pk).update(city="Solingen")
    tenant.name = "Ungespeichert"  # правка запроса, которую никто не просил писать

    def mutate(row):
        row.site_config["b"] = 2
        row.primary_color = "#112233"

    with CaptureQueriesContext(connection) as ctx:
        assert update_config(tenant, mutate) is True
    [sql] = [q["sql"] for q in ctx.captured_queries if q["sql"].startswith("UPDATE")]
    assert '"primary_color"' in sql and '"updated_at"' in sql
    assert '"name" =' not in sql and '"city" =' not in sql
    row = Tenant.objects.get(pk=tenant.pk)
    assert (row.site_config, row.primary_color) == ({"a": 1, "b": 2}, "#112233")
    assert (row.city, row.name) == ("Solingen", "C")
    assert (tenant.site_config, tenant.primary_color) == ({"a": 1, "b": 2}, "#112233")
    assert tenant.updated_at == row.updated_at
    assert tenant.name == "Ungespeichert"


def test_s32b1_update_config_sees_type_only_changes_in_json_columns():
    """`1 == True` в Python, но в JSON это разные значения — столбец обязан записаться."""
    from apps.core.config_write import update_config

    tenant = TenantFactory(schema_name="public", slug="s32t", delivery_zones=[{"on": 1}])

    def mutate(row):
        row.delivery_zones[0]["on"] = True

    update_config(tenant, mutate)
    assert Tenant.objects.get(pk=tenant.pk).delivery_zones[0]["on"] is True


def test_s32b1_skip_writes_nothing_and_keeps_the_request_object():
    from apps.core.config_write import SKIP, update_config

    tenant = _stale({"a": 1}, {"a": 2})

    def mutate(row):
        row.site_config["b"] = 3
        return SKIP

    with CaptureQueriesContext(connection) as ctx:
        assert update_config(tenant, mutate) is False
    assert not [q for q in ctx.captured_queries if q["sql"].startswith("UPDATE")]
    assert tenant.site_config == {"a": 1}
    assert _raw(tenant) == {"a": 2}


def test_s32b1_nested_update_of_the_same_business_is_an_error():
    from apps.core.config_write import NestedConfigWrite, update_config

    tenant = _stale({}, {"a": 1})

    def outer(row):
        update_config(tenant, _set("inner", 1))

    with pytest.raises(NestedConfigWrite):
        update_config(tenant, outer)
    assert _raw(tenant) == {"a": 1}
    # отметка снята и после ошибки: следующая запись работает
    assert update_config(tenant, _set("b", 2)) is True
    assert _raw(tenant) == {"a": 1, "b": 2}


def test_s32b1_nested_update_of_another_business_is_allowed():
    from apps.core.config_write import update_config

    one = TenantFactory(schema_name="public", slug="s32one", site_config={})
    two = SimpleNamespace(pk=None, site_config={})

    def outer(row):
        update_config(two, _set("x", 1))
        row.site_config["y"] = 1

    update_config(one, outer)
    assert (two.site_config, _raw(one)) == ({"x": 1}, {"y": 1})


@pytest.mark.parametrize("make", [lambda c: SimpleNamespace(site_config=c), None])
def test_s32b1_object_without_pk_never_touches_the_database(make):
    from apps.core.config_write import SKIP, NestedConfigWrite, update_config

    source = {"design": {"look": "a"}}
    obj = make(source) if make else TenantFactory.build(site_config=source)

    def mutate(row):
        row.site_config["design"]["look"] = "b"
        row.primary_color = "#000000"

    with CaptureQueriesContext(connection) as ctx:
        assert update_config(obj, mutate) is True
        with pytest.raises(NestedConfigWrite):
            update_config(obj, lambda row: update_config(row, mutate))
        assert update_config(obj, lambda row: SKIP) is False
    assert not ctx.captured_queries
    assert (obj.site_config, obj.primary_color) == ({"design": {"look": "b"}}, "#000000")
    assert source == {"design": {"look": "a"}}, "чужой словарь на месте не правится"


@pytest.mark.parametrize("broken", [[], "x"])
def test_s32b1_broken_config_becomes_a_dict_for_mutate(broken):
    from apps.core.config_write import update_config

    tenant = _stale({}, broken)
    update_config(tenant, _set("a", 1))
    assert _raw(tenant) == {"a": 1}


def test_s32b1_write_drops_the_storefront_cache():
    from apps.core import pagecache
    from apps.core.config_write import update_config

    tenant = _stale({}, {})
    with mock.patch.object(pagecache, "bump_storefront_cache", return_value=True) as bump:
        update_config(tenant, _set("a", 1))
    bump.assert_called_with(tenant.schema_name)


def test_s32b1_put_is_presence_minimal_at_any_depth():
    from apps.core.config_write import put

    shared = {"order": {"new": "Neu"}}
    cfg = {"labels": shared, "junk": "x"}
    put(cfg, {"pending": "Da"}, "labels", "booking")
    assert cfg["labels"] == {"order": {"new": "Neu"}, "booking": {"pending": "Da"}}
    assert shared == {"order": {"new": "Neu"}}, "вложенный узел копируется"
    put(cfg, {}, "labels", "booking")
    put(cfg, None, "labels", "order")
    put(cfg, {}, "missing", "x")
    put(cfg, 1, "junk", "a")
    assert json.dumps(cfg) == '{"junk": {"a": 1}}'
```

## Подсказки для 32b2–32b4
- 32b2: `_studio_write` — `mutate(row)` со слиянием верхних ключей: «начало запроса» — `request.tenant.site_config`, «свежее» — `row.site_config`; правило
  фото — от `row`. `_guard_photos` шлёт `messages` — собрать отказ в `mutate`, сообщить после. Файлы — `transaction.on_commit` внутри `mutate`.
- 32b3: `return SKIP` вместо сравнения снаружи; другие столбцы менять на `row` — попадут в запись сами.
- 32b4: `apply_bundle`/`apply_look`/`_apply` — чистые функции над `row`, одна `update_config` снаружи; вложенный вызов упадёт `NestedConfigWrite`, в том числе
  у объекта без `pk`; `design_result` передаёт чужой словарь — точка копирует его.

## Вопросы ревьюеру (в 32-ABR)
1. `update_config` пишет `site_config` всегда, даже если `mutate` ничего не изменил и не вернул `SKIP` (как нынешние писатели). Верно ли не сравнивать самому?
2. Перенос в `request.tenant` — после выхода из `atomic` точки, но до коммита ВНЕШНЕЙ транзакции, если она есть. Откат внешней оставит в памяти незаписанное. Приемлемо?
3. `status_manager_save`: свой статус того же вида, добавленный соседней вкладкой, форма по-прежнему удаляет (его нет в `custom_code`, хотя `del_<код>` не прислан).
   Оставлено как было — сохранять такие статусы?
4. Отметка вложенности — `ContextVar`: достаточно ли для потоков web и Celery?
