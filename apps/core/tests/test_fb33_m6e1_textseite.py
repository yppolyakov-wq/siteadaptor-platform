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


def _req(tenant, path="/"):
    from django.contrib.auth.models import AnonymousUser
    from django.contrib.messages.middleware import MessageMiddleware
    from django.contrib.sessions.middleware import SessionMiddleware
    from django.test import RequestFactory

    request = RequestFactory().get(path)
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant
    request.user = AnonymousUser()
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


@pytest.mark.xfail(
    strict=True, reason="M6e1: storefront_page читает ContentPage через object_structure.page()"
)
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


@pytest.mark.xfail(
    strict=True, reason="M6e1: блоки «Textseite» встают по строкам разделов (поток страницы)"
)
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


@pytest.mark.xfail(strict=True, reason="M6e1: `DetailSection.locked` — метка закреплённого порядка")
def test_m6e_info_contact_locked(site):
    """В6 (владелец, 2026-12-02): 🔒 «Kontakt» — только закреплённый порядок; скрытие — ключом
    `about_contact`, как прежде. Читатель ставит закреплённые разделы на место реестра."""
    from apps.core import content_page_views

    assert content_page_views.locked_in_place(["contact", "pagetext"], "info") == [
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
