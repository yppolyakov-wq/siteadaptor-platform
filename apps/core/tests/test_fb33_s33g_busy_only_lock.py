"""FB-33 33g: `materialize_page_axes` называет «занято» только ожидание блокировки (и взаимную
блокировку); прочая ошибка базы — «ОШИБКА», журнал и код выхода не 0."""

import logging
from io import StringIO

import psycopg
import pytest
from django.core.management import CommandError, call_command
from django.db import OperationalError

from apps.core import page_axes_migration as pam
from apps.tenants.tests.factories import TenantFactory

LEGACY_CODES = True  # переносить есть что — только по старым кодам (см. conftest)

pytestmark = pytest.mark.django_db


def _site():
    return TenantFactory(site_config={"page_styles": {"services": "kopfbild"}})


def _fail(monkeypatch, cause, only=None):
    real = pam._lock

    def lock(model, pk):
        if only is not None and pk != only.pk:
            return real(model, pk)
        try:
            raise cause
        except psycopg.Error as exc:
            raise OperationalError(str(exc)) from exc

    monkeypatch.setattr(pam, "_lock", lock)


@pytest.mark.parametrize(
    "error", [psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected]
)
def test_a_lock_wait_is_busy(monkeypatch, error):
    _fail(monkeypatch, error("lock"))
    assert pam.apply_tenant(_site()).busy


def test_another_database_error_is_not_busy(monkeypatch, caplog):
    broken, healthy = _site(), _site()
    _fail(monkeypatch, psycopg.errors.DiskFull("could not extend file"), only=broken)
    out, err = StringIO(), StringIO()
    with caplog.at_level(logging.ERROR), pytest.raises(CommandError, match=broken.schema_name):
        call_command("materialize_page_axes", stdout=out, stderr=err)
    assert f"{broken.schema_name}: ОШИБКА" in err.getvalue()
    assert "занят" not in err.getvalue()
    assert any(broken.schema_name in r.getMessage() and r.exc_info for r in caplog.records)
    healthy.refresh_from_db()
    assert healthy.site_config["page_blocks"]["services"], "остальные сайты перенесены"
