"""The network pages: a card per network with its mode, device and
addresses (none of its own for a bridge); a network's page with an address
card per <ip>, its fixed addresses in one table, the VMs on it, bandwidth
limits only where libvirt sets them; a refused new network
is shown again with what was entered and why; the hosts of a cluster side by side. Runs on a private libvirt test driver."""

import tempfile
from unittest.mock import patch

import libvirt
from computes import compare
from computes.models import Cluster, Compute
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from instances.models import Instance
from logs.models import Logs
from lxml import html
from networks import cluster as side_by_side
from operations.utils import words
from vrtManager.tests.driver import without_inactive_flag
from vrtManager.tests.fakes import NAT_NETWORK_NODE


class NetworkPageTests(TestCase):
    def setUp(self):
        node = tempfile.NamedTemporaryFile("w", suffix=".xml")
        self.addCleanup(node.close)
        node.write(NAT_NETWORK_NODE)
        node.flush()
        self.conn = libvirt.open(f"test://{node.name}")
        self.addCleanup(self.conn.close)
        patcher = patch("vrtManager.connection.connection_manager.get_connection", return_value=self.conn)
        patcher.start()
        self.addCleanup(patcher.stop)
        without_inactive_flag(self)
        self.compute = Compute.objects.create(name="np", hostname="localhost", login="", type=4)
        self.client.force_login(get_user_model().objects.create_superuser("np", "np@example.com", "pw"))

    def page(self, response):
        self.assertEqual(response.status_code, 200)
        return html.fromstring(response.content)

    def text(self, element):
        return " ".join(" ".join(element.itertext()).split())

    def test_the_list_tells_each_network_mode_and_addresses(self):
        page = self.page(self.client.get(reverse("networks", args=[self.compute.id])))
        rows = {row.xpath("string(td[1]/a)"): self.text(row) for row in page.xpath("//table[contains(@class,'object-list')]/tbody/tr")}
        self.assertIn("NAT virbr9 192.0.2.0/24 DHCP 192.0.2.10 – 192.0.2.20 "
                      "2001:db8:1::/64 DHCP: fixed addresses only", rows["lab"])
        self.assertIn("Bridge br0 from the outside network", rows["lan"])
        self.assertIn("Macvtap eth0 from the outside network", rows["direct"])

    def test_an_action_of_the_list_comes_back_to_it(self):
        there, back = (reverse(name, args=args) for name, args in (("network", [self.compute.id, "lab"]), ("networks", [self.compute.id])))
        with patch("vrtManager.network.wvmNetwork.set_autostart"):
            self.assertRedirects(self.client.post(there, {"set_autostart": "", "from_list": "1"}), back, fetch_redirect_response=False)
            self.assertRedirects(self.client.post(there, {"set_autostart": ""}), there, fetch_redirect_response=False)
        with patch("vrtManager.network.wvmNetwork.stop", side_effect=libvirt.libvirtError("in use")):
            self.assertRedirects(self.client.post(there, {"stop": "", "from_list": "1"}), back, fetch_redirect_response=False)

    def test_a_network_page(self):
        vm = Instance.objects.create(compute=self.compute, name="web", uuid=self.conn.lookupByName("web").UUIDString())
        page = self.page(self.client.get(reverse("network", args=[self.compute.id, "lab"])))
        # an address card per <ip>, the fixed addresses of both in one table
        self.assertEqual(len(page.xpath("//button[@data-bs-target='#DhcpRange']")), 1)
        rows = [self.text(row) for row in page.xpath("//tbody[@class='searchable']/tr")]
        self.assertEqual([row.split(" Edit")[0] for row in rows], ["192.0.2.31 52:54:00:00:00:31 web", "2001:db8:1::31 0:1:0:1 –"])
        self.assertEqual(page.xpath("//tbody/tr/td//input[@name='ip_index']/@value"), ["0", "1"])
        # the VMs on it, linked
        self.assertEqual(page.xpath(f"//a[@href='{reverse('instances:instance', args=[vm.id])}']/text()[normalize-space()]"), ["web"])
        self.assertTrue(page.xpath("//div[@id='QosLimit']"))

    def test_a_bridge_or_macvtap_network_has_no_addresses_of_libvirt(self):
        for name, qos in (("lan", True), ("direct", False)):  # libvirt limits a host bridge, not macvtap
            with self.subTest(name=name):
                page = self.page(self.client.get(reverse("network", args=[self.compute.id, name])))
                self.assertIn("take their addresses from the outside network", self.text(page))
                self.assertFalse(page.xpath("//div[@id='FixedAddress']"))
                self.assertEqual(bool(page.xpath("//div[@id='QosLimit']")), qos)

    def test_a_vm_undefined_meanwhile_is_left_out(self):
        error = libvirt.libvirtError("Domain not found")
        error.get_error_code = lambda: libvirt.VIR_ERR_NO_DOMAIN
        with patch.object(libvirt.virDomain, "isActive", side_effect=error):
            page = self.page(self.client.get(reverse("network", args=[self.compute.id, "lab"])))
        self.assertIn("No VM is defined on this network.", self.text(page))

    def test_an_action_does_not_read_the_page(self):
        # every action redirects: the VMs on the network are not scanned for it
        with patch("vrtManager.network.wvmNetwork.get_vms") as get_vms:
            response = self.client.post(reverse("network", args=[self.compute.id, "lab"]), {"set_autostart": ""})
        self.assertEqual(response.status_code, 302)
        get_vms.assert_not_called()

    def test_a_refused_network_is_told_in_its_step(self):
        page = self.page(self.client.post(reverse("network_new", args=[self.compute.id]), {
            "create": "", "name": "lab2", "forward": "route", "subnet": "192.0.2.0/25", "hosts": [self.compute.pk]}))
        self.assertEqual(page.xpath("//input[@name='forward'][@checked]/@value"), ["route"])
        self.assertEqual(page.get_element_by_id("net_subnet").get("aria-invalid"), "true")
        self.assertIn("is-invalid", page.get_element_by_id("net_subnet").get("class"))  # the step that opens (vm_wizard.js)
        self.assertIn("Network lab has 192.0.2.0/24", page.get_element_by_id("net_subnet_error").text_content())


