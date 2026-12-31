"""What if: more VMs, another host or one host less, tried on the account of a cluster's resource pool. Nothing is changed."""
from django.shortcuts import get_object_or_404, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from admin.decorators import superuser_only

from . import focus, pool, spare
from .failover import groups_of, hosts_in, key
from .models import Cluster
from .redundancy import standing_by

MOST = {"count": 500, "memory": 65536, "hosts": 32}


class Stand:
    """A host as it would be. key: its own, or a negative number for one that is not there yet."""

    def __init__(self, key, name, size, cores, groups=(), waits=False):
        self.key, self.name, self.size, self.cores, self.groups, self.waits = key, name, size, cores, frozenset(groups), waits  # groups: the redundancy groups it is in
        self.used, self.redundant, self.new = 0, [], 0  # redundant: [(KiB, the hosts it may start on; None: any of its groups)]


def read(cluster, members, found):
    """[Stand] of the hosts that answer, as they are: what takes from the pool as it counts."""
    rules, stands, waiting = {}, [], standing_by(cluster)
    for host in members:
        if host.pk not in found or host.maintenance:
            continue
        row, groups = found[host.pk], groups_of(cluster, host.pk)
        keys = frozenset(map(key, groups))
        stand = Stand(host.pk, host.name, row["size"], row["cpus"], keys, host.pk in waiting)
        there = row["on"]
        stand.used = sum(size[0] for size in there.values())
        if groups:
            hosts = [other for other in members if other.pk in set().union(*map(hosts_in, groups))]
            rules[keys] = rules.get(keys) or spare.Rules(hosts, keys)
            stand.redundant = rules[keys].needs(host.pk, rules[keys].held({host.pk: {uuid: size[0] for uuid, size in there.items()}})[host.pk])
        stands.append(stand)
    return stands


def _rooms(stands, own):
    return {stand.key: stand.size - own - stand.used for stand in stands}


def short(stands, own):
    """The hosts whose redundant VMs would not fit on the others of their group, when one is lost."""
    rooms, added = _rooms(stands, own), {stand.key: stand.groups for stand in stands if stand.key < 0}
    lost = []
    for stand in stands:
        team = {other.key for other in stands if other.groups & stand.groups and other is not stand}
        needs = [(need, (team if hosts is None else (hosts | {key for key, groups in added.items() if groups & stand.groups})) & team) for need, hosts in stand.redundant]
        if needs and not spare.fit(needs, {key: rooms[key] for key in team}):
            lost.append(stand)
    return lost


def totals(stands, own):
    use = [stand for stand in stands if not stand.waits]
    return {"memory": sum(max(0, stand.size - own - stand.used) for stand in use), "size": sum(stand.size for stand in use), "over": [stand.name for stand in stands if stand.used > stand.size - own]}


def lose(stands, key, own):
    """Without that host: its redundant VMs start on the others, the largest first where the most is left. (the stands left, how many VMs find no room)"""
    gone = next((stand for stand in stands if stand.key == key), None)
    left, without = [stand for stand in stands if stand is not gone], 0
    for need, hosts in sorted(gone.redundant, key=lambda row: -row[0]) if gone else ():
        takes = [stand for stand in left if stand.groups & gone.groups and (hosts is None or stand.key in hosts or stand.key < 0) and stand.size - own - stand.used >= need]
        if not takes:
            without += 1
            continue
        best = max(takes, key=lambda stand: stand.size - own - stand.used)
        best.used += need
        best.redundant.append((need, None))
    return left, without


def add(stands, count, need, own, redundant):
    """Puts so many new VMs where the most is left, not on hosts that stand by. How many fit; redundant ones only as long as each host can be lost."""
    for done in range(count):
        for stand in sorted((stand for stand in stands if not stand.waits and (stand.groups or not redundant)), key=lambda stand: stand.used - stand.size):
            if stand.size - own - stand.used < need:
                continue
            before = {other.key for other in short(stands, own)} if redundant else set()
            stand.used, stand.new = stand.used + need, stand.new + 1
            if redundant:
                stand.redundant.append((need, None))
                if {other.key for other in short(stands, own)} - before:
                    stand.redundant.pop()
                    stand.used, stand.new = stand.used - need, stand.new - 1
                    continue
            break
        else:
            return done
    return count


def _number(data, name, usual=0):
    try:
        return min(MOST[name], max(0, float(data.get(name, "").replace(",", ".") or usual)))
    except (ValueError, OverflowError):
        return usual


def answer(cluster, members, data):
    """What the page tells: before and after of the account, and in words what fits."""
    found, own = pool.load(members), spare.own()
    stands = read(cluster, members, found)
    before, was = totals(stands, own), {stand.key for stand in short(stands, own)}
    count, memory, hosts, redundant = int(_number(data, "count")), int(_number(data, "memory", 4) * 2**20), int(_number(data, "hosts")), data.get("redundant") == "on"
    told = []
    like = next((stand for stand in stands if str(stand.key) == data.get("like")), stands[0] if stands else None)
    for number in range(hosts if like else 0):
        stands.append(Stand(-1 - number, _("New host %(number)s") % {"number": number + 1}, like.size, like.cores, like.groups, like.waits))
    if data.get("lost", "").isdecimal() and any(str(stand.key) == data["lost"] for stand in stands):
        name = next(stand.name for stand in stands if str(stand.key) == data["lost"])
        moved = len(next(stand for stand in stands if str(stand.key) == data["lost"]).redundant)
        stands, without = lose(stands, int(data["lost"]), own)
        told.append((not without, _("Without %(host)s, %(count)s of its %(all)s redundant VMs find no room.") % {"host": name, "count": without, "all": moved} if without else
                     _("Without %(host)s, its redundant VMs all start on other hosts. Those that are not redundant stay off.") % {"host": name}))
    if count and memory:
        fits = add(stands, count, memory, own, redundant)
        where = ", ".join(f"{stand.new} × {stand.name}" for stand in stands if stand.new)
        told.append((fits == count, _("All %(count)s new VMs fit: %(where)s.") % {"count": count, "where": where} if fits == count else
                     _("%(fits)s of %(count)s new VMs fit: %(where)s.") % {"fits": fits, "count": count, "where": where} if fits else _("Not one of the new VMs fits.")))
    after, now = totals(stands, own), short(stands, own)
    if any(stand.groups for stand in stands):
        told.append((not now, _("If one host is lost then, the redundant VMs of these do not all fit on the others: %(hosts)s.") % {"hosts": ", ".join(stand.name for stand in now)} if now else
                     _("Whichever host is lost then, its redundant VMs fit on the others.")))
    return {"before": before, "after": after, "told": told, "was_short": bool(was), "stands": stands, "own": own}


@never_cache
@superuser_only
@require_GET
def page(request, pk):
    cluster = get_object_or_404(Cluster, pk=pk)
    members = focus.members(cluster)
    asked = "try" in request.GET
    context = answer(cluster, members, request.GET) if asked else {}
    return render(request, "computes/what_if.html", {"cluster": cluster, "members": members, "asked": asked, "sent": request.GET, **context})
