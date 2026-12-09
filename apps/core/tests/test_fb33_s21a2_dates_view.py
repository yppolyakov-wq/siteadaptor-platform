"""FB-33 стопка 21, срез 21a2 — вид раздела «Weitere Termine» в окне блока и в своей структуре.

План — `docs/fb33-stack21-plan-2026-12-07.md` §5 (21a2, ответы 22 и 23), разведка
`docs/fb33-stack21-recon-21-2-2026-12-07.md` (Task A). Замки: поле «Darstellung» строки «на
месте» `more_dates` — на «Wie anordnen»; общий вид едет в строке черновика и ложится в
`event_detail.dates_view` (в `page_blocks` не попадает); правило «на месте — только тумблер»
— одно, с единственным исключением; своя структура события хранит НЕОБЯЗАТЕЛЬНЫЙ ключ
`sections.dates_view` (старая копия без ключа валидна и следует общему виду; «Zeilen» —
явным значением; тур ключ не принимает; мусор при чтении отбрасывается); черновик, начатый
до среза, вид не меняет; предпросмотр черновика несёт выбор; обходчики (`_canon`, `_narrows`)
ключ сохраняют; без права — отказ; подписи — из `.po`.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.db import connection
from django.utils import timezone, translation

from apps.core import aufbau_draft, block_window, detail_parts, site_schema
from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    event,
    full_rights,
    make_tenant,
    set_config,
    stored,
    text_block,
)
from apps.core.tests.test_fb33_m6c2_draft import Owner, _code
from apps.events import listing
from apps.tenants import siteconfig
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db


PAGE = "event"  # код общей страницы событий и туров (хост `event_detail`)
ROW = "more_dates"
FIELD = "dates_view"


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture(autouse=True)
def _german():
    with translation.override("de"):
        yield


@pytest.fixture
def site():
    before = getattr(connection, "tenant", None)
    tenant = make_tenant("online_shop")
    Tenant.objects.filter(pk=tenant.pk).update(disabled_modules=[])
    tenant.disabled_modules = []
    yield tenant
    connection.tenant = before


def _config(site) -> dict:
    return Tenant.objects.values_list("site_config", flat=True).get(pk=site.pk) or {}


def _saved_view(site) -> str:
    return listing.dates_view(siteconfig.normalize(_config(site)))


def _tour():
    from apps.events.models import Tour

    return Tour.objects.create(title="Rheinsteig", slug="rheinsteig", is_published=True)


def _row(items, key=ROW):
    return next(r for r in items if r.get("key") == key and not r.get("id"))


def _selected(site, code, ref=ROW, config=None):
    config = siteconfig.normalize(_config(site) if config is None else config)
    rows = site_schema.blocks_for(config, code, tenant=site)
    row = next(r for r in rows if r["ref"] == ref)
    site_schema.fill_options(row, site_schema.host_for(code))
    return row


def _own_event(site, user, **sections):
    """Событие со СВОЕЙ структурой (копия общей; `sections` — поверх её разделов)."""
    obj = event()
    r = os_.ref("event", obj)
    body = os_.candidate(_config(site), r, obj)
    body["sections"].update(sections)
    os_.write(r, body, user=user, base=os_.fingerprint(stored(obj)), tenant=site)
    obj.refresh_from_db()
    return obj, r


def _page_view(site, obj, draft=None) -> str:
    """Вид, которым витрина нарисует «Weitere Termine» этого события."""
    config = siteconfig.normalize(_config(site))
    own = os_.page(config, "event", obj, draft=draft)
    return listing.dates_view(detail_parts.page_config(config, own))


# ───────────── окно: поле на «Wie anordnen» ─────────────


def test_more_dates_row_has_view_field_on_wie_tab(site):
    row = _selected(site, PAGE)
    assert [f["name"] for f in row["fields"]] == [FIELD]
    field = row["fields"][0]
    assert field["kind"] == "select" and field["label"] == "Darstellung"
    assert [label for _v, label in field["options"]] == ["Zeilen", "Kacheln", "Kalender"]
    assert field["value"] == field["options"][0][0], "без ключа — «Zeilen»"
    assert block_window.fields_tab(row["fields"]) == "wie"
    assert block_window.FIELD_TAB[FIELD] == "wie"


def test_view_field_shows_the_saved_view(site):
    set_config(site, event_detail={"dates_view": "kalender"})
    field = _selected(site, PAGE)["fields"][0]
    assert dict(field["options"])[field["value"]] == "Kalender"


def test_other_in_place_rows_have_no_view_field(site):
    for ref in ("groups", "private_tour"):
        assert not _selected(site, PAGE, ref)["fields"], ref


def test_view_labels_come_from_the_catalog(site):
    """Перевод окна: подписи — уже существующие msgid (пара без msgctxt), в `.po` всех языков."""
    import polib

    with translation.override(None):
        field = _selected(site, PAGE)["fields"][0]
        msgids = {str(field["label"]), *(str(label) for _v, label in field["options"])}
    assert msgids == {"Darstellung", "Zeilen", "Kacheln", "Kalender"}
    for lang in ("en", "tr", "ru", "uk"):
        po = polib.pofile(str(Path(dj_settings.BASE_DIR) / f"locale/{lang}/LC_MESSAGES/django.po"))
        for msgid in msgids:
            entry = po.find(msgid, msgctxt=False)
            assert entry is not None and entry.msgstr and not entry.fuzzy, (lang, msgid)


# ───────────── общий вид: строка черновика → `event_detail` ─────────────


def test_shared_view_travels_in_the_draft_row_and_is_saved(site, monkeypatch):
    o = Owner(site, full_rights(monkeypatch))
    o.op(PAGE, "update", ref=ROW, fields={FIELD: "kacheln"})
    draft = aufbau_draft.get(o.req(), PAGE)
    assert _saved_view(site) == "", "до «Speichern» сайт не меняется"
    shown = aufbau_draft.overlay(siteconfig.normalize(_config(site)), draft)
    assert listing.dates_view(shown) == "kacheln", "предпросмотр черновика — выбранный вид"
    assert o.commit(PAGE)[0]
    assert _saved_view(site) == "kacheln"
    rows = (_config(site).get("page_blocks") or {}).get("event_detail") or []
    assert not any(FIELD in r or r.get("key") == ROW for r in rows), "строка «на месте» не хранится"
    # обратно на «Zeilen» — ключ снят (presence-minimal)
    o.op(PAGE, "update", ref=ROW, fields={FIELD: "zeilen"})
    assert o.commit(PAGE)[0]
    assert _saved_view(site) == ""
    assert FIELD not in (_config(site).get("event_detail") or {})


def test_picking_the_saved_view_is_not_an_edit(site, monkeypatch):
    set_config(site, event_detail={"dates_view": "kalender"})
    o = Owner(site, full_rights(monkeypatch))
    o.op(PAGE, "update", ref=ROW, fields={FIELD: "kacheln"})
    o.op(PAGE, "update", ref=ROW, fields={FIELD: "kalender"})
    assert aufbau_draft.get(o.req(), PAGE) is None, "вернулись к сохранённому — черновика нет"


def test_in_place_rule_has_one_exception(site, monkeypatch):
    """«На месте — только тумблер»: кроме поля вида `more_dates`, всё по-прежнему `fixed`."""
    o = Owner(site, full_rights(monkeypatch))
    refused = [
        ("update", ROW, {"fields": {"style": "grid"}}),
        ("update", ROW, {"fields": {FIELD: "kacheln", "style": "grid"}}),
        ("update", ROW, {"fields": {}}),
        ("update", "groups", {"fields": {FIELD: "kacheln"}}),
        ("update", "private_tour", {"fields": {FIELD: "kacheln"}}),
        ("up", ROW, {}),
        ("width", ROW, {"value": "w12"}),
        ("delete", ROW, {}),
    ]
    for op_name, ref, kw in refused:
        with pytest.raises(site_schema.SchemaError, match="fixed"):
            o.op(PAGE, op_name, ref=ref, **kw)
    with pytest.raises(site_schema.SchemaError, match="fields"):
        o.op(PAGE, "update", ref=ROW, fields={FIELD: "boom"})
    assert aufbau_draft.get(o.req(), PAGE) is None
    o.op(PAGE, "update", ref=ROW, fields={FIELD: "kalender"})  # исключение
    o.op(PAGE, "toggle", ref=ROW)  # тумблер — как был
    draft = aufbau_draft.get(o.req(), PAGE)
    assert _row(draft["items"])["enabled"] is False
    assert listing.dates_view(aufbau_draft.overlay({}, draft)) == "kalender"


def test_draft_started_before_the_slice_keeps_the_view(site, monkeypatch):
    """Черновик, начатый до среза: в строке `more_dates` поля нет — прежний вид цел, а сам
    черновик не выглядит конфликтом (отпечаток сохранённого — в форме черновика)."""
    set_config(site, event_detail={"dates_view": "kalender"})
    o = Owner(site, full_rights(monkeypatch))
    o.op(PAGE, "toggle", ref="groups")
    drafts = o.session[aufbau_draft.SESSION_KEY]
    _row(drafts[PAGE]["items"]).pop(FIELD, None)  # так выглядела строка до среза
    saved = aufbau_draft._saved_state(siteconfig.normalize(_config(site)), False, "event_detail")
    _row(saved["items"]).pop(FIELD, None)
    drafts[PAGE]["base"] = aufbau_draft._fingerprint(saved)  # и отпечаток — без поля
    o.session[aufbau_draft.SESSION_KEY] = drafts
    o.session.save()
    draft = aufbau_draft.get(o.req(), PAGE)
    assert draft is not None and FIELD not in _row(draft["items"])
    shown = aufbau_draft.overlay(siteconfig.normalize(_config(site)), draft)
    assert listing.dates_view(shown) == "kalender"
    ok, _notes = o.commit(PAGE)
    assert ok, "не конфликт"
    assert _saved_view(site) == "kalender"
    assert "groups" in siteconfig.normalize(_config(site))["event_detail"]["hidden"]


def test_lift_drops_a_garbage_view(site):
    config = siteconfig.normalize({"event_detail": {"dates_view": "kacheln"}})
    items = site_schema.load_items(config, False, "event_detail")
    _row(items)[FIELD] = "boom"
    rows = detail_parts.lift(config, "event_detail", items)
    assert listing.dates_view(config) == "kacheln", "мусор отброшен — прежний вид"
    assert not any(FIELD in r for r in rows)
    _row(items)[FIELD] = ["kalender"]
    detail_parts.lift(config, "event_detail", items)
    assert listing.dates_view(config) == "kacheln"


# ───────────── своя структура: необязательный ключ раздела ─────────────


def test_old_copy_without_the_key_is_valid_and_follows_shared(site, monkeypatch):
    user = full_rights(monkeypatch)
    obj, r = _own_event(site, user)
    assert FIELD not in stored(obj)["sections"]
    assert set(stored(obj)["sections"]) == set(os_.SECTION_KEYS), "формат v1 не меняется"
    os_.validate(r, {k: v for k, v in stored(obj).items() if k != "v"}, tenant=site)
    assert _page_view(site, obj) == ""
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj.refresh_from_db()
    assert os_.state_of(obj) == os_.STATE_OWN
    assert _page_view(site, obj) == "kacheln", "без ключа — общий вид сайта"


def test_own_copy_stores_an_explicit_view_including_rows(site, monkeypatch):
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    for value, want in (("zeilen", ""), ("kalender", "kalender"), ("kacheln", "kacheln")):
        obj, _r = _own_event(site, user, dates_view=value)
        assert stored(obj)["sections"][FIELD] == value
        assert os_.state_of(obj) == os_.STATE_OWN
        assert _page_view(site, obj) == want, value
    set_config(site)  # общий вид сняли — явный выбор копии остаётся
    assert _page_view(site, obj) == "kacheln"


def test_tour_copy_refuses_the_key(site, monkeypatch):
    """Тур делит хост `event_detail`, но раздела «Weitere Termine» у него нет."""
    user = full_rights(monkeypatch)
    tour = _tour()
    r = os_.ref("tour", tour)
    body = os_.candidate(_config(site), r, tour)
    os_.validate(r, copy.deepcopy(body), tenant=site)
    body["sections"][FIELD] = "kacheln"
    with pytest.raises(site_schema.SchemaError, match="sections"):
        os_.validate(r, body, tenant=site)
    with pytest.raises(site_schema.SchemaError, match="sections"):
        os_.write(r, body, user=user, base=os_.fingerprint(stored(tour)), tenant=site)
    # и строки с полем у тура нет: общий вид событий в его копию не попадает
    set_config(site, event_detail={"dates_view": "kacheln"})
    assert FIELD not in os_.candidate(_config(site), r, tour)["sections"]
    code = _code("tour", tour)
    config = siteconfig.normalize(_config(site))
    assert ROW not in [b["ref"] for b in site_schema.blocks_for(config, code, tenant=site)]


def test_writer_refuses_a_garbage_view(site, monkeypatch):
    user = full_rights(monkeypatch)
    obj = event()
    r = os_.ref("event", obj)
    for junk in ("boom", "", None, 1, ["kacheln"], {"v": "kacheln"}):
        body = os_.candidate(_config(site), r, obj)
        body["sections"][FIELD] = junk
        with pytest.raises(site_schema.SchemaError, match="sections"):
            os_.write(r, body, user=user, base=os_.fingerprint(stored(obj)), tenant=site)
    body = os_.candidate(_config(site), r, obj)
    body["sections"]["views"] = "kacheln"  # другой лишний ключ — по-прежнему отказ
    with pytest.raises(site_schema.SchemaError, match="sections"):
        os_.validate(r, body, tenant=site)


def test_broken_view_of_one_record_is_dropped_on_read(site, monkeypatch):
    """Битые данные одной записи: мусор в ключе не делает копию «битой» — вид общий, остальное
    (скрытые разделы копии) читается; соседняя запись не задета."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, hidden=["groups"])
    other, _r2 = _own_event(site, user, dates_view="kalender")
    value = stored(obj)
    value["sections"][FIELD] = "boom"
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=value)
    obj.refresh_from_db()
    config = siteconfig.normalize(_config(site))
    own = os_.page(config, "event", obj)
    assert own.state == os_.STATE_OWN and "groups" in own.hidden
    assert _page_view(site, obj) == "kacheln"
    assert _page_view(site, other) == "kalender"
    # следующая запись владельца ключ не возвращает
    assert FIELD not in os_.candidate(_config(site), os_.ref("event", obj), obj)["sections"]


