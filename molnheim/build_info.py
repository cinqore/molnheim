# Modified for Molnheim.
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEBSITE = "https://molnheim.cinqore.se"
REPOSITORY = "https://github.com/cinqore/molnheim"
VERSION = (ROOT / "VERSION").read_text().strip()


def _written(name):
    """What the image was built with; none in a checkout"""
    try:
        text = (ROOT / name).read_text().strip()
    except FileNotFoundError:
        return ""
    return "" if text == "unknown" else text


REVISION = _written("REVISION") or "unknown"
COMMIT = REVISION[:12] if re.fullmatch("[0-9a-f]{7,40}", REVISION) else ""
try:
    BUILT = datetime.fromisoformat(_written("BUILT"))
    BUILT = BUILT if BUILT.tzinfo else None
except ValueError:
    BUILT = None
