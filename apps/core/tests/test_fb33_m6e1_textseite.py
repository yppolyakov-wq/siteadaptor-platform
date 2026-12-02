"""FB-33 стопка 19 M6e1: «Textseite» на витрине — `storefront_page` читает `ContentPage` через
`object_structure.page()`: пустая (наследует) — блоки общего хоста `textseite`, своя копия — её
строки, старая страница со своими блоками (`{}` и `page_blocks["seite:<slug>"]`) — эти блоки.
«Über uns» и «Versand» — хосты типа: 🔒 «Kontakt» держит порядок (скрытие — `about_contact`),
«Versandkosten» не скрываются (§ 6 PAngV); правовые страницы — без блоков.

План `docs/fb33-stack19-plan-2026-12-02.md` §3 (К7, Л18), §4.1 «M6e1», §4.3 R7 (В6);
рамка — `docs/fb33-m6-plan-2026-11-27.md` §1 (решения 5, 14, 25), §10 «M6e». Реестр и
литералы — `test_fb33_m6d1_kinds.py`; здесь — рендер.
"""

from __future__ import annotations

import uuid

import pytest

from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import legacy, set_config, site_ctx, stored, text_block

pytestmark = pytest.mark.django_db


@pytest.fixture
def site(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"
    yield from site_ctx()


def _req(tenant, path="/", *, get=None, session=None, user=None):
    from django.contrib.auth.models import AnonymousUser
    from django.contrib.messages.middleware import MessageMiddleware
    from django.contrib.sessions.middleware import SessionMiddleware
    from django.test import RequestFactory

    request = RequestFactory().get(path, get or {})
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    for key, value in (session or {}).items():
        request.session[key] = value
    request.tenant = tenant
    request.user = user if user is not None else AnonymousUser()
    return request


def _page(**kw):
    from apps.core.models import ContentPage

    tag = uuid.uuid4().hex[:6]
    kw.setdefault("slug", f"seite-{tag}")
    return ContentPage.objects.create(
        title=f"Seite {tag}", body="<p>Haupttext</p>", is_published=True, **kw
    )


def _render(tenant, page) -> str:
    from apps.core import content_page_views

    response = content_page_views.storefront_page(_req(tenant, f"/{page.slug}/"), page.slug)
    assert response.status_code == 200
    return response.content.decode()


def _main(html: str) -> str:
    start = html.find("<main")
    return html[start : html.find("</main>", start)] if start != -1 else html


def test_m6e_seite_inherits_textseite(site):
    inherit = _page()
    own = _page()
    old_own = legacy(_page())
    old_empty = legacy(_page())
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
            # мёртвый хост у страницы с отметкой (`v`) — не читается
            f"seite:{inherit.slug}": [text_block("pb-dead", "Toter Host")],
            f"seite:{old_own.slug}": [text_block("pb-old", "Alter eigener Text")],
        },
    )
    html = _main(_render(site, inherit))
    assert "Für alle Textseiten" in html and "Toter Host" not in html
    assert "Haupttext" in html
    # своя копия — только её строки
    r = os_.ref("text", own)
    value = os_.candidate(site.site_config, r, own)
    value["rows"] = [text_block("pb-own", "Nur auf dieser Seite")]
    os_.write_system(r, value, caller="seed", base=os_.fingerprint(stored(own)))
    own.refresh_from_db()
    html = _main(_render(site, own))
    assert "Nur auf dieser Seite" in html and "Für alle Textseiten" not in html
    # «не тронуто»: свои блоки старого хоста — они; без своих — общий тип
    html = _main(_render(site, old_own))
    assert "Alter eigener Text" in html and "Für alle Textseiten" not in html
    html = _main(_render(site, old_empty))
    assert "Für alle Textseiten" in html


def test_m6e_textseite_flow_lead_block_above_text(site):
    """Решение 14: строки «Textseite» — свои блоки до и после раздела «Text»."""
    page = _page()
    set_config(
        site,
        page_blocks={
            "textseite": [
                text_block("pb-lead", "Oben"),
                {"key": "pagetext"},
                text_block("pb-tail", "Unten"),
            ]
        },
    )
    html = _main(_render(site, page))
    assert html.index("Oben") < html.index("Haupttext") < html.index("Unten")


def test_m6e_seite_seo_stays_on_page_host(site):
    """SEO страницы — по её адресу (`seo.pages.seite:<slug>`), не по общему хосту типа."""
    page = _page()
    set_config(site, seo={"pages": {f"seite:{page.slug}": {"title": "Eigener SEO-Titel"}}})
    assert "<title>Eigener SEO-Titel</title>" in _render(site, page)