def test_own_draft_carries_the_view_into_copy_and_preview(site, monkeypatch):
    user = full_rights(monkeypatch)
    obj = event()
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: "kalender"})
    draft = o.own(code)
    assert draft["copy"]["sections"][FIELD] == "kalender"
    assert stored(obj) == {"v": 1} and _page_view(site, obj) == ""
    preview = {"code": code, "copy": draft["copy"], "reset": False}
    assert _page_view(site, obj, draft=preview) == "kalender", "предпросмотр черновика"
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "kalender"
    obj.refresh_from_db()
    assert _page_view(site, obj) == "kalender"
    assert _saved_view(site) == "", "общий вид не тронут"
    # окно показывает выбор копии; «Zeilen» — явным значением
    field = _selected(site, code)["fields"][0]
    assert dict(field["options"])[field["value"]] == "Kalender"
    o.op(code, "update", ref=ROW, fields={FIELD: "zeilen"})
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "zeilen"


def test_own_window_follows_the_site_until_a_view_is_chosen(site, monkeypatch):
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj = event()
    code = _code("event", obj)
    field = _selected(site, code)["fields"][0]
    # 21a3 (ответ владельца 32): без ключа у объекта выбран пункт «wie die Website»
    assert dict(field["options"])[field["value"]] == "wie die Website"
    o = Owner(site, user)
    # 21a3 (ответ владельца 23): явный выбор хранится — и равный общему виду закрепляет ключ
    o.op(code, "update", ref=ROW, fields={FIELD: "kacheln"})
    assert o.own(code)["copy"]["sections"][FIELD] == "kacheln"
    assert stored(obj) == {"v": 1}
    with pytest.raises(site_schema.SchemaError, match="fields"):
        o.op(code, "update", ref=ROW, fields={FIELD: "boom"})
    o.op(code, "update", ref=ROW, fields={FIELD: "zeilen"})  # отличие от общего — копия
    assert o.own(code)["copy"]["sections"][FIELD] == "zeilen"


