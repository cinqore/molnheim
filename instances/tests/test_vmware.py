"""A VM made from an export of VMware: what the host reads and converts, with its own script on real images, and what the job and the page make of it."""
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from libvirt import VIR_ERR_NO_DOMAIN, libvirtError

from computes.models import Cluster, Compute
from instances import vmware, vmware_upload
from instances.jobs import CreateInstance, _new_disks
from instances.models import VMwareUpload
from operations.jobs import Cancelled
from operations.models import Claim
from vrtManager.util import OperationError

OVF = """<?xml version="1.0"?>
<Envelope xmlns="http://schemas.dmtf.org/ovf/envelope/1" xmlns:ovf="http://schemas.dmtf.org/ovf/envelope/1"
 xmlns:rasd="http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_ResourceAllocationSettingData" xmlns:vmw="http://www.vmware.com/schema/ovf">
<References><File ovf:href="d2.vmdk" ovf:id="file2"/><File ovf:href="d1.vmdk" ovf:id="file1"/></References>
<DiskSection><Disk ovf:diskId="vmdisk2" ovf:fileRef="file2"/><Disk ovf:diskId="vmdisk1" ovf:fileRef="file1"/></DiskSection>
<VirtualSystem ovf:id="vm"><Name>web 01 (old)</Name><OperatingSystemSection ovf:id="1" vmw:osType="sles15_64Guest"/><VirtualHardwareSection>
<Item><rasd:ResourceType>3</rasd:ResourceType><rasd:VirtualQuantity>4</rasd:VirtualQuantity></Item>
<Item><rasd:AllocationUnits>byte * 2^20</rasd:AllocationUnits><rasd:ResourceType>4</rasd:ResourceType><rasd:VirtualQuantity>6144</rasd:VirtualQuantity></Item>
<Item><rasd:HostResource>ovf:/disk/vmdisk1</rasd:HostResource><rasd:ResourceType>17</rasd:ResourceType></Item>
<Item><rasd:HostResource>ovf:/disk/vmdisk2</rasd:HostResource><rasd:ResourceType>17</rasd:ResourceType></Item>
<Item><rasd:Connection>VM Network</rasd:Connection><rasd:ResourceType>10</rasd:ResourceType></Item>
<vmw:Config ovf:required="false" vmw:key="firmware" vmw:value="efi"/></VirtualHardwareSection></VirtualSystem></Envelope>"""


class OvfTests(SimpleTestCase):
    def test_what_an_ovf_says(self):
        self.assertEqual(vmware.described(OVF), {"name": "web 01 (old)", "vcpu": 4, "memory": 6144, "cards": ["VM Network"], "disks": ["d1.vmdk", "d2.vmdk"],
                                                 "profile": "sles15", "uefi": True, "secure": False})
        self.assertEqual(vmware.described(OVF.replace("byte * 2^20", "GigaBytes").replace(">6144<", ">2<"))["memory"], 2048)
        for text in ("<Envelope", OVF.replace("</Envelope>", "<VirtualSystem/></Envelope>")):
            with self.assertRaises(OperationError):
                vmware.described(text)

    def test_the_operating_system(self):
        for told, profile in (("windows2022srvNext_64Guest", "windows2022"), ("Microsoft Windows Server 2025 (64-bit)", "windows2025"), ("windows9Server64Guest", "windows"),
                              ("rhel9_64Guest", "rhel9"), ("darwin22_64Guest", "linux"), ("otherLinux64Guest", "linux")):
            self.assertEqual(vmware.profile_of(told), profile)