def _about(tenant) -> str:
    from apps.promotions import public_views

    tenant.address = "Hauptstr. 1, 42651 Solingen"
    tenant.contact_phone = "+49 212 1234"
    return _main(public_views.about_page(_req(tenant, "/ueber-uns/")).content.decode())


def test_m6e_info_contact_locked(site):
    """В6 (владелец, 2026-12-02): 🔒 «Kontakt» — только закреплённый порядок; скрытие — ключом
    `about_contact`, как прежде. Читатель ставит закреплённые разделы на место реестра."""
    from apps.core import detail_parts

    assert detail_parts.locked_in_place(["contact", "pagetext"], "info") == [
        "pagetext",
        "contact",
    ]
    rows = [{"key": "contact"}, text_block("pb-i", "Anfahrt"), {"key": "pagetext"}]
    set_config(
        site,
        about_title="Wir sind da",
        info_detail={"order": ["contact", "pagetext"]},
        page_blocks={"info": rows},
    )
    html = _about(site)
    assert "+49 212 1234" in html
    assert html.index("Wir sind da") < html.index("+49 212 1234")
    set_config(site, about_title="Wir sind da", about_contact=False, page_blocks={"info": rows})
    html = _about(site)
    assert "Wir sind da" in html and "+49 212 1234" not in html


def test_m6e_versand_cost_block_locked(site):
    """«Versandkosten» видны, даже если конфиг их «скрыл» (§ 6 PAngV); блоки «Textseite» на
    «Versand» не попадают — это хост типа."""
    from apps.orders import public_views

    site.disabled_modules = []
    site.save(update_fields=["disabled_modules"])
    set_config(
        site,
        versand_detail={"hidden": ["costs"]},
        page_blocks={
            "versand": [text_block("pb-v", "Versandhinweis"), {"key": "costs"}],
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
        },
    )
    html = _main(public_views.shipping_info(_req(site, "/versand/")).content.decode())
    assert "data-shipping-info" in html
    assert "Versandhinweis" in html and "Für alle Textseiten" not in html


def test_m6e_legal_pages_no_blocks(site):
    """Правовые страницы рисуются без блоков — ни своих, ни «Textseite»."""
    from apps.promotions import public_views

    set_config(
        site,
        page_blocks={
            "impressum": [text_block("pb-l", "Werbung im Impressum")],
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
        },
    )
    html = _main(public_views.impressum(_req(site, "/impressum/")).content.decode())
    assert "Werbung im Impressum" not in html and "Für alle Textseiten" not in html


# ревью круга 1 (план §4.5) ───────────────────────────────────────────────────────────────


def test_m6e_locked_in_place_single_point():
    """E2: закрепление разделов на месте реестра — одна точка рядом с `locked_keys`."""
    from apps.core import content_page_views, detail_parts

    assert not hasattr(content_page_views, "locked_in_place")
    assert detail_parts.locked_in_place(["contact", "pagetext"], "info") == ["pagetext", "contact"]
    assert detail_parts.locked_in_place(["pagetext"], "page") == ["pagetext"]


def test_m6e_info_order_does_not_move_contact(site):
    """E2: `info_detail.order` ставит «Kontakt» вперёд — на витрине «Kontakt» всё равно после
    текста (🔒 место реестра); свой блок между ними — на месте своей строки."""
    rows = [{"key": "pagetext"}, text_block("pb-i", "Anfahrt"), {"key": "contact"}]
    set_config(
        site,
        about_title="Wir sind da",
        info_detail={"order": ["contact", "pagetext"]},
        page_blocks={"info": rows},
    )
    html = _about(site)
    assert html.index("Wir sind da") < html.index("Anfahrt") < html.index("+49 212 1234")


def _draft_req(site, page, monkeypatch, *, with_draft: bool, user=None, entry=None, get=None):
    """Запрос превью с черновиком копии `page` в сессии. `user` — по умолчанию со всеми
    правами; `entry` — своя запись черновика; `get` — свои параметры адреса."""
    from apps.core import detail_parts, page_settings
    from apps.core.tests.test_fb33_m6a2_support import full_rights

    monkeypatch.setattr(page_settings, "_may_preview", lambda request: True)
    user = full_rights(monkeypatch) if user is None else user
    r = os_.ref("text", page)
    code = os_.code_of(r, page)
    if entry is None:
        copy_ = os_.candidate(site.site_config, r, page)
        copy_["rows"] = [text_block("pb-draft", "Entwurf der Seite")]
        entry = {"sv": 1, "copy": copy_, "reset": False}
    session = {detail_parts.OWN_DRAFT_KEY: {code: entry}}
    if get is None:
        get = {"preview": "1", "aufbau": code} if with_draft else {}
    return _req(site, f"/{page.slug}/", get=get, session=session, user=user)


