"""FB-33 стопка 23, срез 23h — «Zeigen auf»: на каких устройствах блок виден (`hidden_on`).

План — `docs/fb33-stack23-plan-2026-12-09.md` §5a 23h, §7 (замки 23h), §12 Л60–Л78; ответ
владельца №1: флажки «Telefon · Tablet · Computer» с диапазонами px под «Platz» на «Wie anordnen»,
отмечен = показан, последний снять нельзя, метка в строке схемы. Решения координатора фазы 1:
`hidden_on` в отпечатке и в сигнатуре попытки структуры только непустым; Студия берёт его из
сохранённой строки (`_OWNED_FIELDS`), старые `hide_*` игнорируются; отказ и итог — внутри части
(одноразовый ключ сессии), не в messages; метка и у строки без ширин (части у неё нет).
"""

from __future__ import annotations

import copy
import re
from types import SimpleNamespace

import pytest
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.template.loader import get_template
from django.test import RequestFactory
from django.utils import translation

from apps.core import aufbau_draft, block_window, site_schema
from apps.core.tests.test_fb27_r2_draft import Browser
from apps.core.tests.test_fb27_r2_draft import _tenant as _shop_tenant
from apps.tenants import siteconfig
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db

PART = 'data-window-part="geraete"'
STRUCTURE_NOTE = "Reihenfolge, Sichtbarkeit und Breite der Blöcke"
EMPTY_NOTE = "Mindestens ein Gerät muss ausgewählt bleiben – nichts geändert"

CFG = {
    "sections": [
        {"key": "hero", "enabled": True},
        {"key": "faq", "enabled": True},
        {"key": "text", "id": "t1", "enabled": True, "data": {"title": "Hallo", "body": "Welt"}},
        {"key": "button", "id": "bt1", "enabled": True, "data": {"label": "Los", "url": "/x"}},
    ],
    "page_blocks": {
        "info": [{"key": "text", "id": "x1", "enabled": True, "data": {"title": "Info"}}],
    },
}


def _shop(config=None):
    tenant = _shop_tenant()
    tenant.site_config = copy.deepcopy(CFG if config is None else config)
    tenant.save()
    return tenant


def _with(**rows):
    """CFG, у строк главной `rows[ref]` — дополнительные поля."""
    cfg = copy.deepcopy(CFG)
    for row in cfg["sections"]:
        ref = row.get("id") or row["key"]
        row.update(rows.get(ref, {}))
    return cfg


def _saved(tenant, ref, host=None):
    cfg = siteconfig.normalize(Tenant.objects.get(pk=tenant.pk).site_config)
    rows = cfg["page_blocks"][host] if host else cfg["sections"]
    return next(r for r in rows if (r.get("id") or r.get("key")) == ref)


def _draft_row(b, ref, code="home"):
    draft = (b.session.get(aufbau_draft.SESSION_KEY) or {}).get(code) or {}
    return next((r for r in draft.get("items") or [] if (r.get("id") or r.get("key")) == ref), None)


def _part(html: str) -> str:
    """Разметка части «Geräte» окна (до следующей части или до конца вкладки)."""
    at = html.index(PART)
    end = [i for i in (html.find("data-window-part=", at + len(PART)),) if i != -1]
    return html[at : end[0] if end else at + 6000]


def _token(html: str) -> str:
    return re.search(r'name="wopen" value="([A-Za-z0-9_-]+)"', html).group(1)


def _post(b, *shown, ref="t1", **extra):
    return b.post(seite="home", op="hidden_on", ref=ref, zeigen=list(shown), **extra)


# ───────── Л67: пять мест одной части (замок M3-0) ─────────


def test_part_lives_in_all_five_places():
    assert block_window.PANEL_KEYS["devices"] == "geraete"
    assert block_window.PART_TAB["geraete"] == "wie"
    order = block_window.PART_ORDER
    assert order.index("geraete") == order.index("platz") + 1
    assert block_window.parts({"devices": {"items": [1]}}, {}) == ["geraete"]
    assert get_template("tenant/_bw_geraete.html")
    # Л68: вне применяемых форм — у «wie» одна применяемая форма
    assert "geraete" not in block_window.APPLY_FORM_PARTS
    assert "geraete" not in block_window.APPLY_TAB_PARTS["wie"]
    assert "hidden_label" in block_window.ROW_KEYS


