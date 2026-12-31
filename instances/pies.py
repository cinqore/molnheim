"""How the VMs of an organization, a site, a cluster or a host divide: pie charts of what the panel has stored, with their numbers beside them, and
the busiest VMs of a cluster or a host. A page asks for them once it is shown; no host is asked."""
import re
from collections import Counter
from datetime import timedelta

from django.contrib.auth.decorators import permission_required
from django.core.cache import cache
from django.db.models import Max, OuterRef, Subquery
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.translation import get_language, gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from computes.inventory import MANY, group_members
from molnheim.common_tags import binary_size

from . import levels
from .models import Instance, SavedConfig, VMSample

SHOWN = 5  # parts of a pie; what is left is one more
PALETTE = tuple(f"p{number}" for number in range(1, SHOWN + 2))
BUSIEST = 5
KEPT_FROM, KEPT = 100, 120  # hosts of a level whose pies are kept, for how many seconds
GOOD, WARN, BAD, REST, OTHER = "good", "warn", "bad", "rest", "other"  # the colours that mean something, and those of what is no part of its own
# the first word of a guest's system, as its agent or its definition says it: what it is called here
SYSTEMS = {"microsoft": "Windows", "windows": "Windows", "win": "Windows", "debian": "Debian", "ubuntu": "Ubuntu", "opensuse": "openSUSE", "suse": "SUSE Linux Enterprise",
           "sles": "SUSE Linux Enterprise", "sle": "SUSE Linux Enterprise", "red": "Red Hat Enterprise Linux", "rhel": "Red Hat Enterprise Linux", "almalinux": "AlmaLinux",
           "rocky": "Rocky Linux", "centos": "CentOS", "fedora": "Fedora", "oracle": "Oracle Linux", "ol": "Oracle Linux", "alpine": "Alpine Linux", "arch": "Arch Linux",
           "freebsd": "FreeBSD", "amazon": "Amazon Linux"}


def system_of(name):
    word = re.match(r"[a-z]*", name.strip().lower())[0]
    return SYSTEMS.get(word) or name.strip()[:40]


def pie(title, icon, parts, middle, under, shown=str, colours=None):
    """parts: [(name, amount, colour or "" for the next of the palette, address)], shown largest first but for those with a colour, which stay in
    their order at the end; more than SHOWN become one, Other. colours: {name: colour}, shared by pies of the same parts, so that each keeps its own. None when there is nothing to divide."""
    plain = sorted((part for part in parts if part[1] > 0 and not part[2]), key=lambda part: (-part[1], part[0]))
    if len(plain) > SHOWN + 1:
        plain = plain[:SHOWN] + [(_("Other"), sum(part[1] for part in plain[SHOWN:]), OTHER, "")]
    parts = plain + [part for part in parts if part[1] > 0 and part[2]]
    whole = sum(part[1] for part in parts)
    if not whole:
        return None
    colours = {} if colours is None else colours
    taken = {colours[name] for name, _amount, meaning, _url in parts if not meaning and name in colours}
    free = [colour for colour in PALETTE if colour not in taken]
    for name, _amount, meaning, _url in parts:
        if not meaning and name not in colours:
            colours[name] = free.pop(0)
    rows, start = [], 0.0
    for name, amount, meaning, url in parts:
        share = 100 * amount / whole
        # a gap stands between two parts; a sliver keeps a point of its own
        rows.append({"name": name, "amount": shown(amount), "percent": "<1" if share < 1 else str(round(share)), "url": url, "colour": meaning or colours[name],
                     "length": f"{max(.4, share - (.8 if len(parts) > 1 else 0)):.2f}", "offset": f"{-start:.2f}"})
        start += share
    return {"title": title, "icon": icon, "rows": rows, "middle": middle, "long": len(str(middle)) > 5, "under": under}


def _states(vms, query):
    runs = Counter("on" if vm.running_id not in ("", "?") else "off" if vm.running_id == "" else "?" for vm in vms)
    lists = reverse("instances:index") + "?" + (query + "&" if query else "")
    return pie(_("Virtual machines"), "display", [(_("running"), runs["on"], GOOD, lists if query is not None else ""), (_("off"), runs["off"], REST, ""),
                                                  (_("unknown"), runs["?"], WARN, "")], len(vms), _("VMs"))


def _agents(vms):
    """Whether the guests of the running VMs answer; asked of nobody here: as the monitor last found them."""
    on = [vm for vm in vms if vm.running_id not in ("", "?")]
    silent = sum(vm.agent_issue == "disconnected" for vm in on)
    without = sum(bool(vm.agent_issue) and vm.agent_issue != "disconnected" for vm in on)
    return pie(_("Guest agents"), "chat-dots", [(_("connected"), len(on) - silent - without, GOOD, ""), (_("does not answer"), silent, WARN, ""), (_("none"), without, REST, "")],
               f"{round(100 * (len(on) - silent - without) / len(on)) if on else 0}%", _("connected"))


