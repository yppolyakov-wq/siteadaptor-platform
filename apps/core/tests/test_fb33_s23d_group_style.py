"""FB-33 стопка 23, срез 23d (18d-1, решение владельца №13: A).

Код шаблона группы акций (`promo_groups[key].style`) кандидат своей структуры переносит в
строки (`page_parts.rows_with(..., explicit=True)`, образец — `page_axes_objects.migrate_groups`):
перенос M6 записывает группе её вид, а `drop_legacy_page_keys` больше не оставляет ключи групп
со своей структурой «ждать 18d-1» — группа с отметкой свой код не читает
(`promo_parts.group_parts`), снятие ключа вид не меняет.

Чтение кода: `legacy=True` (перенос, сидер) — как показал бы старый путь (`legacy_view`),
`legacy=False` (A2 «своя копия», экран страницы) — текущий режим `PAGE_LEGACY_READ`."""

from __future__ import annotations

import copy
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.core import object_structure as os_
from apps.core import page_axes_migration as pam
from apps.core import page_parts as pp
from apps.core.tests.test_fb33_m6a2_support import promo, set_config, site_ctx, text_block

pytestmark = pytest.mark.django_db

KEY, OTHER = "Sommer", "Winter"
CMD = "drop_legacy_page_keys"


@pytest.fixture
def site():
    yield from site_ctx()


@pytest.fixture
def sm():
    from apps.core import structure_migration

    return structure_migration


def _host(key: str) -> str:
    from apps.tenants import siteconfig

    return siteconfig.promo_group_host(key)


def _ref(key: str = KEY):
    return os_.Ref("promo_group", key)


def _page(key: str = KEY):
    from apps.promotions.models import PromoGroupPage

    return PromoGroupPage.objects.filter(key=key).first()


def _cfg(site) -> dict:
    return type(site).objects.values_list("site_config", flat=True).get(pk=site.pk)


def _old_view(config, key: str = KEY):
    """Вид группы, как показал бы старый путь (свой код и свой хост читаются)."""
    from apps.promotions import promo_parts

    with pam.legacy_view(True):
        return promo_parts.group_parts(os_._norm(config), key)


def _shown(config, key: str = KEY):
    """Вид страницы группы на витрине сейчас (как `promotions.public_views.promotion_list`)."""
    from apps.core import detail_parts
    from apps.promotions import promo_parts

    norm = os_._norm(config)
    own_page = os_.page(norm, "promo_group", _page(key) or key)
    return promo_parts.group_parts(detail_parts.page_config(norm, own_page), key, own_page)


def _row_view(rows):
    """Оси, записанные строками `rows` (без кода)."""
    from apps.promotions import promo_parts

    return pp.effective_rows(promo_parts.PROMO_GROUP, rows)


def _axes(rows) -> list:
    return [x for x in rows if not x.get("id")]


def _run(*args):
    """→ (вывод, CommandError | None). Команда ходит по схемам из public: арендатор фикстуры
    `site` на время запуска снят с соединения и возвращён после (иначе `schema_context`
    «вернул» бы соединение в его схему)."""
    from django.db import connection

    out, err = StringIO(), StringIO()
    error = None
    before = connection.tenant
    connection.set_schema_to_public()
    try:
        call_command(CMD, *args, stdout=out, stderr=err)
    except CommandError as exc:
        error = exc
    finally:
        connection.set_schema_to_public()
        connection.tenant = before
    return out.getvalue() + err.getvalue(), error


def _styled(site, **extra):
    """Группа с акцией и своим кодом шаблона, без своего хоста; общие блоки групп заданы."""
    promo(group=KEY)
    config = {
        "page_blocks": {"promo_group": [text_block("pb-s", "Alle Gruppen")]},
        "promo_groups": {KEY: {"style": "magazin"}},
        **extra,
    }
    set_config(site, **config)
    return config


# ───────── кандидат ─────────


def test_legacy_candidate_carries_group_code_into_rows(site):
    config = _styled(site)
    want = _old_view(config)
    assert want.view == "magazin"
    got = os_.candidate(config, _ref(), None, legacy=True)
    assert _row_view(got["rows"]) == want
    # каждая ось записана строкой: копия лежит вместо общих строк, а не слоем поверх
    assert {x["key"] for x in _axes(got["rows"])} == {"page_head", "main"}
    assert [x["id"] for x in got["rows"] if x.get("id")] == ["pb-s"]


