"""S2b: отдельный конструктор главной /dashboard/site/home/.

Композиция блоков главной (порядок/видимость секций + тизеры архетипов) живёт
здесь; сохранение мёржит в текущий site_config, не затрагивая остальной дизайн.
`site_view` («Site») больше НЕ перестраивает секции из своей формы — переносит
как есть (регрессия: пустая форма не должна гасить блоки).
"""

import re
from types import SimpleNamespace

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory

from apps.core import views
from apps.tenants import siteconfig
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"  # reverse("site-home") в редиректе


def _request(method, path, data=None, tenant=None):
    req = getattr(RequestFactory(), method)(path, data or {})
    SessionMiddleware(lambda r: None).process_request(req)
    MessageMiddleware(lambda r: None).process_request(req)
    req.user = SimpleNamespace(is_authenticated=True)  # обойти login_required
    req.tenant = tenant
    return req


def test_home_builder_saves_blocks_and_preserves_design():
    tenant = TenantFactory(
        schema_name="public",
        slug="hb",
        name="HB",
        site_config={
            "hero_title": "Hallo",
            "nav": {"style": "centered", "sticky": False, "items": []},
        },
    )
    data = {
        "order_hero": "1",
        "enabled_hero": "on",
        "order_archetypes": "2",
        "enabled_archetypes": "on",
        "order_products": "3",  # без enabled_ — FB-27 R8: видимость Студия не меняет
        "arch_visible_catalog": "on",
        "arch_label_catalog": "Speisekarte",
        "arch_blurb_catalog": "Frisch & vegan",
    }
    before = {s["key"]: s["enabled"] for s in siteconfig.normalize(tenant.site_config)["sections"]}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302

    cfg = siteconfig.normalize(tenant.site_config)
    # FB-27 R8 (осознанная переписка): видимость и порядок секций — структура, её правит
    # «Seitenaufbau»; «Speichern» Студии оставляет их как были.
    assert {s["key"]: s["enabled"] for s in cfg["sections"]} == before
    # Композиция не затёрла остальной дизайн.
    assert cfg["hero_title"] == "Hallo"
    assert cfg["nav"]["style"] == "centered" and cfg["nav"]["sticky"] is False
    # Оверрайд тизера сохранён.
    assert cfg["archetypes"]["catalog"]["label"] == "Speisekarte"
    assert cfg["archetypes"]["catalog"]["blurb"] == "Frisch & vegan"


def test_home_builder_saves_layout_preset():
    """M20U-7 → FB-33 M4b (осознанная переписка): раскладку встроенного списка («N in
    einer Reihe», колонки) правит окно блока «Seitenaufbau» — присланный Студией пресет
    не действует, сохранённый остаётся. Пресет у сеток без окна (команда) — по-прежнему."""
    from apps.core import site_schema

    tenant = TenantFactory(schema_name="public", slug="hbl", name="HBL")
    site_schema.apply(tenant, "home", "update", ref="products", fields={"cols": "4"})
    data = {
        "order_products": "1",
        "enabled_products": "on",
        "layout_preset_products": "cols3",
        "order_team": "2",
        "layout_preset_team": "cols2",
    }
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    products = next(s for s in cfg["sections"] if s["key"] == "products")
    assert products["layout"]["preset"] == "cols4" and products["layout"]["cols"] == 4
    team = next(s for s in cfg["sections"] if s["key"] == "team")
    assert team["layout"]["preset"] == "cols2"
    assert team["layout"]["cols"] == 2  # пресет развёрнут normalize_layout


def test_home_builder_saves_limit():
    """M20U-7 → FB-33 M4b (осознанная переписка): «Höchstens» встроенного списка правит
    окно блока; поле Студии не действует, «Speichern» без него лимит не стирает (W0)."""
    from apps.core import site_schema

    tenant = TenantFactory(schema_name="public", slug="hbn", name="HBN")
    site_schema.apply(tenant, "home", "update", ref="products", fields={"limit": "7"})
    data = {"order_products": "1", "enabled_products": "on", "limit_products": "4"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    assert siteconfig.section_limit(cfg, "products") == 7
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"order_products": "1"}, tenant)
    )
    assert siteconfig.section_limit(siteconfig.normalize(tenant.site_config), "products") == 7


def test_home_builder_saves_section_width():
    """SE-3e → FB-29.5 (осознанная переписка): ширина секции — структура, её задаёт
    «Seitenaufbau» («Ganz», «Randlos», доли). Форма Студии ширину больше не меняет."""
    from apps.core import site_schema

    tenant = TenantFactory(schema_name="public", slug="hbw", name="HBW")
    site_schema.apply(tenant, "home", "width", ref="products", value="full")
    data = {
        "order_products": "1",
        "enabled_products": "on",
        "width_products": "contained",  # устаревшее поле формы — не действует
        "order_hero": "2",
        "enabled_hero": "on",
        "width_hero": "bogus",
    }
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    tenant.refresh_from_db()
    cfg = siteconfig.normalize(tenant.site_config)
    products = next(s for s in cfg["sections"] if s["key"] == "products")
    hero = next(s for s in cfg["sections"] if s["key"] == "hero")
    assert products["width"] == "full"
    assert hero["width"] == "contained"


def test_home_builder_get_renders_width_control():
    """SE-3e → FB-33 M4b (осознанная переписка): ширина секции — «Platz» окна блока
    («Seitenaufbau»); скрытый селект Студии (сервер его не читал, FB-29.5) снят."""
    tenant = TenantFactory(schema_name="public", slug="hbwg", name="HBWG")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert not re.search(r'name="width_[a-z_]+"', body)


