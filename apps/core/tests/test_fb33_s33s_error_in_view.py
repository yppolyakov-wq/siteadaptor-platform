"""FB-33 33-S: отказ сохранить виден сразу — и на телефоне.

Сервер возвращает форму с начала страницы; у товара поле остатка стоит в конце колонки, и на 390 px
владелец видел обычную форму без единого слова об отказе. Вживую проверяет `scripts/s33_forms_stand.py`."""

from pathlib import Path

from django.conf import settings


def test_first_server_error_is_scrolled_into_view():
    src = (Path(settings.BASE_DIR) / "templates/tenant/_i18n_switch.html").read_text()
    body = src.split("function revealServerError()", 1)[1].split("\n  }\n", 1)[0]
    assert "revealField(err)" in body
    assert 'scrollIntoView({ block: "center" })' in body
