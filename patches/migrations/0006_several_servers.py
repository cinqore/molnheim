import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("computes", "0064_rules_put_away"),
        ("patches", "0005_unchecked_certificate"),
    ]

    operations = [
        migrations.AlterModelOptions(name="patchserver", options={"ordering": ["name", "pk"]}),
        migrations.AddField(model_name="patchserver", name="name", field=models.CharField(blank=True, default="", max_length=64)),
        migrations.AddField(model_name="patchserver", name="everything", field=models.BooleanField(default=True)),
        migrations.AddField(model_name="patchserver", name="organizations", field=models.JSONField(blank=True, default=list)),
        migrations.AddField(model_name="patchserver", name="clusters", field=models.ManyToManyField(blank=True, related_name="+", to="computes.cluster")),
        migrations.AddField(model_name="patchserver", name="vm_groups", field=models.JSONField(blank=True, default=list)),
        migrations.AlterField(model_name="patchstate", name="system", field=models.PositiveIntegerField()),
        migrations.AddField(model_name="patchstate", name="server", field=models.ForeignKey(
            null=True, on_delete=django.db.models.deletion.CASCADE, related_name="states", to="patches.patchserver")),
    ]
