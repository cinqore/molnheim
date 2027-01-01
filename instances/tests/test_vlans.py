from unittest.mock import MagicMock, patch

from computes.models import Compute
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from instances import vlans
from instances.models import Instance, SavedConfig

MAC = "52:54:00:00:00:02"
CARD = {"mac": MAC, "seen": "", "type": "bridge", "nic": "ovs0", "vlan": "100", "switched": True}


class VlanTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.client.force_login(get_user_model().objects.create_superuser("net_admin", "n@example.com", "pw"))
        self.compute = Compute.objects.create(name="c", hostname="192.0.2.4", login="", type=4)
        self.instance = Instance.objects.create(compute=self.compute, name="vm", uuid="11111111-2222-3333-4444-555555555555")

    def post(self, data, card=CARD, live=True):
        with patch("instances.models.wvmInstance") as wvm, \
                patch("instances.vlans.read", return_value={"bridges": ["ovs0"], "networks": ["switched"], "vlans": [100]}), \
                patch("instances.vlans.wvmInterface", **{"return_value.get_type.return_value": "bridge"}):
            proxy = wvm.return_value
            proxy.get_status.return_value = 1
            proxy.get_net_devices.return_value = [card]
            proxy.switch_vlan.return_value = live
            response = self.client.post(reverse("instances:change_network", args=[self.instance.pk]),
                                        {"net-old-mac-0": MAC, "net-model-0": "virtio", "net-seen-0": card["seen"], **data})
        self.client.cookies.pop("messages", None)
        return proxy, [str(m) for m in get_messages(response.wsgi_request)]

    def test_a_running_vm_is_in_its_new_vlan_at_once(self):
        proxy, messages = self.post({"net-vlan-0": "110"})
        self.assertEqual(proxy.change_network.call_args.kwargs, {"switched": True, "tags": [110]})
        proxy.switch_vlan.assert_called_once_with(MAC)
        self.assertIn("is in its new VLAN now", messages[0])
        _proxy, messages = self.post({"net-vlan-0": "110"}, live=False)
        self.assertIn("after it is shut down", messages[0])

    def test_the_same_vlan_is_left_alone(self):
        proxy, _messages = self.post({"net-vlan-0": "100"})
        self.assertIsNone(proxy.change_network.call_args.kwargs["tags"])
        proxy.switch_vlan.assert_not_called()

    def test_a_bridge_or_network_without_a_switch_takes_none(self):
        for data, card in (({"net-source-0": "net:plain"}, CARD), ({}, {**CARD, "nic": "br0", "vlan": "", "switched": False})):
            with self.subTest(data=data):
                proxy, messages = self.post({"net-vlan-0": "110", **data}, card)
                proxy.change_network.assert_not_called()
                self.assertIn("not on an Open vSwitch bridge", messages[0])
        proxy, _messages = self.post({"net-vlan-0": "110-112", "net-source-0": "net:switched"})
        self.assertEqual(proxy.change_network.call_args.kwargs, {"switched": True, "tags": [110, 111, 112]})

    def test_what_is_no_vlan_is_refused(self):
        for text in ("0", "4095", "abc"):
            with self.subTest(text=text):
                proxy, messages = self.post({"net-vlan-0": text})
                proxy.change_network.assert_not_called()
                self.assertTrue(messages)

    def test_the_hosts_switches_and_vlans_are_found(self):
        SavedConfig.objects.create(instance=self.instance, xml="<domain><devices><interface type='bridge'><source bridge='ovs1'/><vlan><tag id='130'/></vlan>"
                                                               "<virtualport type='openvswitch'/></interface></devices></domain>")
        net = MagicMock(**{"name.return_value": "switched", "XMLDesc.return_value": "<network><name>switched</name><forward mode='bridge'/><bridge name='ovs0'/>"
                                                                                    "<virtualport type='openvswitch'/><vlan><tag id='100'/></vlan></network>"})
        with patch("instances.vlans.hostifaces.all_interfaces", return_value=[]):
            found = vlans.read(self.compute, MagicMock(**{"wvm.listAllNetworks.return_value": [net]}))
        self.assertEqual(found, {"bridges": ["ovs0", "ovs1"], "networks": ["switched"], "vlans": [100, 130]})