def test_home_builder_saves_product_source():
    """M20U-7 → FB-33 M4b (осознанная переписка): выбор товаров (легаси-поле `source`)
    задаёт окно блока («Sortierung»/«Auswahl»); Студия его не пишет и не стирает."""
    from apps.core import site_schema

    tenant = TenantFactory(schema_name="public", slug="hbs", name="HBS")
    site_schema.apply(tenant, "home", "update", ref="products", fields={"sort": "newest"})
    assert siteconfig.product_source(siteconfig.normalize(tenant.site_config)) == "newest"
    data = {"order_products": "1", "enabled_products": "on", "source_products": "featured_only"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    assert siteconfig.product_source(cfg) == "newest"


def test_home_builder_hides_view_all_when_unchecked():
    """M20U-7: чекбокс «View all» не прислан → ссылка скрывается (show_all=False)."""
    tenant = TenantFactory(schema_name="public", slug="hbv", name="HBV")
    data = {"order_products": "1", "enabled_products": "on"}  # show_all_products не прислан
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    assert siteconfig.section_show_all(cfg, "products") is False


def test_home_builder_saves_section_title():
    """M20U-7: кастомный заголовок секции сохраняется в section_titles."""
    tenant = TenantFactory(schema_name="public", slug="hbt", name="HBT")
    data = {"order_events": "1", "enabled_events": "on", "title_events": "Unsere Retreats"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["section_titles"]["events"] == "Unsere Retreats"


def test_home_builder_preserves_page_layouts():
    """Сохранение главной не затирает per-page раскладки (они на «Pages»)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbpp",
        name="HBPP",
        site_config={"catalog_layout": {"preset": "gallery"}},
    )
    data = {"order_products": "1", "enabled_products": "on"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["catalog_layout"]["preset"] == "gallery"  # сохранён


def test_home_builder_get_renders_layout_select():
    """M20U-7: для секций-сеток в билдере отрисован селектор раскладки."""
    tenant = TenantFactory(schema_name="public", slug="hbl2", name="HBL2")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    # FB-33 M7d-fs (осознанная переписка): раскладки в Студии нет совсем — «Feinschliff» снят
    assert 'name="layout_preset_team"' not in body
    assert 'name="layout_preset_products"' not in body
    assert 'name="layout_preset_hero"' not in body  # hero — не сетка


def test_home_builder_gallery_upload_and_delete(tmp_path, settings):
    """M20e: фото галереи грузятся/удаляются прямо в билдере (multipart-формы)."""
    from io import BytesIO

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    settings.MEDIA_ROOT = str(tmp_path)
    tenant = TenantFactory(schema_name="public", slug="hbg", name="HBG")

    buf = BytesIO()
    Image.new("RGB", (40, 40), "#abc").save(buf, format="PNG")
    upload = SimpleUploadedFile("p.png", buf.getvalue(), content_type="image/png")
    req = _request("post", "/dashboard/site/home/", {"action": "upload_gallery"}, tenant)
    req.FILES["images"] = upload  # RequestFactory data не кладёт файлы — добавляем вручную
    resp = views.home_builder_view(req)
    assert resp.status_code == 302
    gallery = siteconfig.normalize(tenant.site_config)["gallery"]
    assert len(gallery) == 1 and gallery[0]["url"]

    # удаление по id
    img_id = gallery[0]["id"]
    req2 = _request(
        "post",
        "/dashboard/site/home/",
        {"action": "delete_gallery_image", "image_id": img_id},
        tenant,
    )
    assert views.home_builder_view(req2).status_code == 302
    assert siteconfig.normalize(tenant.site_config)["gallery"] == []


def test_home_builder_logo_upload_and_delete(tmp_path, settings):
    """M1: лого бизнеса грузится/удаляется в билдере → Tenant.logo_url (шапка витрины)."""
    from io import BytesIO

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    settings.MEDIA_ROOT = str(tmp_path)
    tenant = TenantFactory(schema_name="public", slug="hbl", name="HBL")
    assert tenant.logo_url == ""

    buf = BytesIO()
    Image.new("RGB", (60, 30), "#0a0").save(buf, format="PNG")
    upload = SimpleUploadedFile("logo.png", buf.getvalue(), content_type="image/png")
    req = _request("post", "/dashboard/site/home/", {"action": "upload_logo"}, tenant)
    req.FILES["logo"] = upload  # RequestFactory data не кладёт файлы — добавляем вручную
    assert views.home_builder_view(req).status_code == 302
    tenant.refresh_from_db()
    assert tenant.logo_url  # сохранён URL загруженного лого

    req2 = _request("post", "/dashboard/site/home/", {"action": "delete_logo"}, tenant)
    assert views.home_builder_view(req2).status_code == 302
    tenant.refresh_from_db()
    assert tenant.logo_url == ""


def test_home_builder_get_renders_logo_control():
    """M1: в билдере есть контрол лого (область logo-media + форма upload_logo)."""
    tenant = TenantFactory(schema_name="public", slug="hblc", name="HBLC")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'data-bld-area="logo-media"' in body
    assert 'value="upload_logo"' in body


def test_hero_slides_crud(tmp_path, settings):
    """M2: слайды баннера — добавить/обновить/фото/переставить/удалить (heroes[])."""
    from io import BytesIO

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    settings.MEDIA_ROOT = str(tmp_path)
    tenant = TenantFactory(schema_name="public", slug="hbh", name="HBH")

    def heroes():
        return siteconfig.normalize(tenant.site_config)["heroes"]

    # добавить слайд (index пуст → append)
    req = _request(
        "post",
        "/dashboard/site/home/",
        {"action": "save_hero_slide", "slide_index": "", "hero_s_title": "Sommer"},
        tenant,
    )
    assert views.home_builder_view(req).status_code == 302
    assert len(heroes()) == 1 and heroes()[0]["title"] == "Sommer"

    # обновить слайд 0 (текст + кнопка)
    req = _request(
        "post",
        "/dashboard/site/home/",
        {
            "action": "save_hero_slide",
            "slide_index": "0",
            "hero_s_title": "Winter",
            "hero_s_btn_label": "Mehr",
            "hero_s_btn_url": "/sortiment/",
        },
        tenant,
    )
    assert views.home_builder_view(req).status_code == 302
    assert heroes()[0]["title"] == "Winter" and heroes()[0]["button_url"] == "/sortiment/"

    # добавить второй слайд с фото (файл)
    buf = BytesIO()
    Image.new("RGB", (40, 20), "#abc").save(buf, format="PNG")
    req = _request(
        "post",
        "/dashboard/site/home/",
        {"action": "save_hero_slide", "slide_index": "", "hero_s_title": "Aktion"},
        tenant,
    )
    req.FILES["hero_s_image"] = SimpleUploadedFile(
        "b.png", buf.getvalue(), content_type="image/png"
    )
    assert views.home_builder_view(req).status_code == 302
    h = heroes()
    assert len(h) == 2 and h[1]["image"]  # фото сохранено

    # переставить слайд 1 вверх → стал первым
    req = _request(
        "post",
        "/dashboard/site/home/",
        {"action": "move_hero_slide", "slide_index": "1", "dir": "up"},
        tenant,
    )
    assert views.home_builder_view(req).status_code == 302
    assert heroes()[0]["title"] == "Aktion"

    # удалить слайд 0
    req = _request(
        "post",
        "/dashboard/site/home/",
        {"action": "delete_hero_slide", "slide_index": "0"},
        tenant,
    )
    assert views.home_builder_view(req).status_code == 302
    h = heroes()
    assert len(h) == 1 and h[0]["title"] == "Winter"


def test_home_builder_get_renders_banner_slides():
    """M2: в билдере есть менеджер слайдов баннера (область banner-media + save_hero_slide)."""
    tenant = TenantFactory(schema_name="public", slug="hbbs", name="HBBS")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'data-bld-area="banner-media"' in body
    assert 'value="save_hero_slide"' in body


def test_home_builder_get_renders_section_covers():
    """M3: в билдере есть обложки разделов (область covers-media + upload_cover_hero)."""
    tenant = TenantFactory(schema_name="public", slug="hbcv", name="HBCV")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'data-bld-area="covers-media"' in body
    assert 'value="upload_cover_hero"' in body  # catalog-архетип активен → форма обложки


def test_home_builder_get_renders():
    tenant = TenantFactory(schema_name="public", slug="hb2", name="HB2")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "order_hero" in body  # форма секций отрисована
    assert "arch_visible_catalog" in body  # карточки архетипов
    # STU-12g: акцент/шрифт переехали на экран «Design des Shops»; STU-19e-3: стиль
    # баннера — в кабинете («Seitenvorlagen»), Студия показывает сводку со ссылкой.
    assert 'name="hero_style"' not in body
    assert "data-stu19-summary" in body


def test_home_builder_get_renders_menu_examples():
    """UC6-6h: область Меню отдаёт визуальные пресеты шапки (Beispiele) для всех nav-стилей."""
    tenant = TenantFactory(schema_name="public", slug="hbme", name="HBME")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert "data-menu-examples" in body  # секция примеров есть
    # по кнопке-пресету на каждый стиль шапки (classic/centered/minimal)
    for style in ("classic", "centered", "minimal"):
        assert f'data-menu-preset data-nav-style="{style}"' in body


def test_home_builder_get_renders_undo_redo():
    """E.1: панель Undo/Redo + клиентский стек снимков отрисованы в билдере."""
    tenant = TenantFactory(schema_name="public", slug="hbur", name="HBUR")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    assert 'id="home-undo"' in body and 'id="home-redo"' in body  # кнопки
    assert "function snapshot()" in body and "function undo()" in body  # история
    assert "Ctrl+Z" in body  # подсказка клавиш


def test_home_builder_get_renders_device_version_toggle():
    """SE-9f: переключатель версии сайта (Desktop/Tablet/Mobile) с рамкой телефона
    и запоминанием выбора отрисован в билдере."""
    tenant = TenantFactory(schema_name="public", slug="hbdev", name="HBDEV")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    # три устройства как кнопки переключателя
    assert 'data-dev="desktop"' in body
    assert 'data-dev="tablet"' in body
    assert 'data-dev="mobile"' in body
    assert 'id="home-dev-dim"' in body  # габариты выбранного устройства
    assert "function applyDevice" in body  # применение ширины/рамки
    assert "device-frame" in body  # рамка телефона/планшета (CSS + переключение класса)
    assert "sf_preview_device" in body  # выбор запоминается (localStorage)


def test_home_builder_per_device_controls_need_no_mode():
    """SE-9g, переписан ОСОЗНАННО в STU-16c.

    Было: пер-девайс настройки (колонки/скрытие на устройстве) прятал Простой режим,
    а два CSS-правила `[data-mode=basic][data-device=…]` раскрывали их обратно при
    выбранном телефоне/планшете — костыль поверх пряталки.

    Стало: режима Простой/Эксперт в панели нет (решение владельца «оставь только
    эксперт везде»), прятать нечем — значит и раскрывать нечего. Инвариант теперь
    прямой: контролы помечены, видны всегда, версия и подсказка на месте. Замок
    держит именно это, а не исчезнувшие правила.
    """
    tenant = TenantFactory(schema_name="public", slug="hbmlu", name="HBMLU")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    # FB-33 M7d-fs (осознанная переписка): пер-девайс контролов в Студии больше нет
    assert 'data-device-ctl="1"' not in body
    # правил-пряталок и их перекрытий больше нет НИ ОДНОГО (сверяем СЕЛЕКТОР:
    # слово `data-mode=basic` осталось в пояснении, почему правила удалены)
    assert "#bld-root[data-mode=basic]" not in body
    # редактор помечается активной версией (applyDevice → data-device на #bld-root)
    assert 'setAttribute("data-device"' in body
    # подсказка «правишь телефонную версию»
    assert "bld-device-hint" in body


def test_home_builder_media_moved_into_blocks():
    """SE-9b: медиа/действия открываются С БЛОКА — галерея → область gallery-media
    (кнопка на блоке), категория → catalog-add.

    STU-12f (осознанно): запрет на общую область «Медиа» снят — четыре набора форм
    снова живут в ОДНОЙ колонке (решение владельца по ТЗ 12f), но входы остались
    прежними: кнопка на блоке и клик по самому медиа на канве, а имена областей
    (`gallery-media` и т.д.) сохранены на частях аккордеона. Икона рейла не вернулась
    (рейки нет с 12a) — это и проверяем.
    """
    tenant = TenantFactory(schema_name="public", slug="hbmib", name="HBMIB")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    # кнопки рейла «Медиа» по-прежнему нет
    assert 'data-area="media"' not in body
    # части колонки сохраняют прежние имена областей
    assert 'data-bld-area="gallery-media"' in body
    assert 'data-bld-area="catalog-add"' in body
    # кнопка галереи на блоке открывает её область; загрузчик жив (тот же action)
    assert "window.__sfShowArea('gallery-media')" in body
    assert 'value="upload_gallery"' in body
    # глобал-открывашка области с блока
    assert "window.__sfShowArea = function" in body


def test_home_builder_get_renders_edit_on_site_toggle():
    """SE-9d: тумблер «Править на сайте» — явный режим прямой правки на канве
    (текст/раскладка), с запоминанием; выкл → чистое превью."""
    tenant = TenantFactory(schema_name="public", slug="hbeos", name="HBEOS")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    # UC6-6g (перепин): кнопка «Edit» убрана — правка всегда включена.
    assert 'id="bld-edit-toggle"' not in body
    # STU-12a: кнопка «Шаблон» (тоггл шторки) снесена вместе с рейкой — колонка
    # настроек открыта по умолчанию, вход в область — клик по канве/«Seite ▾».
    assert 'id="bld-drawer-toggle"' not in body
    assert "function applyEditMode" in body  # переключение режима
    assert "function styleEditable" in body  # вкл/выкл редактируемости текста
    assert "sf_edit_on" in body  # запоминается (localStorage)
    assert 'id="bld-edit-hint"' in body  # подсказка «кликни текст»
    # в режиме выкл скрываются и ручки drag, и кнопки вставки «+»
    assert "[data-sf-drag],[data-sf-ins]" in body


def test_home_builder_wires_inline_content_edit():
    """Фаза 1 (inline-content): редактор-iframe навешивает правку ТЕКСТА данных
    (имя товара и т.п.) — обработчик [data-edit-model] + карта модель→эндпоинт."""
    tenant = TenantFactory(schema_name="public", slug="hbice", name="HBICE")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    assert "MODEL_EDIT_URLS" in body  # карта модель→URL инлайн-правки
    assert 'querySelectorAll("[data-edit-model]")' in body  # обработчик навешивается
    assert "product-inline-edit" in body or "products/inline-edit" in body  # URL товара
    # режим правки переключает и эти элементы
    assert "[data-edit],[data-cat-edit],[data-edit-model]" in body


def test_home_builder_dynamic_block_rail():
    """SE-9c-1: рейл показывает иконки ВКЛЮЧЁННЫХ блоков; клик → панель блока
    (openBlockPopup). Баннер (hero) не дублируется; репитабл-блоки сюда не попадают."""
    tenant = TenantFactory(schema_name="public", slug="hbrail", name="HBRAIL")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    # UC6-6g (перепин): иконки блоков убраны из рейла — блоки правятся кликом
    # прямо на канве («Шаблон» = только глобальные настройки).
    assert 'class="bld-blk-btn' not in body
    assert 'data-blk="products"' not in body
    assert 'data-blk="hero"' not in body


def test_home_builder_get_renders_block_popup():
    """E.2: попап настроек блока + маркеры cb-row для переноса контролов."""
    tenant = TenantFactory(schema_name="public", slug="hbpop", name="HBPOP")
    # C-блок, чтобы проверить разметку cb-row (попап переносит её реальные контролы).
    views.home_builder_view(
        _request(
            "post", "/dashboard/site/home/", {"action": "add_block", "block_type": "text"}, tenant
        )
    )
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    assert 'id="bld-block-popup"' in body  # контейнер попапа
    assert "function openBlockPopup" in body  # логика переноса контролов
    # FIX баг D: выбор пресета-миниатюры сбрасывает пер-девайс cols/mobile/tablet,
    # иначе старый cols перебивает пресет (выбрал «2 в ряд» — показывало 3).
    assert "/^layout_preset_(.+)$/" in body
    # FIX: openBlockPopup ОБЯЗАН выставлять popupRow, иначе closeBlockPopup не вернёт
    # строку и блоки копятся в попапе (баг «куча настроек других блоков»).
    assert "popupRow = row;" in body
    assert 'class="cb-row' in body and "data-cb-id=" in body  # маркеры C-блока


def test_home_builder_get_renders_inserter():
    """E.3: библиотека блоков инсертера «+» + инъекция зон в превью отрисованы."""
    tenant = TenantFactory(schema_name="public", slug="hbins", name="HBINS")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    assert 'id="bld-inserter"' in body  # библиотека блоков
    assert 'class="bld-ins-btn' in body  # кнопки типов
    assert "function submitInsert" in body  # add_block с add_after
    assert "data-sf-ins" in body  # инъекция зоны «+» в превью


def test_home_builder_get_renders_canvas_drag():
    """E.4: drag-on-canvas — инъекция ручек + перенос порядка в редактор."""
    tenant = TenantFactory(schema_name="public", slug="hbdrag", name="HBDRAG")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    assert "function moveBlock" in body  # маппинг порядка в order-инпуты
    assert "data-sf-drag" in body  # инъекция ручки на блок превью


def test_home_builder_inserter_lists_block_templates():
    """SE-4c: инсертер «+» предлагает вставить сохранённый блок-шаблон в позицию."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbinstpl",
        name="HBINSTPL",
        site_config={
            "block_templates": {
                "tplA": {"key": "text", "label": "Greeting", "data": {"title": "Hi"}}
            }
        },
    )
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'class="bld-ins-tpl' in body and 'data-tpl="tplA"' in body  # кнопка вставки шаблона
    assert "function submitInsertTemplate" in body  # use_block_template + insert_after
    assert "showDropLine" in body  # SE-4c: индикатор позиции при перетаскивании


def test_home_builder_saves_design():
    """M20f/STU-12g: билдер сохраняет ТОЛЬКО стиль баннера.

    Шрифт (site_config) и акцент (Tenant.primary_color) переехали на экран
    «Design des Shops» — Студия их больше не пишет и, главное, не роняет.
    """
    tenant = TenantFactory(
        schema_name="public",
        slug="hbd",
        name="HBD",
        site_config={"sections": [{"key": "hero", "enabled": True}]},
        primary_color="#000000",
    )
    data = {
        "order_hero": "1",
        "enabled_hero": "on",
        "font": "serif",
        "hero_accent": "on",
        "accent": "#ff8800",
        "storefront_root": "home",
    }
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    tenant.refresh_from_db()
    cfg = siteconfig.normalize(tenant.site_config)
    # STU-19e-3: the banner style is set in the cabinet (Seitenvorlagen) — a Studio
    # POST cannot change it
    assert cfg["hero_style"] == "plain"
    assert cfg["font"] == "system", "шрифт из POST Студии игнорируется"
    assert tenant.primary_color == "#000000", "акцент правится на экране Design"


def test_home_builder_saves_content_sections():
    """M20d: контент-секции (CTA/FAQ/Testimonials) правятся прямо в билдере."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbc",
        name="HBC",
        site_config={"sections": [{"key": "cta", "enabled": True}]},
    )
    data = {
        # STU-12e (осознанно): поля контент-секций переехали в строки своих секций, а
        # парсер пишет все 11 ключей без presence-гарда → он гейтится сентинелом формы.
        "content_sections_present": "1",
        "enabled_cta": "on",
        "order_cta": "1",
        "cta_title": "Jetzt buchen",
        "cta_button_label": "Termin",
        "cta_button_url": "/termin/",
        "faq_text": "Parkplatz? | Ja, direkt davor.",
        "testimonials_text": "Anna | Top!",
    }
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["cta"]["title"] == "Jetzt buchen" and cfg["cta"]["button_url"] == "/termin/"
    assert cfg["faq"] == [{"q": "Parkplatz?", "a": "Ja, direkt davor."}]
    assert cfg["testimonials"] == [{"name": "Anna", "text": "Top!"}]


def test_home_builder_saves_visual_radius_from_slider():
    """SE-3d: точное значение радиуса (Эксперт, slider) сохраняется и клампится."""
    tenant = TenantFactory(schema_name="public", slug="hbvr", name="HBVR")
    data = {"order_products": "1", "enabled_products": "on", "visual_radius_px_products": "12"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    v = siteconfig.section_visual(cfg, "products")
    assert v["radius"] == 12 and v["shadow"] is False


def test_home_builder_visual_radius_clamped():
    """SE-3d: радиус за пределами 0..24 клампится (slider не должен пробить лимит)."""
    tenant = TenantFactory(schema_name="public", slug="hbvc", name="HBVC")
    data = {"order_products": "1", "enabled_products": "on", "visual_radius_px_products": "999"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    assert siteconfig.section_visual(cfg, "products")["radius"] == 24


def test_home_builder_visual_radius_basic_toggle_fallback():
    """SE-3d: без slider basic-тоггл «Round corners» (on) даёт выраженные 16px."""
    tenant = TenantFactory(schema_name="public", slug="hbvt", name="HBVT")
    data = {"order_products": "1", "enabled_products": "on", "visual_radius_products": "on"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    assert siteconfig.section_visual(cfg, "products")["radius"] == 16


def test_home_builder_visual_radius_default_zero():
    """SE-3d: без visual-полей радиус=0 (= «не переопределять», без регрессии вида)."""
    tenant = TenantFactory(schema_name="public", slug="hbv0", name="HBV0")
    data = {"order_products": "1", "enabled_products": "on"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    v = siteconfig.section_visual(cfg, "products")
    assert v["radius"] == 0 and v["shadow"] is False


def test_home_builder_saves_visual_shadow():
    """SE-3d: чекбокс тени сохраняется (Эксперт)."""
    tenant = TenantFactory(schema_name="public", slug="hbvs", name="HBVS")
    data = {"order_products": "1", "enabled_products": "on", "visual_shadow_products": "on"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    assert siteconfig.section_visual(cfg, "products")["shadow"] is True


def test_home_builder_renders_visual_controls_without_a_mode_toggle():
    """SE-3d + STU-16c (осознанная переписка SE-1f).

    Тумблер Обычный/Эксперт снесён (решение владельца «оставь только эксперт
    везде»), вместе с ним ушёл и localStorage-ключ режима. Визуальные контролы
    блока это НЕ затронуло — они и были смыслом строки; замок теперь про них.
    """
    tenant = TenantFactory(schema_name="public", slug="hbmt", name="HBMT")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    assert 'id="bld-mode-basic"' not in body and 'id="bld-mode-expert"' not in body
    assert "sf_editor_mode" not in body  # ключ режима больше не хранится
    # FB-33 M7d-fs (осознанная переписка): визуальных контролов в Студии нет — «Feinschliff» снят
    assert 'name="visual_radius_products"' not in body
    assert 'name="visual_radius_px_products"' not in body
    assert 'name="visual_shadow_products"' not in body


def test_home_builder_get_renders_move_buttons():
    """SE-1c: дружелюбные кнопки перемещения ↑▼ (работают и в обычном режиме)."""
    tenant = TenantFactory(schema_name="public", slug="hbmv", name="HBMV")
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    assert 'class="blk-up' in body and 'class="blk-down' in body  # кнопки в строке блока
    assert "function moveByOrder" in body  # value-based перестановка
    assert "function sortListByOrderValue" in body  # синхрон DOM-списка


def test_home_builder_get_renders_preview_page_switcher():
    """UC6-1b (перепин SE-2a-1): селектор страниц из тулбара УБРАН (фидбэк
    владельца — «уже всё редактируется»); скоуп панели ведёт карта PAGE_GROUPS
    по фактическому пути кадра."""
    tenant = TenantFactory(
        schema_name="public", slug="hbpg", name="HBPG", enabled_modules=["catalog", "stays"]
    )
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    assert 'id="home-prev-page"' not in body  # селектор убран (UC6-1b)
    assert "var PAGE_GROUPS = {" in body  # карта путь → группа
    assert "function previewUrl" in body  # URL превью текущей страницы
    assert "/sortiment/" in body or "/unterkunft/" in body  # лендинг архетипа в карте


def test_home_builder_get_renders_landing_inspectors():
    """SE-2a-2/SE-2b-1: per-page инспекторы лендингов (каталог/события/номера)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbcat",
        name="HBCAT",
        enabled_modules=["catalog", "events", "stays"],
    )
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    # STU-19f-2 (осознанно): сетки — в кабинете; в Студии блок страницы + сводка
    assert 'data-page-key="catalog"' in body and 'name="catalog_preset"' not in body
    assert 'data-page-key="events"' in body and 'name="events_preset"' not in body
    assert 'data-page-key="stay_rooms"' in body and 'name="stay_preset"' not in body
    assert body.count("data-stu19-summary") >= 3


