"""FB-33 стопка 21, срез 21a3 — пункт «wie die Website» вида «Weitere Termine» у события.

План — `docs/fb33-stack21-plan-2026-12-07.md` §5 (21a3, ответ владельца 32). Замки: пункт
есть только в окне события (своя структура), на общей странице типа и у тура его нет;
подпись — существующий msgid; значение пункта пустое, выбор снимает `sections.dates_view`
копии (и явный ключ сохранённой копии) — объект снова следует общему виду сайта; без ключа
пункт показан выбранным; «Abbrechen» окна возвращает прежнее; черновик, начатый до среза;
общий вид, сменённый после выбора; формат v1 не меняется.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from django.conf import settings as dj_settings
from django.db import connection
from django.utils import timezone, translation

from apps.core import aufbau_draft, detail_parts, site_schema
from apps.core import object_structure as os_
from apps.core.tests.test_fb33_m6a2_support import (
    event,
    full_rights,
    make_tenant,
    set_config,
    stored,
)
from apps.core.tests.test_fb33_m6c2_draft import Owner, _code
from apps.core.tests.test_fb33_s21a2_dates_view import (
    FIELD,
    PAGE,
    ROW,
    _config,
    _own_event,
    _page_view,
    _row,
    _saved_view,
    _selected,
    _tour,
    _window,
)
from apps.tenants import siteconfig
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db

SITE = ""  # значение пункта «wie die Website»
LABEL = "wie die Website"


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


def _labels(field) -> list[str]:
    return [str(label) for _v, label in field["options"]]


def _shown(site, o, code) -> dict:
    """Поле «Darstellung» строки раздела так, как его покажет окно поверх черновика."""
    draft = o.own(code)
    items = draft["items"] if draft else None
    config = siteconfig.normalize(_config(site))
    host = site_schema.host_for(code)
    if items is None:
        return _selected(site, code)["fields"][0]
    return site_schema.section_view_fields(config, host, _row(items))[0]


def _token_op(o, code, value):
    token = aufbau_draft.new_token()
    o.op(code, "update", ref=ROW, fields={FIELD: value}, token=token)
    return token


def _cancel(o, code, token):
    assert aufbau_draft.cancel(o.req({}), o.tenant, code, ROW, token) == aufbau_draft.CANCEL_DONE


# ───────────── пункт: где он есть ─────────────


def test_item_is_offered_on_the_event_and_selected_without_a_key(site, monkeypatch):
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    for obj in (event(), _own_event(site, user)[0], _own_event(site, user, hidden=["groups"])[0]):
        field = _selected(site, _code("event", obj))["fields"][0]
        assert _labels(field) == [LABEL, "Zeilen", "Kacheln", "Kalender"]
        assert field["options"][0][0] == SITE
        assert field["value"] == SITE, "без ключа выбран «wie die Website», а не общий вид"


def test_item_is_not_selected_when_the_copy_has_a_key(site, monkeypatch):
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    for value, label in (("zeilen", "Zeilen"), ("kacheln", "Kacheln"), ("kalender", "Kalender")):
        obj, _r = _own_event(site, user, dates_view=value)
        field = _selected(site, _code("event", obj))["fields"][0]
        assert dict(field["options"])[field["value"]] == label
        assert LABEL in _labels(field)


def test_shared_page_and_tour_have_no_item(site, monkeypatch):
    full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    field = _selected(site, PAGE)["fields"][0]
    assert _labels(field) == ["Zeilen", "Kacheln", "Kalender"]
    assert SITE not in dict(field["options"])
    assert LABEL not in [str(lab) for _v, lab in site_schema.section_view_options()]
    tour = _tour()
    config = siteconfig.normalize(_config(site))
    code = _code("tour", tour)
    assert ROW not in [b["ref"] for b in site_schema.blocks_for(config, code, tenant=site)]


def test_item_label_is_an_existing_msgid(site, monkeypatch):
    import polib

    full_rights(monkeypatch)
    obj = event()
    with translation.override(None):
        field = _selected(site, _code("event", obj))["fields"][0]
        assert str(field["options"][0][1]) == LABEL
    for lang in ("en", "tr", "ru", "uk"):
        po = polib.pofile(str(Path(dj_settings.BASE_DIR) / f"locale/{lang}/LC_MESSAGES/django.po"))
        entry = po.find(LABEL, msgctxt=False)
        assert entry is not None and entry.msgstr and not entry.fuzzy, lang


# ───────────── выбор пункта снимает ключ ─────────────


@pytest.mark.parametrize("key", ["kalender", "kacheln", "zeilen"])
def test_picking_the_item_drops_the_explicit_key(site, monkeypatch, key):
    """Копия с явным ключом (в том числе равным общему виду) → «wie die Website» → Speichern:
    ключа нет, витрина рисует общий вид и дальше следует за ним; формат v1 не меняется."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, dates_view=key, hidden=["groups"])
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    draft = o.own(code)
    assert FIELD not in draft["copy"]["sections"]
    assert _shown(site, o, code)["value"] == SITE
    preview = {"code": code, "copy": draft["copy"], "reset": False}
    assert _page_view(site, obj, draft=preview) == "kacheln", "предпросмотр — общий вид"
    assert stored(obj)["sections"][FIELD] == key, "до «Speichern» копия цела"
    assert o.commit(code)[0]
    obj.refresh_from_db()
    assert FIELD not in stored(obj)["sections"]
    assert set(stored(obj)["sections"]) == set(os_.SECTION_KEYS), "формат v1"
    assert stored(obj)["v"] == 1
    assert os_.state_of(obj) == os_.STATE_OWN and "groups" in stored(obj)["sections"]["hidden"]
    assert _page_view(site, obj) == "kacheln"
    set_config(site, event_detail={"dates_view": "kalender"})
    assert _page_view(site, obj) == "kalender", "общий вид сменился — объект за ним"
    assert _selected(site, code)["fields"][0]["value"] == SITE
    assert _saved_view(site) == "kalender", "общий вид правка объекта не трогала"


