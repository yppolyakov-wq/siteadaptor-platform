# FB-33 стопка 32 — передача сессии 32-G (срезы 32g, 32h), 2026-12-22

Сессия остановлена потолком контекста (206 тыс. из 200). 32g написан, 32h — только замок (текст ниже), код не начат.

## Сделано — 32g (ссылка владельца в `href`)
- `normalize`: `archetypes.<key>.button_url` через `_menu_href`; форма обложек опасную ссылку не пишет, остаётся прежняя, владелец видит
  существующее сообщение `home_texts.url_note` (новых строк нет).
- Вывод через `safe_href`: обложка раздела, CTA (три вида), видео галереи; `video.embed_info` для вида `link` с чужой схемой — `None`.
- Найдено сверх задания: CTA через перевод (`i18n.<язык>.cta.button_url` накладывается после `normalize`) и `gallery_video`.
- `safe_href` дополнительно режет `/\host` и управляющие символы; оба правила пропускают `?…` (раньше отбрасывали).
- Осталась разница правил: `_menu_href` отбрасывает пробелы внутри адреса и любой `\`, `safe_href` — нет. Адрес без `/` в начале
  (`termin/`) в обложке больше не ссылка — как у меню и слайдов. `_menu_href` режет до 500 знаков.
- Замок `apps/tenants/tests/test_fb33_s32g_href.py`: до кода 48 красных из 80, после — все зелёные. Сканер шаблонов ищет `button_url`,
  `block.url`, `v.src` в `href`/`action` без `safe_href`; новые имена полей он сам не узнает.

## Осталось
1. **32g:** `preflight.py --slice --base eafd47e8` (не гонялся), `security-reviewer` по диффу (не запускался), строки в
   `docs/skill-feedback.md` и `docs/pitfalls.md`.
2. **Документы:** ID 32g и 32h в `docs/task-catalog.md`, план (§2 — абзац, §3 — строки, зависимость 32b2), `docs/fb33-map.md` и
   `work_map.py --graph`; отметить (9) в roadmap `32-AB-review-medium`.
3. **32h:** замок ниже — в `apps/core/tests/test_fb33_s32h_status_manager.py`; на текущем коде 6 красных из 7 (зелёный —
   `test_explicit_delete_of_a_code_not_in_the_form_list`). Затем код и отметка (3) в roadmap.
4. **В roadmap** (LOW, код до стопки 32, не чинено): `next` проверяется вразнобой — часть вьюх `core/views.py`, `stays/views.py`,
   `aggregator/account_views.py` смотрит только на первый `/` и `//`; POST `deal_link` (`core/views.py`) не проверяет `next` совсем.
   Свести к `owner_login.safe_next`.

## Рецепт 32h (`status_manager_save`, внутри `mutate`)
- После разбора `custom_code` и ДО `new_label`: каждый `stored`, которого нет в `seen` и у которого нет `del_<код>`, добавить как есть,
  код — в `seen` и в `kept`. Пустая подпись у показанного статуса — не удаление: оставить прежнюю запись. Сейчас она его удаляет молча.
- Переходы: к присланным добавить сохранённые из свежей строки, у которых `src` или `dst` входит в `kept`; дальше прежние проверки
  (`known`, роль источника) — переход в удалённый статус отпадёт сам.
- Не решено: статус, который соседняя вкладка удалила, форма создаёт заново (место остаётся занятым — безопасная сторона).

## Просмотренные места вывода адресов
| Место | Итог |
|---|---|
| Обложка раздела `archetypes.<key>.button_url` | дыра, исправлено |
| CTA главной `cta.button_url` | база чиста, перевод — дыра; исправлено на выводе |
| Видео галереи `gallery_video` | дыра (вид `link`), исправлено |
| Кнопка-блок `block.url` | `safe_href` уже был |
| Слайды, баннеры (библиотека, блок), меню, шапка, подвал | `_menu_href` на выводе, перевод и старые записи закрыты |
| `Tenant.social_links`, `Teacher.instagram_url` | значение без `http` получает префикс соцсети — безопасно |
| `map_url`, `website_url`, `Teacher.website`, `Event.online_url` | `URLField` через форму; `website_url` на витрине — только https и подтверждённый хост |
| `external_url` товара и услуги (импорт) | в портал — только https и подтверждённый хост |
| Переадресации (`LegacyRedirect`: форма, CSV, импорт) | `clean_target`: только внутренний путь |
| Богатый текст | белый список схем `richtext.ALLOWED_URL_SCHEMES` |
| `tracking_url`, `wa_url`, карта события, Telegram | адрес собирает код |
| Письма, Mini App, бот | адреса собирает код; `event.online_url` — только в текстовом письме |
| `src` картинок | схема не исполняется; не менялось |
| Портал (`offer_url`, `portal_url`, `more_url`, `map_url`) | просмотрен по источникам полей, не построчно |

