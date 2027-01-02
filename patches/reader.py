"""Reads which patches the VMs and hosts miss: every EVERY hours, or when an administrator asks."""
import logging
import threading
import uuid
from datetime import datetime, timedelta

from django.db import close_old_connections, transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone
from django.utils.translation import gettext_noop

from computes.models import Compute
from instances.addresses import defined_os
from instances.models import Instance, SavedConfig
from operations.alerts import alert
from operations.utils import say

from .client import Client, PatchError, Refused
from .models import Advisory, PatchServer, PatchState

logger = logging.getLogger(__name__)
EVERY = timedelta(hours=6)
RETRY = timedelta(minutes=30)  # after a reading that failed
KINDS = {"security advisory": "security", "bug fix advisory": "bugfix", "product enhancement advisory": "enhancement"}
KEPT = 1000  # patches of a system
CVES = 500  # advisories a reading asks the CVEs of; the next one goes on
_running = {}  # the thread that reads a server, by its key


def test(server):
    """The number of systems the user sees there; raises PatchError."""
    with Client(server, timeout=10) as client:
        _read_activation_keys(client, server)
        return len(client.get("system/listSystems"))


def _read_activation_keys(client, server):
    from .registration import read_keys

    if server.registers:
        server.keys = read_keys(client)
        PatchServer.objects.filter(pk=server.pk).update(keys=server.keys)


def _uuid(text):
    try:
        return str(uuid.UUID(text))
    except (ValueError, TypeError, AttributeError):
        return ""


def _time(text):
    try:
        return datetime.fromisoformat(text)
    except (ValueError, TypeError):
        return None


NOT_LINUX = ("microsoft", "windows", "win", "freebsd", "openbsd", "netbsd", "macos", "mac", "darwin", "solaris", "illumos")


def linux(vms):
    """Those that may be Linux, all that the server can look after: without the ones whose guest agent or definition says another system, or whose
    definition has what only Windows is given."""
    newest = SavedConfig.objects.filter(instance=OuterRef("pk")).order_by("-pk").values("xml")[:1]
    hosts = Compute.objects.prefetch_related("tags").in_bulk()  # each once, not with every VM of it
    for vm in vms.defer("open_findings", "tuning_ack", "elsewhere").annotate(kept=Subquery(newest)):
        vm.compute = hosts.get(vm.compute_id) or vm.compute
        name = vm.file_systems.get("os") or (defined_os(vm.kept)[0] if vm.kept else "")
        if not name.strip().lower().startswith(NOT_LINUX) and (name or "<hyperv" not in (vm.kept or "")):
            yield vm


class Inventory:
    """Which VM or host a system is, of those the server is for: a VM by its UUID, else one that alone has the system's name, whole or its first label."""

    def __init__(self, server):
        places = server.places()
        self.vms, self.names, self.hosts = {}, {}, {}
        for vm in linux(Instance.objects.filter(is_template=False)):
            if not places.covers(vm):
                continue
            self.vms[_uuid(vm.uuid)] = vm
            self.names.setdefault(vm.name.lower(), []).append(vm)
        for host in Compute.objects.prefetch_related("tags"):
            if not places.covers(host):
                continue
            for name in {host.name.lower(), host.hostname.lower()}:
                self.hosts.setdefault(name, []).append(host)

    def find(self, name, system_uuid):
        """(VM, host), one of them or neither."""
        if system_uuid:  # a guest: one the panel does not have is not guessed at
            return self.vms.get(system_uuid), None
        for wanted in (name.lower(), name.lower().partition(".")[0]):
            for among, is_host in ((self.hosts, True), (self.names, False)):
                found = among.get(wanted, ())
                if len(found) == 1:
                    return (None, found[0]) if is_host else (found[0], None)
        return None, None


def _patches(rows):
    found = [{"name": str(row["advisory_name"]), "synopsis": str(row.get("advisory_synopsis") or "")[:300],
              "kind": KINDS.get(str(row.get("advisory_type")).lower(), "bugfix"), "date": str(row.get("update_date") or row.get("date") or "")[:10],
              "reboot": bool(row.get("reboot_suggested"))} for row in rows]
    found.sort(key=lambda row: row["date"], reverse=True)
    return sorted(found, key=lambda row: row["kind"] != "security")


def missing(client, system):
    """What a system misses now, as the fields of its PatchState."""
    patches = _patches(client.get("system/getRelevantErrata", sid=system))
    packages = len(client.get("system/listLatestUpgradablePackages", sid=system))
    security = sum(patch["kind"] == "security" for patch in patches)
    return {"security": security, "other": len(patches) - security, "packages": packages, "patches": patches[:KEPT], "read_at": timezone.now()}


