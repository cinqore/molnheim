"""The order that VMs start in when their host is back, and where each host is with it."""
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from computes.models import Compute
from instances.models import Instance


class StartOrder(models.Model):
    """The VM's place among those of its cluster when its host starts again: 1 first. Those of a number start together."""
    instance = models.OneToOneField(Instance, on_delete=models.CASCADE, related_name="start_order")
    place = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(999)])
    wait = models.PositiveIntegerField(default=30, validators=[MaxValueValidator(3600)])  # seconds before the next number
    agent = models.BooleanField(default=False)  # and not before its guest agent answers, at most AGENT_WAIT

    autostart = models.BooleanField(default=False)  # its host started it by itself before it got a number

    AGENT_WAIT = 600  # seconds


class HostPower(models.Model):
    """What ran on the host when it was last read, and what the panel is doing with it."""
    STARTING = "starting"
    compute = models.OneToOneField(Compute, on_delete=models.CASCADE, related_name="power")
    uptime = models.PositiveBigIntegerField(null=True)  # seconds
    read_at = models.DateTimeField(null=True)
    running = models.JSONField(default=list)  # uuids
    autostart = models.JSONField(default=list)  # uuids of those libvirt starts by itself
    stopped = models.JSONField(default=dict)  # {uuid: when} of those that ran at the reading before and no longer did: as when the host shuts its VMs down
    phase = models.CharField(max_length=10, blank=True, default="")
    since = models.DateTimeField(null=True)
    vms = models.JSONField(default=list)  # uuids to start again
    problems = models.JSONField(default=list)  # messages (operations.utils.say)

