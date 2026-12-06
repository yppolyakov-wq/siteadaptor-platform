"""FB-33 M6a1 (план `docs/fb33-m6-plan-2026-11-27.md` §4.5): `lock_timeout` миграций схем.

Двенадцать `AddField` M6 на ≈ 136 схемах ждут `ACCESS EXCLUSIVE`; таймаут ставится снаружи —
переменной `PGOPTIONS` у обеих строк шага [6b] (`migrate_schemas --tenant`), а не `RunSQL` в
миграции. `$LOCK_ENV` и соседние `-e` раскрываются без кавычек (`# shellcheck disable=SC2086`),
поэтому значение — слитно, без пробела. У шагов [5], [6a] и [8] переменной нет.

FB-33 O1 (7.4): шаги [5]–[6b] сведены в `manage.py deploy_migrate` под одной блокировкой —
переменную ставит команда подпроцессам миграций схем бизнесов, в deploy.sh её нет.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_deploy_sh_tenant_migrate_has_lock_timeout():
    """FB-33 O1 (7.4): миграции схем бизнесов ведёт `deploy_migrate` (шаг [5] под одной
    блокировкой) — переменная ставится там и только миграциям схем бизнесов."""
    from unittest import mock

    from apps.core.management.commands import deploy_migrate

    assert deploy_migrate.TENANT_PGOPTIONS == "-clock_timeout=3000"
    calls = []
    codes = {"migration_state": 1, "migrate_schemas --tenant --executor": 1}

    def fake(argv, env=None):
        key = " ".join(argv)
        calls.append((key, env))
        return next((c for p, c in codes.items() if key.startswith(p)), 0)

    with mock.patch.object(deploy_migrate, "_manage", fake):
        assert deploy_migrate.Command()._segment() == 0
    tenant = [env for key, env in calls if key.startswith("migrate_schemas --tenant")]
    assert len(tenant) == 2  # параллельный проход и повтор по одной схеме
    assert all(env == {"PGOPTIONS": "-clock_timeout=3000"} for env in tenant), tenant
    others = [key for key, env in calls if not env]
    assert others == [
        "migrate_schemas --shared",
        "ensure_template_schema",
        "migration_state --check",
    ]
    # в самом deploy.sh переменной больше нет
    whole = (ROOT / "scripts" / "deploy.sh").read_text()
    assert "PGOPTIONS=" not in whole


def test_m6_databases_options_do_not_override_pgoptions():
    """`OPTIONS["options"]` у БД перебил бы `PGOPTIONS` (libpq берёт параметр соединения выше
    переменной окружения): ни один модуль настроек его не задаёт."""
    import ast

    from django.conf import settings

    assert "options" not in settings.DATABASES["default"].get("OPTIONS", {})
    for name in ("base", "production", "stand", "_stand", "development"):
        tree = ast.parse((ROOT / "config" / "settings" / f"{name}.py").read_text())
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Expr)):
                continue
            if "DATABASES" not in ast.unparse(node):
                continue
            consts = {c.value for c in ast.walk(node) if isinstance(c, ast.Constant)}
            assert "options" not in consts, f"{name}.py: {ast.unparse(node)[:120]}"


def test_deploy_sh_prints_lock_timeout_before_tenant_migrate():
    """Отрезок миграций один раз печатает `SHOW lock_timeout` тем же окружением — до миграций
    схем бизнесов (FB-33 O1: в `deploy_migrate`)."""
    from unittest import mock

    from apps.core.management.commands import deploy_migrate

    calls = []

    def fake(argv, env=None):
        calls.append((" ".join(argv), env))
        return 1 if argv[0] == "migration_state" else 0

    with mock.patch.object(deploy_migrate, "_manage", fake):
        deploy_migrate.Command()._segment()
    show = [i for i, (key, _env) in enumerate(calls) if "SHOW lock_timeout" in key]
    assert len(show) == 1, calls
    assert calls[show[0]][1] == {"PGOPTIONS": "-clock_timeout=3000"}
    assert calls[show[0] + 1][0].startswith("migrate_schemas --tenant")