def test_m6e_draft_preview_not_cached(site, monkeypatch):
    """E7: ответ с применённым черновиком копии — `Cache-Control: no-store`."""
    from apps.core import content_page_views

    page = _page()
    set_config(site, page_blocks={"textseite": [text_block("pb-t", "Für alle Textseiten")]})
    request = _draft_req(site, page, monkeypatch, with_draft=True)
    response = content_page_views.storefront_page(request, page.slug)
    assert "Entwurf der Seite" in response.content.decode()
    assert "no-store" in response.get("Cache-Control", "")


def test_m6e_saved_page_cache_header_untouched(site, monkeypatch):
    """E7: без черновика (опубликованная страница) заголовок кэша не добавляется."""
    from apps.core import content_page_views

    page = _page()
    set_config(site, page_blocks={"textseite": [text_block("pb-t", "Für alle Textseiten")]})
    request = _draft_req(site, page, monkeypatch, with_draft=False)
    response = content_page_views.storefront_page(request, page.slug)
    html = response.content.decode()
    assert "Für alle Textseiten" in html and "Entwurf der Seite" not in html
    assert not response.has_header("Cache-Control")


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason='M6g1: перенос забирает {"v":1} с непустым seite:<slug> (план §4.5 E1)',
)
def test_m6e_born_text_page_legacy_blocks_shown_after_transfer(site):
    """E1: страница, рождённая `{"v":1}` (после выката стопки 18), со своими блоками на
    `seite:<slug>` (вкладка формы до M6f1, импорт) — после переноса витрина их показывает."""
    from apps.core import structure_migration

    page = _page()
    assert os_.state_of(page) == os_.STATE_INHERIT
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
            f"seite:{page.slug}": [text_block("pb-own", "Eigener Block der Seite")],
        },
    )
    structure_migration.migrate_schema(site, render_check=lambda r, obj, v: True)
    page.refresh_from_db()
    site.refresh_from_db()
    set_config(site, **site.site_config)
    assert "Eigener Block der Seite" in _main(_render(site, page))


# ревью круга 2 (план §4.5 E8–E9) ─────────────────────────────────────────────────────────


def _tab(tenant, page) -> str:
    """Вкладка «Blöcke» формы страницы (`page_edit` → `_form` → `_blocks_tab`)."""
    from apps.core import content_page_views
    from apps.core.tests.test_m21_6_content_pages import _user

    request = _req(tenant, "/x/", get={"tab": "bloecke"}, user=_user())
    return content_page_views.page_edit(request, page.pk).content.decode()


def _own_copy(site, page, bid: str, title: str):
    r = os_.ref("text", page)
    value = os_.candidate(site.site_config, r, page)
    value["rows"] = [text_block(bid, title)]
    os_.write_system(r, value, caller="seed", base=os_.fingerprint(stored(page)))
    page.refresh_from_db()
    assert os_.state_of(page) == os_.STATE_OWN


def test_m6e_born_page_with_legacy_blocks_reads_shared_host_until_transfer(site):
    """E8: страница `{"v":1}` с непустыми блоками на `seite:<slug>` — и витрина, и вкладка
    «Blöcke» показывают общий хост `textseite`, а не `seite:<slug>`. До переноса M6g1 это
    ожидаемо (после переноса страница станет копией — strict xfail E1 выше): выкат только
    стопкой целиком с переносом M6g1 (план §4.5 E1/E8)."""
    page = _page()
    assert os_.state_of(page) == os_.STATE_INHERIT
    set_config(
        site,
        page_blocks={
            "textseite": [text_block("pb-t", "Für alle Textseiten")],
            f"seite:{page.slug}": [text_block("pb-own", "Eigener Block der Seite")],
        },
    )
    html = _main(_render(site, page))
    assert "Für alle Textseiten" in html and "Eigener Block der Seite" not in html
    tab = _tab(site, page)
    assert 'data-page-block="pb-t"' in tab and 'data-page-block="pb-own"' not in tab