def test_picking_the_item_without_a_key_is_not_an_edit(site, monkeypatch):
    """Копия без ключа и событие без копии: пункт уже выбран — повторный выбор не правка."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    for obj in (event(), _own_event(site, user, hidden=["groups"])[0]):
        code = _code("event", obj)
        before = stored(obj)
        o = Owner(site, user)
        o.op(code, "update", ref=ROW, fields={FIELD: SITE})
        o.op(code, "update", ref=ROW, fields={FIELD: SITE})  # повторный запуск
        assert o.own(code) is None
        o.commit(code)
        assert stored(obj) == before


def test_item_twice_on_a_copy_with_a_key_is_stable(site, monkeypatch):
    user = full_rights(monkeypatch)
    obj, _r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    first = o.own(code)
    o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    assert o.own(code) == first
    assert FIELD not in first["copy"]["sections"]


@pytest.mark.parametrize("shared", ["kacheln", "kalender", ""])
def test_item_and_back_in_one_draft_restores_the_key(site, monkeypatch, shared):
    """Копия с ключом `kalender`: «wie die Website» и обратно «Kalender» в одном черновике —
    черновика нет (и когда общий вид тот же, что ключ)."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": shared} if shared else {})
    obj, _r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    o.op(code, "update", ref=ROW, fields={FIELD: "kalender"})
    assert o.own(code) is None
    o.op(code, "toggle", ref="groups")
    assert o.own(code)["copy"]["sections"][FIELD] == "kalender"
    assert _shown(site, o, code)["value"] == "kalender"
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "kalender"


def test_view_then_item_on_event_without_copy_leaves_nothing(site, monkeypatch):
    """Событие без копии: «Zeilen» → «wie die Website» — черновика нет, событие не отвязано."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj = event()
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: "zeilen"})
    assert o.own(code)["copy"]["sections"][FIELD] == "zeilen"
    o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    assert o.own(code) is None
    o.commit(code)
    assert stored(obj) == {"v": 1} and os_.state_of(obj) != os_.STATE_OWN


def test_view_then_item_next_to_another_edit_keeps_the_key_absent(site, monkeypatch):
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user)
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="groups")
    o.op(code, "update", ref=ROW, fields={FIELD: "kalender"})
    o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    draft = o.own(code)
    assert FIELD not in draft["copy"]["sections"]
    assert FIELD not in _row(draft["items"]), "без ключа базы строка — как нетронутая"
    assert o.commit(code)[0]
    assert FIELD not in stored(obj)["sections"]
    assert "groups" in stored(obj)["sections"]["hidden"]


def test_reset_then_item_leaves_no_copy(site, monkeypatch):
    """Сброс владельцем и выбор пункта: копии в черновике нет, после Save событие наследует."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "reset")
    o.op(code, "update", ref=ROW, fields={FIELD: "zeilen"})
    o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    draft = o.own(code)
    assert draft["reset"] is True and draft["copy"] is None
    assert o.commit(code)[0]
    obj.refresh_from_db()
    assert os_.state_of(obj) != os_.STATE_OWN and _page_view(site, obj) == "kacheln"


