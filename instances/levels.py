"""The dashboard's levels: every organization, the sites of one, the clusters of a site and the hosts of a cluster,
each with the use of what is below it. All of it is what the monitor last read; no host is asked."""
from collections import Counter
from datetime import datetime, time, timedelta
from itertools import groupby
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import HostAlarm, PoolSample

# a level's key in the address, and how a host tells its name there
KEYS = (("customer", lambda host: host.customer or ""), ("site", lambda host: host.site_name), ("cluster", lambda host: host.cluster))
SPACE_DAYS = 30  # of a level's graph of its storage: pools are measured once a day
SHOWN = 6  # hosts whose graphs a level above the cluster shows, too, and the parts that have a card: more are the rows of a table
FULL = 80  # %: a cluster with as much in use is one to look at
LOOK = 8  # clusters to look at that a level lists
POOL = ("compute_id", "name", "day", "capacity", "used")


def _query(names):
    return urlencode({key: name for (key, _name), name in zip(KEYS, names)})


def scope(request):
    """The names the address goes down to: () for all, (organization,), (organization, site), or with the cluster."""
    names = []
    for key, _name in KEYS:
        if key not in request.GET:
            break
        names.append(request.GET[key])
    return tuple(names)


def within(hosts, names):
    return [host for host in hosts if all(of(host) == name for (_key, of), name in zip(KEYS, names))]


def fork(names, hosts):
    """The names down to where the hosts first differ, or to their cluster: levels with a single part are passed."""
    names = list(names)
    for _key, of in KEYS[len(names):]:
        parts = {of(host) for host in hosts}
        if len(parts) != 1:
            break
        names.append(parts.pop())
    return tuple(names)


def pool_days(days=SPACE_DAYS):
    """The readings of every pool of the last days, by day."""
    return list(PoolSample.objects.filter(day__gt=timezone.localdate() - timedelta(days=days)).order_by("day").values_list(*POOL, named=True))


def tabled(names, hosts):
    """Whether the level has more parts than there are cards for."""
    return len(names) < len(KEYS) and len({KEYS[len(names)][1](host) for host in hosts}) > SHOWN


def newest_pools(rows):
    """{host: its pools as last read this week}."""
    pools, week = {}, timezone.localdate() - timedelta(days=7)
    for row in rows:
        if row.day > week:
            pools.setdefault(row.compute_id, {})[row.name] = row
    return pools


def _percent(part, whole):
    return round(100 * part / whole) if whole else None


def space(hosts, pools):
    """(size, used) of the hosts' pools together: one that hosts of a cluster share counts once."""
    each = {}
    for host in hosts:
        for name, row in pools.get(host.pk, {}).items():
            each[(*(of(host) for _key, of in KEYS), name, row.capacity)] = row
    return tuple(sum(getattr(row, field) for row in each.values()) for field in ("capacity", "used"))


def use(hosts, pools):
    """What the hosts have and use: each host counts by its size, and a pool that hosts of a cluster share once."""
    now = [host.sample for host in hosts if host.fresh and host.sample.online]
    cpu = [(sample.cpu, sample.cores or 1) for sample in now if sample.cpu is not None]
    memory = [(sample.memory, sample.ram) for sample in now if sample.memory is not None]
    sized = bool(memory) and all(ram for _percent_used, ram in memory)
    waits = [(sample.disk_ms, sample.disk_iops or 1) for sample in now if sample.disk_ms is not None]
    disk, requests = ([value for sample in now if (value := getattr(sample, field)) is not None] for field in ("disk_io", "disk_iops"))
    capacity, used = space(hosts, pools)
    ram = sum(ram for _percent_used, ram in memory) if sized else 0
    return {
        "cpu": round(sum(value * cores for value, cores in cpu) / sum(cores for _value, cores in cpu)) if cpu else None,
        "cores": sum(sample.cores for sample in now) if now and all(sample.cores for sample in now) else None,
        "memory": round(sum(value * (ram or 1) for value, ram in memory) / sum(ram or 1 for _value, ram in memory)) if memory else None,
        "ram": ram, "ram_used": round(sum(value * ram / 100 for value, ram in memory)) if sized else 0,
        "disk_io": sum(disk) if disk else None, "disk_iops": round(sum(requests)) if requests else None,
        "disk_ms": round(sum(ms * n for ms, n in waits) / sum(n for _ms, n in waits), 1) if waits else None,
        "storage": _percent(used, capacity), "capacity": capacity, "used": used,
        "online": len(now), "unreachable": sum(host.fresh and not host.sample.online and not host.off_since for host in hosts),
        "off": sum(host.fresh and not host.sample.online and host.off_since is not None for host in hosts),
        "unknown": sum(not host.fresh for host in hosts), "maintenance": sum(bool(host.maintenance_since) for host in hosts),
    }


def points(hosts, rows):
    """A level's graphs: {metric: [[ms since 1970, value]]}. CPU and memory of the last day in %, each host by its size,
    and what the VMs of all read and write in MB/s;
    storage of the last days, a pool not read on a day as it was before."""
    lines = {}
    for metric, size in (("cpu", "cores"), ("memory", "ram")):
        slots = {}
        for host in hosts:
            weight = getattr(host.sample, size, None) or 1
            for at, value in host.slots.get(metric, {}).items():
                total = slots.setdefault(at, [0, 0])
                total[0] += value * weight
                total[1] += weight
        lines[metric] = [[at, round(total / weight, 1)] for at, (total, weight) in sorted(slots.items())]
    moved = {}
    for host in hosts:
        for at, value in host.slots.get("disk_io", {}).items():
            moved[at] = moved.get(at, 0) + value
    lines["disk_io"] = [[at, round(value, 2)] for at, value in sorted(moved.items())]
    own, pools, days = {host.pk for host in hosts}, {}, {}
    for day, read in groupby((row for row in rows if row.compute_id in own), key=lambda row: row.day):
        for row in read:
            pools.setdefault(row.compute_id, {})[row.name] = row
        size, used = space(hosts, pools)
        midday = timezone.make_aware(datetime.combine(day, time(12)))
        days[round(midday.timestamp() * 1000)] = round(100 * used / size, 1) if size else 0
    lines["storage"] = [list(day) for day in sorted(days.items())]
    return lines


