"""T-36: оглавление приложения из кода — `scripts/app_index.py <приложение>`.

Рукописные карты областей покрывают четверть–половину файлов и устаревают; два замера
(`docs/audit/ab-skills-models-2026-12-04.md`) пользы обязательного чтения карт не показали. Оглавление
строится из кода в момент запроса: файл, публичные имена и сколько файлов снаружи их зовёт, адреса,
тесты. Покрывает любой файл приложения и не требует поддержки.
"""

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _mod(name):
    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


SOURCES = {
    "apps/shop/lib.py": "def page(x):\n    return x\n\ndef _hidden():\n    return 1\n",
    "apps/shop/views.py": "from apps.shop.lib import page\n\ndef view(request):\n    return page(1)\n",
    "apps/shop/urls.py": (
        "from django.urls import path\nfrom . import views\n"
        "urlpatterns = [path('shop/', views.view, name='shop')]\n"
    ),
    "apps/other/use.py": "from apps.shop.lib import page\nX = page(2)\n",
}


def test_rows_list_every_file_with_public_names_and_outside_use():
    ai = _mod("app_index")
    rows = ai.rows("shop", SOURCES, tests={"apps/shop/lib.py": ["apps/shop/tests/test_lib.py"]})
    by = {r["path"]: r for r in rows}
    assert set(by) == {"apps/shop/lib.py", "apps/shop/views.py", "apps/shop/urls.py"}
    assert by["apps/shop/lib.py"]["names"] == [("page", 2, 2)]
    assert by["apps/shop/lib.py"]["tests"] == 1 and by["apps/shop/views.py"]["tests"] == 0
    assert by["apps/shop/views.py"]["routes"] == ["shop/"]


def test_report_on_real_app_covers_every_file():
    ai = _mod("app_index")
    out = ai.report(ROOT, "promotions")
    files = [
        p.relative_to(ROOT).as_posix()
        for p in (ROOT / "apps/promotions").rglob("*.py")
        if "/tests/" not in p.as_posix()
        and "/migrations/" not in p.as_posix()
        and p.name != "__init__.py"
    ]
    assert files and all(f"`{f}`" in out for f in files)
    assert "price_layer.py" in out and "без тестов" in out


def test_unknown_app_is_reported():
    ai = _mod("app_index")
    assert ai.report(ROOT, "nope").startswith("✗")


def test_project_page_counts_files_without_tests_and_names_the_index():
    pp = _mod("project_page")
    template = (ROOT / "scripts" / "project_page_template.html").read_text(encoding="utf-8")
    assert "app_index.py" in template and "untested" in template
    assert "untested" in pp.collect.__code__.co_consts or "untested" in (
        ROOT / "scripts" / "project_page.py"
    ).read_text(encoding="utf-8")
