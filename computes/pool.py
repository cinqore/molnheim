"""What the hosts of a cluster have together and what is taken from it: by the VMs that are on, by the redundancy groups with dedicated resources
(computes.spare), and by the hosts themselves. It only tells: what refuses a VM is a redundancy group whose room it would take."""
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import close_old_connections
from django.db.models import Count, OuterRef, Q, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.translation import gettext_lazy, gettext_noop
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from libvirt import VIR_CONNECT_LIST_DOMAINS_ACTIVE, libvirtError
from lxml import etree

from admin.decorators import superuser_only
from operations.utils import say, words

from .models import Cluster

logger = logging.getLogger(__name__)
EVERY = 1800  # seconds between two looks of the worker
KEPT = 180  # days of what was taken, for when it will be full
_running = None


def size_of(xml):
    """(KiB, vCPUs) that a definition asks for at most."""
    from .spare import memory

    try:
        return memory(xml), int(etree.fromstring(xml).findtext("vcpu") or 0)
    except (etree.Error, ValueError):
        return 0, 0


_job = ContextVar("resource pool: the job that asks", default=None)
MAKING = ("instance.create", "instance.import", "instance.import_server", "instance.clone", "backup.restore")


@contextmanager
def of_job(op):
    """What is asked inside is asked by the job that makes a VM: only those asked for before it count beside it, and not itself."""
    token = _job.set(op)
    try:
        yield
    finally:
        _job.reset(token)


def coming():
    """[{uuid, compute, size: (KiB, vCPUs), redundant}] of the VMs that jobs are to make or make now, and of those just made whose settings were not read
    yet: two that are asked for at the same moment both count."""
    from instances.models import Instance
    from operations.models import Operation

    mine, found = _job.get(), []
    rows = Operation.objects.filter(kind__in=MAKING).filter(Q(state__in=(*Operation.ACTIVE, Operation.UNCERTAIN)) | Q(state=Operation.SUCCEEDED, finished_at__gt=timezone.now() - timezone.timedelta(days=1)))
    if mine:
        rows = rows.exclude(pk=mine.pk).filter(Q(created_at__lte=mine.created_at) | Q(kind="backup.restore"))  # a restore is known only once it was let in
    rows = [op for op in rows.only("intent", "params", "state") if op.intent.get("takes")]
    if not rows:
        return found
    there = dict(Instance.objects.filter(uuid__in=[op.intent["uuid"] for op in rows]).annotate(read=Count("saved_configs")).values_list("uuid", "read"))
    for op in rows:
        uuid, params = op.intent["uuid"], {**op.params.get("fields", {}), **op.params}
        if there.get(uuid) or op.state == Operation.SUCCEEDED and uuid not in there:
            continue  # counted by itself, or gone again
        found.append({"uuid": uuid, "compute": op.intent["compute"], "size": tuple(op.intent["takes"]), "redundant": params.get("redundant") or "", "disks": op.intent.get("disks") or {}})
    return found


def load(hosts):
    """{host: {size: KiB, cpus, on: {uuid: (KiB, vCPUs)}, off: the same of those that are off}}, without a host that does not answer."""
    from instances.models import Instance

    found = {}
    for host in hosts:
        try:
            if host.status is not True:
                continue
            info = host.connection.getInfo()
            on = {}
            for dom in host.connection.listAllDomains(VIR_CONNECT_LIST_DOMAINS_ACTIVE):
                facts = dom.info()
                on[dom.UUIDString()] = facts[1], facts[3] if len(facts) > 3 else 0
            found[host.pk] = {"size": int(info[1]) << 10, "cpus": int(info[2]) if len(info) > 2 else 0, "on": on, "off": {}}
        except libvirtError:
            continue
    off = {key: (pk, uuid) for key, pk, uuid in Instance.objects.filter(compute__in=found, is_template=False).values_list("pk", "compute", "uuid") if uuid not in found[pk]["on"]}
    for key, size in saved_sizes(off).items():
        found[off[key][0]]["off"][off[key][1]] = size
    for vm in coming():
        if vm["compute"] in found and vm["uuid"] not in found[vm["compute"]]["on"]:
            found[vm["compute"]]["off"].setdefault(vm["uuid"], vm["size"])
    return found


