from types import SimpleNamespace

from django.test import SimpleTestCase

from networks.map import cards, drawn, uplinks

IFACES = [{"name": "br0", "type": "bridge", "link": "up", "members": [{"name": "bond0", "link": "up"}, {"name": "vnet3", "link": "up"}]},
          {"name": "bond0", "type": "bond", "link": "up", "members": [{"name": "eth0", "link": "up"}, {"name": "eth1", "link": "down"}]}]
NET = {"name": "lan", "mode": "bridge", "device": "br0", "status": True, "profile": {"portgroups": (("dmz", "no", ("", (("30", ""),)), ""),), "vlan": ("", ())}}


class MapTests(SimpleTestCase):
    def test_from_the_ports_to_the_vms(self):
        self.assertEqual(uplinks("br0", IFACES), [("eth0", "up", "bond0"), ("eth1", "down", "bond0")])
        self.assertEqual(uplinks("eth5", None), [])
        host = SimpleNamespace(pk=1, name="kvm01")
        xml = "<domain><devices><interface type='network'><source network='lan'/></interface><interface type='network'><source network='lan' portgroup='dmz'/></interface>" \
              "<interface type='bridge'><source bridge='br0'/><vlan><tag id='7'/></vlan></interface><interface type='user'/></devices></domain>"
        self.assertEqual(len(cards(xml)), 3)
        found = drawn([host], [([NET], IFACES)], [(SimpleNamespace(pk=5, name="app", compute_id=1, running_id="x"), xml)])
        self.assertEqual([(row["column"], row["name"]) for row in found["nodes"]],
                         [(0, "eth0"), (0, "eth1"), (1, "bond0"), (2, "lan"), (3, "VLAN 7"), (3, "VLAN 30"), (4, "app")])
        self.assertIn(("net:lan", "vm:5"), found["links"])
        self.assertEqual(len(found["links"]), 8)
        self.assertIn(("bond:1:bond0", "net:lan"), found["links"])

    def test_open_vswitch_its_bonds_and_the_devices_of_the_vms(self):
        ifaces = [{"name": "ovs0", "type": "bridge", "link": "up", "members": [{"name": name, "link": "up", "type": "ethernet, all VLANs, bond uplink"} for name in ("eth0", "eth2")]}]
        host, net = SimpleNamespace(pk=1, name="kvm01"), {**NET, "device": "ovs0", "profile": {**NET["profile"], "switch": "openvswitch"}}
        vm = SimpleNamespace(pk=5, name="app", compute_id=1, running_id="x", uuid="u-1")
        nodes = {row["name"]: row for row in drawn([host], [([net], ifaces, {"u-1": ["vnet4"]})], [(vm, "<domain><devices><interface type='network'><source network='lan'/></interface></devices></domain>")])["nodes"]}
        self.assertEqual((nodes["uplink"]["column"], nodes["lan"]["note"], nodes["app"]["note"]), (1, "ovs0 · Open vSwitch", "vnet4 · kvm01"))
