"""FB-34.11 (O2): человек из команды сайта ↔ мастер записи.

Связь — ключ `resource` у человека в `site_config["team"]`. Без неё конфиг и разметка блока
«Команда» прежние байт в байт; с ней у человека — его услуги и «frei ab»."""

import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.db import connection
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.booking import team_link
from apps.booking import views_resources as vr
from apps.booking.models import Resource, Service
from apps.booking.tests.test_d3_resource_page import _page, _post, _staff, _table
from apps.booking.tests.test_services import _rule, _service
from apps.core import home_texts
from apps.core.models import Membership
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

STYLES = ("", "circles", "list", "compact", "duo", "karussell")
TEAM = [
    {"name": "Anna Beer", "role": "Stylistin", "photo": "/m/a.jpg"},
    {"name": "Ben", "role": "", "photo": ""},
]


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant(team=None, **kw):
    kw.setdefault("disabled_modules", [])
    kw.setdefault("business_type", "friseur")
    return TenantFactory(site_config={"team": [dict(m) for m in (team or TEAM)]}, **kw)


def _team(tenant):
    tenant.refresh_from_db()
    return tenant.site_config["team"]


def _render(tenant, style=""):
    site = siteconfig.normalize(tenant.site_config)
    request = RequestFactory().get("/")
    request.tenant = tenant
    return render_to_string(
        "storefront/sections/_team.html",
        {"site": site, "section_row": {"style": style}},
        request=request,
    )


# --- данные --------------------------------------------------------------------------


def test_normalize_keeps_a_valid_link_and_nothing_else():
    pk = "0b0f4d0e-3c0a-4f7e-9f5a-0a1b2c3d4e5f"
    plain = siteconfig.normalize({"team": TEAM})["team"]
    assert plain == TEAM  # без связи — ни одного нового ключа
    got = siteconfig.normalize(
        {"team": [{**TEAM[0], "resource": pk.upper()}, {**TEAM[1], "resource": "<x>"}]}
    )["team"]
    assert got == [{**TEAM[0], "resource": pk}, TEAM[1]]


def test_link_moves_and_clears():
    tenant, anna, ben = _tenant(), _staff(), _staff(name="Ben")
    assert team_link.link(tenant, anna, "0:Anna Beer")
    assert [m.get("resource") for m in _team(tenant)] == [str(anna.pk), None]
    assert not team_link.link(tenant, anna, "0:Anna Beer")  # то же самое — без записи
    team_link.link(tenant, anna, "1:Ben")  # мастер — у одного человека
    assert [m.get("resource") for m in _team(tenant)] == [None, str(anna.pk)]
    team_link.link(tenant, ben, "1:Ben")  # у человека — один мастер
    assert [m.get("resource") for m in _team(tenant)] == [None, str(ben.pk)]
    team_link.link(tenant, ben, "")
    assert _team(tenant) == TEAM


def test_link_follows_the_name_when_the_team_was_reordered():
    tenant, anna = _tenant(list(reversed(TEAM))), _staff()
    team_link.link(tenant, anna, "0:Anna Beer")  # форма открыта до перестановки
    assert _team(tenant)[1]["resource"] == str(anna.pk)
    for gone in ("0:Clara", "7:Clara", "x", "²:Ben Zwei"):
        with pytest.raises(team_link.TeamChanged):
            team_link.link(tenant, anna, gone)
    assert _team(tenant)[1]["resource"] == str(anna.pk)


def test_link_survives_the_text_form_of_the_team():
    """Тексты команды правят строками «Имя | Роль»: связь едет за именем, как фото."""
    pk = "0b0f4d0e-3c0a-4f7e-9f5a-0a1b2c3d4e5f"
    config = {"team": [{**TEAM[0], "resource": pk}, dict(TEAM[1])]}
    text = "Ben | Meister\nAnna Beer | Chefin\nAnna Beer | Zwilling"
    got = home_texts.put(config, "team", lambda n, d=None: text if n == "team_text" else d)
    assert got == home_texts.WRITTEN
    assert [m.get("resource") for m in config["team"]] == [None, pk, None]
    assert "resource" not in config["team"][0]