def _backups(vms):
    from vmbackups.models import BackupPolicy, BackupTarget
    from vmbackups.utils import pending_deletes
    from vmbackups.views import protection

    if not BackupTarget.objects.exists():
        return None
    keys = {vm.pk for vm in vms}
    schedules = [(policy, vm) for policy in BackupPolicy.objects.filter(enabled=True) for vm in policy.vms().only("pk", "compute") if vm.pk in keys]
    rows = protection(members=list(keys), schedules=schedules, deleting=pending_deletes())["coverage"]
    none, late = sum(not row.point for row in rows), sum(bool(row.point and row.overdue) for row in rows)
    return pie(_("Backups"), "archive", [(_("up to date"), len(rows) - none - late, GOOD, ""), (_("overdue"), late, WARN, ""), (_("no backup"), none, BAD, "")],
               f"{round(100 * (len(rows) - none - late) / len(rows)) if rows else 0}%", _("up to date"))


def _redundancy(vms):
    from computes import availability
    from computes.models import Cluster

    places = {(cluster.customer, cluster.datacenter, cluster.name) for cluster in Cluster.objects.exclude(redundancy=[])}
    if not places:
        return None
    states = Counter(availability.standing([vm for vm in vms if (vm.compute.customer, vm.compute.site_name, vm.compute.cluster) in places]).values())
    ready, look = states[availability.READY], states[availability.LOOK]
    return pie(_("Redundancy"), "shield-check", [(_("redundant"), ready, GOOD, ""), (_("not ready"), look, WARN, ""), (_("not redundant"), len(vms) - ready - look, REST, "")],
               f"{round(100 * ready / len(vms))}%", _("redundant"))


def _reserved(hosts):
    """Bytes that the redundancy groups of the hosts' cluster kept free when the worker last looked (computes.pool.look)."""
    from computes.models import Cluster

    cluster = Cluster.of(hosts[0])
    return cluster.pool_seen.get("kept", 0) * 1024 if cluster else 0


def build(user, names, hosts, host=None, group=None):
    """names, hosts: a level and its hosts (levels), with their newest samples; host: that one alone, whose parts are its VMs;
    group: a VM group of them ("" for all), whose parts are the groups below it, or its VMs where there are none."""
    from .forecast import sizes
    from .trends import subgroup

    own = [host] if host else hosts
    newest = VMSample.objects.filter(instance=OuterRef("pk"), disk_bytes__isnull=False).order_by("-at").values("disk_bytes")[:1]
    kept = SavedConfig.objects.filter(instance=OuterRef("pk")).order_by("-pk").values("xml")[:1]
    vms = Instance.objects.filter(is_template=False, compute__in=own).order_by("name")
    if group:
        vms = group_members(vms, group)
    if vms.count() > MANY:  # of so many, what their guest agents tell, and the samples of the last hours
        places = {one.pk: one for one in own}
        used = dict(VMSample.objects.filter(at__gte=timezone.now() - timedelta(hours=3), disk_bytes__isnull=False).order_by().values_list("instance").annotate(Max("disk_bytes")))
        vms = list(vms.only("pk", "name", "uuid", "compute", "vm_group", "file_systems", "running_id", "agent_issue"))
        for vm in vms:
            vm.compute, vm.space, vm.kept = places[vm.compute_id], used.get(vm.pk), ""
    else:
        vms = list(vms.select_related("compute").annotate(space=Subquery(newest), kept=Subquery(kept)))
    if not vms:
        return [], []
    known = sizes(own)
    parted = group is not None and any(subgroup(vm, group) for vm in vms)
    if parted:
        def part(vm):
            name = subgroup(vm, group)
            return name or _("No group"), reverse("instances:index") + "?" + levels._query(names) + "&" + urlencode({"group": f"{group} / {name}" if group else name}) if name else ""
    elif host or group is not None:
        def part(vm):
            return vm.name, reverse("instances:instance", args=[vm.pk])
    elif len(names) < len(levels.KEYS):
        def part(vm):
            name = levels.KEYS[len(names)][1](vm.compute)
            return name or _("Default"), reverse("index") + "?" + levels._query((*names, name))
    else:
        def part(vm):
            return vm.compute.name, reverse("overview", args=[vm.compute_id]) if user.is_superuser else ""

    given, cores, disks, systems = Counter(), Counter(), Counter(), Counter()
    for vm in vms:
        vcpus, size = known.get(vm.pk, (0, 0))[:2]
        given[part(vm)] += size * 1024
        cores[part(vm)] += vcpus
        disks[part(vm) if host or group is not None else (vm.vm_group.partition("/")[0] or _("No group"), "")] += vm.space or 0
        systems[system_of(vm.file_systems.get("os") or _defined(vm.kept)) or _("Not known")] += 1
    ram = sum(one.sample.ram or 0 for one in own if one.sample) if group is None else 0
    total = sum(given.values())
    memory = [(name, amount, "", url) for (name, url), amount in given.items()]
    kept = _reserved(own) if ram and not host and len(names) == len(levels.KEYS) else 0
    if kept:
        memory.append((_("reserved for redundancy"), min(kept, max(0, ram - total)), WARN, ""))
    if ram > total + kept:
        memory.append((_("free"), ram - total - kept, REST, ""))
    unknown, colours = _("Not known"), {}
    # in pairs, two beside each other: what they are, what they were given, what they take and how they are looked after
    pies = [
        _states(vms, None if host or group is not None else levels._query(names)),
        pie(_("Guest systems"), "terminal", [(name, count, REST if name == unknown else "", "") for name, count in systems.items()], len(set(systems) - {unknown}), _("systems")),
        pie(_("Memory given to VMs"), "memory", memory, f"{round(100 * total / ram)}%" if ram else binary_size(total), _("given") if ram else _("in total"), binary_size, colours),
        pie(_("vCPUs given to VMs"), "cpu", [(name, count, "", url) for (name, url), count in cores.items()], sum(cores.values()), _("vCPUs"), str, colours),
        pie(_("Disk space of the VMs") if host or group is not None and not parted else _("Disk space by VM group"), "device-hdd", [(name, amount, "", url) for (name, url), amount in disks.items()], binary_size(sum(disks.values())), _("in total"), binary_size, colours),
        _backups(vms) if user.is_superuser else None,
        _redundancy(vms) if user.is_superuser else None]
    pies = [one for one in pies if one]
    if len(pies) % 2 and (agents := _agents(vms)):  # none stands alone in its row
        pies.append(agents)
    return pies, _busiest(own, known, group and [vm.pk for vm in vms]) if user.is_superuser and (host or len(names) >= 2) else []


