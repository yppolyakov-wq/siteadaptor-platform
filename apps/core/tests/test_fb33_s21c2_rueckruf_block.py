"""FB-33 стопка 21, срез 21c2 — блок «Rückruf» в реестрах.

План — `docs/fb33-stack21-plan-2026-12-07.md` §5 «21c», §7, §11 ответы 5, 7, 20, §12 Л10/Л13/Л31,
§13 ревью №4 и №13. Замки: ключ блока во всех реестрах; на главной, подтверждении и 404 блока
нет (поля ввода: `FORM_BLOCKS`, кэш главной); модуль заявок выключен — блока нет ни в «+ Block»,
ни на странице; старый конфиг «Anfrage» без строки «Rückruf» рисует блок умолчанием строк хоста
(без переноса данных), удаление строки на «Anfrage» — скрытие; на «Kontakt» у блока нет «Felder».
"""

import re
from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.template import Context, Template
from django.test import RequestFactory

from apps.core import block_catalog, block_window, confirmation_page, not_found_page, site_schema
from apps.tenants import siteconfig
from apps.tenants.templatetags import siteui
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

KEY = "rueckruf"
PARTIAL = "storefront/sections/_block_rueckruf.html"
TEMPLATES = Path(dj_settings.BASE_DIR) / "templates" / "storefront"


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def _forget_repeat_marks(monkeypatch):
    """Отметки повтора приёмника живут в общем кэше 30 с и пережили бы тест — снимаются."""
    from django.core.cache import cache

    from apps.jobs import public_views

    keys: list[str] = []
    real = public_views._rueckruf_repeat_key

    def spy(*args, **kwargs):
        key = real(*args, **kwargs)
        keys.append(key)
        return key

    monkeypatch.setattr(public_views, "_rueckruf_repeat_key", spy)
    yield
    cache.delete_many(keys)


def _tenant(jobs=True, **kw):
    kw.setdefault("disabled_modules", [] if jobs else ["jobs"])
    return TenantFactory.build(**kw)


def _request(tenant, path="/kontakt/"):
    request = RequestFactory().get(path)
    request.tenant = tenant
    return request


def _render_block(tenant, block, path="/kontakt/"):
    tpl = Template("{% load siteui %}{% render_block block %}")
    return tpl.render(Context({"request": _request(tenant, path), "block": block}))


def _render_host(tenant, host, path):
    tpl = Template("{% load siteui %}{% page_blocks host %}")
    return tpl.render(Context({"request": _request(tenant, path), "host": host}))


def _block(bid="r1", **kw):
    return {"key": KEY, "id": bid, "enabled": True, "data": {}, **kw}


# ───────────── реестры ─────────────


def test_every_registry_knows_the_key():
    assert KEY in siteconfig.REPEATABLE_BLOCKS and siteconfig.cblock_type(KEY) == KEY
    assert str(siteconfig.CBLOCK_LABELS[KEY]) == "Rückruf"
    assert siteui.CBLOCK_TEMPLATES[KEY] == PARTIAL
    fam = block_catalog.family_of(KEY)
    assert fam is not None and fam.members == ((KEY, block_catalog.CBLOCK),)
    entry = block_catalog.library_entry(KEY)
    assert entry is not None and entry.page_only and entry.group == "formulare"
    assert block_catalog.menu_label(KEY) == "Rückruf"


def test_block_keeps_no_data_of_its_own():
    """Своих данных у блока нет: мусор и чужие поля до конфига не доходят."""
    row = siteconfig._clean_cblock(
        {"key": KEY, "id": "r1", "data": {"title": "x", "phone": "1", "style": "band"}}
    )
    assert row["data"] == {} and row["id"] == "r1" and row["enabled"] is True
    assert block_catalog.switch_options(KEY) == []  # семья из одного блока — менять вид не на что


# ───────────── где блока нет: главная, подтверждение, 404 ─────────────


def test_block_is_a_form_block_of_confirmation_and_404():
    """Л13: блок с полями ввода — в наборе подтверждения, 404 берёт тот же набор."""
    assert KEY in confirmation_page.FORM_BLOCKS
    assert KEY in not_found_page.FORM_BLOCKS