# ───────── окно без JS: форма, флажки, a11y ─────────


def test_window_part_is_a_fieldset_with_three_checkboxes():
    b = Browser(_shop())
    with translation.override("de"):
        html = b.get("?seite=home&block=t1&tab=wie")
    part = _part(html)
    form = re.search(r"<form[^>]*>", part).group(0)
    # вне `FORMS` aufbau.js (иначе `apply()` подменил бы op на update) и вне вкладок-кнопок
    for attr in ("data-schema-fields", "data-schema-list", "data-schema-setting"):
        assert attr not in form
    assert 'id="bw-form-geraete"' not in html and 'form="bw-form-geraete"' not in html
    assert 'name="op" value="hidden_on"' in part and 'name="ref" value="t1"' in part
    assert "csrfmiddlewaretoken" in part
    fieldset = re.search(r"<fieldset[^>]*>", part).group(0)
    assert 'id="schema-tab-geraete"' in fieldset and 'tabindex="-1"' in fieldset
    assert 'aria-describedby="schema-geraete-hint"' in fieldset
    assert re.search(r"<legend[^>]*>\s*Zeigen auf\s*</legend>", part)
    assert 'id="schema-geraete-hint"' in part and "Erst mit „Übernehmen“ gespeichert" in part
    boxes = re.findall(r'<input type="checkbox" name="zeigen" value="(\w+)"([^>]*)>', part)
    assert [v for v, _a in boxes] == ["mobile", "tablet", "desktop"]
    assert all("checked" in a for _v, a in boxes)  # ничего не скрыто — все отмечены
    for name, rng in (
        ("Telefon", "bis 639 px"),
        ("Tablet", "640–1023 px"),
        ("Computer", "ab 1024 px"),
    ):
        assert name in part and f"({rng})" in part
    labels = re.findall(r"<label[^>]*>", part)
    assert len(labels) == 3 and all("min-h-[44px]" in lab for lab in labels)
    assert all("border-gray-500" in lab for lab in labels)
    assert "grid-cols-1 sm:grid-cols-3" in part
    button = re.search(r"<button[^>]*>", part).group(0)
    assert 'aria-label="Übernehmen: Zeigen auf"' in button
    assert "title=" not in part
    assert "focus-visible:outline-indigo-600" in part


def test_checkbox_checked_iff_device_not_hidden():
    b = Browser(_shop(_with(t1={"hidden_on": ["tablet"]})))
    part = _part(b.get("?seite=home&block=t1&tab=wie"))
    boxes = dict(re.findall(r'name="zeigen" value="(\w+)"([^>]*)>', part))
    assert "checked" in boxes["mobile"] and "checked" in boxes["desktop"]
    assert "checked" not in boxes["tablet"]


def test_part_only_where_widths_are():
    cfg = siteconfig.normalize(CFG)
    rows = {b["ref"]: b for b in site_schema.blocks_for(cfg, "home", tenant=None)}
    assert rows["t1"]["devices"] and rows["faq"]["devices"]
    assert rows["t1"]["widths"] and rows["faq"]["widths"]
    assert not rows["hero"]["widths"] and not rows["hero"]["devices"]  # Л69


# ───────── операция `op=hidden_on` ─────────