def test_home_builder_saves_landing_layouts():
    """STU-19f-2 (осознанно): Save Студии раскладки лендингов НЕ пишет — их пишет кабинет."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbcl",
        name="HBCL",
        enabled_modules=["catalog", "events", "stays"],
    )
    data = {"catalog_preset": "cols2", "events_preset": "cols3", "stay_preset": "cols4"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    tenant.refresh_from_db()
    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["catalog_layout"]["preset"] != "cols2"
    assert (cfg.get("events_index_layout") or {}).get("preset") != "cols3"
    assert (cfg.get("stay_index_layout") or {}).get("preset") != "cols4"


def test_home_builder_get_renders_services_landing_inspector():
    """UB1-1: per-page инспектор листинга услуг (/termin/) с опцией «Standard»."""
    tenant = TenantFactory(
        schema_name="public", slug="hbsvc", name="HBSVC", enabled_modules=["booking"]
    )
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    assert 'data-page-key="services"' in body and 'name="service_preset"' not in body
    assert 'booking: "services"' in body  # SCOPE_PAGE_KEY: группа /termin/ → его page-block


def test_home_builder_saves_and_reverts_service_layout():
    """UB1-1: пресет услуг сохраняется; «Standard» удаляет ключ (легаси-грид).

    STU-19f-2 (осознанно): пишет кабинет (`page_settings.write`); Save Студии ключ не трогает.
    """
    from apps.core import page_settings

    tenant = TenantFactory(
        schema_name="public", slug="hbsl", name="HBSL", enabled_modules=["booking"]
    )
    page_settings.write(tenant, "service_layout", "cols3")
    assert siteconfig.normalize(tenant.site_config)["service_index_layout"]["preset"] == "cols3"
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"service_preset": ""}, tenant)
    )
    tenant.refresh_from_db()
    assert tenant.site_config["service_index_layout"]["preset"] == "cols3"
    page_settings.write(tenant, "service_layout", "")
    assert "service_index_layout" not in siteconfig.normalize(tenant.site_config)


def test_home_builder_get_renders_event_detail_inspector():
    """SE-2b-2: on-canvas инспектор порядка/видимости секций детальной события."""
    tenant = TenantFactory(
        schema_name="public", slug="hbed", name="HBED", enabled_modules=["events"]
    )
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    assert 'data-page-key="event_detail"' in body  # клик-цель инспектора
    # FB-31 P6 (осознанно): разделы — ссылкой в «Seitenaufbau», ручек в Студии нет
    assert 'name="ed_order_faq"' not in body and "?seite=event" in body


def test_home_builder_get_includes_event_detail_preview_page():
    """SE-2b-2: переключатель превью включает конкретное событие (детальную на канве)."""
    from datetime import timedelta

    from django.urls import reverse
    from django.utils import timezone

    from apps.events.models import Event

    tenant = TenantFactory(
        schema_name="public", slug="hbep", name="HBEP", enabled_modules=["events"]
    )
    ev = Event.objects.create(
        title="Konzert",
        starts_at=timezone.now() + timedelta(days=5),
        status=Event.STATUS_PUBLISHED,
        capacity=10,
    )
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    body = resp.content.decode()
    assert reverse("storefront-event", args=[ev.pk]) in body  # опция превью события


def test_home_builder_saves_event_detail_order():
    """SE-2b-2: порядок/видимость секций детальной события сохраняются с канвы."""
    tenant = TenantFactory(
        schema_name="public", slug="hbeo", name="HBEO", enabled_modules=["events"]
    )
    data = {
        "order_hero": "1",
        "enabled_hero": "on",
        "ed_order_faq": "1",
        "ed_visible_faq": "on",
        "ed_order_for_whom": "2",
        "ed_visible_for_whom": "on",
        "ed_order_idea": "3",  # ed_visible_idea не прислан → скрыта
    }
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    # FB-31 P6 (осознанно, решение владельца): разделы деталей правит только «Seitenaufbau»
    cfg = siteconfig.normalize(tenant.site_config)
    assert siteconfig.event_detail_order(cfg) == siteconfig.event_detail_order(
        siteconfig.normalize({})
    )


def test_home_builder_renders_product_detail_inspector():
    """Редактор видимости опц. секций детальной товара (group=catalog_detail)."""
    tenant = TenantFactory(
        schema_name="public", slug="hbpd", name="HBPD", enabled_modules=["catalog"]
    )
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'data-page-key="product_detail"' in body  # клик-цель инспектора детальной товара
    assert 'name="pd_visible_reviews"' not in body and 'name="pd_present"' not in body  # P6
    assert "?seite=product" in body


def test_home_builder_saves_product_detail_hidden():
    """Снятые галочки секций детальной товара → попадают в hidden (presence-guard)."""
    tenant = TenantFactory(
        schema_name="public", slug="hbps", name="HBPS", enabled_modules=["catalog"]
    )
    data = {
        "order_hero": "1",
        "enabled_hero": "on",
        "pd_present": "1",
        "pd_visible_description": "on",
        "pd_visible_info": "on",
        # reviews/related не присланы → скрыты
    }
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    # FB-31 P6 (осознанно): Студия разделы товара больше не пишет
    assert siteconfig.product_detail_hidden(siteconfig.normalize(tenant.site_config)) == set()


def test_home_builder_renders_service_stay_inspector():
    """UA4-1 slice C: инспектор видимости секций детальной услуги и номера."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbss",
        name="HBSS",
        enabled_modules=["catalog"],
        disabled_modules=[],
    )
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    # FB-31 P6 (осознанно): разделы услуги/номера — ссылкой в «Seitenaufbau»
    assert 'data-page-key="service_detail"' in body and "?seite=service" in body
    assert 'data-page-key="stay_detail"' in body and "?seite=stay" in body
    assert 'name="sd_present"' not in body and 'name="std_present"' not in body


