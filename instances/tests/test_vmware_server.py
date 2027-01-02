"""VMs brought from a connected vCenter or ESXi host (instances.vmware_server, instances.vsphere)."""
import copy
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from computes.models import Compute
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from instances import attention, vmware, vmware_server, vsphere
from instances.jobs import CreateInstance
from instances.models import Instance, VMwareServer
from libvirt import VIR_ERR_NO_DOMAIN, libvirtError
from operations.jobs import Cancelled
from operations.models import Operation
from operations.utils import words
from vrtManager.util import OperationError

from .fake_vsphere import FakeServer

WEB = {"name": "web/01", "state": "poweredOff", "vcpu": 4, "memory": 6144, "guest": "SUSE Linux Enterprise 15 (64-bit)", "guest_id": "sles15_64Guest", "host": "host-9", "uefi": True,
       "net": "VM Network", "disks": [(b"first", 8 << 20), (b"second", 4 << 20)], "used": 11}
DB = {**WEB, "name": "db-01", "state": "poweredOn", "guest": "Microsoft Windows Server 2022 (64-bit)", "guest_id": "windows2019srvNext_64Guest", "uefi": False, "net": "lan", "disks": [(b"one", 4 << 20)]}


class VMwareCase(TestCase):
    esxi = False

    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_superuser("vw", "vw@example.com", "pw")
        self.client.force_login(self.user)
        self.fake = FakeServer(copy.deepcopy({"vm-1": WEB, "vm-2": DB}), esxi=self.esxi)
        self.addCleanup(self.fake.close)
        self.server = VMwareServer.objects.create(name="vc", url=self.fake.url, username="panel", password="secret")
        self.server.fingerprint = vsphere.certificate_of(self.fake.url)["fingerprint"]
        self.server.about = "VMware"
        self.server.save()

    def said(self, response):
        self.client.cookies.pop("messages", None)
        return " ".join(str(message) for message in get_messages(response.wsgi_request))


class SessionTests(VMwareCase):
    def test_nothing_is_sent_before_the_certificate_is_approved(self):
        for fingerprint in ("", "AA" * 32):
            self.server.fingerprint = fingerprint
            with self.subTest(fingerprint=fingerprint), self.assertRaises(vsphere.Untrusted), vsphere.Session(self.server):
                pass
        self.assertEqual(self.fake.calls, [])

    def test_the_vms_and_what_one_has(self):
        with vsphere.Session(self.server) as session:
            self.assertEqual((session.version, session.is_host), ("8.0.3.0", False))
            self.assertEqual([(vm["id"], vm["name"], vm["state"], vm["host"], vm["memory"]) for vm in session.vms()],
                             [("vm-2", "db-01", "on", "host-9.example.com", 6144), ("vm-1", "web/01", "off", "host-9.example.com", 6144)])
            told = session.details("vm-1")
        # the disks as the VM starts from them, in whatever order the server tells them
        self.assertEqual(told["disks"], [{"key": "ParaVirtualSCSIController0:0", "size": 8 << 20}, {"key": "ParaVirtualSCSIController0:1", "size": 4 << 20}])
        self.assertEqual((told["cards"], told["uefi"], told["encrypted"], told["vcpu"]), (["VM Network"], True, False, 4))
        self.assertEqual(self.fake.calls[-1], "Logout")

    def test_what_the_server_refuses_is_told(self):
        self.server.password = "wrong"
        with self.assertRaisesRegex(vsphere.VsphereError, "user name or password"), vsphere.Session(self.server):
            pass
        self.server.password = "secret"
        with vsphere.Session(self.server) as session:
            self.fake.refuse["ExportVm"] = ("RestrictedVersion", "Current license or ESXi version prohibits execution of the requested operation.")
            with self.assertRaisesRegex(vsphere.Fault, "free version of ESXi"), session.export("vm-1"):
                pass
            self.fake.refuse = {"ShutdownGuest": ("ToolsUnavailable", "x")}
            with self.assertRaisesRegex(vsphere.VsphereError, "VMware Tools"):
                session.shut_down("vm-2")

    def test_a_server_that_does_not_answer(self):
        self.fake.close()
        with self.assertRaises(vsphere.VsphereError), vsphere.Session(self.server):
            pass


