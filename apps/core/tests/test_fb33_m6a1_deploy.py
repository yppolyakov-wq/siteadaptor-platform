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

pytestmark = pytest.mark.xfail(strict=True, reason="M6a1: PGOPTIONS ещё нет")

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