def test_op_writes_unchecked_devices_to_the_draft_then_the_site():
    b = Browser(_shop())
    resp, msgs = _post(b, "mobile", "desktop")
    assert resp.status_code == 302 and msgs == []
    assert resp["Location"].endswith("#schema-tab-geraete")
    assert _draft_row(b, "t1")["hidden_on"] == ["tablet"]
    assert _saved(b.tenant, "t1")["hidden_on"] == []  # неопубликованный черновик — не на сайте
    b.post(seite="home", op="save")
    assert _saved(b.tenant, "t1")["hidden_on"] == ["tablet"]
    # итог — живой областью части, один раз
    html = b.get("?seite=home&block=t1&tab=wie")
    assert re.search(r'role="status"[^>]*>\s*Übernommen\.', _part(html))
    # ревью 23h M2 (a11y): после PRG фокус на fieldset — итог в его описании (как отказ)
    part = _part(html)
    assert re.search(r'<p id="schema-geraete-said" role="status"[^>]*>\s*Übernommen\.', part)
    fieldset = re.search(r"<fieldset[^>]*>", part).group(0)
    assert 'aria-describedby="schema-geraete-hint schema-geraete-said"' in fieldset
    again = _part(b.get("?seite=home&block=t1&tab=wie"))
    assert "Übernommen." not in again
    assert "schema-geraete-said" not in re.search(r"<fieldset[^>]*>", again).group(0)


def test_home_section_gets_the_same_op():
    b = Browser(_shop())
    _post(b, "mobile", ref="faq")
    b.post(seite="home", op="save")
    assert _saved(b.tenant, "faq")["hidden_on"] == ["tablet", "desktop"]


def test_empty_set_is_refused_inside_the_part():
    b = Browser(_shop(_with(t1={"hidden_on": ["tablet"]})))
    resp, msgs = _post(b)
    assert resp.status_code == 302 and msgs == []  # дубля в messages нет
    assert resp["Location"].endswith("#schema-tab-geraete")
    row = _draft_row(b, "t1")
    assert row is None or row["hidden_on"] == ["tablet"]
    html = b.get("?seite=home&block=t1&tab=wie")
    part = _part(html)
    alert = re.search(r'<p id="schema-geraete-error" role="alert"[^>]*>(.*?)</p>', part, re.S)
    assert alert and EMPTY_NOTE in alert.group(1)
    assert 'aria-describedby="schema-geraete-hint schema-geraete-error"' in part
    assert EMPTY_NOTE not in html.replace(part, "")
    # флажки — сохранённое значение
    boxes = dict(re.findall(r'name="zeigen" value="(\w+)"([^>]*)>', part))
    assert "checked" not in boxes["tablet"] and "checked" in boxes["mobile"]
    # одноразово
    assert EMPTY_NOTE not in b.get("?seite=home&block=t1&tab=wie")


def test_foreign_token_is_refused_and_nothing_changes():
    b = Browser(_shop())
    _resp, msgs = _post(b, "mobile", "main")
    assert msgs == ["Diese Änderung ist hier nicht möglich."]
    row = _draft_row(b, "t1")
    assert row is None or row["hidden_on"] == []


def test_repeat_with_the_same_set_changes_nothing():
    b = Browser(_shop())
    _post(b, "mobile", "tablet")
    first = copy.deepcopy(_draft_row(b, "t1"))
    _post(b, "mobile", "tablet")
    assert _draft_row(b, "t1") == first
    saved = {"items": [{"key": "text", "id": "t1", "hidden_on": []}]}
    draft = {"items": [{"key": "text", "id": "t1", "hidden_on": ["desktop"]}]}
    assert aufbau_draft.changes(saved, draft) == 1  # Л62
    assert aufbau_draft.changes(saved, copy.deepcopy(saved)) == 0


def _items():
    return [copy.deepcopy(r) for r in siteconfig.normalize(CFG)["sections"]]


def test_mutate_writes_only_known_devices():
    items = _items()
    site_schema.mutate(items, "home", "hidden_on", ref="t1", value="desktop")
    assert next(i for i in items if i.get("id") == "t1")["hidden_on"] == ["mobile", "tablet"]
    for bad in ("", "main", "mobile phone", "tablet desktop main"):
        before = copy.deepcopy(items)
        with pytest.raises(site_schema.SchemaError) as err:
            site_schema.mutate(items, "home", "hidden_on", ref="t1", value=bad)
        assert err.value.args[0] == ("devices" if bad == "" else "op"), bad
        assert items == before


