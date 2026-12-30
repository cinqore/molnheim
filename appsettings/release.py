"""Whether a newer Molnheim is out: asks GitHub once a day, where Administration, Settings has it switched on."""
import json
import logging
import re
from datetime import timedelta

from django.utils import timezone
from django.utils.translation import gettext_noop as _

from molnheim.build_info import REPOSITORY, VERSION
from operations import alerts
from operations.notify import post
from operations.utils import say

from .models import Release
from .settings import app_settings, get_settings

logger = logging.getLogger(__name__)
EVERY = timedelta(days=1)


def wanted():
    return getattr(app_settings, "RELEASE_CHECK", "False") == "True"


def numbers(version):
    """0.10 as (0, 10), to compare; None for what is no plain version."""
    return tuple(map(int, version.split("."))) if re.fullmatch(r"\d{1,6}(\.\d{1,6}){0,3}", version) else None


def newer():
    """{version, url, guide} of a release newer than this panel, or None."""
    if not wanted():
        return None
    version = Release.objects.filter(pk=1).values_list("version", flat=True).first() or ""
    if not numbers(version) or numbers(version) <= numbers(VERSION):
        return None
    return {"version": version, "url": f"{REPOSITORY}/releases", "guide": f"{REPOSITORY}/blob/HEAD/doc/upgrading.md"}


def ask():
    """The version of the latest release, without a v before it."""
    owner_and_name = REPOSITORY.removeprefix("https://github.com/")
    answer = json.loads(post(f"https://api.github.com/repos/{owner_and_name}/releases/latest", None, {"Accept": "application/vnd.github+json"}, method="GET"))
    return str(answer.get("tag_name", "")).removeprefix("v")[:30] if isinstance(answer, dict) else ""


def run():
    get_settings()
    if not wanted():
        return
    now = timezone.now()
    known, _made = Release.objects.get_or_create(pk=1)
    if known.asked and now - known.asked < EVERY:
        return
    Release.objects.filter(pk=1).update(asked=now)  # one that fails is asked again tomorrow
    try:
        version = ask()
    except (OSError, ValueError) as error:
        logger.info("Could not ask for a new version: %s", error)
        return
    if not numbers(version) or version == known.version:
        return
    Release.objects.filter(pk=1).update(version=version)
    if numbers(version) > numbers(VERSION):
        alerts.alert(say(_("Molnheim %(version)s is out"), version=version), say(_("This panel has %(version)s."), version=VERSION), event="panel.release")
