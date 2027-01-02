"""New VMs that register with Uyuni at their first start (patches.registration)."""
import os
import subprocess
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from computes.models import Cluster, Compute
from instances.models import Instance
from operations.utils import words
from patches import reader, registration
from patches.models import PatchServer, PatchState, Registration
from vrtManager.util import OperationError

from .fake import FakeManager


class RegistrationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fake = FakeManager()
        cls.addClassCleanup(cls.fake.close)

    def setUp(self):
        self.host = Compute.objects.create(name="srv1", hostname="192.0.2.1", login="u", type=2)
        self.vm = Instance.objects.create(compute=self.host, name="web", uuid="11111111-0000-4000-8000-000000000001")
        self.fake.keys = [{"key": "1-sles15", "description": "SLES 15", "disabled": False}, {"key": "1-old", "description": "", "disabled": True}, {"key": "1-$(x)", "description": ""}]
        self.fake.pending, self.fake.no_admin, self.fake.asked = [], False, []
        self.server = PatchServer.objects.create(name="uyuni", url=self.fake.url, username="api", password="secret", ca=self.fake.ca, registers=True, accepts=True)
        reader.test(self.server)
        registration.expect(self.vm, self.server, "Web")
        self.client.force_login(User.objects.create_superuser("boss"))

    def test_the_keys_that_a_host_is_offered(self):
        self.assertEqual(registration.choices(self.host), [(self.server, [(f"{self.server.pk}:1-sles15", "1-sles15 · SLES 15")])])
        self.assertEqual(registration.chosen(self.host, f"{self.server.pk}:1-sles15"), (self.server, "1-sles15"))
        for wrong in (f"{self.server.pk}:1-old", "99:1-sles15", "x", ""):
            with self.subTest(wrong=wrong), self.assertRaises(OperationError):
                registration.chosen(self.host, wrong)
        cluster = Cluster.objects.create(name="Lab", customer="Other", datacenter="A")
        PatchServer.objects.update(everything=False)
        self.server.clusters.add(cluster)
        self.assertEqual(registration.choices(self.host), [])

    def test_only_the_key_of_the_new_vm_is_accepted(self):
        for pending, left in ((["db.example.com", "web2.example.com"], 2), (["web.example.com", "web"], 2), (["web.example.com", "db"], 1)):
            self.fake.pending = list(pending)
            registration.follow()
            self.assertEqual(len(self.fake.pending), left, pending)
        self.assertIsNotNone(Registration.objects.get().accepted_at)
        self.fake.pending = ["web.example.com"]  # another that comes with the name later
        registration.follow()
        self.assertEqual(self.fake.pending, ["web.example.com"])
        Registration.objects.update(accepted_at=timezone.now() - timedelta(minutes=6))
        registration.follow()
        self.assertEqual((Registration.objects.count(), PatchServer.objects.get().asked), (0, True))

    def test_without_leave_nothing_is_accepted(self):
        PatchServer.objects.update(accepts=False)
        self.fake.pending, self.fake.asked = ["web"], []
        registration.follow()
        self.assertEqual((self.fake.pending, self.fake.asked), (["web"], []))
        PatchServer.objects.update(accepts=True)
        self.fake.no_admin = True
        registration.follow()  # logged, and tried again
        self.assertEqual(self.fake.pending, ["web"])

    def test_one_that_never_came_is_told_of_once(self):
        Registration.objects.update(made_at=timezone.now() - timedelta(days=1, minutes=1))
        self.fake.pending = ["web"]
        with patch.object(registration, "alert") as alert:
            registration.follow()
            registration.follow()
        self.assertEqual((alert.call_count, words(alert.call_args.args[0]), self.fake.pending), (1, "web did not register", ["web"]))
        registration.expect(self.vm, self.server, "web")
        PatchState.objects.create(server=self.server, system=1, name="web", instance=self.vm)
        with patch.object(registration, "alert") as alert:
            registration.follow()
        self.assertEqual((alert.call_count, Registration.objects.count()), (0, 0))

    def test_the_script_runs_the_servers_own_with_the_key(self):
        for server, option in ((self.server, "--cacert"), (PatchServer(url=self.fake.url, unchecked=True), "-k"), (PatchServer(url=self.fake.url), None)):
            with self.subTest(option=option), tempfile.TemporaryDirectory() as folder:
                files, commands = registration.first_start(server, "1-sles15")
                self.assertEqual(commands, [[files[0]["path"]]])
                here = Path(folder)
                (here / "curl").write_text(f'#!/bin/sh\necho "$@" > {here}/asked\nwhile [ "$1" != -o ]; do shift; done\n'
                                           f'echo \'echo "$ACTIVATION_KEYS" > {here}/ran\' > "$2"\n')
                (here / "curl").chmod(0o755)
                script = files[0]["content"].replace("/var/log/", f"{here}/").replace("/usr/local/sbin/", f"{here}/").replace("/etc/", f"{here}/")
                done = subprocess.run(["sh", "-c", script], env={"PATH": f"{here}:{os.environ['PATH']}"}, capture_output=True, text=True)
                self.assertEqual((done.returncode, done.stderr, (here / "ran").read_text()), (0, "", "1-sles15\n"))
                asked = (here / "asked").read_text()
                self.assertIn(f"{self.fake.url}/pub/bootstrap/bootstrap.sh", asked)
                self.assertEqual([word for word in ("--cacert", "-k") if word in asked.split()], [option] if option else [])
                self.assertEqual(len(files), 2 if option == "--cacert" else 1)

    def test_the_form(self):
        address, data = reverse("patches:server", args=[self.server.pk]), {"name": "uyuni", "url": self.fake.url, "username": "api", "ca": self.fake.ca, "everything": "yes", "test": "1"}
        self.client.post(address, {**data, "registers": "on", "accepts": "on", "bootstrap": "bootstrap-web.sh"})
        self.assertEqual(PatchServer.objects.values_list("registers", "accepts", "bootstrap").get(), (True, True, "bootstrap-web.sh"))
        self.assertIn("bootstrap", self.client.post(address, {**data, "registers": "on", "bootstrap": "../x;y"}).context["form"].errors)
        self.client.post(address, {**data, "accepts": "on", "bootstrap": "bootstrap.sh"})
        self.assertEqual(PatchServer.objects.values_list("registers", "accepts").get(), (False, False))
