"""The pie charts of the dashboard, a cluster and a host (instances.pies)."""
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from lxml import html

from computes.models import Compute
from instances.models import HostSample, Instance, SavedConfig, VMSample
from instances.pies import OTHER, REST, pie, system_of

GIB = 2**30


class PieTests(SimpleTestCase):
    def test_the_largest_are_shown_and_the_others_are_one(self):
        rows = pie("t", "i", [(f"n{n}", n, "", "") for n in range(1, 10)] + [("free", 5, REST, "")], "m", "u")["rows"]
        self.assertEqual([row["name"] for row in rows], ["n9", "n8", "n7", "n6", "n5", "Other", "free"])
        self.assertEqual([row["colour"] for row in rows], ["p1", "p2", "p3", "p4", "p5", OTHER, REST])
        self.assertEqual(rows[5]["amount"], "10")
        self.assertAlmostEqual(-float(rows[-1]["offset"]), 90, places=1)

    def test_nothing_makes_no_pie_and_a_single_part_is_whole(self):
        self.assertIsNone(pie("t", "i", [("a", 0, "", "")], "m", "u"))
        row, = pie("t", "i", [("a", 3, "", ""), ("b", 0, "", "")], "m", "u")["rows"]
        self.assertEqual((row["length"], row["percent"]), ("100.00", "100"))
        self.assertEqual(pie("t", "i", [("a", 999, "", ""), ("b", 1, "", "")], "m", "u")["rows"][1]["percent"], "<1")

    def test_a_system_has_one_name(self):
        for said, name in (("Debian GNU/Linux 13 (trixie)", "Debian"), ("debian 12", "Debian"), ("Microsoft Windows Server 2022", "Windows"), ("win 2k19", "Windows"),
                           ("openSUSE Leap 16.0", "openSUSE"), ("Plan 9", "Plan 9"), ("", "")):
            self.assertEqual(system_of(said), name)


class PagesTests(TestCase):
    def setUp(self):
        self.boss = User.objects.create_superuser("boss")
        self.client.force_login(self.boss)
        self.a, self.b = (Compute.objects.create(name=name, hostname=name, login="u", type=2, customer="C", datacenter="S", cluster="lab") for name in ("a", "b"))
        for host in (self.a, self.b):
            HostSample.objects.create(compute=host, online=True, at=timezone.now(), cores=8, ram=64 * GIB)
        for number, (host, run, system) in enumerate(((self.a, "1:4", "Debian GNU/Linux 13"), (self.a, "", ""), (self.b, "2:1", "<b>odd</b>"))):
            vm = Instance.objects.create(compute=host, name=f"vm{number}", uuid=f"u{number}", vm_group="Web/Shop" if number else "", running_id=run, file_systems={"os": system} if system else {})
            SavedConfig.objects.create(instance=vm, digest="d", xml=f"<domain><memory>{8 << 20}</memory><vcpu>2</vcpu></domain>")
            VMSample.objects.create(instance=vm, at=timezone.now(), cpu=50, memory=50, network=3, disk_bytes=(number + 1) * GIB)

    def pies(self, query=""):
        page = html.fromstring("<div>" + self.client.get(reverse("pies") + query).content.decode() + "</div>")
        found = {" ".join(card.xpath("./figcaption")[0].text_content().split()): [" ".join(" ".join(row.itertext()).split()) for row in card.xpath(".//li")] for card in page.xpath("//figure")}
        return page, found

    def test_a_cluster_is_divided_by_its_hosts(self):
        page, found = self.pies("?customer=C&site=S&cluster=lab")
        self.assertEqual(found["Virtual machines"], ["running 2 67%", "off 1 33%"])
        self.assertEqual([row.split()[0] for row in found["Memory given to VMs"]], ["a", "b", "free"])
        self.assertEqual([row.split()[0] for row in found["Disk space by VM group"]], ["Web", "No"])
        self.assertEqual(len(found["Guest systems"]), 3)
        self.assertEqual(page.xpath("//b"), [])  # a guest says what it likes
        self.assertNotIn("Backups", found)  # there is no target yet
        self.assertEqual(len(page.xpath("//*[contains(@class, 'busiest')]")), 3)

    def test_a_host_by_its_vms_for_superusers(self):
        _page, found = self.pies(f"?host={self.a.pk}")
        self.assertEqual([row.split()[0] for row in found["Memory given to VMs"]], ["vm0", "vm1", "free"])
        self.assertEqual(self.client.get(reverse("pies") + "?host=999").status_code, 404)
        eva = User.objects.create_user("eva")
        self.client.force_login(eva)
        self.assertEqual(self.client.get(reverse("pies")).status_code, 403)
        eva.user_permissions.add(Permission.objects.get(codename="monitor_hosts"))
        self.assertEqual(self.client.get(reverse("pies") + f"?host={self.a.pk}").status_code, 404)
        page, _found = self.pies("?customer=C&site=S&cluster=lab")
        self.assertEqual(page.xpath("//a[contains(@href, 'computes')] | //*[contains(@class, 'busiest')]"), [])

    def test_a_month_is_divided_by_its_organizations(self):
        from instances.models import UsageDay

        for name, disk in (("Example AB", 30), ("Other AB", 10)):
            UsageDay.objects.create(day=timezone.localdate(), uuid=name, name=name, customer=name, site="S", cluster="lab", hours=24, vcpus=2, memory=1024, disk=disk * GIB, backup=0)
        page = html.fromstring(self.client.get(reverse("usage_report")).content)
        cards = {" ".join(card.xpath("./figcaption")[0].text_content().split()): [row.get("data-percent") for row in card.xpath(".//li")] for card in page.xpath("//figure")}
        self.assertEqual(cards, {"Memory": ["50%", "50%"], "Storage": ["75%", "25%"]})

    def test_the_dashboard_asks_for_them(self):
        self.assertContains(self.client.get(reverse("index")), f'data-pies="{reverse("pies")}')
        Instance.objects.all().delete()
        self.assertNotContains(self.client.get(reverse("index")), "data-pies")

    def test_an_agent_is_asked_for_its_system_once_a_day(self):
        vm = Instance.objects.get(name="vm1")
        with patch("vrtManager.instance.filesystems_of", return_value=[]), patch("instances.addresses.read_os", return_value=("Ubuntu 24.04", "Linux")) as asked:
            vm.note_file_systems(None, 100000)
            vm.note_file_systems(None, 104000)
            self.assertEqual(asked.call_count, 1)
        vm.refresh_from_db()
        self.assertEqual(vm.file_systems["os"], "Ubuntu 24.04")