def test_home_builder_saves_service_stay_detail_hidden():
    """UA4-1 slice C: снятые галочки секций детали услуги/номера → hidden (presence-guard)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbss2",
        name="HBSS2",
        enabled_modules=["catalog"],
        disabled_modules=[],
    )
    data = {
        "order_hero": "1",
        "enabled_hero": "on",
        "sd_present": "1",
        "sd_visible_description": "on",
        "sd_visible_attributes": "on",
        "sd_visible_faq": "on",
        "sd_visible_team": "on",
        # sd_visible_reviews не прислан → скрыт
        "std_present": "1",
        "std_visible_description": "on",
        "std_visible_amenities": "on",
        "std_visible_reviews": "on",
        # std_visible_similar не прислан → скрыт
    }
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    # FB-31 P6 (осознанно): Студия разделы услуги/номера больше не пишет
    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["service_detail"] == siteconfig.normalize({})["service_detail"]
    assert cfg["stay_detail"] == siteconfig.normalize({})["stay_detail"]


def test_home_builder_save_without_service_inspector_keeps_service_detail():
    """Presence-guard: POST без sd_present не трогает service_detail (не скрывает всё)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbss3",
        name="HBSS3",
        enabled_modules=["catalog"],
        disabled_modules=[],
        site_config={"service_detail": {"hidden": ["faq"]}},
    )
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"order_hero": "1", "enabled_hero": "on"}, tenant)
    )
    assert siteconfig.detail_section_hidden(
        siteconfig.normalize(tenant.site_config), "booking"
    ) == {"faq"}  # не затёрто