def saved_sizes(keys):
    """{VM: (KiB, vCPUs)} as their saved settings ask for."""
    from instances.models import Instance, SavedConfig

    newest = SavedConfig.objects.filter(instance=OuterRef("pk")).values("xml")[:1]
    return {pk: size_of(xml) for pk, xml in Instance.objects.filter(pk__in=keys).annotate(saved=Subquery(newest)).values_list("pk", "saved") if xml}


def _part(value, whole):
    return round(100 * max(0, value) / whole, 2) if whole else 0


def account(cluster, members):
    """{rows: [{host, memory: {size, own, on, off, kept, free, over}, cpus: {cores, on, off, ratio}, stands, away}], total: the same of the hosts that VMs run on,
    silent: hosts that do not answer}. Memory in KiB."""
    from . import spare
    from .failover import groups_of
    from .redundancy import standing_by

    found, waiting, rows = load(members), standing_by(cluster), []
    kept, together = {}, {}
    for hosts in spare.rooms(cluster, members):
        if len(hosts) > 1 and all(host.pk in found and not host.maintenance for host in hosts):
            taken = {host.pk: found[host.pk]["size"] for host in hosts}, {host.pk: {uuid: size[0] for uuid, size in found[host.pk]["on"].items()} for host in hosts}
            rules = spare.Rules(hosts)
            for host in hosts:
                free = max(0, taken[0][host.pk] - rules.keep - sum(taken[1][host.pk].values()))
                kept[host.pk] = free - spare.largest(taken, rules, host.pk)
            # in the sum one after another: what fills one host is no room for the VMs of the next any more
            for host in hosts:
                if host.pk in waiting:
                    continue
                free = max(0, taken[0][host.pk] - rules.keep - sum(taken[1][host.pk].values()))
                most = spare.largest(taken, rules, host.pk)
                together[host.pk] = free - most
                rules.put([f"filled-{host.pk}"], None)
                taken[1][host.pk][f"filled-{host.pk}"] = most
    for host in members:
        if host.pk not in found:
            continue
        row = found[host.pk]
        own = spare.own()
        on, off = sum(size[0] for size in row["on"].values()), sum(size[0] for size in row["off"].values())
        left = row["size"] - own - on
        on_cpus, off_cpus = sum(size[1] for size in row["on"].values()), sum(size[1] for size in row["off"].values())
        rows.append({"host": host, "group": ", ".join(group["name"] for group in groups_of(cluster, host.pk)), "stands": host.pk in waiting, "together": together.get(host.pk), "away": bool(host.maintenance), "vms": len(row["on"]), "resting": len(row["off"]),
                     "memory": {"size": row["size"], "own": own, "on": on, "off": off, "kept": min(kept.get(host.pk, 0), max(0, left)), "free": max(0, left - kept.get(host.pk, 0)),
                                "over": max(0, -left), "all_over": max(0, on + off + own - row["size"])},
                     "cpus": {"cores": row["cpus"], "on": on_cpus, "off": off_cpus}})
    use = [row for row in rows if not row["stands"] and not row["away"]]
    total = {part: {key: sum(row[part][key] for row in use) for key in use[0][part]} for part in ("memory", "cpus")} if use else None
    if total:
        more = sum(together.get(row["host"].pk, 0) - row["memory"]["kept"] for row in use if row["host"].pk in together)
        total["memory"]["kept"], total["memory"]["free"] = total["memory"]["kept"] + more, max(0, total["memory"]["free"] - more)
    for one in [*rows, *([total] if total else [])]:
        memory, cpus = one["memory"], one["cpus"]
        memory["parts"] = [(key, _part(memory[key], memory["size"])) for key in ("own", "on", "kept")]
        cpus["parts"], cpus["ratio"] = [("on", min(100, _part(cpus["on"], cpus["cores"])))], cpus["on"] / cpus["cores"] if cpus["cores"] else 0
    return {"rows": rows, "total": total, "silent": [host for host in members if host.pk not in found]}