def _tell(old, state):
    """The targets, of security patches that were not missing at the reading before; the first one tells of none."""
    if old is None or old.read_at is None or not (state.instance_id or state.compute_id):
        return
    known = set(old.security_names)
    new = [name for name in state.security_names if name not in known]
    subject = state.instance or state.compute
    of = {"event": "vm.patches" if state.instance_id else "host.patches", "vm": state.instance, "compute": state.host,
          "path": f"/patches/{state.pk}/"}
    if new:
        alert(say(gettext_noop("%(name)s: new security patches missing (%(count)s)"), name=subject.name, count=len(new)),
              say("%(message)s", message=", ".join(new[:10]) + ("…" if len(new) > 10 else "")), **of)
    elif known and not state.security:
        alert(say(gettext_noop("%(name)s: no security patch missing"), name=subject.name), say("%(message)s", message=state.name), resolved=True, **of)


NOT_HERE = {"security": 0, "other": 0, "packages": 0, "patches": [], "reboot": False, "read_at": None}


def _elsewhere(server, vm, host, row):
    """Whether another server has the VM or host, and heard of it later than this one."""
    other = PatchState.objects.filter(**({"instance": vm} if vm else {"compute": host}), server__enabled=True).exclude(server=server).first()
    heard = _time(row.get("last_checkin"))
    return bool(other and other.checked_in and (heard is None or (heard if timezone.is_aware(heard) else timezone.make_aware(heard)) < other.checked_in))


def _keep(server, row, vm, host, values):
    old = PatchState.objects.filter(server=server, system=row["id"]).first()
    with transaction.atomic():
        # the VM or host may have been another system there, before it was registered again
        for field, one in (("instance", vm), ("compute", host)):
            if one:
                PatchState.objects.filter(**{field: one}).exclude(server=server, system=row["id"]).update(**{field: None, **NOT_HERE})
        state, _created = PatchState.objects.update_or_create(server=server, system=row["id"], defaults={
            "name": str(row["name"])[:255], "checked_in": _time(row.get("last_checkin")), "instance": vm, "compute": host, **values})
    if "patches" in values:
        _tell(old, state)


def read(server):
    """One reading of the server; its error is kept with it, and what was read before stays."""
    now = timezone.now()
    PatchServer.objects.filter(pk=server.pk).update(asked=False, tried_at=now)
    unread = 0
    try:
        with Client(server) as client:
            systems = client.get("system/listSystems")
            waiting = {row["id"] for row in client.get("system/listSuggestedReboot")}
            inventory, taken = Inventory(server), set()
            # of a machine registered twice, the entry that still reports
            for row in sorted(systems, key=lambda row: str(row.get("last_checkin") or ""), reverse=True):
                try:
                    vm, host = inventory.find(str(row["name"]), _uuid(client.get("system/getUuid", sid=row["id"])))
                    one = vm or host
                    if one is None or (type(one), one.pk) in taken or _elsewhere(server, vm, host, row):
                        _keep(server, row, None, None, NOT_HERE)
                        continue
                    taken.add((type(one), one.pk))
                    _keep(server, row, vm, host, {**missing(client, row["id"]), "reboot": row["id"] in waiting, "read_at": now})
                except Refused as error:  # deleted there meanwhile, or not for this user
                    logger.warning("patches of system %s were not read: %s", row["id"], error)
                    unread += 1
            PatchState.objects.filter(server=server).exclude(system__in=[row["id"] for row in systems]).delete()
            _read_cves(client, server)
            _read_activation_keys(client, server)
        error = ""
    except PatchError as failed:
        error = str(failed)[:1000]
    except (KeyError, TypeError, AttributeError) as failed:
        logger.exception("reading patches failed")
        error = f"{type(failed).__name__}: {failed}"[:1000]
    PatchServer.objects.filter(pk=server.pk).update(error=error, unread=unread, **({} if error else {"read_at": timezone.now()}))
    return not error


def _read_cves(client, server):
    missed = [(state.server_id, name) for state in PatchState.objects.filter(security__gt=0) for name in state.security_names]
    Advisory.objects.exclude(name__in={name for _server, name in missed}).delete()
    wanted = {name for one, name in missed if one == server.pk}
    for name in sorted(wanted - set(Advisory.objects.values_list("name", flat=True)))[:CVES]:
        try:
            Advisory.objects.update_or_create(name=name, defaults={"cves": sorted(map(str, client.get("errata/listCves", advisoryName=name)))})
        except Refused:
            Advisory.objects.get_or_create(name=name)


def due(server, now):
    if not server.enabled:
        return False
    if server.asked or server.tried_at is None:
        return True
    return now - server.tried_at >= (RETRY if server.error else EVERY)


def run():
    """The worker's periodic task: a reading takes minutes, so each server has a thread of its own."""
    for server in PatchServer.objects.all():
        busy = _running.get(server.pk)
        if due(server, timezone.now()) and not (busy and busy.is_alive()):
            _begin(server)


def _begin(server):
    def work():
        try:
            read(server)
        except Exception:
            logger.exception("reading patches failed")
        finally:
            close_old_connections()

    _running[server.pk] = threading.Thread(target=work, name=f"patches-{server.pk}", daemon=True)
    _running[server.pk].start()
