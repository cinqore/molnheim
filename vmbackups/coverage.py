"""Which restore points of a VM can be used: those of a whole chain without damage. A large inventory has hundreds of thousands of backups, too many to go
through while a page waits: the worker does it every few minutes, and the pages of many VMs read what it kept."""
from collections import Counter, namedtuple
from datetime import UTC, datetime

from django.db.models import F
from django.utils import timezone

from computes.inventory import MANY, many
from instances.models import Instance

from .models import Backup, Coverage

EVERY = 300  # seconds
OLD = 1800  # one kept longer ago is not believed: the worker is away
Point = namedtuple("Point", "uuid created_at verified_at")
_read = (None, None)  # (when it was kept, what), of this process


def look(vms, deleting=()):
    """({VM's id: (its latest usable point, the oldest check in that chain)}, {VM's id: usable points}, {VM's id: the others})"""
    rows = Backup.objects.filter(instance__in=vms, state=Backup.READY).annotate(base_uuid=F("manifest__parent")).order_by("-created_at", "-pk").values_list(
        "pk", "uuid", "instance_id", "parent_id", "created_at", "verified_at", "damage", "base_uuid", named=True).iterator()
    by_id = {row.pk: row for row in rows if str(row.uuid) not in deleting}
    chains, latest = {}, {}
    counts, excluded = Counter(), Counter()
    for point in by_id.values():
        path = {}
        item = point
        usable, checked = False, None
        while item and item.pk not in chains and item.pk not in path and not item.damage:
            path[item.pk] = item
            if not item.parent_id:
                usable = not item.base_uuid
                break
            item = by_id.get(item.parent_id)
        if item and item.pk in chains:
            usable, checked = chains[item.pk]
        for part in reversed(path.values()):
            if part.parent_id:
                checked = min(checked, part.verified_at) if checked and part.verified_at else None
            else:
                checked = part.verified_at
            chains[part.pk] = usable, checked
        if usable:
            counts[point.instance_id] += 1
            latest.setdefault(point.instance_id, (point, checked))
        else:
            excluded[point.instance_id] += 1
    return latest, counts, excluded


def keep():
    from .utils import pending_deletes

    latest, counts, excluded = look(Instance.objects.filter(is_template=False), pending_deletes())
    rows = {str(vm): [str(latest[vm][0].uuid), latest[vm][0].created_at.timestamp(), latest[vm][1] and latest[vm][1].timestamp(), counts[vm], excluded[vm]] if vm in latest else [None, None, None, 0, excluded[vm]]
            for vm in {*latest, *excluded}}
    Coverage.objects.update_or_create(pk=1, defaults={"at": timezone.now(), "rows": rows})


def run():
    """The worker's periodic task."""
    if not many():
        Coverage.objects.all().delete()
        return
    last = Coverage.objects.values_list("at", flat=True).first()
    if last is None or (timezone.now() - last).total_seconds() >= EVERY:
        keep()


def kept():
    """(when, what look gives) as the worker kept it, or None."""
    global _read
    at = Coverage.objects.values_list("at", flat=True).first()
    if at is None or (timezone.now() - at).total_seconds() > OLD:
        return None
    if _read[0] != at:
        latest, counts, excluded = {}, Counter(), Counter()
        for key, (uuid, made, checked, count, others) in Coverage.objects.values_list("rows", flat=True).first().items():
            vm = int(key)
            counts[vm], excluded[vm] = count, others
            if uuid:
                checked = checked and datetime.fromtimestamp(checked, UTC)
                latest[vm] = Point(uuid, datetime.fromtimestamp(made, UTC), checked), checked
        _read = at, (latest, counts, excluded)
    return _read


def of(vms, deleting=()):
    """(what look gives, when it was kept or None where it is of now) of the VMs, a query."""
    if vms.count() > MANY and (found := kept()):
        return found[1], found[0]
    return look(vms, deleting), None
