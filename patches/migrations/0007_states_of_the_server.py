from django.db import migrations


def fill(apps, schema_editor):
    """What was read is the one server's, as there was."""
    server = apps.get_model("patches", "PatchServer").objects.order_by("pk").first()
    states = apps.get_model("patches", "PatchState").objects.filter(server=None)
    if server:
        states.update(server=server)
    else:
        states.delete()


class Migration(migrations.Migration):

    dependencies = [("patches", "0006_several_servers")]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
