from django.core.management.color import no_style
from django.db import migrations, models
from django.utils.translation import gettext_noop as _


def add(apps, schema_editor):
    setting = apps.get_model("appsettings", "AppSettings")
    alias = schema_editor.connection.alias
    # see 0014: move a PostgreSQL id sequence past the fixed ids first
    with schema_editor.connection.cursor() as cursor:
        for sql in schema_editor.connection.ops.sequence_reset_sql(no_style(), [setting]):
            cursor.execute(sql)
    setting.objects.using(alias).get_or_create(key="RELEASE_CHECK", defaults={
        "name": _("New Molnheim versions"), "value": "False", "choices": "True,False",
        "description": _("Asks GitHub once a day. Nothing about this panel is sent.")})


def remove(apps, schema_editor):
    apps.get_model("appsettings", "AppSettings").objects.using(schema_editor.connection.alias).filter(key="RELEASE_CHECK").delete()


class Migration(migrations.Migration):
    dependencies = [("appsettings", "0046_panelbackup_copy")]

    operations = [
        migrations.CreateModel(name="Release", fields=[
            ("id", models.PositiveSmallIntegerField(primary_key=True, serialize=False)),
            ("version", models.CharField(default="", max_length=30)),
            ("asked", models.DateTimeField(null=True)),
        ]),
        migrations.RunPython(add, remove),
    ]