def test_home_builder_saves_catalog_show_filters():
    """STU-19f-4 (осознанно): «показывать фильтры» пишет кабинет; Save Студии — даже с
    прежним сентинелом cf_present — значение не меняет."""
    from apps.core import page_settings

    tenant = TenantFactory(
        schema_name="public", slug="hbcf", name="HBCF", enabled_modules=["catalog"]
    )
    page_settings.write(tenant, "catalog_filters", "0")
    base = {"order_hero": "1", "enabled_hero": "on", "cf_present": "1"}
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {**base, "catalog_show_filters": "on"}, tenant)
    )
    tenant.refresh_from_db()
    assert siteconfig.normalize(tenant.site_config)["catalog_show_filters"] is False
    page_settings.write(tenant, "catalog_filters", "1")
    assert siteconfig.normalize(tenant.site_config)["catalog_show_filters"] is True


def test_home_builder_saves_catalog_sort_and_subcats_first():
    """STU-19f-4 (осознанно): сортировка и «подкатегории первыми» — в кабинете; мусор отвергается."""
    from apps.core import page_settings

    tenant = TenantFactory(
        schema_name="public", slug="hbcs", name="HBCS", enabled_modules=["catalog"]
    )
    page_settings.write(tenant, "catalog_sort", "price_desc")
    page_settings.write(tenant, "catalog_subcats", "0")
    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["catalog_sort"] == "price_desc" and cfg["catalog_subcats_first"] is False
    with pytest.raises(page_settings.PageSettingError):
        page_settings.write(tenant, "catalog_sort", "zzz")
    views.home_builder_view(
        _request(
            "post",
            "/dashboard/site/home/",
            {"cf_present": "1", "catalog_sort": "newest", "catalog_subcats_first": "on"},
            tenant,
        )
    )
    tenant.refresh_from_db()
    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["catalog_sort"] == "price_desc" and cfg["catalog_subcats_first"] is False


def test_home_builder_saves_cart_show_upsell():
    """STU-19f-4 (осознанно): кросс-селл корзины — в кабинете; Save Студии его не трогает."""
    from apps.core import page_settings

    tenant = TenantFactory(
        schema_name="public", slug="hbcu", name="HBCU", enabled_modules=["catalog"]
    )
    page_settings.write(tenant, "cart_upsell", "0")
    views.home_builder_view(
        _request(
            "post",
            "/dashboard/site/home/",
            {"order_hero": "1", "cart_present": "1", "cart_show_upsell": "on"},
            tenant,
        )
    )
    tenant.refresh_from_db()
    assert siteconfig.normalize(tenant.site_config)["cart_show_upsell"] is False


def test_home_builder_save_without_pd_inspector_keeps_product_detail():
    """Presence-guard: POST без pd_present не трогает product_detail (не скрывает всё)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbpk",
        name="HBPK",
        enabled_modules=["catalog"],
        site_config={"product_detail": {"hidden": ["reviews"]}},
    )
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"order_hero": "1", "enabled_hero": "on"}, tenant)
    )
    hidden = siteconfig.product_detail_hidden(siteconfig.normalize(tenant.site_config))
    assert hidden == {"reviews"}  # сохранено, не сброшено


def test_home_builder_save_without_inspector_keeps_event_detail():
    """SE-2b-2 presence-guard: POST без ed_-полей не скрывает все секции детальной."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbeg",
        name="HBEG",
        enabled_modules=["events"],
        site_config={"event_detail": {"order": ["faq"], "hidden": ["idea"]}},
    )
    data = {"order_hero": "1", "enabled_hero": "on"}  # инспектор не прислан
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    order = siteconfig.event_detail_order(cfg)
    assert order[0] == "faq" and "idea" not in order  # сохранённый порядок цел


def test_home_builder_add_category_creates_live_category():
    """SE-2c-1: мини-форма «+ Kategorie» создаёт живую категорию (видимую на витрине)."""
    from apps.catalog.models import Category

    tenant = TenantFactory(schema_name="public", slug="hbac", name="HBAC")
    data = {"action": "add_category", "name_de": "Brot"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cat = Category.objects.get(slug="brot")
    assert cat.name["de"] == "Brot" and cat.is_active is True  # сразу видима


def test_home_builder_add_category_under_parent():
    """SE-2c-1: можно создать подкатегорию, указав родителя в мини-форме."""
    from apps.catalog.models import Category

    tenant = TenantFactory(schema_name="public", slug="hbacp", name="HBACP")
    parent = Category.objects.create(name={"de": "Backwaren"}, slug="backwaren")
    data = {"action": "add_category", "name_de": "Brot", "parent": str(parent.pk)}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    assert Category.objects.get(slug="brot").parent_id == parent.pk


def test_home_builder_add_category_invalid_name():
    """SE-2c-1: пустое имя → категория не создаётся, без 500."""
    from apps.catalog.models import Category

    tenant = TenantFactory(schema_name="public", slug="hbaci", name="HBACI")
    resp = views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"action": "add_category", "name_de": ""}, tenant)
    )
    assert resp.status_code == 302
    assert Category.objects.count() == 0


def test_home_builder_get_renders_add_category_form():
    """SE-2c-1: форма быстрого создания категории отрисована при активном каталоге."""
    tenant = TenantFactory(schema_name="public", slug="hbacf", name="HBACF")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'value="add_category"' in body and 'name="name_de"' in body


def test_home_builder_saves_section_visual_padding():
    """SE-3d: пер-секционный отступ карточек сохраняется в visual.padding."""
    tenant = TenantFactory(schema_name="public", slug="hbsvp", name="HBSVP")
    data = {"order_products": "1", "enabled_products": "on", "visual_padding_products": "8"}
    views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    cfg = siteconfig.normalize(tenant.site_config)
    assert siteconfig.section_visual(cfg, "products")["padding"] == 8


def test_home_builder_saves_per_device_columns():
    """SE-3c: пер-девайс число колонок секции (📱/▭/🖥) сохраняется в layout."""
    tenant = TenantFactory(schema_name="public", slug="hbpd", name="HBPD")
    data = {
        "order_products": "1",
        "enabled_products": "on",
        "layout_preset_products": "cols4",
        "mobile_products": "1",
        "tablet_products": "3",
        "cols_products": "4",
    }
    views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    cfg = siteconfig.normalize(tenant.site_config)
    lay = siteconfig.section_layout(cfg, "products")
    assert lay["mobile"] == 1 and lay["tablet"] == 3 and lay["cols"] == 4
    assert "sm:grid-cols-3" in siteconfig.grid_class_string(lay)  # планшет = 3


def test_home_builder_get_renders_per_device_columns():
    """SE-3c → FB-33 M7d-fs (осознанная переписка): полей пер-девайс колонок в Студии нет."""
    tenant = TenantFactory(schema_name="public", slug="hbpdg", name="HBPDG")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'name="tablet_products"' not in body and 'name="mobile_products"' not in body


def test_home_builder_get_renders_micro_templates():
    """SE-3a → FB-33 M7d-fs (осознанная переписка): «Quick styles» из Студии сняты вместе с «Feinschliff»."""
    tenant = TenantFactory(schema_name="public", slug="hbmt2", name="HBMT2")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'class="mt-btn' not in body and ".mt-btn" not in body


def test_home_builder_get_renders_apply_all_landings():
    """SE-2d-4: действие «применить раскладку ко всем лендингам».

    STU-19f-2 (осознанно): сетки ушли в кабинет — действие снято вместе с ними.

    LAY-1c (осознанная переписка): у действия БОЛЬШЕ НЕТ своего селектора пресета —
    он был вторым писателем тех же ключей раскладки, со своим (усечённым) набором
    вариантов, и «применить» молча сбрасывало прайс-вид каталога. Источник значения
    теперь один: контрол раскладки открытой страницы.
    """
    tenant = TenantFactory(
        schema_name="public",
        slug="hbaa",
        name="HBAA",
        enabled_modules=["catalog", "events", "stays"],
    )
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'id="apply-all-landings"' not in body
    assert 'id="apply-all-preset"' not in body, "второй селектор раскладки вернулся"
    assert 'name="catalog_preset"' not in body  # сетка — в кабинете (STU-19f-2)


