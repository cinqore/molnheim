"""How the resources of a place develop, on its own page: each figure with its last month and where that leads, and the same for every part
below it. An organization shows its sites, a site its clusters, a cluster its VMs; a VM group shows what its own VMs use.
The pages ask for this once they are shown; no host is asked."""
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Avg
from django.db.models.functions import TruncDay
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.translation import get_language, gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from admin.decorators import superuser_only

from . import days as daily
from . import forecast, heatmap, levels
from .models import HostSample
from .pies import KEPT, KEPT_FROM

WIDE, TALL = 100, 30  # the box a line is drawn in
SHOWN = 50  # VMs of a table


def spark(chart, whole=None, limit=None):
    """The past, what is expected and the limit of a forecast's chart as points of a box, from nothing up to whole; to a little above the highest where there is
    no whole. None with fewer than two days."""
    past, ahead = chart["past"], chart["ahead"]
    if len(past) < 2:
        return None
    first, last = past[0][0], (ahead or past)[-1][0]
    whole = whole or max(value for _at, value in past + ahead) * 1.15 or 1

    def place(row):
        return WIDE * (row[0] - first) / (last - first), TALL - (TALL - 2) * min(1, max(0, row[1]) / whole)

    def points(rows):
        return " ".join(f"{x:.1f},{y:.1f}" for x, y in map(place, rows))

    x, y = place(past[-1])
    return {"past": points(past), "wash": f"0,{TALL} {points(past)} {x:.1f},{TALL}", "ahead": points(ahead), "left": f"{x:.1f}", "top": f"{100 * y / TALL:.1f}",
            "limit": f"{place((first, limit))[1]:.1f}" if limit else ""}


def _figure(seen, chart, whole, limit, unit, url, title):
    return {"seen": seen, "spark": spark(chart, whole, limit), "unit": unit, "url": url, "title": title, "limit": limit,
            "percent": None if seen["now"] is None else round(100 * seen["now"] / whole) if whole else None}


def _first(figures):
    """The figure that runs out first, or None while none is in sight."""
    known = [figure for figure in figures if figure["seen"]["left"] is not None]
    return min(known, key=lambda figure: figure["seen"]["left"], default=None)


def _moved(hosts, days):
    """[(day number, MB/s)] that the VMs of the hosts read and wrote; not told of many hosts, whose days do not have it."""
    if daily.serve(hosts):
        return []
    slots = {}
    for row in (HostSample.objects.filter(online=True, compute__in=hosts, at__gte=timezone.now() - timedelta(days=days), disk_io__isnull=False)
                .order_by().annotate(day=TruncDay("at")).values("compute", "day").annotate(mean=Avg("disk_io"))):
        day = forecast._day(row["day"])
        slots[day] = slots.get(day, 0) + row["mean"]
    return sorted(slots.items())


def of_hosts(hosts, names, days=forecast.DAYS):
    """(the figures of the hosts together, {name of a part: its figures})"""
    found = {field: forecast.loads(field, hosts, days) for field in ("cpu", "memory")}
    pools = forecast.pools(hosts, days)

    def figures(members, below):
        own = {}
        for key, resource, size, title in (("cpu", "processors", "cores", _("CPU")), ("memory", "memory", "ram", _("Memory"))):
            seen, chart = forecast._loaded(resource, members, days, found[key], key, size)
            own[key] = _figure(seen, chart, 100, forecast.FULL, "%", forecast._links(resource, below, days), title)
        seen, chart, capacity = forecast.stored(pools, members)
        own["storage"] = _figure(seen, chart, capacity, None, "bytes", forecast._links("storage", below, days), _("Storage space"))
        own["first"] = _first(list(own.values()))
        return own

    whole = figures(hosts, names)
    seen, chart = forecast.look(_moved(hosts, days), None, 0, None, 2)
    whole["disk_io"] = _figure(seen, {**chart, "ahead": []}, None, None, "MB/s", "", _("Disk I/O"))
    parts = {name: figures(members, (*names, name)) for name, members in forecast.parts_of(hosts, names)} if len(names) < len(levels.KEYS) else {}
    return whole, parts


def _of_vms(vms, found, url):
    """The figures of the VMs together: what they use of what the running ones were given, and the space their disks take."""
    on, own = [vm for vm in vms if vm.running_id], {}
    for key, title, unit, digits in (("cpu", _("CPU"), "cores", 3), ("memory", _("Memory"), "bytes", 0), ("disk", _("Disk space"), "bytes", 0), ("network", _("Network"), "Mbit/s", 3)):
        given = sum(forecast._own(vm, key) or 0 for vm in on) if key in ("cpu", "memory") else None
        seen, chart = forecast.look(forecast.vm_total(vms, found, key), None, 0, None, digits)
        own[key] = {**_figure(seen, chart, given, None, unit, url(key), title), "given": given}
    return own