@pytest.mark.parametrize(
    ("code", "rows", "ref"),
    [
        ("home", None, "hero"),  # без ширин (во всю ширину экрана)
        ("catalog", [{"key": siteconfig.MAIN_LIST_KEY}], siteconfig.MAIN_LIST_KEY),  # ★/main
        ("anfrage", [{"key": "rueckruf", "id": "r1", "enabled": True}], "r1"),  # only_hide (Л63)
    ],
)
def test_op_refused_where_the_part_is_absent(code, rows, ref):
    if rows is None:
        items = _items()
    else:
        host = site_schema.host_for(code)
        cfg = siteconfig.normalize({"page_blocks": {host: rows}})
        items = (cfg.get("page_blocks") or {}).get(host) or [copy.deepcopy(r) for r in rows]
    before = copy.deepcopy(items)
    with pytest.raises(site_schema.SchemaError):
        site_schema.mutate(items, code, "hidden_on", ref=ref, value="mobile")
    assert items == before


def test_rueckruf_only_hide_has_no_part():
    cfg = siteconfig.normalize({"page_blocks": {"anfrage": [{"key": "rueckruf", "id": "r1"}]}})
    rows = {b["ref"]: b for b in site_schema.blocks_for(cfg, "anfrage", tenant=None)}
    assert rows["r1"]["only_hide"] and not rows["r1"].get("devices")


def test_second_rueckruf_gets_the_part():
    rows = [{"key": "rueckruf", "id": "r1"}, {"key": "rueckruf", "id": "r2"}]
    cfg = siteconfig.normalize({"page_blocks": {"anfrage": rows}})
    found = {b["ref"]: b for b in site_schema.blocks_for(cfg, "anfrage", tenant=None)}
    assert found["r1"]["devices"]


# ───────── отмена, сброс ─────────


def test_cancel_of_the_window_reverts_hidden_on():
    b = Browser(_shop())
    token = _token(b.get("?seite=home&block=t1&tab=wie"))
    _post(b, "mobile", wopen=token, tab="wie")
    assert _draft_row(b, "t1")["hidden_on"] == ["tablet", "desktop"]
    b.post(seite="home", op="revert", ref="t1", wopen=token)
    row = _draft_row(b, "t1")
    assert row is None or row["hidden_on"] == []


def test_discarded_draft_keeps_the_site():
    b = Browser(_shop(_with(t1={"hidden_on": ["mobile"]})))
    _post(b, "mobile", "tablet", "desktop")
    assert _draft_row(b, "t1")["hidden_on"] == []
    b.post(seite="home", op="discard")
    assert _draft_row(b, "t1") is None
    assert _saved(b.tenant, "t1")["hidden_on"] == ["mobile"]


def test_draft_preview_shows_the_draft_value():
    b = Browser(_shop())
    _post(b, "desktop")
    req = SimpleNamespace(session=b.session)
    view = aufbau_draft.overlay(
        siteconfig.normalize(b.tenant.site_config), aufbau_draft.get(req, "home")
    )
    row = next(r for r in view["sections"] if r.get("id") == "t1")
    assert row["hidden_on"] == ["mobile", "tablet"]


# ───────── Л61: отпечаток структуры ─────────

#: `structure_hash(CFG)` до среза — у сайта без `hidden_on` отпечаток прежний (открытые вкладки
#: Студии после выката не получают отказ)
HASH_BEFORE = "8ec9722b2ac1106c"


def test_hash_without_hidden_on_is_unchanged():
    assert site_schema.structure_hash(CFG) == HASH_BEFORE


def test_hash_sees_hidden_on():
    for ref in ("t1", "faq"):
        assert site_schema.structure_hash(_with(**{ref: {"hidden_on": ["mobile"]}})) != HASH_BEFORE
    pages = copy.deepcopy(CFG)
    pages["page_blocks"]["info"][0]["hidden_on"] = ["desktop"]
    assert site_schema.structure_hash(pages) != HASH_BEFORE


# ───────── Л60, Л71: Студия ─────────