class EsxiTests(VMwareCase):
    esxi = True

    def test_the_address_of_its_disks_is_completed(self):
        with vsphere.Session(self.server) as session, session.export("vm-1") as lease:
            self.assertTrue(session.is_host)
            self.assertEqual([(disk["url"], disk["cookie"]) for disk in lease.disks],
                             [(f"{self.fake.url}/nfc/vm-1/disk-{number}.vmdk", 'vmware_soap_session="a1b2"') for number in range(2)])
            self.assertTrue(vsphere.same_print(self.fake.der, lease.disks[0]["print"]))


class ServerPageTests(VMwareCase):
    def test_a_server_is_connected_once_its_certificate_is_approved(self):
        VMwareServer.objects.all().delete()
        self.assertRedirects(self.client.get(reverse("instances:vmware_servers")), reverse("instances:vmware_server_new"))
        data = {"name": "", "url": self.fake.url.removeprefix("https://"), "username": "panel", "password": "secret"}
        self.client.post(reverse("instances:vmware_server_new"), data)
        row = VMwareServer.objects.get()
        page = reverse("instances:vmware_server", args=[row.pk])
        self.assertEqual((row.about, row.fingerprint, row.url, self.fake.calls), ("", "", self.fake.url, []))
        self.assertContains(self.client.get(page), row.offered["fingerprint"])
        self.assertIn("another certificate", self.said(self.client.post(reverse("instances:vmware_server_approve", args=[row.pk]), {"fingerprint": "AA"})))
        self.assertIn("Connected", self.said(self.client.post(reverse("instances:vmware_server_approve", args=[row.pk]), {"fingerprint": row.offered["fingerprint"]})))
        row.refresh_from_db()
        self.assertEqual((row.about, row.error, row.offered), ("VMware vCenter Server 8.0.3 build-24022510", "", {}))
        listed = self.client.get(reverse("instances:vmware_servers"))
        self.assertNotContains(listed, "secret")
        # its address changes: what was approved and saved is not for the other server
        self.assertContains(self.client.post(page, {**data, "url": "https://192.0.2.1", "password": ""}), "Enter the password again")
        self.assertIn("removed", self.said(self.client.post(reverse("instances:vmware_server_remove", args=[row.pk]))))

    def test_only_who_may_change_the_settings(self):
        self.client.force_login(get_user_model().objects.create_user("plain"))
        for name, args in (("vmware_servers", []), ("vmware_server", [self.server.pk]), ("import_server", []), ("import_server_vms", [self.server.pk]), ("import_server_on", [f"{self.server.pk}:vm-1", 1])):
            with self.subTest(name):
                self.assertNotEqual(self.client.get(reverse(f"instances:{name}", args=args)).status_code, 200)


