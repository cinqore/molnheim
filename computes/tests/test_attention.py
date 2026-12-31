"""What the hosts of a cluster lack of each other (computes.compare), and the line about the Health page above the hosts."""

import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from libvirt import VIR_DOMAIN_XML_INACTIVE, VIR_ERR_NO_DOMAIN, libvirtError
from lxml import html

from computes import compare
from computes.models import Cluster, Compute
from instances import attention
from instances.models import HostAlarm, Instance, PoolSample
from operations.models import Operation
from operations.utils import say
from vmbackups.models import Backup, BackupPolicy, BackupRun, BackupTarget
from vmbackups.schedule import IN_MAINTENANCE, NOT_STARTED
from vrtManager.hostdetails import wvmHostDetails


class Findings(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("at-admin", "at@example.com", "pw")
        self.client.force_login(self.admin)
        self.a, self.b, self.far = (Compute.objects.create(name=name, hostname=name, login="u", type=2, customer="C", datacenter="S", cluster=cluster)
                                    for name, cluster in (("a", "lab"), ("b", "lab"), ("far", "other")))
        self.cluster = Cluster.objects.get_or_create(customer="C", datacenter="S", name="lab")[0]
        self.vm = Instance.objects.create(compute=self.a, name="vm1", uuid="33333333-0000-4000-8000-000000000001")

    def health(self):
        page = self.client.get(reverse("attention"))
        return page, " ".join(html.fromstring(page.content).text_content().split())

    def look(self, needs, storage=()):
        none = {"networks": [], "filters": [], "secrets": [], "usages": []}
        needs = {name: {"uses": {**none, **uses}, "has": {**none, "filters": {}, **has}} for name, (uses, has) in needs.items()}
        proxies = {name: MagicMock(**{"migration_needs.return_value": need}) for name, need in needs.items()}
        with patch.object(Compute, "status", True), patch.object(Compute, "proxy", property(lambda host: proxies[host.name])), \
                patch("computes.compare.inspect_cluster", return_value=iter(storage)):
            compare.look(self.cluster, [self.a, self.b])

    def test_what_a_vm_could_not_find_on_another_host(self):
        # a network, a filter or a secret its VMs use that another host lacks, or a filter of other rules there
        needs = {"a": ({"networks": ["prod", "lab"], "filters": ["base", "web", "gone"], "secrets": ["s-1"], "usages": [("ceph", "client.vm")]},
                       {"networks": ["prod", "lab"], "secrets": ["s-1"], "usages": [("ceph", "client.vm")],
                        "filters": {"web": "<filter name='web'/>", "base": "<filter name='base'/>"}}),
                 "b": ({}, {"networks": ["prod"], "filters": {"web": "<filter name='web'><rule/></filter>", "gone": "<filter name='gone'/>"}})}
        self.look(needs)
        _page, text = self.health()
        # "gone": a's VMs name it, a lacks it too: not another host's rules
        self.assertIn("VMs of a could not migrate here: no active network lab; no network filter base; network filter web with other rules; "
                      "no secret client.vm, s-1", text)
        self.assertNotIn("VMs of b could", text)
        Compute.objects.filter(pk=self.b.pk).update(maintenance_since=timezone.now())  # no destination now
        self.assertEqual(compare.unmovable(), [])
        Compute.objects.filter(pk=self.b.pk).update(maintenance_since=None, cluster="other")  # nor is it in the cluster any more
        self.assertEqual(compare.unmovable(), [])

    def test_storage_that_a_host_cannot_use(self):
        found = [(self.b, "Storage pool", f"pool-{n}") for n in range(7)] + [(self.a, "Storage pool", "Unavailable")]
        self.look({"a": ({}, {}), "b": ({}, {})}, found)
        row, = compare.unusable()
        self.assertEqual((row["host"], len(row["storage"])), (self.b, 7))  # one that could not be asked says nothing
        page, text = self.health()
        self.assertIn("Storage that a host cannot use", text)
        self.assertContains(page, "Show all 7")

    def test_it_is_asked_again_by_hand(self):
        found = [(self.b, "Storage pool", "iso")]
        self.look({"a": ({}, {}), "b": ({}, {})}, found)
        url = reverse("check_finding", args=["storage", self.b.pk])
        self.assertContains(self.client.get(reverse("attention")), url)
        with patch.object(Compute, "status", True), patch("computes.compare.inspect_cluster", side_effect=lambda _members: found), patch.object(Compute, "proxy", SimpleNamespace(migration_needs=lambda _busy: {"uses": None, "has": {"networks": None, "filters": None, "secrets": None}})):
            self.assertContains(self.client.post(url, follow=True), "It was checked now, and still holds.")
            found.clear()
            self.assertContains(self.client.post(url, follow=True), "It was checked now, and is fixed.")
        self.assertEqual(compare.unusable(), [])
        with patch.object(Compute, "status", False), patch("computes.compare.look") as look:
            self.assertContains(self.client.post(url, follow=True), "does not answer now")
            look.assert_not_called()
        compare.soon(self.b)
        self.assertEqual(Cluster.objects.get(pk=self.cluster.pk).compared["at"], 0)
        self.assertEqual(self.client.post(reverse("check_finding", args=["jobs", self.b.pk])).status_code, 404)

    def test_the_worker_asks_clusters_that_are_due(self):
        with patch("computes.compare._running", None), patch("computes.compare._next", 0), patch("computes.compare.look") as look, \
                patch("computes.compare.threading.Thread") as thread, patch("computes.compare.close_old_connections"):
            compare.run()
            thread.call_args.kwargs["target"]()
            self.assertEqual(look.call_args.args[0], self.cluster)  # not the one of a single host
            Cluster.objects.filter(pk=self.cluster.pk).update(compared={"at": timezone.now().timestamp(), "needs": [], "storage": []})
            thread.reset_mock()
            compare._next = 0
            thread.return_value.is_alive.return_value = False
            compare.run()
            thread.assert_not_called()

    def test_backups_and_jobs(self):
        target = BackupTarget.objects.create(name="t")
        policy = BackupPolicy.objects.create(name="nightly", target=target, time=datetime.time(2), keep=1)
        for state, damage in ((Backup.MISSING, []), (Backup.READY, say("x"))):
            Backup.objects.create(target=target, instance=self.vm, vm_uuid=self.vm.uuid, vm_name="vm1", compute_name="a", state=state, damage=damage)
        today = timezone.localdate()
        run = BackupRun.objects.create(policy=policy, instance=self.vm, day=today, state=BackupRun.SKIPPED, note=say(NOT_STARTED))
        for key, hours in (("old", 2), ("new", 0)):
            op = Operation.objects.create(kind="backup.verify", user=self.admin, username="at-admin", submission_key=key, resource=key, state=Operation.QUEUED)
            Operation.objects.filter(pk=op.pk).update(created_at=timezone.now() - datetime.timedelta(hours=hours))
        page, text = self.health()
        for told in ("1 backup missing from its target", "1 backup damaged", "1 job queued for over an hour", "The last backup of 1 VM was not taken"):
            self.assertIn(told, text)
        for address in ("vmbackups:index", "operations:jobs"):
            self.assertContains(page, reverse(address) + "?state=")
        BackupRun.objects.filter(pk=run.pk).update(note=say(IN_MAINTENANCE))  # the operator's choice
        self.assertEqual(attention._missed(), [])
        BackupRun.objects.filter(pk=run.pk).update(note=say(NOT_STARTED))
        BackupRun.objects.create(policy=policy, instance=self.vm, day=today + datetime.timedelta(days=1), state=BackupRun.SUCCEEDED)
        self.assertEqual(attention._missed(), [])  # taken since

    def test_an_alarm_of_the_storage_names_the_full_pools(self):
        HostAlarm.objects.create(compute=self.a, condition="storage", detail="Storage 91%", observed_at=timezone.now())
        for name, used in (("disks", 91), ("iso", 10)):
            PoolSample.objects.create(compute=self.a, name=name, day=timezone.localdate(), capacity=100, used=used)
        page, _text = self.health()
        self.assertContains(page, f'<a href="{reverse("storage", args=[self.a.pk, "disks"])}">disks</a> 91%')
        self.assertNotContains(page, reverse("storage", args=[self.a.pk, "iso"]))

    def test_the_hosts_page_counts_and_leads_there(self):
        def line(query=""):
            with patch("computes.views._read_host", return_value=(True, None, None, "")):
                page = html.fromstring(self.client.get(reverse("computes") + query).content)
            return [(" ".join(a.text_content().split()), a.get("href")) for a in page.xpath("//*[@id='findings-line']/a")]

        self.assertEqual(line(), [])
        HostAlarm.objects.create(compute=self.a, condition="cpu", detail="CPU 97%", observed_at=timezone.now())
        HostAlarm.objects.create(compute=self.far, condition="offline", detail="Connection lost", observed_at=timezone.now())
        self.assertEqual(line(), [("2 findings on the Health page · 1 critical", reverse("attention"))])
        (text, address), = line("?customer=C&site=S&cluster=lab")
        self.assertEqual(text, "1 finding on the Health page")
        self.assertIn("?org=C&cluster=", address)


class NeedsTests(TestCase):
    def test_what_the_hosts_vms_need_of_another_host(self):
        # its VMs' networks, filters (with those they reference) and secrets, of their running definition and the
        # one for the next start; its active networks, filters and secrets
        def domain(live, config=None):
            xml = {0: live, VIR_DOMAIN_XML_INACTIVE: config or live}
            return MagicMock(**{"XMLDesc.side_effect": lambda flags: xml[flags], "isPersistent.return_value": config is not None})

        def nwfilter(name, rules, refs=()):
            refs = "".join(f"<filterref filter='{ref}'/>" for ref in refs)
            return MagicMock(**{"name.return_value": name,
                                "XMLDesc.return_value": f"<filter name='{name}'><uuid>u-{name}</uuid>{rules}{refs}</filter>"})

        def nic(network, filterref=""):
            return (f"<interface type='network'><source network='{network}'/>"
                    f"{f'<filterref filter={chr(39)}{filterref}{chr(39)}/>' if filterref else ''}</interface>")

        host = wvmHostDetails.__new__(wvmHostDetails)
        gone = MagicMock(**{"XMLDesc.side_effect": libvirtError("gone meanwhile")})
        gone.XMLDesc.side_effect.get_error_code = lambda: VIR_ERR_NO_DOMAIN
        secret = MagicMock(**{"UUIDString.return_value": "S-2", "XMLDesc.return_value":
                              "<secret><usage type='ceph'><name>client.other</name></usage></secret>"})
        host.wvm = SimpleNamespace(
            listAllDomains=lambda flags=0: [gone, domain(
                f"<domain><devices>{nic('prod', 'web')}<disk><source><auth><secret type='ceph' uuid='S-1'/></auth>"
                "</source></disk><disk><source><auth><secret type='ceph' usage='client.vm'/></auth></source></disk>"
                "</devices></domain>",
                f"<domain><devices>{nic('lab')}</devices></domain>")],  # lab: at the next start
            listAllNetworks=lambda flags=0: [MagicMock(**{"name.return_value": "prod"})] if flags else [],
            listAllNWFilters=lambda flags=0: [nwfilter("web", "<rule/>", ["base"]), nwfilter("base", "<rule x='1'/>")],
            listAllSecrets=lambda flags=0: [secret])
        self.assertEqual(host.migration_needs(), {
            "uses": {"networks": ["lab", "prod"], "filters": ["base", "web"], "secrets": ["s-1"],
                     "usages": [("ceph", "client.vm")]},
            "has": {"networks": ["prod"], "secrets": ["s-2"], "usages": [("ceph", "client.other")],
                    "filters": {"web": "<filter name=\"web\"><rule/><filterref filter=\"base\"/></filter>",
                                "base": "<filter name=\"base\"><rule x=\"1\"/></filter>"}}})

    def test_a_listing_that_cannot_be_read_is_none_and_the_others_count(self):
        host = wvmHostDetails.__new__(wvmHostDetails)
        refused = MagicMock(side_effect=libvirtError("secrets driver down"))
        host.wvm = SimpleNamespace(listAllDomains=lambda flags=0: [], listAllNWFilters=lambda flags=0: [],
                                   listAllSecrets=refused,
                                   listAllNetworks=lambda flags=0: [MagicMock(**{"name.return_value": "prod"})])
        has = host.migration_needs()["has"]
        self.assertEqual((has["networks"], has["filters"], has["secrets"], has["usages"]), (["prod"], {}, None, None))

    def test_a_host_whose_vms_cannot_be_listed_is_still_a_destination(self):
        host = wvmHostDetails.__new__(wvmHostDetails)
        host.wvm = SimpleNamespace(listAllDomains=MagicMock(side_effect=libvirtError("refused")),
                                   listAllNWFilters=lambda flags=0: [], listAllSecrets=lambda flags=0: [],
                                   listAllNetworks=lambda flags=0: [MagicMock(**{"name.return_value": "prod"})])
        needs = host.migration_needs()
        self.assertIsNone(needs["uses"])
        self.assertEqual(needs["has"]["networks"], ["prod"])
        none = {"networks": [], "filters": [], "secrets": [], "usages": []}
        source, own = MagicMock(maintenance=False), {"uses": {**none, "networks": ["lab"]}, "has": {**none, "filters": {}}}
        target = MagicMock(maintenance=False)
        self.assertEqual([(t, s) for t, s, _what in compare.lacking({source: own, target: needs})], [(target, source)])