def _span(points):
    """The days a graph of storage shows: from the first reading, a week at least."""
    if not points:
        return SPACE_DAYS
    return min(SPACE_DAYS, max(7, round((timezone.now().timestamp() * 1000 - points[0][0]) / 86400000) + 1))


def charts(use, lines):
    """The boxes of a level's graphs: what each shows now, its lines and the highest of them."""
    return [{"metric": metric, "now": use[metric], "points": lines[metric], "peak": max(value for _at, value in lines[metric]) if lines[metric] else None,
             "days": _span(lines[metric]) if metric == "storage" else 1}
            for metric in ("cpu", "memory", "disk_io", "storage")]


def _state(row):
    """How much a part asks for a look: what does not answer, its alarms, and what it has most of in use."""
    use = row["use"]
    return use["unreachable"] + use["unknown"], row["alarms"], max(use["cpu"] or 0, use["memory"] or 0, use["storage"] or 0)


def _fullest(use):
    """The metric that a part has least left of, where it is worth a look."""
    metric = max(("cpu", "memory", "storage"), key=lambda key: use[key] or 0)
    return metric if (use[metric] or 0) >= FULL else ""


def to_look_at(names, hosts, guests, pools, alarms):
    """(the clusters below the level that have a host without an answer, an alarm or little left, the worst first; how many there are)"""
    clusters = {}
    for host in hosts:
        clusters.setdefault(tuple(of(host) for _key, of in KEYS), []).append(host)
    rows = [_part(place, own, guests, pools, alarms) for place, own in clusters.items()]
    rows = sorted((row for row in rows if any(_state(row)[:2]) or _state(row)[2] >= FULL), key=_state, reverse=True)
    for row in rows:
        row["full"] = _fullest(row["use"])
        row["place"] = " / ".join(part or _("Default") for part in row["path"][len(names):-1])
    return rows[:LOOK], len(rows), len(clusters)


def clusters(hosts, guests):
    """Every cluster of the hosts, as the parts of a level are."""
    pools, alarms, found = newest_pools(pool_days(7)), Counter(HostAlarm.objects.filter(resolved_at=None).values_list("compute_id", flat=True)), {}
    for host in hosts:
        found.setdefault(tuple(of(host) for _key, of in KEYS), []).append(host)
    rows = [_part(path, found[path], guests, pools, alarms) for path in sorted(found, key=lambda path: [name.casefold() for name in path])]
    for row in rows:
        row["full"] = _fullest(row["use"])
    return rows


def _part(path, own, guests, pools, alarms):
    return {"name": path[-1] or _("Default"), "path": path, "url": "?" + _query(path), "use": use(own, pools), "hosts": len(own),
            "vms": sum(guests.get(host.pk, 0) for host in own), "alarms": sum(alarms.get(host.pk, 0) for host in own)}


def overview(names, hosts, guests, graphs=True):
    """The level of the names: its crumbs, the use of its hosts and a card for each part below it, with the number of
    VMs on each host in guests. hosts: the level's own (within), with their trends where graphs are asked for."""
    depth, table = len(names), tabled(names, hosts)
    rows = pool_days(7 if table else SPACE_DAYS)
    pools = newest_pools(rows)
    alarms = {}
    for pk in HostAlarm.objects.filter(resolved_at=None, compute__in=hosts).values_list("compute_id", flat=True):
        alarms[pk] = alarms.get(pk, 0) + 1
    level = {
        "depth": depth, "name": (names[-1] or _("Default")) if names else "", "query": _query(names),
        "crumbs": [{"name": name or _("Default"), "url": "?" + _query(names[:index + 1])} for index, name in enumerate(names)],
        "use": use(hosts, pools), "hosts": len(hosts), "vms": sum(guests.get(host.pk, 0) for host in hosts),
        "alarms": sum(alarms.values()), "title": [_("Organizations"), _("Sites"), _("Clusters"), ""][depth], "part": [_("Organization"), _("Site"), _("Cluster"), ""][depth],
        "icon": ["people", "buildings", "diagram-3", ""][depth], "cards": [],
        "page": reverse("computes") + "?" + _query(names)}
    if depth == len(KEYS):  # a cluster: its own row, above its hosts
        level["cards"] = [{**level, "url": "", "charts": charts(level["use"], points(hosts, rows))}] if hosts else []
        level["icon"] = "diagram-3"
        return level
    of, parts = KEYS[depth][1], {}
    for host in hosts:
        parts.setdefault(of(host), []).append(host)
    level["table"] = table
    if depth < len(KEYS) - 1:
        level["look"], level["look_count"], level["clusters"] = to_look_at(names, hosts, guests, pools, alarms)
        if level["clusters"] <= SHOWN:
            level["look"] = []
    for name in sorted(parts, key=str.casefold):
        own = parts[name]
        below = [("sites", 1), ("clusters", 2)][depth:]
        part = _part((*names, name), own, guests, pools, alarms)
        level["cards"].append({
            **part, "charts": [] if table or not graphs else charts(part["use"], points(own, rows)),
            **{what: len({tuple(key(host) for _key, key in KEYS[:index + 1]) for host in own}) for what, index in below}})
    return level
