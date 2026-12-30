from django.db import migrations


def forget(apps, schema_editor):
    """Pools marked Local: the panel finds out by itself now which pools hosts share."""
    apps.get_model("storages", "PoolSharing").objects.filter(mode="local").delete()


class Migration(migrations.Migration):
    dependencies = [("storages", "0003_poolsharing")]
    operations = [migrations.RunPython(forget, migrations.RunPython.noop)]
