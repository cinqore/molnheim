"""A new cluster in the wizard, and what a redundancy group that keeps room asks of its hosts."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from computes import focus
from computes.models import Cluster, Compute
from instances.models import HostSample

GIB = 2**30


class FocusTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("focus_admin", "a@example.com", "x"))
        self.enterContext(patch("computes.views.read_hosts"))
        self.enterContext(patch("computes.spare.lacking", return_value=[]))
        self.enterContext(patch("computes.spare.read", return_value=None))
        self.new, self.place = reverse("cluster_new"), "customer=&site=Default"
        # two of 2 TiB, of which one shows a little less, and two of 4 TiB
        self.small, self.twin, self.large, self.larger = (self.host(f"kvm0{n}", ram) for n, ram in enumerate((2048, 2044, 4096, 4096)))

    def host(self, name, ram, cpus=64):
        host = Compute.objects.create(name=name, hostname=name, type=2)
        if ram:
            HostSample.objects.create(compute=host, online=True, cores=cpus, ram=ram * GIB)
        return host

    def make(self, name, *hosts, mode="", **more):
        return self.client.post(self.new, {"name": name, "place": self.place, "hosts": [host.pk for host in hosts], "placement_rule": "balanced", "mode": mode, "vms": "all", "dedicated": "on",
                                           "group_name": "Main", **({f"at-{host.pk}": "a" for host in hosts} if mode == "pool" else {}), **more})

    def test_the_wizard(self):
        page = self.client.get(self.new + "?customer=&site=Default")
        self.assertContains(page, '<option value="customer=&amp;site=Default" selected>Default / Default</option>', html=True)
        self.assertContains(page, "2048 GiB, 64 CPUs")
        self.assertRedirects(self.make("one", self.small, balance="on", placement_rule="cpu"), reverse("computes") + "?site=Default&customer=&cluster=one", fetch_redirect_response=False)
        one = Cluster.objects.get(name="one")
        self.assertEqual((one.placement_rule, one.automation["balance"], one.redundancy), ("cpu", True, []))
        sides = {f"at-{self.small.pk}": "a", f"at-{self.twin.pk}": "b"}
        self.assertContains(self.make("sides", self.small, mode="standby", **sides), "Put at least one host in A and one in B")
        self.make("sides", self.small, self.twin, mode="standby", **sides)
        self.assertEqual(Compute.objects.get(pk=self.twin.pk).host_group, "Main: B")
        group = Cluster.objects.get(name="sides").redundancy[0]
        self.assertEqual((group["sides"][0], group["everyone"], group["room"]), ({"hosts": [self.small.pk]}, True, True))
        self.make("back", self.small)  # it leaves the group, which ends
        self.assertEqual(Cluster.objects.get(name="sides").redundancy, [])
        self.assertEqual(focus.members(Cluster.objects.get(name="back")), [self.small])
        self.make("two", self.large)
        self.assertEqual(Cluster.objects.get(name="two").automation, {})
        for name, more, text in (("one", {}, "This cluster already exists."), (" ", {}, "Write a name"), ("x", {"place": "site=Fake"}, "Choose where"),
                                 ("x", {"mode": "other"}, "Choose which hosts take over")):
            with self.subTest(text=text):
                self.assertContains(self.make(name, **more), text)
        self.assertFalse(Cluster.objects.filter(name="x").exists())
        self.client.force_login(get_user_model().objects.create_user("plain"))
        self.make("mine")
        self.assertFalse(Cluster.objects.filter(name="mine").exists())

    def test_hosts_of_a_group_may_differ(self):
        page = self.client.post(self.new, {"name": "ha", "place": self.place, "hosts": [self.small.pk, self.large.pk], "placement_rule": "balanced", "mode": "pool", "vms": "all", "dedicated": "on",
                                           "group_name": "Main", f"at-{self.small.pk}": "a", f"at-{self.large.pk}": "a"})
        self.assertEqual(page.status_code, 302)
        self.assertTrue(Cluster.objects.get(name="ha").redundancy[0]["room"])