@pytest.mark.parametrize("host", ["home", "confirmation", "not_found"])
def test_hosts_without_input_ban_the_block(host):
    assert KEY in siteconfig.banned_blocks(host)
    code = {"home": "home"}.get(host, host)
    assert KEY not in dict(site_schema.add_options(code))


@pytest.mark.parametrize("host", ["message", "anfrage", "info", "catalog", "promo_detail"])
def test_other_pages_allow_the_block(host):
    assert KEY not in siteconfig.banned_blocks(host)


def test_add_menu_offers_the_block_on_pages_in_the_forms_group():
    for code in ("contact", "anfrage", "text"):
        assert KEY in dict(site_schema.add_options(code)), code
    groups = {g["key"]: dict(g["options"]) for g in site_schema.add_groups("contact")}
    assert groups["formulare"][KEY] == "Rückruf"
    assert KEY not in {k for g in site_schema.add_groups("home") for k, _lab in g["options"]}


def test_normalize_drops_the_block_from_home_and_formless_hosts_and_keeps_it_on_pages():
    """Любой писатель (Студия, импорт, старая вкладка): на главной и на страницах без полей
    ввода блок не сохраняется; на обычной странице — остаётся."""
    norm = siteconfig.normalize(
        {
            "sections": [_block("h1")],
            "page_blocks": {
                "message": [_block("m1")],
                "confirmation": [_block("c1")],
                "not_found": [_block("n1")],
            },
        }
    )
    assert not [s for s in norm["sections"] if s.get("key") == KEY]
    blocks = norm["page_blocks"]
    assert [b["id"] for b in blocks["message"] if b["key"] == KEY] == ["m1"]
    assert not [b for b in blocks.get("confirmation") or [] if b["key"] == KEY]
    assert not [b for b in blocks.get("not_found") or [] if b["key"] == KEY]


def test_home_has_the_link_tile_to_the_page_with_the_form():
    """Ответ 20: на главной — плитка-ссылка «Rückruf anfordern» (гейт jobs); ведёт на приёмник,
    его GET уходит на «Anfrage» к якорю блока по умолчанию."""
    from apps.core import hero_tiles
    from apps.jobs import public_views

    tiles = [
        t
        for name in dir(hero_tiles)
        if isinstance(getattr(hero_tiles, name), dict)
        for group in getattr(hero_tiles, name).values()
        if isinstance(group, list)
        for t in group
        if isinstance(t, dict) and t.get("key") == KEY
    ]
    assert tiles
    for t in tiles:
        assert str(t["label"]) == "Rückruf anfordern"
        assert t["url"] == "storefront-rueckruf" and t["gate"] == "jobs"
    resp = public_views.rueckruf(_request(_tenant(), "/rueckruf/"))
    assert resp.status_code == 302 and resp["Location"] == "/anfrage/#rueckruf"
    state = public_views.rueckruf_state(
        _request(_tenant(), "/anfrage/"), siteconfig.RUECKRUF_DEFAULT_ID
    )
    assert state["anchor"] == "rueckruf"


# ───────────── якорь плитки и перехода (ревью MEDIUM 3) ─────────────


def _anfrage_tenant(*rows):
    return _tenant(site_config={"page_blocks": {"anfrage": list(rows)}})


def _tile_labels(tenant) -> list:
    from apps.core import hero_tiles

    return [str(t["label"]) for t in hero_tiles.tiles_for("handwerker", tenant)]


def _get_target(tenant) -> str:
    from apps.jobs import public_views

    return public_views.rueckruf(_request(tenant, "/rueckruf/"))["Location"]


def _post_fallback_target(tenant) -> str:
    """POST с чужим `next` и пустым телефоном: лида нет, редирект — запасной переход."""
    from apps.jobs import public_views
    from apps.jobs.tests.test_fb33_s21c1_rueckruf import _req

    data = {"name": "Herr B", "phone": "", "next": "https://evil.example/x"}
    return public_views.rueckruf(_req(data=data, tenant=tenant))["Location"]


