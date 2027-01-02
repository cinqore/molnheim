from django.db import migrations


def drop(apps, schema_editor):
    """A readiness check from before the UPS was taken out still said that none is set. The start order, which it was told with, is told anew by the next check."""
    Cluster = apps.get_model("computes", "Cluster")
    for cluster in Cluster.objects.all():
        rows = cluster.readiness.get("rows")
        if rows and any(row[0] == "power" for row in rows):
            cluster.readiness["rows"] = [row for row in rows if row[0] != "power"]
            cluster.save(update_fields=["readiness"])


class Migration(migrations.Migration):
    dependencies = [("computes", "0064_rules_put_away")]
    operations = [migrations.RunPython(drop, migrations.RunPython.noop)]
