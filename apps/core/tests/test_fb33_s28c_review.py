"""FB-33 стопка 28, ревью волны C (28-C): находки ревьюеров — замки.

HIGH a11y (SC 4.1.3): патч фото товара/события/номера/услуги при успехе отдаёт 204 без тела, а
`postPhoto` в Студии считал пустой ответ отказом — живая область объявляла «Vorschau nicht gespeichert»
после успешной записи, черновик не обновлялся. Успех 204 — успех.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SITE_HOME = ROOT / "templates" / "tenant" / "site_home.html"
PHOTO_204_VIEWS = (
    ROOT / "apps" / "catalog" / "views.py",
    ROOT / "apps" / "events" / "views.py",
    ROOT / "apps" / "booking" / "views.py",
)


def _post_photo_success_branch() -> str:
    src = SITE_HOME.read_text(encoding="utf-8")
    post = src[src.index("function postPhoto(fd)") :]
    post = post[: post.index("UC6-4: url фото C-блока")]
    return post[post.index("if (!r.ok)") :]


def test_photo_endpoints_answer_204_on_success():
    # предпосылка замка: ручки фото моделей отвечают 204 без тела
    for path in PHOTO_204_VIEWS:
        assert "HttpResponse(status=204)" in path.read_text(encoding="utf-8"), path


def test_post_photo_treats_204_as_success():
    ok = _post_photo_success_branch()
    # 204 без тела — до разбора JSON и до ветки «пустой ответ = отказ»
    m204 = re.search(r"r\.status === 204\)\s*\{\s*markSaved\(\); schedule\(\); return; \}", ok)
    assert m204, "postPhoto: успех 204 не обработан"
    assert m204.start() < ok.index("if (!d) { sayPrevError(fallback); return; }")