def test_own_draft_started_before_the_slice_keeps_the_copy_view(site, monkeypatch):
    user = full_rights(monkeypatch)
    obj, _r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="groups")
    drafts = o.session[aufbau_draft.OWN_KEY]
    _row(drafts[code]["items"]).pop(FIELD, None)  # строка без поля, как до среза
    o.session[aufbau_draft.OWN_KEY] = drafts
    o.session.save()
    o.op(code, "toggle", ref=ROW)
    assert o.own(code)["copy"]["sections"][FIELD] == "kalender"
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "kalender"


def test_reset_and_unlink_drop_the_view(site, monkeypatch):
    """Сброс владельцем: страница снова наследует — ключа нет, вид общий; повторная привязка
    (новая копия) начинается без ключа."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "reset")
    assert o.commit(code)[0]
    obj.refresh_from_db()
    assert stored(obj) == {"v": 1} and _page_view(site, obj) == "kacheln"
    assert FIELD not in os_.candidate(_config(site), r, obj)["sections"]
    o.op(code, "toggle", ref="groups")
    assert FIELD not in o.own(code)["copy"]["sections"]


def test_system_patch_and_canon_keep_the_view(site, monkeypatch):
    """Обходчики (`patch_system`: `_canon` + `_narrows`) ключ сохраняют; смена вида обходчиком
    — не сужение (отказ)."""
    user = full_rights(monkeypatch)
    obj, r = _own_event(site, user, dates_view="kalender")
    value = stored(obj)
    canon = os_._canon(r, value, _config(site))
    assert canon["sections"][FIELD] == "kalender"
    assert os_.materialize("event", copy.deepcopy(value))["sections"][FIELD] == "kalender"
    assert os_.patch_system([r], lambda c: c, caller="site_search").skipped == 0
    assert stored(obj)["sections"][FIELD] == "kalender"

    def switch(c):
        c["sections"][FIELD] = "kacheln"
        return c

    def drop(c):
        c["sections"].pop(FIELD)
        return c

    for transform in (switch, drop):
        try:
            done = os_.patch_system([r], transform, caller="site_search").done
        except site_schema.SchemaError:
            done = 0
        assert done == 0, transform.__name__
        assert stored(obj)["sections"][FIELD] == "kalender", transform.__name__


def test_copy_differences_name_the_view(site, monkeypatch):
    user = full_rights(monkeypatch)
    obj, r = _own_event(site, user, dates_view="kacheln")
    texts = " ".join(str(d["text"]) for d in os_.losses(_config(site), r, obj, stored(obj)))
    assert "„Weitere Termine“ als Kacheln" in texts
    same, r2 = _own_event(site, user, dates_view="zeilen")  # как общий — не отличие
    texts = " ".join(str(d["text"]) for d in os_.losses(_config(site), r2, same, stored(same)))
    assert "Weitere Termine" not in texts


# ───────────── права и состояния объекта ─────────────


def test_view_edit_without_rights_is_refused(site, monkeypatch):
    full_rights(monkeypatch)
    obj = event()
    code = _code("event", obj)
    monkeypatch.undo()
    for user in (None, object()):
        o = Owner(site, user)
        with pytest.raises(site_schema.SchemaError, match="rights"):
            o.op(code, "update", ref=ROW, fields={FIELD: "kalender"})
        assert o.own(code) is None
    assert stored(obj) == {"v": 1}


def test_unpublished_event_takes_the_view_too(site, monkeypatch):
    """Неопубликованное событие: выбор сохраняется так же (витрина его покажет после выхода)."""
    from apps.events.models import Event

    user = full_rights(monkeypatch)
    obj = Event.objects.create(
        title={"de": "Entwurf"}, starts_at=timezone.now(), status=Event.STATUS_DRAFT
    )
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: "kacheln"})
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "kacheln"
    # повторный запуск той же правки — не правка
    o.op(code, "update", ref=ROW, fields={FIELD: "kacheln"})
    assert not (o.own(code) or {}).get("copy")


# ───────────── окно блока: разметка ─────────────


def _window(site, query):
    from apps.core.tests.test_fb27_r2_draft import Browser
    from apps.core.tests.test_fb33_m3_window_before import _capture, _panel

    html, _view, selected = _capture(Browser(site), query)
    return _panel(html), selected


def test_window_renders_the_view_select_on_wie(site):
    set_config(site, event_detail={"dates_view": "kalender"})
    panel, selected = _window(site, f"?seite={PAGE}&block={ROW}&tab=wie")
    assert selected["key"] == ROW and "fields" in block_window.parts(selected, {})
    assert 'name="f_dates_view"' in panel and 'for="schema-f-dates_view"' in panel
    assert '<option value="kalender" selected>Kalender</option>' in panel
    assert '<option value="zeilen">Zeilen</option>' in panel
    assert '<option value="kacheln">Kacheln</option>' in panel
    assert "Darstellung" in panel
    # у соседних строк «на месте» формы полей нет
    panel, selected = _window(site, f"?seite={PAGE}&block=groups")
    assert "fields" not in block_window.parts(selected, {}) and 'name="f_dates_view"' not in panel


def test_window_in_russian_uses_catalog_labels(site):
    Tenant.objects.filter(pk=site.pk).update(enabled_locales=["de", "ru"])
    with translation.override("ru"):
        panel, _selected = _window(site, f"?seite={PAGE}&block={ROW}&tab=wie")
    for german in (">Zeilen<", ">Kacheln<", ">Kalender<"):
        assert german not in panel, german
    assert ">Плитки<" in panel and ">Календарь<" in panel and ">Строки<" in panel


# ───────────── ревью 21a2: туда-обратно, битый ключ у обходчика ─────────────


def test_round_trip_through_the_site_item_on_event_without_copy_leaves_nothing(site, monkeypatch):
    """Событие без своей копии, общий вид Kacheln: Zeilen → «wie die Website» — черновик пуст,
    Save ничего не пишет (событие не отвязано). 21a3 (ответ владельца 23): повторный выбор
    «Kacheln» (= общему) вид закрепляет, назад ведёт только пункт «wie die Website»."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj = event()
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: "zeilen"})
    assert o.own(code)["copy"]["sections"][FIELD] == "zeilen"
    o.op(code, "update", ref=ROW, fields={FIELD: ""})
    assert o.own(code) is None
    o.commit(code)
    assert o.own(code) is None
    assert stored(obj) == {"v": 1}
    assert os_.state_of(obj) != os_.STATE_OWN


