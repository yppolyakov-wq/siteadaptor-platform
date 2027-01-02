"""FB-33 31d (AB-M7): замок точек записи `Tenant.site_config`.

Перечень ключей фото (30d) не видел нового писателя целиком — здесь смена механизма (T-70): AST
находит КАЖДУЮ функцию, пишущую конфиг бизнеса, и требует либо правила адреса фото
(`_studio_write`, `guard_photo_urls`, …), либо строки белого списка с причиной.

Белый список — для писателей, которые адрес фото из чужого ввода не кладут: свой ключ, своя
загрузка, код проекта, перенос уже сохранённого. Писатель, который кладёт присланный адрес, —
правится (правило), а не вписывается сюда.

Чего сканер не видит: `save()` без `update_fields` после правки словаря по ссылке; конфиг,
переданный под другим именем (`Tenant(**data)`); `update_config`, положенный в переменную или
`partial`; правило проверяется на функцию целиком, а не на каждую её запись.

32b1: вызов `config_write.update_config(…)` — тоже запись; функция `mutate`, переданная в него из
того же писателя, — часть писателя, а не второй писатель.

32b4: второй вопрос тому же перечню — ОТКУДА конфиг. Писатель идёт через точку (`update_config`,
`_studio_write`, `_studio_update`) либо стоит в `OWN_WRITE` с причиной; `OWN_LOCK` — сам берёт
блокировку. Отдельно ход данных: в запись не попадает `site_config`, прочитанный вне блокировки.
Не видно: конфиг, прочитанный помощником (`helper(request.tenant)`), и решение «только если пусто»,
принятое по нему до блокировки, — это держат поведенческие замки 32b.
"""

import ast
import textwrap
from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.core.tests.test_fb33_s30d_photo_writers import EVIL, _cfg, _notes, _req
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

ROOT = Path(dj_settings.BASE_DIR)
KEY = "site_config"

#: вызов в теле функции = правило адреса фото применено (`_guard_photos` и `_guard_draft_photos` —
#: обёртки `guard_photo_urls` во `views.py`, 31c1/31c2; обёртки стережёт отдельный замок ниже)
GUARDS = {
    "_studio_write",
    "_studio_update",
    "guard_photo_urls",
    "keep_photo_url",
    "check_photo_url",
    "_guard_photos",
    "_guard_draft_photos",
}

