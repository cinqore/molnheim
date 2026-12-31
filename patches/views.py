from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from libvirt import libvirtError

from admin.decorators import needs, superuser_only
from instances.chosen import named_few
from instances.models import Instance
from logs.audit import audit
from operations import jobs
from operations.claims import Busy
from operations.utils import busy_message
from vrtManager.util import OperationError

from . import plans, reader
from .client import PatchError
from .forms import ServerForm
from .models import Advisory, PatchPlan, PatchServer, PatchState


@never_cache
@superuser_only
@require_GET
def index(request):
    """Health, Patches: every VM and host the server has, those that miss security patches first."""
    states = list(PatchState.objects.select_related("instance__compute", "compute", "server").defer("patches").order_by("-security", "-reboot", "-other", "name"))
    servers = list(PatchServer.objects.all())
    places = [server.places() for server in servers if server.enabled and server.read_at]
    known = [state for state in states if state.instance_id or state.compute_id]
    return render(request, "patches/index.html", {
        "tab": "patches", "servers": servers, "one": servers[0] if len(servers) == 1 else None, "installs": any(server.may_install for server in servers),
        "read": bool(places), "states": known, "strangers": [state for state in states if state.host is None],
        "plans": PatchPlan.objects.select_related("state__instance").order_by("due", "state__name"), "zone": timezone.get_current_timezone_name(),
        "missing": [vm for vm in reader.linux(Instance.objects.filter(is_template=False, patch_state=None).select_related("compute").prefetch_related("compute__tags").order_by("name"))
                    if any(place.covers(vm) for place in places)] if places else [],
        "totals": {"security": sum(state.security > 0 for state in known), "reboot": sum(state.reboot for state in known),
                   "clean": sum(not state.total and state.read_at is not None for state in known)}})


@never_cache
@superuser_only
@require_GET
def detail(request, pk):
    state = get_object_or_404(PatchState.objects.select_related("instance__compute", "compute", "server"), pk=pk)
    cves = dict(Advisory.objects.filter(name__in=state.security_names).values_list("name", "cves"))
    return render(request, "patches/detail.html", {
        "tab": "patches", "state": state, "server": state.server, "zone": timezone.get_current_timezone_name(),
        "patches": [{**patch, "cves": cves.get(patch["name"], [])} for patch in state.patches]})


def _plan(request, states, due):
    """The same installations, at the time given in the panel's time zone."""
    if due is None or timezone.is_aware(due) or timezone.make_aware(due) <= timezone.now():
        messages.error(request, _("Choose a time to come."))
        return redirect("patches:index")
    due, count = timezone.make_aware(due), 0
    try:
        params = jobs.get_kind("patches.install").normalize({"state": 0, "which": request.POST.get("which", ""), "names": request.POST.getlist("patch")})
    except OperationError as error:
        messages.error(request, str(error))
        return redirect("patches:index")
    for state in states:
        if state.compute_id:
            messages.error(request, _("%(host)s is a host: use Rolling maintenance of its cluster, which moves its VMs away first.") % {"host": state.compute.name})
            continue
        with audit(request, state.host, f"Patches of {state.name}", f"plan their installation for {timezone.localtime(due):%Y-%m-%d %H:%M}"):
            PatchPlan.objects.create(state=state, due=due, weekly="weekly" in request.POST, which=params["which"], names=params["names"],
                                     restart="restart" in request.POST, snapshot="snapshot" in request.POST, owner=request.user)
        count += 1
    if count:
        messages.success(request, ngettext("%(count)s installation is planned for %(when)s.", "%(count)s installations are planned for %(when)s.", count) % {
            "count": count, "when": f"{timezone.localtime(due):%Y-%m-%d %H:%M}"})
    return redirect("patches:index")


@superuser_only
@require_POST
def forget_plan(request, pk):
    plan = get_object_or_404(PatchPlan.objects.select_related("state__instance__compute"), pk=pk)
    with audit(request, plan.state.host, f"Patches of {plan.state.name}", "cancel their planned installation"):
        plan.delete()
    return redirect("patches:index")


