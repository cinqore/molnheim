from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.urls import reverse
from django.utils import timezone
from lxml.html import fromstring

from computes import focus, pool, spare
from computes.models import Cluster, Compute, Tag
from instances.models import SavedConfig
from molnheim.common_tags import when
from vrtManager.util import OperationError

from .test_rescue import GIB, XML, Fixture


class PoolTests(Fixture):
    """Hosts of 16 GiB and 8 CPUs; web and db, 4 GiB each, are on at kvm1."""

    def alone(self):
        Cluster.objects.filter(pk=self.cluster.pk).update(redundancy=[], failover={})

    def test_the_overview_of_a_cluster_shows_what_it_has_together(self):
        self.enterContext(patch("computes.views.read_hosts", side_effect=lambda hosts, *args, **more: [vars(host).update(read_uuid="", shown_capacity=None) for host in hosts]))
        page = self.client.get(reverse("computes"), {"customer": self.cluster.customer, "site": self.cluster.datacenter, "cluster": self.cluster.name})
        self.assertContains(page, "Capacity in detail")
        self.assertContains(page, "data-trends=")

    def test_dedicated_resources_are_a_choice(self):
        """Without them a VM may take the room that those of the group would need."""
        large = self.domain("large", 15)
        self.guests = {self.a.pk: {"web": 4, "db": 4}, self.b.pk: {}, self.c.pk: {"y": 14}}
        with self.assertRaises(OperationError):
            spare.refuse_start(self.b, large)
        self.pool(room=False)
        spare.refuse_start(self.b, large)

    def test_the_pages_of_the_pool_and_of_a_group(self):
        self.enterContext(patch("computes.views.read_hosts"))
        place = {"customer": self.cluster.customer, "site": self.cluster.datacenter, "cluster": self.cluster.name}
        page = self.client.get(reverse("resources"), place)
        rings = page.context["total"]["memory"]["ring"]
        self.assertEqual(rings[0][::2], ("own", "0.00"))
        self.assertLess(float(rings[1][2]), 0)  # it begins where the one before ends
        self.assertContains(page, 'class="ring-on"')
        # a time is no HTML in the name of its link
        with patch("computes.cover._backup", return_value=("look", when(timezone.now()), "", [])):
            page = self.client.get(reverse("protection"), place)
        names = fromstring(page.content).xpath("//a[contains(@class, 'cover-why')]/@aria-label")
        self.assertTrue(names)
        self.assertFalse([name for name in names if "<" in name])
        self.assertNotIn("&lt;time", page.content.decode())
        # the group is a pool: 48 GiB of three hosts, 1 for each, 8 in use, and 8 kept in all for a host that is lost
        page = self.client.get(reverse("availability"), place)
        had = page.context["redundancy"][0]["pool"]
        self.assertEqual({name: had[name] / GIB for name in ("size", "own", "on", "kept", "free", "largest")}, {"size": 48, "own": 3, "on": 8, "kept": 8, "free": 29, "largest": 15})
        self.assertContains(page, "3 hosts with 48\xa0GiB together")
        # one question, with sides where there are any
        url = reverse("cluster_redundancy", args=[self.cluster.pk])
        self.assertContains(self.client.get(url), 'value="pool"')
        self.alone()
        others = Compute.objects.exclude(pk__in=[self.a.pk, self.b.pk])
        others.update(cluster="Elsewhere")
        page = self.client.get(url)
        self.assertNotContains(page, 'value="pool"')
        self.assertContains(page, "Run VMs on A, with B as standby")
        self.assertEqual([[host.pk for host in side] for side in page.context["board"]["sides"]][:2], [[self.a.pk], [self.b.pk]])

    def test_the_sum_does_not_give_the_same_room_twice(self):
        """Each host may be filled alone, but not all of them: web and db need 8 GiB somewhere."""
        self.cluster.refresh_from_db()
        found = pool.account(self.cluster, focus.members(self.cluster))
        self.assertEqual([round(row["memory"]["kept"] / GIB) for row in found["rows"]], [0, 0, 0])
        self.assertEqual((round(found["total"]["memory"]["kept"] / GIB), round(found["total"]["memory"]["free"] / GIB)), (8, 29))

    def test_a_tag_or_a_group_does_not_take_the_room(self):
        self.pool(everyone=False)
        tag = Tag.objects.create(name="prod")
        big = self.vm("big", self.a, 7)
        self.guests = {self.a.pk: {"big": 7}, self.b.pk: {"x": 12}, self.c.pk: {"y": 12}}
        self.cluster.refresh_from_db()
        url = reverse("restart_rule", args=[self.cluster.pk])
        self.client.post(url, {"scope": "tag", "tag": tag.pk, "restart": "on"})
        self.client.post(reverse("instances:bulk_tag"), {"action": "tag_add", "tag": "prod", "vm": [big.pk]})
        self.assertFalse(big.tags.exists())
        self.cluster.restart_rules.all().delete()
        self.client.post(reverse("instances:bulk_tag"), {"action": "tag_add", "tag": "prod", "vm": [big.pk]})
        self.assertTrue(big.tags.exists())
        page = self.client.post(url, {"scope": "tag", "tag": tag.pk, "restart": "on"}, follow=True)
        self.assertFalse(self.cluster.restart_rules.exists())
        self.assertContains(page, "would not all fit on the others")

    def test_the_page_its_settings_and_health(self):
        self.vm("off", self.a, 9)
        address = pool.address(self.cluster)
        page = self.client.get(address)
        self.assertContains(page, "kvm1: its VMs that are off cannot all be started, 2.0 GiB of memory is missing")
        with patch("computes.pool._volumes", return_value=[{"name": "vm", "where": "nas:/vm", "capacity": 10 * 2**30, "used": 5 * 2**30, "promised": 15 * 2**30}]), patch("computes.pool.close_old_connections"), \
                patch("computes.pool.ThreadPoolExecutor") as threads:
            threads.return_value.__enter__.return_value.map = map
            pool.look(Cluster.objects.get(pk=self.cluster.pk))
        self.assertContains(self.client.get(address), "its disks may grow to 5 GiB more than it holds")
        self.assertEqual(pool.failing(), [])  # storage that is promised twice is usual: only the page tells

    def ask(self, **query):
        return self.client.get(reverse("resource_what_if", args=[self.cluster.pk]), {"try": "1", **query}).context

    def test_what_if(self):
        """15 GiB of each host are for VMs; web and db, 4 each, are redundant."""
        told = lambda found: [good for good, _text in found["told"]]  # noqa: E731
        found = self.ask(count="2", memory="4", cpus="2")
        self.assertEqual((told(found), found["before"]["memory"] // GIB, found["after"]["memory"] // GIB), ([True, True], 37, 29))
        found = self.ask(count="20", memory="4", cpus="2")
        self.assertIn("7 of 20 new VMs fit", found["told"][0][1])
        self.assertEqual(told(found), [False, False])  # and nothing is left for web and db elsewhere
        found = self.ask(count="20", memory="4", cpus="2", redundant="on")  # so fewer, when those are to be redundant too
        self.assertEqual(told(found), [False, True])
        found = self.ask(hosts="1", like=self.a.pk)
        self.assertEqual(found["after"]["memory"] // GIB, 52)
        found = self.ask(lost=self.a.pk)
        self.assertEqual((told(found), found["after"]["memory"] // GIB), ([True, True], 22))
        self.guests |= {self.b.pk: {"x": 14}, self.c.pk: {"y": 14}}
        self.assertFalse(told(self.ask(lost=self.a.pk))[0])
        self.assertEqual(self.ask(count="nonsense", memory="-3")["asked"], True)

    def test_when_it_is_full_and_which_vms(self):
        today = timezone.localdate()
        days = {(today - timedelta(days=ago)).isoformat(): [(100 - ago) * GIB, 200 * GIB] for ago in range(20)}
        self.cluster.pool_seen = {"days": days}
        found = pool.ahead(self.cluster)
        self.assertEqual((found["memory"]["left"], found["memory"]["known"]), (100, True))
        self.vm("off", self.a, 9)
        rows = lambda part: [vm.name for vm in self.client.get(reverse("resource_vms", args=[self.cluster.pk, part])).context["rows"]]  # noqa: E731
        self.assertEqual((rows("on"), rows("off"), rows("kept")), (["db", "web"], ["off"], ["off", "db", "web"]))
        self.assertEqual(self.client.get(reverse("resource_vms", args=[self.cluster.pk, "x"])).status_code, 404)

    def test_the_disks_of_a_pool(self):
        def volume(path, most, now, under=""):
            return MagicMock(**{"path.return_value": path, "info.return_value": [0, most, now], "XMLDesc.return_value": f"<volume><backingStore><path>{under}</path></backingStore></volume>" if under else "<volume/>"})
        nfs = MagicMock(**{"name.return_value": "vm", "info.return_value": [2, 100, 40, 60], "listAllVolumes.return_value": [
            volume("/vm/a.qcow2", 50, 10), volume("/vm/a.snap", 50, 5, "/vm/a.qcow2"), volume("/vm/b.raw", 30, 30), volume("/vm/x.iso", 900, 900)],
            "XMLDesc.return_value": "<pool type='netfs'><source><host name='nas'/><dir path='/export'/></source></pool>"})
        host = MagicMock(pk=self.a.pk)
        host.connection.listAllStoragePools.return_value = [nfs]
        with patch("vmbackups.models.BackupTargetPool.objects.filter") as backup, patch("storages.models.managed_pool", return_value=False):
            backup.return_value.values_list.return_value = []
            self.assertEqual(pool._volumes(host), [{"name": "vm", "where": "nas:/export", "capacity": 100, "used": 40, "promised": 80}])

    def test_a_definition(self):
        self.assertEqual(pool.size_of("<domain><memory unit='GiB'>2</memory><vcpu>3</vcpu></domain>"), (2 * GIB, 3))
        self.assertEqual(pool.size_of("<domain"), (0, 0))
        self.assertEqual(SavedConfig.objects.filter(xml=XML.format(4 * GIB, "web")).count(), 1)
