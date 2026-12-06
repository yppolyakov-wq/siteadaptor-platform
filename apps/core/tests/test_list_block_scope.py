"""LB-1b: пилюля охвата блока «Liste» — «Nur diesen Block · Den ganzen Typ».

План — `docs/lb-list-blocks-plan-2026-10-02.md` §9.8 и §10 (решение владельца Р-2: вид
у блока, с наследованием и переключателем охвата). Замки написаны ДО кода.

Во втором режиме те же контролы вида пишут настройки ТИПА акции —
`promo_groups[тип].layout/card`, то есть то же хранение, что экран «Aktionstypen» и
страница типа. Поэтому «Den ganzen Typ» меняет сразу все блоки этого типа и его
страницу, а у самого блока оси очищаются (иначе он «запомнил» бы значение и перестал
следовать за типом). Одна функция для Save и для черновика — превью и сохранение не
расходятся.

Плюс два дефекта класса W0, найденные при разборе: селектор типа/категории терял
значение блока, когда тип сейчас без акций (Save молча делал блок «все акции»), и
экран «Aktionstypen» стирал темп ленты, заданный из блока.
"""

import itertools
import json
import re
from types import SimpleNamespace

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.core import list_blocks
from apps.promotions import public_views
from apps.promotions.models import Promotion
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

_N = itertools.count()


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _block(bid=None, **data):
    return {"key": "list", "id": bid or f"sc{next(_N)}", "enabled": True, "data": data}


def _tenant(**cfg):
    # Схема НЕ public: context-processor витрины для public-схемы молчит (урок ST-3).
    t = TenantFactory(slug=f"sc{next(_N)}", name="Sc")
    t.site_config = cfg
    t.save(update_fields=["site_config"])
    return t


def _req(method, path, tenant, data=None):
    req = getattr(RequestFactory(), method)(path, data or {})
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.user = SimpleNamespace(is_authenticated=True)
    req.tenant = tenant
    return req


def _promo(title, **kw):
    kw.setdefault("promo_type", "discount")
    kw.setdefault("discount_percent", 30)
    return Promotion.objects.create(title={"de": title}, status="active", **kw)


def _home(tenant):
    req = RequestFactory().get("/")
    SessionMiddleware(lambda r: None).process_request(req)
    req.tenant = tenant
    return public_views.storefront_home(req).content.decode()


def _builder(tenant):
    from apps.core import views

    return views.home_builder_view(_req("get", "/dashboard/site/home/", tenant)).content.decode()


def _selected(body, name):
    """Значение, которое браузер отправит из `<select name=…>` (выбранный пункт)."""
    m = re.search(rf'<select\b[^>]*\bname="{re.escape(name)}"[^>]*>(.*?)</select>', body, re.S)
    assert m, name
    options = re.findall(r'<option value="([^"]*)"([^>]*)>', m.group(1))
    chosen = [value for value, attrs in options if re.search(r"\bselected\b", attrs)]
    return chosen[-1] if chosen else (options[0][0] if options else "")


# ───────────────────────── перенос вида в тип ─────────────────────────


def test_type_scope_moves_the_view_to_the_type_and_clears_the_block():
    cfg = {
        "sections": [
            _block(
                "b1",
                source="promotions",
                type="Räumung",
                scope="type",
                out="slider",
                cols="4",
                rows="2",
                speed="6",
                card="coupon",
                title="Restposten",
            )
        ],
        "promo_groups": {"Räumung": "countdown", "Andere": {"card": "ring"}},
    }
    list_blocks.apply_type_scope(cfg, ids=None, rows=cfg["sections"])
    block = cfg["sections"][0]["data"]
    # у блока остались только «ЧТО» и тексты — вид теперь у типа
    assert block == {"source": "promotions", "type": "Räumung", "title": "Restposten"}
    own = siteconfig.normalize(cfg)["promo_groups"]["Räumung"]
    # шаблон страницы типа (style) не тронут — пилюля правит только оси вида
    assert own["style"] == "countdown"
    assert own["card"] == "coupon"
    assert own["layout"]["scroll"] is True
    assert own["layout"]["cols"] == 4 and own["layout"]["rows"] == 2
    assert own["layout"]["speed"] == 6
    # чужой тип не тронут
    assert siteconfig.normalize(cfg)["promo_groups"]["Andere"] == {"card": "ring"}


def test_block_without_own_view_does_not_wipe_the_type():
    """FB-33 M4c (ревью H1): блок без своих осей вида настройки типа не стирает (раньше пустые
    значения в режиме типа возвращали тип к наследованию — после первого «Speichern» оси
    у блока сняты, и повторный выбор охвата обнулял бы вид типа). Сброс вида типа — на
    экране «Aktionstypen»."""
    entry = {
        "style": "countdown",
        "card": "ring",
        "layout": {"preset": "cols4", "cols": 4, "scroll": True},
    }
    cfg = {
        "page_blocks": {"info": [_block("b2", source="promotions", type="Räumung", scope="type")]},
        "promo_groups": {"Räumung": dict(entry)},
    }
    list_blocks.apply_type_scope(cfg, ids=None, rows=cfg["page_blocks"]["info"])
    assert cfg["promo_groups"]["Räumung"] == entry
    assert "scope" not in cfg["page_blocks"]["info"][0]["data"]


