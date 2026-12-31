"""VMs that start in order when their host is back, on a small libvirt of its own."""
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from libvirt import VIR_CONNECT_LIST_DOMAINS_AUTOSTART, libvirtError

from computes.models import Cluster, Compute
from instances.models import Instance
from operations.models import Alert, NotifyTarget
from operations.utils import words
from power import order
from power.models import HostPower, StartOrder
from power.views import address


class Host:
    """A libvirt connection: names of VMs that run, and what was asked."""

    def __init__(self, *names):
        self.vms, self.asked, self.up, self.stuck, self.broken = {name: True for name in names}, [], 90000, set(), {}

    def getCPUStats(self, *_):
        return {"kernel": 0, "user": self.up * 10**9, "idle": self.up * 3 * 10**9, "iowait": 0}

    def dom(self, name):
        def shutdown():
            self.asked.append(f"-{name}")
            self.vms[name] = name in self.stuck

        def create():
            if self.broken.get(name, 0):
                self.broken[name] -= 1
                raise libvirtError("no storage")
            self.asked.append(f"+{name}")
            self.vms[name] = True
        return SimpleNamespace(UUIDString=lambda: f"u-{name}", isActive=lambda: self.vms[name], shutdown=shutdown, create=create, state=lambda: (1 if self.vms[name] else 5, 0))

    def listAllDomains(self, flags):
        return [] if flags == VIR_CONNECT_LIST_DOMAINS_AUTOSTART else [self.dom(name) for name, runs in self.vms.items() if runs]

    def lookupByUUIDString(self, uuid):
        return self.dom(uuid[2:])


