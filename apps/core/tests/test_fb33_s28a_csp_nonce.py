"""FB-33 стопка 28, срез 28a: nonce у каждого инлайн-скрипта витрины (`20-csp-rest`, `22-banner-nonce`).

План `docs/fb33-stack28-plan-2026-12-14.md` §1.1, §6:
- сторож: каждый шаблон, который витрина может отрендерить (шаблоны витрины, `konto/*`, `community/space.html`
  и всё, что они подключают `include`/`extends` и тегами-включениями), несёт у инлайн-`<script>` nonce-форму и не
  содержит атрибутов-обработчиков `on…=` (в блокирующем CSP они не исполнятся);
- рендер через middleware: каждый инлайн-скрипт страницы несёт nonce заголовка;
- общие партиалы (плитка фото, загрузчик карт) выводят nonce только с параметром витрины — кабинет и портал
  не получают nonce в заголовке (иначе `'unsafe-inline'` перестаёт действовать и идёт поток отчётов);
- konto: подтверждение удаления — `data-confirm` + обработчик в скрипте `_base.html` с nonce, без `onsubmit`.
Кэш витрины подставляет nonce меткой на каждой выдаче — держит `apps/core/tests/test_se5a1_csrf_slot.py`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.http import HttpResponse
from django.template import Context, Template
from django.test import RequestFactory

from apps.core import middleware
from apps.core.middleware import CSPReportOnlyMiddleware

ROOT = Path(__file__).resolve().parents[3]
TPL = ROOT / "templates"

#: Корни: всё, что рендерит витрина бизнеса (страницы и партиалы витрины, кабинет покупателя, сообщество).
ROOTS = (
    *sorted((TPL / "storefront").rglob("*.html")),
    *sorted((TPL / "konto").glob("*.html")),
    TPL / "community" / "space.html",
)
#: Теги-включения витрины → их шаблон (`{% sf_map_loader %}` не виден поиску `include`).
INCLUSION_TAGS = {"sf_map_loader": "core/_map_loader.html"}

INCLUDE_RE = re.compile(r"""\{%\s*(?:include|extends)\s+["']([^"']+)["']""")
SCRIPT_RE = re.compile(r"<script\b[^>]*>", re.S)
HANDLER_RE = re.compile(r"""<[a-zA-Z][^<>]*?\son[a-z]+\s*=\s*["']""", re.S)
NONCE_FORM = 'nonce="{{'


def _closure() -> set[Path]:
    seen: set[Path] = set()
    todo = list(ROOTS)
    while todo:
        path = todo.pop()
        if path in seen or not path.exists():
            continue
        seen.add(path)
        text = path.read_text(encoding="utf-8")
        for name in INCLUDE_RE.findall(text):
            todo.append(TPL / name)
        for tag, name in INCLUSION_TAGS.items():
            if re.search(r"\{%\s*" + tag + r"\b", text):
                todo.append(TPL / name)
    return seen


def _source(path: Path) -> str:
    """Исходник без комментариев шаблона (в них слово `<script>` бывает пояснением)."""
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"\{%\s*comment\s*%\}.*?\{%\s*endcomment\s*%\}", "", text, flags=re.S)
    return re.sub(r"\{#.*?#\}", "", text)


def _inline(tag: str) -> bool:
    return "src=" not in tag and not re.search(r"""type=["']application/(ld\+)?json""", tag)


def test_closure_covers_known_partials():
    names = {p.relative_to(TPL).as_posix() for p in _closure()}
    for must in (
        "storefront/_base.html",
        "catalog/_photo_add_tile.html",
        "core/_map_loader.html",
        "storefront/sections/_banner_slider_script.html",
        "konto/profile.html",
    ):
        assert must in names, must


def test_every_storefront_inline_script_carries_nonce_form():
    bare = []
    for path in sorted(_closure()):
        for tag in SCRIPT_RE.findall(_source(path)):
            if _inline(tag) and NONCE_FORM not in tag:
                bare.append(f"{path.relative_to(TPL)}: {tag[:60]}")
    assert not bare, "инлайн-скрипт без nonce:\n" + "\n".join(bare)


def test_no_inline_event_handler_attributes_on_storefront():
    found = []
    for path in sorted(_closure()):
        text = re.sub(r"<script\b.*?</script>", "", _source(path), flags=re.S)
        found += [f"{path.relative_to(TPL)}: {m.group(0)[-40:]}" for m in HANDLER_RE.finditer(text)]
    assert not found, "обработчик-атрибут на витрине:\n" + "\n".join(found)


