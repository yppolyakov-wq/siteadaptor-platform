"""FB-33 M6b1a: перечень читателей своей структуры, сторожа эталонов «до», аудит LMIV.

План `docs/fb33-m6-plan-2026-11-27.md` §6.2 (перечень А / Б / В), §12.1 (сторожа «до»),
§15 замки 37, 41, 48. Замок 37 — сквозной: зелёным он становится на верхушке стопки
(все строки А переведены на `page()`); перечень пополнен стопкой 19 (P19, 18d-10).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]

# ───────── 37: перечень читателей ─────────

#: шаблоны grep замка (§6.2, «Замок перечня»; добавлено по Р3-A5)
PATTERNS = re.compile(
    r"page_blocks|page_override|object_host\(|own_blocks\(|has_own_schema\(|"
    r"shared_category_host\(|promo_group_host\(|category_host\(|has_parts\(|is_object_host\(|"
    r"preview_raw\(|raw_config\(|category_parts\(|group_parts\(|detail_parts\(|"
    r"object_for_host\(|object_kind\("
)
#: читатель через одну точку чтения (строки А)
READS_PAGE = re.compile(
    r"object_structure\.(page|setting|state_of|states|page_style)\(|"
    r"detail_parts\.(object_page|page_config)\(|os_\.(page|setting|state_of|states)\("
)

#: А — правятся (срез, строка перечня §6.2)
A = {
    "apps/core/detail_parts.py": "M6b1a, А-1",
    "apps/core/object_structure.py": "M6a2, А-2",
    "apps/tenants/templatetags/siteui.py": "M6b1a А-3, А-7, А-8, А-29; M6b1b А-4…А-6",
    "apps/core/banners.py": "M6b1b, А-9",
    "apps/promotions/public_views.py": "M6b1a (товар, акция), M6b1b (категория, группа), А-10, А-30",
    "apps/booking/public_views.py": "M6b1a, А-11",
    "apps/stays/public_views.py": "M6b1a, А-11",
    "apps/events/public_views.py": "M6b1a, А-11",
    "apps/catalog/catalog_parts.py": "M6b1b, А-12",
    "apps/promotions/promo_parts.py": "M6b1a (`detail_parts`), M6b1b (`group_parts`), А-12",
    "apps/catalog/management/commands/lmiv_info_audit.py": "M6b1a, А-15",
    "apps/core/site_schema.py": "M6c2, А-16, А-17, А-31",
    "apps/core/site_schema_views.py": "M6c2 / M6c3 (экран «Seitenaufbau»)",
    "apps/core/aufbau_draft.py": "M6c2, А-18",
    "apps/core/page_window.py": "M6c2, А-19",
    "apps/core/block_i18n.py": "M6c2, А-20",
    "apps/core/page_settings.py": "M6b2 (`_pin`), M6c2 (`preview_raw`), А-21",
    "apps/core/views.py": "M6c1, А-22",
    "apps/core/page_presets.py": "M6c1, А-22",
    "apps/core/page_axes_objects.py": "M6b2, А-24",
    "apps/tenants/siteconfig.py": "M6b2, А-25",
    "apps/catalog/forms.py": "M6b2, А-26",
    "apps/tenants/demo_kits.py": "M6b4, А-27",
    "apps/core/object_faq.py": "M6b1a (чтение), M6c2 (`_allowed`, `commit`), А-28",
    "apps/core/window_parts.py": "M6c2, А-32",
    "apps/core/window_banner.py": "M6c2, А-33",
    "apps/promotions/views.py": "M6c2, А-34",
    "apps/core/page_axes_residue.py": "M6b2, А-35",
    "apps/core/list_blocks.py": "M6b1b, А-36 (и обходчик Б — M6b2)",
    # шаблоны (проверка «через `page()`» к шаблонам не применяется — контекст даёт вьюха)
    "templates/storefront/_page_blocks.html": "M6b1a, А-14",
    "templates/storefront/_detail_sections.html": "M6b1a, А-11 (поток из `own_page`)",
    "templates/storefront/_event_tabs.html": "M6b1a, А-11",
    "templates/storefront/product_detail.html": "M6b1a, А-10",
    "templates/storefront/service_detail.html": "M6b1a, А-11",
    "templates/storefront/service_slots.html": "M6b1a, А-11",
    "templates/storefront/stay_detail.html": "M6b1a, А-11",
    "templates/storefront/event_detail.html": "M6b1a, А-11",
    "templates/storefront/tour_detail.html": "M6b1a, А-11",
    "templates/storefront/promotion_detail.html": "M6b1a, А-10",
    "templates/storefront/sections/_block_list.html": "M6b1b, А-36",
    "templates/tenant/site_home.html": "M6c1 (Студия)",
}
#: Б — сквозные обходчики формата блоков (§6.2 Б)
B = {
    "apps/core/management/commands/drop_stray_site_search.py": "M6b2: обход + `patch_system`",
    "apps/tenants/demo_i18n.py": "M6b4: `patch_system(caller='demo_i18n')`",
    "apps/core/hero_tiles.py": "M6b2: проверка обхода копий (`prune_label_overlays`)",
}
#: В — не правятся, с причиной
_FIXED = "только фикс-хост типа страницы через тег `page_blocks`; хоста объекта нет"
C = {
    "apps/imports/cscart.py": "пишет только хост типа `info`; `ContentPage` рождается наследующей (план стопки 19 §2а)",
    "apps/core/structure_migration.py": "ядро переноса (M6b3): читает старое хранилище ради `candidate` (18d-10)",
    "apps/tenants/onboarding.py": "общие хосты типов при создании сайта",
    "apps/tenants/sitetemplates.py": "общие хосты типов при создании сайта",
    "apps/core/page_axes_migration.py": "FB-31.7 по индексу `build_index` (фильтр `{}` — А-24)",
    "apps/core/content_pages.py": "`seite:<slug>` — стопка 19 (M6e1)",
    "apps/core/content_page_views.py": "`seite:<slug>` — стопка 19 (M6e1); `raw_config` страницы",
    "apps/core/confirmation_page.py": "фикс-хост подтверждения",
    "apps/core/not_found_page.py": "фикс-хост 404; копию не видит (замок 45)",
    "apps/core/page_title.py": "заголовки фикс-хостов типов",
    "apps/core/design_page.py": "главная и «Design»",
    "apps/core/page_parts.py": "оси фикс-хостов типов (правило `promo_parts` — А-12)",
    "apps/core/studio_pages.py": "реестр настроек типов страниц",
    "apps/core/context.py": "А-13 «не правится»: шаблоны настроек копии из `site` не читают",
    "apps/core/media_registry.py": "блоки реестром не сканируются (строка docstring)",
    "apps/booking/models.py": "определение поля `page_override`",
    "apps/catalog/models.py": "определение поля `page_override`",
    "apps/events/models.py": "определение поля `page_override`",
    "apps/promotions/models.py": "определение поля `page_override`",
    "apps/stays/models.py": "определение поля `page_override`",
    "apps/booking/views.py": "форма услуги: вкладка старого хранилища — снимает M6c4",
    "apps/collections/public_views.py": "`raw_config`: лукбук и галерея — фикс-хосты",
    "apps/orders/public_views.py": "`raw_config`: корзина и Kombi — стопка 19 (M6d2)",
    "templates/tenant/_board_columns_panel.html": "комментарий (порядок как в `page_blocks`)",
    "templates/tenant/_cb_row.html": "строка Студии: хост приходит готовым (Студия — M6c1)",
    "templates/tenant/content_page_form.html": "`seite:<slug>` — стопка 19 (M6f1)",
    "templates/storefront/content_page.html": "`seite:<slug>` — стопка 19 (M6e1)",
    "templates/storefront/listing.html": 'комментарий наследнику (`page_blocks "<хост>"`)',
    "templates/storefront/_confirmation_after.html": _FIXED,
}
for _name in (
    "about anfrage blog_detail blog_index booking_index booking_slots cart combo_detail combos "
    "event_calendar event_index finder gallery gift_voucher lehrer_index lookbook loyalty "
    "message_contact not_found passes reviews service_index shipping_info stay_index team "
    "tour_index wishlist"
).split():
    C[f"templates/storefront/{_name}.html"] = _FIXED

#: девять файлов с `raw_config(` (42 вхождения) — отнесены к А или В до кода (§6.2)
RAW_CONFIG_FILES = {
    "apps/booking/public_views.py": "A",
    "apps/collections/public_views.py": "C",
    "apps/core/content_page_views.py": "C",
    "apps/core/page_settings.py": "A",
    "apps/events/public_views.py": "A",
    "apps/orders/public_views.py": "C",
    "apps/promotions/public_views.py": "A",
    "apps/stays/public_views.py": "A",
    "apps/tenants/templatetags/siteui.py": "A",
}


def _found() -> set[str]:
    out = set()
    for base, suffix in (("apps", "*.py"), ("templates", "*.html")):
        for path in (ROOT / base).rglob(suffix):
            rel = path.relative_to(ROOT).as_posix()
            if "/tests/" in rel or "/migrations/" in rel:
                continue
            text = path.read_text(encoding="utf-8")
            if PATTERNS.search(text):
                out.add(rel)
            elif "/templatetags/" in rel and "tenant.site_config" in text:
                out.add(rel)
    return out


def test_m6_raw_config_files_classified_before_code():
    """Девять файлов с `raw_config(` — каждый в А или В (первый коммит M6b1a)."""
    found = {
        p.relative_to(ROOT).as_posix()
        for p in (ROOT / "apps").rglob("*.py")
        if "/tests/" not in p.as_posix() and "raw_config(" in p.read_text(encoding="utf-8")
    }
    assert found == set(RAW_CONFIG_FILES), sorted(found ^ set(RAW_CONFIG_FILES))
    for rel, cls in RAW_CONFIG_FILES.items():
        assert rel in (A if cls == "A" else C), rel


@pytest.mark.xfail(
    strict=True,
    reason="18d-10: перечень полон (P19 стопки 19); третье условие «строки А на Python зовут `page()`» красное на 15 писателях/обходчиках/охранах — вопрос владельцу (план стопки 19 §9 В4)",
)
def test_m6_readers_classified():
    found = _found()
    listed = set(A) | set(B) | set(C)
    assert not (set(A) & set(B)) and not (set(A) & set(C)) and not (set(B) & set(C))
    missing = sorted(found - listed)
    assert not missing, f"новый читатель без записи в перечне: {missing}"
    stale = sorted(p for p in listed if not (ROOT / p).exists())
    assert not stale, stale
    for rel, why in C.items():
        assert why.strip(), rel
    # строки А на Python читают через одну точку чтения
    unread = sorted(
        rel
        for rel in A
        if rel.endswith(".py")
        and rel != "apps/core/object_structure.py"
        and not READS_PAGE.search((ROOT / rel).read_text(encoding="utf-8"))
    )
    assert not unread, f"строки А читают мимо `page()`: {unread}"


M6B1A_FILES = (
    "apps/core/detail_parts.py",
    "apps/tenants/templatetags/siteui.py",
    "apps/promotions/public_views.py",
    "apps/promotions/promo_parts.py",
    "apps/booking/public_views.py",
    "apps/stays/public_views.py",
    "apps/events/public_views.py",
    "apps/catalog/management/commands/lmiv_info_audit.py",
)


@pytest.mark.parametrize("rel", M6B1A_FILES)
def test_m6b1a_readers_read_through_page(rel):
    """Срезовая половина замка 37: строки А среза M6b1a читают через `page()`."""
    assert rel in A
    assert READS_PAGE.search((ROOT / rel).read_text(encoding="utf-8")), rel


# ───────── 41: сторожа «до» ─────────

GUARDS = {
    "apps/core/tests/golden_fb31p5": 94,
    "apps/catalog/tests/golden_fb3016": 79,
    "apps/promotions/tests/golden_fb31p3": 49,
}
GUARD_MODULES = (
    "apps/core/tests/test_fb31p5_detail_golden.py",
    "apps/core/tests/test_fb31p5_object_golden.py",
    "apps/catalog/tests/test_fb3016_catalog_golden.py",
    "apps/promotions/tests/test_fb31p3_promo_golden.py",
)
#: отпечаток трёх каталогов на верхушке M6a2 (6647907) — эталоны не переснимаются (§12.2)
GUARD_DIGEST = "b63ecd98fa4962a956b2f9b697dd6f9877933d1d6421466e9e3347e3034f5cc3"


def _digest() -> str:
    h = hashlib.sha256()
    for rel in sorted(GUARDS):
        for path in sorted((ROOT / rel).rglob("*.html")):
            h.update(path.relative_to(ROOT).as_posix().encode())
            h.update(path.read_bytes())
    return h.hexdigest()


def test_m6_legacy_goldens_unchanged():
    """Режим «legacy»: эталоны не переснимаются, модули несут шов, HTML сверяют сами модули."""
    for rel, count in GUARDS.items():
        assert len(list((ROOT / rel).rglob("*.html"))) == count, rel
    assert _digest() == GUARD_DIGEST
    for rel in GUARD_MODULES:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert re.search(r"^M6_LEGACY_OBJECTS = True", text, re.M), rel


# ───────── 48: аудит LMIV читает эффективную страницу ─────────


@pytest.mark.django_db
def test_m6_lmiv_audit_reads_effective_page(monkeypatch):
    from django.db import connection

    before = getattr(connection, "tenant", None)
    try:
        _lmiv_case(monkeypatch)
    finally:
        connection.tenant = before


def _lmiv_case(monkeypatch):
    from apps.catalog.management.commands import lmiv_info_audit
    from apps.core import object_structure as os_
    from apps.core.tests.test_fb33_m6a2_support import (
        full_rights,
        legacy,
        make_tenant,
        product,
        stored,
    )
    from apps.tenants.models import Tenant

    # копия скрыла «info», пока сайт не был сайтом еды (писатель у еды скрыть не даёт)
    tenant = make_tenant("online_shop")
    own = product()
    r = os_.ref("product", own)
    value = os_.candidate(tenant.site_config, r, own)
    value["sections"]["hidden"] = ["info"]
    os_.write(r, value, user=full_rights(monkeypatch), base=os_.fingerprint(stored(own)))
    own.refresh_from_db()
    Tenant.objects.filter(pk=tenant.pk).update(business_type="bakery")
    tenant.business_type = "bakery"
    old = legacy(product(page_override={"hidden": ["info"]}))  # не тронут — считается
    product(page_override={"hidden": ["info"]})  # наследует: старое отличие не читается
    assert old.structure == {} and os_.state_of(own) == "own"
    assert lmiv_info_audit.products_hiding_info(tenant.site_config) == 2