_TILE = "Rückruf anfordern"
_SCENES = {
    "default": ((), "/anfrage/#rueckruf", True),
    "own_id": (({"key": KEY, "id": "r7", "enabled": True},), "/anfrage/#rueckruf-r7", True),
    "default_row_saved": (
        ({"key": KEY, "id": siteconfig.RUECKRUF_DEFAULT_ID, "enabled": True},),
        "/anfrage/#rueckruf",
        True,
    ),
    "hidden": (({"key": KEY, "id": "r7", "enabled": False},), "/anfrage/", False),
    "hidden_on_mobile": (
        ({"key": KEY, "id": "r7", "enabled": True, "hidden_on": ["mobile"]},),
        "/anfrage/",
        False,
    ),
}


@pytest.mark.parametrize("scene", sorted(_SCENES))
def test_get_goes_to_the_anchor_of_the_first_visible_row(scene):
    rows, target, _tile = _SCENES[scene]
    assert _get_target(_anfrage_tenant(*rows)) == target


@pytest.mark.parametrize("scene", sorted(_SCENES))
def test_fallback_after_a_bad_next_goes_to_the_same_anchor(scene):
    rows, target, _tile = _SCENES[scene]
    assert _post_fallback_target(_anfrage_tenant(*rows)) == target


@pytest.mark.parametrize("scene", sorted(_SCENES))
def test_tile_shows_only_when_a_visible_row_exists(scene):
    rows, _target, tile = _SCENES[scene]
    assert (_TILE in _tile_labels(_anfrage_tenant(*rows))) is tile


def test_tile_and_target_stay_off_when_the_module_is_off():
    off = _tenant(jobs=False)
    assert _TILE not in _tile_labels(off)


# ───────────── гейт модуля jobs (Л10) ─────────────


def test_module_off_block_is_not_offered():
    off, on = _tenant(jobs=False), _tenant()
    for code in ("contact", "text"):
        assert KEY not in dict(site_schema.add_options(code, tenant=off)), code
        assert KEY in dict(site_schema.add_options(code, tenant=on)), code
    assert KEY not in {
        k for g in site_schema.add_groups("contact", tenant=off) for k, _lab in g["options"]
    }


def _saved_keys(tenant) -> list:
    from apps.tenants.models import Tenant

    cfg = siteconfig.normalize(Tenant.objects.get(pk=tenant.pk).site_config)
    return [b.get("key") for rows in (cfg.get("page_blocks") or {}).values() for b in rows]


_TPL = {"block_templates": {"tr1": {"key": KEY, "label": "R", "data": {}}}}


def _saved(jobs):
    return TenantFactory(disabled_modules=[] if jobs else ["jobs"], site_config=dict(_TPL))


@pytest.mark.parametrize("block_type", [KEY, "tpl:tr1"])
def test_module_off_add_through_the_aufbau_screen_is_refused(block_type):
    """Ревью 21c2 (HIGH): поддельный POST «+ Block» мимо меню — писатель черновика сам
    проверяет модуль бизнеса (тип блока и шаблон с ним)."""
    from apps.core.tests.test_fb27_r2_draft import Browser

    b = Browser(_saved(jobs=False))
    b.post(seite="contact", op="add", type=block_type)
    b.post(seite="contact", op="save")
    assert KEY not in _saved_keys(b.tenant)


@pytest.mark.parametrize("block_type", [KEY, "tpl:tr1"])
def test_module_on_add_through_the_aufbau_screen_adds(block_type):
    from apps.core.tests.test_fb27_r2_draft import Browser

    b = Browser(_saved(jobs=True))
    b.post(seite="contact", op="add", type=block_type)
    b.post(seite="contact", op="save")
    assert _saved_keys(b.tenant).count(KEY) == 1


@pytest.mark.parametrize(("jobs", "offered"), [(True, True), (False, False)])
def test_aufbau_screen_menu_offers_the_block_by_the_module(jobs, offered):
    """Ревью 21c2 (MEDIUM): меню «+ Block» на экране «Seitenaufbau» — по бизнесу: кнопка
    `type=rueckruf` есть при включённом модуле заявок и нет при выключенном (рендер)."""
    from apps.core.tests.test_fb27_r2_draft import Browser

    html = Browser(_saved(jobs=jobs)).get("?seite=contact")
    buttons = re.findall(r'<button\b[^>]*name="type"[^>]*value="rueckruf"', html)
    assert bool(buttons) is offered


