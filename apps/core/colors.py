"""Цвета и контраст WCAG 2.x — общий слой витрины и городского портала (PH-12b).

`ink_on` — текст ПОВЕРХ цветного фона (берём из белого/тёмного то, что контрастнее; витрина —
`--accent-ink`, портал — `--portal-ink`). `readable_on_white` — сам цвет как текст на белом
(ссылки цветом бренда): затемняем, пока контраст не станет ≥ 4,5:1. `normalize_hex` —
допускает только `#rrggbb`: цвет из админки попадает в `<style>`, мусор там — CSS-инъекция.
"""

import re

INK_DARK = "#111827"
INK_LIGHT = "#ffffff"
#: 24A-ink-mid: на «средних» акцентах (#208890) ни белый, ни INK_DARK не дают 4,5:1 — тогда чёрный
INK_BLACK = "#000000"
AA = 4.5
_HEX = re.compile(r"#[0-9a-fA-F]{6}")


def normalize_hex(value, default: str = INK_DARK) -> str:
    value = (value or "").strip() if isinstance(value, str) else ""
    return value.lower() if _HEX.fullmatch(value) else default


def rel_luminance(hex_color: str) -> float:
    """Относительная яркость WCAG 2.x (sRGB линеаризуется по каналам)."""

    def lin(c: int) -> float:
        v = c / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((rel_luminance(a), rel_luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def ink_on(background: str) -> str:
    """DL-5/SP-17: цвет текста поверх фона — тот, что даёт БОЛЬШИЙ контраст; оба < 4,5:1 — чёрный (24A-ink-mid).
    Не-hex/битое значение → белый (fail-safe, как раньше у витрины)."""
    background = (background or "").strip()
    if not _HEX.fullmatch(background):
        return INK_LIGHT
    on_white = contrast(INK_LIGHT, background)
    on_dark = contrast(INK_DARK, background)
    if max(on_white, on_dark) < AA:
        # 24A-ink-mid: белый < 4,5 ⇒ чёрный ≥ 21/4,5 > 4,5 — чёрный проходит всегда
        return INK_BLACK
    return INK_DARK if on_dark > on_white else INK_LIGHT


#: 29f: приглушённый текст (`text-gray-400/500`) на ТЁМНОМ фоне карточек — светлый серый, если он ≥ 4,5:1.
MUTED_ON_DARK = "#d1d5db"


def muted_ink_on(background) -> str:
    """29f (ревью 28-B-review-low 3): цвет приглушённого текста на фоне карточки `--sf-bg`.
    Светлый фон (или не-hex) — "" (действует слой 28d `#5b6472`); тёмный (белые чернила контрастнее) —
    `MUTED_ON_DARK`, если он даёт 4,5:1, иначе белый."""
    background = background.strip() if isinstance(background, str) else ""
    if not _HEX.fullmatch(background) or ink_on(background) != INK_LIGHT:
        return ""
    return MUTED_ON_DARK if contrast(MUTED_ON_DARK, background) >= AA else INK_LIGHT


#: 29-DR (H1 ревью): «зелёный» текст (`text-emerald-600`, слой 28d `#065f46` — 2,3:1 на `#111827`) на тёмной карточке.
OK_ON_DARK = "#6ee7b7"
#: Цвета слоя 28d на светлом фоне — их возвращает `section_inks` светлой секции на тёмном сайте.
MUTED_ON_LIGHT = "#5b6472"
OK_ON_LIGHT = "#065f46"


def ok_ink_on(background) -> str:
    """29-DR: цвет «зелёного» текста на фоне карточки: светлый фон или не-hex — "" (слой 28d), тёмный —
    `OK_ON_DARK`, если он даёт 4,5:1, иначе белый."""
    if not muted_ink_on(background):
        return ""
    background = background.strip()
    return OK_ON_DARK if contrast(OK_ON_DARK, background) >= AA else INK_LIGHT


def _mix(a: str, b: str, t: float) -> str:
    """Линейное смешение a → b (t = доля b) в sRGB."""
    ca = [int(a[i : i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i : i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb, strict=True))


def readable_on_white(color: str) -> str:
    """Цвет как текст на белом с контрастом ≥ 4,5:1: затемняем к INK_DARK шагами 10 %.
    Сам бренд, если он уже проходит, не трогаем."""
    color = normalize_hex(color)
    for step in range(11):
        candidate = _mix(color, INK_DARK, step / 10)
        if contrast(candidate, INK_LIGHT) >= AA:
            return candidate
    return INK_DARK
