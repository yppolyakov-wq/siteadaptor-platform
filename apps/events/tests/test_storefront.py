"""A6c: витрина событий — список/детали, покупка билета, оплата, гейтинг."""

import uuid
from datetime import timedelta

import pytest
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import Http404
from django.test import RequestFactory
from django.utils import timezone

from apps.events import public_views
from apps.events.models import Event, Ticket
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _req(method="post", data=None, tenant=None):
    request = getattr(RequestFactory(), method)("/veranstaltung/", data or {})
    request.META["REMOTE_ADDR"] = f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.7"
    SessionMiddleware(lambda r: None).process_request(request)
    MessageMiddleware(lambda r: None).process_request(request)
    request.tenant = tenant or TenantFactory.build()
    return request


def _event(**kw):
    defaults = {
        "title": "Konzert",
        "starts_at": timezone.now() + timedelta(days=10),
        "status": Event.STATUS_PUBLISHED,
        "price_cents": 0,
        "capacity": 50,
        "questions": ["Anmerkung?"],
    }
    defaults.update(kw)
    return Event.objects.create(**defaults)


def test_event_index_card_inline_markers():
    """Part C: карточки списка событий несут маркеры заголовка/цены/фото — правка
    прямо на канве лендинга редактора."""
    _event(title="Konzert", price_cents=2500)
    body = public_views.veranstaltung_index(_req("get")).content.decode()
    assert 'data-edit-model="event"' in body and 'data-edit-field="title"' in body
    assert "data-price-edit" in body and 'data-price-field="price_eur"' in body
    assert "data-photo-edit" in body


def test_event_detail_inline_edit_markers():
    """H1.2: заголовок и описание события на детальной несут data-edit-model →
    редактор делает их contenteditable. На публичной витрине инертны."""
    ev = _event(title="Konzert", description="Beschreibung")
    body = public_views.veranstaltung_detail(_req("get"), ev.pk).content.decode()
    assert 'data-edit-model="event"' in body
    assert 'data-edit-field="title"' in body
    assert 'data-edit-field="description"' in body
    assert f'data-edit-pk="{ev.pk}"' in body


def test_event_inline_edit_updates_and_validates():
    """H1.2: endpoint пишет плоский title/description; пустой title и поле вне
    вайтлиста → 400."""
    import json
    from types import SimpleNamespace

    from apps.events import views

    ev = _event(title="Konzert", description="Alt")

    def call(payload):
        req = RequestFactory().post(
            "/dashboard/events/inline-edit/", json.dumps(payload), content_type="application/json"
        )
        req.user = SimpleNamespace(is_authenticated=True)
        req.tenant = SimpleNamespace(schema_name="public")
        return views.event_inline_edit(req)

    assert call({"pk": str(ev.pk), "field": "title", "value": "Neues Konzert"}).status_code == 204
    ev.refresh_from_db()
    assert ev.title == "Neues Konzert"
    assert call({"pk": str(ev.pk), "field": "description", "value": "Neu"}).status_code == 204
    ev.refresh_from_db()
    assert ev.description == "Neu"
    assert call({"pk": str(ev.pk), "field": "title", "value": "  "}).status_code == 400  # пустой
    assert (
        call({"pk": str(ev.pk), "field": "status", "value": "x"}).status_code == 400
    )  # не вайтлист


def test_detail_renders_retreat_landing_blocks():
    """Развёрнутый ретрит-лендинг: блоки из Event.details рендерятся на странице."""
    ev = _event(
        title="Retreat",
        images=[{"id": "x", "url": "https://img/1.jpg", "is_primary": True}],
        details={
            "promise": "Auftanken am See",
            "for_whom": ["du Stress spürst"],
            "includes": [{"title": "Yoga", "text": "morgens"}],
            "price_includes": ["Unterkunft"],
            "faq": [{"q": "Für Anfänger?", "a": "Ja"}],
            "hosts": [{"name": "Mara", "role": "Leitung", "photo": "https://img/h.jpg"}],
        },
    )
    body = public_views.veranstaltung_detail(_req("get"), ev.pk).content.decode()
    assert "Auftanken am See" in body  # hero-обещание
    assert "du Stress spürst" in body  # «für wen»
    assert "Yoga" in body and "Für Anfänger?" in body  # карточки + FAQ
    assert "Mara" in body and "https://img/1.jpg" in body  # ведущие + фото


