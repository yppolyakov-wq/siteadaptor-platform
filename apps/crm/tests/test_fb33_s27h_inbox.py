"""FB-33 27h (`20-d4-rest`, inbox): анонимный тред без адреса.

У `inbox.Conversation`/`Message` нет поля адреса (`external_ref` — id треда канала), поэтому
анонимный тред по адресу не находится — строка в карте DSGVO (`docs/dsgvo-review.md`).
Сторож: появится поле адреса — его место в `dsgvo._email_linked`, иначе Art. 15/17 по адресу
его не увидят. `note` предложения без FK чистит правило `clear` в `ERASURE_POLICY`.
"""

import pathlib

import pytest
from django.apps import apps as django_apps
from django.db import models

from apps.crm import dsgvo

ROOT = pathlib.Path(__file__).resolve().parents[3]
ADDRESS_HINTS = ("email", "mail", "recipient", "phone", "address", "adresse")


@pytest.mark.parametrize("label", ["inbox.Conversation", "inbox.Message"])
def test_inbox_has_no_address_field(label):
    model = django_apps.get_model(label)
    for field in model._meta.get_fields():
        if not getattr(field, "concrete", False) or field.is_relation:
            continue
        name = field.name.lower()
        assert not isinstance(field, models.EmailField), (
            f"{label}.{field.name}: поле адреса — добавьте его в dsgvo._email_linked"
        )
        assert not any(h in name for h in ADDRESS_HINTS), (
            f"{label}.{field.name}: похоже на адрес — добавьте в dsgvo._email_linked "
            "или поясните здесь, почему не адрес"
        )


def test_offer_note_cleared_by_erasure_policy():
    rule, fields = dsgvo.ERASURE_POLICY["orders.Offer"]
    assert rule == "clear" and "note" in fields


def test_dsgvo_map_names_anonymous_thread():
    text = (ROOT / "docs" / "dsgvo-review.md").read_text(encoding="utf-8")
    assert "анонимный тред" in text and "по адресу не находится" in text