#: «путь::функция» → почему писателю правило адреса фото не нужно
ALLOWED = {
    "apps/booking/team_link.py::link": "id мастера у человека команды (FB-34.11); не фото",
    "apps/booking/views.py::no_show_rule_save": "ключ booking: числа и флаги",
    "apps/booking/views.py::table_rules_save": "ключ booking: правила столов",
    "apps/catalog/forms.py::_drop_dead_category_host": "только удаляет хост удалённой категории",
    "apps/core/assistant_actions.py::_write_page": "ключ настройки страницы, page_settings; не фото",
    "apps/core/assistant_actions.py::_write_page._after_commit": "копия записанного в память",
    "apps/core/aufbau_draft.py::commit": "адрес фото — только из шаблона блока, правило в mutate(add tpl:); отзывы — home_texts.put",
    "apps/core/aufbau_draft.py::_own_commit": "копия записанного в память",
    "apps/core/aufbau_draft.py::_write_named_keys": "именованные ключи окна: FAQ, шапка, SEO",
    "apps/events/genres.py::save": "имя, цвет и перевод жанров (FB-34.70.1); не фото",
    "apps/core/banners.py::set_home": "список id баннеров",
    "apps/core/banners.py::delete": "убирает id баннера",
    "apps/core/banners.py::import_legacy": "id баннеров; фото — перенос сохранённых слайдов",
    "apps/core/banners.py::undo_legacy": "убирает id баннеров",
    "apps/core/config_write.py::_write": "сама точка записи; зовущих проверяет сканер",
    "apps/core/config_write.py::update_config": "та же точка: объект без pk — своя копия в памяти",
    "apps/core/config_migration.py::write_with_snapshot": "перенос формы сохранённого конфига",
    "apps/core/config_migration.py::undo": "возврат своего снимка переноса",
    "apps/core/content_pages.py::retarget_menus": "ссылки меню на переименованную страницу",
    "apps/core/content_pages.py::save_page_seo": "SEO-тексты страницы",
    "apps/core/content_pages.py::move_page_blocks": "сохранённые блоки под новым адресом страницы",
    "apps/core/design_page.py::_save_design_settings": "оси вида, цвета и флаги",
    "apps/core/directions.py::set_state": "ключ directions",
    "apps/core/management/commands/readiness_report.py::stamp_exempt": "ключ readiness",
    "apps/core/media_registry.py::write_back_alt": "только alt сохранённых фото",
    "apps/core/next_steps.py::hide": "ключ скрытых подсказок",
    "apps/core/object_structure.py::purge_ghost_hosts": "только удаляет хосты без объекта",
    "apps/core/object_structure.py::copy_blocks": "копия сохранённых блоков",
    "apps/core/offer_batch.py::choose_directions": "ключ onboarding",
    "apps/core/offer_batch.py::confirm": "ключ onboarding",
    "apps/core/page_axes_migration.py::renderer.at": "копия в памяти для сверки рендера",
    "apps/core/page_settings.py::write_many": "оси страниц из реестра; адресов фото нет",
    "apps/core/page_settings.py::write": "оси страниц из реестра; адресов фото нет",
    "apps/core/sell_questions.py::_mark": "ключ verkauf",
    "apps/core/setup_steps.py::apply_business_type": "пресеты кода: анкета и статусы",
    "apps/core/setup_steps.py::save_hero": "hero_image — только своя загрузка",
    "apps/core/setup_steps.py::_post_menu": "вид меню и готовые пункты, без картинок",
    "apps/core/setup_steps.py::_post_category": "пресет раскладки",
    "apps/core/setup_steps.py::_post_about": "тексты «О нас» и пресет кода",
    "apps/core/setup_steps.py::_post_detail": "вид карточки и скрытые разделы",
    "apps/core/site_schema.py::apply": "адрес фото — только из шаблона блока, правило в mutate(add tpl:)",
    "apps/core/status_labels.py::save_labels": "ключ status_labels",
    "apps/core/transition_rules.py::save": "ключ transitions",
    "apps/core/views.py::save_on_site": "ключ payment_on_site",
    "apps/core/views.py::finder_settings": "ключ finder: вопросы и ответы",
    "apps/core/views.py::_structure_is_stale": "только снимает ключи _draft*",
    "apps/core/views.py::_studio_store": "сама точка записи; зовущих сканер проверяет отдельно",
    "apps/core/views.py::site_cblock_photo_edit": "своя загрузка, сверена photo_url_ok (29c)",
    "apps/core/views.py::seo_settings_view": "ключ seo",
    "apps/core/views.py::set_presence_view": "ключ presence",
    "apps/core/views.py::verkaeufe_view_set": "ключ sales_views",
    "apps/core/views.py::board_settings": "ключ board",
    "apps/core/views.py::status_manager_save": "ключи status_defs и status_edges",
    "apps/core/views.py::sortiment_view_set": "ключ sortiment_view",
    "apps/core/views.py::_save_notify_matrix": "ключ notify",
    "apps/imports/cscart.py::apply_about": "текст «О нас» без HTML",
    "apps/imports/cscart.py::apply_legal": "столбцы Impressum (USt-IdNr. и др.), конфиг не меняет",
    "apps/imports/cscart.py::apply_design": "фото сайта скачаны к себе (_save_image)",
    "apps/imports/site/apply.py::apply_profile": "текст «О нас» без HTML",
    "apps/imports/views.py::_enable_eintrag": "ключ profile",
    "apps/inventory/views.py::_write_config_key": "складской ключ, значение проверяет вьюха",
    "apps/jobs/views.py::anfrage_form_settings": "ключ anfrage: поля формы",
    "apps/orders/views.py::save_pickup_slots": "ключ pickup_slots",
    "apps/platform_bot/links.py::_write_mirror": "ключ notify: привязка чата",
    "apps/platform_bot/links.py::bind": "копия записанного _write_mirror",
    "apps/platform_bot/links.py::unbind": "копия записанного _write_mirror",
    "apps/platform_bot/links.py::claim_for_tenant_bot": "копия записанного _write_mirror",
    "apps/platform_bot/links.py::disconnect": "копия записанного _write_mirror",
    "apps/platform_bot/links.py::release_user": "копия записанного _write_mirror",
    "apps/platform_bot/links.py::complete_pending": "копия записанного _write_mirror",
    "apps/promotions/views.py::promo_type_save": "ключ promo_groups: тексты и вид группы",
    "apps/stays/settings_actions.py::card_amenities": "ключ stay_card_amenities",
    "apps/telegram/notify.py::_save_notify_node": "ключ notify; зовут только тесты",
    "apps/telegram/notify.py::owner_deep_link": "копия записанного _write_mirror",
    "apps/tenants/demo.py::_seed_demo": "демо-фото из static проекта (demo_image_url)",
    "apps/tenants/demo.py::clear_demo": "снимает демо-значения",
    "apps/tenants/demo_fingerprint.py::stamp": "ключ отпечатка демо",
    "apps/tenants/demo_kits.py::_hosts_to_structures": "подмена в памяти, возвращается",
    "apps/tenants/demo_kits.py::_mark_legacy_groups": "подмена в памяти, возвращается",
    "apps/tenants/demo_kits.py::apply_kit": "фото кита — из static проекта (demo_image_url)",
    "apps/tenants/onboarding.py::set_sentence": "ключ onboarding",
    "apps/tenants/onboarding.py::set_had": "ключ onboarding",
    "apps/tenants/onboarding.py::change_state": "ключ onboarding",
    "apps/tenants/services.py::_new_tenant": "новый бизнес: пресеты кода",
    "apps/tenants/services.py::start_quick_provisioning": "новый бизнес: profile и notify",
    "apps/tenants/sitetemplates.py::_write": "шаблон, Look или сборка из кода проекта, фото в них нет",
}


