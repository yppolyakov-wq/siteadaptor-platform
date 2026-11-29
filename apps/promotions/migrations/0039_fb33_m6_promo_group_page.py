"""FB-33 M6a1: `PromoGroupPage` — страница группы акций со своей структурой (план fb33-m6 §4.5).

Новая таблица (решение 3); строку создаёт перенос или первая запись, группа без строки читается
по-старому. Одна таблица на миграцию.
"""

import uuid

from django.db import migrations, models

import apps.core.models


class Migration(migrations.Migration):
    dependencies = [
        ("promotions", "0038_fb33_m6_promotion_structure"),
    ]

    operations = [
        migrations.CreateModel(
            name="PromoGroupPage",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "structure",
                    models.JSONField(
                        blank=True,
                        db_default={},
                        default=apps.core.models.structure_born,
                        editable=False,
                    ),
                ),
                ("key", models.CharField(max_length=64, unique=True)),
                ("host", models.CharField(max_length=48, unique=True)),
            ],
            options={
                "ordering": ["key"],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("key", ""), _negated=True),
                        name="promo_group_page_key_nonempty",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("host", ""), _negated=True),
                        name="promo_group_page_host_nonempty",
                    ),
                ],
            },
        ),
    ]