def _ring(parts):
    """The parts of an account as arcs of a circle: (which, its length, where it begins)."""
    rings, start = [], 0
    for key, share in parts:
        if share:
            rings.append((key, f"{max(.4, share - .8):.2f}", f"{-start:.2f}"))
            start += share
    return rings


def of_groups(cluster, members):
    """{the key of a redundancy group: what the hosts that its VMs run on have together, KiB: size, own, on, kept, free, largest: the largest VM that one of them
    takes now, count: how many these are, ring}. Without those of which a host does not answer."""
    from .failover import hosts_in, key

    rows, found = {row["host"].pk: row for row in account(cluster, members)["rows"]}, {}
    for group in cluster.redundancy:
        hosts = hosts_in(group)
        use = [rows[pk]["memory"] | {"kept_here": rows[pk]["memory"]["kept"] if rows[pk]["together"] is None else rows[pk]["together"]} for pk in hosts if pk in rows and not rows[pk]["stands"] and not rows[pk]["away"]]
        if not use or not hosts <= rows.keys():
            continue
        one = {name: sum(row[name] for row in use) for name in ("size", "own", "on")} | {"kept": sum(row["kept_here"] for row in use), "largest": max(row["free"] for row in use), "count": len(use)}
        one["free"] = max(0, one["size"] - one["own"] - one["on"] - one["kept"])
        one["ring"] = _ring([(name, _part(one[name], one["size"])) for name in ("own", "on", "kept")])
        found[key(group)] = one
    return found


def together(cluster, members):
    """What the cluster's hosts have together, for pool_totals.html: account(), with the rings, when it is full, and store: its storage pools, each volume once."""
    from instances import forecast

    found = account(cluster, members)
    for one in ("memory", "cpus") if found["total"] else ():
        found["total"][one]["ring"] = _ring(found["total"][one]["parts"])
    pools = [volume[0] for volume in forecast.volumes(forecast.pools(members))]
    size, used = (sum(pool[name] for pool in pools) for name in ("capacity", "used"))
    return {**found, "ahead": ahead(cluster),
            "store": {"size": size, "used": used, "free": max(0, size - used), "count": len(pools), "ring": _ring([("on", _part(used, size))])} if size else None}


def _gib(kib):
    return f"{kib / 2**20:.1f}"


def conflicts(cluster, members, found=None, gravest=False):
    """[a message] of where more is given away than there is. gravest: only what is so now, for Health, which has findings of its own for the rest."""
    from . import spare
    from .failover import hosts_in, key

    found, told = found or account(cluster, members), []
    for row in found["rows"]:
        name, memory = row["host"].name, row["memory"]
        if memory["over"]:
            told.append(say(gettext_noop("%(host)s: %(over)s GiB of memory more is given to VMs than it has"), host=name, over=_gib(memory["over"])))
        elif memory["all_over"] and not gravest:
            told.append(say(gettext_noop("%(host)s: its VMs that are off cannot all be started, %(over)s GiB of memory is missing"), host=name, over=_gib(memory["all_over"])))
    if gravest:
        return told
    by_pk = {host.pk: host for host in members}
    # those that keep room do so together
    kept = [(pks, keys, ", ".join(group["name"] for group in cluster.redundancy if key(group) in keys)) for pks, keys in spare.teams(cluster)]
    for pks, keys, name in [*kept, *((hosts_in(group), {key(group)}, group["name"]) for group in cluster.redundancy if not group.get("room"))]:
        hosts = [by_pk[pk] for pk in sorted(pks) if pk in by_pk]
        if len(hosts) < 2 or any(host.maintenance for host in hosts):
            continue
        if short := spare.lacking(hosts, groups=keys):
            names = ", ".join(host.name for host in short)
            told.append(say(gettext_noop("%(group)s: the redundant VMs of these hosts do not all fit on the others if one is lost: %(hosts)s"), group=name, hosts=names))
    for pool in cluster.pool_seen.get("storage", ()):
        if pool["promised"] > pool["capacity"]:
            told.append(say(gettext_noop("Storage pool %(pool)s: its disks may grow to %(over)s GiB more than it holds"), pool=pool["name"], over=round((pool["promised"] - pool["capacity"]) / 2**30)))
    return told