@pytest.fixture
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _studio(tenant, data):
    from apps.core import views

    req = RequestFactory().post("/dashboard/site/home/", data)
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.user = SimpleNamespace(is_authenticated=True)
    tenant.refresh_from_db()
    req.tenant = tenant
    resp = views.home_builder_view(req)
    assert resp.status_code == 302, resp.status_code
    return [str(m) for m in get_messages(req)]


STUDIO_HOME = {
    "order_faq": "1",
    "enabled_faq": "on",
    "cb_id": ["t1"],
    "cb_type_t1": "text",
    "order_cb_t1": "2",
    "enabled_cb_t1": "on",
    "cb_t1_title": "Neu",
}


@pytest.mark.usefixtures("_urlconf")
def test_studio_save_keeps_hidden_on_of_a_block_without_structure_note():
    tenant = _shop(_with(t1={"hidden_on": ["mobile"]}))
    msgs = _studio(tenant, STUDIO_HOME)
    assert _saved(tenant, "t1")["hidden_on"] == ["mobile"]
    assert not any(STRUCTURE_NOTE in m for m in msgs), msgs


@pytest.mark.usefixtures("_urlconf")
def test_studio_save_keeps_hidden_on_of_a_page_block_without_structure_note():
    cfg = copy.deepcopy(CFG)
    cfg["page_blocks"]["info"][0]["hidden_on"] = ["tablet"]
    tenant = _shop(cfg)
    msgs = _studio(
        tenant,
        {
            "pb_present": "1",
            "pb_id": ["x1"],
            "pb_page_x1": "info",
            "cb_type_x1": "text",
            "order_cb_x1": "1",
            "enabled_cb_x1": "on",
            "cb_x1_title": "Neu",
        },
    )
    assert _saved(tenant, "x1", host="info")["hidden_on"] == ["tablet"]
    assert not any(STRUCTURE_NOTE in m for m in msgs), msgs


@pytest.mark.usefixtures("_urlconf")
def test_old_studio_tab_hide_fields_are_ignored():
    tenant = _shop(_with(faq={"hidden_on": ["mobile"]}))
    _studio(tenant, {**STUDIO_HOME, "hide_desktop_faq": "on", "style_faq": ""})
    assert _saved(tenant, "faq")["hidden_on"] == ["mobile"]


@pytest.mark.usefixtures("_urlconf")
def test_studio_save_without_hidden_on_has_no_structure_note():
    tenant = _shop()
    msgs = _studio(tenant, STUDIO_HOME)
    assert not any(STRUCTURE_NOTE in m for m in msgs), msgs


# ───────── Л66: метка «скрыт на …» в строке схемы ─────────


def test_row_label_inside_the_description_span():
    b = Browser(_shop(_with(bt1={"hidden_on": ["mobile", "desktop"]})))
    html = b.get("?seite=home")
    desc = re.search(
        r'<span id="schema-desc-bt1">(.*?)</span>\s*<span class="block font-semibold">', html, re.S
    )
    assert desc, "schema-desc-bt1"
    label = re.search(r"<span([^>]*)>(auf [^<]*ausgeblendet)</span>", desc.group(1))
    assert label and label.group(2) == "auf Telefon, Computer ausgeblendet"
    assert "whitespace-normal" in label.group(1) and "break-words" in label.group(1)
    assert "ui-badge" not in label.group(1) and "title=" not in label.group(1)
    assert "ausgeblendet" not in re.search(
        r'<span id="schema-desc-t1">(.*?)</span>\s*<span class="block font-semibold">', html, re.S
    ).group(1)


def test_row_without_widths_shows_the_label_but_no_part():
    """Решение координатора №6: метка — правда о витрине; снять негде (roadmap 23h-label-no-widths)."""
    cfg = siteconfig.normalize(_with(hero={"hidden_on": ["mobile"]}))
    rows = {b["ref"]: b for b in site_schema.blocks_for(cfg, "home", tenant=None)}
    with translation.override("de"):
        assert rows["hero"]["hidden_label"] == "auf Telefon ausgeblendet"
    assert not rows["hero"]["devices"]