#: сами берут блокировку строки (`select_for_update`), читают и пишут под ней — проверяется ниже
OWN_LOCK = {
    "apps/booking/views.py::no_show_rule_save",
    "apps/booking/views.py::table_rules_save",
    "apps/catalog/forms.py::_drop_dead_category_host",
    "apps/core/aufbau_draft.py::_own_commit",
    "apps/core/banners.py::set_home",
    "apps/core/banners.py::delete",
    "apps/core/banners.py::import_legacy",
    "apps/core/banners.py::undo_legacy",
    "apps/core/content_pages.py::retarget_menus",
    "apps/core/content_pages.py::save_page_seo",
    "apps/core/content_pages.py::move_page_blocks",
    "apps/core/directions.py::set_state",
    "apps/core/management/commands/readiness_report.py::stamp_exempt",
    "apps/core/next_steps.py::hide",
    "apps/core/object_structure.py::purge_ghost_hosts",
    "apps/core/object_structure.py::copy_blocks",
    "apps/core/offer_batch.py::choose_directions",
    "apps/core/offer_batch.py::confirm",
    "apps/core/sell_questions.py::_mark",
    "apps/core/site_schema.py::apply",
    "apps/core/views.py::save_on_site",
    "apps/core/views.py::_structure_is_stale",
    "apps/core/views.py::site_cblock_photo_edit",
    "apps/core/views.py::menu_builder_view",
    "apps/inventory/views.py::_write_config_key",
    "apps/jobs/views.py::anfrage_form_settings",
    "apps/tenants/demo_fingerprint.py::stamp",
    "apps/tenants/onboarding.py::set_sentence",
    "apps/tenants/onboarding.py::set_had",
}

#: «путь::функция» → почему запись мимо точки и мимо проверки хода данных
OWN_WRITE = {
    "apps/core/config_write.py::_write": "сама точка",
    "apps/core/config_write.py::update_config": "объект без pk — в памяти; перенос записанного",
    "apps/core/views.py::_studio_store": "запись объекта; её аргумент сканер проверяет у зовущих",
    # строку заблокировал вызывающий
    "apps/core/assistant_actions.py::_write_page": "бизнес заблокирован пакетом, строка перечитана",
    "apps/core/assistant_actions.py::_write_page._after_commit": "копия записанного в память",
    "apps/core/aufbau_draft.py::_write_named_keys": "`locked` из `_own_commit`",
    "apps/platform_bot/links.py::_write_mirror": "строку дают зовущие из `_lock`",
    # блокировка своя, из запроса — не данные конфига
    "apps/core/aufbau_draft.py::commit": "из запроса только `gate` — проверка допустимости",
    "apps/core/page_settings.py::write": "из запроса только `gate` — проверка допустимости",
    "apps/core/page_settings.py::write_many": "из запроса только `gate` — проверка допустимости",
    "apps/core/views.py::site_preview_draft": "черновик из тела — в `_draft`, прочее из строки",
    "apps/core/config_migration.py::write_with_snapshot": "сверка отпечатка под блокировкой",
    "apps/core/config_migration.py::undo": "сверка отпечатка под блокировкой (`lock_row`)",
    # копия записанного `_write_mirror` в объект вызывающего
    "apps/platform_bot/links.py::bind": "копия записанного _write_mirror",
    "apps/platform_bot/links.py::unbind": "копия записанного _write_mirror",
    "apps/platform_bot/links.py::claim_for_tenant_bot": "копия записанного _write_mirror",
    "apps/platform_bot/links.py::disconnect": "копия записанного _write_mirror",
    "apps/platform_bot/links.py::release_user": "копия записанного _write_mirror",
    "apps/platform_bot/links.py::complete_pending": "копия записанного _write_mirror",
    "apps/telegram/notify.py::owner_deep_link": "копия записанного _write_mirror",
    # ключ notify: вызывающий держит блокировку либо это тест
    "apps/core/views.py::_save_notify_matrix": "бизнес перечитан и заблокирован в notifications_view",
    "apps/telegram/notify.py::_save_notify_node": "зовут только тесты",
    # новый бизнес и память
    "apps/tenants/services.py::_new_tenant": "новый бизнес, строки ещё нет",
    "apps/tenants/services.py::start_quick_provisioning": "новый бизнес, другой вкладки нет",
    "apps/tenants/demo_kits.py::apply_kit": "демо-бизнес платформы, кабинета рядом нет",
    "apps/tenants/demo_kits.py::_hosts_to_structures": "подмена в памяти, возвращается",
    "apps/tenants/demo_kits.py::_mark_legacy_groups": "подмена в памяти, возвращается",
    "apps/core/page_axes_migration.py::renderer.at": "копия в памяти для сверки рендера",
}


