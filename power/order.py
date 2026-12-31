"""Starts the VMs of a host in order when it is back. Each host has a thread of its own in the
worker, apart from the jobs: these can take every slot for hours. Where it is is kept in
HostPower, so a worker that starts anew goes on."""
import logging
import threading
import time
from datetime import timedelta
from itertools import groupby

from django.db import close_old_connections
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_noop
from libvirt import VIR_CONNECT_LIST_DOMAINS_ACTIVE, VIR_CONNECT_LIST_DOMAINS_AUTOSTART, VIR_DOMAIN_SHUTOFF, libvirtError

from computes.models import Compute
from instances.models import Instance
from logs import audit as log
from operations.alerts import alert
from operations.events import INFO, WARNING
from operations.utils import safe_text, said, say
from vrtManager.hostdetails import CPU_TIMES
from vrtManager.util import OperationError

from .models import HostPower, StartOrder

logger = logging.getLogger(__name__)
LAST = 10**6  # the place of a VM without one: started last
LOOK = 3  # seconds
STORAGE = 300  # seconds a VM that does not start is tried again: its storage may come up after its host
_threads, _looks = {}, {}
GOING_DOWN = timedelta(minutes=15)


def uptime(host):
    """Seconds since the host started: the time of all its CPUs, by their number."""
    stats = host.proxy.wvm.getCPUStats(-1, 0)
    return int(sum(stats.get(name, 0) for name in CPU_TIMES) / 10**9 / int(host.proxy.host_info[2]))


def restarted(row, now_up, now):
    if row.uptime is None or row.read_at is None:
        return False
    return now_up < row.uptime + (now - row.read_at).total_seconds() / 2 - 10  # half: that time is not exact


def _asked_off(uuids):
    """Those of the VMs that somebody shut down in the panel: they stay off."""
    from operations import claims
    from operations.models import Operation

    keys = {claims.instance_key(uuid): uuid for uuid in uuids}
    return {keys[key] for key in Operation.objects.filter(kind__in=("instance.shutdown", "instance.force_off"), resource__in=keys, state=Operation.SUCCEEDED,
                                                          created_at__gt=timezone.now() - timedelta(days=1)).values_list("resource", flat=True)}


def look_again():
    """Asks the hosts of VMs with a number whether they have restarted: the monitor, which reads all of a host, does so only every five minutes."""
    now = timezone.now()
    hosts = Compute.objects.filter(maintenance_since=None, instance__start_order__isnull=False, power__phase="", power__uptime__isnull=False).distinct()
    for host in hosts.select_related("power"):
        if host.read_only or host.pk in _looks and _looks[host.pk].is_alive():
            continue

        def work(host=host, row=host.power):
            try:
                if host.status and restarted(row, uptime(host), now):
                    note(host)
            except (libvirtError, KeyError, TypeError, ZeroDivisionError):
                pass
            except Exception:
                logger.exception("a host could not be asked whether it has restarted")
            finally:
                close_old_connections()

        _looks[host.pk] = threading.Thread(target=work, name=f"restarted-{host.pk}", daemon=True)
        _looks[host.pk].start()


def note(host):
    """What runs on a host that answers; one that has started anew gets its VMs started (the thread of its reading)."""
    row, _new = HostPower.objects.get_or_create(compute=host)
    if row.phase:
        return
    now = timezone.now()
    try:
        up = uptime(host)
        active = set(_active(host))
        auto = sorted(dom.UUIDString() for dom in host.connection.listAllDomains(VIR_CONNECT_LIST_DOMAINS_AUTOSTART))
    except (libvirtError, KeyError, TypeError, ZeroDivisionError):
        return
    gone = {uuid: at for uuid, at in row.stopped.items() if uuid not in active and now.timestamp() - at < GOING_DOWN.total_seconds()}
    again = restarted(row, up, now)
    if not again:
        gone |= dict.fromkeys(set(row.running) - active, int(now.timestamp()))
    values = {"uptime": up, "read_at": now, "running": sorted(active), "autostart": auto, "stopped": {} if again else gone}
    if again and not host.maintenance and not host.read_only:
        placed = set(StartOrder.objects.filter(instance__compute=host).values_list("instance__uuid", flat=True))
        # those too that stopped shortly before the last reading: a host that restarts in good order shuts its VMs down first
        before = {uuid for uuid, at in row.stopped.items() if row.read_at.timestamp() - at < GOING_DOWN.total_seconds()} - _asked_off(row.stopped)
        if vms := sorted((set(row.running) | before) & placed - active):
            values |= {"running": row.running, "phase": HostPower.STARTING, "since": now, "vms": vms, "problems": []}
    HostPower.objects.filter(pk=row.pk, phase="").update(**values)


def groups(host, uuids):
    """[[(VM, seconds to wait after it)]]: the VMs by place, the first first."""
    places = dict((pk, (place, wait)) for pk, place, wait in StartOrder.objects.filter(instance__compute=host).values_list("instance", "place", "wait"))
    rows = sorted(((*places.get(vm.pk, (LAST, 0)), vm) for vm in Instance.objects.filter(compute=host, uuid__in=uuids, is_template=False)),
                  key=lambda row: (row[0], row[2].name))
    return [[(vm, wait) for _place, wait, vm in part] for _place, part in groupby(rows, key=lambda row: row[0])]