def _volumes(host, names=None):
    """[{name, where, capacity, used, promised}] in bytes, of the host's active pools that VMs' disks are in; promised: what these may grow to. names: only of these, with or without disks."""
    from storages.models import managed_pool
    from vmbackups.models import BackupTargetPool

    found, backup = [], set(BackupTargetPool.objects.filter(compute=host).values_list("pool", flat=True))
    for pool in host.connection.listAllStoragePools(2):  # the active ones
        name = pool.name()
        if names is not None and name not in names or name in backup or names is None and managed_pool(host, name):
            continue
        tree, (_state, capacity, used, _free) = etree.fromstring(pool.XMLDesc(0)), pool.info()
        if tree.get("type") in ("iscsi", "iscsi-direct", "scsi", "disk", "mpath") or not capacity:
            continue  # its volumes are as large as they are
        sizes, under = {}, set()
        for volume in pool.listAllVolumes():
            path = volume.path()
            if path.lower().endswith(".iso"):
                continue
            _type, most, now = volume.info()
            sizes[path] = max(most, now)
            under.add(etree.fromstring(volume.XMLDesc(0)).findtext("backingStore/path"))
        if not sizes and names is None:
            continue
        server, folder = tree.find("source/host"), tree.find("source/dir")
        where = f"{server.get('name')}:{folder.get('path') if folder is not None else tree.findtext('source/name')}" if server is not None else host.name
        found.append({"name": name, "where": where, "capacity": capacity, "used": used, "promised": sum(size for path, size in sizes.items() if path not in under), **({"files": [os.path.basename(path) for path in sizes]} if names else {})})
    return found


def look(cluster):
    """Keeps what the storage pools of the cluster have promised, and what does not add up."""
    from .focus import members as of

    hosts = [host for host in of(cluster) if host.status is True]

    def one(host):
        try:
            return _volumes(host)
        except libvirtError:
            return []
        finally:
            close_old_connections()

    pools = {}
    with ThreadPoolExecutor(4) as threads:
        for found in threads.map(one, hosts):
            for pool in found:
                pools.setdefault((pool["where"], pool["name"]), pool)  # one that hosts share counts once
    members = of(cluster)
    found, days = account(cluster, members), dict(cluster.pool_seen.get("days", {}))
    cluster.pool_seen = {"at": time.time(), "storage": sorted(pools.values(), key=lambda pool: (pool["name"], pool["where"])), "wrong": conflicts(cluster, members, found, gravest=True)}
    if found["total"] and not found["silent"]:
        memory = found["total"]["memory"]
        cluster.pool_seen.update(free=memory["free"], size=memory["size"], kept=memory["kept"])
        days[timezone.localdate().isoformat()] = [memory["size"] - memory["free"], memory["size"]]
    cluster.pool_seen["days"] = dict(sorted(days.items())[-KEPT:])
    Cluster.objects.filter(pk=cluster.pk).update(pool_seen=cluster.pool_seen)


def ahead(cluster):
    """{memory: {left: days until it is full, full: that day, known: whether there are enough days, grows, watched}}, as the last weeks went. Days on which the
    hosts had another size do not count."""
    from instances.forecast import line

    days, found, today = cluster.pool_seen.get("days", {}), {}, timezone.localdate()
    for at, name in ((0, "memory"),):
        rows = [(timezone.datetime.fromisoformat(day).date(), row[at], row[at + 1]) for day, row in sorted(days.items())]
        rows = [row for row in rows if rows and row[2] == rows[-1][2]]
        way = line([(day.toordinal(), taken) for day, taken, _most in rows]) if rows and rows[-1][2] else None
        left = way and way.reaches(rows[-1][2], today.toordinal(), rows[-1][2] / 10**5)
        found[name] = {"known": way is not None, "watched": len(rows), "left": left, "full": today + timezone.timedelta(days=left) if left is not None else None}
    return found


