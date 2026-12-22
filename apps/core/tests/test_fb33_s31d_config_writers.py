"""FB-33 31d (AB-M7): замок точек записи `Tenant.site_config`.

Перечень ключей фото (30d) не видел нового писателя целиком — здесь смена механизма (T-70): AST
находит КАЖДУЮ функцию, пишущую конфиг бизнеса, и требует либо правила адреса фото
(`_studio_write`, `guard_photo_urls`, …), либо строки белого списка с причиной.

Белый список — для писателей, которые адрес фото из чужого ввода не кладут: свой ключ, своя
загрузка, код проекта, перенос уже сохранённого. Писатель, который кладёт присланный адрес, —
правится (правило), а не вписывается сюда.

Чего сканер не видит: `save()` без `update_fields` после правки словаря по ссылке; конфиг,
переданный под другим именем (`Tenant(**data)`); `update_config` под чужим именем (`import … as`);
правило проверяется на функцию целиком, а не на каждую её запись.

32b1: вызов `config_write.update_config(…)` — тоже запись; функция `mutate`, переданная в него из
того же писателя, — часть писателя, а не второй писатель.
"""

import ast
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
    "apps/booking/views.py::no_show_rule_save": "ключ booking: числа и флаги",
    "apps/booking/views.py::table_rules_save": "ключ booking: правила столов",
    "apps/catalog/forms.py::_drop_dead_category_host": "только удаляет хост удалённой категории",
    "apps/core/assistant_actions.py::_write_page": "ключ настройки страницы, page_settings; не фото",
    "apps/core/assistant_actions.py::_write_page._after_commit": "копия записанного в память",
    "apps/core/aufbau_draft.py::commit": "адрес фото — только из шаблона блока, правило в mutate(add tpl:); отзывы — home_texts.put",
    "apps/core/aufbau_draft.py::_own_commit": "копия записанного в память",
    "apps/core/aufbau_draft.py::_write_named_keys": "именованные ключи окна: FAQ, шапка, SEO",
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
    "apps/imports/cscart.py::_save_design_config": "фото сайта скачаны к себе (_save_image)",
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
    "apps/tenants/demo_kits.py::apply_kit": "демо-кит из кода проекта",
    "apps/tenants/onboarding.py::set_sentence": "ключ onboarding",
    "apps/tenants/onboarding.py::set_had": "ключ onboarding",
    "apps/tenants/onboarding.py::change_state": "ключ onboarding",
    "apps/tenants/services.py::_new_tenant": "новый бизнес: пресеты кода",
    "apps/tenants/services.py::start_quick_provisioning": "новый бизнес: profile и notify",
    "apps/tenants/sitetemplates.py::_apply": "шаблон из кода проекта, адресов фото в нём нет",
    "apps/tenants/sitetemplates.py::apply_bundle": "сборка из кода проекта",
    "apps/tenants/sitetemplates.py::apply_look": "ключ design",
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

    walk(tree, [])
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