def test_round_trip_on_own_copy_without_the_key_keeps_it_absent(site, monkeypatch):
    """Своя копия без ключа: туда и обратно через «wie die Website» (и рядом с другой правкой)
    — ключа в копии нет."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, hidden=["groups"])
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: "zeilen"})
    o.op(code, "update", ref=ROW, fields={FIELD: ""})
    assert o.own(code) is None
    o.op(code, "toggle", ref="groups")  # другая правка — копия есть
    o.op(code, "update", ref=ROW, fields={FIELD: "kalender"})
    o.op(code, "update", ref=ROW, fields={FIELD: ""})
    assert FIELD not in o.own(code)["copy"]["sections"]
    assert o.commit(code)[0]
    assert FIELD not in stored(obj)["sections"]
    assert "groups" not in stored(obj)["sections"]["hidden"]


def test_round_trip_keeps_an_explicit_key_of_the_saved_copy(site, monkeypatch):
    """Явный ключ, равный общему виду, остаётся, если он был в сохранённой копии."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, dates_view="kacheln")
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: "zeilen"})
    o.op(code, "update", ref=ROW, fields={FIELD: "kacheln"})
    assert o.own(code) is None
    o.op(code, "toggle", ref="groups")
    assert o.own(code)["copy"]["sections"][FIELD] == "kacheln"
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "kacheln"


