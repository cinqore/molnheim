"""Whether the hosts of a cluster see the same storage behind pools of the same name: the panel finds out by itself, by writing a small file through one host and
looking for it through the others. The same name and path alone prove nothing: a folder of each host's own disk has them too. Asked again when a pool changes, when it
failed, and once a week: more often would keep the disks of a quiet storage from sleeping."""
import logging
import secrets
import threading
import time
from datetime import timedelta
from uuid import uuid4

from django.db import close_old_connections
from django.utils import timezone
from libvirt import libvirtError

from operations import claims
from operations.models import Claim
from vrtManager.storage import FILE_POOL_TYPES

from . import sharing
from .models import PoolSharing

logger = logging.getLogger(__name__)
LOOK = 1800  # seconds between two looks at a cluster's pools
AGAIN = timedelta(days=7)
WAITS = (0, 3, 35)  # seconds: an NFS client may show an old list of a folder for half a minute
_looked, _running = {}, None


def sees(connections, name):
    """The numbers of the connections that do not find what the first one writes. Raises libvirtError when a pool cannot be used now, which says nothing."""
    marker, data = "molnheim-check-" + uuid4().hex, secrets.token_hex(32).encode()
    volume = connections[0].upload_volume(connections[0].get_storage(name), marker, data)
    try:
        left = list(range(1, len(connections)))
        for wait in WAITS:
            time.sleep(wait)
            for number in list(left):
                reader = connections[number]
                pool = reader.get_storage(name)
                pool.refresh(0)
                found = reader._find_volume(pool, marker)
                if found is not None and found.info()[1] == len(data) and reader.download_volume(found) == data:
                    left.remove(number)
            if not left:
                break
        return left
    finally:
        volume.delete(0)


def _due(record, current):
    if record is None:
        return True
    old = record.evidence
    if old.get("apart") == current:  # each has its own: only a change makes it worth asking
        return False
    return bool(old.get("failed")) or old != current or not record.checked or record.checked < timezone.now() - AGAIN


def look(cluster, hosts):
    """Tests the pools of the cluster that are due."""
    connections = [sharing.connect(host) for host in hosts]
    inventories = [{pool["name"]: pool for pool in conn.get_storages_info(tolerate_errors=True, measure=False)} for conn in connections]
    records = {record.name: record for record in PoolSharing.objects.filter(cluster=cluster)}
    for name in sorted(set.intersection(*map(set, inventories))):
        pools, record = [inventory[name] for inventory in inventories], records.get(name)
        current = sharing.evidence(hosts, pools)
        if pools[0]["type"] not in FILE_POOL_TYPES or not sharing.matching(pools) or not _due(record, current):
            continue
        known = bool(record and record.evidence and "apart" not in record.evidence) or pools[0]["type"] == "netfs"
        if known and record and any(record.evidence.get(key, value) != value for key, value in current.items()):
            continue  # the pool of a host was replaced: the Storage page says so, and an administrator looks
        try:
            with claims.hold({claims.pool_key(host.pk, name): Claim.EXCLUSIVE for host in hosts}):
                missing = sees(connections, name)
        except (claims.Busy, libvirtError) as err:
            logger.info("pool %s of cluster %s could not be tested now: %s", name, cluster, err)
            continue
        record = record or PoolSharing(cluster=cluster, name=name)
        if not missing:
            record.checked, record.evidence = timezone.now(), current
        elif known:
            record.checked, record.evidence = None, {**current, "failed": [str(hosts[number].pk) for number in missing]}
        else:
            record.checked, record.evidence = timezone.now(), {"apart": current}
        record.save()


def run():
    """The worker's periodic task, in a thread of its own: a host may take long to answer."""
    from computes import focus
    from computes.models import Cluster

    global _running
    if _running and _running.is_alive():
        return
    now = time.monotonic()
    due = [cluster for cluster in Cluster.objects.all() if now - _looked.get(cluster.pk, now - LOOK) >= LOOK]
    if not due:
        return

    def work():
        try:
            for cluster in due:
                _looked[cluster.pk] = time.monotonic()
                try:
                    hosts = list(focus.members(cluster))
                    if len(hosts) > 1 and all(host.status is True and not host.read_only and not host.works_on_disks for host in hosts):
                        look(cluster, hosts)
                except Exception:  # one cluster's does not keep another's from being asked
                    logger.exception("testing the shared storage of cluster %s failed", cluster.pk)
        finally:
            close_old_connections()

    _running = threading.Thread(target=work, name="shares", daemon=True)
    _running.start()