@pytest.mark.parametrize("block_type", [KEY, "tpl:tr1"])
def test_module_off_apply_is_refused(block_type):
    """Немедленная правка (`site_schema.apply`) — тот же гейт модуля."""
    tenant = _saved(jobs=False)
    with pytest.raises(site_schema.SchemaError):
        site_schema.apply(tenant, "contact", "add", block_type=block_type)
    assert KEY not in _saved_keys(tenant)


def test_module_on_apply_adds():
    tenant = _saved(jobs=True)
    site_schema.apply(tenant, "contact", "add", block_type=KEY)
    assert _saved_keys(tenant).count(KEY) == 1


def test_module_off_add_is_refused_and_module_on_adds():
    """Прямой вызов писателя списка (дополнительно к боевым путям выше)."""
    items: list = []
    with pytest.raises(site_schema.SchemaError):
        site_schema.mutate(items, "contact", "add", block_type=KEY, tenant=_tenant(jobs=False))
    assert items == []
    ref = site_schema.mutate(items, "contact", "add", block_type=KEY, tenant=_tenant())
    assert [it["key"] for it in items] == [KEY] and items[0]["id"] == ref


def test_module_off_block_is_not_drawn_and_sets_no_csrf_token():
    html = _render_block(_tenant(jobs=False), _block())
    assert html.strip() == ""
    html = _render_block(_tenant(), _block())
    assert "data-callback" in html and 'id="rueckruf-r1"' in html
    assert "csrfmiddlewaretoken" in html


def test_module_off_keeps_the_stored_block():
    """Выключенный модуль блок не стирает: модуль включат снова — блок на месте."""
    norm = siteconfig.normalize({"page_blocks": {"message": [_block("m1")]}})
    assert [b["key"] for b in norm["page_blocks"]["message"]] == [KEY]


# ───────────── старые конфиги «Anfrage» (ревью №4) ─────────────


def test_old_config_without_the_row_gets_the_default_row():
    """Строки «Rückruf» нет (ни показанной, ни скрытой) — блок стоит умолчанием, в хвосте."""
    for config in ({}, {"page_blocks": {}}, {"page_blocks": {"anfrage": []}}):
        rows = siteconfig.page_rows(siteconfig.normalize(config), "anfrage")
        assert [(r["key"], r["id"], r["enabled"]) for r in rows] == [
            (KEY, siteconfig.RUECKRUF_DEFAULT_ID, True)
        ]
    text = {"key": "text", "id": "t1", "enabled": True, "data": {"title": "Vorab"}}
    rows = siteconfig.page_rows(
        siteconfig.normalize({"page_blocks": {"anfrage": [text]}}), "anfrage"
    )
    assert [r["id"] for r in rows] == ["t1", siteconfig.RUECKRUF_DEFAULT_ID]


def test_default_row_is_stable_and_stores_nothing():
    """Умолчание — с постоянным id и без текста: черновик «Seitenaufbau» сам не «меняется»,
    а normalize ключ в конфиг не дописывает (переноса данных нет)."""
    norm = siteconfig.normalize({})
    assert "anfrage" not in (norm.get("page_blocks") or {})
    one, two = siteconfig.page_rows(norm, "anfrage"), siteconfig.page_rows(norm, "anfrage")
    assert one == two and one[0] is not two[0]
    assert one[0]["data"] == {}
    assert one == [siteconfig._clean_cblock(dict(r)) for r in one]  # уже в хранимой форме


@pytest.mark.parametrize("enabled", [True, False])
def test_saved_row_wins_over_the_default(enabled):
    """Строка сохранена (в том числе скрытая владельцем) — умолчания нет."""
    saved = [_block("mine", enabled=enabled)]
    rows = siteconfig.page_rows(
        siteconfig.normalize({"page_blocks": {"anfrage": saved}}), "anfrage"
    )
    assert [(r["id"], r["enabled"]) for r in rows] == [("mine", enabled)]


@pytest.mark.parametrize("host", ["message", "info", "catalog", "confirmation"])
def test_other_hosts_get_no_default_row(host):
    assert not [r for r in siteconfig.page_rows(siteconfig.normalize({}), host) if r["key"] == KEY]