def _work(cluster):
    try:
        look(cluster)
    except Exception:
        logger.exception("the resource pool of a cluster could not be read")
        Cluster.objects.filter(pk=cluster.pk).update(pool_seen={**cluster.pool_seen, "at": time.time()})
    finally:
        close_old_connections()


def run():
    """The worker's periodic task: the cluster that was read longest ago, in a thread of its own as a host may take long to answer."""
    global _running
    if _running and _running.is_alive():
        return
    due = [cluster for cluster in Cluster.objects.all() if time.time() - cluster.pool_seen.get("at", 0) > EVERY]
    if due:
        _running = threading.Thread(target=_work, args=(min(due, key=lambda cluster: cluster.pool_seen.get("at", 0)),), name="resource-pool", daemon=True)
        _running.start()


def failing():
    """For the Health page: [{cluster, wrong: messages}] of clusters that gave away more than they have."""
    return [{"cluster": cluster, "wrong": wrong, "url": address(cluster)}
            for cluster in Cluster.objects.order_by("name") if (wrong := cluster.pool_seen.get("wrong"))]


def address(cluster):
    return reverse("resources") + "?" + urlencode({"site": cluster.datacenter, "customer": cluster.customer, "cluster": cluster.name})



@never_cache
@superuser_only
@require_GET
def page(request):
    from . import availability, focus

    navigation, cluster = availability._cluster(request)
    members = focus.members(cluster)
    found = together(cluster, members)
    storage = [{**pool, "share": min(100, _part(pool["used"], pool["capacity"])), "promise": min(100, _part(pool["promised"], pool["capacity"])) - min(100, _part(pool["used"], pool["capacity"])),
                "over": max(0, pool["promised"] - pool["capacity"])} for pool in cluster.pool_seen.get("storage", ())]
    from instances import forecast

    going = {row["name"]: row for row in forecast.pools(members)}
    for pool in storage:
        pool.update(promise=max(0, pool["promise"]), going=going.get(pool["name"]))
    return render(request, "computes/pool.html", {
        **navigation, **found, "cluster": cluster, 
        "wrong": [words(one) for one in conflicts(cluster, members, found)], "storage": storage,
        "storage_at": timezone.datetime.fromtimestamp(cluster.pool_seen["at"], timezone.get_current_timezone()) if cluster.pool_seen.get("storage") else None})


PARTS = {"on": gettext_lazy("VMs that are on"), "off": gettext_lazy("VMs that are off"), "kept": gettext_lazy("Reserved for redundancy")}


@never_cache
@superuser_only
@require_GET
def vms(request, pk, part):
    """Which VMs a number of the account is made of, the largest first."""
    from instances.models import Instance

    from . import focus

    cluster = get_object_or_404(Cluster, pk=pk)
    if part not in PARTS:
        raise Http404
    hosts = focus.members(cluster)
    found, rows = load(hosts), []
    answers = focus.answers(hosts, cluster) if part == "kept" else {}
    for vm in Instance.objects.filter(compute__in=found, is_template=False).select_related("compute"):
        there = found[vm.compute_id]
        vm.on = vm.uuid in there["on"]
        vm.size = there["on"].get(vm.uuid) or there["off"].get(vm.uuid)
        if vm.size and (vm.pk in answers and answers[vm.pk].on if part == "kept" else vm.on == (part == "on")):
            rows.append(vm)
    by_host = {}
    for vm in rows:
        by_host.setdefault(vm.compute, []).append(vm)
    return render(request, "computes/pool_vms.html", {"cluster": cluster, "title": PARTS[part], "part": part, "rows": sorted(rows, key=lambda vm: (-vm.size[0], vm.name)),
                                                      "memory": sum(vm.size[0] for vm in rows), "cpus": sum(vm.size[1] for vm in rows),
                                                      "lost": sorted(((host, len(there), sum(vm.size[0] for vm in there)) for host, there in by_host.items()), key=lambda row: row[0].name)})
