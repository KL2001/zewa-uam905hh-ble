"""
Device-neutral data types shared by the coordinator, sensors and profiles.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Business / Process Intent
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Lets this integration support more than one cuff, including future
combo units (blood pressure + pulse + SpO2, weight, ...). Everything
that differs between models lives in a DeviceProfile; everything else
(connect, handshake, download, timestamps, entities) is shared.

To add a model: write one file under profiles/, register it in
profiles/__init__.py and add its service UUID to manifest.json.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Technical Notes / Implementation Explanation
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
A Reading holds a dict of named values rather than fixed fields, so a
new measurement type is just a new key plus a matching
SensorEntityDescription in the profile (key == description.key).
Profiles are plain data plus pure functions (bytes in, values out),
which keeps them unit-testable without Home Assistant.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from homeassistant.components.sensor import SensorEntityDescription


@dataclass
class Reading:
    """One measurement event: named values plus a host-anchored timestamp."""

    values: dict[str, int | float]
    relative_seconds: int  # device counter; within-session ordering only
    timestamp: datetime = field(default_factory=datetime.now)

    def identity(self) -> tuple:
        """Fingerprint used to detect a re-delivered identical reading."""
        return (tuple(sorted(self.values.items())), self.relative_seconds)

    def as_dict(self) -> dict:
        """JSON-safe form used for persistent storage and bus events."""
        return {
            "values": self.values,
            "relative_seconds": self.relative_seconds,
            "timestamp": self.timestamp.isoformat(),
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "Reading":
        """Rebuild a Reading saved with as_dict()."""
        return cls(
            values=dict(raw["values"]),
            relative_seconds=int(raw["relative_seconds"]),
            timestamp=datetime.fromisoformat(raw["timestamp"]),
        )


@dataclass
class CuffData:
    """Latest state held by the coordinator between sessions."""

    last_reading: Reading | None = None


@dataclass(frozen=True)
class DeviceProfile:
    """Everything that is specific to one device model."""

    key: str  # stored in the config entry; never change once released
    manufacturer: str
    model: str
    service_uuid: str  # advertised UUID used for discovery
    char_reading: str  # indicate/notify characteristic carrying readings
    sensors: tuple[SensorEntityDescription, ...]
    # bytes -> Reading, or None if the packet is not a valid reading
    parse_reading: Callable[[bytes], Reading | None]
    # Optional challenge handshake. None for models that need none.
    char_marker: str | None = None
    char_write: str | None = None
    is_challenge: Callable[[bytes], bool] = lambda _data: False
    compute_unlock: Callable[[bytes | None], bytes | None] = lambda _c: None
    challenge_timeout: float = 5.0
    session_timeout: int = 12  # seconds to wait for the dump after unlock
