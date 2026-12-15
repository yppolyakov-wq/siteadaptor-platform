"""FB-33 стопка 28, срез 28d: контраст приглушённого текста витрины слоем CSS (решение 5 — A, эталонов 0).

Замер — стенд `scripts/fb33_s24a_stand.py` (2026-12-15: 556 ✓ 20 ✗ → 576 ✓ 0 ✗). Здесь — сторож слоя: правила есть в
исходнике и в сборке, область — только `<body>` витрины, тёмная тема не перебивается.
"""

from pathlib import Path

from django.conf import settings

SRC = Path(settings.BASE_DIR) / "static" / "src" / "app.css"
BUILT = Path(settings.BASE_DIR) / "static" / "css" / "app.css"
BASE = Path(settings.BASE_DIR) / "templates" / "storefront" / "_base.html"
SCOPE = ":where(html:not(.dark) body.flex-col.overflow-x-hidden)"


def test_layer_rules_in_source_and_build():
    src = SRC.read_text(encoding="utf-8")
    assert f"{SCOPE} .text-gray-400," in src and f"{SCOPE} .text-emerald-600" in src
    assert 'label[for="id_listing_sort"] > span.hidden' in src
    built = BUILT.read_text(encoding="utf-8")
    assert "#5b6472" in built and "#047857" in built


def test_scope_classes_are_storefront_body_only():
    body = next(
        line for line in BASE.read_text(encoding="utf-8").splitlines() if line.startswith("<body")
    )
    assert "flex-col" in body and "overflow-x-hidden" in body
    others = [
        p
        for p in (Path(settings.BASE_DIR) / "templates").rglob("*.html")
        if p != BASE
        and "<body" in (t := p.read_text(encoding="utf-8"))
        and "overflow-x-hidden" in t.split("<body", 1)[1].split(">", 1)[0]
        and "flex-col" in t.split("<body", 1)[1].split(">", 1)[0]
    ]
    assert not others, others
