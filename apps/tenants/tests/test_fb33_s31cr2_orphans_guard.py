"""FB-33 31-CR2: предохранитель уборки `media/cblock/` по объёму.

База, которая отвечает пусто без ошибки (идёт восстановление, прочитана не та база), делает
сиротами все старые файлы. Тогда — ноль удалений, ERROR с цифрами, красная задача и команда;
обход — только явный флаг команды.
"""

import pytest
from django.core.management import CommandError, call_command

from apps.tenants.management.commands import cleanup_cblock_orphans as mod
from apps.tenants.tests.factories import TenantFactory
from apps.tenants.tests.test_fb33_s29d_cblock_orphans import _file, _url
from apps.tenants.tests.test_fb33_s29d_cblock_orphans import media as media  # noqa: PLC0414

pytestmark = pytest.mark.django_db

MIN = 4  # порог числа в тестах: сотни файлов ради настоящего не создаём


@pytest.fixture(autouse=True)
def small_threshold(monkeypatch):
    monkeypatch.setattr(mod, "ORPHAN_GUARD_MIN", MIN, raising=False)
    monkeypatch.setattr(mod, "ORPHAN_GUARD_SHARE", 0.25, raising=False)


def _files(media, prefix: str, count: int) -> list:
    return [_file(media, f"{prefix}{i:031x}.jpg") for i in range(count)]


def _tenant(live=()):
    return TenantFactory(
        schema_name="cbo31g",
        slug="cbo31g",
        site_config={"sections": [{"data": {"url": _url(path.name)}} for path in live]},
    )


def _all_exist(paths) -> bool:
    return all(path.exists() for path in paths)


def test_no_reference_at_all_deletes_nothing(media, caplog):
    """Ни один файл папки не занят — даже если файлов меньше порога числа."""
    _tenant()
    files = _files(media, "a", 2)
    with caplog.at_level("ERROR"):
        result = mod.cleanup(apply=True)
    assert _all_exist(files)
    assert result["blocked"] and result["deleted"] == 0 and result["orphans"] == 2
    record = next(r for r in caplog.records if r.levelname == "ERROR")
    assert "2" in record.getMessage()


def test_references_to_absent_files_only_do_not_count(media):
    """База от другого хранилища: ссылки есть, но ни одна — не на файл папки."""
    files = _files(media, "a", 2)
    TenantFactory(
        schema_name="cbo31g",
        slug="cbo31g",
        site_config={"sections": [{"data": {"url": _url("f" * 32 + ".jpg")}}]},
    )
    assert mod.cleanup(apply=True)["blocked"] and _all_exist(files)


def test_share_above_threshold_deletes_nothing(media):
    live = _files(media, "b", 3)
    _tenant(live)
    orphans = _files(media, "a", MIN + 1)
    result = mod.cleanup(apply=True)
    assert result["blocked"] and result["deleted"] == 0
    assert (result["orphans"], result["live"]) == (MIN + 1, 3)
    assert _all_exist(orphans + live)


def test_many_orphans_below_share_are_deleted(media):
    live = _files(media, "b", 3 * (MIN + 1))  # доля ровно 0.25 — не выше порога
    _tenant(live)
    orphans = _files(media, "a", MIN + 1)
    result = mod.cleanup(apply=True)
    assert not result["blocked"] and result["deleted"] == MIN + 1
    assert not any(path.exists() for path in orphans) and _all_exist(live)


def test_few_orphans_are_deleted_whatever_the_share(media):
    """Маленькая папка: доля велика, а файлов не больше порога — уборка не встаёт навсегда."""
    live = _files(media, "b", 1)
    _tenant(live)
    orphans = _files(media, "a", MIN)
    result = mod.cleanup(apply=True)
    assert not result["blocked"] and result["deleted"] == MIN
    assert not any(path.exists() for path in orphans) and _all_exist(live)


def test_young_files_do_not_dilute_the_share(media):
    live = _files(media, "b", 3)
    _tenant(live)
    orphans = _files(media, "a", MIN + 1)
    for i in range(30):
        _file(media, f"c{i:031x}.jpg", age=3600)
    assert mod.cleanup(apply=True)["blocked"] and _all_exist(orphans)


