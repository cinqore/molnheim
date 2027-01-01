from datetime import timedelta
from unittest.mock import patch

from computes.models import Compute
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from instances.models import Instance
from vmbackups.models import Backup, BackupPolicy, BackupTarget
from vmbackups.views import protection, uncovered


class CoverageTests(TestCase):
    def setUp(self):
        host = Compute.objects.create(name="h", hostname="192.0.2.1", login="root", type=2)
        self.target = BackupTarget.objects.create(name="nas")
        self.policy = BackupPolicy.objects.create(name="Nightly", target=self.target, time="02:00", keep=3)
        vms = [Instance.objects.create(compute=host, name=name, uuid=f"00000000-0000-0000-0000-00000000000{n}") for n, name in enumerate(
            ("covered", "late", "never", "by-hand", "none", "template"))]
        Instance.objects.filter(name="template").update(is_template=True)
        self.policy.instances.set(vms[:3])
        self.policy.refresh_from_db()
        now = timezone.now()
        for vm, age in ((vms[0], 0), (vms[1], 5), (vms[3], 9)):
            backup = Backup.objects.create(target=self.target, vm_uuid=vm.uuid, vm_name=vm.name, instance=vm, compute_name="h", state=Backup.READY)
            Backup.objects.filter(pk=backup.pk).update(created_at=now - timedelta(days=age))

    def test_the_uncovered_are_those_that_protection_tells_of(self):
        self.assertEqual(self.policy.vms().count(), 3)
        with patch("vmbackups.schedule.last_closed", return_value=timezone.now() - timedelta(days=1)):
            whole = protection(schedules=[(self.policy, vm) for vm in self.policy.vms()])["coverage"]
            told = uncovered()
        self.assertEqual([row.vm.name for row in told], ["never", "none", "late"])
        self.assertEqual(told, [row for row in whole if not row.point or row.overdue])

    def test_the_page_lists_every_vm(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@example.com", "pw"))
        response = self.client.get(reverse("vmbackups:index"))
        self.assertEqual({row.vm.name for row in response.context["coverage"]}, {"covered", "late", "never", "by-hand", "none"})
        self.assertEqual(response.context["unscheduled"], 2)
