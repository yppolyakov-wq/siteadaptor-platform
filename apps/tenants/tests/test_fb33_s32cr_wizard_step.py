"""FB-33 32-CR (HIGH ревью): форма мастера несёт свой шаг — поля пишет ЕГО обработчик, а не тот, где
сейчас стоит мастер (второй «Weiter», запоздавшее live-сохранение, вторая вкладка)."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from apps.core import setup_steps, views
from apps.core.tests.test_fb33_s30d_photo_writers import _req
from apps.tenants import siteconfig
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

SLIDES = Path(__file__).resolve().parents[3] / "templates/tenant/setup"


@pytest.fixture(autouse=True)
def _urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _tenant(step):
    state = {"v": 2, "step": step, "done": [], "skipped": [], "completed": False}
    cfg = {"hero_title": "Mein Titel", "hero_text": "Mein Text", "onboarding": state}
    cfg["i18n"] = {"ru": {"hero_title": "RU"}}
    return TenantFactory(
        business_type="bakery",
        enabled_locales=["de", "ru"],
        default_locale="de",
        site_config=siteconfig.normalize(cfg),
    )


def _post(tenant, **data):
    """Запрос, прочитавший бизнес заново (после фиксации предыдущего)."""
    resp = views.setup_view(_req("/dashboard/setup/", data, Tenant.objects.get(pk=tenant.pk)))
    return resp, Tenant.objects.get(pk=tenant.pk).site_config


def _hero_is_safe(cfg):
    assert (cfg["hero_title"], cfg["hero_text"]) == ("Mein Titel", "Mein Text")
    assert cfg["i18n"]["ru"]["hero_title"] == "RU"


def test_second_weiter_does_not_write_into_the_next_step():
    tenant = _tenant("category")
    body = {"setup_step": "category", "catalog_preset": "cols2"}
    _resp, cfg = _post(tenant, **body)
    after = cfg["onboarding"]["step"]
    assert after != "category"
    _resp, cfg = _post(tenant, **body)
    _hero_is_safe(cfg)
    assert cfg["onboarding"]["step"] == after, "второй «Weiter» шаг не перепрыгивает"


def test_late_live_save_does_not_write_into_the_next_step():
    tenant = _tenant("home")  # «Weiter» на «Kategorien» уже прошёл
    resp, cfg = _post(tenant, setup_step="category", catalog_preset="cols2", action="live")
    assert resp.status_code == 204
    _hero_is_safe(cfg)
    assert cfg["onboarding"]["step"] == "home"


def test_second_tab_saves_its_own_step():
    tenant = _tenant("category")
    _resp, cfg = _post(tenant, setup_step="home", hero_title="Neu", hero_text="Text")
    assert (cfg["hero_title"], cfg["hero_text"]) == ("Neu", "Text")
    assert "home" in cfg["onboarding"]["done"] and "category" not in cfg["onboarding"]["done"]


def test_double_skip_and_back_move_one_step():
    for action in ("skip", "back"):
        tenant = _tenant("home")
        first = _post(tenant, setup_step="home", action=action)[1]["onboarding"]
        again = _post(tenant, setup_step="home", action=action)[1]["onboarding"]
        assert first["step"] != "home" and again["step"] == first["step"]
        assert again["skipped"] == first["skipped"]


def test_input_error_shows_its_own_step(monkeypatch):
    """32-ER: ошибка ввода из старой вкладки — на шаге формы, а не там, где мастер стоит."""
    handler = SimpleNamespace(post=lambda request: False)
    monkeypatch.setitem(setup_steps.HANDLERS, "category", handler)
    tenant = _tenant("home")
    _resp, cfg = _post(tenant, setup_step="category")
    state = cfg["onboarding"]
    assert state["step"] == "category" and not state["done"]
    tenant = _tenant("home")  # live ошибку не показывает — и мастер не двигает
    assert _post(tenant, setup_step="category", action="live")[1]["onboarding"]["step"] == "home"


@pytest.mark.parametrize("extra", [{}, {"setup_step": "unsinn"}])
def test_form_without_a_known_step_works_as_before(extra):
    tenant = _tenant("home")
    _resp, cfg = _post(tenant, hero_title="Neu", hero_text="Text", **extra)
    assert cfg["hero_title"] == "Neu" and "home" in cfg["onboarding"]["done"]


def test_every_slide_form_carries_its_step():
    field = '<input type="hidden" name="setup_step" value="{{ step }}">'
    seen = 0
    for path in SLIDES.glob("_step_*.html"):
        for form in re.findall(r"<form method=\"post\".*?</form>", path.read_text(), re.S):
            seen += 1
            assert field in form, path.name
    assert seen >= 20
