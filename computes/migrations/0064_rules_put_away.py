"""Placement and redundancy rules are not offered for now. What a redundancy rule said is kept by the VMs it was for, so that none loses its redundancy."""
from django.db import migrations


def put_away(apps, schema_editor):
    alias = schema_editor.connection.alias
    Cluster, Rule, Apart, Instance = (apps.get_model(*name).objects.using(alias) for name in (("computes", "Cluster"), ("computes", "RestartRule"), ("computes", "ApartRule"), ("instances", "Instance")))
    clusters = {cluster.pk: cluster for cluster in Cluster.all()}
    for vm in Instance.filter(is_template=False).select_related("compute").iterator() if Rule.exists() else ():
        host, tags = vm.compute, set(vm.tags.values_list("pk", flat=True))
        said = {}
        for rule in Rule.order_by("place", "pk"):
            cluster = clusters[rule.cluster_id]
            if (cluster.customer, cluster.name) != (host.customer, host.cluster):
                continue
            groups = [path for key, path in rule.vm_groups if key == cluster.pk]
            if rule.tag_id not in tags and not any(vm.vm_group == path or vm.vm_group.startswith(path + " / ") for path in groups):
                continue
            if rule.restart is not None and vm.remote_restart is None and "remote_restart" not in said:
                said["remote_restart"] = rule.restart
                if rule.restart and rule.group:
                    said["redundancy_group"] = rule.group
            if rule.pinned:
                said["pinned"] = True
            if rule.on_crash and not vm.on_crash:
                said.setdefault("on_crash", rule.on_crash)
        if said:
            Instance.filter(pk=vm.pk).update(**said)
    Rule.all().delete()
    Apart.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ("computes", "0063_no_resource_pool"),
        ("instances", "0064_days_of_use"),
    ]

    operations = [
        migrations.RunPython(put_away, migrations.RunPython.noop),
    ]
