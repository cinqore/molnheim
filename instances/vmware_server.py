"""VMs brought from a vCenter or an ESXi host that is connected in Administration. The server lends the disks of a shut-off VM for a while
(vsphere.Lease). The KVM host reads them from there, or the panel passes them on where the host has no way. From then on it is an import as of an
uploaded export (vmware.ImportVMware)."""
import logging
import re
import ssl
import threading
import time
from datetime import timedelta
from http.client import HTTPException
from urllib.parse import urlencode, urlsplit

from django import forms
from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import close_old_connections
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, gettext_noop
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from libvirt import libvirtError

from admin.decorators import needs, superuser_only
from appsettings.settings import app_settings
from computes.models import Compute
from logs.audit import audit
from molnheim.middleware import error_text, leave_panel, panel_steps
from operations import claims, jobs
from operations.alerts import alert
from operations.jobs import register, register_periodic
from operations.models import Operation
from operations.notify_forms import SecretField
from operations.utils import busy_message, say
from vrtManager import util
from vrtManager.create import wvmCreate

from . import vsphere
from .models import Instance, VMwareServer
from .own_vm import default_machine
from .vmware import MOST, SAFE, SHORT, BrokeOff, ImportForm, ImportVMware, ask, chosen_for_all, places_on, profile_of, vm_params

AT_ONCE = 20  # VMs of one import
KEPT = 300  # seconds that is kept what a server told of its VMs
EVERY, AGAIN, TOLD = timedelta(hours=1), timedelta(minutes=10), 2  # how often a server is asked, after one failure, and how many are told of
_looking = None  # the thread that asks
SHUTDOWN = 15 * 60  # seconds that a guest may take
TRIES = (15, 60, 180)  # seconds of rest before a disk whose copy broke off is read again
CHOICE = re.compile(rf"(\d{{1,9}}):({vsphere.REF.pattern}(?:,{vsphere.REF.pattern}){{0,{AT_ONCE - 1}}})")


class Choice:
    """The VMs of a server that were chosen for an import, as they stand in an address: key is "3:vm-12,vm-15"."""

    def __init__(self, key):
        found = CHOICE.fullmatch(key)
        self.server = VMwareServer.objects.filter(pk=found[1]).exclude(about="").first() if found else None
        if self.server is None:
            raise ValueError(key)
        self.key, self.vms = key, list(dict.fromkeys(found[2].split(",")))

    def on(self, compute):
        """The next step, with the host"""
        return reverse("instances:import_server_on", args=[self.key, compute.pk])


# -- asking the server -------------------------------------------------------

def connect(server):
    """Tries the server as it is saved, and notes what came of it: whether it let the panel in, or showed a certificate to approve."""
    changes = {"error": "", "offered": {}}
    try:
        with vsphere.Session(server) as session:
            changes["about"] = session.about[:200] or "VMware"
    except vsphere.Untrusted as error:
        changes["error"] = str(error)
        try:
            shown = vsphere.certificate_of(server.url)
            changes["offered"] = {**shown, "until": shown["until"].date().isoformat()}
        except vsphere.VsphereError as again:
            changes["error"] = str(again)
    except vsphere.VsphereError as error:
        changes["error"] = str(error)
    changes.update(tried_at=timezone.now(), failures=server.failures + 1 if changes["error"] else 0)
    for name, value in changes.items():
        setattr(server, name, value)
    server.save(update_fields=list(changes))
    return not server.error


def _look_all(servers):
    try:
        for server in servers:
            before = server.failures
            well = connect(server)
            if server.failures == TOLD or well and before >= TOLD:  # once is none: it may be restarting
                alert(say(gettext_noop("The VMware server %(name)s does not let the panel in") if not well else gettext_noop("The VMware server %(name)s lets the panel in again"), name=str(server)),
                      say(gettext_noop("VMware: %(error)s"), error=server.error) if not well else say(gettext_noop("VMs can be imported from it.")),
                      event="panel.vmware", resolved=well, path="/instances/vmware/")
    except Exception:
        logging.getLogger(__name__).exception("asking the VMware servers failed")
    finally:
        close_old_connections()


@register_periodic
def look():
    """Asks each server now and then, so that a changed password or certificate is not first seen at an import. In a thread: one that is off answers late."""
    global _looking
    now = timezone.now()
    due = [server for server in VMwareServer.objects.exclude(about="")
           if server.tried_at is None or now - server.tried_at >= (AGAIN if 0 < server.failures < TOLD else EVERY)]
    if due and not (_looking and _looking.is_alive()):
        _looking = threading.Thread(target=_look_all, args=(due,), name="vmware", daemon=True)
        _looking.start()


