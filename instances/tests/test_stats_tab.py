"""The Usage tab: the same graphs live and over the past; and the VM's log rows for superusers only."""

from types import SimpleNamespace

from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase
from lxml import html

UUID = "abcdabcd-0000-0000-0000-000000000000"


def tab(status=1, superuser=True, logs=False, busy=False):
    request = RequestFactory().get("/")
    request.user = SimpleNamespace(is_superuser=superuser)
    instance = SimpleNamespace(
        id=1, uuid=UUID, status=status,
        networks=[{"mac": "52:54:00:00:00:01"}], disks=[{"dev": "vda"}, {"dev": "vdb"}],
    )
    return html.fromstring(render_to_string("instances/logs_tab.html" if logs else "instances/stats_tab.html", {"instance": instance, "busy": busy}, request))


class StatsTabTests(SimpleTestCase):
    def test_the_graphs_are_live_unless_a_job_holds_the_vm(self):
        doc = tab()
        self.assertEqual(doc.xpath("//canvas/@data-usage-metric"), ["cpu", "memory", "disk", "network", "requests", "wait", "delay", "space"])
        self.assertEqual(doc.xpath("//button[@data-hours]/@data-hours"), ["live", "24", "168", "720", "8760"])
        self.assertEqual(doc.xpath("//button[@aria-pressed='true']/@data-hours"), ["live"])
        self.assertTrue(doc.xpath("//*[@id='graphics']/@data-live"))
        doc = tab(busy=True)
        self.assertEqual((doc.xpath("//*[@id='graphics']/@data-live"), doc.xpath("//button[@aria-pressed='true']/@data-hours")), ([], ["24"]))

    def test_the_logs_link_to_all_of_the_vm_s_rows(self):
        self.assertEqual(tab(logs=True).xpath("//a[text()=\"All of this VM's logs\"]/@href"), [f"/admin/logs/?q={UUID}"])

    def test_a_vm_that_is_not_running_says_nothing_is_measured(self):
        for status, measured in ((1, True), (3, False), (5, False)):
            with self.subTest(status=status):
                text = tab(status=status).text_content()
                self.assertEqual("read anew every 5 seconds" in text, measured)
                self.assertEqual("nothing is measured" in text, not measured)