def test_legacy_candidate_keeps_host_blocks_and_adds_the_code(site):
    promo(group=KEY)
    host = _host(KEY)
    config = {
        "page_blocks": {host: [text_block("pb-g", "Gruppe")]},
        "promo_groups": {KEY: {"style": "countdown", "card": "ring"}},
    }
    set_config(site, **config)
    want = _old_view(config)
    assert (want.head, want.view) == ("countdown", "countdown")
    got = os_.candidate(config, _ref(), None, legacy=True)
    assert _row_view(got["rows"]) == want
    assert [x["id"] for x in got["rows"] if x.get("id")] == ["pb-g"]


def test_group_without_code_keeps_the_previous_candidate(site):
    """Нет своего кода — кандидат прежний: строки хоста в канонической форме, без строк осей."""
    from apps.tenants import siteconfig

    promo(group=KEY)
    promo(group=OTHER)
    host = _host(KEY)
    config = {
        "page_blocks": {
            host: [text_block("pb-g", "Gruppe")],
            "promo_group": [text_block("pb-s", "Alle")],
        },
        "promo_groups": {KEY: {"card": "ring", "layout": {"preset": "cols3"}}},
    }
    set_config(site, **config)
    norm = os_._norm(config)
    for legacy in (True, False):
        got = os_.candidate(config, _ref(), None, legacy=legacy)
        assert got["rows"] == os_.canonical_rows("promo_group", siteconfig.page_rows(norm, host))
        assert _axes(got["rows"]) == []
        # группа без кода и без хоста — общая структура
        other = os_.candidate(config, _ref(OTHER), None, legacy=legacy)
        assert other["rows"] == os_.inherit_body(config, _ref(OTHER))["rows"]
    assert os_.legacy_body(config, _ref(OTHER), None) is None


@pytest.mark.parametrize("code", [5, "nope", ["magazin"], None, "", {"x": 1}])
def test_broken_code_is_like_no_code(site, code):
    """Битые данные одной записи: код не строкой или неизвестный — как без кода."""
    promo(group=KEY)
    blocks = {"promo_group": [text_block("pb-s", "Alle")]}
    plain = {"page_blocks": blocks, "promo_groups": {KEY: {"card": "ring"}}}
    broken = {"page_blocks": blocks, "promo_groups": {KEY: {"style": code, "card": "ring"}}}
    set_config(site, **broken)
    for legacy in (True, False):
        got = os_.candidate(broken, _ref(), None, legacy=legacy)
        assert got == os_.candidate(plain, _ref(), None, legacy=legacy)
    # запись группы целиком не словарь и не строка
    odd = {"page_blocks": blocks, "promo_groups": {KEY: code}}
    assert _axes(os_.candidate(odd, _ref(), None, legacy=True)["rows"]) == []


def test_renamed_group_gets_no_foreign_code(site):
    """Группу переименовали: запись `promo_groups` осиротела — новая группа чужой код не берёт."""
    promo(group="Neu")
    config = {"promo_groups": {"Alt": {"style": "magazin"}}}
    set_config(site, **config)
    got = os_.candidate(config, _ref("Neu"), None, legacy=True)
    assert _axes(got["rows"]) == []
    assert os_.legacy_body(config, _ref("Neu"), None) is None


def test_own_copy_without_legacy_read_has_no_code(site, settings):
    """A2 «своя копия» при `PAGE_LEGACY_READ=0`: страница код не показывает — строки без него."""
    settings.PAGE_LEGACY_READ = False
    config = _styled(site)
    got = os_.candidate(config, _ref(), None)
    assert got["rows"] == os_.inherit_body(config, _ref())["rows"]
    assert _row_view(got["rows"]) == _shown(config)


def test_own_copy_with_legacy_read_carries_the_code(site, settings):
    """A2 при `PAGE_LEGACY_READ=1`: страница показывает код — копия его несёт."""
    settings.PAGE_LEGACY_READ = True
    config = _styled(site)
    assert _shown(config).view == "magazin"
    got = os_.candidate(config, _ref(), None)
    assert _row_view(got["rows"]) == _shown(config)