@superuser_only
@require_POST
def install_patches(request):
    """Queues a job for each chosen system; those that cannot be patched now are told."""
    base, ids = request.POST.get("submission_key", ""), [pk for pk in request.POST.getlist("state") if pk.isdecimal() and len(pk) <= 18]
    if len(base) < 8 or len(base) > 40:
        return HttpResponse(status=400)
    queued, due = [], parse_datetime(request.POST.get("due", ""))
    states = PatchState.objects.select_related("instance__compute", "compute").exclude(instance=None, compute=None).filter(pk__in=ids[:500]).order_by("name")
    if request.POST.get("due"):
        return _plan(request, states, due)
    for state in states:
        name, key = (state.instance or state.compute).name, f"{base}-{state.pk}"
        params = {"which": request.POST.get("which", ""), "names": request.POST.getlist("patch"), "restart": "restart" in request.POST}
        try:
            queued.append(plans.submit(request.user, state, params, key, "snapshot" in request.POST))
        except Busy as busy:
            messages.error(request, f"{name}: {busy_message(busy, request.user)}")
        except (OperationError, libvirtError, jobs.SubmissionConflict) as error:
            messages.error(request, f"{name}: {error}")
    if len(queued) == 1:
        return redirect("operations:job", queued[0].pk)
    if queued:
        messages.success(request, _("%(count)s installations are queued. Two run at a time; the Jobs page follows them.") % {"count": len(queued)})
    elif not ids:
        messages.info(request, _("Choose at least one VM or host."))
    return redirect("patches:index")


@superuser_only
@require_POST
def acknowledge(request, pk):
    """Until another security patch is missing."""
    state = get_object_or_404(PatchState.objects.select_related("instance", "compute"), pk=pk)
    with audit(request, state.host, f"Patches of {state.name}", "acknowledge missing patches"):
        PatchState.objects.filter(pk=pk).update(accepted=state.sign)
    return redirect("attention")


@never_cache
@needs("manage_settings")
@require_GET
def settings(request):
    """The servers; without one, the form of the first."""
    counts = {row["server"]: row for row in PatchState.objects.values("server").annotate(systems=Count("pk"), known=Count("pk", filter=Q(instance__isnull=False) | Q(compute__isnull=False)))}
    servers = [{"server": server, "for": _told(server), **{key: counts.get(server.pk, {}).get(key, 0) for key in ("systems", "known")}} for server in PatchServer.objects.all()]
    return render(request, "patches/settings.html", {"servers": servers}) if servers else redirect("patches:add")


def _told(server):
    """In words, what a server is for"""
    if server.everything:
        return _("All VMs and hosts")
    names = [name or _("Default") for name in server.organizations] + [str(cluster) for cluster in server.clusters.all()] + [path for _pk, path in server.vm_groups]
    return named_few(names) or _("Nothing: choose what it is for")


@never_cache
@needs("manage_settings")
@require_http_methods(["GET", "POST"])
def server(request, pk=None):
    """The form of a server, or of another one."""
    row = get_object_or_404(PatchServer, pk=pk) if pk else None
    form = ServerForm(request.POST or None, instance=row)
    if request.method == "POST" and form.is_valid():
        with audit(request, None, f"Patch management {form.cleaned_data['name'] or form.cleaned_data['url']}", "change" if row else "add"), transaction.atomic():
            saved = form.save(commit=False)
            saved.asked, saved.error = True, ""
            saved.save()
            form.save_m2m()
        if "test" not in request.POST:
            messages.success(request, _("Saved."))
            return redirect("patches:settings")
        try:
            count = reader.test(saved)
        except PatchError as error:
            messages.error(request, _("Saved, but the server cannot be read: %(error)s") % {"error": error})
            return redirect("patches:server", saved.pk)
        messages.success(request, _("Saved. The server answered: the user sees %(count)s systems there.") % {"count": count})
        return redirect("patches:settings")
    return render(request, "patches/server.html", {"form": form, "server": row, "others": PatchServer.objects.exclude(pk=pk).exists()})


@superuser_only
@require_POST
def read_now(request):
    if PatchServer.objects.filter(enabled=True).update(asked=True):
        messages.success(request, _("The patches are read within a minute or two."))
    return redirect("patches:index")


@needs("manage_settings")
@require_POST
def remove(request, pk):
    row = get_object_or_404(PatchServer, pk=pk)
    with audit(request, None, f"Patch management {row}", "delete"):
        row.delete()
        if not PatchServer.objects.exists():
            Advisory.objects.all().delete()
    messages.success(request, _("The server and what was read from it are removed from the panel."))
    return redirect("patches:settings")
