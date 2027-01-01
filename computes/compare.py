"""What the hosts of a cluster lack of each other, for the Health page: networks, filters and secrets that VMs would need there,
and storage that a host cannot use. Asked by the worker, as reading every VM's definition takes its time."""
import logging
import threading
import time
from contextlib import suppress

from django.db import close_old_connections
from django.utils import timezone, translation
from django.utils.translation import gettext_noop
from libvirt import libvirtError

from operations.utils import say

from .cluster import groups, inspect_cluster
from .models import Cluster, Compute

logger = logging.getLogger(__name__)
EVERY = 3600  # seconds between two looks at a cluster
LOOKS = 60  # seconds between two looks for one that is due
UNREAD = "Unavailable"  # inspect_cluster: it could not be asked, which says nothing of the storage
_running, _next = None, 0


def lacking(needs):
    """[(host, other host, [message])]: what the VMs of a host use that the other host lacks or has otherwise, so that the
    migration check refuses moving them there: an active network, a network filter or one of other rules, a secret (by UUID
    or usage). needs: {host: its migration_needs}; only listings that were read count. A host in maintenance is no
    destination, but its VMs still need one."""
    found = []
    for source, need in needs.items():
        for target, other in needs.items():
            if target is source or target.maintenance or need["uses"] is None:  # its VMs not read: no source
                continue
            uses, has, own = need["uses"], other["has"], need["has"]["filters"] or {}
            what = []
            if has["networks"] is not None:
                what.append((gettext_noop("no active network %(names)s"), sorted(set(uses["networks"]) - set(has["networks"]))))
            if has["filters"] is not None:
                what.append((gettext_noop("no network filter %(names)s"), sorted(set(uses["filters"]) - set(has["filters"]))))
                # compared only with the source's own filter: one it lacks too is not another's rules
                what.append((gettext_noop("network filter %(names)s with other rules"),
                             sorted(n for n in uses["filters"] if n in has["filters"] and n in own and has["filters"][n] != own[n])))
            if has["secrets"] is not None:
                usages = {tuple(usage) for usage in has["usages"]}
                what.append((gettext_noop("no secret %(names)s"),
                             sorted([*(set(uses["secrets"]) - set(has["secrets"])),
                                     *(usage for usage_type, usage in uses["usages"] if (usage_type, usage) not in usages)])))
            what = [say(text, names=", ".join(names)) for text, names in what if names]
            if what:
                found.append((target, source, what))
    return found


def _versions(found):
    """{host: [message]}: another libvirt or hypervisor than most of the hosts have. found: {host: {program: version}}"""
    told = {}
    for program in sorted({program for versions in found.values() for program in versions}):
        versions = [versions[program] for versions in found.values() if program in versions]
        most = max(versions, key=versions.count)
        for host, had in found.items():
            if had.get(program, most) != most:
                told.setdefault(host, []).append(say(gettext_noop("%(program)s %(version)s, where most have %(most)s"), program=program, version=had[program], most=most))
    return told


def _unlike(members):
    """[[host, [message]]]: how the hosts are set up differently"""
    from networks import cluster as networks

    asked = [host for host in members if host.status is True]
    found = {host: nets for host, nets in zip(asked, networks.read_all(asked)) if nets is not None}
    told, versions = networks.unlike(found), {}
    for host in found:
        with suppress(libvirtError):
            versions[host] = {"libvirt": host.proxy.get_lib_version(), host.proxy.wvm.getType(): host.proxy.get_version()}
    for host, messages in _versions(versions).items():
        told.setdefault(host, []).extend(messages)
    return [[host.pk, messages] for host, messages in told.items()]


def look(cluster, members):
    """Asks the hosts now, and keeps the answers with the cluster."""
    needs = {}
    for host in members:
        with suppress(libvirtError):
            if host.status is True:
                needs[host] = host.proxy.migration_needs(host.busy_vms)
    with translation.override("en"):  # translated where it is shown
        storage = [[host.pk, item, detail] for host, item, detail in inspect_cluster(members) if detail != UNREAD]
    Cluster.objects.filter(pk=cluster.pk).update(compared={
        "at": timezone.now().timestamp(), "needs": [[target.pk, source.pk, what] for target, source, what in lacking(needs)], "storage": storage,
        "unlike": _unlike(members)})


def soon(host):
    """Something of the host was changed: its cluster is asked at the worker's next look, not in an hour."""
    if cluster := Cluster.of(host):
        Cluster.objects.filter(pk=cluster.pk).exclude(compared={}).update(compared={**cluster.compared, "at": 0})


def check(host):
    """Asks the host's cluster now."""
    if cluster := Cluster.of(host):
        look(cluster, [other for other in Compute.objects.filter(cluster=cluster.name) if cluster.contains(other)])


def run():
    """The worker's periodic task, in a thread of its own: hosts that do not answer take their time."""
    global _running, _next
    if _running and _running.is_alive() or time.monotonic() < _next:
        return
    _next, old = time.monotonic() + LOOKS, time.time() - EVERY
    due = [(cluster, members) for members in groups() if (cluster := Cluster.of(members[0])) and cluster.compared.get("at", 0) < old]
    if not due:
        return

    def work():
        try:
            for cluster, members in due:
                try:
                    look(cluster, members)
                except Exception:  # one cluster's does not keep another from being asked
                    logger.exception("the hosts of cluster %s could not be compared", cluster.pk)
        finally:
            close_old_connections()

    _running = threading.Thread(target=work, name="compare", daemon=True)
    _running.start()


def known():
    """[(cluster's answers, {id: host of it now})]"""
    hosts = {}
    for host in Compute.objects.all():
        hosts.setdefault((host.site_name, host.customer, host.cluster), {})[host.pk] = host
    return [(cluster.compared, hosts.get((cluster.datacenter, cluster.customer, cluster.name), {})) for cluster in Cluster.objects.exclude(compared={})]


def unmovable(compared=None):
    """[{host, source, what}]: hosts that lack what VMs of another one would need there. compared: what known gave, read once for several"""
    return [{"host": hosts[target], "source": hosts[source], "what": what} for told, hosts in compared or known() for target, source, what in told["needs"]
            if target in hosts and source in hosts and not hosts[target].maintenance]


def unlike(compared=None):
    """[{host, what}]: hosts set up otherwise than most of their cluster."""
    return [{"host": hosts[pk], "what": what} for told, hosts in compared or known() for pk, what in told.get("unlike", ()) if pk in hosts]


def of(host):
    """[message]: what the host has otherwise than most of its cluster, as last compared"""
    return next((row["what"] for row in unlike() if row["host"].pk == host.pk), [])


def unusable(compared=None):
    """[{host, storage: [(what, which)]}]: hosts that cannot use some of their cluster's storage."""
    rows = {}
    for told, hosts in compared or known():
        for pk, item, detail in told["storage"]:
            if pk in hosts:
                rows.setdefault(pk, {"host": hosts[pk], "storage": []})["storage"].append((item, detail))
    return list(rows.values())
