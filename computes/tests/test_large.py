"""An inventory of more hosts and VMs than one page lists (computes.inventory.many): the tree reads a branch as it is opened, lists are by cluster or by
search, and no page asks every host."""
import threading
import time
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from lxml import html

from accounts.models import UserInstance
from computes.models import Cluster, Compute, Organization
from instances import attention, dashboard, days, forecast, levels, monitoring, pies
from instances.models import HostAlarm, HostDay, HostSample, Instance, SavedConfig, VMDay, VMSample
from instances.views import migration
from vmbackups import coverage
from vmbackups.models import Backup, BackupTarget, Coverage

GIB = 2**30


def silent(hosts, *_args, **_more):
    """Hosts that do not answer, for both ways to ask them."""
    for host in hosts:
        host.status, host.connection_error, host.shown_capacity, host.read_uuid, host.slow = False, "", None, "", False
    return {host.pk: None for host in hosts}


@patch("computes.inventory.MANY", 5)
class LargeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.boss = User.objects.create_superuser("boss", password="test")
        cls.hosts = []
        for customer in ("Acme", "Beta"):
            for site in ("East", "West"):
                for name in ("Edge", "Web"):
                    Cluster.objects.create(customer=customer, datacenter=site, name=name, vm_groups=["Front"])
                    host = Compute.objects.create(name=f"{customer}-{site}-{name}".lower(), hostname=f"{customer}-{site}-{name}".lower(), login="u", type=2, customer=customer, datacenter=site, cluster=name)
                    HostSample.objects.create(compute=host, online=True, cpu=40, memory=50, cores=8, ram=64 * GIB)
                    cls.hosts.append(host)
                    for n in range(2):
                        Instance.objects.create(name=f"vm-{len(cls.hosts)}-{n}", uuid=f"0000000{len(cls.hosts)}-0000-4000-8000-00000000000{n}", compute=host, vm_group="Front", running_id="1:1" if n else "")
        cls.first = Instance.objects.get(name="vm-1-0")

    def setUp(self):
        cache.clear()
        self.client.force_login(self.boss)
        # a page of a large inventory that asks a host of its own accord fails here
        self.asked = []

        def read(hosts, *_args, **_more):
            self.asked.append([host.name for host in hosts])
            return silent(hosts)

        for target in ("computes.views.read_hosts", "instances.utils.host_domain_states"):
            patcher = patch(target, side_effect=read)
            patcher.start()
            self.addCleanup(patcher.stop)

    def page(self, url, query=None, **more):
        response = self.client.get(url, query or {}, **more)
        self.assertEqual(response.status_code, 200)
        return response, html.fromstring(response.content.decode() or "<p></p>")

    def test_the_tree_has_the_open_cluster_alone(self):
        _response, page = self.page(reverse("computes"), {"customer": "Acme", "site": "East", "cluster": "Web"})
        self.assertEqual([link.xpath("string(span)") for link in page.xpath("//aside//a[@data-uuid]")], ["vm-2-0", "vm-2-1"])
        self.assertEqual(page.xpath("//aside//a[@data-host and not(@data-uuid)]/span/text()"), ["acme-east-web"])
        later = page.xpath("//aside//details[@data-later]/summary/a/span/text()")
        self.assertEqual(later, ["Edge", "West", "East", "West", "Default"])  # of the open site its other cluster, and the other sites
        counts = {row.xpath("string(summary/a/span)"): row.xpath("string(summary/a/small)") for row in page.xpath("//aside//details[starts-with(@data-key, 'organization:')]")}
        self.assertEqual((counts["Acme"], counts["Beta"]), ("8", "8"))

    def test_a_branch_is_read_as_it_is_opened(self):
        _response, page = self.page(reverse("computes"), {"inventory": "1"})
        site = page.xpath("//aside//details[@data-later]")[0].get("data-later")
        _response, part = self.page(site)
        self.assertEqual(part.xpath("//details/summary/a/span/text()"), ["Edge", "Web"])
        _response, cluster = self.page(part.xpath("//details")[1].get("data-later"))
        self.assertEqual(cluster.xpath("//a[@data-uuid]/span/text()"), ["vm-2-0", "vm-2-1"])
        self.assertEqual(self.client.get(reverse("inventory_branch"), {"site": "None", "customer": "Acme"}).status_code, 404)
        self.assertEqual(self.client.get(reverse("inventory_branch")).status_code, 404)

    def test_a_search_finds_by_name_and_place(self):
        def found(**query):
            page = self.page(reverse("inventory_find"), query)[1]
            return [link.xpath("string(span)") for link in page.xpath("//a[contains(@class, 'tree-link')]")]

        self.assertEqual(found(q="beta west web"), ["Web", "beta-west-web", "vm-8-0", "vm-8-1"])
        self.assertEqual(found(q="vm-3"), ["vm-3-0", "vm-3-1"])
        self.assertEqual(found(q="vm-3", mode="5"), ["vm-3-0"])
        self.assertEqual(found(mode="pin", uuids=self.first.uuid), ["vm-1-0"])
        self.assertEqual((found(), found(q="nothing")), ([], []))
        with patch("computes.inventory.FOUND", 1):
            self.assertContains(self.client.get(reverse("inventory_find"), {"q": "vm-3"}), "1 of 2.")

    def test_overviews_come_from_the_last_readings(self):
        with patch.object(levels, "SHOWN", 1):
            for query, names in (({"inventory": "1"}, ["Acme", "Beta"]), ({"customer": "Acme"}, ["East", "West"]), ({"customer": "Acme", "site": "East"}, ["Edge", "Web"]), ({}, ["Acme", "Beta"])):
                for name in ("computes", "index") if "site" in query else ("computes", "instances:index", "index"):  # so few VMs are a list
                    with self.subTest(page=name, query=query):
                        page = self.page(reverse(name), query)[1]
                        shown = page.xpath("(//div[contains(@class, 'level-table')])[last()]//tbody/tr/td[1]/a/text()")
                        self.assertEqual([name for name in shown if name != "Default"], names)  # the empty organization of a new panel
        self.assertEqual(self.asked, [])

    def test_a_cluster_in_trouble_is_one_to_look_at(self):
        HostAlarm.objects.create(compute=self.hosts[5], condition="memory", detail="Memory 93%", observed_at=timezone.now())
        with patch.object(levels, "SHOWN", 1):
            level = self.client.get(reverse("index")).context["level"]
        self.assertEqual([(row["name"], row["place"], row["alarms"]) for row in level["look"]], [("Web", "Beta / East", 1)])
        self.assertEqual((level["look_count"], level["clusters"]), (1, 8))

    def test_vms_are_listed_by_cluster_or_found(self):
        with patch("instances.views.refresh_instance_database"):
            response, _page = self.page(reverse("instances:index"), {"customer": "Acme", "site": "East", "cluster": "Web"})
            self.assertEqual([vm.name for vm in response.context["instances"]], ["vm-2-0", "vm-2-1"])
            self.asked.clear()
            response, _page = self.page(reverse("instances:index"), {"q": "beta vm-8"})
            self.assertEqual([vm.name for vm in response.context["instances"]], ["vm-8-0", "vm-8-1"])
            self.assertEqual(self.asked, [["beta-west-web"]])
            self.assertIn(f"hosts={self.hosts[7].pk}", response.context["states_url"])

    def test_only_the_hosts_on_the_screen_are_asked(self):
        self.client.get(reverse("instances:states"), {"inventory": "1", "hosts": f"{self.hosts[0].pk},{self.hosts[3].pk},x"})
        self.assertEqual([sorted(names) for names in self.asked], [["acme-east-edge", "acme-west-web"]])
        self.asked.clear()
        with patch("instances.views.SHOWN_HOSTS", 3):
            self.assertEqual(self.client.get(reverse("instances:states"), {"counts": "1"}).json(), {"online": 8, "offline": 8, "unknown": 0, "paused": 0})
        self.assertEqual(self.asked, [])

    def test_pages_of_every_host_ask_for_a_cluster(self):
        for name in ("balance", "storage_pools"):
            page = self.page(reverse(name))[1]
            self.assertEqual(page.xpath("//tbody/tr/td[1]/a/@href"), ["?customer=Acme", "?customer=Beta"])
        self.assertEqual(self.asked, [])

    def test_the_palette_asks_the_panel(self):
        _response, page = self.page(reverse("inventory"), {"palette": "1"})
        self.assertEqual((len(page.xpath("//*[@data-large]")), page.xpath("//a[@data-vm]")), (1, []))
        _response, page = self.page(reverse("inventory"), {"palette": "1", "q": "web beta east"})
        self.assertEqual(page.xpath("//a[@data-vm]/@data-name"), ["vm-6-0", "vm-6-1"])

    def test_vms_to_choose_from_are_looked_for(self):
        page = self.page(reverse("vmbackups:policy_new"))[1]
        field, = page.xpath("//select[@name='instances']")
        self.assertEqual((field.get("data-remote"), field.xpath("option")), (reverse("instances:vm_names"), []))
        self.assertEqual([row["text"] for row in self.client.get(field.get("data-remote"), {"q": "vm-1"}).json()["found"]], ["vm-1-0 (acme-east-edge)", "vm-1-1 (acme-east-edge)"])
        self.assertIn("Acme / East / Web · Front", page.xpath("//select[@name='vm_groups']/option/text()"))

    def test_the_findings_are_counted_once_and_listed_by_cluster(self):
        Instance.objects.update(agent_issue="missing")
        with patch.object(attention, "found", wraps=attention.found) as found:
            self.assertEqual((attention.count(), attention.count({self.hosts[0].pk})), ((16, 0), (2, 0)))
        found.assert_called_once()
        with patch.object(attention, "LISTED", 4):
            page = self.page(reverse("attention"))[1]
            group, = page.xpath("//li[@data-more]")
            self.assertEqual((group.get("data-more"), len(group.xpath(".//li")), group.xpath("string(.//*[@data-count])")), ("12", 4, "16"))
            cluster = Cluster.objects.get(customer="Beta", datacenter="West", name="Edge")
            page = self.page(reverse("attention"), {"scope": cluster.pk})[1]
            self.assertEqual(page.xpath("//*[contains(@class, 'attention-row')]/@data-name"), ["vm-7-0", "vm-7-1"])
            page = self.page(reverse("attention"), {"org": "Beta", "cluster": "Beta / West / Edge"})[1]  # as a cluster's page links to it
            self.assertEqual(len(page.xpath("//*[contains(@class, 'attention-row')]")), 2)

    def test_the_monitors_findings_are_checked_first(self):
        Instance.objects.filter(pk=self.first.pk).update(open_findings=[["cpu", "x"]])
        self.assertEqual([vm.name for vm in self.client.get(reverse("tuning")).context["guests"]], ["vm-1-0"])
        cluster = Cluster.objects.get(customer="Acme", datacenter="East", name="Edge")
        self.assertEqual([vm.name for vm in self.client.get(reverse("tuning"), {"scope": cluster.pk}).context["guests"]], ["vm-1-0", "vm-1-1"])

    def test_backups_are_told_by_organization_and_cluster(self):
        with patch("vmbackups.views.LISTED", 2):
            parts = self.client.get(reverse("vmbackups:index")).context["parts"]
            self.assertEqual([(part["name"], part["all"], part["missing"], part["scope"]) for part in parts], [("Acme", 8, 8, "org:Acme"), ("Beta", 8, 8, "org:Beta")])
            parts = self.client.get(reverse("vmbackups:index"), {"scope": "org:Beta"}).context["parts"]
            self.assertEqual([(part["name"], part["place"]) for part in parts], [("Edge", "East"), ("Edge", "West"), ("Web", "East"), ("Web", "West")])
            response = self.client.get(reverse("vmbackups:index"), {"scope": parts[0]["scope"]})
            self.assertEqual([row.vm.name for row in response.context["coverage"]], ["vm-5-0", "vm-5-1"])

    def test_what_is_nearly_full_is_said(self):
        HostSample.objects.filter(compute=self.hosts[2]).update(cpu=91)
        with patch.object(levels, "SHOWN", 1):
            page = self.page(reverse("index"))[1]
        self.assertEqual(" ".join(page.xpath("(//div[contains(@class, 'level-table')])[1]//tbody/tr[1]/td[2]")[0].text_content().split()), "CPU nearly full")

    def test_the_worker_counts_the_usable_backups(self):
        target = BackupTarget.objects.create(name="nas")

        def backup(vm, **more):
            return Backup.objects.create(target=target, instance=vm, vm_uuid=vm.uuid, vm_name=vm.name, compute_name="h", state=Backup.READY, prefix=f"{vm.name}-{Backup.objects.count()}", **more)

        second = Instance.objects.get(name="vm-1-1")
        full = backup(self.first, verified_at=timezone.now())
        part = backup(self.first, parent=full, verified_at=timezone.now())
        backup(second, damage=["vda"])
        with patch.object(coverage, "MANY", 5):
            live, at = coverage.of(Instance.objects.all())
            self.assertIsNone(at)  # nothing is kept yet
            coverage.run()
            (latest, counts, excluded), at = coverage.of(Instance.objects.all())
            self.assertEqual((counts, excluded), (live[1], live[2]))
            self.assertEqual((list(latest), str(latest[self.first.pk][0].uuid), latest[self.first.pk][0].created_at, latest[self.first.pk][1]), ([self.first.pk], str(part.uuid), part.created_at, full.verified_at))
            self.assertIsNotNone(at)
            with patch.object(coverage, "keep") as keep:
                coverage.run()
            keep.assert_not_called()  # not yet
            self.assertIsNone(coverage.of(Instance.objects.filter(pk=self.first.pk))[1])  # a few are looked at now
            Coverage.objects.update(at=timezone.now() - timedelta(hours=1))
            self.assertIsNone(coverage.of(Instance.objects.all())[1])
        with patch("computes.inventory.MANY", 500):
            coverage.run()
        self.assertFalse(Coverage.objects.exists())

    def test_the_palette_says_where_a_vm_is(self):
        _response, page = self.page(reverse("inventory"), {"palette": "1", "q": "vm-6-0"})
        self.assertEqual(page.xpath("//a[@data-vm]/@data-place"), ["beta-east-web · Beta / East / Web"])

    def test_a_user_with_many_vms_searches_too_but_not_by_host(self):
        plain = User.objects.create_user("plain", password="test")
        for vm in Instance.objects.all():
            plain.userinstance_set.create(instance=vm)
        self.client.force_login(plain)

        def found(**query):
            return self.page(reverse("inventory"), {"palette": "1", **query})[1].xpath("//a[@data-vm]/@data-name")

        self.assertEqual((found(), found(q="vm-6"), found(q="beta")), ([], ["vm-6-0", "vm-6-1"], []))
        self.assertNotContains(self.client.get(reverse("inventory"), {"palette": "1", "q": "vm-6"}), "beta")

    def test_system_health_tells_whether_the_monitor_keeps_up(self):
        self.assertContains(self.client.get(reverse("admin:health")), "All 8 hosts were read within the last minute")
        HostSample.objects.filter(compute=self.hosts[1]).update(at=timezone.now() - timedelta(minutes=40))
        page = self.client.get(reverse("admin:health"))
        self.assertContains(page, "1 of 8 hosts has no reading of the last 15 minutes")
        self.assertEqual(page.context["monitor"]["oldest"].name, "acme-east-web")

    def test_the_hosts_of_a_cluster_come_first_among_all(self):
        cluster = Cluster.objects.get(customer="Beta", datacenter="West", name="Edge")
        page = self.page(reverse("placement"), {"manage": cluster.pk, "dialog": "members"})[1]
        self.assertEqual([" ".join(row.text_content().split()) for row in page.xpath("//tr[@data-row]/td[1]")][:3], ["beta-west-edge", "beta-west-web", "beta-east-edge"])
        page = self.page(reverse("placement"))[1]
        self.assertEqual([head.text for head in page.xpath("//h2[@data-head]")], ["Default", "Acme", "Beta"])
        self.assertFalse(page.xpath("//input[@name='hosts']"))  # the hosts are a tab of their own
        page = self.page(reverse("placement"), {"show": "hosts"})[1]
        self.assertEqual((len(page.xpath("//input[@name='hosts']")), page.xpath("//h2[@data-head]")), (8, []))

    def test_a_site_is_made_from_the_inventory_page_in_a_chosen_organization(self):
        url = reverse("placement") + "?create=site"
        self.assertContains(self.client.get(url), '<option value="Acme">')
        self.client.post(url, {"organization": "Acme", "name": "North"})
        self.assertTrue(Organization.objects.filter(name="Acme", site="North").exists())
        self.assertContains(self.client.post(url, {"organization": "Acme", "name": "East"}), "already in use")

    def test_a_new_vm_begins_with_its_cluster(self):
        page = self.page(reverse("instances:index"), {"new": 1})[1]
        links = page.xpath("//div[contains(@class, 'level-table')]//td[1]/a/@href")
        self.assertEqual((len(links), self.asked), (8, []))
        self.assertEqual(links[0], "?new=1&customer=Acme&site=East&cluster=Edge")
        self.assertEqual(len(self.page(reverse("instances:index"), {"new": 1, "customer": "Beta"})[1].xpath("//div[contains(@class, 'level-table')]//td[1]/a")), 4)
        page = self.client.get(reverse("instances:index") + links[0])
        self.assertContains(page, "Another cluster")
        self.assertEqual({name for names in self.asked for name in names}, {"acme-east-edge"})

    def test_a_user_with_many_vms_sees_the_first_of_them(self):
        user = User.objects.create_user("owner", password="test")
        UserInstance.objects.bulk_create(UserInstance(user=user, instance=vm) for vm in Instance.objects.all())
        self.client.force_login(user)
        with patch("instances.views.LISTED", 3):
            page = self.client.get(reverse("instances:index"))
        self.assertContains(page, "The first 3 of your 16 VMs.")
        self.assertEqual([vm.name for vm in page.context["instances"]], ["vm-1-0", "vm-1-1", "vm-2-0"])
        self.assertNotContains(page, "acme-east")

    def test_the_forecast_of_many_hosts_reads_finished_days(self):
        now = timezone.now()
        SavedConfig.objects.create(instance=self.first, digest="x", xml="<domain><vcpu>4</vcpu><memory unit='KiB'>4194304</memory></domain>")
        for back in range(1, 13):
            at = timezone.localtime(now).replace(hour=12) - timedelta(days=back)
            for host in self.hosts:
                for cpu in (20 - back, 40 - back):
                    HostSample.objects.filter(pk=HostSample.objects.create(compute=host, online=True, cpu=cpu, memory=50, cores=8, ram=64 * GIB).pk).update(at=at)
            for cpu in (30, 50):
                VMSample.objects.create(instance=self.first, at=at, cpu=cpu, memory=25, network=2, disk_bytes=GIB * (20 - back))
        with patch.object(days, "_next", 0):
            days.run()
        self.assertEqual((HostDay.objects.count(), VMDay.objects.count()), (8 * 12, 12))
        self.assertEqual(list(days.missing()), [])
        made = VMDay.objects.latest("day")
        self.assertEqual((made.cpu, made.cpu_most, made.network, made.disk_bytes), (40, 50, 2, 19 * GIB))
        HostSample.objects.filter(at__lt=now - timedelta(hours=1)).delete()
        VMSample.objects.all().delete()
        with patch.object(days, "FEW", 3):
            page = self.client.get(reverse("forecast", args=["processors"]))
            self.assertContains(page, "today is not included")
            self.assertContains(page, "The busiest hour is shown for fewer hosts")
            self.assertNotContains(self.client.get(reverse("forecast", args=["processors"]), {"customer": "Acme", "site": "East"}), "today is not included")
            self.assertNotContains(self.client.get(reverse("forecast", args=["storage"])), "today is not included")
            level = page.context["level"]
            self.assertEqual((level["seen"]["watched"], round(level["seen"]["growth"]), level["busiest"]), (12, 7, None))
            self.assertEqual([(vm.name, vm.used, vm.peak) for vm in level["vms"]], [("vm-1-0", 1.6, 50)])
            self.assertEqual(round(self.client.get(reverse("forecast", args=["network"])).context["level"]["seen"]["now"]), 2)
            level = self.client.get(reverse("forecast", args=["vm-processors"])).context["level"]
            self.assertContains(self.client.get(reverse("forecast", args=["vm-processors"])), "today is not included")
            self.assertEqual((level["count"], level["vms"][0].peak, level["seen"]["watched"]), (1, 50, 12))
            with patch.object(forecast, "GONE_THROUGH", 10):
                page = self.client.get(reverse("forecast", args=["vm-processors"]))
                self.assertEqual([(part["name"], part["count"]) for part in page.context["large"]["parts"]], [("Acme", 8), ("Beta", 8)])
                self.assertContains(page, "16 VMs are here")
        Instance.objects.all().delete()  # small again: nothing is made of a day
        with patch.object(days, "_next", 0), patch("computes.inventory.MANY", 500), patch.object(days, "make") as make:
            days.run()
        make.assert_not_called()

    def test_a_vm_is_offered_the_hosts_of_its_cluster_and_others_by_name(self):
        beside = Compute.objects.create(name="acme-east-edge-2", hostname="h", login="u", type=2, customer="Acme", datacenter="East", cluster="Edge")
        hosts, more = migration.destinations(self.hosts[0])
        self.assertEqual((len(hosts), more), (8, False))
        with patch.object(migration, "NEAR", 3):
            self.assertEqual(migration.destinations(self.hosts[0]), ([beside], True))
            with patch("instances.jobs.migration_target") as target, patch("instances.views.migration.get_instance", return_value=self.first):
                self.client.get(reverse("instances:migrate_targets", args=[self.first.pk]))
            self.assertEqual([call.args[1] for call in target.call_args_list], [beside.pk])  # no other host is asked
        self.assertEqual(self.client.get(reverse("instances:host_names"), {"q": "beta web"}).json()["found"],
                         [{"value": str(self.hosts[n].pk), "text": f"{self.hosts[n].name} · {self.hosts[n].placement}"} for n in (5, 7)])

    def test_the_pies_of_very_many_are_kept_for_a_while(self):
        with patch.object(pies, "KEPT_FROM", 3), patch.object(pies, "build", wraps=pies.build) as build:
            first, second = (self.client.get(reverse("pies")).content for _turn in range(2))
            self.client.get(reverse("pies"), {"customer": "Acme"})
        self.assertEqual((first == second, build.call_count), (True, 2))

    def test_hosts_without_a_reading_are_told_of_together(self):
        HostSample.objects.all().delete()
        from instances.workspace import new_alarms

        self.assertEqual(len(new_alarms()), 8)
        with patch("instances.workspace.STALE", 3):
            self.assertEqual([(key, str(name)) for key, name, _what in new_alarms()], [("alarm-stale", "8 hosts")])

    def test_many_hosts_have_a_point_an_hour(self):
        hosts = dashboard.latest()
        dashboard.trends(hosts)
        with patch.object(dashboard, "MANY", 3):
            many = dashboard.latest()
            dashboard.trends(many)
        self.assertEqual([list(host.slots["cpu"].values()) for host in many], [list(host.slots["cpu"].values()) for host in hosts])

    def test_the_busiest_of_all_are_read_alone(self):
        VMSample.objects.create(instance=self.first, at=timezone.now(), cpu=70, memory=20)
        heat = self.client.get(reverse("index")).context["heat"]
        self.assertEqual((heat["total"], heat["read"], [cell["name"] for cell in heat["groups"][0][1]]), (16, 1, ["vm-1-0"]))