def _raw_own(kind, obj, view, *blocks):
    """Своя копия мимо писателя (как её оставили бы старые данные) с ключом вида `view`."""
    r = os_.ref(kind, obj)
    value = os_.candidate(_config_of_current(), r, obj)
    value["rows"] = [*value["rows"], *blocks]
    value["sections"][FIELD] = view
    full = {"v": 1, **value}
    type(obj)._base_manager.filter(pk=obj.pk).update(structure=full)
    obj.structure = full
    return r


def _config_of_current():
    return getattr(connection.tenant, "site_config", None) or {}


def _drop_b(c):
    rows = [x for x in c["rows"] if x.get("id") != "b-1"]
    return None if len(rows) == len(c["rows"]) else {**c, "rows": rows}


@pytest.mark.parametrize("junk", ["boom", None, ["kacheln"]])
def test_patch_with_a_broken_view_does_not_roll_back_the_batch(site, junk):
    sick, well = event(), event()
    r_sick = _raw_own("event", sick, junk, text_block("b-1", "Weg"))
    r_well = _raw_own("event", well, "kalender", text_block("b-1", "Weg"))
    before = stored(sick)
    got = os_.patch_system([r_sick, r_well], _drop_b, caller="site_search")
    assert r_well in got.written
    assert not [x for x in stored(well)["rows"] if x.get("id") == "b-1"]
    assert stored(well)["sections"][FIELD] == "kalender"
    assert r_sick in got.written and stored(sick) != before, "битый ключ вычищен за проход"
    assert FIELD not in stored(sick)["sections"]


