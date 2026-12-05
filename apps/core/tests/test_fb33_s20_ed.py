"""FB-33 стопка 20, срез ED: хвосты черновика «Seitenaufbau».

- 3.12 — снимок «Wo zeigen» у блока `show_on` — только баннер ЭТОГО блока: «Abbrechen» не
  возвращает места второго баннер-блока;
- 3.7 — `info` показывает конфликт своих вопросов объекта (отпечаток `ofaq_base`);
- 19-seo-seite-tr — переводы SEO своей страницы `seite:` (`btr`, вид `seo`) «Speichern» своей
  структуры пишет в `i18n.<язык>.seo.pages.<хост>`;
- 20-m7a-r8 — ветка превью R8 (`object_lift`/`schema_value`) в `overlay` недостижима.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from apps.core import aufbau_draft, site_schema
from apps.core.tests.test_fb27_r2_draft import Browser
from apps.core.tests.test_fb33_e9_cancel_anchor import said
from apps.core.tests.test_fb33_m3_6b_banner import _banner, _cat, _raw, _Req, _shop, _token
from apps.core.tests.test_fb33_m6a2_support import full_rights, set_config, site_ctx, text_block

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


@pytest.fixture
def site():
    yield from site_ctx()


# ───────────── 3.12 ─────────────


@pytest.mark.xfail(strict=True, reason="ED: поведения ещё нет")
def test_s20_ed_312_abbrechen_keeps_places_of_the_other_banner_block():
    """Два блока «Banner»: правка мест второго между первой правкой и «Abbrechen» первого
    не откатывается (снимок — только баннер своего блока)."""
    a, c = _banner("A"), _banner("C")
    _cat("brot")
    tenant = _shop([a.pk], bn2=[str(c.pk)])
    b = Browser(tenant)
    t1 = _token(b.get("?seite=text&block=bn1"))
    t2 = _token(b.get("?seite=text&block=bn2"))
    b.post(seite="text", op="places", ref="bn1", value="add", wo_add="category:brot", wopen=t1)
    b.post(seite="text", op="places", ref="bn2", value="add", wo_add="category:brot", wopen=t2)
    assert set(_raw(b)["show_on"]) == {str(a.pk), str(c.pk)}
    _resp, msgs = said(*b.post(seite="text", op="revert", ref="bn1", wopen=t1))
    assert msgs == ["Änderungen an diesem Block zurückgenommen."]
    draft = aufbau_draft.get(_Req(b.session), "text")
    assert draft["show_on"] == {str(c.pk): ["category:brot"]}, "места второго блока остались"
    assert draft["show_on_base"] == {str(c.pk): []}


# ───────────── 3.7 ─────────────


@pytest.mark.xfail(strict=True, reason="ED: поведения ещё нет")
def test_s20_ed_37_info_shows_own_questions_conflict():
    """Свои вопросы объекта изменили в другом месте — `info` страницы своей структуры
    говорит «конфликт» (раньше — только «Speichern» отказывал)."""
    from apps.core.tests import test_fb33_m2b2b_window as _ow

    tenant, svc, code = _ow._setup([_ow.own_block()])
    b = Browser(tenant)
    _ow._post(b, code, svc, faq_remove="0")
    req = SimpleNamespace(session=b.session, tenant=tenant, user=None)
    config = __import__("apps.tenants.siteconfig", fromlist=["x"]).normalize(tenant.site_config)
    assert aufbau_draft.info(req, config, code)["conflict"] is False
    svc.faq = [{"q": "Anders?", "a": ""}]
    svc.save(update_fields=["faq"])
    assert aufbau_draft.info(req, config, code)["conflict"] is True


# ───────────── 19-seo-seite-tr ─────────────


@pytest.mark.xfail(strict=True, reason="ED: поведения ещё нет")
def test_s20_ed_19_seo_translation_of_own_page_is_saved(site, monkeypatch):
    """Перевод SEO своей страницы `seite:<slug>`, набранный в окне ★, «Speichern» своей структуры
    пишет в `i18n.<язык>.seo.pages.<хост>` (и перевод без правки немецкого)."""
    from apps.core.models import ContentPage
    from apps.core.tests.test_fb33_m6c2_draft import Owner, _changed_keys, _code, _raw_config

    monkeypatch.setattr(aufbau_draft, "NOT_YET_EDITABLE", frozenset())
    user = full_rights(monkeypatch)
    page = ContentPage.objects.create(slug="ueber-mich", title="Über mich")
    host = "seite:ueber-mich"
    set_config(
        site,
        page_blocks={"textseite": [text_block("pb-a", "Gemeinsam")]},
        seo={"pages": {host: {"title": "Alt"}}},
    )
    code = _code("text", page)
    o = Owner(site, user)
    o.op(code, "toggle", ref="pb-a")
    assert o.commit(code)[0]
    before = copy.deepcopy(_raw_config(site))
    o.op(
        code,
        "update",
        ref=site_schema.PAGE_REF,
        fields={"seo_title": "Alt", "tr_seo_title_en": "Old"},
        token="tok12345",
    )
    assert o.own(code), "перевод держит черновик"
    assert o.commit(code)[0]
    after = _raw_config(site)
    assert after["i18n"]["en"]["seo"]["pages"][host]["title"] == "Old"
    assert after["seo"]["pages"][host] == {"title": "Alt"}
    assert _changed_keys(before, after) <= {"i18n.en.seo"}


# ───────────── 20-m7a-r8 ─────────────


@pytest.mark.xfail(strict=True, reason="ED: поведения ещё нет")
def test_s20_ed_r8_preview_branch_is_gone():
    """Ветка R8 в `overlay` (служебный ключ превью объекта) снята: объект любого вида идёт
    своей структурой (`NOT_YET_EDITABLE` пуст), читателей ключа в черновике нет."""
    import inspect

    assert aufbau_draft.NOT_YET_EDITABLE == frozenset()
    src = inspect.getsource(aufbau_draft.overlay)
    assert "object_lift" not in src and "schema_value" not in src