def test_detail_thematic_sections_reorder_and_hide():
    """M20U-4: config.event_detail управляет порядком/видимостью секций детальной."""
    ev = _event(
        title="Retreat",
        details={
            "for_whom": ["du Stress spürst"],
            "idea": "Ruhe finden",
            "faq": [{"q": "Für Anfänger?", "a": "Ja"}],
        },
    )
    # дефолт: «für wen» раньше FAQ
    base = public_views.veranstaltung_detail(_req("get"), ev.pk).content.decode()
    assert base.index("du Stress spürst") < base.index("Für Anfänger?")

    tenant = TenantFactory.build()
    tenant.site_config = {"event_detail": {"order": ["faq"], "hidden": ["idea"]}}
    body = public_views.veranstaltung_detail(_req("get", tenant=tenant), ev.pk).content.decode()
    assert body.index("Für Anfänger?") < body.index("du Stress spürst")  # FAQ поднят
    assert "Ruhe finden" not in body  # idea скрыта


def test_detail_thematic_sections_draft_aware_under_preview():
    """SE-2b-2: при ?preview=1 порядок/видимость секций берётся из черновика сессии
    (on-canvas правка), без него — из сохранённого конфига."""
    ev = _event(
        title="Retreat",
        details={
            "for_whom": ["du Stress spürst"],
            "idea": "Ruhe finden",
            "faq": [{"q": "Für Anfänger?", "a": "Ja"}],
        },
    )
    tenant = TenantFactory.build()  # сохранённый конфиг пуст → дефолтный порядок
    draft = {"event_detail": {"order": ["faq"], "hidden": ["idea"]}}

    # под ?preview=1 — порядок из черновика (FAQ поднят, idea скрыта)
    req = _req("get", data={"preview": "1"}, tenant=tenant)
    req.session["site_preview_draft"] = draft
    body = public_views.veranstaltung_detail(req, ev.pk).content.decode()
    assert body.index("Für Anfänger?") < body.index("du Stress spürst")
    assert "Ruhe finden" not in body

    # без ?preview=1 черновик игнорируется → дефолт (für wen раньше FAQ, idea видна)
    req2 = _req("get", tenant=tenant)
    req2.session["site_preview_draft"] = draft
    body2 = public_views.veranstaltung_detail(req2, ev.pk).content.decode()
    assert body2.index("du Stress spürst") < body2.index("Für Anfänger?")
    assert "Ruhe finden" in body2


def test_detail_thematic_sections_wrapped_for_canvas():
    """SE-2b-2: обёртка data-sf-section даёт клик-цель инспектора на канве."""
    ev = _event(title="Retreat", details={"idea": "Ruhe finden"})
    body = public_views.veranstaltung_detail(_req("get"), ev.pk).content.decode()
    assert 'data-sf-section="event_detail"' in body


def test_detail_program_renders_agenda_timeline():
    """RV2: program → тайм-лайн (рельса + ведущий маркер lead, фолбэк без тире)."""
    ev = _event(
        title="Retreat",
        program=[
            "Fr 16:00 — Ankommen & Auftakt",
            "Sa 08:00 — Morgen-Yoga",
            "Freitext ohne Marker",
        ],
    )
    body = public_views.veranstaltung_detail(_req("get"), ev.pk).content.decode()
    assert "border-l-2 border-indigo-200" in body  # рельса тайм-лайна
    assert "Fr 16:00" in body and "Ankommen &amp; Auftakt" in body  # lead + body
    assert "Freitext ohne Marker" in body  # строка без тире — как body