# --- общие партиалы: nonce только с параметром витрины ---------------------------------------
def _render_through_csp(source: str, extra: dict | None = None):
    tpl = Template(source)

    def view(request):
        ctx = {"request": request, **(extra or {})}
        return HttpResponse(tpl.render(Context(ctx)), content_type="text/html")

    return CSPReportOnlyMiddleware(view)(RequestFactory().get("/"))


@pytest.fixture
def _nonce_header(monkeypatch, settings):
    monkeypatch.setattr(middleware, "CSP_NONCE_IN_HEADER", True)
    settings.CSP_REPORT_ONLY = "default-src 'self'; script-src 'self' 'unsafe-inline'"


def _header_nonce(resp):
    found = re.search(r"'nonce-([^']+)'", resp["Content-Security-Policy-Report-Only"])
    return found.group(1) if found else None


def test_photo_tile_in_cabinet_does_not_mark_nonce(_nonce_header):
    resp = _render_through_csp('{% include "catalog/_photo_add_tile.html" %}')
    assert _header_nonce(resp) is None
    assert "nonce=" not in resp.content.decode()


def test_photo_tile_on_storefront_carries_header_nonce(_nonce_header):
    resp = _render_through_csp('{% include "catalog/_photo_add_tile.html" with sf_nonce=1 %}')
    nonce = _header_nonce(resp)
    assert nonce and f'<script nonce="{nonce}">' in resp.content.decode()


def test_community_space_passes_storefront_flag_to_photo_tile():
    text = (TPL / "community" / "space.html").read_text(encoding="utf-8")
    assert re.search(r'include "catalog/_photo_add_tile.html"[^%]*sf_nonce=1', text)


def test_map_loader_without_storefront_flag_does_not_mark_nonce(_nonce_header):
    resp = _render_through_csp("{% load sf_map %}{% sf_map_loader %}")
    assert _header_nonce(resp) is None
    assert "nonce=" not in resp.content.decode()


def test_map_loader_with_storefront_flag_carries_header_nonce(_nonce_header):
    resp = _render_through_csp("{% load sf_map %}{% sf_map_loader storefront=True %}")
    nonce = _header_nonce(resp)
    assert nonce and f'nonce="{nonce}"' in resp.content.decode()


def test_storefront_maps_pass_flag_portal_does_not():
    for name in ("storefront/_point_map.html", "storefront/_route.html"):
        assert "{% sf_map_loader storefront=True %}" in (TPL / name).read_text(encoding="utf-8")
    portal = (TPL / "aggregator" / "_map.html").read_text(encoding="utf-8")
    assert "{% sf_map_loader %}" in portal and "storefront=" not in portal


def test_every_storefront_use_of_shared_partials_passes_storefront_flag():
    """28-A2 (ревью security L1): любой шаблон витрины, включающий общий партиал, передаёт флаг витрины —
    иначе на странице с nonce в заголовке скрипт партиала без nonce (в блокирующем режиме не исполнится)."""
    missing = []
    for path in sorted(_closure()):
        text = _source(path)
        for m in re.finditer(r'\{%\s*include\s+"catalog/_photo_add_tile\.html"[^%]*%\}', text):
            if "sf_nonce=1" not in m.group(0):
                missing.append(f"{path.relative_to(TPL)}: {m.group(0)}")
        for m in re.finditer(r"\{%\s*sf_map_loader\b[^%]*%\}", text):
            if "storefront=True" not in m.group(0):
                missing.append(f"{path.relative_to(TPL)}: {m.group(0)}")
    assert not missing, "общий партиал на витрине без флага:\n" + "\n".join(missing)


# --- konto: подтверждение без onsubmit ---------------------------------------------------
@pytest.mark.parametrize(
    "name,msgid",
    [
        ("konto/home.html", "Cancel this booking?"),
        ("konto/profile.html", "Delete all your data? This cannot be undone."),
    ],
)
def test_konto_confirm_is_data_attribute(name, msgid):
    text = (TPL / name).read_text(encoding="utf-8")
    assert "onsubmit" not in text
    assert f'data-confirm="{{% trans "{msgid}" %}}"' in text


def test_base_binds_data_confirm_handler_in_nonce_script():
    text = (TPL / "storefront" / "_base.html").read_text(encoding="utf-8")
    scripts = re.findall(r"(<script\b[^>]*>)(.*?)</script>", text, re.S)
    handler = [tag for tag, body in scripts if "form[data-confirm]" in body]
    assert handler and all(NONCE_FORM in tag for tag in handler)
    body = next(b for _, b in scripts if "form[data-confirm]" in b)
    assert "preventDefault" in body and "confirm(" in body
