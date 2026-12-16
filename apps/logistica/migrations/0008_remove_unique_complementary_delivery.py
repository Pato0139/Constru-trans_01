from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("logistica", "0007_alter_entrega_options_entrega_es_complementaria_and_more"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="entrega",
            name="uq_entrega_complementaria_pedido",
        ),
    ]