class MonitorTests(TransactionTestCase):
    def setUp(self):
        for known in (monitoring._pending, monitoring._begun):
            known.clear()
            self.addCleanup(known.clear)
        self.hosts = [Compute.objects.create(name=f"h{n}", hostname=f"h{n}", login="u", type=2) for n in range(8)]

    def test_a_pass_reads_every_host_a_few_at_a_time(self):
        lock, now, most = threading.Lock(), [0], [0]

        def read(*_args):
            with lock:
                now[0] += 1
                most[0] = max(most[0], now[0])
            time.sleep(.03)
            with lock:
                now[0] -= 1
            return {"online": True, "cpu": 1, "memory": 1}

        with patch.object(monitoring, "AT_ONCE", 3), patch.object(monitoring, "read", read), patch.object(monitoring, "sample_guests"), patch.object(monitoring, "record") as record:
            monitoring.sample()
        self.assertEqual({call.args[0].pk for call in record.call_args_list}, {host.pk for host in self.hosts})
        self.assertEqual(most[0], 3)

    def test_the_next_pass_begins_with_those_left(self):
        begun = []

        def read(host, *_args):
            begun.append(host.name)
            time.sleep(.05)

        with patch.object(monitoring, "AT_ONCE", 2), patch.object(monitoring, "START_FOR", 0), patch.object(monitoring, "read", read), patch.object(monitoring, "record") as record:
            monitoring.sample()
            first = set(begun)
            self.assertLess(len(first), 8)
            self.assertEqual({call.args[0].name for call in record.call_args_list}, first)  # one that was not asked is not one without an answer
            begun.clear()
            monitoring.sample()
        self.assertFalse(first & set(begun))