def test_namesakes_keep_their_own_links():
    a, b = "0b0f4d0e-3c0a-4f7e-9f5a-0a1b2c3d4e5f", "1b0f4d0e-3c0a-4f7e-9f5a-0a1b2c3d4e5f"
    for links in ([None, a], [a, b]):
        rows = [{"name": "Anna", "role": r, "photo": ""} for r in ("Chefin", "Azubi")]
        for row, link in zip(rows, links, strict=True):
            if link:
                row["resource"] = link
        config = {"team": rows}
        text = "Anna | Chefin\nAnna | Azubi"
        home_texts.put(config, "team", lambda n, d=None, t=text: t if n == "team_text" else d)
        assert [m.get("resource") for m in config["team"]] == links


# --- витрина -------------------------------------------------------------------------


def _salon():
    anna = _staff()
    for i in range(7):
        _rule(anna, timezone.localdate() + timedelta(days=i), "09:00", "17:00")
    cut = _service(name="Schnitt")
    tenant = _tenant()
    team_link.link(tenant, anna, "0:Anna Beer")
    return tenant, anna, cut


@pytest.mark.parametrize("style", STYLES)
def test_unlinked_team_costs_nothing_and_shows_nothing_new(style):
    tenant = _tenant()
    _staff(), _service()
    with CaptureQueriesContext(connection) as ctx:
        html = _render(tenant, style)
    assert not [q for q in ctx if "booking_" in q["sql"]]
    assert "data-team-booking" not in html


@pytest.mark.parametrize("style", STYLES)
def test_linked_member_shows_services_and_next_free_time(style):
    tenant, anna, cut = _salon()
    html = _render(tenant, style)
    assert html.count("data-team-booking") == 1
    tomorrow = timezone.localdate() + timedelta(days=1)
    href = f"/termin/leistung/{cut.pk}/"
    assert f'href="{href}?resource={anna.pk}"' in html and "Schnitt" in html
    free = re.search(rf'href="{href}\?tag=(\d{{4}}-\d\d-\d\d)&amp;resource={anna.pk}"', html)
    assert free and free.group(1) <= tomorrow.isoformat()
    # имя ссылки: видимый текст, услуга, человек
    label = re.search(
        r'\?tag=[^>]*aria-label="(Frei ab [^"]*Uhr) – Schnitt, Anna Beer"[^>]*>([^<]*)<', html
    )
    assert label and label.group(1) == label.group(2)
    # остальная разметка — та же, что без связи
    team_link.link(tenant, anna, "")
    bare = re.sub(r"<div data-team-booking.*?</div>", "", html, flags=re.S)
    assert bare == _render(tenant, style)


def test_only_services_the_master_offers():
    tenant, anna, cut = _salon()
    other = _service(name="Massage")
    other.resources.set([_staff(name="Ben")])
    _service(name="Alt", is_active=False)
    for i in range(4):
        _service(name=f"Extra {i}")
    info = team_link.members(siteconfig.normalize(tenant.site_config)["team"], tenant)
    booking = info[0]["booking"]
    assert len(booking["services"]) == team_link.SHOWN_SERVICES and booking["more"] == 2
    assert 'href="/termin/"' in _render(tenant)  # к остальным услугам есть путь
    assert "Massage" not in _render(tenant) and "Alt" not in _render(tenant)
    assert "booking" not in info[1]


def test_no_free_time_keeps_the_services():
    anna = _staff()  # ни правил, ни часов бизнеса — времени нет
    tenant = _tenant()
    _service(name="Schnitt")
    team_link.link(tenant, anna, "0:Anna Beer")
    html = _render(tenant)
    assert "Schnitt" in html and "tag=" not in html


