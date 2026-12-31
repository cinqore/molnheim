"""What a redundancy rule said stays with its VMs when the rules are put away (computes.0064)."""
from importlib import import_module

from django.apps import apps
from django.db import connection
from django.test import TestCase

from computes.models import ApartRule, Cluster, Compute, RestartRule
from instances.models import Instance


class PutAway(TestCase):
    def test_the_vms_keep_what_their_rule_said(self):
        host = Compute.objects.create(name="a", hostname="a", login="u", type=2, customer="C", datacenter="S", cluster="lab")
        cluster = Cluster.objects.get_or_create(customer="C", datacenter="S", name="lab")[0]
        vms = [Instance.objects.create(compute=host, name=f"vm{n}", uuid=f"33333333-0000-4000-8000-00000000000{n}", vm_group=group, remote_restart=own)
               for n, (group, own) in enumerate((("Web", None), ("Web / Front", None), ("Web", False), ("Website", None)))]
        RestartRule.objects.create(cluster=cluster, vm_groups=[[cluster.pk, "Web"]], restart=True, group="DR", place=0)
        ApartRule.objects.create(cluster=cluster, name="dcs")
        import_module("computes.migrations.0064_rules_put_away").put_away(apps, connection.schema_editor())
        self.assertEqual([(vm.remote_restart, vm.redundancy_group) for vm in Instance.objects.filter(pk__in=[vm.pk for vm in vms]).order_by("pk")],
                         [(True, "DR"), (True, "DR"), (False, ""), (None, "")])
        self.assertFalse(RestartRule.objects.exists() or ApartRule.objects.exists())