def test_broken_rows_of_one_page_do_not_break_the_default():
    """Битые данные одной записи: мусор в строках «Anfrage» — умолчание всё равно стоит."""
    raw = {"page_blocks": {"anfrage": [None, "x", {"key": KEY}, {"id": "noкey"}, 7]}}
    rows = siteconfig.page_rows(siteconfig.normalize(raw), "anfrage")
    assert [r["key"] for r in rows].count(KEY) == 1


def test_deleting_the_last_row_on_anfrage_hides_it():
    """Сброс владельцем: удалённая строка вернулась бы умолчанием — «удалить» на «Anfrage»
    прячет последнюю строку «Rückruf» (скрытая строка хранится, умолчания нет)."""
    items = siteconfig.page_rows(siteconfig.normalize({}), "anfrage")
    ref = items[0]["id"]
    site_schema.mutate(items, "anfrage", "delete", ref)
    assert [(it["key"], it["enabled"]) for it in items] == [(KEY, False)]
    norm = siteconfig.normalize({"page_blocks": {"anfrage": items}})
    rows = siteconfig.page_rows(norm, "anfrage")
    assert [(r["id"], r["enabled"]) for r in rows] == [(ref, False)]


def test_deleting_one_of_two_rows_on_anfrage_and_any_row_elsewhere_removes_it():
    items = [_block("a"), _block("b")]
    site_schema.mutate(items, "anfrage", "delete", "a")
    assert [it["id"] for it in items] == ["b"]
    items = [_block("k")]
    site_schema.mutate(items, "contact", "delete", "k")
    assert items == []


def test_anfrage_page_draws_the_default_block_once_with_the_old_anchor():
    """«Как сегодня»: якорь `#rueckruf` и id полей прежние; блок — после формы, один."""
    html = _render_host(_tenant(), "anfrage", "/anfrage/")
    assert html.count("data-callback") == 1 and html.count('id="rueckruf"') == 1
    assert 'id="id_rc_name"' in html and 'name="next" value="/anfrage/"' in html
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids))


def test_anfrage_page_with_a_hidden_row_draws_no_form():
    tenant = _tenant(site_config={"page_blocks": {"anfrage": [_block("mine", enabled=False)]}})
    assert "data-callback" not in _render_host(tenant, "anfrage", "/anfrage/")


def test_anfrage_template_has_no_hard_wired_block():
    """Форма — строка страницы, а не вставка шаблона: иначе владелец её не скроет."""
    src = (TEMPLATES / "anfrage.html").read_text(encoding="utf-8")
    assert "_block_rueckruf.html" not in src and "storefront-rueckruf" not in src
    assert '{% page_blocks "anfrage"' in src


# ───────────── «Kontakt»: блок без «Felder» (Л31) ─────────────


def test_contact_page_draws_the_block_and_returns_to_it():
    tenant = _tenant(site_config={"page_blocks": {"message": [_block("k1")]}})
    html = _render_host(tenant, "message", "/kontakt/")
    assert html.count("data-callback") == 1 and 'id="rueckruf-k1"' in html
    assert 'name="next" value="/kontakt/"' in html and 'name="block" value="k1"' in html


def test_two_blocks_on_one_page_share_no_id():
    tenant = _tenant(site_config={"page_blocks": {"message": [_block("k1"), _block("k2")]}})
    html = _render_host(tenant, "message", "/kontakt/")
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert html.count("data-callback") == 2 and len(ids) == len(set(ids))


def test_block_has_no_felder_tab():
    """Л31: вкладка «Felder» — только у строки формы «Anfrage» и корзины; у блока «Rückruf»
    (на «Kontakt» и где угодно) полей для настройки нет."""
    assert site_schema.form_of("message") == ""
    tenant = TenantFactory(disabled_modules=[])
    config = siteconfig.normalize({"page_blocks": {"message": [_block("k1")]}})
    row = next(
        b for b in site_schema.blocks_for(config, "contact", tenant=tenant) if b["key"] == KEY
    )
    assert row["cblock"] and row["label"] == "Rückruf"
    felder = {part for part, tab in block_window.PART_TAB.items() if tab == "felder"}
    assert not felder & set(block_window.parts(row, {}))
    assert not row.get("fields")


# ───────────── черновик «Anfrage», открытый до выката (ревью 21c2, MEDIUM) ─────────────


