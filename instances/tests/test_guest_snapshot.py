"""Snapshots that a VM asks for itself (instances.guest_snapshot), with the command that runs in it."""
import os
import re
import subprocess
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, PropertyMock, patch

from django.contrib.auth import get_user_model
from django.test import LiveServerTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from computes.models import Compute
from instances import guest_snapshot
from instances.models import GuestToken, Instance
from operations.models import Operation

UUID = "11111111-2222-3333-4444-555555555555"


class Case:
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("gs", "gs@example.com", "pw")
        self.compute = Compute.objects.create(name="srv", hostname="192.0.2.1", login="u", type=2)
        self.vm = Instance.objects.create(compute=self.compute, name="web", uuid=UUID)
        self.token = guest_snapshot.new()
        guest_snapshot.keep(self.vm, self.user, self.token)
        self.proxy = self.enterContext(patch.object(Instance, "proxy", new_callable=PropertyMock, return_value=MagicMock())).return_value
        self.proxy.instance.snapshotListNames.return_value = []
        self.enterContext(patch.object(Instance, "guest_agent_ready", new=True))
        self.submit = self.enterContext(patch.object(guest_snapshot.jobs, "submit", side_effect=self.queued))

    def queued(self, kind, user, params, key, by=""):
        return Operation.objects.create(kind=kind, user=user, username=by, submission_key=key, params=params, state=Operation.QUEUED, resource="vm:x", resource_label="srv/web", time_limit=9)


class AskTests(Case, TestCase):
    def ask(self, name="before", token=None, machine=UUID, job=None):
        headers = {"Authorization": f"Bearer {token or self.token}", "X-Machine": machine}
        if job:
            return self.client.get(reverse("instances:guest_snapshot_state", args=[job]), headers=headers)
        return self.client.post(reverse("instances:guest_snapshot"), {"name": name}, headers=headers)

    def rested(self):
        GuestToken.objects.update(used_at=timezone.now() - timedelta(minutes=2))

    def test_the_vm_takes_one_of_itself_and_of_nothing_else(self):
        answer = self.ask()
        op = Operation.objects.get()
        self.assertEqual((answer.status_code, answer.content.decode()), (202, f"working {op.pk}\n"))
        self.assertEqual((op.kind, op.user, op.username, op.params), ("snapshot.create", self.user, "VM", {
            "instance": self.vm.pk, "name": "before", "description": "Taken by the VM itself", "external": True, "quiesce": True}))
        for state, told in ((Operation.RUNNING, f"working {op.pk}"), (Operation.SUCCEEDED, "taken before"), (Operation.FAILED, "failed The snapshot was not taken: the panel's Jobs page says why")):
            Operation.objects.update(state=state)
            self.assertEqual(self.ask(job=op.pk).content.decode(), told + "\n")
        other = Instance.objects.create(compute=self.compute, name="db", uuid=UUID.replace("1", "2"))
        foreign = self.queued("snapshot.create", self.user, {"instance": other.pk, "name": "x"}, "key-foreign", by="VM")
        self.assertEqual(self.ask(job=foreign.pk).status_code, 404)
        self.assertEqual(self.client.get(reverse("instances:guest_snapshot_state", args=[op.pk])).status_code, 404)

    def test_what_is_refused(self):
        self.assertEqual(self.ask(token="x" * 43).status_code, 401)
        self.assertEqual(self.client.post(reverse("instances:guest_snapshot"), {"name": "x"}).status_code, 401)
        for machine in ("", "x", UUID.replace("5", "6")):  # a clone has the token too
            self.assertEqual(self.ask(machine=machine).status_code, 403)
        self.submit.assert_not_called()
        self.assertEqual([self.ask().status_code, self.ask().status_code], [202, 429])
        for number in range(4):
            self.rested()
            self.assertEqual(self.ask(f"n{number}").status_code, 202)
        self.proxy.instance.snapshotListNames.return_value = ["before", "n0", "n1", "n2", "n3", "by-hand"]
        self.rested()
        self.assertEqual(self.ask("more").status_code, 409)
        self.proxy.instance.snapshotListNames.return_value = ["before", "by-hand"]
        self.rested()
        self.assertEqual(self.ask("more").status_code, 202)
        self.assertEqual(GuestToken.objects.get().names, ["before", "n0", "n1", "n2", "n3", "more"])

    def test_the_page_shows_a_token_once(self):
        page = reverse("instances:guest_token", args=[self.vm.pk])
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(page), "token=")
        made = re.search(r"token=([\w-]+)", self.client.post(page, {"make": ""}).content.decode())[1]
        self.assertNotIn(made, str(GuestToken.objects.values().get()))
        self.assertNotContains(self.client.get(page), made)
        self.client.logout()
        self.assertEqual((self.ask().status_code, self.ask(token=made).status_code), (401, 202))  # the old one is good no more
        self.client.force_login(self.user)
        self.client.post(page, {"remove": "1"})
        self.assertFalse(GuestToken.objects.exists())
        self.client.force_login(get_user_model().objects.create_user("plain"))
        self.assertEqual(self.client.get(page).status_code, 403)


class CommandTests(Case, LiveServerTestCase):
    def run_it(self, *args, token=None):
        with tempfile.TemporaryDirectory() as folder:
            here = Path(folder)
            (here / "conf").write_text(guest_snapshot.conf(self.live_server_url, token or self.token))
            (here / "cat").write_text(f'#!/bin/sh\ncase "$1" in /sys/*) echo {UUID.upper()};; *) exec /bin/cat "$@";; esac\n')
            (here / "sleep").write_text("#!/bin/sh\n")
            for name in ("cat", "sleep"):
                (here / name).chmod(0o755)
            done = subprocess.run(["sh", guest_snapshot.SCRIPT, *args], capture_output=True, text=True, timeout=60,
                                  env={"PATH": f"{here}:{os.environ['PATH']}", "MOLNHEIM_SNAPSHOT_CONF": str(here / "conf"), "NO_PROXY": "*"})
            return done.returncode, done.stdout.strip(), done.stderr.strip()

    def test_it_waits_until_the_snapshot_is_taken(self):
        def queued(*args, **more):
            op = self.queued(*args, **more)
            Operation.objects.filter(pk=op.pk).update(state=self.ends)
            return op
        self.submit.side_effect = queued
        self.ends = Operation.SUCCEEDED
        self.assertEqual(self.run_it("before"), (0, "Snapshot before is taken", ""))
        GuestToken.objects.update(used_at=None)
        self.ends = Operation.FAILED
        code, _out, why = self.run_it("again")
        self.assertEqual((code, "was not taken" in why), (1, True))
        self.assertEqual(self.run_it("x", token="y" * 40)[0], 1)
        self.assertEqual(self.client.get(reverse("instances:guest_command")).content, guest_snapshot.SCRIPT.read_bytes())
