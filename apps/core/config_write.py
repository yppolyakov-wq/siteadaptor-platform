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
        # no_key: вставки со ссылкой на бизнес не ждут; писатели строки ждут друг друга, как при
        # `FOR UPDATE` (и того, кто взял полную блокировку)
        row = Tenant.objects.select_for_update(no_key=True).get(pk=pk)
        row.site_config = _own_dict(row.site_config)
        # имя поля — для `update_fields`, столбец — для сравнения и переноса: у ForeignKey они разные,
        # а чтение связи через имя поля стоило бы запроса
        others = {
            f.name: f.attname
            for f in Tenant._meta.concrete_fields
            if not f.primary_key and f.name not in ("site_config", "updated_at")
        }
        # repr, а не ==: в JSON-столбцах `1` и `True` — разные значения, и правка на месте видна
        before = {name: repr(getattr(row, attname)) for name, attname in others.items()}
        if mutate(row) is SKIP:
            return row, []
        changed = [n for n, attname in others.items() if repr(getattr(row, attname)) != before[n]]
        row.save(update_fields=["site_config", *changed, "updated_at"])
    return row, ["site_config", *(others[n] for n in changed), "updated_at"]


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