def test_site_url_is_redirect_to_studio_and_touches_nothing():
    """W11-5: страница «Site» умерла — её POST-ветки сохранения тоже. Старый адрес
    остаётся 302 на Studio и конфиг не трогает (раньше форма «Site» могла погасить
    композицию — регрессия S2b, теперь пути записи там просто нет)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="sv",
        name="SV",
        site_config={
            "sections": [{"key": "archetypes", "enabled": True}],
            "archetypes": {"catalog": {"label": "Speisekarte", "blurb": "", "hidden": False}},
        },
    )
    before = dict(tenant.site_config)
    resp = views.site_view(_request("post", "/dashboard/site/", {}, tenant))
    assert resp.status_code == 302
    assert resp["Location"] == "/dashboard/site/home/"
    assert tenant.site_config == before


def test_all_editor_entrypoints_survive_freely_edited_config():
    """Обкатка (B): ни одна страница редактора не падает (как падала «Site», prod 500),
    если владелец «свободно» собрал главную — контент-блоки (text/image) + включённые
    секции + галерея + hero. Все GET-вью редактора → 200."""
    tenant = TenantFactory(
        schema_name="public",
        slug="svall",
        name="SVALL",
        site_config={
            "hero_title": "Willkommen",
            "sections": [
                {"key": "products", "enabled": True},
                {"key": "gallery", "enabled": True},
                {"key": "faq", "enabled": True},
                {
                    "key": "text",
                    "id": "t1",
                    "enabled": True,
                    "data": {"title": "Hi", "text": "Welt"},
                },
                {"key": "image", "id": "i1", "enabled": True, "data": {}},
            ],
            "gallery": [{"id": "g1", "url": "https://img.test/a.jpg", "width": 8, "height": 6}],
            "faq": [{"q": "Frage?", "a": "Antwort"}],
        },
    )
    # W11-5: site_view — редирект (не страница), в цикле GET-200 ему не место.
    # STU-5: pages_view тоже стал редиректом (настройки переехали в уровень
    # «эта страница» Студии) — из цикла GET-200 убран осознанно.
    for view in (
        views.home_builder_view,
        views.menu_builder_view,
        views.sections_view,
    ):
        resp = view(_request("get", "/dashboard/site/", tenant=tenant))
        assert resp.status_code == 200, f"{view.__name__} → {resp.status_code}"


def test_builder_survives_repeatable_block_in_config():
    """Регрессия (prod 500): страница редактора строила sections как labels[s['key']]
    БЕЗ защиты. Если в config['sections'] есть repeatable-блок (text/image/…, добавлен
    инсертером «+») — ключа нет в SECTIONS → KeyError → 500. Неизвестные/repeatable
    ключи должны пропускаться → 200 (W11-5: проверяем на живом экране — Studio)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="svrb",
        name="SVRB",
        site_config={
            "sections": [
                {"key": "products", "enabled": True},
                {"key": "text", "id": "blk1", "enabled": True, "data": {"title": "Hi"}},
            ],
        },
    )
    resp = views.home_builder_view(_request("get", "/dashboard/site/home/", tenant=tenant))
    assert resp.status_code == 200


def test_home_builder_save_block_as_template():
    """SE-4a: сохранить C-блок как многоразовый шаблон (данные из POST)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbsbt",
        name="HBSBT",
        site_config={
            "sections": [{"key": "text", "id": "blk1", "enabled": True, "data": {"title": "Hi"}}]
        },
    )
    data = {
        "action": "save_block_template:blk1",
        "cb_type_blk1": "text",
        "cb_blk1_title": "Hi",
        "cb_blk1_body": "X",
        "tpl_label_blk1": "Greeting",
    }
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    bt = siteconfig.normalize(tenant.site_config)["block_templates"]
    assert len(bt) == 1
    t = next(iter(bt.values()))
    assert t["key"] == "text" and t["label"] == "Greeting" and t["data"]["title"] == "Hi"


def test_home_builder_use_block_template_inserts_copy():
    """SE-4a: вставка из шаблона создаёт новый C-блок с теми же данными."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbubt",
        name="HBUBT",
        site_config={
            "block_templates": {"tplA": {"key": "text", "label": "G", "data": {"title": "Hi"}}}
        },
    )
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"action": "use_block_template:tplA"}, tenant)
    )
    cfg = siteconfig.normalize(tenant.site_config)
    inserted = [s for s in cfg["sections"] if s["key"] == "text" and s.get("id")]
    assert any(s["data"].get("title") == "Hi" for s in inserted)


def test_home_builder_delete_block_template():
    """SE-4a: удаление шаблона из библиотеки."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbdbt",
        name="HBDBT",
        site_config={
            "block_templates": {"tplA": {"key": "text", "label": "G", "data": {"title": "Hi"}}}
        },
    )
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"action": "delete_block_template:tplA"}, tenant)
    )
    assert siteconfig.normalize(tenant.site_config)["block_templates"] == {}


def test_home_builder_get_renders_block_template_library():
    """SE-4a: библиотека сохранённых шаблонов отрисована (вставить/удалить)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbbtl",
        name="HBBTL",
        site_config={
            "block_templates": {
                "tplA": {"key": "text", "label": "Greeting", "data": {"title": "Hi"}}
            }
        },
    )
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert "use_block_template:tplA" in body and "Greeting" in body


@pytest.mark.xfail(strict=True, reason="23h: hide_* старой вкладки ещё пишут hidden_on (Л71)")
def test_home_builder_ignores_old_hide_fields_and_keeps_hidden_on():
    """FB-33 ст.23 23h (Л71, осознанная переписка SE-3c-mid): «скрыть на…» правит только окно
    блока («Zeigen auf»); чекбоксы 📱/▭/🖥 старой вкладки Студии игнорируются, сохранённое живо."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbho",
        name="HBHO",
        site_config={"sections": [{"key": "products", "enabled": True, "hidden_on": ["tablet"]}]},
    )
    data = {
        "order_products": "1",
        "enabled_products": "on",
        "hide_mobile_products": "on",
        "hide_desktop_products": "on",
    }
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    products = next(s for s in cfg["sections"] if s["key"] == "products")
    assert products["hidden_on"] == ["tablet"]


def test_home_builder_get_renders_hidden_on_checkboxes():
    """SE-3c-mid → FB-33 M7d-fs (осознанная переписка): чекбоксов скрытия в Студии нет; сохранённое
    `hidden_on` продолжает действовать (замок — test_fb33_stack20d_m7dfs)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbhog",
        name="HBHOG",
        site_config={"sections": [{"key": "products", "enabled": True, "hidden_on": ["mobile"]}]},
    )
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'name="hide_mobile_products"' not in body
    assert 'name="hide_tablet_products"' not in body
    assert 'name="hide_desktop_products"' not in body


def test_home_builder_save_page_template_snapshots_layout():
    """SE-4b: «сохранить страницу как шаблон» делает снимок текущей компоновки из POST."""
    tenant = TenantFactory(schema_name="public", slug="hbspt", name="HBSPT", site_config={})
    data = {
        "action": "save_page_template",
        "page_tpl_label": "Mein Layout",
        "order_hero": "1",
        "enabled_hero": "on",
        "order_products": "2",  # без enabled_ — FB-27 R8: в снимке как сохранено
    }
    saved = {s["key"]: s["enabled"] for s in siteconfig.normalize(tenant.site_config)["sections"]}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    pts = siteconfig.normalize(tenant.site_config)["page_templates"]
    assert len(pts) == 1
    pt = next(iter(pts.values()))
    assert pt["label"] == "Mein Layout"
    by_key = {s["key"]: s for s in pt["sections"]}
    # FB-27 R8 (осознанная переписка): снимок — сохранённая компоновка, а не галочки формы
    assert {k: v["enabled"] for k, v in by_key.items()} == saved


def test_home_builder_use_page_template_replaces_sections():
    """SE-4b: применение шаблона ЗАМЕНЯЕТ весь набор секций снимком."""
    snapshot = [
        {"key": "hero", "enabled": False},
        {"key": "events", "enabled": True},
    ]
    tenant = TenantFactory(
        schema_name="public",
        slug="hbupt",
        name="HBUPT",
        site_config={"page_templates": {"ptA": {"label": "L", "sections": snapshot}}},
    )
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"action": "use_page_template:ptA"}, tenant)
    )
    cfg = siteconfig.normalize(tenant.site_config)
    by_key = {s["key"]: s for s in cfg["sections"]}
    assert by_key["hero"]["enabled"] is False
    assert by_key["events"]["enabled"] is True


def test_home_builder_delete_page_template():
    """SE-4b: удаление шаблона страницы из библиотеки."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbdpt",
        name="HBDPT",
        site_config={"page_templates": {"ptA": {"label": "L", "sections": []}}},
    )
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"action": "delete_page_template:ptA"}, tenant)
    )
    assert siteconfig.normalize(tenant.site_config)["page_templates"] == {}


def test_home_builder_get_renders_page_template_library():
    """SE-4b: GET рендерит библиотеку шаблонов страниц (применить/удалить) + кнопку сохранения."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbptl",
        name="HBPTL",
        site_config={"page_templates": {"ptA": {"label": "Klassisch", "sections": []}}},
    )
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert "use_page_template:ptA" in body and "Klassisch" in body
    assert 'value="save_page_template"' in body


def test_home_builder_save_creates_history_snapshot():
    """SE-5b: явное «Сохранить» кладёт предыдущую опубликованную версию в историю."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbhist",
        name="HBHIST",
        site_config={"hero_title": "Erste Version"},
    )
    data = {"order_hero": "1", "enabled_hero": "on"}
    views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    cfg = siteconfig.normalize(tenant.site_config)
    assert len(cfg["history"]) == 1
    assert cfg["history"][0]["config"]["hero_title"] == "Erste Version"


def test_home_builder_two_saves_keep_newest_first():
    """SE-5b: вторая публикация добавляет запись; новейшая — первая. Меняем заголовок
    секции (title_events — поле, которое реально пишет этот POST)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbhist2",
        name="HBHIST2",
        site_config={"section_titles": {"events": "V1"}},
    )
    views.home_builder_view(
        _request(
            "post", "/dashboard/site/home/", {"enabled_events": "on", "title_events": "V2"}, tenant
        )
    )
    views.home_builder_view(
        _request(
            "post", "/dashboard/site/home/", {"enabled_events": "on", "title_events": "V3"}, tenant
        )
    )
    hist = siteconfig.normalize(tenant.site_config)["history"]
    # перед 2-й публикацией было V2, перед 1-й — V1
    assert hist[0]["config"]["section_titles"]["events"] == "V2"
    assert hist[1]["config"]["section_titles"]["events"] == "V1"


