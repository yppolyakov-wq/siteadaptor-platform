"""FB-33 ст.21, 21d2 — ревью БД (MEDIUM-1, LOW-1): исключения полос вычитаются в SQL ДО
LIMIT, а у каждого среза есть добивка по pk (стабильный набор при равных датах)."""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.promotions import promo_parts
from apps.promotions.tests.test_fb33_s21d2_strips import (
    _page,
    _promo,
    _strip,
    _tenant,
)

pytestmark = pytest.mark.django_db


def _titles(strip):
    return [t for t in ("S21-E1", "S21-E2", "S21-E3", "S21-E4", "S21-E5", "S21-Rest") if t in strip]


@pytest.mark.xfail(strict=True, reason="21d2 ревью БД M1: «Empfohlen» вычитается после LIMIT")
def test_ending_takes_the_fifth_when_the_first_four_are_featured():
    t = _tenant()
    for i, title in enumerate(("S21-E1", "S21-E2", "S21-E3", "S21-E4"), start=1):
        _promo(title, empfohlen=True, ends_in=1 + i / 10)
    _promo("S21-E5", ends_in=2.5)
    _promo("S21-Rest", ends_in=30)
    body = _page(t)
    assert _titles(_strip(body, "ending")) == ["S21-E5"]


@pytest.mark.xfail(
    strict=True, reason="21d2 ревью БД M1: герой вычитается из «Empfohlen» после LIMIT"
)
def test_featured_stays_four_cards_after_the_hero_is_taken_out():
    t = _tenant(promo_page_style="schaufenster")
    for title in ("S21-E1", "S21-E2", "S21-E3", "S21-E4", "S21-E5"):
        _promo(title, empfohlen=True)  # новейшая (E5) = герой
    body = _page(t)
    assert "data-promo-hero" in body
    assert len(_titles(_strip(body, "featured"))) == 4


@pytest.mark.xfail(strict=True, reason="21d2 ревью БД L1: у среза с LIMIT нет добивки по pk")
@pytest.mark.parametrize("kind", ["featured", "ending", "upcoming"])
def test_strip_slices_are_tie_broken_by_pk(kind):
    _promo(
        "S21-E1",
        empfohlen=True,
        ends_in=1,
        starts_in=2 if kind == "upcoming" else None,
        status="scheduled" if kind == "upcoming" else "active",
    )
    with CaptureQueriesContext(connection) as ctx:
        promo_parts.strip_data(kind, timezone.now())
    sql = next(
        q["sql"] for q in ctx.captured_queries if "LIMIT" in q["sql"] and "ORDER BY" in q["sql"]
    )
    order = sql.split("ORDER BY", 1)[1].split("LIMIT", 1)[0]
    assert order.count(",") >= 1 and '"id"' in order
