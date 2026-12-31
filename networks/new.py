"""A new network, in steps at the side of the page: on one host or on all of its cluster, and one for each VLAN of a switch."""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from libvirt import libvirtError

from admin.decorators import superuser_only
from computes import compare
from computes.models import Cluster, Compute
from logs.audit import audit
from vrtManager.network import network_size, wvmNetworks

from . import cluster as side_by_side
from .forms import AddNetPool


def vlan_of(net):
    """The one VLAN a network is in, or None"""
    trunk, tags = net["profile"]["vlan"]
    return int(tags[0][0]) if len(tags) == 1 and trunk != "yes" and tags[0][0].isdigit() else None


def _like(nets, name):
    """The form's first values for more VLANs, as those of a network that is there."""
    switched = [net for net in nets.values() if net["mode"] == "bridge" and net["profile"]["switch"] == "openvswitch"]
    net = next((net for net in switched if net["name"] == name), None) or next((net for net in switched if vlan_of(net)), None) or next(iter(switched), None)
    if net is None:
        return {"name": "vlan", "openvswitch": True}
    vlan = str(vlan_of(net) or "")
    stem = net["name"][:-len(vlan)] if vlan and net["name"].endswith(vlan) else "vlan"
    return {"name": stem, "bridge_name": net["device"], "openvswitch": True}


def _switches(nets):
    """{bridge: [VLAN]} of the Open vSwitch bridges that networks are on"""
    found = {}
    for net in nets.values():
        if net["profile"]["switch"] == "openvswitch" and net["device"]:
            found.setdefault(net["device"], set()).update(filter(None, [vlan_of(net)]))
    return {bridge: sorted(vlans) for bridge, vlans in sorted(found.items())}


def _make(request, form, hosts, reports):
    """(names made by host, reasons why some were not)"""
    data, made, wrong = form.cleaned_data, {}, []
    gateway4 = netmask4 = dhcp4 = gateway6 = prefix6 = dhcp6 = ""
    if data["subnet"]:
        gateway4, netmask4, dhcp4 = network_size(data["subnet"], data["dhcp4"])
    if data["subnet6"]:
        gateway6, prefix6, dhcp6 = network_size(data["subnet6"], data["dhcp6"])
    for host in hosts:
        try:
            conn = wvmNetworks(host.hostname, host.login, host.type)
        except libvirtError as error:
            wrong.append(f"{host.name}: {error}")
            continue
        for name, vlan in form.asked():
            if name in reports[host]:
                continue
            try:
                with audit(request, host, f"Network {name}", "add"):
                    conn.create_network(name, data["forward"], bool(data["subnet"]), gateway4, netmask4, dhcp4, bool(data["subnet6"]), gateway6, prefix6, dhcp6,
                                        data["bridge_name"], data["openvswitch"], vlan)
            except libvirtError as error:
                wrong.append(f"{host.name}, {name}: {error}")
            else:
                made.setdefault(host, []).append(name)
    for host in list(made)[:1]:  # the cluster is compared anew
        compare.soon(host)
    return made, wrong


@superuser_only
@never_cache
@require_http_methods(["GET", "POST"])
def create(request, compute_id):
    compute = get_object_or_404(Compute, pk=compute_id)
    cluster = Cluster.of(compute)
    hosts = [compute, *(host for host in Compute.objects.order_by("name") if cluster and host.pk != compute.pk and cluster.contains(host))]
    reports = dict(zip(hosts, side_by_side.read_all(hosts)))
    here = reports[compute]
    more = "vlans" in request.GET or "like" in request.GET
    form = AddNetPool(initial=_like(here or {}, request.GET.get("like", "")) if more else None)
    chosen = [host for host in hosts if reports[host] is not None]
    if request.method == "POST" and here is not None:
        chosen = [host for host in chosen if str(host.pk) in request.POST.getlist("hosts")]
        form = AddNetPool(request.POST, networks=[list(reports[host].values()) for host in chosen])
        if form.is_valid():
            if not chosen:
                form.add_error(None, _("Choose at least one host."))
            else:
                made, wrong = _make(request, form, chosen, reports)
                if made:
                    for error in wrong:
                        messages.error(request, error)
                    names = sorted({name for of_host in made.values() for name in of_host}, key=side_by_side.natural)
                    messages.success(request, _("Created: %(names)s. Hosts: %(hosts)s.") % {"names": ", ".join(names), "hosts": ", ".join(host.name for host in made)})
                    if len(chosen) > 1:
                        return redirect(reverse("cluster_networks") + "?" + urlencode({"customer": cluster.customer, "site": cluster.datacenter, "cluster": cluster.name}))
                    return redirect("network", compute.pk, names[0]) if len(names) == 1 else redirect("networks", compute.pk)
                for error in wrong:
                    form.add_error(None, error)
    interfaces = []
    if here is not None:
        # suggestions for a bridge or macvtap network: not the bridges libvirt made for its own networks
        own = {net["device"] for net in here.values() if net["mode"] not in side_by_side.EXTERNAL}
        try:
            interfaces = [iface for iface in wvmNetworks(compute.hostname, compute.login, compute.type).get_host_interfaces() if iface["name"] not in own]
        except libvirtError:
            pass  # the names are written by hand
    switches = _switches(here or {})
    return render(request, "network_new.html", {
        "compute": compute, "form": form, "unread": here is None, "more": more,
        "net_mode": request.POST.get("forward") or ("bridge" if more else "nat"),
        "hosts": [(host, reports[host] is not None, host in chosen) for host in hosts], "several": len(hosts) > 1,
        "bridges": sorted({iface["name"] for iface in interfaces if iface["type"] == "bridge"} | set(switches)),
        "interfaces": [iface["name"] for iface in interfaces if iface["type"] != "bridge"], "switches": switches})
