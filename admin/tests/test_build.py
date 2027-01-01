from datetime import UTC, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class BuildTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "b@example.com", "pw"))

    def test_administration_tells_which_build_runs(self):
        with patch.multiple("molnheim.build_info", BUILT=datetime(2030, 5, 4, 3, 2, tzinfo=UTC), COMMIT="0123456789ab"):
            page = self.client.get(reverse("admin:health")).content.decode()
        self.assertIn("2030-05-04", page)
        self.assertIn('/commit/0123456789ab"', page)

    def test_a_checkout_tells_its_version_alone(self):
        with patch.multiple("molnheim.build_info", BUILT=None, COMMIT=""):
            page = self.client.get(reverse("admin:health")).content.decode()
        self.assertIn("admin-build", page)
        self.assertNotIn("/commit/", page)