def test_m6e_blocks_tab_untouched_page_without_own_blocks_shows_shared_host(site):
    """E9 (а): «не тронутая» (`{}`) без своих блоков — вкладка показывает общий `textseite`."""
    page = legacy(_page())
    set_config(site, page_blocks={"textseite": [text_block("pb-t", "Für alle Textseiten")]})
    tab = _tab(site, page)
    assert 'data-page-block="pb-t"' in tab


def test_m6e_blocks_tab_own_copy_shows_copy_rows(site):
    """E9 (а): своя копия — вкладка показывает строки копии, не общий хост."""
    page = _page()
    set_config(site, page_blocks={"textseite": [text_block("pb-t", "Für alle Textseiten")]})
    _own_copy(site, page, "pb-own", "Nur auf dieser Seite")
    tab = _tab(site, page)
    assert 'data-page-block="pb-own"' in tab and 'data-page-block="pb-t"' not in tab


def _no_draft_applied(site, page, request):
    from apps.core import content_page_views, detail_parts

    assert detail_parts.draft_applies(request, "text", page) is False
    response = content_page_views.storefront_page(request, page.slug)
    html = response.content.decode()
    assert "Für alle Textseiten" in html and "Entwurf der Seite" not in html
    assert "no-store" not in response.get("Cache-Control", "")


def test_m6e_draft_not_applied_without_view_right(site, monkeypatch):
    """E9 (б): без права видеть объекты вида черновик не применён — и no-store нет."""
    from apps.core.tests.test_fb33_m6a2_support import WEBSITE, rights

    page = _page()
    set_config(site, page_blocks={"textseite": [text_block("pb-t", "Für alle Textseiten")]})
    user = rights(monkeypatch, WEBSITE)
    request = _draft_req(site, page, monkeypatch, with_draft=True, user=user)
    _no_draft_applied(site, page, request)


def test_m6e_draft_of_other_page_not_applied(site, monkeypatch):
    """E9 (б): черновик с чужим кодом (другой страницы) к этой не применяется."""
    page = _page()
    other = _page()
    set_config(site, page_blocks={"textseite": [text_block("pb-t", "Für alle Textseiten")]})
    request = _draft_req(site, other, monkeypatch, with_draft=True)
    _no_draft_applied(site, page, request)


def test_m6e_draft_not_applied_on_saved_stand(site, monkeypatch):
    """E9 (б): `?stand=saved` — сохранённое, черновик не применён."""
    page = _page()
    set_config(site, page_blocks={"textseite": [text_block("pb-t", "Für alle Textseiten")]})
    code = os_.code_of(os_.ref("text", page), page)
    get = {"preview": "1", "aufbau": code, "stand": "saved"}
    request = _draft_req(site, page, monkeypatch, with_draft=True, get=get)
    _no_draft_applied(site, page, request)


def test_m6e_draft_without_copy_not_applied(site, monkeypatch):
    """E9 (б): запись черновика без копии и без сброса `object_structure.page` не применяет —
    `draft_applies` с ним согласен (no-store нет)."""
    page = _page()
    set_config(site, page_blocks={"textseite": [text_block("pb-t", "Für alle Textseiten")]})
    entry = {"sv": 1, "copy": None, "reset": False}
    request = _draft_req(site, page, monkeypatch, with_draft=True, entry=entry)
    _no_draft_applied(site, page, request)


def test_m6e_reset_draft_applies_and_is_not_cached(site, monkeypatch):
    """E9 (б): черновик со сбросом `object_structure.page` применяет (копия → наследует) —
    `draft_applies` согласен: витрина показывает общий хост, ответ с no-store."""
    from apps.core import content_page_views, detail_parts

    page = _page()
    set_config(site, page_blocks={"textseite": [text_block("pb-t", "Für alle Textseiten")]})
    _own_copy(site, page, "pb-own", "Nur auf dieser Seite")
    entry = {"sv": 1, "copy": None, "reset": True}
    request = _draft_req(site, page, monkeypatch, with_draft=True, entry=entry)
    assert detail_parts.draft_applies(request, "text", page) is True
    assert detail_parts.object_page(request, site.site_config, "text", page).state == (
        os_.STATE_INHERIT
    )
    response = content_page_views.storefront_page(request, page.slug)
    html = _main(response.content.decode())
    assert "Für alle Textseiten" in html and "Nur auf dieser Seite" not in html
    assert "no-store" in response.get("Cache-Control", "")
