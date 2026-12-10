"""
Registry of supported device profiles.

Business intent: the single list of models this integration supports.
Technical notes: add a profile module, import it here, append it to
PROFILES, and add its service_uuid to the manifest.json "bluetooth"
matchers (manifest cannot import Python, so that step is manual).
"""
from __future__ import annotations

from collections.abc import Iterable

from ..models import DeviceProfile
from . import transtek_995bt001

PROFILES: dict[str, DeviceProfile] = {
    p.key: p for p in (transtek_995bt001.PROFILE,)
}


def profile_for_service_uuids(uuids: Iterable[str]) -> DeviceProfile | None:
    """Return the first profile whose service UUID is advertised."""
    advertised = {u.lower() for u in uuids}
    for profile in PROFILES.values():
        if profile.service_uuid.lower() in advertised:
            return profile
    return None
