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


def test_lists_of_blocks_agree_with_each_other():
    """Л12 (сверка списков): ключи реестров — один набор, ничего не забыто."""
    blocks = set(siteconfig.REPEATABLE_BLOCKS)
    assert KEY in blocks
    assert set(siteui.CBLOCK_TEMPLATES) == blocks
    assert set(siteconfig.CBLOCK_LABELS) == blocks | set(siteconfig.PAGE_REF_BLOCKS)
    assert {e.key for e in block_catalog.LIBRARY} == blocks | set(siteconfig.PAGE_REF_BLOCKS)
    members = {k for fam in block_catalog.FAMILIES for k, _where in fam.members}
    assert blocks <= members


def test_menu_label_shows_the_family_and_the_view():
    with translation.override("de"):
        labels = dict(site_schema.add_options("text"))
    assert labels[KEY] == "Kontakt & Öffnungszeiten · Visitenkarte"
    titles = [g["title"] for g in site_schema.add_groups("text") if KEY in dict(g["options"])]
    assert titles == ["Von anderen Stellen"]


def test_not_a_form_block_so_confirmation_and_404_keep_it():
    """Визитка без полей ввода — в `FORM_BLOCKS` подтверждения и 404 её нет."""
    from apps.core import confirmation_page, not_found_page

    assert KEY not in confirmation_page.FORM_BLOCKS
    assert KEY not in not_found_page.FORM_BLOCKS
    assert KEY in dict(site_schema.add_options("confirmation"))
    assert KEY in dict(site_schema.add_options("not_found"))


# ───────────── ревью №19: на «Anfrage» блока нет ─────────────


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


def test_rubbish_never_reaches_the_card_data():
    clean = siteconfig._clean_cblock_data
    assert clean(KEY, {"title": "x", "body": "y"}) == {}
    assert clean(KEY, {"style": "evil"}) == {}
    assert clean(KEY, None) == {}
    assert clean(KEY, {"style": "split"}) == {"style": "split"}  # запомненное от «Karte»


def test_the_card_never_switches_into_other_families():
    assert block_catalog.family_of(KEY) is not None
    for other in ("text", "image_text", "textpage", "button"):
        assert not block_catalog.can_switch(KEY, other)


def test_studio_save_neither_reads_nor_wipes_the_card_data():
    post = QueryDict(mutable=True)
    post.update({"cb_x_style": "split", "cb_x_title": "T"})
    assert views._read_cblock_data(post, "x", KEY) == {}
    saved = [{"key": KEY, "id": "x", "enabled": True, "data": {"style": "compact"}}]
    posted = [{"key": KEY, "id": "x", "enabled": True, "data": {}}]
    merged = site_schema.merge_structure(saved, posted)
    assert merged[0]["data"] == {"style": "compact"}


# ───────────── витрина: рисует карточку, пустую — нет ─────────────


def test_block_draws_the_business_card():
    tenant = _tenant(address="Hauptstr. 1\n42651 Solingen", contact_phone="0212 123 45 67")
    html = _render(tenant, _BLOCK)
    assert "data-business-card" in html
    assert "Hauptstr. 1" in html and "tel:0212 123 45 67" in html


def test_empty_card_draws_nothing_on_the_public_site():
    tenant = _tenant(address="", contact_phone="", owner_phone="")
    html = _render(tenant, _BLOCK)
    assert "data-business-card" not in html and PLACEHOLDER not in html
    assert not html.strip()


def test_empty_card_shows_the_placeholder_only_in_the_editor_preview():
    tenant = _tenant(address="", contact_phone="", owner_phone="")
    with translation.override("de"):
        html = _render(tenant, _BLOCK, preview=True)
    assert PLACEHOLDER in html and "data-business-card" not in html


# ───────────── Л15: окно — строка «Inhalt» со ссылкой на настройки ─────────────


