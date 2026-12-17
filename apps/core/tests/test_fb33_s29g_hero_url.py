"""FB-33 29g (`29-B-review-medium` (1), баннер/`hero_image`): CSS-инъекция через адрес фото.

Адрес выводится в `style="background-image:url('…')"`; автоэкранирование даёт `&#x27;`, но
браузер декодирует сущность в атрибуте ДО разбора CSS — `'` закрывает строку url() и
дописывает свои свойства (внешний пиксель, перекрытие страницы). Вывод — фильтр `css_url`
(процент-кодирование символов, которыми можно выйти из url()), запись адреса баннера
на Save — та же проверка `siteconfig.photo_url_ok`, что у фото C-блока (вопрос 5 плана).
"""

import html
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.conf import settings as dj_settings
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.template import Context, Template
from django.test import RequestFactory

from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

XF = pytest.mark.xfail(strict=True, reason="29g: замок до кода")
ATTACK = "/media/x.jpg');background:url('https://evil.example/p.gif"


@pytest.mark.parametrize(
    "raw",
    [ATTACK, '/a".jpg', "/a).jpg", "/a\\.jpg", "/a .jpg", "/a\n.jpg", "/a<b>.jpg", "/a(.jpg"],
)
@XF
def test_css_url_leaves_no_breakout_chars(raw):
    from apps.tenants.templatetags.siteui import css_url

    out = css_url(raw)
    assert not set(out) & set("'\"()\\<> \n\t")


@XF
def test_css_url_keeps_plain_urls_byte_for_byte():
    from apps.tenants.templatetags.siteui import css_url

    for url in (
        "/media/cblock/abc.jpg",
        "https://s3.example.com/bucket/hero/a.webp?X-Amz-Signature=1&b=2",
        "/medien/demo.svg?kw=bread,bakery",
        "/media/a%20b.jpg",
    ):
        assert css_url(url) == url
    assert css_url(None) == ""


@XF
def test_rendered_style_cannot_leave_url():
    tpl = Template("{% load siteui %}<div style=\"background-image:url('{{ u|css_url }}');\">")
    out = tpl.render(Context({"u": ATTACK}))
    style = html.unescape(re.search(r'style="([^"]*)"', out).group(1))
    assert style.count("'") == 2 and style.startswith("background-image:url('")
    assert style.endswith("');") and "background:url" not in style


@XF
def test_every_css_url_in_templates_is_escaped():
    root = Path(dj_settings.BASE_DIR) / "templates"
    bad = []
    for path in root.rglob("*.html"):
        for m in re.finditer(r"url\(\s*['\"]?\{\{([^}]*)\}\}", path.read_text()):
            if "|css_url" not in m.group(1).replace(" ", ""):
                bad.append(f"{path.relative_to(root)}: {m.group(0)}")
    assert not bad, bad


# --- запись адреса баннера на Save ------------------------------------------------------


@pytest.fixture
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _save(tenant, hero_image):
    from apps.core import views

    data = {"order_hero": "1", "enabled_hero": "on", "hero_image": hero_image}
    req = RequestFactory().post("/dashboard/site/home/", data)
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.user = SimpleNamespace(is_authenticated=True)
    req.tenant = tenant
    assert views.home_builder_view(req).status_code == 302
    tenant.refresh_from_db()
    return siteconfig.normalize(tenant.site_config)["hero_image"]


@pytest.mark.django_db
@pytest.mark.usefixtures("_urlconf")
@pytest.mark.parametrize(
    "sent",
    ["https://evil.example/p.gif", "//evil.example/p.gif", ATTACK.replace("/media", "http://x")],
)
@XF
def test_save_refuses_foreign_hero_image(sent):
    tenant = TenantFactory(
        schema_name="public", slug="s29g", name="S29G", site_config={"hero_image": "/media/h.jpg"}
    )
    assert _save(tenant, sent) == "/media/h.jpg"


@pytest.mark.django_db
@pytest.mark.usefixtures("_urlconf")
def test_save_accepts_own_media_and_keeps_unchanged_stored_external():
    tenant = TenantFactory(
        schema_name="public",
        slug="s29g2",
        name="S29G2",
        site_config={"hero_image": "https://cdn.example/old.jpg"},
    )
    # сохранённый раньше внешний адрес без правки — не трогаем (без переноса, вопрос 5)
    assert _save(tenant, " https://cdn.example/old.jpg ") == "https://cdn.example/old.jpg"
    assert _save(tenant, " /media/hero/new.jpg ") == "/media/hero/new.jpg"
    assert _save(tenant, "") == ""


@XF
def test_keep_photo_url_is_the_one_rule():
    assert siteconfig.keep_photo_url("/media/a.jpg", "") == ("/media/a.jpg", False)
    assert siteconfig.keep_photo_url("https://evil.example/a", "/media/b.jpg") == (
        "/media/b.jpg",
        True,
    )
    assert siteconfig.keep_photo_url(" https://x/a ", "https://x/a") == ("https://x/a", False)