def test_nothing_to_delete_is_not_blocked(media):
    """Новая площадка: одни молодые загрузки без ссылок — удалять нечего, задача зелёная."""
    _tenant()
    _file(media, "c" * 32 + ".jpg", age=3600)
    result = mod.cleanup(apply=True)
    assert not result["blocked"] and result["failed"] is False


@pytest.mark.parametrize("empty_call", [1, 2])
def test_one_empty_collection_of_two_is_enough_to_block(media, monkeypatch, empty_call):
    """База стала отвечать пусто (или ожила) между двумя сборами ссылок."""
    live = _files(media, "b", 3)
    _tenant(live)
    orphans = _files(media, "a", 1)
    real, calls = mod.collect_refs, []

    def collect():
        calls.append(1)
        return (set(), {}) if len(calls) == empty_call else real()

    monkeypatch.setattr(mod, "collect_refs", collect)
    result = mod.cleanup(apply=True)
    assert len(calls) == 2 and result["blocked"] and _all_exist(orphans + live)


def test_task_is_red_and_does_not_bypass(media):
    from apps.tenants.tasks import cleanup_cblock_orphans_task

    _tenant()
    files = _files(media, "a", 2)
    with pytest.raises(mod.CleanupFailed, match="2"):
        cleanup_cblock_orphans_task()
    assert _all_exist(files)


def test_command_apply_fails_and_dry_run_reports(media, capsys):
    _tenant()
    files = _files(media, "a", 2)
    call_command("cleanup_cblock_orphans")
    out = capsys.readouterr().out
    assert "сирот 2" in out and "предохранитель" in out and "--allow-mass-delete" in out
    with pytest.raises(CommandError, match="предохранитель"):
        call_command("cleanup_cblock_orphans", "--apply")
    assert _all_exist(files)


def test_explicit_flag_bypasses_the_guard(media, capsys):
    _tenant()
    files = _files(media, "a", 2)
    call_command("cleanup_cblock_orphans", "--allow-mass-delete")  # без --apply — отчёт
    assert _all_exist(files)
    call_command("cleanup_cblock_orphans", "--apply", "--allow-mass-delete")
    assert not any(path.exists() for path in files)


def test_flag_does_not_bypass_a_read_failure(media, monkeypatch):
    def boom():
        raise RuntimeError("refs gone")

    monkeypatch.setattr(mod, "collect_refs", boom)
    files = _files(media, "a", 2)
    with pytest.raises(CommandError):
        call_command("cleanup_cblock_orphans", "--apply", "--allow-mass-delete")
    assert _all_exist(files)


def test_orphans_are_named_in_the_log(media, caplog):
    """Оператор сверяет список с живыми баннерами до `--apply` — одного числа мало."""
    live = _files(media, "b", 1)
    _tenant(live)
    orphan = _files(media, "a", 1)[0]
    with caplog.at_level("INFO"):
        mod.cleanup(apply=False)
    assert f"cblock/{orphan.name}" in caplog.text and live[0].name not in caplog.text


# --- ревью 31-CR2: частичный ответ базы ----------------------------------------------------


@pytest.mark.parametrize(
    "orphans, live, blocked",
    [
        (5, 1, False),  # маленькая папка: доля велика, потеря не больше пяти файлов
        (6, 1, True),  # HIGH: база ответила частично — один занятый файл не открывает уборку
        (20, 1, True),
        (50, 5000, False),
        (51, 5000, True),  # большая папка: доля мала, но столько за неделю не бросают
        (100, 300, True),
        (1, 0, True),
        (0, 0, False),
    ],
)
def test_real_thresholds(monkeypatch, orphans, live, blocked):
    """Боевые значения, а не подмена остальных тестов."""
    monkeypatch.undo()
    assert bool(mod._guard(orphans, live)) is blocked


def test_bypass_is_named_in_the_log_and_the_report(media, caplog, capsys):
    _tenant()
    _files(media, "a", 2)
    call_command("cleanup_cblock_orphans", "--allow-mass-delete")
    assert "предохранитель" in capsys.readouterr().out
    caplog.clear()
    with caplog.at_level("WARNING"):
        call_command("cleanup_cblock_orphans", "--apply", "--allow-mass-delete")
    assert "bypassed" in caplog.text and "would stop" not in caplog.text
    assert "предохранитель" in capsys.readouterr().out
