from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("pedidos", "0005_alter_pedido_estado")]

    operations = [
        migrations.AddField(
            model_name="pedido",
            name="stock_reservado",
            field=models.BooleanField(default=True),
        ),
    ]
