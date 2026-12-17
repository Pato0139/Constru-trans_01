import unicodedata

from django.db import migrations, models


def nombre(value):
    value = unicodedata.normalize("NFKD", str(value or "").casefold())
    return " ".join("".join(c for c in value if not unicodedata.combining(c)).split())


def codigo(value):
    return " ".join(str(value or "").strip().upper().split())


def rellenar(apps, schema_editor):
    alias = schema_editor.connection.alias
    for model_name, source, target, normalizer in (
        ("Marca", "nombre", "nombre_normalizado", nombre),
        ("UnidadMedida", "codigo", "codigo_normalizado", codigo),
        ("UnidadMedida", "nombre", "nombre_normalizado", nombre),
        ("MaterialConstruccion", "nombre", "nombre_normalizado", nombre),
    ):
        Model = apps.get_model("catalogo", model_name)
        for row in Model.objects.using(alias).only("pk", source).iterator():
            Model.objects.using(alias).filter(pk=row.pk).update(**{target: normalizer(getattr(row, source))})


class Migration(migrations.Migration):

    dependencies = [
        ('catalogo', '0014_categoria_identidad_normalizada'),
    ]

    operations = [
        migrations.AddField(
            model_name='marca',
            name='nombre_normalizado',
            field=models.CharField(blank=True, editable=False, max_length=200, null=True),
        ),
        migrations.AddField(
            model_name='materialconstruccion',
            name='nombre_normalizado',
            field=models.CharField(blank=True, editable=False, max_length=200, null=True),
        ),
        migrations.AddField(
            model_name='unidadmedida',
            name='codigo_normalizado',
            field=models.CharField(blank=True, editable=False, max_length=10, null=True),
        ),
        migrations.AddField(
            model_name='unidadmedida',
            name='nombre_normalizado',
            field=models.CharField(blank=True, editable=False, max_length=100, null=True),
        ),
        migrations.RunPython(rellenar, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='marca', name='nombre_normalizado',
            field=models.CharField(blank=True, default='', editable=False, max_length=200),
        ),
        migrations.AlterField(
            model_name='materialconstruccion', name='nombre_normalizado',
            field=models.CharField(blank=True, default='', editable=False, max_length=200),
        ),
        migrations.AlterField(
            model_name='unidadmedida', name='codigo_normalizado',
            field=models.CharField(blank=True, default='', editable=False, max_length=10),
        ),
        migrations.AlterField(
            model_name='unidadmedida', name='nombre_normalizado',
            field=models.CharField(blank=True, default='', editable=False, max_length=100),
        ),
        migrations.AddConstraint(
            model_name='marca',
            constraint=models.UniqueConstraint(fields=('nombre_normalizado',), name='uq_marca_nombre_normalizado'),
        ),
        migrations.AddConstraint(
            model_name='materialconstruccion',
            constraint=models.UniqueConstraint(condition=models.Q(('catalogo__isnull', False), ('marca__isnull', False)), fields=('catalogo', 'marca', 'unidad_medida', 'nombre_normalizado'), name='uq_material_identidad_cat_marca'),
        ),
        migrations.AddConstraint(
            model_name='materialconstruccion',
            constraint=models.UniqueConstraint(condition=models.Q(('catalogo__isnull', False), ('marca__isnull', True)), fields=('catalogo', 'unidad_medida', 'nombre_normalizado'), name='uq_material_identidad_cat_sin_marca'),
        ),
        migrations.AddConstraint(
            model_name='materialconstruccion',
            constraint=models.UniqueConstraint(condition=models.Q(('catalogo__isnull', True), ('marca__isnull', False)), fields=('marca', 'unidad_medida', 'nombre_normalizado'), name='uq_material_identidad_sin_cat_marca'),
        ),
        migrations.AddConstraint(
            model_name='materialconstruccion',
            constraint=models.UniqueConstraint(condition=models.Q(('catalogo__isnull', True), ('marca__isnull', True)), fields=('unidad_medida', 'nombre_normalizado'), name='uq_material_identidad_sin_cat_marca_sin'),
        ),
        migrations.AddConstraint(
            model_name='unidadmedida',
            constraint=models.UniqueConstraint(fields=('codigo_normalizado',), name='uq_unidad_codigo_normalizado'),
        ),
        migrations.AddConstraint(
            model_name='unidadmedida',
            constraint=models.UniqueConstraint(fields=('nombre_normalizado',), name='uq_unidad_nombre_normalizado'),
        ),
    ]
