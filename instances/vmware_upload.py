"""Exports of VMware sent by the browser: they are kept in the panel's own folder (MOLNHEIM_UPLOADS) until the VM is made of them
(vmware.ImportVMware), which sends them to the host. A file comes in parts, and what has come is on the disk: an upload that broke off goes on there."""
import fcntl
import json
import logging
import re
import shutil
import time
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.http import JsonResponse, UnreadablePostError
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from admin.decorators import superuser_only
from operations.jobs import register_periodic
from operations.models import Claim

from . import vmware_disk
from .models import VMwareUpload

KEPT = timedelta(days=3)  # what nobody made a VM of
PART = 32 * 1024 * 1024  # as nginx takes it (client_max_body_size)
LEFT = 1024**3  # stays free on the panel's disk
MOST = 40  # files
WANTED = (".ova", ".ovf", ".vmdk")
PIECE = re.compile(r"-(flat|ctk|delta|s\d{3}|f\d{3})\.vmdk$", re.I)  # a disk's data, which another file leads to


def claim_key(key):
    return f"vmware-upload:{key}"


def root():
    return Path(settings.MOLNHEIM_UPLOADS)


def folder(upload):
    return root() / upload.key.hex


def size_on_disk(path):
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def files_of(upload):
    """[{name, size, got}]"""
    return [{**file, "got": min(file["size"], size_on_disk(folder(upload) / file["name"]))} for file in upload.files]


def complete(upload):
    return all(file["got"] == file["size"] for file in files_of(upload))


def main_file(names):
    """The one of the files that says what the VM is: the OVA, the OVF, or the disk. ValueError tells what is wrong with the choice."""
    by_kind = {ending: [name for name in names if name.lower().endswith(ending)] for ending in WANTED}
    if by_kind[".ova"]:
        if len(names) > 1:
            raise ValueError(_("An OVA holds the whole VM: choose it alone"))
        return names[0]
    if len(by_kind[".ovf"]) > 1:
        raise ValueError(_("Choose the files of one VM at a time"))
    if by_kind[".ovf"]:
        if not by_kind[".vmdk"]:
            raise ValueError(_("Choose the disks (VMDK) that belong to the OVF too"))
        return by_kind[".ovf"][0]
    disks = [name for name in by_kind[".vmdk"] if not PIECE.search(name)] or by_kind[".vmdk"]
    if len(disks) != 1:
        raise ValueError(_("Choose an OVA, an OVF with its disks, or a single VMDK"))
    return disks[0]


def virtual_size(path, member):
    """The size of a disk that vmware_disk.check has taken, from its header: what qemu-img tells on a host, without it."""
    with open(path, "rb") as stream:
        stream.seek(member[0] if member else 0)
        head = stream.read(64 * 1024)
    if head[:4] == vmware_disk.SPARSE:
        return int.from_bytes(head[12:20], "little") * 512
    return 512 * sum(map(int, re.findall(rb"^(?:RW|RDONLY|NOACCESS)\s+(\d+)\s", head.split(b"\0", 1)[0], re.M)))


def look(upload):
    """What the host's script told of an export in a pool: {ovf, disks}"""
    return vmware_disk.look({"source": str(folder(upload) / main_file([file["name"] for file in upload.files]))}, size_of=virtual_size)


def in_use(upload):
    return Claim.objects.filter(resource=claim_key(upload.key)).exists()


def discard(upload):
    shutil.rmtree(folder(upload), ignore_errors=True)
    upload.delete()


def waiting(user):
    """The uploads of the user that no VM is made of yet, to go on with."""
    rows = []
    for upload in VMwareUpload.objects.filter(user=user).order_by("-touched"):
        files = files_of(upload)
        rows.append({"upload": upload, "name": main_file([file["name"] for file in files]), "size": sum(file["size"] for file in files),
                     "got": sum(file["got"] for file in files), "ready": all(file["got"] == file["size"] for file in files), "until": upload.touched + KEPT})
    return rows


def _asked(request):
    """[{name, size}] of the request, checked"""
    try:
        files = [{"name": str(file["name"]), "size": int(file["size"])} for file in json.loads(request.body)["files"]]
    except (ValueError, KeyError, TypeError) as err:
        raise ValueError(_("Choose an OVA, an OVF with its disks, or a single VMDK")) from err
    names = [file["name"] for file in files]
    if not files or len(files) > MOST or len(set(names)) != len(names):
        raise ValueError(_("Choose the files of one VM at a time"))
    for file in files:
        name = file["name"]
        if not re.fullmatch(r"[^/\\\x00-\x1f]{1,200}", name) or name.startswith(".") or not name.lower().endswith(WANTED):
            raise ValueError(_("%(name)s is no OVA, OVF or VMDK file") % {"name": name})
        if file["size"] < 1:
            raise ValueError(_("%(name)s is empty") % {"name": name})
    main_file(names)
    return files