# ───────────── «Abbrechen» окна ─────────────


def test_cancel_of_the_item_restores_the_explicit_key(site, monkeypatch):
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    o = Owner(site, user)
    token = _token_op(o, code, SITE)
    assert FIELD not in o.own(code)["copy"]["sections"]
    _cancel(o, code, token)
    assert o.own(code) is None, "«Abbrechen» вернул прежнее — черновика нет"
    o.op(code, "toggle", ref="groups")
    assert o.own(code)["copy"]["sections"][FIELD] == "kalender"
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "kalender"


def test_cancel_of_the_item_restores_a_view_chosen_in_the_draft(site, monkeypatch):
    """Копия без ключа, в черновике уже выбран «Kalender» (другим окном): окно → «wie die
    Website» → «Abbrechen» — в черновике снова «Kalender»."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user)
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: "kalender"})
    token = _token_op(o, code, SITE)
    assert FIELD not in ((o.own(code) or {}).get("copy") or {}).get("sections", {})
    _cancel(o, code, token)
    assert o.own(code)["copy"]["sections"][FIELD] == "kalender"
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "kalender"


def test_cancel_after_the_item_was_already_chosen_keeps_it(site, monkeypatch):
    """Пункт выбран раньше (ключ копии снят в черновике); окно → «Kacheln» → «Abbrechen» —
    ключ не возвращается: прежнее состояние черновика — «wie die Website»."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    token = _token_op(o, code, "zeilen")
    assert o.own(code)["copy"]["sections"][FIELD] == "zeilen"
    _cancel(o, code, token)
    assert FIELD not in o.own(code)["copy"]["sections"]
    assert _shown(site, o, code)["value"] == SITE
    assert o.commit(code)[0]
    assert FIELD not in stored(obj)["sections"]


# ───────────── старый черновик, смена общего вида, другие правки ─────────────


def test_draft_started_before_the_slice_can_pick_the_item(site, monkeypatch):
    """Черновик, начатый до среза (строка без поля, копия с ключом): сам вид не меняет; выбор
    пункта снимает ключ."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="groups")
    drafts = o.session[aufbau_draft.OWN_KEY]
    _row(drafts[code]["items"]).pop(FIELD, None)
    o.session[aufbau_draft.OWN_KEY] = drafts
    o.session.save()
    o.op(code, "toggle", ref=ROW)
    assert o.own(code)["copy"]["sections"][FIELD] == "kalender"
    o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    assert FIELD not in o.own(code)["copy"]["sections"]
    assert o.commit(code)[0]
    assert FIELD not in stored(obj)["sections"]


@pytest.mark.parametrize("then", ["kalender", "zeilen", ""])
def test_item_survives_a_changed_shared_view_and_other_ops(site, monkeypatch, then):
    """Пункт выбран в черновике, общий вид сменили в другом месте, в черновике ещё правка:
    ключ не возвращается (и не появляется равным новому общему виду)."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    set_config(site, event_detail={"dates_view": then} if then else {})
    o.op(code, "toggle", ref="groups")
    o.op(code, "toggle", ref=ROW)
    assert FIELD not in o.own(code)["copy"]["sections"]
    assert _shown(site, o, code)["value"] == SITE
    assert o.commit(code)[0]
    obj.refresh_from_db()
    assert FIELD not in stored(obj)["sections"]
    want = "" if then in ("", "zeilen") else then
    assert _page_view(site, obj) == want


def test_unpublished_event_takes_the_item_too(site, monkeypatch):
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
    o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    assert o.commit(code)[0]
    assert FIELD not in stored(obj)["sections"]


