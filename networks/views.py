
import ipaddress

from admin.decorators import superuser_only
from computes import compare, inventory
from computes.models import Cluster, Compute
from instances.models import Instance
from django.contrib import messages
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from libvirt import libvirtError
from logs.audit import audit
from vrtManager.network import wvmNetwork, wvmNetworks
from vrtManager.util import OperationError, digest

from networks import cluster as side_by_side
from networks.cluster import EXTERNAL


# a network's mode (vrtManager.network.network_mode): its name, and what it does
MODES = {
    "isolated": (_("Isolated"), _("VMs reach each other and the host only.")),
    "nat": (_("NAT"), _("VMs reach out through the host's address; IPv6, when set, is routed.")),
    "route": (_("Routed"), _("The host routes the subnet; the upstream router needs a route back to it.")),
    "open": (_("Open"), _("The host routes the subnet and adds no firewall rules for it.")),
    "bridge": (_("Bridge"), _("VMs join a bridge of the host and take their addresses from its network.")),
    "macvtap": (_("Macvtap"), _("VMs share an interface of the host; the host cannot reach them through it.")),
    "hostdev": (_("SR-IOV"), _("VMs get a virtual function of the host's network card.")),
}


def _copy(request, name, reports):
    """The network on every host that lacks it, as most of the others have it."""
    have = {host: report[name] for host, report in reports.items() if report and name in report}
    if not have:
        raise Http404
    common = side_by_side.usual(have.values())
    source = next((host for host, net in have.items() if side_by_side.settings(net) == common), next(iter(have)))
    made = []
    try:
        xml = wvmNetworks(source.hostname, source.login, source.type).network_copy(name)
        for host, report in reports.items():
            if report is not None and name not in report:
                with audit(request, host, f"Network {name}", f"add, as on {source.name}"):
                    wvmNetworks(host.hostname, host.login, host.type).add_network(xml)
                made.append(host.name)
    except libvirtError as error:
        messages.error(request, error)
    if made:
        compare.soon(source)
        messages.success(request, _("Created: %(names)s. Hosts: %(hosts)s.") % {"names": name, "hosts": ", ".join(made)})
    return HttpResponseRedirect(request.get_full_path())


@superuser_only
def cluster_networks(request):
    fleet = list(Compute.objects.prefetch_related("tags").order_by("name"))
    navigation = inventory.tree(request, fleet)
    cluster = get_object_or_404(Cluster, pk=navigation.get("active_cluster") or 0)
    hosts = [host for host in fleet if cluster.contains(host)]
    reports = side_by_side.read_all(hosts)
    for net in (net for report in reports if report for net in report.values()):
        net["mode_label"] = MODES.get(net["mode"], (net["mode"], ""))[0]
    if request.method == "POST":
        return _copy(request, request.POST.get("copy", ""), dict(zip(hosts, reports)))
    rows = []
    for name in sorted({name for report in reports if report for name in report}, key=side_by_side.natural):
        cells = [(host, report is not None, (report or {}).get(name)) for host, report in zip(hosts, reports)]
        differences = side_by_side.differences([net for host, known, net in cells if net])
        ready = sum(bool(net and net["status"]) for host, known, net in cells)
        rows.append((name, cells, ready, differences, [host.name for host, known, net in cells if known and not net]))
    return render(request, "cluster_networks.html", {
        **navigation, "hosts": hosts, "rows": rows, "first": next((host for host, report in zip(hosts, reports) if report is not None), None),
        "unlike": [name for name, _cells, _ready, differences, missing in rows if differences or missing],
        "offline": [host for host, report in zip(hosts, reports) if report is None],
    })


@superuser_only
def networks(request, compute_id):
    """
    :param request:
    :param compute_id:
    :return:
    """

    compute = get_object_or_404(Compute, pk=compute_id)
    found = None  # not read: the page shows no list
    try:
        found = wvmNetworks(compute.hostname, compute.login, compute.type).get_networks_info()
        found.sort(key=lambda net: side_by_side.natural(net["name"]))
        for net in found:
            net["mode_label"] = MODES.get(net["mode"], (net["mode"], ""))[0]
            net["external"] = net["mode"] in EXTERNAL
            net["switched"] = net["profile"]["switch"] == "openvswitch"
    except libvirtError as lib_err:
        messages.error(request, lib_err)
    return render(request, "networks.html", {"compute": compute, "networks": found, "switched": any(net["switched"] for net in found or ()),
                                             "unlike": compare.of(compute), "cluster": Cluster.of(compute)})