class SmallTests(TestCase):
    def test_a_small_inventory_is_in_the_page(self):
        self.client.force_login(User.objects.create_superuser("boss", password="test"))
        host = Compute.objects.create(name="a", hostname="a", login="u", type=2, customer="Acme", datacenter="East", cluster="lab")
        Instance.objects.create(name="vm", uuid="00000001-0000-4000-8000-000000000001", compute=host)
        with patch("computes.views.read_hosts", side_effect=silent):
            page = html.fromstring(self.client.get(reverse("computes"), {"customer": "Acme"}).content)
        self.assertEqual((page.xpath("//aside//a[@data-uuid]/span/text()"), page.xpath("//aside//*[@data-later]"), page.xpath("//aside/@data-find")), (["vm"], [], []))

    def test_stars_are_only_told_of_vms_the_user_sees(self):
        host = Compute.objects.create(name="a", hostname="a", login="u", type=2)
        vm = Instance.objects.create(name="secret", uuid="00000001-0000-4000-8000-000000000001", compute=host)
        self.client.force_login(User.objects.create_user("plain", password="test"))
        self.assertNotContains(self.client.get(reverse("instances:favorites"), {"uuids": vm.uuid}), "secret")
        self.client.force_login(User.objects.create_superuser("boss", password="test"))
        self.assertContains(self.client.get(reverse("instances:favorites"), {"uuids": vm.uuid}), "secret")