@unittest.skipUnless(shutil.which("qemu-img"), "no qemu-img")
class HostTests(SimpleTestCase):
    """The host's script, as it is sent."""

    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.raw = self.dir / "a.raw"
        self.raw.write_bytes(bytes(2 << 20) + b"molnheim" * 4096 + bytes(6 << 20))
        self.compute = SimpleNamespace(name="h1", type=4)

    def vmdk(self, name, kind):
        subprocess.run(["qemu-img", "convert", "-O", "vmdk", "-o", f"subformat={kind}", self.raw, self.dir / name], check=True)

    def ova(self, **files):
        with tarfile.open(self.dir / "t.ova", "w") as archive:
            for name, data in files.items():
                item = tarfile.TarInfo(name.replace("_", "."))
                item.size = len(data)
                archive.addfile(item, io.BytesIO(data))

    def convert(self, source, name, **more):
        target = self.dir / "out.qcow2"
        vmware.ask(self.compute, {"do": "convert", "source": str(self.dir / source), "name": name, "target": str(target)}, 60, **more)
        same = subprocess.run(["qemu-img", "compare", self.raw, target], stdout=subprocess.DEVNULL).returncode == 0
        target.unlink()
        return same

    def upload(self, *names):
        """The files of the folder as an upload"""
        self.enterContext(patch.object(vmware_upload, "folder", lambda _upload: self.dir))
        return SimpleNamespace(files=[{"name": name, "size": (self.dir / name).stat().st_size} for name in names])

    def test_a_disk_inside_an_ova(self):
        self.vmdk("d1.vmdk", "streamOptimized")
        data = (self.dir / "d1.vmdk").read_bytes()
        self.ova(vm_ovf=OVF.encode(), d1_vmdk=data, d2_vmdk=data, vm_mf=b"SHA256")
        found = vmware.look(self.upload("t.ova"))
        self.assertEqual((found["name"], found["disks"]), ("web-01-old", [{"name": "d1.vmdk", "size": self.raw.stat().st_size}, {"name": "d2.vmdk", "size": self.raw.stat().st_size}]))
        seen = []
        self.assertTrue(self.convert("t.ova", "d2.vmdk", at_progress=seen.append))

    def test_what_is_sent_to_the_host(self):
        self.vmdk("d1.vmdk", "streamOptimized")
        folder, whole = self.dir / f"{vmware.STAGED}1", (self.dir / "a.raw").read_bytes()
        asked = {"do": "receive", "folder": str(folder), "name": "a.raw", "size": len(whole)}
        seen = []
        vmware.ask(self.compute, asked, 60, seen.append, body=self.raw)
        self.assertEqual(((folder / "a.raw").read_bytes() == whole, max(got or 0 for got in seen) <= len(whole), (folder / "a.raw").stat().st_mode & 0o777, folder.stat().st_mode & 0o777), (True, True, 0o600, 0o700))
        with self.assertRaisesRegex(OperationError, "exists"):  # never written over
            vmware.ask(self.compute, asked, 60, body=self.raw)
        for name, where in (("../x", folder), ("x", self.dir / "own")):
            with self.subTest(name), self.assertRaises(OperationError):
                vmware.ask(self.compute, {**asked, "name": name, "folder": str(where)}, 60, body=self.raw)
        vmware.ask(self.compute, {"do": "clean", "folder": str(folder)}, 60)
        self.assertFalse(folder.exists())
        with self.assertRaises(OperationError):
            vmware.ask(self.compute, {"do": "clean", "folder": str(self.dir)}, 60)
        self.assertGreater(vmware.ask(self.compute, {"do": "ready", "folder": str(self.dir)}, 60)["free"], 0)

    def test_a_copy_that_is_cancelled_ends(self):
        big = self.dir / "big"
        with big.open("wb") as file:
            file.truncate(3 << 30)

        def stop(got):
            raise Cancelled
        started = time.monotonic()
        with self.assertRaises(Cancelled):
            vmware.ask(self.compute, {"do": "receive", "folder": str(self.dir / f"{vmware.STAGED}2"), "name": "big", "size": 3 << 30}, 60, stop, body=big)
        self.assertLess(time.monotonic() - started, 20)

    def test_loose_disks(self):
        self.vmdk("flat.vmdk", "monolithicFlat")
        self.vmdk("one.vmdk", "monolithicSparse")
        for name in ("flat.vmdk", "one.vmdk"):
            files = ("flat.vmdk", "flat-flat.vmdk") if name == "flat.vmdk" else (name,)
            self.assertEqual(vmware.look(self.upload(*files))["disks"], [{"name": name, "size": self.raw.stat().st_size}])
            self.assertTrue(self.convert(name, name))

    def test_a_disk_that_leads_to_a_file_of_the_host_is_refused(self):
        secret = self.dir / "secret"
        secret.mkdir()
        (secret / "shadow").write_bytes(b"root:x" + bytes(4096))
        head = "# Disk DescriptorFile\nversion=1\nCID=fffffffe\nparentCID=ffffffff\ncreateType=\"monolithicFlat\"\n"
        for index, text in enumerate((head + f'RW 8 FLAT "{secret}/shadow" 0\n', head + 'RW 8 FLAT "secret/shadow" 0\n', head + 'RW 8 FLAT "../x" 0\n',
                                      head + "RW 8 VMFSRDM\n", head + 'parentFileNameHint="base.vmdk"\nRW 8 FLAT "a.raw" 0\n')):
            (self.dir / "evil.vmdk").write_text(text)
            with self.subTest(index), self.assertRaises(OperationError):
                self.convert("evil.vmdk", "evil.vmdk")
        self.vmdk("ok.vmdk", "monolithicSparse")
        good = bytearray((self.dir / "ok.vmdk").read_bytes())
        self.ova(vm_vmdk=(head + 'RW 8 FLAT "a.raw" 0\n').encode(), child_vmdk=bytes(good[:512]) + b'# Disk DescriptorFile\nparentFileNameHint="/etc/shadow"\n' + bytes(good[600:]),
                 empty_vmdk=bytes(good[:12]) + bytes(8) + bytes(good[20:]))
        for name in ("vm.vmdk", "child.vmdk", "empty.vmdk", "../a.raw", "none.vmdk"):
            with self.subTest(name), self.assertRaises(OperationError):
                self.convert("t.ova", name)
        self.assertFalse((self.dir / "out.qcow2").exists())

    def test_a_file_that_is_there_is_kept_and_a_stop_leaves_none(self):
        self.vmdk("one.vmdk", "monolithicSparse")
        (self.dir / "out.qcow2").write_text("mine")
        with self.assertRaises(OperationError):
            self.convert("one.vmdk", "one.vmdk")
        self.assertEqual((self.dir / "out.qcow2").read_text(), "mine")
        (self.dir / "out.qcow2").unlink()

        def stop(_percent):
            raise Cancelled
        with self.assertRaises(Cancelled):
            self.convert("one.vmdk", "one.vmdk", at_progress=stop)

    def test_a_host_that_answers_nothing(self):
        for script, words in (("import sys; sys.stderr.write('sudo: a password is required'); sys.exit(1)", "root"), ("import sys; sys.exit(255)", "over SSH")):
            with patch.object(vmware, "_command", return_value=[sys.executable, "-c", script]), self.assertRaisesRegex(OperationError, words):
                vmware.ask(self.compute, {}, 5)


class UploadTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("vw", "vw@example.com", "pw")
        self.client.force_login(self.user)
        self.enterContext(self.settings(MOLNHEIM_UPLOADS=self.enterContext(tempfile.TemporaryDirectory())))

    def begin(self, **files):
        return self.client.post(reverse("instances:vmware_begin"), json.dumps({"files": [{"name": name.replace("_", "."), "size": size} for name, size in files.items()]}),
                                content_type="application/json")

    def part(self, answer, number, at, data):
        return self.client.post(f"{answer['to']}{number}/?at={at}", data, content_type="application/octet-stream")

    def test_a_file_comes_in_parts_and_goes_on_where_it_was(self):
        answer = self.begin(web_ovf=4, d1_vmdk=6).json()
        self.assertEqual(self.part(answer, 1, 0, b"abc").json(), {"got": 3})
        self.assertEqual((self.part(answer, 1, 0, b"abc").status_code, self.part(answer, 1, 0, b"abc").json()), (409, {"got": 3}))
        again = self.begin(web_ovf=4, d1_vmdk=6).json()  # the same files, chosen again
        self.assertEqual((again["upload"], [file["got"] for file in again["files"]]), (answer["upload"], [0, 3]))
        self.assertEqual(self.part(answer, 1, 3, b"defg").status_code, 400)  # more than it has
        upload = VMwareUpload.objects.get()
        self.assertFalse(vmware_upload.complete(upload))
        self.part(answer, 0, 0, b"ovf!"), self.part(answer, 1, 3, b"def")
        self.assertTrue(vmware_upload.complete(upload))
        self.assertEqual((vmware_upload.folder(upload) / "d1.vmdk").read_bytes(), b"abcdef")
        page = self.client.get(reverse("instances:import_vm"))
        self.assertEqual([(row["name"], row["ready"]) for row in page.context["waiting"]], [("web.ovf", True)])
        self.assertEqual(self.part(answer, 5, 0, b"x").status_code, 404)
        self.client.post(reverse("instances:vmware_remove", args=[upload.key]))
        self.assertEqual((VMwareUpload.objects.count(), list(vmware_upload.root().iterdir())), (0, []))

    def test_what_is_no_export(self):
        for files in ({}, {"a_ova": 5, "b_ova": 5}, {"a_ovf": 5}, {"a_iso": 5}, {"a_vmdk": 0}, {"a_vmdk": 5, "b_vmdk": 5}, {"../a_vmdk": 5}, {"_vmdk": 5}):
            with self.subTest(files):
                answer = self.begin(**files)
                self.assertEqual((answer.status_code, bool(answer.json()["error"])), (400, True))
        self.assertEqual(self.begin(**{"db_vmdk": 5, "db-flat_vmdk": 5}).status_code, 200)

    def test_no_room(self):
        with patch.object(vmware_upload.shutil, "disk_usage", return_value=SimpleNamespace(free=vmware_upload.LEFT + 10)):
            self.assertEqual(self.begin(a_ova=11).status_code, 400)
            self.assertEqual(self.begin(a_ova=8).status_code, 200)
            self.assertEqual(self.begin(b_ova=8).status_code, 400)  # with what still comes of the first

    def test_old_ones_go_but_not_one_that_a_job_works_on(self):
        for name in ("a_ova", "b_ova"):
            self.part(self.begin(**{name: 3}).json(), 0, 0, b"abc")
        used, old = VMwareUpload.objects.order_by("pk")
        VMwareUpload.objects.update(touched=timezone.now() - vmware_upload.KEPT * 2)
        Claim.objects.create(resource=vmware_upload.claim_key(used.key), mode=Claim.EXCLUSIVE)
        vmware_upload.tidy()
        self.assertEqual(list(VMwareUpload.objects.all()), [used])
        self.assertFalse(vmware_upload.folder(old).exists())
        self.client.post(reverse("instances:vmware_remove", args=[used.key]))
        self.assertTrue(vmware_upload.folder(used).exists())

    def test_others_have_no_part_in_it(self):
        answer = self.begin(a_ova=3).json()
        self.client.force_login(get_user_model().objects.create_superuser("other", "o@example.com", "pw"))
        self.assertEqual(self.part(answer, 0, 0, b"abc").status_code, 404)
        self.client.force_login(get_user_model().objects.create_user("plain", password="pw"))
        self.assertEqual(self.begin(a_ova=3).status_code, 403)


class JobTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("vw", "vw@example.com", "pw")
        self.client.force_login(self.user)
        self.compute = Compute.objects.create(name="h1", hostname="192.0.2.7", login="root", type=2)
        self.pool = MagicMock()
        self.pool.info.return_value = [2, 10, 5, 5]
        self.files = ["web.ova", "db.vmdk", "db-flat.vmdk", "x.qcow2"]
        self.pool.listVolumes.side_effect = lambda: list(self.files)
        self.conn = self.enterContext(patch.object(vmware, "wvmCreate")).return_value
        self.conn.file_pools.return_value = {"vms": (self.pool, "/srv/vms")}
        self.conn.wvm.lookupByUUIDString.side_effect = error = libvirtError("none")
        error.err = (VIR_ERR_NO_DOMAIN,)
        self.enterContext(self.settings(MOLNHEIM_UPLOADS=self.enterContext(tempfile.TemporaryDirectory())))
        self.uploaded = VMwareUpload.objects.create(user=self.user, files=[{"name": "web.ova", "size": 6}])
        vmware_upload.folder(self.uploaded).mkdir()
        (vmware_upload.folder(self.uploaded) / "web.ova").write_bytes(b"export")
        self.raw = {"compute": self.compute.pk, "name": "web", "upload": str(self.uploaded.key), "source": "web.ova", "source_disks": ["a.vmdk", "b.vmdk"], "import_pool": "vms",
                    "devices": [["disk", "sata"]], "networks": "default", "machine": "q35", "arch": "x86_64"}

    def op(self, params):
        op = SimpleNamespace(params=params, intent={"uuid": "u", "total": 200}, cancel_requested=False)
        op.refresh_from_db = lambda fields: None
        return op

    def test_a_second_import_to_the_host_waits_for_the_first(self):
        other = VMwareUpload.objects.create(user=self.user, files=self.uploaded.files)
        vmware_upload.folder(other).mkdir()
        (vmware_upload.folder(other) / "web.ova").write_bytes(b"export")
        with patch.object(CreateInstance, "validate"):
            jobs = [vmware.jobs.submit("instance.import", self.user, {**raw, "memory": "1024", "vcpu": "1"}, f"key-import-{raw['name']}")
                    for raw in (self.raw, {**self.raw, "name": "db", "upload": str(other.key)})]
        self.assertEqual([job.intent.get("waits") is not None for job in jobs], [False, True])
        self.assertEqual(vmware.claims.waited_for(jobs[1]), jobs[0])

    def test_the_disks_become_the_volumes_the_vm_is_made_of(self):
        params = vmware.ImportVMware().normalize(self.raw)
        self.assertEqual((params["images"], params["devices"]), ("vms/web.qcow2,vms/web-disk2.qcow2", [["disk", "sata"]] * 2))
        op, asked = self.op(params), []

        def answer(_host, data, _limit, tell=None, body=None):
            asked.append(data)
            if tell:
                tell(5)
            return {"free": 100}
        with patch.object(vmware, "ask", side_effect=answer), \
                patch.object(CreateInstance, "run", side_effect=lambda op, ctx: {"images": op.params["images"], "copied": op.params["import_pool"]}):
            self.assertEqual(vmware.ImportVMware().run(op, MagicMock()), {"images": params["images"], "copied": ""})
        staged = f"/srv/vms/{vmware.STAGED}u"
        self.assertEqual([data["do"] for data in asked], ["ready", "receive", "convert", "convert", "clean"])
        self.assertEqual((asked[1]["folder"], asked[1]["name"], asked[1]["size"]), (staged, "web.ova", 6))
        self.assertEqual([(data["source"], data["name"], data["target"]) for data in asked[2:4]],
                         [(f"{staged}/web.ova", "a.vmdk", "/srv/vms/web.qcow2"), (f"{staged}/web.ova", "b.vmdk", "/srv/vms/web-disk2.qcow2")])
        self.assertFalse(VMwareUpload.objects.exists() or vmware_upload.folder(self.uploaded).exists())
        self.assertIs(op.params, params)

    def test_what_a_failure_wrote_is_deleted(self):
        params = vmware.ImportVMware().normalize(self.raw)

        def convert(_host, data, _limit, _tell=None, body=None):
            if data["do"] == "convert":
                self.files.append(data["target"].rpartition("/")[2])
            done.append(data["do"])
            return {"free": 100}
        done = []
        with patch.object(vmware, "ask", side_effect=convert), patch.object(CreateInstance, "run", side_effect=OperationError("no")), self.assertRaises(OperationError):
            vmware.ImportVMware().run(self.op(params), MagicMock())
        self.assertEqual(done[-1], "clean")
        self.assertTrue(vmware_upload.complete(self.uploaded))  # to try again
        self.assertEqual({call.args[0] for call in self.pool.storageVolLookupByName.call_args_list}, {"web.qcow2", "web-disk2.qcow2"})
        self.pool.storageVolLookupByName.reset_mock()
        op = self.op(params)
        op.cancel_requested = True
        with patch.object(vmware, "ask", side_effect=convert), self.assertRaises(Cancelled):
            vmware.ImportVMware().run(op, MagicMock())
        with patch.object(vmware, "ask", return_value={"free": 5}), self.assertRaisesRegex(OperationError, "room"):
            vmware.ImportVMware().run(self.op(params), MagicMock())
        self.pool.storageVolLookupByName.assert_not_called()

    @unittest.skipUnless(shutil.which("qemu-img"), "no qemu-img")
    def test_from_the_upload_to_the_disk_with_the_hosts_own_tools(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "a.raw").write_bytes(b"molnheim" * 65536 + bytes(3 << 20))
        subprocess.run(["qemu-img", "convert", "-O", "vmdk", "-o", "subformat=streamOptimized", folder / "a.raw", folder / "d1.vmdk"], check=True)
        kept = vmware_upload.folder(self.uploaded)
        with tarfile.open(kept / "web.ova", "w") as archive:
            text = OVF.replace("vmdisk2", "vmdisk1").replace("d2.vmdk", "d1.vmdk").encode()
            item = tarfile.TarInfo("vm.ovf")
            item.size = len(text)
            archive.addfile(item, io.BytesIO(text))
            archive.add(folder / "d1.vmdk", "d1.vmdk")
        VMwareUpload.objects.update(files=[{"name": "web.ova", "size": (kept / "web.ova").stat().st_size}])
        self.uploaded.refresh_from_db()
        Compute.objects.update(type=4)
        self.conn.file_pools.return_value = {"vms": (self.pool, str(folder))}
        found = vmware.look(self.uploaded)
        params = vmware.ImportVMware().normalize({**self.raw, "source_disks": [disk["name"] for disk in found["disks"]], "source_sizes": [disk["size"] for disk in found["disks"]]})
        ctx = MagicMock()
        with patch.object(CreateInstance, "run", return_value={}):
            vmware.ImportVMware().run(self.op(params), ctx)
        self.assertEqual(subprocess.run(["qemu-img", "compare", folder / "a.raw", folder / "web.qcow2"], stdout=subprocess.DEVNULL).returncode, 0)
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["a.raw", "d1.vmdk", "web.qcow2"])  # what was sent is gone
        self.assertEqual([call.args[0] for call in ctx.set_phase.call_args_list], ["Copying the export to the host", "Converting the disks", "Creating the VM"])
        self.assertFalse(kept.exists())

    def test_the_upload_comes_first_and_the_host_next(self):
        page = self.client.get(reverse("instances:import_vm"), {"cluster": "Main"}).content.decode()
        self.assertIn(f"new=1&amp;vmware={vmware.NOBODY}&amp;cluster=Main", page)
        page = self.client.get(reverse("instances:import_vm"), {"host": self.compute.pk}).content.decode()
        self.assertIn(reverse("instances:import_vm_on", args=[vmware.NOBODY, self.compute.pk]), page)
        with patch.object(Compute, "status", property(lambda _host: True)), patch.object(Compute, "ram_usage", 5):
            page = self.client.get(reverse("instances:index"), {"new": 1, "vmware": self.uploaded.key}).content.decode()
        self.assertIn(reverse("instances:import_vm_on", args=[self.uploaded.key, self.compute.pk]), page)
        self.assertRedirects(self.client.get(reverse("instances:index"), {"new": 1, "vmware": "x"}), reverse("instances:import_vm"))

    def test_the_page(self):
        url = reverse("instances:import_vm_on", args=[self.uploaded.key, self.compute.pk])
        self.conn.get_firmwares.return_value = ["BIOS", "UEFI"]
        self.conn.get_networks.return_value = ["lan", "dmz"]
        self.conn.get_machine_types.return_value = ["q35"]
        self.conn.get_network_models.return_value = ["virtio", "e1000e"]
        self.conn.get_disk_bus_types.return_value = ["sata", "virtio"]
        self.conn.get_video_models.return_value = ["vga"]
        with patch.object(vmware, "ask", return_value={"free": 100}), patch.object(vmware_upload, "look", return_value={"ovf": OVF, "disks": [{"name": "d2.vmdk", "size": 5}, {"name": "d1.vmdk", "size": 7}]}), \
                patch("instances.own_vm.cpu_choices", return_value={"host-model": ""}):
            page = self.client.get(url)
            form = page.context["form"]
            self.assertEqual((form["name"].value(), form["firmware"].value(), form["guest_profile"].value()), ("web-01-old", "UEFI", "sles15"))
            self.assertContains(page, "VM Network in VMware")
            with patch.object(vmware.jobs, "submit") as submit, patch.object(vmware.jobs, "remember_job"):
                submit.return_value.pk = "7e4d0420-1c84-4817-a230-e73ea98b675e"
                self.client.post(url, {"name": "web", "guest_profile": "sles15", "vcpu": 4, "memory": 6144, "firmware": "UEFI",
                                       "storage": "vms", "drivers": "safe", "network0": "dmz", "submission_key": "key-import01", "vm_group": "Web"})
        kind, _user, raw, _key = submit.call_args.args
        self.assertEqual(kind, "instance.import")
        self.assertEqual({key: raw[key] for key in ("source_disks", "devices", "net_model", "networks", "memory", "firmware", "listener_addr", "import_pool")},
                         {"source_disks": ["d1.vmdk", "d2.vmdk"], "devices": [["disk", "sata"]], "net_model": "e1000e", "networks": "dmz", "memory": 6144,
                          "firmware": "UEFI", "listener_addr": "127.0.0.1", "import_pool": "vms"})
        json.dumps(vmware.ImportVMware().normalize(raw))
        self.assertEqual(_new_disks(vmware.ImportVMware().normalize(raw)), {"vms": {"web": 7, "web-disk2": 5}})
        self.assertEqual((raw["vm_group"], raw["cluster_id"]), ("Web", Cluster.default().pk))
        (vmware_upload.folder(self.uploaded) / "web.ova").write_bytes(b"exp")  # not whole
        self.assertRedirects(self.client.get(url), reverse("instances:import_vm"))
        with self.assertRaises(OperationError):
            vmware.ImportVMware().validate(self.user, vmware.ImportVMware().normalize(self.raw))
        self.client.force_login(get_user_model().objects.create_user("plain"))
        self.assertNotEqual(self.client.get(url).status_code, 200)
