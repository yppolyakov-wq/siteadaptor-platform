from django.db import migrations, models


class Migration(migrations.Migration):
    """Короткий номер выдачи: колонка без значения по умолчанию (старые заказы — без номера) и
    счётчик 1…999 по кругу в схеме бизнеса."""

    dependencies = [
        ("orders", "0034_fb34_14_inscription"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="pickup_number",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.RunSQL(
            sql="CREATE SEQUENCE orders_pickup_number_seq AS smallint MINVALUE 1 MAXVALUE 999 CYCLE",
            reverse_sql="DROP SEQUENCE IF EXISTS orders_pickup_number_seq",
        ),
    ]
