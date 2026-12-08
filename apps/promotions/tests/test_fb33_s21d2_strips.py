"""FB-33 стопка 21, срез 21d2: блоки «Empfohlen», «Endet bald», «Demnächst» страницы акций.

План — docs/fb33-stack21-plan-2026-12-07.md §5 (21d2), ревью №5, №10, №11; Л18–Л21.
Полосы — строки страницы `/aktionen/` (`promo_parts.STRIP_KEYS`) и блоки «+ Block» других
страниц: один партиал (`promo_page/_strip.html`), одна функция данных (`strip_data`).
Нет сохранённой строки — полосы как раньше; пустой «Empfohlen» не рисуется."""

from __future__ import annotations

import itertools
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.template import engines
from django.test import RequestFactory
from django.utils import timezone

from apps.promotions import public_views
from apps.promotions.models import Promotion
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

_N = itertools.count()
MAIN = {"key": "main"}
FEATURED, ENDING, UPCOMING = "promo_featured", "promo_ending", "promo_upcoming"
RED = pytest.mark.xfail(strict=True, reason="21d2: код среза ещё не написан")


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant(**cfg):
    t = TenantFactory(slug=f"s21d2t{next(_N)}", name="S21D2")
    t.site_config = cfg
    t.save(update_fields=["site_config"])
    return t


def _req(tenant, path="/aktionen/", data=None):
    req = RequestFactory().get(path, data or {})
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.user = SimpleNamespace(is_authenticated=True)
    req.tenant = tenant
    return req


def _page(tenant, **params):
    return public_views.promotion_list(_req(tenant, data=params)).content.decode()


def _row(key, enabled=True):
    return {"key": key, "enabled": enabled}


def _promo(title, *, status="active", ends_in=20, starts_in=None, **kw):
    now = timezone.now()
    starts = now + timedelta(days=starts_in) if starts_in is not None else now - timedelta(days=1)
    return Promotion.objects.create(
        title={"de": title},
        status=status,
        promo_type="discount",
        discount_percent=kw.pop("discount_percent", 10),
        starts_at=starts,
        ends_at=now + timedelta(days=ends_in),
        **kw,
    )


def _strip(body, kind):
    """Кусок страницы от метки полосы до конца её `<section>`; пусто — полосы нет."""
    marks = {
        "featured": 'data-promo-strip="featured"',
        "ending": "data-ending-soon",
        "upcoming": "data-upcoming-strip",
    }
    at = body.find(marks[kind])
    if at < 0:
        return ""
    return body[at : body.index("</section>", at)]


# ───────────────────────────── реестры и запреты ─────────────────────────────


@RED
def test_strip_keys_are_registered_blocks():
    assert {FEATURED, ENDING, UPCOMING} <= set(siteconfig.REPEATABLE_BLOCKS)
    for key in (FEATURED, ENDING, UPCOMING):
        assert key in siteconfig.CBLOCK_LABELS


@RED
def test_c_blocks_are_banned_on_the_promos_host():
    """Ревью №11: на самой странице акций полосы — её строки, блоками их не ставят."""
    assert {FEATURED, ENDING, UPCOMING} <= siteconfig.banned_blocks("promos")
    cfg = siteconfig.normalize(
        {"page_blocks": {"promos": [{"key": FEATURED, "id": "pf1", "enabled": True}, MAIN]}}
    )
    assert not any(b.get("id") for b in cfg["page_blocks"].get("promos", []))


@RED
def test_c_block_is_kept_on_other_pages():
    cfg = siteconfig.normalize(
        {"page_blocks": {"info": [{"key": ENDING, "id": "pe1", "enabled": True}]}}
    )
    assert [b["key"] for b in cfg["page_blocks"]["info"]] == [ENDING]
    assert cfg["page_blocks"]["info"][0]["data"] == {}


@RED
def test_strip_rows_are_kept_on_promos_one_per_key():
    cfg = siteconfig.normalize(
        {
            "page_blocks": {
                "promos": [_row(UPCOMING), _row(FEATURED, False), _row(UPCOMING, False), MAIN]
            }
        }
    )
    rows = cfg["page_blocks"]["promos"]
    assert [(r["key"], r.get("enabled")) for r in rows if r["key"] != "main"] == [
        (UPCOMING, True),
        (FEATURED, False),
    ]


