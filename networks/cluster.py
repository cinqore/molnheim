"""The networks of a cluster's hosts side by side: what one lacks or has otherwise, as a VM that moves there would find."""
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from django.db import close_old_connections
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from libvirt import libvirtError

from operations.utils import say
from vrtManager.network import wvmNetworks

# the modes libvirt gives no addresses of its own: the outside network does
EXTERNAL = ("bridge", "macvtap", "hostdev")
# what two networks of a name can have otherwise: its name in a list, and what a host is told
UNLIKE = {
    "mode": (_("type"), gettext_noop("network %(names)s of another type")),
    "device": (_("host bridge"), gettext_noop("network %(names)s on another bridge or interface")),
    "switch": (_("kind of switch"), gettext_noop("network %(names)s on another kind of switch")),
    "vlan": ("VLAN", gettext_noop("network %(names)s with another VLAN")),
    "portgroups": (_("port groups"), gettext_noop("network %(names)s with other port groups")),
    "addresses": (_("addresses"), gettext_noop("network %(names)s with other addresses")),
    "mtu": ("MTU", gettext_noop("network %(names)s with another MTU")),
}
MISSING, EXTRA = gettext_noop("no network %(names)s"), gettext_noop("network %(names)s that most of the other hosts lack")
STOPPED = gettext_noop("network %(names)s not active")


def natural(name):
    """Sorts vlan20 before vlan100."""
    return [int(part) if part.isdecimal() else part.casefold() for part in re.split(r"(\d+)", name)]


def read(host):
    """{name: network}, or None for a host that does not answer"""
    try:
        return {net["name"]: net for net in wvmNetworks(host.hostname, host.login, host.type).get_networks_info()}
    except (libvirtError, ValueError):
        return None


def _read(host):
    try:
        return read(host)
    finally:
        close_old_connections()


def read_all(hosts):
    """[{name: network} or None], as hosts"""
    if len(hosts) < 2:
        return [read(host) for host in hosts]
    with ThreadPoolExecutor(max_workers=8) as workers:
        return list(workers.map(_read, hosts))


def settings(net):
    """What a VM finds there. The bridge that libvirt made for a network of its own has any name."""
    return {key: net["profile"].get(key) for key in UNLIKE if key != "device" or net["mode"] in EXTERNAL}


def usual(nets):
    """The settings most of the networks have, the first one's where none is ahead"""
    nets = [settings(net) for net in nets]
    return {key: Counter(net.get(key) for net in nets).most_common(1)[0][0] for net in nets for key in net}


def differences(nets):
    """The names of what differs between networks of one name"""
    common = usual(nets)
    return [UNLIKE[key][0] for key in UNLIKE if key in common and any(settings(net).get(key) != common[key] for net in nets)]


def unlike(reports):
    """{host: [message]}: what each host has otherwise than most of the others. reports: {host: {name: network}}, of those that answered."""
    told = {host: {} for host in reports}
    for name in sorted({name for nets in reports.values() for name in nets}, key=natural):
        there = {host: nets[name] for host, nets in reports.items() if name in nets}
        if len(there) * 2 < len(reports):
            for host in there:
                told[host].setdefault(EXTRA, []).append(name)
            continue
        common = usual(there.values())
        active = any(net["status"] for net in there.values())
        for host in reports:
            if host not in there:
                told[host].setdefault(MISSING, []).append(name)
                continue
            for key, value in settings(there[host]).items():
                if value != common.get(key):
                    told[host].setdefault(UNLIKE[key][1], []).append(name)
            if active and not there[host]["status"]:
                told[host].setdefault(STOPPED, []).append(name)
    return {host: [say(text, names=", ".join(names)) for text, names in found.items()] for host, found in told.items() if found}