OVS = "<network><name>vlan{0}</name><forward mode='bridge'/><bridge name='ovs0'/><vlan><tag id='{0}'/></vlan><virtualport type='openvswitch'/></network>"


class ClusterTests(TestCase):
    """Two hosts of a cluster: a has VLANs 100 and 110, b the first one with another tag."""

    def setUp(self):
        self.conns = {}
        for name, networks in (("a", OVS.format(100) + OVS.format(110)), ("b", OVS.format(100).replace("tag id='100'", "tag id='101'"))):
            node = tempfile.NamedTemporaryFile("w", suffix=".xml")
            self.addCleanup(node.close)
            node.write(f"<node><cpu><mhz>1</mhz><model>x86_64</model><active>1</active><nodes>1</nodes><sockets>1</sockets><cores>1</cores><threads>1</threads></cpu><memory>1</memory>{networks}</node>")
            node.flush()
            self.conns[name] = libvirt.open(f"test://{node.name}")
            self.addCleanup(self.conns[name].close)
        patcher = patch("vrtManager.connection.connection_manager.get_connection", side_effect=lambda host, *_args: self.conns[host])
        patcher.start()
        self.addCleanup(patcher.stop)
        without_inactive_flag(self)
        self.a, self.b = (Compute.objects.create(name=name, hostname=name, login="", type=4, customer="C", datacenter="S", cluster="lab") for name in "ab")
        self.cluster = Cluster.objects.get_or_create(customer="C", datacenter="S", name="lab")[0]
        self.scope = reverse("cluster_networks") + "?customer=C&site=S&cluster=lab"
        self.client.force_login(get_user_model().objects.create_superuser("nc", "nc@example.com", "pw"))

    def names(self, host):
        return sorted(self.conns[host].listNetworks())

    def test_vlans_are_added_on_every_host_as_those_that_are_there(self):
        page = html.fromstring(self.client.get(reverse("network_new", args=[self.a.pk]) + "?vlans").content)
        form = page.get_element_by_id("network-form")
        self.assertEqual((form.get("data-start"), form.fields["name"], form.fields["forward"], form.fields["bridge_name"]), ("1", "vlan", "bridge", "ovs0"))
        self.assertEqual(page.xpath("//input[@name='hosts'][@checked]/@value"), [str(self.a.pk), str(self.b.pk)])
        self.assertIn("ovs0 has already: 100, 110", page.text_content())
        sent = {"name": "vlan", "forward": "bridge", "bridge_name": "ovs0", "openvswitch": "true", "vlans": "110, 120-121", "hosts": [self.a.pk, self.b.pk]}
        self.assertRedirects(self.client.post(reverse("network_new", args=[self.a.pk]), sent), self.scope, fetch_redirect_response=False)
        self.assertEqual((self.names("a"), self.names("b")), (["vlan100", "vlan110", "vlan120", "vlan121"],) * 2)
        self.assertIn("<tag id='121'/>", self.conns["b"].networkLookupByName("vlan121").XMLDesc(0))
        self.assertIn("<virtualport type='openvswitch'/>", self.conns["b"].networkLookupByName("vlan121").XMLDesc(0))
        self.assertEqual(sorted(Logs.objects.filter(message="Network vlan120: add").values_list("host", flat=True)), ["a", "b"])
        again = self.client.post(reverse("network_new", args=[self.a.pk]), sent)
        self.assertContains(again, "The chosen hosts have these networks already")
        self.assertContains(self.client.post(reverse("network_new", args=[self.a.pk]), {**sent, "vlans": "130", "hosts": []}), "Choose at least one host.")

    def test_what_differs_is_told_and_put_right(self):
        page = self.client.get(self.scope)
        self.assertContains(page, "The hosts of this cluster differ in: vlan100, vlan110.")
        self.assertRedirects(self.client.post(self.scope, {"copy": "vlan110"}), self.scope, fetch_redirect_response=False)
        self.assertEqual(self.names("b"), ["vlan100", "vlan110"])
        self.assertContains(self.client.get(self.scope), "The hosts of this cluster differ in: vlan100.")
        self.assertEqual(self.client.post(self.scope, {"copy": "nothing"}).status_code, 404)

    def test_health_and_the_hosts_page_tell_it(self):
        with patch.object(Compute, "status", True), patch("computes.compare.inspect_cluster", return_value=iter(())):
            compare.look(self.cluster, [self.a, self.b])
        self.assertEqual([row["host"] for row in compare.unlike()], [self.b])
        for url in (reverse("networks", args=[self.b.pk]), reverse("attention")):
            text = " ".join(html.fromstring(self.client.get(url).content).text_content().split())
            self.assertIn("network vlan100 with another VLAN", text)
            self.assertIn("no network vlan110", text)
        self.assertNotContains(self.client.get(reverse("networks", args=[self.a.pk])), "set up differently")

    def test_a_host_of_its_own_is_not_the_others_fault(self):
        net = {"status": True, "mode": "nat", "profile": {"mode": "nat", "device": "virbr1", "mtu": ""}}
        nets = {"x": {"lan": net}, "y": {"lan": {**net, "profile": {**net["profile"], "device": "virbr7"}}}, "z": {"lan": {**net, "status": False}, "own": net}}
        told = side_by_side.unlike(nets)
        self.assertEqual({host: [words(one) for one in what] for host, what in told.items()},
                         {"z": ["network lan not active", "network own that most of the other hosts lack"]})
        self.assertEqual({host: [words(one) for one in what] for host, what in compare._versions({"x": {"libvirt": "10.1.0"}, "y": {"libvirt": "10.1.0"}, "z": {"libvirt": "11.0.0"}}).items()},
                         {"z": ["libvirt 11.0.0, where most have 10.1.0"]})