@pytest.mark.parametrize(
    "spoil",
    [
        lambda t, r: r.delete(),
        lambda t, r: Resource.objects.filter(pk=r.pk).update(is_active=False),
        lambda t, r: Resource.objects.filter(pk=r.pk).update(bookable_online=False),
        lambda t, r: Resource.objects.filter(pk=r.pk).update(type=Resource.TYPE_ROOM),
        lambda t, r: Service.objects.update(is_active=False),
        lambda t, r: setattr(t, "disabled_modules", ["booking"]),
    ],
)
def test_broken_link_shows_the_member_as_before(spoil):
    tenant, anna, _cut = _salon()
    spoil(tenant, anna)
    html = _render(tenant)
    assert "Anna Beer" in html and "data-team-booking" not in html


def test_failing_calculation_does_not_break_the_page(monkeypatch):
    tenant, _anna, _cut = _salon()

    def boom(*a, **kw):
        raise RuntimeError

    monkeypatch.setattr("apps.booking.next_free.current", boom)
    html = _render(tenant)
    assert "Schnitt" in html and "tag=" not in html


def test_query_count_does_not_depend_on_the_team_size():
    def cost(n):
        team = [{"name": f"M{i}", "role": "", "photo": ""} for i in range(n)]
        tenant = _tenant(team)
        for i in range(n):
            master = _staff(name=f"M{i}")
            _rule(master, timezone.localdate() + timedelta(days=1), "09:00", "12:00")
            _service(name=f"S{i}").resources.set([master])
            team_link.link(tenant, master, f"{i}:M{i}")
        site = siteconfig.normalize(tenant.site_config)
        with CaptureQueriesContext(connection) as ctx:
            assert len([m for m in team_link.members(site["team"], tenant) if "booking" in m]) == n
        return len(ctx)

    assert cost(2) == cost(6)


# --- кабинет: страница мастера -------------------------------------------------------


def _page_of(tenant, resource, monkeypatch, **kw):
    monkeypatch.setattr(
        "apps.booking.tests.test_d3_resource_page.TenantFactory",
        SimpleNamespace(build=lambda **_kw: tenant),
    )
    return _page(resource, **kw)


def test_master_page_offers_the_team(monkeypatch):
    tenant, anna, ben = _tenant(), _staff(), _staff(name="Ben Koch")
    team_link.link(tenant, ben, "1:Ben")
    html = _page_of(tenant, anna, monkeypatch)
    select = re.search(r'<select name="team_member".*?</select>', html, re.S).group(0)
    assert re.findall(r'value="([^"]*)"', select) == ["", "0:Anna Beer", "1:Ben"]
    assert "selected" not in select and "Ben Koch" in select  # занято другим мастером
    mine = re.search(
        r'<select name="team_member".*?</select>', _page_of(tenant, ben, monkeypatch), re.S
    )
    assert re.search(r'value="1:Ben"[^>]* selected', mine.group(0))
    assert "team_member" not in _page_of(tenant, _table(), monkeypatch)


def _save(tenant, resource, monkeypatch, role=Membership.ROLE_OWNER, **data):
    monkeypatch.setattr(
        "apps.booking.tests.test_d3_resource_page.TenantFactory",
        SimpleNamespace(build=lambda **_kw: tenant),
    )
    return _post(
        resource,
        {
            "action": "resource_update",
            "resource": str(resource.pk),
            "tab": "profil",
            "profil_present": "1",
            "title": "Stylistin",
            "bio": "",
            **data,
        },
        role=role,
    )


def test_save_links_and_unlinks(monkeypatch):
    tenant, anna = _tenant(), _staff()
    _save(tenant, anna, monkeypatch, team_member="0:Anna Beer")
    assert _team(tenant)[0]["resource"] == str(anna.pk)
    _save(tenant, anna, monkeypatch)  # поля в форме не было (старая вкладка) — связь цела
    assert _team(tenant)[0]["resource"] == str(anna.pk)
    _save(tenant, anna, monkeypatch, team_member="")
    assert _team(tenant) == TEAM


