"""The network map of a cluster: which physical ports of its hosts, and which bonds of them, carry which networks and VLANs, and which VMs are on them by which device."""
import re
from concurrent.futures import ThreadPoolExecutor

from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from libvirt import VIR_CONNECT_LIST_DOMAINS_ACTIVE, libvirtError
from lxml import etree

from admin.decorators import superuser_only
from computes import inventory
from computes.models import Cluster, Compute
from instances.models import Instance, SavedConfig
from vrtManager.interface import wvmInterfaces
from vrtManager.network import wvmNetworks

from networks.cluster import natural
from .views import MODES


def read(host):
    """(networks, interfaces, {VM's UUID: the devices of its cards, as vnet3}) of the host, None for what it does not tell."""
    where = host.hostname, host.login, host.type
    try:
        nets = wvmNetworks(*where).get_networks_info()
    except (libvirtError, ValueError):
        return None, None, {}
    devices = {}
    try:
        for dom in host.connection.listAllDomains(VIR_CONNECT_LIST_DOMAINS_ACTIVE):
            devices[dom.UUIDString()] = etree.fromstring(dom.XMLDesc(0)).xpath("devices/interface/target/@dev")
    except (libvirtError, AttributeError):
        pass  # the map is drawn without them
    try:
        return nets, wvmInterfaces(*where).get_ifaces_info(), devices
    except (libvirtError, ValueError):
        return nets, None, devices


TAPS = ("vnet", "macvtap", "tap")


def uplinks(device, ifaces):
    """The physical devices beneath a bridge, bond or VLAN: [(name, link, the bond it is in or "")], none when the host does not tell."""
    by_name, found, seen, look = {iface["name"]: iface for iface in ifaces or ()}, {}, set(), [(device, None, "")]
    while look:
        name, link, bond = look.pop()
        if name in seen or not name:
            continue
        seen.add(name)
        members = by_name.get(name, {}).get("members") or []
        if by_name.get(name, {}).get("type") == "bond":
            bond = name
        for member in members:
            if not (member["name"] or "").startswith(TAPS):
                own = re.search(r", bond (\S+)$", member.get("type") or "")  # Open vSwitch's own, which is no device of the host
                look.append((member["name"], member["link"], own[1] if own else bond))
        if name != device and not members or name == device and not members and by_name.get(name, {}).get("type") == "ethernet":
            found[name] = link or by_name.get(name, {}).get("link"), bond
    return sorted((name, *rest) for name, rest in found.items())


def cards(xml):
    """[(kind, source, port group, VLAN)] of a VM's network cards; kind: network, bridge or direct."""
    found = []
    for card in etree.fromstring(xml).findall("devices/interface"):
        source, kind = card.find("source"), card.get("type")
        if source is None or kind not in ("network", "bridge", "direct"):
            continue
        tags = "+".join(tag.get("id", "") for tag in card.findall("vlan/tag"))
        found.append((kind, source.get({"network": "network", "bridge": "bridge", "direct": "dev"}[kind]) or "", source.get("portgroup") or "", tags))
    return found


