"""New VMs that register with Uyuni or SUSE Multi-Linux Manager at their first start. cloud-init runs the server's own bootstrap script with the activation key
that was chosen; the panel then accepts the Salt key of the VM, where that is allowed (PatchServer.accepts). The server names a waiting key by the machine's
name and tells nothing else of it, so only the name of a VM made within the last day is taken, and only if one machine has it."""
import logging
import re
import threading
from datetime import timedelta
from shlex import quote

from django.db import close_old_connections
from django.utils import timezone
from django.utils.translation import gettext_noop

from logs.audit import write
from operations.alerts import alert
from operations.utils import say
from vrtManager.util import OperationError

from .client import Client, PatchError, Refused
from .models import PatchServer, PatchState, Registration

logger = logging.getLogger(__name__)
WAITS = timedelta(days=1)
SETTLES = timedelta(minutes=5)  # until the server knows the system whose key was accepted
KEY = re.compile(r"[A-Za-z0-9._-]{1,255}")
SCRIPT, CA = "/usr/local/sbin/molnheim-register", "/etc/molnheim-register.pem"
_running = None

RUN = """#!/bin/sh
# Registers this machine at its first start, then deletes itself. Written by Molnheim.
dir=$(mktemp -d) && cd "$dir" || exit 1
tries=0
until if command -v curl >/dev/null 2>&1; then curl -fsS --max-time 60 {curl} -o bootstrap.sh {url}; else wget -q -T 60 {wget} -O bootstrap.sh {url}; fi; do
    tries=$((tries + 1))
    [ "$tries" -ge 30 ] && echo "The bootstrap script could not be read" >&2 && exit 1
    sleep 10
done
umask 077
ACTIVATION_KEYS={key} bash bootstrap.sh > /var/log/molnheim-register.log 2>&1
status=$?
cd / && rm -rf "$dir" {script} {ca}
exit $status
"""


def read_keys(client):
    """[{key, description}] of the activation keys that the panel's user sees there; none when it may not."""
    try:
        rows = client.get("activationkey/listActivationKeys")
    except Refused as error:
        logger.warning("the activation keys were not read: %s", error)
        return []
    return sorted(({"key": str(row["key"]), "description": str(row.get("description") or "")[:200]} for row in rows
                   if not row.get("disabled") and KEY.fullmatch(str(row["key"]))), key=lambda row: row["key"])


def choices(compute):
    """[(the server, [(value, label)])] that a new VM on the host can register with"""
    found = []
    for server in PatchServer.objects.filter(registers=True):
        # one for a VM group of the cluster is offered too: the group is chosen in the same form
        if server.keys and (server.places().covers(compute) or any(cluster.contains(compute) for cluster, _path in server.places().groups)):
            found.append((server, [(f"{server.pk}:{row['key']}", f"{row['key']} · {row['description']}" if row["description"] else row["key"]) for row in server.keys]))
    return found


def chosen(compute, value):
    """(server, key) of what a form or the API has; refused when it is not offered there"""
    pk, _sep, key = str(value).partition(":")
    for server, rows in choices(compute):
        if str(server.pk) == pk and any(row["key"] == key for row in server.keys):
            return server, key
    raise OperationError(gettext_noop("The chosen activation key is not offered for VMs of this host"))


def first_start(server, key):
    """(the files, the commands) that cloud-init is given"""
    script = RUN.format(
        url=quote(f"{server.url}/pub/bootstrap/{server.bootstrap}"), key=quote(key), script=SCRIPT, ca=CA,
        curl="-k" if server.unchecked else f"--cacert {CA}" if server.ca else "", wget="--no-check-certificate" if server.unchecked else f"--ca-certificate={CA}" if server.ca else "")
    files = [{"path": SCRIPT, "permissions": "0700", "content": script}]
    if server.ca and not server.unchecked:
        files.append({"path": CA, "permissions": "0644", "content": server.ca})
    return files, [[SCRIPT]]


def expect(vm, server, hostname):
    Registration.objects.update_or_create(instance=vm, defaults={"server": server, "hostname": hostname.lower(), "made_at": timezone.now(), "accepted_at": None})


def _accept(client, row, pending):
    """Accepts the key of the VM, if exactly one waits that can be its own"""
    own = [name for name in pending if name.lower() == row.hostname or name.lower().startswith(row.hostname + ".")]
    if len(own) != 1:
        return
    client.post("saltkey/accept", minionId=own[0])
    Registration.objects.filter(pk=row.pk).update(accepted_at=timezone.now())
    vm = row.instance
    write("Molnheim", vm.compute.name, vm.name, f"VM {vm.name}: accept the Salt key {own[0]} on {row.server}", True, None, vm.uuid)


def follow():
    """Accepts the keys that wait, and ends what is done or too old."""
    now = timezone.now()
    rows = list(Registration.objects.select_related("server", "instance__compute"))
    known = set(PatchState.objects.filter(instance__in=[row.instance_id for row in rows]).values_list("instance_id", flat=True))
    for row in rows:
        if row.instance_id in known:
            row.delete()
        elif row.accepted_at and now - row.accepted_at > SETTLES:
            PatchServer.objects.filter(pk=row.server_id).update(asked=True)  # its patches are read now, not in six hours
            row.delete()
        elif not row.accepted_at and now - row.made_at > WAITS:
            row.delete()
            alert(say(gettext_noop("%(name)s did not register"), name=row.instance.name),
                  say(gettext_noop("It was to register with %(server)s at its first start, but is not there a day later. Look in /var/log/molnheim-register.log in the VM, and for a Salt key that waits on the server."),
                      server=str(row.server)), vm=row.instance, path="/patches/")
    waiting = {}
    for row in rows:
        if row.pk and row.accepted_at is None and row.server.accepts:
            waiting.setdefault(row.server, []).append(row)
    for server, mine in waiting.items():
        try:
            with Client(server) as client:
                pending = [str(name) for name in client.get("saltkey/pendingList")]
                for row in mine:
                    _accept(client, row, pending)
        except PatchError as error:
            logger.info("the Salt keys of %s are looked at later: %s", server, error)


def run():
    """The worker's periodic task, in a thread: a server that is off answers late."""
    global _running
    if (_running and _running.is_alive()) or not Registration.objects.exists():
        return

    def work():
        try:
            follow()
        except Exception:
            logger.exception("following the registrations failed")
        finally:
            close_old_connections()

    _running = threading.Thread(target=work, name="registrations", daemon=True)
    _running.start()