# ───────────── отказы ─────────────


def test_item_is_refused_where_it_is_not_offered(site, monkeypatch):
    """На общей странице пустое значение — ошибка поля (как раньше); у тура строки нет."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    o = Owner(site, user)
    with pytest.raises(site_schema.SchemaError, match="fields"):
        o.op(PAGE, "update", ref=ROW, fields={FIELD: SITE})
    assert aufbau_draft.get(o.req(), PAGE) is None
    assert _saved_view(site) == "kacheln"
    tour = _tour()
    code = _code("tour", tour)
    with pytest.raises(site_schema.SchemaError):
        o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    assert o.own(code) is None and stored(tour) == {"v": 1}


def test_garbage_is_still_a_field_error_on_the_event(site, monkeypatch):
    user = full_rights(monkeypatch)
    obj, _r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    o = Owner(site, user)
    for junk in ("boom", " ", "site", "wie die Website", None, 0, [], [""]):
        with pytest.raises(site_schema.SchemaError, match="fields"):
            o.op(code, "update", ref=ROW, fields={FIELD: junk})
    assert o.own(code) is None
    assert stored(obj)["sections"][FIELD] == "kalender"


def test_item_without_rights_is_refused(site, monkeypatch):
    user = full_rights(monkeypatch)
    obj, _r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    monkeypatch.undo()
    for nobody in (None, object()):
        o = Owner(site, nobody)
        with pytest.raises(site_schema.SchemaError, match="rights"):
            o.op(code, "update", ref=ROW, fields={FIELD: SITE})
        assert o.own(code) is None
    assert stored(obj)["sections"][FIELD] == "kalender"


def test_writer_still_refuses_an_empty_key(site, monkeypatch):
    """Пустое значение — только выбор окна: в копию оно ключом не ложится (формат v1)."""
    user = full_rights(monkeypatch)
    obj = event()
    r = os_.ref("event", obj)
    body = os_.candidate(_config(site), r, obj)
    body["sections"][FIELD] = SITE
    with pytest.raises(site_schema.SchemaError, match="sections"):
        os_.write(r, body, user=user, base=os_.fingerprint(stored(obj)), tenant=site)
    assert FIELD not in stored(obj).get("sections", {}), "писатель ничего не записал"
    assert "" not in detail_parts.section_views()


# ───────────── окно блока: разметка ─────────────


def test_window_renders_the_item_on_the_event_only(site, monkeypatch):
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user)
    panel, _sel = _window(site, f"?seite={_code('event', obj)}&block={ROW}&tab=wie")
    assert 'name="f_dates_view"' in panel
    assert f'<option value="" selected>{LABEL}</option>' in panel
    assert '<option value="kacheln">Kacheln</option>' in panel
    keyed, _r = _own_event(site, user, dates_view="kalender")
    panel, _sel = _window(site, f"?seite={_code('event', keyed)}&block={ROW}&tab=wie")
    assert f'<option value="">{LABEL}</option>' in panel
    assert '<option value="kalender" selected>Kalender</option>' in panel
    panel, _sel = _window(site, f"?seite={PAGE}&block={ROW}&tab=wie")
    assert LABEL not in panel and '<option value=""' not in panel
    assert '<option value="kacheln" selected>Kacheln</option>' in panel


def test_window_item_in_russian(site, monkeypatch):
    user = full_rights(monkeypatch)
    Tenant.objects.filter(pk=site.pk).update(enabled_locales=["de", "ru"])
    obj, _r = _own_event(site, user)
    with translation.override("ru"):
        panel, _sel = _window(site, f"?seite={_code('event', obj)}&block={ROW}&tab=wie")
    assert f">{LABEL}<" not in panel
    assert '<option value="" selected>как на сайте</option>' in panel


# ───────────── явный выбор — закрепление (ответ владельца 23) ─────────────


@pytest.mark.parametrize("shared", ["kacheln", "kalender", "zeilen"])
def test_explicit_view_equal_to_the_shared_one_is_pinned(site, monkeypatch, shared):
    """Событие без ключа: любой явный вид (и равный общему) — выбор: окно его показывает,
    копия получает ключ, смена общего вида событие не двигает."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": shared} if shared != "zeilen" else {})
    obj = event()
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: shared})
    assert o.own(code)["copy"]["sections"][FIELD] == shared
    assert _shown(site, o, code)["value"] == shared
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == shared
    other = "kalender" if shared != "kalender" else "kacheln"
    set_config(site, event_detail={"dates_view": other})
    obj.refresh_from_db()
    assert _page_view(site, obj) == ("" if shared == "zeilen" else shared), (
        "общий вид сменился — закреплённое событие осталось"
    )
    assert _selected(site, code)["fields"][0]["value"] == shared