def _old_anfrage_draft():
    """Черновик «Anfrage», начатый до 21c2: в его строках и в отпечатке строки «Rückruf» нет
    (умолчание `page_rows` появилось после открытия)."""
    from apps.core import aufbau_draft
    from apps.core.tests.test_fb27_r2_draft import Browser

    b = Browser(_saved(jobs=True))
    _pt, host, home = site_schema.resolve(b.tenant, "anfrage")
    assert host == siteconfig.RUECKRUF_HOST
    config = siteconfig.normalize(b.tenant.site_config)
    saved = aufbau_draft._saved_state(config, home, host)
    old = {**saved, "items": [it for it in saved["items"] if it.get("key") != KEY]}
    assert len(old["items"]) == len(saved["items"]) - 1
    req = b._request("get")
    draft = {**old, "base": aufbau_draft._fingerprint(old), "home": home, "host": host}
    aufbau_draft._put(req, "anfrage", draft)
    return b, req, config


def test_draft_opened_before_the_default_row_is_clean():
    from apps.core import aufbau_draft

    _b, req, config = _old_anfrage_draft()
    state = aufbau_draft.info(req, config, "anfrage")
    assert state["conflict"] is False and state["count"] == 0


def test_draft_opened_before_the_default_row_saves_without_conflict():
    b, _req, _config = _old_anfrage_draft()
    b.post(seite="anfrage", op="add", type="text")
    _resp, msgs = b.post(seite="anfrage", op="save")
    assert any("Gespeichert" in m for m in msgs), msgs
    from apps.tenants.models import Tenant

    cfg = siteconfig.normalize(Tenant.objects.get(pk=b.tenant.pk).site_config)
    rows = siteconfig.page_rows(cfg, "anfrage")
    assert [r["key"] for r in rows].count(KEY) == 1 and "text" in [r["key"] for r in rows]


def test_row_hidden_elsewhere_is_still_a_conflict_for_the_old_draft():
    """Снимается только неизменённое умолчание: строку скрыли в другом месте — конфликт."""
    from apps.core import aufbau_draft

    _b, req, config = _old_anfrage_draft()
    hidden = {**siteconfig.rueckruf_default_row(), "enabled": False}
    config = siteconfig.normalize({**config, "page_blocks": {"anfrage": [hidden]}})
    assert aufbau_draft.info(req, config, "anfrage")["conflict"] is True


# ───────────── итог без своей строки: не теряется (ревью 21c2, MEDIUM-1) ─────────────

_HIDDEN = ({"key": KEY, "id": "r7", "enabled": False},)
_SECRET_NAME = "Zora Geheimname"
_SECRET_PHONE = "0171 5550199"
_lost = pytest.mark.xfail(strict=True, reason="21c2 MEDIUM-1: итог без строки теряется")


def _post_bad_next(data, caplog):
    from apps.jobs import public_views
    from apps.jobs.tests.test_fb33_s21c1_rueckruf import _req

    request = _req(
        data={**data, "next": "https://evil.example/x"}, tenant=_anfrage_tenant(*_HIDDEN)
    )
    with caplog.at_level("INFO"):
        response = public_views.rueckruf(request)
    return request, response


def _shown(request) -> list[str]:
    return [str(m) for m in request._messages]


@_lost
def test_ok_without_a_visible_row_is_shown_as_a_message(caplog):
    request, response = _post_bad_next({"name": _SECRET_NAME, "phone": _SECRET_PHONE}, caplog)
    assert response["Location"] == "/anfrage/"
    assert "Thank you! We'll call you back shortly." in _shown(request)
    assert not response.cookies.get("sa_rueckruf")


@_lost
def test_invalid_without_a_visible_row_shows_the_error_and_sets_no_dead_cookie(caplog):
    request, response = _post_bad_next({"name": _SECRET_NAME, "phone": ""}, caplog)
    assert response["Location"] == "/anfrage/"
    assert len(_shown(request)) == 1
    assert not response.cookies.get("sa_rueckruf")


@_lost
def test_outcome_without_a_visible_row_is_logged_without_personal_data(caplog):
    _post_bad_next({"name": _SECRET_NAME, "phone": ""}, caplog)
    assert "invalid" in caplog.text
    assert _SECRET_NAME not in caplog.text and _SECRET_PHONE not in caplog.text
