"""A VM made from an export of VMware: an OVA, an OVF or a VMDK that the browser uploaded (vmware_upload). The job sends it to the host over SSH,
where it is converted (vmware_disk); nothing is installed there but qemu-img, which every KVM host has. The VM is then made as any other
(jobs.CreateInstance)."""
import json
import logging
import re
import select
import subprocess
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from shlex import quote
from urllib.parse import urlencode
from uuid import UUID

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, gettext_noop
from django.views.decorators.http import require_http_methods
from libvirt import VIR_ERR_NO_DOMAIN, libvirtError
from lxml import etree

from admin.decorators import superuser_only
from appsettings.settings import app_settings
from computes.models import Cluster, Compute
from computes.remote import ssh
from logs.audit import write
from molnheim.middleware import error_text, leave_panel, panel_steps
from molnheim.common_tags import binary_size
from operations import claims, jobs
from operations.jobs import Cancelled, register
from operations.models import Claim, Operation
from operations.utils import busy_message, said, say
from storages.models import managed_pool
from vmbackups.models import BackupTargetPool
from vrtManager import util
from vrtManager.connection import CONN_SSH
from vrtManager.create import wvmCreate

from . import vmware_upload
from .models import Instance, VMwareUpload
from .setup import tag_names
from .forms import GUEST_PROFILES
from .jobs import CreateInstance, _import_names
from .own_vm import default_machine, own_params
from .utils import in_mib
from .vmware_disk import STAGED

SHORT = 90  # seconds for an answer that takes no work
MOST = 16  # disks and network cards
SAFE, VIRTIO = "safe", "virtio"
NOBODY = str(UUID(int=0))  # in an address that a script completes with the upload's key


# -- the host ----------------------------------------------------------------

class BrokeOff(util.OperationError):
    """A copy ended before its end: another may not."""


def _command(compute):
    script = quote(Path(__file__).with_name("vmware_disk.py").read_text(encoding="utf-8"))
    run = f"python3 -c 'import sys; sys.exit(exec(sys.argv[1]))' {script}"
    shell = f'export LC_ALL=C PATH="$PATH:/usr/sbin:/sbin"; if [ "$(id -u)" = 0 ]; then exec {run}; else exec sudo -n {run}; fi'
    if compute.type != CONN_SSH:
        return ["sh", "-c", shell]
    try:
        return [*ssh(compute)[:-2], f"exec sh -c {quote(shell)}"]
    except ValidationError as err:
        raise util.OperationError(gettext_noop("The host's address or login is not valid")) from err


def _parts(path):
    with open(path, "rb") as source:
        while part := source.read(1 << 20):
            yield part


def _send(process, body, gone, wrong):
    """Writes the file, or the parts, after the request, until they end or the work does (gone). wrong: what ended them"""
    try:
        for part in _parts(body) if isinstance(body, Path) else body:
            piece = memoryview(part)
            while piece and not gone.is_set():
                piece = piece[process.stdin.write(piece):]
            if gone.is_set():
                return
    except OSError:
        pass  # the host ended it, and says why
    except Exception as err:  # of the parts
        wrong.append(err)
        process.stdin.close()


def ask(compute, data, seconds, at_progress=None, body=None):
    """The host's answer to a request. at_progress(number or None) is called at least each two seconds and may raise: the host then stops.
    body: a file of the panel, or the parts of something, sent after the request."""
    until = time.monotonic() + seconds
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(_command(compute), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, bufsize=0)
        sender, gone, wrong = None, threading.Event(), []
        try:
            try:
                process.stdin.write(json.dumps(data).encode() + b"\n")
            except BrokenPipeError:
                pass  # its error says why
            if body:
                sender = threading.Thread(target=_send, args=(process, body, gone, wrong), daemon=True)
                sender.start()
            text = b""
            while True:
                if time.monotonic() > until:
                    raise util.OperationError(gettext_noop("The host did not finish in time"))
                percent = None
                if select.select([process.stdout], [], [], 2)[0]:
                    chunk = process.stdout.read(65536)
                    if not chunk:
                        break
                    text += chunk
                    *lines, text = text.split(b"\n")
                    for line in lines:
                        if line.startswith(b"@reply "):
                            reply = json.loads(line[7:])
                            if wrong:
                                raise BrokeOff(gettext_noop("The copy broke off: %(error)s"), error=str(wrong[0]))
                            if reply["return"] != "success":
                                raise util.OperationError(gettext_noop("%(host)s: %(error)s"), host=compute.name, error=reply["message"])
                            return reply
                        if line.startswith(b"@progress "):
                            percent = int(line[10:])
                if at_progress:
                    at_progress(percent)
            process.wait(10)
        finally:
            gone.set()
            if sender and sender.is_alive():
                process.kill()  # it may wait for the host to read; the host sees the end, and stops
                sender.join()
            process.stdin.close()  # the host stops what it still does
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            process.stdout.close()
        errors.seek(0)
        said = errors.read(4096).decode("utf-8", "replace").strip().splitlines()
    if any("sudo" in line for line in said):
        raise util.OperationError(gettext_noop("The panel's SSH user on the host must be root, or allowed to run python3 by sudo without a password"))
    raise util.OperationError(gettext_noop("The host could not be asked over SSH: %(err)s"), err=said[-1] if said else process.returncode)


