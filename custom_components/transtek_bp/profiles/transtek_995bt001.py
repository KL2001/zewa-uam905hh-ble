"""
Profile: Transtek 995BT001 (sold as Zewa UAM-905HH / Hello Heart).

Business intent: all knowledge specific to this cuff — GATT map, reading
layout, challenge handshake and sensors — in one place, so other models
never have to touch it. Protocol evidence: see the repository README.

Technical notes (all multi-byte fields little-endian, 17-byte payload):
    [0]     0x1E structural marker
    [1:3]   systolic mmHg      [3:5]  diastolic mmHg
    [5:7]   inferred MAP (not exposed)
    [7:9]   relative_seconds (ordering within a session only)
    [9:11]  device-state indicator (varies; not validated)
    [11:13] pulse bpm          [13]   0x01 fixed
    [14]    status flag (0x04 seen once; meaning unknown)
    [15:17] 0x00 0x00
Challenge on 00008a82: a1 b1 b2 b3 b4 00.. -> write 02 b4 b3 b2 b1 to
00008a81. An a0[MAC] packet precedes it and is only a connect notice.
"""
from __future__ import annotations

import logging
import struct

from homeassistant.components.sensor import (
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfPressure

from ..models import DeviceProfile, Reading

_LOGGER = logging.getLogger(__name__)

_BASE = "0000{:04x}-0000-1000-8000-00805f9b34fb"
READING_MARKER_BYTE = 0x1E
READING_LENGTH = 17
UNLOCK_FALLBACK = bytes.fromhex("02af95f91e")


def parse_reading(data: bytes) -> Reading | None:
    """Parse one 17-byte notification; None if it is not a plausible reading."""
    if len(data) != READING_LENGTH or data[0] != READING_MARKER_BYTE:
        return None
    systolic, diastolic = struct.unpack_from("<HH", data, 1)
    rel_sec = struct.unpack_from("<H", data, 7)[0]
    pulse = struct.unpack_from("<H", data, 11)[0]
    if not (50 <= systolic <= 250 and 30 <= diastolic <= 200 and 30 <= pulse <= 220):
        _LOGGER.debug("Discarding implausible reading candidate: %s", data.hex())
        return None
    return Reading(
        values={
            "systolic": systolic,
            "diastolic": diastolic,
            "pulse": pulse,
            "measurement_status": data[14],
        },
        relative_seconds=rel_sec,
    )


def is_challenge(data: bytes) -> bool:
    """True for the a1-prefixed session challenge (not the a0 connect notice)."""
    return len(data) >= 5 and data[0] == 0xA1


def compute_unlock(challenge: bytes | None) -> bytes:
    """Unlock = 0x02 followed by challenge bytes [4],[3],[2],[1]."""
    if challenge and is_challenge(challenge):
        return bytes([0x02, challenge[4], challenge[3], challenge[2], challenge[1]])
    _LOGGER.warning(
        "Unexpected or missing challenge (%s) — using fallback unlock; "
        "retrieval may fail if device state has changed",
        challenge.hex() if challenge else "none received",
    )
    return UNLOCK_FALLBACK


PROFILE = DeviceProfile(
    key="transtek_995bt001",
    manufacturer="Transtek / Zewa",
    model="UAM-905HH",
    service_uuid=_BASE.format(0x7809),
    char_reading=_BASE.format(0x8A91),
    char_marker=_BASE.format(0x8A82),
    char_write=_BASE.format(0x8A81),
    parse_reading=parse_reading,
    is_challenge=is_challenge,
    compute_unlock=compute_unlock,
    sensors=(
        # NOTE: deliberately no SensorDeviceClass.PRESSURE. That class makes
        # HA convert to the user's pressure unit (inHg for US users), which
        # is wrong for blood pressure; mmHg is the clinical unit.
        SensorEntityDescription(
            key="systolic",
            name="Systolic Pressure",
            native_unit_of_measurement=UnitOfPressure.MMHG,
            state_class=SensorStateClass.MEASUREMENT,
            icon="mdi:heart-pulse",
        ),
        SensorEntityDescription(
            key="diastolic",
            name="Diastolic Pressure",
            native_unit_of_measurement=UnitOfPressure.MMHG,
            state_class=SensorStateClass.MEASUREMENT,
            icon="mdi:heart-pulse",
        ),
        SensorEntityDescription(
            key="pulse",
            name="Pulse Rate",
            native_unit_of_measurement="bpm",
            state_class=SensorStateClass.MEASUREMENT,
            icon="mdi:heart",
        ),
        # Opaque flag byte kept raw for future correlation; no unit or
        # state_class so HA does not compute statistics on a flag.
        SensorEntityDescription(
            key="measurement_status",
            name="Measurement Status",
            icon="mdi:flag",
        ),
    ),
)