def test_detail_unified_hero_gallery_and_price_card():
    """M20U-4: единый каркас детальной — галерея слева (свап) + sticky-карточка
    цены/брони справа + ссылка-инбокс (если модуль активен)."""
    ev = _event(
        title="Retreat",
        price_cents=12000,
        images=[
            {"id": "a", "url": "https://img/a.jpg", "is_primary": True},
            {"id": "b", "url": "https://img/b.jpg"},
        ],
    )
    tenant = TenantFactory.build()  # inbox активен по умолчанию
    body = public_views.veranstaltung_detail(_req("get", tenant=tenant), ev.pk).content.decode()
    # галерея M20U-G: большое фото + миниатюра со свапом
    assert "js-media-gallery" in body and 'data-src="https://img/b.jpg"' in body
    # sticky-карточка цены справа + кнопка брони (якорь на форму)
    assert "lg:sticky" in body and 'href="#buchen"' in body
    # ссылка-инбокс «задать вопрос» (M20U базовый чат)
    assert "kind=event" in body
    # форма брони на месте (не сломали)
    assert "storefront-event-book" in body or "/buchen/" in body
    # M20U-4: мобильная липкая панель покупки (цена + действие брони)
    assert "data-buybar" in body and "Jetzt buchen" in body
    # наследует единый каркас detail.html
    assert "max-w-5xl" not in body and "lg:grid-cols-2" in body


def test_book_with_tier_uses_tier_price():
    """A6 ценовые тиры: бронь по выбранному тиру берёт его цену + снимок label."""
    ev = _event(
        title="Retreat",
        price_cents=29000,
        tiers=[
            {"label": "Frühbucher", "price_cents": 26000},
            {"label": "Standard", "price_cents": 29000},
        ],
    )
    req = _req(data={"name": "Mara", "email": "m@example.de", "tier": "Frühbucher", "quantity": 2})
    public_views.veranstaltung_book(req, ev.pk)
    t = Ticket.objects.get(event=ev)
    assert t.price_cents == 26000 and t.tier_label == "Frühbucher"
    assert t.total_cents == 52000  # цена тира × 2


def test_normalize_tiers_parses_and_sanitizes():
    from apps.events import details

    out = details.normalize_tiers(["Frühbucher | 79", {"label": "Kind", "price_cents": 0}, "  | 5"])
    assert out == [
        {"label": "Frühbucher", "price_cents": 7900, "capacity": 0},
        {"label": "Kind", "price_cents": 0, "capacity": 0},
    ]  # пустой label отброшен; capacity по умолчанию 0 (R11, без отдельного лимита)


def test_detail_normalizes_messy_details():
    """details.normalize терпим к мусору: строки «A | B», лишние ключи отброшены."""
    from apps.events import details

    out = details.normalize(
        {"includes": ["Yoga | sanft", "Meditation"], "junk": 1, "for_whom": "a\nb"}
    )
    assert out["includes"][0] == {"title": "Yoga", "text": "sanft"}
    assert out["includes"][1] == {"title": "Meditation", "text": ""}
    assert out["for_whom"] == ["a", "b"] and "junk" not in out


def test_index_requires_module():
    tenant = TenantFactory.build(disabled_modules=["events"])
    with pytest.raises(Http404):
        public_views.veranstaltung_index(_req("get", tenant=tenant))


def test_index_lists_published_future():
    _event(title="Sichtbar")
    _event(title="Entwurf", status=Event.STATUS_DRAFT)
    _event(title="Vergangen", starts_at=timezone.now() - timedelta(days=1))
    body = public_views.veranstaltung_index(_req("get")).content.decode()
    assert "Sichtbar" in body
    assert "Entwurf" not in body and "Vergangen" not in body


