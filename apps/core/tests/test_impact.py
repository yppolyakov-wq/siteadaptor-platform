"""T-33: «что заденет правка» — по функции или файлу: кто зовёт, адреса, шаблоны, тесты, ловушки.

Справка T-15 (`codemap.py`) отвечает на уровне файла: кто импортирует. Правят же функцию, и вопрос
исполнителя — «кого я сломаю»: какие вызовы (со строкой и функцией вокруг), какой адрес ведёт на
вьюху, какие шаблоны она рисует и кто включает шаблон, какие ловушки карта области записала именно
про это имя. Замер T-30 показал, что карта целиком поисков не сокращает; `scripts/impact.py` даёт
тот же ответ точечно и из кода в момент запроса.
"""

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _mod():
    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    spec = importlib.util.spec_from_file_location("impact", ROOT / "scripts" / "impact.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["impact"] = mod
    spec.loader.exec_module(mod)
    return mod


LIB = "def page(x):\n    return x\n\ndef other():\n    return page(1)\n"
USER = (
    "from apps.core import lib\n"
    "from apps.core.lib import page\n\n"
    "def view(request):\n"
    "    return render(request, 'shop/detail.html', {'p': page(2)})\n\n"
    "class Form:\n"
    "    def clean(self):\n"
    "        return lib.page(3)\n\n"
    "TOP = page\n"
)


def test_callers_name_line_and_enclosing_function():
    im = _mod()
    got = im.callers(
        "page", "apps/core/lib.py", {"apps/core/lib.py": LIB, "apps/shop/views.py": USER}
    )
    assert got == [
        ("apps/core/lib.py", 5, "other"),
        ("apps/shop/views.py", 5, "view"),
        ("apps/shop/views.py", 9, "Form.clean"),
        ("apps/shop/views.py", 11, ""),
    ]


def test_callers_skip_definition_and_import_lines():
    im = _mod()
    got = im.callers(
        "page", "apps/core/lib.py", {"apps/core/lib.py": LIB, "apps/shop/views.py": USER}
    )
    assert ("apps/core/lib.py", 1, "") not in got
    assert all(line != 2 for path, line, _ in got if path.endswith("views.py"))


def test_callers_ignore_same_name_that_is_not_ours():
    im = _mod()
    foreign = (
        "from apps.other.lib import page\n\ndef f(page):\n    logger = page\n    return page.x\n"
    )
    relative = "from . import lib as L\n\ndef g():\n    return L.page()\n"
    got = im.callers(
        "page",
        "apps/core/lib.py",
        {"apps/core/lib.py": LIB, "apps/x/foreign.py": foreign, "apps/core/rel.py": relative},
    )
    assert got == [("apps/core/lib.py", 5, "other"), ("apps/core/rel.py", 4, "g")]


def test_renders_lists_templates_of_one_function():
    im = _mod()
    assert im.renders(USER, "view") == ["shop/detail.html"]
    assert im.renders(USER, "Form") == []


URLS = (
    "from django.urls import path\n"
    "from . import views\n"
    "from .views import Detail\n"
    "urlpatterns = [\n"
    "    path('shop/<int:pk>/', views.view, name='shop-detail'),\n"
    "    path('shop/x/', Detail.as_view(), name='shop-x'),\n"
    "    path('other/', views.other),\n"
    "]\n"
)


def test_routes_find_function_and_class_views():
    im = _mod()
    assert im.routes(URLS, "view") == [("shop/<int:pk>/", "shop-detail")]
    assert im.routes(URLS, "Detail") == [("shop/x/", "shop-x")]
    assert im.routes(URLS, "other") == [("other/", "")]
    assert im.routes(URLS, "missing") == []


MAP = (
    "## 3. Писатели\n"
    "- `page` пишет в черновик\n\n"
    "## 8. Ловушки\n"
    "- `page()` нельзя звать до `draft_applies` — вернёт общий хост\n"
    "- про другое\n\n"
    "## 9. Дальше\n"
    "- `page` ещё раз\n"
)


def test_traps_only_from_traps_section():
    im = _mod()
    assert im.traps(MAP, ("page",)) == [
        "- `page()` нельзя звать до `draft_applies` — вернёт общий хост"
    ]
    assert im.traps(MAP, ("nothing",)) == []


def test_template_users_include_extends_and_render():
    im = _mod()
    templates = {
        "templates/shop/list.html": "{% include 'shop/detail.html' with x=1 %}",
        "templates/shop/base.html": "<p>detail.html</p>",
        "templates/shop/child.html": '{% extends "shop/detail.html" %}',
    }
    assert im.template_users("shop/detail.html", templates, {"apps/shop/views.py": USER}) == [
        "apps/shop/views.py",
        "templates/shop/child.html",
        "templates/shop/list.html",
    ]


def test_hot_counts_outside_files_per_public_name():
    im = _mod()
    got = im.hot("apps/core/lib.py", {"apps/core/lib.py": LIB, "apps/shop/views.py": USER})
    assert got == [("page", 1, 3), ("other", 0, 0)]


def test_report_on_real_function_names_callers_and_tests():
    im = _mod()
    out = im.report(ROOT, "apps/core/fsm.py::apply")
    assert "## Кто зовёт" in out
    assert "## Тесты" in out
    assert "Не видно" in out


def test_session_brief_tells_executor_to_run_impact():
    text = (ROOT / "scripts" / "session_brief.py").read_text(encoding="utf-8")
    assert "scripts/impact.py" in text