def test_scope_is_ignored_without_a_type_or_for_products():
    cfg = {
        "sections": [
            _block("p1", source="products", scope="type", cols="3"),
            _block("p2", source="promotions", scope="type", cols="3"),
        ]
    }
    list_blocks.apply_type_scope(cfg, ids=None, rows=cfg["sections"])
    assert cfg["sections"][0]["data"]["cols"] == "3"
    assert cfg["sections"][1]["data"]["cols"] == "3"
    assert "promo_groups" not in siteconfig.normalize(cfg)
    # служебное поле не переживает разбор ни в каком случае
    assert all("scope" not in s["data"] for s in cfg["sections"])


def test_scope_is_never_stored():
    data = siteconfig._clean_cblock_data("list", {"source": "promotions", "scope": "type"})
    assert "scope" not in data


def test_type_layout_starts_from_the_page_layout():
    """Слой раскладки у типа «всё или ничего» (`base_view` берёт раскладку типа целиком).
    Поэтому пустая ось в режиме типа значит «как на странице», а не «дефолт секции»:
    подпись «wie die Seite: 4» обязана совпасть с результатом."""
    cfg = {
        "promo_index_layout": {"preset": "cols4", "cols": 4},
        "sections": [_block("m1", source="promotions", type="Räumung", scope="type", out="slider")],
    }
    list_blocks.apply_type_scope(cfg, ids=None, rows=cfg["sections"])
    own = siteconfig.normalize(cfg)["promo_groups"]["Räumung"]
    assert own["layout"]["scroll"] is True
    assert own["layout"]["cols"] == 4  # колонки страницы, а не дефолтные 3


def test_raster_over_a_lane_page_is_expressible_for_the_type():
    """Страница акций — лента (легаси `promo_layout`). «Raster» в режиме типа обязан
    дать типу сетку: без раскладки тип просто унаследовал бы ленту страницы."""
    cfg = {
        "promo_layout": "slider",
        "sections": [_block("g1", source="promotions", type="Räumung", scope="type", out="grid")],
    }
    list_blocks.apply_type_scope(cfg, ids=None, rows=cfg["sections"])
    cfg = siteconfig.normalize(cfg)
    view = list_blocks.effective_view(cfg, {"source": "promotions", "type": "Räumung"})
    assert view["mode"] == "grid"


# ───────────────────────── Save и черновик ─────────────────────────


def test_window_type_scope_updates_all_blocks_of_the_type():
    """FB-33 M4c: охват «Den ganzen Typ» выбирают в окне блока («Wie anordnen») — вид блока
    при «Speichern» уходит типу, и все блоки этого типа и его страница его наследуют.
    Форма Студии охват больше не читает."""
    from apps.core import views
    from apps.core.tests.test_fb27_r2_draft import Browser

    t = _tenant(
        sections=[
            _block("a1", source="promotions", type="Räumung", out="slider", card="coupon"),
            _block("a2", source="promotions", type="Räumung", title="Zweiter"),
        ],
        promo_groups={"Räumung": "countdown"},
    )
    post = {
        "cb_id": ["a1", "a2"],
        "cb_type_a1": "list",
        "cb_type_a2": "list",
        "enabled_cb_a1": "on",
        "enabled_cb_a2": "on",
        "order_cb_a1": "1",
        "order_cb_a2": "2",
        "cb_a1_scope": "type",
        "cb_a2_title": "Zweiter",
    }
    resp = views.home_builder_view(_req("post", "/dashboard/site/home/", t, post))
    assert resp.status_code == 302
    t.refresh_from_db()
    cfg = siteconfig.normalize(t.site_config)
    assert cfg["promo_groups"]["Räumung"] == "countdown"  # Студия вид не отдаёт
    b = Browser(t)
    b.post(seite="home", op="update", ref="a1", panel_present="1", f_scope="type")
    b.post(seite="home", op="save")
    t.refresh_from_db()
    cfg = siteconfig.normalize(t.site_config)
    assert cfg["promo_groups"]["Räumung"]["card"] == "coupon"
    assert cfg["promo_groups"]["Räumung"]["layout"]["scroll"] is True
    assert cfg["promo_groups"]["Räumung"]["style"] == "countdown"
    a1 = next(s for s in cfg["sections"] if s.get("id") == "a1")
    assert "card" not in a1["data"] and "out" not in a1["data"] and "scope" not in a1["data"]
    # ВТОРОЙ блок того же типа тоже стал лентой купонов — он наследует тип
    _promo("Rest", group="Räumung")
    body = _home(t)
    assert body.count("data-promo-strip") == 2
    assert body.count('data-card-form="coupon"') == 2


