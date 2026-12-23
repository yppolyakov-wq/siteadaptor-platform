"""FB-33 32g: адрес, введённый владельцем, не выводится в `href` с опасной схемой.

Два рубежа: `siteconfig.normalize` чистит на чтении, `safe_href` — на выводе (перевод
`i18n` накладывается ПОСЛЕ `normalize`, старые записи лежат в базе как есть).
"""

import re
from html import unescape
from pathlib import Path

import pytest
from django.template import Context, Template
from django.template.loader import render_to_string

from apps.core.tests.test_fb33_s30d_photo_writers import _req
from apps.tenants import siteconfig, video
from apps.tenants.models import Tenant
from apps.tenants.templatetags.siteui import safe_href
from apps.tenants.tests.factories import TenantFactory

BAD = [
    "javascript:alert(1)",
    "JaVaScRiPt:alert(1)",
    "  javascript:alert(1)",
    "\x01javascript:alert(1)",
    "java\tscript:alert(1)",
    "java\nscript:alert(1)",
    "\u200bjavascript:alert(1)",
    "data:text/html,x",
    "vbscript:x",
    "//evil.example",
    "/\\evil.example",
    "/\t/evil.example",
    "\\\\evil.example",
    "///evil.example",
    "/ \\evil.example",
    "java%20script:alert(1)",
    "javascript%09:alert(1)",
    "javascript:/x",
    "blob:https://evil.example/x",
    "FiLe:///etc/passwd",
    "http:evil.example",
    # порт не отличить от чужой схемы
    "host:8080/x",
    "www.host.de:8080/x",
]
GOOD = [
    "/sortiment/",
    "/sortiment/?kat=brot&seite=2#oben",
    "?kat=brot",
    "#cover-ende",
    "http://example.com/a",
    "https://example.com/a?b=c#d",
    "HTTPS://example.com/",
    "mailto:a@example.com",
    "tel:+4921112345",
    "sms:+4921112345?body=Hallo",
    "whatsapp://send?phone=4921112345",
    "WhatsApp://send?phone=4921112345",
]


def _hrefs(html):
    return [unescape(h) for h in re.findall(r'href="([^"]*)"', html)]


def _cover(url):
    return render_to_string(
        "storefront/_archetype_cover.html",
        {"archetype_cover": {"key": "catalog", "slides": ["/a.jpg"], "button_url": url}},
    )


def _cta(url, style=""):
    return render_to_string(
        "storefront/sections/_cta.html",
        {
            "site": {"cta": {"title": "T", "button_label": "L", "button_url": url}},
            "section_row": {"style": style},
        },
    )


@pytest.mark.parametrize("url", BAD)
def test_normalize_drops_unsafe_cover_link(url):
    cfg = siteconfig.normalize({"archetypes": {"catalog": {"button_url": url}}})
    assert cfg["archetypes"]["catalog"]["button_url"] == ""


@pytest.mark.parametrize("url", GOOD)
def test_normalize_keeps_working_cover_link(url):
    cfg = siteconfig.normalize({"archetypes": {"catalog": {"button_url": url}}})
    assert cfg["archetypes"]["catalog"]["button_url"] == url


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ("https://example.com/a b.pdf", "https://example.com/a%20b.pdf"),
        (" /preis liste/ ", "/preis%20liste/"),
        ("java script:alert(1)", ""),
        ("/ /evil.example", "/%20/evil.example"),
        # 32g2: рабочую ссылку приводим, а не стираем
        ("termin/", "/termin/"),
        ("preis liste/?a=b:c#d", "/preis%20liste/?a=b:c#d"),
        ("a/b:c", "/a/b:c"),
        ("www.host.de", "https://www.host.de"),
        ("WWW.host.de/a?b=c", "https://WWW.host.de/a?b=c"),
        ("www.", "/www."),
        ("www./evil.example", "/www./evil.example"),
        ("evil.example/x", "/evil.example/x"),
        ("%2Fevil.example", "/%2Fevil.example"),
    ],
)
def test_cover_link_with_a_space_keeps_working(raw, kept):
    """Ревью 32g: рабочая до среза ссылка с пробелом стиралась молча при любом сохранении."""
    cfg = siteconfig.normalize({"archetypes": {"catalog": {"button_url": raw}}})
    assert cfg["archetypes"]["catalog"]["button_url"] == kept
    again = siteconfig.normalize(cfg)["archetypes"]["catalog"]["button_url"]
    assert again == kept  # второе чтение ничего не меняет
    assert _hrefs(_cover(kept)) == [kept or "#cover-ende"]