@pytest.mark.parametrize("flag", [False, True])
def test_page_reset_to_shared_does_not_resurface_the_template(site, settings, flag):
    """Владелец сбросил страницу группы к общей (наследует): код шаблона не всплывает."""
    from apps.promotions.models import PromoGroupPage

    settings.PAGE_LEGACY_READ = flag
    config = _styled(site)
    page = PromoGroupPage.objects.create(key=KEY, host=_host(KEY), structure={"v": 1})
    got = os_.candidate(config, _ref(), page)
    assert got["rows"] == os_.inherit_body(config, _ref())["rows"]
    assert _axes(got["rows"]) == []
    assert _shown(config).view == ""


def test_block_translations_survive_by_id(site):
    promo(group=KEY)
    host = _host(KEY)
    config = {
        "page_blocks": {host: [text_block("pb-g", "Gruppe"), text_block("pb-h", "Zwei")]},
        "promo_groups": {KEY: "magazin"},
        "i18n": {
            "en": {
                "page_blocks": {host: [{"data": {"title": "Group"}}, {"data": {"title": "Two"}}]}
            }
        },
    }
    set_config(site, **config)
    plain = {k: v for k, v in config.items() if k != "promo_groups"}
    before = os_.candidate(plain, _ref(), None, legacy=True)
    assert before["i18n"], "переводы хоста попадают в кандидат по id"
    got = os_.candidate(config, _ref(), None, legacy=True)
    assert got["i18n"] == before["i18n"]
    assert set(got["i18n"]["en"]) == {"pb-g", "pb-h"}
    assert [x for x in got["rows"] if x.get("id")] == before["rows"]
    assert _row_view(got["rows"]).view == "magazin"


def test_untransferable_code_raises_for_the_migration_and_is_dropped_for_the_copy(
    site, settings, monkeypatch, caplog
):
    """`rows_with` не может записать вид строками: перенос (`legacy=True`) получает исключение
    проверки, «своя копия» — строки без кода и запись в журнал."""
    settings.PAGE_LEGACY_READ = True
    config = _styled(site)
    monkeypatch.setattr(pp, "rows_with", lambda *a, **k: None)
    with pytest.raises(ValueError, match="promo_group"):
        os_.candidate(config, _ref(), None, legacy=True)
    os_._WARNED.clear()
    with caplog.at_level("WARNING", logger=os_.logger.name):
        got = os_.candidate(config, _ref(), None)
    assert got["rows"] == os_.inherit_body(config, _ref())["rows"]
    assert any("promo_group" in r.getMessage() for r in caplog.records)


# ───────── перенос M6 ─────────


def test_migration_writes_the_group_view_and_the_page_shows_it(site, sm):
    config = _styled(site)
    want = _old_view(config)
    report = sm.migrate_schema(site)
    assert report.own["promo_group"] == 1 and not report.skipped and not report.failed
    page = _page()
    assert os_.state_of(page) == os_.STATE_OWN and page.structure["src"] == "migrate"
    assert _shown(config) == want
    # вид держат строки копии: без ключа и при чтении старых кодов он тот же
    bare = {k: v for k, v in config.items() if k != "promo_groups"}
    with pam.legacy_view(True):
        assert _shown(bare) == want
    assert not sm.residue_schema(site).residue


def test_migration_rerun_changes_nothing(site, sm):
    config = _styled(site)
    sm.migrate_schema(site)
    first = copy.deepcopy(_page().structure)
    assert "rows" in first
    again = sm.migrate_schema(site)
    assert not again.own and not again.inherit and not again.skipped and not again.failed
    assert _page().structure == first
    assert _cfg(site) == config


def test_one_broken_group_is_skipped_and_the_other_is_migrated(site, sm, monkeypatch):
    """Одна битая страница — `skipped` в отчёте, остальные перенесены; повтор — то же."""
    promo(group=KEY)
    promo(group=OTHER)
    config = {
        "page_blocks": {_host(KEY): [text_block("pb-bad", "Kaputt")]},
        "promo_groups": {KEY: {"style": "magazin"}, OTHER: {"style": "countdown"}},
    }
    set_config(site, **config)
    real = pp.rows_with

    def rows_with(surface, rows, target, **kw):
        if any(x.get("id") == "pb-bad" for x in rows):
            return None
        return real(surface, rows, target, **kw)

    monkeypatch.setattr(pp, "rows_with", rows_with)
    want = _old_view(config, OTHER)
    report = sm.migrate_schema(site)
    assert [k for k, _ident in report.skipped[sm.SKIP_INVALID]] == ["promo_group"]
    assert report.own["promo_group"] == 1 and not report.failed
    assert _page(KEY) is None or _page(KEY).structure == {}
    assert os_.state_of(_page(OTHER)) == os_.STATE_OWN
    assert _shown(config, OTHER) == want
    again = sm.migrate_schema(site)
    assert not again.own and not again.failed
    assert [k for k, _ident in again.skipped[sm.SKIP_INVALID]] == ["promo_group"]


