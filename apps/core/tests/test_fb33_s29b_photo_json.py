"""FB-33 29b — патчи фото отвечают JSON `{"error": …}` (план стопки 29 §1.1, `28-C-review-medium` (1),
`28-C-review-low` (5), (7), §3.2б).

1. Ошибка проверки файла (`ValidationError`) и `ValueError` — JSON с текстом для владельца, код 400, один
   писатель ответа `apps.catalog.images.photo_error`; запись не найдена — 400 без тела, как было.
2. `_PHOTO_CBLOCKS` — одна константа и в `_patch` патча фото C-блока (без второго списка).
3. Ошибка патча фото Студии — `role="alert"`; `postPhoto` при не-JSON ответе — общий текст.
4. Два поля фона C-блока подписаны (`aria-label`).
"""

import ast
import json
import uuid
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from PIL import Image

ROOT = Path(__file__).resolve().parents[3]

#: пять вьюх галереи фото — модуль, имя
VIEWS = (
    ("apps/catalog/views.py", "product_photo_edit"),
    ("apps/booking/views.py", "service_photo_edit"),
    ("apps/stays/views.py", "stay_photo_edit"),
    ("apps/events/views.py", "event_photo_edit"),
    ("apps/promotions/views.py", "promotion_photo_edit"),
)


def _func(path: str, name: str) -> ast.FunctionDef:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


def test_photo_error_answers_json_for_a_validation_error():
    from apps.catalog.images import photo_error

    resp = photo_error(ValidationError(["Format nicht unterstützt.", "Zu groß."]))
    assert resp.status_code == 400
    assert resp["Content-Type"].startswith("application/json")
    assert json.loads(resp.content) == {"error": "Format nicht unterstützt.; Zu groß."}


def test_photo_error_hides_the_text_of_a_value_error():
    from apps.catalog.images import photo_error

    resp = photo_error(ValueError("unknown gallery op: drop"))
    assert resp.status_code == 400
    body = json.loads(resp.content)
    assert body["error"] and "gallery op" not in body["error"]  # без внутренностей


@pytest.mark.parametrize(("path", "name"), VIEWS)
def test_every_gallery_view_answers_through_the_one_writer(path, name):
    src = ast.unparse(_func(path, name))
    assert "photo_error(" in src, name
    assert '"; ".join' not in src, name  # не своя копия ответа


def test_cblock_photo_uses_the_one_writer():
    src = ast.unparse(_func("apps/core/views.py", "site_cblock_photo_edit"))
    assert "photo_error(" in src
    assert '"; ".join' not in src


def _png_req(url, pk, *, broken=False):
    req = RequestFactory().post(url, data={"pk": str(pk)})
    if broken:
        payload, name = b"not an image at all", "p.png"
    else:
        buf = BytesIO()
        Image.new("RGB", (40, 40), "#abc").save(buf, format="PNG")
        payload, name = buf.getvalue(), "p.png"
    req.FILES["image"] = SimpleUploadedFile(name, payload, content_type="image/png")
    req.user = SimpleNamespace(is_authenticated=True)
    req.tenant = SimpleNamespace(schema_name="public")
    return req


@pytest.mark.django_db
def test_product_broken_file_gives_the_reason_as_json(tmp_path, settings):
    from apps.catalog import views
    from apps.catalog.tests.factories import ProductFactory

    settings.MEDIA_ROOT = str(tmp_path)
    product = ProductFactory()
    resp = views.product_photo_edit(_png_req("/catalog/photo-edit/", product.pk, broken=True))
    assert resp.status_code == 400
    assert json.loads(resp.content)["error"]


@pytest.mark.django_db
def test_promotion_broken_file_gives_the_reason_as_json(tmp_path, settings):
    from apps.promotions import views
    from apps.promotions.tests.factories import PromotionFactory

    settings.MEDIA_ROOT = str(tmp_path)
    promo = PromotionFactory(images=[])
    resp = views.promotion_photo_edit(_png_req("/promotions/photo-edit/", promo.pk, broken=True))
    assert resp.status_code == 400
    assert json.loads(resp.content)["error"]


@pytest.mark.django_db
def test_missing_record_stays_an_empty_400(tmp_path, settings):
    from apps.promotions import views

    settings.MEDIA_ROOT = str(tmp_path)
    resp = views.promotion_photo_edit(_png_req("/promotions/photo-edit/", uuid.uuid4()))
    assert resp.status_code == 400 and resp.content == b""


def test_photo_cblocks_is_the_one_list():
    src = ast.unparse(_func("apps/core/views.py", "site_cblock_photo_edit"))
    assert "_PHOTO_CBLOCKS" in src
    assert "('image', 'image_text')" not in src


def _home() -> str:
    return (ROOT / "templates" / "tenant" / "site_home.html").read_text(encoding="utf-8")


def test_studio_photo_error_is_an_alert():
    html = _home()
    assert 'id="home-prev-alert" role="alert"' in html


def test_post_photo_keeps_the_fallback_for_a_non_json_answer():
    html = _home()
    start = html.index("function postPhoto(fd)")
    body = html[start : html.index('if (op === "remove")', start)]
    assert "r.json().catch(function () { return null; })" in body
    assert "d && d.error) || fallback" in body


def test_cblock_background_fields_are_labelled():
    row = (ROOT / "templates" / "tenant" / "_cb_row.html").read_text(encoding="utf-8")
    for name, label in (
        ("visual_bg_on_cb_", "Kartenhintergrund verwenden"),
        ("visual_bg_cb_", "Card background"),
    ):
        tag = row[row.index(f'name="{name}') :]
        tag = tag[: tag.index(">")]
        assert f"aria-label=\"{{% trans '{label}' %}}\"" in tag, name


def test_stale_alert_timer_is_cancelled():
    """29-A ревью (a11y MEDIUM): отложенная запись прошлой ошибки не заполняет живую область после
    `clearPrevError` новой записи — таймер отменяется в обеих функциях."""
    html = _home()
    start = html.index("function sayPrevError(text)")
    body = html[start : html.index("var editOn", start)]
    assert body.count("clearTimeout(prevAlertTimer)") == 2
    assert "prevAlertTimer = setTimeout(" in body


def test_value_error_cause_goes_to_the_log_not_the_owner(caplog):
    """29-A ревью (silent-failure LOW): причина ValueError — в лог; владельцу — общий текст."""
    import json as _json

    from apps.catalog.images import photo_error

    with caplog.at_level("INFO", logger="apps.catalog.images"):
        resp = photo_error(ValueError("unknown gallery op: zap"))
    assert resp.status_code == 400
    assert "zap" not in _json.loads(resp.content)["error"]
    assert "unknown gallery op: zap" in caplog.text


def test_error_in_status_line_is_readable():
    """29-A стенд (a11y, WCAG 1.4.3): текст отказа в строке статуса — красным (контраст ≥ 4.5), а не
    серым `text-gray-400` (2.54:1); `clearPrevError` новой записи возвращает серый."""
    html = _home()
    start = html.index("function sayPrevError(text)")
    body = html[start : html.index("var editOn", start)]
    assert 'status.classList.add("text-red-700")' in body
    assert 'status.classList.remove("text-red-700")' in body
