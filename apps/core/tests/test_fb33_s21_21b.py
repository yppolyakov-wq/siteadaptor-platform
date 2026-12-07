"""FB-33 стопка 21, срез 21b — блок «Visitenkarte» (вид семьи «Kontakt & Öffnungszeiten»).

План — `docs/fb33-stack21-plan-2026-12-07.md` §5 «21b», §7, §11 ответы 5–6, §12 Л12/Л15/Л16, §13 ревью №19.
Замки: ключ блока — во всех реестрах (Л12, сверка списков), вид семьи `contact` с общими полями (Л16),
пустая визитка — placeholder только в окне и строка «Inhalt» со ссылкой на настройки (Л15), на хосте
`anfrage` блока нет (колонка визитки там уже есть, ревью №19), на витрине пустой блок не рисуется.
"""

import pytest
from django.http import QueryDict
from django.template import Context, Template
from django.test import RequestFactory
from django.utils import translation

from apps.core import block_catalog, site_schema, views
from apps.core.modules import default_disabled_for
from apps.core.tests.test_fb27_r2_draft import Browser
from apps.tenants import siteconfig
from apps.tenants.templatetags import siteui
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

_RED = pytest.mark.xfail(strict=True, reason="21b: красный до кода")

KEY = "visitenkarte"
PLACEHOLDER = (
    "Adresse oder Telefon fehlt — tragen Sie sie in den Einstellungen ein, "
    "dann erscheint hier die Visitenkarte."
)


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant(**kw):
    return TenantFactory(
        business_type="online_shop",
        disabled_modules=list(default_disabled_for("online_shop")),
        **kw,
    )


def _render(tenant, block, *, preview=False):
    request = RequestFactory().get("/")
    request.tenant = tenant
    tpl = Template("{% load siteui %}{% render_block block %}")
    return tpl.render(Context({"request": request, "block": block, "is_preview": preview}))


_BLOCK = {"key": KEY, "id": "v1", "data": {}}


# ───────────── Л12: реестры и сверка списков ─────────────


@_RED
def test_every_registry_knows_the_key():
    """Л12: девять реестров нового блока — ключ в каждом; шаблон блока существует."""
    assert KEY in siteconfig.REPEATABLE_BLOCKS
    assert siteconfig.cblock_type(KEY) == KEY
    assert str(siteconfig.CBLOCK_LABELS[KEY]) == "Visitenkarte"
    assert siteui.CBLOCK_TEMPLATES[KEY] == "storefront/sections/_block_visitenkarte.html"
    assert block_catalog.family_of(KEY).key == "contact"
    assert (KEY, block_catalog.CBLOCK) in block_catalog.family_of(KEY).members
    entry = block_catalog.library_entry(KEY)
    assert entry is not None and str(entry.view) == "Visitenkarte" and not entry.page_only
    assert KEY in dict(site_schema.add_options("text"))
    assert KEY in site_schema.OWNED_DATA_KINDS


@_RED
def test_lists_of_blocks_agree_with_each_other():
    """Л12 (сверка списков): ключи реестров — один набор, ничего не забыто."""
    blocks = set(siteconfig.REPEATABLE_BLOCKS)
    assert KEY in blocks
    assert set(siteui.CBLOCK_TEMPLATES) == blocks
    assert set(siteconfig.CBLOCK_LABELS) == blocks | set(siteconfig.PAGE_REF_BLOCKS)
    assert {e.key for e in block_catalog.LIBRARY} == blocks | set(siteconfig.PAGE_REF_BLOCKS)
    members = {k for fam in block_catalog.FAMILIES for k, _where in fam.members}
    assert blocks <= members


@_RED
def test_menu_label_shows_the_family_and_the_view():
    with translation.override("de"):
        labels = dict(site_schema.add_options("text"))
    assert labels[KEY] == "Kontakt & Öffnungszeiten · Visitenkarte"
    titles = [g["title"] for g in site_schema.add_groups("text") if KEY in dict(g["options"])]
    assert titles == ["Von anderen Stellen"]


@_RED
def test_not_a_form_block_so_confirmation_and_404_keep_it():
    """Визитка без полей ввода — в `FORM_BLOCKS` подтверждения и 404 её нет."""
    from apps.core import confirmation_page, not_found_page

    assert KEY not in confirmation_page.FORM_BLOCKS
    assert KEY not in not_found_page.FORM_BLOCKS
    assert KEY in dict(site_schema.add_options("confirmation"))
    assert KEY in dict(site_schema.add_options("not_found"))


# ───────────── ревью №19: на «Anfrage» блока нет ─────────────


