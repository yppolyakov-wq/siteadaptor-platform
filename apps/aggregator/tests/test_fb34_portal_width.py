"""FB-34.2: порталы той же ширины, что сайты (владелец 2026-12-23: «и это включая все порталы»).

Шапка, содержимое и подвал берут один класс из `siteconfig.PAGE_WIDTH_CLASSES` — второй копии
числа нет. На весь экран идут только баннер главной и полоса «Anzeigen», их текст — по шапке.
"""

import re
from pathlib import Path

import pytest
from django.core.cache import cache
from django.template.loader import render_to_string
from django.test import RequestFactory, override_settings

from apps.aggregator import portal_views, views
from apps.aggregator.models import AggregatorPortal
from apps.aggregator.tests.test_flt_width import _listing
from apps.tenants import siteconfig

ROOT = Path(__file__).resolve().parents[3]
TEMPLATES = ROOT / "templates/aggregator"
WIDTH = siteconfig.PAGE_WIDTH_CLASSES[""]
_HOST = "solingen.siteadaptor.de"

#: файл → почему своя ширина с `mx-auto` допустима
ALLOWED = {
    "portal_login.html": "короткая карточка по центру (как /konto/login/ сайта)",
    "portal_check_inbox.html": "короткое сообщение по центру",
    "portal_link_invalid.html": "короткое сообщение по центру",
    "follow_check_inbox.html": "короткое сообщение по центру",
    "follow_confirm.html": "короткое сообщение по центру",
    "follow_done.html": "короткое сообщение по центру",
    "follow_invalid.html": "короткое сообщение по центру",
    "follow_unsubscribe.html": "короткое сообщение по центру",
    "follow_unsubscribed.html": "короткое сообщение по центру",
    "_demo_notice.html": "всплывающее окошко",
}


@pytest.fixture(autouse=True)
def _clear():
    cache.clear()
    yield
    cache.clear()


def _narrow():
    found = set()
    for path in TEMPLATES.glob("*.html"):
        for cls in re.findall(r'class="([^"]*)"', path.read_text(encoding="utf-8")):
            tokens = cls.split()
            if any("mx-auto" in t for t in tokens) and "max-w-" in cls:
                found.add(path.name)
    return found


def test_no_portal_page_carries_its_own_width():
    assert _narrow() - set(ALLOWED) == set()


def test_allowed_list_has_no_dead_rows():
    assert set(ALLOWED) - _narrow() == set()


def test_no_page_wide_limit_next_to_the_shared_one():
    """Рамка страницы (от 768 px) и число ширины — только общие."""
    for path in TEMPLATES.glob("*.html"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"max-w-(3xl|4xl|5xl|6xl|7xl|screen-)", text), path.name


def _frames(html):
    header = re.search(r"<header.*?</header>", html, re.S).group(0)
    footer = re.search(r"<footer.*?</footer>", html, re.S).group(0)
    main = re.search(r"<main [^>]*>", html).group(0)
    return header, main, footer


@pytest.mark.django_db
@override_settings(ROOT_URLCONF="config.urls_portal")
def test_portal_header_main_and_footer_share_the_site_width():
    portal = AggregatorPortal.objects.create(
        host=_HOST, kind="city", city="Solingen", title={"de": "Solingen"}, is_active=True
    )
    row = _listing()
    for url in ("/", f"/angebot/{row.pk}/"):
        req = RequestFactory().get(url, HTTP_HOST=_HOST)
        req.portal = portal
        view = portal_views.portal_home(req) if url == "/" else views.offer_page(req, row.pk)
        header, main, footer = _frames(view.content.decode())
        for part in (header, main):
            assert f"{WIDTH} mx-auto" in part, url
        assert footer.count(f"{WIDTH} mx-auto") == 2, url


@pytest.mark.django_db
@override_settings(ROOT_URLCONF="config.urls_public")
def test_platform_catalog_shares_the_site_width():
    row = _listing()
    req = RequestFactory().get(f"/entdecken/angebot/{row.pk}/")
    req.portal = None
    for html in (views.offer_page(req, row.pk).content.decode(),):
        for part in _frames(html):
            assert f"{WIDTH} mx-auto" in part


def test_home_banner_runs_full_screen_and_its_text_stands_by_the_header():
    portal = AggregatorPortal(host=_HOST, city="Solingen", title={"de": "Solingen"})
    slides = [
        {"key": "business", "photo": None, "start_url": "/"},
        {"key": "weekend", "count": 2, "url": "/x/"},
    ]
    with override_settings(ROOT_URLCONF="config.urls_portal"):
        html = render_to_string(
            "aggregator/_portal_slider.html", {"portal": portal, "slides": slides}
        )
    section = re.search(r"<section[^>]*data-portal-slider[^>]*>", html).group(0)
    assert "w-screen" in section
    assert "rounded-3xl" not in html
    assert html.count(f"{WIDTH} mx-auto") == len(slides)