def _phase(row):
    """Read now: an administrator may have ended it."""
    row.refresh_from_db()
    return row.phase


def _audit(vm, message, success):
    log.write("system", vm.compute.name, vm.name, message, success, uuid=vm.uuid)


def _active(host):
    return {dom.UUIDString(): dom for dom in host.connection.listAllDomains(VIR_CONNECT_LIST_DOMAINS_ACTIVE)}


def _problem(row, vm, message):
    row.problems = [*row.problems, *say(gettext_noop("%(vm)s: %(reason)s"), vm=vm.name, reason=message)]
    HostPower.objects.filter(pk=row.pk).update(problems=row.problems)


def _await_agents(vms):
    """Until the guest agents answer of those that the next place waits for, but not for ever."""
    from computes.frozen import answers

    left = list(Instance.objects.filter(pk__in=[vm.pk for vm in vms], start_order__agent=True).select_related("compute"))
    until = time.monotonic() + StartOrder.AGENT_WAIT
    while (left := [vm for vm in left if not answers(vm)]) and time.monotonic() < until:
        time.sleep(LOOK)


def _others(host):
    """The other hosts of its cluster that start VMs now too, as after a power cut: {place: uuids} is asked of them again and again."""
    from computes.models import Cluster

    cluster = Cluster.of(host)
    rows = HostPower.objects.filter(phase=HostPower.STARTING).exclude(compute=host).select_related("compute")
    return [row for row in rows if cluster and cluster.contains(row.compute) and not row.compute.maintenance]


def _before(host, place):
    """Whether another host of the cluster still has a VM to start with a lower number."""
    return any(StartOrder.objects.filter(instance__compute=other.compute_id, instance__uuid__in=other.vms, place__lt=place).exists() for other in _others(host))


def start(row):
    from computes.models import Cluster
    from .views import address

    host = Compute.objects.get(pk=row.compute_id)
    if not host.status:
        return
    started, failed = [], len(row.problems)
    places = dict(StartOrder.objects.filter(instance__compute=host).values_list("instance", "place"))
    patience = time.monotonic() + StartOrder.AGENT_WAIT  # in all: a host that does not come back does not hold the others for ever
    for group in groups(host, row.vms):
        while _before(host, places.get(group[0][0].pk, LAST)) and time.monotonic() < patience:
            if _phase(row) != HostPower.STARTING:
                return
            time.sleep(LOOK)
        tries, until, errors, fresh = [vm for vm, _wait in group], time.monotonic() + STORAGE, {}, False
        while tries:
            if _phase(row) != HostPower.STARTING:
                return  # ended by hand
            for vm in list(tries):
                try:
                    host.refuse_start()
                    if host.connection.lookupByUUIDString(vm.uuid).state()[0] == VIR_DOMAIN_SHUTOFF:
                        host.connection.lookupByUUIDString(vm.uuid).create()
                        _audit(vm, "power on, in the start order", True)
                        started.append(vm.name)
                        fresh = True
                    tries.remove(vm)
                except (libvirtError, OperationError) as error:
                    errors[vm.pk] = error
            if not tries or time.monotonic() >= until:
                break
            time.sleep(LOOK * 3)
        for vm in tries:
            _problem(row, vm, said(errors[vm.pk]))
            _audit(vm, ("power on, in the start order", safe_text(errors[vm.pk])), False)
        left = [uuid for uuid in row.vms if uuid not in {vm.uuid for vm, _wait in group}]
        follows = fresh and bool(left or _others(host))
        until = time.monotonic() + (max(wait for _vm, wait in group) if follows else 0)
        while time.monotonic() < until:
            time.sleep(min(LOOK, max(0, until - time.monotonic())))
        if follows:
            _await_agents([vm for vm, _wait in group])
        row.vms = left  # only now: the other hosts look here for whether they may go on
        HostPower.objects.filter(pk=row.pk).update(vms=row.vms)
    if HostPower.objects.filter(pk=row.pk, phase=HostPower.STARTING).update(phase="", vms=[], uptime=None, since=timezone.now()):
        cluster = Cluster.of(host)
        problems = row.problems[failed:]
        alert(say(gettext_noop("The VMs of %(host)s were started in order"), host=host.name),
              say(gettext_noop("Started: %(names)s"), names=", ".join(started) or "-") + problems, event="host.started",
              level=WARNING if problems else INFO, compute=host, path=address(cluster) if cluster else reverse("host_failure", args=[host.pk]))


def go_on(pk):
    start(HostPower.objects.get(pk=pk))


def run():
    """The worker's periodic task."""
    look_again()
    for pk in HostPower.objects.exclude(phase="").values_list("pk", flat=True):
        if pk in _threads and _threads[pk].is_alive():
            continue

        def work(pk=pk):
            try:
                go_on(pk)
            except (libvirtError, HostPower.DoesNotExist) as error:
                logger.warning("start order: a host is tried again: %s", type(error).__name__)
            except Exception:
                logger.exception("start order: a host failed")
            finally:
                close_old_connections()

        _threads[pk] = threading.Thread(target=work, name=f"power-{pk}", daemon=True)
        _threads[pk].start()
