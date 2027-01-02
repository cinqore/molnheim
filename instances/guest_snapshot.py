"""Snapshots that a VM asks for itself, before an upgrade for example: with a token that is good for that, of that VM, and nothing else. The VM keeps it in
/etc/molnheim-snapshot.conf, written by cloud-init or by hand, and runs molnheim-snapshot (guest/molnheim-snapshot). Of the token the panel keeps a hash."""
import hashlib
import re
import secrets
from datetime import timedelta
from pathlib import Path
from shlex import quote
from uuid import UUID, uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_not_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from libvirt import libvirtError

from admin.decorators import superuser_only
from logs.audit import audit_vm
from operations.utils import public_error_text
from operations import jobs
from operations.claims import Busy
from operations.models import Operation
from operations.utils import words

from .models import GuestToken, Instance

MOST = 5  # snapshots that a VM may have taken itself and still has
RESTS = timedelta(minutes=1)  # between two
COMMAND, CONF = "/usr/local/bin/molnheim-snapshot", "/etc/molnheim-snapshot.conf"
SCRIPT = Path(__file__).parent / "guest" / "molnheim-snapshot"
BY = "VM"  # who its jobs are by


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def new():
    return secrets.token_urlsafe(32)


def keep(vm, user, token):
    """Makes it the VM's token; the one before is good no more."""
    GuestToken.objects.update_or_create(instance=vm, defaults={"digest": _digest(token), "created_by": user, "created_at": timezone.now(), "used_at": None})


def conf(panel, token):
    """The configuration in the VM; panel: the address of the panel, as the browser had it"""
    return f"url={quote(panel.rstrip('/') + reverse('instances:guest_snapshot'))}\ntoken={quote(token)}\n"


def first_start(panel, token):
    """The files that cloud-init writes"""
    return [{"path": COMMAND, "permissions": "0755", "content": SCRIPT.read_text()}, {"path": CONF, "permissions": "0600", "content": conf(panel, token)}]


def origin(request):
    return f"{request.scheme}://{request.get_host()}"


# -- what the VM asks --------------------------------------------------------

def _plain(text, status=200):
    return HttpResponse(" ".join(text.split()) + "\n", content_type="text/plain; charset=utf-8", status=status)


def _vm(request):
    """The token's row, or None. A clone has the token of the VM it was made of: it is not that VM."""
    found = re.fullmatch(r"Bearer ([A-Za-z0-9_-]{20,100})", request.headers.get("Authorization", ""))
    return GuestToken.objects.select_related("instance__compute", "created_by").filter(digest=_digest(found[1])).first() if found else None


def _is_it(request, vm):
    try:
        return UUID(request.headers.get("X-Machine", "")) == UUID(vm.uuid)
    except ValueError:
        return False


@csrf_exempt
@login_not_required
@never_cache
@require_POST
def take(request):
    """Queues the snapshot. The answer is one line: "working <job>", or "failed <why>"."""
    row = _vm(request)
    if row is None:
        return _plain("failed The token is not good: make a new one on the VM's Snapshots page", 401)
    vm = row.instance
    if not _is_it(request, vm):
        return _plain("failed The token is of another VM: a clone needs its own", 403)
    now = timezone.now()
    if not GuestToken.objects.filter(pk=row.pk).exclude(used_at__gt=now - RESTS).update(used_at=now):
        return _plain("failed One snapshot a minute is the most", 429)
    name = request.POST.get("name", "")
    try:
        there = set(vm.proxy.instance.snapshotListNames(0))
        if sum(one in there for one in row.names) >= MOST:
            return _plain(f"failed The VM has {MOST} snapshots that it took itself: delete one in the panel first", 409)
        op = jobs.submit("snapshot.create", jobs.standing_in(row.created_by), {"instance": vm.pk, "name": name, "description": "Taken by the VM itself", "external": True,
                                                                              "quiesce": bool(vm.guest_agent_ready)}, f"guest-{uuid4().hex}", by=BY)
    except Busy:
        return _plain("failed Another job works on the VM: try again later", 409)
    except (libvirtError, jobs.SubmissionConflict) as error:
        return _plain(f"failed {words(public_error_text(error)) if isinstance(error, libvirtError) else error}", 409)
    row.names = [*[one for one in row.names if one != name][-49:], name]  # those deleted since too: one still queued is not there either
    row.save(update_fields=["names"])
    return _plain(f"working {op.pk}", 202)


@login_not_required
@never_cache
@require_GET
def state(request, job):
    """How the VM's own snapshot goes: "working <job>", "taken <name>" or "failed <why>"."""
    row = _vm(request)
    op = Operation.objects.filter(pk=job, kind="snapshot.create", username=BY, params__instance=row.instance_id).first() if row else None
    if op is None:
        return _plain("failed The job is not there", 404)
    if op.state in Operation.ACTIVE:
        return _plain(f"working {op.pk}")
    if op.state == Operation.SUCCEEDED:
        return _plain(f"taken {op.params['name']}")
    return _plain("failed The snapshot was not taken: the panel's Jobs page says why")


@login_not_required
@require_GET
def command(request):
    return HttpResponse(SCRIPT.read_text(), content_type="text/plain; charset=utf-8")


# -- the page of a VM --------------------------------------------------------

@superuser_only
@never_cache
@require_http_methods(["GET", "POST"])
def token(request, pk):
    """Makes the VM's token, and shows it once with what to run in the VM; or takes it back."""
    vm = get_object_or_404(Instance.objects.select_related("compute"), pk=pk, is_template=False)
    made = ""
    if request.method == "POST":
        if "remove" in request.POST:
            with audit_vm(request, vm, "take back the token for its own snapshots"):
                GuestToken.objects.filter(instance=vm).delete()
            messages.success(request, _("The VM can take no snapshots itself any more."))
            return redirect("instances:guest_token", pk)
        with audit_vm(request, vm, "make a token for its own snapshots"):
            keep(vm, request.user, made := new())
    panel = origin(request)
    return render(request, "instances/guest_token.html", {
        "instance": vm, "row": GuestToken.objects.filter(instance=vm).first(), "most": MOST, "plain": panel.startswith("http:"), "command": COMMAND,
        "steps": f"curl -fsS -o {COMMAND} {quote(panel + reverse('instances:guest_command'))}\nchmod 755 {COMMAND}\n(umask 077; cat > {CONF} <<'END'\n{conf(panel, made)}END\n)" if made else ""})