def test_window_has_the_content_row_with_a_link_to_the_settings():
    tenant = _tenant(address="Hauptstr. 1", contact_phone="", owner_phone="")
    ref = site_schema.apply(tenant, "text", "add", block_type=KEY)
    with translation.override("de"):
        html = Browser(tenant).get(f"?seite=text&block={ref}")
    assert "data-inhalt-summary" in html and "data-inhalt-link" in html
    assert "Adresse und Öffnungszeiten ändern" in html
    assert PLACEHOLDER not in html  # карточка есть — предупреждения нет


def test_empty_card_window_says_what_is_missing_and_where_to_fix_it():
    tenant = _tenant(address="", contact_phone="", owner_phone="")
    ref = site_schema.apply(tenant, "text", "add", block_type=KEY)
    with translation.override("de"):
        html = Browser(tenant).get(f"?seite=text&block={ref}")
    assert PLACEHOLDER in html and "data-inhalt-link" in html


def test_card_has_no_own_fields_so_no_felder_form():
    assert KEY in siteconfig.REPEATABLE_BLOCKS
    assert not site_schema.PANEL_FIELDS.get(KEY)
    assert site_schema.panel_fields({"key": KEY, "data": {}}) == []


# ───────────── ревью среза 21b: правки HIGH и MEDIUM ─────────────

#: решение координатора: колонка визитки стоит в шаблонах этих хостов (`anfrage.html`,
#: `message_contact.html`, `promotion_detail.html`) — блок «Visitenkarte» там дублировал бы её
CARD_HOSTS = ("anfrage", "message", "promo_detail")


def _full_tenant():
    """Бизнес со всеми страницами хостов `CARD_HOSTS` (заявка, сообщение, акция)."""
    return TenantFactory(business_type="handwerker", disabled_modules=[])


@pytest.mark.parametrize("host", CARD_HOSTS)
def test_card_column_hosts_ban_the_card_block_everywhere(host):
    """Запрет — на всех хостах с колонкой визитки: normalize, показ и «+ Block» (по коду страницы)."""
    assert KEY in siteconfig.banned_blocks(host)
    code = site_schema.page_code_of_host(host)
    assert KEY not in dict(site_schema.add_options(code))
    row = {"key": KEY, "id": "v1", "enabled": True, "data": {}}
    cfg = siteconfig.normalize({"page_blocks": {host: [row]}})
    assert not [b for b in (cfg.get("page_blocks") or {}).get(host, []) if b.get("id")]