def test_broken_value_of_one_record():
    cfg = _with(t1={"hidden_on": "mobile"}, bt1={"hidden_on": ["main", "tablet", 3]})
    cfg["sections"][1]["hidden_on"] = None  # faq
    b = Browser(_shop(cfg))
    part = _part(b.get("?seite=home&block=t1&tab=wie"))
    assert part.count(" checked") == 3
    html = b.get("?seite=home")
    assert "auf Tablet ausgeblendet" in html and html.count("data-schema-hidden-on") == 1


@pytest.mark.parametrize(
    ("lang", "words"),
    [
        (
            "ru",
            ("Показывать на", "Телефон", "Планшет", "Компьютер", "до 639 px", "скрыт на: Планшет"),
        ),
        (
            "uk",
            (
                "Показувати на",
                "Телефон",
                "Планшет",
                "Комп'ютер",
                "до 639 px",
                "прихований на: Планшет",
            ),
        ),
    ],
)
def test_translations(lang, words):
    b = Browser(_shop(_with(bt1={"hidden_on": ["tablet"]})))
    with translation.override(lang):
        window = b.get("?seite=home&block=t1&tab=wie")
        page = b.get("?seite=home")
    part = _part(window)
    for word in words[:-1]:
        assert word.replace("'", "&#x27;") in part or word in part, word
    assert words[-1] in page


# ───────── права ─────────


def test_staff_without_website_key_gets_403(monkeypatch):
    from apps.core.models import Membership
    from apps.core.tests.test_view_perms import _call, _user

    user = _user(Membership.ROLE_STAFF)
    monkeypatch.setattr("apps.core.permissions.effective", lambda u: frozenset())
    resp = _call("/dashboard/site/aufbau/", user, method="post", view_name="site-schema")
    assert resp.status_code == 403


def test_object_page_without_object_right_is_refused(monkeypatch):
    from django.db import connection

    from apps.core import object_structure as os_
    from apps.core.tests.test_fb33_m6a2_support import WEBSITE, make_tenant, rights
    from apps.core.tests.test_fb33_m6c2_rights import _page, _req

    before = getattr(connection, "tenant", None)
    site = make_tenant("online_shop")
    Tenant.objects.filter(pk=site.pk).update(disabled_modules=[])
    site.disabled_modules = []
    try:
        _obj, code = _page(site, "product")
        full = rights(monkeypatch, WEBSITE, os_.KINDS["product"].edit_route)
        session = _req(site, full).session
        aufbau_draft.op(
            _req(site, full, {}, session), site, code, "hidden_on", ref="pb-a", value="mobile"
        )
        weak = rights(monkeypatch, WEBSITE, os_.KINDS["product"].list_route)
        draft = copy.deepcopy(session.get("aufbau_own") or {})
        with pytest.raises(site_schema.SchemaError) as err:
            aufbau_draft.op(
                _req(site, weak, {}, session), site, code, "hidden_on", ref="pb-a", value="tablet"
            )
        assert err.value.args[0] == "rights"
        assert (session.get("aufbau_own") or {}) == draft
    finally:
        connection.tenant = before


def test_pinned_catalog_row_has_no_part_and_refuses_the_op():
    """Ревью эталонов 23h: «Kategorien» каталога — секция главной по ключу, но прикреплена к ★
    (ширин нет) — «Zeigen auf» нет и POST'ом в обход."""
    cfg = siteconfig.normalize({})
    rows = {b["ref"]: b for b in site_schema.blocks_for(cfg, "catalog", tenant=None)}
    assert not rows["categories"]["widths"] and not rows["categories"]["devices"]
    host = site_schema.host_for("catalog")
    items = [copy.deepcopy(r) for r in siteconfig.page_rows(cfg, host)] or [{"key": "categories"}]
    if not any(r.get("key") == "categories" for r in items):
        items.insert(0, {"key": "categories", "enabled": True})
    before = copy.deepcopy(items)
    with pytest.raises(site_schema.SchemaError):
        site_schema.mutate(items, "catalog", "hidden_on", ref="categories", value="mobile")
    assert items == before


# ───────── ревью диффа 23h: L1–L5 ─────────


