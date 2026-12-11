"""
Profile: Transtek 995BT001 (sold as Zewa UAM-905HH / Hello Heart).

Business intent: all knowledge specific to this cuff — GATT map, reading
layout, challenge handshake and sensors — in one place, so other models
never have to touch it. Protocol evidence: see the repository README.

Technical notes (all multi-byte fields little-endian, 17-byte payload):
    [0]     0x1E structural marker
    [1:3]   systolic mmHg      [3:5]  diastolic mmHg
    [5:7]   inferred MAP (not exposed)
    [7:11]  measurement time: uint32 seconds since 2010-01-01 00:00 on the
            cuff's own wall clock (earlier versions misread the low half as
            a counter and the high half as a "state indicator")
    [11:13] pulse bpm          [13]   0x01 fixed
    [14]    status bitfield: 0x04 = irregular heartbeat (confirmed twice
            against the cuff's hearts icon); 0x01 = movement ("shocking
            reminder" icon), inferred but not yet confirmed
    [15:17] 0x00 0x00
Handshake (names taken from the vendor app's code; all writes go to
00008a81, packets from the cuff arrive on 00008a82):
    a0 <6 bytes>   PUSH_PASSWORD  cuff -> app; password = first 4 bytes
                   = the MAC bytes reversed (cd:60:35:12:48:a2 -> a2 48 12 35)
    a1 b1 b2 b3 b4 PUSH_CHALLENGE cuff -> app; b1..b4 is the cuff's CURRENT
                   clock, big-endian, seconds since 2010-01-01 local
    20 <4 bytes>   CHALLENGE_RESPONSE  password XOR clock bytes
    02 <4 bytes>   COMMAND_UTC   little-endian seconds since 2010-01-01
                   00:00 on the phone's local wall clock. SETS THE CUFF
                   CLOCK and releases the readings. Echoing the cuff's own
                   clock (what 1.0.x did) unlocks without changing the time.
    21 <4 bytes>   BROADCAST_ID  random; pairing only
    51 00 x14      USER_INFO     (zeros)
    22             DISCONNECT
"""
from __future__ import annotations

import logging
import struct
from datetime import datetime, timedelta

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
CUFF_EPOCH = datetime(2010, 1, 1)  # naive wall clock, as the vendor app uses
STATUS_MOVEMENT = 0x01  # inferred, not yet confirmed
STATUS_IRREGULAR_HEARTBEAT = 0x04


def seconds_since_epoch(local_naive: datetime) -> int:
    """Seconds on the cuff's wall-clock scale for a naive local datetime."""
    return int((local_naive - CUFF_EPOCH).total_seconds())


def cuff_seconds_to_datetime(seconds: int) -> datetime:
    """Naive wall-clock datetime shown on the cuff for a cuff-seconds value."""
    return CUFF_EPOCH + timedelta(seconds=seconds)


def challenge_clock(data: bytes) -> int | None:
    """Cuff clock (big-endian uint32) carried by an a1 challenge, else None."""
    if len(data) >= 5 and data[0] == 0xA1:
        return int.from_bytes(data[1:5], "big")
    return None


def derive_password(address: str) -> bytes:
    """First four bytes of the MAC, reversed (cd:60:35:12:48:a2 -> a2 48 12 35)."""
    return bytes.fromhex(address.replace(":", ""))[::-1][:4]


def auth_response(address: str, clock: int) -> bytes:
    """0x20 challenge response: password XOR the challenge clock bytes."""
    password = derive_password(address)
    return bytes([0x20]) + bytes(a ^ b for a, b in zip(password, clock.to_bytes(4, "big")))


def set_time_command(local_now: datetime) -> bytes:
    """0x02 + little-endian seconds since 2010-01-01 on the local wall clock."""
    return bytes([0x02]) + seconds_since_epoch(local_now).to_bytes(4, "little")


def describe_status(raw: int) -> tuple[str, dict[str, bool]]:
    """Human text and boolean flags for the status byte."""
    flags = {
        "movement": bool(raw & STATUS_MOVEMENT),
        "irregular_heartbeat": bool(raw & STATUS_IRREGULAR_HEARTBEAT),
    }
    known = STATUS_MOVEMENT | STATUS_IRREGULAR_HEARTBEAT
    names = [n for n, on in flags.items() if on]
    if raw & ~known:
        names.append(f"unknown_0x{raw & ~known:02x}")
    return (", ".join(names) if names else "ok"), flags


def parse_reading(data: bytes) -> Reading | None:
    """Parse one 17-byte notification; None if it is not a plausible reading."""
    if len(data) != READING_LENGTH or data[0] != READING_MARKER_BYTE:
        return None
    systolic, diastolic = struct.unpack_from("<HH", data, 1)
    cuff_seconds = struct.unpack_from("<I", data, 7)[0]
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
        relative_seconds=cuff_seconds & 0xFFFF,
        cuff_seconds=cuff_seconds,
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
    challenge_clock=challenge_clock,
    auth_response=auth_response,
    set_time_command=set_time_command,
    describe_status=describe_status,
    cuff_epoch=CUFF_EPOCH,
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
