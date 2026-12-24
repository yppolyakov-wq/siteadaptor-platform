"""FB-34 D4: цифры о товаре (`Product.facts`) и их переводы.

Две колонки одной таблицы с `DEFAULT` в базе — на Postgres 16 правка каталога без переписи."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0049_fb33_m6_combo_structure"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="facts",
            field=models.TextField(blank=True, db_default="", default=""),
        ),
        migrations.AddField(
            model_name="product",
            name="facts_i18n",
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
    ]