# -- what an OVF says --------------------------------------------------------

def _under(node, name):
    return node.xpath(".//*[local-name()=$name]", name=name)


def _attribute(node, name):
    return next((value for key, value in node.attrib.items() if etree.QName(key).localname == name), "")


def _unit(text):
    """Bytes of an OVF's unit: "byte * 2^20", "MegaBytes" or nothing, which is MiB for memory."""
    text = (text or "").replace(" ", "").lower()
    if found := re.fullmatch(r"bytes?\*2\^(\d{1,2})", text):
        return 2 ** int(found[1])
    return {"bytes": 1, "byte": 1, "kilobytes": 2**10, "kb": 2**10, "gigabytes": 2**30, "gb": 2**30}.get(text, 2**20)


def _number(text, default):
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return default


def profile_of(kind):
    """The operating system (GUEST_PROFILES) an OVF's words mean."""
    kind = kind.lower().replace(" ", "")
    if "win" in kind and "darwin" not in kind:
        return "windows2025" if "2025" in kind else "windows2022" if "2022" in kind or "2019srvnext" in kind else "windows"
    known = dict(GUEST_PROFILES)
    for word, start in ((r"sles|suselinuxenterprise(?:server)?", "sles"), (r"rhel|redhatenterpriselinux", "rhel")):
        if found := re.search(rf"(?:{word})_?(\d+)", kind):
            if start + found[1] in known:
                return start + found[1]
    return "linux"