def test_home_builder_restore_version_swaps_config():
    """SE-5b: restore_version меняет конфиг на снимок, текущий уходит в историю (undoable)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbrest",
        name="HBREST",
        site_config={
            "hero_title": "Current",
            "history": [{"ts": "2026-01-01T00:00", "config": {"hero_title": "Alt"}}],
        },
    )
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"action": "restore_version:0"}, tenant)
    )
    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["hero_title"] == "Alt"  # откатились
    assert cfg["history"][0]["config"]["hero_title"] == "Current"  # текущий — undoable


def test_b3a_restore_of_a_pre_migration_version_keeps_its_template_as_rows():
    """FB-31.7 B3a: версия до переноса (шаблон старым кодом, строк нет) при откате переносится
    в строки — после снятия чтения кодов (B3b) вид откаченной версии тот же."""
    from apps.core import page_axes_residue

    tenant = TenantFactory(
        schema_name="public",
        slug="hbrestb3",
        name="HBRESTB3",
        site_config={
            "history": [{"ts": "2026-01-01T00:00", "config": {"catalog_page_style": "regale"}}]
        },
    )
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"action": "restore_version:0"}, tenant)
    )
    cfg = siteconfig.normalize(tenant.site_config)
    assert siteconfig.page_template_code(cfg, "catalog_page_style") == "regale"
    bare = siteconfig.normalize(page_axes_residue.strip_site_codes(tenant.site_config))
    assert siteconfig.page_template_code(bare, "catalog_page_style") == "regale", "держат строки"


def test_home_builder_restore_invalid_index_noop():
    """SE-5b: невалидный индекс отката — без изменений."""
    tenant = TenantFactory(
        schema_name="public", slug="hbrest2", name="HBREST2", site_config={"hero_title": "Keep"}
    )
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"action": "restore_version:9"}, tenant)
    )
    assert siteconfig.normalize(tenant.site_config)["hero_title"] == "Keep"


def test_home_builder_get_renders_history():
    """SE-5b: GET рендерит список версий с кнопкой Restore."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbhistg",
        name="HBHISTG",
        site_config={"history": [{"ts": "2026-06-28T15:30", "config": {"hero_title": "X"}}]},
    )
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert "restore_version:0" in body and "2026-06-28" in body


def test_home_builder_get_restores_db_draft():
    """SE-5b-2: при наличии `_draft` в БД редактор открывается на черновике + сидит сессию."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbdraft",
        name="HBDRAFT",
        site_config={
            "section_titles": {"events": "Published"},
            "_draft": {"section_titles": {"events": "DraftTitle"}},
            "_draft_ts": "2026-06-28T15:00",
        },
    )
    req = _request("get", "/dashboard/site/home/", tenant=tenant)
    body = views.home_builder_view(req).content.decode()
    assert "DraftTitle" in body  # форма открылась на черновике, не на опубликованном
    # сессия засеяна черновиком → превью ?preview=1 покажет то же
    assert (
        req.session.get("site_preview_draft", {}).get("section_titles", {}).get("events")
        == "DraftTitle"
    )


def test_home_builder_save_clears_db_draft():
    """SE-5b-2: явное «Сохранить» публикует и очищает `_draft` (normalize дропает служебное)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbdraftc",
        name="HBDRAFTC",
        site_config={"_draft": {"hero_title": "WIP"}, "_draft_ts": "t"},
    )
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"order_hero": "1", "enabled_hero": "on"}, tenant)
    )
    tenant.refresh_from_db()
    assert "_draft" not in tenant.site_config and "_draft_ts" not in tenant.site_config


def test_home_builder_se6_fullscreen_overlay_shell():
    """SE-6: билдер — полноэкранный overlay (#bld-root fixed) + шторка-инспектор с тогглом."""
    tenant = TenantFactory(schema_name="public", slug="hbse6", name="HBSE6")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'id="bld-root"' in body  # полноэкранный корень
    assert 'id="bld-drawer-toggle"' not in body  # STU-12a: тоггла нет, колонка открыта сама
    assert 'id="bld-drawer-close"' in body  # ✕ закрыть шторку
    assert 'id="bld-editor-pane"' in body  # шторка-инспектор (id сохранён → JS работает)
    assert 'id="home-prev-frame"' in body  # канвас-iframe сохранён
    assert 'id="bld-tab-editor"' not in body  # старый сплит-таб Редактор/Превью убран


def test_home_builder_double_buffered_canvas_swap():
    """Канва без видимой перезагрузки: push() обновляет превью через скрытый
    iframe-буфер (swapPreview), а не навигацией видимого кадра; инструментатор
    именован (instrumentFrame) и гейтит не-http документы (about:blank травил
    previewPath → буфер запрашивал blank?preview=1). Замок на механику —
    план docs/editor-live-inplace-plan-2026-07-12.md §5."""
    tenant = TenantFactory(schema_name="public", slug="hbswap", name="HBSwap")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert "function swapPreview()" in body  # двойная буферизация есть
    assert "function instrumentFrame()" in body  # инструментатор именован (реюз буферами)
    assert "buf.src = previewUrl()" in body  # буфер грузит черновик обычной навигацией
    assert "/^https?:$/" in body  # гейт about:blank/chrome-error (порча previewPath)
    assert "hardReloadPreview" in body  # фолбэк на прежний путь (сеть/ошибка/таймаут)
    # push() больше НЕ навигирует видимый кадр напрямую: location.replace остался
    # ТОЛЬКО в hardReloadPreview (фолбэк). STU-5: второе вхождение жило в обработчике
    # селектора страниц #home-prev-page — самого элемента в шаблоне нет с UC6-1b,
    # ветка не выполнялась никогда и удалена вместе с кодом.
    assert body.count("frame.contentWindow.location.replace(previewUrl())") == 1


def test_home_builder_se7_rail_and_areas():
    """SE-7a: рейл областей + фокус-панель (одна область за раз), контент партиционирован."""
    tenant = TenantFactory(schema_name="public", slug="hbse7", name="HBSE7")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    # W1: вертикальный левый рейл убран; STU-12a: и горизонтальные вкладки
    # #bld-area-tabs тоже — областями управляют клик по канве, «Seite ▾» и
    # ссылки внутри колонки (window.__sfShowArea), кнопок-переключателей нет.
    assert 'id="bld-rail"' not in body  # старого рейла больше нет
    assert 'id="bld-area-tabs"' not in body  # STU-12a: вкладок областей нет
    assert 'class="bld-rail-btn' not in body
    assert 'data-area="' not in body  # ни одной кнопки-переключателя областей
    # UC6-6g (перепин): сама ОБЛАСТЬ (data-bld-area, форма) живёт для канва-фолбэка.
    assert 'data-bld-area="sections"' in body
    assert 'data-bld-area="library"' in body
    # STU-12g: область «Тема» удалена — глобальный дизайн живёт на /dashboard/design/.
    assert 'data-bld-area="theme"' not in body
    assert 'data-bld-area="sections"' in body  # контент области Секции
    assert "function showArea" in body  # JS переключения областей


def test_home_builder_se7b_layout_thumbnails():
    """SE-7b: селекты раскладок помечены data-thumb (JS рисует мини-диаграммы вместо списка)."""
    tenant = TenantFactory(schema_name="public", slug="hbse7b", name="HBSE7B")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    # FB-33 M4b (осознанная переписка): у встроенных списков раскладку правит окно блока —
    # миниатюры остаются у сеток без окна (команда)
    # FB-33 M7d-fs: и у сеток без окна (команда) селекта в Студии больше нет
    assert 'name="layout_preset_team"' not in body
    assert 'name="layout_preset_products"' not in body
    assert "function presetDiagram" in body  # построитель мини-диаграмм раскладки
    assert "select[data-thumb]" in body  # энхансер выпадашек → миниатюры