def test_stale_choice_is_an_error_and_nothing_is_saved(monkeypatch):
    tenant, anna = _tenant(), _staff()
    _resp, msgs = _save(tenant, anna, monkeypatch, team_member="0:Clara", title="Neu")
    assert [level for level, _t in msgs] == ["error"]
    anna.refresh_from_db()
    assert anna.title == "Stylistin" and _team(tenant) == TEAM


def test_refused_form_does_not_keep_the_link(monkeypatch):
    tenant, anna = _tenant(), _staff()
    _resp, msgs = _save(
        tenant, anna, monkeypatch, team_member="0:Anna Beer", basis_present="1", name=" "
    )
    assert msgs[0][0] == "error" and _team(tenant) == TEAM


def test_without_the_website_right_the_link_stays(monkeypatch):
    from apps.core import permissions

    tenant, anna = _tenant(), _staff()
    real = permissions.has_perm
    monkeypatch.setattr(
        permissions, "has_perm", lambda user, key: key != "website.edit" and real(user, key)
    )
    assert re.search(
        r'<select name="team_member"[^>]* disabled', _page_of(tenant, anna, monkeypatch)
    )
    _save(tenant, anna, monkeypatch, team_member="0:Anna Beer")
    assert _team(tenant) == TEAM


def test_namesakes_are_told_apart_by_role():
    team = [{"name": "Anna", "role": "Chefin"}, {"name": "Anna", "role": "Azubi"}, {"name": "Ben"}]
    got = [c["label"] for c in team_link.choices(_tenant(team), _staff())]
    assert got == ["Anna (Chefin)", "Anna (Azubi)", "Ben"]


def test_untouched_choice_of_an_old_tab_changes_nothing(monkeypatch):
    tenant, anna = _tenant(), _staff()
    team_link.link(tenant, anna, "0:Anna Beer")  # связали в другой вкладке
    _save(tenant, anna, monkeypatch, team_member="", team_member_was="", title="Neu")
    assert _team(tenant)[0]["resource"] == str(anna.pk)
    # человека переименовали, а в этой вкладке правят только должность — не отказ
    was = "0:Anna Alt"
    _r, msgs = _save(tenant, anna, monkeypatch, team_member=was, team_member_was=was, title="Neu 2")
    anna.refresh_from_db()
    assert anna.title == "Neu 2" and [level for level, _t in msgs] == ["success"]
    html = _page_of(tenant, anna, monkeypatch)
    assert 'name="team_member_was" value="0:Anna Beer"' in html


def test_photo_upload_does_not_hold_the_business_row(monkeypatch):
    from apps.booking import views

    seen = []
    real = team_link.link
    monkeypatch.setattr(team_link, "link", lambda *a: (seen.append("link"), real(*a))[1])
    monkeypatch.setattr(
        views, "_uploaded_image_ref", lambda *a, **k: (seen.append("photo"), {"url": "/x.jpg"})[1]
    )
    from django.core.files.uploadedfile import SimpleUploadedFile

    tenant, anna = _tenant(), _staff()
    photo = SimpleUploadedFile("x.jpg", b"x", content_type="image/jpeg")
    _save(tenant, anna, monkeypatch, team_member="0:Anna Beer", photo=photo)
    assert seen == ["photo", "link"]


def test_translated_name_keeps_the_link():
    pk = "0b0f4d0e-3c0a-4f7e-9f5a-0a1b2c3d4e5f"
    for translating, kept in ((True, pk), (False, None)):
        config = {"team": [{**TEAM[0], "resource": pk}]}
        get = lambda n, d=None: "Анна | Стилист" if n == "team_text" else d  # noqa: E731
        home_texts.put(config, "team", get, translating=translating)
        assert config["team"][0].get("resource") == kept


def test_empty_team_hides_the_choice(monkeypatch):
    tenant = TenantFactory(site_config={}, disabled_modules=[], business_type="friseur")
    html = _page_of(tenant, _staff(), monkeypatch)
    assert '<select name="team_member"' not in html
    assert vr.tabs_for(_staff())