def _is_key(node) -> bool:
    return isinstance(node, ast.Constant) and node.value == KEY


def _has_key(node) -> bool:
    return any(_is_key(n) for n in ast.walk(node))


def _rooted(node) -> bool:
    """`x.site_config` и любая глубина `x.site_config[…][…]`."""
    while isinstance(node, ast.Subscript):
        node = node.value
    return isinstance(node, ast.Attribute) and node.attr == KEY


def _call_name(node) -> str:
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _is_update_config(node) -> bool:
    """`update_config(…)` или `config_write.update_config(…)`; `Channel.update_config` — не наш."""
    if not isinstance(node, ast.Call) or _call_name(node) != "update_config":
        return False
    if isinstance(node.func, ast.Name):
        return True
    owner = node.func.value
    return (owner.attr if isinstance(owner, ast.Attribute) else getattr(owner, "id", "")) == (
        "config_write"
    )


def _plain_names(tree):
    """`from … import update_config as save` и `import config_write as cw` — под своими именами."""
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                real = a.name.rsplit(".", 1)[-1]
                if a.asname and real in ("update_config", "config_write"):
                    names[a.asname] = real
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in names:
            node.id = names[node.id]
    return tree


def _mutators(func) -> set[str]:
    """Имена, переданные в `update_config` телом самой функции (без вложенных функций)."""
    names, queue = set(), list(ast.iter_child_nodes(func))
    while queue:
        node = queue.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if _is_update_config(node):
            args = [*node.args, *(k.value for k in node.keywords)]
            names |= {a.id for a in args if isinstance(a, ast.Name)}
        queue.extend(ast.iter_child_nodes(node))
    return names


def _targets(node) -> list:
    if isinstance(node, (ast.Assign, ast.Delete)):
        flat = []
        for t in node.targets:
            flat.extend(t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t])
        return flat
    if isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        return [node.target]
    return []


def _writes_config(node) -> bool:
    for target in _targets(node):
        if _rooted(target):
            return True
        value = getattr(node, "value", None)  # update_fields = ["site_config", …]
        if isinstance(target, ast.Name) and "fields" in target.id and value is not None:
            if _has_key(value):
                return True
    if not isinstance(node, ast.Call):
        return False
    name = _call_name(node)
    if name in ("_studio_write", "_studio_update", "_studio_store") or _is_update_config(node):
        return True
    for kw in node.keywords:
        if kw.arg == KEY and name != "SimpleNamespace":  # заменитель для рендера — не запись
            return True
        if kw.arg in ("update_fields", "defaults", "create_defaults") and _has_key(kw.value):
            return True
        if kw.arg is None and isinstance(kw.value, ast.Dict):  # update(**{"site_config": …})
            if any(k is not None and _is_key(k) for k in kw.value.keys):
                return True
    if name in ("insert", "append", "extend", "add", "setattr", "__setattr__", "bulk_update"):
        if any(_has_key(a) for a in [*node.args, *(k.value for k in node.keywords)]):
            return True
    return (
        name in ("update", "setdefault", "pop", "clear")
        and isinstance(node.func, ast.Attribute)
        and _rooted(node.func.value)
    )


def _scan(tree) -> dict[str, tuple[int, bool]]:
    """{имя функции с внешними через точку: (строка первой записи, применено ли правило)}."""
    lines: dict[str, int] = {}
    calls: dict[str, set] = {}

    def walk(node, path, mutators=frozenset()):
        for child in ast.iter_child_nodes(node):
            inner, passed = path, mutators
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if isinstance(child, ast.ClassDef):
                    inner, passed = [*path, child.name], frozenset()
                else:
                    if child.name not in mutators:  # `mutate` писателя — часть писателя
                        inner = [*path, child.name]
                    passed = _mutators(child)
            where = ".".join(inner) or "<module>"
            if _writes_config(child):
                lines.setdefault(where, child.lineno)
            if isinstance(child, ast.Call):
                calls.setdefault(where, set()).add(_call_name(child))
            walk(child, inner, passed)

    walk(_plain_names(tree), [])
    return {w: (line, bool(calls.get(w, set()) & GUARDS)) for w, line in lines.items()}


