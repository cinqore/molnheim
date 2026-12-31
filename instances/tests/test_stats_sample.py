"""The VM stats: each answer carries a signed usage sample bound to the VM on
its compute; the next poll sends it back so that the rates are averages since
then, without waiting."""

from datetime import datetime, timezone as dt_timezone
import json
import unittest
from unittest.mock import patch

import libvirt
from computes.models import Compute
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.test import TestCase, override_settings
from django.urls import reverse
from instances import usage
from instances.models import Instance
from vrtManager.instance import USAGE_MAX_WINDOW

SAMPLE = {"key": [7, 4, ["vda"], [["52:54:00:00:00:01", "vnet0"]]], "counters": [1, [[2, 3]], [[4, 5]], 100.0]}


class MemoryReadingsTestCase(unittest.TestCase):
    def test_guest_memory_is_independent_of_host_overhead(self):
        from unittest.mock import Mock
        from vrtManager.instance import wvmInstance

        vm = Mock()
        vm.get_status.return_value = 1
        stats = {"actual": 2048, "rss": 2100, "available": 1900, "usable": 600}
        vm.instance.memoryStats.return_value = stats
        self.assertEqual(wvmInstance.mem_usage(vm), {
            "total": 2048, "used": 2100, "guest_total": 1900, "guest_used": 1300})
        del stats["usable"]
        self.assertEqual(wvmInstance.mem_usage(vm), {"total": 2048, "used": 2100})


class StatsViewTestCase(TestCase):
    def setUp(self):
        self.compute = Compute.objects.create(name="stats", hostname="192.0.2.1", login="u", type=2)
        self.other_compute = Compute.objects.create(name="stats2", hostname="192.0.2.2", login="u", type=2)
        uuid = "5d1b8a3e-0000-4000-8000-000000000001"
        self.vm = Instance.objects.create(compute=self.compute, name="stats-vm", uuid=uuid)
        self.other = Instance.objects.create(compute=self.compute, name="stats-vm2", uuid=uuid.replace("1", "2"))
        self.client.force_login(get_user_model().objects.create_superuser("sv-admin", "sv@example.com", "pw"))
        patcher = patch("instances.models.wvmInstance")
        self.addCleanup(patcher.stop)
        self.proxy = patcher.start().return_value
        self.proxy.mem_usage.return_value = {"used": 1, "total": 2}
        self.proxy.usage.return_value = {
            "cpu": 12.345,
            "disks": [{"dev": "vda", "rd": 2_000_000, "wr": None}],
            "nics": [{"mac": "52:54:00:00:00:01", "rx": 8_000_000, "tx": 0}],
            "window": 9.96,
            "sample": SAMPLE,
        }

    def stats(self, vm=None, **params):
        response = self.client.get(reverse("instances:stats", args=[(vm or self.vm).id]), params)
        self.assertEqual(response.status_code, 200)
        return json.loads(response.content)

    def previous(self):
        return self.proxy.usage.call_args.args[0]

    def test_rates_in_mb_and_mbit_per_second_and_the_sample_round_trip(self):
        data = self.stats()
        self.assertIsNone(self.previous())
        self.assertEqual((data["cpudata"], data["window"]), (12.3, 10.0))
        self.assertEqual(data["blkdata"], [{"dev": "vda", "data": [2.0, None]}])
        self.assertEqual(data["netdata"], [{"mac": "52:54:00:00:00:01", "data": [8.0, 0.0]}])
        self.stats(sample=data["sample"])
        self.assertEqual(self.previous(), SAMPLE)

    @override_settings(TIME_ZONE="Europe/Istanbul")
    def test_the_time_of_a_point_is_the_panels(self):
        with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 10, 9, 0, tzinfo=dt_timezone.utc)):
            self.assertEqual(self.stats()["timeline"], "12:00:00")

    def test_an_altered_old_or_foreign_sample_is_not_used(self):
        token = self.stats()["sample"]
        foreign = self.stats(self.other)["sample"]
        altered = token[:-2] + ("xx" if not token.endswith("xx") else "yy")
        for name, sample in (("altered", altered), ("garbage", "x"), ("other VM", foreign)):
            with self.subTest(name):
                self.stats(sample=sample)
                self.assertIsNone(self.previous())
        with patch("django.core.signing.time.time", return_value=signing.time.time() + USAGE_MAX_WINDOW + 1):
            self.stats(sample=token)
        self.assertIsNone(self.previous())

    def test_a_sample_from_before_a_migration_is_not_used(self):
        token = self.stats()["sample"]
        Instance.objects.filter(pk=self.vm.pk).update(compute=self.other_compute)
        self.stats(sample=token)
        self.assertIsNone(self.previous())

    def test_a_vm_that_is_not_running_gives_no_sample(self):
        self.proxy.usage.return_value = {"cpu": 0, "disks": [], "nics": []}
        data = self.stats()
        self.assertEqual(data["cpudata"], 0)
        self.assertNotIn("sample", data)
        self.assertNotIn("window", data)