def test_group_with_only_draft_promotions_is_migrated_like_any_live_group(site, sm):
    """Правило `live_groups` не меняется: группа — любая непустая `Promotion.group`, статус
    акций не важен (черновики и завершённые тоже)."""
    promo(group=KEY, status="draft")
    config = {"promo_groups": {KEY: {"style": "magazin"}}}
    set_config(site, **config)
    assert KEY in {k for k, _label in os_.live_groups()}
    want = _old_view(config)
    report = sm.migrate_schema(site)
    assert report.own["promo_group"] == 1
    assert _shown(config) == want


def test_site_draft_is_not_touched(site, sm):
    """Неопубликованное: черновик сайта `_draft` ни перенос, ни снятие не трогают."""
    draft = {"promo_groups": {KEY: {"style": "countdown"}}}
    _styled(site, _draft=copy.deepcopy(draft))
    sm.migrate_schema(site)
    out, error = _run("--apply")
    assert error is None, out
    cfg = _cfg(site)
    assert cfg["_draft"] == draft
    assert pam.legacy_keys(cfg) == []


# ───────── снятие старых ключей ─────────


def _own_group(site, key: str = KEY, style: str = "magazin") -> dict:
    """Группа со своей структурой, у которой в настройках остался её старый код шаблона, а
    вид кода уже держат строки её страницы (ревью 23d HIGH-1: иначе ключ не снимается) —
    здесь «наследует», общие строки групп записаны по коду."""
    from apps.promotions import promo_parts
    from apps.promotions.models import PromoGroupPage

    surface = promo_parts.PROMO_GROUP
    rows = pp.rows_with(surface, [], pp.from_code(surface, style), explicit=True)
    set_config(
        site,
        page_blocks={"promo_group": rows},
        promo_groups={key: {"style": style, "layout": {"preset": "cols3"}}},
    )
    PromoGroupPage.objects.create(key=key, host=_host(key), structure={"v": 1})
    before = _cfg(site)
    assert _shown(before, key) == _old_view(before, key)
    return before


def test_drop_takes_the_key_of_a_group_with_own_structure(site):
    before = _own_group(site)
    out, error = _run()
    assert error is None, out
    assert "сняло бы 1: promo_groups.Sommer.style" in out
    assert _cfg(site) == before
    out, error = _run("--apply")
    assert error is None, out
    assert _cfg(site) == {**before, "promo_groups": {KEY: {"layout": {"preset": "cols3"}}}}
    assert "снято 1: promo_groups.Sommer.style" in out
    assert "ждёт 18d-1" not in out and "ждут 18d-1" not in out
    assert out.rstrip().endswith("Готово")


def test_drop_rerun_is_a_noop(site):
    _own_group(site)
    _run("--apply")
    after = _cfg(site)
    assert pam.legacy_keys(after) == []
    out, error = _run("--apply")
    assert error is None, out
    assert "снято ключей 0" in out and out.rstrip().endswith("Готово")
    assert _cfg(site) == after


def test_drop_undo_returns_the_group_key(site):
    before = _own_group(site)
    _run("--apply")
    assert _cfg(site) != before
    out, error = _run("--undo")
    assert error is None, out
    assert _cfg(site) == before


def test_migrate_then_drop_keeps_the_view_and_both_reruns_are_noops(site, sm):
    """Порядок выката: перенос M6 → снятие ключей; вид группы тот же, повторы ничего не меняют."""
    config = _styled(site)
    want = _old_view(config)
    sm.migrate_schema(site)
    out, error = _run("--apply")
    assert error is None, out
    cfg = _cfg(site)
    assert pam.legacy_keys(cfg) == []
    for flag in (False, True):
        with pam.legacy_view(flag):
            assert _shown(cfg) == want
    structure = copy.deepcopy(_page().structure)
    again = sm.migrate_schema(site)
    assert not again.own and not again.inherit and not again.failed
    out, error = _run("--apply")
    assert error is None, out
    assert _cfg(site) == cfg and _page().structure == structure