def _writers() -> dict[str, tuple[int, bool]]:
    out = {}
    for path in sorted((ROOT / "apps").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if "/tests/" in rel or "/migrations/" in rel:
            continue
        src = path.read_text(encoding="utf-8")
        if KEY not in src and "_studio_" not in src and "update_config" not in src:
            continue
        for name, found in _scan(ast.parse(src)).items():
            out[f"{rel}::{name}"] = found
    return out


# --- 32b4: запись только от свежей строки -------------------------------------------------------

#: свои помощники блокировки: возвращают заблокированную строку бизнеса
LOCK_HELPERS = {"select_for_update", "_lock", "_lock_tenant"}

#: правка словаря или списка на месте
EDITS = {"update", "setdefault", "append", "extend", "insert", "__setitem__"}


def _is_point(node) -> bool:
    """Запись идёт через общую точку, которая сама читает строку под блокировкой."""
    if not isinstance(node, ast.Call):
        return False
    return _is_update_config(node) or _call_name(node) in ("_studio_write", "_studio_update")


def _own_nodes(func):
    """Узлы функции в порядке кода, без вложенных функций."""
    for child in ast.iter_child_nodes(func):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield child
        yield from _own_nodes(child)


def _names(node) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _root(node):
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


class _Flow:
    """Какие имена держат заблокированную строку, а какие — конфиг, прочитанный без блокировки."""

    def __init__(self, locked=(), stale=()):
        self.locked, self.stale = set(locked), set(stale)
        self.live: set[str] = set()  # `cfg = row.site_config` — правка cfg и есть правка строки

    def is_stale(self, node) -> bool:
        # `_studio_merge(своё, база, свежее)` — своё поверх свежей строки; без неё запись красная
        if isinstance(node, ast.Call) and _call_name(node) == "_studio_merge":
            return self.is_stale(node.args[-1])
        if _names(node) & self.stale:
            return True
        return any(
            isinstance(n, ast.Attribute)
            and n.attr == KEY
            and isinstance(n.ctx, ast.Load)
            and _root(n) not in self.locked
            for n in ast.walk(node)
        )

    def takes_lock(self, node) -> bool:
        calls = {_call_name(n) for n in ast.walk(node) if isinstance(n, ast.Call)}
        return bool(calls & LOCK_HELPERS)

    def bind(self, names, value) -> None:
        locked = self.takes_lock(value) or (isinstance(value, ast.Name) and value.id in self.locked)
        stale = not locked and self.is_stale(value)
        for name in names:
            (self.locked.add if locked else self.locked.discard)(name)
            (self.stale.add if stale else self.stale.discard)(name)
            live = _rooted(value) and _root(value) in self.locked
            (self.live.add if live else self.live.discard)(name)

    def edit(self, node) -> bool:
        """`cfg["a"] = старое`, `cfg.update(старое)`, `put(cfg, старое, …)`: портит `cfg`;
        True — `cfg` и есть конфиг заблокированной строки."""
        owner, values = None, []
        if isinstance(node, ast.Assign):
            owner = next((_root(t) for t in node.targets if isinstance(t, ast.Subscript)), None)
            values = [node.value]
        elif isinstance(node, ast.Call) and _call_name(node) == "put" and node.args:
            owner, values = _root(node.args[0]), node.args[1:]
        elif isinstance(node, ast.Call) and _call_name(node) in EDITS:
            owner, values = _root(node.func), [*node.args, *(k.value for k in node.keywords)]
        if owner is None or owner in self.locked or not any(map(self.is_stale, values)):
            return False
        self.stale.add(owner)
        return owner in self.live


def _written(node) -> list:
    """Значения, которые узел кладёт в `site_config`, и объекты, которые он сохраняет."""
    if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
        if any(_rooted(t) for t in _targets(node)) and node.value is not None:
            return [node.value]
        return []
    if not isinstance(node, ast.Call):
        return []
    name = _call_name(node)
    out = [kw.value for kw in node.keywords if kw.arg == KEY and name != "SimpleNamespace"]
    for kw in node.keywords:
        if kw.arg in ("defaults", None) and isinstance(kw.value, ast.Dict):
            pairs = zip(kw.value.keys, kw.value.values, strict=True)
            out += [v for k, v in pairs if k is not None and _is_key(k)]
    if name in ("setattr", "__setattr__") and any(_is_key(a) for a in node.args):
        out.append(node.args[-1])
    if name == "_studio_store":  # (объект, новый конфиг, текущий)
        out += node.args[1:2]
    if name == "put" and node.args and _rooted(node.args[0]):
        out += node.args[1:]
    if name in EDITS and isinstance(node.func, ast.Attribute):
        if _rooted(node.func.value):
            out += [*node.args, *(k.value for k in node.keywords)]
    return out


def _saves_unlocked(node, flow) -> bool:
    """`x.save(update_fields=[… "site_config" …])`, где `x` прочитан без блокировки."""
    return (
        isinstance(node, ast.Call)
        and _call_name(node) == "save"
        and isinstance(node.func, ast.Attribute)
        and any(k.arg == "update_fields" and _has_key(k.value) for k in node.keywords)
        and _root(node.func.value) not in flow.locked
    )


def _stale_writes(tree) -> dict[str, int]:
    """{функция: строка} — в базу уходит то, что взято из конфига вызывающего вне блокировки."""
    bad: dict[str, int] = {}

    def visit(func, path, flow):
        where = ".".join(path)
        mutators = set()
        for node in _own_nodes(func):
            if _is_point(node):
                args = [*node.args, *(k.value for k in node.keywords)]
                mutators |= {a.id for a in args if isinstance(a, ast.Name)}
                for lam in (a for a in args if isinstance(a, ast.Lambda)):
                    inner = _Flow(flow.locked | {a.arg for a in lam.args.args}, flow.stale)
                    for n in ast.walk(lam):
                        if any(inner.is_stale(v) for v in _written(n)):
                            bad.setdefault(where, n.lineno)
        for node in _own_nodes(func):
            if any(flow.is_stale(v) for v in _written(node)) or _saves_unlocked(node, flow):
                bad.setdefault(where, node.lineno)
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                flow.bind([t.id for t in _targets(node) if isinstance(t, ast.Name)], node.value)
            elif isinstance(node, (ast.For, ast.comprehension)):
                flow.bind(_names(node.target), node.iter)
            elif isinstance(node, ast.NamedExpr):
                flow.bind([node.target.id], node.value)
            if flow.edit(node):
                bad.setdefault(where, node.lineno)
        inner_funcs(func, path, flow, mutators)

    def inner_funcs(node, path, flow, mutators=frozenset()):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                inner_funcs(child, [*path, child.name], _Flow())
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                params = {a.arg for a in [*child.args.args, *child.args.kwonlyargs]}
                own = params if child.name in mutators else set()
                scope = _Flow((flow.locked - params) | own, flow.stale - params)
                visit(child, path if own else [*path, child.name], scope)
            else:
                inner_funcs(child, path, flow, mutators)

    inner_funcs(_plain_names(tree), [], _Flow())
    return bad


@pytest.mark.parametrize(
    "line",
    [
        "t.site_config = cfg",
        "a, t.site_config = 1, cfg",
        "t.site_config['a'] = 1",
        "t.site_config['a']['b'] = 1",
        "t.site_config |= cfg",
        "t.site_config: dict = cfg",
        "del t.site_config['a']",
        "t.site_config.update(a=1)",
        "t.site_config.setdefault('a', 1)",
        "Tenant.objects.filter(pk=1).update(site_config=cfg)",
        "Tenant.objects.create(site_config=cfg)",
        "Tenant.objects.update_or_create(pk=1, defaults={'site_config': cfg})",
        "Tenant.objects.filter(pk=1).update(**{'site_config': cfg})",
        "Tenant(site_config=cfg)",
        "t.save(update_fields=['site_config', 'updated_at'])",
        "update_fields = ['site_config']",
        "update_fields.insert(1, 'site_config')",
        "changed.append('site_config')",
        "Tenant.objects.bulk_update(rows, ['site_config'])",
        "Tenant.objects.bulk_update(rows, fields=['site_config'])",
        "setattr(t, 'site_config', cfg)",
        "_studio_write(request, cfg)",
        "_studio_update(request, change)",
        "_studio_store(t, cfg, cur)",
        "update_config(t, mutate)",
        "config_write.update_config(t, mutate)",
    ],
)
def test_s31d_scanner_sees_every_write_form(line):
    found = _scan(ast.parse(f"class A:\n    def f(self):\n        {line}\n"))
    assert list(found) == ["A.f"], line


def test_s31d_scanner_ignores_reads_and_requires_a_guard_in_the_same_function():
    for line in (
        "cfg = t.site_config",
        "x = dict(t.site_config or {}).get('a')",
        "Tenant.objects.only('site_config').get(pk=1)",
        "SimpleNamespace(site_config=cfg)",
        "t.save(update_fields=['name'])",
    ):
        assert _scan(ast.parse(f"def f():\n    {line}\n")) == {}, line
    src = (
        "def f():\n    guard_photo_urls(a, b)\n"
        "    def g():\n        t.site_config = a\n"
        "def h():\n    siteconfig.guard_photo_urls(a, b)\n    t.site_config = a\n"
    )
    got = {name: guarded for name, (_line, guarded) in _scan(ast.parse(src)).items()}
    assert got == {"f.g": False, "h": True}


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


def test_s31d_config_writers_guard_photo_urls():
    writers = _writers()
    assert len(writers) > 80, "сканер ослеп"
    unknown = {
        where: line
        for where, (line, guarded) in writers.items()
        if not guarded and where not in ALLOWED
    }
    assert not unknown, (
        "новая запись site_config: применить правило адреса фото (`_studio_write` / "
        f"`guard_photo_urls`) или вписать причину в ALLOWED: {unknown}"
    )
    dead = [w for w in ALLOWED if w not in writers or writers[w][1]]
    assert not dead, f"мёртвые строки белого списка: {dead}"
    assert all(reason.strip() for reason in ALLOWED.values())


def test_s31d_guard_wrappers_really_guard():
    """Обёртки из GUARDS сами зовут правило — иначе замок выше держался бы на имени."""
    tree = ast.parse((ROOT / "apps/core/views.py").read_text(encoding="utf-8"))
    bodies = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    for wrapper, rule in (
        ("_guard_photos", "guard_photo_urls"),
        ("_guard_draft_photos", "_guard_photos"),
        ("_studio_update", "_guard_photos"),
        ("_studio_write", "_studio_update"),
    ):
        calls = {_call_name(n) for n in ast.walk(bodies[wrapper]) if isinstance(n, ast.Call)}
        assert rule in calls, wrapper


def _pointed(tree) -> set[str]:
    """Функции, зовущие точку записи (вложенная `mutate` — часть писателя)."""
    out = set()

    def walk(node, path):
        for child in ast.iter_child_nodes(node):
            named = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            if _is_point(child):
                out.add(".".join(path))
            walk(child, [*path, child.name] if named else path)

    walk(_plain_names(tree), [])
    return out


def _locks(tree) -> set[str]:
    """Функции, которые сами берут блокировку строки бизнеса."""
    out = set()

    def walk(node, path):
        for child in ast.iter_child_nodes(node):
            named = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            if isinstance(child, ast.Call) and _call_name(child) == "select_for_update":
                who = ast.unparse(child)
                if "Tenant" in who or "type(tenant)" in who:
                    out.add(".".join(path))
            walk(child, [*path, child.name] if named else path)

    walk(tree, [])
    return out


def _across_apps(find) -> set[str]:
    out = set()
    for path in sorted((ROOT / "apps").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        src = path.read_text(encoding="utf-8")
        if "/tests/" in rel or "/migrations/" in rel:
            continue
        if KEY in src or "_studio_" in src or "update_config" in src:
            out |= {f"{rel}::{name}" for name in find(ast.parse(src))}
    return out


def test_s32b4_every_writer_goes_through_a_locked_point():
    writers = set(_writers())
    pointed = _across_apps(_pointed)
    loose = writers - pointed - OWN_LOCK - set(OWN_WRITE)
    assert not loose, (
        "запись site_config мимо точки: перевести на `config_write.update_config` или вписать "
        f"причину в OWN_WRITE: {sorted(loose)}"
    )
    assert not OWN_LOCK - _across_apps(_locks), "OWN_LOCK без своей блокировки строки бизнеса"
    assert not (OWN_LOCK | set(OWN_WRITE)) - writers, "мёртвые строки OWN_LOCK / OWN_WRITE"
    assert not OWN_LOCK & set(OWN_WRITE)
    assert all(reason.strip() for reason in OWN_WRITE.values())


def test_s32b4_no_writer_stores_a_config_read_before_the_lock():
    found = _across_apps(_stale_writes)
    assert not found - set(OWN_WRITE), (
        "в запись попал `site_config`, прочитанный вне блокировки: считать значение из `row` "
        f"внутри `mutate`: {sorted(found - set(OWN_WRITE))}"
    )


STALE = {
    "whole": """
        cfg = dict(request.tenant.site_config or {})
        cfg["a"] = 1
        request.tenant.site_config = cfg
        request.tenant.save(update_fields=["site_config"])
    """,
    "save only": "tenant.save(update_fields=['site_config', 'updated_at'])",
    "queryset": """
        cfg = siteconfig.normalize(tenant.site_config)
        Tenant.objects.filter(pk=tenant.pk).update(site_config={**cfg, "a": 1})
    """,
    "fresh row without a lock": """
        fresh = Tenant.objects.filter(pk=tenant.pk).first()
        cfg = dict(fresh.site_config or {})
        fresh.site_config = cfg
    """,
    "read before the lock": """
        node = tenant.site_config.get("a")
        tenant = Tenant.objects.select_for_update().get(pk=tenant.pk)
        tenant.site_config["a"] = {**node, "b": 1}
    """,
    "edited copy": """
        node = tenant.site_config.get("a")
        row = Tenant.objects.select_for_update().get(pk=tenant.pk)
        cfg = dict(row.site_config)
        cfg["a"] = node
        row.site_config = cfg
    """,
    "mutate": """
        cfg = dict(tenant.site_config)
        def mutate(row):
            row.site_config = cfg
        update_config(tenant, mutate)
    """,
    "node inside mutate": """
        def mutate(row):
            node = dict(tenant.site_config.get("a") or {})
            node["b"] = 1
            put(row.site_config, node, "a")
        update_config(tenant, mutate)
    """,
    "live name inside mutate": """
        node = tenant.site_config.get("a")
        def mutate(row):
            cfg = row.site_config
            cfg["a"] = node
        config_write.update_config(tenant, mutate)
    """,
    "lambda": """
        node = dict(tenant.site_config.get("a") or {})
        update_config(tenant, lambda row: put(row.site_config, node, "a"))
    """,
    "alias": """
        node = dict(tenant.site_config.get("a") or {})
        save_config(tenant, lambda row: row.site_config.update(a=node))
    """,
    "setattr": "setattr(tenant, 'site_config', dict(tenant.site_config))",
    "studio store": """
        cfg = siteconfig.normalize(request.tenant.site_config)
        row = Tenant.objects.select_for_update().get(pk=tenant.pk)
        _studio_store(row, cfg, row.site_config)
    """,
    "walrus": """
        if cfg := dict(tenant.site_config):
            tenant.site_config = cfg
    """,
}
CLEAN = {
    "mutate": """
        def mutate(row):
            node = dict(row.site_config.get("a") or {})
            node["b"] = 1
            put(row.site_config, node, "a")
        update_config(tenant, mutate)
    """,
    "lambda": "cw.update_config(tenant, lambda row: put(row.site_config, 1, 'a'))",
    "own lock": """
        shown = tenant.site_config.get("a")
        tenant = Tenant.objects.select_for_update().get(pk=tenant.pk)
        cfg = dict(tenant.site_config)
        cfg["a"] = 1
        tenant.site_config = cfg
        tenant.save(update_fields=["site_config"])
    """,
    "copy back": """
        row = Tenant.objects.select_for_update().get(pk=tenant.pk)
        row.site_config["a"] = 1
        row.save(update_fields=["site_config"])
        tenant.site_config = row.site_config
    """,
    "merge": """
        cfg = siteconfig.normalize(tenant.site_config)
        row = Tenant.objects.select_for_update().get(pk=tenant.pk)
        cfg = _studio_merge(cfg, tenant.site_config, row.site_config)
        _studio_store(row, cfg, row.site_config)
    """,
    "read only": "cfg = dict(tenant.site_config)\ncfg['a'] = 1\nreturn cfg",
}
IMPORTS = (
    "from apps.core.config_write import update_config as save_config\n"
    "from apps.core import config_write as cw\n"
)


def _sample(body):
    body = textwrap.indent(textwrap.dedent(body).strip("\n"), "    ")
    return ast.parse(f"{IMPORTS}def f(request, tenant):\n{body}\n")


@pytest.mark.parametrize("name", STALE)
def test_s32b4_scanner_sees_a_stale_write(name):
    assert list(_stale_writes(_sample(STALE[name]))) == ["f"]


@pytest.mark.parametrize("name", CLEAN)
def test_s32b4_scanner_passes_a_write_from_the_fresh_row(name):
    assert _stale_writes(_sample(CLEAN[name])) == {}


def test_s32b4_scanner_knows_renamed_points():
    """`import … as` для точки: запись видна, `mutate` — часть писателя, точка узнана."""
    body = "def g(row):\n    row.site_config['a'] = 1\n{}(tenant, g)"
    for call in ("save_config", "cw.update_config", "update_config"):
        assert list(_scan(_sample(body.format(call)))) == ["f"], call
        assert _pointed(_sample(body.format(call))) == {"f"}, call
    # то же имя у чужого — не точка: `mutate` остаётся писателем сам по себе
    assert list(_scan(_sample(body.format("Channel.update_config")))) == ["f.g"]


# --- sections_view: запись под блокировкой и от свежей строки (31-AB-review-medium, п. 1) ----


@pytest.mark.django_db
def test_s31d_sections_save_keeps_a_parallel_write():
    from apps.core import views
    from apps.tenants.models import Tenant

    own_host = f"product:{'a' * 32}"
    block = {"key": "text", "id": "t1", "enabled": True, "data": {"body": "Neu"}}
    tenant = TenantFactory(
        schema_name="public", slug="s31d", name="C", site_config={"about_text": "Alt"}
    )
    # другая вкладка записала, когда этот запрос уже держал старый конфиг
    Tenant.objects.filter(pk=tenant.pk).update(
        site_config={
            "about_text": "Neu",
            "archetypes": {"catalog": {"hero_image": "/media/neu.jpg", "label": "Brot"}},
            "page_blocks": {own_host: [block]},
        }
    )
    req = _req(
        "/dashboard/site/sections/", {"intro_catalog": "Hallo", "hero_catalog": EVIL}, tenant
    )
    with CaptureQueriesContext(connection) as ctx:
        assert views.sections_view(req).status_code == 302
    cfg = _cfg(tenant)
    assert cfg["about_text"] == "Neu"
    assert cfg["archetypes"]["catalog"]["intro"] == "Hallo"
    # отказ возвращает фото из СВЕЖЕЙ строки, предупреждение одно
    assert cfg["archetypes"]["catalog"]["hero_image"] == "/media/neu.jpg"
    assert _notes(req).count(siteconfig.photo_url_note()) == 1
    assert [b["data"]["body"] for b in cfg["page_blocks"][own_host]] == ["Neu"]
    reads = [
        q["sql"] for q in ctx.captured_queries if KEY in q["sql"] and q["sql"].startswith("SELECT")
    ]
    assert reads and "FOR NO KEY UPDATE" in reads[0], "конфиг читается под блокировкой строки"