def test_index_grid_layout_shows_cover_cards_and_countdown():
    """RV3: сетка обложек (aspect-обложка) + countdown-пилюля для скорых событий."""
    # Полдень через пять КАЛЕНДАРНЫХ дней: «сейчас + 5×24 ч» около полуночи и при смене
    # летнего/зимнего времени попадает на соседнюю дату (флак CI 2026-10-23, 25.10 — DST).
    local_now = timezone.localtime(timezone.now())
    noon = local_now.replace(hour=12, minute=0, second=0, microsecond=0)
    starts = timezone.make_aware(
        (noon + timedelta(days=5)).replace(tzinfo=None), timezone.get_current_timezone()
    )
    _event(title="Bald", starts_at=starts)
    tenant = TenantFactory.build(site_config={"events_index_layout": {"preset": "cols2"}})
    body = public_views.veranstaltung_index(_req("get", tenant=tenant)).content.decode()
    assert "aspect-[4/3]" in body  # грид-обложки RV3
    assert "In 5 Tagen" in body  # countdown-пилюля скорого события


def test_index_list_layout_has_no_cover_grid():
    """Дефолтный список — без сетки обложек (регрессия RV3 ветвления)."""
    _event(title="Liste", starts_at=timezone.now() + timedelta(days=40))
    body = public_views.veranstaltung_index(_req("get")).content.decode()
    assert "aspect-[4/3]" not in body  # список, не грид
    assert "Liste" in body


def test_events_index_uses_preview_draft():
    """SE-2b-1: при ?preview=1 раскладка событий берётся из черновика сессии (on-canvas)."""
    _event(title="Draft", starts_at=timezone.now() + timedelta(days=40))
    req = _req("get")  # сохранённый конфиг — дефолт (list)
    req.GET = req.GET.copy()
    req.GET["preview"] = "1"
    req.session["site_preview_draft"] = {"events_index_layout": {"preset": "cols2"}}
    body = public_views.veranstaltung_index(req).content.decode()
    assert "aspect-[4/3]" in body  # черновик → грид обложек, не дефолтный список


def test_events_index_has_canvas_section_marker():
    """SE-2b-1: грид/список событий несёт data-sf-section='events' для on-canvas клика."""
    _event(title="Mark", starts_at=timezone.now() + timedelta(days=40))
    body = public_views.veranstaltung_index(_req("get")).content.decode()
    assert 'data-sf-section="events"' in body


def test_free_event_books_confirmed_with_answers():
    event = _event(price_cents=0)
    resp = public_views.veranstaltung_book(
        _req("post", {"name": "Anna", "email": "a@test.de", "quantity": "2", "q0": "Vegan"}),
        pk=event.pk,
    )
    assert resp.status_code == 302
    ticket = Ticket.objects.get(event=event)
    assert ticket.quantity == 2
    assert ticket.status == Ticket.STATUS_CONFIRMED  # бесплатное → сразу
    assert ticket.answers == {"Anmerkung?": "Vegan"}


def test_honeypot_blocks():
    event = _event()
    public_views.veranstaltung_book(_req("post", {"name": "Bot", "website": "spam"}), pk=event.pk)
    assert Ticket.objects.filter(event=event).count() == 0


def test_paid_event_without_payments_stays_pending():
    event = _event(price_cents=2500)
    tenant = TenantFactory.build()  # payments_enabled False
    resp = public_views.veranstaltung_book(
        _req("post", {"name": "K", "email": "k@test.de"}, tenant=tenant), pk=event.pk
    )
    assert resp.status_code == 302
    assert Ticket.objects.get(event=event).status == Ticket.STATUS_PENDING


def test_sold_out_blocks_booking():
    event = _event(capacity=1)
    from apps.events.services import book_ticket

    book_ticket(event, name="A", email="a@test.de", quantity=1, auto_confirm=True)
    public_views.veranstaltung_book(_req("post", {"name": "B", "email": "b@test.de"}), pk=event.pk)
    assert event.tickets.count() == 1


