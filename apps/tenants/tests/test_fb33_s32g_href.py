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
    ],
)
def test_cover_link_with_a_space_keeps_working(raw, kept):
    """Ревью 32g: рабочая до среза ссылка с пробелом стиралась молча при любом сохранении."""
    cfg = siteconfig.normalize({"archetypes": {"catalog": {"button_url": raw}}})
    assert cfg["archetypes"]["catalog"]["button_url"] == kept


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