class ImportTests(VMwareCase):
    def setUp(self):
        super().setUp()
        self.compute = Compute.objects.create(name="h1", hostname="192.0.2.7", login="root", type=4)
        self.pool = MagicMock()
        self.pool.info.return_value = [2, 10, 5, 5]
        self.pool.listVolumes.return_value = []
        for module in (vmware, vmware_server):
            conn = self.enterContext(patch.object(module, "wvmCreate")).return_value
            conn.file_pools.return_value = {"vms": (self.pool, "/srv/vms")}
            conn.get_firmwares.return_value = ["BIOS", "UEFI"]
            conn.get_networks.return_value = ["dmz", "lan"]
            conn.get_machine_types.return_value = ["q35"]
            conn.get_network_models.return_value = ["virtio", "e1000e"]
            conn.get_disk_bus_types.return_value = ["sata", "virtio"]
            conn.get_video_models.return_value = ["vga"]
            conn.wvm.lookupByUUIDString.side_effect = error = libvirtError("none")
            error.err = (VIR_ERR_NO_DOMAIN,)
        self.enterContext(patch("instances.own_vm.cpu_choices", return_value={"host-model": ""}))
        self.key = f"{self.server.pk}:vm-1,vm-2"
        self.form = reverse("instances:import_server_on", args=[self.key, self.compute.pk])
        self.data = {"submission_key": "key-server01", "storage": "vms", "drivers": "safe", "network0": "dmz", "network1": "lan", "shut_down": "on", "vm_group": "Web",
                     "name0": "web", "guest_profile0": "sles15", "vcpu0": 4, "memory0": 6144, "firmware0": "UEFI",
                     "name1": "db", "guest_profile1": "windows2022", "vcpu1": 2, "memory1": 2048, "firmware1": "BIOS"}

    def test_the_way_from_the_list_to_the_form(self):
        page = self.client.get(reverse("instances:import_server"), {"cluster": "Main"})
        self.assertContains(page, reverse("instances:import_server_vms", args=[self.server.pk]))
        listed = self.client.get(reverse("instances:import_server_vms", args=[self.server.pk]))
        self.assertContains(listed, "web/01")
        again = len(self.fake.calls)
        self.client.get(reverse("instances:import_server_vms", args=[self.server.pk]))
        self.assertEqual(len(self.fake.calls), again)  # kept for some minutes
        there = self.client.get(reverse("instances:import_server"), {"server": self.server.pk, "vm": ["vm-1", "vm-2"], "cluster": "Main"})
        self.assertRedirects(there, f"{reverse('instances:index')}?new=1&vmware={self.server.pk}%3Avm-1%2Cvm-2&cluster=Main", fetch_redirect_response=False)
        with patch.object(Compute, "status", property(lambda _host: True)), patch.object(Compute, "ram_usage", 5):
            self.assertContains(self.client.get(reverse("instances:index"), {"new": 1, "vmware": self.key}), self.form)
        for wrong in ("x:vm-1", f"{self.server.pk}:vm 1", "999:vm-1"):
            self.assertRedirects(self.client.get(reverse("instances:index"), {"new": 1, "vmware": wrong}), reverse("instances:import_vm"))

    def test_the_form_has_what_vmware_tells(self):
        form = self.client.get(self.form).context["form"]
        self.assertEqual([form[name].value() for name in ("name0", "guest_profile0", "vcpu0", "memory0", "firmware0", "name1", "guest_profile1", "firmware1")],
                         ["web-01", "sles15", 4, 6144, "UEFI", "db-01", "windows2022", "BIOS"])
        self.assertEqual([(field.label, field.value()) for field in form.network_fields()], [("VM Network", None), ("lan", "lan")])  # the one of the same name

    def test_each_vm_is_a_job(self):
        with patch.object(vmware_server, "ask", return_value={"free": 1 << 40}), patch.object(vmware_server.jobs, "submit") as submit, patch.object(vmware_server.jobs, "remember_job"):
            submit.return_value.pk = "7e4d0420-1c84-4817-a230-e73ea98b675e"
            response = self.client.post(self.form, self.data)
        self.assertIn("2 VMs are queued", self.said(response))
        raws = [vmware_server.ImportFromServer().normalize(call.args[2]) for call in submit.call_args_list]
        json.dumps(raws)
        self.assertEqual([(raw["name"], raw["vm"], raw["source_disks"], raw["source_sizes"], raw["networks"], raw["shut_down"], raw["vm_group"], raw["images"]) for raw in raws], [
            ("web", "vm-1", ["disk-0.vmdk", "disk-1.vmdk"], [8 << 20, 4 << 20], "dmz", False, "Web", "vms/web.qcow2,vms/web-disk2.qcow2"),
            ("db", "vm-2", ["disk-0.vmdk"], [4 << 20], "lan", True, "Web", "vms/db.qcow2")])
        self.assertEqual(len({call.args[3] for call in submit.call_args_list}), 2)
        self.assertNotIn("secret", json.dumps(raws))

    def test_an_import_goes_on_with_a_server_connected_beside_it(self):
        VMwareServer.objects.all().delete()
        page = self.client.get(reverse("instances:import_server"), {"panel": "1"}, headers={"Sec-Fetch-Dest": "iframe"})
        new = reverse("instances:vmware_server_new")
        self.assertContains(page, f"{new}?import=1&amp;panel=1")
        data = {"name": "vc", "url": self.fake.url, "username": "panel", "password": "secret"}
        asked = self.client.post(f"{new}?import=1&panel=1", data)
        row = VMwareServer.objects.get()
        self.assertEqual(asked["Location"], reverse("instances:vmware_server", args=[row.pk]) + "?import=1&panel=1")
        approve = reverse("instances:vmware_server_approve", args=[row.pk]) + "?import=1&panel=1"
        self.assertContains(self.client.get(asked["Location"]), reverse("instances:vmware_server_approve", args=[row.pk]) + "?import=1")
        done = self.client.post(approve, {"fingerprint": row.offered["fingerprint"]})
        self.assertEqual(done["Location"], reverse("instances:import_server") + f"?server={row.pk}&panel=1")
        self.assertEqual(self.client.post(f"{new}?panel=1", {**data, "name": "b"})["Location"], reverse("instances:vmware_server", args=[row.pk + 1]) + "?panel=1")

    def test_without_a_server_the_form_stays_in_the_panel(self):
        VMwareServer.objects.all().delete()
        for page, form in (("instances:vmware_servers", "instances:vmware_server_new"), ("patches:settings", "patches:add")):
            self.assertEqual(self.client.get(reverse(page), {"panel": "1"})["Location"], reverse(form) + "?panel=1")
            self.assertEqual(self.client.get(reverse(page))["Location"], reverse(form))

    def test_what_the_form_refuses(self):
        Instance.objects.create(compute=self.compute, name="web", uuid="11111111-2222-3333-4444-555555555555")
        with patch.object(vmware_server.jobs, "submit") as submit:
            form = self.client.post(self.form, {key: value for key, value in self.data.items() if key != "shut_down"}).context["form"]
            self.assertEqual(set(form.errors), {"name0", "shut_down"})
            self.assertEqual(set(self.client.post(self.form, {**self.data, "name0": "db"}).context["form"].errors), {"name1"})
            self.fake.vms["vm-2"]["encrypted"] = True
            self.assertIn("is encrypted", self.said(self.client.get(self.form)))
        submit.assert_not_called()

    def params(self, vm="vm-1", **more):
        disks = self.fake.vms[vm]["disks"]
        return vmware_server.ImportFromServer().normalize({
            "compute": self.compute.pk, "name": "web", "server": self.server.pk, "vm": vm, "used": 11, "source": "web/01", "import_pool": "vms", "devices": [["disk", "sata"]], "networks": "lan",
            "machine": "q35", "arch": "x86_64", "source_disks": [f"disk-{number}.vmdk" for number in range(len(disks))], "source_sizes": [size for _data, size in disks],
            "disk_keys": [f"ParaVirtualSCSIController0:{number}" for number in range(len(disks))], **more})

    def run_job(self, params, cancel=False):
        op = SimpleNamespace(params=params, intent={"uuid": "u", "total": 11}, cancel_requested=cancel)
        op.refresh_from_db = lambda fields: None
        ctx = MagicMock()
        ctx.record_intent.side_effect = lambda **values: op.intent.update(values)
        with patch.object(CreateInstance, "run", return_value={"made": True}):
            vmware_server.ImportFromServer().run(op, ctx)
        return [call.args[0] for call in ctx.set_phase.call_args_list]

    def host(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        vmware.wvmCreate.return_value.file_pools.return_value = {"vms": (self.pool, str(folder))}
        return folder

    def disks(self, folder):
        """Real ones, as VMware sends them"""
        for number, text in enumerate((b"molnheim" * 65536, b"second" * 9999)):
            (folder / "a.raw").write_bytes(text + bytes((8 >> number << 20) - len(text)))
            subprocess.run(["qemu-img", "convert", "-O", "vmdk", "-o", "subformat=streamOptimized", folder / "a.raw", folder / "a.vmdk"], check=True)
            self.fake.vms["vm-1"]["disks"][number] = ((folder / "a.vmdk").read_bytes(), 8 >> number << 20)
            (folder / "a.raw").rename(folder / f"{number}.raw")
            (folder / "a.vmdk").unlink()

    @unittest.skipUnless(shutil.which("qemu-img"), "no qemu-img")
    def test_the_disks_come_from_vmware_to_the_pool(self):
        kept = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.disks(kept)
        for reached in (True, False):  # by the host itself, and through the panel where the host has no way
            with self.subTest(reached=reached):
                folder, ask, told = self.host(), vmware.ask, []

                def asked(compute, data, *args, **more):
                    told.append(data["do"])
                    if data["do"] == "fetch" and not reached:
                        data = {**data, "url": "https://127.0.0.1:1/x"}
                    return ask(compute, data, *args, **more)
                with patch.object(vmware_server, "ask", side_effect=asked):
                    phases = self.run_job(self.params())
                for number, name in enumerate(("web", "web-disk2")):
                    self.assertEqual(subprocess.run(["qemu-img", "compare", kept / f"{number}.raw", folder / f"{name}.qcow2"], stdout=subprocess.DEVNULL).returncode, 0)
                self.assertEqual(sorted(path.name for path in folder.iterdir()), ["web-disk2.qcow2", "web.qcow2"])
                self.assertEqual(phases, ["Copying the disks from VMware", "Converting the disks", "Creating the VM"])
                self.assertEqual(told, ["fetch", "fetch"] if reached else ["fetch", "pieces"] * 2)
                self.assertEqual([call for call in self.fake.calls if "Lease" in call][-1], "HttpNfcLeaseComplete")
        self.assertEqual({cookie for _vm, cookie in self.fake.sent}, {None})  # the session is not for another host than the vCenter
        self.assertEqual(self.fake.vms["vm-1"]["state"], "poweredOff")

    def test_a_running_vm_is_shut_down_only_if_asked(self):
        self.host()
        with self.assertRaisesRegex(OperationError, "shut it down there first"):
            self.run_job(self.params("vm-2"))
        self.assertNotIn("ShutdownGuest", self.fake.calls)
        with patch.object(vmware_server, "ask", side_effect=OperationError("far enough")), self.assertRaisesRegex(OperationError, "far enough"):
            self.run_job(self.params("vm-2", shut_down=True))
        self.assertEqual(self.fake.vms["vm-2"]["state"], "poweredOn")  # shut down for nothing: it is started there again
        self.assertEqual([call for call in self.fake.calls if "Lease" in call or "Power" in call or "Shut" in call], ["ShutdownGuest", "HttpNfcLeaseAbort", "PowerOnVM_Task"])

    def test_one_that_was_off_stays_off(self):
        self.host()
        with patch.object(vmware_server, "ask", side_effect=OperationError("far enough")), self.assertRaises(OperationError):
            self.run_job(self.params(shut_down=True))
        self.assertEqual((self.fake.vms["vm-1"]["state"], "PowerOnVM_Task" in self.fake.calls), ("poweredOff", False))

    def test_a_vm_that_cannot_be_started_again_is_told_of(self):
        self.host()
        self.fake.refuse["PowerOnVM_Task"] = ("NoPermission", "Permission to perform this operation was denied.")
        with patch.object(vmware_server, "ask", side_effect=OperationError("far enough")), patch.object(vmware_server, "alert") as alert, self.assertRaisesRegex(OperationError, "far enough"):
            self.run_job(self.params("vm-2", shut_down=True))
        self.assertIn("still shut down", words(alert.call_args.args[0]))

    @unittest.skipUnless(shutil.which("qemu-img"), "no qemu-img")
    def test_a_copy_that_breaks_off_goes_on(self):
        kept = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.disks(kept)
        for relayed in (False, True):
            with self.subTest(relayed=relayed), patch.object(vmware_server, "TRIES", (0, 0)):
                folder, ask = self.host(), vmware.ask
                self.fake.parts, count = [], []

                def asked(compute, data, *args, **more):
                    count.append(data["do"])
                    if count.count(data["do"]) == 2:
                        self.fake.breaks = 1  # the second disk, once
                    return ask(compute, {**data, "url": "https://127.0.0.1:1/x"} if relayed and data["do"] == "fetch" else data, *args, **more)
                with patch.object(vmware_server, "ask", side_effect=asked):
                    phases = self.run_job(self.params())
                self.assertEqual(self.fake.parts, ["disk-0.vmdk", "disk-1.vmdk", "disk-1.vmdk"])  # the first is not read again
                self.assertIn("The copy broke off: it goes on soon", phases)
                for number, name in enumerate(("web", "web-disk2")):
                    self.assertEqual(subprocess.run(["qemu-img", "compare", kept / f"{number}.raw", folder / f"{name}.qcow2"], stdout=subprocess.DEVNULL).returncode, 0)
        self.fake.breaks = 9
        self.host()
        with patch.object(vmware_server, "TRIES", (0, 0)), self.assertRaisesRegex(OperationError, "broke off"):
            self.run_job(self.params())
        self.assertEqual(self.fake.breaks, 6)
        with patch.object(vmware_server, "TRIES", (0,)), patch.object(vsphere.Session, "state", side_effect=["off", "on"]), self.assertRaisesRegex(OperationError, "shut it down there first"):
            self.run_job(self.params(shut_down=True))  # started meanwhile: what was copied is old

    def test_the_servers_are_asked_now_and_then(self):
        def look():
            vmware_server._look_all([VMwareServer.objects.get()])
        with patch.object(vmware_server, "alert") as alert, patch.object(vmware_server, "close_old_connections"):
            look()
            alert.assert_not_called()
            VMwareServer.objects.update(password="old")
            look()
            self.assertEqual((alert.call_count, attention.found()["vmware"].count()), (0, 0))  # once is none
            look()
            look()
            self.assertEqual(alert.call_count, 1)
            self.assertIn("refused the user name", attention.found()["vmware"].get().error)
            server = VMwareServer.objects.get()
            server.password = "secret"
            server.save()
            look()
            self.assertEqual((alert.call_count, alert.call_args.kwargs["resolved"], attention.found()["vmware"].count()), (2, True, 0))

    def test_the_new_vm_is_started(self):
        vm = Instance.objects.create(compute=self.compute, name="web", uuid="11111111-2222-3333-4444-555555555555")
        op = SimpleNamespace(intent={"compute": self.compute.pk, "uuid": vm.uuid}, username="vw", client_ip=None)
        with patch.object(Instance, "proxy", create=True) as proxy, patch.object(Compute, "refuse_start") as refuse:
            self.assertEqual(vmware.ImportVMware._start(op), {})
            proxy.start.assert_called_once()
            refuse.side_effect = OperationError("in maintenance")
            self.assertIn("in maintenance", words(vmware.ImportVMware._start(op)["warning"]))

    def test_what_goes_wrong_is_told_and_leaves_nothing(self):
        folder = self.host()
        with self.assertRaises(Cancelled):
            self.run_job(self.params(), cancel=True)
        self.fake.refuse["ExportVm"] = ("RestrictedVersion", "x")
        with self.assertRaisesRegex(OperationError, "free version"):
            self.run_job(self.params())
        self.fake.refuse.clear()
        with patch.object(vsphere.Lease, "_print", return_value=""), patch.object(FakeServer, "sha1", return_value="AA" * 20), self.assertRaisesRegex(OperationError, "another certificate"):
            self.run_job(self.params())
        with self.assertRaisesRegex(OperationError, "1 of the VM's 2 disks|2 of the VM's 1 disks"):
            self.run_job(self.params(source_disks=["disk-0.vmdk"]))
        self.assertEqual(self.fake.sent, [])
        self.assertEqual(list(folder.iterdir()), [])
        VMwareServer.objects.all().delete()
        with self.assertRaisesRegex(OperationError, "no longer connected"):
            vmware_server.ImportFromServer().check_source(self.params())

    def test_the_jobs_wait_for_each_other(self):
        with patch.object(CreateInstance, "validate"):
            for number, vm in enumerate(("vm-1", "vm-2")):
                vmware_server.jobs.submit("instance.import_server", self.user, {**self.params(vm), "name": f"new{number}", "memory": "1024", "vcpu": "1"}, f"key-import-{vm}")
        self.assertEqual(["waits" in op.intent for op in Operation.objects.order_by("created_at")], [False, True])