def test_home_builder_se7c_menu_area_and_save():
    """SE-7c: область «Меню» — стиль шапки + sticky сохраняются (presence-guard)."""
    tenant = TenantFactory(schema_name="public", slug="hbse7c", name="HBSE7C")
    # GET: область меню отрисована
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'data-bld-area="menu"' in body  # STU-12a: кнопки data-area нет, область есть
    assert 'name="nav_style"' in body and 'name="nav_sticky"' in body
    # POST со стилем меню → сохранён
    data = {"nav_style": "centered", "order_hero": "1", "enabled_hero": "on"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["nav"]["style"] == "centered"
    assert cfg["nav"]["sticky"] is False  # чекбокс не прислан → False


def test_home_builder_menu_presence_guard_keeps_nav():
    """SE-7c: POST без nav_style не затирает nav (presence-guard)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbse7cg",
        name="HBSE7CG",
        site_config={"nav": {"style": "minimal", "sticky": True, "items": []}},
    )
    data = {"order_hero": "1", "enabled_hero": "on"}  # без nav_style
    views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["nav"]["style"] == "minimal" and cfg["nav"]["sticky"] is True  # сохранён


def test_home_builder_se7d_banner_and_footer_areas():
    """SE-7d: область 🖼 Баннер (hero) в рейле; hero сохраняется.

    STU-5: отдельной вкладки «Подвал» больше нет — своих полей у неё не было, только
    три указателя, и они переехали в уровень «Дизайн». Ряд вкладок стал короче, а
    сами ссылки на месте (проверяем их, а не вкладку)."""
    tenant = TenantFactory(
        schema_name="public", slug="hbse7d", name="HBSE7D", site_config={"hero_title": "Alt"}
    )
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    # STU-12e (осознанно): области «Banner» больше нет — её поля переехали в строку
    # секции «hero» (вход в неё — клик по баннеру на канве; сама область стала
    # недостижимой ещё в 12a вместе с рейкой). Медиа-область слайдов осталась.
    assert 'data-bld-area="banner"' not in body
    assert "__sfShowArea('banner-media')" in body, "менеджер слайдов остаётся"
    assert 'data-area="footer"' not in body, "вкладка «Подвал» снята"
    assert "data-stu-footer-links" in body, "указатели подвала должны остаться"
    assert 'name="hero_title"' in body and "Alt" in body  # pre-filled
    # POST с баннером → hero_title/text сохранены
    data = {
        "hero_title": "Willkommen",
        "hero_text": "Hallo Welt",
        "order_hero": "1",
        "enabled_hero": "on",
    }
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302
    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["hero_title"] == "Willkommen" and cfg["hero_text"] == "Hallo Welt"


def test_home_builder_banner_presence_guard_keeps_hero():
    """SE-7d: POST без hero_title не затирает заголовок баннера (presence-guard)."""
    tenant = TenantFactory(
        schema_name="public", slug="hbse7dg", name="HBSE7DG", site_config={"hero_title": "Keep"}
    )
    views.home_builder_view(
        _request("post", "/dashboard/site/home/", {"order_hero": "1", "enabled_hero": "on"}, tenant)
    )
    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["hero_title"] == "Keep"


def test_home_builder_has_no_simple_mode_left():
    """SE-8a переписан ОСОЗНАННО в STU-16c: прятать технику больше нечем.

    Прежний замок держал ПРЯТАЛКУ (`#bld-root[data-mode=basic] [data-expert]`) и
    старт редактора в Простом. Владелец попросил «оставь только эксперт везде», и
    механизм снесён целиком — значит инвариант обратный: ни кнопок, ни ключа, ни
    правила, а `#bld-root` всегда в экспертном состоянии. Маркеры [data-expert] в
    разметке остаются: они помечают технические контролы, но ничего не скрывают.
    """
    tenant = TenantFactory(schema_name="public", slug="hbse8a", name="HBSE8A")
    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", tenant=tenant)
    ).content.decode()
    assert 'data-mode="basic"' not in body
    assert 'data-mode="expert"' in body
    assert 'class="bld-mode-btn' not in body
    assert 'id="bld-mode-expert"' not in body
    assert "#bld-root[data-mode=basic] [data-expert]" not in body
    assert "function setEditorMode" not in body


def test_named_version_save_and_rename(settings):
    """A3: именованные версии — save_version кладёт снимок текущего с label,
    label_version переименовывает; label виден в билдере."""
    settings.ROOT_URLCONF = "config.urls_tenant"
    tenant = TenantFactory(schema_name="public", slug="a3v", site_config={"hero_title": "Alt"})
    resp = views.home_builder_view(
        _request(
            "post",
            "/dashboard/site/home/",
            {"action": "save_version", "version_label": "vor Redesign"},
            tenant,
        )
    )
    assert resp.status_code == 302
    history = siteconfig.normalize(tenant.site_config)["history"]
    assert history[0]["label"] == "vor Redesign"
    assert history[0]["config"]["hero_title"] == "Alt"

    views.home_builder_view(
        _request(
            "post",
            "/dashboard/site/home/",
            {"action": "label_version:0", "version_label": "Basis"},
            tenant,
        )
    )
    history = siteconfig.normalize(tenant.site_config)["history"]
    assert history[0]["label"] == "Basis"

    body = views.home_builder_view(
        _request("get", "/dashboard/site/home/", None, tenant)
    ).content.decode()
    assert "Basis" in body and "Version speichern" in body


# --- W11-5 (Website-свод в Studio): замки ДО переноса форм «Site» -------------


def test_home_builder_save_preserves_site_page_scalars():
    """W11-5 (замок ДО свода): main-save билдера переносит поля страницы «Site»
    (hero_image/quick_add/gallery_video) как есть, пока их нет в его форме."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbw11",
        name="HBW11",
        site_config={
            "hero_image": "https://cdn.example/bg.jpg",
            "quick_add": False,
            "gallery_video": "https://youtu.be/abc123",
        },
    )
    data = {"order_hero": "1", "enabled_hero": "on"}
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302

    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["hero_image"] == "https://cdn.example/bg.jpg"
    assert cfg["quick_add"] is False
    assert cfg["gallery_video"] == "https://youtu.be/abc123"


def test_home_builder_saves_hero_image():
    """W11-5 (И-2): поля со страницы «Site» сохраняются из билдера…

    STU-12g: тумблер быстрого заказа переехал на экран «Design des Shops».
    """
    tenant = TenantFactory(schema_name="public", slug="hbf", name="HBF")
    data = {
        "order_hero": "1",
        "enabled_hero": "on",
        "hero_title": "Hallo",
        "hero_image": " https://cdn.example/bg.jpg ",
        "quick_add_present": "1",  # чекбокс снят → тумблер выключается
    }
    resp = views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))
    assert resp.status_code == 302

    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["hero_image"] == "https://cdn.example/bg.jpg"  # обрезан


def test_home_builder_save_without_new_fields_keeps_them():
    """…и НЕ гаснут, когда форма их не прислала (presence-guard + сентинел, W0)."""
    tenant = TenantFactory(
        schema_name="public",
        slug="hbf2",
        name="HBF2",
        site_config={"hero_image": "https://cdn.example/keep.jpg", "quick_add": False},
    )
    data = {"order_hero": "1", "enabled_hero": "on"}  # ни hero_image, ни сентинела
    views.home_builder_view(_request("post", "/dashboard/site/home/", data, tenant))

    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["hero_image"] == "https://cdn.example/keep.jpg"
    assert cfg["quick_add"] is False


def test_home_builder_saves_gallery_video_without_touching_sections():
    """W11-5 (И-2): видео галереи — своя форма области Medien: targeted-write,
    секции не пересобираются (early-return ДО main-save)."""
    tenant = TenantFactory(schema_name="public", slug="hbv", name="HBV")
    before = siteconfig.normalize(tenant.site_config)["sections"]

    resp = views.home_builder_view(
        _request(
            "post",
            "/dashboard/site/home/",
            {"action": "save_gallery_video", "gallery_video": " https://youtu.be/xyz "},
            tenant,
        )
    )
    assert resp.status_code == 302

    cfg = siteconfig.normalize(tenant.site_config)
    assert cfg["gallery_video"] == "https://youtu.be/xyz"
    assert cfg["sections"] == before


def test_home_builder_links_to_sibling_site_screens():
    """W11-5 (И-3): страница «Site» умирает — её навигационные карточки жили только
    там; экраны SEO/обложки/превью достижимы из Studio (принцип W7b).

    STU-5: ссылка на «Pages» убрана осознанно — экран умер (был вторым писателем
    раскладок), его настройки живут в уровне «эта страница» самой Студии."""
    tenant = TenantFactory(schema_name="public", slug="hbnav", name="HBNAV")
    html = views.home_builder_view(
        _request("get", "/dashboard/site/home/", None, tenant)
    ).content.decode()
    for path in (
        "/dashboard/site/seo/",
        "/dashboard/site/sections/",
        "/dashboard/site/preview/",
        "/dashboard/site/menu/",
    ):
        assert path in html, path
    assert "/dashboard/site/pages/" not in html, "мёртвый экран не должен иметь входов"


def test_studio_view_and_columns_stay_one_value():
    """FB-30 (фидбэк владельца): вид «N в строке» и число колонок — одно значение.
    FB-33 M4b (осознанная переписка): колонки встроенного списка правит окно блока — там
    вид идёт за колонками; присланные Студией вид и колонки не действуют."""
    from apps.core import site_schema

    tenant = TenantFactory(
        schema_name="public", slug="hbone", name="HBONE",
        site_config={"sections": [{"key": "products", "enabled": True,
                                   "layout": {"preset": "cols4", "cols": 6}}]},
    )  # fmt: skip
    base = {"order_products": "1", "enabled_products": "on"}
    site_schema.apply(tenant, "home", "update", ref="products", fields={"cols": "5"})
    lay = siteconfig.section_layout(siteconfig.normalize(tenant.site_config), "products")
    assert lay["cols"] == 5 and lay["preset"] == "cols5", "колонки сменили — вид за ними"
    views.home_builder_view(
        _request(
            "post", "/x/", {**base, "layout_preset_products": "cols3", "cols_products": "6"}, tenant
        )
    )
    lay = siteconfig.section_layout(siteconfig.normalize(tenant.site_config), "products")
    assert lay["cols"] == 5 and lay["preset"] == "cols5", "Студия раскладку окна не меняет"
