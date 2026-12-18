"""FB-33 стопка 26, волна C: замки до кода.

26j — контраст приглушённого текста на кремовых фонах Look (страница и карточка тура, отзывы,
цена «free» карточки) и подпись поля поиска шапки; 26k — сотрудник с одним `website.view` не
открывает форму нового баннера и вопрос удаления (middleware по маршруту и `@perm_required` на вьюхе).
"""

import re
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model

from apps.core import banner_views, banners, view_perms
from apps.core.models import Membership
from apps.core.tests.test_m21_6_content_pages import _req

ROOT = Path(__file__).resolve().parents[3]
SF = ROOT / "templates" / "storefront"

#: файлы 26j: приглушённый текст на кремовом фоне Look — `text-gray-600` (≥ 4.5:1), не 500/400
MUTED_FILES = (
    "tour_detail.html",
    "_tour_card.html",
    "sections/_reviews.html",
    "_review_card.html",
    "reviews.html",
    "_route.html",  # стенд 26j: «1 Tag» маршрута на странице тура
)

REVIEW_FILES = ("sections/_reviews.html", "_review_card.html", "reviews.html")


@pytest.mark.parametrize("name", MUTED_FILES)
def test_26j_no_light_gray_text_on_cream(name):
    src = (SF / name).read_text()
    assert not re.search(r"\btext-gray-(?:400|500)\b", src), name


@pytest.mark.parametrize("name", REVIEW_FILES)
def test_26j_review_stars_readable_on_cream(name):
    """Стенд 26j: `text-amber-700` на `#f6f2e7` — 4,49:1; звёзды и средняя — `text-amber-800`."""
    assert "text-amber-700" not in (SF / name).read_text(), name


def test_26j_tour_index_country_count():
    src = (SF / "tour_index.html").read_text()
    assert '<span class="text-gray-600">{{ g.tours|length }}</span>' in src


def test_26j_free_price_is_readable():
    src = (SF / "_sellable_card.html").read_text()
    line = next(x for x in src.splitlines() if 'data-price="0"' in x)
    assert "text-gray-400" not in line and "text-gray-600" in line


def test_26j_header_search_field_has_a_name():
    src = (SF / "_header_icons.html").read_text()
    field = re.search(r'<input type="search"[^>]*>', src).group(0)
    assert "aria-label=\"{% trans 'Search' %}\"" in field


# --- 26k ---------------------------------------------------------------------------------


@pytest.fixture
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _viewer():
    user = get_user_model().objects.create_user(username="staff-view", password="pw1234567")
    Membership.objects.create(
        user=user, role=Membership.ROLE_STAFF, permissions={"remove": ["website.edit"]}
    )
    return user


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["site-banner-new", "site-banner-delete"])
def test_26k_route_rule_closes_get_for_viewer(name):
    assert not view_perms.allowed(_viewer(), name, "GET")


@pytest.mark.django_db
def test_26k_views_refuse_viewer_directly(_urlconf):
    user = _viewer()
    banner = banners.create(
        {"title": "Herbsttee", "image": {"url": "/media/a.jpg", "path": "a.jpg"}}
    )
    assert banner_views.banner_new(_req(user=user)).status_code == 403
    assert banner_views.banner_delete(_req(user=user), pk=banner.pk).status_code == 403
    assert banner_views.banner_new._required_perm == "website.edit"
    assert banner_views.banner_delete._required_perm == "website.edit"


@pytest.mark.parametrize("name", ("tour_detail.html", "_tour_card.html"))
def test_26j_tour_amber_text_readable_on_cream(name):
    """Ревью a11y 26-C2 (MEDIUM): «Join waitlist» и «on request» тура — `text-amber-700` на
    `#f6f2e7` 4,49:1 (< 4,5:1, WCAG 1.4.3) → `text-amber-800`."""
    assert "text-amber-700" not in (SF / name).read_text(), name
