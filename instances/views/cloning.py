# Modified for Molnheim.
from accounts.rights import vm_rights
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST
from libvirt import libvirtError
from operations import claims, jobs
from molnheim.middleware import error_text
from instances.setup import tag_names
from operations.utils import busy_message
from ..models import Instance
from ..utils import CLONES, get_clone_disk_name, get_random_mac_address, in_mib, numbered
from . import _busy, get_instance, serialize_user_quota


def _clone_source(user, pk):
    """Cloning copies the source disks, so it needs change permission on the
    source VM. Templates are meant to be deployed from, so viewing is enough
    (vm_rights)."""
    instance = get_instance(user, pk)
    if "clone" not in vm_rights(user, instance) or (instance.compute.read_only and not instance.is_template):
        raise PermissionDenied
    return instance


def _several(request, instance):
    """The fields of each clone where more than one is asked for; ValueError tells what is wrong with the number or the names."""
    asked = request.POST.get("clone-count", "1").strip() if request.user.is_superuser else "1"
    if not asked.isdecimal() or not 1 <= int(asked) <= CLONES:
        raise ValueError(_("Make 1 to %(count)s clones at once") % {"count": CLONES})
    if int(asked) == 1:
        return [{}]
    names = numbered(request.POST.get("name", "").strip(), int(asked))
    if taken := list(Instance.objects.filter(name__in=names).order_by("name").values_list("name", flat=True)):
        raise ValueError(_("There is a VM of this name already: %(names)s") % {"names": ", ".join(taken)})
    return [{"name": name, **{f"disk-{disk['dev']}": get_clone_disk_name(disk, instance.name, name) for disk in instance.config_disks if disk["image"]},
             **{f"clone-net-mac-{number}": get_random_mac_address() for number in range(len(instance.config_networks))},
             **({"follows": True} if name != names[0] else {})} for name in names]


@require_POST
@serialize_user_quota
def clone(request, pk):
    instance = _clone_source(request.user, pk)  # 403/404 first
    fields = {"instance": pk, **request.POST.dict(), "vm_tags": ",".join(tag_names(request.POST.getlist("vm-tags")))}
    fields.pop("follows", None)
    if "clone-memory" in request.POST:
        fields["clone-memory"] = in_mib(request.POST, "clone-memory")
    key, made, every = request.POST.get("submission_key", ""), 0, [{}]
    try:
        every = _several(request, instance)
        for number, own in enumerate(every):
            op = jobs.submit("instance.clone", request.user, {**fields, **own}, f"{key[:60]}-{number}" if number else key)
            jobs.remember_job(request, op)
            made += 1
    except claims.Busy as busy:
        if not made:
            return _busy(request, pk, busy)
        messages.error(request, busy_message(busy, request.user))
    except (jobs.SubmissionConflict, libvirtError, ValueError) as err:
        messages.error(request, error_text(request, err) if not isinstance(err, ValueError) else str(err))
    if len(every) > 1 and made:
        say = messages.success if made == len(every) else messages.warning
        say(request, _("%(made)s of %(all)s clones are queued. They are made one after another.") % {"made": made, "all": len(every)})
    return redirect(reverse("instances:instance", args=[pk]))