def test_patch_of_a_tour_copy_with_the_key_does_not_roll_back(site):
    tour, well = _tour(), event()
    r_tour = _raw_own("tour", tour, "kacheln", text_block("b-1", "Weg"))
    r_well = _raw_own("event", well, "kalender", text_block("b-1", "Weg"))
    before = stored(tour)
    got = os_.patch_system([r_tour, r_well], _drop_b, caller="site_search")
    assert r_well in got.written
    assert r_tour in got.written and stored(tour) != before
    assert FIELD not in stored(tour)["sections"]


def test_dropped_view_leaves_a_warning_with_the_address(site, caplog, monkeypatch):
    """Отброшенный при мягком чтении ключ вида — предупреждение в журнал с адресом копии (вид
    и ключ объекта), без значения; один раз на копию."""
    monkeypatch.setattr(os_, "_WARNED", set())
    obj = event()
    _raw_own("event", obj, "geheim-wert")
    config = siteconfig.normalize(_config(site))
    with caplog.at_level("WARNING", logger=os_.logger.name):
        own = os_.page(config, "event", obj)
        os_.page(config, "event", obj)
    assert own.state == os_.STATE_OWN and own.dates_view is None
    hits = [m for m in caplog.messages if FIELD in m]
    assert len(hits) == 1, caplog.messages
    assert str(obj.pk) in hits[0] and "event" in hits[0]
    assert "geheim-wert" not in " ".join(caplog.messages)