# a VM with a disk and a NIC, on libvirt's test driver
DOMAIN = """<domain type='test'><name>stats-script-vm</name><uuid>3c0e2b7a-91d4-4f5e-8a6b-0d2f4e6a8c10</uuid>
<memory unit='MiB'>128</memory><vcpu>1</vcpu><os><type arch='i686'>hvm</type></os>
<devices><disk type='file' device='disk'><source file='/default-pool/stats-script.img'/><target dev='vda' bus='virtio'/></disk>
<interface type='network'><mac address='52:54:00:00:00:31'/><source network='default'/><model type='virtio'/></interface></devices>
</domain>"""


class TestDriverVM:
    def setUp(self):
        self.conn = libvirt.open("test:///default")
        self.addCleanup(self.conn.close)
        # the test host lives on while a libvirt object still refers to it
        pool = self.conn.storagePoolLookupByName("default-pool")
        if "stats-script.img" not in pool.listVolumes():
            pool.createXML("<volume><name>stats-script.img</name><capacity>1048576</capacity></volume>", 0)
        self.domain = self.conn.defineXML(DOMAIN)
        compute = Compute.objects.create(name="ss", hostname="localhost", login="", type=4)
        self.vm = Instance.objects.create(compute=compute, name=self.domain.name(), uuid=self.domain.UUIDString())
        self.client.force_login(get_user_model().objects.create_superuser("ss-admin", "ss@example.com", "pw"))
        for target, value in (
            ("vrtManager.connection.connection_manager.get_connection", self.conn),
            ("vrtManager.connection.wvmConnect.get_machine_types", ["pc"]),
            ("vrtManager.connection.wvmConnect.get_nwfilters", []),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)


class SampleRoundTripTestCase(TestDriverVM, TestCase):
    def test_a_real_sample_is_used_by_the_next_poll(self):
        self.domain.create()
        self.addCleanup(self.domain.destroy)
        url = reverse("instances:stats", args=[self.vm.id])
        with patch("vrtManager.instance.time.sleep") as sleep:
            first = json.loads(self.client.get(url).content)
            sleep.assert_called_once_with(1)
            sleep.reset_mock()
            second = json.loads(self.client.get(url, {"sample": first["sample"]}).content)
        sleep.assert_not_called()
        self.assertEqual([disk["dev"] for disk in second["blkdata"]], ["vda"])
        self.assertIn("sample", second)
        # a point of the live graphs, as those that are kept (usage.COLUMNS)
        self.assertEqual(len(second["point"]), 1 + len(usage.COLUMNS))
        self.assertGreaterEqual(second["point"][0], first["point"][0])
        page = self.client.get(reverse("instances:instance", args=[self.vm.id])).content.decode()
        self.assertIn(f'data-live="{url}"', page)
        for script in ("usage_charts", "vm_meters"):  # both ask that address
            self.assertIn(f"js/{script}.js", page)
            self.assertIn("pane.dataset.live", (settings.BASE_DIR / "static" / "js" / f"{script}.js").read_text())