def test_templates_with_the_card_column_are_all_banned():
    """Сверка с шаблонами: хост, чей шаблон рисует `_business_card.html` рядом со своими
    блоками (`page_blocks "<host>"`), — в `CARD_COLUMN_HOSTS` (второго списка нет)."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[3] / "templates" / "storefront"
    found = set()
    for path in root.rglob("*.html"):
        text = path.read_text()
        if "storefront/_business_card.html" not in text:
            continue
        found |= set(re.findall(r'page_blocks "([a-z_]+)"', text))
    assert found and found <= set(siteconfig.CARD_COLUMN_HOSTS)
    assert set(CARD_HOSTS) <= set(siteconfig.CARD_COLUMN_HOSTS)


@pytest.mark.parametrize("host", CARD_HOSTS)
def test_view_tiles_do_not_offer_the_banned_card(host):
    """HIGH 1 (ревью): плитки вида на запрещённом хосте не предлагают «Visitenkarte»."""
    assert KEY not in dict(block_catalog.switch_options("contact_card", host))
    assert KEY in dict(block_catalog.switch_options("contact_card", "info"))
    tenant = _full_tenant()
    code = site_schema.page_code_of_host(host)
    ref = site_schema.apply(tenant, code, "add", block_type="contact_card")
    tenant.refresh_from_db()
    rows = site_schema.blocks_for(tenant.site_config, code, tenant=tenant)
    row = next(r for r in rows if r.get("ref") == ref)
    assert KEY not in dict(row.get("view_options") or [])


@pytest.mark.parametrize("host", CARD_HOSTS)
def test_switch_to_the_banned_card_is_refused_and_the_block_stays(host):
    """HIGH 1 (проба ревьюера): смена «Karte» → «Visitenkarte» на запрещённом хосте — отказ
    (`SchemaError`), блок цел; раньше normalize молча выбрасывал блок."""
    tenant = _full_tenant()
    code = site_schema.page_code_of_host(host)
    ref = site_schema.apply(tenant, code, "add", block_type="contact_card")
    with pytest.raises(site_schema.SchemaError):
        site_schema.apply(tenant, code, "switch", ref=ref, value=KEY)
    tenant.refresh_from_db()
    rows = (siteconfig.normalize(tenant.site_config).get("page_blocks") or {}).get(host, [])
    # 21c2: первое сохранение «Anfrage» кладёт в конфиг и её строку «Rückruf» по умолчанию
    keys = [b["key"] for b in rows if b.get("id") and b["key"] != siteconfig.RUECKRUF_BLOCK]
    assert keys == ["contact_card"]


@pytest.mark.parametrize("key", ["contact_card", KEY])
def test_about_page_hides_the_builtin_contact_for_any_contact_family_block(key):
    """HIGH 2 (ревью): на «Über uns» любой блок семьи «Kontakt» прячет встроенную карточку
    контактов — после смены «Karte» → «Visitenkarte» дубля нет (семья из `block_catalog`)."""
    site = {"page_blocks": {"info": [{"key": key, "id": "b1", "enabled": True, "data": {}}]}}
    assert siteui.has_page_block(site, "info:@contact")
    assert not siteui.has_page_block({"page_blocks": {"info": []}}, "info:@contact")
    off = {"page_blocks": {"info": [{"key": key, "id": "b1", "enabled": False}]}}
    assert not siteui.has_page_block(off, "info:@contact")
    text = siteui.__file__.rsplit("/apps/", 1)[0] + "/templates/storefront/about.html"
    with open(text) as fh:
        about = fh.read()
    assert 'has_page_block:"info:contact_card"' not in about
    assert about.count('has_page_block:"info:@contact"') == 2


def test_about_page_with_the_card_block_draws_one_contact_card():
    """HIGH 2 рендером: «Über uns» с блоком «Visitenkarte» не рисует встроенный `_contact.html`
    (без блока — рисует)."""
    from apps.core.tests.test_fb33_m6e1_textseite import _req
    from apps.promotions import public_views

    builtin = '<section data-reveal class="mb-10 bg-white rounded-2xl shadow-sm p-6 md:p-8">'
    tenant = _tenant(address="Hauptstr. 1\n42651 Solingen", contact_phone="0212 123 45 67")
    with translation.override("de"):
        html = public_views.about_page(_req(tenant, "/ueber-uns/")).content.decode()
    assert builtin in html and "data-business-card" not in html
    site_schema.apply(tenant, "text", "add", block_type=KEY)
    tenant.refresh_from_db()
    with translation.override("de"):
        html = public_views.about_page(_req(tenant, "/ueber-uns/")).content.decode()
    assert html.count("data-business-card") == 1
    assert builtin not in html


def test_window_link_to_settings_respects_the_settings_right():
    """MEDIUM (ревью): сотрудник с правом на сайт, но без права на настройки — в «Inhalt» нет
    ссылки, есть причина; владелец — ссылка есть (контракт `content_part`)."""
    from apps.core.models import Membership
    from apps.core.tests.test_fb33_m3_window_before import _panel
    from apps.core.tests.test_fb33_m5d1_inhalt import NO_RIGHT, _part
    from apps.core.tests.test_staff_walk import _open as walk_open
    from apps.core.tests.test_staff_walk import _user

    tenant = _tenant(address="Hauptstr. 1")
    ref = site_schema.apply(tenant, "text", "add", block_type=KEY)
    path = f"/dashboard/site/aufbau/?seite=text&block={ref}"
    staff = _user(Membership.ROLE_STAFF)
    Membership.objects.filter(user=staff).update(
        permissions={
            "add": ["website.view", "website.edit"],
            "remove": ["einstellungen.view", "einstellungen.edit"],
        }
    )
    with translation.override("de"):
        resp = walk_open(path, tenant, staff)
        assert resp.status_code == 200
        part = _part(_panel(resp.content.decode()), "inhalt")
        assert "data-inhalt-link" not in part and NO_RIGHT in part
        owner = _user(Membership.ROLE_OWNER)
        part = _part(_panel(walk_open(path, tenant, owner).content.decode()), "inhalt")
    assert "data-inhalt-link" in part and NO_RIGHT not in part


def test_card_block_wrapper_is_the_contained_box_of_the_neighbours():
    """MEDIUM (ревью): обёртка как у соседних C-блоков (`_block_text.html`) — `cb-box`
    без своей ширины (FB-34.1: её даёт страница), без вложенного безымянного `<section>`."""
    tenant = _tenant(address="Hauptstr. 1", contact_phone="0212 1")
    html = _render(tenant, _BLOCK)
    assert '<div class="my-8 cb-box">' in html and "max-w-" not in html
    assert html.count("<section") == 1  # только сама карточка — без безымянной обёртки


# ───────────── проверочный круг 21b: своя структура акции ─────────────


def _own_promo(tenant):
    """Акция со своей структурой: код строки `promo@promo:<hex>`, хост блоков `promo:<hex>`."""
    from apps.core import object_structure
    from apps.promotions.tests.factories import PromotionFactory

    promo = PromotionFactory()
    return object_structure.schema_code("promo", promo), object_structure.object_host(
        "promo", promo
    )


def test_own_promo_structure_bans_the_card_like_the_promo_page():
    """HIGH (проверочный круг): у своей структуры акции (`promo@promo:<hex>`) визитка
    запрещена так же, как у `promo_detail` — «+ Block», плитки вида, смена вида и normalize;
    витрина фильтрует тем же `banned_blocks`."""
    tenant = _full_tenant()
    code, host = _own_promo(tenant)
    assert KEY in siteconfig.banned_blocks(host)
    assert KEY not in dict(site_schema.add_options(code))
    assert KEY not in dict(block_catalog.switch_options("contact_card", host))
    ref = site_schema.apply(tenant, code, "add", block_type="contact_card")
    with pytest.raises(site_schema.SchemaError):
        site_schema.apply(tenant, code, "switch", ref=ref, value=KEY)
    row = {"key": KEY, "id": "v1", "enabled": True, "data": {}}
    cfg = siteconfig.normalize({"page_blocks": {host: [row]}})
    assert not [b for b in (cfg.get("page_blocks") or {}).get(host, []) if b.get("key") == KEY]


def test_object_hosts_keep_the_bans_of_their_type_and_old_bans_stay():
    """Объектный хост получает запреты хоста своего типа (одно правило в `banned_blocks`);
    прежние запреты 404, подтверждения и «Suche» без изменений."""
    hexed = "0" * 32
    assert siteconfig.banned_blocks(f"product:{hexed}") == siteconfig.NOT_FOUND_ONLY_BLOCKS
    # 21c2: на главной нет и формы «Rückruf» (токен CSRF выключил бы её кэш)
    assert siteconfig.banned_blocks("home") == (
        siteconfig.NOT_FOUND_ONLY_BLOCKS | siteconfig.HOME_BANNED_BLOCKS
    )
    from apps.core import not_found_page
    from apps.core.confirmation_page import FORM_BLOCKS

    assert siteconfig.banned_blocks("not_found") == not_found_page.FORM_BLOCKS
    for host in set(siteconfig.FORMLESS_HOSTS) - {"not_found"}:
        assert siteconfig.banned_blocks(host) == FORM_BLOCKS | siteconfig.NOT_FOUND_ONLY_BLOCKS
    for host in siteconfig.CARD_COLUMN_HOSTS:
        assert siteconfig.banned_blocks(host) == siteconfig.NOT_FOUND_ONLY_BLOCKS | {KEY}