def drawn(hosts, reports, vms):
    """{nodes, links} of the map. A network is one node for all the hosts that have it under one name."""
    nodes, links = {}, set()

    def node(key, column, name, **more):
        nodes.setdefault(key, {"id": key, "column": column, "name": name, **more})
        return key

    nets, by_bridge = {}, {}
    for host, (found, ifaces, *_devices) in zip(hosts, reports):
        for net in found or ():
            kind = "Open vSwitch" if _switched(net["profile"]) else str(MODES.get(net["mode"], (net["mode"],))[0])
            key = node(f"net:{net['name']}", 2, net["name"], note=" · ".join(filter(None, (net["device"], kind))),
                       url=reverse("network", args=[host.pk, net["name"]]), off=not net["status"])
            nodes[key]["off"] = nodes[key]["off"] and not net["status"]
            nets[(host.pk, net["name"])] = net
            if net["device"]:
                by_bridge[(host.pk, net["device"])] = key
            _lines(node, links, host, net["device"], ifaces, key)
            if own := "+".join(number for number, _native in net["profile"]["vlan"][1]):  # also where no VM is in it yet
                links.add((key, node(f"vlan:{key}::{own}", 3, f"VLAN {own}", note="", url="", off=False)))
    for vm, xml in vms:
        host = next(host for host in hosts if host.pk == vm.compute_id)
        ifaces, devices = reports[hosts.index(host)][1], reports[hosts.index(host)][2] if len(reports[hosts.index(host)]) > 2 else {}
        right = node(f"vm:{vm.pk}", 4, vm.name, note=" · ".join(filter(None, (", ".join(devices.get(getattr(vm, "uuid", ""), ())), host.name))), url=reverse("instances:instance", args=[vm.pk]) + "#network", off=not vm.running_id)
        for kind, source, group, tags in cards(xml):
            net = nets.get((host.pk, source)) if kind == "network" else None
            if kind == "network":
                key = node(f"net:{source}", 2, source, note=_("Missing on a host") if reports[hosts.index(host)][0] is not None and net is None else "", url="", off=False)
            else:
                key = by_bridge.get((host.pk, source)) or node(f"dev:{source}", 2, source, note=_("Bridge") if kind == "bridge" else _("Macvtap"), url="", off=False)
                if key.startswith("dev:"):
                    _lines(node, links, host, source, ifaces, key)
            if not tags and net:
                profile = net["profile"]
                chosen = next((row for row in profile["portgroups"] if row[0] == group), None) if group else next((row for row in profile["portgroups"] if row[1] == "yes"), None)
                tags = "+".join(number for number, _native in (chosen[2][1] if chosen and chosen[2][1] else profile["vlan"][1]))
            if tags or group:
                middle = node(f"vlan:{key}:{group}:{tags}", 3, f"VLAN {tags}" if tags else group, note=group if tags else "", url="", off=False)
                links |= {(key, middle), (middle, right)}
            else:
                links.add((key, right))
    return {"nodes": sorted(nodes.values(), key=lambda row: (row["column"], row["note"] if row["column"] < 2 else "", natural(row["name"]))), "links": sorted(links)}


def _switched(profile):
    """Whether the network is on an Open vSwitch bridge."""
    return profile.get("switch") == "openvswitch" or any("openvswitch" in map(str, group) for group in profile["portgroups"])


def _lines(node, links, host, device, ifaces, key):
    page = reverse("interfaces", args=[host.pk])
    for name, link, bond in uplinks(device, ifaces):
        port, onward = node(f"port:{host.pk}:{name}", 0, name, note=host.name, url=page, off=link == "down"), key
        if bond:
            onward = node(f"bond:{host.pk}:{bond}", 1, bond, note=host.name, url=page, off=False)
            links.add((onward, key))
        links.add((port, onward))


@never_cache
@superuser_only
@require_GET
def network_map(request):
    fleet = list(Compute.objects.prefetch_related("tags").order_by("name"))
    navigation = inventory.tree(request, fleet)
    cluster = get_object_or_404(Cluster, pk=navigation.get("active_cluster") or 0)
    hosts = [host for host in fleet if cluster.contains(host)]
    with ThreadPoolExecutor(max_workers=6) as workers:
        reports = list(workers.map(read, hosts))
    newest = {}
    vms = {vm.pk: vm for vm in Instance.objects.filter(compute__in=hosts, is_template=False).order_by("name")}
    for pk, xml in SavedConfig.objects.filter(instance__in=vms).order_by("pk").values_list("instance", "xml").iterator():
        newest[pk] = xml
    return render(request, "network_map.html", {
        **navigation, "map": drawn(hosts, reports, [(vm, newest[pk]) for pk, vm in vms.items() if pk in newest]),
        "columns": [_("Ports of the hosts"), _("Bonds"), _("Networks and switches"), _("VLANs"), _("Virtual machines")],
        "offline": [host for host, report in zip(hosts, reports) if report[0] is None],
        "untold": [host for host, report in zip(hosts, reports) if report[0] is not None and report[1] is None]})