def test_said_of_another_page_with_the_same_ref_is_not_shown():
    """L1 (security/django): одноразовый итог сверяется по странице И ref — у встроенных
    секций ref одинаков на разных страницах."""
    from apps.core import site_schema_views

    b = Browser(_shop())
    b.get("?seite=home")
    b.session[site_schema_views._GERAETE_SAID] = {
        "code": "info",
        "ref": "t1",
        "said": "Übernommen.",
    }
    part = _part(b.get("?seite=home&block=t1&tab=wie"))
    assert "Übernommen." not in part
    # своя страница — итог есть (замок не пустой)
    _post(b, "mobile", "tablet")
    assert b.session[site_schema_views._GERAETE_SAID]["code"] == "home"
    assert "Übernommen." in _part(b.get("?seite=home&block=t1&tab=wie"))


def test_device_labels_match_siteconfig_devices():
    """L2 (security): подписи «Zeigen auf» — ровно устройства `siteconfig._DEVICES`."""
    assert set(site_schema.DEVICE_LABELS) == set(siteconfig._DEVICES)
    assert tuple(site_schema.DEVICE_LABELS) == tuple(siteconfig._DEVICES)


def test_shared_rows_of_an_object_page_carry_the_hidden_label(monkeypatch):
    """L3 (silent-failure): общий блок страницы объекта — с меткой «скрыт на …». 23o3: без
    копии это строка кандидата своего id (не `shared:*`) — метка на ней."""
    from django.db import connection

    from apps.core.tests.test_fb33_m6a2_support import set_config, site_ctx, text_block
    from apps.core.tests.test_fb33_m6d1_kinds import make
    from apps.core.tests.test_fb33_m6e2_screen import _code

    before = getattr(connection, "tenant", None)
    try:
        for site in site_ctx():
            site.disabled_modules = []
            site.save(update_fields=["disabled_modules"])
            block = {**text_block("pb-a", "Gemeinsam"), "hidden_on": ["mobile"]}
            set_config(site, page_blocks={"teacher_detail": [block]})
            obj = make("teacher")
            code = _code("teacher", obj)
            host = code.split("@", 1)[1]
            with translation.override("de"):
                rows = {
                    b["ref"]: b
                    for b in site_schema.blocks_for(site.site_config, code, host=host, tenant=site)
                }
            assert "shared:pb-a" not in rows
            assert rows["pb-a"].get("hidden_label") == "auf Telefon ausgeblendet"
    finally:
        connection.tenant = before


def test_row_label_has_a_space_before_it_in_the_description():
    """L4 (a11y): описание ⚙ (aria-describedby) читается словами — «½ auf Telefon …», не «½auf»."""
    b = Browser(_shop(_with(t1={"hidden_on": ["mobile"], "width": "w12"})))
    html = b.get("?seite=home")
    desc = re.search(
        r'<span id="schema-desc-t1">(.*?)</span>\s*<span class="block font-semibold">', html, re.S
    ).group(1)
    assert "ui-badge" in desc  # перед меткой — ширина
    text = re.sub(r"<[^>]+>", "", desc)
    assert re.search(r"\sauf Telefon ausgeblendet", text), text


def test_read_only_window_disables_the_part(monkeypatch):
    """L5 (a11y, Л77): «Nur ansehen» — часть «Zeigen auf» внутри выключенного fieldset окна."""
    monkeypatch.setattr(aufbau_draft, "may_edit", lambda request, code: False)
    b = Browser(_shop())
    html = b.get("?seite=home&block=t1&tab=wie")
    start = re.search(r"<fieldset disabled[^>]*data-schema-readonly-window[^>]*>", html)
    assert start, "окно только для просмотра"
    depth, end = 0, None
    for m in re.finditer(r"<fieldset\b|</fieldset>", html[start.start() :]):
        depth += 1 if m.group(0) != "</fieldset>" else -1
        if depth == 0:
            end = start.start() + m.end()
            break
    assert end and start.start() < html.index(PART) < end
    assert "data-schema-geraete-apply" in html[start.start() : end]
