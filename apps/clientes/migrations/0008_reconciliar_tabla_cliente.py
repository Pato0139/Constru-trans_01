from django.db import migrations


def reconciliar_tabla_cliente(apps, schema_editor):
    cliente = apps.get_model("clientes", "Cliente")
    tabla = cliente._meta.db_table
    tabla_anterior = "cliente_vip"
    conexion = schema_editor.connection

    with conexion.cursor() as cursor:
        tablas = set(conexion.introspection.table_names(cursor))
        if tabla in tablas and tabla_anterior in tablas:
            raise RuntimeError("Existen dos tablas de clientes. Verifica sus registros antes de migrar.")
        if tabla not in tablas:
            if tabla_anterior not in tablas:
                raise RuntimeError("No se encontró la tabla de clientes.")
            schema_editor.alter_db_table(cliente, tabla_anterior, tabla)
        columnas = {
            campo.name for campo in conexion.introspection.get_table_description(cursor, tabla)
        }

    nombre_tabla = schema_editor.quote_name(tabla)
    for nombre in ("es_vip", "fecha_vip"):
        if nombre in columnas:
            schema_editor.execute(
                f"ALTER TABLE {nombre_tabla} DROP COLUMN {schema_editor.quote_name(nombre)}"
            )


class Migration(migrations.Migration):
    dependencies = [("clientes", "0007_renombrar_tabla_cliente")]

    operations = [
        migrations.RunPython(reconciliar_tabla_cliente, reverse_code=migrations.RunPython.noop),
    ]