def _details(server, vms):
    """What the VMs have (vsphere.Session.details), as told in the last minutes"""
    keys = {vm: f"vmware:{server.pk}:{vm}" for vm in vms}
    known = cache.get_many(keys.values())
    if len(known) < len(vms):
        with vsphere.Session(server) as session:
            known = {keys[vm]: session.details(vm) for vm in vms}
        cache.set_many(known, KEPT)
    return [{**known[keys[vm]], "cards": known[keys[vm]]["cards"] or [""], "macs": known[keys[vm]]["macs"] or [""]} for vm in vms]


def _refusal(vm):
    """Why a VM cannot be imported, or "" """
    if vm["encrypted"]:
        return _("%(name)s is encrypted: decrypt it in VMware first") % {"name": vm["name"]}
    if not vm["disks"] or len(vm["disks"]) > MOST or len(vm["cards"]) > MOST:
        return _("%(name)s has no disk, or more than %(count)s disks or network cards") % {"name": vm["name"], "count": MOST}
    return ""


# -- the job -----------------------------------------------------------------

def _relayed(disk):
    """A disk in the pieces that the host's script takes (vmware_disk.pieces), read by the panel"""
    place = urlsplit(disk["url"])
    connection = vsphere.Connection(place.hostname, place.port or 443, disk["print"], timeout=180)
    try:
        connection.request("GET", place.path + (f"?{place.query}" if place.query else ""), headers={"Cookie": disk["cookie"]} if disk["cookie"] else {})
        answer = connection.getresponse()
        if answer.status != 200:
            raise vsphere.VsphereError(f"{place.hostname}: HTTP {answer.status}")
        told, got = answer.length, 0
        while part := answer.read(1 << 20):
            got += len(part)
            yield len(part).to_bytes(4, "big") + part
        if told is not None and got != told:
            raise vsphere.VsphereError(_("The server ended the copy"))
        yield bytes(4)
    except (OSError, HTTPException, ssl.SSLError) as error:
        raise vsphere.VsphereError(str(error) or type(error).__name__) from None
    finally:
        connection.close()