# --- RT2: онлайн/Zoom-события ------------------------------------------------


def test_detail_online_event_shows_online_and_hides_map():
    """RT2: онлайн-событие показывает «Online», скрывает карту; ссылка не публична."""
    ev = _event(
        title="Webinar",
        is_online=True,
        online_url="https://zoom.us/j/123",
        latitude="48.00",
        longitude="7.85",
    )
    body = public_views.veranstaltung_detail(_req("get"), ev.pk).content.decode()
    assert "Online-Veranstaltung" in body  # индикатор онлайн
    assert "openstreetmap.org/export/embed" not in body  # карта скрыта для онлайн
    assert "zoom.us" not in body  # ссылка доступа НЕ публична (только после брони)


def test_index_online_event_shows_badge():
    """RT2: в выдаче событий — бейдж «Online»."""
    _event(title="Webinar Online", is_online=True)
    body = public_views.veranstaltung_index(_req("get")).content.decode()
    assert "🖥 Online" in body


def test_confirmation_online_event_shows_access_link():
    """RT2: страница подтверждения брони показывает ссылку доступа онлайн-события."""
    ev = _event(title="Webinar", is_online=True, online_url="https://zoom.us/j/abc", price_cents=0)
    resp = public_views.veranstaltung_book(
        _req("post", {"quantity": "1", "name": "Gast", "email": "g@t.de", "q0": "x"}),
        pk=ev.pk,
    )
    assert resp.status_code == 302
    ticket = Ticket.objects.get(event=ev)
    body = public_views.veranstaltung_confirmation(
        _req("get"), ticket.reference_code
    ).content.decode()
    assert "https://zoom.us/j/abc" in body  # ссылка доступа выдана участнику


# --- RT1: QR-билет + Check-in -----------------------------------------------------
def _booked_ticket(ev=None):
    from apps.events.services import book_ticket

    ev = ev or _event(price_cents=0)
    return book_ticket(ev, name="Gast", email="g@t.de", auto_confirm=True)


def test_ticket_qr_returns_svg_with_checkin_link():
    ticket = _booked_ticket()
    resp = public_views.ticket_qr(_req("get"), code=ticket.reference_code)
    assert resp.status_code == 200
    assert resp["Content-Type"] == "image/svg+xml"
    assert resp.content.startswith(b"<?xml") or b"<svg" in resp.content


def test_confirmation_shows_qr_image():
    ticket = _booked_ticket()
    body = public_views.veranstaltung_confirmation(
        _req("get"), ticket.reference_code
    ).content.decode()
    assert f"/e/{ticket.reference_code}/qr.svg" in body  # <img> на QR-эндпоинт


def test_cancelled_ticket_confirmation_hides_qr():
    ticket = _booked_ticket()
    ticket.status = Ticket.STATUS_CANCELLED
    ticket.save(update_fields=["status"])
    body = public_views.veranstaltung_confirmation(
        _req("get"), ticket.reference_code
    ).content.decode()
    assert "/qr.svg" not in body


# --- RV1: 2-шаговый чекаут билета (прогрессивное улучшение) ------------------------
def test_event_detail_renders_two_step_checkout():
    ev = _event(price_cents=2000, capacity=20)
    body = public_views.veranstaltung_detail(_req("get"), ev.pk).content.decode()
    assert "data-rv1" in body  # форма в пошаговом режиме
    assert 'data-rv1-step="1"' in body and 'data-rv1-step="2"' in body
    assert "data-rv1-next" in body  # кнопка «Continue»


def test_two_step_checkout_still_books_in_one_post():
    """Регрессия: серверу шаги безразличны — единый POST со всеми полями бронирует."""
    ev = _event(price_cents=0, capacity=20)
    resp = public_views.veranstaltung_book(
        _req("post", {"quantity": "2", "name": "Gast", "email": "g@t.de", "q0": "x"}),
        pk=ev.pk,
    )
    assert resp.status_code == 302
    assert Ticket.objects.filter(event=ev, quantity=2).exists()