@pytest.mark.parametrize("raw", ["w" * 600, "www." + "w" * 600, "a " * 300, "x" * 499 + "://y"])
def test_long_cover_link_is_stable(raw):
    first = siteconfig.cover_href(raw)
    assert siteconfig.cover_href(first) == first and len(first) <= 500


@pytest.mark.parametrize("raw", ["termin/", "www.host.de", "host:8080/x"])
def test_other_links_are_not_completed(raw):
    """Правило меню, баннеров и CTA прежнее: дополняется только ссылка обложки."""
    assert siteconfig._menu_href(raw) == ""
    assert safe_href(raw) == "#"


def test_one_scheme_list_for_storage_and_output():
    for scheme in siteconfig.HREF_SCHEMES:
        assert siteconfig._menu_href(scheme + "x") == safe_href(scheme + "x") == scheme + "x"


@pytest.mark.parametrize("url", ["sms:+49211", "WhatsApp://send?phone=49", "MAILTO:a@b.de"])
def test_menu_image_does_not_take_a_contact_link(url):
    node = {"type": "url", "url": "/a/", "label": "A", "image": url}
    assert "image" not in siteconfig._clean_menu_node(node, 1)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("termin/", "/termin/"),
        ("www.host.de", "https://www.host.de"),
        ("sms:+49211", "sms:+49211"),
        ("javascript:alert(1)", "#cover-ende"),
        ("host:8080/x", "#cover-ende"),
    ],
)
def test_cover_translation_link_is_completed_on_the_page(raw, shown, monkeypatch, rf):
    """Перевод ложится после `normalize`: страница приводит его тем же правилом, хранение цело."""
    from django.utils import translation

    from apps.core import context, modules

    cfg = {
        "archetypes": {"catalog": {"intro": "I", "hero_image": "/a.jpg", "button_url": "/de/"}},
        "i18n": {"en": {"archetypes": {"catalog": {"button_url": raw}}}},
    }
    tenant = TenantFactory(slug="s32g2", name="C", site_config=cfg, enabled_locales=["de", "en"])
    monkeypatch.setattr(modules, "archetype_by_landing", lambda _name: "catalog")
    req = rf.get("/sortiment/")
    req.tenant, req.session = tenant, {}
    req.resolver_match = type("M", (), {"url_name": "x"})()
    with translation.override("en"):
        cover = context.modules_nav(req)["archetype_cover"]
    assert _hrefs(
        render_to_string("storefront/_archetype_cover.html", {"archetype_cover": cover})
    ) == [shown]
    kept = siteconfig.normalize(cfg)["i18n"]["en"]["archetypes"]["catalog"]["button_url"]
    assert kept == raw


def test_menu_image_does_not_take_a_query_link():
    """`?…` — ссылка на ту же страницу, картинкой пункта меню быть не может."""
    assert "image" not in siteconfig._clean_menu_node(
        {"type": "url", "url": "/a/", "label": "A", "image": "?x=1"}, 1
    )


@pytest.mark.parametrize("url", BAD)
def test_safe_href_blocks(url):
    assert safe_href(url) == "#"


@pytest.mark.parametrize("url", GOOD)
def test_safe_href_keeps(url):
    assert safe_href(url) == url


@pytest.mark.parametrize("url", BAD)
def test_cover_output_is_safe_for_old_records(url):
    assert set(_hrefs(_cover(url))) == {"#"}


def test_cover_output_default_anchor_and_good_links():
    assert _hrefs(_cover("")) == ["#cover-ende"]
    for url in GOOD:
        assert _hrefs(_cover(url)) == [url]


@pytest.mark.parametrize("style", ["", "minimal", "left", "cards"])
def test_cta_translation_overlay_is_safe(style):
    """Оверлей языка накладывается после `normalize` — ссылка в нём не проверена."""
    raw = {
        "cta": {"title": "T", "button_label": "L", "button_url": "/ok/"},
        "i18n": {"en": {"cta": {"button_url": "javascript:alert(1)"}}},
    }
    cta = siteconfig.localize(siteconfig.normalize(raw), "en")["cta"]
    assert _hrefs(_cta(cta["button_url"], style)) == ["#"]
    assert _hrefs(_cta("/ok/", style)) == ["/ok/"]


