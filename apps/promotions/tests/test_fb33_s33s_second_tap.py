"""FB-33 33-S: второй тап по «Veröffentlichen», пока сервер сохраняет фото, — не вторая акция.

Раньше: выбран готовый товар → две одинаковые акции; товар новый → ошибка 500 при живой акции.
Приём тот же, что в быстрой регистрации (`quick_start.html`). Вживую — `scripts/s33_forms_stand.py` (5t)."""

from pathlib import Path

from django.conf import settings


def test_quick_promotion_form_is_sent_once():
    src = (Path(settings.BASE_DIR) / "templates/promotions/promotion_quick.html").read_text()
    script = src.split("<script>", 1)[1]
    assert 'window.addEventListener("submit"' in script
    assert "if (form.dataset.sent) { e.preventDefault(); return; }" in script
    # «назад» из bfcache: кнопка снова живая
    assert 'window.addEventListener("pageshow"' in script and "delete form.dataset.sent" in script
