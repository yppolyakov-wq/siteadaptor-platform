"""FB-33 стопка 23, срез 23q (вне 28 срезов плана; решения владельца 2026-12-13, план §11 №21).

1. `23p-perm`: черновик записи блога на витрине открывает право `website.edit` ИЛИ
   `marketing.edit`. Остальное 23p — как было: аноним, сотрудник без обоих прав и вошедший без
   членства получают тот же 404; ответ на черновик — noindex, no-store, мимо кэша страниц.
2. `23d-marked`, вариант (б): `drop_legacy_page_keys --drop-marked` — «решено, снять». Ключ
   помеченной группы, чей шаблон не в строках её страницы, снимается под тем же снимком
   (`--undo` возвращает); страница — та, что показывают строки. Без флага — как было (ключ цел,
   строка отчёта, код ≠ 0). Сухой прогон показывает, что будет снято.
3. Замок 23y «экран передаёт арендатора в каждом вызове `object_row`» возвращён в
   `test_fb33_s23y_inactive_type.py` (снят 23r2).
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model

from apps.core import page_axes_migration as pam
from apps.core import pagecache, permissions
from apps.core.models import Membership
from apps.core.tests.test_fb33_m6a2_support import site_ctx
from apps.core.tests.test_fb33_s23d_group_style import (
    KEY,
    NOT_IN_ROWS,
    _cfg,
    _marked_group,
    _marked_without_promos,
    _pre_23d_marks,
    _run,
)
from apps.events.tests.test_fb33_s23p import (  # noqa: F401 — автофикстуры модуля 23p
    _draft,
    _fresh_cache,
    _german,
    _private,
    _serve,
    _urlconf,
    _user,
)
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

WEB, MARKETING = "website.edit", "marketing.edit"
#: строка отчёта о ключах, снятых флагом `--drop-marked`
DECIDED = "шаблон группы не в строках — решено"


@pytest.fixture
def tenant():
    return TenantFactory(disabled_modules=[], business_type="bakery")


@pytest.fixture
def site():
    yield from site_ctx()


# ── 1. черновик блога: website.edit ИЛИ marketing.edit ──────────────────────────────


def _marketer():
    """Сотрудник маркетинга: `marketing.edit` есть, `website.edit` нет."""
    user = _user(Membership.ROLE_STAFF, {"add": [MARKETING], "remove": [WEB]})
    assert permissions.has_perm(user, MARKETING)
    assert not permissions.has_perm(user, WEB)
    return user


def _without_both():
    user = _user(Membership.ROLE_STAFF, {"add": ["website.view"], "remove": [WEB, MARKETING]})
    assert not permissions.has_perm(user, WEB)
    assert not permissions.has_perm(user, MARKETING)
    return user


def test_draft_is_shown_to_member_with_marketing_edit_only(tenant, settings):
    settings.PUBLIC_PAGE_CACHE_TTL = 60
    _draft()
    req, resp = _serve(tenant, "entwurf", _marketer())
    assert resp.status_code == 200
    assert "Geheimer Entwurf" in resp.content.decode()
    assert resp["X-Robots-Tag"].startswith("noindex")
    assert _private(resp)
    assert getattr(resp, "no_store", False) is True
    assert pagecache._cacheable(req, resp) is False


def test_draft_is_404_for_staff_without_both_rights(tenant):
    """Ни `website.edit`, ни `marketing.edit` — тот же 404, что у несуществующего адреса."""
    _draft()
    user = _without_both()
    _req, resp = _serve(tenant, "entwurf", user)
    _req, ghost = _serve(tenant, "gibt-es-nicht", user)
    assert resp.status_code == ghost.status_code == 404
    assert "Geheimer Entwurf" not in resp.content.decode()


def test_marketing_view_alone_does_not_open_the_draft(tenant):
    _draft()
    user = _user(Membership.ROLE_STAFF, {"add": ["marketing.view"], "remove": [WEB, MARKETING]})
    assert permissions.has_perm(user, "marketing.view")
    assert _serve(tenant, "entwurf", user)[1].status_code == 404


def test_marketing_right_taken_away_hides_the_draft_on_the_next_request(tenant):
    _draft()
    user = _marketer()
    assert _serve(tenant, "entwurf", user)[1].status_code == 200
    Membership.objects.filter(user=user).update(permissions={"remove": [WEB, MARKETING]})
    fresh = get_user_model().objects.get(pk=user.pk)
    assert _serve(tenant, "entwurf", fresh)[1].status_code == 404


def test_signed_in_user_without_membership_still_gets_404(tenant):
    _draft()
    assert _serve(tenant, "entwurf", _user())[1].status_code == 404


# ── 2. drop_legacy_page_keys --drop-marked ─────────────────────────────────────────


@pytest.mark.parametrize("mark", range(5))
def test_drop_marked_dry_run_names_the_key_and_writes_nothing(site, mark):
    before = _marked_group(site, _pre_23d_marks()[mark])
    for args in (("--drop-marked",), ("--dry-run", "--drop-marked")):
        out, error = _run(*args)
        assert error is None, out
        assert f"сняло бы ({DECIDED}) 1: promo_groups.{KEY}.style" in out
        assert NOT_IN_ROWS not in out
        assert _cfg(site) == before


@pytest.mark.parametrize("mark", range(5))
def test_drop_marked_takes_the_key_keeps_the_page_and_undo_returns_it(site, mark):
    from apps.promotions.models import PromoGroupPage

    before = _marked_group(site, _pre_23d_marks()[mark])
    structure = PromoGroupPage.objects.get(key=KEY).structure
    out, error = _run("--apply", "--drop-marked")
    assert error is None, out
    assert f"снято ({DECIDED}) 1: promo_groups.{KEY}.style" in out
    assert pam.legacy_keys(_cfg(site)) == []
    assert PromoGroupPage.objects.get(key=KEY).structure == structure  # страница — как в строках
    out, error = _run("--apply", "--drop-marked")  # повтор — 0
    assert error is None and "снято ключей 0" in out, out
    out, error = _run("--undo")
    assert error is None, out
    assert _cfg(site) == before


def test_without_the_flag_the_marked_key_stays(site):
    """Без флага — как было (23d): ключ цел, строка отчёта, код ≠ 0."""
    before = _marked_group(site, _pre_23d_marks()[2])
    out, error = _run("--apply")
    assert _cfg(site) == before, out
    assert NOT_IN_ROWS in out and error is not None


def test_error_for_kept_marked_groups_names_the_flag(site):
    _marked_group(site, _pre_23d_marks()[2])
    _out, error = _run("--apply")
    assert error is not None and "--drop-marked" in str(error)


def test_drop_marked_does_not_take_a_marked_group_without_promotions(site):
    """Помеченная группа без акций — «группа без акций» (`--drop-orphans`), не `--drop-marked`."""
    before = _marked_without_promos(site)
    out, error = _run("--apply", "--drop-marked")
    assert _cfg(site) == before, out
    assert error is not None and "--drop-orphans" in str(error)
    assert DECIDED not in out


def test_undo_does_not_combine_with_drop_marked(site):
    _out, error = _run("--undo", "--drop-marked")
    assert error is not None and "--undo не сочетается" in str(error)
    assert "--drop-marked" in str(error)


# ── ревью 23q (LOW): сочетания флагов, встроенный тип с отметкой, итоговая строка ──────


def test_drop_marked_with_drop_orphans_takes_each_key_once_and_undo_returns_both(site):
    from apps.core.tests.test_fb33_m6a2_support import set_config
    from apps.core.tests.test_fb33_s23d_group_style import OTHER, _host
    from apps.promotions.models import PromoGroupPage

    _marked_group(site, _pre_23d_marks()[2])
    before = {"promo_groups": {KEY: {"style": "magazin"}, OTHER: {"style": "magazin"}}}
    set_config(site, **before)
    PromoGroupPage.objects.create(key=OTHER, host=_host(OTHER), structure={"v": 1})
    out, error = _run("--apply", "--drop-marked", "--drop-orphans")
    assert error is None, out
    assert f"снято ({DECIDED}) 1: promo_groups.{KEY}.style" in out
    assert f"снято (группа без акций) 1: promo_groups.{OTHER}.style" in out
    assert "снято ключей 2" in out
    assert pam.legacy_keys(_cfg(site)) == []
    out, error = _run("--undo")
    assert error is None, out
    assert _cfg(site) == before


def test_drop_marked_on_a_site_without_marked_groups_changes_nothing(site):
    out, error = _run("--apply", "--drop-marked")
    assert error is None, out
    assert "снято ключей 0" in out and out.rstrip().endswith("Готово")


def test_drop_marked_takes_a_marked_builtin_type_with_promotions(site):
    """Встроенный тип с отметкой свой `style` не читает (правило B3 «ключ цел» — про группы без
    отметки): «решено» снимает и его ключ, страница — как в строках, `--undo` возвращает."""
    from apps.core.tests.test_fb33_s23d_group_style import promo

    key = "sys:reservation"
    promo(group="", promo_type="reservation")
    before = _marked_without_promos(site, key)
    out, error = _run("--apply", "--drop-marked")
    assert error is None, out
    assert f"снято ({DECIDED}) 1: promo_groups.{key}.style" in out
    out, error = _run("--undo")
    assert error is None and _cfg(site) == before, out


@pytest.mark.xfail(strict=True, reason="23q ревью: итог ещё не считает снятые по решению")
def test_summary_counts_keys_taken_by_decision(site):
    _marked_group(site, _pre_23d_marks()[2])
    out, _error = _run("--drop-marked")
    assert "по решению 1" in out
