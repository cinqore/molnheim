from django.db import migrations
from django.utils.translation import gettext_noop as _

OLD, NEW = "Who must set it up", _("Who must use two-factor")


def rename(to):
    return lambda apps, schema_editor: apps.get_model("appsettings", "AppSettings").objects.using(schema_editor.connection.alias).filter(key="TWO_FACTOR_REQUIRED").update(name=to)


class Migration(migrations.Migration):
    dependencies = [("appsettings", "0047_release")]
    operations = [migrations.RunPython(rename(NEW), rename(OLD))]
