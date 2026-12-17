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
    assert "#5b6472" in built and "#065f46" in built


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


# --- 29f (3): тёмный фон карточек (`--sf-bg`) и зелёный на #e5e7eb (ревью 28-B-review-low) -----------------
CONTEXT = Path(settings.BASE_DIR) / "apps" / "core" / "context.py"
DARK_SCOPE = ":where(body[data-sf-bg-dark] :is(.sf-card, .cb-box))"


def test_muted_ink_on_card_bg():
    """Приглушённый текст на карточке: светлый фон — слой 28d как был (""); тёмный — #d1d5db, если он ≥ 4,5:1,
    иначе белый; мусор — "" (fail-safe: без признака тёмного фона)."""
    from apps.core.colors import contrast, muted_ink_on

    assert muted_ink_on("#ffffff") == ""
    assert muted_ink_on("#f2f5f0") == ""
    assert muted_ink_on("") == "" and muted_ink_on("red") == "" and muted_ink_on(None) == ""
    assert muted_ink_on("#111827") == "#d1d5db"
    assert muted_ink_on("#6b7280") == "#ffffff"  # средний серый: #d1d5db ≈ 3,3:1
    for bg in ("#111827", "#1f2937", "#374151", "#4b5563", "#6b7280", "#0f172a", "#7c3aed"):
        ink = muted_ink_on(bg)
        if ink:
            assert contrast(ink, bg) >= 4.5, bg


def test_dark_card_bg_marks_body_and_sets_muted_variable():
    base = BASE.read_text(encoding="utf-8")
    body = next(line for line in base.splitlines() if line.startswith("<body"))
    assert "{% if storefront_card_muted %} data-sf-bg-dark{% endif %}" in body
    assert (
        "{% if storefront_card_muted %}--sf-muted:{{ storefront_card_muted }};{% endif %}" in body
    )
    assert '"storefront_card_muted": colors.muted_ink_on(' in CONTEXT.read_text(encoding="utf-8")


def test_dark_card_layer_in_source_and_build():
    src = SRC.read_text(encoding="utf-8")
    rule = src.split(DARK_SCOPE, 1)[1].split("}", 1)[0]
    assert ".text-gray-400" in rule and ".text-gray-500" in rule
    assert "var(--sf-muted, #d1d5db)" in rule
    # слой тёмного фона идёт после слоя 28d — при равной специфичности (0,1,0) он сильнее
    assert src.index(DARK_SCOPE) > src.index(f"{SCOPE} .text-gray-400,")
    built = BUILT.read_text(encoding="utf-8")
    assert "data-sf-bg-dark" in built and "var(--sf-muted,#d1d5db)" in built.replace(", ", ",")


def test_emerald_on_gray_200_is_aa():
    """`#047857` на `#e5e7eb` — 4,43:1; `#065f46` — ≥ 4,5:1 и на #e5e7eb, и на белом."""
    from apps.core.colors import contrast

    src = SRC.read_text(encoding="utf-8")
    rule = src.split(f"{SCOPE} .text-emerald-600", 1)[1].split("}", 1)[0]
    assert "#065f46" in rule and "#047857" not in rule
    for bg in ("#ffffff", "#f9fafb", "#f2f5f0", "#e5e7eb"):
        assert contrast("#065f46", bg) >= 4.5, bg
