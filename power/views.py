from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop
from django.views.decorators.http import require_http_methods, require_POST

from libvirt import libvirtError

from admin.decorators import superuser_only
from computes import focus
from computes.models import Cluster
from instances.models import Instance
from logs.audit import audit
from molnheim.middleware import error_text
from vrtManager.util import OperationError

from .models import HostPower, StartOrder


def address(cluster):
    """Where the redundancy groups of the cluster are, each with its start order."""
    return reverse("availability") + "?" + urlencode({"site": cluster.datacenter, "customer": cluster.customer, "cluster": cluster.name})


def _back(cluster):
    return redirect(address(cluster) if cluster else "index")


def _set_autostart(request, vm, on):
    """Whether its host starts the VM by itself, changed; the reason when it could not be."""
    try:
        if not vm.compute.status:
            raise OperationError(gettext_noop("%(host)s is not reachable"), host=vm.compute.name)
        with audit(request, vm.compute, f"VM {vm.name}", "autostart on" if on else "autostart off", instance=vm.name, uuid=vm.uuid):
            if on:
                vm.compute.refuse_start()  # it would start there when the host boots
            vm.proxy.set_autostart(int(on))
    except (libvirtError, OperationError) as error:
        return error_text(request, error)
    for state in HostPower.objects.filter(compute=vm.compute_id):  # as read the last time, some minutes ago
        HostPower.objects.filter(pk=state.pk).update(autostart=sorted({*state.autostart, vm.uuid} if on else set(state.autostart) - {vm.uuid}))
    return ""


def on_by_host(vms):
    """The keys of those that their host starts by itself, as it was read the last time."""
    found = {state.compute_id: set(state.autostart) for state in HostPower.objects.filter(compute__in={vm.compute_id for vm in vms})}
    return {vm.pk for vm in vms if vm.uuid in found.get(vm.compute_id, ())}


def follow_order(request, vms, fresh=()):
    """Turns autostart off for VMs with a number, as their host would start them out of order. It is remembered, for when they have none any more.
    fresh: those that got their number now; their hosts are asked."""
    wrong, known, new = [], on_by_host(vms), {vm.pk for vm in fresh}
    for vm in vms:
        if vm.pk not in known:
            try:
                if vm.pk not in new or not vm.compute.status or not vm.proxy.get_autostart():
                    continue
            except libvirtError:
                continue
        if why := _set_autostart(request, vm, False):
            wrong.append(f"{vm.name}: {why}")
        else:
            StartOrder.objects.filter(instance=vm).update(autostart=True)
    if wrong:
        messages.warning(request, _("Autostart is still on, so their host starts them out of order: %(names)s") % {"names": "; ".join(wrong)[:600]})


def members(cluster, group):
    """The VMs in the redundancy group of that key, those with a number first, in their order: each with row, its StartOrder or None."""
    hosts = focus.members(cluster)
    vms = list(Instance.objects.filter(pk__in=[pk for pk, answer in focus.answers(hosts, cluster).items() if answer.group == group], is_template=False).select_related("compute"))
    rows = {row.instance_id: row for row in StartOrder.objects.filter(instance__in=vms)}
    for vm in vms:
        vm.row = rows.get(vm.pk)
    vms.sort(key=lambda vm: (vm.row is None, vm.row.place if vm.row else 0, vm.name.casefold()))
    before = None
    for vm in vms:
        place = vm.row.place if vm.row else None
        vm.together, before = bool(vm is not vms[0] and place == before), place
    return vms


def steps(vms):
    """[[the VMs that start together]] in order, of members(); empty where none has a number."""
    if not any(vm.row for vm in vms):
        return []
    found = []
    for vm in vms:
        if not vm.together:
            found.append([])
        found[-1].append(vm)
    return found


def leftover(hosts, inside):
    """The VMs of the hosts that have a number from before and are in no redundancy group; inside: the keys of those that are."""
    return list(Instance.objects.filter(compute__in=hosts, start_order__isnull=False, is_template=False).exclude(pk__in=inside).order_by("name"))


def acting(hosts):
    """The hosts whose VMs are being started in order now."""
    return HostPower.objects.exclude(phase="").filter(compute__in=hosts).select_related("compute").order_by("compute__name")


@superuser_only
@require_http_methods(["GET", "POST"])
def group(request, pk):
    """The start order of the VMs of ?group=, at the side of the Availability page: the first is started first, on another host when theirs failed and on
    their own when it has restarted."""
    from computes.failover import key

    cluster = get_object_or_404(Cluster, pk=pk)
    chosen = next((one for one in cluster.redundancy if key(one) == request.GET.get("group")), None)
    if chosen is None:
        raise Http404
    vms = members(cluster, key(chosen))
    if request.method == "GET":
        on = on_by_host(vms)
        return render(request, "power/order.html", {"cluster": cluster, "group": chosen, "vms": vms, "ordered": any(vm.row for vm in vms), "by_host": [vm.name for vm in vms if vm.pk in on]})
    if "clear" in request.POST:
        return _clear(request, cluster, vms, f"redundancy group {chosen['name']}")
    wanted = {}
    for vm in vms:
        try:
            place, wait = int(request.POST.get(f"place-{vm.pk}", "")), int(request.POST.get(f"wait-{vm.pk}", ""))
        except ValueError:
            return HttpResponseBadRequest()
        if not (1 <= place <= 999 and 0 <= wait <= 3600):
            return HttpResponseBadRequest()
        wanted[vm] = {"place": place, "wait": wait, "agent": f"agent-{vm.pk}" in request.POST}
    names = ", ".join(f"{vm.name} {values['place']}" for vm, values in wanted.items())
    with audit(request, None, "Start order", f"redundancy group {chosen['name']}: {names}"[:800]), transaction.atomic():
        for vm, values in wanted.items():
            StartOrder.objects.update_or_create(instance=vm, defaults=values)
    follow_order(request, vms, [vm for vm in vms if vm.row is None])
    messages.success(request, _("Saved."))
    return _back(cluster)


def _clear(request, cluster, vms, what):
    """No order any more: their hosts start those again that they started before they had a number."""
    rows = list(StartOrder.objects.filter(instance__in=vms).select_related("instance__compute"))
    with audit(request, None, "Start order", f"remove: {what}"[:800]):
        StartOrder.objects.filter(pk__in=[row.pk for row in rows]).delete()
    if wrong := [f"{row.instance.name}: {why}" for row in rows if row.autostart and (why := _set_autostart(request, row.instance, True))]:
        messages.warning(request, _("Autostart could not be turned on: %(names)s") % {"names": "; ".join(wrong)[:600]})
    messages.success(request, _("Saved."))
    return _back(cluster)


@superuser_only
@require_POST
def clear(request, pk):
    """Takes the numbers from the VMs that are in no redundancy group."""
    cluster = get_object_or_404(Cluster, pk=pk)
    hosts = focus.members(cluster)
    return _clear(request, cluster, leftover(hosts, [vm for vm, answer in focus.answers(hosts, cluster).items() if answer.on]), "VMs in no redundancy group")


@superuser_only
@require_POST
def act(request, pk):
    """Ends the start of a host's VMs: those that are off stay off."""
    state = get_object_or_404(HostPower.objects.select_related("compute"), pk=pk)
    with audit(request, state.compute, f"Compute {state.compute.name}", "start order: leave its VMs off"):
        HostPower.objects.filter(pk=pk).update(phase="", vms=[], problems=[], uptime=None)
    return _back(Cluster.of(state.compute))