def group_of(request, names):
    """The VM group of the address ("" for all VMs of the cluster), or None where it is not about one."""
    if len(names) < len(levels.KEYS):
        return None
    return request.GET.get("group") or ("" if request.GET.get("logical") == "1" else None)


def subgroup(vm, group):
    """The name of the group right below group that the VM is in; "" where it is in group itself."""
    inside = vm.vm_group[len(group) + 3:] if group else vm.vm_group
    return inside.partition(" / ")[0]


def _group(names, hosts, group):
    vms, found = forecast.vm_rows(hosts, forecast.DAYS, group or None)
    slugs, query = {key: slug for slug, key in forecast.VM_KEYS.items()}, dict(zip((key for key, _of in levels.KEYS), names))
    parts = {}
    for vm in vms:
        parts.setdefault(subgroup(vm, group), []).append(vm)
    rows = []
    for name, members in sorted(parts.items(), key=lambda item: (not item[0], item[0].casefold())) if set(parts) - {""} else ():
        full = f"{group} / {name}" if group and name else name
        rows.append({"name": name or _("Directly in it") if group else name or _("No group"), "count": len(members), "figures": _of_vms(members, found, lambda _key: ""),
                     "url": reverse("instances:index") + "?" + urlencode({**query, "group": full}) if name else ""})
    return {"figures": _of_vms(vms, found, lambda key: forecast._links(slugs[key], names, forecast.DAYS, group=group or None)), "count": len(vms), "parts": rows}


def _vms(names, hosts, group):
    vms, found = forecast.vm_rows(hosts, forecast.DAYS, group or None)
    peak = {vm.pk: max((mine["now"] or 0 for key, mine in vm.looks.items() if key in ("cpu", "memory")), default=0) for vm in vms}
    vms.sort(key=lambda vm: (vm.left is None, vm.left or 0, -peak[vm.pk]))
    for vm in vms[:SHOWN]:
        vm.figures = []
        for key, (limit, least, ceiling, digits, unit, title) in forecast.VM_LOOKS.items():
            seen, chart = forecast.look(found[vm.pk][key], limit, least, ceiling, digits)
            vm.figures.append(_figure(seen, chart, ceiling, limit, unit, "", title))
        vm.first = _first(vm.figures[:2])
        vm.url = forecast._links("vms", (), forecast.DAYS, vm=vm.pk)
    return {"vms": vms[:SHOWN], "count": len(vms), "full": forecast.FULL, "grouped": group is None, "all_url": forecast._links("vms", names, forecast.DAYS, group=group or None)}


@never_cache
@superuser_only
@require_GET
def show(request):
    """?part=vms: the VMs of a cluster or a VM group one by one; heat: the heatmap of a group; otherwise the figures of the place."""
    from computes.views import level_context

    hosts, names, _chosen = forecast._place_asked(request)
    group, part = group_of(request, names), request.GET.get("part", "")
    if part == "vms":
        if len(names) < len(levels.KEYS):
            raise Http404
        return render(request, "instances/trends_vms.html", _vms(names, hosts, group))
    if part == "heat":
        if group is None:
            raise Http404
        return render(request, "instances/heatmap.html", {"heat": heatmap.of_group(hosts, group)})
    if group is not None:
        return render(request, "instances/trends_group.html", _group(names, hosts, group))
    # of many hosts it takes seconds: what was made is kept for a while, the same for all who may see it
    key = f"trends:{get_language()}:{levels._query(names)}" if len(hosts) > KEPT_FROM else ""
    if key and (kept := cache.get(key)):
        return kept
    context = level_context(request) if len(names) < len(levels.KEYS) else {"use": levels.use(hosts, levels.newest_pools(levels.pool_days(7))), "cards": []}
    whole, parts = of_hosts(hosts, names)
    for card in context["cards"]:
        card["trends"] = parts.get(card["path"][-1]) if card.get("path") else None
    context["cards"].sort(key=_order)
    answer = render(request, "instances/trends_level.html", {**context, "trends": whole, "heading": True})
    if key:
        cache.set(key, answer, KEPT)
    return answer


def _order(card):
    """What fills up first comes first."""
    first = card["trends"] and card["trends"]["first"]
    return first is None or not first, first["seen"]["left"] if first else 0, card["name"].casefold()


def address(names, **more):
    return reverse("trends") + "?" + "&".join(filter(None, (levels._query(names), urlencode(more))))
