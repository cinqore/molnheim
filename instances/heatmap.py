"""The dashboard's heatmap: a cell for each VM, coloured by its CPU, memory or disks of the last hour. With no level chosen
it has the busiest VMs of all; an organization, site or cluster has all of its own, by what is below it."""
from datetime import timedelta

from accounts.rights import visible_vms, vm_rights
from django.db.models import Avg
from django.utils import timezone
from django.utils.translation import gettext as _

from computes.inventory import group_members

from .levels import KEYS
from .models import Instance, VMSample

STEPS = (5, 10, 25, 50, 75, 90)  # where a cell's colour changes, %
COUNTS = (25, 50, 100)  # how many of the busiest are shown
MOST = 600  # cells of a level: one with more VMs has the busiest, as the first page


def step(value):
    """The colour of the use: 0 to len(STEPS), or "" where there is no reading."""
    return "" if value is None else sum(value >= limit for limit in STEPS)


USE = {"cpu": Avg("cpu"), "memory": Avg("memory"), "held": Avg("held"), "disk": Avg("disk_io"), "wait": Avg("disk_ms")}


def _samples():
    return VMSample.objects.filter(level=VMSample.RAW, at__gte=timezone.now() - timedelta(hours=1))


def _cell(vm, now):
    cpu = now.get("cpu")
    memory = now.get("memory") if now.get("memory") is not None else now.get("held")
    return {"pk": vm.pk, "name": vm.name, "host": vm.compute, "group": vm.vm_group, "cpu": cpu, "memory": memory, "disk": now.get("disk"), "wait": now.get("wait"),
            "step": step(cpu), "held": now.get("memory") is None and memory is not None}


def _ordered(cells):
    return sorted(cells, key=lambda one: (-(one["cpu"] if one["cpu"] is not None else -1), one["name"]))


def _busiest(vms):
    """The first page's, for one who sees every VM: only the busiest are read."""
    rows = [row for row in _samples().filter(instance__is_template=False).order_by().values("instance").annotate(**USE) if any(row[key] is not None for key in ("cpu", "memory", "held"))]
    for row in rows:
        row["most"] = row["memory"] if row["memory"] is not None else row["held"]
    chosen = {row["instance"]: row for key in ("cpu", "most", "disk", "wait") for row in sorted(rows, key=lambda row: -(row[key] or 0))[:COUNTS[-1]]}
    return {"total": vms.count(), "read": len(rows), "counts": COUNTS, "steps": STEPS, "busiest": True, "groups": [("", _ordered(_cell(vm, chosen[vm.pk]) for vm in vms.filter(pk__in=list(chosen))))]}


def of_group(hosts, group):
    """The VMs of a VM group ("" for all of the hosts), by the group they are in."""
    from .trends import subgroup

    vms = Instance.objects.filter(is_template=False, compute__in=hosts).select_related("compute")
    vms = list(group_members(vms, group) if group else vms)
    use = {row["instance"]: row for row in _samples().filter(instance__in=vms).order_by().values("instance").annotate(**USE)}
    cells, groups = [_cell(vm, use.get(vm.pk, {})) for vm in vms], {}
    for vm, cell in zip(vms, cells):
        groups.setdefault(subgroup(vm, group), []).append(cell)
    if len(cells) < 4 * len(groups):  # so small that a row for each would be mostly empty
        groups = {"": cells}
    parted = set(groups) - {""}
    return {"total": len(cells), "read": sum(cell["cpu"] is not None or cell["memory"] is not None for cell in cells), "counts": COUNTS, "steps": STEPS, "busiest": False,
            "groups": [(name or (_("No group") if parted and not group else ""), _ordered(groups[name])) for name in sorted(groups, key=lambda name: (not name, name.casefold()))]}


def build(user, names, hosts):
    """hosts: those of the level, or None for a user who sees none and gets their own VMs alone."""
    vms = visible_vms(user, Instance.objects.filter(is_template=False)).select_related("compute").order_by("name")
    if hosts is not None and names:
        vms = vms.filter(compute__in=[host.pk for host in hosts])
    if user.is_superuser and not names:
        return _busiest(vms)
    if not user.is_superuser:
        vms = [vm for vm in vms.prefetch_related("userinstance_set") if "details" in (vm_rights(user, vm) or ())]
    vms = list(vms)
    samples = _samples()
    use = {row["instance"]: row for row in samples.filter(instance__in=[vm.pk for vm in vms]).order_by()
        .values("instance").annotate(**USE)}
    cells = [_cell(vm, use.get(vm.pk, {})) for vm in vms]
    read = [cell for cell in cells if cell["cpu"] is not None or cell["memory"] is not None]
    busiest = not names or len(cells) > MOST
    result = {"total": len(cells), "read": len(read), "counts": COUNTS, "steps": STEPS, "busiest": busiest}
    if busiest:
        chosen = {cell["pk"]: cell for key in ("cpu", "memory", "disk", "wait") for cell in sorted(read, key=lambda one: -(one[key] or 0))[:COUNTS[-1]]}
        groups = {"": list(chosen.values())}
    else:
        of = KEYS[len(names)][1] if len(names) < len(KEYS) else lambda host: host.name
        groups = {}
        for cell in cells:
            groups.setdefault(of(cell["host"]) or _("Default"), []).append(cell)
    result["groups"] = [(name, _ordered(groups[name])) for name in sorted(groups, key=str.casefold)]
    return result
