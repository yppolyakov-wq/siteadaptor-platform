"""FB-33 32-ABR: настоящая гонка двух транзакций за `site_config` — две связи с базой.

Замки 32b1/32b2 подменяют свежую строку заранее (одна связь); здесь соседняя вкладка держит строку
незафиксированной, запрос Студии обязан дождаться её и слиться с тем, что она записала.
"""

import threading
import time

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import close_old_connections, connection, connections, transaction

from apps.core.tests import test_fb33_s32b2_studio_write as s32b2
from apps.tenants import siteconfig
from apps.tenants.models import Tenant
from apps.tenants.tests.factories import TenantFactory

pytestmark = pytest.mark.django_db(transaction=True)

WAIT = 20


@pytest.fixture(autouse=True)
def _env(settings, tmp_path):
    settings.ROOT_URLCONF = "config.urls_tenant"
    settings.MEDIA_ROOT = str(tmp_path)
    yield
    ContentType.objects.clear_cache()


def _tenant() -> Tenant:
    return TenantFactory(
        schema_name="public",
        slug="s32abr",
        name="C",
        site_config=siteconfig.normalize(s32b2.BASE),
        enabled_locales=["de", "ru"],
        default_locale="de",
    )


def _someone_waits(pid: int) -> bool:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))", [pid]
        )
        return cur.fetchone()[0] > 0


def _race(tenant, write_other, write_own) -> bool:
    """Поток держит строку с записью `write_other` и фиксирует её, только когда `write_own` уже ждёт
    блокировки (или закончил, не дождавшись). True — ожидание было."""
    held, waited, errors = threading.Event(), [], []
    done = threading.Event()

    def other():
        try:
            with transaction.atomic():
                row = Tenant.objects.select_for_update().get(pk=tenant.pk)
                write_other(row.site_config)
                Tenant.objects.filter(pk=row.pk).update(site_config=row.site_config)
                pid = connection.connection.info.backend_pid
                held.set()
                until = time.monotonic() + WAIT
                while time.monotonic() < until and not done.is_set():
                    if _someone_waits(pid):
                        waited.append(True)
                        break
                    time.sleep(0.02)
        except Exception as exc:  # noqa: BLE001 — ошибка потока — в проверку
            errors.append(exc)
        finally:
            held.set()
            connections.close_all()

    thread = threading.Thread(target=other)
    thread.start()
    try:
        assert held.wait(WAIT)
        write_own(tenant)
    finally:
        done.set()
        thread.join(WAIT)
        close_old_connections()
    assert not errors, errors
    return bool(waited)


def _foreign(cfg):
    cfg.update(s32b2.FOREIGN)
    cfg["i18n"]["ru"]["about_text"] = "Новый"


def _main_save(tenant):
    s32b2._builder(tenant, {"hero_title": "Neuer Titel"})


OWN = {name: run for name, (run, _done) in s32b2.CALLS.items()} | {"main_save": _main_save}


@pytest.mark.parametrize("name", ["gallery_video", "add_block", "use_page_template", "main_save"])
def test_s32abr_studio_waits_for_the_other_tab_and_keeps_its_write(name):
    tenant = _tenant()
    assert _race(tenant, _foreign, OWN[name]), "запись Студии ждёт блокировку"
    cfg = s32b2._raw(tenant)
    assert {k: cfg.get(k) for k in s32b2.FOREIGN} == s32b2.FOREIGN
    assert cfg["i18n"]["ru"]["about_text"] == "Новый"
    if name == "main_save":
        assert cfg["hero_title"] == "Neuer Titel"
        assert cfg["history"][0]["config"]["about_text"] == "Neu"
    else:
        assert s32b2.CALLS[name][1](cfg)


def test_s32abr_two_tabs_on_one_list_keep_both_rows():
    tenant = _tenant()

    def other(cfg):
        cfg["heroes"].append({**cfg["heroes"][0], "title": "Drei"})

    assert _race(
        tenant,
        other,
        lambda t: s32b2._builder(t, {"action": "save_hero_slide", "hero_s_title": "Vier"}),
    )
    assert s32b2._titles(s32b2._raw(tenant)) == ["Eins", "Zwei", "Drei", "Vier"]


def test_s32abr_simultaneous_requests_lose_nothing():
    """Пять запросов от одного начала сразу — без оркестровки: каждая правка на месте. Новый блок сюда
    не входит: после смены структуры главный Save сам отказывает с сообщением (FB-27 R0)."""
    start = _tenant()
    gate, errors = threading.Barrier(5), []
    jobs = [
        ("hero", lambda t: _main_save(t)),
        ("video", OWN["gallery_video"]),
        ("tpl", OWN["delete_page_template"]),
        (
            "slide",
            lambda t: s32b2._builder(t, {"action": "save_hero_slide", "hero_s_title": "Vier"}),
        ),
        ("intro", lambda t: s32b2._sections(t, {"intro_catalog": "Parallel"})),
    ]

    def work(run):
        try:
            tenant = Tenant.objects.get(pk=start.pk)
            gate.wait(WAIT)
            run(tenant)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=work, args=(run,)) for _n, run in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(WAIT * 2)
    assert not errors, errors
    cfg = s32b2._raw(start)
    assert cfg["hero_title"] == "Neuer Titel"
    assert cfg["gallery_video"] == "https://y.be/v"
    assert not cfg.get("page_templates")
    assert "Vier" in s32b2._titles(cfg)
    assert cfg["archetypes"]["catalog"]["intro"] == "Parallel"
