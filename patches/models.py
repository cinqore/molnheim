"""What SUSE Multi-Linux Manager (SUSE Manager) or Uyuni knows of the VMs and hosts: the patches they miss."""
import hashlib

from django.db import models

from accounts.rights import in_vm_group
from computes.models import Cluster, Compute
from instances.models import Instance
from molnheim.sealed import SealedField


class PatchServer(models.Model):
    """A server the panel asks. There may be several, each for all VMs and hosts or for those of some places (covers). A VM or host is on the one where it is
    registered, so two can share a cluster."""
    name = models.CharField(max_length=64, blank=True, default="")
    everything = models.BooleanField(default=True)  # not only these:
    organizations = models.JSONField(default=list, blank=True)  # names
    clusters = models.ManyToManyField(Cluster, blank=True, related_name="+")
    vm_groups = models.JSONField(default=list, blank=True)  # [[cluster's key, path]], as a schedule's (instances.chosen)
    url = models.CharField(max_length=255)  # https://host[:port]
    username = models.CharField(max_length=64)
    password = SealedField(max_length=255)  # never shown again, nor logged
    ca = models.TextField(blank=True, default="")  # PEM: what its certificate is checked with, empty: as the system does
    unchecked = models.BooleanField(default=False)  # any certificate is taken
    enabled = models.BooleanField(default=True)
    installs = models.BooleanField(default=False)  # the panel may have it install patches (patches.install)
    registers = models.BooleanField(default=False)  # new VMs may register there (patches.registration)
    accepts = models.BooleanField(default=False)  # the panel accepts their Salt keys
    bootstrap = models.CharField(max_length=100, default="bootstrap.sh")  # the script in /pub/bootstrap/ that they run
    keys = models.JSONField(default=list, blank=True)  # its activation keys, as last read: [{key, description}]
    asked = models.BooleanField(default=False)  # to be read at the worker's next pass
    tried_at = models.DateTimeField(null=True)
    read_at = models.DateTimeField(null=True)  # the last reading that ended
    error = models.TextField(blank=True, default="")
    unread = models.PositiveIntegerField(default=0)  # systems the last reading could not read

    class Meta:
        ordering = ["name", "pk"]

    def __str__(self):
        return self.name or self.url.removeprefix("https://")

    @property
    def may_install(self):
        return self.enabled and self.installs

    def places(self):
        """Its places, looked up once: covers(vm or host) of many asks no more."""
        return Places(self)


def rename_organization(old, new):
    """The servers for an organization follow its name; where a part of it keeps the old one, they are for both."""
    kept = Cluster.objects.filter(customer=old).exists() or Compute.objects.filter(customer=old).exists()
    for server in PatchServer.objects.exclude(organizations=[]):
        if old in server.organizations:
            server.organizations = sorted({name for name in server.organizations if kept or name != old} | {new})
            server.save(update_fields=["organizations"])


class Places:
    """Whether a server is for a VM or a host."""

    def __init__(self, server):
        self.server = server
        self.clusters = [] if server.everything else list(server.clusters.all())
        self.groups = [] if server.everything else [(cluster, path) for pk, path in server.vm_groups for cluster in Cluster.objects.filter(pk=pk)]

    def covers(self, one):
        host = one.compute if isinstance(one, Instance) else one
        if self.server.everything or host.customer in self.server.organizations or any(cluster.contains(host) for cluster in self.clusters):
            return True
        return isinstance(one, Instance) and any(cluster.contains(host) and in_vm_group(one.vm_group, path) for cluster, path in self.groups)


class PatchState(models.Model):
    """A system registered there; instance or compute: the VM or host it is, neither when the panel does not have it."""
    server = models.ForeignKey(PatchServer, on_delete=models.CASCADE, related_name="states")
    system = models.PositiveIntegerField()  # its number there
    name = models.CharField(max_length=255)
    instance = models.OneToOneField(Instance, null=True, on_delete=models.CASCADE, related_name="patch_state")
    compute = models.OneToOneField(Compute, null=True, on_delete=models.CASCADE, related_name="patch_state")
    checked_in = models.DateTimeField(null=True)
    read_at = models.DateTimeField(null=True)
    security = models.PositiveIntegerField(default=0)
    other = models.PositiveIntegerField(default=0)
    packages = models.PositiveIntegerField(default=0)
    reboot = models.BooleanField(default=False)  # it waits for a restart to use what was installed
    patches = models.JSONField(default=list)  # [{name, synopsis, kind, date, reboot}], security first, the newest first
    accepted = models.CharField(max_length=64, blank=True, default="")  # the sign an administrator acknowledged

    class Meta:
        constraints = [models.UniqueConstraint(fields=["server", "system"], name="one_system_of_a_server")]

    @property
    def host(self):
        return self.instance.compute if self.instance_id else self.compute

    @property
    def total(self):
        return self.security + self.other

    @property
    def security_names(self):
        return [patch["name"] for patch in self.patches if patch["kind"] == "security"]

    @property
    def sign(self):
        """What an acknowledgement holds for: another security patch, or a restart due, is told of again."""
        return hashlib.sha256("\n".join([str(self.reboot), *sorted(self.security_names)]).encode()).hexdigest()


class Registration(models.Model):
    """A new VM that is to register at its first start (patches.registration), until it did or a day has gone"""
    instance = models.OneToOneField(Instance, on_delete=models.CASCADE, related_name="+")
    server = models.ForeignKey(PatchServer, on_delete=models.CASCADE, related_name="+")
    hostname = models.CharField(max_length=64)
    made_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True)


class Advisory(models.Model):
    """The CVEs a security patch closes, asked for once."""
    name = models.CharField(max_length=255, unique=True)
    cves = models.JSONField(default=list)


class PatchPlan(models.Model):
    """An installation at a chosen time, once or every week (patches.plans)."""
    state = models.ForeignKey(PatchState, on_delete=models.CASCADE, related_name="plans")
    due = models.DateTimeField(db_index=True)
    weekly = models.BooleanField(default=False)
    which = models.CharField(max_length=10)
    names = models.JSONField(default=list)
    restart = models.BooleanField(default=False)
    snapshot = models.BooleanField(default=False)
    owner = models.ForeignKey("auth.User", null=True, on_delete=models.SET_NULL, related_name="+")


class BeforeSnapshot(models.Model):
    """A snapshot taken before an installation; installed_at: when that went well, from which its days count."""
    instance = models.ForeignKey(Instance, on_delete=models.CASCADE, related_name="+")
    name = models.CharField(max_length=255)
    owner = models.ForeignKey("auth.User", null=True, on_delete=models.SET_NULL, related_name="+")
    installed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["instance", "name"], name="one_snapshot_before_patches")]