def described(text):
    """{name, vcpu, memory (MiB), cards: [their networks], disks: [the files, in order], profile, uefi, secure} of an OVF; {} without one."""
    if not text:
        return {}
    try:
        root = etree.fromstring(text.encode(), etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError as err:
        raise util.OperationError(gettext_noop("The OVF cannot be read: %(error)s"), error=str(err)) from err
    systems = _under(root, "VirtualSystem")
    if len(systems) != 1:
        raise util.OperationError(gettext_noop("The export has %(count)s VMs: export one at a time"), count=len(systems))
    system = systems[0]
    names = [node.text for node in system if etree.QName(node).localname == "Name" and node.text] if len(system) else []
    files = {_attribute(node, "id"): _attribute(node, "href") for node in _under(root, "File")}
    disks = {_attribute(node, "diskId"): files.get(_attribute(node, "fileRef"), "") for node in _under(root, "Disk")}
    found = {"name": names[0] if names else _attribute(system, "id"), "vcpu": 1, "memory": 1024, "cards": [], "disks": [], "profile": "linux", "uefi": False,
             "secure": False}
    for item in _under(system, "Item") + _under(system, "StorageItem") + _under(system, "EthernetPortItem"):
        told = {etree.QName(part).localname: (part.text or "").strip() for part in item if isinstance(part.tag, str)}
        kind, amount = told.get("ResourceType"), told.get("VirtualQuantity")
        if kind == "3":
            found["vcpu"] = max(1, _number(amount, 1))
        elif kind == "4":
            found["memory"] = max(64, _number(amount, 1024) * _unit(told.get("AllocationUnits")) // 2**20)
        elif kind == "10":
            found["cards"].append(told.get("Connection", ""))
        elif kind == "17":
            name = disks.get(told.get("HostResource", "").rpartition("/")[2])
            if name:
                found["disks"].append(name)
    for section in _under(system, "OperatingSystemSection"):
        told = [_attribute(section, "osType"), *(node.text or "" for node in _under(section, "Description"))]
        found["profile"] = next((profile for profile in map(profile_of, filter(None, told)) if profile != "linux"), "linux")
    for node in _under(system, "Config") + _under(system, "ExtraConfig"):
        key, value = _attribute(node, "key").lower(), _attribute(node, "value").lower()
        if key == "firmware":
            found["uefi"] = value == "efi"
        elif key.endswith("secureboot.enabled") or key.endswith("efisecurebootenabled"):
            found["secure"] = value == "true"
    found["cards"] = found["cards"][:MOST]
    return found


def look(upload):
    """What the export has: described(), with disks [{name, size}] in the VM's order; refuses one with a disk that cannot be converted."""
    try:
        told, source = vmware_upload.look(upload), vmware_upload.main_file([file["name"] for file in upload.files])
    except (ValueError, OSError, tarfile.TarError) as err:
        raise util.OperationError(gettext_noop("The export cannot be read: %(error)s"), error=str(err)) from err
    found = {"name": source.rpartition(".")[0], "vcpu": 2, "memory": 2048, "cards": [""], "profile": "linux", "uefi": False, "secure": False,
             **described(told["ovf"])}
    disks = {disk["name"]: disk for disk in told["disks"]}
    order = [name for name in dict.fromkeys(found.get("disks") or disks) if name]
    if not order or len(order) > MOST:
        raise util.OperationError(gettext_noop("The export has no disks, or more than %(count)s"), count=MOST)
    for name in order:
        if name not in disks:
            raise util.OperationError(gettext_noop("The disk %(name)s is missing from the export"), name=name)
        if "error" in disks[name]:
            raise util.OperationError(gettext_noop("%(name)s: %(error)s"), name=name, error=disks[name]["error"])
    found["disks"] = [disks[name] for name in order]
    found["name"] = re.sub(r"[^a-zA-Z0-9._-]+", "-", found["name"]).strip("-.")[:64] or "imported"
    return found


def _uploaded(params):
    """The upload of a job, whole"""
    upload = VMwareUpload.objects.filter(key=params["upload"]).first()
    if upload is None or not vmware_upload.complete(upload):
        raise util.OperationError(gettext_noop("The upload is gone or not complete: upload the export again"))
    return upload


def clean(compute, staged):
    try:
        ask(compute, {"do": "clean", "folder": staged}, SHORT)
    except (util.OperationError, OSError, ValueError) as err:
        logging.getLogger(__name__).warning("%s could not be deleted on %s: %s", staged, compute.name, err)


# -- the job -----------------------------------------------------------------

@register
class ImportVMware(CreateInstance):
    """Sends an uploaded export to the pool, converts its disks there, then makes the VM of them. A cancel until they are converted, and any
    failure, deletes what it wrote; the upload stays then, to try again. What comes from elsewhere has its own way there (vmware_server)."""

    name = "instance.import"
    label = gettext_noop("Import VM from VMware")
    cancellable = True
    progress_bytes = True  # of the files sent, then of the disks converted
    time_limit = 24 * 3600

    def normalize(self, raw):
        params = super().normalize({key: value for key, value in raw.items() if key not in ("source", "source_disks", "source_sizes")})
        count = len(raw["source_disks"])
        params.update(**self.came_from(raw), start=raw.get("start") is True, source=str(raw["source"]), source_disks=[str(name) for name in raw["source_disks"]],
                      source_sizes=[int(size) for size in raw.get("source_sizes", [])][:count], devices=params["devices"][:1] * count,
                      hdd_size=0, storage="", template="", iso="")
        # the volumes the disks become: the VM is made from them
        params["images"] = ",".join(f"{params['import_pool']}/{base}.qcow2" for base in _import_names(params))
        return params

    def came_from(self, raw):
        return {"upload": str(UUID(str(raw["upload"])))}

    def check_source(self, params):
        """Refuses what is not there any more."""
        _uploaded(params)

    def weight(self, params):
        """Bytes that the export takes"""
        return sum(file["size"] for file in _uploaded(params).files)

    def claim(self, params):
        return vmware_upload.claim_key(params["upload"])

    def validate(self, user, params):
        if not user.is_superuser:
            raise PermissionDenied
        self.check_source(params)
        super().validate(user, params)

    def plan(self, user, params):
        plan = super().plan(user, params)
        plan.claims[self.claim(params)] = Claim.EXCLUSIVE
        plan.intent["done"], plan.intent["total"] = 0, self.weight(params)
        return plan

    def precheck(self, op, ctx):
        super().precheck(op, ctx)
        self.check_source(op.params)

    def bring(self, op, ctx, compute, staged, stop_if_cancelled):
        """Puts the files of the export into the staged folder of the host; the path of the one that each disk is found with."""
        upload, before = _uploaded(op.params), 0
        ctx.set_phase(gettext_noop("Copying the export to the host"))
        for file in upload.files:
            def at_copy(got, before=before):
                stop_if_cancelled()
                if got is not None:
                    ctx.record_intent(done=before + got)

            stop_if_cancelled()
            ask(compute, {"do": "receive", "folder": staged, "name": file["name"], "size": file["size"]}, self.time_limit, at_copy,
                body=vmware_upload.folder(upload) / file["name"])
            before += file["size"]
        return [f"{staged}/{op.params['source']}"] * len(op.params["source_disks"])

    def made(self, params):
        """The VM is there: what it was made of is not needed any more."""
        for upload in VMwareUpload.objects.filter(key=params["upload"]):
            vmware_upload.discard(upload)

    def run(self, op, ctx):
        data = op.params
        compute = Compute.objects.get(pk=data["compute"])
        conn = wvmCreate(compute.hostname, compute.login, compute.type)
        pool, folder = conn.file_pools()[data["import_pool"]]
        staged = f"{folder}/{STAGED}{op.intent['uuid']}"
        made = []

        def stop_if_cancelled():
            op.refresh_from_db(fields=["cancel_requested"])
            if op.cancel_requested:
                raise Cancelled

        weight = self.weight(data)
        room = ask(compute, {"do": "ready", "folder": folder}, SHORT)["free"]
        if room < weight:
            raise util.OperationError(gettext_noop("The pool %(pool)s has no room for the export and its disks"), pool=data["import_pool"])
        try:
            ctx.record_intent(done=0, total=weight, staged=staged)
            sources = self.bring(op, ctx, compute, staged, stop_if_cancelled)
            sizes = [*data["source_sizes"], *[1] * len(data["source_disks"])]
            ctx.record_intent(done=0, total=max(1, sum(sizes[:len(data["source_disks"])])))
            ctx.set_phase(gettext_noop("Converting the disks"))
            before = 0
            for source, name, base, size in zip(sources, data["source_disks"], _import_names(data), sizes):
                def at_progress(percent, before=before, size=size):
                    stop_if_cancelled()
                    if percent is not None:
                        ctx.record_intent(done=before + size * percent // 100)

                stop_if_cancelled()
                made.append(f"{base}.qcow2")
                ask(compute, {"do": "convert", "source": source, "name": name, "target": f"{folder}/{base}.qcow2"}, self.time_limit, at_progress)
                before += size
            ctx.record_intent(done=before)
            clean(compute, staged)
            pool.refresh(0)
            stop_if_cancelled()
            ctx.set_phase(gettext_noop("Creating the VM"))
            # the disks are volumes of the pool now, and none is copied again
            op.params = {**data, "import_pool": ""}
            result = super().run(op, ctx)
        except BaseException:
            clean(compute, staged)
            if not self._defined(conn, op):
                pool.refresh(0)
                for name in set(made) & set(pool.listVolumes()):
                    pool.storageVolLookupByName(name).delete()
            raise
        finally:
            op.params = data
        self.made(data)
        return {**result, **self._start(op)} if data["start"] else result

    @staticmethod
    def _start(op):
        """The new VM is there either way: that it does not start is a warning of the job."""
        vm = Instance.objects.get(compute=op.intent["compute"], uuid=op.intent["uuid"])
        try:
            vm.compute.refuse_start(vm.proxy.instance)  # put in maintenance during the copy, or no room left
            vm.proxy.start()
        except (libvirtError, util.OperationError) as err:
            return {"warning": say(gettext_noop("The VM is imported, but did not start: %(error)s"), error=said(err))}
        write(op.username, vm.compute.name, vm.name, f"VM {vm.name}: power on after the import", True, op.client_ip, vm.uuid)
        return {}

    def reconcile(self, op):
        """The worker stopped: what it had sent goes, and so does the upload of a VM that was made."""
        outcome = super().reconcile(op)
        if op.intent.get("staged"):
            clean(Compute.objects.get(pk=op.params["compute"]), op.intent["staged"])
        if outcome.state == Operation.SUCCEEDED:
            self.made(op.params)
        return outcome

    @staticmethod
    def _defined(conn, op):
        """Whether the VM is there, or its host cannot tell: then its disks stay."""
        try:
            conn.wvm.lookupByUUIDString(op.intent["uuid"])
            return True
        except libvirtError as err:
            return err.get_error_code() != VIR_ERR_NO_DOMAIN

    def progress(self, op):
        return (op.intent.get("done", 0), op.intent["total"]) if op.intent.get("total") else None

    def cancel(self, op):
        """run sees the cancel within two seconds, while it converts."""

    def log_entry(self, op, state):
        host, uuid, vm, message = super().log_entry(op, state)
        return host, uuid, vm, message.replace("create", f"import from {op.params['source']}", 1)


# -- the page ----------------------------------------------------------------

class ImportForm(forms.Form):
    name = forms.RegexField(r"^[a-zA-Z0-9._-]+$", label=gettext_lazy("Name"), max_length=64, error_messages={
        "invalid": gettext_lazy("The name of the virtual machine must not contain any special characters")})
    guest_profile = forms.ChoiceField(label=gettext_lazy("Operating system"), choices=GUEST_PROFILES)
    vcpu = forms.IntegerField(label=gettext_lazy("vCPUs"), min_value=1, max_value=1024)
    memory = forms.IntegerField(label=gettext_lazy("Memory (MiB)"), min_value=64, max_value=64 * 2**20)
    firmware = forms.ChoiceField(label=gettext_lazy("Firmware"), help_text=gettext_lazy("As the VM had it in VMware, or it does not start."))
    storage = forms.ChoiceField(label=gettext_lazy("Storage pool for the disks"))
    start = forms.BooleanField(label=gettext_lazy("Start the VM when it is ready"), required=False)
    drivers = forms.ChoiceField(label=gettext_lazy("Disks and network cards"), initial=SAFE, choices=(
        (SAFE, gettext_lazy("SATA and e1000e: the guest starts as it is")), (VIRTIO, gettext_lazy("VirtIO: faster, the guest needs its drivers"))),
        help_text=gettext_lazy("Start with SATA when in doubt. Health tells later how to change to VirtIO."))

    def __init__(self, *args, pools, networks, firmwares, cards, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["storage"].choices = [(name, _("%(name)s · %(free)s free") % {"name": name, "free": binary_size(free)}) for name, free in pools]
        self.fields["firmware"].choices = [(name, name) for name in firmwares]
        self.cards = []
        for index, told in enumerate(cards):
            field = f"network{index}"
            self.fields[field] = forms.ChoiceField(label=_("Network of card %(number)s") % {"number": index + 1}, choices=[(name, name) for name in networks],
                                                   help_text=_("%(name)s in VMware") % {"name": told} if told else "")
            self.cards.append(field)

    def card_fields(self):
        return [self[field] for field in self.cards]


def group_of(compute, path):
    """The VM group of the form, and its cluster, as a job has them."""
    cluster = Cluster.of(compute)
    return {"vm_group": path[:80], "cluster_id": cluster.pk} if path and cluster else {}


def vm_params(compute, conn, data, networks, disks, macs=()):
    """The job's parameters of a VM: data as the form has them, networks of its cards, disks [{name, size}], macs of the cards, "" for a new one"""
    params = own_params(compute, None, conn, {
        "name": data["name"], "guest_profile": data["guest_profile"], "vcpu": data["vcpu"], "memory": data["memory"] / 1024, "hdd_size": 0, "storage": "",
        "networks": ",".join(networks), "iso": ""})
    virtio = data["drivers"] == VIRTIO
    models = conn.get_network_models(params["arch"])
    model = "virtio" if virtio else next((model for model in ("e1000e", "e1000", "virtio") if model in models), "virtio")
    buses = conn.get_disk_bus_types(params["arch"], params["machine"])
    bus = "virtio" if virtio else next((bus for bus in ("sata", "scsi", "ide") if bus in buses), "virtio")
    return {**params, "firmware": data["firmware"], "net_model": model, "mac": ",".join(macs) if any(macs) else "", "start": data["start"], "import_pool": data["storage"], "devices": [["disk", bus]],
            "source_disks": [disk["name"] for disk in disks], "source_sizes": [int(disk.get("size") or 0) for disk in disks]}


def places_on(compute, conn):
    """({pool that takes the disks: bytes free}, the names with the emptiest first)"""
    kept = set(BackupTargetPool.objects.filter(compute=compute).values_list("pool", flat=True))
    free = {name: pool.info()[3] for name, (pool, _folder) in conn.file_pools().items() if name not in kept and not managed_pool(compute, name)}
    return [(name, free[name]) for name in sorted(free, key=lambda name: (-free[name], name))]


def chosen_for_all(request, compute):
    """What the new VM is given besides, as the form has it (setup_choice)"""
    return {"redundant": request.POST.get("redundant", ""), **group_of(compute, request.POST.get("vm_group", "")), "backup_policy": request.POST.get("backup_policy", "")[:18],
            "vm_tags": ",".join(tag_names(request.POST.getlist("vm-tags")))}


@superuser_only
@panel_steps
@require_http_methods(["GET"])
def import_vm(request):
    """The first step: the export, sent by the browser. Its host comes next (views.new_vm), or the one asked for."""
    host = Compute.objects.filter(pk=request.GET["host"]).first() if request.GET.get("host", "").isdecimal() else None
    query = request.GET.copy()
    for name in ("host", "panel", "new"):
        query.pop(name, None)
    onward = query.copy()
    if host:
        onward["host"] = host.pk
    chosen = reverse("instances:import_vm_on", args=[NOBODY, host.pk]) if host else f"{reverse('instances:index')}?{urlencode({'new': 1, 'vmware': NOBODY})}{'&' + query.urlencode() if query else ''}"
    return render(request, "instances/import_vm.html", {"waiting": vmware_upload.waiting(request.user), "next": chosen, "nobody": NOBODY, "uploads_here": True, "onward": onward})


@superuser_only
@panel_steps
@require_http_methods(["GET", "POST"])
def import_vm_on(request, key, compute_id):
    """The VM as the export describes it, to change before it is made."""
    compute, upload = get_object_or_404(Compute, pk=compute_id), get_object_or_404(VMwareUpload, key=key)
    context = {"compute": compute, "upload": upload}
    try:
        compute.refuse_new_vms()
        if not vmware_upload.complete(upload):
            return redirect("instances:import_vm")
        conn = wvmCreate(compute.hostname, compute.login, compute.type)
        found = look(upload)
        arch = app_settings.INSTANCE_ARCH_DEFAULT_TYPE
        firmwares = conn.get_firmwares(arch, default_machine(conn, arch))
        wanted = "UEFI Secure Boot" if found["secure"] else "UEFI" if found["uefi"] else "BIOS"
        networks = sorted(conn.get_networks())
        form = ImportForm({**request.POST.dict(), "memory": in_mib(request.POST, "memory"), "memory_unit": ""} if request.method == "POST" else None,
                          pools=places_on(compute, conn), networks=networks, firmwares=firmwares, cards=found["cards"] or [""],
                          initial={**{key: found[key] for key in ("name", "vcpu", "memory")}, "guest_profile": found["profile"],
                                   "firmware": wanted if wanted in firmwares else None})
        context.update(form=form, found=found, total=sum(disk["size"] for disk in found["disks"]), sent=sum(file["size"] for file in upload.files),
                       lacks=wanted if wanted not in firmwares else "")
        if form.is_valid():
            ask(compute, {"do": "ready", "folder": conn.file_pools()[form.cleaned_data["storage"]][1]}, SHORT)  # refused here, not after the copy
            op = jobs.submit("instance.import", request.user, {
                **vm_params(compute, conn, form.cleaned_data, [form.cleaned_data[field] for field in form.cards], found["disks"]), **chosen_for_all(request, compute),
                "upload": str(upload.key), "source": vmware_upload.main_file([file["name"] for file in upload.files])}, request.POST.get("submission_key", ""))
            jobs.remember_job(request, op)
            return leave_panel(request, reverse("operations:job", args=[op.pk]))
    except claims.Busy as busy:
        messages.error(request, busy_message(busy, request.user))
    except (util.OperationError, libvirtError, jobs.SubmissionConflict, OSError) as err:
        messages.error(request, error_text(request, err))
    return render(request, "instances/import_vm_on.html", context)
