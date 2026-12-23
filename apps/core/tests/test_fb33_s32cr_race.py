"""FB-33 32-CR: настоящая гонка двух соединений у писателей волны C — «Startpaket», мастер, импорт.

Замки 32b3/32b4 подменяют свежую строку заранее (одна связь); здесь соседняя вкладка держит строку
незафиксированной — писатель обязан дождаться её и сохранить то, что она записала.
"""

import pytest

from apps.core.tests.test_fb33_s32abr_race import _env, _race, _tenant  # noqa: F401 — фикстура
from apps.imports import cscart
from apps.tenants import onboarding, sitetemplates
from apps.tenants.models import Tenant

pytestmark = pytest.mark.django_db(transaction=True)


def _foreign(cfg):
    cfg["about_text"] = "Neu"
    cfg["gallery_video"] = "https://y.be/v"


def _bundle(tenant):
    assert sitetemplates.apply_bundle(tenant, sitetemplates.BUNDLES[0]["key"])


def _import(tenant):
    home = cscart.CsHome(menu=[], footer_text="")
    cscart.apply_design(tenant, cscart.ScrapedSite(base="https://a.example/", home=home))


# писатель → что он обязан записать сам
OWN = {
    "apply_bundle": (_bundle, lambda c: c["design"]["bundle"]),
    "wizard_leave": (onboarding.leave, lambda c: c["onboarding"]),
    "wizard_advance": (onboarding.advance, lambda c: c["onboarding"]["done"]),
    "import_design": (_import, lambda c: c["site_defaults"]["text_width"] == "full"),
}


@pytest.mark.parametrize("name", list(OWN))
def test_s32cr_writer_waits_for_the_other_tab_and_keeps_its_write(name):
    run, done = OWN[name]
    tenant = _tenant()
    assert _race(tenant, _foreign, run), "писатель ждёт блокировку"
    cfg = Tenant.objects.get(pk=tenant.pk).site_config
    assert cfg["about_text"] == "Neu"
    assert cfg["gallery_video"] == "https://y.be/v"
    assert done(cfg)


def test_s32cr_import_does_not_override_menu_saved_meanwhile():
    """«Только если владелец меню не собирал» решается по строке после ожидания, а не по прочитанной
    до скачивания."""
    tenant = _tenant()
    Tenant.objects.filter(pk=tenant.pk).update(
        site_config={k: v for k, v in tenant.site_config.items() if k != "menus"}
    )
    tenant.refresh_from_db()
    mine = {"top": {"items": [{"label": "Mein Menü", "type": "home"}]}, "bottom": {}}
    home = cscart.CsHome(menu=[], footer_text="")
    site = cscart.ScrapedSite(base="https://a.example/", home=home)

    def run(t):
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(cscart, "_menu_nodes", lambda _m: [{"label": "Alt", "type": "home"}])
            cscart.apply_design(t, site)

    assert _race(tenant, lambda cfg: cfg.update(menus=mine), run)
    top = Tenant.objects.get(pk=tenant.pk).site_config["menus"]["top"]["items"]
    assert [i["label"] for i in top] == ["Mein Menü"]