@superuser_only
def network(request, compute_id, pool):
    """
    :param request:
    :param compute_id:
    :param pool:
    :return:
    """

    compute = get_object_or_404(Compute, pk=compute_id)

    try:
        conn = wvmNetwork(
            compute.hostname,
            compute.login,
            compute.type,
            pool,
        )
    except libvirtError as lib_err:
        messages.error(request, lib_err)
        return HttpResponseRedirect(reverse("networks", args=[compute_id]))

    if request.method == "POST":
        subject = f"Network {pool}"
        from_list = "from_list" in request.POST
        here = reverse("networks", args=[compute_id]) if from_list else reverse("network", args=[compute_id, pool])
        if "start" in request.POST:
            try:
                with audit(request, compute, subject, "start"):
                    conn.start()
                return HttpResponseRedirect(here)
            except libvirtError as lib_err:
                messages.error(request, lib_err)
        if "stop" in request.POST:
            try:
                with audit(request, compute, subject, "stop"):
                    conn.stop()
                return HttpResponseRedirect(here)
            except libvirtError as lib_err:
                messages.error(request, lib_err)
        if "delete" in request.POST:
            try:
                with audit(request, compute, subject, "delete"):
                    conn.delete()
                return HttpResponseRedirect(reverse("networks", args=[compute_id]))
            except libvirtError as lib_err:
                messages.error(request, lib_err)
        if "set_autostart" in request.POST:
            try:
                with audit(request, compute, subject, "autostart on"):
                    conn.set_autostart(1)
                return HttpResponseRedirect(here)
            except libvirtError as lib_err:
                messages.error(request, lib_err)
        if "unset_autostart" in request.POST:
            try:
                with audit(request, compute, subject, "autostart off"):
                    conn.set_autostart(0)
                return HttpResponseRedirect(here)
            except libvirtError as lib_err:
                messages.error(request, lib_err)
        if from_list:  # it could not be done: the list says why
            return HttpResponseRedirect(here)
        # an address of the network by its index (ip_networks), an entry by the address it had
        try:
            ip_index = int(request.POST.get("ip_index", ""))
        except ValueError:
            ip_index = -1
        if "modify_fixed_address" in request.POST:
            address = request.POST.get("address", "")
            mac_duid = request.POST.get("mac") or request.POST.get("id", "")
            try:
                with audit(request, compute, subject, f"set fixed address {address}") as entry:
                    seen = (request.POST.get("original_id", "").lower(), request.POST.get("original_name", ""))
                    changed = conn.modify_fixed_address(ip_index, request.POST.get("original", ""),
                                                        request.POST.get("name", ""), address, mac_duid, seen)
                    entry.skip = changed is False  # nothing was done
                if changed is False:
                    messages.info(request, _("The fixed address is unchanged"))
                else:
                    messages.success(request, _("The fixed address %(address)s is set") % {"address": address})
            except (libvirtError, OperationError) as err:
                messages.error(request, err)
            return HttpResponseRedirect(here)
        if "delete_fixed_address" in request.POST:
            address = request.POST.get("original", "")
            try:
                with audit(request, compute, subject, f"delete fixed address {address}"):
                    conn.delete_fixed_address(ip_index, address)
                messages.success(request, _("The fixed address %(address)s is deleted") % {"address": address})
            except (libvirtError, OperationError) as err:
                messages.error(request, err)
            return HttpResponseRedirect(here)
        if "modify_dhcp_range" in request.POST:
            try:
                with audit(request, compute, subject, "set DHCP range"):
                    conn.modify_dhcp_range(ip_index, request.POST.get("range_start", ""), request.POST.get("range_end", ""))
                messages.success(request, _("The DHCP range is changed"))
            except (libvirtError, OperationError) as err:
                messages.error(request, err)
            return HttpResponseRedirect(here)
        if "edit_network" in request.POST:
            edit_xml = request.POST.get("edit_xml", "")
            if edit_xml:
                try:
                    with audit(request, compute, subject, "change XML"):
                        conn.edit_network(edit_xml, request.POST.get("seen", ""))
                except (libvirtError, OperationError) as err:
                    messages.error(request, err)
                    return HttpResponseRedirect(here)
                if conn.is_active():
                    messages.success(
                        request,
                        _(
                            "Network XML is changed. "
                            "Stop and start network to activate new config."
                        ),
                    )
                else:
                    messages.success(request, _("Network XML is changed."))
                return HttpResponseRedirect(here)
        if "set_qos" in request.POST:
            qos_dir = request.POST.get("qos_direction", "")
            average = request.POST.get("qos_average") or 0
            peak = request.POST.get("qos_peak") or 0
            burst = request.POST.get("qos_burst") or 0

            try:
                with audit(request, compute, subject, f"set QoS {qos_dir}"):
                    conn.set_qos(qos_dir, average, peak, burst)
                if conn.is_active():
                    messages.success(
                        request,
                        _(
                            "%(qos_dir)s QoS is updated. Network XML is changed. Stop and start network to activate new config"
                        )
                        % {"qos_dir": _(qos_dir.capitalize())},
                    )
                else:
                    messages.success(
                        request,
                        _("%(qos_dir)s QoS is set") % {"qos_dir": _(qos_dir.capitalize())},
                    )
            except (libvirtError, ValueError) as err:
                messages.error(request, err)
            return HttpResponseRedirect(here)
        if "unset_qos" in request.POST:
            qos_dir = request.POST.get("qos_direction", "")
            try:
                with audit(request, compute, subject, f"unset QoS {qos_dir}"):
                    conn.unset_qos(qos_dir)
            except (libvirtError, ValueError) as err:
                messages.error(request, err)
                return HttpResponseRedirect(here)

            if conn.is_active():
                messages.success(
                    request,
                    _(
                        "%(qos_dir)s QoS is deleted. Network XML is changed. "
                        "Stop and start network to activate new config"
                    )
                    % {"qos_dir": _(qos_dir.capitalize())},
                )
            else:
                messages.success(
                    request,
                    _("%(qos_dir)s QoS is deleted") % {"qos_dir": _(qos_dir.capitalize())},
                )
            return HttpResponseRedirect(here)
    # read only for the page: every action above redirects
    try:
        state = conn.is_active()
        device = conn.get_bridge_device()
        autostart = conn.get_autostart()
        net_mac = conn.get_network_mac()
        qos = conn.get_qos()
        ip_networks = conn.get_ip_networks()
        mode = conn.get_mode()
        mode_label, mode_help = MODES.get(mode, (mode, ""))
        external = mode in EXTERNAL
        # libvirt limits the bandwidth of routed, isolated and host bridge networks, not of macvtap or SR-IOV ones
        qos_supported = mode in ("isolated", "nat", "route", "open", "bridge")
        families = {ip["family"] for ip in ip_networks}
        # every fixed address, with the address of the network it belongs to
        fixed_addresses = [{**host, "ip_index": ip["index"], "subnet": ip["subnet"]}
                           for ip in ip_networks for host in ip["hosts"]]
        dhcp_networks = [ip for ip in ip_networks if ip["dhcp"]]
        vms = conn.get_vms()
        vm_ids = dict(Instance.objects.filter(compute=compute, name__in=[vm["name"] for vm in vms]).values_list("name", "id"))
        for vm in vms:
            vm["id"] = vm_ids.get(vm["name"])
        xml = conn.saved_xml
        seen = digest(xml)
    except libvirtError as lib_err:
        messages.error(request, lib_err)
        return HttpResponseRedirect(reverse("networks", args=[compute_id]))

    # leases that cannot be read leave the rest of the page
    leases, leases_error = [], None
    if dhcp_networks:
        try:
            leases = conn.get_leases()
        except libvirtError as lib_err:
            leases_error = lib_err
    vm_by_mac = {mac: vm for vm in vms for mac in vm["macs"]}
    fixed_ips = {ipaddress.ip_address(host["ip"]) for host in fixed_addresses if host["ip"]}
    for lease in leases:
        lease["vm"] = vm_by_mac.get(lease["mac"])
        lease["name"] = lease["hostname"] or (lease["vm"]["name"] if lease["vm"] else "")  # for a fixed address
        lease["fixed"] = lease["ip"] in fixed_ips
        # what a fixed address for it is known by: its MAC, or an IPv6 client's DUID
        lease["key"] = lease["mac"] if lease["ip"].version == 4 else lease["client_id"]
        lease["ip_index"] = next((ip["index"] for ip in dhcp_networks
                                  if ip["subnet"] and lease["ip"] in ip["subnet"]), None)

    return render(request, "network.html", {
        "compute": compute,
        "pool": pool,
        "state": state,
        "device": device,
        "autostart": autostart,
        "net_mac": net_mac,
        "qos": qos,
        "qos_supported": qos_supported,
        "ip_networks": ip_networks,
        "mode": mode,
        "mode_label": mode_label,
        "mode_help": mode_help,
        "external": external,
        "families": families,
        "fixed_addresses": fixed_addresses,
        "dhcp_networks": dhcp_networks,
        "vms": vms,
        "leases": leases,
        "leases_error": leases_error,
        "xml": xml,
        "seen": seen,
    })