class PowerTests(TestCase):
    def setUp(self):
        self.host = Compute.objects.create(name="kvm1", hostname="192.0.2.1", login="root", type=2)
        self.libvirt = Host("db", "web", "dc", "extra", "off")
        self.libvirt.vms["off"] = False
        self.vms = {name: Instance.objects.create(compute=self.host, name=name, uuid=f"u-{name}") for name in self.libvirt.vms}
        for name, place in (("dc", 1), ("db", 2), ("web", 3), ("off", 1)):
            StartOrder.objects.create(instance=self.vms[name], place=place, wait=0)
        NotifyTarget.objects.create(name="t", kind="webhook", config={}, events=["host.started"])
        self.answers = True
        proxy = SimpleNamespace(wvm=self.libvirt, host_info=[0, 0, 4])
        self.clock = 0.0
        for patcher in (patch("power.order.close_old_connections"), patch.object(Compute, "connection", self.libvirt), patch.object(Compute, "proxy", proxy), patch.object(Compute, "status", property(lambda _s: self.answers)),
                        patch("power.order.time.sleep", side_effect=self.sleep),
                        patch("power.order.time.monotonic", side_effect=lambda: self.clock)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def sleep(self, seconds):
        self.clock += seconds

    def step(self):
        for pk in HostPower.objects.exclude(phase="").values_list("pk", flat=True):
            order.go_on(pk)
        return HostPower.objects.filter(compute=self.host).first()

    def test_a_restarted_host_gets_what_ran_before(self):
        order.note(self.host)
        row = HostPower.objects.get()
        self.assertEqual((row.uptime, row.running), (90000, ["u-db", "u-dc", "u-extra", "u-web"]))
        order.note(self.host)  # it still runs
        self.assertEqual(HostPower.objects.get().phase, "")
        self.libvirt.vms.update(db=False, web=False, dc=False, extra=False)
        self.libvirt.up, self.libvirt.broken = 60, {"db": 2, "web": 1000}  # storage that comes up late, and one that never does
        order.note(self.host)
        self.step()
        self.assertEqual((self.libvirt.asked, HostPower.objects.get().phase), (["+dc", "+db"], ""))
        self.assertIn("web: no storage", words(Alert.objects.get(event="host.started", level="warning").text))

    def test_a_vm_shut_down_while_the_host_was_away_stays_off(self):
        order.note(self.host)
        self.libvirt.vms["db"] = False
        order.note(self.host)
        self.assertEqual(HostPower.objects.get().phase, "")


    def test_a_restart_is_noticed_between_two_readings(self):
        order.note(self.host)
        with patch("power.order.threading.Thread") as thread:
            order.look_again()
            thread.call_args.kwargs["target"]()
        order._looks.clear()
        self.assertEqual(HostPower.objects.get().phase, "")
        self.libvirt.vms.update(db=False, web=False, dc=False, extra=False)
        self.libvirt.up = 60
        with patch("power.order.threading.Thread") as thread:  # a test's database is of its own thread
            order.look_again()
            thread.call_args.kwargs["target"]()
        order._looks.clear()
        self.assertEqual((HostPower.objects.get().phase, HostPower.objects.get().vms), ("starting", ["u-db", "u-dc", "u-web"]))

    def test_vms_that_stopped_just_before_a_restart_start_again(self):
        from operations.claims import instance_key
        from operations.models import Operation

        order.note(self.host)
        self.libvirt.vms.update(db=False, web=False)  # the host shuts them down in good order
        order.note(self.host)
        self.assertEqual(set(HostPower.objects.get().stopped), {"u-db", "u-web"})
        Operation.objects.create(kind="instance.shutdown", resource=instance_key("u-web"), state=Operation.SUCCEEDED)  # somebody wanted this one off
        self.libvirt.vms["dc"], self.libvirt.up = False, 60
        order.note(self.host)
        self.assertEqual(HostPower.objects.get().vms, ["u-db", "u-dc"])

    def test_a_host_in_maintenance_is_left_alone(self):
        order.note(self.host)
        self.host.maintenance_since = timezone.now()
        self.libvirt.vms.update(db=False)
        self.libvirt.up = 60
        order.note(self.host)
        self.assertEqual(HostPower.objects.get().phase, "")

    def grouped(self):
        """The VMs but off are in a redundancy group of the cluster."""
        other = Compute.objects.create(name="kvm9", hostname="192.0.2.9", login="root", type=2, cluster="Main", datacenter="S", customer="C")
        Compute.objects.filter(pk=self.host.pk).update(cluster="Main", datacenter="S", customer="C")
        cluster = Cluster.objects.get_or_create(name="Main", datacenter="S", customer="C")[0]
        Cluster.objects.filter(pk=cluster.pk).update(redundancy=[{"id": "g", "name": "Main", "mode": "spread", "same": False, "both": False, "everyone": True, "room": False, "sides": [{"hosts": [self.host.pk]}, {"hosts": [other.pk]}]}])
        Instance.objects.filter(name="off").update(remote_restart=False)
        self.client.force_login(User.objects.create_superuser("boss"))
        return cluster, reverse("power:order", args=[cluster.pk]) + "?group=g"

    def test_the_order_of_a_group(self):
        cluster, url = self.grouped()
        rows = lambda: sorted(StartOrder.objects.values_list("instance__name", "place", "wait"))  # noqa: E731
        with patch.object(Instance, "proxy", SimpleNamespace(set_autostart=lambda on: None, get_autostart=lambda: 0)):
            self.assertEqual([vm.name for vm in self.client.get(url).context["vms"]], ["dc", "db", "web", "extra"])  # the one without a number last
            sent = {f"{part}-{self.vms[name].pk}": value for name, place in (("db", 1), ("web", 2), ("dc", 2), ("extra", 3)) for part, value in (("place", place), ("wait", 5))}
            self.assertRedirects(self.client.post(url, sent), address(cluster), fetch_redirect_response=False)
            self.assertEqual(rows(), [("db", 1, 5), ("dc", 2, 5), ("extra", 3, 5), ("off", 1, 0), ("web", 2, 5)])
            self.assertEqual(self.client.post(url, {**sent, f"place-{self.vms['db'].pk}": 0}).status_code, 400)
            self.assertEqual(self.client.get(reverse("power:order", args=[cluster.pk]) + "?group=x").status_code, 404)
            with patch("computes.views.read_hosts"), patch("computes.spare.read", return_value=None), patch("computes.pool.load", return_value={}):
                page = self.client.get(address(cluster))
            self.assertEqual([[vm.name for vm in step] for step in page.context["redundancy"][0]["steps"]], [["db"], ["dc", "web"], ["extra"]])
            self.assertContains(page, "have a start number from before and are in no redundancy group: off")
            self.client.post(reverse("power:clear", args=[cluster.pk]))
            self.assertNotIn("off", [name for name, *_rest in rows()])
            self.client.post(url, {"clear": "1"})
        self.assertEqual(rows(), [])

    def test_a_start_that_is_ended(self):
        cluster, _url = self.grouped()
        row = HostPower.objects.create(compute=self.host, phase="starting", vms=["u-web"], since=timezone.now())
        with patch("computes.views.read_hosts"), patch("computes.spare.read", return_value=None), patch("computes.pool.load", return_value={}):
            self.assertContains(self.client.get(address(cluster)), "its VMs are being started in order")
        self.assertRedirects(self.client.post(reverse("power:act", args=[row.pk])), address(cluster), fetch_redirect_response=False)
        self.assertEqual(HostPower.objects.get().phase, "")

    def test_hosts_of_a_cluster_wait_for_lower_numbers(self):
        """The web server on one host starts after the database on the other, but not for ever when that one stays away."""
        Compute.objects.filter(pk=self.host.pk).update(cluster="Main", datacenter="S", customer="C")
        self.host.refresh_from_db()
        other = Compute.objects.create(name="kvm2", hostname="192.0.2.2", login="root", type=2, cluster="Main", datacenter="S", customer="C")
        base = Instance.objects.create(compute=other, name="base", uuid="u-base")
        StartOrder.objects.create(instance=base, place=2, wait=0)
        row = HostPower.objects.create(compute=self.host, phase="starting", vms=["u-dc", "u-web"], since=timezone.now())
        there = HostPower.objects.create(compute=other, phase="starting", vms=["u-base"], since=timezone.now())
        self.libvirt.vms.update(dc=False, web=False)
        order.start(row)
        self.assertEqual((self.libvirt.asked, self.clock >= StartOrder.AGENT_WAIT), (["+dc", "+web"], True))
        self.libvirt.vms.update(dc=False, web=False)
        self.libvirt.asked.clear()
        HostPower.objects.filter(pk=row.pk).update(phase="starting", vms=["u-dc", "u-web"])
        row.refresh_from_db()
        begun = self.clock

        def sleep(seconds):
            self.clock += seconds
            if self.clock - begun > 30:
                HostPower.objects.filter(pk=there.pk).update(vms=[])
        with patch("power.order.time.sleep", side_effect=sleep):
            order.start(row)
        self.assertEqual((self.libvirt.asked, self.clock - begun < 60), (["+dc", "+web"], True))

    def test_a_number_turns_autostart_off_and_back(self):
        asked = []
        proxy = SimpleNamespace(set_autostart=lambda on: asked.append(on), get_autostart=lambda: 1)
        HostPower.objects.create(compute=self.host, autostart=["u-db", "u-extra"])
        _cluster, url = self.grouped()
        with patch.object(Instance, "proxy", proxy):
            self.client.post(url, {f"{part}-{self.vms[name].pk}": 1 for name in ("db", "web", "dc", "extra") for part in ("place", "wait")})
            self.assertEqual((asked, HostPower.objects.get().autostart), ([0, 0], []))
            self.assertEqual(sorted(StartOrder.objects.filter(autostart=True).values_list("instance__name", flat=True)), ["db", "extra"])
            self.client.post(url, {"clear": "1"})
            self.assertEqual((asked[2:], HostPower.objects.get().autostart), ([1, 1], ["u-db", "u-extra"]))
            StartOrder.objects.create(instance=self.vms["web"], place=1)
            self.client.post(reverse("instances:set_autostart", args=[self.vms["web"].pk]))
        self.assertEqual(asked[4:], [])  # it has a number
