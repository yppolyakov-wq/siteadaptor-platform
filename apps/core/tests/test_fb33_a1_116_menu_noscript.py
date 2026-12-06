"""FB-33 стопка 20d, A1-11.6: вкладки экрана «Menü» без JS — `<noscript>` со ссылками `?tab=`.

Кнопки вкладок без JS ничего не делают; три ссылки в `<noscript>` открывают каждую вкладку
рендером `?tab=` (сервер выбирает панель). Подписи — прежние msgid, новых строк нет.
"""

import re

import pytest

from apps.core.tests.test_fb33_m5c3m_menu_tab import TABS, _get
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db

LABELS = {"top": "Kopfzeile", "bottom": "Untere Leiste (Handy)", "footer": "Fußzeile"}


def _noscript(body):
    m = re.search(r"<noscript>(.*?)</noscript>", body, re.S)
    assert m, "нет <noscript> у вкладок меню"
    return m.group(1)


def test_noscript_links_per_tab():
    tenant = TenantFactory(schema_name="public", slug="a116ns", name="M")
    ns = _noscript(_get(tenant))
    for key in TABS:
        assert re.search(rf'<a [^>]*href="\?tab={key}"[^>]*>\s*{re.escape(LABELS[key])}\s*</a>', ns)


@pytest.mark.parametrize("key", TABS)
def test_noscript_current_tab_link_has_aria_current(key):
    tenant = TenantFactory(schema_name="public", slug=f"a116{key}", name="M")
    ns = _noscript(_get(tenant, f"?tab={key}"))
    links = re.findall(r"<a ([^>]*)>", ns)
    assert len(links) == len(TABS)
    assert all(re.search(r'class="[^"]*\bui-tab\b', a) for a in links)
    current = [a for a in links if 'aria-current="page"' in a]
    assert len(current) == 1
    assert f'href="?tab={key}"' in current[0]
    assert 'class="ui-tabs' in ns