@RED
def test_page_rows_default_strips_when_none_stored():
    cfg = siteconfig.normalize({})
    keys = [r["key"] for r in siteconfig.page_rows(cfg, "promos")]
    assert keys == [FEATURED, ENDING, UPCOMING]
    saved = siteconfig.normalize({"page_blocks": {"promos": [_row(ENDING, False), MAIN]}})
    keys = [(r["key"], r.get("enabled")) for r in siteconfig.page_rows(saved, "promos")]
    assert keys == [("main", None), (ENDING, False)]  # сохранённая строка — ровно она


# ───────────────────────────── старый конфиг ─────────────────────────────


def test_old_config_draws_strips_as_today():
    t = _tenant()
    _promo("S21-Bald", ends_in=2)
    _promo("S21-Lang", ends_in=30)
    _promo("S21-Spaeter", status="scheduled", starts_in=3)
    body = _page(t)
    assert "S21-Bald" in _strip(body, "ending")
    assert "S21-Spaeter" in _strip(body, "upcoming")
    assert _strip(body, "featured") == ""


def test_empty_featured_is_not_drawn():
    t = _tenant()
    _promo("S21-Nicht-empfohlen", ends_in=20)
    assert 'data-promo-strip="featured"' not in _page(t)


# ───────────────────────────── «Empfohlen» ─────────────────────────────


@RED
def test_featured_strip_shows_flagged_active_promos():
    t = _tenant()
    _promo("S21-Empf", empfohlen=True)
    _promo("S21-Normal")
    strip = _strip(_page(t), "featured")
    assert "S21-Empf" in strip and "S21-Normal" not in strip
    assert "Empfohlen" in strip


@RED
def test_featured_skips_ended_and_sold_out():
    t = _tenant()
    _promo("S21-Beendet", status="ended", empfohlen=True)
    _promo("S21-Ausverkauft", empfohlen=True, available_quantity=0)
    _promo("S21-Live", empfohlen=True)
    strip = _strip(_page(t), "featured")
    assert "S21-Live" in strip
    assert "S21-Beendet" not in strip and "S21-Ausverkauft" not in strip


@RED
def test_featured_limit_is_four():
    t = _tenant()
    for i in range(6):
        _promo(f"S21-Empf-{i}", empfohlen=True)
    strip = _strip(_page(t), "featured")
    assert len(set(re.findall(r"S21-Empf-\d", strip))) == 4


@RED
def test_featured_mystery_is_not_revealed():
    t = _tenant()
    p = _promo("S21-Mystery", empfohlen=True, discount_style="mystery", discount_percent=40)
    strip = _strip(_page(t), "featured")
    assert f'data-mystery-root="{p.pk}"' in strip
    assert "data-savings" not in strip


def _after(body, kind):
    strip = _strip(body, kind)
    return body[body.index(strip) + len(strip) :]


def _shop_groups():
    _promo("S21-A", group="Wochenangebote")
    _promo("S21-B", group="Wochenangebote")
    _promo("S21-C", group="Wochenangebote")
    _promo("S21-Rest-1")


@RED
def test_featured_is_subtracted_from_ungrouped_rest():
    """SP-15 (Л20): акция, уже показанная в полосе, не повторяется в общем остатке."""
    t = _tenant()
    _shop_groups()
    _promo("S21-Empf", empfohlen=True)
    body = _page(t)
    assert "S21-Empf" in _strip(body, "featured")
    rest = _after(body, "featured")
    assert "S21-Empf" not in rest and "S21-Rest-1" in rest


def test_ending_promo_is_still_subtracted_from_rest():
    t = _tenant()
    _shop_groups()
    _promo("S21-Bald", ends_in=2)
    body = _page(t)
    assert "S21-Bald" in _strip(body, "ending")
    assert "S21-Bald" not in _after(body, "ending")


# ───────────────────────────── порядок, скрытие, чипы ─────────────────────────────


