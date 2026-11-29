"""FB-33 M6a1 (план `docs/fb33-m6-plan-2026-11-27.md` §4.5): `lock_timeout` миграций схем.

Двенадцать `AddField` M6 на ≈ 136 схемах ждут `ACCESS EXCLUSIVE`; таймаут ставится снаружи —
переменной `PGOPTIONS` у обеих строк шага [6b] (`migrate_schemas --tenant`), а не `RunSQL` в
миграции. `$LOCK_ENV` и соседние `-e` раскрываются без кавычек (`# shellcheck disable=SC2086`),
поэтому значение — слитно, без пробела. У шагов [5], [6a] и [8] переменной нет.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PGOPTIONS = "-e PGOPTIONS=-clock_timeout=3000"


def _steps() -> dict[str, str]:
    """Текст `deploy.sh`, разрезанный по строкам `step "[N/8] …"` → {"5": …, "6b": …}."""
    text = (ROOT / "scripts" / "deploy.sh").read_text()
    parts = re.split(r'^\s*step "\[([0-9a-z]+)/8\][^\n]*\n', text, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}


def test_deploy_sh_tenant_migrate_has_lock_timeout():
    steps = _steps()
    tenant = [ln for ln in steps["6b"].splitlines() if "migrate_schemas --tenant" in ln]
    assert len(tenant) == 2, tenant  # параллельный проход и повтор по одной схеме
    for line in tenant:
        assert PGOPTIONS in line, line
        # ровно один аргумент: после `=` до пробела — всё значение
        value = re.search(r"-e PGOPTIONS=(\S*)", line).group(1)
        assert value == "-clock_timeout=3000", line
        assert line.index(PGOPTIONS) < line.index("migrate_schemas"), line
    for step in ("5", "6a", "8"):
        assert "PGOPTIONS" not in steps[step], f"шаг [{step}] не должен нести PGOPTIONS"
    # во всём файле — ровно две строки с переменной (обе в [6b])
    whole = (ROOT / "scripts" / "deploy.sh").read_text()
    assert whole.count("PGOPTIONS=") == 2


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


@pytest.mark.xfail(strict=True, reason="правка ревью M6a1: печать SHOW lock_timeout в [6b]")
def test_deploy_sh_prints_lock_timeout_before_tenant_migrate():
    """Шаг [6b] один раз печатает `SHOW lock_timeout` тем же окружением — до миграций."""
    body = _steps()["6b"]
    show = [ln for ln in body.splitlines() if "SHOW lock_timeout" in ln]
    assert len(show) == 1, show
    assert PGOPTIONS in show[0], show[0]
    assert body.index("SHOW lock_timeout") < body.index("migrate_schemas --tenant")