@register
class ImportFromServer(ImportVMware):
    """Brings a VM from a vCenter or an ESXi host. There it is only shut down, if that was asked for, and its disks are read: it stays as it was.
    One that was shut down for an import that fails is started there again."""

    name = "instance.import_server"
    label = gettext_noop("Import VM from VMware")

    def came_from(self, raw):
        vm = str(raw["vm"])
        if not vsphere.REF.fullmatch(vm):
            raise ValueError(vm)
        return {"server": int(raw["server"]), "vm": vm, "used": int(raw.get("used") or 0), "shut_down": raw.get("shut_down") is True,
                "disk_keys": [str(key) for key in raw["disk_keys"]]}

    def check_source(self, params):
        if not VMwareServer.objects.filter(pk=params["server"]).exclude(about="").exists():
            raise util.OperationError(gettext_noop("The VMware server is no longer connected"))

    def weight(self, params):
        return max(1, params["used"])

    def claim(self, params):
        return f"vmware-vm:{params['server']}:{params['vm']}"

    def made(self, params):
        """The VM stays in VMware, shut down: to delete it there is for who knows that the new one works."""

    def run(self, op, ctx):
        try:
            return super().run(op, ctx)
        except BaseException:
            if op.intent.get("shut_down"):
                try:
                    made = self._defined(self._connection(op), op)
                except libvirtError as error:  # the host is gone: the new VM may be there, and two never run
                    self._left_off(op, error)
                else:
                    if not made:
                        self._on_again(op)
            raise

    def reconcile(self, op):
        outcome = super().reconcile(op)
        if op.intent.get("shut_down") and outcome.state in (Operation.FAILED, Operation.CANCELLED):  # the worker stopped before it could
            self._on_again(op)
        return outcome

    @staticmethod
    def _connection(op):
        compute = Compute.objects.get(pk=op.params["compute"])
        return wvmCreate(compute.hostname, compute.login, compute.type)

    @staticmethod
    def _on_again(op):
        """Starts the VM that was shut down for nothing. It never hides why the import failed: what goes wrong here is told apart."""
        try:
            with vsphere.Session(VMwareServer.objects.get(pk=op.params["server"])) as session:
                if session.state(op.params["vm"]) == "off":
                    session.power_on(op.params["vm"])
        except (vsphere.VsphereError, VMwareServer.DoesNotExist) as error:
            ImportFromServer._left_off(op, error)

    @staticmethod
    def _left_off(op, error):
        alert(say(gettext_noop("%(name)s is still shut down in VMware"), name=op.params["source"]),
              say(gettext_noop("Its import did not succeed, and the panel could not start it there again: %(error)s"), error=str(error)), vm_name=op.params["name"])

    def bring(self, op, ctx, compute, staged, stop_if_cancelled):
        had = {}  # the size of each disk that is here whole, by its number: another try goes on with the others
        for rest in (*TRIES, None):
            try:
                with vsphere.Session(VMwareServer.objects.get(pk=op.params["server"])) as session:
                    self._off(session, op, ctx, stop_if_cancelled)
                    ctx.set_phase(gettext_noop("Copying the disks from VMware"))
                    with session.export(op.params["vm"]) as lease:
                        self._copy(lease, op, ctx, compute, staged, stop_if_cancelled, had)
                break
            except (vsphere.VsphereError, BrokeOff) as error:
                if rest is None or isinstance(error, (vsphere.Fault, vsphere.Untrusted)) or not op.intent.get("copying"):
                    if isinstance(error, BrokeOff):
                        raise
                    raise util.OperationError(gettext_noop("VMware: %(error)s"), error=str(error)) from error
            ctx.set_phase(gettext_noop("The copy broke off: it goes on soon"))
            until = time.monotonic() + rest
            while time.monotonic() < until:
                stop_if_cancelled()
                time.sleep(min(2, rest))
        return [f"{staged}/{name}" for name in op.params["source_disks"]]

    @staticmethod
    def _off(session, op, ctx, stop_if_cancelled):
        """The VM has to be off: a running one's disks are not lent."""
        vm = op.params["vm"]
        state = session.state(vm)
        if state == "on" and op.params["shut_down"] and not op.intent.get("copying"):  # one started since has other disks than those copied already
            ctx.set_phase(gettext_noop("Shutting the VM down in VMware"))
            ctx.record_intent(shut_down=True)
            session.shut_down(vm)
            for _look in range(SHUTDOWN // 5):
                stop_if_cancelled()
                if (state := session.state(vm)) == "off":
                    break
                time.sleep(5)
            else:
                raise util.OperationError(gettext_noop("The VM did not shut down in VMware within 15 minutes"))
        if state != "off":
            raise util.OperationError(gettext_noop("The VM runs or is suspended in VMware: shut it down there first"))

    def _copy(self, lease, op, ctx, compute, staged, stop_if_cancelled, had):
        names, keys = op.params["source_disks"], op.params["disk_keys"]
        if len(lease.disks) != len(names):
            raise util.OperationError(gettext_noop("VMware gives %(given)s of the VM's %(all)s disks. One that is a whole LUN (RDM) or an independent disk cannot be exported."),
                                      given=len(lease.disks), all=len(names))
        known = {disk["key"]: disk for disk in lease.disks}
        # by the controller and place they have; where the server calls them otherwise, in its order, which is the VM's too
        disks = [known[key] for key in keys] if set(known) == set(keys) else lease.disks
        weight = self.weight(op.params)
        ctx.record_intent(copying=True)
        for number, (name, disk) in enumerate(zip(names, disks)):
            if number in had:
                continue
            got, before = 0, sum(had.values())

            def at_copy(now, before=before):
                nonlocal got
                stop_if_cancelled()
                got = got if now is None else now
                # how much it will be is a guess: what the disks take there
                ctx.record_intent(done=min(before + got, weight)) if now is not None else None
                lease.keep(100 * (before + got) / weight)

            stop_if_cancelled()
            file = {"folder": staged, "name": name}
            answer = ask(compute, {"do": "fetch", **file, **disk}, self.time_limit, at_copy)
            if not answer["reached"]:  # only the panel has a way to the server
                answer = ask(compute, {"do": "pieces", **file}, self.time_limit, at_copy, body=_relayed(disk))
            if answer.get("broken"):
                raise BrokeOff(gettext_noop("The copy broke off: %(error)s"), error=answer["broken"])
            had[number] = answer["size"]


# -- Administration ----------------------------------------------------------

class ServerForm(forms.ModelForm):
    password = SecretField(label=gettext_lazy("Password"))

    class Meta:
        model = VMwareServer
        fields = ["name", "url", "username", "password"]
        labels = {"name": gettext_lazy("Name"), "url": gettext_lazy("Address"), "username": gettext_lazy("User")}
        help_texts = {"name": gettext_lazy("Tells several servers apart. Empty: its address."), "url": gettext_lazy("Of the vCenter or the ESXi host, such as https://vcenter.example.com"),
                      "username": gettext_lazy("Such as administrator@vsphere.local, or root of an ESXi host. It needs the right to see the VMs and to export them (vApp › Export), and to shut them down if the panel is to do that.")}
        widgets = {"username": forms.TextInput(attrs={"autocomplete": "off"}), "url": forms.TextInput(attrs={"inputmode": "url"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.saved = (self.instance.url, self.instance.password)
        self.initial.pop("password", None)
        if self.instance.password:
            self.fields["password"].widget.attrs["placeholder"] = _("Saved. Leave empty to keep it.")

    def clean_url(self):
        url = self.cleaned_data["url"].strip()
        try:
            parts = urlsplit(url if "://" in url else "https://" + url)
            port = parts.port
        except ValueError:
            parts = None
        if not parts or parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValidationError(_("Enter an address that starts with https://"))
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        return f"https://{host}" + (f":{port}" if port else "")

    def clean(self):
        data = super().clean()
        url, password = self.saved
        if not data.get("password") and "password" not in self.errors:
            if password and url != data.get("url"):  # the saved one is not sent to another server
                self.add_error("password", _("Enter the password again: the address is another one."))
            elif not password:
                self.add_error("password", self.fields["password"].error_messages["required"])
            data["password"] = password
        return data

    def save(self, commit=True):
        if self.saved[0] != self.instance.url:  # what was approved, and told, was of another server
            self.instance.fingerprint, self.instance.about = "", ""
        return super().save(commit)


def _forget(server):
    cache.delete(f"vmware:{server.pk}")


@never_cache
@needs("manage_settings")
@require_GET
def servers(request):
    """The servers; without one, the form of the first."""
    rows = VMwareServer.objects.all()
    return render(request, "instances/vmware_servers.html", {"servers": rows}) if rows else redirect("instances:vmware_server_new")


@never_cache
@needs("manage_settings")
@require_http_methods(["GET", "POST"])
def server(request, pk=None):
    row = get_object_or_404(VMwareServer, pk=pk) if pk else None
    form = ServerForm(request.POST or None, instance=row)
    if request.method == "POST" and form.is_valid():
        with audit(request, None, f"VMware {form.cleaned_data['name'] or form.cleaned_data['url']}", "change" if row else "add"):
            saved = form.save()
        return _tried(request, saved)
    return render(request, "instances/vmware_server.html", {"form": form, "server": row, "others": VMwareServer.objects.exclude(pk=pk).exists()})


def _tried(request, row):
    _forget(row)
    onward = "?import=1" if "import" in request.GET else ""  # come from an import, which goes on with the server
    if connect(row):
        messages.success(request, _("Connected to %(server)s.") % {"server": row.about})
        if onward:
            return redirect(f"{reverse('instances:import_server')}?server={row.pk}" + ("&panel=1" if getattr(request, "own_panel", False) else ""))
        return redirect("instances:vmware_servers")
    if not row.offered:
        messages.error(request, _("Saved, but the server cannot be used: %(error)s") % {"error": row.error})
    return redirect(reverse("instances:vmware_server", args=[row.pk]) + onward)


@needs("manage_settings")
@require_POST
def approve(request, pk):
    """Takes the certificate that was shown, and no other."""
    row = get_object_or_404(VMwareServer, pk=pk)
    wanted = request.POST.get("fingerprint", "")
    if not wanted or wanted != row.offered.get("fingerprint"):
        messages.error(request, _("The server shows another certificate now: look at it again."))
        return redirect("instances:vmware_server", pk)
    with audit(request, None, f"VMware {row}", f"approve certificate {wanted}"):
        row.fingerprint = wanted
        row.save(update_fields=["fingerprint"])
    return _tried(request, row)


@needs("manage_settings")
@require_POST
def remove(request, pk):
    row = get_object_or_404(VMwareServer, pk=pk)
    with audit(request, None, f"VMware {row}", "delete"):
        row.delete()
    messages.success(request, _("The server is removed from the panel. Nothing changed on it."))
    return redirect("instances:vmware_servers")


# -- the steps of an import --------------------------------------------------

def _onward(request):
    """What the address says of where the VM is to be, for the next steps"""
    query = request.GET.copy()
    for name in ("server", "vm", "new", "vmware", "panel"):
        query.pop(name, None)
    return query


@superuser_only
@panel_steps
@never_cache
@require_GET
def choose(request):
    """The first step: the VMs of a connected server. The host comes next, or the one asked for."""
    found = list(VMwareServer.objects.exclude(about=""))
    row = next((row for row in found if str(row.pk) == request.GET.get("server")), found[0] if found else None)
    if row and (vms := request.GET.getlist("vm")):
        try:
            choice = Choice(f"{row.pk}:{','.join(vms)}")
        except ValueError:
            messages.error(request, _("Choose 1 to %(count)s VMs.") % {"count": AT_ONCE})
        else:
            onward = _onward(request)
            if request.in_panel:
                onward["panel"] = "1"
            host = onward.pop("host", [""])[0]
            compute = Compute.objects.filter(pk=host).first() if host.isdecimal() else None
            address = choice.on(compute) + "?" if compute else f"{reverse('instances:index')}?{urlencode({'new': 1, 'vmware': choice.key})}&"
            return redirect(address + onward.urlencode())
    return render(request, "instances/import_server.html", {"servers": found, "server": row, "onward": _onward(request), "most": AT_ONCE})


@superuser_only
@never_cache
@require_GET
def vms(request, pk):
    """The server's VMs, asked now or some minutes ago (?again=1: now)"""
    row = get_object_or_404(VMwareServer.objects.exclude(about=""), pk=pk)
    found, problem = None if "again" in request.GET else cache.get(f"vmware:{row.pk}"), ""
    if found is None:
        try:
            with vsphere.Session(row) as session:
                found = session.vms()
            cache.set(f"vmware:{row.pk}", found, KEPT)
        except vsphere.VsphereError as error:
            found, problem = [], str(error)
    return render(request, "instances/import_server_vms.html", {"vms": found, "problem": problem, "server": row})


class ServerImportForm(forms.Form):
    """One form for one VM or several: what each is called and has, and what holds for all. guests: as vsphere.Session.details tells"""
    storage, drivers, start = (ImportForm.base_fields[name] for name in ("storage", "drivers", "start"))
    keep_mac = forms.BooleanField(label=gettext_lazy("Keep the MAC addresses"), required=False, initial=True, help_text=gettext_lazy(
        "The DHCP server then gives the same address. Never run both VMs at once. Without it, each card gets a new one."))
    shut_down = forms.BooleanField(label=gettext_lazy("Shut the running ones down in VMware first"), required=False,
                                   help_text=gettext_lazy("Their guests are asked to, which takes VMware Tools. They stay off there."))
    EACH = ("name", "guest_profile", "vcpu", "memory", "firmware")

    def __init__(self, *args, guests, pools, networks, firmwares, **kwargs):
        super().__init__(*args, **kwargs)
        self.guests, self.nets = guests, {}
        self.fields["storage"].choices = ImportForm(pools=pools, networks=networks, firmwares=firmwares, cards=()).fields["storage"].choices
        if not any(guest["state"] == "on" for guest in guests):
            del self.fields["shut_down"]
        for number, guest in enumerate(guests):
            wanted = "UEFI Secure Boot" if guest["secure"] else "UEFI" if guest["uefi"] else "BIOS"
            guest["lacks"] = "" if wanted in firmwares else wanted
            profile = next((profile for profile in map(profile_of, filter(None, guest["guest"])) if profile != "linux"), "linux")
            name = re.sub(r"[^a-zA-Z0-9._-]+", "-", guest["name"]).strip("-.")[:64] or "imported"
            for field, first in zip(self.EACH, (name, profile, guest["vcpu"], max(64, guest["memory"]), wanted if wanted in firmwares else None)):
                own = ImportForm(pools=pools, networks=networks, firmwares=firmwares, cards=()).fields[field]
                own.initial = first
                self.fields[f"{field}{number}"] = own
        for number, name in enumerate(dict.fromkeys(card for guest in guests for card in guest["cards"])):
            self.nets[name] = f"network{number}"
            self.fields[f"network{number}"] = forms.ChoiceField(label=name or _("Network of card %(number)s") % {"number": number + 1}, choices=[(net, net) for net in networks],
                                                                initial=name if name in networks else None)

    def clean(self):
        data = super().clean()
        names = [data.get(f"name{number}") for number in range(len(self.guests))]
        taken = set(Instance.objects.filter(name__in=[name for name in names if name]).values_list("name", flat=True))
        for number, name in enumerate(names):
            if name and (name in taken or names.index(name) != number):
                self.add_error(f"name{number}", _("There is already a VM of that name"))
        if "shut_down" in self.fields and not data.get("shut_down"):
            self.add_error("shut_down", _("Tick this, or shut them down in VMware yourself and choose them again."))
        return data

    def rows(self):
        """[(guest, {field: its bound field})]"""
        return [(guest, {name: self[f"{name}{number}"] for name in self.EACH}) for number, guest in enumerate(self.guests)]

    def network_fields(self):
        return [self[field] for field in self.nets.values()]

    def of(self, number):
        """What one VM has, as vmware.vm_params takes it"""
        data = self.cleaned_data
        return {**{name: data[f"{name}{number}"] for name in self.EACH}, **{name: data[name] for name in ("storage", "drivers", "start")}}


@superuser_only
@panel_steps
@never_cache
@require_http_methods(["GET", "POST"])
def bring(request, key, compute_id):
    """The VMs as VMware has them, to change before they are made here."""
    compute = get_object_or_404(Compute, pk=compute_id)
    try:
        choice = Choice(key)
    except ValueError:
        raise Http404 from None
    context, made = {"compute": compute, "upload": choice}, []
    try:
        compute.refuse_new_vms()
        conn = wvmCreate(compute.hostname, compute.login, compute.type)
        if request.method == "GET":
            cache.delete_many([f"vmware:{choice.server.pk}:{vm}" for vm in choice.vms])  # whether they run may have changed
        guests = _details(choice.server, choice.vms)
        if refusals := list(filter(None, map(_refusal, guests))):
            raise util.OperationError("%(why)s", why=". ".join(refusals))
        arch = app_settings.INSTANCE_ARCH_DEFAULT_TYPE
        form = ServerImportForm(request.POST or None, guests=guests, pools=places_on(compute, conn), networks=sorted(conn.get_networks()),
                                firmwares=conn.get_firmwares(arch, default_machine(conn, arch)), initial={"drivers": SAFE})
        context.update(form=form, total=sum(disk["size"] for guest in guests for disk in guest["disks"]), used=sum(guest["used"] for guest in guests),
                       tpm=[guest["name"] for guest in guests if guest["tpm"]])
        if form.is_valid():
            ask(compute, {"do": "ready", "folder": conn.file_pools()[form.cleaned_data["storage"]][1]}, SHORT)  # refused here, not after the copy
            shared = chosen_for_all(request, compute)
            sent = request.POST.get("submission_key", "")
            for number, guest in enumerate(guests):
                disks = [{"name": f"disk-{place}.vmdk", "size": disk["size"]} for place, disk in enumerate(guest["disks"])]
                op = jobs.submit("instance.import_server", request.user, {
                    **vm_params(compute, conn, form.of(number), [form.cleaned_data[form.nets[card]] for card in guest["cards"]], disks,
                                guest["macs"] if form.cleaned_data["keep_mac"] else ()), **shared,
                    "server": choice.server.pk, "vm": guest["id"], "used": guest["used"], "disk_keys": [disk["key"] for disk in guest["disks"]],
                    "shut_down": guest["state"] == "on", "source": guest["name"]}, f"{sent[:60]}-{number}" if number else sent)
                made.append(op)
                jobs.remember_job(request, op)
    except claims.Busy as busy:
        messages.error(request, busy_message(busy, request.user))
    except (util.OperationError, vsphere.VsphereError, libvirtError, jobs.SubmissionConflict, OSError) as err:
        messages.error(request, str(err) if isinstance(err, vsphere.VsphereError) else error_text(request, err))
    if made:
        if len(made) < len(choice.vms):  # the message above says why
            messages.warning(request, _("%(made)s of %(all)s VMs are queued.") % {"made": len(made), "all": len(choice.vms)})
        elif len(made) > 1:
            messages.success(request, _("%(count)s VMs are queued. They are imported one after another.") % {"count": len(made)})
        return leave_panel(request, reverse("operations:job", args=[made[0].pk]) if len(choice.vms) == 1 else reverse("operations:jobs"))
    return render(request, "instances/import_server_on.html", context)