# ───────── ревью 23d HIGH-1: снятие ключа помеченной группы — только если вид уже в строках ─────────

NOT_IN_ROWS = "шаблон группы не в строках её страницы"


def _marked_group(site, structure: dict, key: str = KEY, **extra) -> dict:
    """Группа, помеченная ДО 23d (перенос стопки 18 со старым кандидатом): отметка есть, код
    шаблона остался только в ключе `style`."""
    from apps.promotions.models import PromoGroupPage

    promo(group=key)
    before = {"promo_groups": {key: {"style": "magazin"}}, **extra}
    set_config(site, **before)
    PromoGroupPage.objects.create(key=key, host=_host(key), structure=structure)
    return before


def _pre_23d_marks() -> list:
    from apps.core import structure_migration as sm

    return [
        {"v": 1},
        {"v": 1, "src": "migrate", "lh": "0" * 40},
        {"v": 1, "src": "migrate", "lh": sm.EMPTY_LH},  # прод, стопка 18: «наследует»
        {"v": 1, "lh": sm.EMPTY_LH},
        # ревью-2 LOW-4: своя копия с `rows` до 23d — строки хоста без кода шаблона
        {"v": 1, "src": "migrate", "lh": "0" * 40, "rows": [text_block("pb-own", "Nur diese")]},
    ]


@pytest.mark.parametrize("mark", range(5))
def test_drop_keeps_the_key_of_a_marked_group_whose_rows_lack_the_code(site, mark):
    """(а) Код шаблона в строки страницы не записан — ключ цел, строка отчёта, код ≠ 0;
    (в) повтор — то же."""
    before = _marked_group(site, _pre_23d_marks()[mark])
    assert _shown(before) != _old_view(before)
    for args in ((), ("--apply",), ("--apply",)):
        out, error = _run(*args)
        assert _cfg(site) == before, out
        row = next((r for r in out.splitlines() if NOT_IN_ROWS in r), "")
        assert "promo_groups.Sommer.style" in row and "ключ цел" in row, out
        assert "Seitenaufbau" in row and row.startswith("✗ ")
        assert "снято 1" not in out and "сняло бы 1" not in out
        assert error is not None and NOT_IN_ROWS in str(error)
        assert "materialize_page_axes" not in str(error)
        assert "шаблон группы не в строках 1" in out


def test_drop_takes_the_key_of_a_marked_group_whose_shared_rows_show_the_code(site):
    """(б) «Наследует», а общие строки групп уже дают вид кода — ключ снят; (в) повтор — 0."""
    from apps.promotions import promo_parts

    rows = pp.rows_with(
        promo_parts.PROMO_GROUP, [], pp.from_code(promo_parts.PROMO_GROUP, "magazin"), explicit=True
    )
    before = _marked_group(site, {"v": 1}, page_blocks={"promo_group": rows})
    before = _cfg(site)
    want = _old_view(before)
    assert _shown(before) == want
    out, error = _run("--apply")
    assert error is None, out
    assert "снято 1: promo_groups.Sommer.style" in out and NOT_IN_ROWS not in out
    after = _cfg(site)
    assert pam.legacy_keys(after) == [] and _shown(after) == want
    out, error = _run("--apply")
    assert error is None, out
    assert "снято ключей 0" in out and _cfg(site) == after


def test_drop_recomputes_when_the_group_structure_changes_under_it(site, monkeypatch):
    """Структуры групп читаются вне блокировки — входят в сверку под блокировкой: копию
    сменили во время прогона (вид кода из строк ушёл) — расчёт заново, ключ цел."""
    from apps.promotions.models import PromoGroupPage

    config = _styled(site)
    from apps.core import structure_migration as sm

    sm.migrate_schema(site)
    assert "rows" in _page().structure
    real = pam._cm.write_with_snapshot
    calls = []

    def racing(*args, **kwargs):
        if not calls:
            PromoGroupPage.objects.filter(key=KEY).update(structure={"v": 1})
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(pam._cm, "write_with_snapshot", racing)
    out, error = _run("--apply")
    assert _cfg(site) == config, out
    assert error is not None and NOT_IN_ROWS in out


# ───────── ревью-2 23d: режим чтения не меняет исход; помеченная группа без акций — сирота ─────────

ORPHAN = "группа без акций"