def _defined(xml):
    from .addresses import defined_os

    return defined_os(xml)[0] if xml else ""


def _busiest(hosts, known, among=None):
    """[(title, icon, [(VM, bar in %, what it says)])] of the last week."""
    from .forecast import top

    lists = []
    for field, title, icon in (("cpu", _("Most processor use"), "cpu"), ("memory", _("Most memory use"), "memory"), ("network", _("Most network traffic"), "hdd-network")):
        rows = top(field, hosts, known, among or None)[:BUSIEST]
        most = max((vm.used for vm in rows), default=0)
        if most:
            says = {"cpu": lambda vm: _("%(percent)s%% of %(cores)s vCPUs") % {"percent": vm.percent, "cores": vm.whole}, "memory": lambda vm: binary_size(vm.used), "network": lambda vm: f"{vm.used:.1f} Mbit/s"}[field]
            lists.append((title, icon, [(vm, round(100 * vm.used / most), says(vm)) for vm in rows]))
    return lists


@never_cache
@require_GET
@permission_required("accounts.monitor_hosts", raise_exception=True)
def show(request):
    from .dashboard import latest
    from .trends import group_of

    hosts, host, names, group = latest(), None, (), None
    if "host" in request.GET:
        host = next((one for one in hosts if str(one.pk) == request.GET["host"]), None)
        if host is None or not request.user.is_superuser:
            raise Http404
    else:
        names = levels.scope(request)
        hosts = levels.within(hosts, names)
        if request.user.is_superuser:
            group = group_of(request, names)
        if not names and hosts:  # as the dashboard: levels with a single part are passed
            names = levels.fork(names, hosts)
    # so many VMs take seconds to go through: what was drawn is kept for a while, the same for all who may see it all
    key = f"pies:{request.user.is_superuser}:{get_language()}:{levels._query(names)}" if len(hosts) > KEPT_FROM and not host and group is None else ""
    pies, busiest = key and cache.get(key) or build(request.user, names, hosts, host, group)
    if key:
        cache.set(key, (pies, busiest), KEPT)
    return render(request, "instances/pies.html", {"pies": pies, "busiest": busiest})


def address(names=(), host=None, **group):
    return reverse("pies") + "?" + (urlencode({"host": host}) if host else "&".join(filter(None, (levels._query(names), urlencode(group)))))