def _room(user_files):
    """Refuses what would fill the disk, with what the uploads that still run will take."""
    root().mkdir(mode=0o700, parents=True, exist_ok=True)
    coming = sum(file["size"] - file["got"] for upload in VMwareUpload.objects.filter(touched__gt=timezone.now() - timedelta(hours=1)) for file in files_of(upload))
    free = shutil.disk_usage(root()).free - LEFT - coming
    needed = sum(file["size"] for file in user_files)
    if needed > free:
        from molnheim.common_tags import binary_size

        raise ValueError(_("The panel has no room for it: %(needed)s are needed, %(free)s are free where uploads are kept") % {
            "needed": binary_size(needed), "free": binary_size(max(0, free))})


@superuser_only
@require_POST
def begin(request):
    """Starts an upload, or goes on with one of the same files. Answers where its parts go, and what is there."""
    try:
        files = _asked(request)
        upload = next((upload for upload in VMwareUpload.objects.filter(user=request.user) if upload.files == files), None)
        if upload is None:
            _room(files)
            upload = VMwareUpload.objects.create(user=request.user, files=files)
        folder(upload).mkdir(mode=0o700, parents=True, exist_ok=True)
    except (ValueError, OSError) as err:
        return JsonResponse({"error": str(err)}, status=400)
    VMwareUpload.objects.filter(pk=upload.pk).update(touched=timezone.now())
    return JsonResponse({"upload": str(upload.key), "part": PART, "files": files_of(upload),
                         "to": reverse("instances:vmware_part", args=[upload.key, 0])[:-2], "remove": reverse("instances:vmware_remove", args=[upload.key])})


@superuser_only
@require_POST
def part(request, key, number):
    """Adds the body to a file, at the place it says it is for; answers how much of the file is there."""
    upload = get_object_or_404(VMwareUpload, key=key, user=request.user)
    if number >= len(upload.files):
        return JsonResponse({"error": _("The upload has no such file")}, status=404)
    file = upload.files[number]
    path = folder(upload) / file["name"]
    try:
        with open(path, "ab") as target:
            try:
                fcntl.flock(target, fcntl.LOCK_EX | fcntl.LOCK_NB)  # another request of the same upload still writes
            except BlockingIOError:
                return JsonResponse({"got": size_on_disk(path)}, status=409)
            got = target.seek(0, 2)
            if request.GET.get("at") != str(got):
                return JsonResponse({"got": got}, status=409)
            while piece := request.read(1 << 20):
                if got + len(piece) > file["size"]:
                    return JsonResponse({"error": _("The file is larger than it was said to be")}, status=400)
                target.write(piece)
                got += len(piece)
    except UnreadablePostError:
        return JsonResponse({"got": size_on_disk(path)}, status=409)  # what has come is kept
    except FileNotFoundError:
        return JsonResponse({"error": _("The upload is gone: start it again")}, status=404)
    except OSError as err:
        logging.getLogger(__name__).error("an upload could not be written: %s", err)
        return JsonResponse({"error": _("The panel could not write the file: %(error)s") % {"error": err.strerror}}, status=507)
    VMwareUpload.objects.filter(pk=upload.pk).update(touched=timezone.now())
    return JsonResponse({"got": got})


@superuser_only
@require_POST
def remove(request, key):
    with transaction.atomic():
        upload = get_object_or_404(VMwareUpload.objects.select_for_update(), key=key)
        if in_use(upload):
            messages.error(request, _("A VM is being made of it"))
        else:
            discard(upload)
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":  # one cancelled under way
        return JsonResponse({})
    return redirect(reverse("instances:import_vm") + ("?panel=1" if request.POST.get("panel") else ""))


@register_periodic
def tidy():
    """Deletes uploads that nobody made a VM of, and folders without one."""
    old = timezone.now() - KEPT
    for upload in VMwareUpload.objects.filter(touched__lt=old):
        if not in_use(upload):
            discard(upload)
    if not root().is_dir():
        return
    known = {key.hex for key in VMwareUpload.objects.values_list("key", flat=True)}
    for path in root().iterdir():
        try:
            UUID(path.name)
        except ValueError:
            continue
        if path.name not in known and path.stat().st_mtime < time.time() - KEPT.total_seconds():
            shutil.rmtree(path, ignore_errors=True)