def test_studio_live_draft_no_longer_takes_a_scope():
    """FB-33 M4c: охват «Ansicht gilt für» правит только окно блока. Поддельный JSON живого
    черновика Студии со `scope` вид типу не отдаёт — превью и Save по-прежнему одно слияние."""
    from apps.core import views

    t = _tenant(sections=[_block("d1", source="promotions", type="Räumung", card="ring")])
    payload = {
        "sections": [
            {
                "key": "list",
                "id": "d1",
                "enabled": True,
                "data": {"source": "promotions", "type": "Räumung", "scope": "type"},
            }
        ]
    }
    req = RequestFactory().post(
        "/dashboard/site/preview-draft/",
        data=json.dumps(payload),
        content_type="application/json",
    )
    SessionMiddleware(lambda r: None).process_request(req)
    req.tenant = t
    req.user = SimpleNamespace(is_authenticated=True)
    views.site_preview_draft(req)
    draft = req.session["site_preview_draft"]
    assert "Räumung" not in draft.get("promo_groups", {})
    block = next(s for s in draft["sections"] if s.get("id") == "d1")
    assert block["data"]["card"] == "ring" and "scope" not in block["data"]


# ───────────────────────── редактор ─────────────────────────


def test_editor_row_has_no_scope_control():
    """FB-33 M4c: «Ansicht gilt für» переехало в окно блока — в строке Студии селекта, его
    скрипта и карты видов типов больше нет."""
    t = _tenant(sections=[_block("e1", source="promotions", type="Räumung", out="slider")])
    body = _builder(t)
    assert "cb_e1_scope" not in body and "data-lb-scope" not in body
    assert "lb-type-views" not in body
    assert 'name="cb_e1_speed"' not in body  # FB-33 M7d-fs: «Tempo» снят, сохранённое остаётся
    assert not hasattr(list_blocks, "type_views")


# ───────────────────── дефекты класса W0 (попутно) ─────────────────────


def _studio_save_keeps(t, bid):
    """FB-33 M4b: «Speichern» Студии строки «Liste» без полей выбора — данные целы (W0)."""
    from apps.core import views

    post = {"cb_id": bid, "cb_type_" + bid: "list", "enabled_cb_" + bid: "on",
            "order_cb_" + bid: "1", f"cb_{bid}_title": ""}  # fmt: skip
    assert (
        views.home_builder_view(_req("post", "/dashboard/site/home/", t, post)).status_code == 302
    )
    t.refresh_from_db()
    row = next(s for s in siteconfig.normalize(t.site_config)["sections"] if s.get("id") == bid)
    return row["data"]


def test_block_type_survives_save_when_the_type_has_no_live_promotions():
    """Селектор строился из ЖИВЫХ типов: у блока, чей тип сейчас без акций, браузер
    отправлял «Alle Aktionen», и Save молча делал из него блок «все акции».
    FB-33 M4b (осознанная переписка): селектора в Студии нет — тип блока правит окно;
    «Speichern» Студии тип не трогает."""
    t = _tenant(sections=[_block("o1", source="promotions", type="Räumung")])
    _promo("Sonst", group="Wochenangebote")  # живой тип есть, но не этот
    assert 'name="cb_o1_type"' not in _builder(t)
    assert _studio_save_keeps(t, "o1")["type"] == "Räumung"


def test_block_category_survives_save_when_the_category_is_gone():
    from apps.catalog.models import Category

    Category.objects.create(name={"de": "Käse"}, slug="kaese")
    t = _tenant(sections=[_block("o2", source="products", category="alt-kategorie")])
    assert 'name="cb_o2_category"' not in _builder(t)  # FB-33 M4b: категория — в окне
    assert _studio_save_keeps(t, "o2")["category"] == "alt-kategorie"


def test_types_screen_keeps_the_lane_speed_set_from_a_block():
    """Экран «Aktionstypen» пересобирал раскладку из трёх своих полей — темп ленты,
    заданный из блока, стирался его Save."""
    from django.contrib.auth import get_user_model

    from apps.promotions import views as promo_views

    t = _tenant(
        promo_groups={
            "Räumung": {"layout": {"preset": "cols4", "cols": 4, "scroll": True, "speed": 6}}
        }
    )
    _promo("Rest", group="Räumung")
    req = _req(
        "post",
        "/promotions/typen/speichern/",
        t,
        {"mode:Räumung": "slider", "cols:Räumung": "4", "rows:Räumung": ""},
    )
    req.user = get_user_model()(is_active=True)
    promo_views.promo_type_save(req)
    t.refresh_from_db()
    layout = siteconfig.normalize(t.site_config)["promo_groups"]["Räumung"]["layout"]
    assert layout["speed"] == 6
    assert layout["scroll"] is True and layout["cols"] == 4