@RED
def test_hidden_row_is_not_drawn():
    t = _tenant(page_blocks={"promos": [_row(ENDING, False), _row(UPCOMING), MAIN]})
    _promo("S21-Bald", ends_in=2)
    _promo(
        "S21-Lang", ends_in=30
    )  # полоса «Endet bald» нужна, только когда под ней есть ещё что-то
    _promo("S21-Spaeter", status="scheduled", starts_in=3)
    body = _page(t)
    assert "data-ending-soon" not in body
    assert "S21-Spaeter" in _strip(body, "upcoming")


@RED
def test_strips_follow_the_row_order():
    t = _tenant(page_blocks={"promos": [MAIN, _row(UPCOMING), _row(ENDING)]})
    _promo("S21-Bald", ends_in=2)
    _promo(
        "S21-Lang", ends_in=30
    )  # полоса «Endet bald» нужна, только когда под ней есть ещё что-то
    _promo("S21-Spaeter", status="scheduled", starts_in=3)
    body = _page(t)
    assert body.index("data-upcoming-strip") < body.index("data-ending-soon")


@RED
def test_jump_chips_follow_the_row_order():
    """Л19: чипы Sprungleiste — в порядке строк страницы."""
    lb = {
        "key": "list",
        "id": "lb1",
        "enabled": True,
        "data": {"source": "promotions", "sort": "rabatt", "title": "Top"},
    }
    rows = [lb, MAIN, _row(UPCOMING), _row(ENDING)]
    t = _tenant(page_blocks={"promos": rows})
    _promo("S21-Bald", ends_in=2)
    _promo(
        "S21-Lang", ends_in=30
    )  # полоса «Endet bald» нужна, только когда под ней есть ещё что-то
    _promo("S21-Spaeter", status="scheduled", starts_in=3)
    body = _page(t)
    chips = re.findall(r'data-jump="([^"]+)"', body)
    assert chips.index("aktionen-vorschau") < chips.index("aktionen-bald")


@RED
def test_strips_only_without_filters():
    t = _tenant()
    _promo("S21-Empf", empfohlen=True, discount_percent=30)
    _promo("S21-Bald", ends_in=2)
    body = _page(t, rabatt="10")
    assert 'data-promo-strip="featured"' not in body and "data-ending-soon" not in body


# ───────────────────────────── «Demnächst» ─────────────────────────────


def test_upcoming_does_not_show_the_past():
    t = _tenant()
    _promo("S21-Vergangen", status="scheduled", starts_in=-2)
    assert "S21-Vergangen" not in _page(t)


@RED
def test_far_bucket_is_called_spaeter():
    """Ревью №10: бакет внутри «Vorschau» — «Später», «Demnächst» — имя самой полосы."""
    t = _tenant()
    _promo("S21-Weit", status="scheduled", starts_in=30)
    body = _page(t)
    assert 'data-upcoming="start_spaeter"' in body
    seg = body[body.index('data-upcoming="start_spaeter"') :]
    assert "Später" in seg[: seg.index("</h2>")]


# ───────────────────────────── C-блок на другой странице ─────────────────────────────


def _render_block(tenant, key):
    tpl = engines["django"].from_string("{% load siteui %}{% render_block block %}")
    ctx = {"request": _req(tenant, "/ueber-uns/"), "block": {"key": key, "id": "b1", "data": {}}}
    return tpl.render(ctx)


@RED
def test_c_block_renders_the_same_strip():
    t = _tenant()
    _promo("S21-Empf", empfohlen=True)
    _promo("S21-Bald", ends_in=2)
    featured = _render_block(t, FEATURED)
    assert "S21-Empf" in featured and "S21-Bald" not in featured
    assert "S21-Bald" in _render_block(t, ENDING)


@RED
def test_c_block_has_no_jump_anchor():
    t = _tenant()
    _promo("S21-Bald", ends_in=2)
    assert "aktionen-bald" not in _render_block(t, ENDING)


@RED
def test_empty_c_block_draws_nothing():
    t = _tenant()
    assert _render_block(t, FEATURED).strip() == ""
