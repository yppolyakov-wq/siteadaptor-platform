"""FB-33 стопка 19 M6d1: виды Kombi, запись блога, учитель и своя текстовая страница в едином
реестре `object_structure.KINDS`; общие хосты `teacher_detail`, `textseite`; раскреплённый
порядок разделов Kombi и «Textseite» (решение 14); закреплённые 🔒 разделы «Über uns» и
«Versand» (решение 5); правовые страницы — без блоков.

План `docs/fb33-stack19-plan-2026-12-02.md` §2 в/д/е, §3 (К4, К6, К7, Л18, Л19), §4.1 «M6d1»;
рамка — `docs/fb33-m6-plan-2026-11-27.md` §1 (решения 1, 5, 6, 14, 17, 20, 24, 25), §10.
Объекты рождаются новым кодом (`{"v": 1}`), «не тронуто» — явно `legacy(obj)`.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from pathlib import Path

import pytest

from apps.core import aufbau_draft, detail_parts, detail_sections, site_schema
from apps.core import object_structure as os_
from apps.core.site_schema import SchemaError
from apps.core.tests.test_fb33_m6a2_support import (
    WEBSITE,
    body,
    legacy,
    rights,
    set_config,
    site_ctx,
    stored,
    text_block,
)
from apps.tenants import siteconfig

ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.django_db

#: новый вид → (общий хост, маршрут формы, маршрут списка)
NEW = {
    "combo": ("combo_detail", "catalog:combo-edit", "catalog:combo-list"),
    "blog_post": ("blog_post", "blog-edit", "blog-list"),
    "teacher": ("teacher_detail", "events:teacher-edit", "events:teacher-list"),
    "text": ("textseite", "content-page-edit", "content-pages"),
}


@pytest.fixture
def site():
    yield from site_ctx()


def make(kind: str):
    tag = uuid.uuid4().hex[:6]
    if kind == "combo":
        from apps.catalog.models import Combo

        return Combo.objects.create(name=f"Menü {tag}", price=Decimal("19.00"))
    if kind == "blog_post":
        from apps.events.models import BlogPost

        return BlogPost.objects.create(title=f"Beitrag {tag}", slug=f"beitrag-{tag}")
    if kind == "teacher":
        from apps.events.models import Teacher

        return Teacher.objects.create(name=f"Lehrerin {tag}")
    from apps.core.models import ContentPage

    return ContentPage.objects.create(slug=f"seite-{tag}", title=f"Seite {tag}")


def _seed_copy(kind, obj, rows):
    """Своя копия через системный вход сидера (как кит): кандидат + свои строки."""
    r = os_.ref(kind, obj)
    value = os_.candidate(obj_config(), r, obj)
    value["rows"] = rows
    os_.write_system(r, value, caller="seed", base=os_.fingerprint(stored(obj)))
    obj.refresh_from_db()
    return r


def obj_config():
    from django.db import connection

    return connection.tenant.site_config


# ───────── реестр ─────────


def test_m6d_new_kinds_in_registry():
    """Четыре вида — в `KINDS`; литералы `site_schema`/`aufbau_draft` — выводы реестра (К4)."""
    for kind, (shared, edit, listing) in NEW.items():
        spec = os_.KINDS[kind]
        assert spec.shared == shared, kind
        assert spec.edit_route == edit and spec.list_route == listing, kind
        assert not spec.has_layout, kind
        assert spec.like_all and spec.for_all and spec.objects, kind
        assert aufbau_draft.OBJECT_EDIT_VIEWS[kind] == edit, kind
        assert os_.model_of(kind)._meta.get_field("structure"), kind
    # хост `<kind>:<hex>` — у Kombi, блога, учителя; своя страница адресуется слагом
    assert {"combo", "blog_post", "teacher"} <= set(os_.object_kinds())
    assert "text" not in os_.object_kinds()
    assert os_.KINDS["text"].prefix == "seite:"
    assert site_schema.OBJECT_KINDS == os_.object_kinds()
    assert siteconfig.OBJECT_HOST_KINDS == os_.object_kinds()
    for kind in ("combo", "blog_post", "teacher"):
        assert site_schema._OBJECT_MODELS[kind] == os_.KINDS[kind].model
        assert site_schema._OBJECT_EDIT_URLS[kind] == os_.KINDS[kind].edit_route


def test_m6d_new_shared_hosts_declared():
    """`teacher_detail` и `textseite` — общие хосты типа (`normalize` их хранит), без
    сжатия якорей (К6: у учителя разделов нет, у «Textseite» — модуль своих страниц)."""
    assert "teacher_detail" in siteconfig.PAGE_BLOCK_HOSTS
    assert "textseite" in siteconfig.PAGE_BLOCK_HOSTS
    rows = [text_block("pb-t", "Über mich")]
    norm = siteconfig.normalize({"page_blocks": {"teacher_detail": rows, "textseite": rows}})
    assert [b["id"] for b in norm["page_blocks"]["teacher_detail"]] == ["pb-t"]
    assert [b["id"] for b in norm["page_blocks"]["textseite"]] == ["pb-t"]
    assert detail_parts.module_of("textseite") == "page"
    assert detail_parts.module_of("teacher_detail") == ""


def test_m6d_new_kind_hosts_under_object_cap():
    """Хосты новых видов — объектные: под общим потолком `normalize` (120), мусор — нет."""
    blocks = {f"combo:{uuid.uuid4().hex}": [text_block("pb-x", "X")] for _ in range(121)}
    blocks["teacher:nothex"] = [text_block("pb-y", "Y")]
    norm = siteconfig.normalize({"page_blocks": blocks})
    kept = [h for h in norm["page_blocks"] if h.startswith("combo:")]
    assert len(kept) == siteconfig._MAX_OBJECT_HOSTS
    assert "teacher:nothex" not in norm["page_blocks"]
    assert siteconfig.is_object_host(f"blog_post:{uuid.uuid4().hex}")
    assert not siteconfig.is_object_host(f"text:{uuid.uuid4().hex}")


# ───────── Kombi и блог: наследует → своя копия ─────────


@pytest.mark.parametrize("kind", ["combo", "blog_post"])
def test_m6d_combo_blog_inherit_then_copy(site, kind):
    shared = NEW[kind][0]
    set_config(site, page_blocks={shared: [text_block("pb-a", "Gemeinsam")]})
    obj = make(kind)
    assert os_.state_of(obj) == os_.STATE_INHERIT
    page = os_.page(site.site_config, kind, obj)
    assert page.state == os_.STATE_INHERIT and page.shared_host == shared
    assert [r.get("id") for r in page.rows if r.get("id")] == ["pb-a"]
    code = os_.code_of(os_.ref(kind, obj), obj)
    assert code == f"{kind}@{kind}:{obj.pk.hex}"
    _seed_copy(kind, obj, [text_block("pb-a", "Gemeinsam"), text_block("pb-own", "Nur hier")])
    assert os_.state_of(obj) == os_.STATE_OWN
    own = os_.page(site.site_config, kind, obj)
    assert own.state == os_.STATE_OWN and own.own_ids == frozenset({"pb-own"})
    # общая структура дальше копию не трогает
    set_config(site, page_blocks={shared: [text_block("pb-b", "Neu")]})
    again = os_.page(site.site_config, kind, obj)
    assert [r.get("id") for r in again.rows if r.get("id")] == ["pb-a", "pb-own"]


@pytest.mark.parametrize("kind", list(NEW))
def test_m6d_combo_blog_rights(site, kind, monkeypatch):
    """Решение 11: `website.edit` + право формы объекта; имена — правом списка."""
    shared, edit, listing = NEW[kind]
    obj = make(kind)
    r = os_.ref(kind, obj)
    for granted in ((WEBSITE,), (edit,)):
        user = rights(monkeypatch, *granted)
        with pytest.raises(SchemaError):
            os_.require(user, r)
        with pytest.raises(SchemaError):
            os_.write(r, None, user=user, base=os_.fingerprint(stored(obj)))
        assert not os_.may_view(user, kind)
    user = rights(monkeypatch, WEBSITE, edit, listing)
    os_.require(user, r)
    assert os_.may_view(user, kind)
    assert body(os_.write(r, None, user=user, base=os_.fingerprint(stored(obj)))) == {}


def test_m6d_counts_new_kinds_without_page_override(site):
    """«Gilt für …» у видов без `page_override`: старые свои — только хосты конфига."""
    combo = legacy(make("combo"))
    page = legacy(make("text"))
    make("combo")
    set_config(
        site,
        page_blocks={
            f"combo:{combo.pk.hex}": [text_block("pb-o", "Alt")],
            f"seite:{page.slug}": [text_block("pb-s", "Alt")],
        },
    )
    assert os_.counts(site.site_config, "combo", None)["own"] == 1
    assert os_.counts(site.site_config, "combo", None)["total"] == 2
    assert os_.counts(site.site_config, "text", None)["own"] == 1


# ───────── своя текстовая страница: адрес — слаг ─────────


def test_m6d_text_page_addressed_by_slug(site):
    """`text@seite:<slug>` ↔ `ContentPage`: тот же код, что у строки экрана сегодня;
    несуществующий слаг, «Über uns» и «Versand» (хосты типа) — не страница объекта."""
    page = make("text")
    r = os_.ref("text", page)
    assert os_.legacy_host(r, page) == f"seite:{page.slug}"
    code = os_.code_of(r, page)
    assert code == f"text@seite:{page.slug}"
    assert os_.ref_for_code(code, site) == r
    for bad in ("text@seite:gibt-es-nicht", "text@versand", "text@info", "text", "text@seite:"):
        assert os_.ref_for_code(bad, site) is None, bad


def test_m6d_text_page_legacy_blocks_then_inherit(site):
    """Решение 5: страница с блоками (старый хост `seite:<slug>`) показывает их; пустая —
    наследует «Textseite»."""
    full, empty = legacy(make("text")), legacy(make("text"))
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
            f"seite:{full.slug}": [text_block("pb-own", "Eigener Text")],
        },
    )
    mine = os_.page(site.site_config, "text", full)
    assert mine.state == os_.STATE_LEGACY and mine.shared_host == "textseite"
    assert [r.get("id") for r in mine.rows if r.get("id")] == ["pb-own"]
    assert os_.has_legacy_data(site.site_config, os_.ref("text", full), full)
    shared = os_.page(site.site_config, "text", empty)
    assert [r.get("id") for r in shared.rows if r.get("id")] == ["pb-t"]
    cand = os_.candidate(site.site_config, os_.ref("text", full), full)
    assert [r.get("id") for r in cand["rows"] if r.get("id")] == ["pb-own"]


# ───────── решение 14: порядок разделов Kombi и «Textseite» ─────────


def test_m6d_kombi_textseite_sections_orderable_shared_and_copy(site):
    for kind, host in (("combo", "combo_detail"), ("text", "textseite")):
        spec = os_.KINDS[kind]
        assert spec.orderable and not spec.fixed_order, kind
        assert not detail_parts.fixed_order(host), host
        assert detail_parts.module_of(host) in os_.ORDERABLE_MODULES, host
    # «Über uns», «Versand», запись блога — порядок по-прежнему закреплён
    for host in ("info", "versand", "blog_post"):
        assert detail_parts.fixed_order(host), host
    # общая: порядок Kombi хранится (`combo_detail.order`, presence-minimal) и читается
    flow = list(detail_sections.flow_keys("combo"))
    moved = [flow[-1], *flow[:-1]]
    assert "combo_detail" not in siteconfig.normalize({})
    norm = siteconfig.normalize({"combo_detail": {"order": moved}})
    assert norm["combo_detail"]["order"] == moved
    assert detail_parts.full_order(norm, "combo") == moved
    # «Seitenaufbau» общей: строки разделов в новом порядке → порядок в конфиге
    config: dict = {}
    rows = detail_parts.lift(config, "combo_detail", [{"key": k} for k in moved])
    assert config["combo_detail"]["order"] == moved
    assert all(not r.get("id") for r in rows)
    config = {"combo_detail": {"order": moved}}
    detail_parts.lift(config, "combo_detail", [{"key": k} for k in flow])
    assert "order" not in (config.get("combo_detail") or {})
    # копия: наследует общий порядок, свой порядок держит (не сбрасывается к реестру)
    set_config(site, combo_detail={"order": moved})
    obj = make("combo")
    assert list(os_.page(site.site_config, "combo", obj).order) == moved
    r = os_.ref("combo", obj)
    value = os_.candidate(site.site_config, r, obj)
    assert value["sections"]["order"] == moved
    value["sections"]["order"] = list(reversed(moved))
    os_.write_system(r, value, caller="seed", base=os_.fingerprint(stored(obj)))
    obj.refresh_from_db()
    assert list(os_.page(site.site_config, "combo", obj).order) == list(reversed(moved))


# ───────── учитель ─────────


def test_m6d_teacher_inherits_shared_blocks(site):
    set_config(site, page_blocks={"teacher_detail": [text_block("pb-l", "Kurse")]})
    teacher = make("teacher")
    page = os_.page(site.site_config, "teacher", teacher)
    assert page.shared_host == "teacher_detail" and page.state == os_.STATE_INHERIT
    assert [r.get("id") for r in page.rows if r.get("id")] == ["pb-l"]
    assert os_.section_module("teacher") == ""


def test_m6d_teacher_detail_renders_shared_blocks():
    tpl = (ROOT / "templates/storefront/lehrer_detail.html").read_text()
    assert "teacher_detail" in tpl


# ───────── решение 5: закреплённые разделы «Über uns» и «Versand», правовые ─────────


def test_m6e_info_contact_locked():
    """«Über uns»: раздел «Kontakt» закреплён 🔒 (порядок постоянный, у копии — всегда,
    решение 25); видимость — прежний ключ `about_contact`. «Über uns» — хост типа, не вид."""
    assert detail_parts.locked_keys("info") == ("contact",)
    assert detail_parts.fixed_order("info")
    assert not any(k.shared == "info" for k in os_.KINDS.values())
    assert "contact" in detail_sections.section_keys("info")


def test_m6e_versand_cost_block_locked():
    """«Versand»: «Versandkosten» закреплены 🔒 и не скрываются (§ 6 PAngV) — ни схемой,
    ни устаревшим значением конфига."""
    assert detail_parts.locked_keys("versand") == ("costs",)
    assert detail_parts.fixed_order("versand")
    assert not detail_parts.hideable("versand", "costs")
    hidden = siteconfig.detail_section_hidden({"versand_detail": {"hidden": ["costs"]}}, "versand")
    assert "costs" not in hidden
    assert not any(k.shared == "versand" for k in os_.KINDS.values())


def test_m6e_legal_pages_no_blocks():
    """Правовые страницы (`LegalDoc`) — не вид своей структуры и без блоков (решение 5)."""
    from apps.core import studio_pages

    assert not any(k.model.endswith(".LegalDoc") for k in os_.KINDS.values())
    assert not studio_pages.page_type("legal").block_host
    rows = [text_block("pb-l", "Werbung")]
    for host in ("legal", "impressum", "datenschutz", "widerruf", "agb"):
        assert not siteconfig.is_page_block_host(host), host
        norm = siteconfig.normalize({"page_blocks": {host: rows}})
        assert host not in norm.get("page_blocks", {}), host


# ───────── правки ревью M6d1 (план стопки 19 §4.3, R1–R4) ─────────

#: R2: виды, чью свою структуру витрина ещё не читает (M6d2, M6e1, M6e2)
NOT_YET: frozenset[str] = frozenset()
#: §4.3a: виды, чью структуру витрина уже читает, сняты срезами-читателями (M6d2, M6e1; свод волны)
READY = frozenset({"combo", "blog_post", "teacher", "text"})
#: R2 (обратная проверка): вьюха витрины вида — начнёт класть `own_page`, вид снимается
STOREFRONT_VIEW = {
    "combo": ("apps.orders.public_views", "combo_detail_public"),
    "blog_post": ("apps.events.public_views", "blog_detail"),
    "teacher": ("apps.events.public_views", "lehrer_detail"),
    "text": ("apps.core.content_page_views", "storefront_page"),
}


def _session_request(rf):
    from django.contrib.sessions.middleware import SessionMiddleware

    req = rf.post("/")
    SessionMiddleware(lambda r: None).process_request(req)
    return req  # без пользователя: путь своей структуры отказал бы (`SchemaError("rights")`)


def _saved_ids(tenant, host: str) -> list:
    from apps.tenants.models import Tenant

    cfg = Tenant.objects.get(pk=tenant.pk).site_config or {}
    return [b.get("id") for b in (cfg.get("page_blocks") or {}).get(host) or []]


#: вызовы, которыми вьюха витрины читает свою структуру объекта — полные имена: читатель
#: находится по тому, откуда он ввезён, а не по тому, как назван в модуле вьюхи (19-ast-readers).
#: `object_order`/`object_edit_rows` — читатели `detail_parts` рядом с `object_page`.
STRUCTURE_READS = frozenset(
    {
        "apps.core.detail_parts.object_page",
        "apps.core.detail_parts.object_order",
        "apps.core.detail_parts.object_edit_rows",
        "apps.core.object_structure.page",
    }
)


def _reads_structure(kind: str) -> bool:
    """R12: вьюха витрины вида (`STOREFRONT_VIEW`) зовёт читателя своей структуры
    (`STRUCTURE_READS`) — по `ast` функции, комментарии и строки не считаются; имена
    разрешаются по импортам модуля (`from … import object_page`, `as dp`, `as os_`)."""
    import ast
    import importlib
    import inspect
    import textwrap

    module, name = STOREFRONT_VIEW[kind]
    mod = importlib.import_module(module)
    func = ast.parse(textwrap.dedent(inspect.getsource(getattr(mod, name))))
    return _calls_reader(ast.parse(inspect.getsource(mod)), func)


def _imports(module_tree) -> dict[str, str]:
    """Локальное имя → полное имя ввезённого: модульные и вложенные в функции импорты."""
    import ast

    out: dict[str, str] = {}
    for node in ast.walk(module_tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                out[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                out[alias.asname or alias.name.split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
    return out


def _dotted(node) -> str:
    import ast

    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([node.id, *reversed(parts)])


def _calls_reader(module_tree, func_tree) -> bool:
    import ast

    names = _imports(module_tree)
    for node in ast.walk(func_tree):
        if not isinstance(node, ast.Call):
            continue
        head, _dot, rest = _dotted(node.func).partition(".")
        if head in names and f"{names[head]}{'.' + rest if rest else ''}" in STRUCTURE_READS:
            return True
    return False


def test_m6d1_reads_structure_probe():
    """R12: проба обратной проверки видит вызов в любой форме ввоза и не видит комментарий."""
    import ast

    def probe(src: str) -> bool:
        tree = ast.parse(src)
        return _calls_reader(tree, tree)

    head = "from apps.core import detail_parts, object_structure as os_\n"
    assert probe(head + "own = detail_parts.object_page(r, cfg, 'combo', obj)")
    assert probe(head + "own = os_.page(cfg, 'text', obj)")
    assert probe("from apps.core import detail_parts as dp\ndp.object_order(cfg, 'k', o)")
    assert probe("from apps.core.detail_parts import object_page\nobject_page(r, c, 'k', o)")
    assert probe("from apps.core.detail_parts import object_page as op\nop(r, c, 'k', o)")
    assert probe("import apps.core.object_structure as m\nm.page(c, 'k', o)")
    assert not probe(head + "# own_page = detail_parts.object_page(cfg)\nx = 'os_.page()'")
    assert not probe("from other import object_page\nobject_page(r, c, 'k', o)")
    assert not probe(head + "detail_parts.flow(rows, host)")


@pytest.mark.parametrize("code, host", [("text", "info"), ("text@versand", "versand")])
def test_m6d1_type_text_codes_keep_old_path(site, rf, code, host):
    """R1: «Über uns» и «Versand» — хосты ТИПА: правка блока и «Speichern» — старым путём
    черновика (сессия `SESSION_KEY`, запись в `page_blocks[<хост>]`), без `SchemaError`."""
    assert not aufbau_draft.is_own_code(code)
    req = _session_request(rf)
    aufbau_draft.op(req, site, code, "add", block_type="text")
    assert code in req.session[aufbau_draft.SESSION_KEY]
    assert aufbau_draft.commit(req, site, code)
    assert _saved_ids(site, host)


def test_m6d1_new_kinds_not_editable_until_readers(site, rf, monkeypatch):
    """R2: витрина структуру Kombi, блога, учителя и своей страницы ещё не читает — их коды
    идут старым путём (правка не теряется молча); набор поимённый, снимает координатор после
    свода M6d2/M6e1/M6e2. Обратная проверка: вьюха витрины вида кладёт `own_page` — снять."""
    from apps.core import page_settings
    from apps.core.tests.test_fb33_m6a2_support import full_rights, product

    assert aufbau_draft.NOT_YET_EDITABLE == NOT_YET
    assert NOT_YET <= set(os_.KINDS) and set(STOREFRONT_VIEW) == NOT_YET | READY
    assert not (NOT_YET & READY)
    user = full_rights(monkeypatch)  # права объекта проверяются и на прежнем пути
    site.disabled_modules = []  # типы видов у сайта есть
    site.save(update_fields=["disabled_modules"])
    for kind in sorted(NOT_YET):
        obj = make(kind)
        code = os_.code_of(os_.ref(kind, obj), obj)
        assert code and not aufbau_draft.is_own_code(code), code
        pt = site_schema._page_type(code)  # R6 (M6e2): у учителя — тип «Lehrerseite»
        assert page_settings.type_active(site, pt.code), code
        req = _session_request(rf)
        with pytest.raises(SchemaError, match="rights"):  # без пользователя — отказ
            aufbau_draft.op(req, site, code, "add", block_type="text")
        assert not (req.session.get(aufbau_draft.SESSION_KEY) or {}).get(code), code
        req.user = user
        aufbau_draft.op(req, site, code, "add", block_type="text")
        assert code in req.session[aufbau_draft.SESSION_KEY], code
        assert aufbau_draft.commit(req, site, code), code
        assert _saved_ids(site, code.split("@", 1)[1]), code
        obj.refresh_from_db()
        assert os_.state_of(obj) != os_.STATE_OWN, code
    # §4.3a: снятые виды — путь своей структуры; первая правка и «Speichern» дают копию (A2)
    for kind in sorted(READY):
        obj = make(kind)
        code = os_.code_of(os_.ref(kind, obj), obj)
        assert code and aufbau_draft.is_own_code(code), code
        assert site_schema._page_type(code) is not None, code  # R6: «Lehrerseite» есть (M6e2)
        req = _session_request(rf)
        req.user = user
        aufbau_draft.op(req, site, code, "add", block_type="text")
        assert aufbau_draft.commit(req, site, code), code
        obj.refresh_from_db()
        assert os_.state_of(obj) == os_.STATE_OWN, code
    # прежние виды — путь своей структуры
    item = product()
    assert aufbau_draft.is_own_code(os_.code_of(os_.ref("product", item), item))
    # обратная проверка: вьюха витрины вида читает свою структуру — снять вид из набора
    early = sorted(k for k in NOT_YET if _reads_structure(k))
    late = sorted(k for k in READY if not _reads_structure(k))
    assert not late, f"сняты из набора, а витрина структуру не читает: {late}"
    assert not early, f"витрина читает структуру — снимите из NOT_YET_EDITABLE: {early}"
    # без набора своя страница — путь своей структуры; хосты типа и системные слаги — нет
    monkeypatch.setattr(aufbau_draft, "NOT_YET_EDITABLE", frozenset())
    page = make("text")
    assert aufbau_draft.is_own_code(f"text@seite:{page.slug}")
    for code in ("text", "text@versand", "text@info", "text@seite:ueber-uns", "text@seite:versand"):
        assert not aufbau_draft.is_own_code(code), code


def test_m6d1_system_slugs_are_not_text_objects(site):
    """R3: страницы с адресом системной («Über uns», «Versand» при заказах) — не объекты
    своей структуры: кода нет, в «Gilt für N von M» не считаются, своими не выбираются."""
    from apps.core import content_pages
    from apps.core.models import ContentPage

    for slug in ("versand", "ueber-uns"):
        assert not content_pages.schema_ref(slug, site)[0].startswith("seite:"), slug
    system = [legacy(ContentPage.objects.create(slug=s, title=s)) for s in ("versand", "ueber-uns")]
    mine = legacy(make("text"))
    set_config(
        site,
        page_blocks={
            f"seite:{p.slug}": [text_block(f"pb-{p.slug}", "Alt")] for p in [*system, mine]
        },
    )
    for page in system:
        assert os_.ref_for_code(f"text@seite:{page.slug}", site) is None, page.slug
        assert os_.text_host(page.slug) == "", page.slug
        assert os_.code_of(os_.ref("text", page), page) == "", page.slug
    assert os_.ref_for_code(f"text@seite:{mine.slug}", site) == os_.ref("text", mine)
    got = os_.counts(site.site_config, "text", None)
    assert (got["total"], got["own"]) == (1, 1)
    own = ContentPage.objects.filter(site_schema.own_filter(site.site_config, "text"))
    assert list(own.values_list("slug", flat=True)) == [mine.slug]


def test_m6d1_text_order_from_one_page_not_shared():
    """R4: порядок разделов «Textseite» общий (`page_detail.order`) — пишется только с общего
    хоста `textseite`; строки отдельной страницы `seite:<slug>` его не трогают."""
    rows = [{"key": k} for k in detail_sections.flow_keys("page")]
    stale = {"page_detail": {"order": ["pagetext", "alt"]}}
    one = {"page_detail": dict(stale["page_detail"])}
    detail_parts.lift(one, "seite:ueber-mich", [dict(r) for r in rows])
    assert one == stale
    shared = {"page_detail": dict(stale["page_detail"])}
    detail_parts.lift(shared, "textseite", [dict(r) for r in rows])
    assert "order" not in (shared.get("page_detail") or {})


def test_m6d1_get_gate_for_object_pages(site, monkeypatch):
    """R10: страница объекта раскрывает имя объекта — GET экрана под правом просмотра вида:
    Kombi и своя текстовая страница (после свода волны, §4.3a — обе путём своей структуры).
    Сотрудник с правом сайта без права списка
    вида — 403; с правом — 200."""
    from types import SimpleNamespace

    from apps.core.tests.test_fb33_m6c2_rights import _view

    site.disabled_modules = []
    site.save(update_fields=["disabled_modules"])
    user = SimpleNamespace(is_authenticated=True)
    combo = make("combo")
    code = os_.code_of(os_.ref("combo", combo), combo)
    assert code.startswith("combo@combo:")
    assert aufbau_draft.is_own_code(code), "Kombi — путь своей структуры (§4.3a)"
    rights(monkeypatch, WEBSITE)
    assert _view(site, user, {"seite": code}) == 403
    rights(monkeypatch, WEBSITE, *NEW["combo"][1:])
    assert _view(site, user, {"seite": code}) == 200
    page = make("text")
    code = f"text@seite:{page.slug}"
    assert aufbau_draft.is_own_code(code), "своя страница — путь своей структуры (§4.3a)"
    rights(monkeypatch, WEBSITE)
    assert _view(site, user, {"seite": code}) == 403
    rights(monkeypatch, WEBSITE, *NEW["text"][1:])
    assert _view(site, user, {"seite": code}) == 200


def test_m6d1_write_system_refuses_system_text_page(site, monkeypatch):
    """R11: копия на страницу с системным слагом («Über uns», «Versand» при заказах) не
    пишется ни системным входом (перенос, сидер, клон), ни пользовательским — `gone`."""
    from apps.core.models import ContentPage
    from apps.core.tests.test_fb33_m6a2_support import full_rights

    page = legacy(ContentPage.objects.create(slug="ueber-uns", title="Über uns"))
    r = os_.ref("text", page)
    with pytest.raises(SchemaError, match="gone"):
        os_.write_system(r, None, caller="seed", base=os_.fingerprint(stored(page)))
    with pytest.raises(SchemaError, match="gone"):
        os_.write(r, None, user=full_rights(monkeypatch), base=os_.fingerprint(stored(page)))
    page.refresh_from_db()
    assert stored(page) == {}
