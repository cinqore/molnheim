from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from molnheim.build_info import VERSION

from appsettings import release
from appsettings.models import AppSettings, Release
from appsettings.settings import app_settings


class NumbersTests(SimpleTestCase):
    def test_versions_are_compared_as_numbers(self):
        self.assertGreater(release.numbers("0.10"), release.numbers("0.9"))
        for text in ("", "latest", "1.0-beta", "1..2", "<b>1</b>"):
            self.assertIsNone(release.numbers(text), text)


@patch("appsettings.release.post", return_value=b'{"tag_name": "v99.1"}')
class ReleaseTests(TestCase):
    def switch(self, on):
        AppSettings.objects.filter(key="RELEASE_CHECK").update(value=str(on))
        app_settings.RELEASE_CHECK = str(on)
        self.addCleanup(setattr, app_settings, "RELEASE_CHECK", "False")

    def test_nothing_is_asked_unless_switched_on(self, post):
        self.assertEqual(AppSettings.objects.get(key="RELEASE_CHECK").value, "False")
        release.run()
        post.assert_not_called()

    def test_a_new_version_is_told_once(self, post):
        self.switch(True)
        with patch("appsettings.release.alerts.alert") as alert:
            release.run()
            release.run()  # not again the same day
            post.assert_called_once()
            self.assertTrue(post.call_args.args[0].startswith("https://api.github.com/repos/"))
            Release.objects.update(asked=None)
            release.run()  # the same version is no news
        alert.assert_called_once()
        self.assertEqual(alert.call_args.kwargs["event"], "panel.release")
        self.client.force_login(get_user_model().objects.create_superuser("boss"))
        self.assertContains(self.client.get("/"), "Molnheim 99.1 is out.")
        self.client.force_login(get_user_model().objects.create_user("eva"))
        self.assertNotContains(self.client.get("/"), "99.1")
        self.switch(False)
        self.assertIsNone(release.newer())

    def test_this_version_or_none_is_no_news(self, post):
        self.switch(True)
        with patch("appsettings.release.alerts.alert") as alert:
            for answer in (f'{{"tag_name": "{VERSION}"}}'.encode(), b'{"tag_name": "nightly"}', b"[]", b"no json"):
                post.return_value = answer
                Release.objects.update(asked=None)
                release.run()
                self.assertIsNone(release.newer())
            post.side_effect = OSError("HTTP 404")  # nothing released yet
            Release.objects.update(asked=None)
            release.run()
        alert.assert_not_called()