@_RED
def test_anfrage_host_has_no_card_block_the_column_is_already_there():
    assert KEY in siteconfig.banned_blocks("anfrage")
    assert KEY not in siteconfig.banned_blocks("info")
    assert KEY not in dict(site_schema.add_options("anfrage"))
    row = {"key": KEY, "id": "v1", "enabled": True, "data": {}}
    cfg = siteconfig.normalize({"page_blocks": {"anfrage": [row]}})
    assert not [b for b in (cfg.get("page_blocks") or {}).get("anfrage", []) if b.get("id")]
    cfg = siteconfig.normalize({"page_blocks": {"info": [row]}})
    assert [b["key"] for b in cfg["page_blocks"]["info"] if b.get("id")] == [KEY]


# ───────────── Л16: вид семьи «Kontakt», общие поля ─────────────


@_RED
def test_switch_with_the_map_card_keeps_the_look_both_ways():
    assert block_catalog.can_switch("contact_card", KEY)
    assert {k for k, _ in block_catalog.switch_options("contact_card")} == {"contact_card", KEY}
    items = [{"key": "contact_card", "id": "b1", "enabled": True, "data": {"style": "compact"}}]
    site_schema.mutate(items, "text", "switch", ref="b1", value=KEY)
    assert items[0]["key"] == KEY
    assert items[0]["data"] == {"style": "compact"}  # вид карточки помнится, на витрине не виден
    assert block_catalog.active_data(KEY, items[0]["data"]) == {}
    site_schema.mutate(items, "text", "switch", ref="b1", value="contact_card")
    assert items[0]["key"] == "contact_card" and items[0]["data"] == {"style": "compact"}


@_RED
def test_rubbish_never_reaches_the_card_data():
    clean = siteconfig._clean_cblock_data
    assert clean(KEY, {"title": "x", "body": "y"}) == {}
    assert clean(KEY, {"style": "evil"}) == {}
    assert clean(KEY, None) == {}
    assert clean(KEY, {"style": "split"}) == {"style": "split"}  # запомненное от «Karte»


@_RED
def test_the_card_never_switches_into_other_families():
    assert block_catalog.family_of(KEY) is not None
    for other in ("text", "image_text", "textpage", "button"):
        assert not block_catalog.can_switch(KEY, other)


@_RED
def test_studio_save_neither_reads_nor_wipes_the_card_data():
    post = QueryDict(mutable=True)
    post.update({"cb_x_style": "split", "cb_x_title": "T"})
    assert views._read_cblock_data(post, "x", KEY) == {}
    saved = [{"key": KEY, "id": "x", "enabled": True, "data": {"style": "compact"}}]
    posted = [{"key": KEY, "id": "x", "enabled": True, "data": {}}]
    merged = site_schema.merge_structure(saved, posted)
    assert merged[0]["data"] == {"style": "compact"}


# ───────────── витрина: рисует карточку, пустую — нет ─────────────


@_RED
def test_block_draws_the_business_card():
    tenant = _tenant(address="Hauptstr. 1\n42651 Solingen", contact_phone="0212 123 45 67")
    html = _render(tenant, _BLOCK)
    assert "data-business-card" in html
    assert "Hauptstr. 1" in html and "tel:0212 123 45 67" in html


@_RED
def test_empty_card_draws_nothing_on_the_public_site():
    tenant = _tenant(address="", contact_phone="", owner_phone="")
    html = _render(tenant, _BLOCK)
    assert "data-business-card" not in html and PLACEHOLDER not in html
    assert not html.strip()


@_RED
def test_empty_card_shows_the_placeholder_only_in_the_editor_preview():
    tenant = _tenant(address="", contact_phone="", owner_phone="")
    with translation.override("de"):
        html = _render(tenant, _BLOCK, preview=True)
    assert PLACEHOLDER in html and "data-business-card" not in html


# ───────────── Л15: окно — строка «Inhalt» со ссылкой на настройки ─────────────


@_RED
def test_window_has_the_content_row_with_a_link_to_the_settings():
    tenant = _tenant(address="Hauptstr. 1", contact_phone="", owner_phone="")
    ref = site_schema.apply(tenant, "text", "add", block_type=KEY)
    with translation.override("de"):
        html = Browser(tenant).get(f"?seite=text&block={ref}")
    assert "data-inhalt-summary" in html and "data-inhalt-link" in html
    assert "Adresse und Öffnungszeiten ändern" in html
    assert PLACEHOLDER not in html  # карточка есть — предупреждения нет


@_RED
def test_empty_card_window_says_what_is_missing_and_where_to_fix_it():
    tenant = _tenant(address="", contact_phone="", owner_phone="")
    ref = site_schema.apply(tenant, "text", "add", block_type=KEY)
    with translation.override("de"):
        html = Browser(tenant).get(f"?seite=text&block={ref}")
    assert PLACEHOLDER in html and "data-inhalt-link" in html


@_RED
def test_card_has_no_own_fields_so_no_felder_form():
    assert KEY in siteconfig.REPEATABLE_BLOCKS
    assert not site_schema.PANEL_FIELDS.get(KEY)
    assert site_schema.panel_fields({"key": KEY, "data": {}}) == []
