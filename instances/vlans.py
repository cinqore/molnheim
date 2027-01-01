"""The VLANs of a VM's network cards: a card on an Open vSwitch bridge of the host, or in a network on one, can be in a VLAN of its own."""
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_noop
from libvirt import libvirtError
from lxml import etree

from networks.forms import vlan_ids
from vrtManager import hostifaces, util
from vrtManager.interface import wvmInterface
from vrtManager.network import network_profile

from .models import SavedConfig
from .utils import get_network_tuple

KEPT = 300  # seconds that the forms' suggestions are kept


def read(compute, proxy):
    """{bridges, networks: names of those that take VLANs, vlans: numbers in use} of the host, from its networks, its interfaces and its VMs."""
    bridges, networks, vlans = set(), set(), set()
    for net in proxy.wvm.listAllNetworks(0):
        try:
            profile = network_profile(etree.fromstring(net.XMLDesc(0)))
        except libvirtError:  # deleted meanwhile
            continue
        groups = [profile["vlan"], *(group[2] for group in profile["portgroups"])]
        vlans.update(tag for _trunk, tags in groups for tag, _native in tags)
        if profile["switch"] == "openvswitch":
            networks.add(net.name())
            bridges.add(profile["device"])
    try:
        bridges.update(iface.name() for iface in hostifaces.all_interfaces(proxy.wvm) if getattr(iface, "open_vswitch", False))
    except libvirtError:
        pass  # the networks and the VMs tell of most
    newest = dict(SavedConfig.objects.filter(instance__compute=compute).order_by("pk").values_list("instance", "xml"))
    for xml in newest.values():
        for card in etree.fromstring(xml).findall("devices/interface"):
            vlans.update(card.xpath("vlan/tag/@id"))
            if card.xpath("virtualport[@type='openvswitch']"):
                bridges.update(card.xpath("source/@bridge"))
    return {"bridges": sorted(filter(None, bridges)), "networks": sorted(networks), "vlans": sorted({int(vlan) for vlan in vlans if vlan.isdigit()})}


def offered(compute, proxy):
    """read(), kept for a while: for the forms, which only suggest"""
    key = f"vlans:{compute.pk}"
    if (found := cache.get(key)) is None:
        cache.set(key, found := read(compute, proxy), KEPT)
    return found


def choices(compute, proxy):
    """The values of a form's sources that take a VLAN"""
    found = offered(compute, proxy)
    return {f"net:{name}" for name in found["networks"]} | {f"iface:{name}" for name in found["bridges"]}


def place(compute, proxy, value):
    """(source, its type, whether it is on an Open vSwitch) of a form's source, asked now; (None, None, None) for none"""
    if not value:
        return None, None, None
    source, kind = get_network_tuple(value)
    found = read(compute, proxy)
    if kind == "iface":
        kind = wvmInterface(compute.hostname, compute.login, compute.type, source).get_type()
        return source, kind, kind == "bridge" and source in found["bridges"]
    return source, kind, source in found["networks"]


def asked(text):
    """The tags of a form's VLAN field, None where the form has none; refuses what is no VLAN."""
    if text is None:
        return None
    try:
        return vlan_ids(text)
    except ValidationError as error:
        raise util.OperationError(error.messages[0]) from error


def check(tags, switched, source):
    if tags and not switched:
        raise util.OperationError(gettext_noop("%(source)s is not on an Open vSwitch bridge, so a network card in it cannot have a VLAN"), source=source)