@pytest.mark.parametrize("url", BAD)
def test_gallery_video_link_is_not_rendered_for_unsafe_scheme(url):
    assert video.embed_info(url) is None


def test_gallery_video_good_kinds_unchanged():
    assert video.embed_info("https://example.com/film") == {
        "kind": "link",
        "src": "https://example.com/film",
    }
    assert video.embed_info("https://example.com/a.mp4")["kind"] == "file"
    assert video.embed_info("https://youtu.be/dQw4w9WgXcQ")["kind"] == "youtube"


@pytest.mark.django_db
def test_sections_view_refuses_unsafe_link_and_keeps_previous(settings):
    from apps.core import views

    settings.ROOT_URLCONF = "config.urls_tenant"
    tenant = TenantFactory(
        schema_name="public",
        slug="s32g",
        name="C",
        site_config={"archetypes": {"catalog": {"button_url": "/alt/"}}},
    )

    def save(url):
        data = {"btn_url_catalog": url, "btn_label_catalog": "L"}
        req = _req("/dashboard/site/sections/", data, tenant)
        assert views.sections_view(req).status_code == 302
        cfg = Tenant.objects.get(pk=tenant.pk).site_config
        return cfg["archetypes"]["catalog"]["button_url"], len(list(req._messages))

    assert save("javascript:alert(1)") == ("/alt/", 2)  # отказ виден + «Gespeichert»
    assert save("/neu/") == ("/neu/", 1)
    assert save("") == ("", 1)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ("termin/", "/termin/"),
        ("www.host.de", "https://www.host.de"),
        ("sms:+49211", "sms:+49211"),
        ("whatsapp://send?phone=49", "whatsapp://send?phone=49"),
    ],
)
def test_studio_save_without_touching_the_link_keeps_it(raw, kept, settings):
    """32g2: в базе ссылка как её ввели до 32g; Save Студии и формы обложек её не стирают."""
    from apps.core import views

    settings.ROOT_URLCONF = "config.urls_tenant"
    tenant = TenantFactory(
        schema_name="public",
        slug="s32g2s",
        name="C",
        site_config={"archetypes": {"catalog": {"button_url": raw}}},
    )

    def link():
        cfg = Tenant.objects.get(pk=tenant.pk).site_config
        return cfg["archetypes"]["catalog"]["button_url"]

    home = _req("/dashboard/site/home/", {"hero_title": "Neu"}, tenant)
    assert views.home_builder_view(home).status_code == 302
    assert link() == kept
    form = _req("/dashboard/site/sections/", {"btn_url_catalog": raw}, tenant)
    assert views.sections_view(form).status_code == 302
    assert link() == kept
    assert len(list(form._messages)) == 1  # только «Gespeichert», без отказа


#: выражения, в которых лежит адрес, введённый владельцем и не вычисленный кодом
OWNER_URL = re.compile(r"(button_url|\bblock\.url|\bv\.src)\b")
ATTR = re.compile(r"(?<![\w-])(?:href|action|formaction|xlink:href)\s*=\s*([\"'])(.*?)\1", re.S)
EXPR = re.compile(r"\{\{(.*?)\}\}", re.S)


def _unfiltered(text):
    return [
        expr.strip()
        for _q, value in ATTR.findall(text)
        for expr in EXPR.findall(value)
        if OWNER_URL.search(expr) and not re.search(r"\|\s*safe_href\s*$", expr.strip())
    ]


def test_scanner_catches_a_raw_owner_link():
    assert _unfiltered('<a href="{{ site.cta.button_url }}">') == ["site.cta.button_url"]
    assert _unfiltered("<a href='{% if x %}{{ block.url|default:\"#\" }}{% endif %}'>")
    assert not _unfiltered('<a href="{{ site.cta.button_url|safe_href }}">')


def test_no_template_prints_owner_link_unfiltered():
    root = Path(__file__).resolve().parents[3]
    files = [*root.glob("templates/**/*.html"), *root.glob("apps/**/templates/**/*.html")]
    assert len(files) > 100
    bad = {
        str(f.relative_to(root)): hits
        for f in files
        if (hits := _unfiltered(f.read_text(encoding="utf-8")))
    }
    assert bad == {}


def test_safe_href_filter_loads_in_templates():
    tpl = Template('{% load siteui %}<a href="{{ u|safe_href }}">')
    assert _hrefs(tpl.render(Context({"u": "javascript:x"}))) == ["#"]
