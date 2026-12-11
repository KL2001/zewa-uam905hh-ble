"""
Sensor platform for Transtek-based Bluetooth blood pressure monitors.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Business / Process Intent
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Creates one sensor entity per sensor description in the enrolled
device's DeviceProfile. For the Zewa UAM-905HH profile that is four:

  • Systolic Pressure     (mmHg) — top number of a BP reading
  • Diastolic Pressure    (mmHg) — bottom number of a BP reading
  • Pulse Rate            (bpm)  — beats per minute from the cuff
  • Measurement Status    (raw)  — opaque flag byte from the device;
                                   0x00 = normal, non-zero = flag set.
                                   0x04 was observed once; meaning not
                                   yet decoded. Exposed raw to support
                                   future correlation and automation.

All four entities belong to a single HA device (named after the profile model, e.g. "UAM-905HH")
so they appear grouped in Settings → Devices and can be added to
dashboards as a coherent unit.

Each entity carries two additional state attributes:
  • last_measurement  — ISO 8601 timestamp (host-clock-anchored)
  • relative_seconds  — device internal counter (for diagnostics)

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Technical Notes / Implementation Explanation
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Entity design: all four sensors subclass PassiveBluetoothCoordinatorEntity
(HA's Bluetooth-coordinator entity base), which wires them to the
CuffCoordinator. When the coordinator calls
async_update_listeners() after a successful download session,
_handle_coordinator_update() fires on each entity, which calls
async_write_ha_state() to push the new value into HA's state
machine — triggering history recording, automations, etc.

Availability: the stock Bluetooth entity base reports 'unavailable'
whenever the device is not advertising — which for this cuff is almost
always. We override `available` so the last reading stays visible
(and history stays continuous); an entity is unavailable only until
the first reading has ever been downloaded.

Device class and state class:
  SensorDeviceClass.PRESSURE on systolic/diastolic tells HA's UI
  to treat these as pressure values and enables unit conversion.
  SensorStateClass.MEASUREMENT on all three numeric sensors enables
  HA's long-term statistics recording (mean, min, max over time).
  measurement_status has neither, since it is a flag not a quantity.

Unique ID format: {domain}_{mac_no_colons}_{key}
  e.g. transtek_bp_CD6035124 8A2_systolic
  Stable across HA restarts, safe to use in automations and scripts.

has_entity_name = True: tells HA that entity names are relative to
  the device name. The UI shows "UAM-905HH Systolic Pressure"
  rather than just "Systolic Pressure", avoiding ambiguity if
  multiple cuffs are enrolled.
"""
from __future__ import annotations

from datetime import timedelta

from homeassistant.components.bluetooth.passive_update_coordinator import (
    PassiveBluetoothCoordinatorEntity,
)
from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import CuffConfigEntry
from .const import DOMAIN
from .coordinator import CuffCoordinator
from .models import Reading


# ──────────────────────────────────────────────────────────────
# Platform setup
# ──────────────────────────────────────────────────────────────

async def async_setup_entry(
    hass: HomeAssistant,
    entry: CuffConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """
    Register all sensor entities for this config entry.

    Business intent: create one CuffSensorEntity per description
    and register them with HA so they appear in the UI, history,
    and automations.

    Technical note: this function is called by __init__.py via
    async_forward_entry_setups() BEFORE coordinator.async_start(),
    ensuring entities are subscribed to the coordinator before the
    first BLE advertisement triggers a poll.
    """
    coordinator: CuffCoordinator = entry.runtime_data
    address: str = entry.data[CONF_ADDRESS]

    async_add_entities(
        CuffSensorEntity(coordinator, description, address)
        for description in coordinator.profile.sensors
    )


# ──────────────────────────────────────────────────────────────
# Sensor entity
# ──────────────────────────────────────────────────────────────

class CuffSensorEntity(PassiveBluetoothCoordinatorEntity[CuffCoordinator], SensorEntity):
    """
    A single sensor entity for a supported cuff.

    Business intent: represents one measured value (systolic,
    diastolic, pulse, or status) in HA's entity registry. Updates
    automatically whenever the coordinator completes a download
    session and calls async_update_listeners().

    Technical note: the coordinator-entity base registers a listener
    that writes the entity state whenever the coordinator calls
    async_update_listeners() (the Active coordinator does so after
    each poll), so no update handler is needed here.
    """

    _attr_has_entity_name = True  # names are relative to the device name

    def __init__(
        self,
        coordinator: CuffCoordinator,
        description: SensorEntityDescription,
        address: str,
    ) -> None:
        """
        Initialise the sensor entity.

        Technical note: unique_id uses the MAC address with colons
        stripped so it is safe as a Python/HA identifier. It is
        stable across restarts and safe for use in automations.

        DeviceInfo groups this entity with all others from the same
        cuff under one device entry in HA's device registry. The
        identifiers tuple — (DOMAIN, address) — is the device's
        canonical identity. manufacturer and model are displayed in
        Settings → Devices → device detail page.
        """
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = (
            f"{DOMAIN}_{address.replace(':', '')}_{description.key}"
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, address)},
            name=coordinator.profile.model,
            manufacturer=coordinator.profile.manufacturer,
            model=coordinator.profile.model,
        )

    @property
    def native_value(self) -> int | float | str | None:
        """
        Return the current sensor value.

        Business intent: the value shown in HA's UI, used in
        automations, and recorded in history.

        Technical note: returns None (entity shows 'unavailable')
        until coordinator.data.last_reading is populated by the
        first successful download session.
        """
        reading = self.coordinator.data.last_reading
        if reading is None:
            return None
        value = reading.values.get(self.entity_description.key)
        describe = self.coordinator.profile.describe_status
        if self.entity_description.key == "measurement_status" and describe and value is not None:
            return describe(int(value))[0]
        return value

    @property
    def extra_state_attributes(self) -> dict:
        """
        Return additional attributes attached to this entity's state.

        Business intent: expose the measurement timestamp and the
        device's internal relative_seconds counter as attributes so
        they are stored in history alongside the sensor value,
        enabling time-series analysis and debugging.

        Technical note: last_measurement is the host-clock-anchored
        ISO 8601 timestamp computed by the coordinator (see Section 7
        of the protocol doc). relative_seconds is the raw device
        counter — useful for diagnosing batch ordering issues but
        NOT a reliable absolute timestamp on its own.
        """
        reading: Reading | None = self.coordinator.data.last_reading
        if reading is None:
            return {}
        attrs: dict = {
            "last_measurement": reading.timestamp.isoformat(),
            "relative_seconds": reading.relative_seconds,
        }
        profile = self.coordinator.profile
        if reading.cuff_seconds is not None:
            attrs["cuff_seconds"] = reading.cuff_seconds
            if profile.cuff_epoch is not None:
                attrs["cuff_clock"] = (
                    profile.cuff_epoch + timedelta(seconds=reading.cuff_seconds)
                ).isoformat()
        raw = reading.values.get("measurement_status")
        if self.entity_description.key == "measurement_status" and profile.describe_status and raw is not None:
            attrs["raw"] = int(raw)
            attrs.update(profile.describe_status(int(raw))[1])
        return attrs

    @property
    def available(self) -> bool:
        """
        Keep showing the last reading while the cuff is powered off.

        Business intent: a blood-pressure cuff is off nearly all the
        time; its last measurement is still the current truth, so the
        entity must not flap to 'unavailable' between measurements.

        Technical note: the base class ties availability to the live
        advertisement state; we replace that with "has data".
        """
        return self.coordinator.data.last_reading is not None