## Замок 32h (дословно)
```python
"""FB-33 32h: «Status verwalten» не удаляет чужой свой статус.

Форма знает только статусы на момент открытия. Статус, добавленный соседней вкладкой, она
не показывала — молчание не удаление; удаляет только явный `del_<код>`. Иначе сделки в нём
перестают занимать место (`status_registry.active_statuses_for`) — двойная бронь.
"""

from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone

from apps.core import status_registry
from apps.core.tests.test_fb33_s30d_photo_writers import _req
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _tenant_urlconf(settings):
    settings.ROOT_URLCONF = "config.urls_tenant"


def _def(code, label=None, role="active"):
    return status_registry.def_from_role(code, label or code.title(), role, kind="booking")


OWN, NEW = _def("wartet"), _def("anzahlung", "Anzahlung da")
OWN_EDGE = {"src": "confirmed", "dst": "wartet"}
NEW_EDGES = [{"src": "confirmed", "dst": "anzahlung"}, {"src": "anzahlung", "dst": "wartet"}]
FORM = {
    "custom_code": ["wartet"],
    "label_wartet": "Wartet",
    "role_wartet": "active",
    "edge": ["confirmed|wartet"],
}


def _save(data):
    """Запрос держит бизнес с одним статусом; в базе уже лежит второй — от соседней вкладки."""
    from apps.core import views

    tenant = TenantFactory(
        schema_name="public",
        slug="s32h",
        name="C",
        site_config={"status_defs": {"booking": [OWN]}, "status_edges": {"booking": [OWN_EDGE]}},
    )
    Tenant.objects.filter(pk=tenant.pk).update(
        site_config={
            "status_defs": {"booking": [OWN, NEW]},
            "status_edges": {"booking": [OWN_EDGE, *NEW_EDGES]},
        }
    )
    resp = views.status_manager_save(_req("/x", data, tenant), kind="booking")
    assert resp.status_code == 302
    fresh = Tenant.objects.get(pk=tenant.pk)
    cfg = fresh.site_config
    return (
        fresh,
        {d["code"]: d for d in cfg.get("status_defs", {}).get("booking", [])},
        cfg.get("status_edges", {}).get("booking", []),
    )


def test_status_from_other_tab_survives_with_its_edges():
    _t, defs, edges = _save(FORM)
    assert defs["anzahlung"] == NEW
    assert defs["wartet"]["label"] == "Wartet"
    assert all(e in edges for e in (OWN_EDGE, *NEW_EDGES))
    assert len(edges) == 3


def test_explicit_delete_still_works_and_drops_only_its_edges():
    _t, defs, edges = _save({**FORM, "del_wartet": "on"})
    assert set(defs) == {"anzahlung"}
    assert edges == [NEW_EDGES[0]]


def test_explicit_delete_of_a_code_not_in_the_form_list():
    _t, defs, edges = _save({**FORM, "del_anzahlung": "on"})
    assert set(defs) == {"wartet"}
    assert edges == [OWN_EDGE]


def test_unticked_edge_of_shown_status_is_still_removed():
    _t, defs, edges = _save({**FORM, "edge": []})
    assert set(defs) == {"wartet", "anzahlung"}
    assert OWN_EDGE not in edges


def test_blank_label_is_not_a_delete():
    _t, defs, _e = _save({**FORM, "label_wartet": ""})
    assert defs["wartet"]["label"] == OWN["label"]


def test_new_status_with_the_same_code_does_not_duplicate_the_neighbour():
    _t, defs, _e = _save({**FORM, "new_label": "Anzahlung", "new_role": "cancelled"})
    assert defs["anzahlung"] == NEW


def test_deal_in_the_kept_status_still_blocks_the_slot():
    from apps.booking.models import Booking, Resource
    from apps.booking.services import overlapping
    from apps.promotions.models import Customer

    start = timezone.now() + timedelta(days=2)
    end = start + timedelta(hours=1)
    resource = Resource.objects.create(name="Tisch 1")
    Booking.objects.create(
        resource=resource,
        customer=Customer.objects.create(name="A", email="a@example.com"),
        start=start,
        end=end,
        status="anzahlung",
    )
    tenant, _defs, _edges = _save(FORM)
    assert "anzahlung" in status_registry.active_statuses_for("booking", tenant)
    with mock.patch.object(status_registry, "_current_tenant", return_value=tenant):
        assert overlapping(resource, start, end).count() == 1
```
