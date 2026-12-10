"""
Transtek-based Bluetooth Blood Pressure Monitors — Integration Entry Point.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Business / Process Intent
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
This file is the integration lifecycle manager. HA calls
async_setup_entry() when the user confirms a discovered device,
and async_unload_entry() when they remove it. Between those two
calls, the integration is alive — the coordinator is running,
sensor entities are registered, and readings will be captured
whenever the cuff completes a measurement and advertises.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Technical Notes / Implementation Explanation
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Setup order matters: sensor entities must be registered before
the coordinator starts, so they can subscribe to coordinator
updates. HA guarantees this via async_forward_entry_setups()
completing before coordinator.async_start() is called.

The coordinator needs only the MAC address, so setup never waits for
the device to be visible. The cuff advertises only for ~60 s after a
measurement; if setup required visibility the entry would sit in
"retrying" almost all the time. Instead the entry loads immediately
and the coordinator picks the device up whenever it next advertises.

runtime_data stores the coordinator on the config entry so
sensor.py can retrieve it without a global lookup.
"""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant

from .const import CONF_PROFILE
from .coordinator import CuffCoordinator
from .stats import async_import_history
from .profiles import PROFILES

_LOGGER = logging.getLogger(__name__)

# Platforms that this integration provides entities for.
# Currently just sensors; could expand to binary_sensor for the
# measurement_status flag in a future version.
PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.SWITCH]

type CuffConfigEntry = ConfigEntry[CuffCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: CuffConfigEntry) -> bool:
    """
    Set up a blood pressure monitor from a config entry.

    Business intent: start watching for the cuff and wire up all
    sensor entities so readings are captured and stored automatically
    from this point forward.

    Technical note: no visibility check is made here (see module
    notes). The address from the config entry is all the coordinator
    needs.
    """
    address: str = entry.data[CONF_ADDRESS]

    profile = PROFILES[entry.data[CONF_PROFILE]]
    coordinator = CuffCoordinator(hass, _LOGGER, address, profile)

    await coordinator.async_load_history()

    # Store on the entry so sensor.py can retrieve it via entry.runtime_data
    entry.runtime_data = coordinator

    # Register sensor entities BEFORE starting the coordinator so they are
    # ready to receive the first update when a reading arrives.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Re-import stored readings as long-term statistics at their real times.
    async_import_history(hass, address, profile, coordinator.history)

    # Start the coordinator (begins watching for BLE advertisements).
    # Registered via async_on_unload so it is cleanly stopped on removal.
    entry.async_on_unload(coordinator.async_start())

    return True


async def async_unload_entry(hass: HomeAssistant, entry: CuffConfigEntry) -> bool:
    """
    Unload a config entry cleanly.

    Business intent: remove all sensor entities and stop the
    Bluetooth advertisement watcher when the user removes the
    integration from Settings → Devices & Services.

    Technical note: async_unload_platforms() handles entity removal.
    The coordinator's async_start() was registered via async_on_unload,
    so HA will call its cancel/cleanup automatically.
    """
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
