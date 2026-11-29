"""FB-33 M6a1: `ContentPage.structure` — своя структура страницы (план fb33-m6 §4.1, §4.5).

Одна таблица на миграцию: несколько ACCESS EXCLUSIVE в одной транзакции на JOIN-таблицах
витрины давали бы взаимную блокировку. `ADD COLUMN … jsonb NOT NULL DEFAULT '{}'` на
Postgres 16 — правка каталога без переписи таблицы; таймаут блокировки — снаружи (`PGOPTIONS`
шага [6b] `scripts/deploy.sh`). Существующие строки — `{}` («не тронуто»).
"""

from django.db import migrations, models

import apps.core.models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0021_banner_show_on"),
    ]

    operations = [
        migrations.AddField(
            model_name="contentpage",
            name="structure",
            field=models.JSONField(
                blank=True, db_default={}, default=apps.core.models.structure_born, editable=False
            ),
        ),
    ]