# ───────────── проверочный круг ревью 21a2: MEDIUM-1, LOW-1 ─────────────


@pytest.mark.parametrize("own", [False, True])
def test_chosen_view_survives_other_ops_after_the_shared_view_changed(site, monkeypatch, own):
    """Общий Kacheln → у события выбран Kalender → общий сохранили как Kalender в другом
    месте → тумблер в черновике события и Save: ключ `kalender` остаётся (снимает ключ только
    операция, которая сама меняет вид)."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj = _own_event(site, user)[0] if own else event()
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: "kalender"})
    assert o.own(code)["copy"]["sections"][FIELD] == "kalender"
    set_config(site, event_detail={"dates_view": "kalender"})
    o.op(code, "toggle", ref="groups")
    assert o.own(code)["copy"]["sections"][FIELD] == "kalender"
    assert _row(o.own(code)["items"])[FIELD] == "kalender"
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "kalender"


def test_reset_then_round_trip_leaves_no_copy(site, monkeypatch):
    """«Zurücksetzen» своей копии с ключом и туда-обратно вида — копии в черновике нет, после
    Save событие следует общей структуре."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "reset")
    o.op(code, "update", ref=ROW, fields={FIELD: "zeilen"})
    o.op(code, "update", ref=ROW, fields={FIELD: ""})
    draft = o.own(code)
    assert draft["reset"] is True and draft["copy"] is None
    assert o.commit(code)[0]
    obj.refresh_from_db()
    assert os_.state_of(obj) != os_.STATE_OWN


