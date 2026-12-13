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


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
def test_legacy_candidate_carries_group_code_into_rows(site):
    config = _styled(site)
    want = _old_view(config)
    assert want.view == "magazin"
    got = os_.candidate(config, _ref(), None, legacy=True)
    assert _row_view(got["rows"]) == want
    # каждая ось записана строкой: копия лежит вместо общих строк, а не слоем поверх
    assert {x["key"] for x in _axes(got["rows"])} == {"page_head", "main"}
    assert [x["id"] for x in got["rows"] if x.get("id")] == ["pb-s"]


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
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


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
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


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
def test_block_translations_survive_by_id(site):
    promo(group=KEY)
    host = _host(KEY)
    config = {
        "page_blocks": {host: [text_block("pb-g", "Gruppe"), text_block("pb-h", "Zwei")]},
        "promo_groups": {KEY: "magazin"},
        "i18n": {"en": {"page_blocks": {host: [{"title": "Group"}, {"title": "Two"}]}}},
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


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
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


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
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


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
def test_migration_rerun_changes_nothing(site, sm):
    config = _styled(site)
    sm.migrate_schema(site)
    first = copy.deepcopy(_page().structure)
    assert "rows" in first
    again = sm.migrate_schema(site)
    assert not again.own and not again.inherit and not again.skipped and not again.failed
    assert _page().structure == first
    assert _cfg(site) == config


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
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


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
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


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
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
    """Группа со своей структурой, у которой в настройках остался её старый код шаблона."""
    from apps.promotions.models import PromoGroupPage

    before = {"promo_groups": {key: {"style": style, "layout": {"preset": "cols3"}}}}
    set_config(site, **before)
    PromoGroupPage.objects.create(key=key, host=_host(key), structure={"v": 1})
    return before


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
def test_drop_takes_the_key_of_a_group_with_own_structure(site):
    before = _own_group(site)
    out, error = _run()
    assert error is None, out
    assert "сняло бы 1: promo_groups.Sommer.style" in out
    assert _cfg(site) == before
    out, error = _run("--apply")
    assert error is None, out
    assert _cfg(site) == {"promo_groups": {KEY: {"layout": {"preset": "cols3"}}}}
    assert "снято 1: promo_groups.Sommer.style" in out
    assert "ждёт 18d-1" not in out and "ждут 18d-1" not in out
    assert out.rstrip().endswith("Готово")


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
def test_drop_rerun_is_a_noop(site):
    _own_group(site)
    _run("--apply")
    after = _cfg(site)
    assert pam.legacy_keys(after) == []
    out, error = _run("--apply")
    assert error is None, out
    assert "снято ключей 0" in out and out.rstrip().endswith("Готово")
    assert _cfg(site) == after


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
def test_drop_undo_returns_the_group_key(site):
    before = _own_group(site)
    _run("--apply")
    assert _cfg(site) != before
    out, error = _run("--undo")
    assert error is None, out
    assert _cfg(site) == before


@pytest.mark.xfail(strict=True, reason="23d: поведения ещё нет — замок до кода")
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