def test_event_inline_edit_price():
    """Цена события (без тиров) правится инлайн на детальной: price_eur → price_cents."""
    import json
    from types import SimpleNamespace

    from apps.events import views

    ev = _event(title="Konzert", price_cents=2000)

    def call(payload):
        req = RequestFactory().post(
            "/dashboard/events/inline-edit/", json.dumps(payload), content_type="application/json"
        )
        req.user = SimpleNamespace(is_authenticated=True)
        req.tenant = SimpleNamespace(schema_name="public")
        return views.event_inline_edit(req)

    assert call({"pk": str(ev.pk), "field": "price_eur", "value": "12,50"}).status_code == 204
    ev.refresh_from_db()
    assert ev.price_cents == 1250  # 12.50 € → центы (запятая → точка)
    assert call({"pk": str(ev.pk), "field": "price_eur", "value": "abc"}).status_code == 400


def test_event_detail_price_edit_marker():
    """Цена события на детальной (без тиров) несёт data-price-edit (model=event)."""
    ev = _event(title="Konzert", price_cents=2000)
    body = public_views.veranstaltung_detail(_req("get"), ev.pk).content.decode()
    assert "data-price-edit" in body and 'data-price-field="price_eur"' in body
    assert 'data-edit-model="event"' in body


def test_event_photo_edit_replaces_primary_in_place(tmp_path, settings):
    """📷 без image_id (карточка/одиночное фото) → замена ГЛАВНОГО фото В МЕСТЕ:
    кол-во не растёт, новое фото — primary (Event.images, зеркало product)."""
    from io import BytesIO
    from types import SimpleNamespace

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    from apps.events import views

    settings.MEDIA_ROOT = str(tmp_path)
    ev = _event(title="Konzert", images=[{"id": "x", "url": "/old.png", "is_primary": True}])
    buf = BytesIO()
    Image.new("RGB", (40, 40), "#abc").save(buf, format="PNG")
    req = RequestFactory().post("/dashboard/events/photo-edit/", data={"pk": str(ev.pk)})
    req.FILES["image"] = SimpleUploadedFile("p.png", buf.getvalue(), content_type="image/png")
    req.user = SimpleNamespace(is_authenticated=True)
    req.tenant = SimpleNamespace(schema_name="public")
    assert views.event_photo_edit(req).status_code == 204
    ev.refresh_from_db()
    assert len(ev.images) == 1  # замена В МЕСТЕ, без дубля
    assert ev.images[0]["is_primary"] and ev.images[0]["url"] != "/old.png"


def test_event_detail_photo_edit_marker():
    """Пер-слайд контролы галереи (📷/🗑/＋) рендерятся в превью редактора (?preview=1)."""
    ev = _event(title="Konzert", images=[{"id": "x", "url": "/a.png", "is_primary": True}])
    body = public_views.veranstaltung_detail(_req("get", {"preview": "1"}), ev.pk).content.decode()
    assert "data-photo-edit" in body and 'data-edit-model="event"' in body
    assert 'data-photo-op="replace"' in body and 'data-photo-op="add"' in body


def test_events_without_photo_show_a_date_tile_and_neutral_heading():
    """Фидбэк 2026-11-04: у ресторана «Retreats & events» и пустые карточки без фото."""
    _event(title="Weinabend")
    tenant = TenantFactory.build(business_type="restaurant")
    body = public_views.veranstaltung_index(_req("get", tenant=tenant)).content.decode()
    assert "data-event-date-tile" in body
    assert "Retreats" not in body
    retreat = TenantFactory.build(business_type="retreat")
    assert (
        "Retreats" in public_views.veranstaltung_index(_req("get", tenant=retreat)).content.decode()
    )