def test_patch_dropping_a_broken_view_logs_the_caller(site, caplog, monkeypatch):
    """Обходчик пишет битую копию без ключа вида — в журнал отдельное предупреждение «dropped
    on write» с `caller` и адресом, без значения и без дедупа предупреждений чтения."""
    monkeypatch.setattr(os_, "_WARNED", set())
    sick = event()
    r_sick = _raw_own("event", sick, "geheim-wert", text_block("b-1", "Weg"))
    os_.page(siteconfig.normalize(_config(site)), "event", sick)  # чтение уже предупредило
    with caplog.at_level("WARNING", logger=os_.logger.name):
        got = os_.patch_system([r_sick], _drop_b, caller="site_search")
    assert r_sick in got.written
    hits = [m for m in caplog.messages if "dropped on write" in m]
    assert len(hits) == 1, caplog.messages
    assert "site_search" in hits[0] and str(sick.pk) in hits[0] and FIELD in hits[0]
    assert "geheim-wert" not in " ".join(caplog.messages)


# ───────────── проверочный круг 2 ревью 21a2: HIGH-1 (Abbrechen окна) ─────────────


def _cancel_round(o, code, view="kalender"):
    token = aufbau_draft.new_token()
    o.op(code, "update", ref=ROW, fields={FIELD: view}, token=token)
    assert o.own(code)["copy"]["sections"][FIELD] == view
    assert aufbau_draft.cancel(o.req({}), o.tenant, code, ROW, token) == aufbau_draft.CANCEL_DONE


def test_cancel_of_the_view_on_event_without_copy_leaves_nothing(site, monkeypatch):
    """Событие без копии, общий Kacheln: окно → Kalender → «Abbrechen» — копии нет, Save
    событие не отвязывает."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj = event()
    code = _code("event", obj)
    o = Owner(site, user)
    _cancel_round(o, code)
    assert (o.own(code) or {}).get("copy") is None
    o.commit(code)
    obj.refresh_from_db()
    assert os_.state_of(obj) != os_.STATE_OWN


def test_cancel_of_the_view_on_own_copy_without_the_key_keeps_it_absent(site, monkeypatch):
    """Своя копия без ключа: окно → Kalender → «Abbrechen» — ключа в копии нет."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, hidden=["groups"])
    code = _code("event", obj)
    o = Owner(site, user)
    _cancel_round(o, code)
    assert FIELD not in ((o.own(code) or {}).get("copy") or {}).get("sections", {})
    o.op(code, "toggle", ref="groups")
    assert FIELD not in o.own(code)["copy"]["sections"]
    assert o.commit(code)[0]
    assert FIELD not in stored(obj)["sections"]


def test_cancel_of_the_view_restores_the_explicit_key(site, monkeypatch):
    """Своя копия с ключом `zeilen`: окно → Kalender → «Abbrechen» — ключ снова `zeilen`."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, dates_view="zeilen")
    code = _code("event", obj)
    o = Owner(site, user)
    _cancel_round(o, code)
    copy_ = (o.own(code) or {}).get("copy")
    assert copy_ is None or copy_["sections"][FIELD] == "zeilen"
    o.op(code, "toggle", ref="groups")
    assert o.own(code)["copy"]["sections"][FIELD] == "zeilen"
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "zeilen"