def test_rows_then_the_shared_view_does_not_drop_the_key(site, monkeypatch):
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj = event()
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: "zeilen"})
    o.op(code, "update", ref=ROW, fields={FIELD: "kacheln"})
    assert o.own(code)["copy"]["sections"][FIELD] == "kacheln"
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "kacheln"


def test_pinned_view_and_back_to_the_site_leaves_no_trace(site, monkeypatch):
    """«Kacheln» (= общему) → «wie die Website» при базе без ключа: снова без ключа и без
    черновика (путь назад — пункт, не повторный выбор)."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    for obj in (event(), _own_event(site, user)[0]):
        code = _code("event", obj)
        before = stored(obj)
        o = Owner(site, user)
        o.op(code, "update", ref=ROW, fields={FIELD: "kacheln"})
        o.op(code, "update", ref=ROW, fields={FIELD: SITE})
        assert o.own(code) is None
        o.commit(code)
        assert stored(obj) == before


def test_cancel_keeps_the_explicit_view_after_the_shared_one_was_changed(site, monkeypatch):
    """Выбран «Kalender» (в черновике, базы без ключа), общий вид стал «Kalender»; новое окно
    → «Zeilen» → «Abbrechen»: «Kalender» остаётся явным ключом, а не молча «как на сайте»."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj = event()
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "update", ref=ROW, fields={FIELD: "kalender"})
    set_config(site, event_detail={"dates_view": "kalender"})
    token = _token_op(o, code, "zeilen")
    assert o.own(code)["copy"]["sections"][FIELD] == "zeilen"
    _cancel(o, code, token)
    assert o.own(code)["copy"]["sections"][FIELD] == "kalender"
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "kalender"


def test_site_item_on_a_base_without_a_key_clears_the_row_field(site, monkeypatch):
    """Ветка VIEW_SITE `_settle_view`: при базе без ключа поле строки снято (не «висит» пустым),
    а правка рядом сохраняется."""
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj = event()
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="groups")
    o.op(code, "update", ref=ROW, fields={FIELD: "kalender"})
    assert _row(o.own(code)["items"])[FIELD] == "kalender"
    o.op(code, "update", ref=ROW, fields={FIELD: SITE})
    assert FIELD not in _row(o.own(code)["items"])
    assert FIELD not in o.own(code)["copy"]["sections"]


# ───────────── черновик без поля вида при ключе базы (django-1) ─────────────


def test_draft_row_without_the_field_shows_the_base_key_and_keeps_it(site, monkeypatch):
    user = full_rights(monkeypatch)
    set_config(site, event_detail={"dates_view": "kacheln"})
    obj, _r = _own_event(site, user, dates_view="kalender")
    code = _code("event", obj)
    o = Owner(site, user)
    o.op(code, "toggle", ref="groups")
    drafts = o.session[aufbau_draft.OWN_KEY]
    _row(drafts[code]["items"]).pop(FIELD, None)  # строка без поля, как до среза
    o.session[aufbau_draft.OWN_KEY] = drafts
    o.session.save()
    # окно показывает то, что рисует витрина: ключ копии (строка черновика без поля — по ней)
    config = aufbau_draft.overlay(siteconfig.normalize(_config(site)), o.own(code))
    host = site_schema.host_for(code)
    shown = _row(site_schema.load_items(config, False, host))
    assert shown[FIELD] == "kalender"
    assert site_schema.section_view_fields(config, host, shown)[0]["value"] == "kalender"
    o.op(code, "update", ref=ROW, fields={FIELD: "kalender"})  # «Übernehmen» без изменений
    assert o.own(code)["copy"]["sections"][FIELD] == "kalender"
    assert o.commit(code)[0]
    assert stored(obj)["sections"][FIELD] == "kalender"
