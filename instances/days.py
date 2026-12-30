"""One row per host and VM for each finished day. A large inventory keeps tens of millions of samples, one per five minutes for a week: too many to go through
while the page of the forecast waits. The worker makes the days out of them, and the forecast of many hosts reads those."""
import time
from datetime import datetime
from datetime import time as clock
from datetime import timedelta

from django.db.models import Avg, Max, Q
from django.utils import timezone

from computes.inventory import many

from .models import HostDay, HostSample, Instance, VMDay, VMSample

EVERY = 300  # seconds between two looks for days that are not made yet
SPEND = 20  # seconds a look goes on to the day before; the next one takes up from there
KEPT = 365  # days
AT_ONCE = 500  # VMs whose samples are gone through together
FEW = 24  # hosts: the samples of so many are read themselves
_next = 0


def make(day):
    """The rows of the day, out of its samples."""
    begin, end = (timezone.make_aware(datetime.combine(one, clock())) for one in (day, day + timedelta(days=1)))
    on = Q(online=True)
    means = {row["compute"]: row for row in HostSample.objects.filter(at__gte=begin, at__lt=end).order_by().values("compute").annotate(cpu_mean=Avg("cpu", filter=on), memory_mean=Avg("memory", filter=on))}
    vms = list(Instance.objects.filter(is_template=False).order_by("pk").values_list("pk", flat=True))
    for start in range(0, len(vms), AT_ONCE):
        rows = VMSample.objects.filter(instance__in=vms[start:start + AT_ONCE], at__gte=begin, at__lt=end).order_by().values("instance").annotate(
            size=Max("disk_bytes"), **{f"{key}_mean": Avg(key) for key in ("cpu", "memory", "held", "network")}, **{f"{key}_top": Max(key) for key in ("cpu", "memory", "held", "network")})
        VMDay.objects.bulk_create([VMDay(instance_id=row["instance"], day=day, disk_bytes=row["size"], **{key: row[f"{key}_mean"] for key in ("cpu", "memory", "held", "network")},
                                         **{f"{key}_most": row[f"{key}_top"] for key in ("cpu", "memory", "held", "network")}) for row in rows], ignore_conflicts=True, batch_size=500)
    # last: a day with these is made
    HostDay.objects.bulk_create([HostDay(compute_id=pk, day=day, cpu=row["cpu_mean"], memory=row["memory_mean"]) for pk, row in means.items()], ignore_conflicts=True, batch_size=500)


def missing():
    """The finished days with samples that are not made yet, the latest first."""
    today, first = timezone.localdate(), HostSample.objects.order_by("at").values_list("at", flat=True).first()
    if first is None:
        return
    made = set(HostDay.objects.order_by().values_list("day", flat=True).distinct())
    for back in range(1, min(KEPT, (today - timezone.localtime(first).date()).days) + 1):
        day = today - timedelta(days=back)
        if day in made:
            continue
        begin, end = (timezone.make_aware(datetime.combine(one, clock())) for one in (day, day + timedelta(days=1)))
        if HostSample.objects.filter(at__gte=begin, at__lt=end).exists():
            yield day


def run():
    """The worker's periodic task."""
    global _next
    if time.monotonic() < _next or not many():
        return
    _next = time.monotonic() + EVERY
    old = timezone.localdate() - timedelta(days=KEPT)
    HostDay.objects.filter(day__lt=old).delete()
    VMDay.objects.filter(day__lt=old).delete()
    begun = time.monotonic()
    for day in missing():
        make(day)
        if time.monotonic() - begun > SPEND:
            break


def serve(hosts):
    """Whether what is asked of the hosts is read from the days: of a cluster or two the samples tell more, and are few."""
    return len(hosts) > FEW and HostDay.objects.exists()