@pytest.mark.parametrize(
    "flag",
    [
        False,
        pytest.param(
            True, marks=pytest.mark.xfail(strict=True, reason="ревью-2 MEDIUM-1: до правки")
        ),
    ],
)
def test_drop_outcome_for_a_marked_group_does_not_depend_on_legacy_read(site, settings, flag):
    """MEDIUM-1: вид страницы без ключа считается только из строк (`legacy_view(False)`), а не
    в текущем режиме `PAGE_LEGACY_READ`. Код сайта не перенесён и совпадает со стилем группы,
    группа «наследует» без строк: при обоих режимах ключ цел."""
    settings.PAGE_LEGACY_READ = flag
    before = _marked_group(site, {"v": 1}, site_defaults={"promo_group_style": "magazin"})
    for args in ((), ("--apply",)):
        out, error = _run(*args)
        assert _cfg(site) == before, out
        row = next((r for r in out.splitlines() if NOT_IN_ROWS in r), "")
        assert "promo_groups.Sommer.style" in row and "ключ цел" in row, out
        assert error is not None and NOT_IN_ROWS in str(error)


def _marked_without_promos(site, key: str = KEY) -> dict:
    from apps.promotions.models import PromoGroupPage

    before = {"promo_groups": {key: {"style": "magazin"}}}
    set_config(site, **before)
    PromoGroupPage.objects.create(key=key, host=_host(key), structure={"v": 1})
    assert _shown(before, key) != _old_view(before, key)
    return before


@pytest.mark.xfail(strict=True, reason="ревью-2 MEDIUM-2: до правки")
def test_marked_group_without_promotions_is_an_orphan_not_a_rows_case(site):
    """MEDIUM-2: помеченная группа без акций экран типов не показывает — совет «перенести в
    Seitenaufbau» неисполним. Она — «группа без акций»: без флага ключ цел, код ≠ 0, подсказка
    `--drop-orphans`; с флагом снята под тем же снимком, `--undo` возвращает."""
    before = _marked_without_promos(site)
    out, error = _run("--apply")
    assert _cfg(site) == before, out
    row = next((r for r in out.splitlines() if ORPHAN in r), "")
    assert "promo_groups.Sommer.style" in row and "ключ цел" in row, out
    assert NOT_IN_ROWS not in out and "шаблон группы не в строках 0" in out
    assert error is not None and "--drop-orphans" in str(error)

    out, error = _run("--drop-orphans")
    assert error is None, out
    assert "сняло бы (группа без акций) 1: promo_groups.Sommer.style" in out
    assert _cfg(site) == before

    out, error = _run("--apply", "--drop-orphans")
    assert error is None, out
    assert "снято (группа без акций) 1: promo_groups.Sommer.style" in out
    assert pam.legacy_keys(_cfg(site)) == []
    out, error = _run("--undo")
    assert error is None, out
    assert _cfg(site) == before


def test_marked_builtin_type_with_promotions_is_not_an_orphan(site):
    """MEDIUM-2, правило сирот как у остальных групп: встроенный тип (`sys:*`) с акциями этого
    типа живой — `--drop-orphans` его ключ не снимает, строка «не в строках»."""
    key = "sys:reservation"
    promo(group="", promo_type="reservation")
    before = _marked_without_promos(site, key)
    out, error = _run("--apply", "--drop-orphans")
    assert _cfg(site) == before, out
    row = next((r for r in out.splitlines() if NOT_IN_ROWS in r), "")
    assert f"promo_groups.{key}.style" in row, out
    assert error is not None


@pytest.mark.xfail(strict=True, reason="ревью-2 MEDIUM-2: до правки")
def test_drop_orphans_recomputes_when_a_promotion_joins_the_marked_group(site, monkeypatch):
    """MEDIUM-2: акции помеченной группы читаются вне блокировки — входят в сверку под ней:
    акция появилась во время прогона — расчёт заново, группа живая, ключ цел."""
    before = _marked_without_promos(site)
    real = pam._cm.write_with_snapshot
    calls = []

    def racing(*args, **kwargs):
        if not calls:
            promo(group=KEY)
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(pam._cm, "write_with_snapshot", racing)
    out, error = _run("--apply", "--drop-orphans")
    assert calls, "запись не начиналась — сирота не распознана"
    assert _cfg(site) == before, out
    assert error is not None and NOT_IN_ROWS in out
